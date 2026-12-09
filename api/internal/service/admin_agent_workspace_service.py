"""工作机与工作区的 admin 运维服务（P1，2026-12-10）。

## 职责

管理员在这里做四件事：

1. **登记工作机**（endpoint + token + 容量）——token 加密落库，列表只回显「已配置」
2. **探活/排空**——看哪台坏了、把某台置 draining 准备下线
3. **看工作区**——谁有工作区、在哪台机器、多大规格、多久没用
4. **强制休眠/销毁**——用户自助失败时的兜底

## 安全约定

- `auth_token` 落库为 **Fernet 密文**（复用 `tool_credential_encryptor`），
  响应里**绝不回显**（只给 `has_token: bool`）。
- 删除工作机前必须没有工作区绑定（防呆：否则用户卷会变成孤儿）。
- 所有写操作写审计日志（`AuditLogService.record`），resource_type = agent_host / agent_workspace。

## 为什么不做「自动迁移」

工作区卷在某台机器本地。换机意味着卷要先快照到 COS 再恢复到新机——
首版按计划只做手工/定时，自动迁移放到 P2 之后（跨机数据搬运动静太大，
不能在没有快照体系前贸然实现）。
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from uuid import UUID

from pkg.sqlalchemy import SQLAlchemy

from internal.model.agent_workspace import AgentHost, AgentWorkspace
from internal.service.agent_host_client import AgentHostError
from internal.service.workspace_scheduler import WorkspaceScheduler

logger = logging.getLogger(__name__)


class AdminAgentWorkspaceError(RuntimeError):
    pass


def _utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


class AdminAgentWorkspaceService:
    def __init__(self, session=None):
        self._session = session

    @property
    def session(self):
        if self._session is None:
            from internal.extension.database_extension import db

            self._session = db.session
        return self._session

    # ------------------------------------------------------------------
    # 工作机
    # ------------------------------------------------------------------
    def list_hosts(self) -> dict:
        hosts = (
            self.session.query(AgentHost)
            .order_by(AgentHost.created_at.asc())
            .all()
        )
        # 每台机器的工作区分布（一次 group by，不逐台查询）
        from sqlalchemy import func

        rows = (
            self.session.query(
                AgentWorkspace.host_id, AgentWorkspace.status, func.count()
            )
            .group_by(AgentWorkspace.host_id, AgentWorkspace.status)
            .all()
        )
        by_host: dict[str, dict[str, int]] = {}
        for host_id, status, count in rows:
            if host_id is None:
                continue
            by_host.setdefault(str(host_id), {})[str(status or "")] = int(count)

        items = []
        total_workspaces = 0
        for host in hosts:
            distribution = by_host.get(str(host.id), {})
            total_workspaces += sum(distribution.values())
            items.append(
                {
                    "id": str(host.id),
                    "name": host.name,
                    "endpoint": host.endpoint,
                    "region": host.region,
                    "has_token": bool(host.auth_token),
                    "max_containers": int(host.max_containers or 0),
                    "container_count": int(host.container_count or 0),
                    "status": host.status,
                    "enabled": bool(host.enabled),
                    "last_heartbeat_at": (
                        host.last_heartbeat_at.isoformat()
                        if host.last_heartbeat_at
                        else None
                    ),
                    "workspaces": distribution,
                    "utilization": (
                        round(
                            int(host.container_count or 0)
                            / max(1, int(host.max_containers or 1)),
                            3,
                        )
                    ),
                }
            )
        return {
            "items": items,
            "stats": {
                "total": len(items),
                "healthy": sum(1 for i in items if i["status"] == "healthy"),
                "offline": sum(1 for i in items if i["status"] == "offline"),
                "draining": sum(1 for i in items if i["status"] == "draining"),
                "max_containers": sum(i["max_containers"] for i in items),
                "container_count": sum(i["container_count"] for i in items),
                "workspaces": total_workspaces,
            },
        }

    def create_host(self, payload: dict, *, admin_user_id=None) -> dict:
        endpoint = str(payload.get("endpoint") or "").strip().rstrip("/")
        token = str(payload.get("auth_token") or "").strip()
        if not endpoint.startswith(("http://", "https://")):
            raise AdminAgentWorkspaceError("工作机地址必须以 http:// 或 https:// 开头")
        if not token:
            raise AdminAgentWorkspaceError("必须填写工作机 token（与 daemon 的 AGENT_HOST_TOKEN 一致）")
        exists = (
            self.session.query(AgentHost)
            .filter(AgentHost.endpoint == endpoint)
            .one_or_none()
        )
        if exists is not None:
            raise AdminAgentWorkspaceError("该地址已登记过工作机")
        now = _utcnow()
        host = AgentHost(
            name=str(payload.get("name") or "")[:64],
            endpoint=endpoint[:255],
            region=str(payload.get("region") or "")[:32],
            auth_token=self._encrypt_token(token),
            max_containers=max(1, int(payload.get("max_containers") or 12)),
            container_count=0,
            status="healthy",
            enabled=bool(payload.get("enabled", True)),
            created_at=now,
            updated_at=now,
        )
        self.session.add(host)
        self.session.commit()
        self._audit(
            admin_user_id,
            action="create",
            resource_type="agent_host",
            resource_id=str(host.id),
            after={"endpoint": endpoint, "max_containers": host.max_containers},
        )
        return {"id": str(host.id)}

    def update_host(self, host_id, payload: dict, *, admin_user_id=None) -> dict:
        host = self._host_or_404(host_id)
        before = {"enabled": host.enabled, "max_containers": host.max_containers}
        if "name" in payload:
            host.name = str(payload.get("name") or "")[:64]
        if "region" in payload:
            host.region = str(payload.get("region") or "")[:32]
        if "max_containers" in payload:
            value = int(payload.get("max_containers") or 0)
            if value < 1:
                raise AdminAgentWorkspaceError("容量上限至少为 1")
            host.max_containers = value
        if "enabled" in payload:
            host.enabled = bool(payload.get("enabled"))
        if "status" in payload:
            status = str(payload.get("status") or "").strip()
            if status not in {"healthy", "draining", "offline"}:
                raise AdminAgentWorkspaceError("状态只能是 healthy / draining / offline")
            host.status = status
        if "auth_token" in payload:
            token = str(payload.get("auth_token") or "").strip()
            if not token:
                raise AdminAgentWorkspaceError("token 不能为空；不修改请省略该字段")
            host.auth_token = self._encrypt_token(token)
        host.updated_at = _utcnow()
        self.session.commit()
        self._audit(
            admin_user_id,
            action="update",
            resource_type="agent_host",
            resource_id=str(host.id),
            before=before,
            after={"enabled": host.enabled, "max_containers": host.max_containers,
                   "status": host.status},
        )
        return {"id": str(host.id), "status": host.status, "enabled": host.enabled}

    def delete_host(self, host_id, *, admin_user_id=None) -> dict:
        host = self._host_or_404(host_id)
        bound = (
            self.session.query(AgentWorkspace)
            .filter(
                AgentWorkspace.host_id == host.id,
                AgentWorkspace.status != "destroyed",
            )
            .count()
        )
        if bound:
            raise AdminAgentWorkspaceError(
                f"该机器上还有 {bound} 个工作区，不能删除；"
                "请先把工作区迁走或销毁（工作区卷在本机，直接删机器会丢数据）"
            )
        self.session.delete(host)
        self.session.commit()
        self._audit(
            admin_user_id,
            action="delete",
            resource_type="agent_host",
            resource_id=str(host.id),
            before={"endpoint": host.endpoint},
        )
        return {"deleted": True}

    def probe_host(self, host_id, *, admin_user_id=None) -> dict:
        host = self._host_or_404(host_id)
        result = WorkspaceScheduler(session=self.session).refresh_host(host)
        self._audit(
            admin_user_id,
            action="probe",
            resource_type="agent_host",
            resource_id=str(host.id),
            after={
                "ok": result.get("ok") is not False,
                "runtime": result.get("runtime"),
                "runtime_degraded": result.get("runtime_degraded"),
                "assigned_count": result.get("assigned_count"),
            },
        )
        return result

    def probe_all(self, *, admin_user_id=None) -> dict:
        result = WorkspaceScheduler(session=self.session).refresh_all()
        self._audit(
            admin_user_id,
            action="probe",
            resource_type="agent_host",
            resource_id="all",
            after=result,
        )
        return result

    # ------------------------------------------------------------------
    # 工作区
    # ------------------------------------------------------------------
    def list_workspaces(
        self,
        *,
        current_page: int = 1,
        page_size: int = 20,
        status: str = "",
        keyword: str = "",
    ) -> dict:
        from internal.model.account import Account

        page = max(1, int(current_page or 1))
        size = max(1, min(int(page_size or 20), 100))
        query = self.session.query(AgentWorkspace, AgentHost, Account).outerjoin(
            AgentHost, AgentHost.id == AgentWorkspace.host_id
        ).outerjoin(Account, Account.id == AgentWorkspace.account_id)
        if status:
            query = query.filter(AgentWorkspace.status == status)
        if keyword.strip():
            like = f"%{keyword.strip()}%"
            query = query.filter(
                (Account.email.ilike(like))
                | (Account.name.ilike(like))
                | (AgentWorkspace.container_name.ilike(like))
            )
        total = query.count()
        rows = (
            query.order_by(AgentWorkspace.updated_at.desc())
            .offset((page - 1) * size)
            .limit(size)
            .all()
        )
        items = []
        for workspace, host, account in rows:
            items.append(
                {
                    "id": str(workspace.id),
                    "account_id": str(workspace.account_id),
                    "account_email": getattr(account, "email", "") or "",
                    "account_name": getattr(account, "name", "") or "",
                    "status": workspace.status,
                    "host_id": str(workspace.host_id) if workspace.host_id else "",
                    "host_name": getattr(host, "name", "") or "",
                    "container_name": workspace.container_name,
                    "vcpu": int(workspace.vcpu or 0),
                    "mem_mb": int(workspace.mem_mb or 0),
                    "disk_gb": int(workspace.disk_gb or 0),
                    "last_active_at": (
                        workspace.last_active_at.isoformat()
                        if workspace.last_active_at
                        else None
                    ),
                    "last_error": workspace.last_error,
                    "created_at": (
                        workspace.created_at.isoformat()
                        if workspace.created_at
                        else None
                    ),
                }
            )
        return {
            "list": items,
            "pagination": {
                "current_page": page,
                "page_size": size,
                "total": total,
                "total_pages": (total + size - 1) // size,
            },
        }

    def stop_workspace(self, workspace_id, *, admin_user_id=None) -> dict:
        workspace = self._workspace_or_404(workspace_id)
        host = self._host_of(workspace)
        if host is None:
            raise AdminAgentWorkspaceError("工作区缺少所在工作机记录")
        try:
            WorkspaceScheduler(session=self.session).client_for(host).stop(
                str(workspace.id)
            )
        except AgentHostError as exc:
            raise AdminAgentWorkspaceError(f"休眠失败：{exc.message}") from None
        workspace.status = "stopped"
        workspace.updated_at = _utcnow()
        self.session.commit()
        self._audit(
            admin_user_id,
            action="stop",
            resource_type="agent_workspace",
            resource_id=str(workspace.id),
        )
        return {"id": str(workspace.id), "status": "stopped"}

    def destroy_workspace(
        self, workspace_id, *, purge_volume: bool = False, admin_user_id=None
    ) -> dict:
        workspace = self._workspace_or_404(workspace_id)
        host = self._host_of(workspace)
        removed = False
        if host is not None and workspace.container_id:
            try:
                result = WorkspaceScheduler(session=self.session).client_for(host).destroy(
                    str(workspace.id), purge_volume=purge_volume
                )
                removed = bool(result.get("destroyed"))
            except AgentHostError as exc:
                raise AdminAgentWorkspaceError(f"销毁失败：{exc.message}") from None
        workspace.status = "destroyed"
        workspace.container_id = ""
        workspace.container_name = ""
        workspace.updated_at = _utcnow()
        self.session.commit()
        self._audit(
            admin_user_id,
            action="destroy",
            resource_type="agent_workspace",
            resource_id=str(workspace.id),
            after={"purge_volume": bool(purge_volume)},
        )
        return {
            "id": str(workspace.id),
            "status": "destroyed",
            "container_removed": removed,
            "volume_purged": bool(purge_volume),
        }

    # ------------------------------------------------------------------
    # 内部
    # ------------------------------------------------------------------
    def _host_or_404(self, host_id) -> AgentHost:
        try:
            uid = UUID(str(host_id))
        except Exception:
            raise AdminAgentWorkspaceError("工作机标识非法") from None
        host = self.session.query(AgentHost).filter(AgentHost.id == uid).one_or_none()
        if host is None:
            raise AdminAgentWorkspaceError("工作机不存在")
        return host

    def _workspace_or_404(self, workspace_id) -> AgentWorkspace:
        try:
            uid = UUID(str(workspace_id))
        except Exception:
            raise AdminAgentWorkspaceError("工作区标识非法") from None
        workspace = (
            self.session.query(AgentWorkspace)
            .filter(AgentWorkspace.id == uid)
            .one_or_none()
        )
        if workspace is None:
            raise AdminAgentWorkspaceError("工作区不存在")
        return workspace

    def _host_of(self, workspace: AgentWorkspace) -> AgentHost | None:
        if not workspace.host_id:
            return None
        return (
            self.session.query(AgentHost)
            .filter(AgentHost.id == workspace.host_id)
            .one_or_none()
        )

    @staticmethod
    def _encrypt_token(token: str) -> str:
        from internal.service.tool_credential_encryptor import encrypt_value

        return encrypt_value(token)

    def _audit(self, admin_user_id, **kwargs) -> None:
        if admin_user_id is None:
            return
        try:
            from internal.service.audit_log_service import AuditLogService

            AuditLogService(session=self.session).record(
                admin_user_id=admin_user_id, **kwargs
            )
        except Exception:
            logger.warning("审计日志写入失败（不影响运维动作）", exc_info=True)
