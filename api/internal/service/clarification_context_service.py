"""澄清上下文：把上一轮的提问带到下一轮，避免「确认删除」被当成新任务。

**问题**：`request_clarification` 的问题只存在于上一轮的 assistant 回答里；
指挥官（Conductor）规划时只看当前 query，不看历史，于是用户回复「确认删除」
会被判成一个信息不足的新请求，模型再次反问（2026-11-03 实测）。

**方案**：每次发出澄清时，把问题 + 选项写入 Redis（按会话、TTL 30 分钟）；
下一轮 chat 开始时取出一次，作为本轮执行 query 的前缀上下文（只影响
Conductor/Agent 的输入，不改写用户原始消息与记忆写入的 query）。
"""

from __future__ import annotations

import json
import logging
from typing import Any, Optional

logger = logging.getLogger(__name__)

_KEY_PREFIX = "clarification:pending:"
_TTL_SECONDS = 1800
_MAX_OPTIONS = 4


class ClarificationContextService:
    """澄清问题跨轮传递的唯一权威。"""

    @staticmethod
    def _redis() -> Any:
        try:
            from internal.context import current_app

            return current_app.extensions.get("redis")
        except Exception:
            return None

    @classmethod
    def remember(
        cls,
        conversation_id: Any,
        question: str,
        options: Optional[list[Any]] = None,
    ) -> None:
        """记录本轮向用户提出的澄清问题（失败不阻断对话）。"""
        conv = str(conversation_id or "").strip()
        text = str(question or "").strip()
        if not conv or not text:
            return
        redis = cls._redis()
        if redis is None:
            return
        payload = {
            "question": text,
            "options": [str(item).strip() for item in (options or []) if str(item or "").strip()][
                :_MAX_OPTIONS
            ],
        }
        try:
            redis.set(
                f"{_KEY_PREFIX}{conv}",
                json.dumps(payload, ensure_ascii=False),
                ex=_TTL_SECONDS,
            )
        except Exception:
            logger.warning("记录澄清上下文失败（不阻断对话）", exc_info=True)

    @classmethod
    def consume(cls, conversation_id: Any) -> Optional[dict[str, Any]]:
        """取出并清除该会话的待回答澄清（只生效一次）。"""
        conv = str(conversation_id or "").strip()
        if not conv:
            return None
        redis = cls._redis()
        if redis is None:
            return None
        key = f"{_KEY_PREFIX}{conv}"
        try:
            raw = redis.get(key)
            if not raw:
                return None
            redis.delete(key)
            if isinstance(raw, bytes):
                raw = raw.decode("utf-8")
            data = json.loads(raw)
            return data if isinstance(data, dict) else None
        except Exception:
            logger.warning("读取澄清上下文失败（按无上下文处理）", exc_info=True)
            return None

    @classmethod
    def build_query(cls, original_query: str, pending: Optional[dict[str, Any]]) -> str:
        """把待回答澄清拼到本轮执行 query 前；无 pending 原样返回。"""
        original = str(original_query or "").strip()
        if not pending:
            return original
        question = str(pending.get("question") or "").strip()
        if not question:
            return original
        options = [str(item) for item in (pending.get("options") or []) if str(item or "").strip()]
        option_text = ""
        if options:
            option_text = "（可选：" + " / ".join(options[:_MAX_OPTIONS]) + "）"
        return (
            f"（上一轮你向用户提问：{question}{option_text}\n"
            f"用户本轮回答：{original}\n"
            "请把这个回答视为对上述问题的补充并继续原任务；"
            "如果用户明显在开启一个无关的新任务，则忽略这段上下文。）"
            f"\n用户原话：{original}"
        )


def remember_clarification(conversation_id: Any, question: str, options: Optional[list[Any]] = None) -> None:
    ClarificationContextService.remember(conversation_id, question, options)
