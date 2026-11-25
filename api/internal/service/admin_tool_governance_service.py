import logging
import math
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import func

from internal.exception import NotFoundException
from internal.entity.tool_inventory_entity import RISK_LEVEL_VALUES
from internal.extension.database_extension import db
from internal.lib.helper import escape_like_pattern
from internal.model.sub_pool_definition import SubPoolDefinition
from internal.model.tool_governance_entity import ToolGovernancePolicy


logger = logging.getLogger(__name__)


RISK_LEVELS = list(RISK_LEVEL_VALUES)
SOURCE_TYPES = ["api_tool", "mcp", "skill", "cli", "builtin", "knowledge", "workflow", "agent_binding"]
EXECUTION_MODES = ["inline", "worker"]
TIMEOUT_KINDS = ["timed", "none"]
TIMEOUT_MS_MIN = 100
TIMEOUT_MS_MAX = 4 * 60 * 60 * 1000
MAX_CONCURRENCY = 64


def _normalize_contract_choice(value, allowed: list[str], field: str):
    """''/'inherit'/None → None（沿用默认）；非法值报可读错误。"""
    if value is None:
        return None
    text = str(value).strip().lower()
    if text in ("", "inherit", "default"):
        return None
    if text not in allowed:
        raise ValueError(f"{field} 只能是 {'/'.join(allowed)} 或空（沿用默认）")
    return text


def _normalize_contract_int(value, field: str, minimum: int, maximum: int):
    if value is None or value == "":
        return None
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise ValueError(f"{field} 必须是整数") from None
    if number < minimum or number > maximum:
        raise ValueError(f"{field} 必须在 {minimum}~{maximum} 之间")
    return number


class AdminToolGovernanceService:
    def __init__(self, session=None):
        self.session = session or db.session

    @staticmethod
    def _timestamp(value) -> int | None:
        if value is None:
            return None
        return int(value.replace(tzinfo=UTC).timestamp())

    @staticmethod
    def _now() -> datetime:
        return datetime.now(UTC).replace(tzinfo=None)

    @staticmethod
    def _parse_bool(value) -> bool | None:
        if value is None or value == "":
            return None
        if isinstance(value, bool):
            return value
        return str(value).strip().lower() in ("1", "true", "yes", "on")

    def _validate_allowed_pools(self, pools) -> list[str]:
        """允许池必须是当前启用中的 Agent 池；空列表表示不限制。"""
        if not pools:
            return []
        if not isinstance(pools, list):
            raise ValueError("allowed_pools 必须是字符串数组")
        normalized = []
        for item in pools:
            name = str(item or "").strip()
            if name and name not in normalized:
                normalized.append(name)
        if not normalized:
            return []
        valid = {
            row.name
            for row in self.session.query(SubPoolDefinition)
            .filter(
                SubPoolDefinition.pool_type == "agent",
                SubPoolDefinition.enabled.is_(True),
            )
            .all()
        }
        invalid = [name for name in normalized if name not in valid]
        if invalid:
            raise ValueError(
                f"allowed_pools 含未启用的 Agent 池: {', '.join(invalid)}"
            )
        return normalized

    def _contract_fields(self, payload: dict) -> dict:
        """解析执行契约字段（仅处理 payload 中出现的字段）。"""
        fields: dict = {}
        if "execution_mode" in payload:
            fields["execution_mode"] = _normalize_contract_choice(
                payload.get("execution_mode"), EXECUTION_MODES, "execution_mode"
            )
        if "timeout_kind" in payload:
            fields["timeout_kind"] = _normalize_contract_choice(
                payload.get("timeout_kind"), TIMEOUT_KINDS, "timeout_kind"
            )
        if "timeout_ms" in payload:
            fields["timeout_ms"] = _normalize_contract_int(
                payload.get("timeout_ms"), "timeout_ms", TIMEOUT_MS_MIN, TIMEOUT_MS_MAX
            )
        if "cancellation_supported" in payload:
            value = payload.get("cancellation_supported")
            if value is None or value == "":
                fields["cancellation_supported"] = None
            elif isinstance(value, bool):
                fields["cancellation_supported"] = value
            else:
                fields["cancellation_supported"] = self._parse_bool(value)
        if "max_concurrency" in payload:
            fields["max_concurrency"] = _normalize_contract_int(
                payload.get("max_concurrency"), "max_concurrency", 1, MAX_CONCURRENCY
            )
        if fields.get("timeout_kind") == "none":
            # 无超时工具的 timeout_ms 无意义：统一清空，避免后台显示不一致
            fields["timeout_ms"] = None
        return fields

    def _invalidate_runtime_cache(self) -> None:
        try:
            from internal.core.agent.tool_policy_overrides import (
                invalidate_tool_policy_overrides,
            )

            invalidate_tool_policy_overrides()
        except Exception:  # noqa: BLE001 - 缓存失效失败不影响保存
            logger.warning("工具执行契约缓存失效失败", exc_info=True)

    def list_policies(
        self,
        *,
        current_page: int = 1,
        page_size: int = 20,
        source_type: str = "",
        risk_level: str = "",
        enabled=None,
        keyword: str = "",
    ) -> dict:
        current_page = max(int(current_page or 1), 1)
        page_size = max(min(int(page_size or 20), 100), 1)
        query = self.session.query(ToolGovernancePolicy)
        if source_type:
            query = query.filter(ToolGovernancePolicy.source_type == source_type)
        if risk_level:
            query = query.filter(ToolGovernancePolicy.risk_level == risk_level)
        enabled_value = self._parse_bool(enabled)
        if enabled_value is not None:
            query = query.filter(ToolGovernancePolicy.enabled.is_(enabled_value))
        keyword = (keyword or "").strip()
        if keyword:
            like_value = f"%{escape_like_pattern(keyword)}%"
            query = query.filter(
                (ToolGovernancePolicy.tool_name.ilike(like_value))
                | (ToolGovernancePolicy.tool_id.ilike(like_value))
            )
        total = query.count()
        policies = (
            query.order_by(ToolGovernancePolicy.created_at.desc())
            .offset((current_page - 1) * page_size)
            .limit(page_size)
            .all()
        )
        return {
            "list": [self._serialize_policy(policy) for policy in policies],
            "paginator": {
                "total_record": total,
                "total_page": math.ceil(total / page_size) if total else 0,
                "current_page": current_page,
                "page_size": page_size,
            },
        }

    def get_policy(self, policy_id: UUID) -> dict:
        return self._serialize_policy(self._get_policy_or_raise(policy_id))

    def create_policy(self, payload: dict, *, admin_user_id=None) -> dict:
        require_confirmation = (
            bool(payload.get("require_confirmation"))
            if "require_confirmation" in payload
            else True
        )
        policy = ToolGovernancePolicy(
            tool_id=payload["tool_id"],
            tool_name=payload.get("tool_name") or payload["tool_id"],
            source_type=payload.get("source_type") or "builtin",
            provider_id=payload.get("provider_id"),
            risk_level=payload.get("risk_level") or "low",
            allowed_pools=self._validate_allowed_pools(payload.get("allowed_pools")),
            enabled=self._parse_bool(payload.get("enabled")) if payload.get("enabled") is not None else True,
            require_confirmation=require_confirmation,
            description=payload.get("description"),
            **self._contract_fields(payload),
        )
        self.session.add(policy)
        try:
            self.session.commit()
        except Exception as exc:
            # tool_id 唯一约束：重复建档要让管理员看到可读原因，而不是 500
            self.session.rollback()
            raise ValueError(f"tool_id 已存在治理策略：{payload['tool_id']}") from exc
        self._invalidate_runtime_cache()
        result = self._serialize_policy(policy)
        self._audit(
            action="tool_governance.create",
            policy_id=str(policy.id),
            before_data={},
            after_data=result,
            admin_user_id=admin_user_id,
        )
        return result

    def update_policy(self, policy_id: UUID, payload: dict, *, admin_user_id=None) -> dict:
        policy = self._get_policy_or_raise(policy_id)
        before = self._serialize_policy(policy)
        if "tool_id" in payload:
            policy.tool_id = payload["tool_id"]
        if "tool_name" in payload:
            policy.tool_name = payload["tool_name"] or policy.tool_id
        if "source_type" in payload:
            policy.source_type = payload["source_type"]
        if "provider_id" in payload:
            policy.provider_id = payload["provider_id"]
        if "risk_level" in payload:
            policy.risk_level = payload["risk_level"]
        if "allowed_pools" in payload:
            policy.allowed_pools = self._validate_allowed_pools(payload.get("allowed_pools"))
        if "enabled" in payload:
            policy.enabled = self._parse_bool(payload.get("enabled"))
        if "require_confirmation" in payload:
            policy.require_confirmation = bool(payload.get("require_confirmation"))
        if "description" in payload:
            policy.description = payload["description"]
        contract_fields = self._contract_fields(payload)
        for field, value in contract_fields.items():
            setattr(policy, field, value)
        policy.updated_at = self._now()
        try:
            self.session.commit()
        except Exception as exc:
            self.session.rollback()
            raise ValueError(f"tool_id 已存在治理策略：{policy.tool_id}") from exc
        self._invalidate_runtime_cache()
        result = self._serialize_policy(policy)
        self._audit(
            action="tool_governance.update",
            policy_id=str(policy.id),
            before_data=before,
            after_data=result,
            admin_user_id=admin_user_id,
        )
        return result

    def delete_policy(self, policy_id: UUID, *, admin_user_id=None) -> None:
        policy = self._get_policy_or_raise(policy_id)
        before = self._serialize_policy(policy)
        self.session.delete(policy)
        self.session.commit()
        self._invalidate_runtime_cache()
        self._audit(
            action="tool_governance.delete",
            policy_id=str(policy_id),
            before_data=before,
            after_data={"deleted": True},
            admin_user_id=admin_user_id,
        )

    def set_enabled(self, policy_id: UUID, enabled: bool, *, admin_user_id=None) -> dict:
        policy = self._get_policy_or_raise(policy_id)
        before = self._serialize_policy(policy)
        policy.enabled = bool(enabled)
        policy.updated_at = self._now()
        self.session.commit()
        result = self._serialize_policy(policy)
        self._audit(
            action="tool_governance.set_enabled",
            policy_id=str(policy.id),
            before_data=before,
            after_data=result,
            admin_user_id=admin_user_id,
        )
        return result

    def batch_update_risk(
        self,
        policy_ids: list[UUID],
        risk_level: str,
        *,
        admin_user_id=None,
    ) -> dict:
        if not policy_ids:
            return {"updated": 0, "risk_level": risk_level}
        before_rows = (
            self.session.query(ToolGovernancePolicy)
            .filter(ToolGovernancePolicy.id.in_(policy_ids))
            .all()
        )
        before = {str(row.id): row.risk_level for row in before_rows}
        updated = (
            self.session.query(ToolGovernancePolicy)
            .filter(ToolGovernancePolicy.id.in_(policy_ids))
            .update(
                {ToolGovernancePolicy.risk_level: risk_level, ToolGovernancePolicy.updated_at: self._now()},
                synchronize_session=False,
            )
        )
        self.session.commit()
        self._audit(
            action="tool_governance.batch_update_risk",
            policy_id=",".join(str(item) for item in policy_ids),
            before_data=before,
            after_data={"updated": int(updated), "risk_level": risk_level},
            admin_user_id=admin_user_id,
        )
        return {"updated": int(updated), "risk_level": risk_level}

    def _audit(
        self,
        *,
        action: str,
        policy_id: str,
        before_data: dict,
        after_data: dict,
        admin_user_id=None,
    ) -> None:
        """治理策略变更审计。

        此前工具治理的增删改是**审计空白**：自动审批/淘汰一旦接入，必须能回答
        「谁在什么时候把哪个工具的风险等级改成了什么」。
        """
        try:
            from internal.service.audit_log_service import AuditLogService

            AuditLogService().record(
                admin_user_id=admin_user_id,
                action=action,
                resource_type="tool_governance_policy",
                resource_id=policy_id,
                before_data=before_data,
                after_data=after_data,
            )
        except Exception:
            logger.warning("tool governance audit skipped action=%s", action, exc_info=True)

    def get_governance_stats(self) -> dict:
        total = self.session.query(func.count(ToolGovernancePolicy.id)).scalar() or 0
        enabled_total = (
            self.session.query(func.count(ToolGovernancePolicy.id))
            .filter(ToolGovernancePolicy.enabled.is_(True))
            .scalar()
            or 0
        )
        risk_rows = (
            self.session.query(ToolGovernancePolicy.risk_level, func.count(ToolGovernancePolicy.id))
            .group_by(ToolGovernancePolicy.risk_level)
            .all()
        )
        source_rows = (
            self.session.query(ToolGovernancePolicy.source_type, func.count(ToolGovernancePolicy.id))
            .group_by(ToolGovernancePolicy.source_type)
            .all()
        )
        risk_distribution = {level: 0 for level in RISK_LEVELS}
        for level, count in risk_rows:
            risk_distribution[level] = int(count)
        source_distribution = {source: 0 for source in SOURCE_TYPES}
        for source, count in source_rows:
            source_distribution[source] = int(count)
        return {
            "total": int(total),
            "enabled": int(enabled_total),
            "disabled": int(total) - int(enabled_total),
            "enabled_rate": round(int(enabled_total) / int(total), 4) if total else 0.0,
            "risk_distribution": risk_distribution,
            "source_distribution": source_distribution,
        }

    def _get_policy_or_raise(self, policy_id: UUID) -> ToolGovernancePolicy:
        policy = (
            self.session.query(ToolGovernancePolicy)
            .filter(ToolGovernancePolicy.id == policy_id)
            .one_or_none()
        )
        if policy is None:
            raise NotFoundException("工具治理策略不存在")
        return policy

    def _serialize_policy(self, policy: ToolGovernancePolicy) -> dict:
        return {
            "id": str(policy.id),
            "tool_id": policy.tool_id,
            "tool_name": policy.tool_name or "",
            "source_type": policy.source_type,
            "provider_id": policy.provider_id or "",
            "risk_level": policy.risk_level,
            "allowed_pools": list(policy.allowed_pools or []),
            "enabled": bool(policy.enabled),
            "require_confirmation": bool(policy.require_confirmation),
            "execution_mode": policy.execution_mode or "",
            "timeout_kind": policy.timeout_kind or "",
            "timeout_ms": int(policy.timeout_ms) if policy.timeout_ms is not None else None,
            "cancellation_supported": policy.cancellation_supported,
            "max_concurrency": (
                int(policy.max_concurrency) if policy.max_concurrency is not None else None
            ),
            "description": policy.description or "",
            "created_at": self._timestamp(policy.created_at),
            "updated_at": self._timestamp(policy.updated_at),
        }
