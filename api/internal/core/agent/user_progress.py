"""用户可见任务进度叙述层（单一权威入口）。

用户面流式对话只展示「任务执行步骤」：口语化中文、实时进度、多智能体卡片明细。
技术细节（CoT/英文工具名/工具参数/原始结果）只服务管理端与调试面，不再进入用户面。

本模块承担两件事，均为**唯一权威**：

1. ``resolve_tool_label``：工具名 → 用户可读中文名（优先级：工具对象 metadata →
   内置工具注册表 label → 系统内部工具映射 → 名称本身含中文 → 「工具」兜底）。
2. ``build_progress_thought`` 系列：构造 ``agent_progress`` 事件的统一入口。

载荷约定（承载在 ``AgentThought.tool_input[progress]``，不改模型、不写迁移）：

.. code-block:: json

    {
      "stage": "plan | dispatch | tool | subagent | agent | memory",
      "status": "pending | running | success | error",
      "tool_label": "谷歌Serper搜索",
      "agent_id": "task-1",
      "agent_name": "资料检索",
      "steps": [{"text": "查资料", "status": "pending"}],
      "agents": [{"id": "task-1", "name": "资料检索"}],
      "reason": "blocked | cancelled | timeout | redirected | interrupted | replayed | error",
      "text": "可选补充（如子任务结果摘要）",
      "duration_ms": 1200
    }

``reason`` 由前端映射为对应口语化文案（用户取消/超时/被拦截等），前端未识别的
reason 走通用失败文案。
"""

from __future__ import annotations

import json
import logging
import re
import uuid
from enum import Enum
from typing import Any, Optional
from uuid import UUID

from internal.core.agent.entities.queue_entity import AgentThought, QueueEvent

logger = logging.getLogger(__name__)

# tool_input 中承载进度载荷的字段名（与 deep_step 的 tool_input.timeline 同层约定）
PROGRESS_FIELD = "progress"

_CJK_RE = re.compile(r"[\u4e00-\u9fff]")

# 系统内部工具（非 provider 注册，或注册名为英文别名）的中文名兜底映射。
# 注意：provider 内置工具**不在此表**——它们的权威中文名在注册表 label，
# 由 _builtin_tool_label 统一反查，避免在此重复维护。
_INTERNAL_TOOL_LABELS: dict[str, str] = {
    # deepagents 内置工具（待办唯一权威是仓库 todo 工具，其中文名在注册表 label；
    # 库内置 write_todos 已被排除，见 deep_thinking_agent._exclude_deepagents_todo_middleware）
    "task": "子任务",
    "execute": "执行代码",
    "write_file": "写入文件",
    "save_file": "保存文件",
    "read_file": "读取文件",
    "edit_file": "编辑文件",
    "ls": "查看目录",
    "glob": "查找文件",
    "grep": "搜索内容",
    # 本仓库系统工具
    "search_knowledge_base": "知识库检索",
    "dataset_retrieval": "知识库检索",
    "recall_dataset": "知识库检索",
    "request_more_tools": "申请补充工具",
    "os_file_task": "本机文件操作",
    "os_snapshot": "系统快照",
    "os_workspace_scope": "工作区授权",
    "computer_action": "电脑操作",
    "browser_action": "浏览器操作",
}

_FALLBACK_TOOL_LABEL = "工具"


class ProgressStage(str, Enum):
    """用户进度阶段。"""

    PLAN = "plan"  # 任务拆解/步骤梳理
    DISPATCH = "dispatch"  # 多智能体派发
    TOOL = "tool"  # 单步工具执行
    SUBAGENT = "subagent"  # 深度思考的 subagent 调度
    AGENT = "agent"  # 多智能体生命周期（某智能体开始/完成）
    MEMORY = "memory"  # 记忆召回


class ProgressStatus(str, Enum):
    """用户进度状态。"""

    PENDING = "pending"
    RUNNING = "running"
    SUCCESS = "success"
    ERROR = "error"


# deep_step 的 status → 用户进度 status
_DEEP_STEP_STATUS_MAP: dict[str, str] = {
    "start": ProgressStatus.RUNNING.value,
    "success": ProgressStatus.SUCCESS.value,
    "error": ProgressStatus.ERROR.value,
    "warning": ProgressStatus.ERROR.value,
}

# 待办状态别名 → 规范态（单一权威：normalize_plan_steps / 深度时间线中间件 /
# 收尾快照三处共用，禁止各自再维护一份别名表）
_TODO_STATUS_ALIASES: dict[str, str] = {
    "completed": "completed",
    "complete": "completed",
    "done": "completed",
    "success": "completed",
    "succeeded": "completed",
    "finished": "completed",
    "error": "error",
    "failed": "error",
    "fail": "error",
    "failure": "error",
    "in_progress": "in_progress",
    "progress": "in_progress",
    "running": "in_progress",
    "working": "in_progress",
    "doing": "in_progress",
    "start": "in_progress",
    "cancelled": "cancelled",
    "canceled": "cancelled",
    "pending": "pending",
    "todo": "pending",
    "to_do": "pending",
    "wait": "pending",
    "waiting": "pending",
    "not_started": "pending",
}

# 规范态 → 用户进度状态（cancelled 由 normalize_plan_steps 提前跳过，此处仅兜底）
_TODO_STATUS_MAP: dict[str, str] = {
    "completed": ProgressStatus.SUCCESS.value,
    "in_progress": ProgressStatus.RUNNING.value,
    "error": ProgressStatus.ERROR.value,
    "pending": ProgressStatus.PENDING.value,
    "cancelled": ProgressStatus.PENDING.value,
}


def normalize_todo_status(status: Any) -> str:
    """待办状态别名 → 规范态（pending/in_progress/completed/error/cancelled）。"""
    normalized = str(status or "").strip().lower().replace("-", "_").replace(" ", "_")
    return _TODO_STATUS_ALIASES.get(normalized, "pending")


def _metadata_label(tool: Any) -> str:
    """读取工具对象 metadata 中的展示名（MCP/CLI 的 binding_label/tool_title、技能 display_label）。"""
    metadata = getattr(tool, "metadata", None)
    if not isinstance(metadata, dict):
        return ""
    for key in ("display_label", "tool_title", "binding_label"):
        value = str(metadata.get(key) or "").strip()
        if value:
            return value
    return ""


def _builtin_tool_label(tool_name: str) -> str:
    """内置工具注册表反查中文名（DB 镜像 / YAML 的 ToolEntity.label）。"""
    try:
        from app.http.module import injector
        from internal.core.tools.builtin_tools.providers import BuiltinProviderManager

        manager = injector.get(BuiltinProviderManager)
    except Exception:
        return ""
    try:
        for provider in manager.get_providers():
            entity = provider.get_tool_entity(tool_name)
            label = str(getattr(entity, "label", "") or "").strip()
            if label:
                return label
    except Exception:
        logger.debug("内置工具中文名反查失败: %s", tool_name, exc_info=True)
    return ""


def resolve_tool_label(tool_name: str, tool: Any = None) -> str:
    """工具名 → 用户可读中文名（唯一权威解析入口，绝不回退英文原名）。"""
    name = str(tool_name or "").strip()
    if not name:
        return _FALLBACK_TOOL_LABEL
    label = _metadata_label(tool)
    if label:
        return label
    label = _builtin_tool_label(name)
    if label:
        return label
    label = _INTERNAL_TOOL_LABELS.get(name, "")
    if label:
        return label
    # 自定义工具（API 工具等）注册名本身可读时原样使用
    if _CJK_RE.search(name):
        return name
    return _FALLBACK_TOOL_LABEL


def resolve_task_uuid(value: Any) -> UUID:
    """任务标识 → UUID（非 UUID 字符串按命名空间哈希稳定化，保证同一标识幂等）。"""
    try:
        return UUID(str(value))
    except (ValueError, TypeError, AttributeError):
        return uuid.uuid5(uuid.NAMESPACE_URL, str(value))


def normalize_plan_steps(todos: Any) -> list[dict[str, Any]]:
    """待办列表 → 用户进度步骤（[] 表示无有效步骤）。

    取消项（cancelled）不进步骤清单：它已不属于当前计划，而卡片状态机只有
    待执行/进行中/已完成/失败四态，落成「待执行」会误导用户。
    """
    steps: list[dict[str, Any]] = []
    if not isinstance(todos, list):
        return steps
    for item in todos:
        if isinstance(item, dict):
            text = str(
                item.get("title") or item.get("content") or item.get("description") or ""
            ).strip()
            canonical_status = normalize_todo_status(item.get("status"))
            if canonical_status == "cancelled":
                continue
            status = _TODO_STATUS_MAP[canonical_status]
        else:
            text = str(item or "").strip()
            status = ProgressStatus.PENDING.value
        if text:
            steps.append({"text": text, "status": status})
    return steps


def build_progress_thought(
    *,
    task_id: UUID,
    stage: ProgressStage | str,
    status: ProgressStatus | str,
    event_id: Optional[UUID] = None,
    tool_name: str = "",
    tool: Any = None,
    tool_label: str = "",
    agent_id: str = "",
    agent_name: str = "",
    steps: Optional[list[dict[str, Any]]] = None,
    agents: Optional[list[dict[str, Any]]] = None,
    reason: str = "",
    text: str = "",
    duration_ms: int = 0,
    user_action: Optional[dict[str, Any]] = None,
    workbench: Optional[dict[str, Any]] = None,
    disk_card: Optional[dict[str, Any]] = None,
) -> AgentThought:
    """构造 ``agent_progress`` 事件（用户面进度的唯一构造入口）。

    ``user_action``：工具声明「需要用户当场做一个动作」（如平台登录扫码、授权目录）。
    载荷里带上后，前端把它渲染成**对话内可点击的卡片**，而不是让用户自己去找入口——
    这是「入口放在用户注意力所在处」的统一机制（见 docs/prd/modules/01-agent-tool-pool.md）。

    ``workbench``：工具声明「本次产物有一个可视化作业面」（如出片草稿）。
    载荷里带上后，前端打开**右侧工作台**对应作业面（长时/大面积作业的展示位，
    与 user_action 同一条「工具声明 → 前端渲染」机制）。

    ``disk_card``：工具声明「本次磁盘作业的可视化面板」（清理 / 软件搬家 / 磁盘整理）。
    载荷里带上后，前端渲染成**带现状数据与可选动作的卡片**（分类体积、候选程序、
    碎片率 + 「清理选中项 / 搬到 D: / 开始优化」按钮），用户一眼看清现状再决定怎么操作。
    """
    thought_id = event_id or uuid.uuid4()
    progress: dict[str, Any] = {
        "stage": str(getattr(stage, "value", stage)),
        "status": str(getattr(status, "value", status)),
        # 稳定分组键：running 与终态共享同一 event_id，前端据此合并为一行/一张卡片。
        # 载荷内自带该键（而非只依赖事件 id），使**落库后刷新**也能合并
        # （DB 行 id 与事件 id 不同，历史回放只能靠载荷内字段归组）。
        "event_id": str(thought_id),
    }
    label = str(tool_label or "").strip() or (
        resolve_tool_label(tool_name, tool) if tool_name else ""
    )
    if label:
        progress["tool_label"] = label
    if agent_id:
        progress["agent_id"] = str(agent_id)
    if agent_name:
        progress["agent_name"] = str(agent_name)
    if steps:
        progress["steps"] = steps
    if agents:
        progress["agents"] = agents
    if reason:
        progress["reason"] = str(reason)
    if text:
        progress["text"] = str(text)
    if duration_ms:
        progress["duration_ms"] = int(duration_ms)
    if isinstance(user_action, dict) and str(user_action.get("type") or "").strip():
        progress["user_action"] = user_action
    if isinstance(workbench, dict) and str(workbench.get("type") or "").strip():
        progress["workbench"] = workbench
    if isinstance(disk_card, dict) and str(disk_card.get("kind") or "").strip():
        progress["disk_card"] = disk_card

    return AgentThought(
        id=thought_id,
        task_id=task_id,
        event=QueueEvent.AGENT_PROGRESS,
        tool=tool_name,
        tool_input={PROGRESS_FIELD: progress},
        latency=0,
    )


def build_plan_progress_thought(
    *,
    task_id: UUID,
    event_id: Optional[UUID] = None,
    status: ProgressStatus | str = ProgressStatus.SUCCESS,
    steps: Optional[list[dict[str, Any]]] = None,
) -> AgentThought:
    """任务拆解（步骤清单）进度。"""
    return build_progress_thought(
        task_id=task_id,
        event_id=event_id,
        stage=ProgressStage.PLAN,
        status=status,
        steps=steps,
    )


def resolve_plan_event_id(task_id: UUID) -> UUID:
    """任务拆解卡的事件 id（同一 task 的所有 plan 更新共享它）。

    路由计划快照、todo 工具结果镜像、收尾快照三处共用：若各用独立 id，前端会把
    每次更新渲染成一张新卡；共享后始终一张、内容原地替换（合并语义见
    ``ui/src/views/shared/chat-progress.ts`` 的 event_id 归组）。
    """
    return uuid.uuid5(uuid.NAMESPACE_URL, f"plan:{task_id}")


def parse_todo_tool_result(result: Any) -> list[dict[str, Any]]:
    """todo 工具结果 → 待办项列表（单一解析权威，两条执行路径共用）。

    结果形如 ``{"ok": true, "todos": [{id, content, status}], "summary": {...}}``
    （JSON 字符串或 dict）。为什么按**结果**而不是调用参数镜像：merge 语义下参数
    只含增量项，按参数渲染会丢失清单里的其它项，结果才是合并后的权威全量。
    解析失败 / ``ok=false`` / 无 todos 时返回 []。
    """
    payload = result
    if isinstance(payload, str):
        text = payload.strip()
        if not text:
            return []
        try:
            payload = json.loads(text)
        except (json.JSONDecodeError, TypeError, ValueError):
            return []
    if not isinstance(payload, dict):
        return []
    if payload.get("ok") is False:
        return []
    todos = payload.get("todos")
    if not isinstance(todos, list):
        return []
    return [item for item in todos if isinstance(item, dict)]


def build_plan_progress_from_todo_result(
    *,
    task_id: UUID,
    result: Any,
) -> Optional[AgentThought]:
    """todo 工具结果 → 任务拆解卡进度（与路由快照共享同一 event_id，原地更新）。

    返回 None 表示无有效待办（解析失败 / 全为取消项）——调用方**不得**发布空事件：
    空载荷会清空共享同一 event_id 的已有卡片。
    """
    steps = normalize_plan_steps(parse_todo_tool_result(result))
    if not steps:
        return None
    return build_plan_progress_thought(
        task_id=task_id,
        event_id=resolve_plan_event_id(task_id),
        status=ProgressStatus.SUCCESS,
        steps=steps,
    )


def finalize_todo_items(todos: Any) -> list[dict[str, Any]]:
    """收尾快照：error / cancelled 保留，其余待办一律标记为已完成。

    与深度路径既有「待办事项最终快照」同一语义（两条路径共用，避免各写一套）：
    任务正常收尾即计划完成；模型普遍只写一次清单、不逐项回写状态，若不收尾，
    卡片会永远停在「待执行」（2026-10-12 缺陷）。
    """
    if not isinstance(todos, list):
        return []
    finalized: list[dict[str, Any]] = []
    for item in todos:
        if not isinstance(item, dict):
            continue
        canonical_status = normalize_todo_status(item.get("status"))
        status = canonical_status if canonical_status in {"error", "cancelled"} else "completed"
        finalized.append({**item, "status": status})
    return finalized


def build_plan_final_snapshot(*, task_id: UUID, todos: Any) -> Optional[AgentThought]:
    """任务收尾 → 任务拆解卡最终快照（与 todo 结果镜像共享同一 event_id，原地更新）。

    返回 None 表示无有效待办，调用方不发布事件（空载荷会清空已有卡片）。
    """
    steps = normalize_plan_steps(finalize_todo_items(todos))
    if not steps:
        return None
    return build_plan_progress_thought(
        task_id=task_id,
        event_id=resolve_plan_event_id(task_id),
        status=ProgressStatus.SUCCESS,
        steps=steps,
    )


def build_dispatch_progress_thought(
    *,
    task_id: UUID,
    event_id: Optional[UUID] = None,
    agents: list[dict[str, Any]],
) -> AgentThought:
    """多智能体派发进度（agents 为 roster：``[{"id": ..., "name": ...}]``）。"""
    return build_progress_thought(
        task_id=task_id,
        event_id=event_id,
        stage=ProgressStage.DISPATCH,
        status=ProgressStatus.SUCCESS,
        agents=agents,
    )


def build_agent_progress_thought(
    *,
    task_id: UUID,
    event_id: Optional[UUID] = None,
    agent_id: str,
    agent_name: str = "",
    status: ProgressStatus | str = ProgressStatus.RUNNING,
    text: str = "",
) -> AgentThought:
    """单个智能体的生命周期进度（卡片状态）。"""
    return build_progress_thought(
        task_id=task_id,
        event_id=event_id,
        stage=ProgressStage.AGENT,
        status=status,
        agent_id=agent_id,
        agent_name=agent_name,
        text=text,
    )


def build_memory_progress_thought(
    *,
    task_id: UUID,
    event_id: Optional[UUID] = None,
    status: ProgressStatus | str = ProgressStatus.SUCCESS,
) -> AgentThought:
    """记忆召回进度。"""
    return build_progress_thought(
        task_id=task_id,
        event_id=event_id,
        stage=ProgressStage.MEMORY,
        status=status,
    )


def build_tool_progress_thought(
    *,
    task_id: UUID,
    event_id: UUID,
    tool_name: str,
    tool: Any = None,
    status: ProgressStatus | str,
    reason: str = "",
    duration_ms: int = 0,
    user_action: Optional[dict[str, Any]] = None,
    workbench: Optional[dict[str, Any]] = None,
    disk_card: Optional[dict[str, Any]] = None,
) -> AgentThought:
    """单步工具执行进度（running/success/error，同一 event_id 原地更新）。"""
    return build_progress_thought(
        task_id=task_id,
        event_id=event_id,
        stage=ProgressStage.TOOL,
        status=status,
        tool_name=tool_name,
        tool=tool,
        reason=reason,
        duration_ms=duration_ms,
        user_action=user_action,
        workbench=workbench,
        disk_card=disk_card,
    )


def build_deep_step_progress_thought(
    *,
    task_id: UUID,
    step_id: UUID,
    step_type: str,
    status: str,
    tool: str = "",
    tool_obj: Any = None,
    tool_input: Optional[dict[str, Any]] = None,
) -> Optional[AgentThought]:
    """深度思考时间线步骤 → 用户进度镜像。

    返回 None 表示该步骤不进入用户面（路由决策/反思归档/产物收集等内部步骤）。
    """
    step_type_value = str(step_type or "")
    status_value = _DEEP_STEP_STATUS_MAP.get(str(status or ""), ProgressStatus.RUNNING.value)
    tool_name = str(tool or "")
    todos = (tool_input or {}).get("todos") if isinstance(tool_input, dict) else None

    # 任务拆解（todo 工具调用与最终快照都归入 plan 检查清单；共享同一 event_id 原地更新）
    if tool_name == "todo" or step_type_value == "plan":
        # todo 的 start 步骤只带调用参数（merge 语义下是增量项），不作卡片数据源：
        # 成功步骤才携带结果全量（见 DeepTimelineMiddleware.wrap_tool_call）
        if tool_name == "todo" and str(status or "") == "start":
            return None
        steps = normalize_plan_steps(todos)
        if not steps:
            # 空步骤不发布：plan 卡共享稳定 event_id，空载荷会把已有卡片清空
            # （如深度路由决策步骤、todo 调用被拒或结果解析失败）
            return None
        return build_plan_progress_thought(
            task_id=task_id,
            event_id=resolve_plan_event_id(task_id),
            status=status_value,
            steps=steps,
        )

    # 与用户任务无关的内部步骤：路由决策、反思归档、产物收集
    if tool_name == "state_backend" or step_type_value in {"reflection", "artifact"}:
        return None

    stage = (
        ProgressStage.SUBAGENT if step_type_value == "subagent" else ProgressStage.TOOL
    )
    return build_progress_thought(
        task_id=task_id,
        event_id=step_id,
        stage=stage,
        status=status_value,
        tool_name=tool_name,
        tool=tool_obj,
    )


def stamp_agent_progress(
    thought: AgentThought,
    *,
    agent_id: str,
    agent_name: str = "",
) -> AgentThought:
    """给子智能体的进度事件打上归属（多智能体卡片实时明细）。"""
    if str(getattr(thought.event, "value", thought.event) or "") != QueueEvent.AGENT_PROGRESS.value:
        return thought
    payload = dict(thought.tool_input or {})
    progress = dict(payload.get(PROGRESS_FIELD) or {})
    progress["agent_id"] = str(agent_id)
    if agent_name:
        progress["agent_name"] = str(agent_name)
    payload[PROGRESS_FIELD] = progress
    return thought.model_copy(update={"tool_input": payload})


def is_progress_thought(thought: AgentThought) -> bool:
    """判断事件是否为用户进度事件。"""
    return str(getattr(thought.event, "value", thought.event) or "") == QueueEvent.AGENT_PROGRESS.value


# 用户可交互事件（非技术细节）：多智能体路径过滤子代理原始事件时必须放行，
# 否则审批卡片/记忆确认在子代理内被静默丢弃（历史缺陷：沙箱工具触发审批时
# 卡片不弹，用户只看到「确认机制不可用，已阻止执行」）。
_USER_INTERACTIVE_EVENTS: frozenset[str] = frozenset({
    QueueEvent.TOOL_CONFIRMATION_REQUIRED.value,
    QueueEvent.MEMORY_CONFIRMATION_REQUIRED.value,
})


def is_user_interactive_thought(thought: AgentThought) -> bool:
    """判断事件是否需要到达用户界面（审批/记忆确认等交互卡片）。"""
    event = str(getattr(thought.event, "value", thought.event) or "")
    return event in _USER_INTERACTIVE_EVENTS
