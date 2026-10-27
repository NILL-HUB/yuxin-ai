"""运行时工具策略解析：默认策略 + 管理端全局强制确认。

管理端在「工具治理」把某工具设为 require_confirmation=true 时，该工具进入
``ToolPolicy.high_risk_tool_names``，从而与内置高风险工具走同一条确认链路；
用户级「以后不再询问」授权无法越过它（ActionReviewService 规则 5.5）。
"""

from __future__ import annotations

import logging

logger = logging.getLogger(__name__)


def resolve_tool_policy(db=None):
    """返回带管理端强制确认项的 ToolPolicy；任何异常都退回默认策略。"""
    from internal.core.agent.entities.tool_policy_entity import ToolPolicy

    base = ToolPolicy()
    if db is None:
        return base
    try:
        from internal.model.tool_governance_entity import ToolGovernancePolicy

        rows = (
            db.session.query(ToolGovernancePolicy.tool_id)
            .filter(
                ToolGovernancePolicy.enabled.is_(True),
                ToolGovernancePolicy.require_confirmation.is_(True),
            )
            .all()
        )
        forced = [str(row[0]) for row in rows if row[0]]
    except Exception:
        logger.warning("加载管理端强制确认策略失败，使用默认工具策略", exc_info=True)
        return base

    if not forced:
        return base
    return ToolPolicy(
        high_risk_tool_names=tuple(
            dict.fromkeys((*base.high_risk_tool_names, *forced))
        )
    )
