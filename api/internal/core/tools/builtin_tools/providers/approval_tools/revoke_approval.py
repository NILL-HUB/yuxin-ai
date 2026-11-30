"""取消自动授权工具（B-7 用户审批面，与 remember_approval 配对）。

## 为什么需要（2026-11-30 用户明确要求）

> 「如果以后勾了自动通过的选项，后面反悔想撤回、让每次再弹审批卡片，
> 那只需要和小钰说一声，小钰就可以帮他把这个永久性授权的勾取消掉，
> 他也不用看见；而且这个操作并没有小钰越权的风险，反而是锁权。」

`remember_approval` 只写不删：用户说「以后这种事直接做」能记住，但反过来
「以后每次都问我」**没有任何工具能撤销**——只能自己翻到设置页手动取消
（而小白用户根本找不到那个入口）。

## 为什么这个方向是安全的

工具授权是「放开」权限（自动执行危险操作）；**撤销授权是「收紧」**——
最坏情况只是用户被多问一次确认卡片，不会造成任何损害。
因此本工具不做二次确认、不需要审批，模型可直接调用。

## 两种撤销范围

- `tool`：撤销某一类工具的自动授权（默认）
- `consequence`：撤销某一整类后果（read / write_local / external_send / delete）
- `all`：撤销全部自动授权（用户说「以后凡事都问我」时用这个）
"""

from __future__ import annotations

import json
import logging
from typing import Any

from langchain_core.tools import BaseTool
from pydantic import BaseModel, ConfigDict, Field

from internal.lib.runtime_context import app_session_scope

logger = logging.getLogger(__name__)

# 可撤销的后果类别（spend_money 本来就不可授权，无需撤销）
REVOCABLE_CONSEQUENCES = ("read", "write_local", "external_send", "delete")


class _RevokeArgs(BaseModel):
    """取消自动授权的参数。"""

    model_config = ConfigDict(extra="forbid")

    scope: str = Field(
        "all",
        description=(
            "撤销范围：all=全部自动授权（用户说「以后凡事都问我」时用，默认）；"
            "tool=只撤销某一类操作；consequence=撤销某一整类后果"
        ),
    )
    tool_name: str = Field(
        "",
        description="scope=tool 时必填：要撤销授权的内部工具代码（可从已有授权列表里取）",
    )
    consequence: str = Field(
        "",
        description=(
            "scope=consequence 时必填：read / write_local / external_send / delete"
        ),
    )


def _load_account(account_id: Any):
    from internal.model.account import Account
    from internal.extension.database_extension import db

    normalized = str(account_id or "").strip()
    if not normalized:
        return None
    try:
        from uuid import UUID

        target = UUID(normalized)
    except (TypeError, ValueError):
        return None
    return db.session.query(Account).filter(Account.id == target).one_or_none()


class RevokeApprovalTool(BaseTool):
    """取消「以后直接做」的永久授权，恢复每次都弹确认卡片。"""

    name: str = "revoke_approval"
    description: str = (
        "取消此前设置的「以后这类操作直接执行」的自动授权，恢复成每次都向你确认。"
        "当用户说「以后每次都问我」「把那个自动通过取消掉」「不要自动执行了」时用它。"
        "scope 默认 all（撤销全部自动授权）；"
        "只想撤销某一类时说 scope=tool 并给出 tool_name，或 scope=consequence + 后果类别。"
        "注意：这是收紧权限，不会造成风险，调用后如实告诉用户「以后都会先问你」。"
    )
    args_schema: type[BaseModel] = _RevokeArgs
    account_id: str = ""

    def _run(
        self,
        scope: str = "all",
        tool_name: str = "",
        consequence: str = "",
        **_: Any,
    ) -> str:
        with app_session_scope() as _:
            return self._revoke(
                scope=scope, tool_name=tool_name, consequence=consequence
            )

    def _revoke(self, *, scope: str, tool_name: str, consequence: str) -> str:
        from app.http.module import injector
        from internal.service.action_review_service import ActionReviewService
        from internal.service.user_tool_grant_service import UserToolGrantService

        account = _load_account(self.account_id)
        if account is None:
            return json.dumps(
                {"ok": False, "message": "找不到当前账号，无法撤销授权"},
                ensure_ascii=False,
            )

        grant_service = injector.get(UserToolGrantService)
        reviewer = injector.get(ActionReviewService)
        normalized_scope = str(scope or "all").strip().lower()

        # ---- 范围 all：撤销全部（工具级 + 后果级）----
        if normalized_scope in ("", "all"):
            revoked_tools: list[str] = []
            try:
                existing = grant_service.list_grants(account.id) or []
                for item in existing:
                    name = str(
                        (item.get("tool_name") if isinstance(item, dict) else "") or ""
                    ).strip()
                    if not name:
                        continue
                    try:
                        if grant_service.revoke(account.id, name):
                            revoked_tools.append(name)
                    except Exception:
                        logger.warning(
                            "撤销工具授权失败 tool=%s", name, exc_info=True
                        )
            except Exception:
                logger.warning("列出现有工具授权失败", exc_info=True)

            revoked_consequences: list[str] = []
            try:
                current = reviewer.get_grants(account.id) or {}
                to_clear = {
                    key: False
                    for key, value in current.items()
                    if value and key in REVOCABLE_CONSEQUENCES
                }
                if to_clear:
                    reviewer.set_grants(account.id, to_clear)
                    revoked_consequences = list(to_clear.keys())
            except Exception:
                logger.warning("撤销后果级授权失败", exc_info=True)

            total = len(revoked_tools) + len(revoked_consequences)
            if total == 0:
                return json.dumps(
                    {
                        "ok": True,
                        "message": "现在本来就没有设置过自动授权，所有操作都会先问你",
                    },
                    ensure_ascii=False,
                )
            return json.dumps(
                {
                    "ok": True,
                    "message": (
                        f"已取消 {total} 项自动授权，以后这些操作都会先向你确认"
                    ),
                    "revoked_tools": len(revoked_tools),
                    "revoked_consequences": revoked_consequences,
                },
                ensure_ascii=False,
            )

        # ---- 范围 consequence：撤销一类后果 ----
        if normalized_scope == "consequence":
            target = str(consequence or "").strip().lower()
            if target not in REVOCABLE_CONSEQUENCES:
                return json.dumps(
                    {
                        "ok": False,
                        "message": "请说明是哪一类操作（读取/保存/发送/删除）",
                    },
                    ensure_ascii=False,
                )
            try:
                current = reviewer.get_grants(account.id) or {}
                if not current.get(target):
                    return json.dumps(
                        {"ok": True, "message": "这类操作本来就会先问你，无需取消"},
                        ensure_ascii=False,
                    )
                reviewer.set_grants(account.id, {target: False})
            except Exception as exc:
                logger.warning("撤销后果级授权失败", exc_info=True)
                return json.dumps(
                    {"ok": False, "message": f"取消失败，请稍后再试（{exc}）"},
                    ensure_ascii=False,
                )
            return json.dumps(
                {"ok": True, "message": "已取消：以后这类操作都会先向你确认"},
                ensure_ascii=False,
            )

        # ---- 范围 tool：撤销某一类工具 ----
        if normalized_scope == "tool":
            normalized_tool = str(tool_name or "").strip()
            if not normalized_tool:
                # 未指定工具名：列出当前有哪些自动授权，让模型接着问用户
                try:
                    existing = grant_service.list_grants(account.id) or []
                    names = [
                        str((item.get("tool_name") if isinstance(item, dict) else "") or "")
                        for item in existing
                    ]
                    names = [n for n in names if n]
                except Exception:
                    names = []
                if not names:
                    return json.dumps(
                        {
                            "ok": True,
                            "message": "现在本来就没有设置过自动授权，所有操作都会先问你",
                        },
                        ensure_ascii=False,
                    )
                return json.dumps(
                    {
                        "ok": False,
                        "message": "请说明要取消哪一类操作的自动授权",
                        "granted_tools": names,
                    },
                    ensure_ascii=False,
                )
            try:
                removed = grant_service.revoke(account.id, normalized_tool)
            except Exception as exc:
                logger.warning("撤销工具授权失败", exc_info=True)
                return json.dumps(
                    {"ok": False, "message": f"取消失败，请稍后再试（{exc}）"},
                    ensure_ascii=False,
                )
            if removed:
                return json.dumps(
                    {"ok": True, "message": "已取消，以后这类操作会先向你确认"},
                    ensure_ascii=False,
                )
            return json.dumps(
                {"ok": True, "message": "这类操作本来就会先问你，无需取消"},
                ensure_ascii=False,
            )

        return json.dumps(
            {
                "ok": False,
                "message": "请说明撤销范围（全部 / 某一类操作 / 某一类后果）",
            },
            ensure_ascii=False,
        )


def revoke_approval(account_id: str = "", **kwargs: Any) -> BaseTool:
    """工厂函数：创建取消自动授权工具（account 显式透传）。"""
    return RevokeApprovalTool(account_id=str(account_id or "").strip(), **kwargs)
