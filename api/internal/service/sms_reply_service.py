"""短信上行处理服务：腾讯云回复回调的业务解析。

**零歧义决议（防呆在系统侧，用户不需要输短码）**：
- 决议词（``Y/N/同意/拒绝/好/1/2``…）单独出现 → 视为对审批的决策；
- 目标解析（**短信侧绝不猜「批哪条」**）：恰好一条 pending → 零歧义，执行；多条或零条 → **不处理**
  （保持 pending，等待用户在 App 处理）——聚合提醒也不引导快捷回复，手快回错/回复不明都
  **不会有副作用**；
- 不像决议、也不像「意见」的内容（单字符/短乱码，如 "B"）→ **静默忽略，不注入会话**（不把噪音灌给小钰）。

**意见注入（半双工）**：像用户意见/指示的文本 → 作为「来自短信的意见/指示」注入助手会话
（后台守护线程，仿 ApprovalResumeService._dispatch）；系统对上行不逐条回短信（模板成本与频控）。
"""
from __future__ import annotations

import logging
import threading
from typing import Any

logger = logging.getLogger(__name__)

# 决议词（规范化 = 去首尾空白与标点后小写；**单独出现**才算，避免把句子里的"好"当决议）
_APPROVE_WORDS = frozenset({"y", "yes", "ok", "同意", "好", "行", "可以", "批准", "确认", "1"})
_REJECT_WORDS = frozenset({"n", "no", "拒绝", "不行", "不要", "取消", "驳回", "2"})
_STRIP_PUNCT = "。．.!！?？,，、;；:： \t\r\n"


def parse_decision(content: str) -> str | None:
    """解析决议意图 → ``"confirm" | "cancel"``；不是决议词返回 None。"""
    normalized = str(content or "").strip().strip(_STRIP_PUNCT).strip().lower()
    if normalized in _APPROVE_WORDS:
        return "confirm"
    if normalized in _REJECT_WORDS:
        return "cancel"
    return None


def looks_like_message(content: str) -> bool:
    """判断是否像「用户意见/指示」文本（只有像的才注入会话；防呆：不把 "B"/"x" 灌给小钰）。

    保守规则：
    - 含中文字符且长度 ≥3（"加汇总" ✓；单字 "改" ✗）；
    - 纯 ASCII：多词（含空格）且长度 ≥6，或长度 ≥12（长串/URL）；
    - 其余（单字符、短乱码、单 token 短词）→ 否。
    """
    text = str(content or "").strip()
    if not text:
        return False
    has_cjk = any("\u4e00" <= ch <= "\u9fff" for ch in text)
    if has_cjk and len(text) >= 3:
        return True
    if (" " in text or "\t" in text) and len(text) >= 6:
        return True
    if len(text) >= 12:
        return True
    return False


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
                return self._apply_decision(account, decision)
            if looks_like_message(text):
                return self._inject_message(account, text)
            # 防呆：既不是决议也不像意见（单字符/短乱码）→ 忽略，等待用户正确输入
            logger.info(
                "短信上行忽略（无法识别为决议或意见）account=%s len=%s", account.id, len(text)
            )
            return {"ok": False, "reason": "unrecognized_ignored"}
        except Exception as exc:
            logger.warning("短信上行处理失败", exc_info=True)
            return {"ok": False, "reason": f"error: {exc}"}

    # ------------------------------------------------------------ 决议

    def _resolve_decision_target(self, account: Any) -> tuple[Any | None, str]:
        """零歧义决议目标（返回 ``(confirmation, "")`` 或 ``(None, reason)``）。"""
        from internal.model.tool_confirmation import ToolConfirmation

        pending = (
            self.session.query(ToolConfirmation)
            .filter(
                ToolConfirmation.owner_account_id == account.id,
                ToolConfirmation.status == "pending",
            )
            .all()
        )
        if not pending:
            return None, "no_pending"
        if len(pending) == 1:
            return pending[0], ""  # 唯一待决 → 零歧义（回复必指它）
        # 多条待决 → 一律不处理：短信侧不猜「批哪条」（聚合提醒也不引导回复），
        # 等待用户在 App 处理；手快/回复不明不会有任何副作用。
        return None, "ambiguous_multiple_pending"

    def _apply_decision(self, account: Any, action: str) -> dict:
        target, reason = self._resolve_decision_target(account)
        if target is None:
            logger.info("短信决议未执行（%s）account=%s", reason, account.id)
            return {"ok": False, "reason": reason}

        from app.http.module import injector
        from internal.service.tool_confirmation_service import ToolConfirmationService

        service = injector.get(ToolConfirmationService)
        if action == "confirm":
            service.confirm(str(target.id), account)
        else:
            service.cancel(str(target.id), account)
        logger.info(
            "短信决议完成 account=%s confirmation=%s action=%s", account.id, target.id, action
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
                        reasoning_effort=_field(""),
                        device_id=None,
                    )
                    for _event in service.chat(req, current, invoke_from=InvokeFrom.SMS.value):
                        pass
                    logger.info("短信意见注入完成 account=%s", account_id)
            except Exception:
                logger.warning("短信意见注入执行失败 account=%s", account_id, exc_info=True)

        from internal.service.model_failover_context import propagate_context

        threading.Thread(target=propagate_context(_run), daemon=True).start()
        return {"ok": True, "injected": True, "conversation_id": conversation_id}
