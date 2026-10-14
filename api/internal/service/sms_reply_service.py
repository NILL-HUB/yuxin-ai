"""短信上行处理服务：腾讯云回复回调的业务解析。

两类语义（用户回复自由文本，系统应答受模板限制——半双工设计）：
1. **决议**：``Y{短码}`` / ``N{短码}``（或「同意/拒绝 短码」，短码 = 审批 uuid hex 前 6 位）
   → 匹配该账号 pending 审批 → 复用 ToolConfirmationService.confirm/cancel（幂等）；
2. **意见/指示**：其余内容按"用户从短信发来的补充指示"注入助手会话
   （后台线程执行，仿 ApprovalResumeService._dispatch；来源标记走 chat 的会话归一策略）。

安全：短码必须精确匹配当前账号的 pending 审批——回复裸 ``Y`` 不决议任何一条，
避免「在等 A 却批了 B」的误批；账号维度匹配（手机号 → 账号）。
"""
from __future__ import annotations

import logging
import re
import threading
from typing import Any

logger = logging.getLogger(__name__)

# "同意 1a2b3c" / "y1a2b3c" / "拒绝 1a2b3c"（短码为 6 位 hex，大小写不敏感；允许逗号/空格分隔）
_DECISION_PATTERN = re.compile(r"^\s*(同意|拒绝|y|n)\s*[,，]?\s*([0-9a-fA-F]{6})\s*$", re.IGNORECASE)

_APPROVE_WORDS = frozenset({"同意", "y", "yes", "是", "好", "可以"})


def parse_decision(content: str) -> tuple[str, str] | None:
    """解析决议指令 → ``("confirm"|"cancel", short_code)``；非决议返回 None。"""
    match = _DECISION_PATTERN.match(str(content or ""))
    if not match:
        return None
    word = match.group(1).strip().lower()
    action = "confirm" if word in _APPROVE_WORDS else "cancel"
    return action, match.group(2).lower()


class SmsReplyService:
    """上行短信业务处理（best-effort；任何异常都返回结构化结果，不抛出）。"""

    def __init__(self, session=None):
        from internal.extension.database_extension import db

        self.session = session or db.session

    def handle_inbound(self, phone: str, content: str) -> dict:
        """处理一条上行短信，返回 ``{"ok", "reason"?, "resolved"?, "injected"?}``。"""
        try:
            raw_phone = str(phone or "").strip()
            text = str(content or "").strip()
            if not raw_phone or not text:
                return {"ok": False, "reason": "empty"}

            from app.http.module import injector
            from internal.service.account_service import AccountService

            account = injector.get(AccountService).get_account_by_phone(raw_phone)
            if account is None:
                # 未绑定账号的手机号：静默丢弃（不回短信，避免连环对话与费用）
                return {"ok": False, "reason": "unknown_phone"}

            decision = parse_decision(text)
            if decision is not None:
                action, short_code = decision
                return self._apply_decision(account, action, short_code)
            return self._inject_message(account, text)
        except Exception as exc:
            logger.warning("短信上行处理失败", exc_info=True)
            return {"ok": False, "reason": f"error: {exc}"}

    # ------------------------------------------------------------ 决议

    def _apply_decision(self, account: Any, action: str, short_code: str) -> dict:
        from internal.model.tool_confirmation import ToolConfirmation

        pending = (
            self.session.query(ToolConfirmation)
            .filter(
                ToolConfirmation.owner_account_id == account.id,
                ToolConfirmation.status == "pending",
            )
            .order_by(ToolConfirmation.created_at.desc())
            .all()
        )
        target = next(
            (
                row
                for row in pending
                if str(row.id).replace("-", "")[: len(short_code)].lower() == short_code
            ),
            None,
        )
        if target is None:
            # 短码不匹配（过期/已决议/错码）：不误批，交由自由文本注入以外的静默处理
            return {"ok": False, "reason": "short_code_no_match", "pending": len(pending)}

        from app.http.module import injector
        from internal.service.tool_confirmation_service import ToolConfirmationService

        service = injector.get(ToolConfirmationService)
        if action == "confirm":
            service.confirm(str(target.id), account)
        else:
            service.cancel(str(target.id), account)
        logger.info(
            "短信决议完成 account=%s confirmation=%s action=%s",
            account.id,
            target.id,
            action,
        )
        return {
            "ok": True,
            "resolved": action,
            "confirmation_id": str(target.id),
            "tool_name": str(getattr(target, "tool_name", "") or ""),
        }

    # ------------------------------------------------------------ 意见注入

    def _inject_message(self, account: Any, text: str) -> dict:
        """自由文本 → 注入助手会话（后台线程执行；chat 内按会话来源归一标记）。"""
        account_id = str(account.id)
        conversation_id = str(getattr(account, "assistant_agent_conversation_id", "") or "")

        def _run() -> None:
            try:
                from internal.lib.runtime_context import app_session_scope

                with app_session_scope():
                    from types import SimpleNamespace

                    from app.http.module import injector
                    from internal.entity.conversation_entity import InvokeFrom
                    from internal.model import Account as AccountModel
                    from internal.service.assistant_agent_service import (
                        AssistantAgentService,
                    )

                    service = injector.get(AssistantAgentService)
                    current = service.get(AccountModel, account_id)
                    if current is None:
                        logger.warning("短信注入跳过：账号不存在 account=%s", account_id)
                        return

                    def _field(raw, default=None):
                        return SimpleNamespace(data=raw if raw is not None else default)

                    req = SimpleNamespace(
                        query=_field(f"（来自短信的意见/指示）{text[:500]}"),
                        conversation_id=_field(conversation_id),
                        image_urls=_field([]),
                        confirm_deep_thinking=_field(False),
                        device_id=None,
                    )
                    for _event in service.chat(req, current, invoke_from=InvokeFrom.SMS.value):
                        pass
                    logger.info("短信意见注入完成 account=%s", account_id)
            except Exception:
                logger.warning("短信意见注入执行失败 account=%s", account_id, exc_info=True)

        threading.Thread(target=_run, daemon=True).start()
        return {"ok": True, "injected": True, "conversation_id": conversation_id}
