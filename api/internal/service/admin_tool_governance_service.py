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


RISK_LEVELS = list(RISK_LEVEL_VALUES)
SOURCE_TYPES = ["api_tool", "mcp", "skill", "cli", "builtin", "knowledge", "workflow", "agent_binding"]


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

    def create_policy(self, payload: dict) -> dict:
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
        )
        self.session.add(policy)
        self.session.commit()
        return self._serialize_policy(policy)

    def update_policy(self, policy_id: UUID, payload: dict) -> dict:
        policy = self._get_policy_or_raise(policy_id)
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
        policy.updated_at = self._now()
        self.session.commit()
        return self._serialize_policy(policy)

    def delete_policy(self, policy_id: UUID) -> None:
        policy = self._get_policy_or_raise(policy_id)
        self.session.delete(policy)
        self.session.commit()

    def set_enabled(self, policy_id: UUID, enabled: bool) -> dict:
        policy = self._get_policy_or_raise(policy_id)
        policy.enabled = bool(enabled)
        policy.updated_at = self._now()
        self.session.commit()
        return self._serialize_policy(policy)

    def batch_update_risk(self, policy_ids: list[UUID], risk_level: str) -> dict:
        if not policy_ids:
            return {"updated": 0, "risk_level": risk_level}
        updated = (
            self.session.query(ToolGovernancePolicy)
            .filter(ToolGovernancePolicy.id.in_(policy_ids))
            .update(
                {ToolGovernancePolicy.risk_level: risk_level, ToolGovernancePolicy.updated_at: self._now()},
                synchronize_session=False,
            )
        )
        self.session.commit()
        return {"updated": int(updated), "risk_level": risk_level}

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
            "description": policy.description or "",
            "created_at": self._timestamp(policy.created_at),
            "updated_at": self._timestamp(policy.updated_at),
        }
