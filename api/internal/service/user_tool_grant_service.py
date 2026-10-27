"""用户级工具授权服务（B-7）：审批卡勾选 / 自然语言授权。

只负责存取；「哪些工具允许永久授权」由 ``ActionReviewService.is_grantable``
统一判定，避免两处各写一套安全边界。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Optional

from injector import inject

from internal.exception import FailException
from internal.model.user_tool_grant import UserToolGrant
from internal.service.base_service import BaseService
from pkg.sqlalchemy import SQLAlchemy

logger = logging.getLogger(__name__)


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


@inject
@dataclass
class UserToolGrantService(BaseService):
    db: SQLAlchemy

    def get(self, account_id, tool_name: str) -> Optional[UserToolGrant]:
        normalized = str(tool_name or "").strip()
        if not account_id or not normalized:
            return None
        return (
            self.db.session.query(UserToolGrant)
            .filter(
                UserToolGrant.account_id == account_id,
                UserToolGrant.tool_name == normalized,
            )
            .first()
        )

    def has_grant(self, account_id, tool_name: str) -> bool:
        return self.get(account_id, tool_name) is not None

    def grant(
        self,
        account_id,
        tool_name: str,
        consequence: str,
        *,
        source: str = "card",
        reason: str = "",
    ) -> UserToolGrant:
        normalized = str(tool_name or "").strip()
        if not account_id or not normalized:
            raise FailException("授权失败：缺少账号或工具标识")
        existing = self.get(account_id, normalized)
        if existing is not None:
            self.update(
                existing,
                consequence=consequence or existing.consequence,
                source=source,
                reason=reason,
                updated_at=_now(),
            )
            return existing
        return self.create(
            UserToolGrant,
            account_id=account_id,
            tool_name=normalized[:128],
            consequence=str(consequence or "unknown")[:32],
            source=source,
            reason=str(reason or "")[:2000],
        )

    def revoke(self, account_id, tool_name: str) -> bool:
        row = self.get(account_id, tool_name)
        if row is None:
            return False
        self.delete(row)
        return True

    def list_grants(self, account_id) -> list[dict]:
        rows = (
            self.db.session.query(UserToolGrant)
            .filter(UserToolGrant.account_id == account_id)
            .order_by(UserToolGrant.updated_at.desc())
            .all()
        )
        return [
            {
                "tool_name": row.tool_name,
                "consequence": row.consequence,
                "source": row.source,
                "reason": row.reason,
                "created_at": row.created_at.isoformat() if row.created_at else None,
            }
            for row in rows
        ]
