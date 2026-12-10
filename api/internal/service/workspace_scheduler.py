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
    """没有可用工作机（容量满 / 全部离线），且该账号**还没有** placement。"""


class WorkspaceHostUnavailable(RuntimeError):
    """该账号已有 placement，但所在工作机现在不可用。

    此时**绝不能换机**：用户的 /work 卷在原来那台机器上，换机会建一个空容器，
    用户看到的就是「文件全没了」且没有任何提示。正确做法是报错让用户稍后重试，
    或由管理员做卷迁移（未实现）。
    """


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

        **严格粘性**：已有 placement 时只用该机，不可用就报错——卷在原来那台机器上，
        换机等于把用户文件留在一台他再也回不去的机器上。

        只有首次分配（row.host_id 为空）才按「健康 + 余量 + 负载最低」选机；
        一台都选不出来时抛 WorkspaceCapacityError。
        """
        if existing is not None and existing.host_id:
            sticky = (
                self.session.query(AgentHost)
                .filter(AgentHost.id == existing.host_id)
                .one_or_none()
            )
            if sticky is None:
                raise WorkspaceHostUnavailable(
                    "工作区所在的工作机记录已丢失（可能被管理员删除）。"
                    "为避免丢失文件，系统不会自动换机；请联系管理员恢复工作机记录"
                )
            if not sticky.enabled or sticky.status != "healthy":
                raise WorkspaceHostUnavailable(
                    f"工作区所在的工作机暂时不可用"
                    f"（{sticky.name or str(sticky.id)[:8]}："
                    f"{'已停用' if not sticky.enabled else sticky.status}）。"
                    "你的文件仍保存在该机器上，请稍后重试；"
                    "如需迁移到其他机器请联系管理员（卷迁移目前需人工操作）"
                )
            return sticky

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
