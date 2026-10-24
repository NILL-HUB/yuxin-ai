# 死接线 / 未消费清理与治理收敛实施计划（2026-10-24）

> 状态：**已完成（2026-10-24）**。依据 [`2026-10-24-dead-wiring-and-unconsumed-inventory.md`](../../research/2026-10-24-dead-wiring-and-unconsumed-inventory.md) 的实测结论。
>
> 已完成：P0 假面板/假开关全部处置（成本策略页、工具治理审计死表与 3 字段、工作流商店假上架、Agent 池双源、Studio 入口）、P1 零调用模块/前端孤儿/半成品链路/兼容别名删除、数据迁移（`agent_metadata` 旧键、内置工具去重、7 张历史空表、`workflow.published_at`）、路由日志留存+脱敏接线、审批洞察/MCP 探测/OpenAPI 导入/应用导入导出入口、路由策略变更预览/应用/回滚、死接线审计脚本与 allowlist。
>
> 目标：把「看起来能用、实际未接线 / 未被消费」的东西收敛为三种状态之一——**真可用、明确删除、明确标注未实现**；不再保留半成品 UI、假开关、零调用服务、只写不读字段。
>
> 与 [`2026-10-24-admin-governance-consolidation.md`](2026-10-24-admin-governance-consolidation.md) 的关系：本计划负责「代码/数据层的死接线清理」，治理收敛计划负责「治理入口与门禁的重新分组」。两者共享同一原则：单一权威、删除优于保留、内部可信模式只隐藏不删除安全底线。

## 0. 范围与非目标

### 范围

- 零生产调用的后端模块、零引用的前端文件/导出。
- 有 UI/按钮/字段但运行时不消费的「假面板 / 假开关」。
- 后端能力存在、但前端/脚本/任务都无调用方的「无入口能力」。
- 只写不读 / 只读不写的表、字段、配置键。
- 半成品链路（补全型应用、深度思考二阶段确认、工作流广场）。
- 数据级残留（旧 `agent_metadata` 键、重复内置工具、历史空表、未注册 feature key）。

### 非目标

- 不重做治理门禁本身（由治理收敛计划负责）。
- 不删除「功能未使用但读写链完整」的空表（如 `push_device`、`platform_draft`、`api_key`）。
- 不删除管理端 Agent 的 `invoke`、应用 `system-protection` 等有明确运维用途的 API。
- 不在本计划内实现「工作流广场」「补全型应用」等新功能；要恢复须独立立项。
- 不修改 `ALLOW_MOCK_PAYMENT` 等安全开关的默认值。

## 1. 决策清单（动手前逐项拍板）

以下 6 项涉及产品取舍，实施前需要确认；本计划给出的推荐值默认按「删除」执行。

| # | 问题 | 推荐 | 如果选另一条 |
|---|---|---|---|
| D1 | 是否保留「补全型应用」这一应用类型？ | **删除**（无数据、无运行时分支、无创建入口） | 若保留：补齐创建 UI、运行时分支、路由、测试，纳入独立计划 |
| D2 | 是否保留「深度思考二阶段确认」？ | **删除**（后端方法无调用方、组件未渲染、无确认续跑端点） | 若保留：补事件发送、卡片渲染、确认/取消与续跑链路 |
| D3 | 是否恢复「工作流广场」？ | **删除残留**（产品状态表已标注下线） | 若恢复：重做列表/详情/fork/权限/上架，不能只保留 `is_public` 写开关 |
| D4 | 路由日志是否要「留存 + 脱敏」？ | **接线**（731 行 / 31MB，当前无清理、原始 query 全量落库） | 若不要：删除留存路由/服务、脱敏服务、两个列与前端字段，并文档注明不提供 |
| D5 | 审批洞察是否要暴露给管理员？ | **接线**为工具治理页只读页签（符合「先只读审计，再自动化」） | 若不暴露：保留为运维 API 并文档化，或删除路由/服务 |
| D6 | 路由策略变更的预览/应用/回滚是否要暴露？ | **接线**到路由质量页（已有 1 条 draft 数据但无人能操作）；若治理收敛计划决定简化，则整组删除 | — |

其余项均为纯删除或迁移，不需要产品拍板。

## 2. 阶段 0：守卫与基线（不做行为变更）

### T0.1 建立「死接线」审计脚本

新增 `api/scripts/audit_dead_wiring.py`（或 `scripts/audit_dead_wiring.py`），只读运行，输出四类报告：

1. **后端 service 类零引用**：扫描 `api/internal/**/service/**.py` 的 `class`，排除 `api/test/**`、`migration/**`、`__init__.py`、`module.py` 后统计引用；白名单用于框架钩子。
2. **前端文件零引用**：扫描 `ui/src/**/*.{vue,ts}`，检查 import、动态 import、PascalCase/kebab-case 模板引用；排除 `router/index.ts` 懒加载、`plugins/arco.ts` 全局注册、`main.ts`。
3. **前端 service 导出零消费**：扫描 `export const/function`，排除同文件、测试、类型定义。
4. **admin 路由无调用方**：把后端 `@quart_app.<method>("/admin/...")` 与前端字符串/模板拼接做归一化匹配；输出「无调用」清单，人工确认是否为运维 API。

要求：

- 不把结果直接当删除依据；脚本只负责「发现候选」，删除仍需人工确认动态引用。
- 脚本带 allowlist（`api/scripts/dead_wiring_allowlist.yaml`），记录「保留原因 + 复查日期」，避免每次跑出同一批误报。
- 先以「报告模式」接入 `api/scripts/check_packaging.py` 或 CI 的可选步骤；稳定后再考虑 fail。

验收：

- 本地运行能复现本清查中的主要候选（零调用服务 8 个、前端孤儿 16 个、假面板 6 组）。
- 不修改任何业务代码。

### T0.2 基线快照

- 记录当前后端测试、前端 vitest、迁移 graph guard 的通过状态。
- 记录 `routing_log` 行数/大小、`audit_log` 工具调用数、`agent_metadata` 旧键行数、`builtin_tool` 重复数，作为清理前后对比。

## 3. 阶段 1：纯删除（无产品决策、低风险）

> 原则：先删「零调用」和「零引用」，再动「有产品含义」的半成品。每完成一组独立提交，提交信息用中文并说明删除依据。

### T1.1 删除后端零调用模块

| 文件 | 同时删除 |
|---|---|
| `api/internal/service/fallback_manager.py` | `api/test/internal/service/test_fallback_manager.py`；`docs/prd/architecture-design.md` 中把 `FallbackManager` 列为架构组件的表述 |
| `api/internal/service/completion_app_service.py` | `api/test/internal/service/test_completion_app_service.py`；与 T1.6 的补全型应用一起 |
| `api/internal/service/public_workflow_service.py` | `api/test/internal/service/test_public_workflow_service.py`；`api/internal/service/__init__.py` 的 import 与 `__all__` |
| `api/internal/service/routing_observability_payload_service.py` | `api/test/internal/service/test_routing_observability_payload_service.py` |
| `api/internal/service/memory/representation_repulsion.py` | `api/test/internal/service/memory/test_representation_repulsion.py`；记忆设计文档标注「愿景设计、未实现」 |
| `api/internal/service/billing_metering_service.py` 中的 `BillingMetering` 空子类 | 对应测试中的 `BillingMetering` 用例；保留 `BillingUsageAggregator` |

验收：

- 全仓搜上述符号，只剩文档/迁移/被删测试的历史引用（迁移若引用，保留历史文件不动）。
- `python -m pytest api/test/internal/service -q` 通过（或按仓库现有测试入口）。

### T1.2 删除前端孤儿文件与重复实现

| 删除对象 | 说明 |
|---|---|
| `ui/src/views/membership/components/AutoRenewal.vue` | `MembershipView.vue` 已内联实现 |
| `ui/src/views/membership/components/BalanceCard.vue` | 同上 |
| `ui/src/views/membership/components/ComputeCard.vue` | 同上 |
| `ui/src/views/membership/components/DistributionCenter.vue` | 同上 |
| `ui/src/views/membership/components/MyOrders.vue` | 同上 |
| `ui/src/components/AppTypeSelector.vue` + `ui/src/components/__tests__/AppTypeSelector.spec.ts` | 仅测试引用；随 T1.6 |
| `ui/src/components/DeepThinkingProposalCard.vue` + 其 spec | 随 T1.6 深度思考链路 |
| `ui/src/views/space/apps/components/AgentAppAbilityReadonly.vue` + spec | 仅测试引用 |
| `ui/src/views/space/apps/components/ModelConfigReadonly.vue` + spec | 仅测试引用 |
| `ui/src/views/space/apps/components/PresetPromptTextareaReadonly.vue` + spec | 仅测试引用 |
| `ui/src/hooks/use-analysis.ts` | 零引用；admin 已有对应 hook |
| `ui/src/hooks/use-platform.ts` | 零引用；admin 已有对应 hook |
| `ui/src/services/analysis.ts` | 仅被死 hook 引用（保留 `models/analysis` 若 admin 仍用） |
| `ui/src/services/platform.ts` | 仅被死 hook 引用（保留 `models/platform` 若 admin 仍用） |
| `ui/src/services/public-workflow.ts` | 随 T1.6 工作流广场残留 |
| `ui/src/views/space/workflows/use-workflow-detail-loader.ts` | 删除不可达的预览分支；若非预览加载也被内联，则整文件删除 |

同时清理：

- `ui/src/views/space/apps/components/__tests__/` 下对应 spec。
- `ui/src/i18n` 中仅这些组件使用的键（用 `t('...')` 搜索确认后再删；zh-CN / en-US 同步）。
- `ui/src/models/app.ts` 中 `APP_TYPE_OPTIONS` 的 completion 项（随 T1.6）。

验收：

- `npx vitest run` 通过。
- `npx vue-tsc --noEmit`（或仓库现有类型检查）无因删除产生的未解析引用。

### T1.3 删除前端零消费封装（低风险部分）

只删除「已确认无 UI 且没有产品计划」的封装；保留有运维/联调价值的后端路由。

- `ui/src/services/tool-confirmation.ts`：删除 `pollPendingConfirmations`（WebSocket 已取代轮询）。
- `ui/src/services/commerce.ts`：删除 `mockPaidOrder`（保留后端 `ALLOW_MOCK_PAYMENT` 门控路由）、`listRefunds`（若会员页确实不展示退款列表）。
- `ui/src/services/public-app.ts`：删除 `getLatestPublicAppA2aConversation`（后端无 `/conversations/latest` 路由，且无消费方）。
- `ui/src/services/file-center.ts`：删除 `importFileCenterUpload`（页面使用 `uploadFileCenterFile`；若确定要做「把已有上传挂入目录」再加回）。
- `ui/src/services/notification.ts`：`deleteNotification` 若确实没有删除 UI，先保留并登记为「待接线」，不要静默删除用户可能需要的删除能力。
- `ui/src/services/conversation-variable.ts`：`batchSetConversationVariables` 若没有批量编辑 UI，登记为待接线或删除。

> 注：T1.3 的其余零消费导出（`getAdminUser`、`getRole`、`updateModelKey` 等）不逐个删除，统一在阶段 4 的「前端 service 导出清扫」中按「无 UI 且无计划」批量处理，避免本阶段范围膨胀。

### T1.4 删除已明确标注「待旧客户端下线后移除」的路由

`api/app/http/admin_routes_7.py` 中：

- `POST /admin/agents/<agent_id>/schedules`
- `GET /admin/agents/<agent_id>/schedules`
- `DELETE /admin/agents/<agent_id>/schedules/<task_id>`

代码注释已说明：能力已统一到平台级 `/admin/schedule-tasks`，前端已跳转该页，保留仅供旧客户端过渡。当前全仓无调用方。删除路由及对应测试；若 `AdminAgentService` 的关联方法只服务这三条路由，一并清理。

验收：

- 管理端 Agent 列表的「定时任务」按钮仍跳转 `/admin/schedules?agent_id=...`，功能不受影响。
- `test_admin_routes_7` 相关用例更新或删除。

### T1.5 删除不可达的预览/Fork 分支

`ui/src/views/admin/workflows/AdminWorkflowDetailView.vue`：

- `isPreviewMode` 只可能为 `route.name === 'admin-store-workflows-preview'`，但该组件只挂在 `admin-workflow-edit`，分支恒 false。
- 删除 `loadWorkflowDetailByMode` 的预览分支调用与 `handleAddToMySpace` 按钮；删除 `useWorkflowHeader` 中不再使用的 `forkLoading` / `handleAddToMySpace`（若其他页面不用）。
- 实际预览页 `store/workflows/PreviewView.vue` 继续走 `getAdminWorkflow` / `getAdminWorkflowDraftGraph`，不要改。

同批删除 `ui/src/services/public-workflow.ts` 与 `use-workflow-detail-loader.ts`（若整体不再需要）。

验收：

- `/admin/store/workflows/:id/preview` 仍能正常打开并加载图。
- `npx vitest run` 通过；`use-workflow-header.spec` 中 Fork 用例删除或改写。

### T1.6 删除半成品链路（按 D1/D2/D3 决策）

#### 补全型应用（D1 推荐删除）

- 删除 `CompletionAppService` 与测试（已在 T1.1）。
- 删除 `AppTypeSelector.vue` 与测试。
- 删除 `ui/src/models/app.ts` 的 `APP_TYPE_OPTIONS` 中 `completion` 项；若 `AppType` 类型仍用于历史数据，保留联合类型中的 `completion` 并在注释标注「历史值，当前无创建入口」；若确认零数据，可移除。
- 删除 `ui/src/i18n/messages/{zh-CN,en-US}/appStudio.ts` 中 `completion` 文案（若仅该选项使用）。
- 后端 `AppType.COMPLETION`：保留为历史枚举值（无数据、无运行时分支），或一并删除；若删除，迁移不涉及数据，只需更新枚举与测试。

#### 深度思考二阶段确认（D2 推荐删除）

- 删除 `assistant_agent_service._stream_deep_thinking_proposal()`。
- 删除 `QueueEvent.DEEP_THINKING_PROPOSAL` 与 `ui/src/config/index.ts` 的 `deepThinkingProposal` 映射。
- 删除 `ui/src/views/shared/chat-stream.ts` 中 `deepThinkingProposal` 状态字段与解析分支；删除对应测试用例。
- 删除 `DeepThinkingProposalCard.vue` 与测试、i18n 键。
- 若产品未来要恢复，作为新功能重新设计「确认后如何续跑」，不要复用当前无确认端点的实现。

#### 工作流广场残留（D3 推荐删除）

- 删除 `ui/src/services/public-workflow.ts`。
- 删除 `use-workflow-detail-loader.ts` 预览分支（T1.5）。
- 删除 `AdminWorkflowDetailView` 的 Fork 按钮与 `handleAddToMySpace`。
- 删除 `StoreWorkflowsView.vue` 的「上架/下架」按钮与 `handleTogglePublic`；随后按 T2.4 删除页面/菜单。
- 删除后端 `PublicWorkflowService`（T1.1）。
- 评估删除 `Workflow.is_public` / `published_at` 与 `POST /workflows/<id>/share`（T4.4）；若保留字段，必须在代码注释与文档中标注「当前无广场，字段仅保留历史数据」。

### T1.7 删除死实体类

若阶段 3 不接线路由日志留存/脱敏：

- `RoutingLogRetentionPolicy`
- `RoutingLogRedactionPolicy`
- `RoutingLogSearchFilters`

（`RoutingLogMetricsSummary` 与 `RoutingEventType` 仍被使用，保留。）

## 4. 阶段 2：假面板 / 假开关收敛（P0）

> 这一阶段的验收标准不是「测试通过」，而是「管理员看到的每个控件都有运行时效果」。

### T2.1 成本策略页：删除空转 CRUD

删除：

- `ui/src/views/admin/CostStrategyView.vue`
- `ui/src/router/index.ts` 的 `admin-cost-strategy` 路由
- `ui/src/layouts/AdminLayout.vue` 的 `cost-strategy` 菜单项
- `ui/src/services/admin-model-pool.ts` 的 `listCostPolicies` / `createCostPolicy` / `updateCostPolicy`
- `api/app/http/admin_routes_3.py` 的 `/admin/cost-policies` GET/POST/PUT
- `api/internal/service/admin_model_pool_service.py` 的 `list_cost_policies` / `create_cost_policy` / `update_cost_policy` / `_get_cost_policy_or_raise` / `_serialize_cost_policy`
- `api/internal/schema/admin_model_pool_schema.py` 的 `UpdateAdminCostPolicyReq` / `AdminCostPolicyResp` / `AdminCostPolicyListResp`
- `api/internal/model/model_pool_entity.py` 的 `CostPolicy`
- `orchestration_release_check_service` 中读 `CostPolicy.billing_mode` 的检查（改为读 `model_tier_policy` 或删除该检查）
- 迁移：drop `cost_policy`（当前 0 行，无外键）
- i18n：`admin.costStrategy.*`、菜单文案

保留：

- `ModelTierPolicy` 与 `/admin/model-tiers`：这是运行时真正读取的档位策略。
- `CostPolicyService`（运行时策略函数）——它不是表，改名容易误伤；若希望消除「成本策略」歧义，可重命名为 `RuntimeCostPolicyService`。

验收：

- 模型池页仍能维护档位；运行时不读任何已删除表。
- 全仓无 `cost_policy` / `CostPolicy` 生产引用（迁移历史除外）。

### T2.2 工具治理审计页签：改为真实审计

方案 A（推荐，改动最小）：

- 删除 `ToolGovernanceView.vue` 的 `audit` 页签、审计筛选/分页/加载逻辑与相关 i18n。
- 删除 `/admin/tool-governance/audit` 路由与 `AdminToolGovernanceService.list_audit_logs` / `_serialize_audit`。
- 删除 `ToolInvocationAudit` 模型、`tool_invocation_audit` 表（迁移 drop；无外键）。
- 删除 `AdminToolGovernanceAuditPageResp` 等 schema。
- 在工具治理页加一行说明/链接：工具调用审计见 `/admin/audit-logs?action=tool_invocation`。

方案 B（若管理员确实需要工具专属视图）：

- 把页签改为调用 `/admin/audit-logs`，增加 `action=tool_invocation` 过滤；扩展 `AuditLog` 过滤字段（tool_name）而不是读死表。
- 仍然删除 `tool_invocation_audit` 表与模型，避免双写。

验收：

- 工具治理页不再出现永远空白的页签。
- `audit_log` 的 1,392 条工具调用可从管理端查看。

### T2.3 删除工具治理 3 个未消费字段

删除：

- 模型 `ToolGovernancePolicy.visibility` / `max_invocations_per_request` / `cooldown_seconds`
- schema `AdminToolGovernancePolicyReq/Resp` 中对应字段
- service 的创建/更新/序列化分支
- UI 的 `visibility` 筛选、表单、列表列、`visibility_distribution` 统计
- i18n 中的 `visibility` / `maxInvocations` / `cooldown` 文案（若存在）
- 迁移：drop 3 列（当前 13 行策略，数据可丢弃；先备份）

保留：

- `enabled` / `risk_level` / `allowed_pools` / `require_confirmation`（运行时真实读取）
- `description`（展示用）

验收：

- 工具治理页所有可见控件均能在 `RuntimeToolGovernanceGate` / `SmartApprovalPolicyService` 中找到读取点。
- `ToolGovernanceView` 的统计只保留真实维度（risk/source/enabled）。

### T2.4 删除工作流商店假上架页

- 删除 `ui/src/views/admin/StoreWorkflowsView.vue`。
- 删除路由 `admin-store-workflows` 与 `AdminLayout` 菜单项「工作流商店」。
- 删除 `AdminWorkflowCard` 的 `toggle-public` 事件/按钮与 `is_public` 展示（若该卡片还服务其他页面，保留展示但去掉操作）。
- 删除 `StoreWorkflowsView` 相关 i18n（`admin.store.workflows` 或 `admin.workflowsAdmin` 中仅该页使用的键）。
- 工作流管理统一留在 `/admin/workflows`；预览留在 `/admin/store/workflows/:id/preview`（该路由仍可保留，因为它是只读预览，不依赖广场）。

验收：

- Admin 菜单不再有「工作流商店」这一假入口。
- `/admin/store/workflows/:id/preview` 仍可用。
- 若产品未来要恢复广场，另立计划，不恢复 `is_public` 写开关。

### T2.5 Agent 池元数据收敛到单一权威

代码改动：

- `AgentPoolView.vue` 的 `capabilities` / `cost_level` / `task_types` 展示改为从 `App.agent_metadata` 读取（该页已加载 `apps`，直接取 `app.agent_metadata`）。
- 保存时只写 `App.agent_metadata`（现状已是这样）；停止写 `AgentPoolConfig.metadata` 中的路由键。
- 删除 `AgentPoolConfig.metadata` 中未实现的 `max_concurrent` / `require_code_review` / `workflow_bound` 的 UI 展示（若有）与服务端序列化。
- 评估是否保留 `AgentPoolConfig.metadata` 列：若只剩 `description`，可考虑迁移到独立 `description` 列或保留 JSONB 但限制键集合。

数据迁移（可选，建议做）：

- 对 4 条池配置，若 `App.agent_metadata` 为空且 `AgentPoolConfig.metadata.capabilities` 有值，把 capabilities 回填到 `App.agent_metadata`；然后从池 metadata 删除路由键。
- 保留纯展示描述。

验收：

- 池页展示的 capabilities/cost_level 与路由实际使用值一致。
- `AgentPoolService` 仍只读 `App.normalized_agent_metadata`；无第二套路由字段。

### T2.6 Studio 入口

- 方案 A（推荐）：从 `LayoutSidebar` 删除 `/studio` 菜单项，保留路由（直接访问仍显示占位页）。
- 方案 B：保留菜单但加「建设中」徽标，并在 i18n 中明确状态。
- 不要保留「看起来是完整功能」的无标注入口。

验收：

- 侧边栏无未标注的占位功能入口。
- `product-vision.md` 第 15 行与实际一致（若选 A，更新为「入口已隐藏」）。

## 5. 阶段 3：能力接线（P2，按 D4/D5/D6）

### T3.1 路由日志留存 + 脱敏（推荐）

1. **配置收敛**：在 `global_control_config` 新增 `routing_log` section：
   ```json
   {
     "retention_days": 30,
     "redaction_enabled": false,
     "sensitive_fields": ["prompt", "raw_prompt", "api_key", "secret", "token", "headers", "arguments", "user_query"]
   }
   ```
   - 更新 `DEFAULT_CONFIGS` / `_SECTION_FIELD_TYPES` / `GlobalControlConfigView` 表单。
   - 删除 `RoutingLogRetentionService` 对 `orchestration_feature_flag.fallback_behavior` 的写入；改为读写该 section。
2. **写入时脱敏**：
   - `RoutingLogService.create_pending/finalize` 接收/读取配置，调用 `RoutingLogRedactionService.redact`。
   - 至少覆盖 `user_query` 与 `routing_decision`；是否脱敏 `routing_decision` 由 `sensitive_fields` 控制。
   - 写入 `redaction_enabled` 列记录当时是否脱敏，便于审计。
3. **留存执行**：
   - 新增 Celery 任务（如 `internal.task.routing_log_tasks.cleanup_expired_routing_logs`），beat 每日执行。
   - 删除条件：`created_at < now() - retention_days`（或先写 `retention_expires_at` 再按列删；二选一，不要两套）。
   - 注册 `TASK_MODULES` + `beat_schedule`；任务必须有测试。
4. **管理端**：
   - `RoutingLogsView` 加「留存与脱敏」设置抽屉，调用 `/admin/routing-logs/settings`（或复用 `/admin/routing-logs/retention` 改造）。
   - 列表展示 `redaction_enabled` 标记（脱敏/未脱敏）。
5. **清理**：
   - 删除未使用的 `RoutingLogRetentionPolicy` / `RoutingLogRedactionPolicy` / `RoutingLogSearchFilters`（若未使用）。
   - 删除 `RoutingLogRetentionService` 的 flag hack 与旧路由（若新设置路由取代）。

验收：

- 修改 `retention_days` 后，过期日志次日被清理；`routing_log` 不再无限增长。
- 开启脱敏后，新写入的 `user_query`/敏感字段为 `[REDACTED]`；关闭后恢复原样（仅影响新写入）。
- 管理端能看到每条日志是否脱敏。

### T3.2 审批洞察接线（推荐）

- 在 `ToolGovernanceView` 增加只读「审批洞察」页签（复用 `tool_governance:read` 权限，不新增权限点）。
- 新增前端 service：`getApprovalInsights({ days })` → `GET /admin/approval-insights`。
- 展示：allowlist 建议列表、连续拒绝信号、dry-run 说明；**不提供自动应用按钮**。
- 若后续要自动应用，走治理收敛计划的「草稿提案 → 低风险自治」，不要在本计划内直接改策略。

验收：

- 管理员能在工具治理页看到最近 90 天审批洞察。
- 页面明确标注「只读建议，不会自动修改策略」。

### T3.3 MCP 连通性探测接线

- 在 `AdminMcpView` 的列表行或编辑弹窗加「测试连接」按钮，调用 `probeAdminMcp`。
- 返回结果用可读文案展示（连通/失败原因/耗时）。
- 若不做，删除 `/admin/mcp/<id>/probe` 路由与 `probeAdminMcp` 封装，避免半套能力。

验收：

- 按钮点击后能看到真实探测结果；失败时显示后端原因，不吞异常。

### T3.4 OpenAPI 导入接线

- 在 `ToolsView` 加「导入 OpenAPI」入口（URL / 文件两个 tab），复用 `POST /admin/api-tools/import-url` / `import-file`。
- 表单字段：名称、URL 或文件、headers、overwrite、task_keywords。
- 导入成功后刷新列表并提示。
- 若不做，删除两条路由与 `ApiToolService.import_from_*_for_admin`，避免「后端能导入、前端找不到」的半套能力。

验收：

- 用一份真实 OpenAPI JSON 走通 URL 与文件导入；导入后的 provider 出现在工具列表并可被应用绑定。

### T3.5 路由策略变更预览/应用/回滚接线（按 D6）

在 `SuggestionsView.vue` 增加：

- 「预览变更」按钮 → `previewPolicyChange(id)`，展示 before/after diff 与影响。
- 「应用变更」按钮（仅 accepted 状态）→ `applyPolicyChange(id, previewData)`。
- 草稿列表与「回滚」按钮 → `listPolicyChanges` / `rollbackPolicyChange`。
- 权限沿用 `routing_log:update` 或现有路由治理权限，不新增权限点。

若治理收敛计划决定简化路由治理，则反向删除这些后端路由与 `RoutingPolicyChangeService`，保留 `accept`/`dismiss` 即可。

验收：

- 一条建议能走完「接受 → 预览 → 应用 → 回滚」，且每步有审计记录。
- 若删除，前端 `admin-routing-quality-suggestion.ts` 中无死导出。

### T3.6 应用导入/导出（按需）

- 若需要：在 `AppsView` 工具栏加「导入」「导出」按钮，复用 `/admin/apps/import` 与 `/admin/apps/<id>/export`；导出文件格式与 `AppService` 的 `format` 字段对齐。
- 若不需要：保留为运维 API，在 `docs/api/` 补一段说明（用途、格式、权限），并从前端 service 层删除对应死封装（若有）。
- 不要保持「后端有、前端无、文档也无」的状态。

### T3.7 低优先级接线/清理

- `generateAdminAppIconPreview`：若应用创建弹窗需要图标预览，接上；否则删除封装与后端 `/admin/apps/generate-icon-preview`（若确认无其他调用）。
- `openapiSchemaAssistantChat`：若 ToolsView 需要 schema 助手，接上；否则删除封装与后端对应路由（保留 MCP schema assistant）。
- `notification.deleteNotification`：若通知列表应有删除，接上；否则删除封装。
- `admin-model-pool.updateModelKey`：若模型 Key 编辑应支持更新，接上；否则删除。
- `admin-storage.listStorageConfigs` / `admin-system-knowledge.getSystemKnowledge` / `admin-roles.getRole` / `getAdminUser` / `getCustomerUser` 等：统一在阶段 4 批量清扫，能复用列表行数据的就删除。

## 6. 阶段 4：数据与迁移清理

> 所有迁移遵守 `api/internal/migration/graph_guard.py`：`down_revision` 指向已跟踪迁移、`revision` 全局唯一、单 head。迁移后运行 `python api/scripts/verify_migration_upgrade.py`（或仓库现有入口）。

### T4.1 `agent_metadata` 旧键迁移

- 新增迁移：把 `pool` → `primary_pool`、`tier` → `model_tier`，保留已有新键优先；删除旧键。
- 迁移前校验 `sub_pool_definition` 中的池 code（`general` / `code` / `translation` / `knowledge`）均存在。
- 增加测试：迁移后 4 条应用的新键正确；`normalize_agent_metadata` 不再丢弃池归属。

### T4.2 内置工具去重 + 唯一约束

- 新增迁移：删除 `(provider_id, name)` 重复行，保留 `created_at` 最早/`id` 最小的一条。
- 新增 `UNIQUE(provider_id, name)` 约束（若现有数据允许）。
- `BuiltinToolSyncService._upsert_tool()` 增加「发现多条时警告并收敛」的保护。
- 迁移后重启 API，确认 `ensure_builtin_tools` 不报错、工具列表不重复。

### T4.3 删除 7 张历史知识库空表

- 新增迁移 drop：`app_dataset_join`、`dataset_query`、`keyword_table`、`segment`、`process_rule`、`document`、`dataset`（按外键依赖顺序）。
- 迁移前确认全部 0 行、无 ORM 模型、无原生 SQL 引用；`dataset` 只有指向 `account` 的外键，无反向依赖。
- 保留历史建表迁移文件不动（只追加 drop 迁移）。

### T4.4 工作流广场字段清理（按 D3）

- 已执行（2026-10-24）：迁移 drop `workflow.is_public` / `workflow.published_at`；删除 `/workflows/<id>/share` 路由与 `WorkflowService.share_workflow_to_public`；删除 `admin_workflow_service` 中写 `is_public` 的分支与响应字段；同步删除 `workflow_schema.py`、`ui/src/models/workflow.ts` 中对应字段。`published_at` 经复核确认零读取点，一并删除。
- 若保留：在模型/接口注释与文档中标注「当前无广场，字段仅历史/未来预留」，并在管理端隐藏所有写入口（T2.4）。
- 注意：`workflow` 有 1 行 `is_public=true`；删除前列出并让管理员确认。

### T4.5 删除 `tool_invocation_audit` / `cost_policy` 表

- 与 T2.1 / T2.2 同批迁移；两表均无外键依赖，当前分别 0 行。
- 同步删除模型导入与 `__all__`。
- 迁移后运行审计脚本，确认零引用。

### T4.6 补注册 22 个公共 AI feature key

- 把清单中的 22 个键加入 `PublicAIFeatureService._BUILTIN_FEATURES`，按现有分类填写 `feature_category`、`fallback_tier`、`billable`。
- `ensure_builtin_features()` 启动时只补不删；现有 DB 行不应被覆盖（`source=custom` 保护）。
- 增加测试：`ensure_builtin_features()` 后 DB 键集合 ⊇ `_BUILTIN_FEATURES`；重复执行幂等。

### T4.7 清理未使用的路由日志实体/列（若未接线）

- 若 D4 选择不接线：删除 `routing_log.redaction_enabled` / `retention_expires_at` 列、`RoutingLogRetentionService`、`RoutingLogRedactionService`、相关 schema/route/UI 字段。
- 若接线：保留列并完成 T3.1。

## 7. 阶段 5：回归、文档与图谱

### T5.1 测试

- 后端：`pytest api/test/internal/service -q`、`pytest api/test/app/http -q`、迁移图守卫测试。
- 前端：`npx vitest run`、`npx vue-tsc --noEmit`、i18n parity 测试。
- 迁移：`python api/scripts/verify_migration_upgrade.py`（或现有入口）；确认单 head。
- 真实链路抽查：
  - 管理端：成本策略页已移除、工具治理页无空页签、工作流商店已移除；模型池档位仍可编辑。
  - 用户端：工作流预览仍可用；应用商店 fork 不受影响；聊天/审批不受影响。

### T5.2 文档

- `docs/prd/architecture-design.md`：删除 `FallbackManager` 等已删组件；修正「成本策略」描述指向 `model_tier_policy`。
- `docs/prd/memory-system/*`：把 `RepresentationRepulsion` 标注为设计稿/未实现，或随删除移除实现代码段。
- `docs/prd/product-vision.md`：更新第 14/15 行（工作流广场残留、Studio 入口）与相关能力状态；新增一行记录本次清理（如「2026-10-24 死接线清理：成本策略页/工具审计死表/工作流商店假上架/Agent 池双源」）。
- `docs/research/config-inventory.md`：登记已删除的配置项与死代码，避免未来重新引入。
- `docs/README.md`：本计划完成后，把本计划从「在途」移到 `docs/archive/superpowers-plans/`，更新索引。

### T5.3 知识图谱

- 代码改动完成后运行 `python -m graphify update .`。
- 若删除/重命名模块，确认 graph 报告中不再出现死节点。

## 8. 提交拆分建议

每个任务独立提交，中文 commit，便于回滚：

1. `chore(dead-code): 删除零调用后端服务与测试`
2. `chore(dead-code): 删除前端孤儿组件与死 hook`
3. `chore(admin): 移除成本策略空转页与 cost_policy 表`
4. `chore(admin): 工具治理审计改为真实 audit_log`
5. `chore(admin): 删除工具治理未消费字段`
6. `chore(admin): 移除工作流商店假上架与广场残留`
7. `fix(agent-pool): 路由字段收敛到 App.agent_metadata`
8. `feat(routing-log): 留存与脱敏接线`
9. `feat(admin): 审批洞察/MCP 探测/OpenAPI 导入接线`
10. `fix(data): agent_metadata 旧键与内置工具重复行迁移`
11. `chore(db): 删除历史知识库空表`
12. `chore(feature-config): 补注册 22 个公共 AI feature key`
13. `docs: 同步架构/产品状态与归档本计划`

## 9. 验收清单（Definition of Done）

- [ ] 审计脚本可重复运行，清单与本文一致；allowlist 中每项都有原因与复查日期。
- [ ] 6 个零调用后端模块已删除，全仓无生产引用。
- [ ] 16 个前端孤儿文件已删除，`vitest` / 类型检查通过。
- [ ] 成本策略页、工具治理审计页签、工具治理 3 字段、工作流商店上架、Agent 池双源、Studio 入口均已处置。
- [ ] 工作流广场残留（前端 service、不可达预览/Fork 分支、后端 PublicWorkflowService、is_public 写入口）已清理或明确保留理由。
- [ ] 路由日志留存/脱敏已接线，或已明确删除并文档化「不提供」。
- [ ] `agent_metadata` 4 条旧键已迁移；`builtin_tool` 重复行已清理并加唯一约束。
- [ ] 7 张历史空表已 drop；`tool_invocation_audit` / `cost_policy` 已 drop。
- [ ] 22 个公共 AI feature key 已注册并可自愈。
- [ ] 迁移单 head，`alembic upgrade head` 在全新库可跑通。
- [ ] 架构/产品/配置文档已同步；graphify 已更新。
