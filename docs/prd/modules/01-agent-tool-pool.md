# Agent 池与工具池设计

> 本文档为主架构文档的子模块，包含动态子集归集、Agent 池设计和工具池设计的完整内容。
>
> **主文档**: [architecture-design.md](../architecture-design.md)
> **相关模块**: [02-knowledge-base.md](./02-knowledge-base.md) | [03-orchestration-infra.md](./03-orchestration-infra.md)
>
> **定位说明**：编排主导权已由旧 Orchestrator 串行链路移交至 Conductor（指挥官）+ ExecutionCoordinatorService（见 [03-orchestration-infra.md](./03-orchestration-infra.md)）。本文档描述的 Agent 池/工具池组件（候选收集、策略过滤、排序、跨池子集构建、运行时挂载）是**被 Conductor / Orchestrator / ExecutionCoordinatorService 消费的候选收集与排序层**，不再包含主入口侧的路由/意图决策职责。池组件自身按确定性策略运行，不承担 LLM 编排决策。


---

## 8. 动态子集归集与策略过滤设计

### 8.1 为什么需要动态子集

编排决策层（Conductor/Orchestrator）或执行器为本次任务选定执行 Agent 时，如果直接面对完整 Agent 池和完整工具池，会产生四类系统性问题：

1. **上下文噪声**：大量无关 Agent/工具描述会降低模型选择准确率。
2. **权限风险**：普通用户或低权限 Agent 可能通过 Prompt 注入触发敏感工具。
3. **成本风险**：简单任务可能误选强模型 Agent 或高成本工具。
4. **运维风险**：工具和 Agent 数量增长后，路由不可解释、不可调优。

因此目标架构必须把“完整池”变成“本次任务可见子集”。编排层与执行器只在受控子集中做选择，而不是直接访问全量池。

> **实现备注**：真实实现中，动态子集归集由 `agent_pool_service.py` 承载——`AgentCandidateCollector`（候选收集）、`AgentPolicyFilter`（策略过滤）、`AgentRanker`（排序）、`CrossPoolAgentSubsetBuilder`（跨子池子集构建）均已实现；候选来源**已纳入 forked（含 draft 状态）Apps**（`agent_pool_service.py` `collect()`，`allow_draft=True`）。`AgentSubPoolRegistry`（`internal/entity/agent_pool_entity.py`）已落地；**不存在独立的 `AgentInventory` / `AgentPoolConfig` 实体**——池名与启停以 `sub_pool_definition` 为唯一字典，Agent 路由/风险/成本/优先级以 `App.agent_metadata` 为唯一事实源，管理端入口统一为 `/admin/pool-governance` 三个页签（池定义 / Agent 路由 / 工具策略）。仅 `AgentRouter` 未作为独立类存在——真实链路以"子池定义（`sub_pool_definition`）+ 候选收集/过滤/排序/裁剪"为骨架。

### 8.2 Agent 多子池归集流程

```text
Conductor / Orchestrator / ExecutionCoordinatorService（编排决策层）
  -> TaskContext（含 task_id / required_capabilities / agent_pool / model_tier 等）
  -> AgentCandidateCollector
  -> AgentPolicyFilter
  -> AgentRanker
  -> CrossPoolAgentSubsetBuilder
  -> 选定 Agent 交执行器（SingleAgentExecutor / MultiAgentExecutor）
```

> **编排层与池层边界**：流程起点是编排决策层的输出（如 `ConductorPlan` / `RoutingDecision` / `TaskPlan` 中的子任务），而非主入口内嵌的 `PoolIntentResolver → AgentSubPoolRegistry → AgentInventory` 串行。`agent_pool_service.py` 暴露给编排层的入口为 `CrossPoolAgentSubsetBuilder.build/build_subset`，内部完成候选收集 → 过滤 → 排序 → 裁剪。`PoolIntentResolver` 的实时调用仅残留在 `home_service.py`（`/home` 意图摘要路径，见 [03-orchestration-infra.md](./03-orchestration-infra.md) 13.6），不属于主入口调度主链路。

#### 8.2.1 Agent 子池注册与管理

编排层按子池元数据（`sub_pool_definition` 表，字段为 `pool_type`/`name`/`label`/`description`/`visible_to_user`/`default_capabilities`/`task_keywords`/`is_system`/`sort_order`/`enabled`）与任务信号选取子池范围，而不是先经独立 `AgentSubPoolRegistry` 归集再路由。`default_enabled` 已删除：它没有运行时读取点，池是否参与路由只看 `enabled` 与 `App.agent_metadata.enabled`。

管理多个 Agent 子池，而不是把所有 Agent 放进一个无差别大池。示例子池：

| 子池 | 示例 Agent | 适用任务 |
| --- | --- | --- |
| coding | UI Agent、前端 Agent、后端 Agent、测试 Agent、DevOps Agent | 写代码、改代码、部署、排错 |
| office | P 图 Agent、文档整理 Agent、PPT Agent、表格 Agent | 办公处理、文档整理、图片处理 |
| data | 数据分析 Agent、报表 Agent、SQL Agent | 数据查询、分析、可视化 |
| research | 搜索研究 Agent、行业分析 Agent、竞品分析 Agent | 调研、报告、资料整理 |
| customer_service | 客服 Agent、工单 Agent、FAQ Agent | 用户支持、售后、知识问答 |
| internal_admin | 运维 Agent、审计 Agent、系统管理 Agent | 管理员内部维护，不对普通用户自动开放 |

子池命中由编排层（Conductor 的 `agent_pool` 字段 / 旧链路 `PoolIntentResolver` 的输出）或 `AgentCandidateCollector.collect_by_pools` 的任务信号决定。一个需求可以命中多个子池，例如"P 图 + 写代码"同时命中 office 和 coding。

#### 8.2.2 池定义与 Agent 路由事实源

池治理只有两份事实源，不存在第三份台账：

| 层 | 承载 | 说明 |
| --- | --- | --- |
| 池定义 | `sub_pool_definition` | 池名、显示名、描述、类型（agent/tool）、启停、排序；Agent 池额外承载 `visible_to_user` / `default_capabilities` / `task_keywords`。Tool 池当前只使用名称、描述与启停。 |
| Agent 路由 | `App.agent_metadata`（JSONB） | `primary_pool` / `secondary_pools` / `capabilities` / `task_types` / `risk_level` / `cost_level` / `routing_priority` / `model_tier` / `enabled` 等；候选收集、策略过滤与排序只读这一份。 |

候选来源由 `AgentCandidateCollector` 在收集阶段确定，不再抽象为独立的 `AgentInventory` 类：

- public App。
- 本人自建 App（`App.account_id = 当前账号`）。
- forked（含 draft 状态）App。
- 内置轻量 Agent。
- 内置强推理 Agent。
- 深度思考 Agent。
- 外部 A2A Agent。

> 管理员在配置中心创建的 App 其 `account_id` 为 `NULL`（平台级资源，见迁移 `e0a1b2c3d4e5`），因此**只在 `is_public=True` 时**才作为候选被收集，不会因"管理员创建"而自动进入某个账号的候选集。

候选不直接暴露给模型，只作为受控子集的来源。

#### 8.2.3 AgentCandidateCollector

AgentCandidateCollector 负责按任务在相关 Agent 子池内分别召回候选 Agent。

召回信号包括：

- query 语义相似度。
- 编排层（Conductor）输出的 intent；`TaskClassifier` 仅服务首页等轻量场景，不再参与主路由。
- required_capabilities。
- task_types。
- complexity。
- input_modalities。
- 用户已分配应用。
- public 应用。
- 管理员指定默认 Agent。

> **实现备注**：`AgentCandidateCollector.collect()`（`agent_pool_service.py`）真实实现按 `public + own + forked` 三类来源收集，`forked` 来源调用 `_append_app_candidate(..., allow_draft=True)` 允许 draft 状态 App 进入候选。另提供 `collect_by_pools()`（按子池元数据收集）供上层使用。
>
> **`collect_raw()` 是治理链路的承重件（不可退化为 `collect()` 转发）**：它返回**保留 `app` ORM 对象**的候选（无 `app` 键的仅有内置 Agent），`AgentPolicyFilter` 依赖 `candidate["app"]` 读取 `app.status` / `app.is_public` 等字段执行硬过滤。其过滤循环开头是 `if app is None: accepted.append(candidate)`——一旦 `collect_raw()` 退化成 `collect()` 的序列化转发（序列化结果不含 `app`），**全部候选会被无条件放行**，`pool_not_visible` / `agent_disabled` / `risk_level_requires_confirmation` / `cost_level_exceeds_budget` 等规则集体静默失效。历史上 `collect_raw()` 曾被同类的第二个定义覆盖而长期失效，回归防护见 `test/internal/service/test_pool_governance_fixes.py::test_collect_raw_must_preserve_app_object`（刻意使用**真实 collector** 而非桩，避免再次被掩盖）。

输出示例：

```json
{
  "task_id": "task-1",
  "raw_candidates": [
    {
      "agent_id": "agent-a",
      "source": "own",
      "match_reason": "capability:data_analysis",
      "semantic_score": 0.82
    },
    {
      "agent_id": "agent-b",
      "source": "public",
      "match_reason": "description_similarity",
      "semantic_score": 0.76
    }
  ]
}
```

#### 8.2.4 AgentPolicyFilter

AgentPolicyFilter 负责做硬过滤。

过滤维度包括：

| 维度 | 说明 | 拒绝原因（代码实际取值） |
| --- | --- | --- |
| 来源授权 | 仅 `public` / `own` / `forked` 三种来源可进入候选 | `app_not_authorized` |
| 发布状态 | 非 `published` 不进入（`forked` 来源的 draft App 例外） | `app_not_published` |
| 子池可见性 | `internal_admin` 池不对普通用户可见 | `pool_not_visible` |
| 启用开关 | `metadata.enabled=False` 不进入候选 | `agent_disabled` |
| 风险等级 | 高风险 Agent 需确认流程才放行 | `risk_level_requires_confirmation` |
| 成本策略 | 超预算 Agent 被过滤 | `cost_level_exceeds_budget` |
| 输入能力 | 不支持图片/文件/长上下文的 Agent 不能处理对应任务 | `input_modality_not_supported` |
| 工具策略 | 任务需要工具但 Agent 不允许该工具类别时过滤 | `tool_category_not_allowed` |

**候选收集必须 fail closed**：`CrossPoolAgentSubsetBuilder.build()` 收集候选抛异常时，必须退化为**空候选**，不得回退到 `AgentPoolService.list_agents()` 这类"直读子池清单、不过滤、不按 account 隔离"的路径——那等于在异常时静默放行全部 Agent，使上表全部规则集体失效。该行为与工具侧 `build_tool_subset` 一致（异常即空候选），回归防护见 `test/internal/service/test_orchestrator_service.py::test_agent_candidate_collection_failure_fails_closed`。

过滤输出必须保留原因：

```json
{
  "filtered_out": [
    {
      "agent_id": "agent-x",
      "reason": "app_not_authorized"
    },
    {
      "agent_id": "agent-y",
      "reason": "cost_level_exceeds_budget"
    }
  ]
}
```

#### 8.2.5 AgentRanker

AgentRanker 对过滤后的候选排序。

排序信号包括：

- 能力匹配分。
- 语义匹配分。
- 历史成功率。
- 质量评分。
- 延迟。
- 成本。
- 管理员优先级。
- 最近失败率。

建议初始公式：

```text
score = capability_score * 0.35
      + semantic_score * 0.25
      + quality_score * 0.20
      + cost_score * 0.10
      + latency_score * 0.05
      + priority_score * 0.05
```

### 8.3 跨子池 Agent 子集输出

CrossPoolAgentSubsetBuilder 是池层的跨子池 Agent 子集构建工具。

> **实现备注（2026-10-29 统一后）**：`CrossPoolAgentSubsetBuilder`（`agent_pool_service.py`）保留为池层扩展工具，但**主路由不再调用**——ConductorPlan 直接输出每个子任务的 `agent_pool` / `required_capabilities`，执行层按池与能力解析。该构建器当前仅由池层测试/后续策略使用；若长期无生产接入点，应删除而不是继续扩展。

```json
{
  "task_id": "task-1",
  "matched_agent_pools": ["office", "coding"],
  "max_agent_count": 3,
  "selected_agents": [
    {
      "agent_id": "agent-image-editor",
      "pool": "office",
      "role": "image_processing",
      "model_tier": "vision",
      "allowed_tool_categories": ["mcp:image", "builtin:file"],
      "selection_reason": "matches image editing subtask"
    },
    {
      "agent_id": "agent-frontend",
      "pool": "coding",
      "role": "frontend_implementation",
      "model_tier": "strong",
      "allowed_tool_categories": ["mcp:code", "builtin:file"],
      "selection_reason": "matches landing page coding subtask"
    }
  ],
  "backup_agents": [
    {
      "agent_id": "agent-general-coding",
      "pool": "coding",
      "role": "fallback",
      "selection_reason": "public coding fallback"
    }
  ]
}
```

### 8.4 工具多子池归集流程

```text
编排决策层（Conductor / Orchestrator / 执行器）
  + TaskContext + SelectedAgent
  -> ToolCandidateCollector（tool_selector_service / tool_inventory_service）
  -> ToolPolicyFilter
  -> ToolRanker
  -> CrossPoolToolSubsetBuilder
  -> RuntimeToolMountService
```

> **实现备注**：真实实现中，工具候选侧由 `tool_selector_service.py`（ToolCandidateCollector）与 `tool_inventory_service.py` 承载，治理过滤由 [10.5.2](#1052-工具治理打通) 的 `RuntimeToolGovernanceGate` + `ToolPolicyFilter` 注入 `AppRuntimeService.build_runtime_tools_for_config`；`ToolSubPoolRegistry`（`internal/entity/tool_pool_entity.py`，已在 DI 容器注册）**已作为独立实现落地**；`AgentRouter` 未作为独立类存在。旧文档列出的 `PoolIntentResolver → ToolSubPoolRegistry → ToolInventory` 串行已不再是主链路。

#### 8.4.1 ToolSubPoolRegistry

ToolSubPoolRegistry 管理多个工具子池。MCP 只是工具子池的一种，不等同于 A2A。

示例子池：

| 子池 | 示例工具 | 适用任务 |
| --- | --- | --- |
| mcp | 搜索 MCP、图片 MCP、代码仓库 MCP、浏览器 MCP | 外部能力接入和标准化工具调用 |
| api | 企业业务 API、第三方服务 API | 业务系统集成 |
| builtin | 文件、代码执行、沙箱、格式转换 | 平台内置基础能力 |
| knowledge | 知识库检索、向量检索、文档问答 | 知识问答和资料检索 |
| workflow | 审批流、自动化流程、批处理流程 | 多步骤业务自动化 |
| sandbox_data | 临时数据库、临时文件、测试环境工具 | 用户任务沙箱内的数据操作 |
| internal_admin | 系统数据库、权限、租户、计费、运维工具 | 管理员内部维护，不对普通用户自动开放 |

#### 8.4.2 ToolInventory

ToolInventory 从相关工具子池读取可治理工具，来源包括：

- MCP Provider。
- API Tool。
- Builtin Tool。
- 知识库检索工具。
- 工作流工具。
- 沙箱数据工具。
- 内部业务工具。

ToolInventory 不直接暴露给 Agent。

#### 8.4.3 ToolCandidateCollector

ToolCandidateCollector 根据任务和 Agent 需求在相关工具子池内召回候选工具。

召回信号包括：

- task intent。
- required_capabilities。
- Agent.allowed_tool_categories。
- 工具 category。
- 工具 capabilities。
- 工具 description 语义相似度。
- 管理员推荐工具。
- 任务输入模态。

输出示例：

```json
{
  "agent_id": "agent-a",
  "raw_tool_candidates": [
    {
      "tool_id": "mcp-search-docs",
      "source": "public_mcp",
      "match_reason": "capability:document_search",
      "semantic_score": 0.88
    }
  ]
}
```

#### 8.4.4 ToolPolicyFilter

ToolPolicyFilter 是动态工具池的安全核心。

过滤维度包括：

| 维度 | 说明 |
| --- | --- |
| 用户权限 | 当前用户是否允许触发该工具 |
| Agent 权限 | 当前 Agent 是否允许使用该工具类别 |
| 工具风险 | sensitive/dangerous 默认不自动挂载 |
| 工具健康 | unhealthy/disabled 工具不挂载 |
| 成本限制 | 超预算工具不挂载 |
| 操作类型 | 写操作、外部通信、删除操作需要额外确认 |
| 数据范围 | 敏感数据工具需要更严格权限 |
| 输入 schema | 与任务输入不兼容的工具过滤 |

高风险工具处理策略（取值与 `internal/entity/tool_inventory_entity.py` 的 `RiskLevel` 一致）：

```text
safe / low / medium -> 可自动挂载
high -> 需权限过滤；requires_confirmation=True 时须经用户确认（allow_confirmation=False 则不挂载）
sensitive -> 默认不挂载，除非管理员策略显式允许（阶段2/3 阻断）
dangerous -> 一律不自动挂载（ToolPolicyFilter 直接拒绝；阶段2/3 阻断）
```

> **枚举说明**：运行时工具风险等级为 6 值 `safe/low/medium/high/sensitive/dangerous`
> （`RiskLevel`，唯一事实源 `RISK_LEVEL_VALUES`）；管理端页面下拉、
> `admin_tool_governance_schema` 校验与 `get_governance_stats` 分桶共用该常量。
> **Agent 风险等级不同**，仅 3 值 `safe/medium/high`（`AgentRiskLevel`），两者不可混用。

#### 8.4.5 ToolRanker

ToolRanker 对候选工具排序。

排序信号包括：

- 能力匹配分。
- 语义匹配分。
- 工具成功率。
- 平均延迟。
- 成本等级。
- 健康状态。
- 管理员推荐权重。
- 最近失败率。

#### 8.4.6 工具↔子池成员与执行位置过滤（local_device）

工具侧此前只有「候选池」分类（`ToolSubPoolRegistry` 的 general/mcp/api/builtin/...），**没有「哪些工具需要用户设备执行」的归属**。后果：云端会话（`execution_target=cloud`）照样把 `os_terminal` / `os_file_task` / `computer_action` 等本机工具装配给模型，模型误选后工具返回 `device_required`，整轮停摆（I-010）。

落地方式（复用既有池架构，不新建机制）：

| 层 | 实现 | 说明 |
| --- | --- | --- |
| 池定义 | `sub_pool_definition(pool_type='tool', name='local_device', label='本地工具集', is_system=true)` | 迁移 `7d3f9a1c5e2b_tool_sub_pool_member.py` 播种 |
| 成员关系 | `tool_sub_pool_member`（`sub_pool_id` FK CASCADE + `tool_kind` + `tool_name`，唯一约束 `uq_tool_sub_pool_member_binding`，索引 `tool_sub_pool_member_tool_idx`） | 模型 `internal/model/tool_sub_pool_member.py` |
| 查询服务 | `ToolSubPoolService`（`internal/service/tool_sub_pool_service.py`）：`list_tool_names_in_pool` / `list_pool_names_for_tool` / `is_tool_local_device` | 查询失败记 warning 并返回空集合/False，不阻断装配 |
| 过滤入口 | `filter_tools_for_execution_target(tools, execution_target)`（同文件，唯一过滤入口） | 云端剔除 local_device 成员；设备/未注入目标原样返回；池查询故障时不过滤（fail-open） |

本机工具清单唯一权威是 `internal/entity/tool_pool_entity.py` 的 `LOCAL_DEVICE_TOOL_NAMES`：`os_*`（system_inspect / disk_cleanup / disk_defrag / clipboard / terminal / recycle_bin / snapshot / workspace_scope / app_mover / file_task / notify / **elevated** / system_control）、`video_deconstruct`、`computer_action`。云端沙箱可用的 `execute_code` / `browser_action` 不在池内。

> ⚠️ **新增 host_os 工具必须同步该清单**。2026-12-09 实测事故：`os_elevated`（12-03 新增）漏登记 → 云端会话只剔除其他 13 个，它漏网 → 模型申请本机命令能力时拿到提权工具并弹「按需提权」审批。
> 守卫：`test/internal/service/test_local_device_pool_membership.py` **遍历 `providers/host_os/` 目录的 yaml 自动比对**清单，新增工具漏登记直接失败；同时反向断言清单无已删除工具的死名、云端可用工具不得进池。
> DB 侧成员由 `ToolSubPoolService.ensure_local_device_pool()` 启动幂等自愈补齐。

接线位置（每条装配路径都必须传执行目标）：

- `AppRuntimeService.build_runtime_tools_for_config(..., execution_target=...)`：显式参数优先，缺省回退 `runtime_context["execution_target"]`；两者都没有（历史后台链路）不过滤。过滤发生在 **governance_gate 之前**，被剔除的本机工具不占治理预算/审计决策。
- `AppRuntimeService.build_runtime_tools(...)`：App 运行（调试 / WebApp / 微信 / OpenAPI / A2A / Agent 绑定）没有会话级设备选择，`create_runtime_agent` 统一写 `ExecutionTarget.cloud()`，因此该方法未显式传目标时按云端过滤。
- `web_app_service` / `wechat_service` / `openapi_service`：直接调用静态构建入口，显式传 `ExecutionTarget.cloud()`。
- `AssistantAgentService._mount_runtime_tools(...)`：助手主链路 + 多智能体子任务自检索 + `request_more_tools` 按需追加共用的唯一挂载入口，所有 return 路径都过 `filter_tools_for_execution_target`；`execution_target` 沿 `_build_subtask_tool_resolver` / `_build_extra_tool_provider` / `_build_subagent_identity_resolver` 透传。
- `SubAgentIdentityService.resolve(..., execution_target=...)`：子代理继承宿主执行目标（缺省回退 `current_execution_target()`），其 `build_runtime_tools_for_config` 调用同样过滤。

**为什么放在装配而非工具内部**：工具实现仍需支持设备执行，过滤只决定「本轮模型看不看得见」；工具内部的 `device_target_or_error` 守卫保持不变，作为调用期第二道防线（不是第二套过滤机制）。

#### 8.4.7 本机目录授权（安全根 → 会话工作区）

路径边界判定**唯一权威在桌面端 worker**（`yujianwo-worker.exe`，源码不在本仓；`OS_AUTOMATION_SAFE_ROOT` 环境变量传入安全根）。只有它知道该机器的盘符布局与「安全根 ∪ 会话授权根」叠加后的真实边界。

| 层 | 职责 | 位置 |
| --- | --- | --- |
| 授权存储 | `session_workspace_scope` 表 + `SessionScopeService.grant/list_active_roots/revoke` | `internal/service/session_scope_service.py` |
| 授权申请 | `os_workspace_scope` 工具（每次调用需用户确认） | `providers/host_os/os_workspace_scope.py` |
| 授权注入 | `_inject_session_scopes(payload)`：把活跃根写入 `payload.session_scopes` 下发给 worker | `providers/worker_client.py` |
| 判定 | worker 校验目标路径是否在 `safe_root ∪ session_scopes` 内 | 桌面端二进制 |
| **信号转译** | worker 的越界结果 → `error_code=needs_scope_grant` + `scope_path` + 申请指引 | `internal/service/host_scope_guard.py`（唯一入口，挂 `call_host_worker`/`stream_host_worker` 出口） |

**worker 的越界返回有 3 种形态**（2026-12-09 逐端点实测），API 侧必须全部覆盖：

| 端点 | 返回 |
| --- | --- |
| `/exec`, `/exec_stream` | 结构化 `{"needs_scope_grant": true, "path": ...}`（已完整） |
| `/file` (list) | 裸文本「目录越界（安全根 X）」 |
| `/file` (read/search)、`/snapshot` | 裸文本「路径超出允许目录: X」 |

不覆盖的后果：模型看到裸错误只会重试或改用终端绕（实测 28 次 os_terminal 扫全盘）。新增 worker 端点若引入新文案，**必须补进 `SCOPE_VIOLATION_MARKERS` 并加测试**。

**已知设计限制**：`os_terminal` 只约束 `working_dir`，**命令内容里的路径不受安全根限制**（shell 固有特性，无法可靠解析）。工具描述与提示词第 19 条已明确写出，并引导模型优先用 `os_file_task`（路径逐次校验、越界给授权提示）。

`os_terminal` 的 `working_dir` 越界是**拒绝**（返回 needs_scope_grant），不是静默回退；`cwd` 与请求不一致时 `host_scope_guard.annotate_cwd_fallback` 会追加显式 `notice`（命令已执行，不掩盖事实）。

### 8.5 跨子池工具子集输出

CrossPoolToolSubsetBuilder 输出本次 Agent 可见的跨子池工具子集。

```json
{
  "agent_id": "agent-frontend",
  "matched_tool_pools": ["mcp", "builtin"],
  "max_tool_count": 5,
  "selected_tools": [
    {
      "tool_id": "mcp-code-repo-search",
      "pool": "mcp",
      "runtime_name": "search_code_repo",
      "risk_level": "safe",
      "mount_reason": "matches frontend implementation task",
      "permission_granted_by": "public_tool_policy"
    },
    {
      "tool_id": "builtin-file-writer",
      "pool": "builtin",
      "runtime_name": "write_project_file",
      "risk_level": "medium",
      "mount_reason": "required for sandbox/project file output",
      "permission_granted_by": "sandbox_scope_policy"
    }
  ],
  "filtered_out_tools": [
    {
      "tool_id": "internal-delete-system-record",
      "pool": "internal_admin",
      "reason": "internal_admin_tool_not_allowed_for_user_task"
    }
  ]
}
```

### 8.6 RuntimeToolMountService

RuntimeToolMountService 负责把工具子集转换成 Agent 可调用的运行时工具。

职责包括：

- 将 MCP tool 转成 LangChain tool。
- 将 API tool 转成统一 tool interface。
- 将知识库检索封装成 retrieval tool。
- 合并 App 预绑定工具和动态工具。
- 去重。
- 控制最大工具数量。
- 生成工具调用审计上下文。

运行时挂载原则：

```text
Agent 只能看到本次挂载的工具，不知道完整工具子池集合。
```

**multi_agent 子任务的工具子集逐子任务解析**：`MultiAgentExecutor` 通过注入的 `subtask_tool_resolver`（由 `assistant_agent_service._build_subtask_tool_resolver` 构造）为每个子任务按**其自身 `description`** 调用同一入口 `OrchestratorService.build_tool_subset`，再交给本服务挂载，因此每个子任务看到的是各自相关的工具集（而非所有子任务共用主链路工具集）。resolver 为空或抛错时回退主链路工具集（fail safe）。

**执行中按需追加（request_more_tools）**：子任务开始前已按描述挂载一批工具；若执行中发现仍不够用，子代理可调用运行时注入的元工具 `request_more_tools`（`internal/core/agent/meta_tools/request_more_tools.py`）按能力描述再申请一批。追加路径与上述同源：`OrchestratorService.build_tool_subset`（唯一选择入口）→ `RuntimeToolMountService`（唯一治理入口）→ 由 `AgentTaskExecutor._attach_meta_tools` 写回 `agent.agent_config.tools`，本次执行的后续轮次即生效。provider 由 `assistant_agent_service._build_extra_tool_provider` 构造并注入（`AgentTaskExecutor.extra_tool_provider`，经 `MultiAgentExecutor` / `SingleAgentExecutor` 传递），**不经过指挥官**；工具池无匹配能力时明确告知缺什么能力。该元工具不属于 builtin provider 注册体系（无需 `.yaml` / `providers.yaml` 登记）。

### 8.7 执行前约束与执行后校验

在 Agent 执行前，需要固化三类约束：

```text
AllowedAgents
AllowedTools
BudgetAndRiskPolicy
```

执行后需要校验：

- Agent 是否调用了授权工具。
- 工具调用是否超预算。
- 是否出现高风险输出。
- 是否有工具失败。
- 结果是否满足任务要求。
- 是否需要 fallback 或升级模型。

这意味着调度系统不是"把工具交给 Agent 后就结束"，而是必须闭环控制（执行闭环由 [ExecutionCoordinatorService](./03-orchestration-infra.md) 承担）：

```text
编排规划 -> 约束 -> 执行 -> 校验 -> 汇总 -> 记录
```

其中"校验"包含 ExecutionCoordinatorService 的执行快照（`subtask_registry.snapshot`）、失败子任务收集与 `plan_repairer` 修复（Conductor `repair_plan`），"汇总"由 ResultSynthesizer 承担。



## 9. Agent 池设计

### 9.1 Agent 元数据

每个 Agent 需要新增或补充以下元数据：

| 字段 | 说明 | 示例 |
| --- | --- | --- |
| capabilities | 能力标签 | `research`, `coding`, `summarization`, `data_analysis` |
| task_types | 适合任务类型 | `qa`, `analysis`, `workflow`, `tool_use` |
| complexity_level | 适合复杂度 | `simple`, `medium`, `complex` |
| model_tier | 默认模型档位 | 模型池档位码 `1`, `2`, `3`（见 03-orchestration-infra.md §12.1） |
| cost_level | 成本等级 | `low`, `medium`, `high` |
| routing_priority | 路由优先级 | 0-100 |
| allowed_tool_categories | 可用工具类别 | `search`, `mcp`, `knowledge`, `database` |
| risk_level | Agent 风险等级 | `safe`, `medium`, `high` |
| enabled | 是否启用 | `true` / `false`（`false` 时被过滤为 `agent_disabled`） |
| quality_score | 历史质量评分 | 0-1 |
| success_rate | 历史成功率 | 0-1 |
| latency_p95 | P95 延迟 | 毫秒 |
| preset_prompt | Agent 预设提示词 | 存储在 AppConfig.preset_prompt，定义 Agent 的角色、行为规范和输出要求 |

> **prompt 字段说明**：Agent 的提示词不在池表中，而在 AppConfig.preset_prompt 字段（Text 类型）。运行时由 app_service.py 组装到 AGENT_SYSTEM_PROMPT_TEMPLATE 模板中。池治理页面不直接编辑 prompt，但应展示 prompt 摘要供管理员理解 Agent 定位。

### 9.2 Agent 子池设计

Agent 池不是一个单独的大池，而是由多个面向领域和能力的小池组成。每个子池可以独立配置准入规则、默认模型、质量指标、工具类别和管理员负责人。

子池分类不需要第一阶段自动生成，先由管理员在配置中心手动分配和打标签。管理员创建或编辑 Agent 时，需要选择主子池，并可附加多个辅助子池标签。系统路由只读取这些结构化标签，不在早期依赖自动聚类。

推荐初始子池：

| 子池 | 说明 | 示例 Agent |
| --- | --- | --- |
| coding | 编程、工程、测试、部署 | UI、前端、后端、测试、DevOps |
| office | 办公、文档、图片、表格、PPT | P 图、文档整理、表格分析、PPT 制作 |
| data | 数据处理和分析 | SQL、报表、可视化、指标分析 |
| research | 检索、调研、分析报告 | 搜索研究、行业分析、竞品分析 |
| workflow | 多步骤业务执行 | 审批、工单、流程自动化 |
| internal_admin | 系统内部维护 | 运维、审计、租户管理、计费排查 |

internal_admin 子池默认只对管理员和系统内部流程开放，不参与普通用户自动路由。

> **`internal_admin` 池的消费方（2026-09 已接线）**：该子池此前为"预留未接线"。P1b 起，管理端 Agent 治理链路（`api/internal/service/admin_agent_execution_service.py`）是其消费方——它经 `AdminAgentPrincipal` 携带管理端身份执行板块动作。与用户端 Agent 候选收集（`AgentCandidateCollector`）是**两条互不交叉的链路**：用户端链路按 `account_id` 隔离、走 `AgentPolicyFilter`；管理端链路按 `admin_user_id` 隔离、走板块动作注册表（`api/internal/core/admin_agent_boards.py`）。两条链路的候选/授权来源不同，不可互相替代。

> **P2 起对话链路也是消费方（2026-09-17）**：管理端 Agent 的**对话式入口**
> （`api/internal/service/admin_agent_chat_service.py`）同样装配白名单式板块工具
> （`admin_agent_chat_tools.build_board_tools`，每板块一个工具），复用同一条执行层
> （`AdminAgentExecutionService.run`）与同一套板块动作注册表。它仍属**管理端链路**，
> 按 `admin_user_id` 隔离，**不进入**用户端候选收集（`AgentCandidateCollector`）。
>
> 另注：P2 的**预置 Agent 不落 Agent 池**——池成员是用户端 `app`（路由信息在 `App.agent_metadata`）
> 且无授权字段，而治理 Agent 的授权（`granted_permissions` / `automation_policy`）
> 挂在 `admin_agent` 表；塞进池只能伪造 `app` 行，正好落进用户端候选域。故预置落
> `admin_agent`（`builtin_key` 幂等键），池继续只做用户端 App 的候选/可见性路由。

> **定时唤醒与自治调度（2026-09-26 已接线）**：管理端 Agent 的**周期执行**经由统一的
> `schedule_task` 表与 `ScheduleTaskService`（与用户端定时任务同一张表、同一 service，
> 非平行实现）。绑定 `admin_agent_id` 的任务按 `task_type` 分两条通道：
>
> - `admin_agent_chat`（默认）：执行走 `AdminAgentChatService.chat`，具备记忆召回/写入与
>   板块工具循环，能推进多步骤任务；记忆主体键为 `MemoryOwnerKey.for_admin(admin_user_id, agent_id=...)`（每 Agent 一份，与管理员自身记忆隔离）。
> - `admin_agent_execution`（显式 `admin_agent_chat=False`）：按 `input_params` 的
>   `{board, action, payload}` 执行单个板块动作。
>
> **只读巡检板块（2026-11-20 补）**：`routing_log`（`list`，权限 `routing_log:read`）此前权限点已存在但板块未登记——Agent「有权限无动作」，无法回答「模型怎么选的/有无降级」。现登记并复用 `RoutingLogService.page`（列表视图已裁剪大字段），Agent 实测可读 total 并给出降级判断。另有 `audit`（`list`/`overview`）、`builtin_tool`、`app`、`workflow`、`memory` 等只读板块。
>
> **Agent 自治能力**：`BOARD_ACTIONS` 登记了 `schedule_task` 板块（`list` / `create` / `delete`，
> 不开 `update`），经 `build_board_tools` 为 Agent 生成 `admin_schedule_task` 工具，使其可在
> 对话内自建/删除定时任务，构成"无人值守自拉起"闭环。安全依赖既有机制：删除走
> `RecycleBinService`（可恢复）；"改任务"以"删旧的 + 建新的"表达（两步均在回收站覆盖内）；
> 成本由 `AdminAgentBudgetGate` 兜底。
>
> **前提（重要）**：该自治闭环需把 `schedule_task` 板块的 `automation_policy` 配为
> `autonomous`。`supervised` 档下 `create` / `delete` 会转成变更草稿（`AdminChangeDraftService`），
> 但**通用草稿目前只有服务层 `apply_draft`、无 admin 路由调用方**（admin 端现有 apply 路由是
> 路由板专用的 `RoutingPolicyChangeService`），草稿无法人工落地——这是既有架构缺口，
> `builtin_tool` 板块同样受影响，非本次引入。`list`（只读）不受档位限制，任何档位均可直接执行。
>
> **预算闸门（`admin_agent.budget_config`）**：`daily_executions` / `monthly_executions` /
> `daily_tokens` / `monthly_tokens` 为日/月周期额度（入口 `check_and_record` 一次性校验）；
> `per_run_tokens` 为**单次唤醒** token 硬顶，在 `AdminAgentChatService._run_tool_loop` 内
> **逐轮累计、超顶即中断**（抛 `FailException`），并把剩余额度注入 system prompt 引导 Agent
> 主动安排下次唤醒，避免空烧。token 用量经 `usage_state`（调用局部，不挂单例 self）累计后
> 由 `record_usage` 记账（`executions_delta=0`，不与入口的 executions 计数重复）。

### 9.3 Agent 来源

Agent 池第一阶段复用现有 App：

- public App。
- 本人自建 App。
- 本人从应用商店添加（fork）的 App。

> `visibility` 并非 `agent_metadata` 的输入字段，而是 `AgentPolicyFilter` 序列化候选时的**派生输出**：`app.is_public` 为真则 `"public"`，否则 `"private"`（取值只有这两个）。历史上的 `assigned` 来源随 `AppAssignment` 表一并下线，不再存在。

后续可以扩展：

- 专用内置 Agent。
- 工作流 Agent。
- 工具型 Agent。
- 外部 A2A Agent。

每个 Agent 必须归属至少一个子池，允许多个子池标签，但需要一个主子池用于运营统计。

质量评分和推荐权重第一阶段也先由管理员手动维护。后续当路由日志、用户反馈、成功率、失败率、耗时和成本数据积累足够后，再逐步引入自动评分或半自动建议。

### 9.3.1 平台级资产：归属、保护与管理端读取（2026-10-25）

产品规则：**资产归属平台，用户只使用不拥有**。平台级 App 的 `account_id` 为 `NULL`，
只由管理员创建/发布；`is_public=true` 才进入路由池。

**系统内置保护（app.is_system / workflow.is_system）**：

| 资源 | 被拦截的操作 | 实现点 |
|---|---|---|
| App | 下架、批量下架、删除、改配置、分享/取消分享到广场 | `AdminAppService._ensure_not_system` + `batch_delete_apps` + `public_app_service.share/unshare` |
| Workflow | 下架、批量下架、删除、回滚、更新状态（下发 draft/offline 等同下架） | `AdminWorkflowService.offline_workflow / batch_offline_workflows / update_workflow` + `WorkflowService.delete_workflow_for_admin / rollback_workflow_version_for_admin` |

- **唯一绕行口**：`PUT /admin/apps/<id>/system-protection`、
  `PUT /admin/workflows/<id>/system-protection`——三重门槛（仅 `super_admin` +
  必填 `reason` + 写 `AuditLog`，action 为 `*.system_protection.disable|enable`），
  刻意不提供界面按钮，避免被顺手解除。
- 管理端列表序列化暴露 `is_system`，前端展示「系统内置」标签并禁用下架/删除/批量勾选。

**平台级资源的管理端读取**（`account_id=NULL` 没有归属账号，不能走"以归属账号执行"）：

- `GET /admin/apps/<id>/published-config` → `_build_published_config(app)`
- `GET /admin/apps/<id>/versions` → `_build_versions(app, current_account_id=app.account_id)`（平台级为 `None`，按平台作用域展示）
- `GET /admin/apps/<id>/app-analysis` → `_build_app_analysis(app)`
- `POST /admin/apps/<id>/published-config/regenerate-web-app-token` → `AppIconService.regenerate_web_app_token_for_admin()`

四者均为「同一构建实现 + 两条入口」（用户入口带归属校验、admin 入口不带），
禁止各写一份；`AppService.get_app_for_admin()` 是跨服务复用的公开加载口。

**应用商店 fork 的复制完整性**（`PublicAppService.fork_public_app`）：

- App 级：`app_type`、`agent_metadata` 一并复制——否则 agent 型副本退化为 chatbot。
- 配置级：`mcp_tool_snapshots`、`skills`、`agent_bindings`、`embedding_model_id` 与应用配置
  全字段对齐；`workflows` / `knowledge_base_ids` / `agent_bindings` 等引用由发布时的
  统一校验按作用域过滤（发布是唯一校验权威）。
- **workflow 型应用已不存在**：`app_type=workflow` 于 2026-12-04 下线（连同其
  `app_config_version.workflow_id` 绑定列），工作流只作为组件被 `wf_*` 工具调用。

**工作流状态枚举**：`WorkflowStatus` 为 `draft / published / offline`。`offline` 早已由
管理端下架链路写入 DB（运行期只认 `published`），2026-10-25 补齐枚举值以消除越界字面量。

### 9.4 Agent 路由/选择策略

> **现状说明**：本文档早期版本设想的独立 `AgentRouter` 模块已被替代。真实链路中，Agent 的最终选定由**唯一决策引擎 Conductor** 完成：通过单次 LLM `ConductorPlan` 输出每个子任务的 `agent_pool` / `required_capabilities` / `model_tier` 等字段，再由执行层按池与能力解析；**旧 Orchestrator 规则链路已于 2026-10-29 物理删除**。池层组件（`AgentCandidateCollector` / `AgentPolicyFilter` / `AgentRanker`）仍服务首页推荐等场景，不再承担主路由的候选裁剪。因此“路由策略”需要综合的信号包括：

- 用户问题语义。
- 编排层给出的任务类型（intent）。
- 复杂度（ConductorPlan.complexity；TaskClassifier 仅首页场景）。
- Agent 能力标签。
- Agent 模型档位。
- Agent 成本等级。
- 用户权限。
- 历史成功率。
- 近期健康状态。

确定性排序公式见 8.2.5 `AgentRanker`，硬过滤见 8.2.4 `AgentPolicyFilter`。需要说明：真实实现中 `AgentRanker`/`AgentPolicyFilter` 与早期设计同构但并入 `agent_pool_service.py` 统一管理（见 8.2），并非独立分散的服务文件。



## 9A. 工具获取架构：预挂载核心集 + 能力域目录 + 按需挂载（2026-10-11）

**要解决的问题**：工具池每轮只把极少数工具挂进提示词（`cost_policy.max_tool_count`：
简单 3 / 中等 6 / 复杂 10 / 低预算 4），而"缺工具"的兜底手段是**继续往预挂载里硬编码**——
预挂载一度涨到 **36 个工具、约 13,375 tokens 的 JSON schema**（每轮都在提示词里），
且能力上限由"谁被写进预挂载"决定，而不是由工具池决定。实测症状：文档导出这类任务
只能靠 `execute_code` 在沙箱里绕远路；新能力不硬编码就等于不存在。

**目标**：新增工具**零改代码**即可被发现、被调用；提示词成本随工具总量增长保持可控。

### 9A.1 三层结构

| 层 | 内容 | 成本 | 说明 |
|---|---|---|---|
| ① 预挂载核心集 | 几乎每个请求都会用到的内置工具（本机读写/文件中心/搜索/沙箱/待办/记忆/技能详情/元工具） | 16 个工具 ≈ 5.7k tokens | 判据见 `assistant_agent_service._ON_DEMAND_BUILTIN_TOOLS` 的反面：**只有确认"处处需要"才进核心集** |
| ② 工具目录（完整清单） | **一行一个工具「名字：用途」，按域分组 + 固定排序**；行数由 admin `global_control_config.model_routing.tool_awareness_max_tools` 控制（默认 120） | 默认约 3–4k tokens（可调） | **2026-10-19 取代旧的「能力域目录（域+数量+4 个代表名）」**：旧结构只给域摘要，模型看不到完整清单，只能「申请—试探—再用」（实测一轮 **28 次申请**、单轮 17 分钟）——为省这点 token 反而多烧几轮对话。旧字段 `capability_index` 已删除（零消费方，不留孤儿数据）。**2026-11-03 静态化**：目录不再标注「已挂载」、不再注入「近失候选」，并按域/工具名固定排序——这三类信息随 query 变化会让 system 工具块每轮不同，provider 前缀缓存无法复用；本轮可调用工具由 `tools` 参数本身表达 |
| ③ 近失候选 | 不再进入 system prompt | 0 | 原 `tool_awareness_near_miss` 配置已随静态化删除（配了不生效的配置不留）。工具申请仍由 `request_more_tools` 按能力描述触发，模型可依据完整目录判断该申请什么 |

净效果：2026-10-11 那次把预挂载 36→16、schema 13.4k→6.9k tokens；2026-10-19 起披露段恢复**完整目录**但受 admin 预算约束——「披露成本 vs 申请往返成本」由运营按实际任务权衡，**代码不再写死行数**。

### 9A.2 按需挂载（唯一机制）

- Agent 用 `request_more_tools(query)` 按**能力描述**申请 → `OrchestratorService.build_tool_subset`
  （唯一权威选择入口）→ `_mount_runtime_tools` → `_load_non_mcp_tool` **同一实例化路径**。
- **上下文必须贯通**：`_build_tool_context` 产出的账号/设备/会话/消息上下文，经
  `_filter_tool_factory_params` 按工厂签名过滤后注入。否则产物类工具（导出文档、图片编辑、
  视频渲染）拿不到 account_id / message_id，按需挂载会静默变成残废工具。
- 新增工具**无需改本表**：工具在 DB/注册表登记后自动进入候选池与能力域目录；
  只有"确认处处需要"才把它加进核心集（或从 `_ON_DEMAND_BUILTIN_TOOLS` 移除）。
- **不新建第二个检索元工具**：`request_more_tools` 就是"检索平台工具目录并按需挂载"的
  唯一入口（与 `subtask_tool_resolver` 同源，禁止平行机制）。

### 9A.3 排序与纪律（提示词层）

- **同能力时原生工具优先于提示词型技能**：`executor_type=prompt` 的技能没有执行体
  （本质是教模型写脚本），历史观感「有原生工具却一直用沙箱」正源于此
  （「导出成 Word」命中 docx 提示词技能 → 模型去沙箱跑脚本）。选择器按
  「原生/可执行型 → 提示词型」稳定排序，`executor_type` 随技能候选透传。
- **关键词强弱分离**：`task_keywords`/`tool_name`（高精度）占满预算时保持零 LLM 调用；
  只有 `description` 子串（宽松）命中时 **LLM 语义选择优先**，宽松命中仅在预算有剩时补位。
- **提示词纪律**（`_build_tool_awareness_section`）：优先原生工具；目录里的工具需先申请；
  确实无对应能力时如实告知，不得用近似工具假装完成。

### 9A.4 实测（2026-10-11）

- 预挂载 36 → 16 个工具，schema 13,375 → 5,677 tokens；披露段 1,237 tokens。
- 「导出成 Word」→ 工具池选中并挂载 `export_document`（按需挂载，带账号上下文）→ 产物落
  文件中心「产物/」并给出下载链接。
- 能力域目录实测 54 个域（开发 36 / 协作 28 / 设计 21 / Atlas Cloud 视频 13 / GitHub 11 …）。

### 9A.5 完整目录 + 兜底链 + 申请记忆（2026-10-19）

**改了什么**（`assistant_agent_service._build_tool_awareness_section` / `orchestrator_service._attach_tool_awareness`）：

1. **完整工具目录（软预算，不是硬截断）**：`tool_subset.tool_catalog` =
   `[{name, description, domain, source_type}]`（上限 300 条防极端情况），渲染成
   「按来源分组、一行一个 `名字：用途`」，已挂载的标 `（已挂载）`。行数规则（`_render_tool_catalog`）：
   - 总量 ≤ **初始目标**（`tool_awareness_max_tools`，默认 120）→ 全量渲染，并把省下的行数
     **换成更完整的用途**（最多 2×/160 字）；
   - 初始目标 < 总量 ≤ `min(初始 × 扩展倍数, 安全上限)`（默认 120×3=360 / 400）→
     **自动扩展到全量**，段首注明「已自动扩展到全量、无遗漏」；
   - 超过安全上限 → 按**整域**装载（绝不把一个域切一半），未装载的域各给一行
     「另有 N 个（示例…）」，模型仍可按能力申请。
   **语义说明**：这几个数字是「初始目标 / 软预算」，硬指标会直接影响结果精度（清单被砍半 →
   模型看不见可用工具 → 反复申请或猜）。`tool_awareness_hard_ceiling` 只用于防极端工具量
   撑爆上下文，不是精度裁剪线。
2. **可执行兜底链（写进提示词纪律，按顺序）**：原生工具 → 申请补充（换个说法可再申请一次）→
   通用手段兜底（`os_terminal` / `execute_code`）→ **仍做不到就不执行**，让回答里独立成行出现
   `无法完成：<原因>` 并停止。禁止用近似工具假装完成、禁止反复重试同一件事。
3. **申请记忆（同一轮内）**：`_build_extra_tool_provider` 用闭包记录「能力描述 → 当时拿到的工具名」。
   同一句描述再次申请时**直接回放结果**（省一次选择器 LLM 调用），并提示改用别的说法或走兜底；
   无匹配时返回三步处置指引（换说法 / 终端兜底 / 如实上报），不再只说「没有匹配」。
4. **候选收集缓存**：`ToolCandidateCollector.collect()` 增 30s 进程内缓存（按账号，浅拷贝返回，
   上限 64 账号，`reset_collect_cache()` 供测试/运维清理）。它被「主链路路由 + 每个子任务自检索 +
   每次申请」三处调用，原先每次打 9 类数据源。
5. **失败如实上报贯通**：`blocked/blocking_reason` 此前在 `AgentResultNormalizer` 被丢弃、在合成器里
   被当作有效结果、在子任务卡片上显示 `completed`——现在三处都按失败处理：合成器把 blocked 结果
   排除出有效产出，全部子任务都 blocked 时输出「这次没能完成，原因如下：…」（不再套「稍后重试」），
   卡片状态置 `failed` 并带上阻断原因。

**为什么改成"多给清单"**：一次披露约 3–4k tokens；而披露不足时，模型一轮能申请 28 次（每次至少一次
选择器调用 + 一轮 LLM 往返），单轮实测 17 分钟——**省 token 的代价是多花几十倍**。预算放在 admin，
由运营按任务分布调，而不是写死在代码里。

### 9A.5 prompt-only 技能：指引加载器（按需注入，2026-10-14 补齐）

`executor_type=prompt` 的技能没有执行体（正文 `skill.md` 是给模型的指引），此前**既无执行工具也无加载入口**——工具池选中后 `SkillToolFactory` 返回空（只展开 scf），正文在对话链路不可达；而 Agent 侧早已实现「加载器结果 → 当轮注入 → 身份去重 → 租约回收」的完整消费端（`FunctionCallAgent._tools_node` 的 `pending_skill_prompts` 链路 + `prompt_only_skill_wrapper` 包装文案），唯独缺生产端的加载器工具。

2026-10-14 补齐生产端：选中后由 `assistant_agent_service._load_skill_tools` 构造指引加载器（`internal/core/skills/prompt_only_loader.build_prompt_only_loader_tool`）：

| 项 | 值 |
| --- | --- |
| 工具名 | `skill_prompt__{source_key}`（非 `[a-zA-Z0-9_-]` 字符归一为 `_`，段长 ≤48） |
| 描述 | 技能名 + 用途摘要（≤120 字符）＋「仅在任务匹配时调用、指引仅当前轮有效」 |
| 无参数 | 调用即返回 `{prompt, lease_id, skill_id, source_key, ...}`；正文为空则不构造（返回空列表） |
| 注入预算 | 正文超 8000 字符按「头 70% + 尾 30%」截断并注明原始长度（实测技能正文最大 ~10 万字符，不限长会撑爆单轮） |
| 正文提取 | `prompt_only_loader.extract_skill_readme`（**唯一实现**；`SkillService._extract_skill_readme` 已委托它，禁止两处各写一套） |

按需语义（消费端既有行为）：正文只注入**当前轮**（`SystemMessage` 插在既有系统消息之后）、按 `skill_id/source_key` 身份键去重、轮次结束自动回收——**不常驻上下文**。scf 技能仍走 `SkillToolFactory` 执行体路径，两者按 `executor_type` 分流。

### 9A.6 向量召回通道（LLM 选择前缩窄候选，2026-10-15）

工具选择链路的第三通道：**走 LLM 语义选择前**，先用 embedding 相似度把候选缩到 top-K（`ToolSelectorService._narrow_candidates_by_vector`）——全量候选（当前 ~285）进 LLM prompt 既贵又稀释注意力；缩窄后模型在更小的集合里精挑，选择更准、成本更低。关键词直接命中的请求不触发（零额外开销）。

| 项 | 值 |
| --- | --- |
| 位置 | `_select_with_llm` 内、构造工具清单文本之前（缩窄只影响「LLM 看到的候选」，关键词通道与最终挂载不受影响） |
| 配置 | admin「全局控制配置 → 工具选择器」（`tool_selector` section）：`vector_recall_enabled`（默认开）+ `vector_top_k`（**默认 80**）；30s 进程内缓存、更新即时失效 |
| embedding | 复用平台 embedding（模型池 `model_type=embedding`）+ `CacheBackedEmbeddings`（Redis 缓存，描述不变不重算） |
| 失败语义 | fail-open：embedding 不可用/任何异常 → 回退全量候选（工具选择链路永不因向量通道降级） |
| 评估 | `api/scripts/evaluate_tool_recall.py`（`--golden` 人工标注集 / 历史日志模式；历史模式受"真实调用以预挂载为主 + skill·MCP 运行时名口径不同"限制，多数样本不可评估） |

**top_k 默认 80 的依据（golden 集实测 k 曲线，2026-10-15，候选池 281 个）**：

| top_k | recall（11 条明确任务标注中相关工具仍保留） |
| --- | --- |
| 40 | 54.5% |
| **80** | **90.9%** |
| 160 | 90.9% |
| 280（全量） | 100%（上限自检） |

即在"省掉 71% 候选、保住九成相关工具"处取工作点；`recall@40` 仅 54.5% 说明**缩到 40 会丢掉近半明确相关工具**（采样漏召回样例：`video_*` 被 MultiEdit/Clipboard 等短名 skill 挤出 top-10）——这正是"向量缩窄不能过小"的实证，也提示当前 embedding 对"中文任务 query → 工具描述"的语义桥接质量有限。若发现相关工具被缩掉：调大 `vector_top_k` 或关闭通道。

### 9A.7 失败换同类（披露式，2026-10-15）

工具执行失败时，失败结果自动附上**本轮已挂载工具中的同类替代**（`FunctionCallAgent._append_alternative_tool_hint`），让模型下一轮有依据换工具，而不是反复调用同一个失败工具（实测案例：同一失败工具连调 4 次把迭代预算耗尽）。

- **同类判定**：工具名族前缀（`video_trim`→`video`、`skill__x__y`→`skill__x`、`mcp__p__t`→`mcp__p`）为强信号；跨族按字符 bigram 相似度 ≥0.25 兜底；最多披露 2 个、描述截断 40 字符。
- **只披露、不自动替换**：是否该换依赖任务语义，交模型判断；替代从**已挂载**工具中选——已过治理/权限校验，零新增授权面（未挂载的同类走 `request_more_tools` 申请路径）。
- 技能指引加载器（`skill_prompt__*`）不参与推荐（加载器不是任务的替代执行路径）。

---

### 9A.8 时效性查询的检索工具确定性挂载（2026-12-05，修断链）

**断的是什么**：`internal/core/agent/freshness_policy.classify_freshness()` 早就是「这条查询是否
需要实时信息」的**单一权威**（见 [03-orchestration-infra.md §13.6.2](03-orchestration-infra.md)），
路由层（Conductor `_live_info_plan`）已用它强制 `required_capabilities=["web_search"]`。
但**工具挂载层完全没消费它**——路由层说「必须联网」，工具层只按 `task_keywords` 碰运气：

| 查询 | 修复前实际挂载 | 原因 |
|---|---|---|
| 看看今天的热搜 | 无检索工具（只剩 current_time/ledger/read_document） | `web_search.yaml` 关键词有「新闻」没「热搜」；LLM 语义通道返回 `[]` |
| 今天上海天气怎么样 | `web_extract` + `browser_action` | 二者只能打开**已知 URL**，不能搜索 → Agent 无从下手 |
| 搜一下最新 AI 新闻 | `fetch` | 同上 |

结果 Agent 要么用训练知识冒充实时信息，要么绕远路。

**修复**：`ToolSelectorService._ensure_retrieval_tool()`，在**唯一收口**
`_finalize_selection()`（原 4 条返回分支统一收敛于此）里消费该权威：

| 判定 | 行为 |
|---|---|
| `requires_live_info=True` | 把 `_RETRIEVAL_TOOL_NAMES`（当前 `{web_search}`，与 Conductor 的 `required_capabilities` 对齐）**确定性前置**到 selected 首位；已在列表里则只提位、保留原 reason（便于观测来源） |
| `opted_out_search=True`（用户说「不用搜索/凭你的知识回答」） | **主动摘除**检索工具。此前关键词通道把「不用**搜索**」里的「搜索」当命中，与用户指令正好相反 |
| 其他 | 原样返回，不干预 |

候选池里没有检索工具（租户未配置搜索供应商）时**安静降级**，不抛错。
判定权威仍是 `classify_freshness`——本模块**不新写关键词表**，`_RETRIEVAL_TOOL_NAMES` 只回答
「该能力由哪个工具提供」。

**配套的语义拆分**（同日）：`recall_gate.is_pure_social()` 与 `rule_need()` 分开——
前者判「是否需要**任何工具**」（工具选择用），后者判「是否需要**个人记忆**」（记忆召回用）。
此前工具选择复用 `rule_need().skip`，「纯外部事实」也被跳过 → 整轮工具选择没发生
（详见 [03-orchestration-infra.md §13.6.3](03-orchestration-infra.md)）。

回归：`test_tool_selector_service.py::TestFreshnessQueryMountsRetrievalTool`（10 条）、
`test_freshness_policy.py`（`opted_out_search` 8 条）、`test_recall_gate.py`（`is_pure_social` 12 条）。

### 9A.9 工具池的四个结构缺口（2026-12-05 根治）

用户质疑：「为什么 226 个工具会全部进 Agent 工具池？子池分类没生效，
进列表前的语义筛选也没生效？」

实测确认：**偏离点在类型层面——工具池治理的骨架（参数、元数据字段、过滤器）全都建好了，
但没有任何一条调用链真正把它们接起来**。四个缺口：

| # | 缺口 | 证据 | 状态 |
|---|---|---|---|
| ① | `agent_pool` 从未传入 | `build(account_id)` 是唯一生产调用点，`tool_pool`/`agent_pool` 全为 None → `ToolPolicyFilter` 的 `agent_pool_not_allowed` 是永不执行的代码 | **已修**：`build_tool_subset(..., agent_pool=...)` 从 `agent_subset["selected_agents"][0]` 取值透传。当前 261 个候选的 `allowed_agent_pools` 全为 `[]`（不限制），故**当前不改行为**，是让既有规则从死代码变活代码 |
| ② | `required_capabilities` 是死载荷 | Conductor 写 `['web_search']`，`build_tool_subset` **签名不接收** | **已修**：签名接收 + `_pin_required_capabilities` 无条件钉最前（`match_type="required_capability"`，与兜底的 `"freshness"` 区分） |
| ③ | 向量缩窄全局混排 | top80 里 mcp 36 + skill 28 + builtin **16**；`web_search` 在 builtin 内排 19/42 | **已修**：`_allocate_by_source_quota` 按来源配额（builtin 0.40/skill 0.30/mcp 0.25/knowledge 0.05），未用满回流 |
| ④ | 凭证缺失工具进池 | **误判**——`_collect_builtin_tools` 已有过滤（`not_configured` → `continue`），实测 10 个凭证缺失工具全部不在候选池 | **无需修复**（初版审计查的是 DB 原始状态而非收集器过滤后结果） |

**另外两处一并修**：

| 问题 | 机制 |
|---|---|
| 合并层抹平选择器顺序 | `_merge_llm_selection_with_ranked` 按候选池顺序收集，把 `[web_search, current_time]` 变成 `[current_time, web_search]`。改为按 `selected` 顺序输出（选择器顺序有语义，`ToolRanker` 默认排序是无查询感知的启发式） |
| 关键词裸子串误命中 | `one` ⊂ `iPhone` → "查 iPhone 价格"召回 4 个代码技能；`IP` ⊂ `iPhone` → 召回 `ip_lookup`。见 §9A.10 |

**实测效果（真实 261 候选）**：

| 指标 | 修复前 | 修复后 |
|---|---|---|
| top80 中 builtin | 16~23 | **32** |
| 热搜场景 `web_search` | 第 91（靠兜底） | **第 1** |
| 天气场景 `web_search` | 第 115（靠兜底） | **第 1** |
| 热搜场景参数化入围（不靠契约） | 否 | **是（第 66）** |

**关键结论**：③ 单独不够（天气场景 builtin 内排 42，32 个名额仍进不去），
**② 才是根本**——契约保送让必备工具不再参与余弦竞争。

计划与完整数据：`docs/superpowers/plans/2026-12-05-tool-pool-structural-fix.md`。
回归：`test_tool_pool_structural_fix.py`（16 条）。

### 9A.10 关键词匹配：中文用子串、英文用词边界（2026-12-05）

**事故**：「帮我查一下最新的 iPhone 价格」召回 6 个无关技能，其中 4 个靠 `one`
（`one` ⊂ `iPhone`），2 个靠裸子串（`phone`/`IP` ⊂ `iPhone`）。

**两层根因**：

1. **指纹生成**把通用词写进了 `task_keywords`：`_EN_STOPWORDS` 只挡功能词，
   `one`/`list`/`check`/`code`/`show`/`name` 全部入表。修复：
   - 停用词表扩充到覆盖高频通用动词 + 泛化名词（约 90 词）
   - 英文 token 最短长度 3 → **4**（`_MIN_EN_KEYWORD_LEN`）
   - `_METADATA_FIELD_NAMES` 过滤 YAML 误配的字段名（`task_keywords` 本身）
2. **匹配层**用裸子串：`_keyword_hits_query` 改为
   **中文子串**（正确做法：「记笔记」⊂「帮我记笔记一下」）+
   **英文词边界**（`(?<![a-z0-9])kw(?![a-z0-9])`）。

**平行实现收敛**：`skill_service._derive_local_task_keywords` 曾另有一份
`_EN_KEYWORD_STOPWORDS` + 相同拆词逻辑，现统一委托 `_merge_task_keywords`（单一权威）。

**存量数据**：174 个技能包的 `task_keywords` 已用同一套规则清洗。

回归：`test_skill_recall_precision.py`（100 条）、`test_tool_pool_structural_fix.py::TestEnglishKeywordNeedsWordBoundary`。

### 9A.11 搜索垂类 Agent（research 池，2026-12-05）

工具池修好后，搜索请求需要**专职执行者**而非 `general` 通才 Agent。

关键认知：**Agent 池是路由标签，不是「一个池对应一个 Agent」**。
`AgentCandidateCollector` 把**已发布 App** 收集为候选，按
`metadata.primary_pool`（score=1.0）/ `capabilities`（0.85）/ `task_types`（0.75）
匹配到池。所以垂类 Agent 的载体是 **App**（`preset_prompt` + `tools` + `model_config`）。

| 组件 | 作用 |
|---|---|
| `sub_pool_seed_service.ensure_required_agent_pools()` | 启动幂等补齐 `research` 池（DB 里 2026-07-24 被重写掉，而代码三处仍引用） |
| `search_agent_seed_service.ensure_search_agent()` | 创建「小钰搜索」App：`primary_pool=research`、`routing_priority=100`、预挂载 web_search/web_extract/browser_action、关闭长期记忆与知识库检索 |
| `search_agent_system_prompt`（`system_prompts.yaml`） | 检索方法论：先拆再搜、查询改写、交叉验证、标注日期、失败不编造、不浪费额度 |
| `_live_info_plan` 修正 | 搜索类 `complexity=moderate`（6 工具）；`time` 类别**留 general**（实测「现在几点」派 research 会让检索员去搜时间） |

实测：`小钰搜索(100) > 对标账号拆解助手(88) > 强推理 Agent(20)`。
详见 [03-orchestration-infra.md §13.6.5](03-orchestration-infra.md)。

---

## 9B. 工具结果压缩（防上下文被大结果撑爆，2026-10-14 收编 admin）

工具返回的长内容（网页 JSON、MCP 大结果、沙箱日志）此前**没有任何生效的通用防护**：`context_compression` 层已实现但默认关闭，原兜底 `ToolInvokerService._truncate_tool_output`（12000 字符）随零调用方的孤儿服务一并清理。本次让压缩层真正生效：

| 项 | 值 |
| --- | --- |
| 开关与阈值 | admin「全局控制配置 → 工具结果压缩」（`global_control_config` 的 `context_compression` section，**默认启用**）；env `CONTEXT_COMPRESSION_*` 降为首启兜底 |
| 读取链 | `internal/core/context_compression/config.py`：admin（30s 进程内缓存）→ env → 内置默认；`_MODEL` 为死配置已删除 |
| 压缩策略 | 长 JSON 数组按结构采样（schema + 首尾采样 + 统计 + **错误行全保留**）；日志按模板折叠（错误行与上下文保留）；普通长文本「头 70% + 尾 30%」截断 12000 字符；**压缩结果仍超 12000 字符时再截断**（`truncate_after_compress` —— 错误行极多等高熵内容压不动，无此收口时压缩路径自身会撑爆上下文） |
| 接线点 | `FunctionCallAgent._tools_node`（每轮工具结果进 `ToolMessage` 前）与 `DirectAnswerExecutor`（`compress_dict_messages`） |
| 失败语义 | fail-open：任何异常按未压缩处理；内容不足阈值（默认 1000 字符 / 250 tokens）直接透传 |

**边界**：压缩是**有损**的（采样/截断）——「把整批数据塞进上下文让模型逐条处理」的用法不适用（此类任务应走代码/工具处理）；关闭或调阈值在 admin 板块即时生效。

**同批安全观测接线**：`PromptInjectionDetector` 此前唯一接线点挂在已删除的孤儿服务上（等于未生效）。现由 `internal/security/tool_call_guard.scan_tool_output_for_injection` 统一承载，并在主链路工具结果入上下文前以**观测模式**接线——命中只记结构化日志，不改内容、不拦截（关键词式检测存在固有误报，先采数据再决定是否升级为标注/拦截）；同模块一并承载「不可中断写操作审计提示」（`build_non_interruptible_write_audit_hint`，消费方 `ToolConfirmationService`）。

---

## 10. 工具池设计

### 10.1 工具池范围与统一抽象

工具池不是一个单独的大池，而是由多个工具子池组成。核心设计原则是：**所有可被 Agent 调用的资源都应纳入工具池治理，不论其内部实现是原子工具还是组合工具。**

#### 10.1.1 工具来源类型（完整版）

基于 钰见我 底座已有的能力，工具来源类型为以下 7 类（`cli` 已于 2026-12-04 下线）：

| 来源类型 | 底座实现 | 治理方式 | 说明 |
| --- | --- | --- | --- |
| builtin | builtin_provider_manager + providers.yaml | 纳入 ToolSourceType | 平台内置基础能力（搜索、翻译、天气等） |
| api_tool | ApiTool + ApiToolProvider + OpenAPI 解析 | 纳入 ToolSourceType | 企业业务 API、第三方服务 API |
| mcp | McpProvider + McpToolFactory | 纳入 ToolSourceType | 外部能力接入和标准化工具调用 |
| knowledge | KnowledgeBase + KnowledgeDocument + KnowledgeSegment 检索 | 纳入 ToolSourceType | 知识库检索工具 |
| workflow | WorkflowToolAdapter(BaseTool) 从已发布 Workflow 构建 | 纳入 ToolSourceType | 多步骤业务自动化，本质是组合工具 |
| skill | SkillToolFactory + SkillPackage | 纳入 ToolSourceType | 技能包，本质是组合工具 |
| agent_binding | app_service 把另一个 App 包成委派工具 | 纳入 ToolSourceType | Agent 委派调用，A2A 协作的工具化表达 |

> **工厂式 builtin 不入目录**：需要按账号注入依赖的 builtin（如 `goal_tool` 的 `create_goal_tools(account_id=...)`）由调用方在运行时手动挂载，**不登记** `providers.yaml` / `positions.yaml` / 工具 YAML / DB 镜像表。`builtin_provider_manager` 按「模块级同名函数」导入，工厂式工具会被判为缺失并刷启动告警；`BuiltinToolSyncService` 又是只增不删，仅删 YAML 不会清理既有 DB 行。2026-10-22 已删除 `goal_tool` 的目录式注册与 DB 行（迁移 `i5f6a7b8c9d0`），`assistant_agent_service` 的 `create_goal_tools` 运行时挂载保留。

#### 10.1.2 原子工具、工具包与组合工具

工具按内部复杂度分为三类（基于底座真实实现，非理论分类）：

**原子工具**：直接执行单个操作，不可再分，底座已通过 LangChain BaseTool 完成统一抽象。
- builtin / api_tool / mcp / knowledge 属于此类
- 每个工具独立挂载、独立治理、独立审计

**工具包（Package）**：多个原子工具的命名空间集合，**不递归引用其他工具**，由远端执行器统一调度。
- skill 属于此类：`SkillPackageVersion.manifest["tools"]` 持有多个工具定义，由 SCF 执行器远端执行
- skill 内部工具是"叶子工具"，不会嵌套调用 builtin/api_tool/mcp/knowledge
- 治理粒度：可按 skill_package_id 整体治理，也可按 manifest 内 tool_name 细粒度治理
- **注意：skill 不是"组合工具"**，它是"原子工具的打包集合"，治理上按工具包处理

**组合工具（Composite）**：由多个节点编排而成，**内部递归引用其他工具**，封装为一个可调用单元。
- workflow：由 15 种节点（LLM/代码/工具/知识库/HTTP/条件分支/循环/子流程/意图分类等）编排而成
- agent_binding：把另一个 App 包装成工具，递归加载目标 App 的全部工具

**底座真实嵌套能力（已审计）**：

| 组合工具 | 内部可引用的工具类型 | 数据来源 | 是否需扩展 |
| --- | --- | --- | --- |
| workflow | builtin_tool / api_tool（ToolNode）+ knowledge（DatasetRetrievalNode 独立节点） | `Workflow.graph["nodes"]` | 已支持 |
| workflow | mcp / skill / workflow / agent_binding | `ToolNodeData.tool_type` 已扩展（含上述四类） | **已支持** |
| agent_binding（私有 App） | builtin / api_tool / mcp / skill / knowledge / workflow / 嵌套 agent_binding | 递归调用 `_build_runtime_tools` | 已支持 |
| agent_binding（公开 App） | 不在本地解析，走 A2A 远端协议 | `PublicAgentA2AService.send_message` | 已支持（黑盒） |

组合工具的真实嵌套关系（反映底座现状）：
```text
原子工具：builtin / api_tool / mcp / knowledge
    │
    ├─→ 工具包：skill（manifest 内多个叶子工具，SCF 远端执行，不递归）
    │
    ├─→ 组合工具：workflow
    │       └─ 内部节点可引用：builtin_tool / api_tool / knowledge / mcp / skill / workflow / agent_binding【已支持】
    │
    └─→ 组合工具：agent_binding（委派工具）
            └─ 私有 App：递归加载目标 App 全部工具（含 workflow/skill/嵌套 agent_binding）【已支持】
            └─ 公开 App：A2A 黑盒委派，不在本地解析【已支持】
            └─ 循环引用检测：绑定期 `_has_agent_binding_path` + 运行期 `call_stack` 去重【已支持】
```

**关键约束**：
1. workflow 已可嵌套 mcp/skill/workflow/agent_binding——`ToolNodeData.tool_type` 枚举已扩展为 7 种，由 `CompositeToolResolver._build_workflow_tool_ref` 统一解析
2. agent_binding 是唯一支持完整递归嵌套的组合工具（私有 App 路径）
3. skill 不是组合工具，是工具包，治理按工具包处理（整体或按内部 tool_name）
4. agent_binding 公开 App 走 A2A，内部工具不可见，治理只能在 app_id 层级

#### 10.1.3 统一工具描述符

底座已有 `RuntimeToolDescriptor`（`internal/entity/runtime_tool_entity.py` L17-32），共 **15 个字段**，其中组合工具建模字段（`is_composite` / `composite_kind` / `composite_components` / `composite_root_id` / `runtime_name_stable`）**已落地**；配套 `CompositeComponentRef`（L8-13）：

```python
@dataclass
class RuntimeToolDescriptor(SerializableMixin):
    # ─── 底座基础字段（10 个）───
    tool_id: str           # 工具唯一标识，格式因来源而异
    runtime_name: str      # 运行时挂载名
    name: str              # 工具名称
    description: str       # 工具描述
    source_type: str       # 共 7 类：builtin/api_tool/mcp/knowledge/workflow/skill/agent_binding
    provider_id: str       # 来源提供者 ID
    provider_name: str     # 来源提供者名
    input_schema: list     # 参数定义（简化字段列表）
    metadata: dict         # 治理元数据（risk_level/cost_level/health_status 等）
    audit_context: dict    # 审计上下文

    # ─── 组合工具建模字段（已落地）───
    is_composite: bool = False                       # 是否为组合工具（仅 workflow/agent_binding 为 True，skill 为 False）
    composite_kind: str = ""                         # 组合类型："workflow" / "agent_binding"（skill 不是组合工具）
    composite_components: list["CompositeComponentRef"] = field(default_factory=list)  # 直接成员工具引用
    composite_root_id: str = ""                      # 递归展开时的根组合工具 id（用于审计上下文追溯）
    runtime_name_stable: bool = True                 # 运行时 name 是否稳定（见 10.5.3 稳定性说明）


@dataclass
class CompositeComponentRef(SerializableMixin):
    """组合工具的成员工具引用（不直接持有完整描述符，避免循环引用和深拷贝）"""
    tool_id: str           # 成员工具的 tool_id（格式同 RuntimeToolDescriptor.tool_id）
    source_type: str       # 成员工具来源类型
    ref_path: str          # 在组合工具中的引用路径，如 "workflow.nodes[3].tool" / "agent_binding.app_config.tools[0]"
    is_recursive: bool = False  # 成员本身是否也是组合工具（需递归展开）
```

`composite_components` 的填充规则：
- workflow：从 `Workflow.graph["nodes"]` 提取 `node_type=="tool"` 的节点（ToolNodeData），每个节点生成一个 CompositeComponentRef，ref_path 为 `workflow.nodes[{idx}].tool`
- agent_binding（私有 App）：递归加载目标 AppConfig 的全部绑定，生成 CompositeComponentRef，ref_path 为 `agent_binding.app_config.{field}[{idx}]`，is_recursive 标记嵌套组合工具
- agent_binding（公开 App）：composite_components 为空（A2A 黑盒，内部不可见），is_composite=True 但无法透传治理
- skill：is_composite=False，composite_components 为空（工具包，按整体治理）
- 原子工具：is_composite=False，composite_components 为空

tool_id 格式约定（与底座现有实现对齐）：
- builtin：`builtin:{provider}:{tool_name}`
- api_tool：`api_tool:{uuid}`
- mcp：`mcp:{provider_id}:{tool_name}`
- knowledge：`knowledge:{dataset_id}`
- workflow：`workflow:{workflow_id}`
- skill：`skill:{skill_package_id}`（整体治理）/ `skill:{skill_package_id}:{tool_name}`（细粒度治理）
- agent_binding：`agent_binding:{app_id}`

**关键设计**：CompositeComponentRef 只持有引用（tool_id + ref_path），不持有完整 RuntimeToolDescriptor。组合工具的治理透传通过 CompositeToolResolver（见 10.1.4）按需递归解析，避免一次性展开深嵌套导致内存膨胀。

#### 10.1.4 组合工具展开解析器 CompositeToolResolver

底座已实现统一的"组合工具 id → 递归列出原子工具"解析器 `CompositeToolResolver`（`internal/service/composite_tool_resolver.py`，已在 DI 容器注册，由 `RuntimeToolGovernanceGate` 消费）。Workflow 遍历 `graph["nodes"]`，Skill 读 `manifest["tools"]`，agent_binding 递归加载目标 AppConfig——三类来源统一收敛在该解析器内。组合工具治理透传（10.2.3）依赖此解析器。

**职责**：给定一个组合工具的 tool_id，递归解析出它直接和间接引用的所有成员工具，返回扁平化的 CompositeComponentRef 列表（含递归层级和引用路径）。

**接口设计**：

```python
@inject
@dataclass
class CompositeToolResolver:
    """组合工具展开解析器：递归解析组合工具的内部成员工具"""
    db: SQLAlchemy
    app_config_service: AppConfigService
    skill_service: SkillService

    def resolve(self, tool_id: str, *, max_depth: int = 8) -> list[CompositeComponentRef]:
        """递归解析组合工具的成员工具，返回扁平化列表。
        
        Args:
            tool_id: 组合工具 id，格式如 workflow:{id} / agent_binding:{app_id}
            max_depth: 最大递归深度，防止无限嵌套（默认 8）
        
        Returns:
            扁平化的 CompositeComponentRef 列表，含递归层级和引用路径
        """
        visited = set()  # 环检测：复用 agent_binding 的 call_stack 思路
        return self._resolve_recursive(tool_id, visited=visited, depth=0, max_depth=max_depth, root_id=tool_id)

    def _resolve_recursive(
        self, tool_id: str, *, visited: set[str], depth: int, max_depth: int, root_id: str, ref_path: str = ""
    ) -> list[CompositeComponentRef]:
        # 1. 环检测：tool_id 已访问则返回空（防止循环引用）
        if tool_id in visited or depth >= max_depth:
            return []
        visited.add(tool_id)

        # 2. 按 source_type 分发解析
        source_type, entity_id = self._parse_tool_id(tool_id)
        if source_type == "workflow":
            return self._resolve_workflow(entity_id, visited=visited, depth=depth, max_depth=max_depth, root_id=root_id)
        elif source_type == "agent_binding":
            return self._resolve_agent_binding(entity_id, visited=visited, depth=depth, max_depth=max_depth, root_id=root_id)
        else:
            # 原子工具和 skill 不递归，返回空
            return []

    def _resolve_workflow(self, workflow_id, *, visited, depth, max_depth, root_id) -> list[CompositeComponentRef]:
        """从 Workflow.graph["nodes"] 提取 ToolNodeData + DatasetRetrievalNode"""
        workflow = self.db.session.query(Workflow).filter(Workflow.id == workflow_id).one_or_none()
        if not workflow:
            return []
        components = []
        for idx, node in enumerate(workflow.graph.get("nodes", [])):
            node_type = node.get("node_type") or node.get("type", "")
            if node_type == "tool":
                # ToolNodeData：tool_type 仅 builtin_tool/api_tool（底座现状）
                tool_type = node.get("tool_type", "")
                member_tool_id = self._build_member_tool_id(tool_type, node)
                components.append(CompositeComponentRef(
                    tool_id=member_tool_id,
                    source_type=self._map_tool_type_to_source_type(tool_type),
                    ref_path=f"workflow.nodes[{idx}].tool",
                    is_recursive=False,  # builtin/api_tool 是原子工具
                ))
            elif node_type == "dataset_retrieval":
                # DatasetRetrievalNode：引用知识库（实际字段为 dataset_ids 复数 list）
                for dataset_id in node.get("dataset_ids", []) or []:
                    components.append(CompositeComponentRef(
                        tool_id=f"knowledge:{dataset_id}",
                        source_type="knowledge",
                        ref_path=f"workflow.nodes[{idx}].dataset_retrieval",
                        is_recursive=False,
                    ))
            # 其他节点类型（LLM/CODE/HTTP/IF_ELSE 等）不引用工具，跳过
        return components

    def _resolve_agent_binding(self, app_id, *, visited, depth, max_depth, root_id) -> list[CompositeComponentRef]:
        """递归加载目标 App 的 AppConfig 绑定"""
        target_app = self.db.session.query(App).filter(App.id == app_id).one_or_none()
        if not target_app or not target_app.app_config:
            return []
        # 公开 App 走 A2A，内部不可见，返回空（治理只能在 app_id 层级）
        if target_app.is_public:
            return []
        config = target_app.app_config
        components = []
        # 遍历 AppConfig 的 6 类工具绑定字段
        for field_name, source_type in [
            ("tools", "builtin_or_api"),     # tools 字段含 builtin + api_tool
            ("mcp_bindings", "mcp"),
            ("skills", "skill"),
            ("datasets", "knowledge"),
            ("workflows", "workflow"),
            ("agent_bindings", "agent_binding"),
        ]:
            for idx, item in enumerate(getattr(config, field_name, []) or []):
                member_tool_id = self._build_agent_binding_member_id(field_name, source_type, item)
                is_recursive = source_type in ("workflow", "agent_binding")
                components.append(CompositeComponentRef(
                    tool_id=member_tool_id,
                    source_type=source_type,
                    ref_path=f"agent_binding.app_config.{field_name}[{idx}]",
                    is_recursive=is_recursive,
                ))
                # 递归展开嵌套组合工具
                if is_recursive:
                    components.extend(self._resolve_recursive(
                        member_tool_id, visited=visited, depth=depth + 1, max_depth=max_depth, root_id=root_id,
                    ))
        return components
```

**关键设计点**：

1. **环检测复用底座机制**：visited 集合复用 agent_binding 运行期 `call_stack` 去重思路（`app_service.py` L1244-1247），防止组合工具循环引用导致无限递归
2. **深度限制**：max_depth=8，与 agent_binding 绑定期 `_has_agent_binding_path` 的 max_depth=12 保持同量级
3. **公开 App 不展开**：agent_binding 的公开 App 走 A2A，内部不可见，返回空列表，治理只能在 app_id 层级
4. **Workflow 节点类型过滤**：只处理 `node_type=="tool"`（ToolNodeData）和 `node_type=="dataset_retrieval"`，其他节点（LLM/CODE/HTTP 等）不引用工具
5. **按需递归**：只有 `is_recursive=True` 的成员（workflow/agent_binding）才递归展开，原子工具和 skill 不递归

**使用场景**：
- 治理透传（10.2.3）：组合工具的有效风险等级 = max(成员工具风险等级)
- 审计日志：记录组合工具调用的内部成员链路
- 确认卡片：展示组合工具影响范围时列出内部敏感工具
- 路由日志：记录组合工具治理决策的完整上下文

**性能考量**：
- 解析结果可缓存（key 为 tool_id + Workflow.updated_at + AppConfig.updated_at）
- 单次解析深度限制 8 层，最坏情况 8^N 但实际场景成员数有限
- CompositeToolResolver 是无状态服务，可注入到 ToolPolicyFilter 和 RuntimeToolMountService

### 10.2 工具元数据与治理映射

每个工具需要结构化治理元数据。底座已通过 `normalize_tool_metadata` 提供默认值，治理层在此基础上覆盖。

#### 10.2.1 工具治理元数据字段

| 字段 | 说明 | 默认值来源 |
| --- | --- | --- |
| tool_pool | 工具子池归属 | 按 source_type 自动赋值 |
| risk_level | 风险等级（safe/low/medium/high/sensitive/dangerous） | 默认 medium，管理员可覆盖 |
| permission_scope | 权限范围（system/user/tenant/public） | 按 source_type 默认值 |
| cost_level | 成本等级（low/medium/high） | 默认 medium |
| health_status | 健康状态（healthy/degraded/offline/unknown） | 运行时动态更新 |
| enabled | 是否启用 | 默认 true |
| requires_confirmation | 是否需要用户确认 | 按 risk_level 推导 |
| allowed_agent_pools | 允许使用的 Agent 子池列表 | 默认全部，管理员可限制 |
| success_rate | 成功率 | 运行时统计 |
| avg_latency | 平均耗时 | 运行时统计 |

> `ToolGovernancePolicy` 表中真正参与运行时的字段只有 `enabled` / `risk_level` / `allowed_pools` / `require_confirmation`（`RuntimeToolGovernanceGate` + `SmartApprovalPolicyService`）。`visibility` / `max_invocations_per_request` / `cooldown_seconds` 从未被运行时读取，已于 2026-10-24 删除。

#### 10.2.2 治理策略与底座绑定的关系

治理策略不替代 AppConfig 绑定，而是在绑定基础上做过滤校验：

```text
管理员配置阶段：
  AppConfig.tools/mcp_bindings/skills/workflows/agent_bindings → 定义"Agent 能用什么"
  ToolGovernancePolicy → 定义"这些工具的风险/权限/配额约束"

运行时挂载阶段：
  AppConfig 绑定的工具列表（底座已有）
    → 查询 ToolGovernancePolicy 获取每个工具的治理元数据
    → ToolPolicyFilter 按风险/权限/健康/成本过滤
    → 生成最终挂载的 BaseTool 列表
```

关键原则：**AppConfig 绑定决定“能用什么”，ToolGovernancePolicy 决定“在什么约束下用”。** 两者不是替代关系，而是叠加关系。

#### 10.2.3 组合工具与工具包的治理透传

不同工具类型的治理粒度不同（基于 10.1.2 分类）：

| 工具类型 | 治理粒度 | 透传方式 | 依赖 |
| --- | --- | --- | --- |
| 原子工具（builtin/api/mcp/knowledge） | 单工具治理 | 无需透传 | ToolGovernancePolicy.tool_id 直接绑定 |
| 工具包（skill） | 整体或按内部 tool_name 治理 | 不递归，按包治理 | skill_package_id 或 skill_package_id:tool_name |
| 组合工具（workflow） | 整体治理 + 成员透传 | 递归解析 ToolNode + DatasetRetrievalNode | CompositeToolResolver |
| 组合工具（agent_binding 私有） | 整体治理 + 成员透传 | 递归解析目标 AppConfig | CompositeToolResolver |
| 组合工具（agent_binding 公开） | 仅 app_id 层级治理 | 不展开（A2A 黑盒） | ToolGovernancePolicy.tool_id = agent_binding:{app_id} |

**组合工具的有效风险等级计算**：

```text
workflow / agent_binding 被治理时：
  → CompositeToolResolver.resolve(tool_id) 递归解析所有成员工具
  → 查询每个成员的 ToolGovernancePolicy.risk_level
  → 有效风险等级 = max(成员工具风险等级)  # safe < low < medium < high < sensitive < dangerous
  → 缓存结果（key: tool_id + Workflow.updated_at + AppConfig.updated_at）
```

**部分阻断策略**（成员工具被阻断时的处理）：

| 场景 | 策略 | 说明 |
| --- | --- | --- |
| 成员中存在 dangerous 工具 | 组合工具整体阻断 | dangerous 工具不可自动触发，组合工具也不应自动触发 |
| 成员中存在 sensitive 工具 | 组合工具需用户确认 | 触发统一确认卡片，展示内部 sensitive 工具清单 |
| 成员中存在 disabled 工具 | 组合工具整体阻断 | 任一成员工具 disabled 则组合工具不可用 |
| 成员中存在 unhealthy 工具 | 组合工具整体阻断 | 当前实现取保守策略：`block_reason="member_unhealthy"` 直接整体阻断 |
| 成员全部 safe/low/medium/high | 组合工具正常放行 | 有效风险等级 = max(成员风险等级)，如全为 safe/medium 则为 medium |

**治理策略绑定层**：

ToolGovernancePolicy.tool_id 的绑定策略：
1. **优先绑定组合工具层级**：`tool_id = workflow:{workflow_id}` 或 `agent_binding:{app_id}`——管理员可直接为整个组合工具配置治理策略
2. **成员工具层级策略透传**：组合工具未配置治理策略时，通过 CompositeToolResolver 解析成员，按成员策略计算有效风险等级
3. **双层叠加**：组合工具层级策略和成员工具层级策略同时存在时，取更严格的（max 风险等级）

**关键约束**：
1. skill 不是组合工具，不递归透传。skill 的治理按工具包处理：`skill:{skill_package_id}` 整体治理，或 `skill:{skill_package_id}:{tool_name}` 细粒度治理
2. agent_binding 公开 App 走 A2A，内部不可见，治理只能在 `agent_binding:{app_id}` 层级，无法透传
3. 组合工具的 tool_id 稳定性见 10.5.3，workflow_id 和 app_id 稳定，治理策略长期有效

### 10.3 工具风险等级

| 风险等级 | 说明 | 执行策略 |
| --- | --- | --- |
| safe | 只读、无敏感数据 | 可自动执行 |
| low | 影响面很小的操作 | 可自动执行 |
| medium | 有业务影响但可控，例如写入沙箱文件、修改临时文档 | 可自动执行 |
| high | 有明确业务影响，需要用前确认 | 需权限过滤；requires_confirmation=True 且未获确认时不挂载 |
| sensitive | 涉及敏感数据、外部通信、正式业务写入 | 默认不自动执行，需审批或管理员授权 |
| dangerous | 删除、支付、权限变更、系统数据库增删改查 | 禁止自动挂载（ToolPolicyFilter 直接拒绝） |

高风险工具不应被理解为“普通用户经常需要查询平台核心数据”。普通用户没有合理动机查询 钰见我 自身的系统数据库、租户权限、计费账户、模型 Key 或生产运维数据，这类平台系统工具原则上不进入普通用户可触发工具池。

高风险工具需要按数据和系统归属拆分：

| 归属 | 例子 | 普通用户是否可触发 | 策略 |
| --- | --- | --- | --- |
| 平台自身系统 | 钰见我 系统数据库、模型 Key、计费账户、租户权限、平台审计日志 | 不可触发 | 仅管理员或内部自动化流程可用 |
| 用户自己的系统 | 用户接入的 CRM、ERP、订单库、客服系统、代码仓库、网站后台 | 可在授权范围内触发 | 需要租户授权、作用域控制、审计、用户确认和操作说明 |
| 用户任务沙箱 | 临时数据库、临时文件、测试容器、临时代码执行环境 | 可触发 | 限定在沙箱作用域，任务结束可清理，执行前说明影响范围 |
| 测试 / 预发环境 | 用户自己的测试库、测试 API、预发站点 | 可触发 | 标记环境，禁止误连生产，执行前说明目标环境 |

普通用户会合理使用高风险工具的场景，通常不是为了操作平台系统，而是为了完成他自己业务系统里的任务：

| 工具 | 做什么事情 | 为什么涉及安全层面 | 普通用户为什么需要 |
| --- | --- | --- | --- |
| CRM 客户更新工具 | 修改客户标签、跟进状态、负责人 | 会写入用户企业的客户数据 | 用户要求“把本周高意向客户标记出来并分配给销售” |
| 订单退款工具 | 对用户店铺订单发起退款或售后 | 涉及资金、订单状态和外部通知 | 用户要求“帮我批量处理这些符合规则的退款申请” |
| ERP 库存调整工具 | 修改库存数量、锁库存、释放库存 | 会影响真实库存和履约 | 用户要求“根据盘点表修正仓库库存” |
| 代码仓库写入工具 | 创建分支、提交代码、发起 PR | 会改变用户代码资产 | 用户要求“帮我修复这个 bug 并提交 PR” |
| 网站后台发布工具 | 发布页面、上下架商品、修改配置 | 会影响线上站点展示或交易 | 用户要求“把这批商品详情页更新上线” |
| 邮件 / IM 发送工具 | 给客户、员工或供应商发送消息 | 会产生外部通信和合规风险 | 用户要求“给这些客户发送续费提醒” |
| 用户数据库 SQL 写入工具 | 在用户授权数据库中插入、更新、删除数据 | 会修改用户业务数据 | 用户要求“把这份表格同步到我的业务数据库” |
| 沙箱数据库工具 | 创建表、写入测试数据、删除临时数据 | 有写操作但只影响临时环境 | 用户要求“用临时数据库帮我验证这个数据处理流程” |

因此高风险工具的判断标准不是“工具本身永远不能给用户用”，而是：

1. 是否操作 钰见我 平台自身系统。
2. 是否操作用户自己明确接入和授权的系统。
3. 是否限制在用户租户、项目、沙箱或测试环境内。
4. 是否有清晰的审计记录和可回滚策略。
5. 是否需要用户二次确认或管理员审批。

高风险工具触发前必须经过授权校验和用户确认：

```text
ToolPolicyFilter
  -> 校验工具是否属于用户授权系统
  -> 校验租户 / 项目 / 环境 / 数据范围
  -> 生成风险说明和执行摘要
  -> 前端展示确认卡片
  -> 用户选择执行或取消
  -> ToolInvoker 只在用户确认后执行
```

高风险工具需要使用统一确认 UI，不能每个工具单独实现一套弹窗。

统一确认 UI 至少包含：

| 区域 | 字段 | 说明 |
| --- | --- | --- |
| 标题区 | 风险等级 | high / sensitive / dangerous |
| 标题区 | 工具名称 | 即将调用的工具 |
| 标题区 | 所属系统 | 用户系统、沙箱、测试环境或平台系统 |
| 操作说明区 | 操作类型 | 读取、写入、删除、发送、发布、支付、权限变更等 |
| 操作说明区 | 执行摘要 | 用自然语言解释系统准备做什么 |
| 影响范围区 | 影响对象 | 会影响哪些数据、文件、客户、订单、仓库、代码或页面 |
| 影响范围区 | 目标环境 | 生产、测试、预发、沙箱、本地临时环境 |
| 影响范围区 | 是否可回滚 | 可回滚、部分可回滚、不可回滚 |
| 成本区 | 工具成本 | 如果工具调用本身有费用，需要说明 |
| 成本区 | 当前任务已消耗 | 展示当前已发生积分 / token，不预测最终成本 |
| 安全区 | 授权状态 | 是否已通过用户系统授权和作用域校验 |
| 安全区 | 审计记录 | 告知用户本次操作会被记录 |
| 操作区 | 用户选择 | 执行 / 取消 |

统一确认 UI 的数据结构建议：

```json
{
  "confirmation_id": "confirm_xxx",
  "risk_level": "sensitive",
  "tool_id": "crm_update_customer",
  "tool_name": "CRM 客户更新工具",
  "target_system": "用户 CRM 系统",
  "target_environment": "production",
  "operation_type": "write",
  "execution_summary": "将 18 个高意向客户标记为重点跟进，并分配给对应销售负责人。",
  "impact_scope": ["customer_tags", "customer_owner"],
  "rollback_policy": "partially_reversible",
  "authorization_status": "granted",
  "audit_notice": "本次操作会记录工具、操作者、目标系统、输入参数摘要和执行结果。",
  "current_consumed_credits": 128,
  "actions": ["confirm", "cancel"]
}
```

交互要求：

1. 默认按钮焦点不能落在“执行”上，避免误触。
2. dangerous 类型工具必须要求用户主动点击确认，不能自动执行。
3. 不允许模型绕过确认 UI 直接调用高风险工具。
4. 用户取消后，任务应回到 ResultSynthesizer，由主入口说明已取消该操作，并尽量给出不执行工具的替代建议。
5. 如果工具已经进入不可中断的外部写操作，UI 必须提示可能已经生效，并在审计日志中记录。

PRD 中的高风险工具策略应以“平台系统默认不可触发、用户系统授权可触发、执行前说明、用户自主确认、沙箱优先、生产慎用、全程审计、统一确认 UI”为原则。

### 10.4 动态工具检索原则

Agent 执行时不装载完整工具子池集合，而是：

```text
任务 -> 识别相关工具子池 -> ToolRetriever 召回候选工具 -> ToolPolicy 过滤 -> 运行时挂载少量工具
```

默认每次最多挂载工具数量建议：

```text
3-8 个
```

避免工具过多导致模型选择混乱。

### 10.5 池治理与运行时打通

池治理不能是配置孤岛，必须在运行时调用链中实际生效。以下设计解决“配置能写进去但运行时不会读”的问题。

#### 10.5.1 Agent 池治理打通

**现状**：Agent 路由元数据统一由 `App.agent_metadata`（JSONB）承载，`AgentCandidateCollector` 在收集候选时直接读取；`agent_pool_config` 台账已删除（迁移 `o2b3c4d5e6f7`），不再存在"配置写在一张表、运行时读另一张表"的错位。

```text
AgentCandidateCollector.collect(account_id)
  → 查询 App 表（public + own + forked）      [底座已有]
  → 读取 App.agent_metadata 中的
    primary_pool / secondary_pools / risk_level / model_tier / cost_level / routing_priority
  → 合并到候选 metadata
  → AgentPolicyFilter 按这些字段做过滤         [底座已有]
```

`agent_metadata` 缺失或字段非法时由 `normalize_agent_metadata` 归一化（`primary_pool=general`、`risk_level=safe`、`model_tier=standard`、`routing_priority=50`）；不存在单独的池配置降级路径。

管理端三层职责与入口：

| 页面（`/admin/pool-governance?tab=...`） | 唯一承载 | 回答的问题 |
| --- | --- | --- |
| `definitions` | `sub_pool_definition` | 有哪些池？关键词/能力标签是什么？ |
| `agents` | `App.agent_metadata` | 每个应用属于哪个池、风险/成本/优先级是什么？ |
| `tools` | `tool_governance_policy` | 单个工具是否启用、是否必须确认、允许哪些 Agent 池使用？ |

旧入口 `/admin/agent-pool`、`/admin/sub-pool-definition`、`/admin/tool-governance` 仅保留前端 redirect，不再有独立的池配置 CRUD 或健康检查接口。

#### 10.5.2 工具治理打通

**问题**：AppConfig 绑定的工具走 LangChain BaseTool 通道，不经过 ToolCandidateCollector 和 ToolPolicyFilter。底座的工具构建入口是 `AppRuntimeService.build_runtime_tools_for_config`（`app_runtime_service.py`），**不是** `AppConfigService`。
>
> **历史注记**：早期版本记为 `AppService._build_runtime_tools_for_config`（静态方法）——该方法在当前 `app_service.py` 中已不存在，实现已迁至 `AppRuntimeService`。

**打通方案**：在 `AppRuntimeService.build_runtime_tools_for_config` 的工具构建流程中注入治理过滤层（已落地，含 `governance_gate` 参数）。

**底座现状（已审计）**：

`_build_runtime_tools_for_config` 按 6 类工具固定顺序构建，全部追加到同一 `list[Any]` 返回：
```text
① tools（builtin + api_tool）  → get_langchain_tools_by_tools_config
② mcp_bindings + mcp_tool_snapshots → get_langchain_tools_by_mcp_bindings
③ skills                       → skill_service.get_langchain_tools_by_skill_bindings
④ datasets（知识库检索，单工具）→ retrieval_service.create_langchain_tool_from_search
⑤ workflows                    → get_langchain_tools_by_workflow_ids
⑥ agent_bindings               → get_langchain_tools_by_agent_bindings
→ filter_tools_for_execution_target(tools, execution_target)  ← 执行位置过滤（云端剔除 local_device 本机工具）
return tools  ← 【治理注入点】governance_gate 在此前拦过滤/审计
```

**注入方案**：

```text
AppRuntimeService.build_runtime_tools_for_config(config)  [底座已有，静态方法]
  → 构建 BaseTool 列表（6 类工具按固定顺序）         [底座已有]
  → filter_tools_for_execution_target(tools, target)    [已接线，见 8.4.6]
      │  云端：剔除 local_device 子池（本机工具）；设备/无目标：原样返回
  → RuntimeToolGovernanceGate.apply(tools, account, app_id)  [已接线]
      │
      ├─ 1. 为每个 BaseTool 解析 RuntimeToolDescriptor
      │     - 从 BaseTool.metadata 或 name 反解析 source_type / tool_id
      │     - 组合工具（workflow/agent_binding）调用 CompositeToolResolver 填充 composite_components
      │
      ├─ 2. 查询 ToolGovernancePolicy 获取治理元数据
      │     - 按 tool_id 查询，不存在则按 source_type 默认值降级
      │     - 组合工具计算有效风险等级（max 成员风险等级）
      │
      ├─ 3. ToolPolicyFilter 按风险/权限/健康/成本过滤
      │     - 阶段1：只记录过滤决策到路由日志，不实际阻断
      │     - 阶段2：sensitive/dangerous 阻断，safe/low/medium/high 放行
      │     - 阶段3：全量过滤
      │
      ├─ 4. 敏感工具触发用户确认卡片
      │     - 通过 OrchestrationFeatureFlag 控制是否触发
      │     - 底座已有 ToolConfirmationCard 机制
      │
      └─ 5. 返回过滤后的 BaseTool 列表 + 治理决策审计上下文
```

**关键约束**：
1. **注入位置**：治理门由 `AppRuntimeService.build_runtime_tools_for_config` 的可选参数 `governance_gate` 传入；`AppService._build_runtime_tools_for_config` 静态方法已不存在，勿再引用旧名
2. **ToolPolicyFilter 是同步阻塞的**，在工具挂载前完成，不阻塞 SSE 流
3. **过滤结果记录到路由日志**：哪些工具被过滤、过滤原因、组合工具成员链路
4. **组合工具特殊处理**：workflow/agent_binding 先调 CompositeToolResolver 解析成员，再计算有效风险等级，避免对组合工具"裸挂载"
5. **agent_binding 公开 App 不展开**：A2A 黑盒，治理只在 app_id 层级，ToolPolicyFilter 直接按 `agent_binding:{app_id}` 查询策略

**管理端配置面（2026-10-24 归一）**：

- 入口收敛为 `/admin/pool-governance?tab=tools`，表单字段包含 `tool_id` / 风险等级 / 是否启用 / **是否需要人工确认** / **allowed_pools** / 描述。
- 新建策略默认 `require_confirmation=true`（API 显式传 `false` 仍可关闭），避免"新建即免确认"的默认放行。
- `allowed_pools` 必须是 `sub_pool_definition` 中 `pool_type='agent'` 且 `enabled=true` 的池名；空列表表示不限制。
- 治理上下文由 `GovernanceModeResolver.build_governance_context(app_id)` 注入 `agent_pool`（取自 `App.agent_metadata.primary_pool`，失败降级 `general`），因此 `allowed_pools` 在开启 block 模式后才会真正参与过滤。
- 当前生产开关组合为 observe-only：策略只审计、不阻断；页面顶部有明确提示，不会自动切到 block 模式。

#### 10.5.3 治理策略的运行时读取路径

ToolGovernancePolicy 表的 tool_id 与运行时工具的映射关系：

| source_type | tool_id 格式 | 数据来源 | id 稳定性 | runtime_name 稳定性 |
| --- | --- | --- | --- | --- |
| builtin | builtin:{provider}:{tool_name} | builtin_provider_manager | 稳定（provider+tool_name） | 稳定 |
| api_tool | api_tool:{uuid} | ApiTool.id | 稳定（UUID 主键） | 稳定 |
| mcp | mcp:{provider_id}:{tool_name} | McpProvider.id + tool_name | 稳定（UUID + 名字） | 稳定 |
| knowledge | knowledge:{dataset_id} | Dataset.id | 稳定（UUID 主键） | 稳定 |
| workflow | workflow:{workflow_id} | Workflow.id | **稳定**（UUID，graph 变化 id 不变） | **不稳定**（wf_{tool_call_name}，tool_call_name 可编辑） |
| skill | skill:{skill_package_id} | SkillPackage.id | **稳定**（UUID 主键） | **不稳定**（skill__{source_key}__{tool_name}，跨版本 tool_name 可能漂移） |
| agent_binding | agent_binding:{app_id} | App.id | **稳定**（UUID 主键） | **稳定**（agent_app_{app_id 去横线}，纯 id 派生） |

**稳定性说明**：
- tool_id 用于 ToolGovernancePolicy 治理策略绑定，**全部稳定**（基于 UUID 主键或稳定标识符），治理策略长期有效
- runtime_name 用于 LangChain 工具调用，**workflow/skill 的 runtime_name 不稳定**：workflow 的 `tool_call_name` 可编辑，skill 跨版本 `tool_name` 可能漂移
- 治理层只依赖 tool_id（稳定），不依赖 runtime_name（不稳定）。RuntimeToolDescriptor.runtime_name_stable 字段标记稳定性，供审计和调试使用
- workflow 内部 graph 变化时（增删节点、改工具引用），tool_id 不变但成员链路变化，治理策略需要通过 CompositeToolResolver 重新解析成员

ToolPolicyFilter 通过此映射在运行时查询对应工具的治理策略。不存在治理策略记录时，按 source_type 默认值降级处理。

#### 10.5.4 渐进式启用策略

为避免一次性打通导致存量 App 工具被误过滤，采用渐进式启用：

```text
阶段 1：只观测不阻断
  → ToolPolicyFilter 记录过滤决策到路由日志
  → 不实际阻断工具挂载
  → 管理员在路由日志中观察"如果启用阻断会发生什么"

阶段 2：敏感工具阻断
  → 只对 risk_level=sensitive/dangerous 的工具阻断
  → safe/low/medium/high 工具继续放行

阶段 3：全量启用
  → 所有工具按治理策略过滤
  → 管理员可按 source_type / tool_pool 灰度启用
```

渐进式启用通过 OrchestrationFeatureFlag 控制（底座已有此机制）。

#### 10.5.3 模型能力 → 工具绑定打通（`bind_tools` 闸门）

工具"装配完成"不等于"模型能用"。`FunctionCallAgent._llm_node` 仅在
`ModelFeature.TOOL_CALL ∈ llm.features` 时才 `bind_tools(tools)`；`llm.features`
由模型池 `resource_pool_config.capabilities` 经 `LanguageModelManager._build_model_entity`
→ `_normalize_capability_to_feature` 归一化得到。

- **能力标签归一化（`language_model_manager.py`）**：`_CAPABILITY_LABEL_TO_FEATURE` **同时识别中英文**（`tool_call`/`工具调用`/`函数调用`；`reasoning`/`深度推理`；`image_input`/`多模态`/`视觉` 等），并对 `多模态理解…`、`内置工具调用能力` 等复合中文标签做高精度子串兜底。历史缺陷：只认英文，中文能力标签被静默丢弃 → 闸门误判为"模型不支持工具调用"，工具装配了却永不绑定、模型转而编造伪工具调用。
- **数据面**：模型 `capabilities` 必须如实声明（如 `["tool_call"]`）；`public_ai_feature_config` 中实际使用的 feature（`assistant_agent` / `conductor` / `task_classification` / `tool_selection` / `pool_intent_resolution` / `public_agent_router` 等）需绑定可用模型。
- **防御（伪工具调用剥离）**：当模型未真正绑定工具却按 system prompt 编造 XML 工具调用时，`internal/core/agent/entities/agent_text_sanitizer.py` 在唯一权威输出口剥离 `<tool>…</tool>`（标签名 ∈ 实际工具名 ∪ 通用工具标签）；流式经 `PseudoToolCallStreamFilter` 前缀回撤缓冲，避免跨 chunk 标签泄漏（`<`、`search`、`_knowledge_base>` 分片）。
- **提示词一致性**：模型无法绑定工具时，`_long_term_memory_recall_node` 选用 `agent_system_prompt_template_no_tools`（不注入任何"调用某工具"指令），避免"提示词承诺工具、运行时没有工具"的错配。
- **待办工具单一权威（2026-10-12）**：产品内待办工具唯一权威 = 仓库内置工具 `todo`（builtin_tool 登记，助手链白名单挂载）。deepagents 库的 `create_deep_agent` 会无条件注入 `TodoListMiddleware`（额外暴露 `write_todos` + 一段 todo 系统提示词），构成平行机制且进度镜像永不命中——已用官方 `HarnessProfile.excluded_middleware={"TodoListMiddleware"}` 排除（`deep_thinking_agent._exclude_deepagents_todo_middleware`，库对排除项做覆盖校验，未命中即 fail-loud）。深度模式对未挂载 `todo` 的应用链补齐（`_build_todo_tool_if_missing`）：`deep_thinking_system_prompt` 要求"先用 todo 工具列出计划"，运行时必须提供对应工具。
- **内置工具 provider 契约（2026-11-20，新增工具必读）**：`BuiltinProviderManager` 通过 `dynamic_import("…providers.<provider>", <tool_name>)` 解析工具工厂，因此 **provider 包的 `__init__.py` 必须导出与工具同名的工厂函数**（如 `from .ledger import ledger`），只导出类会导致 `getattr(pkg, tool_name)` 失败——表现为「工具在目录里可见、模型申请后却拿不到」（历史案例：`ledger_tool` 只导出 `LedgerTool`）。工厂还必须**透传运行时账号**：`build_builtin_tool` 按 `accepts_keyword(factory, "account_id")` 注入，工厂写成 `return XxxTool()` 会把参数丢掉（历史案例：`todo` 曾因此让所有账号落到 `shared` 键，账号隔离实际失效）。新增工具的四件套 = `<tool>.py`（含同名工厂）/ `<tool>.yaml`（params 每项需 `label`）/ `positions.yaml` / `providers.yaml` 登记；改完代码与 DB 元数据后**同时重启 API 与两个 Celery worker**（`provider_map` 是启动时构建的 singleton，见 `docs/research` 部署记录）。
- **个人记账工具 `ledger`（2026-11-20，同日扩展）**：个人收支的唯一权威存储——`add/query/list/update/delete`，金额按「分」整数存储（避免浮点累加误差）、口语类别归一（打车→交通）、时区跟随 `runtime_limits.app_timezone`、账号隔离键由运行时 `account_id` 决定（`agent:ledger:<account_id>`）。
- **工具结果长度上限（`internal/lib/tool_result_limits.py`，2026-11-20）**：单条工具结果 ≤ 60k 字符（超限保留头 48k + 尾 8k，中间给可读截断标记并提示改用分页/过滤）。主对话链（`function_call_agent`）与管理端 Agent（`admin_agent_chat_service`）的 ToolMessage 与工具事件统一走 `clamp_tool_result`。**背景事故**：管理端 Agent 巡检调用 `audit.list` 时，工具结果（含历史 25MB/条的审计记录）被整段拼进下一轮上下文，prompt 达 1,251,340 tokens（超模型 1,048,576）→ 400；容器内复跑直接 OOM。同类：审计写入也加了 8KB 上限（`audit_log_service._clamp_audit_payload`），**写入/读取双向截断**，防止「审计存大结果 → 列表读回 → 再审计」的自反膨胀。
  **查询与修改能力（2026-11-20 晚扩展，真实数据 QA 驱动）**：`query` 支持任意区间（`start_date`/`end_date`，优先于 `period`）并返回 `by_month`（按月×类别聚合、自动剔除工资）；`list` 支持区间 + `category` 过滤 + `limit`（默认 10/上限 50）+ `match_amount` 按金额精确搜索（只给金额时**跨全部历史**，不被默认「本月」截断）；`update` 改记错的一笔（支持部分更新；无 `entry_id` 时按备注关键词/日期匹配，多条命中返回候选要求确认，不擅自改）。工具描述明确「改账必须先查再改，找不到如实说并问哪天，不要要小票、不要质疑动机」。系统提示词明确「账务/待办/日程等结构化数据必须用专用工具，禁止用文件替代」——文件方案用户看不到工具内数据、跨会话无法延续、后续查询会读到过期副本。
- **当前时间注入（2026-10-12，单一权威；2026-11-03 位置调整）**：`internal/core/agent/business_time.py` 是唯一时间来源——`business_now()` / `format_current_time()`（业务时区，复用 `schedule_task_service._app_timezone()`：admin `runtime_limits.app_timezone` → env `APP_TIMEZONE` → 内置默认，失败回退 UTC）、`business_utc_offset_hours()`（`current_time` 工具默认时区，不再硬编码 +8）。用户端各路径（`FunctionCallAgent` / `ReACTAgent` / `DeepThinkingAgent` / `DirectAnswerExecutor`，含 override 分支）统一把系统提示词库条目 `current_time_context`（`{current_time}` 运行时替换）经 `TurnContext`（`internal/core/agent/turn_context.py` 的 `TurnContext.build` / `prepend_turn_context`）拼到**当前用户消息**里，**不再追加到系统提示词末尾**：时间每轮都变，写进 system 会让其后所有历史消息落在变化前缀之后，provider 的前缀缓存无法跨轮命中。同一 `TurnContext` 也承载长期记忆、用户长期记忆、用户长期目标（后者仅 USER_ACCOUNT 入口可见）以及方案 B 新来源（未完成事项/临近日程/后台任务/小钰动态/工作台进展，均仅 USER_ACCOUNT 入口且受相关性门槛、时间窗与字符上限约束），section 顺序固定为长期记忆 → 用户长期记忆 → 用户长期目标 → 未完成事项 → 临近日程 → 后台任务 → 小钰动态 → 工作台进展 → 当前时间。管理员可在「全局控制配置 → 动态上下文来源」调整各来源开关与上限。文案仍只维护一份，管理员编辑身份模板不会意外丢掉注入。管理端 Agent 提示词的 `{current_time}`（`AdminAgentPromptService._format_now`）委托同一 formatter。历史缺陷：用户端未注入时间，模型凭训练知识臆测日期（实测把定时任务答成 2026-10-07）。

#### 10.5.4 MCP 工具同步失败可见（`mcp_provider.sync_status`）

MCP 工具同步此前**失败被两层静默吞掉**：`McpToolFactory.list_remote_tool_definitions` 异常时返回 `[]`（无法区分"服务端无工具"与"连接失败"），且 create/update 调用方丢弃 `sync_tools` 返回值 → 管理员误以为 MCP 配置成功（体检 P0-5）。

- **探测（不吞异常）**：`McpToolFactory.probe_remote_tool_definitions(binding) -> McpToolListResult(tools, error, reason_code)`；`reason_code ∈ {not_configured, unsupported_transport, missing_runtime, request_failed}`。旧 `list_remote_tool_definitions` 保留并委托其（异常时仍返回 `[]`，兼容既有调用方）。
- **状态落库**：`mcp_provider` 新增 `sync_status` / `sync_error` / `last_synced_at`（迁移 `l6b7c8d9e0f1`）。`McpService.sync_mcp_tools` 写入 `ready`（≥1 工具）/ `empty`（连接成功但无工具）/ `failed`（请求/鉴权失败）/ `not_configured`（前置缺失）。
- **管理入口**：`POST /admin/mcp/<id>/sync`（回传真实 `sync_status`/`sync_error`/`synced`）与 `POST /admin/mcp/<id>/probe`（测连通性，不写库）；列表/详情 payload 暴露状态；前端 `AdminMcpView` 加状态徽标 + 「同步工具」按钮（`resolveMcpSyncDescriptor`/`resolveMcpSyncNotice`）。
- **接线自检**：`mcp_provider.sync_status` 写入 = `McpService.sync_mcp_tools`；读取 = 列表/详情 payload + 前端徽标；入口 = `/admin/mcp/<id>/sync`。

### 10.6 凭证与 Key 池的分区判据

判据**不是**「模型 vs 工具」，而是**「该凭证是否需要在多个候选之间路由」**：

| 维度 | 可路由池（`model_key_config`） | 具名凭证（`builtin_tool_provider.credentials` + env 兜底） |
| --- | --- | --- |
| 归属 | 多个 Key 为一个 provider/模型提供服务 | 一把部署一把 Key，一一对应 |
| 是否需要轮换 | 是（按 `used_credits`/`created_at` 排序轮换） | 否 |
| 是否需要配额 | 是（`tenant_quota`，用尽转 `disabled`） | 否 |
| 是否需要熔断 | 是（`failure_count` → `circuit_open`，冷却恢复） | 否 |
| 存储 | DB（`model_key_config.key_value_encrypted`，Fernet 加密） | DB（`builtin_tool_provider.credentials`，Fernet 加密）**优先** → env 兜底 |
| 读取入口 | `RuntimeModelPoolService.get_keys_for_model()` → `RuntimeFallbackLanguageModelProxy`（Key 轮换 + 失败熔断；见 03 §12.1.1.1） | `internal/service/tool_credential_resolver.get_tool_credential()`（DB 解密优先 → env） |

- `model_key_config.model_id IS NULL` 表示 **provider 级共享 Key**（该 provider 下所有模型可用）；
  非空表示绑定到具体模型。此语义由 `get_keys_for_model` 的过滤条件实现，勿改成「模型专属才可用」。
- 工具凭证（gaode / newsapi / github / xai / baidu / tavily / web_tools 等 builtin provider）
  **2026-09-29 起收编为 admin 可配**：管理员在 `/admin/tools`「凭证配置」页签填写，加密入库
  `builtin_tool_provider.credentials`（键=env 名），运行时统一经 `get_tool_credential()`
  「DB 解密优先 → env 兜底」读取（DB 为空时行为与升级前逐字节一致）。
  - **2026-12-02 起 `stability` / `atlascloud` 两个 provider 已下线**（方案 C 收尾，见 §11 末
    「专用生成工具下线」），其能力由 `generation` 的 `image_generate` / `video_generate`
    经模型池驱动；这两个 provider 的凭证条目不再需要。
  - 「某 provider 需要哪些键」由 `BuiltinToolCredentialService.credential_keys_map()` **代码声明**
    （等于工具实现读取的 env 名），不入库，避免冗余与漂移；搜索类（`web_tools`）**无凭证需求**
    （其凭证 2026-10-10 起归模型池 KEY 池，见 §10.7），不在该表中。
  - **仍不给普通工具凭证加熔断/配额**——单 Key 一一对应、无轮换需求，加了是过度设计。
    搜索供应商是例外且**已落地**（2026-10-10）：其多供应商路由、免费额度（`tenant_quota`）、
    熔断（`failure_count`）全部**复用模型池 KEY 池**（`model_key_config`），不新建第二套 Key 表，
    也不新建独立策略表（§10.7）。
  - **依赖联动（P1-1）**：`BuiltinToolCredentialService.dependency_status` 按上述代码声明计算"依赖是否齐备"，
    内置工具列表（`BuiltinToolService.get_builtin_tools`）随之返回 `credential_status` / `credential_missing`，
    前端在卡片标红「依赖未配置」——避免"工具 `enabled=true` 却根本跑不通"的静默失效。
    **占位符 env（`.env.example` 默认值如 `your-tavily-key-here`）视为未配置**；`web_tools` 无凭证需求，恒为 `ready`。
  - **候选层直接剔除未配置 provider（2026-10-30）**：`ToolCandidateCollector._collect_builtin_tools`
    对 `has_credential_requirements=true` 且 `credential_status=not_configured` 的 provider 直接跳过。
    此前它们仍会进入候选并被关键词/LLM 选中、挂载，调用时必然返回「未配置 KEY」——既浪费一轮工具调用，
    也可能让模型误判平台没有联网能力（实测 `newsapi` 抢占 `web_search` 的选择位）。
  - 详见 [工具凭证收编 admin 设计](../../archive/superpowers-specs/2026-09-29-tool-provider-credential-admin-design.md)。
- **供应商级请求头**（`model_provider_config.extra_headers`，2026-10-10 落地）：调用该 provider
  的所有模型时合并进 `default_headers`（模型级同名头优先）；值支持 `{session_id}` 占位符
  （进程级稳定会话标识，供网关路由/缓存亲和——如 opencode 的 `x-opencode-session`，
  缺失时其 zen-go 端点直接 400 `MissingSessionID`）。
  供应商特殊头在配置中声明（admin「模型供应商」页可编辑），**不再为新供应商加代码分支**
  （替代历史上的 `provider == "opencode"` 硬编码）。
- 新增「可路由」需求时，**不要**新建第二套 Key 表或第二个解析器（AGENTS.md「禁止新建平行机制」）。
  按需求二选一：① 凭证本身需要多 Key 轮换/额度/熔断（模型侧）→ 扩展 `model_key_config` 与
  `RuntimeModelPoolService`；② 多**供应商**之间做路由（搜索侧）→ 凭证仍归
  `builtin_tool_provider.credentials`，路由策略进独立策略表（§10.7），配额/熔断状态机复用共享
  `ProviderQuotaGuard`。

### 10.7 网页搜索供应商（**API 工具域** · 按次计价 · API 工具 KEY 池）

> **2026-12-10 迁移**：搜索是**工具面**能力，配置/凭证/计费已从「模型池 + 公共 AI 配置
> `web_search`」迁入 **API 工具域**——每新增一个搜索端点（首个案例：DeepSeek 官方搜索）
> 都走工具域的配置池/凭证池/计费池，不再往「AI 功能绑模型」的公共 AI 配置板块塞。
> 计费特性行 `public_ai_feature_config.web_search` 已由迁移 `zc3d4e5f6a7b` 删除，
> `web_search` 也不再出现在「公共 AI 配置」与「模型池」的资源类型里。

`web_search` 工具（`api/internal/core/tools/builtin_tools/providers/web_tools/web_search.py`）
迁移后的四层结构：

| 层 | 承载物 | 内容 |
| --- | --- | --- |
| 配置池 | `api_tool_provider` + `api_tool`（`engine='search'`） | 供应商与端点；`adapter_key` 指向适配器、`priority` 是降级顺序、`enabled` 是端点开关（唯一权威）；7 家 seed 由 `search_provider_service.ensure_search_tools()` 启动幂等补齐 |
| 凭证池 | `model_key_config`（`provider='api_tool:<tool_id>'`） | API key（Fernet）、`tenant_quota`、熔断、轮换；`resource_kind='web_search'` 区分用途；admin 入口 = 「API 工具」页凭证面板 |
| 计价资源 | `resource_pool_config`（`model_type='web_search'`，被 `api_tool_provider.resource_id` 指向） | 仅承载 `price_per_call` / `pricing_mode='per_call'`，与模型/其它工具共用 `PricingEngine`（不再作为可选的模型类型暴露） |
| 执行层 | `SEARCH_PROVIDER_ADAPTERS`（代码） | HTTP 请求与字段归一化（`{title,url,snippet}`）；只登记已实装家 |

**计费**：`charge_api_tool`（统一内核 `charge_resource`，`feature_key='api_tool'`），
账单描述仍语义化为「网页搜索（provider）」；零结果/失败不计费。

已 seed 供应商：**DeepSeek(45)** / 博查(50) / Tavily、SerpAPI(35) / Exa、Brave(30) / DuckDuckGo(20)，
括号内为 `priority`（= 质量等级 ×10），降级按 priority 降序；统一售价 **0.02 元/次**，成本差异化（仅对账/毛利）。
**统一售价理由**：用户不应感知后端用哪家搜索；算力粒度 1 算力=0.01 元，0.02 元与博查成本（0.0036→1 算力）留出可见毛利。

**成本口径对照（2026-12-05 核对，易踩坑）**：

| provider | 官方报价 | 折合元/次 | 元/千次 |
| --- | --- | --- | --- |
| bocha | seed 历史值 | 0.0036 | **3.6** |
| deepseek | $0.75/千次（≈¥5.4 @7.2） | 0.0054 | **5.4** |
| brave | $0.005/次 | 0.005 | 5.0 |
| tavily | $0.0105/次 | 0.0105 | 10.5 |
| serpapi | $0.036/次 | 0.036 | **36** |

⚠️ 曾有「DeepSeek 5 元比博查 36 元便宜」的误解——那个 36 是 **serpapi**，
博查是 3.6。**DeepSeek 实际比博查贵**（5.4 vs 3.6）。接入 DeepSeek 的理由是
**质量**：`rerank_score`(0-3，≥1.5 高质量) + `authority`(-1~4，≥3 高权威)
+ `summary`(600-800 字，官方定位「供模型阅读」，比博查 snippet 信息量大 4 倍)
+ 支持 `site:` / `-site:` / 精确短语 / `lang:` / `after:` / `before:` 算子。

**DeepSeek 官方搜索（2026-12-05 接入）**：`POST https://api.deepseek.com/v1/tools/search`，
`Authorization: Bearer <KEY>`，body `{query, count(1-50), ori_question, localization, need_content}`。
**独立 Tools 类端点，请求体无 `model` 字段**——不需要配合 chat completions，
可直接当搜索供应商用。计费 $0.75/千次**成功**请求（空结果/失败/超时不计费），限流 100 QPS。
（另一条路 server-side tool `deepseek_web_search` 自 2026-11-18 起不单独计费只计
模型 token，但会把检索绑死在 DeepSeek 模型上，与「模型可换、搜索可换」的解耦设计
冲突，故不采用。）适配器归一化**优先 `summary` 而非 `snippet`**。

**KEY 类型隔离（2026-12-05 修）**：`resolve_key(provider)` 此前不区分
`resource_kind`，同 provider 的 `chat` 模型 KEY 会被当搜索 KEY 用，把模型 KEY 的
失败计数/额度污染进搜索熔断统计。现支持 `resolve_key(provider, resource_kind="web_search")`；
搜索链路限定类型，严格类型查不到时才回退 provider 级（DeepSeek 同一 Key 两用，已实测）。

- **按次计价（模型池一等能力，2026-10-10 落地，2026-10-21 形态化）**：`pricing_mode='per_call'` + `price_per_call`/`cost_per_call`（元/次）；
  `PricingEngine` 按次分支（`billing_basis='per_call'`，Decimal 计算防浮点进位）；图片/视频/TTS/ASR/OCR
  等**模态模型同受益**（此前完全不计费，属既有成本漏洞；能力已就绪，价格数值待运营定档）。
  单次形态同样支持谷峰：`peak_price_per_call` / `valley_price_per_call`（成本同理），未配置档位价回退常规价；
  管理端在常规/单次之间切换后只展示当前形态，另一种形态价格保留但不参与计费。
- **消息路径的按次计价（2026-10-19 修复）**：`BillingUsageAggregator` 此前只挑
  `token>0` 的事件、并「按 model_id 合并 token」结算 → 按次模型（尤其不回报 usage 的供应商）
  **完全不扣费**；即使有 token，多次调用也被压成 1 次。现改为：`model_tokens()` 记录
  `billing_basis/quantity/unit`，`final()` 把 `per_call` 事件**单独按调用次数**结算
  （`consume_for_feature(quantity=N)`），与 token 事件互不合并；`consume_for_message/for_feature`
  与 `_compute_units` 全链透传 `quantity`，账单描述写「按次计费 N 次」。
- **计费链路**：`web_search` 返回**非空结果**后经 `search_provider_service.charge_search`
  → `PricingEngine` 按次分支 → `CreditService.consume_units`（按算力直扣，公共扣费内核
  `_consume_units_core` 与消息扣费共用）；受 `public_ai_feature_config` 的 `billable`
  （feature_key='web_search'，默认 True=用户承担）控制；零结果/失败不计费；幂等键=
  `task_id:provider:sha1(query)`（同任务同查询只扣一次）。计费上下文由 agent 工具构建时注入
  （`account_id` + `message_id`），参照 `browser_tool_factory(requester=...)` 模式。
- **KEY 用量与熔断**：命中/零结果都记 KEY 用量（供应商调用已发生）；失败记 `failure_count`；
  额度耗尽自动 `disabled` 不再被选中（KEY 池既有语义，未新建组件）。
- **凭证迁移**：搜索凭证不再走 `builtin_tool_provider.credentials`（工具凭证页签已无搜索键，
  `web_tools` 无凭证需求、`dependency_status` 恒 ready）；既有 env/工具凭证值由
  `api/scripts/migrate_search_credentials.py` 一次性迁入 KEY 池（幂等）。
- **占位符防护**：占位符 env（`your-*-key-here`）不再被当作真实 key 外发
  （2026-10-10 修复；历史上会对占位符发请求白打 401）。
- **待实装（三家国内供应商）**：百度千帆（`qianfan.baidubce.com/v2/ai_search/web_search`，Bearer，
  单轮 query ≤72 字符，月免 1500 次）、火山豆包搜索（方舟 OpenAPI，月免 500 次）、
  腾讯云联网搜索 wsa（`wsa.tencentcloudapi.com` Action=SearchPro，TC3 签名，产品已核实存在、
  需控制台开通）——实装 = 补适配器 + 建模型池行 + KEY 池配 key，无结构改动。
- **仍未实现**：按「免费额度优先 → 付费按单价」的分层路由与免费额度周期重置
  （KEY 池 `tenant_quota` 现为总量口径），见
  [搜索供应商联邦接入计划](../../superpowers/plans/2026-10-10-search-provider-federation.md)。
- **独立搜索工具已收敛**（2026-10-10）：与新 `web_search` 功能重叠的独立工具
  （`duckduckgo_search` / `serpapi_search` / `tavily_search` / `tavily_answer` / `google_serper`）
  已在工具池置 `enabled=false`——消除 Agent 重复调用（实测同轮会同时调 `web_search` 与
  `duckduckgo_search`）与"计费外搜索"（旧工具走工具凭证、不产生用户计费）。
  **垂类搜索保留**：arxiv / newsapi / github / youtube / 高德 POI / wikipedia / x_search
  （与通用网页搜索互补，维持工具凭证、平台承担成本）。

### 10.7.1 网页内容提取（`web_extract`）的硬边界

`web_extract` 是同步内置工具，**必须有整次调用的墙钟上限**，不能只依赖
`urllib` 的 socket timeout：

- DNS 解析 3s（`_resolve_host_ips` 放 daemon 线程限时等待；`getaddrinfo` 本身无 timeout）；
- 单个 URL 25s（连接 + 分块读取共享同一个 deadline）；
- 整批 60s（最多 5 个 URL）；单页 2MB 上限不变；
- 超时以结构化失败返回（`{"ok": false, "error": "页面读取超时"}`），模型可换 URL/放弃。

原因（2026-11-25 实测）：socket timeout 只约束单次读写，服务器「每 19 秒吐 1 字节」
的慢速响应或容器 DNS 异常都能让工具线程无限阻塞；该线程占住同批工具后主 run 永远
不结束，用户看到「网页内容提取」卡 12 小时。修复入口：
`api/internal/core/tools/builtin_tools/providers/web_tools/web_extract.py`。

### 10.7.2 工具执行 Runtime（2026-11-25 落地，2026-11-26 补齐契约/观测/远程停止）

`api/internal/core/agent/tool_runtime.py` 是所有 Agent/工作流/管理端工具调用的唯一入口
（`invoke_tool`），替代散落的 `tool.invoke(...)`（工作流嵌套 Workflow/Agent 带 `config`
的 Runnable 例外）：

- **策略优先级**：admin 工具执行契约（下表）> 工具实例 `timeout_seconds` > 名称/模块推断。
  默认推断：长任务（渲染/口播/设备后台/磁盘整理）→ `timeout=none`；网络/浏览器/沙箱/
  代码执行 → worker + 60s；元工具/DB/子代理控制 → inline + 120s；未知工具 inline + 120s。
- **执行契约（管理员可编辑，`tool_governance_policy`）**：`execution_mode`（inline/worker）、
  `timeout_kind`（timed/none）、`timeout_ms`（100ms–4h）、`cancellation_supported`、
  `max_concurrency`（1–64）；字段为 NULL 表示沿用默认。编辑入口在
  `/admin/tool-governance`（策略弹窗「执行契约」区），保存走审计；运行时读取
  `internal/core/agent/tool_policy_overrides.py`（30s 进程缓存，admin 保存本进程立即失效，
  Celery ≤30s 生效），非法值忽略、越界夹取。
- **worker 模式**：独立 daemon 线程 + 复制 contextvars（emitter/registrar/execution target/
  subagent host）+ `app_session_scope`；deadline 到点调用方立即抛 `ToolTimeoutError`
  （`uncertain=True`，禁止自动重试写操作），慢线程后台收尾并受全局 64 槽保护；超时抓
  worker 线程栈写入诊断指标。
- **inline 模式**：保持原线程/DB 语义；deadline 只置取消事件，工具在 I/O 检查点读取
  `is_tool_cancelled()` 才能提前退出（Python 线程无法安全强杀）。取消事件用 token 复位，
  绝不允许残留到同线程后续工具。
- **并发闸门**：`max_concurrency` 命中上限抛 `ToolConcurrencyError`（本次未执行、不自动重试），
  与全局 worker 槽位互补。
- **批内调度**：`internal/core/agent/tool_scheduling.py` 为唯一判定入口——读操作与任何调用并行，
  写操作只与**同 `scope_key`**（同文件/entry/kb/设备/浏览器/服务）的写冲突；审批/状态/终端/
  媒体/技能整批回退串行主循环；未知写工具保守串行。跨 Agent 写操作经
  `resource_locks.resource_scope` 加进程级锁（取消可打断），避免不同子任务同写一资源。
  **不按 provider/工具池做并发隔离**，工具池/Conductor 选择逻辑零改动。
- **取消总线**：`ChatRunService.request_cancel/force_finish` 调 `abort_tools_for_message`；
  `CancelSignal` 支持 abort 回调，停止时立即关闭阻塞句柄（HTTP/设备 NDJSON 流）、
  杀子进程组、销毁一次性沙箱，而不是等工具下一次检查点。用户停止同时级联取消子代理。
- **子进程统一出口**：`internal/lib/process_runner.py`（独立进程组 + POSIX `killpg` /
  Windows `taskkill /T` + 超时杀树 + 输出截断 + 停止联动），skills/MCP/render/视觉抽帧/
  本机 ffmpeg 全部走它；`test_tool_runtime_contract` 禁止 internal 内裸 `subprocess.run/Popen`
  （迁移图运维脚本与 catalog 第三方脚本除外）。
- **设备/浏览器远程停止**：设备终端流由服务端预生成 `task_id`，停止时调用 `/exec_kill`
  杀整棵进程树（服务端预生成 task_id，start 帧必须回传；协议不匹配直接报错，不回退重跑）；浏览器动作经 worker `cancel` 关闭页面；
  沙箱命令停止时关闭一次性沙箱并跳过产物回收。
- **全端终态**：会话/外部入口 run 失败补写 message 终态；超时映射独立 `TIMEOUT`；
  工作流工具节点保留 ToolTimeout/Cancelled/Concurrency 原始文案；子代理由 beat 巡检自愈。
- **可观测**：`internal/core/agent/tool_metrics.py` 记录成功/错误/超时/取消/并发拒绝、
  平均与最大耗时、最近问题（含超时线程栈）；管理端「工具策略 → 运行时诊断」卡片读取
  `GET /admin/tool-governance/runtime-diagnostics`（进程内指标，API 与各 Celery worker 各一份）。

已知边界：
1. Python 线程不能安全强杀，worker 超时后慢线程在后台收尾（已从调用方语义中剔除）；
2. 设备远程杀树要求设备端 worker 与当前协议同版本（`start` 帧回传 `task_id`）；
   非流式/缺 task_id 的 worker 会被明确拒绝（`worker_protocol_mismatch`），**不保留旧 worker 兼容层**；
   发布前需重新打包设备端 worker；
3. Bash 超时自动转后台未实现（现有 worker 超时即杀树；自动交接需改流式协议，避免重跑副作用），
   长任务请显式 `background=true` / `host_background_job`；
4. 完整 ToolScheduler 并行分组（readOnly/destructive 拓扑排序）仍待后续，当前并行批由调用方
   分批 + `max_concurrency` 闸门兜底。

### 10.8 Scrapling 网页抓取（MCP stdio）

平台内置 Scrapling 抓取能力，作为 MCP 目录条目（`api/internal/core/tools/mcp_tools/providers/providers.yaml` 中的 `scrapling`）接通：

- **部署形态**：不新增容器。运行时由既有 `McpToolFactory → McpStdioClient` 在 API 容器内 spawn `scrapling-mcp` 的**短连接子进程**（用完即回收），依赖与 Chromium 随 `api` 镜像提供。
- **与 `browser_action` 的分工**：Scrapling 负责**抓取**（反爬绕过、浏览器指纹伪装、自适应选择器、批量并发、代理轮换、页面转 Markdown）；`browser_action` 负责**交互**（点击/输入/按键/滚动，以及经 bridge 使用用户本机浏览器）。二者能力互补、不重叠。
- **默认开放工具**（`tool_names` 白名单）：`make_request`、`bulk_get`、`fetch`。
- **其余 10 个工具**（`bulk_fetch`、`stealthy_fetch`、`bulk_stealthy_fetch`、`open_session`、`open_request_session`、`close_session`、`list_sessions`、`session_fetch`、`session_make_request`、`screenshot`）**已接入但默认关闭**，由管理员在 `/admin/mcp` 编辑该条目的 `tool_names` 按需开启（`tool_names` 为空表示全部开放，非空即白名单过滤）。
- **已知限制**：`stealthy_fetch` / `bulk_stealthy_fetch` 依赖 Camoufox，当前镜像**未安装**，调用会明确报错；如需启用须在 `api/Dockerfile` 追加 Camoufox 安装。
- **配置提示**：该条目 `timeout_seconds` 为 120（浏览器抓取较慢）；Chromium 位于镜像内 `/opt/ms-playwright`（由镜像级 `PLAYWRIGHT_BROWSERS_PATH` 指定，与 `/root/.cache` 解耦）；tiktoken 编码缓存位于 `/opt/tiktoken`（由 `TIKTOKEN_CACHE_DIR` 指定）。

### 10.9 浏览器类 MCP 目录项的定位（2026-12-11 核实）

工具市场里的浏览器类 MCP 条目**默认都不绑定**（`api/.env` 的 `ASSISTANT_MCP_BINDINGS` 只有 `windows-mcp`）。一旦管理员把它们绑定进应用/助手，`McpToolFactory` 会把远端工具展开成独立工具（如 `browser_navigate`），它们与内置 `browser_action` **不共享**会话页、登录态、`storage_state`、验证码护栏、审批链路和工作台通道。据此分两类：

| 条目 | 定位 | 结论 |
|---|---|---|
| `playwright-mcp`（`providers.yaml`，官方 Playwright MCP） | 能力与 `browser_action` 高度重叠（真实浏览器自动化、页面交互、截图） | **第二套实现**。默认不启用；如确需启用，必须与 `browser_action` 二选一（同一应用/助手内不得同时挂载），且只建议用于管理端/开发者调试，不进入用户面 |
| `scrapling` | 抓取域（反爬、指纹伪装、批量并发、页面转 Markdown） | **功能补全**。与 `browser_action` 的分工见 §10.8：抓取 vs 交互，能力互补 |

判定依据：`playwright-mcp` 与 `browser_action` 解决同一个问题（用浏览器完成交互式任务），只是驱动实现不同；`scrapling` 解决的是「批量抓取/反爬」，交互式操作仍明确指向 `browser_action`。若未来 MCP 通道要替代 `browser_action`，必须先补齐会话/登录态/审批/工作台/计费五条链路，不能直接绑定后并存。

---

## 11. 内置工具：知识库板块创建（create_knowledge_base）

`create_knowledge_base` 是 builtin 来源的原子工具，供首页助手（小钰）在对话内为用户创建知识库板块。产品侧需求见 [knowledge-base-product-form-design.md](../knowledge-base-product-form-design.md) §7.4。

### 11.1 落点与注册

| 项 | 值 |
| --- | --- |
| provider | `knowledge_base_tools` |
| 目录 | `api/internal/core/tools/builtin_tools/providers/knowledge_base_tools/` |
| 文件 | `__init__.py`（导出同名工厂函数）、`create_knowledge_base.py`、`create_knowledge_base.yaml`、`positions.yaml` |
| providers.yaml 登记 | `category: tool`（`categories.yaml` 中不存在 `knowledge` 分类，故复用既有 `tool`） |
| tool_id | `builtin:knowledge_base_tools:create_knowledge_base` |
| DB 同步 | 启动时由 `BuiltinToolSyncService.sync_yaml_to_db()` 以 `source=catalog` 写入镜像表 |

### 11.2 参数与校验

工具 `args_schema` 为 Pydantic 模型（`CreateKnowledgeBaseInput`），四个参数：

| 参数 | 必填 | 取值 | 说明 |
| --- | --- | --- | --- |
| `name` | ✅ | 非空字符串 | 板块名称 |
| `base_type` | | `document`/`image`/`video`/`audio`/`mixed` | 默认 `mixed`，取值源自 `KnowledgeBaseType` |
| `partition_mode` | | `none`/`date_month`/`date_day`/`custom` | 默认 `none`，取值源自 `PartitionMode` |
| `description` | | 字符串 | 默认空 |

工具内**先做枚举校验再落库**：非法 `base_type` / `partition_mode`、空 `name`、缺失 account，均返回 `{"ok": false, "error": "..."}` 的可读文本，不抛 500、不进入服务层。YAML 中两个枚举参数声明为 `select`，附 `options`，与既有 provider 的元数据表达一致。

### 11.3 下游调用

校验通过后调用 `KnowledgeBaseService.create_user_content_base(name=..., account=..., operation_context="user", description=..., base_type=..., partition_mode=...)`，仅创建当前用户私有的用户资料库（`knowledge_scope=user_content`、`visibility_scope=private`）。服务层仍有二次枚举与重名校验，非法值抛 `ValidateErrorException`，工具捕获后转成可读错误返回。

### 11.4 账号注入方式（builtin 工具的通用范式）

builtin 工具没有全局 `g.account`，账号通过**运行时挂载点的工厂参数**透传，这与 `computer_control` / `host_os` 的 `requester` 是同一注入点：

```text
AssistantAgentService._build_assistant_runtime_tools(account_id)
  → builtin_provider_manager.get_tool("knowledge_base_tools", "create_knowledge_base")
  → tool_factory(account_id=str(account_id))     # 绑定到工具实例字段
  → 工具 _run 内调用 AccountService.get_account(uuid) 加载真实 Account
  → KnowledgeBaseService.create_user_content_base(account=..., operation_context="user")
```

工具内部不做上下文穿透，而是用工厂参数绑定 `account_id`，再用 `AccountService` 换取 `Account` 实例（服务层内部依赖 `account.id`）；account 无法解析或不存在时返回明确错误。该方式与既有 OS/computer 工具一致，且可在单测中直接构造工具实例验证，无需 app 上下文。

### 11.5 测试

`api/test/internal/core/tools/test_create_knowledge_base_tool.py` 覆盖：合法参数透传（name/base_type/partition_mode/description/operation_context/account）、默认值、非法 `base_type`、非法 `partition_mode`、空名称、缺失 account、账号不存在、服务异常降级为可读错误、工厂绑定。

---

## 11A. 内置工具：定时任务创建与查询（schedule_tool）

`schedule_tool` 是 builtin 来源的 provider，供首页助手（小钰）在对话内为用户创建/查询定时任务。
**修复背景**：定时任务功能本身完整（`schedule_task` 表 + `/schedule-tasks` 全套 API + 自然语言解析），
但 `builtin_tool` 表此前**没有任何定时/提醒类工具**——用户说「每天早上 9 点提醒我看新闻」时，
Agent 只能当场执行一次，无法创建周期任务，「主动帮用户干活」在对话内不可达。

### 11A.1 落点与注册

| 项 | 值 |
| --- | --- |
| provider | `schedule_tool` |
| 目录 | `api/internal/core/tools/builtin_tools/providers/schedule_tool/` |
| 文件 | `__init__.py`、`schedule_task.py`（两个工具类 + 两个工厂）、`create_scheduled_task.yaml`、`list_scheduled_tasks.yaml`、`positions.yaml` |
| providers.yaml 登记 | `category: automation` |
| tool_id | `builtin:schedule_tool:create_scheduled_task`、`builtin:schedule_tool:list_scheduled_tasks` |
| DB 同步 | 启动时由 `BuiltinToolSyncService.sync_yaml_to_db()` 以 `source=catalog` 写入镜像表 |
| 运行时挂载点 | `AssistantAgentService._build_assistant_runtime_tools()`（与 `knowledge_base_tools` 同一注入点，`account_id` 随请求透传） |

### 11A.2 两个工具与参数

| 工具 | 用途 | 关键参数 |
| --- | --- | --- |
| `create_scheduled_task` | 创建定时/周期/单次任务 | `name`、`prompt`（每次触发的完整需求）、`trigger_type`（`cron`/`interval`/`once`）、`cron_expression`、`interval_every` + `interval_unit`（`minute`/`hour`/`day`/`week`/`month`，可选 `interval_at_hour`/`interval_at_minute`/`interval_day_of_week`/`interval_day_of_month`）、`run_at`（ISO 8601，`once` 必填） |
| `list_scheduled_tasks` | 列出当前账号任务（避免重复创建 / 回答「我有哪些定时任务」） | `status`（`active`/`paused`/`all`）、`limit` |

- **cron 归一化**：平台要求 6 段（秒 分 时 日 月 周，`ScheduleTaskService.validate_cron`），
  工具对业界习惯的 5 段（分 时 日 月 周）**自动补秒位 0**，避免模型按惯例书写直接失败。
- **可读化**：`cron_humanized` 由 `ScheduleTaskService._guess_humanized` 生成（`0 30 8 * * 1` → 「每周一 08:30」、
  `0 0 18 * * 1-5` → 「工作日 18:00」等常见形态），未识别时原样返回，不臆测。
- 校验失败/服务异常一律返回 `{"ok": false, "error": "可读原因"}`，不抛 500；`prompt` 为空、缺失 account 均显式拒绝。

### 11A.3 下游调用与归属

`ScheduleTaskService.create_task(account, name, prompt, cron_expression, ..., owner_type="user", trigger_type=..., interval_config=..., run_at=...)`；
`list_scheduled_tasks` 走 `ScheduleTaskService.list_tasks(account, page=1, page_size=limit, owner_type="user")`。
任务归属**仅限当前登录用户**（`owner_type=user`），到点由 celery-beat 的 `run_scheduled_tasks` 派发执行。

### 11A.4 测试与实测

- 单测 `api/test/internal/core/tools/test_schedule_tool.py`：12 例（缺 prompt / cron 必填 / interval 单位非法 / once 缺 run_at / 缺账号 / cron 与 interval 与 once 三条成功路径 / 5 段归一化 / 服务异常降级 / 列表状态过滤）。
- 实测（2026-10-11，真实用户链路）：对话内「帮我设置一个每周一早上8点半的提醒任务…」→ **一次工具调用**创建成功，
  DB 记录 `0 30 8 * * 1`、`next_run_at` 正确换算为北京时间周一 08:30，`cron_humanized` 显示「每周一 08:30」。

---

## 11B. 内置工具：文档导出（document_tools/export_document）

`export_document` 把 Markdown 内容导出为 Word / Excel / PPT / PDF 并存入用户文件中心「产物/」。
**修复背景（用户实测）**：用户说「导出成 Word 文档」时，Agent 只能走 `os_terminal` 在**用户电脑上**
`pip install python-docx` 再跑脚本——触发高危审批、依赖用户机器环境、失败率高；平台上没有任何
文档导出能力可用。

> **已有文档转格式（2026-11-03）**：用户要把文件中心里的 docx/xlsx/pptx 转成 PDF 时，
> 正确路径是 `read_document` 读取结构与正文 → `export_document(format=pdf)` 重新导出；
> 不要在沙箱 `pip install LibreOffice/python-docx` 自行转换（无图形环境、安装慢、经常失败）。
> 该约束写进工具描述与 Agent 工具获取提示词；实测 124 秒生成 `_v3.pdf`，文字层可检索。

| 项 | 值 |
| --- | --- |
| provider | `document_tools`（`category: tool`） |
| 目录 | `api/internal/core/tools/builtin_tools/providers/document_tools/` |
| 服务实现 | `api/internal/service/document_export_service.py`（渲染 + 入库） |
| 运行时挂载点 | `AssistantAgentService._build_assistant_runtime_tools()`（`account_id` 随请求透传） |
| 入库入口 | `FileCenterService.save_generated_asset`（与沙箱产物、图片/视频产物同一入口，无平行存储路径） |
| 依赖 | 开源库：`python-docx` / `openpyxl` / `python-pptx` / `reportlab`（MIT/BSD；PDF 用 reportlab 内置 CJK 字体 STSong-Light） |

- 渲染口径：Markdown 轻量解析（标题 / 段落 / 列表 / 表格 / 代码块 / 引用）→ 各格式渲染器；
  docx 显式设置 `w:eastAsia` 中文字体（否则 Word 中文字形回退）；xlsx 每个表格一张工作表
  （工作表名按 Excel 限制清洗、表头加粗冻结）；pptx 以 `##` 为分页单位；pdf 走 reportlab。
- 格式别名（word/excel/ppt/csv…）归一以 `document_export_service.FORMAT_ALIASES` 为唯一权威；
  标题与正文首行重复时由 `drop_title_duplicate` 统一去重（四种格式共享同一口径）。
- 产物回传：返回 `ok + artifacts` JSON 信封，前端在对话内直接给出下载卡片。
- 实测（真实用户链路）：对话内「导出成 Word/Excel/PDF」三格式均生成成功（37KB/5KB/2.6KB），
  下载校验为有效 docx（可被 python-docx 正常解析）。

**注意（版权）**：ZCode 自带文档技能为**专有许可（仅个人/教育/非商业）**，不可复制进本项目；
本工具只用其底层同款开源库自行实现。

---

## 11C. 内置工具：查看知识库素材（list_knowledge_base_documents）+ 字幕中文字体

### 11C.1 为什么必须有「列素材」入口（2026-10-13 实测）

视频剪辑四件套（`video_trim` / `video_concat` / `video_subtitle` / `video_reassemble`）都要求传
**素材名或 id**（`video_trim` 还要 `segment_index` 选段），而此前**没有任何工具能列出知识库里的素材**：
实测让小钰剪一条抄经短视频时，它只能**猜**素材名（`MV_20260922_01.mp4` 等），`video_concat`
连续 4 次返回「找不到素材」，迭代耗尽后以「当前Agent迭代次数已超过限制」收场——整条剪辑链路不可达。

| 项 | 值 |
| --- | --- |
| provider | `knowledge_base_tools` |
| 文件 | `list_knowledge_base_documents.py` / `.yaml` + `positions.yaml` 登记 + `__init__.py` 导出 |
| tool_id | `builtin:knowledge_base_tools:list_knowledge_base_documents` |
| 挂载 | 助手 `_ON_DEMAND_BUILTIN_TOOLS`（按需申请；工具描述明确"剪辑前必须先用它拿真实名称"） |
| 返回 | 素材名/id/媒体类型/大小 + **每个素材的时间线段落**（`segment_index`、起止秒、画面/语音摘要）——视频段落的 `vision_timeline` 元数据自带画面描述，模型据此按内容选段 |

**账号注入（易漏的接线点）**：`build_builtin_tool` 只负责把 `account_id` 传进**工厂**，工厂必须
显式转发到工具实例（`ListKnowledgeBaseDocumentsTool(account_id=...)`）——否则工具挂载成功却恒报
「缺少账号信息」（实测踩中；与 `create_knowledge_base` / `video_*` 工厂同一约定，已加回归测试）。

### 11C.2 中文字幕字体（api 镜像必须装 fonts-noto-cjk）

`video_subtitle` 用 ffmpeg `subtitles` 滤镜（libass）烧字幕，字体缺失有两级后果：

| 缺失情况 | 现象 | 守卫 |
| --- | --- | --- |
| 完全无字体 / 无 fontconfig | 退出码 0 但**画面与源帧逐像素相同**（静默不渲染） | `fc-list` 非空校验（既有） |
| 只有 DejaVu 等无 CJK 覆盖的字体 | 汉字渲染成**豆腐块（□）**：字幕条位置正确、内容不可读 | 新增 `fc-list :lang=zh` 非空校验（按语言探测，装任何中文字体都能过） |

**实测**：api 镜像此前只装 `fonts-dejavu-core`（渲染镜像 `Dockerfile.render` 早已装 `fonts-noto-cjk`），
小钰产出的抄经短视频字幕整条方块化；补装 `fonts-noto-cjk` 后重烧即恢复正常（业务 worker 承担
视频剪辑任务，故字体必须装在 **api 镜像**，而非仅渲染镜像）。

---

## 11D. 内置工具：成片精修 `video_finish`（重任务下放到用户电脑）

`video_concat` 只能「原样拼接」，实测交付的成片不可发布（首帧虚焦、段间响度差 30dB、字幕出框、
无 BGM/调色/变速/防抖）。`video_finish` 让模型只写**编辑计划**（用哪段、取哪几秒、什么风格），
由确定性引擎一次出合格成片——与 `render_video` 的 composition 同一哲学：**模型不拼 ffmpeg 命令**。

| 项 | 值 |
| --- | --- |
| provider | `video_edit_tools`（第五件：`video_trim` / `video_concat` / `video_subtitle` / `video_reassemble` / `video_finish`） |
| 文件 | `video_finish.py` / `.yaml` + `positions.yaml` 登记 + `__init__.py` 导出 |
| 计划校验/命令构造 | `api/internal/core/video/ffmpeg_finish.py`（纯函数，单测覆盖） |
| 挂载 | 助手 `_ON_DEMAND_BUILTIN_TOOLS`（预挂载，与其它剪辑工具一致） |

### 11D.0 全链路执行位置划分（2026-10-13 定稿）

**判据**：凡「重编码 / 多路合成 / 渲染」类任务一律在用户电脑执行；凡「流拷贝 / 元数据 / IO」类
留服务端 Celery（更省带宽，且不占 API 线程）。**composition 渲染的云端回退默认关闭**
（`RENDER_CLOUD_FALLBACK_ENABLED` 默认 false）——服务器不再承接 Node + Chromium + ffmpeg。

| 任务 | 执行位置 | 理由 |
| --- | --- | --- |
| 成片精修 `video_finish` | 用户电脑（`job: finish`） | 多路解码 + 两次编码 + 防抖 |
| 素材加工 `video_asset_clean` | 用户电脑（`job: clean`） | 去水印/放大都要重编码 |
| 字幕烧录 `video_subtitle` | 用户电脑（`job: subtitle`） | 烧录必须重编码；且设备自带中文字体（服务端不再依赖 fonts-noto-cjk） |
| 风格探测 `video_style_learn` | 用户电脑（`job: style_probe`） | 切点检测要完整解码整条参考视频 |
| composition 渲染 `render_video` | 用户电脑（既有） | Node + Chromium + ffmpeg；**云端回退默认关** |
| 裁剪 `video_trim` / 拼接 `video_concat` / 时间线重建 `video_reassemble` | 服务端 Celery | **流拷贝**（`-c copy`，秒级 IO，不重编码）：下放本机反而要把同一份素材先送设备再传回，带宽更贵 |
| 语音转写 ASR / 视觉解析（L2 与 `vision_analyze`） | 服务端 Celery | 模型只部署在服务端，属平台既有能力 |
| AI 视频生成 `bailian_video_generate` | 服务端 Celery（**异步提交 + 轮询回调**，见 §11F.2） | 第三方云 API，本机无法替代；长等待已消除，worker 只做秒级提交与秒级查状态 |
| **通用视频生成 `video_generate`** | 服务端 Celery（同一 `ai_video_job` + `poll_ai_video_jobs`，**多通道**） | 按 `scene` 从模型池选模型；通道 `ark`/`siliconflow` 走 HTTP 异步接口、`bailian` 走 CLI。工具本身只派发（秒级返回 task_id），**不做同步等待**——同步路径会被工具运行时的 120s 内联上限打断（视频要 1~30 分钟） |
| **通用图片生成/编辑 `image_generate`** | 服务端 inline（同步，10~30 秒） | 按 `scene` 选模型（文生图/改图/参考图/拆图层/透明背景/图内文字）；请求与响应方言走 `generation/dialects.py`，产物经 `persist_remote_image` 落该账号文件中心「产物/」 |

**字幕烧录本机化的附带收益**：libass 缺字体时**静默不渲染**（退出码仍为 0）的假成功风险，
从「服务端镜像是否装了 fonts-noto-cjk」变为「设备字体 + 本机自检」——worker 会渲染一帧
带字幕与不带字幕的对照图并比对字节，不一致才认为烧录生效，否则返回可读错误。

### 11D.1 执行位置：**在用户电脑上跑，不在服务器**

精修是重任务（多路素材解码 + 两次编码 + 防抖分析）。实测把 5 路 1440×2560 的 filtergraph 塞进
5.8G 宿主容器会被 SIGKILL（退出码 -9）。因此链路固定为：

```
小钰 → video_finish 工具（服务端）
   ├─ VideoEditService.build_finish_payload：解析素材引用 → 签名直链 → 渲染 ASS 字幕（**只编排**）
   ├─ finish_on_local_device → resolve_desktop_bridge(account_id) → 桌面 bridge(9876) /render
   ├─ 用户电脑 scripts/render_worker.py：下载素材 → 逐段归一 → 装配 → 成片级响度归一（本机 CPU 出片）
   └─ fetch_local_artifact（/artifact）→ VideoEditService.store_local_artifact → 成品库
```

**通道不可用时不回退云端**：工具返回可读提示「成片精修是重任务，默认只在你自己的电脑上执行
（避免占满服务器）；请打开桌面客户端后重试，或先用 video_trim / video_concat 做轻量剪辑」。
（云端 `VideoEditService.finish_video` 旧路径已于 2026-10-13 删除——零生产调用方，属死代码。）

### 11D.2 流水线三个阶段（内存与画质的权衡）

| 阶段 | 内容 | 为什么 |
| --- | --- | --- |
| 逐段归一 | `vidstabdetect` → `vidstabtransform`+`unsharp` → trim 掐头去尾 → 变速（setpts+atempo）→ 统一规格 → 调色 → 音频高通/`afftdn` 降噪/段间响度对齐。**图片（静帧）例外**：按 `out_sec-in_sec` 用 `-loop 1 -framerate N` 循环铺满 + `anullsrc` 静音音轨（见 §11D.7） | 防抖与规格统一各只做一次；单段内存峰值低 |
| 装配 | `xfade` 转场 + 首尾 `fade` → 安全区字幕（显式 ASS）→ `acrossfade` → BGM（取片段/循环 + `sidechaincompress` 侧链压低 + `amix`）→ 真峰护栏 `alimiter` | 一次编码完成全部合成 |
| 成片级响度归一 | 实测 I/TP → 确定性线性增益 `volume` + `alimiter` → `-ar 48000`；`-c:v copy` | 段间对齐与 BGM 混音都会改变整体响度，只有成片后可测；视频流复制、只重编码音频（21.8s 片 <3s） |

**响度为何不用 loudnorm**：单遍 loudnorm 只是近似（实测 -12.19 LUFS，偏目标 1.8dB）；改用
`measured_*` 两遍后，高动态范围素材（原声近静音 + BGM 音乐，LRA≈21.9）会让 loudnorm 落
**Dynamic 模式并拒绝衰减**（二次应用仍停在 -11.85）。故收敛为确定性公式：
`gain = min(target_LUFS − measured_I, target_TP − measured_TP)`——同时满足响度与真峰两个约束。

### 11D.3 本机侧的前置条件（缺一不可）

| 依赖 | 说明 |
| --- | --- |
| 桌面端在线 | 设备注册（`desktop_device`，心跳租约 **300s**＝5 个心跳周期）→ `resolve_desktop_bridge` 才能解析出 bridge 地址与 token |
| 本机 ffmpeg/ffprobe | 随包 `resources/render-runtime/`（打包用 `npm run stage:render`）；dev 模式经 `HYPERFRAMES_FFMPEG_PATH` / `HYPERFRAMES_FFPROBE_PATH` 注入 |
| 随包 worker 版本 | `resources/yujianwo-worker/yujianwo-worker.exe` 必须**包含 finish 作业**（`_run_finish`）；旧包会返回误导性错误 → 发布前重建 worker 与安装包 |
| 注册必须真的发生 | 桌面端 `registerThisDevice()` 的**唯一触发点**是 bridge `listen` 回调（绑定成功才注册）。历史上用 `setImmediate` 提前触发 → 被 `bridge_not_bound` 守卫静默拦下且**无重试**，服务端一直持有上一轮旧 bridge token → 本机能力全 401（见 §11D.5） |

### 11D.4 实测缺陷守卫（2026-10-13，均已在真机复现后修复）

| 缺陷 | 根因 | 守卫 |
| --- | --- | --- |
| 防抖**静默失效** | `vidstabdetect=...:result=C:/Users/...`：滤镜里 `:` 是选项分隔符，Windows 盘符路径裸写必解析失败；worker 捕获异常后跳过 | `_filter_path()` 统一转义（三处滤镜路径共用）+ 4 例单测 |
| 音轨 96kHz | loudnorm 内部 192k 处理，链路未回落 | 装配/归一两条命令显式 `-ar 48000` + 单测断言 |
| 响度 -11.85 | loudnorm Dynamic 模式拒绝衰减 | 确定性线性增益 + 3 例单测 |
| 变速片段被截断 | `_clip_duration` 对已变速的实测时长再除一次 speed | `test_clip_duration_is_post_speed_probe` |
| 字幕切断词 | 14 字硬换行 | 标点优先换行 + 3 例单测 |
| 成片取回被拒 | `/artifact` 只认渲染前缀，精修目录是 `hf-local-finish-*` | 前缀收敛 `_WORK_DIR_PREFIXES` + 4 例单测 |

### 11D.5 成片必备要素：开场大标题 / 画中画 / BGM（2026-10-14 落地）

用户原话：「视频并没有其他要素，标题字幕，画中画内容，恰当的BGM，纯用的原声裁剪，
这不符合一个合格视频的规范」。引擎补齐三层要素，**全部由计划驱动**（模型只写字段）：

| 要素 | 计划字段 | 引擎实现（`ffmpeg_finish.py`） |
| --- | --- | --- |
| 开场大标题 | `subtitles.cues[].role = "title"` | `render_ass` 输出**双样式 ASS**：`Title`（约 7% 高、顶部居中 Alignment=8、`BorderStyle=3` 半透明底框、行宽 ≤8 字、layer=1 压普通字幕之上）+ `Default`（底部字幕）。`normalize_cue_role()` 归一别名（标题/大标题/开场/hook→title） |
| 画中画 / 贴纸 | `overlays[{document_id,start,end,width,anchor,margin,opacity}]` | 输入 `-stream_loop -1` 铺满时间窗 → `scale=W:-2`（+ `colorchannelmixer=aa` 透明度）→ `format=yuva420p` → `setpts=PTS-STARTPTS+start/TB` → `overlay=x:y:enable='between(t,start,end)':eof_action=pass`。锚点五选一（`top_left/top_right/bottom_left/bottom_right/center`，默认 bottom_right）由 `_overlay_position` 保证不越界；最多 6 个、最小宽度 60px。**叠加在字幕之前**（字幕恒在最上层） |
| BGM | `audio.bgm{document_id,gain_db,duck,loop,in_sec,fade_out_sec}` | 既有链路（`atrim` 按成片时长 + `sidechaincompress` 侧链压低 + `amix` + 尾部 fade）。**导演规范要求：用户没说不要就必须有 BGM**，禁止只留原声 |

**丢字段守卫**：`normalize_plan` 必须把 `role` 透传到归一后的 cues——`build_finish_payload` 是拿
归一结果去 `render_ass` 的，中间层丢 `role` 会让「模型写了 role=title、成片没有大标题」静默发生
（实测命中）。守卫用例：`test_normalize_plan_preserves_cue_role` + `test_render_ass_emits_title_style_on_top_layer`。

**真机验收（2026-10-14）**：小钰自主完成 5 段抄经素材 → 生成/入库两张图（标题卡 + 画中画）→
`video_asset_clean` 抽出 BGM 音轨 → `video_finish` 一次出片；成片 1080×1920/30fps/21.2s，
含开场大标题（顶部大字）、两处画中画（右上标题卡 0–3s、右下笔烛 6–11s）、底部字幕，
**-14.51 LUFS / 真峰 -1.51 dBTP**（规格 -14 / ≤-1.5）。

### 11D.6 实测缺陷守卫（2026-10-14，自主出片链路）

| 缺陷 | 根因 | 守卫 |
| --- | --- | --- |
| 成片无大标题（计划里有） | `normalize_plan` 只保留 cue 的 start/end/text，**丢弃 `role`** → `render_ass` 永远走 Default 样式 | role 透传 + 2 例单测（含 layer/Alignment/BorderStyle 断言） |
| 生成的图**用不上**（画中画无料） | 图片工具只回 URL，**丢掉 UploadFile.id** → `upload_to_knowledge_base`（认 file_id）无法建档 | 生成资产落库收敛为单一入口 `generated_asset_persistence.persist_remote_asset`（返回 `url/id/name/mime_type/extension`，与 artifact 契约同形）+ `build_image_result`/`build_video_result` 透传 `id` |
| 抽出的音频解析报错 | 音频被标成 `media_type=video`（`.mp4`），L1 对它做**抽帧** → ffmpeg 失败、status=error | `store_render_output`/`store_local_artifact` 支持 `media_type=audio`（`.m4a` + `audio/mp4`）；`video_asset_clean` 抽音频显式传 `audio` |
| 图片/音频放不进素材库 | 素材库是 `video` 板块（硬约束只允许视频扩展名），png/m4a 被拒 | 导演规范明确「生成/下载的图片、抽出的音频放进 **mixed** 板块库（可 `create_knowledge_base` 新建「视频创作素材」）」；板块拒绝文案补「改用混合板块」的可执行提示 |
| 小钰选中已废弃的 `dalle3` | 旧版 DALLE 工具要求裸 `OPENAI_API_KEY` 环境变量（违反配置走 admin），加载即抛错，白耗迭代 | **下线该 provider**（代码目录 + `providers.yaml` + 迁移 `e9a0b1c2d3f4` 清理 DB 行，同步服务只增不删故必须写迁移） |
| 桌面端在线却「本机能力不可用」 | ① 注册用 `setImmediate` 早于 bridge `listen` 回调 → 被守卫静默拦下且无重试；② 本地 IPC 读 env/默认端口，而 worker 因端口被占已顺延 → 打到**旧实例的孤儿 worker**（旧 token） | 注册移入 `listen` 回调；`workerPorts` 作为本次运行实际端口的**单一权威**（本地 IPC 全部改读它）；所有前置守卫补可读日志（静默 early-return 是本类故障长期查不出的原因）；瞬时失败（timeout/network_error）10s 快速重试 |

### 11D.7 图片（静帧）素材与无音轨素材（2026-11-13 真机缺陷修复）

**缺陷**：纯图片素材 + 字幕的竖屏草稿渲染失败（`last_error="成片时长过短（<0.5s）"`）。
根因是逐段归一固定执行 `trim=start=in_sec:end=out_sec`——图片没有 15 秒时长，trim 后只剩
单帧（≈0.04s）；`build_finish_command` 用归一产物**实测时长**算总时长，`total<=0.5` 直接拒绝。

**修复（单一权威：素材类型随 clip 走）**：

| 环节 | 实现 |
| --- | --- |
| 类型判定 | `VideoEditService.build_finish_payload` 按 `knowledge_document.media_type` 写入 `plan.clips[i].source_kind`（`image`/`video`）；缺失或历史默认值 `document`（该列上线时无回填）时回退 `media_type_for_extension(upload_file.extension)`（同一权威，不另写扩展名表）。`normalize_plan` 白名单透传该字段 |
| 图片归一 | `build_clip_normalize_command(source_is_image=True)`：`-loop 1 -framerate <fps>` + 输出 `-t (out_sec-in_sec)`，`speed/speed_curve/stabilize` 不适用；`anullsrc` 生成静音 AAC（装配遍要求每段都有 `[i:a]`）；分辨率/帧率/pix_fmt 与实际视频片段同规格 |
| 静音视频 | worker 用 ffprobe 探测源音轨（`_probe_has_audio`）；无音轨时同样补 `anullsrc`，`-shortest` 以视频流为准 |
| 时长 | `clip_durations` 仍取归一产物**实测**时长（图片应≈plan 窗口）；`estimate_output_seconds` 对 `source_kind=image` 按窗口计（忽略 speed） |
| 静音成片响度 | `build_loudness_normalize_command` 对 `-inf`/`nan`/≤-70 LUFS 的实测值给 **0dB** 增益（历史缺陷：`float("-inf")` 合法 → `volume=infdB` → 成片音轨变成满幅直流/爆音） |

守卫用例：`TestImageClipNormalize`（含真实 ffmpeg：图片归一 2s + 有音轨）、
`TestMixedImageVideoAssembly`（图片+视频混合装配时长）、`test_silent_measured_values_do_not_produce_infinite_gain`、
`test_run_finish_marks_image_clip_and_skips_loudness`。

---
## 11E. 内置工具：素材加工 `video_asset_clean`（去水印 / 提清晰度 / 抽音频）

用户原话：「网上找到的素材需要去水印，然后提升清晰度」「音频也需要根据视频长度进行选择性
片段裁剪使用」。前者由本工具完成；后者由 `video_finish` 的 BGM 按成片长度 atrim/循环完成，
本工具负责**把音频从素材里抽出来**（48kHz m4a，可直接当 BGM）。

| 项 | 值 |
| --- | --- |
| provider | `video_edit_tools`（第六件） |
| 执行位置 | **用户电脑**（与成片精修同通道：`job: "clean"`）。放大与去水印都要重编码整条素材，属重任务 |
| 命令构造 | `api/internal/core/video/ffmpeg_asset.py`（纯函数 + 校验） |
| 落库 | 默认回**素材同库**（`store_local_artifact(base=...)`）；可指定 `target_knowledge_base_id` |
| 音频入库标记 | `extract_audio` 的产物以 **`media_type=audio` + `.m4a` + `audio/mp4`** 入库（2026-10-14 修复：此前标成 video，L1 对它做抽帧 → ffmpeg 失败、文档 `status=error`，素材库里全是坏音轨） |

**两条去水印通道**（工具会提前给出可读错误，不把 ffmpeg 原始报错甩给用户）：

| 水印位置 | 通道 | 约束 |
| --- | --- | --- |
| 画面内部 | `delogo` 插值抹除 | **不能贴边**（ffmpeg 报 `Logo area is outside of the frame`）→ 校验层直接拒绝并建议改用 crop |
| 贴边 | `crop` 裁掉边条 | 裁后至少 64px |

**提清晰度**：`scale`（lanczos）+ `unsharp`；不放大时只做锐化（放大是重活，非必要不做）。
`width/height`（目标尺寸）与 `scale`（倍率）二选一。

**多产物清理语义**（2026-10-13 实测缺陷）：素材加工同时产出视频与音频、放在同一工作目录，
而 `/artifact` 原本「取走即清理目录」→ 先取视频后音频被一起删掉（`产物不存在或已被清理`）。
现由调用方通过 `cleanup: false` 延后清理（最后一个产物取走时才清目录）。

## 11F. 内置工具：风格学习 `video_style_learn`（对标账号 → 风格画像）

用户原话：「用户给出分享链接，小钰可以自己去学习目标账号的剪辑风格和内容风格，然后根据
用户提供的主题主动完成内容的创作」。工具按「**能测的机器测、要理解的交模型**」分层：

| 层 | 内容 | 谁来做 |
| --- | --- | --- |
| 可测量 | 节奏（切点密度/平均镜头长度）、画幅/帧率、时长、响度、抽帧 | 本工具：**本机执行**（切点检测要完整解码整条参考视频，属重任务；`job: "style_probe"`） |
| 要理解 | 文案风格、内容结构（钩子/价值点/CTA）、字幕视觉样式 | 参考视频入库后走既有 L2 解析（ASR 转写 + 视觉时间线）；字幕样式可对抽帧用 `vision_analyze` |

- 命令与画像组装：`api/internal/core/video/ffmpeg_style.py`（切点解析 / 节奏归纳 / 画像聚合 / Markdown 渲染，均纯函数）。
- 聚合口径：节奏取**中位数**（不被一条异常样本带偏）、画幅取众数、响度取中位数。
- 输入两种：`link`（分享链接/直链，best-effort 解析 `playAddr`/`url_list`/`og:video`/`<video src>`；抓不到时给可读提示，
  不瞎猜）或 `document_ids`（已在库参考素材）。
- 产物：`style_profile`（JSON + Markdown 文档，含 JSON 代码块便于程序化复用）+ 参考素材，
  统一存入**系统预置「风格画像」库**（`get_or_create_style_profile_base`，mixed 类型：素材库多为
  video 板块（硬约束只允许视频扩展名），画像 .md 会被拒；成品库又禁止上传，故按需建 mixed 库）。

### 11F.2 第三方长任务的异步化：提交 + 轮询回调（2026-10-13）

**判据**：任何「等第三方出结果」的调用都不得占着线程等——长等待一律拆成
「秒级提交 → 落库 → 周期轮询 → 完成后回调（入库 + 回填对话消息）」。

| 能力 | 旧形态（问题） | 现形态 |
| --- | --- | --- |
| AI 视频生成 `bailian_video_generate` | `bl video generate --download` 同步轮询，**一个 Celery worker 被绑住最长 55 分钟**（实测峰值排队约 25 分钟） | `--async` 提交（实测 **0.6~0.8s** 返回 task_id）→ 落 `ai_video_job` → beat 每分钟 `poll_ai_video_jobs` 查状态（实测 **0.8s/次**）→ `succeeded` 才 `bl video download` 取件入库并回填 |

实现要点（都在 `internal/service/bailian_video_service.py` + `internal/task/bailian_video_tasks.py`）：

- **状态机**：`submitted → running → succeeded | failed | expired`；超过 3 小时未完成判 `expired` 并通知
  （不再「永远等一个不来的结果」）；失败与超期都走既有通知通道回告用户可读原因。
- **轮询租约**：`updated_at` 20s 内的作业本轮跳过，beat 重叠执行时不重复查询/重复下载。
- **单作业异常隔离**：一个作业查询失败只回滚该次事务，不阻断同批其它作业。
- **重复提交防护**：`(provider, task_id)` 部分唯一索引；冲突时回滚并复用既有作业（不重复计费/重复回填）。
- **可恢复**：作业落库而非只放 Redis——进程重启后未完成作业仍会被轮询到。
- **CLI 输出解析必须按括号深度扫描**（实测缺陷）：真实 `bl video task get --output json` 是**多行** JSON，
  成功结果还含嵌套对象；用正则（且漏 DOTALL）会解析失败 → 状态永远判成 unknown → **永不下载**。
- **下载参数是 `--out` 不是 `--output`**（实测缺陷）：`--output` 是全局格式开关，传它会报
  `Missing required flag: --out`——这类「接口臆造」只有真机调用才能发现，单测只能覆盖我们自己写的参数名。
- **改状态前必须重新查询作业对象**（实测缺陷，最隐蔽）：`store_render_output` 等 BaseService 方法内部
  走 `auto_commit()`，提交后会 **remove scoped session**；先前查到的 job 实例随即变成 detached，
  此后的 `job.status = ...` + `commit()` **静默写不进库** → 作业永远停在 running、每分钟重复下载并
  重复入库（实测产生 9 份重复成品）。修法与 `BaseService.update` 的「先重新 attach」同源。
- **下载失败按次数预算收敛**（`_DOWNLOAD_MAX_ATTEMPTS=3`）：百炼已出片后的取件失败多为网络抖动，
  可自愈；但硬错误（参数/权限）不再无限重试——否则用户要等 3 小时超期才收到失败。
- **裸状态码要转人话**：百炼对不存在的任务返回 `task_status: UNKNOWN`，直出用户只会看到 "UNKNOWN"，
  现映射为「任务在百炼侧不存在或状态未知（可能已过期）」。

### 11F.1 导演提示词 `short_video_director`（按需注入）

提示词内容存 `api/internal/core/prompts/system_prompts.yaml`（YAML seed，admin 可改），
2026-12-09 重排为**五步执行顺序**（用户明确指出「先生成一堆用不上的素材再糊在一起」是错的）：

| 步 | 阶段 | 要点 |
| --- | --- | --- |
| **第 0 步** | **盘点已有资产（必须先做）** | ① `list_knowledge_base_documents` 看素材库（视频/图片/音频分开）② `file_center` 看近期上传/生成 ③ `platform_my_works` 看自己已发布作品。**跳过这步直接生成 = 在不知道家底时凭空造** |
| **第 1 步** | **先写脚本，不是先做素材** | 镜头表：每镜写清 画面内容 / 时长 / 对应文案（字幕）；结构 钩子(前3秒) → 场景/价值点 → CTA。脚本先用文字给用户看（可改），**脚本确定前不许生成素材或剪辑**；每镜标注素材来源：已有可用 / 需加工 / 需生成 |
| **第 2 步** | **按脚本从已有资产选材** | 逐镜对照脚本挑；信息不足用 `video_analyze` / `video_batch_analyze`（≤12 段一次）确认画面，**不凭文件名猜**；选中素材必须入库拿 `document_id`（只有文件中心不算可用） |
| **第 3 步** | **只对「确实缺」的镜头补（最后手段）** | 代价从低到高：换关键词再检索 → `web_search`+`media_fetch` → 生成（图片 `image_generate` / 视频 `video_generate`·`bailian_video_generate` / 文字卡 `render_video`）。**显式禁止**：先批量生成再回头拼、为未定稿脚本大量生成、同镜头重复生成。落库选对板块（纯 video 库拒收 png/音频 → mixed 库）；外部素材先 `video_asset_clean` 加工 |
| **第 4 步** | 建草稿 / 出片 | 素材齐了再动手：先看方案用 `video_create_draft`（后续用 `video_edit_draft` 在同一条草稿上改、可回滚）；直接成片用 `video_finish`；找不回草稿用 `video_list_drafts`，不猜 draft_id |

风格对齐（在第 1 步写脚本时一并考虑）：查「风格画像」库 → 有就按其节奏/画幅/字幕节奏写脚本；
用户给了对标链接或提到自己账号 → 先 `video_style_learn` 产出画像再写；都没有 → 按平台默认规范，不空等。

成片硬指标（不达标就重做）：① 开场大标题（`subtitles.cues` 开场条加 `role: "title"`，≤8 字，前 3 秒）
② BGM（没说不要就必须有，禁止只留原声）③ 画中画/贴纸（`overlays` 至少一处）；
另含每段 2–5s、转场 0.3–0.5s、20–40s、字幕 ≤14 字、统一调色、-14 LUFS。

**注入条件**（`assistant_agent_service._build_director_section`）：本轮工具池**选中或近失**的工具名
命中 `_VIDEO_TOOL_NAMES` 时才追加——导演规范有几千字，与视频无关的对话不该背上这份 token。

> ⚠️ **`_VIDEO_TOOL_NAMES` 漏登记是致命断链**：漏一个工具，走它的轮次就**完全没有导演规范**。
> 2026-12-09 实测：出片草稿链（`video_create_draft`/`get`/`edit`/`list`/`render_draft`，2026-10-15 新增）
> 与素材生成（`video_generate`/`image_generate`/`bailian_video_generate`）、素材解析
> （`video_analyze`/`video_batch_analyze`/`video_deconstruct`）**全部未登记**，于是「先建草稿」的轮次
> 模型看不到任何纪律，直接调 `video_generate`×4 + `image_generate`×4（250 秒、烧算力）。
> 守卫：`test/internal/service/test_video_director_prompt.py` 遍历 `video_edit_tools/` 目录的 yaml
> 自动比对 `_VIDEO_TOOL_NAMES`，新增视频工具漏登记直接失败；同时断言提示词含
> 「盘点在前 / 脚本在选材前 / 生成是最后手段 / 禁止先批量生成」。

**已知工具层缺口（待改造）**：草稿 `plan` 只有 `clips/transitions/overlays/audio/subtitles/output`，
没有 `script` / `storyboard` 字段——脚本目前只能以文字形式存在于对话里，工作台看不到、跨轮易忘。
改造方案（放宽 plan + 脚本→字幕/clips 转换 + 工作台脚本视图）见
`docs/superpowers/plans/2026-12-09-video-script-first-pipeline.md`。

内容归提示词库（DB 侧由 `SystemPromptLibraryService.ensure_seed_prompts()` 同步，
双源保护：admin 改过的 `source=custom` 不被 YAML 覆盖）。

---
## 11F9. 平台工具面：登录态 / 我的作品 / 草稿 / 发布（2026-10-14）

| 工具 | 作用 | 关键语义 |
| --- | --- | --- |
| `platform_login` | 查平台登录态 | 未登录给「桌面扫码」可执行指引 + `user_action`（对话内卡片） |
| `platform_my_works` | 读**自己账号**的作品链接 | 设备端带登录态浏览、服务端解析；未登录 `login_required`（不静默抓公开内容） |
| `platform_save_draft` | 成片 → 待发布草稿 | 标题/正文/话题/封面；改内容即回 draft（支持"让小钰改进"） |
| `platform_list_drafts` | 草稿列表 | 按平台/状态过滤，发布前确认目标 |
| `platform_publish` | 审批后发布 | **高风险 + 每次必确认**；默认**半自动**（填好内容停在发布按钮前） |

- 登录态：`platform_session`（加密存储、脱敏接口、桌面 persist 分区复用）；判据是
  **页面 URL 是否仍在登录页**（实测未登录也会下发会话 cookie，不能用 cookie 判登录）。
- 发布执行：桌面端 `/platform action=publish` → 打开发布页 → CDP `DOM.setFileInputFiles`
  塞入**本机成片**（无需下载）→ 填标题/正文（话题 `#话题` 追加）→ 默认不点发布。
  选择器集中在 `desktop/platform-works.js::PUBLISH_CONFIGS`（页面变化只改一处）。
- 草稿文件位置：成片在**本地知识库**时只在用户电脑上（`platform_draft.local_path`），
  云端库时走文档 `document_id`；草稿本身不复制文件。

## 11G0. 知识库存储位置（本地 / 云端）与产物落本机（2026-10-14）

用户需求：「用户可以自己选择是存本地还是存云端，存本地则不需要消耗云端存储容量；
小钰干活时也能读这个标识」。

- **建库**：`create_knowledge_base` 新增 `storage_location`（cloud 默认 / local）；
  Web 建库请求同样支持（`create_user_content_base_with_req` 透传）。
- **可见性**：`list_knowledge_base_documents` 返回 `knowledge_base.storage_location`；
  本机任务据此直接用本机路径，省一次上传+下载。
- **产物落本机**：目标库为本地库时，`video_finish` / `video_asset_clean`
  **跳过 `/artifact` 取回**（不把成片读回服务端），改为：
  取设备本地库根目录（bridge `/localfile op=root`）→ 作为 `persist_dir` 交给 worker
  → worker 把产物（含抽出的音频）复制到稳定目录 → 服务端登记
  `upload_file{storage_backend='desktop_local', key=稳定路径, device_id}`。
  **工作目录不能直接登记**：它在 %TEMP% 下、24h 后被清扫（登记它文件一天后消失）。
- **读取**：解析取字节的唯一入口 `_download_to` 按 `storage_backend` 分派，
  `desktop_local` 走设备通道按需拉取（原文件不上云）；桌面离线给可读错误。
- **删除与配额**：销毁走本机回收站（可恢复）；本地文件从未计入云端配额，销毁时**不释放**
  （否则配额被算少）。
- **设备通道**：bridge `/localfile`（Electron 主进程进程内处理；`op=root|read|delete`），
  **只允许用户「文档/钰见我本地素材」根目录内的路径**（防被当成任意文件读取）。

## 11G. 生成类媒体资产的落库与产物契约（2026-10-14 收敛为单一权威）

**背景（平行机制清理）**：图片/视频生成工具此前各有各的落库实现——qwen 侧
`qwen/image_persistence.py` 与 atlascloud 侧 `atlascloud_shared._persist_remote_asset` 两份几乎
相同的代码，且都**只返回 URL**、丢掉 `UploadFile.id`；atlascloud 的视频工具更是返回**纯文本行**
（不满足前端产物约定）。后果：产物在对话里只有链接、没有可引用的文件 id，
`upload_to_knowledge_base`（认 `file_id`）无法把生成图建档 → `video_finish` 的 `overlays`
（画中画/贴纸）拿不到 `document_id`，自主出片链路断在这里（真机验收实测）。

| 项 | 值 |
| --- | --- |
| 落库唯一入口 | `providers/generated_asset_persistence.py`：`persist_remote_asset(url, source=…, kind=…, account_id=…)` |
| 返回契约 | `{url, id, name, mime_type, extension}`——`id` 即 UploadFile 主键，**与产物 artifact 同形**，可直透传 |
| 图片信封 | `providers/image_result.build_image_result`（`persist_and_build_result` 亦走同一落库入口） |
| 视频信封 | `providers/video_result.build_video_result`（与图片信封同约定：`ok + artifacts`，单产物双写 `artifact`） |
| 消费方 | qwen 3 个图像工具 + atlascloud 2 图 4 视频工具（共 9 个），全部改为「落库 → 信封」两步，无各自实现 |
| 删除项 | `qwen/image_persistence.py`、`atlascloud_shared` 内的 `_persist_remote_asset` / `_guess_extension`（改为 re-export 唯一入口）；旧版 `dalle` provider（代码 + `providers.yaml` + 迁移 `e9a0b1c2d3f4` 清 DB 行） |

**为什么下线 `dalle`**：它直接依赖裸 `OPENAI_API_KEY` 环境变量（违反「系统配置统一走 admin」），
运行时必抛 `openai.OpenAIError: The api_key client option must be set`；图像生成已由模型池驱动的
`qwen_image_text_to_image` / `atlascloud_gpt_image_2_*` 承担。危害实证：小钰自主出片时选中
`builtin:dalle:dalle3`、加载即失败，同类失败在一次任务里出现 4 次，白耗迭代。
`builtin_tool_sync_service.sync_yaml_to_db()` **只增不删**，故 DB 行必须由迁移显式清理。

**同族加固**：`BuiltinProviderManager._load_from_db()` 逐 provider 兜底——DB 行对应的本地代码目录
缺失时记警告并跳过该 provider，不再让一行陈旧数据拖垮**全部**内置工具加载（实测该 FileNotFoundError
曾让「从 DB 加载」整体失败）。

---
## 11H. 出片草稿链与右侧工作台（2026-10-15）

**用户需求**：一键成片后预览的应是**草稿**而非成片——可手动调整或让小钰精调微调；出片工具化/碎片化，每一步有迹可循，可精准调节参数。

### 11H.1 草稿 = 持久化的 plan（唯一 schema，渲染引擎唯一）

| 项 | 值 |
| --- | --- |
| 表 | `video_draft`（plan/version/status/rendered_document_id/rendered_local_path/source_conversation_id…）+ `video_draft_revision`（仅追加的版本快照；迁移 `f4f797c6a068`，head 接 `6adf0187e95d`） |
| plan schema | 直接使用 `normalize_plan`（`internal/core/video/ffmpeg_finish.py`）；**每次编辑后必须再过一次 normalize_plan**——唯一校验权威，模型/工作台/工具三种编辑入口共享 |
| 渲染编排 | 收敛为 `VideoEditService.render_finish_plan(account, knowledge_base_id, plan, name)`：`video_finish` 工具（一次性出片）与 `VideoDraftService.start_render`（草稿渲染）共用（禁止平行实现） |
| 写后重查（教训） | BaseService 的提交会 remove scoped session，写后实例可能 detached/expired——草稿服务的 create/edit/rollback/render 全部**写后重查**再构造载荷（与 §11F.2「改状态前必须重新查询作业对象」同源） |

### 11H.2 工具四件套（路径编辑原语，"精准调节"的落点）

| 工具 | 作用 | 要点 |
| --- | --- | --- |
| `video_create_draft` | 创建草稿（**不立即渲染**） | 给 plan；或只给 knowledge_base_id → 自动朴素初稿（该库最近视频各取开头 8 秒、最多 6 段；确定性规则、无 LLM） |
| `video_get_draft` | 读草稿 + 版本历史 | 改前先看清现状 |
| `video_edit_draft` | **路径编辑** `edits[]` | `set`（默认）/`append`/`remove`/`move`；path 如 `clips[1].out_sec`、`subtitles.cues[0].text`、`audio.bgm.gain_db`；顺序调整 `{path:'clips', op:'move', from:0, to:2}`。**禁止整份重写**（模型重写易丢字段——历史 `role` 丢失即此类） |
| `video_render_draft` | **提交**渲染（异步） | 调用即返回「已提交」（置 `rendering` + 派发 Celery）；状态机 `rendering → rendered/failed`（同草稿并发保护）；产物落成品库/本地库。进度用 `video_get_draft` 查询（见 11H.4「渲染异步化」） |

- 每次编辑/回滚生成 revision（人话 `change_summary`，如「clips[0].out_sec：8 → 4」）→ 小钰可直接复述（**有迹可循**）；回滚 = 生成新版本（历史不删）。
- HTTP（工作台用）：`GET /video-drafts`（列表）、`GET/PATCH /video-drafts/<id>`、`POST .../render`（**异步：提交即返回**，前端轮询草稿状态）、`POST .../rollback`——与工具同走 `VideoDraftService`（单一权威，仅 owner 可见，他人一律 404）。
- 工具返回均带 `workbench={type:"video_draft", id, title}` 载荷（打开协议见 11H.3）。

### 11H.3 右侧「工作台」面板（通用容器 + 可注册作业面）

- **定位**：通用多功能侧边栏——所有「大型可视化作业」都在上面展示；本次登记五类作业面，新增类型只加 registry 一项、**容器不改**。**工作台服务的是当前上下文（2026-10-21 修正）**：对话页按 `conversation_id` 隔离（每个会话独立 nav stack，切换会话不串），非对话页使用全局作用域；首页是中性空态 `workbench_home`，**不再是「账号下全部草稿」列表**。
- **作用域模型（2026-10-21，用户反馈「它变成了视频草稿的独立展示区，跨会话还能看到旧草稿」）**：
  - `workbenchState` 仍是单例响应式（读取方零改动），但内部按作用域 `Map<scopeId, {open, stack}>` 保存；`workbenchState.conversationId` 表示当前作用域绑定的会话。
  - `DefaultLayout` 监听路由：`pages-home` → 会话 id（首轮未落库用 `__new__`，创建后迁移到真实 id）；其余页面 → `__global__`。`__new__` 与全局作用域都视为**无会话上下文**（不显示草稿入口、不请求草稿列表）。
  - 切换作用域时保存当前栈、恢复目标栈；**新会话默认空**，不会继承别的会话打开的草稿/文件。
  - 工具声明 `workbench={...}` 在终态打开前校验所属会话（流式期间用户切走时，旧会话的作业面不会弹到新会话）。
- **导航模型（2026-10-16 重构，参考 ZCode 侧栏）**：`workbenchState.stack` 为**导航栈**（末位=当前作业面）——`pushWorkbench` 压栈进入子页（本会话草稿 → 草稿详情、图片查看器 → 图片编辑器），栈深 >1 时**统一头部**显示「返回」（`workbenchBack` 弹栈，栈底时关闭）；`openWorkbench`（工具声明/外部跳转）**重置栈**；`reopenWorkbench`（浮标点击）保留原层级恢复。**所有作业面共用同一头部**（返回/标题/关闭——面板不再自画头部），可读性基准：面板正文 13px / 次要信息 12.5px / 轨道块标题 12.5px、块高 44px（画面轨道）、统一 12px 圆角与卡片间距（2026-10-16 用户反馈"可读性极差"后的全面升级）。
- **变速曲线 / 光流补帧 / 转场与调色扩展（2026-10-16 用户需求：「变速曲线我们有吗，变速完有没有智能补帧？补帧最好能有光流法」「剪辑效果差点意思」）**：
  - **变速曲线**（`clips[i].speed_curve`）：点位式分段线性速度（`[{pos: 0~1, speed: 0.25~4}]`，≤8 点，端点自动补齐；`speed` 与曲线并存时曲线权威）。视频用 `setpts` **分段积分表达式**（`F(t)=C+ln(s(t)/s_i)/k`，逗号转义防 filtergraph 拆行——实测坑）；音频按**同一边界**分段 `atempo`+`concat`（段平均速度由同一积分函数推导，边界精确对齐不跑调）。前端为「子弹时间」预设（中心/时长/倍率三参数生成 6 点位）；预览播放器用曲线反演（二分）+ `playbackRate` 跟随瞬时速度。
  - **光流补帧**（`clips[i].interpolate: "none"|"optical_flow"`）：ffmpeg 内置 `minterpolate`（运动补偿，无外部模型）；在归一那一遍变速后按输出帧率插帧。CPU 开销大（分钟级）——重任务本就在用户桌面端执行，前端勾选有性能提示（预览不做插帧）。
  - **转场扩展**：`transitions.type` 从 `fade/none` 放开到 xfade 常用 **17 种**（dissolve/fadeblack/fadewhite/slideleft…wipeleft/pixelize；别名归一含中文如「叠化」）。预览近似：fade/dissolve 叠化、fadeblack/fadewhite 闪黑白、slide* 位移，其余以叠化兜底（成片按 xfade 真效果）。
  - **调色扩展**：4→8 预设（+cinematic 电影感 / mono 黑白 / fresh 清新 / film 胶片；中文别名归一；预览用 CSS filter 近似映射）。
  - **验证**：真实 ffmpeg 数值用例——子弹时间曲线（源 2s）输出 **2.464s == 积分推导**（±0.25）；光流 0.5x 慢放输出 ≈2s；前端 `video-plan.spec.ts` 以**同一数值跨端锁定**（预览时长不得偏离成片）。
- **画面轨道 + 连续播放预览（2026-10-16 用户反馈"时间轴完全看不懂、只有小钰看得懂"→"别丢半成品""最后这个也做完"）**：时间轴从纯色数据条升级为**剪映式完整预览**——① **胶片条**：片段块底图走 `GET /documents/<id>/poster-strip`（ffmpeg `tile=Nx1` 一次拼出多帧长图，每秒 1 帧、上限 12 帧；贴纸块用 `poster` 单帧原图）；② **监视器 = Canvas 实时合成播放器**（`TimelinePreview.vue`）：点播放，画面按计划连续流动——多片段顺序、fade 转场（双 video 轮换 + 预载，交叉淡出）、画中画/贴纸（锚点定位与后端 `_overlay_position` 同口径）、字幕（ASS 比例近似：标题 7% 高度横幅、正文 3.2% 底部安全区）、调色（`GRADE_PRESETS` 的 CSS filter 近似）、BGM（`gain_db` → 线性音量，ducking 动态压低为预览近似不做）；**rAF 主时钟**推进成片时间轴（video 仅作画面源、漂移 >0.25s 校正），播放头/时间轴/控制条双向联动（播放推进播放头、拖刻度尺 seek 播放器、点片段跳起点）；素材直链 `GET /documents/<id>/play-url`（浏览器直连存储；canvas drawImage 跨域仅污染画布、不影响呈现）。服务 `DocumentPosterService`（`storage/poster-cache/` 磁盘缓存；实测 13MB 素材首抽 1.6s（冷启动一次 15s 后消除）、缓存命中 0.02s；**只认 document_id**——服务端按素材真实归属解析库，plan 里 items 级 kb 可能为空（模型漏填），要求调用方传 kb 会静默丢封面；ffmpeg 对 HTTPS 输入会 SIGSEGV，统一"下载后本地抽帧"）。时间几何（片段时长/偏移/总长/定位）收敛为 `ui/src/shared/views/video-plan.ts` **单一权威**（面板与播放器共用，禁止各写一份）。
- **打开协议（与 `user_action` 同一机制）**：工具结果含 `workbench={type,id,...}` → `FunctionCallAgent._extract_workbench`（与 `_extract_user_action` 共用 `_extract_result_declaration`）→ `build_tool_progress_thought(workbench=...)` 进进度载荷 → 前端 `consumeWorkbenchDeclaration` 在**终态**打开（同作业面幂等，流式不抖动）。作业面身份键依次取 `id / document_id / entry_id / url / items[0] / name`（2026-11-03：只认 id 时，按 URL 打开的两份文档会塌成同一 key，第二份预览不切换）；同 key 新声明合并新字段（刷新签名 URL），不新增导航层。

| 作业面 | 能力 | 关键实现 |
| --- | --- | --- |
| `workbench_home` 工作台首页 | 中性空态：说明工作台承载当前上下文的作业；对话作用域下提供「查看本会话成片草稿」入口；**不列任何跨会话列表** | `WorkbenchHomePanel.vue`——浮标在无作业面可恢复时的落点（2026-10-21 由草稿列表改为通用首页） |
| `video_draft` 出片草稿 | **画面时间轴**（2026-10-16 可视化重做：片段块 = 素材封面帧**胶片式平铺**、时间刻度尺、点击/拖动刻度定位**播放头**、选中片段出**大图预览卡**）+ 拖片段边缘改 in/out、拖主体调顺序、拖字幕/贴纸改时间（0.1s 吸附、块高 44px、手柄 12px 带 hover 亮条）、缩放（1–8x）、参数面板精调（含**删除该片段**）、版本历史回滚、渲染（异步提交+轮询）、撤销（Ctrl+Z）、「让小钰改」 | `ui/src/shared/components/workbench/panels/VideoDraftPanel.vue`；封面走 `GET /documents/<document_id>/poster`（`DocumentPosterService`：视频首帧/图片原图 + 磁盘缓存，只认 doc id——plan 里 items 级 kb 可能为空）；保存=与服务端基线**对账生成最小 edits[]**；详情加载校验 `source_conversation_id` 与当前会话一致 |
| `video_draft_list` 本会话草稿 | 当前会话创建的草稿列表（标题/状态徽标/摘要/版本），点击项切入对应草稿时间轴；空态含引导（一键把「帮我做一条视频」填进对话输入框）或「草稿按会话隔离」提示；刷新 | `VideoDraftListPanel.vue`——`GET /video-drafts?conversation_id=...` 服务端过滤（`VideoDraft.source_conversation_id`）；无会话上下文时不发起请求、不展示任何草稿 |
| `file` 文件预览 | docx/xlsx/pptx/pdf/文本/音视频（工作台适配：工具条 + 下载 + 文件中心入口 + 撑满布局） | 复用 `FilePreviewPanel`（本次加 `fill` 模式；admin 用法不变） |
| `image` 图片查看 | 缩放/旋转/翻转/平移/重置、多图浏览（`items`）、进编辑器 | `ImageViewPanel.vue` |
| `image_edit` 图片编辑 | **自研 Canvas 编辑器**：裁剪/旋转/翻转/画笔/马赛克/文字、撤销/重做、下载 PNG、保存到文件中心 | `ImageEditPanel.vue`；base image + ops[] 重放（撤销=弹栈，内存友好）；与 AI 改图互补（手动粗修 vs 生成式改图） |

- 布局（2026-10-21 卡片化 + 可调宽度，参考 ZCode；2026-11-03 按 ZCode 截图校准比例）：**左侧栏包裹外层**（保持既有 fixed 定位、宽度与折叠/展开动效不变），工作区底色上并列**两张圆角卡片**——中间内容卡 + 右侧工作台卡（间距 8px、同圆角、边框/卡片阴影）；右侧宽度可拖拽（左缘手柄，320–1200px，**默认按视口 40% 取 480–760px**——1920 宽屏为 760px，即 ZCode 截图中的右栏比例；未手动拖拽时随窗口缩放，双击重置回默认并清除持久化，键盘左右键微调，`localStorage['workbench:width:v3']` 持久化）；宽屏下 `max-width: min(70vw, calc(100vw - 700px))` 保护中间列不被压没；窄屏（<1280px）仍为覆盖式抽屉且不可拖拽。**浮标常驻**——有当前作用域未关闭的作业面则恢复它，否则打开通用首页（2026-10-21 起不再默认打开草稿列表）。
- 前端状态：`ui/src/shared/views/workbench.ts`（单例响应式 + 作用域 Map）；载荷类型在 `chat-stream.ts` 的 `TaskProgressPayload`（新增 `workbench` 字段）。

### 11H.4 引用补齐与跨库素材解析（2026-10-16 真机联调修复）

**背景**：桌面端完整用户链路联调（对话建草稿 → 工作台 → 拖拽 → 渲染）时，渲染被判 `failed`，last_error「缺少知识库信息：请提供知识库 id 或名称」。根因两层：① 模型手写 plan 时**漏填 items 级 `knowledge_base_id`**（本次是 2 个画中画 overlay），而 `start_render` 以空 kb 调 `render_finish_plan`（"plan 自包含"假设不成立）；② **跨库混用是常态**——同一草稿的 clip 在「抄经佛歌素材库」，画中画 `title_card.png` 却在「视频创作素材」库，用单一默认库**猜测注入会注错**（错误 kb 触发的是「素材不存在或不属于该知识库」，更误导）。

| 修复点 | 位置 | 语义 |
| --- | --- | --- |
| 引用补齐（单一实现） | `VideoDraftService.fill_missing_item_knowledge_base(plan, default_kb)` | 只为**缺失**项补齐：① 按 `document_id` 查素材**真实归属**（跨库也正确）；② 查不到（非 UUID/已删除）退 `default_kb`。三处调用：`create_draft`（显式 kb 兜底）/ `apply_edits`（模型新增项）/ `start_render`（**渲染前自愈**，内存副本不落库——自愈不改变用户可见编辑语义） |
| 解析侧兜底 | `KnowledgeBaseService.resolve_kb_and_document_refs` | 知识库引用**缺失** + 素材是 UUID → 按素材真实归属定位知识库（校验该库属于当前账号）；名称无法全局定位，故仅 UUID 素材支持该分支 |

**真机验收（2026-10-16，全链路通过）**：

- 对话：让小钰「用抄经佛歌素材库做 20 秒草稿」→ 自主申请到 `video_create_draft` 并落库（5 clips + 2 overlays）→ `workbench` 声明透传 SSE；
- UI（Playwright 注入登录态）：工作台自动打开，四轨时间轴渲染（片段/字幕/贴纸/BGM）；
- 拖拽 + 保存：首段 `5.4s → 0.2s`（指针拖拽右边缘）→ 保存 `v1 → v2`（对账生成最小 edits）；
- 渲染：桌面端本机执行 **62 秒**（bridge `POST /render` → `POST /artifact` 均 200）→ 13.3MB mp4 落**成品库**；ffprobe 复验 1080×1920 / h264+aac / **时长 13.6s，与拖拽后计划一致**；抽帧可见开场大标题 + 右上画中画（`title_card.png`，来自另一库）+ `warm_soft` 调色。

**DI 注入守卫（防同类事故复发）**：`internal/core/di_annotation_guard.py` + `test/internal/service/test_di_annotation_guard.py`——扫描全部 `@inject` 类的 `__init__` 参数与 dataclass 字段注解，禁止 `Any` 注入点。事故本体：`ToolSelectorService.embeddings_service: Any | None` 让 `injector.get()` 构造依赖时抛 `TypeError: Injecting Any is not supported`——**单测不触发**（单测直接构造服务对象、绕过 DI），但真实链路 `/assistant-agent/*`、`/conversations/*` 等整片 500。同批清掉 `TokenBufferMemory` 的误导性 `@inject`（其依赖 `conversation` / `model_instance` / `language_model_service` 全是运行态对象、由调用方手工构造，不存在 DI 构造路径；保留 `@inject` 只会让 `language_model_service: Any` 成为守卫报告的真实隐患）。

**渲染异步化（2026-10-16 落地，替代此前的"同步等待 62s / 前端 100s 超时"边界）**：`POST /video-drafts/<id>/render` 与 `video_render_draft` 工具改为**提交即返回**（校验 + 置 `rendering` + 派发 Celery `render_video_draft_task`，默认 `celery` 队列、`acks_late`、不重试——渲染失败多为确定性，失败经既有 `notify_video_edit_failed` 回告）；`VideoDraftService` 拆分 `start_render`（提交）/ `execute_render`（任务体执行）。工作台按钮提交后每 4s 轮询 `GET /video-drafts/<id>`（30 分钟上限、卸载清理），`rendered/failed` 收敛；打开工作台时若草稿在渲染中自动恢复轮询。**渲染算力仍在用户桌面端**，服务端只做编排（解析引用/签素材直链/渲染 ASS）与状态机。

**渲染运行时依赖根治（2026-10-16，替代"手动往 Electron resources 塞副本"的治标）**：

- `desktop/vendor/render-runtime/` 为**单一权威**运行时目录（`node_modules`+hyperframes、Chromium 整目录、ffmpeg/ffprobe）——打包（electron-builder extraResources）与 dev 共用同一份：`package.json` 的 dev 脚本内置 `HYPERFRAMES_RUNTIME_DIR=./vendor/render-runtime`，`render-runtime.js` 支持该 env 覆盖（新增单测）。
- `stage-render-runtime.js`：源缺失默认**报错退出**（显式 `ALLOW_MISSING_RENDER_RUNTIME=1` 才允许降级包）+ stage 后**产物自验**（cli.js / Chromium / ffmpeg / ffprobe 按已暂存部件逐项断言）——封死"静默产出残废安装包"（历史事故：安装包 render-runtime 只有 ffmpeg/ffprobe）。取源步骤（win32）写在报错信息与脚本头部。
- `main.js`：运行时缺失在**启动时**就打显眼告警（不再等到点渲染才暴露）。
- 云端渲染备用容器 `llmops-render-worker`（compose `profiles: ["cloud-render"]`，默认关）已停用：`docker update --restart=no` + `docker stop`——它此前靠 `restart: always` 随 Docker 自启至今，容易被误认为"渲染在服务器执行"；恢复：`docker start llmops-render-worker`（或 `--profile cloud-render up`）。

## 11I. 内置工具：口播视频 `create_talking_video`（2026-10-20）

「口播视频」与「素材拼接」是两种能力：后者把多段素材剪在一起（`video_finish` 等），前者让**用户自己视频素材里的人按新文稿开口说话**（音频驱动口型）。

两条生成通道（工具参数 `provider`）：

- **`workai`（小狐狸，`auto` 下优先）**：整段 TTS（系统音色，返回音频 + SRT）→ 单次 `lipsync` 对口型 → 拆出画面/音轨后统一叠加字幕、BGM、AI 标识；
- **`bailian`（百炼）**：按句分段 TTS + 分段口型 + 拼接，可控制画面比例/分辨率；
- **`auto`（默认）**：已配置小狐狸 `WORKAI_API_KEY` 时走小狐狸，否则走百炼。

### 链路

```text
用户文稿 + 人物视频素材（文件中心 entry_id）
  → create_talking_video（builtin 工具，校验后立即返回 task_id）
  → Celery：talking_video_generate_task
       1) 文稿分段（≤18 字/段；≤40 段、≤800 字）
       2) 每段 TTS（SiliconFlow CosyVoice2；音色白名单 SUPPORTED_TTS_VOICES）
       3) 百炼 `bl video ref --video-voice` 音频驱动口型（并发 4、15s 轮询、30min 超时）
       4) 分段按配音时长裁剪 → 视频/音频分别 concat → ASS 字幕（精确时间轴）
       5) 合成：字幕 + 「AI 生成」标识（drawtext）+ 可选 BGM（amix 0.22）
       6) 成品入成品库（source=artifact），回填对话可播放
```

### 工具 / provider / 任务

| 层 | 位置 |
|---|---|
| 工具 | `providers/talking_video_tools/create_talking_video.py` |
| provider 登记 | `providers.yaml` → `talking_video_tools`（category=video） |
| 运行时挂载 | `assistant_agent_service` 挂载 `("talking_video_tools", "create_talking_video")` |
| Celery | `internal.task.talking_video_tasks`（`TASK_MODULES` 登记 + 工具内 `delay()` 派发） |
| 编排服务 | `internal/service/talking_video_service.py`（`TalkingVideoService.generate`，双通道） |
| 小狐狸客户端 | `internal/service/workai_service.py`（TTS / lipsync / getTaskDetail / 结果下载） |

### 输入

| 字段 | 说明 |
|---|---|
| `script` | 口播文稿（必填，≤800 字） |
| `source_video` | 人物视频素材的**文件中心 entry_id**（必填，必须是视频） |
| `provider` | `auto`（默认）/ `workai`（小狐狸）/ `bailian`（百炼） |
| `voice` | 留空用通道默认；小狐狸系统音色（`yunxuan` 等）/ 百炼音色（`alex` 等） |
| `aspect` / `resolution` | 默认 `9:16` / `720P` |
| `bgm` | 可选 BGM entry_id（循环铺满并混音） |
| `with_subtitles` / `ai_label` | 默认 true / true |
| `name` | 成品文件名 |

### 素材与依赖

- 素材要求：正面人物、单主体、稳定光线，建议 5–60s、≤100MB。
- 镜像依赖：`ffmpeg`（`api/Dockerfile` 已加入；缺它会直接报 `ffmpeg not found`）。
- 大素材经 `FileCenterService.resolve_file_access` 以 URL 交给上游，不落本地下载。
- 小狐狸凭证：admin「内置工具-凭证」→ `talking_video_tools` → `WORKAI_API_KEY`（与百炼 `DASHSCOPE_API_KEY` **任一即可**）；服务地址默认 `https://api.workai.cc`，可用 `WORKAI_API_BASE` 覆盖。

### 验收

- 2026-10-21 小狐狸 `workai` 通道真实出片：1080×1920 / 7.38s / 2.33MB，SRT 字幕与「AI 生成」标识正常，耗时 279s，成品入成品库（`document_id=19663f6b-d273-4b15-859d-b3a8d841792c`）。
- 2026-10-21 小钰真实对话复测：小钰经 `request_more_tools` 申请后自动调用 `create_talking_video`（workai / yunxuan），v2 成片 5.67s / 288KB，成品自动回填对话消息 `artifacts`。此前工厂漏传 `message_id` / `conversation_id` 导致「只入成品库、不回填对话」，已修复并补测试。

### 已知限制

- 百炼通道需要账号可用额度：免费额度耗尽会报 `AllocationQuota.FreeTierOnly`，属账号侧边界（控制台关闭「仅用免费额度」或充值）；小狐狸按账户点数计费。
- 小狐狸通道输出画面**跟随素材**，`aspect` / `resolution` 不生效；百炼通道才支持改比例/分辨率。
- 百炼单段固定 5s，长文稿按段数线性增加耗时与费用；中文口型精度受素材质量影响。
- 小狐狸结果文件仅短暂留存，服务拿到 URL 后立即转存；TTS 单次 ≤2000 字（本工具文稿上限 800 字）。
- 尚未接入平台按次计价；API 选型与成本结论见 [口播视频 API 评估](../../research/2026-10-20-talking-video-api-assessment.md)。

---

## 11J. 平台回收站工具：list_recycle_bin_items / purge_recycle_bin_item（2026-10-21）

| 工具 | 行为 |
|---|---|
| `list_recycle_bin_items` | 列出**平台用户回收站**（知识库、文件中心、定时任务、记忆等）条目：item_id / 名称 / 类型 / 状态 / 到期时间 / **size_bytes**，并返回账号 `usage`（总占用 / 上限 / 是否自动清理）；只读，免确认。2026-10-28 补体积与上限，小钰可直接回答“回收站占了多少、清哪些能释放” |
| `purge_recycle_bin_item` | 彻底删除一条 pending 条目并立即释放云端容量；不可恢复 |

- provider：`recycle_bin_tools`（`providers.yaml` + 四件套 + `positions.yaml`），按需挂载（`assistant_agent_service`）。
- `purge_recycle_bin_item` 在 `ToolPolicy` 中登记为 **high risk + always confirm**：每次调用都会创建审批卡，用户确认后才执行（与 `os_workspace_scope` / `platform_publish` 同档）。
- 与 `os_recycle_bin` 明确区分：后者操作**宿主机操作系统回收站**，本组操作**平台用户回收站**；工具描述与 keywords 均已写明。
- 云端释放：`purge_resource` 与定时到期销毁共用；`desktop_local` 移入本机回收站且不释放云端配额。

## 11K. 账号设置工具：小钰代改主题 / 昵称 / 头像 / 邮箱 / 密码（2026-10-21）

| 工具 | 行为 | 风险 |
|---|---|---|
| `account_get_settings` | 读取当前账号昵称、脱敏邮箱、头像、主题、隐私密码状态 | 只读，免确认 |
| `account_set_theme` | 切换 `barbie` / `barbie-dark`，写 `account_setting.theme`，随账号跨设备 | safe（有单槽撤销，免确认） |
| `account_update_profile` | 修改昵称和/或头像 URL | safe（有单槽撤销，免确认） |
| `account_change_email` | `op=send_code` 发码到新邮箱；`op=confirm` 用验证码 + 当前密码完成换绑 | high + always confirm |
| `account_change_password` | 校验当前密码后改登录密码；成功后其它设备会话可能失效 | high + always confirm |

- provider：`account_tools`（`providers.yaml` + 5 个 `.yaml` + `positions.yaml` + 工厂），
  按需挂载于 `assistant_agent_service._ON_DEMAND_BUILTIN_TOOLS`。
- 全部复用 `AccountService` / `AccountSettingService` 既有方法，只作用于当前登录账号；
  不接受 `account_id` 入参。
- 敏感参数（`current_password` / `new_password` / `code`）由
  `internal/security/tool_input_redaction.py` 在确认记录、实时工具卡与审计载荷中统一
  脱敏；工具实际执行仍使用原始入参。模型回复禁止复述密码/验证码。
- 主题变更后的当前页面：前端在每轮回复结束时调用 `refreshThemeFromServer()` 同步
  `/account.theme`，不依赖额外 SSE 事件。

## 11M. 视频创作工作流模板 `video_studio`（2026-11-22）

把「视频精剪」从每轮 ReAct 现场编排（单任务实测 105 万 tokens / 246 条推理记录）沉淀为一条确定性工作流：

```
start(kb_name/topic/duration/aspect/requirements)
 → list_knowledge_base_documents → code 筛视频素材
 → video_batch_analyze（≤12 段批量分析）
 → llm 生成 video_finish 的 plan JSON
 → code 校验 plan → video_finish → end
```

| 项 | 值 |
| --- | --- |
| 模板构造 | `internal/core/workflow/templates/video_studio.py::build_video_studio_workflow`（`workflow_graph()` 负责多态序列化） |
| 落库脚本 | `api/scripts/create_video_workflows.py --account <用户名>`（幂等：创建/更新 graph + 发布版本） |
| 工具形态 | `WorkflowToolAdapter` → `wf_video_studio`（start inputs 即工具参数：`kb_name` 必填，`topic/duration/aspect/requirements` 可选） |
| LLM 节点 | 使用外部传入 `model_config`；为空时 `load_language_model` 回退默认 chat 模型（按模型池 tier） |

### 11M.0 为承载该模板而修的三个引擎缺口

| 缺口 | 修复 |
| --- | --- |
| LLM 输出的 `plan` 是 JSON 字符串，而 `video_finish(plan: dict)`、`video_batch_analyze(document_ids: list)` 要求结构化参数 | `ToolNode.coerce_json_inputs`：按工具 `args_schema` 字段类型**精确**还原（仅 dict/list 字段、仅 JSON 字符串），普通字符串不误伤 |
| `_build_args_schema` 对非必填只用 `Optional[T]` 不给默认值 → pydantic 仍视为必填，工具调用被迫填齐所有参数 | 非必填补 `default=None` |
| `WorkflowConfig.nodes` 声明为 `list[BaseNodeData]`，直接 `model_dump` 按父类序列化，LLM/tool 子类字段丢失（发布报「prompt 缺失」） | 模板提供 `workflow_graph()` 逐节点多态 dump |

测试：工作流全量 320 passed（模板 5、JSON 还原 7、批量分析 6）。

### 11M.1 应用可见性：`is_public` vs `is_routable`（2026-11-22）

`is_public` 同时是「应用广场展示」与「指挥官路由候选」的硬条件。需要「只给指挥官调用、不在商店露出」的专用 Agent（如刚封装好、尚未上架的视频创作）时，使用新增字段 `is_routable`：

| 字段 | 广场列表 | 路由/公开 Agent 检索 | 子代理身份解析 |
| --- | --- | --- | --- |
| `is_public=true` | 展示 | 可见 | 可见 |
| `is_routable=true`（新增） | **不展示** | 可见（DB 兜底通道） | 可见 |
| 两者都 false | 不展示 | 不可见 | 不可见 |

实现：`App.is_routable`（迁移 `f3c4d5e6a7b8`）；`public_agent_registry_service` 与 `subagent_identity_service` 的过滤统一为 `is_public OR is_routable`；广场 `get_public_apps_with_page` 仍只看 `is_public`。
另：向量索引不可用（如未配置 embedding）时，检索自动降级 DB 兜底，不再 500。

### 11M.2 参考视频拆解工作流 `reference_study`（2026-11-22）

对标视频学习路径：`start(reference_video, lang)` → `host_os/video_deconstruct`（设备端 rea-video 拆解）→ `end`。

| 项 | 值 |
| --- | --- |
| 模板 | `internal/core/workflow/templates/reference_study.py` |
| 落库 | `scripts/create_video_workflows.py --template reference_study`（幂等发布） |
| 工具 | `wf_reference_study`（参数 `reference_video` 必填、`lang` 可选） |
| 组合 | 拆解摘要可作为 `wf_video_studio` 的 topic/requirements 实现「照同款」；周期性学习用 `scripts/create_reference_study_schedule.py` 创建定时任务，拆解后更新 `video_style_learn` 风格画像 |
| 依赖 | 设备端安装 rea-video（Apache-2.0，源码 `pip install -e ".[ocr]"`）；未安装时工具返回可读安装指引 |

### 11M.3 笔记直链解析 `platform_note_video` 与拆解参数边界（2026-11-22）

用户给一条对标笔记链接（`xhslink.cn/o/...` 短链或笔记页）时，「先拿到可下载的视频」这一步单独成工具，不与拆解耦合：

| 项 | 值 |
| --- | --- |
| 工具 | `platform_note_video(url, platform="xhs")` → `{ok, video_url, title, source_url, page_text}` |
| 执行位置 | 桌面端 `/platform` bridge 的 `note_video` action：隐藏 BrowserWindow 用 `persist:platform-xhs` 分区打开链接，`executeJavaScript` 取直链；服务端只收结果 |
| 直链解析顺序 | `<video>.currentSrc`（过滤 `blob:`）→ `__INITIAL_STATE__.noteDetailMap[].note.video.media.stream.h264/h265/av1[].masterUrl` → `consumer.originVideoUrl` / `masterUrl` / `url` → `og:video` |
| 登录边界 | **打开笔记页需登录态**（登录态在桌面端持久分区里）；**拿到 CDN 直链后 `curl` 下载不再需要登录** |
| 失败语义 | 图文笔记 / 登录失效 → `error=video_not_found` + 可读 hint；桌面端未开 → `unavailable=true`；不编造直链 |
| 下游 | `video_deconstruct`（逐镜头拆解）/ `video_style_learn`（学风格）；助手纪律 4c 规定这条路径，禁止用 `web_extract` / `browser_action` / `os_terminal` 抓笔记页或猜直链 |

`video_deconstruct` 默认按**精准优先**配置，并作为**设备后台任务**执行（2026-11-22 执行模型重构后，任务时长不再被单次请求 300s 封顶，见 [08-os-automation.md](./08-os-automation.md)）：

| 参数 | 默认 | 原因 |
| --- | --- | --- |
| `background` | `true` | 开 VLM 逐镜判定 + 包装层 OCR 后常需十几分钟；后台任务秒级返回 `task_id`，进度/终态由 watcher 回投，停止本轮会 kill 设备任务 |
| `use_vlm` | `true` | 无 VLM 时实拍素材可能被判为 AI（置信度 0.4–0.6）。模型取 `vision_analyze`（qwen 系列）+ 模型池解密 key；**只发关键帧**（`REA_VLM_MEDIA=frames`）——实测把视频片段按 `image_url` 发会被 qwen 以 400 拒绝、按 `video_url` 发单镜 10 分钟不返回，而三张关键帧 33–37s 稳定返回；运动信息由确定性统计补齐 |
| `max_vlm_shots` | `12` | 精度优先：52.9s/7 镜头全部交给 VLM；镜头更多时先看最不确定的 |
| `packaging` | `true` | 逐句字幕时间轴/花字是拆解结论的一部分（OCR +100s 可接受）；只要节奏可设 false |
| `moments` | `false` | 特殊时刻额外 3–5 次 VLM 调用，仅在用户问「揭秘/反转」时开 |
| `timeout_seconds` | `3600`（钳到 ≤4h−60s） | 任务级预算；前台模式（`background=false`）会被钳到 ≤290s |
| 预检 | — | 启动后台任务前秒级检查 `rea-video` / `ffmpeg`，缺任一直接返回安装/路径指引，不在后台空跑 |

**前台模式**（`background=false`）保留给短素材快速试跑：`/exec` 300s 上限，内层 `timeout` 钳到 290s，超时返回可读错误并提示改用后台。

实测（52.9s / 7 镜头同一素材）：**默认关 VLM/包装层 129.8s**；**精准模式（VLM 7 镜 + 包装层）873s（14 分 33 秒）**，结论细化到字幕 38 句、BGM 143.6 BPM、7 段叙事线，并对工具判定与 VLM 判定冲突的镜头显式标注待核实。耗时差异即「精准 vs 快」的取舍，两者都由任务预算容纳，前台模式仅用于短素材。

## 11L. 内置工具：批量素材分析 `video_batch_analyze`（2026-11-22）


视频创作任务中，模型此前逐段调用 `video_analyze`：每段一次工具往返 + 一条长结果进入上下文。
2026-11-22 实测一次 30 秒成片任务里 9 段素材 = 9 轮 LLM + 9 条长观察，整任务 **1,049,331 tokens**。
`video_batch_analyze` 把「批量分析」收成一次调用：

| 项 | 值 |
| --- | --- |
| provider | `vision_tools`（第三件：`vision_analyze` / `video_analyze` / `video_batch_analyze`） |
| 文件 | `video_batch_analyze.py` / `.yaml` + `positions.yaml` 登记 + `__init__.py` 导出 |
| 入参 | `document_ids`（≤12，知识库 document_id）、`frame_count`（2–8，默认 4）、`concurrency`（1–5，默认 3）、`prompt`（统一附加要求） |
| 复用 | 直接调用 `VideoAnalyzeTool._run`（下载 / 抽帧 / 多帧视觉调用同一链路），不重复实现 |
| 返回 | `{ok, count, failed_count, items:[{document_id, duration_sec, timeline, analysis≤1000字}], failed:[{document_id, error}]}`；单项失败隔离，顺序按传入 |
| 挂载 | 随 `vision_tools` provider 注册；工具池关键词（`批量视频分析/素材分析/剪辑素材` 等）可检索到（实测两个视频 query 均命中） |
| 提示词配合 | 助手工具纪律 4b：**分析多段素材用 `video_batch_analyze` 一次看完，不要逐段调 `video_analyze`**；单段精读/成片复核才用 `video_analyze` |

单测覆盖并行聚合、输入顺序稳定、单项失败隔离、参数上限、分析文本截断、document_id 去重
（`api/test/internal/core/tools/test_video_batch_analyze.py`，6 passed）。

## 12. 知识库检索工具 `search_knowledge_base` 的过滤入参（P3 已落地）

运行时名为 `search_knowledge_base`（常量 `KNOWLEDGE_RETRIEVAL_TOOL_NAME`）的检索工具由 `RetrievalService.create_knowledge_retrieval_tool(...)` 构造，其 `args_schema`（`KnowledgeRetrievalInput`）在 P3 新增 4 个**可选**过滤字段：

| 入参 | 类型 | 说明 |
| --- | --- | --- |
| `query` | `str` | 检索语句（原有，必填） |
| `partition_id` | `str \| None` | 限定在某分区内检索，传分区 ID；非法 UUID 记 warning 并忽略该过滤 |
| `media_types` | `list[str] \| None` | 限定素材类型，取值 `image` / `video` / `audio` / `document` |
| `tags` | `list[str] \| None` | 按素材标签名过滤，多个标签取**并集** |
| `score_threshold` | `float \| None` | 相似度下限（0~1），低于该值的结果不返回 |

入参组装由 `RetrievalService._build_retrieval_filter(...)` 完成，产出 `RetrievalFilter` 传给 `layered_search`：四个入参全为空时返回 `None`（不过滤）；有标签名但解析不到任何标签时返回**空 `tag_ids`** 的 filter，由检索层 **fail closed**（返回空结果），**不得退化成"不过滤"**。过滤语义与 SQL 下推位置详见 [02-knowledge-base.md §11.9](./02-knowledge-base.md#119-检索过滤参数p3-已落地)。

> 注意：工具入参名为 `media_types`（复数列表），与产品设计稿中早期写的单数 `media_type` 不同，以代码为准。

---

## 13. 技能包同步状态机（`sync_status`）

`executor_type=scf` 的技能包需要把代码（`skill.py` + 工具定义）推送到远端 **SCF 云函数执行服务**（`SkillScfClient`；endpoint / 函数名等由 [admin 沙箱配置中心](./10-sandbox-runtime.md) 的 `skill_exec` 能力域决定——`http_sandbox` 取 `endpoint`，`tencent_scf` 取 `function_name`+`region`；迁移期 env 兜底 `SKILL_SCF_URL` / `SANDBOX_URL`），推成功后 Agent 才能调用其工具；`executor_type=prompt` 的技能包不涉及远端。同步结果落在 `skill_package.sync_status` 与 `skill_package_version.sync_status`。

### 13.1 取值与语义

写入方单一权威入口：`api/internal/service/skill_service.py`。

| 取值 | 含义 | 是否终态 |
| --- | --- | --- |
| `pending` | 已创建/已变更，尚未成功同步（瞬态，随后写入下面之一） | 否 |
| `synced` | 已成功同步到远端 SCF | 是 |
| `failed` | 已尝试同步但失败（原因见 `sync_error`） | 是 |
| `skipped` | 无需远端同步（非 scf 类型，或 scf 但无工具定义） | 是 |
| `not_configured` | 远端执行服务未配置（`skill_exec` 能力域不可用：`http_sandbox` 缺 endpoint、或 `tencent_scf` 缺凭证/函数名），未发起同步，原因见 `sync_error` | 否（刻意） |

**终态集合**为 `{synced, skipped, failed}`，用于 `_sync_local_package` 的"内容未变则不重推"短路判断。`pending` / `not_configured` **刻意不属终态**：远端配置补齐后，下次同步应自动补推。常量定义见 `skill_service.py` 顶部注释。

### 13.2 写入路径与读取路径（接线）

| 方向 | 位置 |
| --- | --- |
| 写入（同步执行） | `SkillService._sync_package_to_scf`（唯一落库点，被创建/更新/回滚/强制同步/catalog 同步共用） |
| 写入（跳过） | 非 scf 或无工具 → 直接写 `skipped`（`_sync_local_package` / `create_skill_package_for_admin` / `update_skill_package_for_admin`） |
| 管理端入口 | `POST /admin/skills/<id>/sync`（`admin_routes_4.py`，强制同步） |
| 用户端入口 | `POST /skills/<id>/sync`（`skills_tools_routes.py`） |
| 返回契约 | 两个入口均回传 `{"sync_status", "sync_error"}`，调用方据此如实提示（**不得用"接口 200"等同"已同步"**） |
| 前端入口 | `GlobalControl`→Skills 管理页 `AdminSkillsView.vue`（`/admin/skills`） |
| 前端状态映射 | `ui/src/shared/utils/admin-skill-sync.ts`（单一事实源：全部取值 → 文案/颜色/提示级别） |

### 13.3 已修复缺陷（2026-09-27）

`_sync_package_to_scf` 曾把"远端未配置（`skipped` 结果）"写成 `sync_status="pending"` 且 `sync_error=""`。由于 `pending` 在前端渲染为**"同步中"**、且没有任何任务会把它推进到终态，导致所有 scf 类型技能永久卡在"同步中"（管理员既看不出是"未配置"，也等不到结果）。修复：改写 `not_configured` 并保留原因；前端补齐 `skipped` / `not_configured` 映射、展示 `sync_error`、提示语改为按真实结果给出。

**同族实体核查**（同期）：`mcp_tool.sync_status`（`pending` / `ready` / `stale`）未在任何管理端界面展示，MCP 在应用能力侧另有 `mcp-status.ts` 的兜底呈现，无同等误导；`external_data_source.sync_status`（`idle` / `syncing` / `success` / `failed`）前端映射完整且失败经 `last_error` 如实回显。故本类缺陷仅 `skill_package` 一侧成立。


---

## 14. 浏览器任务路由、迭代上限与产物语义（2026-10-31）

### 14.1 浏览器登录/表单必须走 browser_action

**实测故障（2026-10-31）**：用户「帮我登录 commandcode.ai 查看账户余额」，Agent 先 `web_extract` 抓首页，再两次 `os_terminal`（桌面端离线 → Connection refused），接着 4 次 `request_more_tools`、5 次 `execute_code` 抓 HTML，最后因 10 步迭代上限停止，并把页面 `og:image` 当作「生成图片」返回。

根因是**工具选择与回退纪律**，不是浏览器能力缺失：

- `llmops-browser-worker` 本身可用（API 容器内实测 `browser_action` 可打开 commandcode.ai），但同一组 `BROWSER_AUTOMATION_URL/TOKEN` 当时只配在 `llmops-api`，任务化后真正执行的 `llmops-celery` 读不到；
- 但 Agent 未调用 `browser_action`，而是把「网页登录」当成静态抓取/终端任务；
- 旧提示词在补充工具申请失败后明确建议 `os_terminal` / `execute_code` 兜底，诱导模型绕路；
- 默认 `max_iteration_count=10` 过低，正常多步任务也会被截断。

修复：

- **浏览器意图预挂载**：`AssistantAgentService._is_browser_interaction_request()` 命中 URL/登录/表单/验证码等关键词时，预挂载 `browser_action`，模型在「本轮已挂载」清单中直接可见；
- **工具纪律**：网页登录/表单/验证码/动态页面必须用 `browser_action`；禁止 `web_extract` / `os_terminal` / `execute_code` 抓 HTML 冒充登录；
- **桌面端错误硬停止**：`browser_action` / `computer_action` 返回 `desktop_offline` / `desktop_unreachable` / `desktop_unauthorized` / `desktop_outdated` 时，结果带 `hard_stop=true` 与 `fallback_forbidden=[os_terminal, execute_code, web_extract]`；`FunctionCallAgent._tools_node` 在循环层立即结束本批剩余工具、发布用户可读结论并置 `state.hard_stop`，条件边直接结束本轮——不再依赖模型「自觉停止」（实测只写提示词时模型仍会继续绕路）；
- **凭据**：无登录态时先查上下文/记忆，没有则向用户索取，由 `browser_action.type` 填入；工作台画面可供用户观察与手动操作（见 08 文档），但 Agent 不得声称用户已在工作台完成登录。

### 14.1.3 浏览器反死循环：作用域停止 + 循环守卫 + 动作预算（2026-11-02）

**实测故障**：一次「登录 commandcode.ai 查余额」在云端浏览器里跑了数十轮、报告 Cloudflare
Turnstile 拦截后仍不结束，点停止也无终态。根因有三层：模型反复重填同一个登录表单、
`browser_action` 单轮动作数量无上限、run 状态机缺少墙钟收口（后者见 03 文档）。

**二次修订（2026-11-02）**：第一版用「验证码一次即 hard_stop + 20 次动作上限」解决症状，
但用户指出硬限制会误伤（网络抖动本可重试、验证码只是需要人工）。现改为**分层恢复**，
控制逻辑收敛到 `internal/core/agent/failure_policy.py`，工具不再独自决定任务生死：

- **失败分类**：区分瞬时（网络重置/超时/429/5xx）与永久（401/403/参数/上下文超窗/配额耗尽/
  用户取消）；只对「瞬时 + 幂等」调用自动重试（默认 2 次，指数退避 + jitter，优先
  `Retry-After`），点击/输入/发布/终端写操作永不自动重试。
- **Captcha = 作用域停止，不是任务失败**：强信号（`captcha verification failed` / `cf-chl` /
  `verify you are human` / `人机验证`）直接命中；弱信号（`turnstile` /
  `challenges.cloudflare.com`）需配合 CSP/失败/重置证据。命中后返回
  `blocked=true` + `agent_directive.stop_tool=browser_action` + `retryable=false`，
  **不设 hard_stop**：本轮停用该工具，模型继续解释与交接（桌面设备 / 本机 Chrome /
  工作台手动完成验证后回复「继续」）。
- **循环守卫**：按 `(工具, 规范化参数)` 计签名；非幂等动作第 4 次、幂等动作第 7 次不再执行，
  回灌「同一动作没有新进展」，由模型换方案或交接——替代「20 次一律停」的粗粒度限制。
- **动作预算只做安全网**：`MAX_ACTIONS_PER_RUN = 60`，80% 时返回收尾提醒；到顶才
  `hard_stop`，并明确告知「已执行 N 步，可回复继续」。
- **提示词语义化**：验证码属于「需要人工」而不是「再试一次就能过」；网络超时等瞬时错误
  由系统自动退避重试，模型不需要反复调用同一工具，也不得把整轮任务判死。
- **检索类工具另有同轮预算**（搜索 3 / 抓取 4 / 合计 6，见
  `internal/core/agent/retrieval_budget.py` 与 03 文档韧性层）：用尽后不再发网络请求，
  回灌「基于已有结果作答」，防止新闻/资料任务无限换词重查。
- **用户面黑盒**：工具卡的展示名不暴露后端模型/供应商（`千问文生图`→「图片生成」、
  `DuckDuckGo搜索`→「网页搜索」），历史载荷读取时同样归一，产物文件名也不带供应商前缀；
  供应商仅保留在管理端工具目录与日志。实现见 `internal/core/backend_privacy.py`。


### 14.1.1 任务化后的执行环境与停止语义（2026-10-31 补修）

对话任务化后，**Agent 实际在 `llmops-celery` 执行，不在 `llmops-api`**。由此产生过两类断链，均已修复：

| 断链 | 现象 | 修复 |
| --- | --- | --- |
| 执行环境不一致 | 浏览器任务在 Celery 里报「未找到可用的浏览器自动化连接，且 `BROWSER_AUTOMATION_URL/TOKEN` 未配置」，而 API 进程自测正常 | `docker/docker-compose.yaml` 的 `llmops-api` / `llmops-celery` / `llmops-celery-beat` 同配 `BROWSER_AUTOMATION_*`、`COMPUTER_CONTROL_*`；`test_docker_compose_env.py` 守卫三处不得漂移 |
| 停止只在同进程生效 | API 收到停止请求，Celery 里的工具仍在跑；用户看到「已报告卡点但仍在执行」 | `CancelToken` 支持 `external_check`（节流 0.5s 读 Redis 停止标记），LLM 流、工具循环、执行器循环与工具看门狗统一跨进程收口；`stop_chat` 在归属校验后 `force=True` 写停止标记，任务首帧前也能停 |

停止后的展示语义：

- worker 的 `finally` 继续落库已生成 answer 与 `_collected_thoughts`；只有**完全没有正文**且命中显式停止时才补「用户打断」标记，部分正文绝不被覆盖；
- 桌面端停止：`run_id` 必须在**收到首个 ping 帧时立即捕获**（不能依赖「当前消息还在列表里」——切会话/历史刷新会短暂替换列表，漏掉后会退化到旧停止接口）；停止后先等 run 终态与本地流收尾，再**主动重拉一次历史**，避免 `handleSubmit` 的 finally 抢在 worker 落库前刷新成空白；8 秒未收口才兜底断开；
- 移动端停止后保留 `run_id` 与轮询，等 run 终态（`cancelled`）再重拉历史，不在停止瞬间清空消息。

### 14.1.2 执行位置解耦：云端归云端、设备归设备（2026-11-01）

**问题**：Web 没选设备时会话 `desktop_device_id=NULL`，但工具解析器把空 `device_id` 当成「自动选默认设备」，于是云端会话可能被静默派到一台在线电脑；有设备 bridge 不通时还会报设备错误，容器浏览器没机会用。

**修复**：

- 新增 `ExecutionTarget`（`internal/entity/execution_target_entity.py`）：`desktop_device_id NULL=cloud`、非空=device，是会话执行位置的唯一事实源；
- `AssistantAgentService.chat()` 派生目标并写入 `AgentConfig.execution_target`；`FunctionCallAgent` 在每次工具调用期间写入 `execution_target_context`，工具及其调用的渲染/平台/本地库服务统一读取；
- `resolve_desktop_bridge` 在 cloud 目标下不再解析默认设备；`resolve_direct_worker` 云端只允许 `/browser` 走容器 `BROWSER_AUTOMATION_URL/TOKEN`，`/exec`、`/control`、`/file` 等直接返回 `device_required` + `hard_stop`；
- 设备目标只解析指定设备，离线/不可达不回退容器；
- 应用运行时/OpenAPI/微信入站默认 cloud；定时任务通过 `schedule_task.desktop_device_id`（迁移 `f7e8d9c0b1a2`）显式选择云端/设备，执行时写入独立会话；桌面客户端由前端自动携带本机 device_id → device；
- `GET/PATCH /conversations/<id>/execution-target` 提供会话位置读写，Web 首页输入区上方 `ExecutionLocationChip.vue` 展示/切换「云端 / 设备」；定时任务创建向导复用同一 chip。

### 14.2 单轮最大执行步数（admin 可调）

`runtime_limits.agent_max_iterations`（实际步数，默认 **60**）与 `runtime_limits.agent_max_iterations_limit`（管理员可调上限，默认 **500**）：

- 读取入口：`resolve_agent_max_iterations()`（`internal/core/agent/entities/agent_entity.py`）→ `GlobalControlConfigService.get_runtime_limit()`；
- 实际步数始终被管理员上限钳制；admin 保存时若实际步数 > 上限会被拒绝；
- 接入点：assistant / app_runtime / openapi / wechat 全部 `AgentConfig` 构造；
- admin 入口：`/admin/global-control-config` → 运行时限额 → 「单轮最大执行步数」+「可调上限（步）」；
- 超限文案改为「步数上限，任务暂停；调高上限或拆分任务」，不再要求用户反复说「继续」。

### 14.2.1 单轮最长墙钟（admin 可调，2026-11-02）

`runtime_limits.agent_max_runtime_seconds`（默认 **1800** 秒，钳制 60–86400）：

- 读取入口：`resolve_agent_max_runtime_seconds()`（`internal/core/agent/entities/agent_entity.py`）→ `GlobalControlConfigService.get_runtime_limit()`；
- `AssistantAgentService.chat()` 用 `time.monotonic() + 上限` 生成 `chat_deadline`，挂进 `CancelToken.external_check`；
- Celery `_execute_chat_run` 另有 daemon 看门狗：到点仍未终态即 `force_finish("failed")` 并追加超时错误帧；
- admin 入口：`/admin/global-control-config` → 运行时限额 → 「单轮最长执行时间（秒）」（最小 60）。

### 14.3 工具补充上限与“已挂载”判定

- `request_more_tools` 每轮最多 **3 次**；超限直接要求停止/上报，不再无限申请；
- 补充结果为「已挂载」时附上**当前已挂载工具名**，让模型直接调用 `browser_action` 等，而不是换说法反复申请；
- 候选存在但**没有加载出可调用工具**（治理/权限/provider 未启用）时，明确报「未加载出工具」，不再误报“已挂载”。

### 14.4 图片产物语义

- 前端不再扫描**任意**工具 observation 中的图片 URL；只有 `computer_action`（屏幕截图）和图片生成/编辑工具（生成图片）的 observation 才提取内联图片；
- `execute_code` 返回的网页 HTML 里的 `og:image` 不再被挂成“生成图片”；
- 图片画廊标题按产物名区分「生成图片」/「屏幕截图」（`chat.gallery.screenshots`）。

## 统一计费（2026-11-06）

### 定位

用户端不能创建工具/模型，所有资源由 admin 配置、用户只使用。因此计费对象唯一：**发起调用的登录账号**（JWT `sub` → `credit_account`）。访客/系统调用只记成本、不扣用户。

### 三层结构

| 层 | 唯一入口 | 说明 |
|---|---|---|
| 资源定价（配置态） | 模型池 →「资源定价」Tab（`GET /admin/model-pool/pricing-resources`，价格编辑走 `PATCH /admin/models/<id>`） | 所有资源行（模型 / 媒体 / 搜索 / API 工具 / 数字人）的售价、成本、`billing_unit`、今日实际调用/收入/成本/毛利 |
| 计量扣费（运行时） | `internal/service/resource_billing_service.py::charge_resource` | `PricingEngine` 计价 → `CreditService.consume_units` → `billing_usage_event`；成本必记、收入按 `public_ai_feature_config.billable` |
| 账本（展示态） | 用户端会员中心（个人算力）；admin「计费与成本」的**计费明细** Tab（`/admin/billing-cost`） | 只分**模型计费 / API 计费**两个分区（`billing_group` 划分），含总账、按资源、按账号、调用流水；资源名统一由 `_resolve_resource_name()` 解析（不回退裸类型码）。旧路径 `/admin/billing-center` 为 redirect 别名 |

### 计量与计价

- `resource_pool_config.pricing_mode='per_call'` 的口径是「元 / `billing_unit`」，不再固定为「元/次」；
  数字人按秒：`billing_unit='second'`、`price_per_call=0.9` 表示 0.9 元/秒。
- `PricingEngine.plan_usage(..., quantity, unit)` 支持显式单位，优先级：调用方 > 资源行 `billing_unit` > `model_type` 推导。
- `billing_usage_event` 已补 `account_id / resource_id / resource_kind / tool_name`，计费中心按资源与账号聚合不依赖空表的 `tool_usage_daily`。

### 已接入与未接入

| 类型 | 计费 | 说明 |
|---|---|---|
| `web_search` | 已接入 | `charge_search` → 统一内核 |
| `api_tool` | 已接入 | 成功调用后按次扣费；参数摘要参与幂等 |
| `digital_human`（小狐狸/百炼口播） | 已接入 | 提交按文稿估算预扣、Celery 完成后按 `duration_sec` 多退少补、失败全退 |
| 模型 token / 媒体模型 | 账本已接入 | 模型事件写 `billing_usage_event`（`resource_kind='model'`），计费中心可聚合 |
| MCP / Skill / 内置工具 | 已接线（需配置价格） | `tool_billing_wrapper` 在工具构造唯一入口包装；admin 需在「资源定价 → 新建资源」按 `mcp:<provider_id>` / `skill:<source_key>` / `builtin:<provider_name>` 建行并定价。**未配置价格的资源不扣费**；异步工具暂不包装；工作流/管理端无账号上下文的路径只记成本不扣用户 |


### 两套计价口径与入口（2026-11-06 最终形态）

| | 模型计费 | 工具计费 |
|---|---|---|
| 对象 | chat / embedding / rerank / 多模态 / 图片 / 视频 / TTS / ASR / OCR / 数字人 | web_search / api_tool / MCP / Skill / 内置工具 |
| 计价 | 按 token（输入/输出/缓存/峰谷）或按量（张/秒/条） | 按次（call）或按量（秒/张） |
| 配置入口 | 模型池 → 模型配置 / Key 管理 | API 工具管理 → API 工具 / API 工具凭证 / API 工具计费；其他工具在各自板块 |
| 实际账 | 计费中心 → 模型计费 | 计费中心 → 工具计费 |
| 凭证写入口 | 仅模型池 Key 管理 | 仅 API 工具凭证 Tab（一个工具一条 KEY，多字段合并） |

底层不复制：凭证同表 `model_key_config`，熔断/额度/轮换复用 `RuntimeModelPoolService`；
计费同内核 `charge_resource` → `PricingEngine` → `CreditService` → `billing_usage_event`。
列表过滤（`exclude_model_type` / `resource_kind`）已下推 SQL，前端不再「先分页再过滤」。

## 对话中途插话、打断与排队（2026-11-17）

### 交互语义

运行中提交不再被拦截，而是弹选择：

| 选择 | 行为 |
| --- | --- |
| 排队等待（默认推荐） | 消息写入服务端队列；当前任务正常结束后自动发送下一条（FIFO，不限条数） |
| 立即发送（打断） | 停止当前 run（等待终态，超时 force-stop）→ 以新消息发起新一轮；**不暂停队列**；被打断任务已生成内容保留为上下文 |

用户点「停止生成」= 结束当前任务 **并冻结队列**（`agent:chat-queue-paused:<conversation_id>`），
队列条显示「已暂停 · 继续发送」；点继续后清除暂停并立即认领队首。

### 后端（单一权威：`api/internal/service/chat_queue_service.py`）

| Redis key | 类型 | 用途 |
| --- | --- | --- |
| `agent:chat-queue:<conversation_id>` | list | 待发送项（RPUSH 入队 / LPOP 出队 = FIFO） |
| `agent:chat-queue-processing:<conversation_id>` | zset | 已认领未确认项（score=认领时间） |
| `agent:chat-queue-paused:<conversation_id>` | string | `1` = 暂停 |
| `agent:chat-queue-active:<conversation_id>` | string | 认领锁（TTL 10 分钟），防多端重复消费 |

- 认领 `claim_next`：`SET NX` 抢 active 锁 → `LPOP` 出队 → 写 processing；多端同时触发只有一端成功。
- 客户端发送成功 `ack`（移除 processing + 释放锁）；失败 `release`（回队首）；崩溃/断网超 60s 由 `purge_stale_processing` 回队首。
- 单会话上限 100 条（防误刷的安全阈值，非配额）；TTL 7 天。

### 驱动模型（服务端派发，2026-11-17 升级）

下一条由**服务端统一派发**，不再依赖客户端认领：

- run 正常/异常收口后，worker 调用 `ChatRunDispatchService.dispatch_next_from_queue`：
  检查暂停 → 检查会话运行标记 → `SET NX agent:conv-dispatch:<cid>`（30s）→ 原子 `LPOP` → 创建并投递下一个 run；
- 派发失败把队首放回，连续 3 次自动暂停队列（避免无人时无限重试）；
- 前端不再认领（`enableClientDispatch=false`），只负责轮询展示与**逐字接管**：
  发现 `active_run_id` 后用 `GET /runs/<id>/stream?after=0` 订阅，运行中创建空占位并回放，结束后 reload 历史替换占位；
- 多端同时打开时各端独立订阅同一 run（像多端同步聊天），不会重复派发/重复扣费；
- 执行位置在入队时按会话绑定固化（`conversation.desktop_device_id`），排队后其他端切换位置不影响已排队任务。

**边界**：所有端关闭时队列仍由服务端继续执行（无人值守已支持）。公开应用预览（`service_api`，匿名访客）
不接入排队；管理端应用调试走 `/admin/apps/<app_id>/conversations/<id>/queue`（admin token 不允许访问
用户端接口），复用同一 `ChatQueueService`。

### 自进化审批与观测入口（2026-11-27）

管理端把「App 自进化」与「工具自进化」的审批/观测收敛为清晰入口：

- **自进化审批**：`/admin/evolution/approvals`（`EvolutionApprovalsView.vue`）——App 创建提案与工具获取提案统一列表、筛选、详情与批准/驳回；权限分别按 `app:update` / `tool_governance:manage` 控制；底部说明移动端收件箱同样可审批。
- **自进化观测**：`/admin/observability/agent-evolution`（`AgentEvolutionView.vue`）——顶部 App 4 卡 + 工具 4 卡（能力缺口簇 / 待审批提案 / 观察中 / 已淘汰），子页签「App 进化档案」与「工具进化档案」（缺口列表、提案分布与最近提案、生命周期淘汰记录与阈值摘要）；工具区块接口失败只做局部提示。
- **旧路由**：`/admin/agent-proposals`、`/admin/tool-proposals` 均重定向到自进化审批页（带 `type` 过滤）；移动端 `/admin/m/inbox` 保留（还承载 agent_draft / failed_run / workflow_version 等）。
- **工具目录**：`/admin/tool-catalog` 的「获取提案」页签保留只读列表与回滚，并提供「去自进化审批」链接；审批动作不再分散到两个页面。

### 断点重连与断网重试（2026-11-17）

手动发送与自动派发的 run 共用同一套断点续传能力：

- 后端 `GET /assistant-agent/chat/runs/<run_id>/stream?after=N` 按**原始帧下标**回放；
  每次订阅先发的引导 ping 帧带 `synthetic: true`，不占游标（前端计数需跳过）。
- 前端 `ui/src/shared/utils/run-stream.ts::connectRunStream`：维护已消费游标；
  SSE 断开/异常结束后查 run 状态，未终态则指数退避（1s/2s/4s，最多 3 次）用新游标重连；
  管理端传 `streamUrl`/`getStatus` 走 `/admin/chat-runs/*`。
- 接入：小钰首页/移动端/我的应用/Web App/管理端调试的**手动发送**在拿到 run_id 后断线续传；
  **自动派发**的外部 run 接管（`useExternalRunStream`）同样用游标续传，不再从头重放。
- 发送请求本身失败（run 尚未创建）**不自动重发**：重发会造成重复消息/重复扣费，仍由用户手动重试；
  只要 run 已创建（拿到 run_id），断线一律可续传。

### 接口

- `GET    /assistant-agent/conversations/<id>/queue` → `{items, paused, running}`
- `POST   /assistant-agent/conversations/<id>/queue` → 入队
- `DELETE /assistant-agent/conversations/<id>/queue/<item_id>`
- `POST   /assistant-agent/conversations/<id>/queue/pause|claim|ack|release`
- 管理端同构：`/admin/apps/<app_id>/conversations/<id>/queue/*`

### 前端（单一权威：`ui/src/shared/hooks/use-chat-queue.ts`）

`ChatQueueBar`（队列条）与 `ChatSubmitChoiceModal`（运行中选择弹窗）挂在共用的
`ChatComposer` 内，所有对话入口自动获得同一视觉与交互；`useChatQueue` 负责轮询、
选择弹窗、认领 → 调用入口 `sendQueued` → ack/release。「立即发送」由各入口执行自己的停止
动作（共享 `waitForIdleOrTimeout` 8s 收口超时兜底）。

接入入口：小钰首页、移动端、我的应用对话、公开 Web App、管理端应用调试。

**外部入口 run 化（2026-11-17 阶段 2）**：我的应用 / Web App / 管理端调试的提交路由改为
「创建 run → `run_external_chat` Celery 任务 → 写帧 → SSE 订阅」，执行器按 `entry_kind`
（`app_debug` / `web_app` / `admin_debug`）调用既有 service 生成器（业务逻辑零重写）；
外部入口的流不一定有 `agent_start` 帧，会话/消息 id 从任意帧首次出现时捕获。
管理端订阅/停止走 `/admin/chat-runs/<run_id>/(status|stream|stop)`（admin token 不访问用户端接口）。

## 破坏性批量操作闸门（2026-11-21）

**背景**：实测用户说「把待办全部清空」时，模型单轮直接清掉 27 条（`todos=[] + merge=false`
一条参数即可整体替换全表），事后才说"不可逆"。防呆不能只靠提示词——换模型/换入口就失效。

**现行机制（双保险）**：

| 层 | 机制 | 位置 |
|---|---|---|
| 工具硬闸门 | `todo` 整体替换（`merge=false`）一次会删除 ≥3 条时，未传 `confirm_bulk_replace=true` 一律拒绝，返回 `needs_confirmation / removed_count / removed_preview / instruction`（与 `ledger` 改账多匹配要求确认同一模式，不新建平行机制） | `providers/todo_tool/todo.py`（`BULK_REPLACE_CONFIRM_THRESHOLD=3`） |
| 身份模板规则 | `agent_system_prompt_template` 第 9 条「破坏性操作先确认」：批量删除/清空必须单条消息复述影响范围并等明确确认；一句"全部清空"不等于确认；工具返回 `needs_confirmation` 时禁止自动补确认参数重试 | `system_prompts.yaml` |

同类扫描结论：`ledger.delete` 单条（entry_id 必填）、`file_center.delete` 单条且进回收站、
`knowledge_base` 工具只有 create——批量破坏性入口仅 `todo` 一处（已加闸门）。

同时修复 `todo` 的 `merge=true` 语义：旧实现把无 id 的新项 `continue` 丢弃却返回 `ok=true`
（模型会说"加好了"但没写入），现在补发 id 后追加。

## 子代理掌控：主代理派单 / 催办 / 定向等待 / 名册（2026-11-24）

**定位**：对齐 ZCode 4.0 `session-control` 的语义，让主代理（小钰）在**单 Agent 链路**
里把互不依赖的子任务派给后台子代理并行执行，并能实时把控（查状态、催办、定向等待）。

### 工具面（四个 builtin 工具，provider = `subagent_tools`）

| 工具 | 语义 | 关键约束 |
|---|---|---|
| `spawn_subagent` | 派单，立即返回 `subagent_id`（不阻塞本轮） | `prompt` 必须自包含；身份/工具/LLM 全部来自宿主上下文，模型无法伪造 |
| `send_to_subagent` | 催办/补充指令，入队到子代理 inbox | 返回 `accepted=True` 只表示**已入队**；子代理开始执行前会消费 inbox（并入 prompt）并把 `delivered_count` +1——`delivered_count>0` 才是「已生效」 |
| `wait_subagent` | 定向等待（any/all），`timeout_ms` 0..300000 | `timeout_ms=0` 只读快照；超时返回 `timed_out=true` 且子代理仍在跑；空列表/重复 id 直接拒绝 |
| `list_subagents` | 本任务名册（状态/耗时/摘要/attention） | 按会话聚合（`parent_run_id=conversation_id`） |

执行复用 `AgentTaskExecutor`（与 multi_agent 子任务同一执行语义），后台线程经
`run_in_app_context` 保证 scoped_session 归还。

### 状态机（对齐 ZCode `operationStatusSchema`）

`accepted | queued | running | idle | completed | interrupted | failed | needs_attention`
—— settled = `completed | interrupted | failed | needs_attention`；每次状态变更 `revision+1`。

**终态保护（单一权威）**：已 settled 的子代理不得被晚到事件推回非终态——
终止/失败后执行线程仍在收尾（工具回调、进度事件），若不拦会出现
「error=用户终止 但 status=running」的自相矛盾状态。唯一例外是审批复活
（`_transition(..., allow_revive=True)`，needs_attention → queued）。

存储（Redis，TTL 24h）：
- `subagent:control:{id}` 快照；
- `subagent:control:index:{conversation_id}` 会话索引（会话内名册）；
- `subagent:control:index:account:{account_id}` 账号索引（收起态任务坞跨会话聚合）；
- `subagent:control:cancel:{id}` 单独终止标记（跨进程可见）。

### 宿主上下文传递（关键架构决策）

工具本身拿不到宿主的 `agent_class / agent_config / llm / 工具解析器 / 事件通道`。
传递方式**不能**用主线程 ContextVar：`FunctionCallAgent` 的工具跑在
`Thread(target=_invoke_agent)` 子线程，ContextVar 不跨线程继承——历史断链表现为
spawn 恒返回「当前链路不支持派单」。正确做法沿用 `execution_target` 既有模式：

1. 主链路装配期把 `SubagentHostContext` 写入 `AgentConfig.subagent_host`；
2. `FunctionCallAgent` 在**每次工具调用前**（并行/串行两处）从 `agent_config` 取出并
   `set_subagent_host(...)`，`finally` 复位；
3. 工具侧 `current_subagent_host()` 只读。

### 审批挂起与复活（needs_attention 双通道）

- 子代理内高风险工具等待确认超时 → `FunctionCallAgent` 挂起本轮 → 子代理转
  `needs_attention`，`attention = {kind:"approval", confirmation_id, tool, tool_input}`；
- `AgentConfig.subagent_id`（仅子代理链路注入）在挂起时写入确认记录的
  `resume_context.subagent_id`；
- 审批确认（会话内确认卡 / 审批中心 / 短信，任一入口）→ `ApprovalResumeService`
  优先走「复活原子代理」（`SubagentControlService.resume`）：按快照最小上下文重建
  执行环境（复用 `_resolve_assistant_main_llm` / `_build_assistant_runtime_tools`），
  注入已确认工具为预授权，**同一 `subagent_id`** 续跑，并清空 attention；
  该分支**不受 `approval_suspend_resume` 开关限制**——挂起语义是「本轮暂停、工具未执行」，
  复活不会重复执行；主 chat 重入会重放整轮，才需要该开关兜底。

### 事件与 UI

- 子代理状态 → `agent_progress` 事件经 `SingleAgentExecutor.push_external_thought`
  注入本轮实时 SSE：`stage=dispatch`（名册）+ `stage=agent`（状态/摘要），都带
  `agent_id`；**原始子代理 thought 不转发**（其工具步骤没有 agent_id，会在主消息里
  串台成主智能体步骤）。
- 会话内：用户面工作日志以 `subagent` 行呈现（`ChatWorkLog` + `ChatWorkLogRow`，待执行/运行中/成功/失败/取消；展开后为嵌套子行，2026-12-17 取代旧 `ChatAgentCard`）。
- 任务坞：`RunningTaskService` 把名册并入 `subtask` 语义（`detail.source="agent_control"`），
  会话级与账号级（收起态）都可见；终止/恢复按 kind 分派到
  `SubagentControlService.cancel / resume`。运行中条目的「终止」按钮带二次确认
  （`Modal.warning`，终止不可恢复）。

### 停滞与孤儿自愈（2026-11-25）

`spawn_subagent` 的执行线程是 daemon thread，执行线程卡死/随进程消失后 Redis 快照
不会自己变终态。`SubagentControlService.list_by_parent / list_for_account` 读取时做两层自愈：

- **120s 无进度**（`last_activity_at`，每次工具/思考事件 `_touch`）→ 只标 `stalled`，
  `RunningTaskService` 映射为展示态 `stalled`（可终止），不改真实状态；
- **30min 无进度** → 写 cancel 标记并 `interrupted`（error=「长时间无进展，已自动标记中断」），
  会话/账号名册与移动端「执行中」计数立即消失；
- 父 run 正常结束但子代理仍在跑是允许的（任务坞账号级索引可见），不按父 run 终态误杀。

配套：用户停止/看门狗强制收口时，`finalize_interrupted_message` 会把 message 落
`stop/timeout/error` 终态，并把该消息里仍为 `running` 的 `agent_progress` 改成 `cancelled`；
前端以 `message.status=stop` 为 `stopped` 传入进度卡，历史消息刷新后也不再显示转圈。

### 已知问题（未修，与本功能无关）

Celery 执行 Agent 时偶发 `redisvl.exceptions.RedisVLError: Failed to load data:
Task ... got Future ... attached to a different loop`（langgraph Redis checkpointer
的事件循环错配），会把该轮标记为 `agent_execution_failed`。日志历史累计 102 次
（早于本功能落地），属于既有环境缺陷，需单独排查（Python 3.12 + Celery +
langgraph async checkpointer）。

### 边界（明确不做）

- **定时任务不挂载**：无人值守调度，不开放派单，系统提示也不注入子代理纪律；
- **multi_agent 编排路径不挂载**：编排器拆任务、没有主代理循环可派单；
- **禁止嵌套派单**：子代理线程清空宿主上下文，子代理内的 spawn 返回不支持；
- 子代理不继承主对话历史（prompt 按约定自包含），避免串味与上下文浪费。

### 实测（2026-11-24）

- **GUI 全链路**（/home 真实会话，归一后）：模型自主 `spawn` 两个子代理 →
  `wait` 等完成 → 汇总；卡片实时显示子代理内的工具步骤（「统一网页搜索 找到
  8 条结果 同批 1/2」），任务坞 chips「任务 1」展开后面板含子代理条目。
- **挂起-确认-复活 GUI**：子代理内 `memory_remove` 触发高风险确认 → 会话内
  弹出确认卡（高风险 / 确认授权）→ 点击确认 → 子代理继续执行至完成。
- **催办真实生效**：spawn 后立即 `send_to_subagent` 追加「务必加标记 BANANA-42」
  → 子代理答案末尾出现 `BANANA-42`，`delivered_count=1`、`inbox` 清空。
- **审批中心通道 GUI**：子代理挂起后会话内出现确认卡（不点）→ 审批中心可见
  该 `memory_remove` 待办 → 在审批中心「确认执行」→ 子代理复活并执行到
  `completed`（attention 清空、结果落 summary）。
- **任务坞终止 GUI**：运行中条目有「终止」按钮（`data-test="task-dock-chip-tasks"`
  展开坞可见）→ 点击弹「终止这个任务？「xxx」将立即终止，且不可恢复。」二次确认
  → 探针复验：`cancel()` 后 30s 内状态稳定 `interrupted` + `error=用户终止`，
  不被晚到事件复活。
- **已知小瑕疵**：任务坞终止发生在 API 侧，会话内子代理卡不会实时变「已取消」
  （卡片只消费本轮 SSE；终止事件没有 host 通道）。坞内状态正确，主代理下次
  `list/wait` 也能看到 interrupted，卡片在下一次加载/主 run 收口时定格。
- **单 Agent 链路真实执行**（真实账号/会话/LLM，跳过 routing）：模型自主完成
  `spawn_subagent`（ok=true）→ `list_subagents`（count=2）→ `wait_subagent`
  （mode=any，timed_out=false，拿到子代理结果）三段式；SSE 里收到
  `dispatch` 名册与带 `agent_id` 的 `agent` 状态事件。
- GUI 真实会话（/home）并行子任务：卡片「等待中 → 运行中（含工具步骤明细）→ 已完成」
  实时流转，玉环符号 `is-pending → is-running → is-success`。
- 后端 21 个单测覆盖状态机/派单/催办/等待/名册/终止/复活/账号索引/事件发射；
  前端 3 个单测覆盖符号状态映射。
- 复活探针（真实装配 + 真实 LLM）：`confirm()` → queued → running → completed，
  attention 清空。
- 收起态任务坞探针：账号级会话列表出现「坞内子代理」、`task_count` 计入。

### 并行归一（2026-11-25 已落地）

可并行的独立子任务**不再**由编排器拆 `multi_agent_parallel`，统一交主代理用
`spawn_subagent` 自己派单——任务流、卡片、等待与汇总都在主代理手里（并行的
唯一权威路径）。两层保证：

1. **提示词**：`conductor.yaml` 的「何时派多 Agent」只保留 `multi_agent_sequential`
   （强先后依赖编排），并明确可并行请求判 `single_agent`；
2. **服务层硬归一**：`OrchestratorService.decide` 把 Conductor 返回的
   `multi_agent_parallel` 改写成 `single_agent_with_tools`（不依赖模型是否遵守
   提示词），日志记 `路由归一：multi_agent_parallel → single_agent_with_tools`。

`multi_agent_parallel` 枚举与执行分支保留（显式指定/历史数据兼容），但 routing
不再产出；`multi_agent_sequential` 与 `single_agent`/`deep_thinking` 不受影响。

## 过程叙述：干一段 → 汇报一句 → 再干一段（2026-11-25）

用户反馈「叙述层的流会被覆盖和丢失，缺少 ZCode 式的分段汇报」。根因两层，均已修：

### 1. 数据契约：叙述 event_id 按「任务 + 迭代」唯一

`resolve_thought_event_id(task_id, *, iteration)` → `thought:{task_id}:{iteration}`。
- 同一迭代内：`partial(running)` → `success` / 异步摘要补全（`revision` 单调）
  共用同一 id，**原地更新**（不重复出条）；
- 跨迭代：不同 id，**各占一条**（时间线保留完整工作记录）。

旧实现整轮共用 `thought:{task_id}`，每次迭代原地覆盖，前端按 event_id 去重只剩
最后一句——这是「汇报被覆盖」的直接原因。调用点：`function_call_agent._llm_node`
（当前 `iteration_count`）、异步摘要 `schedule_turn_summary`（同迭代 id，避免用更高
revision 覆盖历史轮次）。

### 2. 展示层：思考行只展示模型/异步摘要文本（无文本跳过）

`ChatWorkLogRow` 对 `thought` 行（2026-12-17 起取代旧 `ChatNarration` 模板过程流）：
- 有模型前言/推理摘要（`text`）→ 单行摘要展示，点击展开原文；`source=async_summary` 直接整段展示，不加「我想了一下」前缀；
- 无文本 → 该行跳过（旧「接下来用 X」动作句模板与空 thought 行已删除，避免「思考」空行噪音）。

### 已知边界

`multi_agent` 路径的叙述经 `stamp_agent_progress` 盖 `agent_id` 后归入 `subagent` 行的嵌套子行（不进主时间线的平面行）——并行任务的过程在子任务行内展开看，主线只保留子任务摘要。主路径（含 `single_agent + spawn_subagent`）仍走上叙述。

### 实测

- 单链路多步任务：落库 4 条 thought / 3 个不同 event_id（修复前同一 id），新工作日志可按行展示带文本的思考与工具行；
- 探针流：17 条叙述 / 9 个 event_id、8 条带真实口语汇报；
- 测试：后端 `test_user_progress` +2（按迭代唯一、同迭代稳定）与 `test_work_log_contract.py`（行契约/历史补齐）；前端 `work-log.spec.ts` / `ChatWorkLog.spec.ts`（时间顺序、空思考跳过、无旧模板旁白、行展开与后台轮询）。

## 外部工具目录、获取提案与生命周期治理（2026-11-27 管理端重做）

管理端入口：`/admin/tool-catalog`（菜单「资源运营 → 工具目录」），三个页签对应工具的三个阶段：

| 页签 | 数据源 | 页面能力 |
|---|---|---|
| 目录 | `ToolSourceCatalog` + `ToolCatalogSourceState`（`GET /admin/tool-catalog`、`/stats`、`POST /sync`、`POST /{id}/status`） | 指标卡（目录条目 / 待评估 / 已通过 / 已安装）、按来源的同步状态（上次同步相对时间、条目数、错误）、状态胶囊筛选（带计数）+ 接入方式 + 关键词搜索、条目卡（风险提示与通过/拒绝同区，仓库链接外跳） |
| 获取提案 | `ToolAcquisitionProposal` + 能力缺口簇（`GET /admin/tool-proposals`、`/stats`、`/admin/capability-gaps`） | 指标卡（待审批 / 自动通过 / 已安装 / 已回滚）、近 14 天缺口簇列表（描述 + 次数 + 账号数）、状态/档位/关键词筛选、提案卡（档位与风险语义化、观察期、回滚带二次确认） |
| 生命周期淘汰 | 审计日志 `tool_lifecycle.*` + 配置（`GET /admin/tool-lifecycle/records`、`/config`、`POST /sweep`） | 预演与执行扫描（执行需二次确认）、**最近一次扫描**置顶摘要（5 个计数，历史扫描不再逐条混排）、阈值默认折叠（摘要一行：启用状态 / 闲置下架天数 / 成功率门槛）、记录改为**紧凑表格行**（时间 / 动作 / 工具 / 一句变更摘要，详情点击才展开 before/after 与原始 JSON） |

- **目录同步状态口径**：以 `stats.sources[]`（每个来源的 `last_synced_at` / `last_error` / `item_count`）为准；旧页面读取不存在的 `stats.last_sync`，导致「上次同步/上次错误」永远为空（本次修复）。
- **提案边界**：A/B 档由规则引擎自动通过（B 进入观察期），C 档人工审批（审批动作在工作台收件箱），D 档直接拒绝；页面只做只读查询与「回滚安装」，回滚前二次确认。
- **生命周期记录**：审计日志的 `before_data/after_data` 由前端结构化为「字段：值」（`90d_no_call` → 「90 天未调用」、成功率转百分比、扫描汇总拆成 5 个计数），未知字段可展开原始 JSON；执行扫描会真实下架/禁用工具，必须确认。
- **前端单测**：`ui/src/admin/utils/tool-market-format.ts`（`latestSyncOf` / `changeEntries` / `sweepSummaryCounts`，`tool-market-format.spec.ts`）；相对时间统一走 `admin/utils/relative-time.ts`（与自进化观测共用）。

### 按需收录：魔搭 MCP + Skills（2026-11-27 二次调整）

**背景**：官方 MCP Registry 全量条目（本机 26,207 条）几乎全是英文，无法人工评估。改为默认不囤全量、需要时从魔搭按需检索 MCP 与 Skills，人工收录后走同一套获取提案审批装配。

- **数据清理**：迁移 `u1f2a3b4c5d6` 定向删除 `source IN ('mcp_registry','smithery')` 的目录与同步游标；`DEFAULT_CONFIGS["tool_catalog"]` 两个源默认 false。适配器与 `POST /admin/tool-catalog/sync` 保留，需要全量时可重新开启。
- **目录模型**：`tool_source_catalog` 增加 `kind`（`mcp` / `skill`，默认 `mcp`），Skills 与 MCP 共用目录、状态机与审批链；`external_id` 前缀区分（`modelscope:mcp:{Id}` / `modelscope:skill:{Path}/{Name}`）。
- **检索服务**：`ExternalToolSearchService`（`kind=mcp|skill`）——魔搭 MCP `PUT /api/v1/dolphin/mcpServers`、Skills `PUT /api/v1/dolphin/skills`；MCP 归一化 `ChineseName/AbstractCN/Hosted/DeployedUrl/EnvSchema`，Skill 归一化 `DisplayName/Description/L1/git_url`；单次 8s 超时、进程内 TTL 缓存 30 分钟、失败降级为空（不阻断提案）。
- **管理端入口**：`POST /admin/tool-catalog/modelscope/search`（预览，不落库）、`POST /admin/tool-catalog/modelscope/import`（勾选收录为 `approved`，可选 `auto_propose` 立即发起提案）；前端工具目录页「从魔搭搜索」弹窗（全部 / MCP / Skill 筛选、中文名/描述/分类/许可证/下载量、`含脚本` 风险标记）。
- **运行时按需检索**：`ToolAcquisitionService._search_candidates` 在目录（`discovered/approved`）无命中时触发 L1.2——MCP + Skills 各取前 2 条，`import_entries(status=discovered)` 入库并作为 `catalog` 候选；同一 query 缓存期内不重复请求外部 API。
- **装配**：MCP 走 `_install_mcp`（远程走 `McpSourceResolver.resolve_spec`）；Skill 走 `_install_skill`——优先详情接口 `ReadMeContent`（API 容器无 git），缺正文时才 `git clone` 兜底；解析 `SKILL.md` frontmatter 后创建 `executor_type=prompt` 的 SkillPackage，**不执行仓库脚本**；定档一律 C（人工审批），装完目录项置 `installed` 并回填 `skill_package.id`。
- **测试**：`test_external_tool_search_service.py`（归一化 / 缓存 / 降级）、`test_tool_acquisition_modelscope.py`（候选 action、Skill 定档 C、MCP+Skill 收录、优先目录）；真实链路已验证：魔搭中文 Skill 检索、MCP 检索、收录、候选命中、`_install_skill` 装配出 prompt 型 SkillPackage。
- **全链路回归修复（2026-11-28）**：
  - **人工收录优先**：`create_proposal(preferred_catalog_id=...)` 把管理端选中的目录项放到候选首位——此前自动开源探测候选会顶掉刚收录的工具，`selected_candidate` 不是人工选择的那条；
  - **安装落库**：`SkillService` 的 `auto_commit` 会 remove scoped session，`_install_skill` / `_create_and_sync_provider` / `apply` 改为 `merge` 后回填——此前出现「接口返回 applied，DB 仍是 approved、目录未置 installed」的静默丢失；
  - **失败回滚**：`approve` 安装失败时回滚为 `pending` 并写入可操作原因（reference 无 transport 条目此前停在「已通过」但实际未安装）；
  - 回归口径：管理端 HTTP 全链路 16 项断言（检索/校验/收录/幂等/提案/审批/装配落库/失败回滚/防重）+ 前端真实 token 搜索并收录 + 运行时缺工具自动检索收录，全部通过。

### 魔搭补齐为目录同步源（2026-12-18 缺陷修复）

**现象**：工具目录页指标 0 / 列表空；同步状态提示「没有启用的目录源，请先在「全局控制配置 → 外部工具目录源」启用」，只显示 `mcp_registry 0 条 · 同步于 20 天前` 与红字 `Unconsumed column names: kind`；全局配置里也只有 MCP 官方 Registry / Smithery 开关，看不到魔搭；点「同步目录」返回 200 但 upserted 为 0。

**根因（三层叠加）**：
1. **配置与同步链路缺魔搭**：2026-11-27 改造只把魔搭做成「按需搜索 + 勾选收录/运行时缺口 L1.2」，`tool_catalog.modelscope` 不是可配置目录源，`enabled_sources()` 只认 `mcp_registry_enabled` / `smithery_enabled`；两者默认 false（且 DB 的 `global_control_config.configs` 从未保存 `tool_catalog`，走默认值），所以 `POST /admin/tool-catalog/sync` 无源可同步；全局配置 UI 也只有这两个开关。
2. **目录表空 + 陈旧错误被当成当前状态**：`tool_source_catalog` 在 11-27 已清空，之后没有任何源成功写入；`tool_catalog_source_state` 残留一条 11-27 的 `mcp_registry` 记录（`last_error="Unconsumed column names: kind"`，迁移/旧进程交接期产物），而 `get_catalog_stats()` 返回全部 state 行，前端 `latestSyncOf` 把它当「上次同步失败」红字显示，误导排障。
3. **同步结果回执缺总数**：`sync_all_sources()` 只返回逐源 `results[]`，没有顶层 `upserted`，前端 toast 读 `resp.data.upserted ?? 0` 永远显示「新增/更新 0 条」，即使同步成功也看似失败。

**修复**：
- `GlobalControlConfigService.DEFAULT_CONFIGS["tool_catalog"]`：新增 `modelscope_enabled`（默认 `True`），保留官方 Registry / Smithery（默认 `False`），`sync_page_limit` 默认 200→**10**（每源，魔搭每页 MCP/Skills 各 100 条，约 2000 条/次）；schema 白名单同步加 `modelscope_enabled: bool`；全局配置页新增「启用魔搭目录（MCP + Skills 同步）」开关并修正前端默认值（原前端默认 `mcp_registry_enabled: true` 与后端 false 不一致）。
- `ToolCatalogService` 新增 `MODELSCOPE_SOURCE="modelscope"` 与 `ModelScopeCatalogAdapter`（注册进 `ADAPTERS`）：每步用 `ExternalToolSearchService.fetch_catalog_page(kind=mcp|skill, query="", page, page_size≤100)` 拉同一页 MCP + Skills 并合并，归一化复用检索服务（单一权威，不复制字段映射）；写 `tool_source_catalog`（`source="modelscope"`, `kind=mcp|skill`, `external_id=modelscope:mcp:{Id}` / `modelscope:skill:{Path}/{Name}`）；`fetch_catalog_page` 允许空关键词、返回 TotalCount、不走 30 分钟按需检索缓存、**异常向上抛出**（不像按需检索静默降级为空），错误写入 `tool_catalog_source_state.last_error`。
- `ExternalToolSearchService`：把列表请求拆出 `_fetch_mcp_page` / `_fetch_skill_page` 返回 `(entries, total)`，`search()` 行为不变（仍限 10 条/页、要求非空关键词、缓存/降级）；新增目录同步专用 `fetch_catalog_page`（≤100 条/页）。
- `get_catalog_stats()` 的 `sources[]` **只派发当前启用源的同步状态**（未启用源即使有旧 state 行也不再展示/污染 `latestSync.error`；启用但尚未同步的源显示 `item_count=0` / 未同步）；本机再定向 `DELETE` 那条陈旧 `mcp_registry` state 行。
- `sync_all_sources()` 返回顶层 `upserted` 汇总（逐源 results 保留）；前端 `ToolCatalogPanel.runSync` 用顶层/逐源汇总成功 toast，无启用源时提示去启用，部分源失败显示 warning；空目录提示区分「无启用源」与「已启用但未同步」；来源名 `modelscope/mcp_registry/smithery` 走 i18n 语义标签。
- 真实链路验证（本机容器 + 真实 ModelScope 接口）：`PUT /admin/global-control-config` 保存 `modelscope_enabled=true` 成功；`POST /admin/tool-catalog/sync` 13.3s 返回 `sources=["modelscope"], upserted=1300, error=""`；`GET /admin/tool-catalog/stats` total=1300、`enabled_sources=["modelscope"]`、`sources=[{modelscope, item_count:1300, last_error:""}]`（陈旧 mcp_registry 不再出现）；`GET /admin/tool-catalog?current_page=1&page_size=5` 返回真实条目（MCP `modelscope:mcp:*` + Skills `modelscope:skill:*`，status=discovered）。
- **实测边界**：魔搭空关键词列表接口对 MCP 最多只返回前 3 页×100 条（PageNumber≥4 返回空，尽管 TotalCount=13446），Skills 可分页到更深（10 页=1000 条）；因此本次 10 页实际入库 MCP 300 + Skills 1000；调大 `sync_page_limit` 可继续拉取更多 Skills，更多 MCP 条目走「从魔搭搜索」按关键词检索收录；官方 Registry 仍受容器外网限制（本机不可达）保留开关。

## 专用生成工具下线（方案 C 收尾，2026-12-02）

**结论**：20 个「一模型一工具」的专用生成工具已从代码与 DB 中删除，能力由
`generation` provider 的 `image_generate` / `video_generate` 按 `scene` 覆盖。

| 批次 | 删除内容 | 迁移 |
|---|---|---|
| 第一批 | `atlascloud_image`（2 工具）+ `atlascloud_video`（13 工具）+ 死模块 `atlascloud_shared.py` | `c2d3e4f5a6b7` |
| 第二批 | `qwen`（`qwen_image_text_to_image` / `qwen_image_edit` / `qwen_image_edit_2509`）+ `siliconflow`（`siliconflow_kolors_text_to_image`）+ `stability`（`stability_text_to_image`） | `d3e4f5a6b7c8` |

**能力映射**（旧工具 → 新入口）：

| 旧工具 | 新入口 |
|---|---|
| `qwen_image_text_to_image` / `siliconflow_kolors_text_to_image` / `stability_text_to_image` / `atlascloud_gpt_image_2_text_to_image` | `image_generate(scene="text_to_image")` |
| `qwen_image_edit` / `qwen_image_edit_2509` / `atlascloud_gpt_image_2_edit` | `image_generate(scene="image_edit", image_urls=[...])` |
| `atlascloud_seedance_2_0_*` / `hailuo_2_3_*` / `kling_video_o3_*` / `vidu_q3_*`（13 个） | `video_generate(scene="text_to_video" / "image_to_video" / "video_reference")` |

**新增能力**（旧工具没有）：`image_generate` 的 `layer_split`（拆图层/PSD）、`transparent`（透明背景）、`text_render`（图内文字）；`video_generate` 的异步出片（提交即返回，beat 每分钟轮询，完成后自动入库并回填对话）。

**删除前核查（两环境）**：App 绑定引用 0 条、前端引用 0 处、代码引用 0 处（除定义）、
模型池 AtlasCloud 模型 0 条、AtlasCloud 凭证未配置、`tool_usage_daily` 中 atlascloud 调用 0 次。
qwen/siliconflow 在**生产**有 12 次调用记录，但全部集中在 `2026-11-30 01:46:11` 同一秒、
100% 成功率 —— 属同一次批量验证，非真实用户使用。

**同步改写的接线点**（删工具不会自动失效，必须人工核对）：
- `internal/core/prompts/system_prompts.yaml`：3 处硬编码 `qwen_image_edit_2509` / `qwen_image_text_to_image` → `image_generate` + scene
- `internal/core/agent/entities/tool_policy_entity.py`：`_DEFAULT_HARD_FAIL_TOOL_NAMES` → `("image_generate",)`（`_DEFAULT_IMAGE_RESULT_TOOL_NAMES` 随派生）
- `internal/service/assistant_agent_service.py`：预挂载表 `("qwen","qwen_image_edit_2509")` → `("generation","image_generate")`
- `internal/core/agent/tool_runtime.py` + `tool_scheduling.py`：模块前缀 `providers.atlascloud/qwen/siliconflow/stability` → `providers.generation`；媒体工具名前缀 `atlascloud_`/`qwen_image`/`siliconflow_`/`stability_` → `image_generate`/`video_generate`
- `providers.yaml`：删除 5 个 provider 条目

**守卫（防复发）**：`test/internal/core/tools/test_builtin_tool_construction_guard.py` 两条静态检查：
1. 2+ 参数的工厂不得返回单输入 `Tool`（`BaseTool` 子类合法）——历史事故是两个通用工具用
   `Tool(...)` 构造，`invoke({...})` 直接抛 `Too many arguments`，工具全绿但不可用；
2. 工具内部 `kwargs.get("x")` 读取的键必须出现在 `args_schema` 里，否则该能力 Agent
   永远传不进来（历史缺陷：`github_issue_search` 内部读 `per_page`、`newsapi_search` 读
   `page_size`/`language`，schema 均未声明）。

**同批补齐的参数化工具**：`github_issue_search`/`github_repo_search`（+`per_page`）、
`newsapi_search`（+`page_size`/`language`，默认语种改 `zh`）、`newsapi_top_headlines`
（+`page_size`，默认国家改 `cn`）、`tavily_search`（+`max_results`）、`youtube_search`
（`max_results` 原为读了不用的死代码，现真正声明）。

#### 11F.2 草稿脚本态：`plan.script` 分镜表（2026-12-09）

> **为什么要它**：用户要求「先根据主题做好脚本，再按脚本选素材，最后缺的才生成」。
> 但 plan 此前只有 `clips`（必须带真实 `document_id`），没有承载「计划要什么画面」
> 的位置——用户只给主题时模型只能先生成素材凑 clips（实测 250s 烧 4 次视频生成）。

**结构**（`normalize_script` 校验，单一权威 `internal/core/video/ffmpeg_finish.py`）：

```json
"script": {
  "only": true,                    // true = 脚本态草稿，允许 clips 为空
  "hook": "前 3 秒钩子文案",
  "shots": [
    {"index": 1, "duration_sec": 3.8, "visual": "这一镜要什么画面（必填）",
     "subtitle": "字幕文案",
     "material": {"status": "ready|needs_edit|needs_generate|missing",
                  "document_id": "",        // ready/needs_edit 必填
                  "generate_prompt": "",    // needs_generate 建议填
                  "note": ""}}
  ],
  "cta": "结尾行动号召"
}
```

**校验规则**：
- `duration_sec > 0`、`visual` 非空（写不清画面就不算脚本）；
- `material.status` 未填时按有无 `document_id` 推导（`ready` / `missing`）；
- `ready`/`needs_edit` 必须带 `document_id`；
- 归一后附 `planned_duration_sec` 与 `missing_count`（缺几镜）。

**两条路径的严格度不同**（关键）：

| 入口 | `allow_script_only` | 原因 |
| --- | --- | --- |
| `VideoDraftService.create_draft` | **True** | 用户先看分镜、确认后再补素材是正确链路 |
| `video_finish`（出片） | **False**（默认） | 没有素材渲染必然失败，提前拒绝 |

**持久化**：`normalize_plan` 返回时**保留 `script`**（白名单重建点，不显式保留会被丢掉；
`clips: []` + `script.only=true` 即脚本态草稿）。

**已知未做（P1/P2）**：工作台逐镜展示脚本、脚本→clips 的单向转换、渲染前「还有 N 镜
缺素材」校验。详见 `docs/superpowers/plans/2026-12-09-video-script-first-pipeline.md`。

## 终端任务失联收口（2026-12-10）

**症状**（用户实测）：任务坞显示「终端 robocopy … 运行中」，但 AI 已给出最终回答；
点「终止」报 `connect ECONNREFUSED 127.0.0.1:8765`，条目永远清不掉。另一些会话提示
「任务已结束，请重试」，终端卡仍停在运行中。

**根因（两个，均已修）**：
1. **同秒多行选中不确定**：同一 task_id 的 `running` 与终态 `error` 进度常写在同一秒，
   `_terminals` 只按 `created_at desc` 排序，选中哪条由数据库决定——实测会选中 `running`。
   修复：排序加 `position desc` 作为 tiebreaker（终态行按 position 自增在后）。
2. **设备不可达时回退旧状态**：`/exec_status` 查询失败（worker 崩溃/换端口）时，代码回退到
   消息里最后已知状态 `running`，而此后没有任何执行方再回投终态。

**修复口径（`RunningTaskService`）**：
- **读侧**：设备不可达时判定「陈旧」并收口——会话**无活跃 run**（watcher 已退出，不可能再回投），
  或任务运行超过 `TERMINAL_STALE_SECONDS`（15 分钟）。收口 = 补写一条终态 `agent_progress`
  （status=error，reason=cancelled，summary 说明原因），带 Redis 短锁幂等。
- **终止侧**：`/exec_kill` 失败（设备失联）时**本地收口**并返回
  `{ok: true, status: cancelled, note: "设备未响应，已在本地结束该任务"}`——
  用户必须能清掉这个条目，而不是反复看到 ECONNREFUSED。
- 前端把 `note` 直接展示给用户（区分「真的终止了」与「设备没响应、本地收口」）。

**边界**：收口写库发生在读接口（任务坞轮询）上，属于状态对账；已用 Redis 短锁 +
「最新一条已是终态」双重判重，轮询不会制造重复行。
