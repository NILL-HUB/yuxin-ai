import copy
import hashlib
import json
import logging
import re
import sys
import time

# =========================================================
# 记忆召回等待预算（按指挥官复杂度分档）
# =========================================================
# 召回在会话开始处**已启动**（见 chat 的「记忆召回早启动」），这里只决定
# 「最多再等多久」。语义是**从启动时刻算起的总预算**——指挥官决策/工具装配
# 已经消耗的时间会被自动抵扣，所以复杂任务不会在已等待时长上再叠一整份超时。
#
# 为什么按复杂度分档（2026-11-11）：
# - ``simple``（直达回答）：记忆只是锦上添花，2.5s 拿不到就先用画像摘要兜底，
#   绝不为记忆拖慢直答；
# - ``moderate``：沿用原通用档 6s；
# - ``complex``（多 Agent / 长任务）：任务本身要跑很久，记忆多等几秒用户感知不到，
#   而复杂任务恰恰最依赖长期记忆（目标 / 偏好 / 约束 / 历史结论）。
_RECALL_WAIT_BUDGET_BY_COMPLEXITY: dict[str, float] = {
    "simple": 2.5,
    "moderate": 6.0,
    "medium": 6.0,  # 占位/兼容旧值（指挥官占位决策写的是 medium）
    "complex": 10.0,
}


def _recall_wait_budget_for_complexity(complexity) -> float | None:
    """复杂度 → 记忆召回等待预算（秒）；未知返回 None（沿用 plan 自带的预算）。"""
    return _RECALL_WAIT_BUDGET_BY_COMPLEXITY.get(str(complexity or "").strip().lower())


logger = logging.getLogger(__name__)


def _uuid_or_none(value):
    """把字符串/UUID 安全转成 UUID（非法值返回 None，供审计字段使用）。"""
    if value is None or value == "":
        return None
    if isinstance(value, UUID):
        return value
    try:
        return UUID(str(value))
    except (ValueError, TypeError, AttributeError):
        return None

from dataclasses import dataclass
from datetime import UTC, datetime
from threading import Lock, Thread
from typing import Any, Generator
import uuid
from uuid import UUID

from internal.service.tool_policy_resolver import resolve_tool_policy
from internal.service.tool_sub_pool_service import filter_tools_for_execution_target
from internal.context import current_app, has_app_context
from injector import inject
from redis import Redis
from langchain_core.messages import (
    HumanMessage,
    SystemMessage,
    trim_messages,
)
from langchain_core.tools import BaseTool, tool
from pydantic import BaseModel, Field
from sqlalchemy import and_, desc, func
from sqlalchemy.orm import selectinload

from internal.core.agent.agents import (
    A2ADeepThinkingAgent,
    FunctionCallAgent,
    AgentQueueManager,
)
from internal.core.agent.entities.agent_entity import (
    AgentConfig,
    resolve_agent_hard_runtime_seconds,
    resolve_agent_max_iterations,
)
from internal.core.agent.entities.queue_entity import QueueEvent
from internal.core.agent.failure_utils import (
    build_failure_observation,
    decorate_failure_frame,
)
from internal.core.agent.failure_policy import classify_exception
from internal.core.context import ContextOrchestrator
from internal.core.agent.usage_utils import (
    charge_for_feature,
    extract_token_usage_from_stream,
)
from internal.core.tools.builtin_tools.providers.builtin_provider_manager import (
    build_builtin_tool,
)
from internal.entity.assistant_agent_entity import ASSISTANT_AGENT_DISPLAY_NAME
from internal.entity.cancel_token_entity import CancelToken
from internal.core.language_model.entities.model_entity import ModelFeature
from internal.entity.conversation_entity import InvokeFrom, MessageStatus
from internal.entity.execution_target_entity import ExecutionTarget
from internal.lib.helper import datetime_to_timestamp
from internal.lib.tool_identity import make_tool_id, stamp_tool_id
from internal.model import Account, Conversation, Message
from internal.schema.assistant_agent_schema import (
    AssistantAgentChat,
    GetAssistantAgentConversationsReq,
    GetAssistantAgentMessagesWithPageReq,
)
from internal.task.app_task import auto_create_app
from internal.exception import NotFoundException
from pkg.paginator import Paginator
from pkg.sqlalchemy import SQLAlchemy

from .assistant_agent_resolver import (
    resolve_assistant_agent_app_id,
    try_resolve_assistant_agent_app_id,
)

from internal.entity.orchestrator_entity import normalize_reasoning_effort

from .base_service import BaseService
from .app_config_service import AppConfigService
from .conversation_service import ConversationService
from .credit_service import CreditService
from .faiss_service import FaissService
from .language_model_service import LanguageModelService
from .orchestrator_service import OrchestratorService
from .routing_log_service import RoutingLogService
from .conductor_service import ConductorService
from .orchestration_feature_flag_service import OrchestrationFeatureFlagService
from .result_synthesizer_service import ResultSynthesizerService
from .retrieval_service import RetrievalService
from .runtime_tool_mount_service import RuntimeToolMountService
from internal.entity.runtime_tool_entity import RuntimeToolDescriptor
from .public_agent_a2a_service import PublicAgentA2AService
from .public_agent_registry_service import PublicAgentRegistryService
from .subtask_registry_service import SubtaskRegistryService

# ── 工具调用审计状态映射（质量信号事实层）──────────────────────
# agent_progress 的 progress 载荷是工具成败的唯一权威来源（agent_action 本身不带状态），
# 二者共用 event_id（见 internal/core/agent/user_progress.py 的 _publish_tool_progress）。
# 历史缺陷：审计对每条工具事件硬编码 decision="success"，工具成功率恒 100%，
# BehaviorSignalCollector 的 failed 恒 0，导致「哪一步失败」无从统计。
_TOOL_AUDIT_TERMINAL_REASONS = frozenset({"blocked", "cancelled", "timeout", "interrupted"})


def _resolve_tool_audit_decision(progress_status: str, progress_reason: str) -> tuple[str, str]:
    """把用户面进度状态映射为审计 decision / failure_reason。

    - success：成功；``replayed``（崩溃恢复重放）保留在 failure_reason，但不算失败
    - error + 已知终止原因：原样作为 decision（blocked/cancelled 未真正执行，不算工具失败）
    - error + 其他：failed
    - 缺失/未终态（running/pending）：unknown —— 不虚报成功
    """
    status = str(progress_status or "").strip().lower()
    reason = str(progress_reason or "").strip().lower()
    if status == "success":
        return "success", reason
    if status == "error":
        if reason in _TOOL_AUDIT_TERMINAL_REASONS:
            return reason, reason
        return "failed", reason or "error"
    return "unknown", reason


def _build_tool_progress_index(agent_thoughts) -> dict[str, tuple[str, str]]:
    """按 event_id 汇总工具最终状态（同一事件的多次进度帧取最后一条）。"""
    index: dict[str, tuple[str, str]] = {}
    for item in agent_thoughts or []:
        event_val = getattr(item, "event", None)
        event_name = event_val.value if hasattr(event_val, "value") else str(event_val or "")
        if event_name != QueueEvent.AGENT_PROGRESS.value:
            continue
        tool_input = getattr(item, "tool_input", None)
        progress = tool_input.get("progress") if isinstance(tool_input, dict) else None
        if not isinstance(progress, dict):
            continue
        event_id = str(getattr(item, "id", "") or "")
        if not event_id:
            continue
        index[event_id] = _resolve_tool_audit_decision(
            str(progress.get("status") or ""),
            str(progress.get("reason") or ""),
        )
    return index


_INTERRUPTED_ANSWER_MARKER = "（已停止生成，等待你的新指令）"

# 按需挂载的内置工具（**不预挂载**）：每个请求都把它们塞进提示词会把 schema 撑到上万 token，
# 而它们大多只在特定意图下才需要。它们仍会出现在「能力域目录」里（Agent 知道存在），
# 需要时由 Agent 用 request_more_tools 申请挂载——届时经同一实例化路径注入同一套上下文，
# 行为与预挂载完全一致。
#
# 判据：**几乎每个请求都会用到**（文件/搜索/沙箱/记忆/待办）才留在预挂载；
# 其余一律按需。新增工具默认按需（无需改本表），只有确认"处处需要"才加入核心集。
# 视频创作相关工具名：出现即注入「短视频导演规范」（见 _build_director_section）
#
# ⚠️ 新增视频工具必须补进本集合。2026-12-09 实测断链：出片草稿链（create/get/
# edit/list/render draft，2026-10-15 新增）与素材生成（video_generate /
# image_generate / bailian_video_generate）**全部没登记**，于是走「先建草稿」
# 或「先生成素材」的轮次里导演规范根本不注入——模型没有「先查资产、先写脚本」
# 的纪律约束，直接开生成，实测 250 秒里调了 video_generate×4 + image_generate×4。
_VIDEO_TOOL_NAMES = frozenset(
    {
        # 剪辑/成片引擎
        "video_finish",
        "video_asset_clean",
        "video_style_learn",
        "video_trim",
        "video_concat",
        "video_subtitle",
        "video_reassemble",
        "render_video",
        # 出片草稿链（创建/读取/编辑/列表/渲染）——2026-10-15 新增，此前漏登记
        "video_create_draft",
        "video_get_draft",
        "video_edit_draft",
        "video_list_drafts",
        "video_render_draft",
        # 素材生成（脚本确定缺口后才该用；登记进来自动获得导演纪律约束）
        "video_generate",
        "bailian_video_generate",
        "image_generate",
        # 素材解析（脚本选材前要看清素材内容）
        "video_analyze",
        "video_batch_analyze",
        "video_deconstruct",
    }
)

_ON_DEMAND_BUILTIN_TOOLS: frozenset[tuple[str, str]] = frozenset({
    # 本机 OS：删除/快照/目录授权属特定意图（os_terminal / os_file_task 已覆盖日常读写）
    ("host_os", "os_recycle_bin"),
    ("host_os", "os_snapshot"),
    ("host_os", "os_workspace_scope"),
    # 本机系统能力（进程/显示器/注册表读、系统通知）
    # os_clipboard 已改为**预挂载**（2026-12-09 实测）：schema 仅 13 行，但「看我剪贴板
    # 里是什么」是直接的用户意图。此前它在按需列表里，模型从不申请——12 次全用
    # os_terminal 绕、耗时 286 秒，与 list_scheduled_tasks 的教训完全一致：
    # 工具明明存在且可用（走 /system 端点），却因需两跳申请而实际不可达。
    ("host_os", "os_system_inspect"),
    ("host_os", "os_system_control"),
    ("host_os", "os_notify"),
    # 本机磁盘清理（C 盘垃圾扫描 / 清理，清理为永久删除、逐次确认）
    ("host_os", "os_disk_cleanup"),
    # 本机软件搬家（程序搬到其他盘 + junction 链接，可回滚）
    ("host_os", "os_app_mover"),
    # 本机磁盘整理（碎片分析与优化，走官方 defrag）
    ("host_os", "os_disk_defrag"),
    # 按需提权（2026-12-03）：上面这些工具返回 needs_admin=true 时改用本工具，
    # 由 Windows 弹一次 UAC 授权后以管理员身份执行那一步。
    ("host_os", "os_elevated"),
    # GUI / 浏览器自动化
    ("computer_control", "computer_action"),
    ("browser_automation", "browser_action"),
    # 语音
    ("audio_tools", "tts_speak"),
    ("audio_tools", "audio_transcribe"),
    # 视觉分析
    ("vision_tools", "vision_analyze"),
    # 知识库板块管理
    ("knowledge_base_tools", "create_knowledge_base"),
    ("knowledge_base_tools", "upload_to_knowledge_base"),
    ("knowledge_base_tools", "list_knowledge_base_documents"),
    ("knowledge_base_tools", "list_knowledge_bases"),
    # 内容平台登录态（小红书等）：读自己作品 / 发布前置
    ("platform_tools", "platform_login"),
    ("platform_tools", "platform_my_works"),
    ("platform_tools", "platform_save_draft"),
    ("platform_tools", "platform_list_drafts"),
    ("platform_tools", "platform_publish"),
    # 定时任务
    ("schedule_tool", "create_scheduled_task"),
    # list 已移到**预挂载**（不在本表 = 预挂载）：2026-12-07 AB 实测，用户说
    # 「每天 8 点提醒我」时模型直接调 list_scheduled_tasks 得到「工具未找到」
    #（它属按需、要经 request_more_tools 申请），于是只能先创建 → 重复提醒累积到 4 条。
    # 「先查重再创建」是必须走得通的路径，而 list 的 schema 很小（一个 limit），
    # 预挂载成本可忽略。update 仍按需（改动低频，且改前必先 list，届时一起申请）。
    ("schedule_tool", "update_scheduled_task"),
    # 文档导出 / 结构化读取与修改 / 图片编辑 / 视频
    ("document_tools", "export_document"),
    ("document_tools", "read_document"),
    ("document_tools", "edit_document"),
    # 通用图片生成/编辑（2026-12-02 方案 C：取代 qwen_image_edit_2509 等专用工具）
    ("generation", "image_generate"),
    ("video_render_tools", "render_video"),
    ("video_edit_tools", "video_trim"),
    ("video_edit_tools", "video_concat"),
    ("video_edit_tools", "video_subtitle"),
    ("video_edit_tools", "video_reassemble"),
    ("video_edit_tools", "video_finish"),
    ("video_edit_tools", "video_asset_clean"),
    ("video_edit_tools", "video_style_learn"),
    # 出片草稿链（创建/查看/路径编辑/渲染）：一键出片工具化、碎片化；
    # 工作台可手动调整、小钰可精调，渲染与 video_finish 同引擎
    ("video_edit_tools", "video_create_draft"),
    ("video_edit_tools", "video_get_draft"),
    ("video_edit_tools", "video_edit_draft"),
    ("video_edit_tools", "video_render_draft"),
    ("bailian_video_tools", "bailian_video_generate"),
    # 口播视频：用户视频素材 + 文稿 → 数字人口型驱动（区别于素材拼接）
    ("talking_video_tools", "create_talking_video"),
    # 平台回收站：查看待销毁条目 + 彻底删除释放云端容量（后者高风险逐次确认）
    ("recycle_bin_tools", "list_recycle_bin_items"),
    ("recycle_bin_tools", "purge_recycle_bin_item"),
    # 账号设置：小钰代改主题/昵称/头像/邮箱/密码（按需挂载，高风险逐次确认）
    ("account_tools", "account_get_settings"),
    ("account_tools", "account_set_theme"),
    ("account_tools", "account_update_profile"),
    ("account_tools", "account_change_email"),
    ("account_tools", "account_change_password"),
    # 用户审批面：用户说「以后这种事直接做」时记住授权
    ("approval_tools", "remember_approval"),
    # 反向：用户说「以后每次都问我」时撤销自动授权（收紧权限，无越权风险，
    # 因此不设确认门；用户不用自己去设置页找入口）
    ("approval_tools", "revoke_approval"),
})


def _is_prebound_builtin(provider_name: str, tool_name: str) -> bool:
    """该内置工具是否预挂载（False = 仅进能力域目录，按需申请）。"""
    return (str(provider_name), str(tool_name)) not in _ON_DEMAND_BUILTIN_TOOLS


def _build_tool_context(
    *,
    account_id,
    session_id: str = "",
    conversation_turn: str = "",
    message_id: str = "",
    conversation_id: str = "",
    device_id: str = "",
) -> dict[str, str]:
    """构造工具实例化上下文（预挂载与按需挂载**共用同一份**，保证行为一致）。

    为什么必须共用：按需挂载（能力域目录 → request_more_tools 申请）走的是
    `_load_non_mcp_tool` 通用路径；若它拿不到账号/设备/消息上下文，产物类工具
    （导出文档、图片编辑、视频渲染）就无法把结果落进用户文件中心或回填原消息
    ——"按需挂载"会静默降级为残废工具。
    """
    normalized_account = str(account_id or "")
    return {
        "account_id": normalized_account,
        # requester 是 host_os / computer_control / browser_automation 家族的账号参数名
        "requester": normalized_account,
        "session_id": str(session_id or ""),
        "conversation_turn": str(conversation_turn or ""),
        "message_id": str(message_id or ""),
        "conversation_id": str(conversation_id or ""),
        "device_id": str(device_id or ""),
    }


def _filter_tool_factory_params(tool_factory, context: dict[str, str]) -> dict[str, str]:
    """按工厂签名过滤上下文参数（只传它接受的键，避免 TypeError）。

    工厂带 **kwargs 时 accepts_keyword 恒真 → 全量透传（工具自取所需），
    这是既有 build_builtin_tool 的口径，此处只补"显式形参"这一层的过滤。
    """
    from internal.core.tools.builtin_tools.providers.builtin_provider_manager import (
        accepts_keyword,
    )

    return {
        key: value
        for key, value in (context or {}).items()
        if value and accepts_keyword(tool_factory, key)
    }


def _get_markdown_preset_prompt() -> str:
    """读取首页助手 Markdown 回复规范（系统提示词库可管理，YAML 兜底）。

    默认文本集中在 internal/core/prompts/system_prompts.yaml
    （key=assistant_agent_markdown_preset），管理员可在系统提示词库中编辑覆盖。
    """
    from internal.service.system_prompt_library_service import SystemPromptLibraryService
    return SystemPromptLibraryService().get_prompt_or_default("assistant_agent_markdown_preset")


# 系统知识库直接注入 system prompt 的最大字符数（避免系统库膨胀挤占对话上下文）
_SYSTEM_KNOWLEDGE_CONTEXT_MAX_CHARS = 16000


def _get_system_knowledge_context(db) -> str:
    """读取启用中的系统级知识库内容，注入助手提示词。

    系统知识库（knowledge_scope='system'）中的身份认知等规则文档不应依赖
    模型是否主动调用检索工具，否则“你是什么模型”类问题会退化为模型自述/幻觉。
    """
    try:
        from internal.model import KnowledgeBase, KnowledgeDocument, KnowledgeSegment

        base_ids = [
            base.id
            for base in db.session.query(KnowledgeBase).filter(
                KnowledgeBase.enabled.is_(True),
                KnowledgeBase.knowledge_scope == "system",
            ).all()
            if str(base.name or "").strip() != "系统提示词库"
        ]
        if not base_ids:
            return ""
        rows = (
            db.session.query(KnowledgeSegment)
            .join(KnowledgeDocument, KnowledgeSegment.knowledge_document_id == KnowledgeDocument.id)
            .filter(
                KnowledgeDocument.knowledge_base_id.in_(base_ids),
                KnowledgeDocument.status == "completed",
                KnowledgeSegment.enabled.is_(True),
                KnowledgeSegment.status == "completed",
            )
            .order_by(KnowledgeDocument.created_at.asc(), KnowledgeSegment.position.asc())
            .all()
        )
        parts: list[str] = []
        used_chars = 0
        truncated = False
        for row in rows:
            content = str(row.content or "").strip()
            if not content:
                continue
            remaining = _SYSTEM_KNOWLEDGE_CONTEXT_MAX_CHARS - used_chars
            if remaining <= 0:
                truncated = True
                break
            if len(content) > remaining:
                content = content[:remaining]
                truncated = True
            parts.append(content)
            used_chars += len(content) + 2
            if truncated:
                break
        if truncated:
            logger.warning(
                "系统知识库上下文超过上限 %d 字符，已截断注入（请精简系统库或调整上限）",
                _SYSTEM_KNOWLEDGE_CONTEXT_MAX_CHARS,
            )
        return "\n\n".join(parts)
    except Exception:
        logger.warning("读取系统知识库上下文失败，跳过", exc_info=True)
        return ""



def _build_media_fetch_tool(builtin_provider_manager, *, feature_enabled: bool,
                            account_id: str = "", message_id: str = "",
                            conversation_id: str = "") -> Any | None:
    """按 admin 全局控制配置 media_fetch 开关构建 fetch_media 工具。

    feature_enabled 由调用方在挂载点经 `GlobalControlConfigService.get_config("media_fetch")`
    读取；未启用时连工厂都不查（不存在拿到工具的路径），启用后把 enabled=True 注入实例。
    """
    if not feature_enabled:
        return None
    media_fetch_factory = builtin_provider_manager.get_tool("media_fetch_tools", "fetch_media")
    if media_fetch_factory is None:
        return None
    return media_fetch_factory(
        account_id=account_id,
        message_id=message_id,
        conversation_id=conversation_id,
        enabled=True,
    )



def _is_checkpoint_by_conversation_enabled() -> bool:
    """会话级 checkpoint 开关（admin 全局控制配置 agent_checkpoint 分组）。

    记录不存在时视为关闭（保持既有默认行为，不额外产生 Redis checkpoint 写入）；
    仅管理员在 /admin/global-control-config 显式开启后生效。惰性取 injector，
    避免循环导入与初始化顺序问题。
    """
    try:
        from app.http.module import injector
        from internal.service.global_control_config_service import (
            GlobalControlConfigService,
        )

        return bool(
            injector.get(GlobalControlConfigService)
            .get_config("agent_checkpoint")
            .get("enabled", False)
        )
    except Exception:
        return False


@inject
@dataclass
class AssistantAgentService(BaseService):
    """辅助智能体服务"""

    db: SQLAlchemy
    faiss_service: FaissService
    conversation_service: ConversationService
    redis_client: Redis
    credit_service: CreditService | None = None
    app_config_service: AppConfigService | None = None
    language_model_service: LanguageModelService | None = None
    public_agent_a2a_service: PublicAgentA2AService | None = None
    public_agent_registry_service: PublicAgentRegistryService | None = None
    orchestrator_service: OrchestratorService | None = None
    conductor_service: ConductorService | None = None
    orchestration_feature_flag_service: OrchestrationFeatureFlagService | None = None
    result_synthesizer_service: ResultSynthesizerService | None = None
    retrieval_service: RetrievalService | None = None
    runtime_tool_mount_service: RuntimeToolMountService | None = None
    routing_log_service: RoutingLogService | None = None
    subtask_registry_service: SubtaskRegistryService | None = None
    _introduction_prewarm_lock = Lock()
    _introduction_prewarm_pending = set()
    _active_cancel_tokens = {}

    def _schedule_introduction_prewarm(self, account_id: UUID) -> None:
        """在后台预热首页介绍缓存，降低首页首开 LLM 命中概率。"""
        if not has_app_context():
            return

        if bool(current_app.config.get("TESTING", False)):
            return

        prewarm_flag = current_app.config.get("ASSISTANT_INTRO_PREWARM_ENABLED", True)
        if prewarm_flag is False:
            return

        flask_app = current_app._get_current_object()
        pending_key = str(account_id)
        with self._introduction_prewarm_lock:
            if pending_key in self._introduction_prewarm_pending:
                return
            self._introduction_prewarm_pending.add(pending_key)

        def _worker() -> None:
            try:
                # 统一走 app_session_scope：进入上下文 + 退出必归还 session。
                # 历史直接在 app_context 中跑 DB 而不 remove，导致线程退出后
                # 连接停在 idle in transaction（见 internal/lib/runtime_context.py）。
                from internal.lib.runtime_context import app_session_scope

                with app_session_scope():
                    account = self.get(Account, account_id)
                    if account is None:
                        return
                    # 预热是平台主动做的被动缓存填充（用户未点击发起）：不扣用户，
                    # 只写平台成本事件；显式点击仍走正常用户计费。
                    from internal.service.model_failover_context import (
                        TRIGGER_PLATFORM,
                        model_failover_scope,
                    )

                    with model_failover_scope(
                        account_id=None,
                        invoke_from="assistant_agent_intro_prewarm",
                        entrypoint="assistant_agent_intro_prewarm",
                        trigger_kind=TRIGGER_PLATFORM,
                        activity_kind="assistant_intro_prewarm",
                        activity_id=str(account_id),
                    ):
                        for _ in self.generate_introduction(account):
                            pass
            except Exception:
                logger.exception("首页助手介绍预热失败: account_id=%s", account_id)
            finally:
                with self._introduction_prewarm_lock:
                    self._introduction_prewarm_pending.discard(pending_key)

        Thread(target=_worker, daemon=True).start()

    @classmethod
    def _resolve_conversation_id(cls, conversation_id: str) -> UUID | None:
        """将会话id字符串解析成UUID，不存在时返回None"""
        normalized = str(conversation_id or "").strip()
        if not normalized:
            return None
        return UUID(normalized)

    def _resolve_assistant_agent_conversation(
        self,
        account: Account,
        conversation_id: UUID | None = None,
        sync_active: bool = False,
        allowed_invoke_from: set[str] | None = None,
        force_new: bool = False,
    ) -> Conversation:
        """解析并返回辅助Agent会话，必要时同步账号当前会话指针。

        ``allowed_invoke_from`` 是**允许集合**（默认只允许助手主会话
        ``assistant_agent``）。为什么要放开到 ``schedule``：定时任务执行产生的
        会话需要能被打开查看与继续对话（用户在聚合卡里点进某次执行），而这类
        会话的 ``invoke_from`` 是 ``schedule`` —— 此前用**全等**判定，导致
        `/assistant-agent/messages` 读不到、`/assistant-agent/chat` 也发不进去。

        ``sync_active`` 只对**助手主会话**生效：定时任务会话是"执行现场"，把它
        设为账号当前助手会话会让用户回到首页时落进定时会话里。
        """
        if conversation_id is None:
            return self._get_or_create_assistant_agent_conversation(
                account, force_new=force_new
            )

        allowed = allowed_invoke_from or {InvokeFrom.ASSISTANT_AGENT.value}
        conversation = self.get(Conversation, conversation_id)
        if (
            not conversation
            or conversation.created_by != account.id
            or conversation.is_deleted
            or conversation.invoke_from not in allowed
        ):
            raise NotFoundException(
                f"该{ASSISTANT_AGENT_DISPLAY_NAME}会话不存在或已被删除，请核实后重试"
            )

        if (
            sync_active
            and conversation.invoke_from == InvokeFrom.ASSISTANT_AGENT.value
            and account.assistant_agent_conversation_id != conversation.id
        ):
            self.update(account, assistant_agent_conversation_id=conversation.id)

        return conversation

    def _get_or_create_assistant_agent_conversation(
        self, account: Account, *, force_new: bool = False
    ) -> Conversation:
        """返回账号的辅助Agent会话；缺失时通过账号行锁串行创建。

        并发首次访问同一账号时会各自创建会话并写回同一行 account，
        直接依赖 UPDATE 互斥可能产生锁等待甚至超时。这里先对账号行加
        FOR UPDATE 锁，再检查指针，能保证同一账号只创建一个会话、指针不被覆盖。

        ``force_new`` 用于用户显式「新建会话」：忽略当前指针，强制创建新会话并
        更新指针，避免前端只是清了路由、消息却继续写进上一个会话。
        """
        if not isinstance(account, Account):
            # 非 ORM 账号对象（测试替身）：直接返回其挂载的助手会话
            return account.assistant_agent_conversation

        def _is_valid(candidate: Conversation | None) -> bool:
            return bool(
                candidate                and not candidate.is_deleted
                and candidate.created_by == account.id
                and candidate.invoke_from == InvokeFrom.ASSISTANT_AGENT.value
            )

        if not force_new and account.assistant_agent_conversation_id:
            existing = self.get(Conversation, account.assistant_agent_conversation_id)
            if _is_valid(existing):
                # B 方案：单会话用久了自动轮换（用户无感知，仍是同一条对话流）。
                rotated = self._maybe_rotate_conversation(account, existing)
                return rotated or existing

        with self.db.auto_commit():
            locked_account = (
                self.db.session.query(Account)
                .filter(Account.id == account.id)
                .with_for_update()
                .one_or_none()
            )
            target = locked_account or account
            if not force_new and target.assistant_agent_conversation_id:
                existing = self.get(Conversation, target.assistant_agent_conversation_id)
                if _is_valid(existing):
                    return existing

            # 手动「新对话」不交接上下文（尊重用户重新开始的预期），但保留
            # 上一会话指针，便于完整面板追溯。
            previous_conversation_id = (
                target.assistant_agent_conversation_id if force_new else None
            )
            assistant_agent_id = resolve_assistant_agent_app_id(self.db)
            conversation = Conversation(
                app_id=assistant_agent_id,
                name="New Conversation",
                invoke_from=InvokeFrom.ASSISTANT_AGENT.value,
                created_by=target.id,
                previous_conversation_id=previous_conversation_id,
            )
            self.db.session.add(conversation)
            self.db.session.flush()
            target.assistant_agent_conversation_id = conversation.id

        return conversation

    def _maybe_rotate_conversation(
        self, account: Account, conversation: Conversation
    ) -> Conversation | None:
        """自动轮换判定（B 方案）：只在解析助手会话时调用一次。

        阈值来自 admin ``global_control_config.context_budget``：
        ``rotation_enabled`` / ``rotation_max_turns`` / ``rotation_idle_hours``。
        """
        from internal.service.conversation_rotation import should_rotate_conversation
        from internal.service.global_control_config_service import (
            GlobalControlConfigService,
        )

        cfg = GlobalControlConfigService.get_context_budget()
        if not bool(cfg.get("rotation_enabled", True)):
            return None
        max_turns = int(cfg.get("rotation_max_turns") or 0)
        idle_hours = int(cfg.get("rotation_idle_hours") or 0)
        if not max_turns and not idle_hours:
            return None

        last_message_at = None
        if idle_hours:
            last_message_at = (
                self.db.session.query(func.max(Message.created_at))
                .filter(Message.conversation_id == conversation.id)
                .scalar()
            )
        if not should_rotate_conversation(
            message_seq=int(getattr(conversation, "message_seq", 0) or 0),
            last_message_at=last_message_at,
            now=datetime.now(UTC).replace(tzinfo=None),
            max_turns=max_turns,
            idle_hours=idle_hours,
        ):
            return None
        return self._rotate_conversation(account, conversation, cfg)

    def _rotate_conversation(
        self, account: Account, old_conversation: Conversation, cfg: dict
    ) -> Conversation:
        """创建新会话并交接：事实台账 / 最新段摘要 / 设备绑定 / 上一会话指针。

        旧会话保持原样（不删除、不归档），可继续在完整面板「最近对话」回看。
        """
        from internal.service.context_segment_service import ContextSegmentService
        from internal.service.conversation_rotation import build_handoff_summary

        handoff = build_handoff_summary(
            ContextSegmentService(db=self.db).latest_summary(old_conversation.id),
            max_chars=int(cfg.get("summary_max_chars") or 1600),
        )
        with self.db.auto_commit():
            locked_account = (
                self.db.session.query(Account)
                .filter(Account.id == account.id)
                .with_for_update()
                .one_or_none()
            )
            target = locked_account or account
            # 并发双检：另一个请求可能已轮换完成，直接复用其结果。
            current_id = target.assistant_agent_conversation_id
            if current_id and current_id != old_conversation.id:
                current = self.get(Conversation, current_id)
                if current is not None and not current.is_deleted:
                    return current

            assistant_agent_id = resolve_assistant_agent_app_id(self.db)
            conversation = Conversation(
                app_id=assistant_agent_id,
                name="New Conversation",
                invoke_from=InvokeFrom.ASSISTANT_AGENT.value,
                created_by=target.id,
                previous_conversation_id=old_conversation.id,
                handoff_summary=handoff,
                desktop_device_id=getattr(
                    old_conversation, "desktop_device_id", None
                ),
                fact_ledger=copy.deepcopy(
                    dict(getattr(old_conversation, "fact_ledger", None) or {})
                ),
            )
            self.db.session.add(conversation)
            self.db.session.flush()
            target.assistant_agent_conversation_id = conversation.id

        logger.info(
            "会话自动轮换完成 old=%s new=%s turns=%s handoff_chars=%s",
            old_conversation.id,
            conversation.id,
            getattr(old_conversation, "message_seq", 0),
            len(handoff),
        )
        return conversation

    @staticmethod
    def _req_text(value: Any) -> str:
        """读取请求字段文本：兼容 wtforms 字段对象（值在 .data）与纯字符串。"""
        raw = getattr(value, "data", value) if value is not None else ""
        return str(raw or "").strip()

    def _apply_conversation_device_binding(
        self,
        account: Account,
        conversation: Conversation,
        device_field: Any,
        *,
        client_type: str = "",
        query: str = "",
    ) -> str:
        """应用请求中的设备绑定变更，返回本会话生效的 device_id（可能为空串）。

        - device_field 缺省/None：不改动，返回会话现有绑定；
        - 显式空串：解绑（回到「默认设备 > 最近在线」的自动解析）；
        - 非空：校验设备属于该账号且未解绑后写入会话绑定；校验失败抛 NotFoundException
          （宁可直接失败，也不静默落到别的设备执行——「指定设备」语义必须显式）。
        """
        raw = getattr(device_field, "data", device_field) if device_field is not None else None
        current = str(getattr(conversation, "desktop_device_id", "") or "")
        if raw is None:
            # 默认执行位置（2026-11-21 用户要求「桌面端默认本机、Web 默认云端、小钰自己切」）：
            # 只在**会话尚未绑定**时决策，已绑定会话续聊不漂移；显式传参永远优先。
            # 优先级：桌面客户端 → 本机；任务意图需要本机能力（渲染/出片/屏幕/文件夹…）
            # → 本机；其余 → 云端（不借用用户电脑）。
            if not current:
                auto_device = self._default_device_for_turn(
                    account, conversation, client_type=client_type, query=query
                )
                if auto_device:
                    self.update(conversation, desktop_device_id=auto_device)
                    logger.info(
                        "自动绑定执行位置为本机 conversation=%s device=%s",
                        getattr(conversation, "id", None),
                        auto_device,
                    )
                    return auto_device
            return current
        requested = str(raw).strip()
        if requested == current:
            return current
        if not requested:
            self.update(conversation, desktop_device_id=None)
            return ""
        from internal.service.desktop_device_service import DesktopDeviceService

        if not DesktopDeviceService(db=self.db).device_bindable(account.id, requested):
            raise NotFoundException("指定的设备不存在或已解绑，请在设备列表中选择其他设备后重试")
        self.update(conversation, desktop_device_id=requested)
        return requested

    # 任务意图里「必须在用户电脑上做」的信号：出现即把小钰自动切到本机
    # （用户明确要求「不用用户自己切」）。桌面端本身默认本机，这里是给 Web /
    # 其他入口的兜底。宁可少匹配（漏了仍可让用户选），也不要把普通问答拉到本机。
    _LOCAL_INTENT_MARKERS = (
        "本机", "我的电脑", "我的设备", "我电脑", "本地文件", "桌面端", "我的桌面",
        "屏幕", "截图", "录屏", "剪贴板", "进程", "回收站", "清理磁盘", "磁盘", "C 盘", "C盘",
        "渲染", "出片", "成片", "剪片", "剪辑", "导出视频", "安装包", "注册表", "开机启动",
        "打开文件夹", "我的文件夹", "本机浏览器", "打开浏览器", "扫码登录",
    )

    def _default_device_for_turn(
        self,
        account: Account,
        conversation: Conversation,
        *,
        client_type: str = "",
        query: str = "",
    ) -> str:
        """按「客户端类型 + 任务意图」决定本轮是否默认走本机；返回 device_id 或空串。"""
        from internal.model.desktop_device import DesktopDevice

        # a) 桌面客户端 → 默认本机（用户装了客户端就是要用它跑）
        desktop_client = str(client_type or "").strip().lower() == "desktop"

        # b) 任务意图需要本机能力
        query_text = str(query or "") or str(getattr(conversation, "name", "") or "")
        needs_local = any(
            marker in query_text for marker in self._LOCAL_INTENT_MARKERS
        )
        if not desktop_client and not needs_local:
            return ""

        device = (
            self.db.session.query(DesktopDevice)
            .filter(
                DesktopDevice.account_id == account.id,
                DesktopDevice.status == "online",
                DesktopDevice.bridge_origin != "",
            )
            .order_by(DesktopDevice.last_seen_at.desc())
            .first()
        )
        return str(device.device_id) if device is not None else ""

    def get_capabilities(self) -> dict[str, Any]:
        """返回辅助 Agent 当前可用能力。"""
        if self.language_model_service is None:
            return {
                "requested_model": {},
                "effective_model": {},
                "features": [ModelFeature.TOOL_CALL.value, ModelFeature.AGENT_THOUGHT.value],
                "requested_features": [ModelFeature.TOOL_CALL.value, ModelFeature.AGENT_THOUGHT.value],
                "image_input": {
                    "enabled": False,
                    "via_fallback": False,
                    "policy": LanguageModelService.IMAGE_REQUEST_POLICY_STRICT,
                    "requested_model_supports": False,
                    "effective_model_supports": False,
                    "fallback_model": None,
                    "fallback_model_supports": False,
                    "reason_code": "IMAGE_INPUT_UNSUPPORTED",
                    "message": "当前辅助 Agent 不支持图片输入",
                },
                "image_output": {
                    "enabled": True,
                    "reason_code": "IMAGE_OUTPUT_SUPPORTED",
                },
                "artifact_output": {
                    "enabled": True,
                    "reason_code": "ARTIFACT_OUTPUT_SUPPORTED",
                },
            }
        return self.language_model_service.describe_runtime_capabilities(
            self.language_model_service.get_assistant_agent_model_config(),
            entrypoint=LanguageModelService.ENTRYPOINT_ASSISTANT_AGENT,
        )

    def _stream_insufficient_balance(self, text: str = ""):
        """余额不足时返回提示事件。

        字段契约：`event: error` 的前端消费字段是 **`observation`**（与
        `ChatRunService.error_frame` 一致）。历史上这里只给 `message`/`error`，
        前端 `message.answer = data.observation ?? ''` 取到空串 → 零余额用户
        界面卡在「小钰正在思考」（2026-11-20 新号实测）。现补 `observation`
        并保留原字段（run 状态机用 `mechanism.error` 判 failed）。
        """
        import json
        message_text = str(text or "").strip() or "账户余额不足，无法执行此任务"
        payload = {
            "event": "error",
            "observation": message_text,
            "message": message_text,
            # run 状态机读取 observation/error 判定 failed；只给 message 会被当成
            # 正常完成（2026-11-14 实测：0 算力拦截后 run 仍显示 completed）。
            "error": message_text,
            "error_code": "insufficient_balance",
        }
        yield f"event: error\ndata:{json.dumps(payload, ensure_ascii=False)}\n\n"

    def _stream_reject_or_confirm(self, routing_decision, *, message_id="", conversation_id="", thoughts_out=None):
        """reject_or_confirm：输出拒绝原因或澄清问题，并**终止执行**（不再落到单智能体）。

        历史缺陷：该分支仅打印 warning 后仍继续执行，等于指挥官拒绝/需澄清的决策不生效。
        现在若是指挥官要求澄清（clarification_question），除了正文，还会补一条
        结构化 ``user_action.type=clarify`` 进度，前端渲染成可回复的提问卡。
        """
        import json
        import uuid

        from internal.core.agent.entities.queue_entity import AgentThought, QueueEvent
        from internal.core.agent.user_progress import build_tool_progress_thought

        summary = (routing_decision or {}).get("task_plan_summary") or {}
        question = str(summary.get("clarification_question") or "").strip()
        if question:
            try:
                from internal.service.clarification_context_service import (
                    ClarificationContextService,
                )

                ClarificationContextService.remember(conversation_id, question)
            except Exception:
                logger.warning("记录澄清上下文失败（不阻断对话）", exc_info=True)
        text = (
            question
            or summary.get("reject_reason")
            or (routing_decision or {}).get("reason")
            or "该请求需要你确认或补充信息后才能执行，请调整后重试。"
        )
        payload = {
            "answer": text,
            "thought": "",
            "id": str(message_id or ""),
            "conversation_id": str(conversation_id or ""),
            "message_id": str(message_id or ""),
        }
        yield f"event: {QueueEvent.AGENT_MESSAGE.value}\ndata:{json.dumps(payload, ensure_ascii=False)}\n\n"

        if question and message_id:
            ask_thought = build_tool_progress_thought(
                task_id=message_id,
                event_id=uuid.uuid4(),
                tool_name="request_clarification",
                tool=None,
                status="success",
                user_action={
                    "type": "clarify",
                    "question": question,
                    "options": [],
                    "allow_free_text": True,
                },
                display={"summary": "等待用户补充信息"},
            )
            progress_payload = {
                "id": str(ask_thought.id),
                "task_id": str(ask_thought.task_id),
                "event": QueueEvent.AGENT_PROGRESS.value,
                "thought": "",
                "observation": "",
                "tool": "",
                "tool_input": ask_thought.tool_input or {},
                "answer": "",
                "conversation_id": str(conversation_id or ""),
                "message_id": str(message_id or ""),
                "latency": 0,
                "total_token_count": 0,
            }
            yield (
                f"event: {QueueEvent.AGENT_PROGRESS.value}\n"
                f"data:{json.dumps(progress_payload, ensure_ascii=False)}\n\n"
            )
            if thoughts_out is not None:
                thoughts_out.extend([
                    AgentThought(
                        id=message_id,
                        task_id=message_id,
                        event=QueueEvent.AGENT_MESSAGE,
                        thought="assistant_agent",
                        observation=text,
                        answer=text,
                        latency=0,
                        total_token_count=0,
                    ),
                    ask_thought,
                ])

    @classmethod
    def _is_stop_requested(
        cls,
        task_id: UUID,
        cancel_token: CancelToken | None = None,
    ) -> bool:
        """检查任务是否收到停止请求（内存 token 优先，Redis 停止标志兜底跨进程）。

        单一入口：直答流、后续需要细粒度中断流的执行路径都走这里，避免各处
        各写一套「查 token / 查 Redis」的判断。
        """
        if cancel_token is not None and cancel_token.is_cancelled():
            return True
        try:
            from app.http.module import injector
            from internal.core.agent.agents.agent_queue_manager import (
                AgentQueueManager,
            )

            redis = injector.get(Redis)
            return bool(
                redis.get(
                    AgentQueueManager.generate_task_stopped_cache_key(task_id)
                )
            )
        except Exception:
            # 停止检查是尽力而为：Redis 不可用时不能反过来打断正常生成。
            return False

    @staticmethod
    def _extract_frame_answer(frame: str) -> str:
        """从 agent_message SSE 帧中提取增量 answer（用于实时累加已生成片段）。"""
        if not frame.startswith(f"event: {QueueEvent.AGENT_MESSAGE.value}"):
            return ""
        try:
            payload = json.loads(frame.split("data:", 1)[1].strip())
            return str(payload.get("answer") or "")
        except Exception:
            return ""

    @staticmethod
    def _stream_start_frame(message, conversation) -> str:
        """流开始帧（chat 入口统一发出的唯一构造入口）。

        只下发本轮停止句柄（task_id = message.id），不承载正文或进度：前端拿到后
        静默消费（队列事件 ``agent_start``），据此在**生成中途**即可点击「停止」
        调 ``POST /assistant-agent/chat/<task_id>/stop``。

        历史缺陷：直答流首个带 id 的帧是生成完成后才发出的 ``agent_message``，
        生成全程前端没有 task_id，停止按钮恒为空操作。

        必须在路由决策**之前**发出：指挥官的 LLM 路由本身就要数秒（实测 ~8s），
        若放在各执行路径内部，前端在这段时间仍拿不到停止句柄。
        """
        payload = {
            "event": QueueEvent.AGENT_START.value,
            "id": str(message.id),
            "message_id": str(message.id),
            "task_id": str(message.id),
            "conversation_id": str(conversation.id),
        }
        return (
            f"event: {QueueEvent.AGENT_START.value}\n"
            f"data:{json.dumps(payload, ensure_ascii=False)}\n\n"
        )

    def _stream_direct_answer(self, req, account, conversation, message, routing_decision=None, _chat_started_at: float = 0, llm=None, tools=None, user_memory_text: str = "", user_goals_text: str = "", turn_context_sections: list | None = None, invoke_from: str = "", cancel_token: CancelToken | None = None, history: list | None = None, distant_summary: str = "", attachment_text: str = "", attachment_document_names: list[str] | None = None):
        """direct_answer 路径：真流式 LLM 调用，逐 token yield SSE 事件。

        如果指挥官已给出 direct_answer 内容（routing_decision.task_plan_summary.direct_answer），
        直接使用（答案已完整，用优化参数分块发送）；否则走 DirectAnswerExecutor.stream()
        真 LLM 流式调用，LLM 生成时即可逐 token yield，前端实时渲染。

        Args:
            llm: 外层 chat() 已解析好的 LLM 实例（tier=3，与主路径一致）。
                传入时 DirectAnswerExecutor 直接使用，避免独立解析到不可用模型。
                未传入时 DirectAnswerExecutor 走 get_feature_model() 自行解析（向后兼容）。
            tools: 知识库检索等工具（BaseTool 列表），direct_answer 阶段也能检索系统知识库。
            user_memory_text: 外层召回的长期记忆文本，拼进用户消息使简单问答不失忆。
            history: ContextOrchestrator 产出的会话历史（近期原文）。直答与工具路径
                必须消费同一份上下文：缺乏历史的直答会把「上一轮你列出的文件」答成
                「没拿到上一轮内容」（2026-11-14 实测）。
            distant_summary: ContextOrchestrator 产出的远期摘要；长会话压缩后直答同样需要。
            cancel_token: 用户点击「停止」时由 stop_chat 取消；流式循环逐帧检查，
                命中后立即停止继续输出（已生成片段保留并落库）。
        """
        from internal.entity.billing_metering_entity import BillingEventType
        from internal.service.billing_metering_service import BillingUsageAggregator
        from internal.service.billing_reconciliation_service import BillingReconciliationService
        from internal.service.executors.direct_answer_executor import DirectAnswerExecutor
        from internal.service.system_prompt_library_service import SystemPromptLibraryService
        from internal.core.billing.pricing_engine import PricingEngine
        from internal.core.agent.failure_utils import decorate_failure_frame
        import time

        # 首次使用时把硬编码提示词 seed 到系统提示词库（幂等，管理员编辑不会被覆盖）
        try:
            SystemPromptLibraryService().ensure_seed_prompts()
        except Exception:
            logger.warning("系统提示词库 seed 失败，回退内置默认提示词", exc_info=True)

        # 直接回答模式经聚合器 final() 唯一计费点（其 collected_thoughts 的
        # total_token_count 恒为 0，消息路径不会重复扣费）：
        # feature_key 用 billable=true 的 direct_answer（assistant_agent 为系统承担，
        # 若不改用 direct_answer，该模式永远不扣费）
        billing_aggregator = BillingUsageAggregator(
            task_id=str(message.id),
            message_id=message.id,
            pricing_engine=PricingEngine(),
            feature_key="direct_answer",
        )
        reconciliation_service = BillingReconciliationService()
        billing_started = billing_aggregator.started()
        yield f"event: {BillingEventType.STARTED.value}\ndata:{json.dumps(billing_started.to_sse())}\n\n"

        # 指挥官 direct_answer 预生成内容不再直接分块发送：
        # 为获得推理过程（reasoning_content）流式显示，统一走 DirectAnswerExecutor.stream()
        # 真实 LLM 流式调用（conductor 预生成答案会被丢弃，避免"丢个答案"现象）

        final_answer = ""
        fallback_msg = ""
        executor = None
        stopped = False
        token_usage = None
        try:
            # 可观测性：直答路径必须消费与工具路径同一份上下文。条数为 0 说明
            # 历史确实为空（首轮），而不是被某层静默丢弃。
            logger.info(
                "direct_answer 上下文注入：history=%d 条，distant_summary=%d 字",
                len(history or []),
                len(distant_summary or ""),
            )
            from internal.core.agent.conversation_profiles import (
                entry_kind_for_invoke_from,
            )

            executor = DirectAnswerExecutor(
                language_model_service=self.language_model_service,
                credit_service=self.credit_service,
                account_id=account.id,
                llm=llm,
                tools=tools or [],
                system_prompt_override=self._build_assistant_system_prompt(routing_decision),
                user_memory_text=user_memory_text,
                user_goals_text=user_goals_text,
                turn_context_entry_kind=entry_kind_for_invoke_from(
                    invoke_from or "assistant_agent"
                ),
                turn_context_sections=turn_context_sections,
                image_urls=req.image_urls.data,
                history=history or [],
                distant_summary=distant_summary,
                # 非图片附件（音频/视频/文档）经视觉模型转成的文字块：
                # 拼在用户问题前，模型据此回答（此前音频/视频只写记忆、本轮读不到）
                attachment_text=attachment_text,
            )
            # 真流式改造：逐帧转发 executor.stream()，LLM 生成时即可逐 token yield
            # 绕过 coordinator.execute() 的同步收集，避免"等完整答案再假分块"的延迟
            # stream() 只负责 token 流（AGENT_MESSAGE），计费/AGENT_END 由本外层统一管理
            # 同时 stream() 会逐 chunk 提取推理过程（reasoning_content），
            # 从 LLM 开始思考时即流式发送 agent_thought 事件，思考框实时显示推理内容
            #
            # 停止生成：历史缺陷是只改 DB status，直答流仍会把整篇长文生成完。
            # 现在每帧检查 stop 信号（内存 token 每帧查；Redis 标志 0.2s 节流查），
            # 命中后关闭上游生成器，已 yield 的片段保留。
            stream = executor.stream(
                query=getattr(req, "agent_query", req.query.data),
                conversation_id=str(conversation.id),
                message_id=str(message.id),
            )
            partial_answer = ""
            last_stop_check = time.monotonic()
            # 直答路径的过程帧此前**从不落库**：executor 的 emitted_thoughts 不记录
            # AGENT_MESSAGE，而这里的循环又只累 answer，于是 _persist_assistant_thoughts
            # 拿到空列表，最终用「answer 合成唯一一条伪 thought」兜底——刷新后过程卡、
            # 工具卡、产物画廊全部消失（2026-12-04 AB 实测：同一轮 90+ 帧，落库 1 条）。
            # 这里复用 SSE 帧收集器，把过程帧与 answer 一起带回持久化链路。
            _direct_collected_thoughts: list = []
            try:
                for frame in stream:
                    now = time.monotonic()
                    if cancel_token is not None and cancel_token.is_cancelled():
                        stopped = True
                    elif now - last_stop_check >= 0.2:
                        last_stop_check = now
                        stopped = self._is_stop_requested(message.id)
                    if stopped:
                        break
                    # 先收集过程帧再改写帧内容：收集器只挑 event，与文案脱敏无关；
                    # 放在 yield 之前保证「客户端断连也不影响已产生的过程落库」。
                    try:
                        self._collect_thought_from_frame(frame, _direct_collected_thoughts)
                    except Exception:
                        logger.debug("直答过程帧收集失败（忽略）", exc_info=True)
                    partial_answer += self._extract_frame_answer(frame)
                    if frame.startswith("event: error") or frame.startswith("event: timeout"):
                        # 直答执行器把 str(exception) 直接放进 observation：这里统一
                        # 脱敏为中文 + error_code，原始异常只写日志。
                        frame = decorate_failure_frame(
                            frame,
                            error_code="direct_answer_failed",
                            replace_observation=True,
                        )
                    yield frame
            finally:
                if stopped:
                    close_stream = getattr(stream, "close", None)
                    if callable(close_stream):
                        try:
                            close_stream()
                        except Exception:
                            logger.warning(
                                "关闭 direct_answer 流失败（忽略）", exc_info=True
                            )

            if stopped:
                # 已生成片段保留：外层 finally 会把它写入 Message.answer。
                final_answer = partial_answer
                token_usage = None
                logger.info(
                    "direct_answer 已按停止请求中断: message_id=%s partial_chars=%d",
                    message.id,
                    len(partial_answer),
                )
            else:
                # 流结束后从 executor 实例属性读取完整 answer 和 token_usage
                final_answer = executor.last_answer or partial_answer
                token_usage = executor.last_token_usage

            # 把过程帧交给外层持久化：外层 direct_answer 分支读的正是
            # message._collected_thoughts。executor 自身记录的过程（推理链/工具/澄清）
            # 本来就是 dict，持久化层既接受 dict 也接受 AgentThought 对象，这里按 id
            # 去重拼在一起即可（同一事件可能既被 executor 记录、也出现在 SSE 帧里）。
            try:
                executor_thoughts = list(getattr(executor, "collected_thoughts", None) or [])
                seen_ids = {
                    str(item.get("id") or item.get("task_id") or "")
                    for item in executor_thoughts
                    if isinstance(item, dict)
                }
                extra_frames = [
                    thought
                    for thought in _direct_collected_thoughts
                    if str(getattr(thought, "id", "") or "") not in seen_ids
                ]
                combined = executor_thoughts + extra_frames
                if combined:
                    message._collected_thoughts = combined
            except Exception:
                logger.warning("直答过程汇总失败（不阻断回答）", exc_info=True)

            if token_usage:
                # model_id 取 executor 返回的模型标识（token_usage/model 字段或 LLM 实例），
                # 缺乏模型标识时传空串让定价引擎走全局汇率兜底
                model_id = str(
                    token_usage.get("model")
                    or getattr(llm, "model_name", "")
                    or getattr(llm, "model", "")
                    or ""
                )
                moment = datetime.now(UTC)
                billing_delta = billing_aggregator.model_tokens(
                    "direct_answer",
                    model_id=model_id,
                    input_tokens=token_usage.get("prompt_tokens", 0),
                    output_tokens=token_usage.get("completion_tokens", 0),
                    reason="direct_answer_llm_invoke",
                    moment=moment,
                )
                yield f"event: {BillingEventType.DELTA.value}\ndata:{json.dumps(billing_delta.to_sse())}\n\n"

            if not final_answer and not stopped:
                # LLM 调用失败或返回空回答时，发送兜底 AGENT_MESSAGE
                # 避免用户看到空响应（用户主动停止时不追加兜底文本）
                fallback_msg = "未获得有效回答，请稍后重试或换种方式提问。"
                logger.warning("direct_answer 路径未获得有效回答")
                yield f"event: {QueueEvent.AGENT_MESSAGE.value}\ndata:{json.dumps({'answer': fallback_msg, 'id': str(message.id), 'conversation_id': str(conversation.id), 'message_id': str(message.id)}, ensure_ascii=False)}\n\n"

            # 停止后只保留「计费收尾 + AGENT_END」，不再写记忆/追加正文。
            billing_summary = billing_aggregator.summary()
            yield f"event: {BillingEventType.SUMMARY.value}\ndata:{json.dumps(billing_summary.to_sse())}\n\n"

            # 外层 aggregator 在 final() 时根据累计的 total_tokens 触发实际扣费（问题6修复）
            billing_aggregator.credit_service = self.credit_service
            billing_aggregator.account_id = account.id
            billing_final = billing_aggregator.final(reconciliation_service=reconciliation_service)
            yield f"event: {BillingEventType.FINAL.value}\ndata:{json.dumps(billing_final.to_sse())}\n\n"

            # 发送 AGENT_END 事件，让前端能识别流结束，携带真实总耗时
            _total_latency = round(time.perf_counter() - _chat_started_at, 3) if _chat_started_at else 0
            yield f"event: {QueueEvent.AGENT_END.value}\ndata:{json.dumps({'id': str(message.id), 'conversation_id': str(conversation.id), 'message_id': str(message.id), 'latency': _total_latency}, ensure_ascii=False)}\n\n"

            # 对话后写入记忆（同步降级，不影响主流程；用户停止时不写，避免把半截回答当事实）
            if not stopped:
                answer_to_persist = final_answer or fallback_msg
                yield from self._write_memory_from_conversation(
                    account, req.query.data, answer_to_persist, conversation.id, invoke_from,
                    str(message.id),
                    image_urls=list(
                        getattr(getattr(req, "image_urls", None), "data", []) or []
                    ),
                    audio_urls=list(
                        getattr(getattr(req, "audio_urls", None), "data", []) or []
                    ),
                    video_urls=list(
                        getattr(getattr(req, "video_urls", None), "data", []) or []
                    ),
                    document_names=list(attachment_document_names or []),
                )
        except Exception:
            logger.warning("direct_answer 真流式执行失败", exc_info=True)
            billing_cancelled = billing_aggregator.cancelled(pending_phases=["直接回答"])
            yield f"event: {BillingEventType.CANCELLED.value}\ndata:{json.dumps(billing_cancelled.to_sse())}\n\n"
            yield f"event: {QueueEvent.AGENT_MESSAGE.value}\ndata:{json.dumps({'answer': '直接回答遇到问题，请稍后重试。', 'id': str(message.id), 'conversation_id': str(conversation.id), 'message_id': str(message.id)}, ensure_ascii=False)}\n\n"
        finally:
            # 无论正常完成、异常、还是 GeneratorExit（用户关闭页面），都持久化已收集的 answer 和 latency
            answer_to_persist = final_answer or fallback_msg
            if answer_to_persist:
                try:
                    msg = self.get(Message, message.id)
                    if msg is not None:
                        _persist_latency = round(time.perf_counter() - _chat_started_at, 3) if _chat_started_at else 0
                        self.update(msg, answer=answer_to_persist, latency=_persist_latency)
                except Exception:
                    logger.warning("持久化 direct_answer 到 Message.answer 失败（finally）", exc_info=True)
            # 正常/异常/断开都注销停止 token，避免 _active_cancel_tokens 累积
            try:
                self._cancel_active_token(message.id)
            except Exception:
                logger.warning("注销 direct_answer 停止 token 失败（忽略）", exc_info=True)
            # 停止轮不写长期记忆摘要（半截回答；且摘要 LLM 调用会拖慢 SSE 收尾）
            try:
                message._user_stopped = stopped
            except Exception:
                pass
            # 将 executor 收集的 AgentThought（推理链等）挂到 message 上，
            # 供外层 _persist_assistant_thoughts 持久化，避免 reload 时思考内容丢失
            if executor is not None and executor.collected_thoughts:
                try:
                    message._collected_thoughts = executor.collected_thoughts
                except Exception:
                    logger.warning("挂载 direct_answer collected_thoughts 到 message 失败（finally）", exc_info=True)

    def _build_plan_repairer(self):
        """构造执行失败后的计划修复器，失败时交给 Conductor 重新规划。

        Conductor 是唯一决策引擎；只要注入了 conductor 且总路由开关
        `ENABLE_ORCHESTRATOR` 开启就启用（与主路由同一门控）。
        """
        if self.conductor_service is None:
            return None
        if (
            self.orchestration_feature_flag_service is not None
            and not self.orchestration_feature_flag_service.is_enabled("ENABLE_ORCHESTRATOR")
        ):
            return None

        def _repair(original_query: str, failures: list[dict]):
            try:
                repaired = self.conductor_service.repair_plan(
                    original_query,
                    failures,
                )
                task_plan = self.conductor_service.to_task_plan(
                    repaired,
                    original_query,
                )
                return task_plan if task_plan.items else None
            except Exception:
                logger.warning("Conductor replan 失败，保留原结果", exc_info=True)
                return None

        return _repair

    def _persist_stopped_answer_fallback(self, message) -> None:
        """停止轮没有任何正文时，补一条用户可读的打断标记。

        只在**显式停止**（Redis 停止标记命中）且 answer 仍为空时写入：
        - 正常结束：不写；
        - 客户端断开（任务化后订阅断开不影响执行）：不写；
        - 有正文：保留正文，不覆盖。
        """
        try:
            if not self._is_stop_requested(message.id):
                return
            msg = self.get(Message, message.id)
            if msg is None or (msg.answer or "").strip():
                return
            self.update(
                msg,
                answer=_INTERRUPTED_ANSWER_MARKER,
                status=MessageStatus.STOP.value,
            )
        except Exception:
            logger.warning(
                "持久化停止标记失败（不影响主流程）: message_id=%s",
                getattr(message, "id", ""),
                exc_info=True,
            )

    def _stream_single_agent(
        self, req, account, conversation, message, routing_decision, llm, tools, history, reasoning_effort,
        distant_summary="", user_memory_text="", user_goals_text="", turn_context_sections: list | None = None, invoke_from: str | None = None,
        cancel_token: CancelToken | None = None,
        checkpoint_thread_id: str = "",
        pre_authorized_tools: list[str] | None = None,
        tool_context: dict[str, str] | None = None,
        execution_target: ExecutionTarget | None = None,
        soft_deadline: float = 0.0,
        resume: bool = False,
        attachment_text: str = "",
        attachment_document_names: list[str] | None = None,
    ):
        """单 Agent 执行路径：经 ExecutionCoordinatorService 编排。"""
        from internal.entity.billing_metering_entity import BillingEventType
        from internal.service.billing_metering_service import BillingUsageAggregator
        from internal.service.billing_reconciliation_service import BillingReconciliationService
        from internal.service.executors.single_agent_executor import SingleAgentExecutor
        from internal.entity.orchestrator_entity import ExecutionMode
        from internal.core.billing.pricing_engine import PricingEngine

        billing_aggregator = BillingUsageAggregator(
            task_id=str(message.id),
            message_id=message.id,
            pricing_engine=PricingEngine(),
        )
        reconciliation_service = BillingReconciliationService()
        billing_started = billing_aggregator.started()
        yield f"event: {BillingEventType.STARTED.value}\ndata:{json.dumps(billing_started.to_sse())}\n\n"

        collected_answer = ""
        executor = None  # 确保初始化，finally 能安全访问
        agent_name = "default_agent"
        try:
            # 最高强度档才启用结构化执行器（DeepThinkingAgent），其余档走普通 Agent；
            # 思考强度本身由 AgentConfig.reasoning_effort 控制，不再作为执行模式。
            from internal.service.language_model_service import apply_reasoning_effort

            apply_reasoning_effort(llm, reasoning_effort)
            agent_class = (
                A2ADeepThinkingAgent if reasoning_effort == "max" else FunctionCallAgent
            )
            agent_name = str(getattr(agent_class, "name", "") or "default_agent")
            agent_config_kwargs = dict(
                user_id=account.id,
                invoke_from=invoke_from or InvokeFrom.ASSISTANT_AGENT.value,
                max_iteration_count=resolve_agent_max_iterations(),
                preset_prompt=self._build_assistant_system_prompt(
                    routing_decision,
                    include_subagents=(
                        str(invoke_from or "") != InvokeFrom.SCHEDULE.value
                    ),
                ),
                enable_long_term_memory=True,
                reasoning_effort=reasoning_effort,
                runtime_flask_app=current_app._get_current_object(),
                language_model_service=self.language_model_service,
                tools=tools,
                tool_policy=resolve_tool_policy(self.db),
                # 审批挂起-复活（阶段 2）上下文：会话/消息定位 + 预授权工具
                conversation_id=conversation.id,
                message_id=message.id,
                pre_authorized_tools=list(pre_authorized_tools or []),
                # 停止令牌：LLM 流式节点逐 chunk 检查，命中即结束生成（用户点「停止」）
                cancel_token=cancel_token,
                # 执行目标：云端会话禁止工具层隐式挑默认设备；设备会话只走指定设备
                execution_target=execution_target,
                # 软时间预算：到点提示模型收尾，不打断执行（硬截止由看门狗负责）
                soft_deadline=soft_deadline,
            )
            # 进程级 checkpoint：调用方（如定时任务/后台执行）传入稳定 thread_id
            # 时启用 LangGraph checkpoint 持久化，崩溃后同 thread 续跑
            checkpoint_thread_id = (checkpoint_thread_id or "").strip()
            if checkpoint_thread_id:
                agent_config_kwargs["enable_checkpoint"] = True
                agent_config_kwargs["checkpoint_thread_id"] = checkpoint_thread_id
            agent_config = AgentConfig(**agent_config_kwargs)
            execution_mode = (
                routing_decision.get("execution_mode")
                if routing_decision
                else ExecutionMode.SINGLE_AGENT.value
            )
            executor = SingleAgentExecutor(
                agent_class=agent_class,
                agent_config=agent_config,
                tools=tools,
                llm=llm,
                history=history or [],
                query=getattr(req, "agent_query", req.query.data),
                image_urls=req.image_urls.data,
                # 附件文字块：与直答路径同源，让 Agent 模式也能读到附件内容
                attachment_text=attachment_text,
                long_term_memory=distant_summary,
                user_memory=user_memory_text,
                user_goals=user_goals_text,
                turn_context_sections=turn_context_sections or [],
                subtask_registry=self.subtask_registry_service,
                cancel_token=cancel_token,
                plan_repairer=self._build_plan_repairer(),
                extra_tool_provider=self._build_extra_tool_provider(
                    account=account,
                    message_id=str(message.id),
                    tool_context=tool_context,
                    execution_target=execution_target,
                ),
                resume=resume,
            )
            billing_delta_prefix = f"event: {BillingEventType.DELTA.value}"
            # SSE 帧收集的思考（落库兜底，finally 与 emitter 收集合并去重）
            sse_collected_thoughts: list = []
            # 子代理宿主上下文（2026-11-24 子代理掌控）：spawn_subagent 等工具只读这里，
            # 不自行装配 agent_class/llm/工具，避免第二套执行语义；与
            # execution_target_context 同模式，模型输入无法伪造。
            from internal.core.agent.subagent_context import SubagentHostContext

            try:
                _subagent_host = SubagentHostContext(
                    account_id=str(account.id),
                    conversation_id=str(conversation.id),
                    message_id=str(message.id),
                    # 名册按会话聚合：同一会话内 24h 派发的子代理（前端按会话查）
                    parent_run_id=str(conversation.id),
                    agent_class=agent_class,
                    agent_config=agent_config,
                    llm_resolver=lambda _item: llm,
                    tool_resolver=self._build_subtask_tool_resolver(
                        account=account,
                        message_id=str(message.id),
                        base_tools=tools,
                        execution_target=execution_target,
                    ),
                    # 子代理进度事件经执行器注入本轮实时 SSE（前端子代理卡）；
                    # 原始子代理 thought 不直接转发，避免串台成主步骤
                    event_emitter=executor.push_external_thought,
                    identity_resolver=self._build_subagent_identity_resolver(
                        account=account, execution_target=execution_target
                    ),
                    invoke_from=str(invoke_from or ""),
                    reasoning_effort=str(reasoning_effort or ""),
                    execution_target=execution_target,
                    long_term_memory=distant_summary,
                    user_memory=user_memory_text,
                    user_goals=user_goals_text,
                    turn_context_sections=turn_context_sections or [],
                    # 子代理 prompt 自包含：不继承主对话历史，避免串味/挤占上下文
                    history=[],
                    cancel_token=cancel_token,
                )
                # 随 AgentConfig 进入 Agent 执行线程；工具执行节点会 set 到
                # ContextVar（ContextVar 不跨线程继承，直接在主线程 set 无效）。
                try:
                    agent_config.subagent_host = _subagent_host
                except Exception:
                    object.__setattr__(agent_config, "subagent_host", _subagent_host)
            except Exception:
                logger.warning("注入子代理宿主上下文失败（派单能力不可用）", exc_info=True)
            executor_stream = executor.execute(
                query=getattr(req, "agent_query", req.query.data),
                conversation=conversation,
                message=message,
                execution_mode=execution_mode,
                routing_decision=routing_decision,
            )
            # 停止兜底（用户可见层）：即使执行器内部收尾偶发阻塞，SSE 也必须在
            # 停止后立刻收口——命中停止即断流并关闭执行器生成器，与直答路径同语义。
            stopped = False
            last_stop_check = time.monotonic()
            for chunk in executor_stream:
                now = time.monotonic()
                if cancel_token is not None and cancel_token.is_cancelled():
                    stopped = True
                elif now - last_stop_check >= 0.2:
                    last_stop_check = now
                    stopped = self._is_stop_requested(message.id)
                if stopped:
                    logger.info(
                        "智能体流已按停止请求中断: message_id=%s", message.id
                    )
                    break
                # 落库兜底：SSE 帧里的思考/进度事件同步收集（与展示同源），
                # 避免 executor emitter 漏收时刷新/换端看不到进度卡
                self._collect_thought_from_frame(chunk, sse_collected_thoughts)
                if chunk.startswith(f"event: {QueueEvent.AGENT_MESSAGE.value}"):
                    try:
                        data_part = chunk.split("data:", 1)[1].strip()
                        payload = json.loads(data_part)
                        # 累加流式 chunk（覆盖会导致只保留最后一个 chunk）
                        chunk_answer = payload.get("answer", "")
                        if chunk_answer:
                            collected_answer = collected_answer + chunk_answer if collected_answer else chunk_answer
                    except Exception:
                        pass
                # 截获 executor 发出的 billing delta 事件，累计到外层 aggregator，
                # 并用外层按真实模型价计算的 delta 替换 1:1 展示值下发给前端（B5）。
                if chunk.startswith(billing_delta_prefix):
                    try:
                        data_part = chunk.split("data:", 1)[1].strip()
                        payload = json.loads(data_part)
                        meta = payload.get("metadata") or {}
                        in_tok = int(meta.get("input_tokens", 0) or 0)
                        out_tok = int(meta.get("output_tokens", 0) or 0)
                        cached_tok = int(meta.get("cached_input_tokens", 0) or 0)
                        if in_tok or out_tok:
                            # model_id 取 executor 返回的模型标识（billing 元数据），
                            # 缺乏模型标识时传空串让定价引擎走全局汇率兜底
                            model_id = str(
                                meta.get("model_id")
                                or meta.get("model")
                                or getattr(llm, "model_name", "")
                                or getattr(llm, "model", "")
                                or ""
                            )
                            moment = datetime.now(UTC)
                            real_delta = billing_aggregator.model_tokens(
                                "single_agent",
                                model_id=model_id,
                                input_tokens=in_tok,
                                output_tokens=out_tok,
                                cached_input_tokens=cached_tok,
                                reason="agent_llm_invoke",
                                moment=moment,
                            )
                            yield f"event: {BillingEventType.DELTA.value}\ndata:{json.dumps(real_delta.to_sse())}\n\n"
                            continue
                    except Exception:
                        pass
                # 统一失败帧结构：error/timeout 帧补 error_code（observation 已中文化）
                yield decorate_failure_frame(chunk)

            stopped = stopped or (
                cancel_token is not None and cancel_token.is_cancelled()
            )
            # stopped=True 会跳过记忆写入，但对话状态仍是 completed——从外部
            # 完全看不出差别（2026-12-02 排查该问题耗了多轮）。只在**真的停止**时
            # 告警，正常轮次不打（否则每条消息一行 WARNING 会刷屏）。
            if stopped:
                logger.warning(
                    "对话被停止，本轮跳过记忆写入 conv=%s answer_len=%d",
                    str(conversation.id or "")[:8],
                    len(str(collected_answer or "")),
                )
            message._user_stopped = stopped
            if stopped:
                close_stream = getattr(executor_stream, "close", None)
                if callable(close_stream):
                    try:
                        close_stream()
                    except Exception:
                        logger.warning("关闭智能体流失败（忽略）", exc_info=True)

            # 外层 aggregator 在 final() 时根据累计的 total_tokens 触发实际扣费（问题6修复）
            billing_aggregator.credit_service = self.credit_service
            billing_aggregator.account_id = account.id
            billing_summary = billing_aggregator.summary()
            yield f"event: {BillingEventType.SUMMARY.value}\ndata:{json.dumps(billing_summary.to_sse())}\n\n"
            billing_final = billing_aggregator.final(reconciliation_service=reconciliation_service)
            yield f"event: {BillingEventType.FINAL.value}\ndata:{json.dumps(billing_final.to_sse())}\n\n"
            if stopped:
                # 停止时执行器可能来不及发出 AGENT_END（被上方断流跳过），
                # 这里补一帧保持 billing_* → agent_end 的既有收尾顺序。
                yield f"event: {QueueEvent.AGENT_END.value}\ndata:{json.dumps({'id': str(message.id), 'conversation_id': str(conversation.id), 'message_id': str(message.id)}, ensure_ascii=False)}\n\n"
            if not stopped:
                yield from self._write_memory_from_conversation(
                    account, req.query.data, collected_answer, conversation.id,
                    (invoke_from or ""),
                    str(message.id),
                    image_urls=list(
                        getattr(getattr(req, "image_urls", None), "data", []) or []
                    ),
                    audio_urls=list(
                        getattr(getattr(req, "audio_urls", None), "data", []) or []
                    ),
                    video_urls=list(
                        getattr(getattr(req, "video_urls", None), "data", []) or []
                    ),
                    document_names=list(attachment_document_names or []),
                )
        except Exception as e:
            logger.warning("单智能体经协调器执行失败: %s", e, exc_info=True)
            billing_cancelled = billing_aggregator.cancelled(pending_phases=["单智能体执行"])
            yield f"event: {BillingEventType.CANCELLED.value}\ndata:{json.dumps(billing_cancelled.to_sse())}\n\n"
            failure_text = build_failure_observation(e, "单智能体执行")
            yield f"event: {QueueEvent.AGENT_MESSAGE.value}\ndata:{json.dumps({'answer': failure_text, 'id': str(message.id), 'conversation_id': str(conversation.id), 'message_id': str(message.id)}, ensure_ascii=False)}\n\n"
            # 结构化失败帧：让 run 状态机与前端拿到失败类别/是否可重试，
            # 而不是只有一段中文文本（「继续执行」入口据此显示）。
            failure = classify_exception(e)
            resume_token: dict[str, str] = {}
            # 只有存在 pending checkpoint 时才宣传「断点续跑」；图结构按 agent 类型
            # 隔离，因此续跑只支持普通单 Agent（default_agent）。
            if checkpoint_thread_id and agent_name == "default_agent":
                try:
                    from internal.core.agent.checkpointer import (
                        thread_has_pending_checkpoint,
                    )

                    thread_id = f"{checkpoint_thread_id}:{agent_name}"
                    if thread_has_pending_checkpoint(thread_id):
                        resume_token = {
                            "thread_id": thread_id,
                            "agent": agent_name,
                        }
                except Exception:
                    logger.debug("查询待续跑 checkpoint 失败", exc_info=True)
            failure_payload = {
                'id': str(message.id),
                'task_id': str(message.id),
                'message_id': str(message.id),
                'conversation_id': str(conversation.id),
                'observation': failure_text,
                'error_code': failure.code,
                'failure_kind': failure.kind,
                'retryable': failure.retryable,
            }
            if resume_token:
                failure_payload["resume_token"] = resume_token
            yield f"event: {QueueEvent.ERROR.value}\ndata:{json.dumps(failure_payload, ensure_ascii=False)}\n\n"
        finally:
            # 无论正常完成、异常、还是 GeneratorExit（用户关闭页面），都持久化已收集的 answer
            if collected_answer:
                try:
                    msg = self.get(Message, message.id)
                    if msg is not None:
                        self.update(msg, answer=collected_answer)
                except Exception:
                    logger.warning("持久化 single_agent answer 到 Message.answer 失败（finally）", exc_info=True)
            else:
                self._persist_stopped_answer_fallback(message)
            # 将收集到的 AgentThought 挂到 message 对象上，供外层 _persist_assistant_thoughts 使用
            # 修复 reload 丢失根因：之前传入空 {} 导致中间事件全部丢失
            if executor is not None and executor.collected_thoughts:
                try:
                    message._collected_thoughts = executor.collected_thoughts
                except Exception:
                    logger.warning("挂载 collected_thoughts 到 message 失败（finally）", exc_info=True)

    def _stream_multi_agent(
        self, req, account, conversation, message, routing_decision, llm, tools, history,
        distant_summary="", user_memory_text="", user_goals_text="", turn_context_sections: list | None = None, invoke_from: str | None = None,
        cancel_token: CancelToken | None = None,
        tool_context: dict[str, str] | None = None,
        execution_target: ExecutionTarget | None = None,
        soft_deadline: float = 0.0,
        attachment_text: str = "",
        attachment_document_names: list[str] | None = None,
    ):
        """multi_agent 路径：经 MultiAgentExecutor 按 TaskPlan 执行多个子任务。"""
        from internal.entity.billing_metering_entity import BillingEventType
        from internal.service.billing_metering_service import BillingUsageAggregator
        from internal.service.billing_reconciliation_service import BillingReconciliationService
        from internal.service.executors.multi_agent_executor import MultiAgentExecutor
        from internal.core.billing.pricing_engine import PricingEngine

        billing_aggregator = BillingUsageAggregator(
            task_id=str(message.id),
            message_id=message.id,
            pricing_engine=PricingEngine(),
        )
        reconciliation_service = BillingReconciliationService()
        billing_started = billing_aggregator.started()
        yield f"event: {BillingEventType.STARTED.value}\ndata:{json.dumps(billing_started.to_sse())}\n\n"

        collected_answer = ""
        executor = None
        try:
            agent_config = AgentConfig(
                user_id=account.id,
                invoke_from=invoke_from or InvokeFrom.ASSISTANT_AGENT.value,
                max_iteration_count=resolve_agent_max_iterations(),
                preset_prompt=self._build_assistant_system_prompt(
                    routing_decision, include_subagents=False
                ),
                enable_long_term_memory=True,
                reasoning_effort="medium",
                runtime_flask_app=current_app._get_current_object(),
                language_model_service=self.language_model_service,
                tools=tools,
                tool_policy=resolve_tool_policy(self.db),
                conversation_id=conversation.id,
                message_id=message.id,
                # 停止令牌：LLM 流式节点逐 chunk 检查（多智能体子任务继承同一配置）
                cancel_token=cancel_token,
                # 子任务继承同一执行目标，避免每个子 Agent 各自猜默认设备
                execution_target=execution_target,
                # 子任务继承同一软时间预算，避免多智能体绕过收尾提示
                soft_deadline=soft_deadline,
            )
            execution_mode = (
                routing_decision.get("execution_mode")
                if routing_decision
                else "multi_agent_parallel"
            )
            executor = MultiAgentExecutor(
                agent_class=FunctionCallAgent,
                agent_config=agent_config,
                tools=tools,
                llm=llm,
                history=history or [],
                query=getattr(req, "agent_query", req.query.data),
                image_urls=req.image_urls.data,
                # 附件文字块：拆成多子任务时每个子任务都能看到附件内容
                attachment_text=attachment_text,
                long_term_memory=distant_summary,
                user_memory=user_memory_text,
                user_goals=user_goals_text,
                turn_context_sections=turn_context_sections or [],
                subtask_registry=self.subtask_registry_service,
                cancel_token=cancel_token,
                plan_repairer=self._build_plan_repairer(),
                subtask_tool_resolver=self._build_subtask_tool_resolver(
                    account=account,
                    message_id=str(message.id),
                    base_tools=tools,
                    execution_target=execution_target,
                ),
                subagent_identity_resolver=self._build_subagent_identity_resolver(
                    account=account,
                    execution_target=execution_target,
                ),
                extra_tool_provider=self._build_extra_tool_provider(
                    account=account,
                    message_id=str(message.id),
                    tool_context=tool_context,
                    execution_target=execution_target,
                ),
            )
            billing_delta_prefix = f"event: {BillingEventType.DELTA.value}"
            executor_stream = executor.execute(
                query=getattr(req, "agent_query", req.query.data),
                conversation=conversation,
                message=message,
                execution_mode=execution_mode,
                routing_decision=routing_decision,
            )
            # 停止兜底（用户可见层）：即使执行器内部收尾偶发阻塞，SSE 也必须在
            # 停止后立刻收口——命中停止即断流并关闭执行器生成器，与直答路径同语义。
            stopped = False
            last_stop_check = time.monotonic()
            for chunk in executor_stream:
                now = time.monotonic()
                if cancel_token is not None and cancel_token.is_cancelled():
                    stopped = True
                elif now - last_stop_check >= 0.2:
                    last_stop_check = now
                    stopped = self._is_stop_requested(message.id)
                if stopped:
                    logger.info(
                        "智能体流已按停止请求中断: message_id=%s", message.id
                    )
                    break
                if chunk.startswith(f"event: {QueueEvent.AGENT_MESSAGE.value}"):
                    try:
                        data_part = chunk.split("data:", 1)[1].strip()
                        payload = json.loads(data_part)
                        chunk_answer = payload.get("answer", "")
                        if chunk_answer:
                            collected_answer = collected_answer + chunk_answer if collected_answer else chunk_answer
                    except Exception:
                        pass
                if chunk.startswith(billing_delta_prefix):
                    try:
                        data_part = chunk.split("data:", 1)[1].strip()
                        payload = json.loads(data_part)
                        meta = payload.get("metadata") or {}
                        in_tok = int(meta.get("input_tokens", 0) or 0)
                        out_tok = int(meta.get("output_tokens", 0) or 0)
                        cached_tok = int(meta.get("cached_input_tokens", 0) or 0)
                        if in_tok or out_tok:
                            # model_id 取 executor 返回的模型标识（billing 元数据），
                            # 缺乏模型标识时传空串让定价引擎走全局汇率兜底
                            model_id = str(
                                meta.get("model_id")
                                or meta.get("model")
                                or getattr(llm, "model_name", "")
                                or getattr(llm, "model", "")
                                or ""
                            )
                            moment = datetime.now(UTC)
                            real_delta = billing_aggregator.model_tokens(
                                "multi_agent",
                                model_id=model_id,
                                input_tokens=in_tok,
                                output_tokens=out_tok,
                                cached_input_tokens=cached_tok,
                                reason="agent_llm_invoke",
                                moment=moment,
                            )
                            yield f"event: {BillingEventType.DELTA.value}\ndata:{json.dumps(real_delta.to_sse())}\n\n"
                            continue
                    except Exception:
                        pass
                # 统一失败帧结构：error/timeout 帧补 error_code（observation 已中文化）
                yield decorate_failure_frame(chunk)

            billing_aggregator.credit_service = self.credit_service
            billing_aggregator.account_id = account.id
            billing_summary = billing_aggregator.summary()
            yield f"event: {BillingEventType.SUMMARY.value}\ndata:{json.dumps(billing_summary.to_sse())}\n\n"
            billing_final = billing_aggregator.final(reconciliation_service=reconciliation_service)
            yield f"event: {BillingEventType.FINAL.value}\ndata:{json.dumps(billing_final.to_sse())}\n\n"
            if stopped:
                # 停止时执行器可能来不及发出 AGENT_END（被上方断流跳过），
                # 这里补一帧保持 billing_* → agent_end 的既有收尾顺序。
                yield f"event: {QueueEvent.AGENT_END.value}\ndata:{json.dumps({'id': str(message.id), 'conversation_id': str(conversation.id), 'message_id': str(message.id)}, ensure_ascii=False)}\n\n"
            if not stopped:
                yield from self._write_memory_from_conversation(
                    account, req.query.data, collected_answer, conversation.id,
                    (invoke_from or ""),
                    str(message.id),
                    image_urls=list(
                        getattr(getattr(req, "image_urls", None), "data", []) or []
                    ),
                    audio_urls=list(
                        getattr(getattr(req, "audio_urls", None), "data", []) or []
                    ),
                    video_urls=list(
                        getattr(getattr(req, "video_urls", None), "data", []) or []
                    ),
                    document_names=list(attachment_document_names or []),
                )
        except Exception as e:
            logger.warning("多智能体经协调器执行失败: %s", e, exc_info=True)
            billing_cancelled = billing_aggregator.cancelled(pending_phases=["多智能体执行"])
            yield f"event: {BillingEventType.CANCELLED.value}\ndata:{json.dumps(billing_cancelled.to_sse())}\n\n"
            yield f"event: {QueueEvent.AGENT_MESSAGE.value}\ndata:{json.dumps({'answer': '多智能体执行遇到问题，请稍后重试。', 'id': str(message.id), 'conversation_id': str(conversation.id), 'message_id': str(message.id)}, ensure_ascii=False)}\n\n"
        finally:
            if collected_answer:
                try:
                    msg = self.get(Message, message.id)
                    if msg is not None:
                        self.update(msg, answer=collected_answer)
                except Exception:
                    logger.warning("持久化 multi_agent answer 到 Message.answer 失败（finally）", exc_info=True)
            else:
                self._persist_stopped_answer_fallback(message)
            if executor is not None and executor.collected_thoughts:
                try:
                    message._collected_thoughts = executor.collected_thoughts
                except Exception:
                    logger.warning("挂载 multi_agent collected_thoughts 到 message 失败（finally）", exc_info=True)

    def _resolve_assistant_main_llm(self, *, image_urls):
        """解析助手主模型（chat() 与子代理复活共用同一入口，不写第二套解析）。"""
        if self.language_model_service is not None:
            main_model_config, main_model_source = (
                self.language_model_service.get_assistant_agent_model_with_source()
            )
            # 主模型**以 admin 配置为准**（2026-10-19 修）：
            # · 管理员在「公共 AI 配置」绑过 assistant_agent / conductor → 用绑定的模型
            #   （tier 传 None，禁止档位池覆盖管理员的选择）；
            # · 没绑 → 按 admin 可配的默认档位走池（不再是代码里写死的 "3"）。
            main_tier = (
                None
                if main_model_source.startswith("feature:")
                else self._assistant_fallback_tier()
            )
            model_resolution = self.language_model_service.resolve_runtime_language_model(
                main_model_config,
                image_urls=list(image_urls or []),
                entrypoint=LanguageModelService.ENTRYPOINT_ASSISTANT_AGENT,
                tier=main_tier,
            )
            logger.info(
                "助手主模型解析：source=%s tier=%s model=%s",
                main_model_source,
                main_tier or "(feature 绑定)",
                str(
                    (
                        getattr(model_resolution, "effective_model_config", None) or {}
                    ).get("model")
                    or ""
                ),
            )
            return model_resolution.llm, model_resolution
        # 兜底：language_model_service 未注入时走类方法获取默认模型
        return (
            LanguageModelService.get_chat_model_by_tier(self._assistant_fallback_tier()),
            None,
        )

    def build_subagent_resume_host(
        self,
        *,
        account,
        conversation_id: str,
        message_id: str,
        invoke_from: str | None = None,
        reasoning_effort: str = "",
        subagent_id: str = "",
        pre_authorized_tools: list[str] | None = None,
        execution_target=None,
    ):
        """审批复活：为子代理重建执行环境（复用 chat() 同批构建器）。

        为什么不重建历史/记忆：子代理 prompt 约定自包含（工具描述即如此要求），
        塞主对话历史会串味并挤占上下文；复活只需要「同一任务 + 已授权工具」。
        执行目标沿用快照（云端会话复活后仍拿不到本机工具）；快照缺失时才 legacy。
        """
        import uuid as _uuid

        from internal.core.agent.subagent_context import SubagentHostContext

        conversation_uuid = _uuid.UUID(str(conversation_id))
        message_uuid = _uuid.UUID(str(message_id))
        invoke = str(invoke_from or InvokeFrom.ASSISTANT_AGENT.value)
        # 与 chat() 同一口径：最高强度档走结构化执行器
        from internal.core.agent.agents.a2a_deep_thinking_agent import (
            A2ADeepThinkingAgent,
        )

        agent_class = (
            A2ADeepThinkingAgent
            if str(reasoning_effort or "") == "max"
            else FunctionCallAgent
        )
        tools = self._build_assistant_runtime_tools(
            account.id,
            invoke,
            message_id=str(message_uuid),
            conversation_id=str(conversation_uuid),
        )
        llm, _resolution = self._resolve_assistant_main_llm(image_urls=[])
        agent_config = AgentConfig(
            user_id=account.id,
            invoke_from=invoke,
            max_iteration_count=resolve_agent_max_iterations(),
            preset_prompt=self._build_assistant_system_prompt(
                None, include_subagents=True
            ),
            enable_long_term_memory=True,
            # 复活沿用原思考强度（快照里记录），避免「原本 max 档、复活掉回 medium」
            reasoning_effort=str(reasoning_effort or "medium"),
            tools=tools,
            tool_policy=resolve_tool_policy(self.db),
            conversation_id=conversation_uuid,
            message_id=message_uuid,
            pre_authorized_tools=list(pre_authorized_tools or []),
            execution_target=execution_target,
            runtime_flask_app=current_app._get_current_object(),
            language_model_service=self.language_model_service,
            subagent_id=str(subagent_id or ""),
        )
        return SubagentHostContext(
            account_id=str(account.id),
            conversation_id=str(conversation_uuid),
            message_id=str(message_uuid),
            parent_run_id=str(conversation_uuid),
            agent_class=agent_class,
            agent_config=agent_config,
            llm_resolver=lambda _item: llm,
            tool_resolver=self._build_subtask_tool_resolver(
                account=account,
                message_id=str(message_uuid),
                base_tools=tools,
                execution_target=execution_target,
            ),
            identity_resolver=self._build_subagent_identity_resolver(
                account=account, execution_target=execution_target
            ),
            invoke_from=invoke,
            execution_target=execution_target,
        )

    def _build_assistant_system_prompt(
        self, routing_decision: dict | None = None, *, include_subagents: bool = False
    ) -> str:
        """组装首页助手提示词：PromptPolicy 人格层 → Markdown 规范 → 系统规则 → 工具指引。

        人格/表达/记忆层由 `ConversationProfile.prompt_policy=USER_PERSONA` 统一决定
        （`internal.core.agent.prompt_policy`），身份原文仍来自系统知识库「身份认知」
        （admin 可编辑）；它们排在所有操作型规则之前，避免小钰人格被 155KB 规则稀释。

        ``routing_decision`` 携带工具池产出的「近失候选 + 能力域目录」，据此追加
        工具获取指引：让 Agent 知道"平台还有什么、怎么拿"，避免缺能力时用通用工具
        （沙箱/终端）绕远路，也让工具预算从"硬天花板"变成"软提示"。
        """
        from internal.core.agent.prompt_policy import persona_prompt_layers
        from internal.service.system_prompt_library_service import SystemPromptLibraryService

        system_knowledge = _get_system_knowledge_context(self.db)
        parts: list[str] = []
        for heading, content in persona_prompt_layers(
            "assistant_agent", system_knowledge=system_knowledge
        ):
            section = f"{heading}\n{content}".strip()
            if section:
                parts.append(section)

        preset = _get_markdown_preset_prompt()
        if preset:
            parts.append(preset)

        # 实时信息规范：直答与单 Agent 共用同一段 system prompt（direct_answer
        # 会把本方法结果作为 override），确保任何执行路径都不会用训练数据
        # 冒充“今天的新闻/最新价格”。文案在系统提示词库，管理员可覆盖。
        freshness = SystemPromptLibraryService().get_prompt_or_default(
            "freshness_policy"
        )
        if freshness:
            parts.append("## 实时信息（必须检索）\n" + freshness.strip())
        tool_awareness = self._build_tool_awareness_section(routing_decision)
        if tool_awareness:
            parts.append(tool_awareness)
        director = self._build_director_section(routing_decision)
        if director:
            parts.append(director)
        # 主动澄清：信息不足/有歧义时先问一个简短问题（request_clarification 元工具）。
        # 提示词存系统提示词库，管理员可改；只对挂载了该工具的首页助手注入。
        clarification = SystemPromptLibraryService().get_prompt_or_default(
            "clarification_instruction"
        )
        if clarification:
            parts.append("## 主动澄清\n" + clarification.strip())
        # 子代理纪律：只在真的挂了 spawn/send/wait/list 的链路注入（定时任务不派单，
        # 直答没有工具），避免「提示里有、工具却没有」的误导。
        if include_subagents:
            discipline = SystemPromptLibraryService().get_prompt_or_default(
                "subagent_discipline"
            )
            if discipline:
                parts.append("## 子代理纪律\n" + discipline.strip())
        return "\n\n".join(part for part in parts if part).strip()

    @staticmethod
    def _build_director_section(routing_decision: dict | None) -> str:
        """本轮涉及视频创作时追加「短视频导演规范」（提示词库 seed：short_video_director）。

        为什么按需追加：导演规范有几百字，与视频无关的对话（问答/文档/检索）不该背上
        这份 token。判据是**工具池本轮选中或近失的工具名**——视频工具在轮次里出现，
        就说明视频能力确实在场上（用户要出片，或小钰正考虑用视频工具）。
        提示词内容存 YAML/知识库（admin 可改），代码只负责「什么时候注入」。
        """
        if not isinstance(routing_decision, dict):
            return ""
        tool_subset = routing_decision.get("tool_subset") or {}
        if not isinstance(tool_subset, dict):
            return ""
        names = {
            str(item.get("tool_name") or "").strip()
            for item in (tool_subset.get("selected_tools") or [])
            if isinstance(item, dict)
        }
        names |= {
            str(item.get("tool_name") or "").strip()
            for item in (tool_subset.get("near_miss_tools") or [])
            if isinstance(item, dict)
        }
        if not (names & _VIDEO_TOOL_NAMES):
            return ""
        from internal.service.system_prompt_library_service import SystemPromptLibraryService

        prompt = SystemPromptLibraryService().get_prompt_or_default("short_video_director")
        if not prompt:
            return ""
        header = "## 短视频导演规范（本轮涉及视频创作，必须遵守）"
        return header + chr(10) + prompt.strip()

    @classmethod
    def _assistant_fallback_tier(cls) -> str:
        """助手主模型**未绑定**时使用的档位（admin `model_routing` 配置，默认 "3"）。

        取代此前写死在 `chat()` 里的 `tier="3"`：管理员可在
        `/admin/global-control-config` 的「模型路由与工具披露」卡片调整。
        """
        try:
            from internal.service.global_control_config_service import GlobalControlConfigService

            tier = str(GlobalControlConfigService.get_model_routing().get("assistant_fallback_tier") or "").strip()
            return tier or "3"
        except Exception:
            logger.warning("读取 assistant_fallback_tier 失败，回退默认档位 3", exc_info=True)
            return "3"

    @staticmethod
    def _tool_awareness_budget() -> dict:
        """工具披露预算（admin `model_routing` 板块，30s 进程内缓存；失败回内置默认）。

        **语义（2026-10-19 明确）**：这里的数字是「初始目标 / 软预算」，不是硬截断——
        见 `_render_tool_catalog` 的自动扩展逻辑。理由是硬截断直接影响结果精度：
        清单被砍到一半时模型看不到能干这事的工具，只能反复申请或猜。
        """
        defaults = {
            "tool_awareness_enabled": True,
            "tool_awareness_max_tools": 120,       # 初始目标行数（软）
            "tool_awareness_expand_factor": 3,     # 超出目标时自动扩展到 N 倍（软）
            "tool_awareness_hard_ceiling": 400,    # 安全上限：只防极端撑爆上下文
            "tool_awareness_desc_chars": 60,       # 用途字数初始值（富余时自动放宽）
        }
        try:
            from internal.service.global_control_config_service import GlobalControlConfigService

            cfg = GlobalControlConfigService.get_model_routing()
            merged = dict(defaults)
            for key in defaults:
                if cfg.get(key) is not None:
                    merged[key] = cfg[key]
            return merged
        except Exception:
            logger.warning("读取 model_routing 配置失败，使用内置默认预算", exc_info=True)
            return defaults

    @staticmethod
    def _render_tool_catalog(
        catalog: list,
        *,
        target: int,
        expand_factor: int,
        hard_ceiling: int,
        desc_chars: int,
    ) -> tuple[list[str], dict]:
        """把工具目录渲染成提示词行，**软预算 + 自动扩展 + 整域不切断**。

        规则（按顺序）：
        1. 总量 ≤ target：全量渲染；行数富余时**自动放宽用途字数**（最多 2×，上限 160），
           把省下的预算换回信息量；
        2. target < 总量 ≤ min(target×factor, hard_ceiling)：**自动扩展到全量**，
           并在标题行注明「已扩展」，让模型知道没有缺口；
        3. 超过安全上限：按**整域**装载（绝不把一个域切一半），未装载的域各给一行
           「另有 N 个（示例…）」——模型仍可通过申请拿到，而不是"看不见就不存在"。

        `hard_ceiling` 只用于防极端工具量撑爆上下文，不是精度裁剪线。

        排序必须与 query 无关（域按名称、域内按工具名）：工具块是 system 前缀的
        一部分，顺序或「已挂载」标记随 query 变化会让 provider 缓存整段失效。
        """
        items: list[dict] = []
        seen: set[str] = set()
        for raw in catalog or []:
            if not isinstance(raw, dict):
                continue
            name = str(raw.get("name") or "").strip()
            if not name or name in seen:
                continue
            seen.add(name)
            items.append(
                {
                    "domain": str(raw.get("domain") or "其他工具"),
                    "name": name,
                    "description": str(raw.get("description") or "").replace("\n", " ").strip(),
                }
            )

        total = len(items)
        expand_to = min(max(target, 1) * max(expand_factor, 1), max(hard_ceiling, target))
        render_all = total <= expand_to
        # 行数够省时把用途写全（spare budget → richer descriptions，最多 2×/160 字）
        effective_desc = min(int(desc_chars) * 2, 160) if total <= max(target, 1) else int(desc_chars)

        grouped: dict[str, list[str]] = {}
        skipped: dict[str, list[str]] = {}
        rendered_rows = 0
        # 先按域聚合，再**整域**装（同一域内不会只出现一半）
        by_domain: dict[str, list[dict]] = {}
        for item in sorted(items, key=lambda entry: (entry["domain"], entry["name"])):
            by_domain.setdefault(item["domain"], []).append(item)

        for domain in sorted(by_domain):
            entries = by_domain[domain]
            if render_all or rendered_rows + len(entries) <= expand_to:
                for entry in entries:
                    desc = entry["description"][:effective_desc]
                    grouped.setdefault(domain, []).append(
                        f"- {entry['name']}：{desc}" if desc else f"- {entry['name']}"
                    )
                rendered_rows += len(entries)
            else:
                # 该域整体装不下：不切半，改给一行摘要 + 申请指引
                skipped[domain] = [entry["name"] for entry in entries]
                rendered_rows += 0  # 未渲染条目不计入

        lines: list[str] = []
        if grouped:
            if render_all:
                header = "### 平台全部可用工具（按来源分组；申请后即可在后续轮次调用）"
                if total > target:
                    header += (
                        f"\n（清单 {total} 行，超过初始目标 {target} 行，**已自动扩展到全量**，"
                        "无遗漏）"
                    )
            else:
                header = (
                    f"### 平台可用工具（按来源分组；共 {total} 个，"
                    f"已列出 {sum(len(v) for v in grouped.values())} 个，"
                    "其余按能力申请即可）"
                )
            lines.append(header)
            for domain, entries in grouped.items():
                lines.append(f"#### {domain}")
                lines.extend(entries)
        for domain, names in skipped.items():
            sample = "、".join(names[:5])
            extra = f"（如 {sample} 等）" if sample else ""
            lines.append(f"- {domain}：另有 {len(names)} 个工具未列出{extra}，按能力描述申请即可")

        return lines, {
            "total": total,
            "rendered": sum(len(v) for v in grouped.values()),
            "target": target,
            "expand_to": expand_to,
            "expanded": bool(total > target and render_all),
            "truncated_domains": len(skipped),
        }

    @classmethod
    def _build_tool_awareness_section(cls, routing_decision: dict | None) -> str:
        """把工具池的「完整可申请清单 + 使用纪律」渲染成提示词片段。

        静态化（2026-11-03）：只渲染与 query 无关的全量清单（固定排序）和纪律块。
        「本轮已挂载 / 近失工具」这类按 query 变化的信息不再进 system——它们会让
        工具块每轮变化，provider 前缀缓存无法复用；本轮可调用工具由 `tools`
        参数本身表达，无需在提示词里重复标注。
        """
        if not isinstance(routing_decision, dict):
            return ""
        tool_subset = routing_decision.get("tool_subset") or {}
        if not isinstance(tool_subset, dict):
            return ""

        budget = cls._tool_awareness_budget()
        if not budget.get("tool_awareness_enabled", True):
            return ""

        desc_chars = int(budget.get("tool_awareness_desc_chars") or 60)
        catalog_lines, stats = cls._render_tool_catalog(
            tool_subset.get("tool_catalog") or [],
            target=int(budget.get("tool_awareness_max_tools") or 120),
            expand_factor=int(budget.get("tool_awareness_expand_factor") or 3),
            hard_ceiling=int(budget.get("tool_awareness_hard_ceiling") or 400),
            desc_chars=desc_chars,
        )
        if not catalog_lines:
            return ""

        logger.info(
            "工具披露：总数=%s 已列=%s 初始目标=%s 扩展上限=%s 已扩展=%s 未列域=%s",
            stats["total"],
            stats["rendered"],
            stats["target"],
            stats["expand_to"],
            stats["expanded"],
            stats["truncated_domains"],
        )

        lines = list(catalog_lines)
        lines.append(
            "### 工具使用纪律（按顺序执行）\n"
            "1. 完成任务优先用**平台原生工具**；网页登录、表单填写、验证码、动态页面"
            "**必须用 `browser_action`**（同一会话复用浏览器页面；浏览器任务会在本轮"
            "预挂载，直接调用，不要先去申请）。禁止用 `web_extract` / "
            "`os_terminal` / `execute_code` 抓 HTML 冒充登录或浏览器操作。"
            "需要账号密码/验证码而当前浏览器没有登录态时：先查上下文/记忆里是否已有凭据，"
            "没有就向用户索取（工作台只是只读画面，用户不能在里面操作）；"
            "拿到后用 browser_action 的 type 动作填入，不要把密码写进终端/脚本猜测。\n"
            "2. 上面的清单里没有你需要的工具时，用 `request_more_tools` **按能力描述**申请"
            "（不设固定次数上限：每成功拿到新工具就可以继续；**连续多次拿不到新工具**才会熔断，"
            "那种情况属能力缺口，按工具纪律如实上报即可）。按「最终要产出什么」描述能力，"
            "已挂载的工具直接调用，不要反复申请已存在的工具。\n"
            "3. 工具返回 `error_code` 为 `desktop_offline` / `desktop_unauthorized` / "
            "`desktop_outdated` / `desktop_unreachable` 时，表示桌面端能力不可用。"
            "**立即停止这条任务**：不要用终端、沙箱或静态抓取替代，直接告诉用户"
            "「请启动桌面端并登录后重试」，或询问是否改用其他方案。\n"
            "4. `os_terminal` / `execute_code` 只用于**纯代码/网络计算类**任务；"
            "需要用户登录态、真实浏览器、本机文件或 GUI 的任务不适用。\n"
            "4b. **知识库/文件中心里的视频、图片素材直接交给创作工具，不要去本机找文件**："
            "先用 `list_knowledge_base_documents` 拿到 document_id（或名称）——**只查一次**，"
            "后续调整不需要重新查列表。**要分析多段素材时**"
            "用 `video_batch_analyze` 一次看完（≤12 段，并行抽帧，返回每段时长/画面/字幕摘要），"
            "不要逐段调用 `video_analyze` 增加往返；单段精读或复核成片时再用 `video_analyze`。\n"
            "**剪辑流程纪律（必须遵守）**：分析完素材后先 `video_create_draft` 建一条草稿，"
            "后续所有调整都在**同一条草稿**上用 `video_edit_draft` 改（改段落取舍/时长/字幕/"
            "BGM/转场），用户看过确认满意后才 `video_finish` 或 `video_render_draft` 出片。"
            "**同一条目标视频只出一次成片**——不满意就改草稿再预览，不要重新分析素材再剪一条"
            "（每轮重新剪只会烧钱和往知识库塞近似产物；video_finish 在同会话第 2 次会被拦截）。\n"
            "背景音乐同样走知识库：`audio.bgm.document_id` 必须是知识库里的**音频文档**；"
            "没有现成音频时，先用 `fetch_media` 把公开可用的 BGM 链接存进知识库，再引用它的 "
            "document_id（不要把本地路径或外部直链直接填进 bgm）。\n"
            "4c. **用户给出对标/参考笔记链接（xhslink 短链或笔记页）时**：先用 "
            "`platform_note_video` 在用户电脑上带登录态解析出视频直链，再把它作为 `video` "
            "传给 `video_deconstruct` 逐镜头拆解（或 `video_style_learn` 学风格）。"
            "**不要**用 `web_extract`/`browser_action`/`os_terminal` 去抓笔记页或猜直链"
            "（平台要求登录且拦机房 IP，猜出来的链接必失效）；工具返回 `video_not_found` "
            "说明是图文笔记或登录失效，如实告知用户，不要编造拆解结论。\n"
            "5. **仍然做不到就不要硬做**：同一失败最多重试 2 次，然后如实说明缺什么能力、"
            "卡在哪一步，并让回答中独立成行出现「无法完成：<原因>」，停止这条任务——"
            "禁止用近似工具假装完成，也禁止反复重试同一件事。\n"
            "6. 验证码/人机验证（Cloudflare Turnstile 等）与「提交后表单反复清空、页面不跳转」"
            "属于**需要人工**，不是再试一次就能过：确认被拦截后不要再重填同一表单、"
            "不要换选择器硬试，也不要改用脚本抓登录接口；直接停止该工具并向用户交接——"
            "可改用桌面设备/本机 Chrome 完成登录，或索取 Cookie / API Key / 已登录页面截图，"
            "也可以让用户在工作台画面里手动完成验证后回复「继续」。\n"
            "7. 网络超时、连接重置、服务短暂不可用属于**瞬时错误**，系统会自动退避重试；"
            "你不需要反复调用同一个工具。重试仍失败时，如实说明卡点并给出下一步，"
            "不要假装完成，也不要把整轮任务判死。\n"
            "8. request_clarification 只用于「缺少关键信息、无法继续」；已经给出完整回答后，"
            "不要再调用它询问可选的后续动作或确认，也不要把整段回答复制到 question。"
            "问题保持 1-3 句，只问真正缺少的信息。\n"
            "9. 文件/图片的下载链接不要粘贴原文（尤其带签名的长 URL，含 q-ak/签名等参数）；"
            "直接说明「可在下方附件卡下载」，附件卡已经提供预览与下载。\n"
            "10. 用户说「刚才那张图 / 上次生成的文件 / 上一个文档」时，先调用"
            " file_center(op=recent) 找到最近产物，再用返回的 url / upload_file_id 做编辑或引用；"
            "不要凭空重新生成一件相似产物。\n"
            "11. 删除记忆、发布、支付等不可逆操作直接调用对应工具，由系统弹出确认卡；"
            "不要用 request_clarification 代替确认卡，也不要在文字里让用户回复「确认」就算授权。\n"
            "12. 把已有文档（docx/xlsx/pptx）转成 PDF 或其他格式时：先用 read_document 读取"
            "文档结构与正文，再用 export_document 以目标格式重新导出；不要在沙箱里"
            "pip install LibreOffice/python-docx 自行转换（无图形环境、安装慢且经常失败）。"
        )
        return "## 工具获取\n" + "\n".join(lines)

    def _start_user_memory_recall(
        self,
        *,
        account_id,
        query: str,
        conversation_id: str,
        max_tokens: int = 1500,
    ):
        """启动用户长期记忆召回（守护线程，立即返回句柄）。

        返回 ``MemoryRecallHandle``；调用方在真正需要注入时用 ``.result(timeout)`` 取回
        （早启动 + 晚 join，把召回抖动藏进下游不可省的等待里）。具体策略见
        ``internal.service.memory.user_memory_recall``，本方法只做薄委托。
        """
        from internal.service.memory.user_memory_recall import start_user_memory_recall

        return start_user_memory_recall(
            account_id=account_id,
            query=query,
            conversation_id=conversation_id,
            max_tokens=max_tokens,
        )

    @staticmethod
    def _memory_confirmation_frame(memory_recall) -> str:
        """机密记忆确认卡片帧（用户端事件 ``QueueEvent.MEMORY_CONFIRMATION_REQUIRED``）。

        payload 形状由 ``MemoryRecallOutcome.confirmation_payload()`` 单点定义，
        前端只依赖这一处契约（禁止在此另拼一份字段）。
        """
        from internal.core.agent.entities.queue_entity import QueueEvent

        payload = memory_recall.confirmation_payload()
        return (
            f"event: {QueueEvent.MEMORY_CONFIRMATION_REQUIRED.value}\n"
            f"data:{json.dumps(payload, ensure_ascii=False, default=str)}\n\n"
        )

    @staticmethod
    def _memory_clarify_frame(memory_recall) -> str:
        """模糊提问澄清卡片帧（用户端事件 ``QueueEvent.MEMORY_CLARIFY_REQUIRED``）。

        payload 形状由 ``MemoryRecallOutcome.clarify_payload()`` 单点定义，
        前端只依赖这一处契约（禁止在此另拼一份字段）。
        """
        from internal.core.agent.entities.queue_entity import QueueEvent

        payload = memory_recall.clarify_payload()
        nl = chr(10)
        return (
            f"event: {QueueEvent.MEMORY_CLARIFY_REQUIRED.value}{nl}"
            f"data:{json.dumps(payload, ensure_ascii=False, default=str)}{nl}{nl}"
        )

    def _write_memory_from_conversation(
        self, account, query, ai_response, conversation_id, invoke_from: str = "",
        message_id: str = "",
        image_urls: list[str] | None = None,
        audio_urls: list[str] | None = None,
        video_urls: list[str] | None = None,
        document_names: list[str] | None = None,
    ):
        """对话后自动写入记忆，无需用户确认。降级时跳过。

        `invoke_from=schedule` 时**只写日记、不写长期记忆**（2026-10-19）：
        定时任务/后台执行产生的是运维日志，不该进入用户画像与常规召回。

        保持 generator 形式以兼容调用方的 ``yield from``。
        记忆写入涉及 LLM 调用（实体抽取/显著性评分），改为后台线程异步执行，
        避免阻塞主响应流（历史问题：同步执行时 entity_extractor 30s 超时阻塞主响应）。
        """
        try:
            from internal.config.memory_settings import settings as memory_settings

            # 只在**该写却没写**时告警（2026-12-02）：项目 root logger 是 WARNING，
            # 排查「消息完成了但记忆没写入」时无法区分「没调用 / ai_response 为空 /
            # 引擎禁用」——就在这三种异常路径留痕，正常轮次不打（避免刷屏）。
            if not memory_settings.memory_engine_enabled or not str(ai_response or "").strip():
                logger.warning(
                    "记忆写入被跳过: conv=%s query=%s answer_len=%d engine=%s",
                    str(conversation_id or "")[:8],
                    str(query or "")[:20],
                    len(str(ai_response or "")),
                    bool(memory_settings.memory_engine_enabled),
                )

            if not memory_settings.memory_engine_enabled:
                logger.warning("记忆引擎已禁用，跳过写入")
            elif ai_response:
                from internal.entity.conversation_entity import InvokeFrom
                from internal.service.memory.memory_write_dispatcher import (
                    MemoryWriteDispatcher,
                )

                # 统一走持久队列（Celery `memory` 队列 + 专用 worker）。
                # 此前是裸 `Thread(daemon=True)`：进程重启即丢、LLM 429 无重试、
                # 线程数无上限。账号/子会话校验与技能涌现钩子已随任务一起迁移
                # （见 internal/task/memory_write_tasks.py），此处只负责派发。
                is_schedule = str(invoke_from or "") == InvokeFrom.SCHEDULE.value
                # 文档附件：记忆侧不需要二进制，只需要「用户发过哪些文档」这个事实。
                # 拼进 query 尾部而不是塞进 audio/video 通道——后者会被 ASR/抽帧处理，
                # 文档 key 送进去只会被当音频 URL 下载失败。
                memory_query = str(query or "")
                if document_names:
                    names = "、".join(str(n) for n in document_names if str(n).strip())
                    if names:
                        memory_query = f"{memory_query}\n（附带了文档：{names}）"
                MemoryWriteDispatcher.enqueue_user(
                    account_id=str(account.id),
                    query=memory_query,
                    ai_response=ai_response,
                    conversation_id=str(conversation_id),
                    allow_long_term=not is_schedule,
                    message_id=str(message_id or ""),
                    invoke_from=str(invoke_from or ""),
                    # 来源与置信：用户对话=明确陈述 0.9；定时/后台=系统观察 0.7
                    source_kind=(
                        "system_observation" if is_schedule else "user_message"
                    ),
                    fact_confidence=0.7 if is_schedule else 0.9,
                    image_urls=list(image_urls or []),
                    audio_urls=list(audio_urls or []),
                    video_urls=list(video_urls or []),
                )
        except Exception:
            logger.warning("记忆写入调度失败，不影响主流程", exc_info=True)

        # 保持 generator 兼容性，不再 yield 任何 SSE 事件
        yield from ()

    def _build_assistant_runtime_tools(
        self,
        account_id: UUID,
        invoke_from: str | None = None,
        *,
        session_id: str = "",
        conversation_turn: str = "",
        message_id: str = "",
        conversation_id: str = "",
        device_id: str = "",
        include_subagents: bool = False,
    ) -> list[BaseTool]:
        """构建首页助手运行时工具，包括公共 Agent、创建应用、全局 MCP 绑定和用户知识库检索。

        session_id / conversation_turn：平台会话维度的上下文。会话边界每次请求都不同，
        预构建工具只能绑定「随请求创建」的实例，故在此透传给 os_file_task/os_snapshot
        等工具（与 requester 同一注入点）；conversation_turn 还会在 agent 执行节点按轮次
        回填（_tools_node），确保写前快照 manifest 带轮次 ID。

        message_id / conversation_id：异步视频工具（渲染/剪辑）专用。这些工具的产物
        要等 Celery 跑完才就绪，届时需据此把成品**回填到原消息**，用户才能在对话里
        看到成片（否则只能自己去成品库翻）。

        device_id：会话绑定的桌面设备（手机/Web 显式选设备后写入 conversation）。
        透传给 os_*/computer/browser 等**走设备 bridge** 的工具；为空时不再
        自动挑默认设备——由 AgentConfig.execution_target 决定云端（禁止设备）
        或设备（只走指定设备）。
        """

        # 预挂载工具统一注入标准 tool_id（审计/统计/淘汰按它归因）；
        # 与候选池 `builtin:{provider}:{tool}` 同源，禁止只写工具名。
        def _stamp(tool, provider: str, tool_name: str):
            return stamp_tool_id(tool, make_tool_id("builtin", provider, tool_name))
        search_public_agents_tool = (
            self.public_agent_registry_service.convert_public_agent_search_to_tool()
            if self.public_agent_registry_service
            else self.faiss_service.convert_faiss_to_tool()
        )
        tools: list[BaseTool] = []
        if self.public_agent_a2a_service:
            tools.append(
                self.public_agent_a2a_service.convert_public_agent_route_to_tool(account_id)
            )
        tools.append(search_public_agents_tool)
        # 定时任务执行属于调度场景：不挂载“创建应用”工具，避免自动建应用/生成图标
        if invoke_from != InvokeFrom.SCHEDULE.value:
            tools.append(self.convert_create_app_to_tool(account_id))
            # 能力缺口提案：只写提案，不创建；管理员审批后由系统自动创建发布
            tools.append(self.convert_propose_agent_creation_to_tool(account_id))

        logger.debug(
            "assistant runtime tools: app_config_service=%s has_app=%s",
            self.app_config_service is not None,
            has_app_context(),
        )
        if self.app_config_service is not None:
            assistant_mcp_bindings = (
                current_app.config.get("ASSISTANT_MCP_BINDINGS", [])
                if has_app_context()
                else []
            )
            if not isinstance(assistant_mcp_bindings, list):
                assistant_mcp_bindings = []
            logger.debug(
                "assistant MCP bindings: has_app=%s count=%s",
                has_app_context(),
                len(assistant_mcp_bindings),
            )
            mcp_tools = self.app_config_service.get_langchain_tools_by_mcp_bindings(
                assistant_mcp_bindings
            )
            logger.debug("assistant MCP tools loaded=%s", len(mcp_tools))
            tools.extend(mcp_tools)

        # 本机 OS 操作：通过宿主机 worker（/file、/recycle、/snapshot、/exec 端点）执行。
        # 删除类操作（os_recycle_bin / 纯删除补丁）已全部走本机回收站，可随时恢复；
        # 写操作（os_file_task）写前自动快照，改错可用 os_snapshot 回滚；终端
        # （os_terminal）在 worker 端有删除命令硬阻断（fail-closed），删除只能走
        # os_recycle_bin，不会绕过回收站。因此 agent 可全自动执行而无需用户逐次确认
        # （以上工具均不在高风险名单内，不弹确认）。
        if self.app_config_service is not None:
            try:
                for tool_name in (
                    "os_file_task",
                    "os_recycle_bin",
                    "os_snapshot",
                    "os_terminal",
                    # 会话工作区授权申请：安全根之外的目录经用户确认后可用
                    "os_workspace_scope",
                ):
                    os_tool_factory = (
                        self.app_config_service.builtin_provider_manager.get_tool(
                            "host_os",
                            tool_name,
                        )
                    )
                    if os_tool_factory is not None and _is_prebound_builtin("host_os", tool_name):
                        tools.append(_stamp(
                            os_tool_factory(
                                requester=str(account_id),
                                session_id=session_id,
                                conversation_turn=conversation_turn,
                                device_id=device_id,
                            ),
                            "host_os",
                            tool_name,
                        ))
            except Exception:
                logger.warning("构建本机 OS 文件操作工具失败，不影响其他工具", exc_info=True)

        # 文件中心：与用户同一命名空间（/space/files），注入当前账号
        if self.app_config_service is not None:
            try:
                fc_tool_factory = (
                    self.app_config_service.builtin_provider_manager.get_tool(
                        "file_center", "file_center"
                    )
                )
                if fc_tool_factory is not None:
                    tools.append(_stamp(fc_tool_factory(requester=str(account_id)), "file_center", "file_center"))
            except Exception:
                logger.warning("构建文件中心工具失败，不影响其他工具", exc_info=True)

        # A2A 出站工具：Agent 可主动调用外部 A2A 对端。
        try:
            from internal.service.a2a_gateway_service import A2AGatewayService
            from app.http.module import injector

            gateway = injector.get(A2AGatewayService)
            tools.append(gateway.create_outbound_send_tool())
        except Exception:
            logger.warning("构建 A2A 出站工具失败，不影响其他工具", exc_info=True)

        # 网页工具：Agent 可搜索网页并读取正文用于调研/总结。
        # web_search 注入计费上下文（account_id 决定扣谁；message_id 作计费幂等键前缀）；
        # web_extract 无需凭证与计费，直接构建。
        if self.app_config_service is not None:
            try:
                for tool_name in ("web_search", "web_extract"):
                    web_tool_factory = self.app_config_service.builtin_provider_manager.get_tool(
                        "web_tools",
                        tool_name,
                    )
                    if web_tool_factory is None:
                        continue
                    if tool_name == "web_search":
                        tools.append(_stamp(
                            web_tool_factory(
                                account_id=str(account_id),
                                task_id=message_id or "",
                            ),
                            "web_tools",
                            tool_name,
                        ))
                    else:
                        tools.append(_stamp(web_tool_factory(), "web_tools", tool_name))
            except Exception:
                logger.warning("构建网页工具失败，不影响其他工具", exc_info=True)

        # 沙箱代码执行工具：默认关闭，管理员开启且配置沙箱凭证后才挂载。
        if self.app_config_service is not None:
            try:
                from internal.core.tools.builtin_tools.providers.code_execution_tool.execute_code import (
                    _enabled as _code_exec_enabled,
                )

                if _code_exec_enabled():
                    code_tool_factory = self.app_config_service.builtin_provider_manager.get_tool(
                        "code_execution_tool",
                        "execute_code",
                    )
                    if code_tool_factory is not None:
                        tools.append(_stamp(
                            code_tool_factory(
                                tool_registry={
                                    getattr(tool, "name", str(tool)): tool
                                    for tool in tools
                                },
                                # 账号用于把沙箱内生成的产物存入该账号的文件中心
                                account_id=str(account_id),
                            ),
                            "code_execution_tool",
                            "execute_code",
                        ))
            except Exception:
                logger.warning("构建代码执行工具失败，不影响其他工具", exc_info=True)

        # 任务清单工具：Agent 在多步任务中维护待办。
        if self.app_config_service is not None:
            try:
                todo_tool_factory = self.app_config_service.builtin_provider_manager.get_tool(
                    "todo_tool",
                    "todo",
                )
                if todo_tool_factory is not None:
                    # account_id 必须注入：待办隔离键由账号决定（历史缺陷：无参实例化
                    # 让所有账号都写到 shared，跨账号可串数据）
                    tools.append(_stamp(
                        todo_tool_factory(account_id=str(account_id)), "todo_tool", "todo"
                    ))
            except Exception:
                logger.warning("构建任务清单工具失败，不影响其他工具", exc_info=True)

        # 子代理掌控（2026-11-24，参照 ZCode session-control）：派单 / 催办 /
        # 定向等待 / 名册。只有「主代理循环」存在的链路才挂载（单 Agent /
        # deep_thinking）；multi_agent 是编排器拆任务、没有主代理可派单，定时任务
        # 是无人值守调度——都靠 include_subagents 显式关闭，避免模型看到工具却
        # 派不了单（历史断链：工具在、宿主上下文不在）。
        if self.app_config_service is not None and include_subagents:
            try:
                for subagent_tool_name in (
                    "spawn_subagent",
                    "send_to_subagent",
                    "wait_subagent",
                    "list_subagents",
                ):
                    subagent_factory = (
                        self.app_config_service.builtin_provider_manager.get_tool(
                            "subagent_tools",
                            subagent_tool_name,
                        )
                    )
                    if subagent_factory is not None:
                        tools.append(
                            _stamp(
                                subagent_factory(),
                                "subagent_tools",
                                subagent_tool_name,
                            )
                        )
            except Exception:
                logger.warning("构建子代理掌控工具失败，不影响其他工具", exc_info=True)

        # 外部素材获取工具：把公开视频/音频链接下载入库。默认关闭，管理员在
        # admin 全局控制配置开启 media_fetch 开关后才挂载（挂载点读取该配置，注入 enabled）。
        if self.app_config_service is not None:
            try:
                from app.http.module import injector
                from internal.service.global_control_config_service import (
                    GlobalControlConfigService,
                )
                feature_enabled = bool(
                    injector.get(GlobalControlConfigService)
                    .get_config("media_fetch")
                    .get("enabled", False)
                )
                me_tool = _build_media_fetch_tool(
                    self.app_config_service.builtin_provider_manager,
                    feature_enabled=feature_enabled,
                    account_id=str(account_id),
                    message_id=message_id,
                    conversation_id=conversation_id,
                )
                if me_tool is not None:
                    tools.append(me_tool)
            except Exception:
                logger.warning("构建外部素材获取工具失败，不影响其他工具", exc_info=True)

        # 添加用户知识库检索工具（确保用户上传的文档可被 Agent 检索）
        # 同时挂载系统知识库（knowledge_scope='system'，admin 通过 enabled 开关控制），
        # 让系统级知识库/可管理提示词真正对 Agent 生效
        try:
            if self.retrieval_service is not None and has_app_context():
                from internal.model import KnowledgeBase
                from sqlalchemy import or_
                kb_records = (
                    self.db.session.query(KnowledgeBase)
                    .filter(
                        KnowledgeBase.enabled.is_(True),
                        or_(
                            KnowledgeBase.owner_account_id == account_id,
                            KnowledgeBase.knowledge_scope == "system",
                        ),
                        KnowledgeBase.name != "系统提示词库",
                    )
                    .all()
                )
                kb_ids = [kb.id for kb in kb_records]
                if kb_ids:
                    knowledge_tool = self.retrieval_service.create_knowledge_retrieval_tool(
                        flask_app=current_app._get_current_object(),
                        knowledge_base_ids=kb_ids,
                        account_id=account_id,
                    )
                    tools.append(knowledge_tool)
        except Exception:
            logger.warning("构建用户知识库检索工具失败，不影响其他工具", exc_info=True)

        # 基因2: 添加技能详情查询工具（Progressive Disclosure Tier1/Tier2, §8.6）
        try:
            if has_app_context():
                from internal.service.memory.skill_detail_tool import (
                    create_skill_detail_tool,
                )

                tools.append(
                    create_skill_detail_tool(
                        flask_app=current_app._get_current_object(),
                        account_id=account_id,
                    )
                )
        except Exception:
            logger.warning("构建技能详情工具失败，不影响其他工具", exc_info=True)

        # 基因4: 添加 Agent 主动记忆策展工具（memory_add/replace/remove, §2.5）
        try:
            if has_app_context():
                from internal.service.memory.agent_memory_tool import (
                    create_agent_memory_tools,
                )

                tools.extend(
                    create_agent_memory_tools(
                        flask_app=current_app._get_current_object(),
                        account_id=account_id,
                        conversation_id=conversation_id,
                        message_id=message_id,
                    )
                )
        except Exception:
            logger.warning("构建记忆策展工具失败，不影响其他工具", exc_info=True)

        # P1-7: 长期目标工具（create/list/update_progress）
        try:
            if has_app_context():
                from internal.core.tools.builtin_tools.providers.goal_tool.goal import (
                    create_goal_tools,
                )

                tools.extend(create_goal_tools(account_id=account_id))
        except Exception:
            logger.warning("构建长期目标工具失败，不影响其他工具", exc_info=True)

        # 主动澄清：信息不足/有歧义时先问用户一个问题，而不是猜着执行。
        # 结构化 user_action（type=clarify）→ 对话内可点击选项；本轮在工具节点结束。
        try:
            from internal.core.agent.meta_tools.clarification_tool import (
                build_clarification_tool,
            )

            tools.append(build_clarification_tool())
        except Exception:
            logger.warning("构建主动澄清工具失败，不影响其他工具", exc_info=True)

        # artifact 回读：超长工具结果被分档为 artifact 后，模型按需分页读取全文。
        if conversation_id:
            try:
                from internal.core.agent.meta_tools.read_artifact import (
                    build_read_artifact_tool,
                )

                tools.append(build_read_artifact_tool(conversation_id))
            except Exception:
                logger.warning("构建 read_artifact 工具失败，不影响其他工具", exc_info=True)

        return tools

    def _build_subtask_tool_resolver(
        self,
        *,
        account,
        message_id: str,
        base_tools: list,
        execution_target: ExecutionTarget | None = None,
    ):
        """构造 multi_agent 子任务工具解析器（每个子任务按自身描述自检索工具）。

        复用主链路既有能力，不引入第二套实现：
        OrchestratorService.build_tool_subset（ToolSelectorService：关键词快通道 + LLM 兜底）
          → _mount_runtime_tools（RuntimeToolMountService 治理 → 按 source_type 加载）
          → 与基线工具合并去重（返回结果已含 base_tools）。

        execution_target 必须沿用宿主执行目标：否则子任务自检索会绕过
        「云端不装配本机工具」的过滤（base_tools 已被过滤，动态追加的不会）。
        """

        def _resolve(item):
            query = (getattr(item, "description", "") or "").strip()
            if not query or self.orchestrator_service is None:
                return base_tools
            try:
                tool_subset = self.orchestrator_service.build_tool_subset(
                    account.id, query=query
                )
            except Exception:
                logger.warning("子任务工具选择失败，回退基线工具集", exc_info=True)
                return base_tools
            if not (tool_subset or {}).get("selected_tools"):
                return base_tools
            return self._mount_runtime_tools(
                prebound_tools=base_tools,
                routing_decision={"tool_subset": tool_subset},
                account_id=str(account.id),
                message_id=message_id,
                execution_target=execution_target,
            )

        return _resolve

    def _build_subagent_identity_resolver(
        self,
        *,
        account=None,
        execution_target: ExecutionTarget | None = None,
    ):
        """子代理身份解析器（按 TaskPlanItem.agent_id 取已发布 App 的角色/模型/工具）。

        解析失败返回 None，执行侧回退宿主——不阻断子任务。
        以 callable 注入 MultiAgentExecutor，便于单测替换、避免执行器直接依赖 injector。
        同轮同 Agent 只解析一次（工具构建可能涉及知识库/工作流查询）。
        """
        cache: dict[str, object] = {}
        flask_app = None
        if has_app_context():
            try:
                flask_app = current_app._get_current_object()
            except Exception:
                flask_app = None

        def _resolve(agent_id: str):
            key = str(agent_id or "").strip()
            if key in cache:
                return cache[key]
            from internal.service.subagent_identity_service import SubAgentIdentityService

            try:
                identity = SubAgentIdentityService(self.db).resolve(
                    key,
                    account=account,
                    flask_app=flask_app,
                    app_config_service=self.app_config_service,
                    retrieval_service=self.retrieval_service,
                    execution_target=execution_target,
                )
            except Exception:
                logger.warning(
                    "子代理身份解析失败 agent_id=%s",
                    key[:8],
                    exc_info=True,
                )
                identity = None
            cache[key] = identity
            return identity

        return _resolve

    def _build_extra_tool_provider(
        self,
        *,
        account,
        message_id: str,
        tool_context: dict[str, str] | None = None,
        execution_target: ExecutionTarget | None = None,
    ):
        """构造 request_more_tools 的 provider（子代理执行中按需追加工具）。

        复用主链路唯一入口，不引入第二套实现：
        OrchestratorService.build_tool_subset（按能力描述选择）
          → _mount_runtime_tools（RuntimeToolMountService 治理 → 按 source_type 加载）
        返回 ``(说明文本, 新工具列表)``，由 AgentTaskExecutor 写回 Agent 实例；
        工具池无匹配能力时明确告知缺什么（承接原 handle_escalation 的缺能力告知语义）。

        execution_target 沿用宿主执行目标：按需追加也必须经过同一层执行位置过滤，
        否则云端会话可经 request_more_tools 把本机工具重新挂载回来。
        """

        # 同一轮执行内的「申请记忆」：同一句能力描述不再重复走选择器（省一次 LLM 调用），
        # 也让模型知道"这句已经问过了、拿到的是这些"，避免它换着说法反复试探。
        #
        # 额度模型（2026-11-21 重构，取代「最多 3/6 次」硬顶）：
        #   真实问题不是"申请次数多"，而是"反复申请却拿不到任何新能力（空转）"。
        #   因此不设任务级硬顶，改为状态驱动：
        #   - **连续空转熔断**：连续 INEFFECTIVE_LIMIT 次都没有新增工具 → 判定能力缺口并停止；
        #   - **每成功挂载新工具即清零空转计数**：复杂任务（视频创作、多工具编排）可持续补工具；
        #   - **极端兜底** HARD_ATTEMPT_CAP 只防死循环烧 token，正常任务远达不到；
        #   - 申请到的能力**本来就在池里**时不计空转，直接把可调用工具名点出来（这才是模型
        #     卡住时最需要的答案，而不是"无需重复申请"这种模糊话）。
        INEFFECTIVE_LIMIT = 3
        HARD_ATTEMPT_CAP = 20
        applied: dict[str, list[str]] = {}
        request_state = {"attempts": 0, "ineffective": 0, "mounted": 0}
        # 当前工具池（供"是否真的新增"判定）。current_tools 是 _provide 的参数，
        # 这里初始化为空并在每次调用时以传入列表刷新（闭包外引用会 NameError）。
        pool_names: set[str] = set()

        def _provide(query: str, reason: str, current_tools: list):
            pool_names.update(
                str(getattr(t, "name", "") or "") for t in (current_tools or [])
            )
            description = (query or "").strip()
            if not description:
                return "申请无效：请描述你需要的能力（例如「企业工商信息查询」）。", []
            request_state["attempts"] += 1
            if request_state["attempts"] > HARD_ATTEMPT_CAP:
                return (
                    f"本轮工具申请次数异常（超过 {HARD_ATTEMPT_CAP} 次），已停止补充以防无效循环。"
                    "请立即用已挂载工具完成，或如实上报「无法完成：<缺什么能力>」。",
                    [],
                )
            if request_state["ineffective"] >= INEFFECTIVE_LIMIT:
                return (
                    f"已连续 {INEFFECTIVE_LIMIT} 次申请都没有获得任何**新增**可用工具——"
                    "这属于能力缺口，不是表达问题。请停止申请：用现有工具尽力完成，"
                    "或如实上报「无法完成：<缺什么能力>」，不要换说法继续试探。",
                    [],
                )
            if self.orchestrator_service is None:
                return "当前环境不支持动态追加工具，请用现有工具尽力完成。", []
            previous = applied.get(description)
            if previous is not None:
                mounted = "、".join(previous) if previous else "（无新增）"
                return (
                    f"这个能力描述你已经申请过（当时拿到：{mounted}）。"
                    "已挂载的工具可直接调用；若仍不够，请换一种更具体的「最终产出」描述，"
                    "或按工具纪律如实上报「无法完成：<原因>」。",
                    [],
                )
            # 单次追加上限：取保守默认值（编排层无档位信息时的口径）
            max_tools = 5
            try:
                tool_subset = self.orchestrator_service.build_tool_subset(
                    account.id,
                    query=description,
                    max_tools=max_tools,
                )
            except Exception:
                logger.warning("申请追加工具选择失败", exc_info=True)
                request_state["ineffective"] += 1
                return "申请追加工具失败，请继续用现有工具尽力完成。", []

            # 云端会话申请本机能力 → 立刻确定性拒绝（2026-12-09 实测）：
            #
            # 用户在 Web/云端问「读取 C 盘文件」，云端注入时本机工具已被正确剔除，
            # 但模型不知道「这是本机能力、云端永远没有」——它会拿到云端能给的
            # 替代（execute_code 等）后继续换说法申请，实测 8~15 次、约 15 轮 token，
            # 最后才说做不了。
            #
            # **必须在挂载前判定**（不能等 selected 为空）：因为选择器总能从云端
            # 候选里凑出几个工具，selected 非空，判定就永远走不到。
            # 判定用 `build_tool_subset` 回传的 `cloud_excluded_tools` + 同一选择器
            # 探测（不写第二套关键词表）；命中即说明用户要的就是本机能力。
            cloud_verdict = self._local_capability_in_cloud(description, tool_subset)
            if cloud_verdict:
                names, alternatives = cloud_verdict
                applied[description] = []
                request_state["ineffective"] += 1
                logger.info(
                    "云端会话申请本机能力，直接拒绝 description=%s hits=%s",
                    description[:60],
                    names,
                )
                return (
                    f"**这个能力需要在本机执行（涉及 {names}），但当前会话是云端执行，"
                    "云端永远拿不到本机能力——继续申请不会改变结果。**\n"
                    "请立刻停止申请，直接告诉用户：这个操作需要在电脑上执行，"
                    "请打开桌面客户端并在这个会话里操作（或新建会话时选择「我的电脑」）；"
                    "如果只是想统计数量/看内容，也可以给出用户可自行执行的命令。\n"
                    "不要换说法反复申请，也不要用沙箱/静态抓取冒充本机结果。"
                    f"（云端仍可用的能力：{alternatives}）",
                    [],
                )

            # 申请场景只信「强命中」，不让 LLM 凑数（2026-12-09 实测）：
            #
            # 实测「os_terminal 在用户电脑上执行 CMD/GitBash 命令，统计磁盘目录文件数量」
            # 的申请，选择器返回
            #   ['os_terminal', '系统访问', 'github-auth', 'llama-cpp', 'ascii-video']
            # —— 只有第 1 个是模型点名的，后 4 个是 LLM 语义词把名额填满的无关技能。
            # 随后 os_terminal 因「已在池」被排除，剩下 4 个无关技能被当成结果挂载，
            # 模型得到「已追加 4 个工具」却拿不到想要的能力（另一样本表现为申请
            # os_terminal 授成 os_elevated）。根因是**把「精确点名」与「语义凑数」
            # 混成一个列表**，无法区分。
            #
            # 修法：模型明确点名（tool_name_hit）时只认点名的那些；只有完全没点名
            # （纯描述申请）才接受 LLM 语义补充——那种情况本来就是「我也不知道
            # 具体叫什么，帮我找」。
            raw_items = [
                item for item in ((tool_subset or {}).get("selected_tools") or [])
                if isinstance(item, dict)
            ]
            named_items = [
                item for item in raw_items
                if str(item.get("reason") or "").startswith("tool_name_hit:")
            ]
            strong_items = [
                item for item in raw_items
                if str(item.get("reason") or "").startswith(
                    ("tool_name_hit:", "keyword_hit:")
                )
            ]
            if named_items:
                # 明确点名：只用点名的工具，语义凑数一律丢弃
                chosen_items = named_items
            elif strong_items:
                # 关键词强命中（描述里出现了高精度词）：也只认强命中
                chosen_items = strong_items
            else:
                # 纯描述申请：接受 LLM 语义补充
                chosen_items = raw_items
            selected_names = [
                str((item or {}).get("name") or "")
                for item in chosen_items
            ]
            selected_names = [name for name in selected_names if name]
            if not selected_names:
                applied[description] = []
                request_state["ineffective"] += 1
                # 能力缺口证据（唯一落库点）：供每日聚合生成工具获取提案。
                try:
                    from internal.service.tool_acquisition_service import ToolAcquisitionService

                    gap_evidence = {
                        "tool_context": tool_context or {},
                        "selected_count": 0,
                    }
                    # Skill→Tool 证据链：当前账号的可用技能一并归因
                    try:
                        from internal.entity.memory_owner_entity import MemoryOwnerKey
                        from internal.service.memory.skill_emergence import (
                            SkillEmergence,
                        )

                        owner_key = MemoryOwnerKey.for_user(account.id).to_key()
                        gap_evidence.update(
                            SkillEmergence().skill_gap_evidence(owner_key, limit=3)
                        )
                    except Exception:
                        logger.debug("技能缺口证据附加失败", exc_info=True)
                    ToolAcquisitionService().record_gap(
                        capability_descriptor=description,
                        source="request_more_tools_miss",
                        account_id=getattr(account, "id", None),
                        message_id=_uuid_or_none(message_id),
                        reason=reason or "",
                        evidence=gap_evidence,
                        # 用户当场申请补充工具：立即自动探测开源包并按档位安装，
                        # 不等每日聚合任务（每日任务仍作为兜底）。
                        auto_probe=True,
                    )
                except Exception:
                    logger.warning("记录能力缺口失败", exc_info=True)
                return (
                    "当前工具池没有匹配该能力的工具。若是网页登录/浏览器操作/本机文件/GUI，"
                    "说明桌面端能力不可用，请按工具纪律停止并如实上报「无法完成：<具体原因>」，"
                    "不要用终端/沙箱/静态抓取替代；其他纯代码/网络任务才考虑通用兜底。",
                    [],
                )
            new_names = [name for name in selected_names if name not in pool_names]
            if not new_names:
                # 能力本来就在池里：不计空转，直接把**可调用的工具名**点出来（模型真正缺的信息）
                applied[description] = selected_names
                shown = "、".join(selected_names[:8])
                return (
                    f"这些能力**已经在你当前的工具列表里**：{shown}。"
                    "请直接调用它们，不要再申请；如果不知道参数怎么给，先看工具描述或先取一条数据再决定。",
                    [],
                )
            try:
                loaded = self._mount_runtime_tools(
                    prebound_tools=[],
                    routing_decision={"tool_subset": tool_subset},
                    account_id=str(account.id),
                    message_id=message_id,
                    # 与预挂载同一上下文：按需申请到的产物类工具也能拿到账号/设备/消息
                    tool_context=tool_context,
                    execution_target=execution_target,
                )
            except Exception:
                logger.warning("申请追加工具挂载失败", exc_info=True)
                request_state["ineffective"] += 1
                return "申请追加工具失败，请继续用现有工具尽力完成。", []
            loaded = list(loaded or [])
            loaded_names = [str(getattr(tool, "name", "") or "") for tool in loaded]
            added = [
                tool for tool in loaded
                if getattr(tool, "name", "") not in pool_names
            ]
            added_names = [getattr(tool, "name", "") for tool in added]
            logger.info(
                "request_more_tools 挂载结果 message=%s selected=%s loaded=%s added=%s",
                message_id,
                selected_names,
                loaded_names,
                added_names,
            )
            applied[description] = added_names
            if not added:
                request_state["ineffective"] += 1
                mounted_names = "、".join(sorted(pool_names)[:12])
                return (
                    "申请到的候选工具都已在当前列表中（没有新增）。"
                    f"当前可用：{mounted_names}… 请直接调用与任务最匹配的那个；"
                    "若依赖桌面端的能力返回 desktop_* 错误，按工具纪律停止并告知用户启动桌面端。",
                    [],
                )
            request_state["ineffective"] = 0
            request_state["mounted"] += len(added)
            pool_names.update(added_names)
            # 带用途回传（模型据此判断工具是否真的够用；只有名字时它无从判断）
            described = "；".join(
                f"{getattr(t, 'name', '')}（{(getattr(t, 'description', '') or '')[:50]}）"
                for t in added[:10]
            )
            return (
                f"已追加 {len(added)} 个工具：{described}。"
                f"（本轮累计新增 {request_state['mounted']} 个；需要别的能力可以继续按最终产出申请，"
                "只有连续多次拿不到新工具才会熔断。）请继续完成任务。",
                added,
            )

        return _provide

    def _local_capability_in_cloud(
        self, description: str, tool_subset: dict | None
    ) -> tuple[str, str] | None:
        """判断「这次申请要的是本机能力，而当前会话在云端」。

        ## 为什么需要（2026-12-09 实测）

        用户在 Web/云端问「读取 C 盘文件」，云端注入时本机工具已被剔除（正确），
        但模型不知道「这是本机能力、云端永远没有」，只会换说法反复申请——
        实测 8 次 request_more_tools、约 8 轮 token，最后才说做不了。

        ## 判定方式：复用同一选择器，不写第二套关键词表

        `build_tool_subset` 在云端注入时把被剔除的本机候选回传在
        `cloud_excluded_tools` 里。这里用**同一个 ToolSelectorService** 对这批
        候选跑一次匹配：命中即说明用户要的就是本机能力（不是「平台没有这个
        能力」）。这样：
        - 不新增关键词表（与 tool_selector 同源，口径永远一致）；
        - 不靠 `name` 猜（模型可能只说「在电脑上执行命令」而不点名工具）。

        Args:
            description: 模型本次的申请描述。
            tool_subset: `build_tool_subset` 的返回（含 `cloud_excluded_tools`）。

        Returns:
            ``(命中工具名串, 可选替代建议)`` 或 None（不是本机能力缺口）。
        """
        excluded = (tool_subset or {}).get("cloud_excluded_tools") or []
        if not excluded:
            return None
        # selector 挂在 orchestrator_service 上（AssistantAgentService 不直接持有）
        selector = getattr(self.orchestrator_service, "tool_selector_service", None)
        if selector is None:
            return None
        try:
            probe = selector.select_tools_with_ranking(
                str(description or ""),
                candidates=[dict(item) for item in excluded],
                max_tools=3,
            )
        except Exception:
            logger.debug("云端本机能力探测失败（按普通缺口处理）", exc_info=True)
            return None
        hits = [
            str(item.get("tool_name") or item.get("name") or "")
            for item in (probe.get("selected") or [])
        ]
        hits = [name for name in hits if name]
        if not hits:
            return None
        # 可自动化的替代：浏览器类操作在云端可用（容器 worker），
        # 明确告诉模型「这条路还通」比只说「做不了」更有用。
        alternatives = "浏览器操作可在云端执行；纯计算可用沙箱 execute_code"
        return "、".join(hits[:3]), alternatives

    def _mount_runtime_tools(
        self,
        *,
        prebound_tools: list[BaseTool],
        routing_decision: dict | None,
        account_id: str,
        message_id: str,
        tool_context: dict[str, str] | None = None,
        execution_target: ExecutionTarget | None = None,
    ) -> list[BaseTool]:
        """按 PRD 架构接通工具挂载：读取 tool_subset 决策，与固有工具合并治理。

        架构链路：
        orchestrator.tool_subset.selected_tools (决策结果)
          → RuntimeToolMountService.mount_tools (合并/限制/审计)
          → MCP 工具转为 BaseTool 与固有工具合并
          → 传给 Agent

        所有返回路径都经过 `filter_tools_for_execution_target`（唯一过滤入口）：
        预挂载、子任务自检索、request_more_tools 按需追加共用这一层，
        云端会话因此无法经任何一条动态路径把本机工具挂载回来。
        """

        def _finish(tools_list: list[BaseTool]) -> list[BaseTool]:
            return filter_tools_for_execution_target(tools_list, execution_target)

        if not routing_decision:
            return _finish(prebound_tools)

        tool_subset = routing_decision.get("tool_subset") or {}
        selected_candidates = tool_subset.get("selected_tools") or []
        if not selected_candidates:
            return _finish(prebound_tools)

        selected_descriptors: list[RuntimeToolDescriptor] = []
        for candidate in selected_candidates:
            try:
                if not isinstance(candidate, dict):
                    continue
                source_type = str(candidate.get("source_type") or "")
                runtime_name = "{}__{}".format(
                    source_type or "tool",
                    str(candidate.get("name") or "").replace(" ", "_").lower(),
                )
                descriptor = RuntimeToolDescriptor.from_candidate(
                    candidate,
                    runtime_name=runtime_name,
                    mount_reason="orchestrator_tool_subset",
                )
                selected_descriptors.append(descriptor)
            except Exception:
                logger.warning("工具候选转 RuntimeToolDescriptor 失败", exc_info=True)

        prebound_descriptors: list[RuntimeToolDescriptor] = []
        for tool in prebound_tools:
            try:
                prebound_descriptors.append(
                    RuntimeToolDescriptor(
                        tool_id=getattr(tool, "name", ""),
                        runtime_name=getattr(tool, "name", ""),
                        name=getattr(tool, "name", ""),
                        description=getattr(tool, "description", "") or "",
                        source_type="prebound",
                        provider_id="",
                        provider_name="",
                        audit_context={"mount_reason": "prebound_assistant_tool"},
                    )
                )
            except Exception:
                logger.warning("固有工具转 RuntimeToolDescriptor 失败", exc_info=True)

        mount_service = self.runtime_tool_mount_service or RuntimeToolMountService()
        try:
            mount_result = mount_service.mount_tools(
                selected_tools=selected_descriptors,
                prebound_tools=prebound_descriptors,
                account_id=account_id,
                agent_id=str(resolve_assistant_agent_app_id(self.db)),
                request_id=message_id,
                max_tool_count=20,
            )
        except Exception:
            logger.warning("RuntimeToolMountService 挂载失败，回退固有工具", exc_info=True)
            return _finish(prebound_tools)

        mounted_tools = mount_result.get("mounted_tools", []) or []

        # 按来源类型分组：MCP 用 provider_id 集合加载，builtin/api 单独加载
        mcp_provider_ids = {
            d.provider_id
            for d in mounted_tools
            if d.source_type == "mcp" and d.provider_id
        }
        non_mcp_descriptors = [
            d for d in mounted_tools
            if d.source_type in (
                "api",
                "api_tool",
                "builtin",
                "builtin_tool",
                "knowledge",
                "skill",
            )
        ]

        extra_tools: list[BaseTool] = []

        # 1. 加载 MCP 工具
        if mcp_provider_ids:
            extra_tools.extend(
                self._load_mcp_tools_by_provider_ids(account_id, mcp_provider_ids)
            )

        # 2. 加载非 MCP 工具（builtin / api_tool / knowledge）
        for descriptor in non_mcp_descriptors:
            loaded = self._load_non_mcp_tool(
                descriptor, account_id=account_id, tool_context=tool_context
            )
            if isinstance(loaded, list):
                extra_tools.extend(loaded)
            elif loaded is not None:
                extra_tools.append(loaded)

        if not extra_tools:
            logger.info(
                "工具挂载完成: 固有%d 动态0 总计%d hidden=%d (无动态工具加载成功)",
                len(prebound_tools),
                len(prebound_tools),
                len(mount_result.get("hidden_tools", [])),
            )
            return _finish(prebound_tools)

        merged: list[BaseTool] = list(prebound_tools)
        existing_names = {getattr(t, "name", "") for t in merged}
        added = 0
        for tool in extra_tools:
            tool_name = getattr(tool, "name", "")
            if tool_name and tool_name not in existing_names:
                merged.append(tool)
                existing_names.add(tool_name)
                added += 1
        logger.info(
            "工具挂载完成: 固有%d 动态%d 总计%d hidden=%d",
            len(prebound_tools),
            added,
            len(merged),
            len(mount_result.get("hidden_tools", [])),
        )
        return _finish(merged)

    def _load_non_mcp_tool(
        self,
        descriptor,
        *,
        account_id: str = "",
        tool_context: dict[str, str] | None = None,
    ) -> BaseTool | list[BaseTool] | None:
        """根据 RuntimeToolDescriptor 加载 builtin/api_tool/knowledge/skill 类型的 LangChain 工具。

        - builtin: 通过 ``builtin_provider_manager.get_tool(provider_name, tool_name)`` 加载
        - api: 查询 ApiTool 后通过 ``api_provider_manager.get_tool`` 加载
        - knowledge: 通过 ``RetrievalService.create_knowledge_retrieval_tool`` 加载
        - skill: 通过 ``SkillToolFactory`` 展开技能包工具列表
        - 其他 source_type 返回 None
        """
        if descriptor is None or self.app_config_service is None:
            return None

        source_type = (getattr(descriptor, "source_type", "") or "").lower()
        tool_id = getattr(descriptor, "tool_id", "") or ""
        runtime_name = getattr(descriptor, "runtime_name", "") or getattr(descriptor, "name", "") or ""

        try:
            if source_type in ("builtin", "builtin_tool"):
                # builtin 工具 ID 格式: "builtin:{provider_name}:{tool_name}"
                # provider_id 字段在 builtin 候选里存的就是 provider_name
                provider_name = getattr(descriptor, "provider_id", "") or getattr(descriptor, "provider_name", "") or ""
                tool_name = getattr(descriptor, "name", "") or ""
                if not provider_name or not tool_name:
                    # 回退到从 tool_id 解析
                    parts = tool_id.split(":", 2)
                    if len(parts) >= 3:
                        provider_name = provider_name or parts[1]
                        tool_name = tool_name or parts[2]
                if not provider_name or not tool_name:
                    logger.warning("builtin 工具缺少 provider_name/tool_name: %s", tool_id)
                    return None
                builtin_tool_cls = self.app_config_service.builtin_provider_manager.get_tool(
                    provider_name, tool_name
                )
                if builtin_tool_cls is None:
                    logger.warning("builtin 工具未找到: provider=%s tool=%s", provider_name, tool_name)
                    return None
                # 产物类工具（图片/视频/沙箱产物）靠 account_id 把结果落进文件中心；
                # 其余上下文（device_id/session_id/message_id/conversation_id/requester）
                # 按工厂签名过滤后透传——与预挂载路径同一口径，按需挂载不再"残废"。
                instance = build_builtin_tool(
                    builtin_tool_cls,
                    account_id=account_id,
                    params=_filter_tool_factory_params(builtin_tool_cls, tool_context or {}),
                )
                # 注入标准 tool_id：审计/治理/统计/观察期都用它归因。
                # descriptor 已带 tool_id 时优先用它（与候选池同源）。
                stamp_tool_id(
                    instance,
                    tool_id or make_tool_id("builtin", provider_name, tool_name),
                )
                return instance

            if source_type in ("api", "api_tool"):
                # api 工具 ID 格式: "api_tool:{api_tool_uuid}"
                entity_id = tool_id.split(":", 1)[1] if ":" in tool_id else ""
                if not entity_id:
                    logger.warning("api 工具 ID 缺少实体 ID: %s", tool_id)
                    return None
                from internal.model import ApiTool
                api_tool_record = self.db.session.query(ApiTool).filter(ApiTool.id == entity_id).first()
                if api_tool_record is None:
                    logger.warning("api 工具记录未找到: %s", entity_id)
                    return None
                from internal.core.tools.api_tools.entities import ToolEntity
                from internal.service.api_tool_resource_service import resolve_credential

                api_provider = api_tool_record.provider
                tool_entity = ToolEntity(
                    id=str(api_tool_record.id),
                    name=api_tool_record.name,
                    url=api_tool_record.url,
                    method=api_tool_record.method,
                    description=api_tool_record.description or "",
                    # 凭证统一从模型池 KEY 池解析；旧数据回退 api_tool_provider.headers
                    headers=(resolve_credential(api_provider)[0] if api_provider else []),
                    credential_key_id=(resolve_credential(api_provider)[1] if api_provider else ""),
                    parameters=api_tool_record.parameters or [],
                    resource_id=str(getattr(api_provider, "resource_id", "") or ""),
                    account_id=str(account_id or ""),
                    task_id=str(
                        (tool_context or {}).get("message_id")
                        or (tool_context or {}).get("task_id")
                        or ""
                    ),
                )
                api_instance = self.app_config_service.api_provider_manager.get_tool(tool_entity)
                stamp_tool_id(api_instance, tool_id or make_tool_id("api_tool", entity_id))
                return api_instance

            if source_type == "skill":
                return self._load_skill_tools(descriptor, account_id=account_id)

            if source_type == "knowledge":
                # knowledge 工具 ID 格式: "knowledge:{knowledge_base_id}"。
                # 例外：用户记忆检索工具的 ID 是 "knowledge:user_memory:{account_id}"
                # （tool_inventory_service._collect_user_memory_tools 生成）。
                # 此前没有对应分支 → UUID 解析失败、工具静默不加载（2026-11-20 实测
                # worker 反复 WARNING "knowledge_base_id 非法: user_memory:..."）。
                if str(tool_id or "").startswith("knowledge:user_memory:"):
                    memory_account = str(tool_id).split(":", 2)[2]
                    return self._build_user_memory_retriever_tool(memory_account)
                if self.retrieval_service is None:
                    logger.warning("knowledge 工具加载失败: RetrievalService 未注入, tool_id=%s", tool_id)
                    return None
                if not has_app_context():
                    logger.warning("knowledge 工具加载失败: 缺少 Flask application context, tool_id=%s", tool_id)
                    return None
                entity_id = tool_id.split(":", 1)[1] if ":" in tool_id else ""
                if not entity_id:
                    logger.warning("knowledge 工具 ID 缺少 knowledge_base_id: %s", tool_id)
                    return None
                try:
                    kb_uuid = UUID(str(entity_id))
                except (ValueError, TypeError):
                    logger.warning("knowledge 工具 knowledge_base_id 非法: %s", entity_id)
                    return None
                try:
                    account_uuid = UUID(str(account_id)) if account_id else None
                except (ValueError, TypeError):
                    account_uuid = None
                if account_uuid is None:
                    logger.warning("knowledge 工具加载失败: 缺少 account_id, tool_id=%s", tool_id)
                    return None
                flask_app = current_app._get_current_object()
                return self.retrieval_service.create_knowledge_retrieval_tool(
                    flask_app=flask_app,
                    knowledge_base_ids=[kb_uuid],
                    account_id=account_uuid,
                )

            logger.debug("未支持的工具 source_type=%s, 跳过", source_type)
            return None
        except Exception:
            logger.warning("加载非 MCP 工具失败: %s", tool_id, exc_info=True)
            return None

    def _build_user_memory_retriever_tool(self, account_id: str):
        """构造「用户记忆检索」工具（按需挂载路径）。

        与自动召回（turn_context 注入）互补：自动召回按当前问题注入，本工具让模型
        在需要时**主动**检索（例如「我之前说过几次要减肥？」）。
        返回文本而非结构化对象，便于模型直接引用。
        """
        from langchain_core.tools import Tool

        account_text = str(account_id or "").strip()

        def _retrieve(query: str = "") -> str:
            import json
            from uuid import UUID as _UUID

            from internal.service.memory.user_memory_recall import (
                recall_user_memory_for_chat,
            )

            try:
                outcome = recall_user_memory_for_chat(
                    account_id=_UUID(account_text),
                    query=str(query or "").strip(),
                    max_tokens=1200,
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning("用户记忆检索工具执行失败 account=%s", account_text, exc_info=True)
                return json.dumps({"ok": False, "error": str(exc)[:200]}, ensure_ascii=False)
            text = str(getattr(outcome, "text", "") or "").strip()
            if not text:
                return json.dumps(
                    {"ok": True, "memories": "", "note": "没有与该问题相关的记忆"},
                    ensure_ascii=False,
                )
            return json.dumps({"ok": True, "memories": text}, ensure_ascii=False)

        return Tool(
            name="user_memory_retriever",
            description=(
                "检索当前用户的历史记忆（偏好、事实、目标、事件等）。"
                "当用户问「你还记得…吗」「我之前说过什么」「我有什么偏好」时调用；"
                "query 传用户原话要点。"
            ),
            func=_retrieve,
        )

    def _load_skill_tools(self, descriptor, *, account_id: str = "") -> list[BaseTool]:
        """把 skill 类型候选展开为 LangChain 工具列表。"""
        from internal.core.skills import SkillExecutor, SkillToolFactory
        from internal.model import SkillPackage, SkillPackageVersion

        provider_id = (
            getattr(descriptor, "provider_id", "")
            or getattr(descriptor, "tool_id", "").split(":", 1)[-1]
        )
        if not provider_id:
            return []
        package = (
            self.db.session.query(SkillPackage)
            .filter(
                SkillPackage.id == provider_id,
                SkillPackage.enabled.is_(True),
            )
            .first()
        )
        if package is None:
            # **涌现技能分支**（2026-12-03）：用户自己涌现出的技能不存在于
            # `skill_package` 表（它在 Neo4j 图里），不能直接 return []——
            # 否则「并列召回」选中的涌现技能永远装不进工具池，
            # 用户看到"我的经验"被选中却什么也没发生。
            return self._load_emerged_skill_tool(
                skill_id=provider_id, account_id=account_id
            )
        version = (
            self.db.session.query(SkillPackageVersion)
            .filter(
                SkillPackageVersion.skill_package_id == package.id,
                SkillPackageVersion.version == package.current_version,
            )
            .first()
        )
        if version is None:
            return []
        manifest = version.manifest or {}
        package_payload = {
            "source_key": package.source_key,
            "skill_id": str(package.id),
            "name": package.name,
            "label": package.label,
            "executor_type": package.executor_type,
            "bundle": version.bundle or {},
            "version": version.version,
        }
        try:
            tools = SkillToolFactory(SkillExecutor()).build_tools(
                package_payload,
                manifest.get("tools") or [],
                runtime_context={"account_id": account_id},
            )
        except Exception:
            logger.warning("技能工具展开失败: source_key=%s", package.source_key, exc_info=True)
            return []

        if tools:
            return tools

        # 仅 prompt-only 技能（executor_type=prompt）走「指引加载器」：这类技能本就
        # 没有执行体（正文就是全部能力）。scf 技能无工具属**配置/同步问题**，返回空
        # 让"未同步"暴露出来，不静默降级成另一种形态。
        if str(getattr(package, "executor_type", "") or "").lower() != "prompt":
            return []
        from internal.core.skills import build_prompt_only_loader_tool, extract_skill_readme

        loader = build_prompt_only_loader_tool(
            skill_id=str(package.id),
            source_key=str(package.source_key or ""),
            name=str(package.name or ""),
            label=str(package.label or ""),
            description=str(package.description or ""),
            category=str(getattr(package, "category", "") or ""),
            readme=extract_skill_readme(
                bundle=getattr(version, "bundle", None),
                manifest=getattr(version, "manifest", None),
                package_readme=getattr(package, "readme", "") or "",
                fallback_description=getattr(package, "description", "") or "",
            ),
        )
        return [loader] if loader is not None else []

    def _load_emerged_skill_tool(
        self, *, skill_id: str, account_id: str = ""
    ) -> list[BaseTool]:
        """把「用户自己的涌现技能」装载为提示词加载器工具（2026-12-03）。

        与 prompt-only catalog skill **同构**：产出的同样是一个 `FunctionCallAgent`
        加载器，调用后把 `template`（用户验证过的 A→B→C 执行序列）注入本轮上下文。

        为什么复用同一个 loader 构造函数而不是新造一套：
        用户明确要求「涌现和系统的 Skills 并列」——并列意味着**同一种形态**，
        Agent 拿到的两份东西必须长得一样，才能自行融合
        （"系统是 A-C-B-D，用户是 A-B-C，我按 A-B-C-D 做"）。

        私有性：只按 `account_id` 对应的主体查（Neo4j 谓词保证），
        查不到/非本人一律返回空——他人涌现技能不可能被装载。
        """
        if not skill_id or not account_id:
            return []
        try:
            from internal.entity.memory_owner_entity import MemoryOwnerKey
            from internal.service.memory.skill_emergence import SkillEmergence

            owner_key = MemoryOwnerKey.for_user(account_id).to_key()
            # 与召回侧同口径（active + emerging）：召回选中了就必须能装载，
            # 两侧状态集合不一致会出现「选了但装不上」（2026-12-04 死锁修复）。
            skills = SkillEmergence().list_owner_skills(
                owner_key, statuses=("active", "emerging"), limit=50
            )
        except Exception:
            logger.warning(
                "涌现技能装载失败 skill_id=%s account=%s",
                skill_id,
                account_id,
                exc_info=True,
            )
            return []

        target = next(
            (item for item in skills if str(item.skill_id or "") == str(skill_id)),
            None,
        )
        if target is None:
            # 不在本人的 ACTIVE 列表里：可能是他人技能或被降级，拒绝装载
            logger.info(
                "涌现技能不可用（非本人或未激活）skill_id=%s account=%s",
                skill_id,
                account_id,
            )
            return []

        template = str(getattr(target, "template", "") or "").strip()
        description = str(getattr(target, "description", "") or "").strip()
        readme = template or description
        if not readme:
            logger.info("涌现技能无 template 也无 description，跳过 skill_id=%s", skill_id)
            return []

        from internal.core.skills import build_prompt_only_loader_tool

        loader = build_prompt_only_loader_tool(
            skill_id=str(target.skill_id or skill_id),
            source_key=f"emerged-{str(target.skill_id or skill_id)[:8]}",
            name=str(target.name or ""),
            label=str(target.name or "我的经验"),
            description=description or "用户在历史任务中验证过的执行流程",
            category="我的经验",
            readme=readme,
        )
        return [loader] if loader is not None else []

    def _load_mcp_tools_by_provider_ids(
        self, account_id, provider_ids: set[str]
    ) -> list[BaseTool]:
        """根据 MCP provider_id 集合加载对应的 LangChain 工具。"""
        try:
            from internal.model import McpProvider
            providers = (
                self.db.session.query(McpProvider)
                .filter(McpProvider.id.in_([str(pid) for pid in provider_ids]))
                .all()
            )
            mcp_bindings = []
            for provider in providers:
                mcp_bindings.append({
                    "provider_id": str(provider.id),
                    "name": provider.name,
                    "url": getattr(provider, "url", ""),
                    "command": getattr(provider, "command", ""),
                    "transport": getattr(provider, "transport", "http"),
                    # 加密值：工厂运行时解密。此前缺失导致带鉴权/自定义头的 MCP
                    # 经工具池动态挂载时加载 0 工具（2026-10-13 修复）。
                    "headers": list(getattr(provider, "headers", None) or []),
                    "tool_names": list(provider.tool_names or []),
                    "args": list(getattr(provider, "args", None) or []),
                    "env": dict(getattr(provider, "env", None) or {}),
                    "tool_schema": dict(getattr(provider, "tool_schema", None) or {}),
                    "timeout_seconds": int(getattr(provider, "timeout_seconds", None) or 30),
                    "enabled": True,
                })
            if not mcp_bindings or self.app_config_service is None:
                return []
            return self.app_config_service.get_langchain_tools_by_mcp_bindings(
                mcp_bindings, billing_context={"account_id": account_id}
            )
        except Exception:
            logger.warning("按 provider_id 加载 MCP 工具失败", exc_info=True)
            return []

    @staticmethod
    def _is_browser_interaction_request(query: str) -> bool:
        """判断请求是否必须走真实浏览器（登录/表单/验证码/动态网页）。

        命中后预挂载 browser_action，避免模型把「网页登录」误走
        web_extract / os_terminal / execute_code 抓 HTML 的绕路。
        """
        text = str(query or "").strip().lower()
        if not text:
            return False
        if re.search(r"https?://", text):
            return True
        # 裸域名也算网页意图；用负向环视排除邮箱里的域名（a@qq.com）
        if re.search(
            r"(?<![@\w.-])(?:[a-z0-9-]+\.)+(?:com|cn|ai|io|net|org|dev|app|co)\b",
            text,
        ):
            return True
        return any(
            keyword in text
            for keyword in (
                "网页登录",
                "登录网页",
                "浏览器",
                "打开网页",
                "打开网站",
                "网页操作",
                "填写表单",
                "填表",
                "验证码",
                "点击页面",
                "网页截图",
            )
        )

    @staticmethod
    def _is_os_automation_request(query: str) -> bool:
        """判断用户请求是否属于宿主机系统自动化任务。

        命中即在上游强制 single_agent_with_tools（带工具执行循环）——direct_answer
        没有工具循环，误判会让模型「只能嘴遁」：2026-10-07 实测「看桌面有哪些文件」
        未命中本判据、被指挥官判为 direct_answer，模型全程未调用 os_file_task，
        反而编出「受限于安全沙箱无法访问」拒绝用户。判据三类：
        清理类（原有）、本地设备指代类、系统操作关键词。
        """
        text = str(query or "").strip().lower()
        if not text:
            return False
        cleanup = (
            "清理" in text
            or "清除" in text
            or "整理" in text
            or "释放空间" in text
        )
        system_terms = (
            "c盘" in text
            or "磁盘" in text
            or "垃圾" in text
            or "临时文件" in text
            or "缓存" in text
            or "系统" in text
            or "下载" in text
            or "桌面" in text
        )
        if cleanup and system_terms:
            return True
        # 本地设备指代：「我(的)电脑/桌面/文档/下载」等带第一人称归属、明确指向用户
        # 本机的表述——读目录、找文件、打开文件都必须走本机工具，不应被降级为直答。
        # 仅匹配带归属的短语：泛指的「桌面端/桌面应用」不在此列（避免过度匹配）。
        if any(
            ref in text
            for ref in (
                "我的电脑",
                "我电脑",
                "本机",
                "我的桌面",
                "我桌面",
                "我的文件",
                "我的文档",
                "我的下载",
                "我下载",
                "电脑上",
            )
        ):
            return True
        return any(
            keyword in text
            for keyword in (
                "系统自动化",
                "自动化任务",
                "操作系统",
                "检查系统",
                "系统状态",
                "执行系统",
                "运行命令",
                "清理c盘",
                "清c盘",
            )
        )

    @staticmethod
    def get_background_task_status(account: Account, task_id: str) -> dict[str, Any]:
        """查询本机后台任务状态（前端轮询与 Agent task_id 查询共用入口）。

        通过账号解析桌面 bridge → worker ``/exec_status``，把 worker 状态转成与
        ``agent_progress`` 同构的展示载荷（command/cwd/shell/exit_code/output_preview/
        summary/background/task_id），前端可直接覆盖终端卡，不需要重新拉整条消息。
        """
        task_id = str(task_id or "").strip()
        if not task_id:
            return {"ok": False, "error": "task_id 不能为空"}
        from internal.core.agent.user_progress import build_tool_display_payload
        from internal.core.tools.builtin_tools.providers.worker_client import call_host_worker

        status = call_host_worker(
            {"task_id": task_id, "requester": str(account.id)},
            purpose="/exec_status",
            error_prefix="查询后台任务失败",
            timeout=30,
        )
        if not isinstance(status, dict) or not status.get("ok"):
            return {
                "ok": False,
                "error": str((status or {}).get("error") or "后台任务不可查询（可能已过期）"),
            }

        task_status = str(status.get("status") or "running")
        progress_status = (
            "running"
            if task_status == "running"
            else ("success" if task_status == "success" else "error")
        )
        result_payload = status.get("result") if isinstance(status.get("result"), dict) else None
        if result_payload:
            display = build_tool_display_payload(
                "os_terminal",
                json.dumps(result_payload, ensure_ascii=False, default=str),
                duration_ms=int(status.get("duration_ms") or 0),
            )
        else:
            display = {
                "tool_kind": "terminal",
                "command": str(status.get("command") or ""),
                "cwd": str(status.get("cwd") or ""),
                "shell": str(status.get("shell") or ""),
                "output_preview": str(status.get("output_preview") or ""),
                "output_lines": int(status.get("output_lines") or 0),
                "output_truncated": bool(status.get("output_truncated")),
                "summary": (
                    "后台任务运行中"
                    if task_status == "running"
                    else str(status.get("error") or "后台任务已结束")
                ),
            }
        display.update({"background": True, "task_id": task_id})
        return {
            "ok": True,
            "status": progress_status,
            "progress": {
                "stage": "tool",
                "status": progress_status,
                "duration_ms": int(status.get("duration_ms") or 0),
                "exit_code": status.get("exit_code"),
                **display,
            },
        }

    def chat(self, req: AssistantAgentChat, account: Account, invoke_from: str | None = None,
             checkpoint_thread_id: str = "", pre_authorized_tools: list[str] | None = None,
             resume: bool = False) -> Generator:
        """对话入口：注入记账上下文后执行 `_chat_impl`。

        记账归属（2026-12-14「记账上移到 LLM 层」）：本方法把发起人账号写进
        `model_failover_context`，LLM 层记账（language_model_service）据此把
        conductor / 摘要 / 标签等非 entry 级 LLM 用量归属到真实发起人，
        无需每个调用点自己传 account_id。退出（含生成器被关闭）时恢复原上下文。
        """
        from internal.service.model_failover_context import (
            get_model_failover_context,
            reset_model_failover_context,
            set_model_failover_context,
            trigger_kind_for_invoke_from,
        )

        _prev_billing_ctx = get_model_failover_context()
        _prev_trigger = (
            _prev_billing_ctx.trigger_kind if _prev_billing_ctx is not None else None
        )
        _billing_ctx_token = set_model_failover_context(
            account_id=account.id,
            conversation_id=getattr(_prev_billing_ctx, "conversation_id", None),
            invoke_from=invoke_from or "",
            entrypoint="assistant_agent",
            trigger_kind=(
                _prev_trigger
                if _prev_billing_ctx is not None
                else trigger_kind_for_invoke_from(invoke_from)
            ),
            activity_kind=(
                _prev_billing_ctx.activity_kind if _prev_billing_ctx is not None else ""
            ),
            activity_id=(
                _prev_billing_ctx.activity_id if _prev_billing_ctx is not None else None
            ),
        )
        try:
            yield from self._chat_impl(
                req,
                account,
                invoke_from=invoke_from,
                checkpoint_thread_id=checkpoint_thread_id,
                pre_authorized_tools=pre_authorized_tools,
                resume=resume,
            )
        finally:
            reset_model_failover_context(_billing_ctx_token)

    def _chat_impl(self, req: AssistantAgentChat, account: Account, invoke_from: str | None = None,
                   checkpoint_thread_id: str = "", pre_authorized_tools: list[str] | None = None,
                   resume: bool = False) -> Generator:
        """传递query与账号实现与辅助Agent进行会话

        Args:
            invoke_from: 调用来源标识（如定时任务传 InvokeFrom.SCHEDULE.value），
                用于消息/会话与正常对话作区分；不传默认 assistant_agent。
        """
        # 1.获取辅助Agent对应的id（DB 按名称解析，避免依赖 env 占位配置）
        assistant_agent_id = resolve_assistant_agent_app_id(self.db)

        # 2.获取当前会话信息（支持按conversation_id切换）
        #    允许集合含 schedule：定时任务会话可被打开并继续对话（用户在聚合卡里
        #    点进某次执行），续聊时新消息仍归属该会话。
        # 显式新建会话：忽略前端残留的 conversation_id / 账号当前会话指针，
        # 强制创建新会话（否则「新建会话」后的消息仍写入上一个会话）。
        new_conversation_field = getattr(req, "new_conversation", None)
        force_new = bool(
            getattr(new_conversation_field, "data", new_conversation_field)
        ) and not resume
        conversation = self._resolve_assistant_agent_conversation(
            account=account,
            conversation_id=(
                None
                if force_new
                else self._resolve_conversation_id(req.conversation_id.data)
            ),
            sync_active=True,
            allowed_invoke_from={
                InvokeFrom.ASSISTANT_AGENT.value,
                InvokeFrom.SCHEDULE.value,
            },
            force_new=force_new,
        )
        # 2.0 澄清上下文：上一轮如果问过用户问题，把它带到本轮执行 query。
        #    只影响 Conductor/Agent 输入；消息落库与记忆写入仍使用用户原话。
        agent_query = str(req.query.data or "")
        if not resume:
            try:
                from internal.service.clarification_context_service import (
                    ClarificationContextService,
                )

                pending_clarification = ClarificationContextService.consume(
                    conversation.id
                )
                agent_query = ClarificationContextService.build_query(
                    agent_query, pending_clarification
                )
            except Exception:
                logger.warning("加载澄清上下文失败（按无上下文处理）", exc_info=True)
        try:
            setattr(req, "agent_query", agent_query)
        except Exception:
            logger.debug("请求对象不支持附加 agent_query（忽略）", exc_info=True)
        # 2.0 生效来源**以会话自身为准**：续聊定时任务会话时，新消息仍标记为
        #     schedule（与同会话既有消息一致）。若沿用调用方传入的来源，同一会话
        #     会混入两种来源，导致"定时任务"标签、检索过滤与列表归属判断互相矛盾。
        invoke_from = (
            conversation.invoke_from or invoke_from or InvokeFrom.ASSISTANT_AGENT.value
        )

        # 2.05 会话已就绪 → 立即回写到 run（不要等 agent_start）。
        # 实测 2026-11-22：新会话从提交到 agent_start 之间有几十秒规划阶段，这期间
        # run.conversation_id 为空 → 组件状态栏不显示「工作中」、任务卡片点不动、
        # 会话列表里也找不到这条会话，用户完全不知道小钰在不在干活。
        _run_id = str(getattr(req, "_run_id", "") or "")
        if _run_id and getattr(conversation, "id", None):
            try:
                from app.http.module import injector as _injector

                from internal.service.chat_run_service import ChatRunService as _RunSvc

                _run_service = _injector.get(_RunSvc)
                _run_service.update_progress(
                    _run_id, conversation_id=str(conversation.id)
                )
                # 状态更新不会自动推帧：补一条合成 ping，让已订阅的客户端立刻拿到
                # conversation_id（任务胶囊/会话定位），不必等 agent_start 帧。
                # 合成帧不占事件游标（started_frame 里 synthetic=True）。
                _run_service.append_frame(
                    _run_id, _run_service.started_frame(_run_service.get(_run_id) or {})
                )
            except Exception:
                logger.debug(
                    "早期回写 run 会话失败 run_id=%s", _run_id, exc_info=True
                )

        # 2.1 会话级设备绑定：请求显式携带 device_id 时更新绑定（空串=解绑，缺省=不改动），
        #     返回本会话生效的绑定值，透传给本机工具（os_*/computer/browser）的注入点。
        bound_device_id = self._apply_conversation_device_binding(
            account,
            conversation,
            getattr(req, "device_id", None),
            client_type=self._req_text(getattr(req, "client_type", "")),
            query=self._req_text(getattr(req, "query", "")),
        )
        # 会话 `desktop_device_id` 是执行目标唯一事实源：
        # - NULL（含本次显式解绑）= 云端：禁止工具层自动挑默认设备；
        # - 非空 = 指定设备：只走该设备，离线不回退容器。
        execution_target = ExecutionTarget.from_conversation(conversation)

        # 进程级 checkpoint 的 thread_id 默认策略：调用方未显式指定时，
        # 若管理员在公共 AI 配置开启「会话级 Checkpoint 续跑」则以会话维度启用——
        # 同一会话（conversation）内的执行共享一条 checkpoint 链，崩溃后
        # 同会话重发请求可从断点续跑（LangGraph 节点边界，不重放已完成工具）。
        # 默认关闭：保持现有行为不变（不产生额外 Redis checkpoint 写入）。
        if not (checkpoint_thread_id or "").strip() and _is_checkpoint_by_conversation_enabled():
            checkpoint_thread_id = f"conv:{conversation.id}"

        # checkpoint 只保留最近 N 个：长会话每轮都会新增若干快照，不裁剪会让
        # Redis 单会话线性增长（TTL 只是兜底，不能阻止当天内爆量）。
        if checkpoint_thread_id and not resume:
            # 续跑必须保留待恢复的 checkpoint：裁剪会把它一起删掉
            self._prune_checkpoint_thread(checkpoint_thread_id)

        # 2.2 记忆召回在消息落库（计费归因上下文补全）之后启动，保证会话内
        #     记忆 LLM 调用能归因到当前 message_id；同时仍早于指挥官决策/工具装配。
        #     旧实现启动过早导致召回线程拿不到 message_id、扣费无消息归属。

        # 3.在落库前解析运行时模型能力，避免带图请求被静默降级
        llm, model_resolution = self._resolve_assistant_main_llm(
            image_urls=req.image_urls.data
        )
        resolved_model_name = ""
        if model_resolution is not None:
            effective_model_config = getattr(model_resolution, "effective_model_config", None) or {}
            resolved_model_name = str(effective_model_config.get("model", "") or "").strip()

        # 4.新建一条消息记录
        # 会话主键/类型必须在任何写入（结构化标题会 commit/expire 会话实例）前快照：
        # 落库后再读 conversation.id 会抛 DetachedInstanceError（真实冒烟实测）。
        _conversation_id_for_context = conversation.id
        _conversation_session_kind = str(
            getattr(conversation, "session_kind", "chat") or "chat"
        )
        import time as _time
        _chat_started_at = _time.perf_counter()
        # 首条消息落库前先写结构化标题（不依赖模型）：任何入口/任何中断路径
        # 都不会在列表与指代路由里留下英文哨兵；流收尾的 LLM 命名再增强。
        try:
            self.conversation_service.ensure_structured_conversation_title(
                conversation, req.query.data
            )
        except Exception:
            logger.debug("结构化会话标题写入失败（不阻断对话）", exc_info=True)
        message = self.create(
            Message,
            app_id=assistant_agent_id,
            conversation_id=_conversation_id_for_context,
            # 子会话（任务会话）统一标为 sub_agent：不进最近会话/搜索，
            # 也不写用户日记（记忆写入侧按 session_kind 再兜一层）。
            invoke_from=(
                "sub_agent"
                if _conversation_session_kind != "chat"
                else (invoke_from or InvokeFrom.ASSISTANT_AGENT.value)
            ),
            created_by=account.id,
            query=req.query.data,
            image_urls=req.image_urls.data,
            status=MessageStatus.NORMAL.value,
        )
        # 记账归属补全（2026-12-14）：LLM 层记账以 message_id 作为账单聚合键，
        # 让功能级消耗计入「本条消息 / 会话累计」；不 reset（外层 chat 统一恢复）。
        try:
            from internal.service.model_failover_context import (
                get_model_failover_context,
                set_model_failover_context,
                trigger_kind_for_invoke_from,
            )

            _ctx_before_message = get_model_failover_context()
            _trigger = (
                _ctx_before_message.trigger_kind
                if _ctx_before_message is not None
                else trigger_kind_for_invoke_from(invoke_from)
            )
            _activity_kind = (
                _ctx_before_message.activity_kind
                if _ctx_before_message is not None
                else ""
            )
            _activity_id = (
                _ctx_before_message.activity_id
                if _ctx_before_message is not None
                else None
            )
            set_model_failover_context(
                account_id=account.id,
                message_id=message.id,
                conversation_id=_conversation_id_for_context,
                invoke_from=invoke_from or InvokeFrom.ASSISTANT_AGENT.value,
                entrypoint="assistant_agent",
                trigger_kind=_trigger,
                activity_kind=_activity_kind,
                activity_id=_activity_id,
            )
        except Exception:
            logger.debug("记账上下文补全失败（忽略）", exc_info=True)
        # 2.2 记忆召回早启动（计费上下文/message_id 已就绪后启动，仍早于决策与工具装配）
        memory_recall_handle = self._start_user_memory_recall(
            account_id=account.id,
            query=req.query.data,
            conversation_id=str(_conversation_id_for_context),
        )
        # 计数器自增（长会话 COUNT(*) 的替代）；失败由读取侧回退 COUNT。
        try:
            self.conversation_service.bump_message_seq(conversation.id)
        except Exception:
            logger.debug("message_seq 自增失败（读取侧回退 COUNT）", exc_info=True)
        # 消息一落库就回写 run（conversation_id + message_id）：停止请求靠
        # run.message_id 找 message 落终态；若等 agent_start 才写，工具卡住时
        # 用户停止会拿不到 message_id → 消息永远停在 normal（2026-11-25 实测）。
        _early_run_id = str(getattr(req, "_run_id", "") or "")
        if _early_run_id and getattr(message, "id", None):
            try:
                from app.http.module import injector as _early_injector

                from internal.service.chat_run_service import ChatRunService as _EarlyRunSvc

                _early_injector.get(_EarlyRunSvc).update_progress(
                    _early_run_id,
                    conversation_id=str(conversation.id),
                    message_id=str(message.id),
                )
            except Exception:
                logger.debug(
                    "早期回写 run message_id 失败 run_id=%s",
                    _early_run_id,
                    exc_info=True,
                )
        # B-7 单槽撤销：用户发出新指令即覆盖上一步可撤销动作。
        try:
            from internal.service.agent_undo_service import AgentUndoService

            AgentUndoService(db=self.db).supersede_current(
                account.id, conversation.id
            )
        except Exception:
            logger.warning("覆盖撤销槽位失败（不影响新指令）", exc_info=True)

        # 注册 CancelToken：直接调用方（非任务化 SSE）断开时（GeneratorExit）由
        # finally 块取消；任务化对话由 Celery 消费到终态，不受 HTTP 断连影响。
        # 显式 stop 仍会取消，避免用户主动停止后继续烧 token。
        # 外部检查接 Redis 停止标记：任务化后「停止」请求在 API 进程，而 Agent
        # 在 Celery 进程执行，仅靠内存 Event 取消不到；LLM 流/工具循环通过
        # is_cancelled() 的节流外部检查即可跨进程收口。
        # 墙钟死线（可选）：默认 0 = 不设硬上限（对齐 ZCode——长程任务可以合法
        # 跑很久，硬顶会误杀构建/仿真/批量任务）。只有 admin 明确配置
        # `agent_hard_runtime_seconds > 0` 时才启用；无进展由 stall 提醒负责。
        hard_runtime_seconds = resolve_agent_hard_runtime_seconds()
        chat_started_at = time.monotonic()
        chat_deadline = (
            chat_started_at + hard_runtime_seconds if hard_runtime_seconds > 0 else 0.0
        )
        # 软预算（80%）：只在配置了硬上限时提示模型收尾；默认无硬顶 = 无软截止。
        soft_deadline = (
            chat_started_at + hard_runtime_seconds * 0.8
            if hard_runtime_seconds > 0
            else 0.0
        )

        def _external_cancel_check() -> bool:
            if self._is_stop_requested(message.id):
                return True
            if chat_deadline and time.monotonic() > chat_deadline:
                logger.warning(
                    "Agent 超过绝对硬上限（admin 显式配置），触发停止: message_id=%s limit=%ss",
                    message.id,
                    hard_runtime_seconds,
                )
                return True
            return False

        cancel_token = CancelToken(external_check=_external_cancel_check)
        self.register_cancel_token(message.id, cancel_token)

        # 流开始帧（首字节）：在路由/模型决策之前把停止句柄交给前端。
        # 直答/单智能体/多智能体三条路径的分支都发生在这之后，因此三条路径的
        # 第一帧都是它；前端凭其中的 task_id 可在生成中途调用 stop。
        yield self._stream_start_frame(message, conversation)

        # 规划阶段进度：上下文构建 + 指挥官决策可能持续数十秒（实测 2026-11-23
        # 视频分析类请求 76s），此前这段时间用户只看到「正在思考」，不知道在干什么。
        # 该帧随 run 事件流回放，刷新/换端也能看到；阶段为 thought + narration，
        # 不占用 plan 卡（真实计划由 todo 工具结果原地更新）。
        try:
            from internal.core.agent.user_progress import (
                ProgressStage,
                ProgressStatus,
                build_progress_thought,
            )

            planning_text = "先理一下你的需求，再决定怎么执行"
            planning_thought = build_progress_thought(
                task_id=message.id,
                event_id=uuid.uuid4(),
                stage=ProgressStage.THOUGHT,
                status=ProgressStatus.RUNNING,
                text=planning_text,
                narration={"kind": "thought", "text": planning_text},
            )
            planning_payload = {
                "id": str(planning_thought.id),
                "task_id": str(planning_thought.task_id),
                "event": QueueEvent.AGENT_PROGRESS.value,
                "thought": "",
                "observation": "",
                "tool": "",
                "tool_input": planning_thought.tool_input or {},
                "answer": "",
                "conversation_id": str(conversation.id),
                "message_id": str(message.id),
                "latency": 0,
                "total_token_count": 0,
            }
            yield (
                f"event: {QueueEvent.AGENT_PROGRESS.value}\n"
                f"data:{json.dumps(planning_payload, ensure_ascii=False)}\n\n"
            )
        except Exception:
            logger.debug("规划阶段进度帧发布失败（忽略）", exc_info=True)

        # 停止请求可能早于任何执行（刚提交就停 / 排队期间停）：不再启动
        # 指挥官与模型，直接收口，避免「已停止但仍在跑」。
        if cancel_token.is_cancelled():
            self._persist_stopped_answer_fallback(message)
            yield f"event: {QueueEvent.AGENT_END.value}\ndata:{json.dumps({'id': str(message.id), 'conversation_id': str(conversation.id), 'message_id': str(message.id)}, ensure_ascii=False)}\n\n"
            return

        routing_decision = None
        os_automation_request = self._is_os_automation_request(req.query.data)
        browser_request = self._is_browser_interaction_request(req.query.data)
        if os_automation_request:
            # 系统自动化任务固定走带工具的单 Agent，避免模型/指挥官不支持结构化输出时
            # 被降级成 direct_answer 而无法调用 os_file_task / os_recycle_bin。
            routing_decision = {
                "intent": "tool_task",
                "execution_mode": "single_agent_with_tools",
                "complexity": "medium",
                "needs_tools": True,
                "needs_agent": True,
                "needs_multi_agent": False,
                "reasoning_effort": "medium",
                "recommended_model_tier": "2",
                "risk_level": "medium",
                "reason": "os_automation_request",
                "cost_policy": {"allowed": True},
            }
        if resume:
            # 断点续跑不重新规划：沿用原会话/原 checkpoint，避免换模型/换模式
            # 导致图结构不匹配（thread 按 agent 类型隔离）。
            routing_decision = {
                "intent": "resume",
                "execution_mode": "single_agent_with_tools",
                "complexity": "unknown",
                "needs_tools": True,
                "needs_agent": True,
                "needs_multi_agent": False,
                "reasoning_effort": "medium",
                "recommended_model_tier": "2",
                "risk_level": "safe",
                "reason": "从断点继续执行（不重新规划）",
                "cost_policy": {"allowed": True},
            }
        # 5.构建三层混合上下文（近期原文层/远期摘要层/关键事实层）
        # 记忆检索不发送 progress thought，直接融入到 Agent 上下文
        # 单一权威：所有入口只经 ContextOrchestrator 取上下文。
        # 顺序要求：上下文必须在**指挥官决策之前**构建——指挥官要判断「上一轮那个文件」
        # 之类的指代，看不到历史就只能判成需澄清/拒绝（2026-11-14 实测）。
        orchestrator = ContextOrchestrator(
            db=self.db,
            conversation=conversation,
            model_instance=llm,
            language_model_service=self.language_model_service,
        )
        bundle = orchestrator.build_turn(
            conversation.id,
            req.query.data,
            account,
            message_id=str(message.id),
        )
        history = bundle.recent_messages
        # 历史消息里的图片是 1 小时有效的预签名 URL，过期后上游供应商取图拿到
        # 403 就会**拒绝整个请求**（2026-11-30 生产 run 9f917fdb：用户一小时前
        # 传过图，之后问任何与图无关的问题都 400）。出口处统一按对象 key 重签，
        # 与文本侧 refresh_asset_urls_in_text 同属单一权威入口。
        try:
            from internal.lib.asset_url_resolver import refresh_history_asset_urls

            history = refresh_history_asset_urls(history)
        except Exception:
            logger.warning("刷新历史图片 URL 失败，使用原历史", exc_info=True)
        distant_summary = bundle.distant_summary
        # 规则判定 none（纯确认/寒暄/时间天气）时连历史摘要也不注入：
        # 否则 agent 的记忆节点仍会用摘要发出「翻了翻之前的记录」，
        # 用户看到「收到」也在回忆（2026-11-24 实测）。判定收敛在 recall_gate。
        try:
            from internal.service.memory.recall_gate import rule_need

            ruled = rule_need(str(req.query.data or ""))
            if ruled is not None and ruled.skip:
                distant_summary = ""
        except Exception:
            logger.debug("召回规则判定失败，保留历史摘要", exc_info=True)
        # 模块级纯函数（不是 ContextOrchestrator 的静态方法）：格式化不依赖实例，
        # 也不应被入口处的构造替身牵连。
        from internal.core.context.orchestrator import format_history_text

        conversation_summary = format_history_text(history)

        # 路由统一入口：不再在此直连 conductor.plan()。旧实现（直连 plan +
        # to_routing_decision_dict）会丢失 tool_subset / 成本策略 /
        # 路由日志，构成与 OrchestratorService 并行的第二套实现（违反"禁止平行机制"）。
        # 现统一交由 OrchestratorService.decide() 产出：其内部统一调用
        # conductor.decide()（补齐工具子集、成本策略与路由日志），不再有第二套规则链路。
        if routing_decision is None and self.orchestrator_service is not None:
            try:
                # 推理强度完全交给入口指挥官按任务复杂度/意图决策，调用方不下发提示。
                # 指挥官/分类器同样走模型池；绑定的模型/Key 失效时也必须自动转移
                # 并写 admin 观测，而不是让整轮对话在路由阶段就失败。
                from internal.service.model_failover_context import (
                    inherited_billing_attrs,
                    model_failover_scope,
                )

                with model_failover_scope(
                    account_id=account.id,
                    message_id=message.id,
                    conversation_id=conversation.id,
                    invoke_from=invoke_from or InvokeFrom.ASSISTANT_AGENT.value,
                    entrypoint="orchestrator",
                    **inherited_billing_attrs(),
                ):
                    decision_result = self.orchestrator_service.decide(
                        agent_query,
                        account_id=account.id,
                        conversation_id=conversation.id,
                        message_id=message.id,
                        image_urls=req.image_urls.data,
                        invoke_from=invoke_from or InvokeFrom.ASSISTANT_AGENT.value,
                        conversation_summary=conversation_summary,
                    )
                routing_log_id = getattr(decision_result, "routing_log_id", None)
                routing_decision = decision_result.to_dict()
                if routing_log_id:
                    routing_decision["routing_log_id"] = str(routing_log_id)
            except Exception as exc:
                logger.warning("辅助 Agent 调度决策失败，继续原流程: %s", exc)

        if routing_decision is not None:
            logger.info(
                "辅助 Agent 路由决策 intent=%s execution_mode=%s complexity=%s model_tier=%s risk=%s",
                routing_decision.get("intent"),
                routing_decision.get("execution_mode"),
                routing_decision.get("complexity"),
                routing_decision.get("recommended_model_tier"),
                routing_decision.get("risk_level"),
            )
        # 记忆基座重复任务检测：同应用相似需求高频出现时建议创建定时任务
        try:
            from internal.service.task_dedup_service import TaskDedupService
            suggestion = TaskDedupService().check_suggestion(
                account.id, assistant_agent_id, req.query.data, conversation.id,
            )
            if suggestion:
                yield "event: schedule_suggestion\ndata:" + json.dumps(suggestion) + "\n\n"
        except Exception as dedup_exc:
            logger.debug("定时任务建议检测跳过: %s", dedup_exc)

        # 5.1 记忆读回闭环：对话时召回用户长期记忆（Digest/记忆检索）注入 Agent。
        # 采用"尽力而为、绝不阻塞"策略：召回在会话开始处已启动（见 2.2），此处只取回；
        # 记忆引擎关闭、Neo4j/向量库不可用、检索超时均静默降级为空，不影响主回复流。
        # 等待预算按指挥官复杂度动态放宽：simple 2.5s / moderate 6s / complex 10s。
        # 未知复杂度传 None → 沿用 MemoryRecallPolicy 按提问类型算出的预算。
        _deep_recall_requested = False
        recall_wait_budget = _recall_wait_budget_for_complexity(
            None if routing_decision is None else routing_decision.get("complexity")
        )
        # 深回忆覆盖（2026-11-14）：用户**显式**说「你是不是忘了 / 再仔细想想 /
        # 我说过什么」时，用深回忆预算（20s）而不是复杂度档（2.5–10s）——
        # 用户让你好好想，却被 2.5s 截断，等于没想。判定走 MemoryRecallPolicy
        # 的单一权威 `is_deep_recall`，此处不得另写关键词表。
        try:
            from internal.service.memory.recall_policy import (
                DEEP_RECALL_BUDGET_SECONDS,
                MemoryRecallPolicy,
            )

            _deep_recall_requested = MemoryRecallPolicy.is_deep_recall(req.query.data)
            if _deep_recall_requested:
                recall_wait_budget = DEEP_RECALL_BUDGET_SECONDS
                logger.info(
                    "记忆召回：用户显式要求深回忆，等待预算提升到 %.0fs",
                    recall_wait_budget,
                )
        except Exception:
            logger.warning("深回忆预算判定失败（沿用复杂度档）", exc_info=True)
        logger.info(
            "记忆召回等待预算 %.1fs（复杂度=%s）",
            recall_wait_budget if recall_wait_budget is not None else -1.0,
            None if routing_decision is None else routing_decision.get("complexity"),
        )
        _recall_join_started = time.perf_counter()
        memory_recall = memory_recall_handle.result(recall_wait_budget)
        # 观测（2026-11-14）：记录「join 的实际等待」——≈0 说明召回在指挥官决策
        # 期间已跑完，用户额外等待为零。指标见 /memory/health 的 recall_wait。
        try:
            from internal.service.memory.recall_stats import record_recall_wait

            record_recall_wait(
                recall_wait_ms=(time.perf_counter() - _recall_join_started) * 1000.0,
                budget_s=recall_wait_budget,
                deep_recall=bool(_deep_recall_requested),
            )
        except Exception:
            logger.debug("召回等待指标上报失败（忽略）", exc_info=True)
        user_memory_text = memory_recall.text
        user_goals_text = ""
        # P1-7：活跃长期目标进入上下文，让 Agent 能围绕目标主动对齐。
        # 外部资讯查询（新闻/天气/搜索等）不注入目标。
        # 2026-12-18 起目标作为 TurnContext 独立 section，不再拼进 user_memory_text
        # （否则它会进入记忆召回文本与「回忆 N 条」进度载荷，混淆语义）。
        try:
            from internal.service.memory.recall_policy import MemoryRecallPolicy
            from app.http.app import injector
            from internal.service.user_goal_service import UserGoalService

            plan = MemoryRecallPolicy.build(
                str(req.query.data or ""), str(account.id)
            )
            if plan.include_goals:
                goals_context = injector.get(UserGoalService).build_context(account.id)
                if goals_context:
                    user_goals_text = str(goals_context or "").strip()
        except Exception:
            logger.warning("注入长期目标上下文失败（不影响对话）", exc_info=True)
        # 模糊提问（rerank top1 < 1%，召回里最相关那条也是错的）：不硬猜，
        # 下发 A/B 澄清卡片；同时把「先反问确认」的指令放进记忆段，让回复本身
        # 就是一个问句（卡片只是快捷入口，第三个是用户自定义输入）。
        #
        # **澄清优先于机密确认**（2026-11-11 冒烟实测）：两者同时弹会让用户面对
        # 「选哪件事」和「是否允许读取密码」两张卡，模型还会追问机密授权。
        # 既然当前根本判不出指哪件事，就不该顺手注入任何记忆正文、也不该要授权。
        if memory_recall.needs_clarify:
            clarify = memory_recall.clarify_payload()
            labels = [str(o.get("label") or "") for o in clarify.get("options") or []]
            user_memory_text = (
                "用户这句话指代不明，记忆里有多件可能相关的事。"
                "本轮**先反问确认**，不要猜着回答：用一句话问清他指的是哪件事，"
                "并列出这两个选项：" + " / ".join(labels) + "。"
            )
            # 与旧行为一致：指代不明时不同时注入长期目标，避免模型猜错方向
            user_goals_text = ""
            yield self._memory_clarify_frame(memory_recall)
        elif memory_recall.needs_confirmation:
            # 命中机密记忆（身份证/手机号/密码等）且未获授权：先发结构化确认卡片，
            # 用户点「允许读取」后同一批记忆在 TTL 内可直接注入（见 confidential_gate）。
            yield self._memory_confirmation_frame(memory_recall)

        # 5.1 新动态来源（方案 B）：工作项/日程/后台任务/主动动态/工作台草稿。
        # 统一经 TurnContextSourceService 加载；来源服务在非 USER_ACCOUNT 入口直接短路。
        turn_context_sections: list[dict] = []
        turn_context_dropped: list[dict] = []
        try:
            from internal.core.agent.conversation_profiles import (
                entry_kind_for_invoke_from,
            )
            from internal.core.context.orchestrator import (
                ContextOrchestrator as _CoreContextOrchestrator,
            )
            from internal.core.agent.turn_context import build_turn_context_model
            from internal.service.turn_context_source_service import (
                TurnContextSourceService,
            )

            raw_invoke = str(getattr(invoke_from, "value", invoke_from) or "assistant_agent")
            turn_context_entry_kind = entry_kind_for_invoke_from(raw_invoke)
            if not memory_recall.needs_clarify:
                turn_context_sections, turn_context_dropped = (
                    TurnContextSourceService(
                        db=self.db,
                        redis_client=getattr(self, "redis_client", None),
                    ).load_sources(
                        account_id=account.id,
                        conversation_id=conversation.id,
                        query=str(req.query.data or ""),
                        entry_kind=turn_context_entry_kind,
                    )
                )
            turn_context_ledger = build_turn_context_model(
                long_term_memory=distant_summary,
                user_memory=user_memory_text,
                user_goals=user_goals_text,
                entry_kind=turn_context_entry_kind,
                extra_sections=turn_context_sections,
                dropped_sections=turn_context_dropped,
            ).ledger()
            _CoreContextOrchestrator.merge_message_ledger_section(
                self.db, message.id, "turn_context", turn_context_ledger
            )
        except Exception:
            logger.warning("加载 TurnContext 新来源失败（不影响对话）", exc_info=True)

        # 6.构建首页助手运行时工具
        # 平台会话维度上下文随请求绑定：session_id=conversation_id，
        # conversation_turn=该用户消息轮次边界（conversation_id:message_id），
        # 供 os_file_task/os_snapshot 写前快照标记与 rollback_turn 按轮回滚。
        tool_context = _build_tool_context(
            account_id=account.id,
            session_id=str(conversation.id),
            conversation_turn=f"{conversation.id}:{message.id}",
            message_id=str(message.id),
            conversation_id=str(conversation.id),
            device_id=bound_device_id,
        )
        # 子代理工具只在「有主代理循环」的单 Agent 链路挂载：multi_agent 由编排器
        # 拆任务、没有主代理可派单，定时任务不开放派单。
        _subagent_tool_mode = str(
            (routing_decision or {}).get("execution_mode") or "single_agent"
        )
        prebound_tools = self._build_assistant_runtime_tools(
            account.id,
            invoke_from=invoke_from,
            session_id=str(conversation.id),
            conversation_turn=f"{conversation.id}:{message.id}",
            message_id=str(message.id),
            conversation_id=str(conversation.id),
            device_id=bound_device_id,
            include_subagents=(
                str(invoke_from or "") != InvokeFrom.SCHEDULE.value
                and _subagent_tool_mode
                not in ("multi_agent", "multi_agent_parallel", "multi_agent_sequential")
            ),
        )

        # 浏览器意图：把 browser_action 预挂载，避免模型在 web_extract /
        # os_terminal / execute_code 之间绕路（登录/表单/验证码只能走真实浏览器）。
        if self._is_browser_interaction_request(req.query.data):
            try:
                browser_factory = (
                    self.app_config_service.builtin_provider_manager.get_tool(
                        "browser_automation", "browser_action"
                    )
                    if self.app_config_service is not None
                    else None
                )
                if browser_factory is not None and not any(
                    getattr(tool, "name", "") == "browser_action" for tool in prebound_tools
                ):
                    prebound_tools.append(
                        browser_factory(
                            requester=str(account.id),
                            device_id=bound_device_id,
                            session_id=str(conversation.id),
                        )
                    )
                    logger.info(
                        "浏览器意图：已预挂载 browser_action conversation=%s", conversation.id
                    )
            except Exception:
                logger.warning("预挂载浏览器自动化工具失败", exc_info=True)

        # 6.0 工具池治理挂载：读取 orchestrator 决策的 tool_subset，与固有工具合并
        tools = self._mount_runtime_tools(
            prebound_tools=prebound_tools,
            routing_decision=routing_decision,
            account_id=str(account.id),
            message_id=str(message.id),
            tool_context=tool_context,
            # 装配位置过滤：云端会话不挂载 local_device 子池（本机类）工具。
            execution_target=execution_target,
        )
        # 工具数量上限是 20，selected_tools 先于 prebound 被截断；浏览器意图
        # 必须保证 browser_action 在最终工具表里（否则模型只能嘴遁/绕路）。
        if browser_request and not any(
            getattr(tool, "name", "") == "browser_action" for tool in tools
        ):
            browser_tool = next(
                (
                    tool
                    for tool in prebound_tools
                    if getattr(tool, "name", "") == "browser_action"
                ),
                None,
            )
            if browser_tool is not None:
                tools.append(browser_tool)
                logger.warning(
                    "browser_action 被工具数量上限截断，已强制补回 conversation=%s",
                    conversation.id,
                )

        # 7.构建辅助Agent专用智能体。根据路由决策的 execution_mode 选择执行路径：
        # 深度思考是否启用完全由入口指挥官决策（见上方 decide 调用）：指挥官判定
        # execution_mode=deep_thinking 时自动执行深度思考（用户无需手动开关，避免
        # 开了不关导致简单问题也烧钱）；用户请求里的 reasoning_effort 仅调试入口可显式指定，
        # 主对话链路由指挥官决定思考强度。
        # 浏览器意图不允许降级成 direct_answer（否则模型没有工具只能嘴遁，实测会
        # 编造“无法访问/受限”）。已有工具循环由 browser_action 承担。
        if browser_request and isinstance(routing_decision, dict):
            if str(routing_decision.get("execution_mode") or "") == "direct_answer":
                routing_decision["execution_mode"] = "single_agent_with_tools"
                routing_decision["needs_tools"] = True
                routing_decision["reason"] = (
                    f"{routing_decision.get('reason') or ''}；浏览器任务强制带工具执行"
                ).strip("；")
        execution_mode = routing_decision.get("execution_mode") if routing_decision else None

        # 6.5 附件预处理（2026-12-04）：音频/视频/文档交给「视觉模型看完写成文字」，
        # 主 LLM 只吃精炼文本 + 少量关键帧。三条执行路径共用同一份 digest，
        # 避免「直答能读到附件、Agent 模式读不到」的分叉。
        #
        # 为什么放在这里：附件解析要调视觉模型/ASR（几秒到几分钟），必须在开始下发
        # SSE 帧之前算完，否则用户会先看到「开始思考」再长时间卡住。
        attachment_text = ""
        attachment_notes: list[str] = []
        # 文档附件的显示名（供记忆写入记录「用户发过哪些文档」）；解析失败时用 key 兜底
        attachment_document_names: list[str] = []
        # 统一走 `attachment_context.prepare_attachment_context`（**唯一实现**）：
        # 主链路 / 应用调试 / 公开应用三个入口共用同一份解析逻辑，避免
        # 「首页能读文档、应用调试读不到」这类分叉（2026-12-05 审计）。
        from internal.core.agent.attachment_context import prepare_attachment_context

        _attachment_ctx = prepare_attachment_context(
            req=req,
            account_id=str(account.id),
            # 设备侧本地文件（local:// 前缀）需要 device_id 才能取字节；
            # 桌面端选中的本机大文件走这条路径，不上传原文件
            device_id=bound_device_id or "",
            # 会话授权：用户主动选的本机文件会登记「所在目录」为该会话的
            # 可读范围（带 TTL），worker 侧据此放行
            session_id=str(conversation.id),
        )
        attachment_text = _attachment_ctx.text
        attachment_notes = list(_attachment_ctx.notes)
        attachment_document_names = list(_attachment_ctx.document_names)
        # 关键帧并入本轮图片：让主模型能看到少量关键画面
        if _attachment_ctx.keyframes:
            try:
                _existing_images = list(
                    getattr(getattr(req, "image_urls", None), "data", []) or []
                )
                req.image_urls.data = _existing_images + list(_attachment_ctx.keyframes)
            except Exception:
                logger.debug("关键帧并入 image_urls 失败（忽略）", exc_info=True)

        if attachment_notes:
            # 让用户知道附件被如何处理（摘要/部分失败），而不是静默
            try:
                yield "event: attachment_notes\ndata:" + json.dumps(
                    {"notes": attachment_notes}, ensure_ascii=False
                ) + "\n\n"
            except Exception:
                logger.debug("下发附件处理说明失败（忽略）", exc_info=True)


        if routing_decision is not None:
            if not routing_decision.get("cost_policy", {}).get("allowed", True):
                insufficient_text = "账户余额不足，无法执行此任务。请充值或兑换会员后再试。"
                yield from self._stream_insufficient_balance(insufficient_text)
                # 消息正文必须落库：只发 error 帧时刷新后消息为空白（2026-11-14 实测）。
                # 同时补 agent_message 帧，让当前会话立即显示可读原因。
                yield f"event: {QueueEvent.AGENT_MESSAGE.value}\ndata:{json.dumps({'answer': insufficient_text, 'id': str(message.id), 'conversation_id': str(conversation.id), 'message_id': str(message.id)}, ensure_ascii=False)}\n\n"
                # 补上 AGENT_END 事件和持久化，避免孤儿 Message
                yield f"event: {QueueEvent.AGENT_END.value}\ndata:{json.dumps({'id': str(message.id), 'conversation_id': str(conversation.id), 'message_id': str(message.id)}, ensure_ascii=False)}\n\n"
                self._persist_assistant_thoughts(
                    account, assistant_agent_id, conversation, message,
                    [{
                        "id": str(message.id),
                        "task_id": str(message.id),
                        "event": QueueEvent.AGENT_MESSAGE.value,
                        "thought": "assistant_agent",
                        "observation": insufficient_text,
                        "answer": insufficient_text,
                        "latency": round(time.perf_counter() - _chat_started_at, 3) if _chat_started_at else 0,
                        "total_token_count": 0,
                    }],
                    routing_decision, _chat_started_at, resolved_model_name=resolved_model_name,
                )
                return
            if execution_mode == "direct_answer":
                yield from self._stream_direct_answer(req, account, conversation, message, routing_decision, _chat_started_at, llm=llm, tools=tools, user_memory_text=user_memory_text, user_goals_text=user_goals_text, turn_context_sections=turn_context_sections, invoke_from=invoke_from or "", cancel_token=cancel_token, history=history, distant_summary=distant_summary, attachment_text=attachment_text, attachment_document_names=attachment_document_names)
                # 与 single_agent 分支一致：从 message._collected_thoughts 读取流式期间
                # 收集的 AgentThought（推理链/工具调用等），避免 reload 时思考内容丢失
                collected_thoughts = getattr(message, '_collected_thoughts', None) or []
                # 推理链已包含完整思考过程（thought=reasoning_content），
                # 不再额外持久化 routing_decision 占位 thought，避免出现重复思考卡片
                if isinstance(routing_decision, dict):
                    message.routing_log_id = routing_decision.get("routing_log_id")
                    message.routing_decision = routing_decision
                self._persist_assistant_thoughts(
                    account, assistant_agent_id, conversation, message,
                    collected_thoughts, None, _chat_started_at,
                    resolved_model_name=resolved_model_name,
                    skip_summary=bool(getattr(message, "_user_stopped", False)),
                )
                return
            if execution_mode in ("multi_agent", "multi_agent_parallel", "multi_agent_sequential"):
                logger.info(
                    "多智能体执行开始 execution_mode=%s agents=%s",
                    execution_mode,
                    len((routing_decision.get("task_plan_summary") or {}).get("agents") or []),
                )
                # 多智能体同样要从 SSE 帧收集思考：此前的 finally 直接引用单智能体
                # 分支的局部变量 `sse_collected_thoughts`，多智能体一跑就 NameError，
                # 导致思考不落库、任务详情只剩被截断的摘要（2026-11-24 截图复现）。
                sse_collected_thoughts: list = []
                try:
                    for _chunk in self._stream_multi_agent(
                        req, account, conversation, message, routing_decision, llm, tools, history,
                        distant_summary=distant_summary,
                        user_memory_text=user_memory_text,
                        user_goals_text=user_goals_text,
                        turn_context_sections=turn_context_sections,
                        invoke_from=invoke_from,
                        cancel_token=cancel_token,
                        tool_context=tool_context,
                        execution_target=execution_target,
                        soft_deadline=soft_deadline,
                        attachment_text=attachment_text,
                        attachment_document_names=attachment_document_names,
                    ):
                        self._collect_thought_from_frame(
                            _chunk, sse_collected_thoughts
                        )
                        yield _chunk
                finally:
                    # 只有异常/客户端断开才写跨进程停止标记；正常完成写标记会让
                    # 同一 message 的后续检查（重试/续跑）误以为已被停止。
                    self._terminate_agent_if_running(
                        message.id,
                        account.id,
                        cancel=sys.exc_info()[0] is not None,
                    )
                    collected_thoughts = self._merge_collected_thoughts(
                        getattr(message, "_collected_thoughts", None) or [],
                        sse_collected_thoughts,
                    )
                    self._persist_assistant_thoughts(
                        account, assistant_agent_id, conversation, message,
                        collected_thoughts, routing_decision,
                        _chat_started_at, resolved_model_name=resolved_model_name,
                        client_disconnected=sys.exc_info()[0] is GeneratorExit,
                        skip_summary=bool(getattr(message, "_user_stopped", False)),
                    )
                return
            if execution_mode == "reject_or_confirm":
                # 指挥官判定该请求应拒绝或需用户澄清：输出文案并终止执行，不再落到单智能体。
                logger.warning(
                    "辅助 Agent 路由决策标记拒绝/需确认，终止执行: intent=%s",
                    routing_decision.get("intent"),
                )
                reject_thoughts = []
                yield from self._stream_reject_or_confirm(
                    routing_decision,
                    message_id=message.id,
                    conversation_id=conversation.id,
                    thoughts_out=reject_thoughts,
                )
                yield f"event: {QueueEvent.AGENT_END.value}\ndata:{json.dumps({'id': str(message.id), 'conversation_id': str(conversation.id), 'message_id': str(message.id)}, ensure_ascii=False)}\n\n"
                if isinstance(routing_decision, dict):
                    message.routing_log_id = routing_decision.get("routing_log_id")
                    message.routing_decision = routing_decision
                self._persist_assistant_thoughts(
                    account, assistant_agent_id, conversation, message, reject_thoughts, routing_decision,
                    _chat_started_at, resolved_model_name=resolved_model_name,
                )
                # 澄清/拒绝分支也要写记忆（2026-12-02 生产实测缺陷）。
                #
                # 该分支此前**直接 return，完全不写记忆**。但用户的陈述是真实的：
                #   「我徒弟小李刚来半年」→ 指挥官判 reject_or_confirm / 反问
                #   → 回答「想让我帮你们做点什么？」→ **这条事实永久丢失**
                # 并发实测：12 条里 2–3 条走这条路径，用户说了却一条都没记住。
                #
                # 只把用户原话当「query」交给写入链路，反问文本作为 answer 占位：
                # `_write_diary` 会记成「用户问过：…」（流水无害），而长期记忆路径
                # 正常提炼用户事实（identity/relationship 等）。
                try:
                    # 注意：`stopped` 是 `_stream_*` 系列的局部变量，此处不可用；
                    # 本分支是在指挥官决策后立即收口，尚未进入执行器，因此不存在
                    # 「用户中途停止」的情况，只需校验 query 非空。
                    if str(req.query.data or "").strip():
                        clarify_q = str(
                            ((routing_decision or {}).get("task_plan_summary") or {}).get(
                                "clarification_question"
                            )
                            or ""
                        ).strip()
                        yield from self._write_memory_from_conversation(
                            account,
                            req.query.data,
                            clarify_q or "（本轮为澄清反问，未给出实质回答）",
                            conversation.id,
                            (invoke_from or ""),
                            str(message.id),
                        )
                except Exception:
                    logger.warning(
                        "澄清分支写记忆失败（不阻断对话） conv=%s",
                        str(conversation.id)[:8],
                        exc_info=True,
                    )
                return

        # 推理强度：由指挥官按任务决定（none/low/medium/high/max），缺失时回退 medium。
        # max 档启用高强度执行器（DeepThinkingAgent），其余档走普通 Agent。
        reasoning_effort = normalize_reasoning_effort(
            (routing_decision or {}).get("reasoning_effort"), default="medium"
        )

        # 统一执行入口：single_agent / single_agent_with_tools / multi_agent /
        # reject_or_confirm / 路由决策缺失，全部经 ExecutionCoordinatorService 编排。
        if routing_decision is None:
            logger.warning("辅助 Agent 路由决策缺失，回退到默认单智能体执行路径")
            routing_decision = {
                "intent": "unknown",
                "execution_mode": "single_agent",
                "complexity": "unknown",
                "needs_tools": bool(tools),
                "needs_agent": True,
                "needs_multi_agent": False,
                "reasoning_effort": "medium",
                "recommended_model_tier": "2",
                "risk_level": "safe",
                "reason": "路由决策缺失，回退到默认单智能体执行",
            }
            execution_mode = "single_agent"

        try:
            yield from self._stream_single_agent(
                req, account, conversation, message, routing_decision, llm, tools, history, reasoning_effort,
                distant_summary=distant_summary,
                user_memory_text=user_memory_text,
                user_goals_text=user_goals_text,
                turn_context_sections=turn_context_sections,
                invoke_from=invoke_from,
                cancel_token=cancel_token,
                checkpoint_thread_id=checkpoint_thread_id,
                tool_context=tool_context,
                pre_authorized_tools=pre_authorized_tools,
                execution_target=execution_target,
                soft_deadline=soft_deadline,
                resume=resume,
                attachment_text=attachment_text,
                attachment_document_names=attachment_document_names,
            )
        finally:
            # 直接调用方断开（GeneratorExit）或异常时才写跨进程停止标记；
            # 正常完成不写——否则同一 message 的后续检查会误判为「已停止」。
            # 任务化对话由 Celery 消费，不会因 HTTP 断连走到这里。
            self._terminate_agent_if_running(
                message.id,
                account.id,
                cancel=sys.exc_info()[0] is not None,
            )
            # 无论 Agent 流正常完成还是异常终止，都尝试落库
            # _persist_assistant_thoughts 内部已有 try/except，不会抛异常出去
            # 修复 reload 丢失：从 message._collected_thoughts 读取流式期间收集的 AgentThought
            collected_thoughts = getattr(message, '_collected_thoughts', None) or []
            self._persist_assistant_thoughts(
                account, assistant_agent_id, conversation, message,
                collected_thoughts, routing_decision, _chat_started_at,
                resolved_model_name=resolved_model_name,
                client_disconnected=sys.exc_info()[0] is GeneratorExit,
                skip_summary=bool(getattr(message, "_user_stopped", False)),
            )
        return

    def _persist_tool_invocation_audits(
        self, *, account_id, conversation_id, message_id, agent_thoughts,
    ) -> None:
        """把本轮工具类事件（AGENT_ACTION / DATASET_RETRIEVAL）写入审计流水。

        尽力而为：审计失败不影响主流程（与 _persist_assistant_thoughts 同策略）。
        落地表为 audit_log（resource_type=tool），入参只记参数**键名**（值不入库，
        见 ToolInvocationAuditService._input_summary 的脱敏口径）。
        """
        try:
            from internal.core.agent.entities.queue_entity import QueueEvent
            from internal.service.tool_invocation_audit_service import (
                ToolInvocationAuditService,
            )

            tool_event_names = {
                QueueEvent.AGENT_ACTION.value,
                QueueEvent.DATASET_RETRIEVAL.value,
            }
            # 先用同 event_id 的 agent_progress 帧还原工具最终状态，
            # 再写审计——agent_action 自身不带成败信息。
            progress_index = _build_tool_progress_index(agent_thoughts)
            service = ToolInvocationAuditService()
            written = 0
            for item in agent_thoughts or []:
                event_val = getattr(item, "event", None)
                event_name = event_val.value if hasattr(event_val, "value") else str(event_val or "")
                if event_name not in tool_event_names:
                    continue
                tool_name = str(getattr(item, "tool", "") or "").strip() or event_name
                # 标准 tool_id：优先取执行侧透传的 metadata；缺失时按名反查兜底
                # （预挂载/包装器等漏网路径否则只能落裸工具名，统计与淘汰无法归因）。
                tool_id_value = str(getattr(item, "tool_id", "") or "").strip()
                if ":" not in tool_id_value:
                    from internal.service.tool_inventory_service import (
                        resolve_standard_tool_id,
                    )

                    tool_id_value = (
                        resolve_standard_tool_id(tool_name) or tool_id_value or tool_name
                    )
                decision, failure_reason = progress_index.get(
                    str(getattr(item, "id", "") or ""), ("unknown", "")
                )
                service.record(
                    account_id=str(account_id),
                    tool_name=tool_name,
                    risk_level="safe",
                    input_data=dict(getattr(item, "tool_input", {}) or {}),
                    action="tool_invocation",
                    decision=decision,
                    failure_reason=failure_reason,
                    resource_id=f"{conversation_id}:{message_id}:{tool_name}",
                    tool_id=tool_id_value,
                    runtime_name=tool_name,
                    source_type=str(getattr(item, "source_type", "") or ""),
                    # AgentThought.latency 是「秒」（执行侧 perf_counter 差值），审计是毫秒；
                    # 此前直接 int() 会把亚秒调用一律记成 0。
                    latency_ms=int(float(getattr(item, "latency", 0) or 0) * 1000),
                )
                written += 1
            if written:
                logger.info(
                    "工具调用审计已写入 %d 条 conversation=%s", written, conversation_id
                )
        except Exception:
            logger.warning("工具调用审计写入失败（不影响主流程）", exc_info=True)

    @staticmethod
    def _collect_thought_from_frame(frame: str, sink: list) -> None:
        """把 SSE 帧里的思考/进度事件收进落库列表（与实时展示同源兜底）。

        为什么需要：落库列表原本只来自 executor 的内部 emitter；实测主会话
        一轮 34 帧含 2 组工具进度，落库只剩 2 条（memory+reasoning）——
        刷新/换端后进度卡整段消失（用户反馈"完整面板只有用户消息和空白回复"）。
        SSE 帧是「用户能看到什么」的权威，落库应与之一致。
        """
        text = str(frame or "")
        event = ""
        data_text = ""
        for raw_line in text.splitlines():
            line = raw_line.strip()
            if line.startswith("event:"):
                event = line[len("event:"):].strip()
            elif line.startswith("data:"):
                piece = line[len("data:"):].strip()
                data_text = (data_text + "\n" + piece) if data_text else piece
        if not event or not data_text:
            return
        if event not in {
            QueueEvent.AGENT_PROGRESS.value,
            QueueEvent.AGENT_ACTION.value,
            QueueEvent.AGENT_THOUGHT.value,
            QueueEvent.LONG_TERM_MEMORY_RECALL.value,
            QueueEvent.DATASET_RETRIEVAL.value,
            QueueEvent.DEEP_STEP.value,
        }:
            return
        try:
            data = json.loads(data_text)
        except Exception:
            return
        if not isinstance(data, dict):
            return
        try:
            from internal.core.agent.entities.queue_entity import AgentThought
            from internal.core.agent.entities.queue_entity import QueueEvent as _QE

            sink.append(
                AgentThought(
                    id=data.get("id") or uuid.uuid4(),
                    task_id=data.get("task_id") or data.get("id") or uuid.uuid4(),
                    event=_QE(event),
                    thought=str(data.get("thought") or ""),
                    observation=str(data.get("observation") or ""),
                    tool=str(data.get("tool") or ""),
                    tool_input=data.get("tool_input") or {},
                    latency=float(data.get("latency") or 0),
                )
            )
        except Exception:
            logger.debug("从 SSE 帧收集思考失败 event=%s", event, exc_info=True)

    @staticmethod
    def _merge_collected_thoughts(*groups) -> list:
        """按 id 去重合并多组 AgentThought（SSE 兜底 + emitter 收集），后者保序。

        同一 id 可能同时来自 emitter（未打 agent 归属）与 SSE（多智能体打标后的
        副本）：**保留带 agent_id 的版本**，否则前端拿不到子代理归属，卡片没有
        明细、任务详情按钮不出现（2026-11-24 实测：落库 agent_id 全空）。
        """
        merged: list = []
        index: dict[str, int] = {}

        def _has_agent(item) -> bool:
            payload = getattr(item, "tool_input", None) or {}
            progress = payload.get("progress") if isinstance(payload, dict) else None
            return isinstance(progress, dict) and bool(progress.get("agent_id"))

        for group in groups:
            for item in group or []:
                key = str(getattr(item, "id", "") or getattr(item, "task_id", ""))
                if key and key in index:
                    existing = merged[index[key]]
                    if _has_agent(item) and not _has_agent(existing):
                        merged[index[key]] = item
                    continue
                if key:
                    index[key] = len(merged)
                merged.append(item)
        return merged

    @staticmethod
    def _finish_subtasks_for_message(
        conversation_id, message_id, *, status: str = "cancelled", reason: str = ""
    ) -> None:
        """级联收尾某一轮主消息下所有未终态的子任务（失败只记日志）。"""
        try:
            from internal.extension.database_extension import db as _db
            from internal.service.task_session_service import TaskSessionService

            TaskSessionService(db=_db).finish_message(
                UUID(str(conversation_id)),
                UUID(str(message_id)),
                status=status,
                reason=reason,
            )
        except Exception:
            logger.debug("子任务级联收尾失败（不影响主流程）", exc_info=True)

    def _persist_assistant_thoughts(
        self, account, assistant_agent_id, conversation, message, agent_thoughts,
        routing_decision, _chat_started_at: float = 0, resolved_model_name: str = "",
        client_disconnected: bool = False, skip_summary: bool = False,
    ):
        """持久化消息与推理过程到数据库。

        ``skip_summary``：本轮被用户停止时置 True——半截回答不应写长期记忆摘要，
        且摘要是一次额外的 LLM 调用（实测约 8-10s），会把停止后的 SSE 收尾拖慢。
        """
        # 生命周期契约：主 run 结束（正常/异常/停止/超时）时级联收尾本轮子任务。
        # - 用户停止 = 明确取消 → cancelled；
        # - 正常/异常结束但仍有未收尾的子任务 → lost（执行已中断，不是失败判定），
        #   已有结果与子会话保留可回查。
        # 不按运行时长判定：长程子任务可以合法地跑很久（见 ZCode background subagent
        # 的 stall 设计：只提醒、不硬杀）。
        self._finish_subtasks_for_message(
            conversation.id,
            message.id,
            status="cancelled" if skip_summary else "lost",
            reason=(
                "用户停止，未完成的子任务已取消。"
                if skip_summary
                else "主任务已结束，未收尾的子任务已中断（结果可回查）。"
            ),
        )
        try:
            # 若 agent_thoughts 为空，从 Message 表读取已持久化的 answer 构造伪 thought，
            # 让 save_agent_thoughts 能更新 Message 状态并触发计费
            if not agent_thoughts:
                msg = self.get(Message, message.id)
                if msg and msg.answer:
                    from internal.core.agent.entities.queue_entity import AgentThought
                    import time as _time
                    _persist_latency = round(_time.perf_counter() - _chat_started_at, 3) if _chat_started_at else float(msg.latency or 0)
                    agent_thoughts = [
                        AgentThought(
                            id=message.id,
                            task_id=message.id,
                            event=QueueEvent.AGENT_MESSAGE,
                            thought="assistant_agent",
                            observation=msg.answer,
                            answer=msg.answer,
                            latency=_persist_latency,
                            total_token_count=0,
                        )
                    ]
            else:
                # 将 dict 形式的 agent_thoughts 转为 AgentThought 对象
                from internal.core.agent.entities.queue_entity import AgentThought
                raw_list = list(agent_thoughts.values()) if isinstance(agent_thoughts, dict) else (agent_thoughts or [])
                normalized = []
                for item in raw_list:
                    if isinstance(item, AgentThought):
                        normalized.append(item)
                    elif isinstance(item, dict):
                        event_val = item.get("event", QueueEvent.AGENT_MESSAGE.value)
                        # 字符串事件值转为 QueueEvent 枚举
                        if isinstance(event_val, str):
                            try:
                                event_val = QueueEvent(event_val)
                            except ValueError:
                                event_val = QueueEvent.AGENT_MESSAGE
                        normalized.append(AgentThought(
                            id=item.get("id", message.id),
                            task_id=item.get("task_id", message.id),
                            event=event_val,
                            thought=item.get("thought", ""),
                            observation=item.get("observation", ""),
                            answer=item.get("answer", ""),
                            latency=item.get("latency", 0),
                            total_token_count=item.get("total_token_count", 0),
                            tool=item.get("tool", ""),
                            tool_input=item.get("tool_input", {}),
                        ))
                agent_thoughts = normalized
            self.conversation_service.save_agent_thoughts(
                account_id=account.id,
                app_id=assistant_agent_id,
                app_config={
                    "long_term_memory": {"enable": not skip_summary},
                },
                conversation_id=conversation.id,
                message_id=message.id,
                agent_thoughts=agent_thoughts,
                routing_decision=routing_decision,
            )
            # save_agent_thoughts 可能用 usage_summary.latency=0 覆盖 conductor 路径已设置的 latency，
            # 这里重新确保 Message.latency 为真实总耗时
            if _chat_started_at:
                try:
                    import time as _time
                    msg = self.get(Message, message.id)
                    if msg is not None:
                        # 以墙钟为权威：此前只在「墙钟 > 步骤和」时覆盖，导致并行工具
                        # 使步骤和虚高（60s 显示成 4分24秒）时反而保留虚高值。
                        correct_latency = round(_time.perf_counter() - _chat_started_at, 3)
                        if correct_latency > 0 and abs(float(msg.latency or 0) - correct_latency) > 0.5:
                            self.update(msg, latency=correct_latency)
                except Exception:
                    pass
            self._update_routing_log_execution(
                message, routing_decision, agent_thoughts, _chat_started_at,
                resolved_model_name=resolved_model_name,
            )
            # 工具调用审计（2026-10-07 补）：把本轮工具类事件写入审计流水。
            # 历史缺陷：审计写入点 ToolInvokerService 全仓无调用方（挂在从不执行的
            # 孤儿服务上），audit_log 长期 0 行；本挂载点是主链路唯一收口
            # （有 account/conversation/message 且持有完整 thought 列表）。
            self._persist_tool_invocation_audits(
                account_id=account.id,
                conversation_id=conversation.id,
                message_id=message.id,
                agent_thoughts=agent_thoughts,
            )
            # 任务片段事实（质量信号层）：与审计同策略，尽力而为
            self._persist_task_episode(
                account=account,
                conversation=conversation,
                message=message,
                agent_thoughts=agent_thoughts,
                routing_decision=routing_decision,
                client_disconnected=client_disconnected,
            )
        except Exception:
            logger.warning("持久化推理过程失败", exc_info=True)

    def _persist_task_episode(
        self,
        *,
        account,
        conversation,
        message,
        agent_thoughts,
        routing_decision,
        client_disconnected: bool = False,
    ) -> None:
        """写入任务片段事实：终态、过程统计、规则归因。

        `message.outcome` 只写有证据的结论——正常结束为 pending，由纠正/重问/
        回访等后续信号回填；不因「没报错」虚报成功。
        """
        try:
            from internal.model import App
            from internal.service.task_episode_service import TaskEpisodeService

            msg = self.get(Message, message.id) or message
            app_config_id = None
            app_id = getattr(msg, "app_id", None)
            if app_id:
                app = self.get(App, app_id)
                app_config_id = getattr(app, "app_config_id", None) if app is not None else None
            episode = TaskEpisodeService(self.db).persist_for_message(
                account_id=account.id,
                conversation_id=conversation.id,
                message_id=msg.id,
                app_id=app_id,
                app_config_id=app_config_id,
                invoke_from=str(getattr(msg, "invoke_from", "") or ""),
                query=str(getattr(msg, "query", "") or ""),
                answer=str(getattr(msg, "answer", "") or ""),
                status=str(getattr(msg, "status", "") or ""),
                error_text=str(getattr(msg, "error", "") or ""),
                latency_ms=int(float(getattr(msg, "latency", 0) or 0) * 1000),
                total_token_count=int(getattr(msg, "total_token_count", 0) or 0),
                total_price=float(getattr(msg, "total_price", 0) or 0),
                agent_thoughts=agent_thoughts,
                routing_decision=routing_decision,
                client_disconnected=client_disconnected,
            )
            if episode is not None and (
                str(getattr(msg, "outcome", "") or "") != episode.outcome
                or str(getattr(msg, "end_reason", "") or "") != episode.end_reason
            ):
                self.update(msg, outcome=episode.outcome, end_reason=episode.end_reason)
        except Exception:
            logger.warning("任务片段写入失败（不影响主流程）", exc_info=True)

    def _update_routing_log_execution(
        self,
        message,
        routing_decision,
        agent_thoughts,
        started_at: float = 0,
        resolved_model_name: str = "",
    ) -> None:
        """把消息执行结果写回路由日志，让管理端能看到真实执行状态与工具调用。"""
        routing_log_id = (
            (routing_decision or {}).get("routing_log_id")
            or getattr(message, "routing_log_id", None)
        )
        if not routing_log_id:
            return
        try:
            import time as _time

            from internal.service.routing_log_service import RoutingLogService

            log_service = self.routing_log_service or RoutingLogService(db=self.db)
            msg = self.get(Message, message.id)
            tool_names: list[str] = []
            agent_names: list[str] = []
            thought_list = (
                list(agent_thoughts.values())
                if isinstance(agent_thoughts, dict)
                else (agent_thoughts or [])
            )
            for thought in thought_list:
                if isinstance(thought, dict):
                    tool = thought.get("tool") or ""
                    agent = thought.get("agent") or thought.get("task_id") or ""
                else:
                    tool = getattr(thought, "tool", "") or ""
                    agent = getattr(thought, "task_id", "") or ""
                if tool and tool not in tool_names:
                    tool_names.append(str(tool))
                agent_key = str(agent) if agent else ""
                if agent_key and agent_key not in agent_names:
                    agent_names.append(agent_key)

            base_decision = getattr(message, "routing_decision", None) or routing_decision or {}
            decision = dict(base_decision)
            decision["execution_status"] = "completed"
            decision["answer_length"] = len((msg.answer or "") if msg else "")
            decision["tool_calls"] = tool_names
            decision["agent_executed"] = agent_names or decision.get("agent_subset", {}).get(
                "selected_agents", []
            )

            latency_ms = (
                int((_time.perf_counter() - started_at) * 1000)
                if started_at
                else int(float((msg.latency if msg else 0) or 0) * 1000)
            )
            # 回填真实算力：以 billing_reconciliation（task_id=message.id，按真实模型售价
            # 结算）为准；无对账行时退化为消息 token 估算（1000 token = 1 算力），
            # 不再把 total_token_count 原样当作 estimated_credits（该字段实测恒为 0，
            # 是“路由日志总积分 0”的根因）。
            actual_credits = 0
            try:
                from internal.model.billing import BillingReconciliation
                recon = (
                    self.db.session.query(BillingReconciliation)
                    .filter(BillingReconciliation.task_id == str(message.id))
                    .first()
                )
                if recon is not None:
                    actual_credits = int(recon.estimated_credits or 0)
            except Exception:
                actual_credits = 0
            if actual_credits <= 0:
                actual_credits = int(((msg.total_token_count if msg else 0) or 0) / 1000)
            cost_summary = {
                "estimated_credits": float(actual_credits),
                "actual_credits": float(actual_credits),
                "total_tokens": int((msg.total_token_count if msg else 0) or 0),
                "answer_token_count": int((msg.answer_token_count if msg else 0) or 0),
                "message_token_count": int((msg.message_token_count if msg else 0) or 0),
                "total_price": float((msg.total_price if msg else 0) or 0),
            }
            model_selection = {
                "model_tier": decision.get("recommended_model_tier", ""),
                "model_id": resolved_model_name,
                "model_display_name": resolved_model_name,
                "cost_policy_allowed": bool(
                    (decision.get("cost_policy") or {}).get("allowed", True)
                ),
                "cost_policy": decision.get("cost_policy") or {},
                "execution_model": resolved_model_name or decision.get("recommended_model_tier", ""),
                "execution_ok": bool(
                    msg is not None and msg.status != MessageStatus.STOP.value
                ),
            }
            tool_subset = decision.get("tool_subset") or {}
            selected_tools = tool_subset.get("selected_tools") or []
            tool_pool_hits = (
                selected_tools
                if selected_tools and isinstance(selected_tools[0], dict)
                else [{"name": name} for name in tool_names]
            )
            agent_subset = decision.get("agent_subset") or {}
            selected_agents = agent_subset.get("selected_agents") or []
            agent_pool_hits = (
                selected_agents
                if selected_agents and isinstance(selected_agents[0], dict)
                else [{"name": name} for name in agent_names]
            )
            # 看板冗余列（路由质量页只读这些标量，避免解压 50KB 的 routing_decision）；
            # 归一逻辑唯一实现在 RoutingQualityMetricsService.derive_metric_columns。
            task_classification_payload = {
                "intent": decision.get("intent", ""),
                "complexity": decision.get("complexity", ""),
                "execution_mode": decision.get("execution_mode", ""),
                "risk_level": decision.get("risk_level", ""),
                "needs_tools": decision.get("needs_tools"),
                "needs_agent": decision.get("needs_agent"),
                "needs_multi_agent": decision.get("needs_multi_agent"),
                "reasoning_effort": decision.get("reasoning_effort"),
            }
            try:
                from internal.service.routing_quality_metrics_service import (
                    RoutingQualityMetricsService as _RQMetrics,
                )

                metric_columns = _RQMetrics.derive_metric_columns(
                    routing_decision=decision,
                    task_classification=task_classification_payload,
                    agent_pool_hits=agent_pool_hits,
                    tool_pool_hits=tool_pool_hits,
                )
            except Exception:
                logger.warning("计算路由看板冗余列失败", exc_info=True)
                metric_columns = {}
            log_service.finalize(
                routing_log_id,
                routing_decision=decision,
                status="success" if msg is not None and msg.status != MessageStatus.STOP.value else "success",
                latency_ms=latency_ms,
                cost_summary=cost_summary,
                model_selection=model_selection,
                tool_pool_hits=tool_pool_hits,
                agent_pool_hits=agent_pool_hits,
                **metric_columns,
                # 编排侧字段在此补写：这些列此前只由 decide() 内的 finalize 写，
                # 而助手链路收尾会再 finalize 一次（该次不传这些字段）——实测这些列恒为空，
                # 管理端「路由日志」里看起来像「工具池/Agent 池没生效」（假象）。
                # 收尾时按决策原值补写，保证列表页与详情页口径一致。
                tool_candidates=selected_tools,
                filtered_out_tools=tool_subset.get("filtered_out_tools") or [],
                agent_candidates=selected_agents,
                filtered_out_agents=agent_subset.get("filtered_out_agents") or [],
                knowledge_hits=[],
                task_classification=task_classification_payload,
            )
        except Exception:
            logger.warning("更新路由日志执行结果失败", exc_info=True)

    def generate_introduction(self, account: Account) -> Generator[str, None, None]:
        """流式生成首页辅助Agent个性化介绍（支持缓存优化）"""
        # 1.按账号全局查询最近5条有效对话消息（覆盖辅助Agent和其他Agent）
        latest_messages = (
            self.db.session.query(Message)
            .filter(
                Message.created_by == account.id,
                Message.status.in_(
                    [MessageStatus.STOP.value, MessageStatus.NORMAL.value]
                ),
                Message.query != "",
                Message.answer != "",
                ~Message.is_deleted,
            )
            .order_by(desc(Message.created_at))
            .limit(5)
            .all()
        )
        suggested_questions_message_id = (
            str(latest_messages[0].id) if len(latest_messages) > 0 else ""
        )

        # 2.查询账号维度最近会话摘要，增强跨会话语义理解
        from internal.service.context_segment_service import ContextSegmentService

        conversation_rows = (
            self.db.session.query(Conversation.id)
            .filter(
                Conversation.created_by == account.id,
                ~Conversation.is_deleted,
            )
            .order_by(desc(Conversation.updated_at))
            .limit(3)
            .all()
        )
        segment_service = ContextSegmentService(db=self.db)
        summary_parts = []
        for row in conversation_rows:
            try:
                summary = segment_service.latest_summary(row[0])
            except Exception:
                logger.debug("读取会话摘要失败（介绍生成降级）", exc_info=True)
                continue
            if summary and summary.strip():
                summary_parts.append(summary.strip())
        summary = "\n\n".join(summary_parts).strip()
        display_name = (account.name or "").strip() or "朋友"

        # 3.判断是否首次使用（无历史消息且无历史摘要）
        if len(latest_messages) == 0 and summary == "":
            data = {
                "content": "",
                "is_first_time": True,
                "message_id": "",
                "suggested_questions_message_id": "",
            }
            yield f"event: intro_done\ndata:{json.dumps(data, ensure_ascii=False, default=str)}\n\n"
            return

        # 4.生成消息指纹并尝试从缓存获取
        message_ids = [str(msg.id) for msg in latest_messages]
        fingerprint = self._generate_message_fingerprint(
            message_ids, summary, (account.name or "").strip()
        )
        cached_data = self._get_cached_introduction(account.id, fingerprint)

        # 5.如果缓存命中，直接返回缓存内容（模拟流式输出）
        if cached_data:
            logger.info(
                f"辅助Agent介绍命中缓存，账号ID: {account.id}, 指纹: {fingerprint}"
            )
            # 模拟流式输出缓存内容，提升用户体验
            cached_introduction = cached_data.get("introduction", "")
            chunk_size = 20  # 每次输出20个字符
            for i in range(0, len(cached_introduction), chunk_size):
                chunk = cached_introduction[i : i + chunk_size]
                data = {"content": chunk}
                yield f"event: intro_chunk\ndata:{json.dumps(data, ensure_ascii=False, default=str)}\n\n"

            # 输出完成事件
            done_data = {
                "content": cached_introduction,
                "is_first_time": False,
                "message_id": cached_data.get("suggested_questions_message_id", ""),
                "suggested_questions_message_id": cached_data.get(
                    "suggested_questions_message_id", ""
                ),
            }
            yield f"event: intro_done\ndata:{json.dumps(done_data)}\n\n"
            return

        # 6.缓存未命中，调用LLM生成新内容
        logger.info(
            f"辅助Agent介绍缓存未命中，调用LLM生成，账号ID: {account.id}, 指纹: {fingerprint}"
        )

        # 7.准备 LLM 并构建提示消息（走数据库配置 + compatible_api 分发）
        llm = LanguageModelService.get_feature_model("assistant_agent_intro")

        prompt_messages = self._build_introduction_prompt_messages(
            account=account,
            summary=summary,
            messages=list(reversed(latest_messages)),
        )

        # 8.对提示消息做截断，防止上下文过长导致高耗时与高消耗
        max_token_limit = 1800
        try:
            from internal.core.memory.token_estimate import estimate_messages_tokens

            prompt_messages = trim_messages(
                messages=prompt_messages,
                max_tokens=max_token_limit,
                token_counter=estimate_messages_tokens,
                strategy="last",
                start_on="human",
                end_on="human",
            )
        except Exception:
            logger.exception(
                "辅助Agent介绍提示词trim_messages失败，将退化为原始消息继续生成"
            )

        # 9.流式生成并持续返回前端（用活跃探针替代固定超时）
        from internal.service.memory.llm_activity_probe import (
            LLMActivityProbe,
            LLMActivityTimeoutError,
        )

        introduction = ""
        chunks = []
        try:
            for chunk in LLMActivityProbe.stream_messages_with_probe(
                llm, prompt_messages, feature_key="assistant_agent_intro"
            ):
                chunks.append(chunk)
                chunk_content = self._extract_chunk_content(
                    chunk.content if hasattr(chunk, "content") else chunk
                )
                if not chunk_content:
                    continue

                introduction += chunk_content
                data = {"content": chunk_content}
                yield f"event: intro_chunk\ndata:{json.dumps(data, ensure_ascii=False, default=str)}\n\n"
        except LLMActivityTimeoutError:
            logger.warning("辅助Agent介绍生成被探针终止（模型无响应）")
            error_data = {"observation": "个性化介绍生成超时，请稍后重试"}
            yield f"event: error\ndata:{json.dumps(error_data)}\n\n"
            return
        except Exception:
            logger.exception("辅助Agent介绍流式生成失败")
            error_data = {"observation": "个性化介绍生成失败，请稍后重试"}
            yield f"event: error\ndata:{json.dumps(error_data)}\n\n"
            return

        # 9.1 公共 AI 功能计费（流式调用，从 chunk 列表提取 token usage）
        token_usage = extract_token_usage_from_stream(chunks)
        if token_usage:
            charge_for_feature(
                self.credit_service,
                account.id,
                "assistant_agent_intro",
                token_usage["total_tokens"],
                activity_id=f"intro:{account.id}",
            )

        # 10.输出完成事件
        formatted_introduction = self._ensure_introduction_markdown(
            introduction=introduction.strip(),
            display_name=display_name,
        )
        done_data = {
            "content": formatted_introduction,
            "is_first_time": False,
            "message_id": suggested_questions_message_id,
            "suggested_questions_message_id": suggested_questions_message_id,
        }
        yield f"event: intro_done\ndata:{json.dumps(done_data)}\n\n"

        # 11.将生成的内容缓存到Redis（TTL: 1小时）
        cache_data = {
            "introduction": formatted_introduction,
            "suggested_questions_message_id": suggested_questions_message_id,
            "generated_at": datetime.now(UTC).isoformat(),
        }
        self._set_cached_introduction(account.id, fingerprint, cache_data, ttl=3600)

    @classmethod
    def stop_chat(
        cls,
        task_id: UUID,
        account: Account,
        service: "AssistantAgentService | None" = None,
    ) -> None:
        """根据传递的任务id+账号停止某次响应会话。

        任务不存在时抛 NotFoundException（HTTP 语义 404），而不是静默返回成功——
        否则前端「停止」按钮对已结束/不存在的任务永远显示成功，掩盖真实语义。
        """
        AgentQueueManager.set_stop_flag(
            task_id, InvokeFrom.ASSISTANT_AGENT.value, account.id
        )
        cls._cancel_active_token(task_id)
        if service is None and has_app_context():
            try:
                from app.http.module import injector

                service = injector.get(cls)
            except Exception:
                service = None
        if service is not None:
            try:
                message = service.get(Message, task_id)
            except Exception:
                logger.warning(
                    "stop_chat 查询任务失败: task_id=%s", task_id, exc_info=True
                )
                message = None
            if message is None:
                # HTTP 调用方（用户点停止）需要明确的 404 语义；进程内/后台调用方
                # （无请求上下文）保持幂等 no-op，避免内部「尽力停止」流程因任务
                # 恰好结束而抛错。
                from internal.context import has_request_context

                if has_request_context():
                    raise NotFoundException("该任务不存在或已结束，无需停止")
                logger.warning(
                    "stop_chat 任务不存在（非 HTTP 调用，按幂等处理）: task_id=%s",
                    task_id,
                )
                return
            if message.created_by != account.id:
                # 不向调用方泄露他人消息是否存在：与历史行为一致，静默忽略。
                logger.warning(
                    "stop_chat 收到非本人任务，已忽略: task_id=%s account_id=%s",
                    task_id,
                    account.id,
                )
                return
            # 归属已校验：即便 Celery 尚未发布首帧（belong key 不存在），也要落
            # 停止标记，保证执行侧的跨进程取消令牌能立刻看到并收口。
            AgentQueueManager.set_stop_flag(
                task_id,
                InvokeFrom.ASSISTANT_AGENT.value,
                account.id,
                force=True,
            )
            try:
                if not (message.answer or "").strip():
                    message.answer = _INTERRUPTED_ANSWER_MARKER
                if message.status != MessageStatus.STOP.value:
                    message.status = MessageStatus.STOP.value
                service.db.session.commit()
            except Exception:
                logger.warning(
                    "stop_chat 写入打断上下文标记失败: task_id=%s",
                    task_id,
                    exc_info=True,
                )
            # 同步把该消息对应的 run 标记为取消：run 任务按 run 级
            # cancel_requested 收口，旧 message 级停止标记只有执行线程的
            # CancelToken 能看到（实测：组件「停止生成」后 run 仍 running、
            # cancel_requested=False）。
            try:
                from app.http.module import injector

                from internal.service.chat_run_service import ChatRunService

                run_service = injector.get(ChatRunService)
                active_run = run_service.get_active_for_message(str(task_id))
                if active_run and active_run.get("run_id"):
                    run_service.request_cancel(str(active_run["run_id"]))
                    logger.info(
                        "stop_chat 已取消对应 run: message=%s run=%s",
                        str(task_id)[:8],
                        str(active_run["run_id"])[:8],
                    )
            except Exception:
                logger.warning(
                    "stop_chat 取消对应 run 失败: task_id=%s", task_id, exc_info=True
                )
            # 级联取消子任务：主会话停止后，子代理/后台子任务不能继续跑
            # （用户实测：点了终止，视频分析/子代理仍在跑）。
            try:
                cls._cancel_child_task_sessions(task_id, service)
            except Exception:
                logger.warning(
                    "stop_chat 级联取消子任务失败: task_id=%s", task_id, exc_info=True
                )

    @classmethod
    def _cancel_child_task_sessions(cls, parent_message_id: UUID, service) -> int:
        """主任务停止 → 级联取消它的所有非终态子任务（子会话 run + 注册表标记）。

        子会话/子代理有**自己的** conversation 与 run：只停主 run 时，子会话的
        run 仍会跑到自己结束（用户实测：主会话显示已停止，视频分析仍在跑）。
        这里按 task_session 投影找到子会话，逐个取消其活跃 run，并按任务打
        注册表取消标记（执行线程的 is_task_cancelled 会感知）。
        """
        from datetime import UTC, datetime

        from internal.model.conversation import TaskSession

        cancelled = 0
        try:
            db = service.db
            sessions = (
                db.session.query(TaskSession)
                .filter(
                    TaskSession.parent_message_id == parent_message_id,
                    TaskSession.status.notin_(
                        ("completed", "failed", "cancelled", "lost")
                    ),
                )
                .all()
            )
        except Exception:
            logger.warning(
                "查询子任务失败（跳过级联取消）: parent=%s", parent_message_id, exc_info=True
            )
            return 0
        if not sessions:
            return 0

        run_service = None
        registry = None
        try:
            from app.http.module import injector

            from internal.service.chat_run_service import ChatRunService
            from internal.service.subtask_registry_service import SubtaskRegistryService

            run_service = injector.get(ChatRunService)
            registry = injector.get(SubtaskRegistryService)
        except Exception:
            logger.warning("级联取消：获取 run/注册表服务失败", exc_info=True)

        for task in sessions:
            # 1) 子会话的活跃 run：请求取消 + 强制收口（执行线程靠令牌感知）
            if run_service is not None and task.child_conversation_id:
                try:
                    active = run_service.get_active_for_conversation(
                        str(task.child_conversation_id)
                    )
                    if active and active.get("run_id"):
                        run_service.request_cancel(str(active["run_id"]))
                        run_service.force_finish(
                            str(active["run_id"]),
                            "cancelled",
                            error="父任务已停止：子任务级联取消",
                        )
                        cancelled += 1
                except Exception:
                    logger.warning(
                        "级联取消子会话 run 失败: task=%s", task.task_id, exc_info=True
                    )
            # 2) 注册表按任务取消（在执行线程内生效）
            if registry is not None:
                try:
                    registry.request_task_cancel(str(parent_message_id), str(task.task_id))
                except Exception:
                    logger.debug("注册表取消标记失败: task=%s", task.task_id, exc_info=True)
            # 3) 投影标记 cancelled（任务坞/历史一致）
            try:
                task.status = "cancelled"
                task.ended_at = datetime.now(UTC).replace(tzinfo=None)
                db.session.commit()
            except Exception:
                logger.warning(
                    "标记子任务已取消失败: task=%s", task.task_id, exc_info=True
                )
                db.session.rollback()
        if cancelled:
            logger.info(
                "级联取消子任务: parent=%s count=%s", parent_message_id, cancelled
            )
        return cancelled

    @classmethod
    def register_cancel_token(cls, task_id: UUID, token: CancelToken) -> CancelToken:
        cls._active_cancel_tokens[str(task_id)] = token
        return token

    @classmethod
    def _cancel_active_token(cls, task_id: UUID) -> None:
        token = cls._active_cancel_tokens.pop(str(task_id), None)
        if token is not None:
            token.cancel()

    def mark_conversation_running(self, conversation_id) -> None:
        """标记会话进入执行（移动端会话列表「运行中」徽标的数据源）。

        TTL 600s 兜底：进程异常退出等极端情况下最迟 10 分钟自动消失，
        避免永久误报；正常结束（含客户端断开）由 finally 立即清除。
        """
        from internal.service.conversation_running import mark_conversation_running

        mark_conversation_running(conversation_id)

    def unmark_conversation_running(self, conversation_id) -> None:
        """清除会话执行标记（与 `mark_conversation_running` 成对）。"""
        from internal.service.conversation_running import unmark_conversation_running

        unmark_conversation_running(conversation_id)

    @staticmethod
    def _prune_checkpoint_thread(thread_id: str) -> None:
        """按「大/小存档点」分层裁剪单会话 checkpoint；失败不影响本轮对话。

        2026-11-30 用户要求：大存档点（每轮用户消息）保留 10 个，小存档点
        （每次工具调用）保留 50 个 —— 把「单用户成本」固定住，不再随对话轮数
        线性增长（实测单会话曾累积 1000+ 个）。
        上限读 admin `context_budget.checkpoint_keep_rounds/keep_tool_steps`。
        """
        try:
            from internal.core.agent.checkpointer import (
                prune_thread_checkpoints_layered,
            )

            prune_thread_checkpoints_layered(thread_id)
        except Exception:
            logger.debug("裁剪 checkpoint 失败（不影响对话）", exc_info=True)

    def _terminate_agent_if_running(
        self,
        message_id: UUID,
        account_id: UUID,
        *,
        cancel: bool = True,
    ) -> None:
        """异常/客户端断开时终止后台 agent 线程。

        双信号终止（``cancel=True`` 时）：
        1. AgentQueueManager.set_stop_flag：设置 Redis flag，让 agent 的 queue listen
           循环检测到 STOP 事件退出（覆盖 single_agent/deep_thinking 路径）
        2. _cancel_active_token：取消 CancelToken，让检测 token 的执行器退出

        ``cancel=False``（正常完成）只做本地令牌注销，不写 Redis 停止标记——
        停止标记现在是跨进程取消信号，正常完成写它会让同一 message 的后续检查
        （重试/续跑）误判为「已被用户停止」。
        """
        if cancel:
            try:
                AgentQueueManager.set_stop_flag(
                    message_id,
                    InvokeFrom.ASSISTANT_AGENT.value,
                    account_id,
                )
            except Exception:
                logger.warning(
                    "设置 agent stop flag 失败: message_id=%s", message_id, exc_info=True
                )
        self._cancel_active_token(message_id)

    def get_conversation_messages_with_page(
        self, req: GetAssistantAgentMessagesWithPageReq, account: Account
    ) -> tuple[list[Message], Paginator]:
        """根据传递的请求+账号获取与辅助Agent对话的消息分页列表"""
        # 1.获取会话信息（支持按conversation_id切换）
        #    允许集合含 schedule：定时任务会话要能被打开查看（用户在聚合卡里点进
        #    某次执行看上下文）。此前用全等判定，这些会话读不出任何消息。
        conversation = self._resolve_assistant_agent_conversation(
            account=account,
            conversation_id=self._resolve_conversation_id(req.conversation_id.data),
            sync_active=False,
            allowed_invoke_from={
                InvokeFrom.ASSISTANT_AGENT.value,
                InvokeFrom.SCHEDULE.value,
            },
        )

        # 2. 构建分页器并构建过滤条件
        paginator = Paginator(db=self.db, req=req)
        filters = [
            Message.conversation_id == conversation.id,
            # error 也要出现在历史里：模型/网络中途失败时往往已有正文与工作步骤，
            # 隐藏这条消息会让整个会话看起来是空的（2026-11-24 实测：LLM 断流后
            # /messages 返回空列表、任务卡与详情全部消失）。前端按 status 展示错误态。
            Message.status.in_(
                [
                    MessageStatus.STOP.value,
                    MessageStatus.NORMAL.value,
                    MessageStatus.ERROR.value,
                ]
            ),
            Message.query
            != "",  # 只过滤用户提问不为空的消息，允许答案为空（正在生成中）
            ~Message.is_deleted,
        ]

        if req.created_at.data:
            # 3. 将时间戳转换成 naive UTC（DB 列是 timestamp without time zone，
            #    aware datetime 在 asyncpg 下比较会抛 offset-naive/aware 异常）
            created_at_datetime = datetime.fromtimestamp(
                req.created_at.data, UTC
            ).replace(tzinfo=None)
            filters.append(Message.created_at <= created_at_datetime)

        # 4. 分页查询 ID 列表
        paginated_ids = paginator.paginate(
            self.db.session.query(Message.id)
            .filter(*filters)
            .order_by(desc(Message.created_at), desc(Message.id))
        )

        # 5. 加载完整的消息及其关联数据，避免 N+1 查询
        if not paginated_ids:
            return [], paginator

        # Extract IDs from paginated_ids (handle Row objects from SQLAlchemy)
        id_list = []
        for item in paginated_ids:
            # Row objects can be indexed like tuples
            if hasattr(item, "__getitem__"):
                id_list.append(item[0])
            else:
                id_list.append(item)

        messages = (
            self.db.session.query(Message)
            .options(selectinload(Message.agent_thoughts))
            .filter(Message.id.in_(id_list))
            .order_by(desc(Message.created_at), desc(Message.id))
            .all()
        )

        account_id = getattr(account, "id", None)
        if account_id is not None:
            self._schedule_introduction_prewarm(account_id)

        # 6. 批量补当前账号的评价（score/rating/comment），供评价卡片回显
        from internal.service.message_feedback_service import attach_feedback

        attach_feedback(self.db.session, account_id=account_id, messages=messages)
        for item in messages:
            if not hasattr(item, "feedback"):
                item.feedback = None

        return messages, paginator

    def get_conversations(
        self,
        req: GetAssistantAgentConversationsReq,
        account: Account,
    ) -> list[dict]:
        """获取当前账号的辅助Agent最近会话列表"""
        assistant_agent_id = try_resolve_assistant_agent_app_id(self.db)
        limit = req.limit.data or 20
        active_conversation_id = account.assistant_agent_conversation_id

        has_valid_message = (
            self.db.session.query(Message.id)
            .filter(
                and_(
                    Message.conversation_id == Conversation.id,
                    Message.status.in_(
                        [MessageStatus.STOP.value, MessageStatus.NORMAL.value]
                    ),
                    Message.query != "",  # 只过滤用户提问不为空的消息
                    ~Message.is_deleted,
                )
            )
            .exists()
        )

        conversations = (
            self.db.session.query(Conversation)
            .filter(
                Conversation.app_id == assistant_agent_id,
                Conversation.created_by == account.id,
                Conversation.invoke_from == InvokeFrom.ASSISTANT_AGENT.value,
                ~Conversation.is_deleted,
                # 嵌套任务会话不进最近会话列表（在主会话任务树里查看）。
                Conversation.parent_conversation_id.is_(None),
                has_valid_message,
            )
            .order_by(desc(Conversation.updated_at))
            .limit(limit)
            .all()
        )

        result = [
            {
                "id": conversation.id,
                "name": conversation.name,
                "is_active": conversation.id == active_conversation_id,
                "updated_at": datetime_to_timestamp(conversation.updated_at),
                "created_at": datetime_to_timestamp(conversation.created_at),
            }
            for conversation in conversations
        ]
        account_id = getattr(account, "id", None)
        if account_id is not None:
            self._schedule_introduction_prewarm(account_id)
        return result


    def delete_conversation(self, account: Account) -> None:
        """根据传递的账号，清空辅助Agent智能体会话消息列表"""
        # 清空会话时同时清除缓存
        self._clear_introduction_cache(account.id)
        # account 可能来自其他线程的 scoped session，直接 update 会触发
        # “already attached to session” 错误；在当前线程重新加载后再更新。
        try:
            from internal.model import Account
            fresh_account = self.db.session.query(Account).get(account.id)
            if fresh_account is not None:
                self.update(fresh_account, assistant_agent_conversation_id=None)
                return
        except Exception:
            logger.warning(
                "清空辅助Agent会话时重新加载账号失败，回退直接置空 account 字段",
                exc_info=True,
            )
        try:
            account.assistant_agent_conversation_id = None
            with self.db.auto_commit():
                self.db.session.add(account)
        except Exception:
            logger.warning(
                "清空辅助Agent会话时更新账号失败（忽略，不影响删除逻辑）",
                exc_info=True,
            )

    def _generate_introduction_cache_key(
        self, account_id: UUID, fingerprint: str
    ) -> str:
        """生成介绍内容的缓存键"""
        return f"assistant_agent:introduction:{account_id}:{fingerprint}"

    def _generate_message_fingerprint(
        self, message_ids: list[str], summary: str, display_name: str = ""
    ) -> str:
        """生成消息指纹，用于检测内容是否变化（含昵称，改名后缓存自动失效）。"""
        content = f"{display_name}:{','.join(message_ids)}:{summary}"
        return hashlib.md5(content.encode("utf-8")).hexdigest()

    def _get_cached_introduction(
        self, account_id: UUID, fingerprint: str
    ) -> dict | None:
        """从Redis获取缓存的介绍内容"""
        cache_key = self._generate_introduction_cache_key(account_id, fingerprint)
        try:
            cached_data = self.redis_client.get(cache_key)
            if cached_data:
                return json.loads(cached_data)
        except Exception:
            logger.exception("获取辅助Agent介绍缓存失败")
        return None

    def _set_cached_introduction(
        self, account_id: UUID, fingerprint: str, data: dict, ttl: int = 3600
    ) -> None:
        """将介绍内容缓存到Redis"""
        cache_key = self._generate_introduction_cache_key(account_id, fingerprint)
        try:
            self.redis_client.setex(
                cache_key,
                ttl,
                json.dumps(data, ensure_ascii=False),
            )
        except Exception:
            logger.exception("设置辅助Agent介绍缓存失败")

    def _clear_introduction_cache(self, account_id: UUID) -> None:
        """清除指定账号的所有介绍缓存"""
        try:
            # 使用模式匹配删除该账号的所有缓存
            pattern = f"assistant_agent:introduction:{account_id}:*"
            cursor = 0
            while True:
                cursor, keys = self.redis_client.scan(
                    cursor=cursor, match=pattern, count=100
                )
                if keys:
                    self.redis_client.delete(*keys)
                if cursor == 0:
                    break
        except Exception:
            logger.exception("清除辅助Agent介绍缓存失败")

    @classmethod
    def _build_introduction_prompt_messages(
        cls,
        account: Account,
        summary: str,
        messages: list[Message],
    ) -> list:
        """构建个性化介绍提示消息列表。

        背景消息必须合成**一条**并显式声明「不要直接回答」，最后再给一句
        「现在生成开场介绍」的明确指令。历史缺陷：把最近 query 逐条作为
        HumanMessage 追加且没有收尾指令，模型会把最后一条用户提问当成当前请求
        直接作答——实测开场白变成「当前环境没有图像生成/新闻检索工具…」的拒答，
        既没有问候语也没有称呼（2026-11-03）。
        """
        user_name = (account.name or "").strip()
        display_name = user_name if user_name else "朋友"
        # 开场介绍只保留本场景的格式/字数契约；人格身份与口吻走 PromptPolicy
        # 单一权威（USER_PERSONA 表达层，不注入记忆块指导）。
        from internal.core.agent.prompt_policy import persona_system_prompt
        from internal.service.system_prompt_library_service import SystemPromptLibraryService

        intro_template = SystemPromptLibraryService().get_prompt_or_default(
            "assistant_agent_introduction"
        )
        intro_task = intro_template.format(display_name=display_name)
        system_content = persona_system_prompt(
            "assistant_agent",
            task_prompt=intro_task,
            include_memory_guidance=False,
        )
        prompt_messages = [SystemMessage(content=system_content)]

        context_lines: list[str] = []
        if summary:
            context_lines.append(f"历史会话摘要：{summary}")
        for item in messages:
            query = (item.query or "").strip()
            if query:
                context_lines.append(f"- {query}")

        if context_lines:
            prompt_messages.append(HumanMessage(content=(
                "以下是用户最近的对话上下文，仅用于判断其关注方向；"
                "**不要直接回答其中任何提问**，也不要复述这些内容：\n"
                + "\n".join(context_lines)
            )))

        prompt_messages.append(HumanMessage(content=(
            "现在请按上面的要求输出这位用户的开场介绍本身："
            "不要回答或复述上面的历史提问，也不要重复同一段内容。"
        )))
        return prompt_messages

    @classmethod
    def _extract_chunk_content(cls, chunk_content: object) -> str:
        """统一解析DeepSeek流式chunk内容，兼容字符串与分块结构"""
        if chunk_content is None:
            return ""

        if isinstance(chunk_content, str):
            return chunk_content

        if isinstance(chunk_content, dict):
            return str(chunk_content.get("text", ""))

        if isinstance(chunk_content, list):
            texts = []
            for item in chunk_content:
                if isinstance(item, str):
                    texts.append(item)
                elif isinstance(item, dict):
                    texts.append(str(item.get("text", "")))
                else:
                    texts.append(str(item))
            return "".join(texts)

        return str(chunk_content)

    @classmethod
    def _contains_markdown_syntax(cls, content: str) -> bool:
        """检测内容是否已经包含明显Markdown结构"""
        if "```" in content:
            return True

        markdown_pattern = re.compile(r"(^|\n)\s*(#{1,6}\s|[-*+]\s|\d+\.\s|>\s|\|.+\|)")
        inline_pattern = re.compile(r"`[^`]+`")
        return bool(markdown_pattern.search(content) or inline_pattern.search(content))

    @classmethod
    def _ensure_introduction_markdown(cls, introduction: str, display_name: str) -> str:
        """将介绍内容兜底格式化为Markdown，避免纯文本展示"""
        normalized = (introduction or "").strip()
        if not normalized:
            return (
                f"### Hi，{display_name}\n\n"
                "- 我是小钰，可以帮你记事、记账、管待办和日程，也能查资料、写文档、动手办事。\n"
                "- 直接说你想做什么就行，不用记命令。"
            )

        if cls._contains_markdown_syntax(normalized):
            return normalized

        lines = [line.strip() for line in normalized.splitlines() if line.strip()]
        sentence_parts: list[str] = []
        for line in lines:
            sentence_parts.extend(
                [
                    part.strip()
                    for part in re.split(r"[。！？!?]\s*", line)
                    if part.strip()
                ]
            )

        if not sentence_parts:
            return f"### Hi，{display_name}\n\n{normalized}"

        title = f"### Hi，{display_name}"
        summary = sentence_parts[0]
        suggestions = sentence_parts[1:4]

        markdown_lines = [title, "", summary]
        if suggestions:
            markdown_lines.extend(["", "#### 建议下一步"])
            markdown_lines.extend([f"- {item}" for item in suggestions])

        return "\n".join(markdown_lines)

    @classmethod
    def convert_create_app_to_tool(cls, account_id: UUID) -> BaseTool:
        """定义自动创建Agent应用LangChain工具"""

        class CreateAppInput(BaseModel):
            """创建Agent/应用输入结构"""

            name: str = Field(
                description="需要创建的Agent/应用名称，长度不超过50个字符"
            )
            description: str = Field(
                description="需要创建的Agent/应用描述，请详细概括该应用的功能"
            )

        @tool("create_app", args_schema=CreateAppInput)
        def create_app(name: str, description: str) -> str:
            """仅当用户明确要求你创建/新建/生成/搭建一个新的分身、Agent 或应用时，才调用此工具。不要将其用于普通问答，不要用于“请使用某个智能体回答”这类场景，也不要因为一时未检索到合适的公共Agent就自动创建新应用。"""
            # 1.调用celery异步任务在后端创建应用与分身草稿
            auto_create_app.delay(name, description, account_id)

            # 2.返回成功提示
            return (
                "已开始创建分身草稿，并自动生成开场白和开场建议问题。"
                f"\n名称: {name}\n描述: {description}"
                "\n完成后会出现在「我的应用 → 我的分身」，可以试跑、修改并提交审核。"
            )

        return create_app

    def convert_propose_agent_creation_to_tool(self, account_id: UUID) -> BaseTool:
        """定义「向管理员提议创建新 Agent」工具。

        与 create_app 的区别：提案不会立即创建，需管理员审批；审批通过后由系统
        自动创建平台 Agent 并发布进路由池。提案前会做能力指纹去重（相似度高时
        标记「建议改进既有」）。
        """

        class ProposeAgentInput(BaseModel):
            """创建 Agent 提案输入结构"""

            requirement: str = Field(
                description="需要什么能力、为什么现有 Agent 不够（一句话，包含任务场景）"
            )
            agent_name: str = Field(
                description="建议的 Agent 名称，长度不超过 50 个字符"
            )
            capabilities: str = Field(
                default="",
                description="逗号分隔的能力标签，如 data_analysis,report；用于去重检索",
            )
            preset_prompt: str = Field(
                default="", description="可选：建议的角色设定（一句话）"
            )

        @tool("propose_agent_creation", args_schema=ProposeAgentInput)
        def propose_agent_creation(
            requirement: str,
            agent_name: str,
            capabilities: str = "",
            preset_prompt: str = "",
        ) -> str:
            """仅当「同类垂类任务反复失败，且已检索不到合适 Agent」时调用：向管理员提交创建新 Agent 的提案。普通问答、一次性任务、用户未明确表达长期需求时不要调用。提案不会立即创建 Agent，需要管理员审批。"""
            from internal.service.agent_creation_proposal_service import (
                AgentCreationProposalService,
            )

            caps = [
                item.strip()
                for item in str(capabilities or "").split(",")
                if item.strip()
            ]
            proposal = AgentCreationProposalService(self.db).create_proposal(
                requirement=requirement,
                account_id=account_id,
                draft_config={
                    "name": str(agent_name or "")[:255],
                    "description": str(requirement or "")[:1024],
                    "preset_prompt": str(preset_prompt or ""),
                    "agent_metadata": {
                        "capabilities": caps,
                        "enabled": True,
                        "primary_pool": "general",
                    },
                },
            )
            return (
                f"已提交创建提案（id={proposal.id}），等待管理员审批。"
                "审批通过后系统会自动创建并发布该 Agent；未通过会保留提案记录。"
            )

        return propose_agent_creation
