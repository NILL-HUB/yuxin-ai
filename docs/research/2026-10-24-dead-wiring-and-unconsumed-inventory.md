# 「看起来能用、实际未接线 / 未被消费」清查（2026-10-24）

> 状态：**审计快照（非权威）**。本文只代表 2026-10-24 的代码与数据库实测结果，不作为系统现状的权威依据；能力现状以 `docs/prd/product-vision.md`、`docs/prd/architecture-design.md` 与各模块文档为准。
>
> **执行结果（2026-10-24）**：本清单中的 P0 假面板/假开关、零调用服务/前端孤儿/半成品链路、`agent_metadata` 旧键与内置工具重复行迁移、7 张历史空表、`workflow.published_at`、路由日志留存+脱敏、审批洞察/MCP 探测/OpenAPI 导入、应用导入导出、路由策略变更预览/应用/回滚、死接线审计脚本均已落地；执行细节见 [`2026-10-24-dead-wiring-and-unconsumed-cleanup.md`](../superpowers/plans/2026-10-24-dead-wiring-and-unconsumed-cleanup.md)。
>
> 方法：全仓符号引用扫描（排除 `api/test/**` 与文档）、前端文件/导出函数引用扫描、admin 路由与前端路径比对、数据库 `count(*)` 实测、重点表读写路径追踪。所有结论均给出可复核证据；推测项单独标注。

## 0. 判定口径

本清查把「看起来能用、实际不可用」拆成六类，避免把不同问题混在一起：

| 类型 | 判定 | 处置方向 |
|---|---|---|
| **真死代码** | 全仓无生产调用方（前端无 import/渲染、后端无调用/动态注册），只剩测试或定义处 | 删除；先确认无字符串反射/配置映射/注册表引用 |
| **假面板 / 假开关** | 有前端页面、按钮或字段，能保存，但运行时没有任何读取点，或数据源永远为空 | 删除面板/字段，或补齐运行时读取 |
| **无入口能力** | 后端服务/路由完整可用，但前端、脚本、定时任务、其他后端都没有调用方 | 补入口（推荐用于有价值能力）或删除 |
| **半成品链路** | 前后端各写了一半：事件会发/状态会收、组件存在/入口不存在、服务存在/未接入主链路 | 要么补齐闭环，要么整链删除；禁止继续保留「看起来像完成」的碎片 |
| **只写不读 / 只读不写** | 表/字段/配置有写入无读取，或有读取无写入 | 补另一侧，或迁移清理；清理时注意「只增不删」型同步机制留下的孤儿行 |
| **合理保留** | 框架钩子、动态注册、仅运维 API、功能未启用但读写链完整 | 保留，并在文档中明确其入口与前置条件 |

另外两条判据：

- **空表 ≠ 死表**。`push_device`、`platform_draft`、`api_key`、`workflow_node_execution` 等表当前为 0 行，但代码读写链完整，属于「功能未使用」而非「未接线」，不在删除清单。
- **后台有路由 ≠ 用户可用**。`/admin/*` 路由可能只供运维/脚本调用；若没有任何调用方，也只是「隐藏能力」，不等于前端假按钮。两者分开列。

## 1. 结论摘要

| 类别 | 实测数量 | 代表 | 建议 |
|---|---:|---|---|
| 后端零生产调用模块 | 6 | `FallbackManager`、`CompletionAppService`、`PublicWorkflowService`、`RoutingObservabilityPayloadService`、`RepresentationRepulsion`、`BillingMetering` | 删除；`RoutingLogRedactionService` 建议接线而非删除 |
| 前端零引用文件 | 16 | 会员中心 5 个重复子组件、3 个只读组件、2 个旧 hook、`public-workflow.ts` 等 | 删除 |
| 假面板 / 假开关 | 6 组 | 成本策略页、工具治理审计页签、工具治理 3 个字段、工作流商店上架、Agent 池元数据、Studio 侧边栏 | 优先处理；删除或接线 |
| 无产品入口的后端能力 | 7 组 | 审批洞察、MCP 连通性探测、OpenAPI 导入、应用导入导出、路由策略变更预览/应用/回滚、路由日志留存 | 选择「接线」或「删除」 |
| 半成品链路 | 3 组 | 补全型应用、深度思考二阶段确认、工作流广场 | 推荐整链删除 |
| 历史表 / 重复数据 | 9 + 2 | 7 张旧知识库表、`tool_invocation_audit`、`cost_policy`；2 个重复内置工具 | 写迁移清理 |
| 数据级「存了但读不到」 | 1 组 | 4 个应用的 `agent_metadata` 仍是旧键 `pool`/`tier` | 迁移归一 |
| 配置注册缺口 | 22 | `public_ai_feature_config` 中 22 个运行时仍在读、但未进 `_BUILTIN_FEATURES` 的键 | 补注册，避免行被删后无法自愈 |

**最需要先处理的是「假面板」**：它们不会报错，也不会 404，只是让管理员以为配置生效了。其余零调用代码更多是维护成本与误导风险。

## 2. 后端零生产调用模块

引用统计口径：全仓 `*.py`，排除 `api/test/**` 与迁移；只算「定义处/DI 导出/测试」之外的引用。

| 符号 | 文件 | 生产引用 | 是否含独占能力 | 结论 |
|---|---|---|---:|---|
| `FallbackManager` | `api/internal/service/fallback_manager.py` | 0 | 无。同类降级由 `ModelGateway` / `ResolveEscalationPolicyService` / 编排回退覆盖 | **删除**；同步修正 `docs/prd/architecture-design.md` 中仍把它列为架构组件的表述 |
| `CompletionAppService` | `api/internal/service/completion_app_service.py` | 0 | 无。文件自述「后续任务会将其集成到对话调用链路」，从未集成 | **删除**（补全型应用见 §6.1） |
| `PublicWorkflowService` | `api/internal/service/public_workflow_service.py` | 0（仅 `service/__init__.py` 导出 + 测试） | 无。工作流广场页已下线 | **删除**，并删除 `__init__` 导出与测试 |
| `RoutingObservabilityPayloadService` | `api/internal/service/routing_observability_payload_service.py` | 0 | 无。可观测字段已由 `OrchestratorService._record_observability` + `RoutingLogService.finalize` 直接写入 | **删除** |
| `RepresentationRepulsion` | `api/internal/service/memory/representation_repulsion.py` | 0 | 有设计意图，但从未接入巩固任务，且会直接改写记忆向量，缺少评估与回滚 | **删除代码**；在记忆设计文档标注「愿景设计、未实现」 |
| `BillingMetering` | `api/internal/service/billing_metering_service.py` | 0 | 无。是 `BillingUsageAggregator` 的空子类 | **删除空子类**；`BillingUsageAggregator` 保留（生产在用） |
| `RoutingLogRedactionService` | `api/internal/service/routing_log_redaction_service.py` | 0 | 有：对路由日志 payload 的脱敏 | **建议接线**（见 §5.1），而不是删除 |
| `RoutingLogRetentionService` | `api/internal/service/routing_log_retention_service.py` | 仅 admin GET/POST 路由 | 有：留存天数配置 | 目前**只被自己读取**，从未执行清理；建议接线（§5.1）或整组删除 |

补充：

- `ToolInvocationAuditService` 名字容易误判。它是**生产在用**的，写入目标是 `audit_log`，不是 `tool_invocation_audit` 表；不要随死表一起删。
- `app/http/module.py` 的 DI 注册不等于调用方。上表已把「仅 DI 绑定/仅 `__init__` 导出」视为零生产引用。

## 3. 前端零引用 / 重复实现

扫描口径：`ui/src` 下非测试文件，检查 import、动态 import、PascalCase 与 kebab-case 模板引用；再人工排除路由懒加载、全局注册与动态组件。

| 文件 / 组 | 引用情况 | 说明 | 结论 |
|---|---|---|---|
| `ui/src/views/membership/components/{AutoRenewal,BalanceCard,ComputeCard,DistributionCenter,MyOrders}.vue` | 0 引用 | 5 个组件共约 1,787 行；`MembershipView.vue`（1,881 行）已内联实现相同区块，组件与内联实现是两套并行代码 | **删除**；保留 `MembershipView` 内联实现（后续可反向抽组件，但不要保留未引用副本） |
| `ui/src/components/AppTypeSelector.vue` | 仅测试 | 生产应用创建走 admin 弹窗，不选类型；`APP_TYPE_OPTIONS` 也只被该组件使用 | **删除**（与 §6.1 补全型应用一起处理） |
| `ui/src/components/DeepThinkingProposalCard.vue` | 仅测试 | 后端事件从未发出、组件从未渲染（§6.2） | **删除** |
| `ui/src/views/space/apps/components/AgentAppAbilityReadonly.vue` | 仅测试 | 版本对比/只读预览已改用其他组件 | **删除** |
| `ui/src/views/space/apps/components/ModelConfigReadonly.vue` | 仅测试 | 同上 | **删除** |
| `ui/src/views/space/apps/components/PresetPromptTextareaReadonly.vue` | 仅测试 | 同上 | **删除** |
| `ui/src/hooks/use-analysis.ts` | 0 引用 | 仅包装用户端 `getAppAnalysis`；admin 用 `useGetAdminAppAnalysis` | **删除** |
| `ui/src/hooks/use-platform.ts` | 0 引用 | 仅包装用户端微信配置；admin 用 `useGetAdminWechatConfig` / `useUpdateAdminWechatConfig` | **删除** |
| `ui/src/services/analysis.ts` | 仅被上述死 hook 引用 | 用户端接口无页面 | **删除**（若 `models/analysis` 仍被 admin 使用则保留类型） |
| `ui/src/services/platform.ts` | 仅被上述死 hook 引用 | 用户端接口无页面 | **删除**（`models/platform` 仍被 admin 使用） |
| `ui/src/services/public-workflow.ts` | 仅被 `use-workflow-detail-loader.ts` 的不可达预览分支引用 | 6 个函数中 5 个调用的 `/public/workflows*`、`/workflows/:id/share-to-square` 后端路由不存在（§6.3） | **删除** |
| `ui/src/views/space/workflows/use-workflow-detail-loader.ts` | 仅被 `AdminWorkflowDetailView` 调用，且 `isPreviewMode` 在该组件中恒为 false | 预览分支不可达；实际预览页 `store/workflows/PreviewView.vue` 走 `/admin/workflows/*` | **删除预览分支**，保留非预览加载路径或整体内联回 `AdminWorkflowDetailView` |
| `ui/src/components/AiMessage` 等聊天件 | 被 kebab-case / 动态组件引用 | 第一轮朴素扫描的误报 | **保留** |
| `ui/src/components/icons/IconHome.vue` | 无直接 import | 在 `ui/src/plugins/arco.ts` 注册为 Arco 图标 | **保留** |

### 3.1 零消费的前端 service 导出（低优先级清理）

以下导出在 `ui/src` 内无任何生产引用（排除测试）。多数是「后端接口存在、页面没做」，删除前先确认是否准备接 UI：

```text
admin-admin-users.ts        getAdminUser
admin-agent-pool.ts         getAgentPoolConfig
admin-apps.ts               generateAdminAppIconPreview
admin-customer-users.ts     getCustomerUser
admin-mcp.ts                probeAdminMcp
admin-model-pool.ts         updateModelKey
admin-model-providers.ts    getModelProvider
admin-roles.ts              getRole
admin-routing-quality-suggestion.ts  listPolicyChanges / rollbackPolicyChange
admin-routing-quality.ts    listAdminRoutingQualityFeedback
admin-storage.ts            listStorageConfigs
admin-system-knowledge.ts   getSystemKnowledge
admin-tool-governance.ts    getToolPolicy
ai.ts                       openapiSchemaAssistantChat
app.ts                      deleteApp / copyApp
commerce.ts                 mockPaidOrder / listRefunds
conversation-variable.ts    batchSetConversationVariables
external-data-source.ts     getExternalDataSource
file-center.ts              importFileCenterUpload
memory-confirmation.ts      getMemoryConfirmation
memory-graph.ts             writeMemory / retrieveMemory / getMemoryHealth
notification.ts             deleteNotification
public-app.ts               getLatestPublicAppA2aConversation
public-workflow.ts          getPublicWorkflows / shareWorkflowToSquare /
                            unshareWorkflowFromSquare / forkPublicWorkflow /
                            getPublicWorkflowDetail / getPublicWorkflowDraftGraph
sub-pool-definition.ts      getSubPoolDefinition
tool-confirmation.ts        pollPendingConfirmations
```

处置建议：

- 与 §6 半成品链路相关的（`public-workflow`、`AppTypeSelector` 等）随整链删除。
- `probeAdminMcp`、`openapiSchemaAssistantChat`、`generateAdminAppIconPreview` 是**能力已存在但缺按钮**，适合接线（§5）。
- `pollPendingConfirmations` 已被 WebSocket 实时审批取代，**删除**。
- `mockPaidOrder` 是受 `ALLOW_MOCK_PAYMENT` 门控的联调接口，可保留后端路由，但删除无入口的前端封装。
- 其余「有接口无页面」的封装，按产品是否需要决定接线或删除；不要长期留在 service 层当「看起来能用」的假象。

## 4. 假面板 / 假开关（优先处理）

这一组是最符合用户直觉的「看起来能用、实际不可用」：页面能打开、能保存、能显示成功，但运行时完全不读。

### 4.1 成本策略页：整页空转

| 项 | 证据 |
|---|---|
| 前端入口 | `/admin/cost-strategy` → `CostStrategyView.vue`，支持新建/编辑 `policy_name` / `model_tier` / `max_cost_per_request` / `billing_mode` / `upgrade_threshold` |
| 后端 | `/admin/cost-policies` CRUD → `AdminModelPoolService` → `cost_policy` 表 |
| 数据库 | `cost_policy` 当前 **0 行** |
| 运行时 | `CostPolicyService.build_policy()` 完全硬编码（按 `budget_level` / `task_complexity` 返回固定档位与上限），**从不查询 `cost_policy`** |
| 唯一读取点 | `orchestration_release_check_service` 只读 `billing_mode` 做发布检查，不参与路由/计费决策 |

结论：这是一个完整的 CRUD + 空表 + 硬编码运行时的「假配置页」。真正的档位策略在 `model_tier_policy`（模型池页维护，运行时会读）。建议**删除 `CostStrategyView`、`/admin/cost-policies`、`CostPolicy` 模型与表**，把「成本策略」入口合并回模型池页；不要把 `cost_policy` 再接到运行时，除非产品明确要保留「按任务复杂度自定义成本策略」的能力。

### 4.2 工具治理「调用审计」页签：永远为空

| 项 | 证据 |
|---|---|
| 前端 | `ToolGovernanceView.vue` 的 `audit` 页签，调用 `/admin/tool-governance/audit` |
| 后端 | `AdminToolGovernanceService.list_audit_logs()` 读 `tool_invocation_audit` |
| 数据库 | `tool_invocation_audit` **0 行**；全仓无任何写入该表的代码 |
| 真实审计 | 工具调用已写入 `audit_log`：`action='tool_invocation'` 共 **1,392 条** |

结论：读路径完整、写路径缺失，页面永远空白。建议**删除该页签、`/admin/tool-governance/audit` 路由、`ToolInvocationAudit` 模型与表**；把需要看工具调用的管理员引导到 `/admin/audit-logs?action=tool_invocation`（真实审计页）。保留 `ToolInvocationAuditService`（它写 `audit_log`，名字有误导但生产在用）。

### 4.3 工具治理 3 个字段：能配、能存、运行时不读

`tool_governance_policy` 中：

| 字段 | 管理端 | 运行时读取 | 结论 |
|---|---|---|---|
| `visibility` | 列表展示、筛选、创建/编辑表单可配 | **0 处** | 删除字段与 `visibility_distribution` 统计 |
| `max_invocations_per_request` | 前端类型有、表单未展示；后端 schema/service 可写 | **0 处** | 删除字段 |
| `cooldown_seconds` | 同上 | **0 处**（唯一的 `cooldown_seconds` 命中是模型 Key 池配置，属另一机制） | 删除字段 |

运行时真正读取的只有 `enabled`、`risk_level`、`allowed_pools`、`require_confirmation`（`RuntimeToolGovernanceGate` / `SmartApprovalPolicyService`）。建议保留这 4 个，删除另外 3 个，并同步删除 `admin_tool_governance_schema.py`、`AdminToolGovernanceService`、`ToolGovernanceView` 中的相关字段与统计。

### 4.4 工作流商店「上架/下架」：写了一个没人读的标记

| 项 | 证据 |
|---|---|
| 前端 | `/admin/store/workflows` → `StoreWorkflowsView.vue`，有「上架/下架」按钮，调用 `updateAdminWorkflow({ is_public })` |
| 后端 | `admin_workflow_service.update_workflow()` 写 `workflow.is_public` |
| 数据库 | `workflow` 中仅 1 行 `is_public=true` |
| 读取路径 | `Workflow.is_public` 在**生产代码中没有任何读取点**（只有已死的 `PublicWorkflowService` 读它） |
| 产品事实 | `docs/prd/product-vision.md` 第 14 行明确：用户端工作流广场页「已下线（无后端支撑）」 |

结论：这是工作流广场下线后的残留控制面板。上架/下架不会让任何用户看到工作流。建议**删除 `StoreWorkflowsView` 页面、菜单与 `Workflow.is_public` / `published_at` 标记，以及 `/workflows/<id>/share` 端点**；工作流管理统一留在 `/admin/workflows`。如果未来要恢复工作流广场，应作为独立立项重新设计列表/详情/权限，而不是保留一个写 `is_public` 的假开关。

### 4.5 Agent 池页：展示的是运行时不读的副本

| 项 | 证据 |
|---|---|
| 前端 | `AgentPoolView.vue` 从 `AgentPoolConfig.metadata` 读取 `capabilities`、`cost_level` 展示 |
| 后端 | `AgentPoolConfig.metadata` 只在 admin 服务中读写/回显；`AgentPoolService` 路由候选读取的是 `App.normalized_agent_metadata` |
| 数据库 | 4 条 `agent_pool_config.metadata` 含 `capabilities` / `max_concurrent` / `require_code_review` / `workflow_bound` 等键 |
| 运行时读取 | `max_concurrent`、`require_code_review`、`workflow_bound` 全仓 **0 处**；`retrieval_strategy` 的命中来自知识库/工作流配置，不读池元数据 |
| 双源风险 | 保存时 UI 把 `cost_level`/`capabilities` 写进 `App.agent_metadata`，展示时却读池 `metadata`；两处可长期不一致 |

结论：Agent 池元数据是「第二套路由字段」。建议收敛为**单一权威 `App.agent_metadata`**：
1. 展示改为读 `App.agent_metadata`；
2. 删除 `AgentPoolConfig.metadata` 中路由相关键（`capabilities` / `cost_level` / `task_types`）；
3. 未实现的 `max_concurrent` / `require_code_review` / `workflow_bound` 直接删除，不保留为「看起来能配」的字段；
4. 如仍需池描述，保留 `description` 一类纯展示字段。

### 4.6 Studio 侧边栏：入口存在，页面是占位

`/studio` 仍是侧边栏入口，页面明确写「创作工作室正在建设中」。产品状态表也标注「⛔ 占位页 / 侧边栏仍给入口」。这不是代码缺陷，但属于「看起来能用」的入口。建议**隐藏侧边栏入口**，或在菜单上明确标注「建设中」，直到功能落地；不要保留一个只有占位文案的完整入口。

## 5. 后端能力存在、但无产品入口

这些不是死代码：服务/路由完整、可被 API 调用；问题是前端、脚本、定时任务都没有调用方。处置应按价值选择「接线」或「删除」，不要长期悬挂。

| 能力 | 后端 | 当前调用方 | 建议 |
|---|---|---|---|
| 审批历史洞察（allowlist 建议 / 连续拒绝信号） | `ApprovalInsightsService` + `GET /admin/approval-insights` | 仅路由；无 UI、无脚本 | **接线**：在工具治理页加只读「审批洞察」页签/卡片，复用 `tool_governance:read`；这是「Agent 自动治理」的安全前置，先只读建议，不自动改策略 |
| MCP 连通性探测 | `POST /admin/mcp/<id>/probe`；前端封装 `probeAdminMcp` 零消费 | 仅路由 | **接线**：MCP 列表/编辑弹窗加「测试连接」按钮；若不做，删除路由与封装 |
| OpenAPI 导入（URL / 文件） | `POST /admin/api-tools/import-url`、`/import-file`；`ApiToolService.import_from_*` | 仅路由 + 测试 | **接线**：ToolsView 加「导入 OpenAPI」入口；否则删除路由与 service 方法，避免半套能力 |
| 应用导入 / 导出 | `POST /admin/apps/import`、`GET /admin/apps/<id>/export`；`AppService.import_app_for_admin` | 仅路由 + 测试 | **接线**（管理端备份/迁移）或明确文档化为「运维 API」；不要留成无说明的隐藏端点 |
| 路由策略变更预览 / 应用 / 回滚 | `GET /admin/routing-quality/suggestions/<id>/preview`、`POST .../apply`、`GET /admin/routing-quality/policy-changes`、`POST .../rollback`；`RoutingPolicyChangeService` | 仅路由；前端仅 `accept`/`dismiss` | **接线**到 `SuggestionsView`（预览 diff → 应用 → 回滚），或整组删除；当前 `policy_change_draft` 已有 1 行数据但无人可操作 |
| 路由日志留存策略 | `GET/POST /admin/routing-logs/retention`；`RoutingLogRetentionService` 用 `orchestration_feature_flag.fallback_behavior` 存天数 | 仅路由自身；**无清理任务** | **接线**（见 §5.1）或删除；当前配置不产生任何效果 |
| 路由日志脱敏 | `RoutingLogRedactionService` + `routing_log.redaction_enabled` | 0 调用；列从未置 true | **接线**（见 §5.1）或删除列/服务 |
| 管理端 Agent 单动作执行 | `POST /admin/agents/<id>/invoke` | 无前端；供外部/运维 API | **保留**并文档化（`docs/api/admin-agents-api.md`）；这是「让 Agent 在后台动手」的正式入口 |
| 系统应用保护解除 | `PUT /admin/apps/<id>/system-protection` | 无前端；UI 文案明确「通过 system-protection API」 | **保留**为应急 API，补文档；不要做普通按钮 |
| 模拟支付 | `POST /orders/<order_no>/mock-paid` | 无前端；`ALLOW_MOCK_PAYMENT` 门控 | **保留**联调路由；删除无入口前端封装即可 |

### 5.1 路由日志：留存与脱敏建议一起接

事实：

- `routing_log` 当前 **731 行 / 31 MB**；`retention_expires_at` 全为 `NULL`，`redaction_enabled` 全为 `false`。
- `RoutingLogRetentionService` 把留存天数写进 `orchestration_feature_flag` 的 `ROUTING_LOG_RETENTION_DAYS`，但全仓没有清理任务读取它。
- `RoutingLogRedactionService` 完整实现，但没有任何写入点调用；`routing_log.user_query` 仍保存原始用户输入。
- 管理端 `RoutingLogsView` 没有留存/脱敏设置入口；API 响应里却返回 `redaction_enabled` / `retention_expires_at` 字段，形成「契约上有、实际恒为空」的假象。

建议（单一配置入口 + 单一执行入口）：

1. 在 `global_control_config` 新增 `routing_log` section：`retention_days`、`redaction_enabled`、`sensitive_fields`；**不要**继续把配置塞进 `orchestration_feature_flag.fallback_behavior`。
2. `RoutingLogService.create_pending/finalize` 写入前读取 section，调用 `RoutingLogRedactionService.redact`（明确哪些字段要脱敏，至少覆盖 `user_query` 与可能含参数的 `routing_decision`）。
3. 新增 Celery beat 日任务，按 `retention_days` 删除过期行（或先把 `retention_expires_at` 写入，再按该列清理；二者选一，不要两套）。
4. `RoutingLogsView` 加「留存与脱敏」设置抽屉，读写同一 section。
5. 删除 `RoutingLogRetentionService` 的 flag hack 与三个未使用实体（`RoutingLogRetentionPolicy` / `RoutingLogRedactionPolicy` / `RoutingLogSearchFilters`），或让它们只服务新实现。

如果产品决定「路由日志就是保留原始查询、不脱敏、不清理」，那就反过来：删除脱敏服务、`redaction_enabled` 列、留存路由与服务、前端模型字段，并在文档中明确「不提供留存/脱敏」。**不能保留现状**——现状既没有隐私保护，也没有容量治理，还让管理员以为有。

## 6. 半成品链路

### 6.1 补全型应用（completion）

证据链：

- `AppType.COMPLETION` 存在于 `api/internal/entity/app_entity.py`。
- 前端 `models/app.ts` 的 `APP_TYPE_OPTIONS` 仍列出「补全型」，但唯一使用它的 `AppTypeSelector.vue` 仅被测试引用；生产创建应用走 `AppsView` 弹窗，不选类型。
- 后端 `CompletionAppService` 零生产调用；文件自述「后续任务会集成到对话调用链路」。
- 数据库 `app` 表 9 chatbot / 1 agent / 1 workflow，**0 completion**。
- 运行时没有 `app_type == completion` 的分支，也没有对应路由。

结论：这是一个从未接通的第四种应用类型。建议**整链删除**：`CompletionAppService`、`AppTypeSelector`、`APP_TYPE_OPTIONS` 中的 completion 项、相关 i18n 与测试；后端 `AppType.COMPLETION` 可保留为历史枚举（无数据），或一并删除并在迁移注释说明。若产品确实要「单轮翻译/摘要应用」，应作为新功能重新立项，从路由、前端创建流程、运行时分支一起设计。

### 6.2 深度思考二阶段确认

证据链：

- 后端 `assistant_agent_service._stream_deep_thinking_proposal()` 定义完整，但**全仓无调用方**。
- `QueueEvent.DEEP_THINKING_PROPOSAL` 存在，前端 `chat-stream.ts` 会解析并写 `state.deepThinkingProposal`。
- `DeepThinkingProposalCard.vue` 组件存在，但仅被测试引用；没有任何页面渲染它，也没有「确认/取消」后的续跑端点。
- 因此 `deepThinkingProposal` 状态是只写不读，事件是只定义不发送。

结论：要么补齐「发提案 → 卡片确认 → 带确认标记重新执行」的闭环，要么整链删除。当前没有产品入口，且确认语义与现有审批/智能审批有重叠，建议**删除**：后端方法、事件枚举/配置映射、前端 state 字段、组件与测试。若保留事件枚举，必须补一条注释「预留、当前不发送」，避免下一位开发者误以为可用。

### 6.3 工作流广场（前端残留）

证据链：

- `docs/prd/product-vision.md` 第 14 行：用户端工作流广场页已下线（无后端支撑），预览改走 `/admin/workflows/*`。
- 前端 `services/public-workflow.ts` 仍调用 `/public/workflows`、`/public/workflows/<id>`、`/public/workflows/<id>/fork`、`/public/workflows/<id>/draft-graph`、`/workflows/<id>/share-to-square`、`/workflows/<id>/unshare-from-square`；这些路由在后端**不存在**。
- `use-workflow-detail-loader.ts` 的 `isPreviewMode` 分支调用上述接口，但 `AdminWorkflowDetailView` 中 `isPreviewMode` 只在路由名为 `admin-store-workflows-preview` 时为 true，而该组件只挂在 `admin-workflow-edit`，所以分支不可达。
- `handleAddToMySpace`（Fork）按钮显示条件为 `isPreviewMode && !isAdminContext`，在 admin 路由下永远不成立；即使成立也会 404。
- 后端 `PublicWorkflowService` 因此零调用。

结论：整链删除。不要只删页面而留下 service/加载器/分支，否则未来有人恢复预览路由时会直接踩 404。

### 6.4 工作流「上架」与 `is_public`

已在 §4.4 说明。与 §6.3 是同一产品决策的两端：既然没有广场，就不应保留「公开标记」的写入口。建议一起清理。

## 7. 只写不读 / 只读不写 / 数据残留

### 7.1 `agent_metadata` 旧键（数据级「存了但读不到」）

数据库实测：4 个应用的 `agent_metadata` 仍是旧结构：

```json
{"pool": "general", "tier": "standard"}
{"pool": "code", "tier": "standard"}
{"pool": "translation", "tier": "cheap"}
{"pool": "knowledge", "tier": "standard"}
```

而运行时唯一权威 `normalize_agent_metadata()` 只识别 `primary_pool` / `model_tier` 等新键，旧键会在读取时被静默丢弃并回填默认值（`general` / `standard`）。后果：

- `code` / `translation` / `knowledge` 三个池归属**实际上从未生效**；
- 管理员一旦在后台保存这些应用，旧键会被归一化覆盖，数据永久丢失；
- 路由日志/Agent 池里看到的池归属与数据库里「看起来配置了」的值不一致。

建议写迁移：

```sql
UPDATE app
SET agent_metadata =
  (agent_metadata - 'pool' - 'tier')
  || jsonb_build_object(
       'primary_pool', COALESCE(NULLIF(agent_metadata->>'primary_pool',''), agent_metadata->>'pool', 'general'),
       'model_tier',   COALESCE(NULLIF(agent_metadata->>'model_tier',''),   agent_metadata->>'tier', 'standard')
     )
WHERE agent_metadata ? 'pool' OR agent_metadata ? 'tier';
```

迁移前先确认 `sub_pool_definition` 中 `code` / `translation` / `knowledge` 均存在（已实测存在）。迁移后补一条测试：`normalize_agent_metadata` 对旧键不再静默丢弃（或在迁移测试中断言旧键已清零）。

### 7.2 内置工具重复行

数据库实测：

| provider | tool | 重复数 | 两条来源 |
|---|---|---:|---|
| `browser_automation` | `browser_action` | 2 | 均为 `source=catalog`，同一时间创建 |
| `computer_control` | `computer_action` | 2 | 均为 `source=catalog`，同一时间创建 |

`BuiltinToolSyncService._upsert_tool()` 按 `(provider_id, name)` 查询，只会更新第一条，不会删除多余行；因此重复会永久保留。建议：

1. 迁移删除重复行（保留 `created_at` 最早或 `id` 最小的一条）；
2. 加 `UNIQUE(provider_id, name)` 约束，防止再次产生；
3. 同步服务在 upsert 前若发现多条，记录 warning 并收敛到一条。

### 7.3 历史知识库表（7 张空表，无 ORM 模型）

以下表在数据库中均 **0 行**，且全仓没有 ORM 模型、原生 SQL 或动态引用：

```text
dataset
document
dataset_query
keyword_table
segment
process_rule
app_dataset_join
```

它们是早期 Dify 风格知识库 schema 的残留；现行为 `knowledge_base` / `knowledge_document` / `knowledge_segment` / `knowledge_segment_embedding_*`。建议写 drop 迁移（按依赖顺序：先无外键的表，再 `dataset`；`dataset` 只有一条指向 `account` 的外键，无反向依赖）。不要只留在库里——它们会出现在备份、审计和「这张表是干什么的」排查中。

### 7.4 其他死字段 / 死表

| 对象 | 现状 | 处置 |
|---|---|---|
| `tool_invocation_audit` 表 + 模型 | 0 行；无写入；admin 页签读它 | 删除（真实审计在 `audit_log`） |
| `cost_policy` 表 + 模型 + 页面 | 0 行；运行时硬编码 | 删除（真正的档位策略在 `model_tier_policy`） |
| `routing_log.redaction_enabled` | 从未置 true；无服务调用 | 接线或删列 |
| `routing_log.retention_expires_at` | 全 NULL；无清理任务 | 接线或删列 |
| `workflow.is_public` / `published_at` | 1 行 true；无读取点；上架按钮假 | 已随工作流广场残留删除 |
| `agent_pool_config.metadata` 路由键 | 运行时只读 `App.agent_metadata` | 收敛到单一权威后删除无用键 |
| `tool_governance_policy.visibility` / `max_invocations_per_request` / `cooldown_seconds` | 运行时不读 | 删除 |
| `public_ai_feature_config` 中 22 个未注册键 | 运行时在调用 `get_feature_model()`，但不在 `_BUILTIN_FEATURES`，启动不会自愈 | 补注册（见 §7.5） |

### 7.5 22 个「在用但未注册」的公共 AI 功能键

`public_ai_feature_config` 当前 35 个 key，`PublicAIFeatureService._BUILTIN_FEATURES` 只有 13 个。差集：

```text
app_auto_creation           assistant_agent_intro       code_assistant
conversation_summary        direct_answer               icon_image_generation
icon_prompt                 intent_recognition          memory_compression
memory_conflict_detection   memory_consolidation        memory_digest
memory_entity_extraction    memory_explicit_detection   memory_policy_routing
memory_salience_scoring     memory_skill_emergence      memory_write_conflict_resolution
prompt_optimization         rerank_fallback             schema_assistant
tag_assignment
```

这些键在代码中都有运行时读取（`get_feature_model` 等），不是死配置；问题是**没有进 `_BUILTIN_FEATURES`**：

- 数据库行若被删除/重建环境，启动时不会自动补回；
- 新环境初始化依赖迁移里的手工 INSERT，容易与代码漂移；
- 管理端「公共 AI 配置」页无法通过统一注册表解释这些键的分类与默认档位。

建议把这些键补进 `_BUILTIN_FEATURES`（正确的 `feature_category`、`fallback_tier`、`billable`），让 `ensure_builtin_features()` 统一自愈；不需要新增表或 API。

## 8. 确认应保留（避免误删）

| 对象 | 为什么保留 |
|---|---|
| `IconHome.vue` | 在 `ui/src/plugins/arco.ts` 注册为 Arco 图标，非直接 import |
| 聊天组件（`AiMessage` / `ChatProgressCards` / `ScheduleGroupCard` 等） | 通过 kebab-case 或动态组件引用；朴素扫描误报 |
| `push_device` / `platform_draft` / `platform_session` / `api_key` / `workflow_node_execution` / `knowledge_partition` / `agent_undo_entry` 空表 | 读写链完整，只是功能尚未使用；不在「未接线」清单 |
| 全部 Celery 任务 | 已核对 `api/app/http/celery_app.py` 的 `beat_schedule` + `TASK_MODULES`，均有注册与定时/派发入口 |
| 43 个 builtin provider | 均有 `providers.yaml` 与 `positions.yaml`；`goal_tool` 不在 registry，是按账号工厂在 `assistant_agent_service` 手动挂载，属特殊设计 |
| `ToolInvocationAuditService` | 名字像死表，实际写 `audit_log`，生产在用 |
| 管理端 Agent `invoke` / 应用 `system-protection` | 无 UI，但是明确的运维/应急 API；保留并补文档 |
| `ALLOW_MOCK_PAYMENT` 门控的模拟支付 | 本地联调接口，生产默认关闭；保留路由，删除无入口前端封装 |
| `orchestration_feature_flag` 17 个开关 | 均有运行时代码引用；问题在治理入口过多，不在「未消费」 |
| `global_control_config` 13 个 section | 均有运行时读取点；未见空转 section |

### 8.1 路由扫描的已知假阳性

以下路径由前端字符串拼接/前缀变量生成，直接全文匹配会误判为「无调用方」，已人工排除：

- `/admin/schedule-tasks/*`（`scheduleTaskBasePath(admin)`）
- `/admin/openapi/api-keys*`、`/admin/language-models*`（`prefix(admin)`）
- `/admin/store/{builtin-tools,mcp-providers,skills}*`（`storePrefix(admin)`）
- `/admin/apps/<id>/{conversations,workflow/debug,summary}`（`prefix`）
- `/admin/agents/<id>/{chat,drafts}`（模板字符串）

## 9. 清理原则

1. **单一权威**：
   - 工具调用审计 → `audit_log`，不保留第二张 `tool_invocation_audit`；
   - Agent 路由字段 → `App.agent_metadata`，不保留 `AgentPoolConfig.metadata` 副本；
   - 路由日志留存/脱敏 → `global_control_config.routing_log`，不借用 `orchestration_feature_flag.fallback_behavior`；
   - 应用类型 → 只保留实际有运行时分支的类型，不保留「枚举里有、UI 里能选、跑不起来」的 completion。
2. **半成品必须二选一**：要么补完整闭环（路由日志留存/脱敏、审批洞察、OpenAPI 导入），要么整链删除（补全型应用、深度思考提案、工作流广场）；不接受「前端有组件、后端有服务、中间没接线」长期共存。
3. **删除前先证明零调用**：排除测试后搜全仓；再确认无字符串反射、`getattr`、YAML/JSON 配置键、Celery/路由/工具注册表动态引用。
4. **迁移成对**：删表/删列必须同时清理模型、schema、service、路由、前端类型/i18n、权限点（如涉及）；迁移遵守单 head 与唯一 revision。
5. **文档随时同步**：删除 `FallbackManager` / `RepresentationRepulsion` 等被架构/设计文档引用的对象时，同步修正 `docs/prd/architecture-design.md` 与记忆设计文档，避免文档继续把死代码当现状。
6. **不要为了「保留未来可能性」而保留代码**：未来要做，重新立项；代码里留半成品只会制造下一次误判。

## 10. 推荐处理顺序

详见 [`docs/superpowers/plans/2026-10-24-dead-wiring-and-unconsumed-cleanup.md`](../superpowers/plans/2026-10-24-dead-wiring-and-unconsumed-cleanup.md)。

概要：

1. **P0 假面板/假开关**：成本策略页、工具治理审计页签与 3 个字段、工作流商店上架、Agent 池元数据、Studio 入口。
2. **P1 纯删除**：6 个零调用后端模块、16 个前端孤儿文件、3 条 Agent 定时任务别名、半成品链路。
3. **P1 数据迁移**：`agent_metadata` 旧键、`builtin_tool` 重复行、7 张历史表、22 个 feature key 注册。
4. **P2 能力接线**：路由日志留存/脱敏、审批洞察、MCP 探测、OpenAPI 导入、路由策略变更预览/应用/回滚。
5. **P3 守卫**：把「前端 service 导出无消费」「admin 路由无调用方」「配置字段无读取」做成可重复运行的审计脚本/测试，防止回流。
