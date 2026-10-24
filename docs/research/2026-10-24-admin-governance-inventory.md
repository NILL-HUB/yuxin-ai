# Admin 治理面完整盘点与收敛方案（2026-10-24）

> 状态：**审计快照，非权威**。结论来自代码检索 + 本机数据库实测（2026-10-24）。
>
> **执行结果（2026-10-24）**：本文点名的 4 处「配了不生效」已全部处置——成本策略页与 `cost_policy` 删除、工具治理审计死表删除并指向 `audit_log`、工具治理 3 个未消费字段删除、Agent 池路由字段收敛到 `App.agent_metadata`；执行细节见 [`2026-10-24-dead-wiring-and-unconsumed-cleanup.md`](../superpowers/plans/2026-10-24-dead-wiring-and-unconsumed-cleanup.md)。
> **后续归一（2026-10-24）**：三个池治理入口已合并为 `/admin/pool-governance` 三页签；`agent_pool_config` 表与 `sub_pool_definition.default_enabled` 已由迁移 `o2b3c4d5e6f7` 删除，工具策略 `allowed_pools` 改为校验启用中的 Agent 池。本文第 3 节的字段清单是**归一前快照**，现状以 [01-agent-tool-pool.md](../prd/modules/01-agent-tool-pool.md) 为准。
> 当前系统定位：暂不与外部平台/外部 Agent 交互，只使用 admin 配置的 Agent、应用、工具，最多调用可信第三方 API；`execute_code` 的免确认策略不在本次讨论范围。

---

## 0. 结论摘要

1. **治理入口过多**：admin 有 **10 个一级菜单分组、45 个菜单入口**；其中池治理 7 个、编排控制 1 个、系统配置 7 个、可观测 5 个、计费运营 3 个。用户需要同时理解 5 套概念才能配好一条策略。
2. **真正“配了但不生效”的有 4 处**：
   - `成本策略` 页面写 `cost_policy` 表，运行时 `CostPolicyService` 是硬编码，完全不读表；
   - 工具治理的「调用审计」页签读 `tool_invocation_audit` 表（0 行、无写入），真实调用审计在 `audit_log`（1,392 行）；
   - 工具治理的 `visibility`、`max_invocations_per_request`、`cooldown_seconds` 无任何运行时读取；
   - Agent 池页的 `enabled`、`health_status`、`cost_level` 等字段不参与路由/过滤。
3. **同一个“工具风险/确认”被 5 层实现**：静态 `ToolPolicy`、`tool_governance_policy`、`ToolInventoryService` 默认风险、`ActionReviewService` 后果授权、`SmartApprovalPolicyService` 免确认。不同层作用于不同入口，admin 看到的“工具治理”并不是全局治理。
4. **Agent 授权选择器严重超卖**：可下放权限 **85 个**，但真正有执行板块动作的只有 **5 个权限码**（`builtin_tool:read/update`、`schedule_task:read/create/delete`），**80 个权限授了也不会执行**。
5. **编排开关里有大量历史/回退项**：17 个开关中，6 个只在 Conductor 关闭时生效，3 个池治理开关只作用于 AppRuntimeService（不影响小钰），3 个是认证开关，1 个是分销开关；真正全局生效的路由开关只有 4 个。
6. **数据漂移**：`public_ai_feature_config` 现有 35 个功能，但代码内置清单只有 13 个；22 个功能不在 `_BUILTIN_FEATURES`，全新部署不会自动补齐。4 个 App 的 `agent_metadata` 仍用旧键 `pool`/`tier`，当前归一化会静默丢弃，全部回落到 `general/standard`。
7. **结论**：不建议现在把治理全交给 Agent 无人自动化。当前管理端 Agent 只有 2 个板块、5 个可执行权限，默认还是 `supervised` 草稿模式；先把治理面收敛成 3 个平面，再让 Agent 做“只读审计 + 变更建议”，最后才开放低风险自动执行。

---

## 1. 审计口径与数据快照

### 1.1 规模

| 项 | 数量 |
|---|---:|
| 用户账号 | 92 |
| 未删除会话 | 549 |
| 近 30 天活跃会话 | 231 |
| 应用（App） | 11 |
| 公开应用 | 6 |
| fork 应用 | 5 |
| 管理端 Agent | 2 |
| 有授权权限的 Agent | 1（运维 Agent，5 项） |
| 子池定义 | 10（agent 5 + tool 5） |
| Agent 池配置 | 4 |
| 模型池模型 | 25（22 active） |
| 模型供应商 | 14 |
| 公共 AI 功能配置 | 35（全部 enabled） |
| 工具治理策略 | 13 |
| 路由日志 | 731 |
| 工具调用审计（audit_log） | 1,392 |
| 路由质量反馈 | 0 |
| 优化建议 | 1 |
| 策略变更草稿 | 1（applied） |

### 1.2 实测数据库关键事实

- `cost_policy`：0 行。
- `tool_invocation_audit`：0 行；`audit_log` 中 `action='tool_invocation'` 有 1,392 行。
- `tool_governance_policy`：13 条；12 条 low/no-confirm；1 条 `execute_code` medium/no-confirm。
- `admin_agent`：2 个；运维 Agent 有 5 项权限，运营 Agent 为空。
- `agent_pool_config`：4 条；`app.agent_metadata` 非空的应用也是 4 个。
- `builtin_tool`：`browser_action`、`computer_action` 各有 2 条重复行。
- `public_ai_feature_config`：35 个 key；代码 `_BUILTIN_FEATURES` 只有 13 个。

---

## 2. Admin 现有治理地图

### 2.1 菜单分组

| 分组 | 入口数 | 页面 |
|---|---:|---|
| 总览 | 1 | 仪表盘 |
| RBAC 管理 | 3 | 管理员 / 角色 / 用户 |
| 资源编排 | 8 | 应用 / 工作流 / 系统知识库 / 工具 / MCP / CLI / Skills / 定时任务 |
| 资源运营 | 5 | 应用 / 工作流 / 工具 / Skills / MCP 商店 |
| 池治理 | 7 | Agent 池 / 管理端 Agent / 工具治理 / 子池定义 / 模型供应商 / 模型 / 公共 AI 配置 |
| 可观测 | 5 | 路由日志 / 路由质量 / 优化建议 / 审计日志 / 回收站 |
| 编排控制 | 1 | 功能开关 |
| 系统配置 | 7 | 存储 / 沙箱 / 支付 / 邮件 / 短信 / 推送 / 全局控制配置 |
| 计费运营 | 3 | 套餐 / 计费 / 成本统计 / 成本策略 |
| 商务运营 | 3 | 订单 / 退款 / 提现 |

### 2.2 后端治理表 / 配置

| 治理面 | 载体 | 运行时读取点 | 结论 |
|---|---|---|---|
| 权限 | `role_permission` / `admin_user_role` | 全局 RBAC 门禁 | 生效，保留 |
| 管理端 Agent 授权 | `admin_agent.granted_permissions` | `compute_effective_permissions` + 板块工具 | 生效，但可执行权限极少 |
| Agent 自动化档位 | `admin_agent.automation_policy` | `BoardToolExecutor.requires_draft` | 生效，写操作默认草稿 |
| Agent 预算 | `admin_agent.budget_config` | `AdminAgentBudget` | 生效 |
| 应用 Agent 元数据 | `app.agent_metadata` | `AgentCandidateCollector` / `AgentPolicyFilter` / `AgentRanker` | 生效 |
| Agent 池配置 | `agent_pool_config` | 只被序列化携带，不参与过滤 | **大部分字段失效** |
| 子池定义 | `sub_pool_definition` | `AgentSubPoolRegistry` / `ToolSubPoolRegistry` | 生效 |
| 工具治理策略 | `tool_governance_policy` | `RuntimeToolGovernanceGate`（App 入口）+ `SmartApprovalPolicyService`（确认） | **部分生效，字段有死项** |
| 工具可用性 | `builtin_tool.enabled` | `BuiltinProviderManager` | 生效，影响小钰工具装配 |
| 静态工具红线 | `ToolPolicy` 代码常量 | `FunctionCallAgent` / `ActionReviewService` | 生效，但 admin 不可见 |
| 后果授权 | `account_setting.grant_*` | `ActionReviewService` | 生效，但只在用户侧审批页 |
| 工具审批记录 | `tool_confirmation` | 确认/等待/审计 | 生效 |
| 工具调用审计 | `audit_log` | 审计日志页 | 生效；`tool_invocation_audit` 是死表 |
| 编排开关 | `orchestration_feature_flag` | Conductor/Orchestrator/GovernanceModeResolver | 生效，但大量历史/回退项 |
| 全局控制配置 | `global_control_config` | 各运行时服务 | 13 个 section 均有读取点 |
| 公共 AI 功能绑定 | `public_ai_feature_config` | `LanguageModelService.get_feature_model` | 生效，但 22 个 key 不在内置清单 |
| 模型池 / 供应商 | `model_pool_config` / `model_provider_config` | 模型网关/路由 | 生效 |
| 成本策略 | `cost_policy` | 仅 admin CRUD + release check | **运行时不读，页面失效** |
| 路由质量 | `routing_quality_feedback` / `routing_optimization_suggestion` | 质量页/建议页 | 生效，数据极少 |
| 策略草稿 | `policy_change_draft` | 建议应用 / Agent 草稿 | 生效 |

---

## 3. P0：配了但不生效 / 误导性治理

### 3.1 成本策略页面是“空转”

- 页面：`/admin/cost-strategy`（`CostStrategyView.vue`）
- 表：`cost_policy`（当前 0 行）
- 运行时：`CostPolicyService` 完全硬编码：
  - `budget_level=low → tier 1`
  - `complexity=complex → tier 3`
  - `medium → tier 2`
  - 其他 → tier 1
- 唯一读取 `cost_policy` 的地方是 `orchestration_release_check_service`（发布前检查），不是模型路由/计费。
- **影响**：管理员在成本策略页配置的 `billing_mode`、`max_cost_per_request`、`upgrade_threshold` 不会影响真实路由与花费。
- **建议**：二选一：
  1. 下线页面 + 表（推荐，先标记 legacy 一版再删）；
  2. 让 `CostPolicyService` 真正读取该表，并把 `ModelsView` 的计价字段收敛到同一处。
  - 不要继续保留“看起来能配、实际不生效”的页面。

### 3.2 工具治理的「调用审计」页签读死表

- 页面：`/admin/tool-governance` → 调用审计
- 读取：`ToolInvocationAudit`（`tool_invocation_audit`，0 行）
- 真实数据：`audit_log` 中 `action='tool_invocation'` 1,392 行；`ToolInvocationAuditService.persist()` 实际写的是 `audit_log`。
- **影响**：管理员进去永远看不到调用记录，误以为“没有工具调用”。
- **建议**：把页签数据源切到 `audit_log`（按 `action='tool_invocation'` + 时间/工具过滤），删除 `tool_invocation_audit` 表；不要保留第二套审计写入。

### 3.3 工具治理字段死项

`tool_governance_policy` 中：

| 字段 | 运行时读取 | 结论 |
|---|---|---|
| `risk_level` | `RuntimeToolGovernanceGate`（仅 AppRuntimeService：Web/OpenAPI/WeChat） | 只影响 App 入口，不影响小钰 |
| `enabled` | 同上 | 只影响 App 入口 |
| `require_confirmation` | `SmartApprovalPolicyService` | 影响所有 Agent 路径的免确认 |
| `allowed_pools` | `RuntimeToolGovernanceGate` → `allowed_agent_pools` | 只影响 App 入口 |
| `visibility` | **无**（仅 admin CRUD/统计） | **死字段** |
| `max_invocations_per_request` | **无** | **死字段** |
| `cooldown_seconds` | **无** | **死字段** |

- **影响**：admin 在“工具治理”里设置 `visibility=tenant`、限次、冷却，运行时完全不看；而 `risk_level` 也不会改变小钰的工具风险/可用性（小钰工具池来自 `builtin_tool.enabled` + `ToolInventoryService` 默认风险 + 静态 `ToolPolicy`）。
- **建议**：先删除/隐藏 `visibility`、`max_invocations_per_request`、`cooldown_seconds`；如果确实需要限次/冷却，在唯一的工具执行入口实现后再恢复字段。工具治理页明确标注“仅 App 运行时生效”，或把 App 运行时治理独立成小节。

### 3.4 Agent 池页大部分字段不参与路由

`agent_pool_config`：

| 字段 | 运行时读取 | 结论 |
|---|---|---|
| `enabled` | 只出现在序列化候选里；`AgentPolicyFilter` 用的是 `app.agent_metadata.enabled` | **页面开关不影响路由** |
| `health_status` | 只序列化展示 | **不参与过滤** |
| `metadata.cost_level` | 不读取；实际过滤读 `app.agent_metadata.cost_level` | **页面成本档位不生效** |
| `metadata.capabilities/task_types` | 页面同时写进 `app.agent_metadata`，后者生效 | 部分生效（真正生效的是 App 元数据那份） |
| `metadata.require_code_review/max_concurrent` | 不读取 | **死字段** |

- **影响**：管理员在 Agent 池页点“启用/停用”、改健康状态、改成本档位，都可能不改变实际路由；只有 `primary_pool/risk_level/routing_priority/capabilities/task_types` 因写入 `app.agent_metadata` 而生效。
- **建议**：合并 Agent 池与 App Agent 元数据，只保留一套可编辑字段；`AgentPoolConfig` 若保留，只做部署/健康只读视图，并明确“不参与路由”。

### 3.5 Agent 授权 80 个权限“授了也不会执行”

- `ASSIGNABLE_PERMISSIONS`：85 个。
- `BOARD_ACTIONS`：6 个动作，覆盖 5 个权限码：
  - `builtin_tool:read` / `builtin_tool:update`
  - `schedule_task:read` / `schedule_task:create` / `schedule_task:delete`
- **80 个权限**（app/workflow/model/tool/mcp/user/order/payment/...）可被授权，但没有对应板块执行体；UI 虽标注“暂未接入执行”，仍占据选择器。
- **影响**：管理员以为授权后 Agent 能管理这些资源，实际不会发生；这是“治理面看起来很大”的主要来源。
- **建议**：短期只展示“可执行权限”；长期按需补只读板块（见 §6）。不要把 80 个未实现权限继续铺在授权选择器里。

---

## 4. P1：重复、碎片、命名误导

### 4.1 工具风险/确认的五层实现

| 层 | 位置 | 作用范围 | 问题 |
|---|---|---|---|
| 静态平台红线 | `ToolPolicy`（21 high / 6 always / 3 dangerous） | 所有 Agent | admin 不可见，无法解释为什么某工具被拦/被确认 |
| 工具治理策略 | `tool_governance_policy` | AppRuntimeService + SmartApproval | 与静态红线重叠；risk/visibility 不作用于小钰 |
| 工具池默认风险 | `ToolInventoryService` | 小钰工具候选 | 与治理策略的风险字段不同源 |
| 后果授权 | `ActionReviewService` + `account_setting.grant_*` | 所有 Agent | 管理员看不到用户侧授权状态；`write_local` 默认开启 |
| 智能审批 | `SmartApprovalPolicyService` | 所有 Agent | 读取 `require_confirmation=false`，可绕过确认卡 |

- **建议**：收敛为三层展示：
  1. **平台红线（只读）**：静态 `ToolPolicy`，明确“不可覆盖”；
  2. **工具策略（可编辑）**：只保留真正生效的字段（风险、确认、可用池），并标注作用域（App / 小钰）；
  3. **审批记录**：`tool_confirmation` + `audit_log`，不再有第二套审计表。
- 后果授权保留在用户侧审批页，admin 增加只读视图（可选），不要混进“工具治理”。

### 4.2 编排开关 17 个，真正全局的只有 4 个

当前 `orchestration_feature_flag` 17 行 = 14 编排 + 3 认证。

| 类别 | 开关 | 实际作用 |
|---|---|---|
| 全局路由 | `ENABLE_ORCHESTRATOR`、`ENABLE_CONDUCTOR`、`ENABLE_AUTO_DEEP_THINKING`、`ENABLE_ROUTING_LOGS` | 生效 |
| 旧编排回退 | `ENABLE_AGENT_METADATA_ROUTING`、`ENABLE_TOOL_POOL_RETRIEVAL`、`ENABLE_COST_MODEL_ROUTING`、`ENABLE_MODEL_ASSIGNMENT_POLICY`、`ENABLE_MULTI_AGENT_EXECUTION` | **仅 Conductor 关闭时生效** |
| 历史/半成品 | `ENABLE_RESULT_SYNTHESIZER` | 只控制 TaskPlanner 详细规划；结果合成未接线 |
| App 池治理 | `ENABLE_POOL_GOVERNANCE_OBSERVE_ONLY` / `BLOCK_SENSITIVE` / `BLOCK_ALL` | 只作用于 AppRuntimeService；不影响小钰 |
| 认证 | 3 个 `AUTH_*` | 不属于编排 |
| 分销 | `ENABLE_DISTRIBUTION` | 不属于编排 |

- **建议**：
  - `ENABLE_ORCHESTRATOR + ENABLE_CONDUCTOR` 合并成一个“路由引擎”选择（旧 Orchestrator / Conductor）。
  - 3 个池治理开关合并成一个“App 池治理模式”选择（关闭 / 观测 / 阻断敏感 / 全量阻断）。
  - 6 个旧编排/半成品开关收进“旧编排回退（仅 Conductor 关闭时生效）”折叠区，默认隐藏。
  - 3 个 `AUTH_*` 移到认证设置；`ENABLE_DISTRIBUTION` 移到分销/商务设置。
  - `ENABLE_RESULT_SYNTHESIZER` 改名为 `ENABLE_TASK_PLAN_DETAIL`，或直接删除。

### 4.3 模型治理四分五裂

| 页面 | 管什么 | 问题 |
|---|---|---|
| 模型供应商 | provider 元数据/凭证 | 正常 |
| 模型池 | 模型/价格/能力/Key | 正常 |
| 公共 AI 配置 | feature → 模型绑定/开关/billable | 正常，但 22 个 feature 不在代码内置清单 |
| 成本策略 | `cost_policy` | **运行时不读，空转** |

- **建议**：合并为「模型与路由」一个一级入口，页签：
  - 供应商
  - 模型池
  - 功能绑定
  - 路由引擎（Conductor/旧编排 + 回退开关）
  - 计价与成本（先删空转页面，或把 `CostPolicyService` 接线后再放出）

### 4.4 Agent 概念三套并存

- `/admin/agents`：管理端 Agent（`admin_agent`，有 RBAC 授权/自动化档位/预算）。
- `/admin/agent-pool`：应用 Agent 池（`app` + `agent_pool_config` + `agent_metadata`）。
- `/admin/sub-pool-definition`：子池名称/可见性。

- **建议**：改名并合并：
  - 「管理端 Agent」保留（治理执行者）；
  - 「Agent 与池」合并 Agent 池 + 子池定义 + App Agent 元数据；
  - 明确“管理端 Agent ≠ 应用 Agent”。

### 4.5 全局控制配置 13 个 section 混在一个页面

13 个 section 都有运行时读取，不是死配置，但混合了：
- 稳定性/降级：`runtime_fallback`、`model_key_pool`、`routing_confidence`
- 审批/续跑：`agent_checkpoint`、`approval_suspend_resume`
- 媒体/视觉：`media_fetch`、`image_request_policy`、`vision_fallback`
- 工具/上下文：`context_compression`、`tool_selector`、`model_routing`
- 运行限额：`runtime_limits`
- 启动维护：`skill_catalog_sync`

- **建议**：保留一个「系统运行参数」页，但按“稳定性 / 模型与工具 / 审批与续跑 / 系统维护”分组折叠；不要把 13 个 section 平铺成同级治理门。

---

## 5. P2：代码内隐藏门禁 / 未 admin 化

| 门禁 | 位置 | 现状 | 建议 |
|---|---|---|---|
| 静态工具红线 | `ToolPolicy`（21 high / 6 always / 3 dangerous） | 代码常量，admin 不可见 | 在治理中心加只读“平台红线”面板；明确不可覆盖 |
| 后果授权规则 | `ActionReviewService` 的前缀/显式映射 | 代码常量；用户只能开关后果 | 提供 admin 只读说明；不开放逐条编辑 |
| 工具默认风险 | `ToolInventoryService` 各来源默认 risk | 代码常量 | 在工具列表展示来源默认值，避免与治理策略混淆 |
| Agent 可下放白名单 | `ASSIGNABLE_RESOURCES` / `BANNED_PERMISSION_CODES` | 代码常量 | 在授权页展示“不可下放”原因 |
| 工具确认留存 | 7 天 pending / 30 天历史 | 代码常量 | 如需运营可调，收编 global config |
| 代码执行开关 | `ENABLE_CODE_EXECUTION_TOOL` | env-only；admin 只配沙箱后端 | 移到 admin 工具治理/沙箱页，或明确“部署级开关” |
| 池候选回退 | `RUNTIME_FALLBACK_ENABLE_POOL_CANDIDATES` | env-only | 收编 `runtime_fallback` section |
| 智能压缩 | `ENABLE_SMART_COMPRESSION` | 类常量 True，不可配 | 删除或收编 context_compression |
| 调试编排 | `ENABLE_ORCHESTRATOR_FOR_DEBUG` | 类常量 True，不是真开关 | 删除或改为 admin 调试开关 |
| 主动式策略 | `proactive_*` 用户设置 / 代码预算 | admin 只有统计，没有策略编辑 | 增加只读策略视图；如需全局策略，收编 admin |

---

## 6. 数据漂移与脏数据

1. **22 个 public AI feature 不在代码内置清单**：
   `app_auto_creation`、`assistant_agent_intro`、`code_assistant`、`conversation_summary`、`direct_answer`、`icon_image_generation`、`icon_prompt`、`intent_recognition`、`memory_compression`、`memory_conflict_detection`、`memory_consolidation`、`memory_digest`、`memory_entity_extraction`、`memory_explicit_detection`、`memory_policy_routing`、`memory_salience_scoring`、`memory_skill_emergence`、`memory_write_conflict_resolution`、`prompt_optimization`、`rerank_fallback`、`schema_assistant`、`tag_assignment`。
   当前 DB 有记录所以能配；全新部署 `ensure_builtin_features()` 不会补这 22 条，管理员会在新环境看不到/绑不了。
2. **4 个 App 的 `agent_metadata` 仍用旧键**：`{"pool": "...", "tier": "..."}`。`normalize_agent_metadata()` 只接受 `primary_pool` / `model_tier`，未知键被静默丢弃，实际全部回落到 `general/standard`。这会让池路由失真。
3. **`builtin_tool` 重复行**：`browser_action`、`computer_action` 各 2 条；虽然 manager 以 name 为 key 不会重复挂载，但管理页/统计会重复，且同步逻辑应查重。
4. **`tool_invocation_audit` 死表**、**`cost_policy` 空表**：见 P0。

---

## 7. 推荐目标架构：3 个治理平面 + 1 个自动化层

### 7.1 导航收敛

建议把治理相关入口收敛为 3 个一级入口（其余保持资源/系统/观测）：

1. **治理中心**（新）
   - 治理总览
   - 运行时策略（治理模式 / 工具策略 / 平台红线只读）
   - Agent 自动化（管理端 Agent / 档位 / 预算 / 可执行板块）
   - 审批与审计（tool_confirmation / action review / audit_log）
2. **模型与路由**（合并现有 4 页）
   - 供应商 / 模型池 / 功能绑定 / 路由引擎 / 计价与成本
3. **Agent 与池**（合并现有 3 页）
   - 子池定义 / Agent 成员与元数据 / 部署与健康（只读）

保留但移出治理分组：
- **系统运行参数**：global_control_config / sandbox / storage / mail / sms / push / payment / desktop。
- **观测**：routing logs / quality / suggestions / audit / recycle bin。
- **访问控制**：RBAC / admin users / customer users。

目标：菜单从 **10 组 45 项** 收敛到 **7 组 25 项左右**。

### 7.2 单一事实源

| 语义 | 唯一事实源 | 删除/停用的平行实现 |
|---|---|---|
| 工具是否可用 | `builtin_tool.enabled` | `tool_governance_policy.enabled`（仅 App 入口保留时需标注） |
| 工具是否需要确认 | 静态 `ToolPolicy` 红线 + `tool_governance_policy.require_confirmation` | 两套风险等级的重复展示 |
| 工具调用审计 | `audit_log(action='tool_invocation')` | `tool_invocation_audit` |
| Agent 路由字段 | `app.agent_metadata` | `agent_pool_config.metadata_` 路由字段 |
| 模型计价 | `model_pool_config` 价格字段 | `cost_policy`（除非接线） |
| 路由引擎 | 一个“引擎选择” | `ENABLE_ORCHESTRATOR` + `ENABLE_CONDUCTOR` 两个开关 |
| App 池治理模式 | 一个“模式选择” | 3 个 `ENABLE_POOL_GOVERNANCE_*` 独立开关 |
| 认证通道 | 认证设置页 | 编排开关页里的 3 个 `AUTH_*` |
| 分销开关 | 商务/分销设置 | 编排开关页里的 `ENABLE_DISTRIBUTION` |

### 7.3 内部可信模式预设

既然当前不与外部平台/Agent 交互，建议提供一个“内部可信模式”预设（**只隐藏/折叠、不删除能力、不自动改安全开关值**）。精确定义与逐门说明见 [实施计划](../superpowers/plans/2026-10-24-admin-governance-consolidation.md) §3：

- 路由引擎固定 Conductor；隐藏 6 个旧编排回退开关（切回旧引擎时自动展开）；
- App 池治理三阶段合并为一个模式选择，默认“观测”（没有对外 App 入口时可关闭）；
- `ENABLE_DISTRIBUTION` 移到商务设置、3 个 `AUTH_*` 移到认证设置；
- **不默认隐藏**公共 Agent 路由、外部 MCP/CLI——它们可能是 admin 配置的公共应用/可信 API 接入；只有确认未使用时才隐藏；
- 保留 RBAC、工具静态红线、审批、审计、预算；
- 保留 `execute_code` 当前策略（按用户要求不处理）；
- 所有“失效/未接线”字段隐藏或标灰，不展示为可配项。

---

## 8. Agent 无人自动化治理：当前能力与建议

### 8.1 当前能力

- 只有 2 个板块：`builtin_tool`（list/update_enabled/update_metadata）、`schedule_task`（list/create/delete）。
- 5 个可执行权限码；80 个可授权权限没有执行体。
- 默认 `automation_policy` 为空 → `supervised`；写操作生成 `policy_change_draft`，人工“应用”后才落库。
- 实际记录：
  - 运维 Agent 多次 `builtin_tool.list`；
  - 早期 `builtin_tool.update_enabled` 被拒（无权限）；
  - 授权后生成草稿停用 `url_shortener`，已 applied；
  - `schedule_task.list` 曾因无权限被拒。

**结论**：当前 Agent 不是“治理 Agent”，只是“内置工具/定时任务助手”；不能管理模型、路由开关、工具治理策略、RBAC、存储/沙箱。不能把治理全交给它。

### 8.2 推荐路线（与现有架构同源，不新建平行机制）

**阶段 A：只读治理审计 Agent（建议先做）**
- 新增只读板块动作：`tool_governance.read`、`model_pool.read`、`public_ai_feature.read`、`orchestration_flag.read`、`audit_log.read`、`routing_log.read`。
- Agent 只输出“体检报告/建议”，不改配置。
- 复用 `AdminAgentExecutionService` 的 read 动作（不产生草稿）。

**阶段 B：提案型治理 Agent**
- 写操作统一走现有 `policy_change_draft` / `agent_change_draft`，不直接改表。
- 支持：工具策略、模型绑定、功能开关、路由引擎/治理模式、低风险运行时参数。
- 人工在治理中心“应用/驳回”；保留 diff、影响范围、回滚策略。

**阶段 C：低风险自治**
- 仅白名单动作：启停低风险内置工具、创建/暂停定时任务、调整非关键运行参数。
- 强制预算（`budget_config`）、动作次数上限、dry-run、变更审计、单槽撤销。
- 永不交给 Agent：RBAC、管理员/用户账号、支付/退款/提现、模型 Key/供应商凭证、存储/沙箱凭证、不可逆删除、OS/浏览器/代码执行类工具。

**不建议**：直接给 Agent `autonomous` 全量治理权限。现有 80 个未实现权限 + 多层门禁会让“自动治理”变成“自动制造不可解释变更”。

---

## 9. 实施顺序（建议）

### 第 1 步：只做“去误导”（1–2 天，低风险）
- 成本策略页/表标记 legacy 或直接隐藏；
- 工具治理「调用审计」切到 `audit_log`；
- 隐藏 `visibility`、`max_invocations_per_request`、`cooldown_seconds`；
- Agent 授权选择器只显示可执行权限（5 个），其余折叠为“预留（未接入）”；
- Agent 池页隐藏/标注不生效字段（enabled、health、cost_level）；
- 编排开关页隐藏 6 个旧编排回退项，3 个 `AUTH_*` 移到认证设置，`ENABLE_DISTRIBUTION` 移到商务；
- 给平台红线加只读面板。

### 第 2 步：合并导航（3–5 天）
- 新建「治理中心」路由与页面骨架；
- 合并「模型与路由」「Agent 与池」；
- 旧路由保留 redirect，避免书签失效；
- 治理总览卡片：治理模式、待审批、denied、pending drafts、失效配置告警。

### 第 3 步：清理数据/代码（1 周）
- 修复 4 个 App 的 `agent_metadata` 旧键（迁移 `pool→primary_pool`、`tier→model_tier`）；
- `builtin_tool` 去重；
- 把 22 个 feature key 补进 `_BUILTIN_FEATURES` 或明确标为 legacy；
- 删除 `tool_invocation_audit` 表、`cost_policy` 表（或接线）；
- 删除死字段（工具治理 3 个、AgentPoolConfig 路由/成本字段）；
- 更新 `docs/README.md` 与模块文档。

### 第 4 步：Agent 只读审计（1 周）
- 增加只读治理板块；
- 输出日报/周报：异常配置、未使用策略、权限浪费、死数据；
- 不开放写操作。

### 第 5 步：提案型 Agent（后续）
- 接 `policy_change_draft`；
- 人工应用；
- 再评估是否开放低风险自治。

---

## 10. 验收标准

- 管理员能在**一个治理中心**回答：当前治理模式是什么、哪些工具需要确认、哪些 Agent 有权限、哪些配置没生效、有哪些待审批/草稿。
- 任何 admin 可编辑字段都能指出运行时读取点；指不出就隐藏/删除。
- Agent 授权选择器只出现“能执行”的权限，或明确标注“预留未接入”。
- 成本策略、工具审计、Agent 池字段不再出现“配了没用”。
- 全新部署能自动补齐全部 35 个 feature key（或明确 13 个为官方清单，其余为 legacy）。
- `app.agent_metadata` 不再出现旧键；`builtin_tool` 无重复行。
- Agent 自动化只做只读审计/草稿提案，除非逐项白名单批准。

---

## 11. 关键代码位置

- 权限与可下放：`api/internal/core/rbac.py`、`api/internal/core/admin_agent_authorization.py`
- Agent 板块动作：`api/internal/core/admin_agent_boards.py`、`api/internal/service/admin_agent_board_tools.py`
- 工具静态红线：`api/internal/core/agent/entities/tool_policy_entity.py`
- 工具治理：`api/internal/service/admin_tool_governance_service.py`、`api/internal/service/runtime_tool_governance_gate.py`、`api/internal/service/smart_approval_policy_service.py`
- 工具池：`api/internal/service/tool_inventory_service.py`、`api/internal/service/tool_selector_service.py`
- Agent 池：`api/internal/service/agent_pool_service.py`、`api/internal/service/admin_agent_pool_service.py`
- 路由开关：`api/internal/service/orchestration_feature_flag_service.py`、`api/internal/service/governance_mode_resolver.py`
- 全局配置：`api/internal/service/global_control_config_service.py`
- 公共 AI：`api/internal/service/public_ai_feature_service.py`
- 成本策略：`api/internal/service/cost_policy_service.py`、`api/internal/service/admin_model_pool_service.py`
- 行动审查：`api/internal/service/action_review_service.py`
- 前端治理页：`ui/src/views/admin/AgentPoolView.vue`、`ToolGovernanceView.vue`、`OrchestrationFlagsView.vue`、`GlobalControlConfigView.vue`、`CostStrategyView.vue`、`PublicAIFeatureConfigView.vue`、`sub-pool-definition/index.vue`
