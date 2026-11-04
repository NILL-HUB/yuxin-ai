"""工具生命周期淘汰（目录 / 实例 / 使用三层，单一权威入口）。

替代品缺失的历史问题：workflow 的「30 天无调用则删除」只写在文档里，代码中
没有任何自动淘汰；`_retire_stale_agents` 只覆盖自进化平台 App。工具池因此只增不减。

三条铁律：
1. **先有数据再淘汰**：`tool_usage_daily` 未积累满观察期时，只告警不下架；
2. **软删除优先**：先 `enabled=False`，不物理删除；用户私有资源只告警不自动下架；
3. **可解释 + 可恢复**：每次动作写 `audit_log` 并带 before 快照，管理员可回滚。
"""

import logging
from datetime import UTC, date, datetime, timedelta
from typing import Any

from internal.extension.database_extension import db
from internal.lib.tool_identity import make_tool_id
from internal.model import (
    BuiltinTool,
    CliProvider,
    CliTool,
    McpProvider,
    McpTool,
    SkillPackage,
    ToolSourceCatalog,
    ToolUsageDaily,
)
from internal.service.tool_inventory_service import parse_tool_id

logger = logging.getLogger(__name__)

# 阈值集中定义（单一事实源；后续接入 global_control_config 时只改读取处）
CATALOG_STALE_DAYS = 30
MAX_PROBE_FAILURES = 3
IDLE_WARN_DAYS = 30
IDLE_RETIRE_DAYS = 90
MIN_SUCCESS_SAMPLE = 20
MIN_SUCCESS_RATE = 0.6
USAGE_WARMUP_DAYS = 14


def _utcnow_naive() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


class ToolLifecycleService:
    def __init__(self, session=None):
        self.session = session or db.session

    # ------------------------------------------------------------------ 总入口

    def sweep(self, *, dry_run: bool = False) -> dict[str, Any]:
        """执行一轮三层淘汰扫描。`dry_run=True` 只统计不落库。"""
        result = {
            "catalog_stale": self._sweep_catalog(dry_run=dry_run),
            "instances_disabled": self._sweep_instances(dry_run=dry_run),
            "usage_warned": self._sweep_usage_warn(dry_run=dry_run),
            "usage_retired": self._sweep_usage_retire(dry_run=dry_run),
            "success_rate_flagged": self._sweep_success_rate(dry_run=dry_run),
            "dry_run": dry_run,
        }
        logger.info("tool lifecycle sweep: %s", result)
        return result

    # ------------------------------------------------------------------ 目录层

    def _sweep_catalog(self, *, dry_run: bool) -> dict[str, Any]:
        cutoff = _utcnow_naive() - timedelta(days=CATALOG_STALE_DAYS)
        rows = (
            self.session.query(ToolSourceCatalog)
            .filter(
                ToolSourceCatalog.status.in_(("discovered", "approved")),
                ToolSourceCatalog.last_seen_at < cutoff,
            )
            .all()
        )
        if not dry_run:
            for row in rows:
                row.status = "stale"
            self.session.commit()
        return {"count": len(rows), "ids": [str(row.id) for row in rows]}

    # ------------------------------------------------------------------ 实例层

    def _sweep_instances(self, *, dry_run: bool) -> dict[str, Any]:
        """连续探测失败的 MCP 实例置为 failed（候选池据此整体跳过）。

        只处理**平台级**（account_id 为空）实例；用户私有 MCP 只告警，
        避免自动禁用用户自己配置的资源。
        """
        rows = (
            self.session.query(McpProvider)
            .filter(McpProvider.consecutive_probe_failures >= MAX_PROBE_FAILURES)
            .all()
        )
        affected = []
        for row in rows:
            if str(row.sync_status or "") == "failed":
                continue
            if row.account_id is not None:
                self._audit(
                    action="tool_lifecycle.instance_warn",
                    tool_id=make_tool_id("mcp", str(row.id)),
                    before_data={"sync_status": row.sync_status},
                    after_data={
                        "consecutive_probe_failures": int(row.consecutive_probe_failures or 0),
                        "action": "warn_only_user_owned",
                    },
                    dry_run=dry_run,
                )
                continue
            affected.append(str(row.id))
            if dry_run:
                continue
            before = {
                "sync_status": row.sync_status,
                "sync_error": row.sync_error,
                "consecutive_probe_failures": int(row.consecutive_probe_failures or 0),
            }
            row.sync_status = "failed"
            row.sync_error = (
                f"连续探测失败 {int(row.consecutive_probe_failures or 0)} 次，已自动禁用"
            )
            self._audit(
                action="tool_lifecycle.instance_disabled",
                tool_id=make_tool_id("mcp", str(row.id)),
                before_data=before,
                after_data={"sync_status": "failed"},
                dry_run=dry_run,
            )
        if not dry_run:
            self.session.commit()
        return {"count": len(affected), "provider_ids": affected}

    # ------------------------------------------------------------------ 使用层

    def _sweep_usage_warn(self, *, dry_run: bool) -> dict[str, Any]:
        """30 天零调用：只告警（写审计），不下架。"""
        from internal.service.tool_usage_service import ToolUsageService

        if not self._usage_warmed_up():
            return {"count": 0, "skipped": "usage_data_not_warmed_up"}
        idle = ToolUsageService(self.session).idle_tool_ids(days=IDLE_WARN_DAYS, limit=200)
        for tool_id in idle:
            self._audit(
                action="tool_lifecycle.idle_warn",
                tool_id=tool_id,
                before_data={"idle_days": IDLE_WARN_DAYS},
                after_data={"action": "warn_only"},
                dry_run=dry_run,
            )
        return {"count": len(idle), "tool_ids": idle}

    def _sweep_usage_retire(self, *, dry_run: bool) -> dict[str, Any]:
        """90 天零调用：下架（仅系统级/平台级；用户私有资源只告警）。"""
        from internal.service.tool_usage_service import ToolUsageService

        if not self._usage_warmed_up():
            return {"count": 0, "skipped": "usage_data_not_warmed_up"}
        idle = ToolUsageService(self.session).idle_tool_ids(days=IDLE_RETIRE_DAYS, limit=100)
        retired, skipped = [], []
        for tool_id in idle:
            outcome = self._retire_tool(tool_id, dry_run=dry_run)
            if outcome == "retired":
                retired.append(tool_id)
            elif outcome:
                skipped.append({"tool_id": tool_id, "reason": outcome})
        if not dry_run:
            self.session.commit()
        return {"count": len(retired), "retired": retired, "skipped": skipped}

    def _sweep_success_rate(self, *, dry_run: bool) -> dict[str, Any]:
        """成功率过低：只标记并告警，交由管理员决定是否下架。"""
        if not self._usage_warmed_up():
            return {"count": 0, "skipped": "usage_data_not_warmed_up"}
        cutoff = _utcnow_naive().date() - timedelta(days=30)
        rows = (
            self.session.query(
                ToolUsageDaily.tool_id,
                ToolUsageDaily.call_count,
                ToolUsageDaily.success_count,
                ToolUsageDaily.failure_count,
            )
            .filter(ToolUsageDaily.stat_date >= cutoff)
            .all()
        )
        flagged = []
        for row in rows:
            sample = int(row.success_count or 0) + int(row.failure_count or 0)
            if sample < MIN_SUCCESS_SAMPLE:
                continue
            rate = int(row.success_count or 0) / sample
            if rate >= MIN_SUCCESS_RATE:
                continue
            flagged.append(str(row.tool_id))
            self._audit(
                action="tool_lifecycle.low_success_rate",
                tool_id=str(row.tool_id),
                before_data={"success_rate": round(rate, 4), "sample": sample},
                after_data={"action": "warn_only", "threshold": MIN_SUCCESS_RATE},
                dry_run=dry_run,
            )
        return {"count": len(flagged), "tool_ids": flagged}

    # ------------------------------------------------------------------ 内部

    def _usage_warmed_up(self) -> bool:
        """统计是否已积累足够观察期（否则不淘汰，避免刚上线就误杀）。"""
        earliest = (
            self.session.query(ToolUsageDaily.stat_date)
            .order_by(ToolUsageDaily.stat_date.asc())
            .first()
        )
        if earliest is None or earliest[0] is None:
            return False
        return earliest[0] <= (_utcnow_naive().date() - timedelta(days=USAGE_WARMUP_DAYS))

    def _retire_tool(self, tool_id: str, *, dry_run: bool) -> str | None:
        """按来源下架单个工具。返回 None=已下架，字符串=跳过原因。"""
        source_type, entity_id = parse_tool_id(tool_id)
        if source_type == "builtin":
            tool_name = tool_id.rsplit(":", 1)[-1]
            row = (
                self.session.query(BuiltinTool)
                .filter(BuiltinTool.name == tool_name)
                .first()
            )
            if row is None:
                return "not_found"
            if not row.enabled:
                return "already_disabled"
            if not dry_run:
                row.enabled = False
            self._audit(
                action="tool_lifecycle.retired",
                tool_id=tool_id,
                before_data={"enabled": True},
                after_data={"enabled": False, "reason": f"{IDLE_RETIRE_DAYS}d_no_call"},
                dry_run=dry_run,
            )
            return None

        if source_type == "skill":
            row = self.session.query(SkillPackage).filter(SkillPackage.id == _uuid_or_none(entity_id)).first()
            if row is None:
                return "not_found"
            if not row.enabled:
                return "already_disabled"
            if not dry_run:
                row.enabled = False
            self._audit(
                action="tool_lifecycle.retired",
                tool_id=tool_id,
                before_data={"enabled": True},
                after_data={"enabled": False, "reason": f"{IDLE_RETIRE_DAYS}d_no_call"},
                dry_run=dry_run,
            )
            return None

        if source_type == "mcp":
            provider_id, _, tool_name = entity_id.partition(":")
            provider = (
                self.session.query(McpProvider)
                .filter(McpProvider.id == _uuid_or_none(provider_id))
                .first()
            )
            if provider is None:
                return "not_found"
            if provider.account_id is not None:
                return "user_owned_skip"
            row = (
                self.session.query(McpTool)
                .filter(McpTool.provider_id == provider.id, McpTool.name == tool_name)
                .first()
            )
            if row is None:
                return "not_found"
            if not row.enabled:
                return "already_disabled"
            if not dry_run:
                row.enabled = False
            self._audit(
                action="tool_lifecycle.retired",
                tool_id=tool_id,
                before_data={"enabled": True},
                after_data={"enabled": False, "reason": f"{IDLE_RETIRE_DAYS}d_no_call"},
                dry_run=dry_run,
            )
            return None

        if source_type == "cli":
            provider_id, _, tool_name = entity_id.partition(":")
            provider = (
                self.session.query(CliProvider)
                .filter(CliProvider.id == _uuid_or_none(provider_id))
                .first()
            )
            if provider is None:
                return "not_found"
            if provider.account_id is not None:
                return "user_owned_skip"
            row = (
                self.session.query(CliTool)
                .filter(CliTool.provider_id == provider.id, CliTool.name == tool_name)
                .first()
            )
            if row is None:
                return "not_found"
            if not row.enabled:
                return "already_disabled"
            if not dry_run:
                row.enabled = False
            self._audit(
                action="tool_lifecycle.retired",
                tool_id=tool_id,
                before_data={"enabled": True},
                after_data={"enabled": False, "reason": f"{IDLE_RETIRE_DAYS}d_no_call"},
                dry_run=dry_run,
            )
            return None

        # api_tool / workflow / knowledge 属于用户配置的资源，不自动下架
        return f"source_type_not_auto_retired:{source_type}"

    def _audit(
        self,
        *,
        action: str,
        tool_id: str,
        before_data: dict,
        after_data: dict,
        dry_run: bool,
    ) -> None:
        if dry_run:
            return
        try:
            from internal.service.audit_log_service import AuditLogService

            AuditLogService().record(
                admin_user_id=None,
                action=action,
                resource_type="tool",
                resource_id=tool_id,
                before_data=before_data,
                after_data=after_data,
                actor_type="agent",
            )
        except Exception:
            logger.warning("tool lifecycle audit skipped action=%s", action, exc_info=True)


def _uuid_or_none(value: str):
    from uuid import UUID

    try:
        return UUID(str(value))
    except (ValueError, TypeError, AttributeError):
        return None
