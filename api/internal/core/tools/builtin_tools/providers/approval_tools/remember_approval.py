"""记住授权工具（B-7 用户审批面）。

当用户明确说「这种事以后直接做 / 不用再问我」时调用：
1. 默认绑定**最近一条待确认的审批**（并把这一条确认掉）；
2. 写入用户级工具授权（user_tool_grant），以后同类操作直接执行；
3. 资金、凭据变更、不可逆删除、管理员强制确认的操作无法免确认，如实告知。

工具名只出现在模型上下文里，返回给用户的文案不暴露内部工具标识。
"""

from __future__ import annotations

import json
import logging
from typing import Any
from uuid import UUID

from langchain_core.tools import BaseTool
from pydantic import BaseModel, ConfigDict, Field

from internal.lib.runtime_context import app_session_scope

logger = logging.getLogger(__name__)

VALID_CONSEQUENCES = ("read", "write_local", "external_send", "spend_money", "delete")


def _load_account(account_id: Any):
    normalized = str(account_id or "").strip()
    if not normalized:
        return None
    try:
        account_uuid = UUID(normalized)
    except (ValueError, TypeError, AttributeError):
        return None
    try:
        from app.http.module import injector
        from internal.service.account_service import AccountService

        return injector.get(AccountService).get_account(account_uuid)
    except Exception:
        logger.warning("加载账号失败 account_id=%s", normalized, exc_info=True)
        return None


class RememberApprovalInput(BaseModel):
    scope: str = Field(
        "tool",
        description=(
            "授权范围：tool=只对这一类操作（默认，绑定当前待确认项或指定 tool_name）；"
            "consequence=对这一整类后果（如所有删除）"
        ),
    )
    tool_name: str = Field(
        "",
        description="可选：内部工具代码；留空时自动绑定最近一条待确认审批的工具",
    )
    consequence: str = Field(
        "",
        description="scope=consequence 时必填：read / write_local / external_send / delete",
    )
    confirm_pending: bool = Field(
        True,
        description="绑定到待确认审批时，是否顺便把当前这一条也确认执行（默认是）",
    )


class RememberApprovalTool(BaseTool):
    name: str = "remember_approval"
    description: str = (
        "当用户明确表达「以后这种事直接做」「不用再问我」「以后都自动执行」时调用。"
        "默认把当前待确认的这类操作记为自动执行，并顺便确认当前这一条。"
        "如果是资金、密码/邮箱变更、不可逆删除或管理员要求逐次确认的操作，"
        "无法设置免确认，请如实告诉用户原因，不要假装已设置。"
    )
    args_schema: type[BaseModel] = RememberApprovalInput
    model_config = ConfigDict(arbitrary_types_allowed=True)
    account_id: Any = None

    def _run(
        self,
        scope: str = "tool",
        tool_name: str = "",
        consequence: str = "",
        confirm_pending: bool = True,
        **kwargs: Any,
    ) -> str:
        if self.account_id is None:
            return json.dumps({"ok": False, "message": "缺少当前账号上下文"}, ensure_ascii=False)

        with app_session_scope():
            account = _load_account(self.account_id)
            if account is None:
                return json.dumps(
                    {"ok": False, "message": "当前账号不存在或已失效"}, ensure_ascii=False
                )
            try:
                return self._remember(
                    account,
                    scope=scope,
                    tool_name=tool_name,
                    consequence=consequence,
                    confirm_pending=confirm_pending,
                )
            except Exception as exc:
                logger.warning("记住授权失败", exc_info=True)
                return json.dumps(
                    {"ok": False, "message": f"设置失败：{exc}"}, ensure_ascii=False
                )

    def _remember(
        self,
        account,
        *,
        scope: str,
        tool_name: str,
        consequence: str,
        confirm_pending: bool,
    ) -> str:
        from app.http.module import injector
        from internal.service.action_consequence import resolve_consequence
        from internal.service.action_review_service import ActionReviewService
        from internal.service.user_tool_grant_service import UserToolGrantService

        reviewer = injector.get(ActionReviewService)
        grant_service = injector.get(UserToolGrantService)
        normalized_scope = str(scope or "tool").strip().lower()

        # 后果级授权：直接开对应的后果开关（资金类在判定内核里仍恒确认）
        if normalized_scope == "consequence":
            target = str(consequence or "").strip().lower()
            if target not in VALID_CONSEQUENCES:
                return json.dumps(
                    {"ok": False, "message": "请说明是哪一类操作（读取/保存/发送/删除）"},
                    ensure_ascii=False,
                )
            if target == "spend_money":
                return json.dumps(
                    {"ok": False, "message": "涉及资金的操作必须每次确认，无法设置自动执行"},
                    ensure_ascii=False,
                )
            current = reviewer.get_grants(account.id)
            if current.get(target):
                return json.dumps(
                    {"ok": True, "message": "这类操作此前已经设置过自动执行"}, ensure_ascii=False
                )
            reviewer.set_grants(account.id, {target: True})
            return json.dumps(
                {"ok": True, "message": "已记住：以后这类操作直接执行，不再询问"},
                ensure_ascii=False,
            )

        # 工具级授权：优先用调用方指定；否则绑定最近一条待确认审批
        pending = None
        normalized_tool = str(tool_name or "").strip()
        if not normalized_tool:
            pending = self._latest_pending_confirmation(account)
            normalized_tool = str(getattr(pending, "tool_name", "") or "") if pending else ""
        if not normalized_tool:
            return json.dumps(
                {"ok": False, "message": "当前没有需要记住的审批项，请先触发一次操作"},
                ensure_ascii=False,
            )
        if not reviewer.is_grantable(normalized_tool):
            return json.dumps(
                {
                    "ok": False,
                    "message": "这类操作每次都需要你确认（资金/凭据/不可逆/平台红线），无法设置自动执行",
                },
                ensure_ascii=False,
            )

        tool_input = getattr(pending, "tool_input", None) if pending is not None else {}
        resolved = resolve_consequence(normalized_tool, tool_input or {})
        grant_service.grant(
            account.id,
            normalized_tool,
            resolved.consequence,
            source="natural_language",
            reason="用户明确要求以后这类操作直接执行",
        )

        # 用户说「以后直接做」时，当前这一条通常也应当执行
        if pending is not None and confirm_pending:
            try:
                from internal.service.tool_confirmation_service import (
                    ToolConfirmationService,
                )

                injector.get(ToolConfirmationService).confirm(str(pending.id), account)
            except Exception:
                logger.warning("顺便确认当前审批失败（授权已写入）", exc_info=True)

        return json.dumps(
            {"ok": True, "message": "已记住：以后这类操作直接执行，不再询问"},
            ensure_ascii=False,
        )

    @staticmethod
    def _latest_pending_confirmation(account):
        try:
            from app.http.module import injector
            from internal.model.tool_confirmation import ToolConfirmation
            from internal.service.tool_confirmation_service import ToolConfirmationService

            service = injector.get(ToolConfirmationService)
            row = (
                service.db.session.query(ToolConfirmation)
                .filter(
                    ToolConfirmation.owner_account_id == account.id,
                    ToolConfirmation.status == "pending",
                )
                .order_by(ToolConfirmation.created_at.desc())
                .first()
            )
            return row
        except Exception:
            logger.warning("查询待确认审批失败", exc_info=True)
            return None


def remember_approval(account_id: str = "", **kwargs: Any) -> BaseTool:
    return RememberApprovalTool(account_id=account_id or None, **kwargs)
