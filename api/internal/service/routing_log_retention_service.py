from dataclasses import dataclass
from uuid import UUID

from injector import inject

from internal.service.global_control_config_service import GlobalControlConfigService
from pkg.sqlalchemy import SQLAlchemy
from .base_service import BaseService


DEFAULT_ROUTING_LOG_RETENTION_DAYS = 30
MIN_RETENTION_DAYS = 1
MAX_RETENTION_DAYS = 3650
ROUTING_LOG_CONFIG_SECTION = "routing_log"


@inject
@dataclass
class RoutingLogRetentionService(BaseService):
    """路由日志留存/脱敏配置（单一权威：global_control_config.routing_log）。

    历史实现把留存天数写进 orchestration_feature_flag.fallback_behavior，且全仓没有
    清理任务读取它——配置永远不生效。2026-10-24 起统一走全局控制配置：
    - RoutingLogService 写入时读取本配置执行脱敏；
    - routing_log_tasks.cleanup_expired_routing_logs 按 retention_days 清理。
    """

    db: SQLAlchemy

    def get_settings(self) -> dict:
        return GlobalControlConfigService.get_routing_log()

    def get_retention_days(self) -> int:
        days = self.get_settings().get("retention_days")
        try:
            return int(days)
        except (TypeError, ValueError):
            return DEFAULT_ROUTING_LOG_RETENTION_DAYS

    def set_retention_days(self, days: int, admin_user_id: UUID | None = None) -> int:
        normalized = self._normalize_days(days)
        GlobalControlConfigService().update_config(
            ROUTING_LOG_CONFIG_SECTION,
            {"retention_days": normalized},
        )
        return normalized

    def set_settings(
        self,
        *,
        retention_days: int,
        redaction_enabled: bool,
        admin_user_id: UUID | None = None,
    ) -> dict:
        normalized = self._normalize_days(retention_days)
        GlobalControlConfigService().update_config(
            ROUTING_LOG_CONFIG_SECTION,
            {
                "retention_days": normalized,
                "redaction_enabled": bool(redaction_enabled),
            },
        )
        return self.get_settings()

    def describe(self) -> dict:
        settings = self.get_settings()
        return {
            "retention_days": int(settings.get("retention_days") or DEFAULT_ROUTING_LOG_RETENTION_DAYS),
            "redaction_enabled": bool(settings.get("redaction_enabled")),
            "default_retention_days": DEFAULT_ROUTING_LOG_RETENTION_DAYS,
            "min_retention_days": MIN_RETENTION_DAYS,
            "max_retention_days": MAX_RETENTION_DAYS,
            "code": ROUTING_LOG_CONFIG_SECTION,
        }

    @staticmethod
    def _normalize_days(days) -> int:
        try:
            normalized = int(days)
        except (TypeError, ValueError):
            raise ValueError("retention_days 必须是整数")
        if normalized < MIN_RETENTION_DAYS or normalized > MAX_RETENTION_DAYS:
            raise ValueError(
                f"retention_days 必须在 {MIN_RETENTION_DAYS}-{MAX_RETENTION_DAYS} 之间"
            )
        return normalized
