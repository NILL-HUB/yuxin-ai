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


def finalize_interrupted_message(
    *,
    message_id,
    status_code: str = "failed",
    error: str = "",
) -> bool:
    """把中断写到 message 上；幂等（已有正文则不覆盖）。返回是否真的写入。"""
    if not message_id:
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
        reason = str(error or "").strip()[:200] or "服务繁忙或超时"
        if str(status_code or "") == "cancelled":
            msg.answer = CANCELLED_ANSWER
        else:
            msg.answer = (
                f"任务执行中断：{reason}\n\n"
                "这条消息没有产出结果，你可以直接重发；如果反复出现，告诉我具体任务我来排查。"
            )
        try:
            db.session.commit()
        except Exception:
            db.session.rollback()
            logger.warning(
                "写入失败态 message 失败 message_id=%s", message_id, exc_info=True
            )
            return False
        return True
    except Exception:
        logger.warning("收尾 message 失败 message_id=%s", message_id, exc_info=True)
        return False
