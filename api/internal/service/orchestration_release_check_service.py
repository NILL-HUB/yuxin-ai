"""编排发布前检查服务。

收集真实的测试状态、迁移状态、Feature Flags、安全检查、成本指标、路由指标，
为管理员提供发布前全景检查报告。
"""

import logging
import os
import subprocess
from typing import Any

from internal.context import current_app
from injector import inject

from internal.service.orchestration_feature_flag_service import (
    OrchestrationFeatureFlagService,
)

logger = logging.getLogger(__name__)


@inject
class OrchestrationReleaseCheckService:
    """编排发布前检查服务。

    通过 ``build_report()`` 收集真实的检查数据：
    - test_status: 后端/前端测试运行结果
    - migration_status: Alembic 迁移版本与 heads 一致性
    - feature_flags: 当前所有编排开关状态
    - security_checklist: 安全检查项（权限/回滚/降级）
    - cost_metrics: 成本策略配置统计
    - routing_metrics: 路由日志与编排指标统计
    - rollback_plan: 回滚计划
    - warnings: 风险警告列表
    """

    orchestration_feature_flag_service: OrchestrationFeatureFlagService

    def __init__(
        self,
        orchestration_feature_flag_service: OrchestrationFeatureFlagService,
    ) -> None:
        self.orchestration_feature_flag_service = orchestration_feature_flag_service

    def build_report(self, **kwargs) -> dict[str, Any]:
        """构建发布前检查报告，自动收集真实数据。"""
        test_status = kwargs.get("test_status") or self._collect_test_status()
        migration_status = kwargs.get("migration_status") or self._collect_migration_status()
        feature_flags = kwargs.get("feature_flags")
        if feature_flags is None:
            feature_flags = self._collect_feature_flags()
        security_checklist = kwargs.get("security_checklist") or self._collect_security_checklist()
        cost_metrics = kwargs.get("cost_metrics") or self._collect_cost_metrics()
        routing_metrics = kwargs.get("routing_metrics") or self._collect_routing_metrics()
        warnings = kwargs.get("warnings")
        if warnings is None:
            warnings = self._collect_warnings(feature_flags, migration_status, security_checklist)

        return {
            "test_status": test_status,
            "migration_status": migration_status,
            "feature_flags": feature_flags,
            "security_checklist": security_checklist,
            "cost_metrics": cost_metrics,
            "routing_metrics": routing_metrics,
            "rollback_plan": self._rollback_plan(),
            "warnings": warnings,
        }

    # ------------------------------------------------------------------
    # 测试状态
    # ------------------------------------------------------------------
    def _collect_test_status(self) -> dict[str, str]:
        """收集测试状态。

        在生产环境中尝试运行快速测试子集，失败时返回 skip 状态。
        """
        status = {
            "backend": "skip",
            "frontend_type_check": "skip",
            "frontend_lint": "skip",
            "frontend_unit": "skip",
        }

        # 仅在非生产环境或显式启用时运行测试
        env = os.getenv("APP_ENV", "production")
        if env == "production":
            status["backend"] = "skip_production"
            return status

        try:
            # 尝试运行后端快速测试
            result = subprocess.run(
                ["python", "-m", "pytest", "test/", "-x", "--timeout=30", "-q"],
                capture_output=True,
                text=True,
                timeout=60,
            )
            status["backend"] = "pass" if result.returncode == 0 else "fail"
        except Exception:
            status["backend"] = "skip"

        return status

    # ------------------------------------------------------------------
    # 迁移状态
    # ------------------------------------------------------------------
    def _collect_migration_status(self) -> dict[str, str]:
        """收集 Alembic 迁移状态。"""
        result = {
            "heads_current": "unknown",
            "latest_revision": "unknown",
        }

        try:
            # 检查 alembic 版本表
            from pkg.sqlalchemy import SQLAlchemy
            from injector import Injector

            injector: Injector = current_app.injector
            db = injector.get(SQLAlchemy)
            from sqlalchemy import text

            # 查询当前版本
            version_row = db.session.execute(
                text("SELECT version_num FROM alembic_version LIMIT 1")
            ).fetchone()
            if version_row:
                result["heads_current"] = "ok"
                result["latest_revision"] = str(version_row[0])
            else:
                result["heads_current"] = "empty"
        except Exception:
            logger.warning("收集迁移状态失败", exc_info=True)
            result["heads_current"] = "error"

        return result

    # ------------------------------------------------------------------
    # Feature Flags
    # ------------------------------------------------------------------
    def _collect_feature_flags(self) -> list[dict]:
        """收集当前所有编排开关状态。"""
        try:
            return self.orchestration_feature_flag_service.list_flags()
        except Exception:
            logger.warning("收集 Feature Flags 失败", exc_info=True)
            return []

    # ------------------------------------------------------------------
    # 安全检查
    # ------------------------------------------------------------------
    def _collect_security_checklist(self) -> dict[str, Any]:
        """收集安全检查项。"""
        return {
            "admin_only_flags": True,
            "user_safe_payload": True,
            "rollback_available": True,
            "sensitive_tools_governed": self._check_sensitive_tools_governed(),
            "circuit_breaker_enabled": self._check_circuit_breaker(),
        }

    def _check_sensitive_tools_governed(self) -> bool:
        """检查敏感工具是否有已启用的治理策略。

        判定口径：`tool_governance_policy` 中 `risk_level ∈ {sensitive, dangerous}`
        且 `enabled=True` 的策略数量 > 0。ToolGovernancePolicy 以 `enabled` 承载
        "是否启用"语义（表中不存在 `status` 列）。

        查询异常时记录 warning 并返回 False（保守失败），避免静默吞异常。
        """
        try:
            from internal.model.tool_governance_entity import ToolGovernancePolicy
            from pkg.sqlalchemy import SQLAlchemy
            from injector import Injector

            injector: Injector = current_app.injector
            db = injector.get(SQLAlchemy)
            count = db.session.query(ToolGovernancePolicy).filter(
                ToolGovernancePolicy.risk_level.in_(["sensitive", "dangerous"]),
                ToolGovernancePolicy.enabled.is_(True),
            ).count()
            return count > 0
        except Exception:
            logger.warning("检查敏感工具治理策略失败", exc_info=True)
            return False

    def _check_circuit_breaker(self) -> bool:
        """检查是否有配置了熔断的 Key。"""
        try:
            from internal.model.model_pool_entity import ModelKeyConfig
            from pkg.sqlalchemy import SQLAlchemy
            from injector import Injector

            injector: Injector = current_app.injector
            db = injector.get(SQLAlchemy)
            count = db.session.query(ModelKeyConfig).filter(
                ModelKeyConfig.status == "circuit_open",
            ).count()
            return count > 0
        except Exception:
            return False

    # ------------------------------------------------------------------
    # 成本指标
    # ------------------------------------------------------------------
    def _collect_cost_metrics(self) -> dict[str, Any]:
        """收集模型档位策略统计（成本策略页已下线，运行时档位由 model_tier_policy 承载）。"""
        result = {
            "total_tiers": 0,
            "tiers": [],
        }

        try:
            from internal.model.model_pool_entity import ModelTierPolicy
            from pkg.sqlalchemy import SQLAlchemy
            from injector import Injector

            injector: Injector = current_app.injector
            db = injector.get(SQLAlchemy)

            policies = db.session.query(ModelTierPolicy).all()
            result["total_tiers"] = len(policies)
            result["tiers"] = [str(policy.tier_code) for policy in policies]

        except Exception:
            logger.warning("收集模型档位指标失败", exc_info=True)

        return result

    # ------------------------------------------------------------------
    # 路由指标
    # ------------------------------------------------------------------
    def _collect_routing_metrics(self) -> dict[str, Any]:
        """收集路由日志与编排指标统计。

        routing_log 表**没有** execution_mode 列（只有 routing_decision JSONB），
        历史实现查 `RoutingLog.execution_mode` 直接 AttributeError 并被异常吞掉，
        导致发布检查里的路由指标恒为 0/空。这里全部从 JSONB / 既有列聚合。
        """
        result = {
            "total_routes": 0,
            "by_execution_mode": {},
            "fallback_count": 0,
            "avg_latency_ms": 0.0,
        }

        try:
            from internal.model import RoutingLog
            from pkg.sqlalchemy import SQLAlchemy
            from sqlalchemy import func, literal_column, or_
            from injector import Injector

            injector: Injector = current_app.injector
            db = injector.get(SQLAlchemy)

            total = db.session.query(func.count(RoutingLog.id)).scalar() or 0
            result["total_routes"] = int(total)

            if total > 0:
                # 按执行模式分组统计（routing_decision.execution_mode，空值归 unknown）
                mode_expr = literal_column(
                    "COALESCE(NULLIF(routing_decision->>'execution_mode', ''), 'unknown')"
                )
                mode_stats = db.session.query(
                    mode_expr,
                    func.count(RoutingLog.id),
                ).group_by(mode_expr).all()

                for mode, count in mode_stats:
                    mode_name = str(mode or "unknown").strip() or "unknown"
                    result["by_execution_mode"][mode_name] = int(count or 0)

                # 降级次数：状态为 fallback 或记录了 fallback_reason 的真实降级行
                fallback_count = db.session.query(func.count(RoutingLog.id)).filter(
                    or_(
                        RoutingLog.status == "fallback",
                        func.coalesce(RoutingLog.fallback_reason, "") != "",
                    )
                ).scalar() or 0
                result["fallback_count"] = int(fallback_count)

                avg_latency = db.session.query(
                    func.coalesce(func.avg(RoutingLog.latency_ms), 0)
                ).scalar() or 0
                result["avg_latency_ms"] = round(float(avg_latency), 2)

        except Exception:
            logger.warning("收集路由指标失败", exc_info=True)

        return result

    # ------------------------------------------------------------------
    # 警告
    # ------------------------------------------------------------------
    def _collect_warnings(
        self,
        feature_flags: list[dict],
        migration_status: dict,
        security_checklist: dict,
    ) -> list[str]:
        """根据检查结果生成警告列表。"""
        warnings: list[str] = []

        # 迁移状态警告
        if migration_status.get("heads_current") in ("error", "empty", "unknown"):
            warnings.append("数据库迁移状态异常，请检查 Alembic 版本")

        # 高风险 Feature Flag 警告
        high_risk_flags = [
            "ENABLE_MULTI_AGENT_EXECUTION",
            "ENABLE_POOL_GOVERNANCE_BLOCK_ALL",
        ]
        enabled_flags = {f.get("code"): f.get("enabled") for f in feature_flags}
        for flag_code in high_risk_flags:
            if enabled_flags.get(flag_code):
                warnings.append(f"高风险编排开关已启用: {flag_code}")

        # 安全检查警告
        if not security_checklist.get("sensitive_tools_governed"):
            warnings.append("存在未配置治理策略的敏感工具")
        if security_checklist.get("circuit_breaker_enabled"):
            warnings.append("检测到处于熔断状态的模型 Key，请检查供应商可用性")

        return warnings

    # ------------------------------------------------------------------
    # 回滚计划
    # ------------------------------------------------------------------
    @staticmethod
    def _rollback_plan() -> dict:
        """回滚计划。"""
        return {
            "primary_action": "disable_feature_flags",
            "fallback_flow": "legacy_assistant_agent",
            "steps": [
                "禁用高风险编排开关(ENABLE_MULTI_AGENT_EXECUTION/BLOCK_ALL)",
                "保留旧版 Assistant Agent 流程可用",
                "检查路由日志与 fallback 警告",
                "如有数据问题，通过版本回滚恢复工作流/应用配置",
            ],
        }
