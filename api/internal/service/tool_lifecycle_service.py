"""工具生命周期淘汰（目录 / 实例 / 使用三层，单一权威入口）。

替代品缺失的历史问题：workflow 的「30 天无调用则删除」只写在文档里，代码中
没有任何自动淘汰；`_retire_stale_agents` 只覆盖自进化平台 App。工具池因此只增不减。

阈值全部来自 admin `global_control_config.tool_lifecycle`（2026-11-07 收编），
本节无本地常量副本；读取失败时由 `DEFAULT_CONFIGS` 兜底。

三条铁律：
1. **先有数据再淘汰**：`tool_usage_daily` 未积累满 `usage_warmup_days` 时，只告警不下架；
2. **软删除优先**：先 `enabled=False`，不物理删除；用户私有资源只告警不自动下架；
3. **可解释 + 可恢复**：每次动作写 `audit_log` 并带 before 快照，管理员可回滚。
"""

import logging
from datetime import UTC, datetime, timedelta
from typing import Any

from internal.extension.database_extension import db
from internal.lib.tool_identity import make_tool_id
from internal.model import (
    AuditLog,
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

# 生命周期动作在 audit_log 中的 action 集合（供 admin 记录查询复用）
LIFECYCLE_AUDIT_ACTIONS = (
    "tool_lifecycle.instance_warn",
    "tool_lifecycle.instance_disabled",
    "tool_lifecycle.idle_warn",
    "tool_lifecycle.low_success_rate",
    "tool_lifecycle.retired",
    "tool_lifecycle.sweep_summary",
)


def _utcnow_naive() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


class ToolLifecycleService:
    def __init__(self, session=None):
        self.session = session or db.session

    # ------------------------------------------------------------------ 总入口

    def settings(self) -> dict:
        """读取 admin 阈值（单一事实源：global_control_config.tool_lifecycle）。"""
        try:
            from internal.service.global_control_config_service import (
                GlobalControlConfigService,
            )

            return GlobalControlConfigService.get_tool_lifecycle()
        except Exception:
            logger.warning("tool_lifecycle 配置读取失败，使用内置默认", exc_info=True)
            from internal.service.global_control_config_service import DEFAULT_CONFIGS

            return dict(DEFAULT_CONFIGS["tool_lifecycle"])

    def sweep(self, *, dry_run: bool | None = None) -> dict[str, Any]:
        """执行一轮三层淘汰扫描。

        `dry_run=None` 时取 admin 配置的 `sweep_dry_run`；显式传参优先（供手动页使用）。
        """
        cfg = self.settings()
        effective_dry_run = bool(cfg.get("sweep_dry_run", False)) if dry_run is None else bool(dry_run)
        if not bool(cfg.get("enabled", True)) and not effective_dry_run:
            return {"skipped": "disabled_by_admin", "dry_run": effective_dry_run}

        result = {
            "catalog_stale": self._sweep_catalog(cfg, dry_run=effective_dry_run),
            "instances_disabled": self._sweep_instances(cfg, dry_run=effective_dry_run),
            "usage_warned": self._sweep_usage_warn(cfg, dry_run=effective_dry_run),
            "usage_retired": self._sweep_usage_retire(cfg, dry_run=effective_dry_run),
            "success_rate_flagged": self._sweep_success_rate(cfg, dry_run=effective_dry_run),
            "dry_run": effective_dry_run,
        }
        self._audit(
            action="tool_lifecycle.sweep_summary",
            tool_id="",
            before_data={},
            after_data={
                "dry_run": effective_dry_run,
                "catalog_stale": result["catalog_stale"].get("count", 0),
                "instances_disabled": result["instances_disabled"].get("count", 0),
                "usage_warned": result["usage_warned"].get("count", 0),
                "usage_retired": result["usage_retired"].get("count", 0),
                "success_rate_flagged": result["success_rate_flagged"].get("count", 0),
            },
            dry_run=effective_dry_run,
        )
        logger.info("tool lifecycle sweep: %s", result)
        return result

    # ------------------------------------------------------------------ 目录层

    def _sweep_catalog(self, cfg: dict, *, dry_run: bool) -> dict[str, Any]:
        cutoff = _utcnow_naive() - timedelta(days=int(cfg["catalog_stale_days"]))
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

    def _sweep_instances(self, cfg: dict, *, dry_run: bool) -> dict[str, Any]:
        """连续探测失败的 MCP 实例置为 failed（候选池据此整体跳过）。

        只处理**平台级**（account_id 为空）实例；用户私有 MCP 只告警，
        避免自动禁用用户自己配置的资源。
        """
        threshold = int(cfg["max_probe_failures"])
        rows = (
            self.session.query(McpProvider)
            .filter(McpProvider.consecutive_probe_failures >= threshold)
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

    def _sweep_usage_warn(self, cfg: dict, *, dry_run: bool) -> dict[str, Any]:
        """零调用告警（默认 30 天）：只写审计，不下架。"""
        from internal.service.tool_usage_service import ToolUsageService

        if not self._usage_warmed_up(cfg):
            return {"count": 0, "skipped": "usage_data_not_warmed_up"}
        idle_days = int(cfg["idle_warn_days"])
        idle = ToolUsageService(self.session).idle_tool_ids(days=idle_days, limit=200)
        for tool_id in idle:
            self._audit(
                action="tool_lifecycle.idle_warn",
                tool_id=tool_id,
                before_data={"idle_days": idle_days},
                after_data={"action": "warn_only"},
                dry_run=dry_run,
            )
        return {"count": len(idle), "tool_ids": idle}

    def _sweep_usage_retire(self, cfg: dict, *, dry_run: bool) -> dict[str, Any]:
        """零调用下架（默认 90 天）：仅系统级/平台级；用户私有资源只告警。"""
        from internal.service.tool_usage_service import ToolUsageService

        if not self._usage_warmed_up(cfg):
            return {"count": 0, "skipped": "usage_data_not_warmed_up"}
        idle = ToolUsageService(self.session).idle_tool_ids(
            days=int(cfg["idle_retire_days"]), limit=100
        )
        retired, skipped = [], []
        for tool_id in idle:
            outcome = self._retire_tool(tool_id, cfg, dry_run=dry_run)
            if outcome == "retired":
                retired.append(tool_id)
            elif outcome:
                skipped.append({"tool_id": tool_id, "reason": outcome})
        if not dry_run:
            self.session.commit()
        return {"count": len(retired), "retired": retired, "skipped": skipped}

    def _sweep_success_rate(self, cfg: dict, *, dry_run: bool) -> dict[str, Any]:
        """成功率过低：只标记并告警，交由管理员决定是否下架。"""
        if not self._usage_warmed_up(cfg):
            return {"count": 0, "skipped": "usage_data_not_warmed_up"}
        min_sample = int(cfg["min_success_sample"])
        min_rate = float(cfg["min_success_rate"])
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
            if sample < min_sample:
                continue
            rate = int(row.success_count or 0) / sample
            if rate >= min_rate:
                continue
            flagged.append(str(row.tool_id))
            self._audit(
                action="tool_lifecycle.low_success_rate",
                tool_id=str(row.tool_id),
                before_data={"success_rate": round(rate, 4), "sample": sample},
                after_data={"action": "warn_only", "threshold": min_rate},
                dry_run=dry_run,
            )
        return {"count": len(flagged), "tool_ids": flagged}

    # ------------------------------------------------------------------ 内部

    def _usage_warmed_up(self, cfg: dict) -> bool:
        """统计是否已积累足够观察期（否则不淘汰，避免刚上线就误杀）。"""
        earliest = (
            self.session.query(ToolUsageDaily.stat_date)
            .order_by(ToolUsageDaily.stat_date.asc())
            .first()
        )
        if earliest is None or earliest[0] is None:
            return False
        warmup = int(cfg["usage_warmup_days"])
        return earliest[0] <= (_utcnow_naive().date() - timedelta(days=warmup))

    def _retire_tool(self, tool_id: str, cfg: dict, *, dry_run: bool) -> str | None:
        """按来源下架单个工具。返回 None=已下架，字符串=跳过原因。"""
        source_type, entity_id = parse_tool_id(tool_id)
        idle_days = int(cfg["idle_retire_days"])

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
                after_data={"enabled": False, "reason": f"{idle_days}d_no_call"},
                dry_run=dry_run,
            )
            return "retired"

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
                after_data={"enabled": False, "reason": f"{idle_days}d_no_call"},
                dry_run=dry_run,
            )
            return "retired"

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
                after_data={"enabled": False, "reason": f"{idle_days}d_no_call"},
                dry_run=dry_run,
            )
            return "retired"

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
                after_data={"enabled": False, "reason": f"{idle_days}d_no_call"},
                dry_run=dry_run,
            )
            return "retired"

        # api_tool / workflow / knowledge 属于用户配置的资源，不自动下架
        return f"source_type_not_auto_retired:{source_type}"

    # ------------------------------------------------------------------ 记录查询

    def list_records(
        self,
        *,
        current_page: int = 1,
        page_size: int = 20,
        action: str = "",
        tool_id: str = "",
    ) -> dict[str, Any]:
        """淘汰记录（读 audit_log，供 admin 生命周期页签展示）。"""
        current_page = max(int(current_page or 1), 1)
        page_size = max(min(int(page_size or 20), 100), 1)
        query = self.session.query(AuditLog).filter(
            AuditLog.action.in_(LIFECYCLE_AUDIT_ACTIONS)
        )
        if action:
            query = query.filter(AuditLog.action == action)
        if tool_id:
            query = query.filter(AuditLog.resource_id.ilike(f"%{tool_id}%"))
        total = query.count()
        rows = (
            query.order_by(AuditLog.created_at.desc())
            .offset((current_page - 1) * page_size)
            .limit(page_size)
            .all()
        )
        return {
            "list": [
                {
                    "id": str(row.id),
                    "action": row.action,
                    "tool_id": row.resource_id or "",
                    "before": row.before_data or {},
                    "after": row.after_data or {},
                    "created_at": int(row.created_at.replace(tzinfo=UTC).timestamp())
                    if row.created_at
                    else None,
                }
                for row in rows
            ],
            "paginator": {
                "total_record": total,
                "total_page": (total + page_size - 1) // page_size if total else 0,
                "current_page": current_page,
                "page_size": page_size,
            },
        }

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
