"""Agent 主动记忆策展工具（基因4, §2.5）。

三个 LangChain BaseTool，让 Agent 可主动管理用户记忆：
    - memory_add:    新增记忆（调用 LedgerWriter.write_agent_curated）
    - memory_replace: 替换记忆（标记旧记忆 superseded + 写入新记忆）
    - memory_remove:  移除记忆（标记 deprecated）

与系统自动写入路径形成双路径：
    - 系统路径：对话后自动提取，source="system"
    - Agent 路径：Agent 调用本工具主动记录，source="agent_curated"

配额控制：**按账号**计数，24 小时滑动窗口内最多 `memory_add_max_per_session`
次（默认 5），通过 Redis 计数（键 `memory:agent_curated:quota:<account_id>`，
`INCR` 后设 86400s TTL）。

> 键名与配置项名沿用历史的 `per_session`，但**语义是账号级、24 小时窗口**：
> Redis 键不含会话维度，跨会话共用同一计数器（同一账号换会话不会重置）。
> 历史注释曾写"会话级"，与实现不符，已按实现修正。

设计参考: docs/prd/memory-system/03-consolidation-skill-policy-api.md §2.5
"""

import logging
from typing import Any
from uuid import UUID

from langchain_core.tools import BaseTool
from pydantic import BaseModel, ConfigDict, Field

from internal.lib.runtime_context import app_session_scope

logger = logging.getLogger(__name__)

# 账号级配额 Redis 键前缀（键只有 account_id，不含会话维度）
_QUOTA_KEY_PREFIX = "memory:agent_curated:quota:"


class MemoryAddInput(BaseModel):
    """memory_add 入参。"""

    content: str = Field(description="要记录的记忆内容（如用户偏好、习惯、重要事实、账号/密码等机密信息）")
    memory_type: str = Field(
        # 默认 "auto"：交给系统统一分类（三层漏斗），**不要**让 Agent 自己猜。
        #
        # 2026-12-01 生产实测缺陷：默认值曾是 "preference"，Agent 于是把
        # 「腰椎有伤，医生不让搬重物」写成 preference、「手下带六个人」写成
        # identity——**完全绕过显式陈述检测器**，健康/关系/约束三类永远写不进去。
        # 对话自动写入走三层漏斗（LLM 判 0.95+ 准确），而 Agent 手工写却各自猜，
        # 同一件事两条写入路径给出不同分类，是典型的「双权威入口」。
        default="auto",
        description=(
            "记忆类型。**一般留空(auto)即可**——系统会用显式陈述检测器自动判定类别\n"
            "(preference/habit/identity/aversion/goal/capability/health/relationship/constraint)。\n"
            "只有以下情况才需要显式指定：\n"
            "- secret：密码/验证码/密钥/账号（写入即加密，读取需授权）\n"
            "- episode：纯事件记录（不是关于用户的稳定事实）\n"
            "- 其他 9 类：仅当你确信自动判定会错时指定"
        ),
    )


def _resolve_memory_type(content: str, requested: str) -> str:
    """把 ``memory_add`` 的类型解析为最终值（**单一权威**：复用检测器）。

    ## 为什么必须复用（2026-12-01 生产实测）

    Agent 手工写记忆曾完全绕过 `ExplicitStatementDetector`：
    工具默认 `memory_type="preference"`，Agent 看到「腰椎有伤」就传
    `identity`、「只接城西」也传 `identity`——健康与约束三类从未被写入。
    而对话自动写入同一条内容会被判 `health`(0.97)/`constraint`(0.95)。

    **同一件事两条写入路径给不同分类**，正是「双权威入口」的典型症状。

    ## 解析规则

    1. 显式 `secret`/`episode`：直接采用（机密加密与事件记录是工具特有语义，
       检测器不覆盖）；
    2. `auto` 或空：调检测器判定；检测器判非陈述/失败时退回 `preference`；
    3. 其他显式画像类型：**仍然调检测器交叉验证**，若检测器给出高置信度
       （≥0.85）且与 Agent 指定不同，采用检测器的——Agent 对自己写入内容的
       判断不如专用检测器可靠（实测 Agent 常把所有事实写成 identity）。
    """
    value = str(requested or "").strip().lower()
    # 工具特有语义：不经检测器
    if value in {"secret", "episode"}:
        return value

    try:
        from internal.model.memory_models import MemoryEvent
        from internal.service.memory.explicit_detector import ExplicitStatementDetector

        detector = ExplicitStatementDetector()
        # user_id 用占位的合法 UUID：检测器与 MetricsCollector 会读它，
        # 传 "tool" 这类非 UUID 会在下游解析失败（2026-12-01 实测：
        # 直接传 "tool" 时整条判定在异常里静默降级，退回了 Agent 的原始猜测）。
        result = detector.detect(
            MemoryEvent(
                user_id=_PLACEHOLDER_USER_ID,
                content=content,
                metadata={"query": content},
            )
        )
        detected = getattr(getattr(result, "category", None), "value", None)
        if result.is_explicit and detected and float(result.confidence or 0) >= 0.85:
            # 检测器高置信度 → 采用（覆盖 Agent 的手工指定）
            if detected != value:
                logger.info(
                    "_resolve_memory_type: 覆盖 Agent 指定 %s → %s（content=%s）",
                    value or "auto",
                    detected,
                    content[:24],
                )
            return detected
    except Exception:
        logger.warning("_resolve_memory_type: 检测器不可用，回退请求值", exc_info=True)

    if value and value != "auto":
        return value
    return "preference"


# 检测器需要合法 UUID（下游会做 owner 解析），这里是占位值——
# 分类判定与主体无关，只需通过校验。
_PLACEHOLDER_USER_ID = "00000000-0000-0000-0000-000000000000"


class MemoryReplaceInput(BaseModel):
    """memory_replace 入参。"""

    old_memory_id: str = Field(description="要替换的旧记忆 ID")
    new_content: str = Field(description="替换后的新记忆内容")
    memory_type: str = Field(
        default="auto",
        description="新记忆的类型（同 memory_add 的 memory_type，一般留空 auto 由系统判定）",
    )


class MemoryRemoveInput(BaseModel):
    """memory_remove 入参。"""

    memory_id: str = Field(
        default="",
        description="要移除的记忆 ID；与 content 二选一，优先使用 ID",
    )
    content: str = Field(
        default="",
        description=(
            "用于定位记忆的关键词或原句片段（多个关键词用空格分隔）；"
            "不知道 ID 时用它按内容查找，找到唯一匹配才删除，多条会返回候选 ID"
        ),
    )


def _match_memory_rows(rows: list[Any], keywords: str) -> tuple[str, list[tuple[str, str]]]:
    """按关键词匹配记忆行：唯一命中返回 ID，多条返回候选，无命中返回空。

    机密记忆的 ``content`` 是密文，直接做子串匹配永远找不到；这里先解密再匹配
    （只在服务端内存中处理，不返回明文）。这是用户说「删掉那条密码」能生效的前提。
    """
    import re

    from internal.service.memory.confidential_content_service import (
        ConfidentialContentService,
    )

    def _text(row: Any) -> str:
        content = str(row.content or "")
        if ConfidentialContentService.is_encrypted_content(content):
            return ConfidentialContentService.decode(content)
        return content

    tokens = [item for item in re.split(r"[\s，,。；;、]+", keywords) if len(item) >= 2]
    if not tokens:
        tokens = [keywords]
    # 用户描述与原句往往不完全一致（「测试密码」vs「测试环境密码」），
    # 按「命中一半以上关键词」筛候选，再要求唯一才删除——宁可多问一次，不误删。
    required = max(1, (len(tokens) + 1) // 2)
    scored: list[tuple[int, Any]] = []
    for row in rows:
        text = _text(row)
        score = sum(1 for token in tokens if token in text)
        if score >= required:
            scored.append((score, row))
    scored.sort(key=lambda item: item[0], reverse=True)
    matches = [row for _score, row in scored]
    if len(matches) == 1:
        return str(matches[0].id), []
    if len(matches) > 1:
        def _preview(row: Any) -> str:
            # 机密记忆在服务端解密只用于匹配；**不得把明文回显给模型**
            # （2026-11-28 审计：此前候选列表直接拼解密后前 60 字，绕过读取确认闸门）。
            content = str(row.content or "")
            if ConfidentialContentService.is_encrypted_content(content):
                return "（机密记忆，内容不显示）"
            return content[:60]

        return "", [(str(row.id), _preview(row)) for row in matches[:5]]
    return "", []


def _check_quota(account_id: Any) -> bool:
    """检查配额：**账号级** 24 小时窗口内最多 `memory_add_max_per_session` 次。

    通过 Redis `INCR` + `EXPIRE 86400` 计数（首次自增时设 TTL）。降级时允许通过。

    键只有 `account_id`、**不含会话维度**，因此同一账号跨会话共用计数器，
    换会话不会重置——注释里的"会话级"是历史遗留的错误描述。

    注意：本函数不自行进入 app context——它只被 `MemoryAddTool._run` 在
    `app_session_scope()` 内部调用；若在此再套一层，退出时会提前
    `db.session.remove()`，反而破坏外层作用域。
    """
    try:
        from internal.context import current_app
        from internal.config.memory_settings import settings

        max_per_session = settings.write.memory_add_max_per_session
        redis_client = current_app.extensions.get("redis")
        if redis_client is None:
            return True  # Redis 不可用时降级允许

        key = f"{_QUOTA_KEY_PREFIX}{account_id}"
        current = redis_client.incr(key)
        if current == 1:
            redis_client.expire(key, 86400)  # 24h 窗口（账号级）
        return current <= max_per_session
    except Exception:
        logger.warning("_check_quota: 配额检查失败，降级允许", exc_info=True)
        return True


class MemoryAddTool(BaseTool):
    """Agent 主动新增记忆工具。"""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    name: str = "memory_add"
    display_label: str = "记住这件事"
    description: str = (
        "主动记录用户的重要信息到长期记忆。"
        "适用于：用户明确表达的偏好/习惯/目标/健康/人际/业务约束、重要事实、"
        "需要记住的约定，以及用户要求小钰记住的账号/密码/验证码等机密信息"
        "（memory_type=secret，写入即加密）。\n\n"
        "**配额提示（重要）**：本工具按账号 24 小时内最多 5 次。若返回「已达上限」，"
        "**不要告诉用户『重开会话就行』**——配额不按会话重置，重开也没用。"
        "正确说法：「这条我这轮先记着，24 小时内的自动记忆额度用完了」；"
        "并说明**正常聊天时系统仍会自动记住重要信息**，用户不需要专门让它记。\n\n"
        "不要记录琐碎或临时的信息。用户说的事本来就会被自动记忆捕获，"
        "只有需要**立刻确保**记住（如密码、明确叮嘱）时才调用本工具。"
    )
    args_schema: type[BaseModel] = MemoryAddInput

    flask_app: Any = None
    account_id: Any = None
    conversation_id: str = ""
    message_id: str = ""

    def _run(self, content: str, memory_type: str = "auto", **kwargs: Any) -> str:
        if self.flask_app is None:
            return "记忆写入不可用：缺少应用上下文"

        with app_session_scope():
            # 配额检查
            if not _check_quota(self.account_id):
                # 文案必须准确（2026-12-01 生产实测）：配额是**账号级 24h 窗口**，
                # 不按会话重置。原文案「请下次对话再记录」会诱导 Agent 告诉用户
                # 「重开会话就行」——而重开会话并不会重置，用户白折腾。
                # 同时说明「自动记忆仍工作」，避免用户误以为系统彻底记不住了。
                return (
                    "本工具 24 小时内 5 次的主动记忆额度已用完（按账号计，"
                    "重开会话不会重置）。请告诉用户：这条这轮先记着，"
                    "24 小时额度恢复后可以主动存；**正常聊天时系统仍会自动记住重要信息**，"
                    "不需要专门让助手记。"
                )

            # 统一分类（单一权威）：Agent 手工指定的类型只作参考，
            # 以显式陈述检测器的高置信度结果为准（2026-12-01 修复）。
            resolved_type = _resolve_memory_type(content, memory_type)
            # 只在**分类被检测器改写**时留痕：这是排查「为什么这条记忆变成了
            # 另一类」的关键事实（DB metadata 里也有 requested_type，但日志更直观）。
            # 一致时不打（避免每条都刷一行）。
            if resolved_type != str(memory_type or "").strip().lower():
                logger.warning(
                    "memory_add 分类被检测器改写: %s → %s content=%s",
                    str(memory_type or "auto"),
                    resolved_type,
                    content[:26],
                )

            try:
                from app.http.app import injector
                from internal.entity.memory_owner_entity import MemoryOwnerKey
                from internal.service.memory.ledger_writer import LedgerWriter

                writer = injector.get(LedgerWriter)
                memory_id = writer.write_agent_curated(
                    owner_key=MemoryOwnerKey.for_user(self.account_id),
                    content=content,
                    memory_type=resolved_type,
                    # 落库解析痕迹：`requested_type`（Agent 传的原值）与
                    # `type_resolved_by`（谁定的最终类型）让「分类为什么是这样」
                    # 可追溯，不必再从日志反推（2026-12-01 可观测性要求）。
                    metadata={
                        "requested_type": str(memory_type or "auto"),
                        "type_resolved_by": (
                            "detector" if resolved_type != str(memory_type or "").strip().lower()
                            else "agent"
                        ),
                    },
                )
                if memory_id:
                    # 标记本轮已策展：系统记忆写路径看到后跳过同轮 episode，
                    # 避免「删掉偏好后系统 episode 仍召回」的双写污染。
                    try:
                        from internal.context import current_app

                        redis_client = current_app.extensions.get("redis")
                        if redis_client is not None and str(self.conversation_id or "").strip():
                            # 键含 message_id：会话级键在 worker 并发/乱序时会把
                            # 下一轮的标记消费掉（漏写/重复，2026-11-28 审计）。
                            marker = f"memory:agent_curated:{self.conversation_id}"
                            if str(self.message_id or "").strip():
                                marker = (
                                    f"{marker}:{str(self.message_id).strip()}"
                                )
                            redis_client.set(marker, "1", ex=600)
                    except Exception:
                        logger.debug("设置 Agent 策展标记失败（不影响写入）", exc_info=True)
                    return f"记忆已记录（ID: {memory_id}）"
                return "记忆写入失败"
            except Exception:
                logger.warning("MemoryAddTool._run: 失败", exc_info=True)
                return "记忆写入失败"

    async def _arun(self, content: str, memory_type: str = "auto", **kwargs: Any) -> str:
        return self._run(content, memory_type, **kwargs)


class MemoryReplaceTool(BaseTool):
    """Agent 主动替换记忆工具。"""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    name: str = "memory_replace"
    display_label: str = "更新记忆"
    description: str = (
        "替换已有记忆。旧记忆标记为已过时，新记忆写入。"
        "适用于：用户偏好改变、信息更新、纠正错误记忆。"
    )
    args_schema: type[BaseModel] = MemoryReplaceInput

    flask_app: Any = None
    account_id: Any = None

    def _run(self, old_memory_id: str, new_content: str, memory_type: str = "auto", **kwargs: Any) -> str:
        if self.flask_app is None:
            return "记忆替换不可用：缺少应用上下文"

        with app_session_scope():
            try:
                from app.http.app import injector
                from internal.entity.memory_owner_entity import MemoryOwnerKey
                from internal.service.memory.ledger_writer import LedgerWriter

                # 与 memory_add 同源：分类判定统一走检测器（2026-12-01）
                resolved_type = _resolve_memory_type(new_content, memory_type)

                writer = injector.get(LedgerWriter)
                owner_key = MemoryOwnerKey.for_user(self.account_id)

                # 1. 标记旧记忆为 superseded
                ok = writer.invalidate_agent_curated(
                    owner_key=owner_key,
                    memory_id=old_memory_id,
                    action="replace",
                )
                if not ok:
                    return f"旧记忆 {old_memory_id} 不存在或无权操作"

                # 2. 写入新记忆
                new_id = writer.write_agent_curated(
                    owner_key=owner_key,
                    content=new_content,
                    memory_type=resolved_type,
                    metadata={
                        "replaces": old_memory_id,
                        "requested_type": str(memory_type or "auto"),
                    },
                )
                if new_id:
                    return f"记忆已替换（新 ID: {new_id}，旧 ID: {old_memory_id}）"
                return "新记忆写入失败，旧记忆已标记为过时"
            except Exception:
                logger.warning("MemoryReplaceTool._run: 失败", exc_info=True)
                return "记忆替换失败"

    async def _arun(self, old_memory_id: str, new_content: str, memory_type: str = "auto", **kwargs: Any) -> str:
        return self._run(old_memory_id, new_content, memory_type, **kwargs)


class MemoryRemoveTool(BaseTool):
    """Agent 主动移除记忆工具。"""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    name: str = "memory_remove"
    display_label: str = "删除记忆"
    description: str = (
        "移除已有记忆（标记为已废弃）。"
        "适用于：用户要求忘记某事、记忆过时且无需替换。"
        "知道 memory_id 就直接传；不知道时用 content 传关键词（多个词用空格分隔），"
        "工具会查找唯一匹配；多条匹配会返回候选 ID。此操作不可逆。"
    )
    args_schema: type[BaseModel] = MemoryRemoveInput

    flask_app: Any = None
    account_id: Any = None

    def _run(
        self,
        memory_id: str = "",
        content: str = "",
        **kwargs: Any,
    ) -> str:
        if self.flask_app is None:
            return "记忆移除不可用：缺少应用上下文"

        target_id = str(memory_id or "").strip()
        keywords = str(content or "").strip()
        if not target_id and not keywords:
            return "请提供记忆 ID，或用 content 描述要删除的记忆"

        with app_session_scope():
            try:
                from app.http.app import injector
                from internal.entity.memory_owner_entity import MemoryOwnerKey
                from internal.service.memory.ledger_writer import LedgerWriter

                writer = injector.get(LedgerWriter)
                if not target_id:
                    target_id, candidates = self._find_memory_ids(keywords)
                    if not target_id:
                        if candidates:
                            lines = "\n".join(
                                f"- {item_id}：{excerpt}" for item_id, excerpt in candidates
                            )
                            return f"找到多条匹配记忆，请用 memory_id 指定要删除哪一条：\n{lines}"
                        return "没有找到匹配的记忆，未删除"
                ok = writer.invalidate_agent_curated(
                    owner_key=MemoryOwnerKey.for_user(self.account_id),
                    memory_id=target_id,
                    action="remove",
                )
                if ok:
                    return f"记忆 {target_id} 已移除"
                return f"记忆 {target_id} 不存在或无权操作"
            except Exception:
                logger.warning("MemoryRemoveTool._run: 失败", exc_info=True)
                return "记忆移除失败"

    def _find_memory_ids(
        self, keywords: str
    ) -> tuple[str, list[tuple[str, str]]]:
        """按关键词查找 Agent 主动写入的记忆。

        返回 ``(唯一ID, 候选列表)``：唯一匹配返回 ID；多条/无匹配返回空 ID，
        多条时附 ``(id, 摘要)`` 让模型改用 memory_id。
        只检索 ``created_from='agent_curated'``，系统自动记忆不在此工具权限内。
        """
        from internal.extension.database_extension import db
        from internal.model import UserMemory

        rows = (
            db.session.query(UserMemory)
            .filter(
                UserMemory.owner_account_id == self.account_id,
                UserMemory.status == "active",
                UserMemory.created_from == "agent_curated",
            )
            .all()
        )
        return _match_memory_rows(rows, keywords)

    async def _arun(self, memory_id: str = "", content: str = "", **kwargs: Any) -> str:
        return self._run(memory_id=memory_id, content=content, **kwargs)


class MediaMemoryReadInput(BaseModel):
    query: str = Field(
        default="",
        description="要查的是哪段媒体，用自然语言描述（如「那个辛特尔的预告片」「刚才发的录音」）",
    )
    media_id: str = Field(default="", description="媒体 id（可选；不知道就用 query 定位）")
    start_sec: float | None = Field(default=None, description="读取起始秒（可选）")
    end_sec: float | None = Field(default=None, description="读取结束秒（可选）")


class MediaMemoryReadTool(BaseTool):
    """读取媒体记忆原文：图片完整描述 / 音频全文 / 视频时间轴片段。

    记忆正文只有摘要（参与召回）；用户追问媒体细节时，模型必须读这里的原文，
    否则只能编。返回内容按时间段或语义片段裁剪，避免一次塞满上下文。
    """

    model_config = ConfigDict(arbitrary_types_allowed=True)

    name: str = "media_memory_read"
    display_label: str = "查看媒体记忆"
    description: str = (
        "读取用户之前发的图片/录音/视频的**原始内容**：图片完整文字描述、音频全文转写、"
        "视频时间轴（每段起止秒 + 画面描述 + 语音转写）。"
        "当用户追问媒体里的具体细节时使用，例如「视频第3分钟讲了什么」「那张图里写了什么字」"
        "「那段录音里我提到的时间」。先用 query 定位媒体；返回的 media_id 可在后续"
        "按 start_sec/end_sec 精确读取片段。只根据返回内容回答，不要编造。"
    )
    args_schema: type[BaseModel] = MediaMemoryReadInput

    flask_app: Any = None
    account_id: Any = None

    def _run(
        self,
        query: str = "",
        media_id: str = "",
        start_sec: float | None = None,
        end_sec: float | None = None,
        **kwargs: Any,
    ) -> str:
        if self.flask_app is None:
            return "媒体记忆不可用：缺少应用上下文"
        import json

        try:
            with app_session_scope():
                from app.http.app import injector
                from internal.entity.memory_owner_entity import MemoryOwnerKey
                from internal.service.memory.media_memory_service import (
                    MediaMemoryService,
                )

                result = injector.get(MediaMemoryService).read(
                    owner_key=MemoryOwnerKey.for_user(self.account_id),
                    query=str(query or ""),
                    media_id=str(media_id or ""),
                    start_sec=start_sec,
                    end_sec=end_sec,
                )
            return json.dumps(result, ensure_ascii=False, default=str)
        except Exception as exc:
            logger.warning("MediaMemoryReadTool._run 失败", exc_info=True)
            return json.dumps({"found": False, "error": str(exc)}, ensure_ascii=False)

    async def _arun(
        self,
        query: str = "",
        media_id: str = "",
        start_sec: float | None = None,
        end_sec: float | None = None,
        **kwargs: Any,
    ) -> str:
        return self._run(query, media_id, start_sec, end_sec, **kwargs)


def create_agent_memory_tools(
    *,
    flask_app: Any,
    account_id: UUID,
    conversation_id: str = "",
    message_id: str = "",
) -> list[BaseTool]:
    """创建 Agent 记忆策展工具集（memory_add + memory_replace + memory_remove）。

    Args:
        flask_app: Flask 应用实例
        account_id: 用户账号 ID

    Returns:
        包含三个 BaseTool 的列表
    """
    return [
        MemoryAddTool(
            flask_app=flask_app,
            account_id=account_id,
            conversation_id=str(conversation_id or ""),
            message_id=str(message_id or ""),
        ),
        MemoryReplaceTool(flask_app=flask_app, account_id=account_id),
        MemoryRemoveTool(flask_app=flask_app, account_id=account_id),
        MediaMemoryReadTool(flask_app=flask_app, account_id=account_id),
    ]
