"""Work Log（Turn / Row）进度载荷契约。

后端在构造 `agent_progress` 载荷时写入稳定的行标识与行类型；历史回放的
序列化路径复用同一归一逻辑，前端只按 `row_kind` 渲染行，不再凭 `stage`
或 `event_id` 自行猜测卡片类型。

字段：
- `row_id`：同一进度行的稳定 id（与既有 `event_id` 一致，更新原地合并）；
- `turn_id`：所属轮次 id（实时流为 agent task_id，历史回放为目标消息 id）；
- `row_kind`：用户面行类型（thought / memory / plan / tool / ask / dispatch / agent / ...）。
"""

from __future__ import annotations

from typing import Any, Mapping

_ROW_KINDS_FROM_NARRATION = frozenset({"ask", "thought", "memory", "plan"})
_ROW_KINDS_FROM_STAGE = frozenset({"thought", "memory", "plan", "dispatch", "agent", "ask"})


def resolve_progress_row_kind(payload: Mapping[str, Any]) -> str:
    """从进度载荷解析用户面行类型（唯一权威）。"""
    narration = payload.get("narration")
    narration_kind = (
        str(narration.get("kind") or "").strip()
        if isinstance(narration, Mapping)
        else ""
    )
    if narration_kind in _ROW_KINDS_FROM_NARRATION:
        return narration_kind

    user_action = payload.get("user_action")
    if isinstance(user_action, Mapping) and str(user_action.get("type") or "").strip():
        return "ask"

    stage = str(payload.get("stage") or "").strip()
    if stage in _ROW_KINDS_FROM_STAGE:
        return stage
    if stage in {"tool", "subagent"}:
        return stage
    return stage or "progress"


def apply_work_log_contract(
    progress: Mapping[str, Any],
    *,
    turn_id: str = "",
    row_id: str = "",
) -> dict[str, Any]:
    """补齐进度载荷的 Work Log 行契约字段（不原地修改输入）。"""
    updated = dict(progress)
    event_id = str(updated.get("event_id") or "").strip()
    resolved_row_id = event_id or str(row_id or "").strip()
    if resolved_row_id:
        updated["row_id"] = resolved_row_id
    if turn_id and not updated.get("turn_id"):
        updated["turn_id"] = str(turn_id)
    updated["row_kind"] = resolve_progress_row_kind(updated)
    return updated


def enrich_work_log_tool_input(
    tool_input: Any,
    *,
    turn_id: str = "",
    row_id: str = "",
) -> Any:
    """历史回放读取路径：为 `agent_progress` 载荷补齐行契约字段，非进度载荷原样返回。"""
    if not isinstance(tool_input, Mapping):
        return tool_input
    progress = tool_input.get("progress")
    if not isinstance(progress, Mapping):
        return tool_input
    enriched_progress = apply_work_log_contract(
        progress, turn_id=turn_id, row_id=row_id
    )
    return {**tool_input, "progress": enriched_progress}
