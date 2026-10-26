"""管理端 Agent 服务：定义 CRUD + 授权校验（设计 §4、§5）。

边界说明：
- 本服务**只负责 Agent 的定义与授权**，不执行任何板块动作。
  执行链路的装配在 P1b 的 AdminAgentService（执行侧）。
- 权限校验在此处做"保存时"校验（§4.3 第二层）；
  "运行时"校验由每次请求实时重算 effective（第一/三层）。
"""
from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

from injector import inject

from internal.core.admin_agent_authorization import (
    ASSIGNABLE_PERMISSIONS,
    assert_grantable,
    compute_effective_permissions,
)
from internal.core.rbac import PERMISSION_BY_CODE
from internal.entity.admin_agent_entity import AdminAgentPrincipal, AutomationLevel
from internal.model.admin_agent import AdminAgent
from pkg.sqlalchemy import SQLAlchemy


def _is_valid_level(level) -> bool:
    """automation_policy 取值合法性判定。

    非法值直接丢弃 → 由 ``AdminAgentPrincipal.automation_level_for`` 兜底到
    SUPERVISED（fail closed）。这里不抛错：策略里的脏数据不应让整条执行链路
    不可用，但**绝不能**被当作"已配置"而放行。
    """
    try:
        AutomationLevel(level)
    except (ValueError, TypeError):
        return False
    return True


@inject
@dataclass
class AdminAgentService:
    db: SQLAlchemy

    # ---------- 授权（§4.3 展示即受限） ----------

    def list_assignable_permissions(self, *, admin_permissions) -> list[str]:
        """返回该管理员**实际可下放**的权限点（交集，不是全量目录）。

        设计 §4.3：API 只返回交集，UI 只渲染该列表——
        管理员看不到自己没有的权限点，无从选择。
        """
        return sorted(frozenset(admin_permissions) & ASSIGNABLE_PERMISSIONS)

    def list_assignable_permission_details(
        self, *, admin_permissions
    ) -> list[dict[str, str]]:
        """返回可下放权限点的**语义化明细**（与 ``list_assignable_permissions`` 同源）。

        单一事实源：名称/资源/动作全部取自 ``internal.core.rbac.PERMISSION_CATALOG``
        （经 ``PERMISSION_BY_CODE`` 索引），与 RBAC 角色管理页展示的是同一份目录，
        不另维护一份名称映射。作用是让 Agent 授权选择器能显示中文名并按 resource
        分组，而无需前端改调全量 ``/admin/permissions``（那会绕过安全交集）。
        """
        codes = self.list_assignable_permissions(admin_permissions=admin_permissions)
        details: list[dict[str, str]] = []
        for code in codes:
            spec = PERMISSION_BY_CODE.get(code)
            if spec is None:
                continue
            details.append(
                {
                    "code": spec.code,
                    "name": spec.name,
                    "resource": spec.resource,
                    "action": spec.action,
                    "description": spec.description,
                }
            )
        return details

    def get_principal(
        self,
        *,
        agent_id: UUID,
        admin_user_id: UUID,
        admin_permissions,
    ) -> AdminAgentPrincipal | None:
        """组装执行身份 ``AdminAgentPrincipal``（设计 §4.1 运行时层）。

        每次请求实时重算三重交集，**不依赖任何静态快照**——管理员角色调整后
        Agent 能力立即随之收紧。

        Returns:
            principal；Agent 不存在时返回 ``None``。

        Raises:
            PermissionError: 非创建者调用，或 Agent 已停用。
        """
        agent = self.get_agent(agent_id=agent_id, admin_user_id=admin_user_id)
        if agent is None:
            return None
        if not bool(getattr(agent, "enabled", True)):
            raise PermissionError("该 Agent 已停用")

        effective = compute_effective_permissions(
            admin_permissions=admin_permissions,
            granted_permissions=list(agent.granted_permissions or []),
        )
        policy = {
            str(board): AutomationLevel(level)
            for board, level in (agent.automation_policy or {}).items()
            if _is_valid_level(level)
        }
        return AdminAgentPrincipal(
            admin_user_id=admin_user_id,
            agent_id=agent.id,
            agent_name=agent.name or "",
            effective_permissions=effective,
            automation_policy=policy,
        )

    # ---------- Agent 定义 CRUD ----------

    def list_agents(self, *, admin_user_id: UUID) -> list[AdminAgent]:
        """仅返回**该管理员自己创建**的 Agent（设计 §2：仅创建者可用）。"""
        return (
            self.db.session.query(AdminAgent)
            .filter(AdminAgent.owner_admin_user_id == admin_user_id)
            .order_by(AdminAgent.created_at)
            .all()
        )

    def get_agent(self, *, agent_id: UUID, admin_user_id: UUID) -> AdminAgent | None:
        agent = (
            self.db.session.query(AdminAgent)
            .filter(AdminAgent.id == agent_id)
            .first()
        )
        if agent is None:
            return None
        if agent.owner_admin_user_id != admin_user_id:
            raise PermissionError("仅创建者可使用该 Agent")
        return agent

    def create_agent(
        self,
        *,
        admin_user_id: UUID,
        admin_permissions,
        name: str,
        description: str = "",
        prompt_key: str | None = None,
        granted_permissions=None,
        automation_policy=None,
        budget_config=None,
    ) -> AdminAgent:
        # 名称是 Agent 的唯一人工标识：空串/纯空白必须拒绝（路由把 ValueError 映射为 400）。
        name = self._normalize_agent_name(name)
        granted = list(granted_permissions or [])
        assert_grantable(requested=granted, admin_permissions=admin_permissions)
        policy = self._validate_policy(automation_policy)

        agent = AdminAgent(
            owner_admin_user_id=admin_user_id,
            name=name,
            description=description,
            prompt_key=prompt_key,
            granted_permissions=granted,
            automation_policy=policy,
            budget_config=self._validate_budget_config(budget_config),
            enabled=True,
        )
        with self.db.auto_commit():
            self.db.session.add(agent)
        return agent

    def update_agent(
        self,
        *,
        agent_id: UUID,
        admin_user_id: UUID,
        admin_permissions,
        name: str | None = None,
        description: str | None = None,
        prompt_key: str | None = None,
        granted_permissions=None,
        automation_policy=None,
        budget_config=None,
        enabled: bool | None = None,
    ) -> AdminAgent:
        agent = self.get_agent(agent_id=agent_id, admin_user_id=admin_user_id)
        if agent is None:
            raise LookupError("Agent 不存在")

        if granted_permissions is not None:
            granted = list(granted_permissions)
            assert_grantable(requested=granted, admin_permissions=admin_permissions)
            agent.granted_permissions = granted
        if automation_policy is not None:
            agent.automation_policy = self._validate_policy(automation_policy)
        if budget_config is not None:
            agent.budget_config = self._validate_budget_config(budget_config)
        if name is not None:
            agent.name = self._normalize_agent_name(name)
        if description is not None:
            agent.description = description
        if prompt_key is not None:
            agent.prompt_key = prompt_key
        if enabled is not None:
            agent.enabled = enabled

        with self.db.auto_commit():
            self.db.session.add(agent)
        return agent

    def delete_agent(self, *, agent_id: UUID, admin_user_id: UUID) -> None:
        agent = self.get_agent(agent_id=agent_id, admin_user_id=admin_user_id)
        if agent is None:
            raise LookupError("Agent 不存在")
        with self.db.auto_commit():
            self.db.session.delete(agent)

    # ---------- 权限回收（§4.4） ----------

    def prune_revoked_permissions(
        self,
        *,
        admin_user_id: UUID,
        admin_permissions,
    ) -> int:
        """管理员失权后，从其名下所有 Agent 中物理删除失效权限（设计 §4.4）。

        「失效」= 不在 ``admin_permissions`` 中，**或**已不在可下放白名单中。
        理由：不留"显示有、实际无效"的混乱状态，避免管理员困惑
        "为什么 Agent 不干活了"。

        代价（可接受）：管理员重新获得权限后需**手动重新下放**——更安全的取舍。

        Returns:
            被移除的 (agent, permission) 组合数。
        """
        allowed = frozenset(admin_permissions) & ASSIGNABLE_PERMISSIONS
        agents = (
            self.db.session.query(AdminAgent)
            .filter(AdminAgent.owner_admin_user_id == admin_user_id)
            .all()
        )
        removed = 0
        touched: list[AdminAgent] = []
        for agent in agents:
            current = list(agent.granted_permissions or [])
            kept = [code for code in current if code in allowed]
            if len(kept) != len(current):
                removed += len(current) - len(kept)
                agent.granted_permissions = kept
                touched.append(agent)
        if touched:
            with self.db.auto_commit():
                for agent in touched:
                    self.db.session.add(agent)
        return removed

    # ---------- 内部 ----------

    @staticmethod
    def _normalize_agent_name(name: str) -> str:
        """Agent 名称必填：去首尾空白后为空即拒绝（ValueError → 路由 400）。"""
        normalized = str(name or "").strip()
        if not normalized:
            raise ValueError("Agent 名称不能为空")
        return normalized

    @staticmethod
    def _validate_policy(policy) -> dict:
        """校验 automation_policy 取值合法（§5.1 三档）。

        非法取值必须**显式报错**而非静默降级——静默降级会让管理员
        以为自己配了 autonomous 而实际是 supervised（或反之）。
        """
        result: dict[str, str] = {}
        for board, level in (policy or {}).items():
            try:
                result[str(board)] = AutomationLevel(level).value
            except ValueError:
                raise ValueError(
                    f"非法自动化级别: {board}={level!r}，"
                    f"可选值 {[x.value for x in AutomationLevel]}"
                )
        return result

    @staticmethod
    def _validate_budget_config(budget_config) -> dict:
        """校验 budget_config 取值（§6.3：非负整数上限，空 = 不限制）。

        取值最终由 ``AdminAgentBudgetGate._limits`` 读取——它在读路径对非法值
        静默忽略。这里在**写路径**显式报错，避免管理员配了却不知为何不生效。
        """
        cfg = budget_config or {}
        result: dict[str, int] = {}
        for key in (
            "daily_executions",
            "monthly_executions",
            "daily_tokens",
            "monthly_tokens",
            "per_run_tokens",
        ):
            raw = cfg.get(key)
            if raw in (None, ""):
                continue
            try:
                value = int(raw)
            except (TypeError, ValueError):
                raise ValueError(
                    f"非法预算配置: {key}={raw!r}，必须为非负整数"
                )
            if value < 0:
                raise ValueError(
                    f"非法预算配置: {key}={raw!r}，必须为非负整数"
                )
            result[key] = value
        return result
