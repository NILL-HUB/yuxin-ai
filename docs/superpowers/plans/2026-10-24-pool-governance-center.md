# 池治理中心收敛实施计划（2026-10-24）

> 状态：**已实施（2026-10-24）**。admin 的 Agent 池配置、工具池治理、子池定义三个入口已收敛为「池治理中心」，职责归一到三张事实表。

## 0. 落地结果

- 新入口：`/admin/pool-governance?tab=definitions|agents|tools`，`meta.anyPermissions = ['agent_pool:read', 'tool_governance:read']`；旧三个路由保留 redirect。
- 迁移 `o2b3c4d5e6f7`：删除 `agent_pool_config` 表与 `sub_pool_definition.default_enabled` 列，并清理 `tool_governance_policy.allowed_pools` 中已不存在的 Agent 池名。
- 后端：删除 `AdminAgentPoolService` / `AgentPoolService`（聚合）/ `AgentInventory` / 池配置 schema/model；`AgentCandidateCollector` 只读 `App.agent_metadata`。
- 工具治理：`allowed_pools` 校验启用中的 Agent 池；新建策略默认 `require_confirmation=true`；治理上下文注入 `agent_pool`（取自 `App.agent_metadata.primary_pool`）。
- 前端：新增 `PoolGovernanceView` / `AgentRoutingConfigView`；子池页与工具治理页支持 `embedded`；池下拉全部动态读取 `sub_pool_definition`；旧 `AgentPoolView` 与 `admin-agent-pool` 服务删除。
- 测试：前端新增 4 个 spec（聚合页 / Agent 路由 / 子池 / 工具策略），后端新增工具治理服务测试并重写 Agent 池集成测试；`npm run type-check` 与 i18n parity 通过。

## 1. 决策

1. **彻底归一（含表结构）**。
2. **删除 `agent_pool_config` 台账**：Agent 路由信息只保留在 `App.agent_metadata`。
3. **保留 `tool_governance_policy`**，但补齐确认开关、允许池校验，并明确当前 observe-only 语义。
4. **所有池下拉/允许池从 `sub_pool_definition` 读取**，删除硬编码池列表。

## 2. 目标信息架构

- 菜单：「池治理」分组下只保留一个 `池治理中心` → `/admin/pool-governance`。
- 路由：`/admin/pool-governance?tab=definitions|agents|tools`，`meta.anyPermissions = ['agent_pool:read', 'tool_governance:read']`。
- 旧路由 redirect：
  - `/admin/agent-pool` → `?tab=agents`
  - `/admin/sub-pool-definition` → `?tab=definitions`
  - `/admin/tool-governance` → `?tab=tools`
- 页面：页头 + `GovernanceModeBanner` + 三个权限感知页签。
  - 池定义：`sub_pool_definition`（Agent/Tool 池字典）
  - Agent 路由：`App.agent_metadata`（primary/secondary pool、risk、cost、priority、capabilities、task_types、enabled）
  - 工具策略：`tool_governance_policy`（enabled、risk、require_confirmation、allowed_pools）

## 3. 后端

- 新迁移 `o2b3c4d5e6f7_pool_governance_consolidation.py`（`down_revision = n1a2b3c4d5e6`）：
  - `DROP TABLE agent_pool_config`
  - `ALTER TABLE sub_pool_definition DROP COLUMN default_enabled`
- 删除 `AgentPoolConfig` 模型、`AdminAgentPoolService`、`admin_agent_pool_schema`、`/admin/agent-pool*` 路由、`agent_pool` 权限映射、`agent_pool_aggregate_service` 与 DI 绑定。
- 简化 `AgentCandidateCollector`：不再 join `agent_pool_config`，候选不再携带 `pool_config`；`AgentPolicyFilter` 同步移除。
- 删除 `sub_pool_definition.default_enabled` 的模型/schema/service/registry/UI 字段；`visible_to_user/default_capabilities/task_keywords` 保留（Agent 侧使用）。
- 工具治理：
  - `GovernanceModeResolver.build_governance_context(app_id)` 从 `App.agent_metadata.primary_pool` 注入 `agent_pool`，使 `allowed_pools` 在 block 模式下真正生效。
  - 新建策略 `require_confirmation` 默认 `True`（显式传 false 可关闭）。
  - `allowed_pools` 必须来自启用中的 Agent 池；空列表表示不限制。

## 4. 前端

- 新增 `PoolGovernanceView.vue`：页签 + query 同步 + 权限过滤 + 单一 `GovernanceModeBanner`。
- 新增 `AgentRoutingConfigView.vue`：基于 `listAdminApps` + `updateAdminAppMetadata`，编辑 App 的 Agent 路由字段；删除池配置 CRUD/健康检查。
- `ToolGovernanceView.vue`：支持 `embedded`，新增「需要人工确认」，`allowed_pools` 动态加载，显示 observe-only 提示。
- `sub-pool-definition/index.vue`：支持 `embedded`；Tool 类型隐藏无效字段；删除 `default_enabled`。
- 路由/菜单：支持 `anyPermissions`；旧路由 redirect；`ToolsView` 治理链接改到新页面。
- i18n：新增 `admin/poolGovernance.ts`（zh/en），清理失效的跨页链接与旧池文案。

## 5. 测试与验收

- 迁移图单 head；`verify_migration_upgrade.py` 通过。
- 后端：agent pool service/integration、admin routes、sub pool、tool governance、governance mode resolver。
- 前端：`PoolGovernanceView`、`AgentRoutingConfigView`、`ToolGovernanceView`、子池页、`AdminLayout`/`auth-guard` any-of、i18n parity。
- `npm run type-check`、`npm run build-only`。
- 冒烟：三 tab、旧路由 redirect、权限隔离、Agent metadata 保存、工具策略默认确认、observe-only 不改开关。

## 6. 文档

同步 `docs/prd/modules/01-agent-tool-pool.md`、`03-orchestration-infra.md`、`execution-roadmap.md` 与 `docs/README.md`；删除 `AgentPoolConfig`/`AgentInventory` 作为生产链路的描述。

## 7. 风险

- `agent_pool_config` 4 行描述数据删除不可恢复；downgrade 只重建空表。
- 新策略默认确认只影响新建项，历史 13 条不变。
- `anyPermissions` 是新守卫语义，必须补测试。
- 不自动修改 `ENABLE_POOL_GOVERNANCE_*` 开关，保持 observe-only。
