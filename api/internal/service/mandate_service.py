"""工作项授权快照（Mandate）。

定位（2026-11-03）：
- 不新建权限系统；复用现有 ``ActionReviewService`` / ``user_tool_grant`` /
  管理员强制确认的判定结果，只把「这次授权基于什么规则、到什么范围、什么时候失效」
  固化成不可变快照；
- 恢复工作项前用当前策略版本复核；策略变更不追溯撤销历史授权，但会让恢复停在
  ``waiting_person``，要求用户重新确认。
"""
from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Optional

from injector import inject

from internal.model import AccountSetting, ToolGovernancePolicy, UserToolGrant, WorkItem, WorkMandate
from pkg.sqlalchemy import SQLAlchemy
from .base_service import BaseService

logger = logging.getLogger(__name__)

# 代码内红线/后果映射发生变化时手动 +1；参与 policy_version 哈希。
ACTION_POLICY_SCHEMA_VERSION = "1"

SCOPE_TASK = "task"
SCOPE_CONVERSATION = "conversation"
SCOPE_TOOL = "tool"
MANDATE_SCOPES = (SCOPE_TASK, SCOPE_CONVERSATION, SCOPE_TOOL)

STRENGTH_EXPLICIT = "explicit"
STRENGTH_INFERRED = "inferred"
MANDATE_STRENGTHS = (STRENGTH_EXPLICIT, STRENGTH_INFERRED)


def _utcnow_naive() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


@dataclass(frozen=True)
class MandateCheck:
    allowed: bool
    reason: str = ""


@inject
@dataclass
class MandateService(BaseService):
    db: SQLAlchemy

    # ------------------------------------------------------------------
    # 策略版本
    # ------------------------------------------------------------------
    def policy_version(self, account_id: Any) -> str:
        """当前账号视角下的授权策略版本（确定性哈希）。

        变更来源：管理员工具治理、用户五类后果授权、用户级工具授权、代码内红线版本。
        不新增版本表；每次创建/恢复时计算，表都很小。
        """
        payload: dict[str, Any] = {
            "schema": ACTION_POLICY_SCHEMA_VERSION,
            "governance": [],
            "grants": {},
            "tool_grants": [],
        }
        try:
            rows = (
                self.db.session.query(ToolGovernancePolicy)
                .order_by(ToolGovernancePolicy.tool_id.asc(), ToolGovernancePolicy.updated_at.asc())
                .all()
            )
            payload["governance"] = [
                {
                    "tool_id": str(row.tool_id or ""),
                    "tool_name": str(row.tool_name or ""),
                    "enabled": bool(row.enabled),
                    "require_confirmation": bool(row.require_confirmation),
                    "risk_level": str(row.risk_level or ""),
                    "updated_at": row.updated_at.isoformat() if row.updated_at else "",
                }
                for row in rows
            ]
        except Exception:
            logger.warning("读取工具治理策略失败，策略版本按空治理计算", exc_info=True)

        try:
            setting = (
                self.db.session.query(AccountSetting)
                .filter(AccountSetting.account_id == account_id)
                .first()
            )
            if setting is not None:
                payload["grants"] = {
                    "read": bool(setting.grant_read),
                    "local_write": bool(setting.grant_local_write),
                    "external_send": bool(setting.grant_external_send),
                    "spend_money": bool(setting.grant_spend_money),
                    "delete": bool(setting.grant_delete),
                }
        except Exception:
            logger.warning("读取用户后果授权失败，策略版本按默认授权计算", exc_info=True)

        try:
            rows = (
                self.db.session.query(UserToolGrant)
                .filter(UserToolGrant.account_id == account_id)
                .order_by(UserToolGrant.tool_name.asc())
                .all()
            )
            payload["tool_grants"] = [
                {
                    "tool_name": str(row.tool_name or ""),
                    "consequence": str(row.consequence or ""),
                    "updated_at": row.updated_at.isoformat() if row.updated_at else "",
                }
                for row in rows
            ]
        except Exception:
            logger.warning("读取用户工具授权失败，策略版本按空工具授权计算", exc_info=True)

        encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
        return hashlib.sha256(encoded.encode("utf-8")).hexdigest()[:32]

    # ------------------------------------------------------------------
    # 创建 / 复核 / 撤销
    # ------------------------------------------------------------------
    def create_for_work_item(
        self,
        *,
        work_item: WorkItem,
        strength: str = STRENGTH_EXPLICIT,
        scope: str = SCOPE_TASK,
        matched_rules: Optional[list[str]] = None,
        consequence: str = "unknown",
        tool_name: str = "",
        expires_at: Optional[datetime] = None,
    ) -> WorkMandate:
        if strength not in MANDATE_STRENGTHS:
            strength = STRENGTH_EXPLICIT
        if scope not in MANDATE_SCOPES:
            scope = SCOPE_TASK
        existing = (
            self.db.session.query(WorkMandate)
            .filter(WorkMandate.work_item_id == work_item.id)
            .first()
        )
        if existing is not None:
            return existing
        version = self.policy_version(work_item.owner_account_id)
        with self.db.auto_commit():
            mandate = WorkMandate(
                work_item_id=work_item.id,
                owner_account_id=work_item.owner_account_id,
                strength=strength,
                scope=scope,
                policy_version=version,
                matched_rules=list(matched_rules or []),
                consequence=str(consequence or "unknown"),
                tool_name=str(tool_name or ""),
                expires_at=expires_at,
            )
            self.db.session.add(mandate)
            self.db.session.flush()
            row = self.db.session.query(WorkItem).filter(WorkItem.id == work_item.id).with_for_update().first()
            if row is not None:
                row.mandate_id = mandate.id
            mandate_id = mandate.id
        return self.db.session.query(WorkMandate).get(mandate_id)

    def revalidate(self, mandate: Optional[WorkMandate]) -> MandateCheck:
        if mandate is None:
            return MandateCheck(False, "授权记录不存在，请重新确认")
        if mandate.revoked_at is not None:
            return MandateCheck(False, mandate.revoke_reason or "授权已被撤销，请重新确认")
        if mandate.expires_at is not None and mandate.expires_at <= _utcnow_naive():
            return MandateCheck(False, "授权已过期，请重新确认")
        current = self.policy_version(mandate.owner_account_id)
        if str(mandate.policy_version or "") != current:
            return MandateCheck(False, "授权策略已变更，请重新确认")
        return MandateCheck(True)

    def revoke(self, mandate: WorkMandate, reason: str = "") -> WorkMandate:
        return self.update(
            mandate,
            revoked_at=_utcnow_naive(),
            revoke_reason=(reason or "用户撤销")[:2000],
        )
