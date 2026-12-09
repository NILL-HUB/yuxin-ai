"""工作区调度器：选机、粘性、容量、健康（P1，2026-12-10）。

## 职责（单一权威）

「这个会员的工作区应该落在哪台工作机」只有这里说了算。上层
`AgentWorkspaceService` 不自己挑机器，工具层更不碰机器。

## 三条规则

| 规则 | 说明 |
|---|---|
| **粘性优先** | 用户卷在某台机器上，必须回同一台；只有该机不可用时才换机 |
| **容量上限** | 只分配给 `enabled`、`status=healthy`、`assigned_count < max_containers` 的机器 |
| **探活即事实** | 探活成功 = healthy，失败 = offline；不做「连续 N 次」计数（进程内计数在多副本下不可靠），宁可暂时少分配也不把用户派到坏机器 |

## 与计划的一处偏差（有意）

计划写「连续 3 次失败标记不可用」。实现改为「失败即 offline、每轮探活自动恢复」：
判定依据是**事实**（这次能不能连上），不是**时长/次数**。多副本部署时，
进程内计数器互相覆盖反而会让状态抖动；DB 里只有一个 `status` 字段，
用「最近一次探测结果」表达它最诚实。

## 容量口径

`container_count` 存 **assigned**（含已 stopped 的工作区），不是 running：
stopped 的容器下一秒就可能被唤醒，必须算进槽位，否则会超分配把机器打爆。
daemon 的 `GET /v1/hosts/self` 同时给 `container_count`(running) 与
`assigned_count`(all)，这里只写 assigned。
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from uuid import UUID

from pkg.sqlalchemy import SQLAlchemy

from internal.model.agent_workspace import AgentHost, AgentWorkspace
from internal.service.agent_host_client import AgentHostClient, AgentHostError

logger = logging.getLogger(__name__)


def _utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


# 停止容器前让容器内浏览器把 cookie/localStorage 落盘。
# chromium 的 profile 是**异步写入**的，直接 SIGKILL 会丢掉最近的登录态
# （2026-12-10 P2 实测：设置 cookie 后 stop，唤醒后 cookie 消失）。
# `close` 会 context.close() → flush profile；桥不在时 curl 立刻失败，无副作用。
_BROWSER_FLUSH_COMMAND = (
    "curl -s -m 10 -X POST http://127.0.0.1:9222/act "
    "-H 'Content-Type: application/json' -d '{\"action\":\"close\"}' "
    ">/dev/null 2>&1 || true"
)


class WorkspaceCapacityError(RuntimeError):
    """没有可用工作机（容量满 / 全部离线）。"""


class WorkspaceScheduler:
    """按粘性 + 容量选机，并维护工作机健康状态。"""

    def __init__(self, session=None):
        self._session = session

    @property
    def session(self):
        if self._session is None:
            from internal.extension.database_extension import db

            self._session = db.session
        return self._session

    # ------------------------------------------------------------------
    # 选机
    # ------------------------------------------------------------------
    def choose_host(
        self, account_id: UUID | str, *, existing: AgentWorkspace | None = None
    ) -> AgentHost:
        """为账号选一台工作机。

        顺序：① 已有 placement 且该机健康 → 同机（粘性）
              ② 健康 + 有余量的机器里负载最低
              ③ 都没有 → WorkspaceCapacityError（可读：容量已满）
        """
        if existing is not None and existing.host_id:
            sticky = (
                self.session.query(AgentHost)
                .filter(AgentHost.id == existing.host_id)
                .one_or_none()
            )
            if sticky is not None and sticky.enabled and sticky.status == "healthy":
                return sticky
            if sticky is not None:
                logger.warning(
                    "工作区粘性主机不可用，准备换机 account=%s host=%s status=%s",
                    str(account_id)[:8],
                    str(sticky.id)[:8],
                    sticky.status,
                )

        candidates = (
            self.session.query(AgentHost)
            .filter(
                AgentHost.enabled.is_(True),
                AgentHost.status == "healthy",
                AgentHost.container_count < AgentHost.max_containers,
            )
            .order_by(AgentHost.container_count.asc(), AgentHost.last_heartbeat_at.asc())
            .all()
        )
        if not candidates:
            raise WorkspaceCapacityError(
                "工作区容量已满（暂无可分配的工作机），请稍后再试或联系管理员扩容"
            )
        return candidates[0]

    def client_for(self, host: AgentHost) -> AgentHostClient:
        """构造某台工作机的客户端（token 在 DB 里是密文，这里解密）。"""
        token = ""
        if host.auth_token:
            try:
                from internal.service.tool_credential_encryptor import decrypt_value

                token = decrypt_value(host.auth_token)
            except Exception:
                logger.warning(
                    "工作机 token 解密失败 host=%s（换过加密密钥？需在 admin 重填）",
                    str(host.id)[:8],
                )
                token = ""
        return AgentHostClient(host.endpoint, token)

    def stop_container(self, host: AgentHost, workspace_id) -> None:
        """停止容器（唯一入口）：先 flush 容器内浏览器 profile，再 stop。

        三处调用方（用户主动 stop / 空闲回收 / admin 强制休眠）都走这里——
        漏任何一处都会让「休眠后登录态丢失」重新出现。
        """
        client = self.client_for(host)
        try:
            client.exec(
                workspace_id=str(workspace_id),
                command=_BROWSER_FLUSH_COMMAND,
                timeout_seconds=20,
            )
        except AgentHostError:
            # 容器里没有桥 / 容器已停：flush 失败不影响 stop
            logger.info(
                "停止前 flush 浏览器 profile 失败（无桥或已停止）workspace=%s",
                str(workspace_id)[:8],
            )
        client.stop(str(workspace_id))

    # ------------------------------------------------------------------
    # 探活
    # ------------------------------------------------------------------
    def refresh_host(self, host: AgentHost) -> dict:
        """探活一台机器并落库状态。返回 daemon 的 self_status（失败时为错误摘要）。"""
        try:
            client = self.client_for(host)
            status = client.self_status()
        except AgentHostError as exc:
            host.status = "offline"
            host.last_heartbeat_at = _utcnow()
            self.session.commit()
            logger.warning(
                "工作机探活失败 host=%s error=%s", str(host.id)[:8], exc.message
            )
            return {"ok": False, "error": exc.message, "error_code": exc.error_code}

        host.status = "healthy"
        host.last_heartbeat_at = _utcnow()
        # 容量按「已分配」算（stopped 也要占槽位，否则会超分配）
        try:
            host.container_count = int(
                status.get("assigned_count", status.get("container_count", 0)) or 0
            )
        except (TypeError, ValueError):
            pass
        if not host.name:
            host.name = str(status.get("hostname") or "")[:64]
        self.session.commit()
        if status.get("runtime_degraded"):
            logger.warning(
                "工作机运行时降级 host=%s: %s",
                str(host.id)[:8],
                status.get("runtime_warning") or "",
            )
        return status

    def refresh_all(self) -> dict:
        """探活全部启用的工作机（admin 定时/手动触发）。"""
        hosts = (
            self.session.query(AgentHost).filter(AgentHost.enabled.is_(True)).all()
        )
        healthy = 0
        offline = 0
        degraded: list[str] = []
        for host in hosts:
            result = self.refresh_host(host)
            if result.get("ok") is False:
                offline += 1
            else:
                healthy += 1
                if result.get("runtime_degraded"):
                    degraded.append(str(host.id))
        return {
            "total": len(hosts),
            "healthy": healthy,
            "offline": offline,
            "runtime_degraded_hosts": degraded,
        }
