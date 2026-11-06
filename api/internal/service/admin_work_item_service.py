"""管理端统一待办（工作台「待处理」的持久化记录）。

定位：**只承载需要管理员本人决策/确认的条目**，不复制各审批服务的业务逻辑：
- 条目来源由各业务事件投影写入（草稿、失败 run、提案、版本、记忆确认）；
- 决议动作分发回原服务，本服务只维护 status / resolved_by / resolved_at。

与用户端 `work_item` 的关系：完全独立。用户端工作项按 account 隔离，admin
token 无法访问；管理端工作台不能复用其查询链，否则会把用户域语义带进来。
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from injector import inject

from internal.model.admin_workspace import AdminWorkItem
from pkg.sqlalchemy import SQLAlchemy


ITEM_STATUS_PENDING = "pending"
ITEM_STATUS_APPROVED = "approved"
ITEM_STATUS_REJECTED = "rejected"
ITEM_STATUS_DISMISSED = "dismissed"
ITEM_STATUS_EXPIRED = "expired"

_RESOLVED_STATUSES = {
    ITEM_STATUS_APPROVED,
    ITEM_STATUS_REJECTED,
    ITEM_STATUS_DISMISSED,
    ITEM_STATUS_EXPIRED,
}


def _utcnow_naive() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


@inject
@dataclass
class AdminWorkItemService:
    db: SQLAlchemy

    def upsert(
        self,
        *,
        admin_user_id: UUID,
        item_type: str,
        source_type: str,
        source_id: str,
        title: str = "",
        summary: str = "",
        risk: str = "medium",
        agent_id: UUID | None = None,
        payload: dict[str, Any] | None = None,
    ) -> AdminWorkItem:
        """按 `(source_type, source_id, item_type)` 幂等投影一条待办。

        已存在的 pending 条目会被更新（来源内容可能变化）；已决议条目**不重开**，
        避免管理员批准后又被下一次扫描改回 pending。
        """
        existing = (
            self.db.session.query(AdminWorkItem)
            .filter(
                AdminWorkItem.source_type == str(source_type),
                AdminWorkItem.source_id == str(source_id),
                AdminWorkItem.item_type == str(item_type),
            )
            .one_or_none()
        )
        if existing is not None:
            if str(existing.status) != ITEM_STATUS_PENDING:
                return existing
            with self.db.auto_commit():
                self.db.session.add(existing)
                existing.title = str(title or existing.title or "")[:255]
                existing.summary = str(summary or existing.summary or "")
                existing.risk = str(risk or existing.risk or "medium")
                existing.agent_id = agent_id or existing.agent_id
                if payload is not None:
                    existing.payload = payload
            return existing

        item = AdminWorkItem(
            admin_user_id=admin_user_id,
            agent_id=agent_id,
            item_type=str(item_type),
            status=ITEM_STATUS_PENDING,
            risk=str(risk or "medium"),
            title=str(title or "")[:255],
            summary=str(summary or ""),
            payload=payload or {},
            source_type=str(source_type),
            source_id=str(source_id),
        )
        with self.db.auto_commit():
            self.db.session.add(item)
        return item

    def get(self, item_id: UUID, *, admin_user_id: UUID | None = None) -> AdminWorkItem | None:
        query = self.db.session.query(AdminWorkItem).filter(AdminWorkItem.id == item_id)
        if admin_user_id is not None:
            query = query.filter(AdminWorkItem.admin_user_id == admin_user_id)
        return query.one_or_none()

    def find_by_source(
        self,
        *,
        source_type: str,
        source_id: str,
        item_type: str,
    ) -> AdminWorkItem | None:
        return (
            self.db.session.query(AdminWorkItem)
            .filter(
                AdminWorkItem.source_type == str(source_type),
                AdminWorkItem.source_id == str(source_id),
                AdminWorkItem.item_type == str(item_type),
            )
            .one_or_none()
        )

    def list_items(
        self,
        *,
        admin_user_id: UUID,
        status: str = ITEM_STATUS_PENDING,
        item_type: str = "",
        limit: int = 100,
        offset: int = 0,
    ) -> list[AdminWorkItem]:
        query = self.db.session.query(AdminWorkItem).filter(
            AdminWorkItem.admin_user_id == admin_user_id
        )
        if status:
            query = query.filter(AdminWorkItem.status == str(status))
        if item_type:
            query = query.filter(AdminWorkItem.item_type == str(item_type))
        size = max(min(int(limit or 100), 200), 1)
        return (
            query.order_by(AdminWorkItem.created_at.desc())
            .offset(max(int(offset or 0), 0))
            .limit(size)
            .all()
        )

    def counts(self, *, admin_user_id: UUID, status: str = ITEM_STATUS_PENDING) -> dict[str, int]:
        rows = (
            self.db.session.query(AdminWorkItem.item_type, AdminWorkItem.id)
            .filter(
                AdminWorkItem.admin_user_id == admin_user_id,
                AdminWorkItem.status == str(status),
            )
            .all()
        )
        result: dict[str, int] = {}
        for item_type, _ in rows:
            key = str(item_type)
            result[key] = result.get(key, 0) + 1
        return result

    def resolve(
        self,
        item: AdminWorkItem,
        *,
        action: str,
        resolved_by: UUID,
    ) -> AdminWorkItem:
        """把待办落到终态。`action` 为 approve/reject/dismiss/expire。"""
        status_map = {
            "approve": ITEM_STATUS_APPROVED,
            "reject": ITEM_STATUS_REJECTED,
            "dismiss": ITEM_STATUS_DISMISSED,
            "expire": ITEM_STATUS_EXPIRED,
        }
        status = status_map.get(str(action))
        if status is None:
            raise ValueError(f"不支持的待办动作：{action}")
        if str(item.status) != ITEM_STATUS_PENDING:
            return item
        with self.db.auto_commit():
            self.db.session.add(item)
            item.status = status
            item.resolved_at = _utcnow_naive()
            item.resolved_by = resolved_by
        return item

    def sync_source_resolution(
        self,
        *,
        source_type: str,
        source_id: str,
        item_type: str,
        resolution: str,
    ) -> None:
        """来源已在别处决议时同步待办状态，避免工作台残留脏条目。

        `resolution` 是 `approved` / `rejected` / `dismissed`。
        """
        if resolution not in _RESOLVED_STATUSES:
            return
        item = self.find_by_source(
            source_type=source_type, source_id=source_id, item_type=item_type
        )
        if item is None or str(item.status) != ITEM_STATUS_PENDING:
            return
        with self.db.auto_commit():
            self.db.session.add(item)
            item.status = resolution
            item.resolved_at = _utcnow_naive()
