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
    # deepagents 内置工具
    "write_todos": "任务清单",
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

# 待办状态 → 用户进度状态
_TODO_STATUS_MAP: dict[str, str] = {
    "completed": ProgressStatus.SUCCESS.value,
    "complete": ProgressStatus.SUCCESS.value,
    "done": ProgressStatus.SUCCESS.value,
    "success": ProgressStatus.SUCCESS.value,
    "succeeded": ProgressStatus.SUCCESS.value,
    "in_progress": ProgressStatus.RUNNING.value,
    "progress": ProgressStatus.RUNNING.value,
    "running": ProgressStatus.RUNNING.value,
    "error": ProgressStatus.ERROR.value,
    "failed": ProgressStatus.ERROR.value,
    "failure": ProgressStatus.ERROR.value,
}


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
    """待办列表 → 用户进度步骤（[] 表示无有效步骤）。"""
    steps: list[dict[str, Any]] = []
    if not isinstance(todos, list):
        return steps
    for item in todos:
        if isinstance(item, dict):
            text = str(
                item.get("title") or item.get("content") or item.get("description") or ""
            ).strip()
            raw_status = str(item.get("status") or "").strip().lower()
            status = _TODO_STATUS_MAP.get(raw_status, ProgressStatus.PENDING.value)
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
) -> AgentThought:
    """构造 ``agent_progress`` 事件（用户面进度的唯一构造入口）。"""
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


def build_plan_progress_from_routing(
    routing_decision: Any,
    *,
    task_id: UUID,
) -> Optional[AgentThought]:
    """指挥官计划（``task_plan_summary.agents[].title``）→ 用户面任务拆解进度。

    单一权威入口：任何路径要展示「任务拆解」都从这里构造，避免各处自行解析
    路由决策结构。无有效步骤（如 direct_answer）时返回 None，调用方不发布事件。
    """
    summary = (routing_decision or {}).get("task_plan_summary") or {}
    if not isinstance(summary, dict):
        return None
    steps = normalize_plan_steps(summary.get("agents") or [])
    if not steps:
        return None
    return build_plan_progress_thought(task_id=task_id, steps=steps)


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

    # 任务拆解（write_todos 的规划步骤与最终快照都归入 plan 检查清单）
    if tool_name == "write_todos" or step_type_value == "plan":
        steps = normalize_plan_steps(todos)
        return build_plan_progress_thought(
            task_id=task_id,
            event_id=step_id,
            status=status_value,
            steps=steps or None,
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
