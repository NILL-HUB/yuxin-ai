"""会员常驻工作区的服务层（P1，2026-12-10）。

## 唯一入口

Agent 工具（`host_workspace`）、admin 运维、定时回收**全部**经这里访问工作区。
不允许任何调用方自己拼 `AgentHostClient` 或直接改 `agent_workspace` 表。

```
host_workspace 工具 / admin / 定时任务
  → AgentWorkspaceService（本文件：会员校验 + 状态机 + 落库）
    → WorkspaceScheduler（选机 / 粘性 / 容量）
      → AgentHostClient（内网 HTTP + token）
        → 工作机 agent-host daemon
```

## 状态机

```
(none) --ensure--> provisioning --create ok--> running
                        |                        |
                        +--create fail--> error  +--idle stop--> stopped
                                                  |                 |
                                                  +--exec/ensure---> running
                                                                     |
                                              dormant destroy --> destroyed
```

- `provisioning` 卡住（daemon 成功但落库前崩溃）→ 下次 `ensure` 再调一次
  `create_workspace`，daemon 侧是**幂等**的（已存在则返回现有容器）。
- 并发 `ensure`：`agent_workspace.account_id` 唯一索引是锁；插入冲突后重读现有行。

## 会员校验（用户已确认：配额只给会员）

`membership_resolver.has_active_membership` 是会员判定的**单一权威**，这里不
自己查 `membership` 表、不自己判 status。`members_only` 可由 admin 关闭
（例如运营活动期）。

## 配额默认值

规格/空闲/沉睡阈值全部来自 admin 的「全局控制配置 → agent_workspace」
（`GlobalControlConfigService.get_agent_workspace()`），服务层不写死业务阈值。
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from uuid import UUID

from pkg.sqlalchemy import SQLAlchemy

from internal.model.agent_workspace import AgentHost, AgentWorkspace
from internal.service.agent_host_client import AgentHostError
from internal.service.workspace_scheduler import (
    WorkspaceCapacityError,
    WorkspaceHostUnavailable,
    WorkspaceScheduler,
)

logger = logging.getLogger(__name__)


def _utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


class WorkspaceError(RuntimeError):
    """工作区操作失败（message 可直接给用户看）。"""


class WorkspaceDisabled(WorkspaceError):
    """运维尚未启用工作区能力。"""


class WorkspaceMembershipRequired(WorkspaceError):
    """非会员访问（配额只给会员）。"""


class AgentWorkspaceService:
    def __init__(
        self,
        session=None,
        scheduler: WorkspaceScheduler | None = None,
        config_provider=None,
    ):
        self._session = session
        self._scheduler = scheduler
        #: 测试可注入；生产走 admin 的全局控制配置（唯一权威）
        self._config_provider = config_provider

    @property
    def session(self):
        if self._session is None:
            from internal.extension.database_extension import db

            self._session = db.session
        return self._session

    @property
    def scheduler(self) -> WorkspaceScheduler:
        if self._scheduler is None:
            self._scheduler = WorkspaceScheduler(session=self.session)
        return self._scheduler

    # ------------------------------------------------------------------
    # 配置与权限
    # ------------------------------------------------------------------
    def config(self) -> dict:
        if self._config_provider is not None:
            return dict(self._config_provider())
        from internal.service.global_control_config_service import (
            GlobalControlConfigService,
        )

        return GlobalControlConfigService.get_agent_workspace()

    def _require_enabled(self) -> dict:
        cfg = self.config()
        if not cfg.get("enabled"):
            raise WorkspaceDisabled(
                "工作需要常驻环境，但管理员尚未启用「会员工作区」；"
                "请先在管理端开启并配置工作机"
            )
        return cfg

    def _require_membership(self, account_id: UUID, cfg: dict) -> None:
        if not cfg.get("members_only", True):
            return
        from internal.service.membership_resolver import has_active_membership

        if not has_active_membership(self.session, account_id):
            raise WorkspaceMembershipRequired(
                "常驻工作区仅对会员开放（可开通会员后使用）；"
                "本次任务可改用普通沙箱执行"
            )

    @staticmethod
    def _as_account_uuid(account_id) -> UUID:
        try:
            return UUID(str(account_id))
        except Exception:
            raise WorkspaceError("账号标识非法，无法定位工作区") from None

    # ------------------------------------------------------------------
    # 工作区生命周期
    # ------------------------------------------------------------------
    def ensure_workspace(self, account_id) -> dict:
        """确保该账号有一个 running 的工作区，返回可用的概况。

        这是「唤醒」的唯一入口：stopped 会自动 start，没有则创建。
        """
        account_uuid = self._as_account_uuid(account_id)
        cfg = self._require_enabled()
        self._require_membership(account_uuid, cfg)

        row = self._get_row(account_uuid)
        if row is None:
            row = self._create_row(account_uuid, cfg)
        elif row.status == "destroyed":
            # 已沉睡回收：复用同一行（卷还在），重新置为 provisioning
            row.status = "provisioning"
            row.last_error = ""
            self.session.commit()

        if row.status == "running":
            # DB 的 running 会过期（机器刚挂、daemon 刚停）。不校验就返回成功，
            # 用户会看到「正常运行」但实际每次命令都失败，且不知道该等还是该换机器。
            host = self._host_of(row)
            if host is None:
                raise WorkspaceError(
                    "工作区所在的工作机记录已丢失（可能被管理员删除）。"
                    "为避免丢失文件，系统不会自动换机；请联系管理员恢复工作机记录"
                )
            if not host.enabled or host.status != "healthy":
                row.last_error = (
                    f"工作机不可用（{host.name or str(host.id)[:8]}）："
                    f"{'已停用' if not host.enabled else host.status}"
                )[:500]
                self.session.commit()
                raise WorkspaceError(
                    f"工作区所在的工作机暂时不可用"
                    f"（{host.name or str(host.id)[:8]}："
                    f"{'已停用' if not host.enabled else host.status}）。"
                    "你的文件仍保存在该机器上，请稍后重试；"
                    "如需迁移到其他机器请联系管理员（卷迁移目前需人工操作）"
                )
            return self._describe(row)

        host = self._choose_host(account_uuid, row)
        client = self.scheduler.client_for(host)
        try:
            result = client.create_workspace(
                workspace_id=str(row.id),
                account_id=str(account_uuid),
                vcpu=int(row.vcpu or cfg.get("vcpu") or 1),
                mem_mb=int(row.mem_mb or cfg.get("mem_mb") or 1024),
                disk_gb=int(row.disk_gb or cfg.get("disk_gb") or 10),
            )
        except (AgentHostError, WorkspaceCapacityError) as exc:
            self._mark_error(row, host, exc)
            raise WorkspaceError(f"工作区启动失败：{exc}") from None

        row.host_id = host.id
        row.container_id = str(result.get("container_id") or "")[:128]
        row.container_name = str(result.get("container_name") or "")[:128]
        row.status = "running" if result.get("running") else "provisioning"
        row.last_error = ""
        row.last_active_at = _utcnow()
        self.session.commit()
        self._bump_host_count(host, +1)
        logger.info(
            "工作区就绪 account=%s workspace=%s host=%s",
            str(account_uuid)[:8],
            str(row.id)[:8],
            str(host.id)[:8],
        )
        described = self._describe(row)
        described["wake_ms"] = result.get("wake_ms")
        return described

    def exec(
        self,
        account_id,
        *,
        command: str,
        timeout_seconds: int = 60,
        workdir: str = "",
    ) -> dict:
        """在工作区执行命令（自动唤醒）。"""
        command = str(command or "")
        if not command.strip():
            raise WorkspaceError("命令不能为空")
        account_uuid = self._as_account_uuid(account_id)
        info = self.ensure_workspace(account_uuid)
        row = self._get_row(account_uuid)
        if row is None or not row.host_id:
            raise WorkspaceError("工作区状态异常：缺少所在工作机")
        host = (
            self.session.query(AgentHost)
            .filter(AgentHost.id == row.host_id)
            .one_or_none()
        )
        if host is None:
            self._mark_error(row, None, WorkspaceError("工作机记录已丢失"))
            raise WorkspaceError("工作区所在的工作机记录已丢失，请联系管理员")

        client = self.scheduler.client_for(host)
        try:
            result = client.exec(
                workspace_id=str(row.id),
                command=command,
                timeout_seconds=timeout_seconds,
                workdir=workdir or row.workdir or "",
            )
        except AgentHostError as exc:
            row.last_error = exc.message[:500]
            self.session.commit()
            # 命令失败不回滚工作区状态（容器可能仍健康，只是这次命令没跑成）
            if exc.error_code in {"not_found", "unreachable"}:
                # 严格粘性：不会换机重建（卷在原机）。容器被人工删除时 daemon 的
                # create 会原地重建，属于「稍后重试」范畴。
                raise WorkspaceError(
                    f"工作区不可用：{exc.message}"
                    "（文件仍在该机器上，请稍后重试；持续失败请联系管理员）"
                ) from None
            raise WorkspaceError(exc.message) from None

        row.last_active_at = _utcnow()
        if row.last_error:
            row.last_error = ""
        self.session.commit()
        return {**result, "workspace_status": info.get("status"), "workdir": row.workdir}

    def stop(self, account_id) -> dict:
        account_uuid = self._as_account_uuid(account_id)
        row = self._get_row(account_uuid)
        if row is None:
            raise WorkspaceError("该账号还没有工作区")
        if row.status != "running":
            return {"workspace_id": str(row.id), "status": row.status, "stopped": False}
        host = self._host_of(row)
        if host is None:
            raise WorkspaceError("工作区所在的工作机记录已丢失，请联系管理员")
        try:
            self.scheduler.stop_container(host, row.id)
        except AgentHostError as exc:
            row.last_error = exc.message[:500]
            self.session.commit()
            raise WorkspaceError(f"休眠失败：{exc.message}") from None
        row.status = "stopped"
        row.last_active_at = _utcnow()
        self.session.commit()
        return {"workspace_id": str(row.id), "status": "stopped", "stopped": True}

    def destroy(self, account_id, *, purge_volume: bool = False) -> dict:
        """销毁工作区容器；默认**保留卷**（可恢复）。"""
        account_uuid = self._as_account_uuid(account_id)
        row = self._get_row(account_uuid)
        if row is None:
            raise WorkspaceError("该账号还没有工作区")
        host = self._host_of(row)
        removed = False
        if host is not None and row.container_id:
            try:
                result = self.scheduler.client_for(host).destroy(
                    str(row.id), purge_volume=purge_volume
                )
                removed = bool(result.get("destroyed"))
            except AgentHostError as exc:
                raise WorkspaceError(f"销毁失败：{exc.message}") from None
        row.status = "destroyed"
        row.container_id = ""
        row.container_name = ""
        row.last_active_at = _utcnow()
        self.session.commit()
        if host is not None:
            self._bump_host_count(host, -1)
        return {
            "workspace_id": str(row.id),
            "status": "destroyed",
            "container_removed": removed,
            "volume_purged": bool(purge_volume),
        }

    def status(self, account_id) -> dict:
        account_uuid = self._as_account_uuid(account_id)
        row = self._get_row(account_uuid)
        cfg = self.config()
        if row is None:
            return {
                "has_workspace": False,
                "enabled": bool(cfg.get("enabled")),
                "members_only": bool(cfg.get("members_only", True)),
            }
        host = self._host_of(row)
        return {
            "has_workspace": True,
            "enabled": bool(cfg.get("enabled")),
            "members_only": bool(cfg.get("members_only", True)),
            **self._describe(row),
            "host_name": host.name if host else "",
            "host_status": host.status if host else "unknown",
            "last_error": row.last_error,
        }

    # ------------------------------------------------------------------
    # 定时回收（Celery beat 入口）
    # ------------------------------------------------------------------
    def _reap_stale_provisioning(self, *, minutes: int = 15) -> int:
        """把超时未收敛的 provisioning 标成 error（可读原因），返回条数。

        正常路径不会有这类行：create 成功→running，失败→error。只有进程在
        create 途中崩溃才会留下「永远准备中」。用户下次 ensure 会因为
        status != running 自动重试，但 admin 页面需要一个诚实的状态。
        """
        threshold = _utcnow() - timedelta(minutes=minutes)
        rows = (
            self.session.query(AgentWorkspace)
            .filter(
                AgentWorkspace.status == "provisioning",
                AgentWorkspace.updated_at < threshold,
            )
            .limit(100)
            .all()
        )
        for row in rows:
            row.status = "error"
            row.last_error = (
                "创建超时未完成（工作机可能不可达），下次使用会自动重试"
            )[:500]
        if rows:
            self.session.commit()
        return len(rows)

    def stop_idle_workspaces(self, *, limit: int = 50) -> dict:
        """空闲超阈值 → stop（保留卷）。返回统计，失败不抛出。"""
        cfg = self.config()
        if not cfg.get("enabled"):
            return {"scanned": 0, "stopped": 0, "failed": 0, "skipped": "disabled"}
        reaped = self._reap_stale_provisioning()
        idle_minutes = max(1, int(cfg.get("idle_stop_minutes") or 30))
        threshold = _utcnow() - timedelta(minutes=idle_minutes)
        from sqlalchemy import func

        rows = (
            self.session.query(AgentWorkspace)
            .filter(
                AgentWorkspace.status == "running",
                func.coalesce(
                    AgentWorkspace.last_active_at, AgentWorkspace.created_at
                )
                < threshold,
            )
            .order_by(AgentWorkspace.last_active_at.asc())
            .limit(limit)
            .all()
        )
        stopped = 0
        failed = 0
        for row in rows:
            host = self._host_of(row)
            if host is None:
                failed += 1
                continue
            try:
                self.scheduler.stop_container(host, row.id)
                row.status = "stopped"
                self.session.commit()
                stopped += 1
            except AgentHostError as exc:
                failed += 1
                row.last_error = exc.message[:500]
                self.session.commit()
                logger.warning(
                    "空闲休眠失败 workspace=%s: %s", str(row.id)[:8], exc.message
                )
        return {
            "scanned": len(rows),
            "stopped": stopped,
            "failed": failed,
            "reaped_provisioning": reaped,
        }

    def destroy_dormant_workspaces(self, *, limit: int = 20) -> dict:
        """长期未使用 → 销毁容器，**保留卷**（会员可恢复）。"""
        cfg = self.config()
        if not cfg.get("enabled"):
            return {"scanned": 0, "destroyed": 0, "failed": 0, "skipped": "disabled"}
        days = max(1, int(cfg.get("dormant_destroy_days") or 30))
        threshold = _utcnow() - timedelta(days=days)
        from sqlalchemy import func

        rows = (
            self.session.query(AgentWorkspace)
            .filter(
                AgentWorkspace.status.in_(("stopped", "error")),
                func.coalesce(
                    AgentWorkspace.last_active_at, AgentWorkspace.created_at
                )
                < threshold,
            )
            .limit(limit)
            .all()
        )
        destroyed = 0
        failed = 0
        for row in rows:
            host = self._host_of(row)
            try:
                if host is not None and row.container_id:
                    self.scheduler.client_for(host).destroy(
                        str(row.id), purge_volume=False
                    )
                    self._bump_host_count(host, -1)
                row.status = "destroyed"
                row.container_id = ""
                row.container_name = ""
                self.session.commit()
                destroyed += 1
            except AgentHostError as exc:
                failed += 1
                row.last_error = exc.message[:500]
                self.session.commit()
                logger.warning(
                    "沉睡销毁失败 workspace=%s: %s", str(row.id)[:8], exc.message
                )
        return {"scanned": len(rows), "destroyed": destroyed, "failed": failed}

    # ------------------------------------------------------------------
    # 内部
    # ------------------------------------------------------------------
    def _get_row(self, account_uuid: UUID) -> AgentWorkspace | None:
        return (
            self.session.query(AgentWorkspace)
            .filter(AgentWorkspace.account_id == account_uuid)
            .one_or_none()
        )

    def _host_of(self, row: AgentWorkspace) -> AgentHost | None:
        if not row.host_id:
            return None
        return (
            self.session.query(AgentHost)
            .filter(AgentHost.id == row.host_id)
            .one_or_none()
        )

    def _create_row(self, account_uuid: UUID, cfg: dict) -> AgentWorkspace:
        now = _utcnow()
        row = AgentWorkspace(
            account_id=account_uuid,
            status="provisioning",
            vcpu=int(cfg.get("vcpu") or 1),
            mem_mb=int(cfg.get("mem_mb") or 1024),
            disk_gb=int(cfg.get("disk_gb") or 10),
            workdir="/work",
            last_active_at=now,
            created_at=now,
            updated_at=now,
        )
        self.session.add(row)
        try:
            self.session.commit()
        except Exception:
            # 并发 ensure：account_id 唯一索引是锁，另一个请求已经建行 → 重读
            self.session.rollback()
            existing = self._get_row(account_uuid)
            if existing is None:
                raise WorkspaceError("工作区创建失败（数据库写入异常）") from None
            return existing
        self.session.refresh(row)
        return row

    def _choose_host(self, account_uuid: UUID, row: AgentWorkspace) -> AgentHost:
        try:
            return self.scheduler.choose_host(account_uuid, existing=row)
        except WorkspaceHostUnavailable as exc:
            # 机器故障不是工作区本身的错误：保持原状态，只记可读原因。
            # 关键：**不换机**（卷在原机上），让调用方按「稍后重试」处理。
            row.last_error = str(exc)[:500]
            self.session.commit()
            raise WorkspaceError(str(exc)) from None
        except WorkspaceCapacityError as exc:
            # 首次创建就选不到机器：标 error，别停在 provisioning——
            # 否则 admin 页面会永远显示「准备中」，用户也不知道该重试（实测残留 3 条）。
            # 对外统一抛 WorkspaceError，工具层只认这一种（否则漏成 500）。
            row.status = "error"
            row.last_error = str(exc)[:500]
            self.session.commit()
            raise WorkspaceError(str(exc)) from None

    def _mark_error(
        self, row: AgentWorkspace, host: AgentHost | None, exc: Exception
    ) -> None:
        row.status = "error"
        row.last_error = str(exc)[:500]
        if host is not None:
            row.host_id = row.host_id or host.id
        self.session.commit()

    def _bump_host_count(self, host: AgentHost, delta: int) -> None:
        """本机计数是提示值；下一轮探活会用 daemon 的 assigned_count 覆盖。"""
        try:
            host.container_count = max(0, int(host.container_count or 0) + delta)
            self.session.commit()
        except Exception:
            self.session.rollback()

    def _describe(self, row: AgentWorkspace) -> dict:
        return {
            "workspace_id": str(row.id),
            "status": row.status,
            "workdir": row.workdir or "/work",
            "container_name": row.container_name,
            "vcpu": int(row.vcpu or 1),
            "mem_mb": int(row.mem_mb or 1024),
            "disk_gb": int(row.disk_gb or 10),
            "last_active_at": (
                row.last_active_at.isoformat() if row.last_active_at else None
            ),
        }
