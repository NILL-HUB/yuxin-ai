"""行动审查（B-7）：规则引擎第一道筛选 + 独立模型兜底。

用户只授权「后果」（读/本机写/对外发送/花钱/删除），不接触工具清单。
本服务是「要不要打断用户确认」的唯一权威：
    auto_allow     直接执行
    require_confirm 走现有 tool_confirmation
    deny           直接拒绝（平台红线）

判定顺序（严格）：
    1. 危险工具 → deny
    2. always_confirm（平台不可逆红线）→ require_confirm
    3. 后果无法判定 → require_confirm（fail-closed）
    4. 资金 → 永远 require_confirm（不受授权开关影响）
    5. 不可逆删除 → require_confirm（授权只覆盖可回滚删除）
    6. 管理员强制确认 → require_confirm；管理员显式免确认 → 跳过后果授权
    7. 用户未授权该后果 → require_confirm
    8. 对外发送 → 独立模型内容审查（仅 low 放行；失败按需确认）
    9. auto_allow

    **默认不再因为“没有管理员免确认策略”而弹卡**：工具风险名单只决定是否进入
    本审查；最终是否打断用户由后果授权 + 上面的硬红线决定。历史上第 7 条把
    “策略未命中”当确认，导致用户已授权本机写入，主题/代码/电脑操作等仍反复弹卡。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Optional

from injector import inject

from internal.model.account_setting import AccountSetting
from internal.model.agent_action import AgentActionReview
from internal.service.action_consequence import (
    CONSEQUENCE_DELETE,
    CONSEQUENCE_EXTERNAL,
    CONSEQUENCE_MONEY,
    CONSEQUENCE_READ,
    CONSEQUENCE_UNKNOWN,
    CONSEQUENCE_WRITE_LOCAL,
    CONSEQUENCE_LABELS,
    ConsequenceResolution,
    extract_content,
    resolve_consequence,
)
from internal.service.base_service import BaseService
from pkg.sqlalchemy import SQLAlchemy

logger = logging.getLogger(__name__)

ACTION_AUTO_ALLOW = "auto_allow"
ACTION_REQUIRE_CONFIRM = "require_confirm"
ACTION_DENY = "deny"

# consequence → account_setting 列
_GRANT_COLUMNS = {
    CONSEQUENCE_READ: "grant_read",
    CONSEQUENCE_WRITE_LOCAL: "grant_local_write",
    CONSEQUENCE_EXTERNAL: "grant_external_send",
    CONSEQUENCE_MONEY: "grant_spend_money",
    CONSEQUENCE_DELETE: "grant_delete",
}
_DEFAULT_GRANTS = {
    CONSEQUENCE_READ: True,
    CONSEQUENCE_WRITE_LOCAL: True,
    CONSEQUENCE_EXTERNAL: False,
    CONSEQUENCE_MONEY: False,
    CONSEQUENCE_DELETE: False,
}


@dataclass
class ActionReviewDecision:
    action: str
    consequence: str
    reason: str
    rule_hits: list[str] = field(default_factory=list)
    model_verdict: Optional[dict] = None
    # 用户批准后能否加入「本轮已授权」缓存：
    # 资金 / 不可逆删除必须每次重新确认（false），其余按轮次记忆（true）
    cacheable: bool = True
    # 是否允许用户「以后不再询问」的持久授权（勾选框是否出现）
    grantable: bool = True

    @property
    def allowed(self) -> bool:
        return self.action == ACTION_AUTO_ALLOW

    @property
    def denied(self) -> bool:
        return self.action == ACTION_DENY


@inject
@dataclass
class ActionReviewService(BaseService):
    db: SQLAlchemy

    # ------------------------------------------------------------------
    # 授权开关（用户唯一可见的授权面）
    # ------------------------------------------------------------------

    def get_grants(self, account_id) -> dict:
        row = self._get_setting_row(account_id)
        grants = {}
        for consequence, default in _DEFAULT_GRANTS.items():
            column = _GRANT_COLUMNS[consequence]
            value = getattr(row, column, None) if row is not None else None
            grants[consequence] = default if value is None else bool(value)
        # 资金类永远需要确认：开关只表达意愿，不改变执行策略
        grants["spend_money_locked"] = True
        return grants

    def set_grants(self, account_id, payload: dict) -> dict:
        updates = {}
        for consequence, column in _GRANT_COLUMNS.items():
            if consequence not in payload:
                continue
            value = payload.get(consequence)
            if not isinstance(value, bool):
                raise ValueError(f"{consequence} 必须是布尔值")
            updates[column] = value
        if updates:
            row = self._get_setting_row(account_id)
            if row is None:
                self.create(AccountSetting, account_id=account_id, **updates)
            else:
                self.update(row, **updates)
        return self.get_grants(account_id)

    def _get_setting_row(self, account_id):
        if not account_id:
            return None
        return (
            self.db.session.query(AccountSetting)
            .filter(AccountSetting.account_id == account_id)
            .first()
        )

    # ------------------------------------------------------------------
    # 审查入口
    # ------------------------------------------------------------------

    def review(
        self,
        account_id,
        tool_name: str,
        tool_input: Optional[dict[str, Any]] = None,
        *,
        conversation_id=None,
        user_query: str = "",
        tool_policy=None,
    ) -> ActionReviewDecision:
        """判定一个工具调用是否需要用户确认；始终写审计。"""
        resolved = resolve_consequence(tool_name, tool_input)
        decision = self._decide(
            account_id,
            tool_name,
            tool_input or {},
            resolved,
            user_query=user_query,
            tool_policy=tool_policy,
        )
        self._audit(account_id, conversation_id, tool_name, resolved, decision)
        return decision

    def is_grantable(self, tool_name: str) -> bool:
        """该工具是否允许用户「以后不再询问」的持久授权。

        不安全/不可逆/管理员强制确认的关卡一律不允许记住；其余允许。
        """
        from internal.core.agent.entities.tool_policy_entity import ToolPolicy

        policy = ToolPolicy()
        normalized = str(tool_name or "").strip()
        if not normalized:
            return False
        if policy.is_dangerous_tool(normalized):
            return False
        if policy.always_requires_confirmation(normalized):
            return False
        resolved = resolve_consequence(normalized, {})
        if resolved.consequence == CONSEQUENCE_MONEY:
            return False
        if resolved.consequence == CONSEQUENCE_DELETE and not resolved.reversible:
            return False
        if resolved.consequence == CONSEQUENCE_UNKNOWN:
            return False
        if self._admin_force_confirm(normalized):
            return False
        return True

    def _admin_force_confirm(self, tool_name: str) -> bool:
        """管理员在工具治理里强制要求确认（对普通工具也生效）。"""
        try:
            from internal.model.tool_governance_entity import ToolGovernancePolicy

            row = (
                self.db.session.query(ToolGovernancePolicy)
                .filter(
                    ToolGovernancePolicy.enabled.is_(True),
                    ToolGovernancePolicy.require_confirmation.is_(True),
                    (ToolGovernancePolicy.tool_id == tool_name)
                    | (ToolGovernancePolicy.tool_name == tool_name),
                )
                .first()
            )
            return row is not None
        except Exception:
            logger.warning("查询管理员强制确认策略失败，按强制确认处理", exc_info=True)
            return True

    def _has_user_grant(self, account_id, tool_name: str) -> bool:
        if not account_id:
            return False
        try:
            from internal.service.user_tool_grant_service import UserToolGrantService

            return UserToolGrantService(db=self.db).has_grant(account_id, tool_name)
        except Exception:
            logger.warning("查询用户工具授权失败，按未授权处理", exc_info=True)
            return False

    def _decide(
        self,
        account_id,
        tool_name: str,
        tool_input: dict[str, Any],
        resolved: ConsequenceResolution,
        *,
        user_query: str,
        tool_policy,
    ) -> ActionReviewDecision:
        from internal.core.agent.entities.tool_policy_entity import ToolPolicy

        policy = tool_policy or ToolPolicy()
        consequence = resolved.consequence
        hits: list[str] = [f"consequence:{consequence}", f"source:{resolved.source}"]

        # 1) 危险工具：平台红线，任何授权都不能放行
        if policy.is_dangerous_tool(tool_name):
            hits.append("rule:dangerous_tool")
            return ActionReviewDecision(
                ACTION_DENY, consequence, "该操作命中平台禁止项", hits
            )

        # 2) 平台不可逆红线：每次都确认，授权不能跳过
        if policy.always_requires_confirmation(tool_name):
            hits.append("rule:always_confirm")
            return ActionReviewDecision(
                ACTION_REQUIRE_CONFIRM,
                consequence,
                "这类操作需要你逐次确认（不可逆或影响较大）",
                hits,
                grantable=False,
            )

        # 3) 后果无法判定：fail-closed（不允许被「以后不再询问」记住）
        if consequence == CONSEQUENCE_UNKNOWN:
            hits.append("rule:unknown_consequence")
            return ActionReviewDecision(
                ACTION_REQUIRE_CONFIRM,
                consequence,
                "无法判断这次操作的后果，按需确认处理",
                hits,
                grantable=False,
            )

        # 4) 资金：永远确认（用户授权也不放开，且不进入轮内授权缓存）
        if consequence == CONSEQUENCE_MONEY:
            hits.append("rule:money_always_confirm")
            return ActionReviewDecision(
                ACTION_REQUIRE_CONFIRM,
                consequence,
                "涉及资金的操作必须由你确认",
                hits,
                cacheable=False,
                grantable=False,
            )

        # 5) 删除：授权只覆盖可回滚删除；不可逆删除每次都确认
        if consequence == CONSEQUENCE_DELETE and not resolved.reversible:
            hits.append("rule:irreversible_delete")
            return ActionReviewDecision(
                ACTION_REQUIRE_CONFIRM,
                consequence,
                "这次删除不可恢复，需要你确认",
                hits,
                cacheable=False,
                grantable=False,
            )

        # 5.5) 管理员全局强制确认：优先级高于用户授权（全局压过个人）
        if self._admin_force_confirm(tool_name):
            hits.append("rule:admin_force_confirm")
            return ActionReviewDecision(
                ACTION_REQUIRE_CONFIRM,
                consequence,
                "管理员要求这类操作必须逐次确认",
                hits,
                cacheable=False,
                grantable=False,
            )

        # 5.55) 高危容器命令（特权/宿主网络/挂载根目录等）：不能被「本机写入」
        # 后果授权或管理员免确认绕过。历史上这是 SmartApproval 的兜底；去掉
        # 「无策略即确认」后必须把这条红线显式前移，否则 execute_code 会漏放。
        command = self._extract_command_text(tool_input)
        if command and self._contains_dangerous_container_command(command):
            hits.append("rule:dangerous_container_command")
            return ActionReviewDecision(
                ACTION_REQUIRE_CONFIRM,
                consequence,
                "这次命令包含高危容器/宿主权限参数，必须由你确认",
                hits,
                cacheable=False,
                grantable=False,
            )

        # 5.6) 用户级工具授权（审批卡勾选 / 自然语言授权）：明确授权后直接放行。
        # 对外发送是例外：即使授权了工具，也要继续走独立内容审查（不能靠“以后
        # 不再询问”跳过外发内容的风险检查）。
        user_tool_grant = self._has_user_grant(account_id, tool_name)
        if user_tool_grant:
            hits.append("grant:user_tool")
            if consequence != CONSEQUENCE_EXTERNAL:
                return ActionReviewDecision(
                    ACTION_AUTO_ALLOW,
                    consequence,
                    "你已授权这类操作直接执行",
                    hits,
                )

        # 5.7) 管理员显式免确认（工具治理 require_confirmation=false）：
        # 这是**显式放行**，不是“没有策略就默认确认”。未配置策略时交给下面的
        # 后果授权决定——历史上把“未命中策略”当确认，导致用户已授权本机写入
        # 仍被主题切换/代码执行/电脑操作/磁盘整理等良性工具反复弹卡。
        admin_auto = self._admin_allows_auto(tool_name, tool_input)
        if admin_auto:
            hits.append("rule:admin_auto_allow")

        # 6) 用户授权（后果级）：工具级授权/管理员免确认已覆盖时不再拦截
        if not (user_tool_grant or admin_auto):
            grants = self.get_grants(account_id)
            if not grants.get(consequence, False):
                hits.append(f"grant:denied:{consequence}")
                label = CONSEQUENCE_LABELS.get(consequence, consequence)
                return ActionReviewDecision(
                    ACTION_REQUIRE_CONFIRM,
                    consequence,
                    f"你还没有授权「{label}」自动执行",
                    hits,
                )

        # 7) 对外发送：独立模型做内容审查，只接受 low（管理员免确认也要过这一关）
        if consequence == CONSEQUENCE_EXTERNAL:
            content = extract_content(tool_input)
            if content:
                verdict = self._review_content(
                    user_query=user_query, content=content, tool_name=tool_name
                )
                if verdict is None:
                    hits.append("model:unavailable")
                    return ActionReviewDecision(
                        ACTION_REQUIRE_CONFIRM,
                        consequence,
                        "内容审查暂时不可用，按需确认处理",
                        hits,
                    )
                verdict_payload = {
                    "risk": verdict.risk,
                    "categories": verdict.categories,
                    "reason": verdict.reason,
                }
                hits.append(f"model:risk:{verdict.risk}")
                if verdict.risk != "low":
                    return ActionReviewDecision(
                        ACTION_REQUIRE_CONFIRM,
                        consequence,
                        verdict.reason or "内容需要你确认后发送",
                        hits,
                        model_verdict=verdict_payload,
                    )
                return ActionReviewDecision(
                    ACTION_AUTO_ALLOW,
                    consequence,
                    "内容审查通过",
                    hits,
                    model_verdict=verdict_payload,
                )
            hits.append("model:no_content")

        # 9) 放行
        return ActionReviewDecision(
            ACTION_AUTO_ALLOW, consequence, "已获授权且规则通过", hits
        )

    @staticmethod
    def _extract_command_text(tool_input: dict[str, Any] | None) -> str:
        from internal.service.smart_approval_policy_service import (
            SmartApprovalPolicyService,
        )

        return SmartApprovalPolicyService.extract_command_text(tool_input)

    @staticmethod
    def _contains_dangerous_container_command(command: str) -> bool:
        from internal.service.smart_approval_policy_service import (
            SmartApprovalPolicyService,
        )

        return SmartApprovalPolicyService.contains_dangerous_container_command(command)

    def _admin_allows_auto(self, tool_name: str, tool_input: dict[str, Any]) -> bool:
        try:
            from internal.service.smart_approval_policy_service import (
                SmartApprovalPolicyService,
            )

            return SmartApprovalPolicyService(db=self.db).should_auto_approve(
                tool_name, tool_input=tool_input
            )
        except Exception:
            logger.warning("智能审批策略查询失败，按需确认处理", exc_info=True)
            return False

    def _review_content(self, *, user_query: str, content: str, tool_name: str):
        try:
            from internal.service.action_content_reviewer import ActionContentReviewer

            return ActionContentReviewer().review(
                user_query=user_query, content=content, tool_name=tool_name
            )
        except Exception:
            logger.warning("内容审查异常，按需确认处理", exc_info=True)
            return None

    def _audit(
        self,
        account_id,
        conversation_id,
        tool_name: str,
        resolved: ConsequenceResolution,
        decision: ActionReviewDecision,
    ) -> None:
        if not account_id:
            return
        try:
            from uuid import UUID

            def _uuid_or_none(value):
                try:
                    return UUID(str(value)) if value else None
                except (ValueError, TypeError):
                    return None

            self.create(
                AgentActionReview,
                account_id=account_id,
                conversation_id=_uuid_or_none(conversation_id),
                tool_name=str(tool_name or "")[:128],
                consequence=decision.consequence,
                outcome=decision.action,
                rule_reason=decision.reason,
                rule_hits=list(decision.rule_hits),
                model_verdict=decision.model_verdict,
            )
        except Exception:
            logger.warning("行动审查审计写入失败（不影响判定）", exc_info=True)
