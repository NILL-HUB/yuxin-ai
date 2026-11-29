"""中断任务的 message 收尾（单一权威）。

背景（2026-11-21 实测）：message 的收尾原本只在 chat 流内部的 agent_end 分支完成；
一旦流在 agent_end 之前中断（异常 / 超时 / Celery 消息丢失 / 进程重启 / Redis 写入
被拒），message 会永远停在 `status=normal + answer=""`——前端一直显示「小钰正在思考
中」，会话列表里也看不到这条（用户 17:05 发的精剪任务挂到次日 01:13 仍未收尾）。

本模块把「把中断翻译成用户可见的失败」收敛成一处，供：
- `internal.task.assistant_agent_tasks._execute_chat_run`（异常/超时/取消分支）
- `internal.service.chat_run_service.cleanup_stale_runs`（僵尸 run 收口）
共同调用，避免两处各写一套文案。
"""

from __future__ import annotations

import logging
from uuid import UUID

logger = logging.getLogger(__name__)

CANCELLED_ANSWER = "（已停止生成，等待你的新指令）"

_STOPPABLE = ("running", "pending")


def _stop_progress_payload(payload: dict) -> tuple[dict, bool]:
    """把进度载荷里仍在跑的步骤改成 cancelled（供历史消息回显终态）。"""
    updated = dict(payload)
    changed = False
    if str(updated.get("status") or "") in _STOPPABLE:
        updated["status"] = "cancelled"
        changed = True
    steps = updated.get("steps")
    if isinstance(steps, list):
        next_steps = []
        steps_changed = False
        for step in steps:
            if isinstance(step, dict) and str(step.get("status") or "") in _STOPPABLE:
                next_steps.append({**step, "status": "cancelled"})
                steps_changed = True
            else:
                next_steps.append(step)
        if steps_changed:
            updated["steps"] = next_steps
            changed = True
    narration = updated.get("narration")
    if isinstance(narration, dict) and str(narration.get("status") or "") in _STOPPABLE:
        updated["narration"] = {**narration, "status": "cancelled"}
        changed = True
    return updated, changed


def _cancel_running_progress(message_id) -> bool:
    """把该消息里仍为 running 的 agent_progress 落成 cancelled。

    消息被停止/中断时执行线程可能已经卡死，不会再补终态进度帧；这里直接改库，
    保证刷新后工具卡不再永远显示「运行中」。
    """
    from internal.extension.database_extension import db
    from internal.model import MessageAgentThought

    rows = (
        db.session.query(MessageAgentThought)
        .filter(
            MessageAgentThought.message_id == UUID(str(message_id)),
            MessageAgentThought.event == "agent_progress",
        )
        .all()
    )
    changed = False
    for row in rows:
        payload = getattr(row, "tool_input", None)
        if not isinstance(payload, dict):
            continue
        progress = payload.get("progress")
        if not isinstance(progress, dict):
            continue
        updated, progress_changed = _stop_progress_payload(progress)
        if not progress_changed:
            continue
        row.tool_input = {**payload, "progress": updated}
        changed = True
    if changed:
        db.session.commit()
    return changed


def message_status_for_failure(status_code: str, failure_kind: str = "") -> str:
    """失败原因 → message 终态码（timeout 是独立终态，不并入普通报错）。"""
    if str(failure_kind or "").strip() == "timeout":
        return "timeout"
    return str(status_code or "failed")


def _target_message_status(status_code: str):
    from internal.entity.conversation_entity import MessageStatus

    code = str(status_code or "")
    if code == "cancelled":
        return MessageStatus.STOP.value
    if code == "timeout":
        return MessageStatus.TIMEOUT.value
    return MessageStatus.ERROR.value


def backfill_answer_if_empty(*, message_id, fallback_answer: str = "") -> bool:
    """run 已 completed 但 message 正文为空时，用 run 的答案回填。

    为什么需要（2026-11-30 整晚测试实测）：外部入口（`admin_debug` / `web_app` /
    `app_debug`）在 `status_code == "completed"` 时**不会**调用
    `finalize_interrupted_message`（那条路只处理非 completed），代码假设「主链路
    已经写好 message」。但主链路偶发写库缺失（实测 message.answer 长度 0、
    end_reason=empty_answer，而同一 run 的 `answer_preview` 内容完整）——
    用户在流式里看到了答案，一刷新就变成空白气泡。

    这里只在「message 有 id 且正文为空」时，用 run 侧已聚合的答案补写；
    正文本就存在时**绝不覆盖**（避免打断主链路已写好的内容）。
    """
    if not message_id:
        return False
    fallback = str(fallback_answer or "").strip()
    if not fallback:
        return False
    try:
        from internal.extension.database_extension import db
        from internal.model import Message

        msg = (
            db.session.query(Message)
            .filter(Message.id == UUID(str(message_id)))
            .one_or_none()
        )
        if msg is None or getattr(msg, "is_deleted", False):
            return False
        if str(msg.answer or "").strip():
            return False
        msg.answer = fallback
        db.session.commit()
        logger.info(
            "回填空洞答案 message_id=%s len=%s", message_id, len(fallback)
        )
        return True
    except Exception:
        logger.warning("回填答案失败 message_id=%s", message_id, exc_info=True)
        try:
            from internal.extension.database_extension import db

            db.session.rollback()
        except Exception:
            pass
        return False


def finalize_interrupted_message(
    *,
    message_id,
    status_code: str = "failed",
    error: str = "",
) -> bool:
    """把中断写到 message 上（正文 + 终态）。幂等；已有正文不再覆盖文案。

    返回是否真的写入。终态必须写：前端进度卡依赖 message.status 判断
    「已停止」，只写 answer 会让工具卡停留在运行中（2026-11-25 实测）。
    """
    if not message_id:
        return False
    try:
        from internal.entity.conversation_entity import MessageStatus
        from internal.extension.database_extension import db
        from internal.model import Message

        msg = (
            db.session.query(Message)
            .filter(Message.id == UUID(str(message_id)))
            .one_or_none()
        )
        if msg is None or getattr(msg, "is_deleted", False):
            return False
        changed = False
        if not str(msg.answer or "").strip():
            reason = str(error or "").strip()[:200] or "服务繁忙或超时"
            if str(status_code or "") == "cancelled":
                msg.answer = CANCELLED_ANSWER
            else:
                msg.answer = (
                    f"任务执行中断：{reason}\n\n"
                    "这条消息没有产出结果，你可以直接重发；如果反复出现，告诉我具体任务我来排查。"
                )
            changed = True
        if str(msg.status or "") in ("", MessageStatus.NORMAL.value):
            msg.status = _target_message_status(status_code)
            changed = True
        if changed:
            db.session.commit()
        _cancel_running_progress(message_id)
        return changed
    except Exception:
        logger.warning("收尾 message 失败 message_id=%s", message_id, exc_info=True)
        try:
            from internal.extension.database_extension import db

            db.session.rollback()
        except Exception:
            pass
        return False
