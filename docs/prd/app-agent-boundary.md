# App 与 Agent 的边界

> 本文档定义「应用（App）」与「Agent」的职责边界，是判断“新需求该建 App 还是建 Agent”的唯一口径；同时说明 Agent 池/指挥官的选择机制、「垂直 App」模式与指挥官自动进化的融合方式。
> 与代码冲突时以代码为准，并立即修正本文。

## 1. 一句话定义

- **App = 持久化的产品与配置容器**：用户看到、复制、发布、上架、授权、被引用的那个东西。
- **Agent = 单次执行中的运行时执行者**：根据 App 配置（或指挥官计划）实例化出来的执行角色，一轮对话结束即结束。

两者不是同义词，也不是一一对应关系：**一个 App 可以产生很多个 Agent 实例；一轮对话可以由多个 Agent 协作；子 Agent 不一定对应任何 App。**

## 2. 对照表

| 维度 | App | Agent |
|---|---|---|
| 持久化 | 数据库实体：`app` + `app_config` / `app_config_version` | 运行时对象：`FunctionCallAgent` / `ReActAgent` / `DeepThinkingAgent` / 工作流执行器 |
| 生命周期 | 长期（草稿 → 发布 → 下架 → 回收站） | 单轮/单任务，结束即销毁 |
| 身份 | 名称、图标、描述、token、公开性、系统内置标记 | 没有独立发布/上架/权限生命周期 |
| 配置 | 版本化配置：模型、提示词、工具、MCP、技能、知识库、工作流、子应用、记忆、语音、审核 | 执行时持有上述配置的一份快照 + 本轮的会话/取消令牌 |
| 归属 | `account_id`（用户）或平台（`NULL`）或管理员创建（`created_by_admin`） | 归属调用它的账号/会话，不单独归属 |
| 复用 | 可被复制（fork）、上架商店、被其他 App 绑定为子应用 | 不可复用；每次按需新建 |
| 路由 | `agent_metadata` 是 App 上的**路由画像**，让 App 可被指挥官挑选 | 指挥官按画像选择 App 后，实例化对应 Agent 执行 |
| 组合 | `agent_bindings` 引用其他 App 作为子 Agent；`workflow_id` 绑定工作流 | 子 Agent 由指挥官临时创建，可由 `request_more_tools` 申请追加工具 |
| 审计/归属锚点 | `conversation.app_id`、`schedule_task.app_id`、治理策略、计费、审批都锚定 App | 审计记录的是“某轮里谁执行了什么”，不改变 App 的持久化状态 |

**图标存储（2026-11-04）**：`app.icon` 为 `TEXT`（迁移 `w4d5e6f7a8b9_widen_app_icon`）。自动建应用生成的图标是带签名的 COS URL（常见 300+ 字符），`varchar(255)` 会让 `auto_create_app` 任务直接抛 `StringDataRightTruncation`，表现为「对话说建好了、应用实际没落库」。读取 `app.icon` 时必须经 `api/internal/lib/asset_url_resolver.py` 重签，否则 1 小时后图标全部 403。

## 3. 判定规则（新需求该建什么）

**建 App**，当它满足任一条件：

1. 需要被用户看到 / 复制 / 发布 / 上架 / 分享；
2. 需要版本化配置与回滚；
3. 需要独立归属（账号或平台）与权限/RBAC；
4. 需要被其他 App 通过 `agent_bindings` 当子应用调用；
5. 需要进入 Agent 池被指挥官路由（`agent_metadata`）；
6. 需要独立的对话入口（WebApp token）或 A2A 对外标识。

**不建 App，作为 Agent 运行时角色**，当它：

1. 只在某一轮/某个子任务内存在（指挥官派发的子代理）；
2. 不需要发布、复制、授权、版本化；
3. 生命周期由当轮执行决定，失败也不应留下产品记录。

> 指挥官/平台提议创建的是**新 App**（提案审批通过后落 `app`），不是“新 Agent 实体”；
> Agent 池里的“Agent”实际是**带 `agent_metadata` 的 App 画像**，不是独立表。

## 4. 代码映射

| 概念 | 代码位置 |
|---|---|
| App 实体与配置 | `api/internal/model/app.py`（`App` / `AppConfig` / `AppConfigVersion`） |
| App 运行时装配 | `api/internal/service/app_runtime_service.py`（`build_runtime_tools_for_config` / `create_runtime_agent`） |
| Agent 运行时配置 | `api/internal/core/agent/entities/agent_entity.py`（`AgentConfig`） |
| Agent 执行体 | `api/internal/core/agent/agents/*.py`（`FunctionCallAgent` 等） |
| 指挥官与子代理 | `api/internal/service/conductor_service.py`、`agent_task_executor.py`（临时执行体，不落 App） |
| Agent 画像（路由字段） | `app.agent_metadata` + `AgentPoolService`（以 App 为行的池视图） |
| App 组合子应用 | `app_config.agent_bindings` → `get_langchain_tools_by_agent_bindings`（每个绑定 App 变一个工具） |
| 提案创建 App | `agent_creation_proposal` + `AgentCreationProposalService.approve`（创建并发布平台 App） |

## 5. 反模式（禁止再混用）

1. **把临时子代理落成 App**：指挥官派发的子任务、一次性执行角色不得写 `app` 表；需要留痕写审计/日志，不写产品目录。
2. **给 Agent 单独做发布/上架/权限/版本**：这些生命周期只属于 App；Agent 只是执行体。
3. **在 App 上存运行时状态**：本轮消息、取消令牌、临时工具列表不得写回 App/AppConfig。
4. **把「Agent 池」理解为独立实体**：它是 App 的路由画像视图；新增池能力应扩展 `agent_metadata`，而不是新建 Agent 表。
5. **在文档/UI 里说「应用即 Agent」**：用户面统一说「应用/助手」，平台面区分「应用（产品）」与「Agent 执行体」；避免再造一套平行概念。
6. **绕过 App 直接建对话归属**：会话、定时任务、审批、计费都必须锚定真实 App（`assistant_agent_resolver` 的锚点应用也属于 App）。

## 6. 与现有能力的关系

- **审批与授权**：审批单锚定 App（`app_id`）；用户/管理员授权面作用于“执行某个 App 的 Agent”时的工具调用。
- **撤销**：只记录动作与目标，不改变 App/Agent 的边界；Agent 仍是运行时角色。
- **多代理**：指挥官 + 子代理是“执行编排”，不产生新的 App；需要沉淀为产品时才走创建提案 → 新建 App。
- **工作流组件**：工作流不作为独立应用类型存在（`app_type=workflow` 已于 2026-12-04 下线），只作为确定性组件被 App/Agent 以 `wf_*` 工具调用，不存在“对话 Agent”包装。

## 7. Agent 池与指挥官的选择机制

### 7.1 「Agent 池」到底是什么

- **实体层**：指挥官拿到的「已发布 Agent 清单」= `app` 表里 `status=published AND is_public=true AND agent_metadata.enabled != false` 的记录（`conductor_service._build_agent_summary`）。**一条记录就是一个 App**。
- **分类层**：`agent_pool`（general / coding / office / data / research / customer_service / internal_admin）是执行分类与默认能力标签（`AgentSubPoolRegistry`），不是实体表。
- 所以准确说法是：**Agent 池里的「Agent」= 带 `agent_metadata` 画像的 App；池 = 这些 App 的分类与执行配置。**

### 7.2 指挥官按什么选

指挥官一次拿到三份摘要：

1. **Agent 池摘要**：池名 + 默认能力 + 任务关键词；
2. **已发布 Agent 清单**：每个 App 的 `id / name / description / capabilities / task_types / pool / risk_level`；
3. **模型摘要**：模型 capabilities / 子池 / 成本档位。

据此产出计划，关键字段：

- `agent_id`：清单里明确匹配的 App（可选）；
- `agent_pool`：没匹配到具体 App 时的执行池；
- `required_capabilities` / `required_model_capabilities` / `model_tier`：能力与模型偏好；
- `risk_level`、依赖、重试等。

执行侧：`agent_id` → `SubAgentIdentityService.resolve` 把该 **App** 翻译成子代理身份（角色提示词、模型、按 AppConfig 构建的工具面）；解析失败/未填写 → 回退 `agent_pool` 的通用执行器（宿主身份 + 工具 + `request_more_tools`）。

### 7.3 空壳 App 会怎样

- `agent_metadata.capabilities / task_types` 为空 → 清单里没有任何能力标签，指挥官无法把它匹配到具体子任务，**不会被选中**；
- 它也不会自动获得工具：公开应用运行时的工具严格来自 AppConfig；
- 结果就是「存在但不参与路由」的空壳。要么补齐画像与配置，要么删除。

## 8. 垂直 App 模式：把一条完整链路打包成一个 App

### 8.1 结论

可以，而且这是系统推荐的「产品化」方式：把可重复、多步骤、需要专门提示词与工具边界的链路，收敛成一个 App（AppConfig = 提示词 + 工具 + 知识库 + 工作流 + 子应用），再让宿主（小钰/其他 App）调用它。

### 8.2 两条调用路径

| 路径 | 机制 | 适用 |
|---|---|---|
| **App 作为工具**（`agent_bindings`） | 被绑定 App 生成一个工具 `agent_app_<id>`，入参是 `query`，模型直接调用；支持 tool/a2a 两种调用模式，有循环检测与深度上限 | 宿主明确知道“这件事交给它”，希望确定性调用 |
| **指挥官委派**（`agent_id`） | 指挥官从已发布清单按能力画像挑选，执行侧按该 App 的角色/模型/工具起子代理 | 开放式任务，需要系统自动选专家 |

### 8.3 权衡

**收益**：可复用、可版本化/回滚、可发布/上架、上下文隔离、专门提示词与工具边界、可单独测试与观测（子代理卡）、宿主不必背一整包工具。

**成本**：多一次 LLM 调用与上下文交接（宿主需把输入讲清楚）；子应用内部工具审批与宿主审批可能叠加；链路过长会放大时延与费用（已有 `APP_BINDING_MAX_DEPTH` 护栏）；空壳 App 反而增加噪音。

**判定**：
- 一件事会被反复做、步骤稳定、需要专门知识/工具 → 做成垂直 App；
- 一次性、探索性、跨领域临时任务 → 留在宿主 + 工具池（`request_more_tools`）；
- 打包后必须补齐 `agent_metadata`（capabilities/task_types/pool），否则指挥官选不中它。

### 8.4 以视频创作为例

当前「小钰视频创作」= 小钰宿主 App + 内置工具池（`video_create_draft` / `video_edit_draft` / `video_render_draft` 等）+ 提示词约束，属于「宿主 + 工具」模式，灵活但不确定性高。

如果把它收敛成「短视频成片」垂直 App（固定提示词 + 出片工具集 + 风格/模板知识库 + 必要时工作流），再通过 `agent_bindings` 绑到小钰：

- 用户说“做个 15 秒竖屏视频”时，小钰调用该子应用工具，子应用内部按固定链路完成草稿→编辑→渲染；
- 好处是链路稳定、可复用、可独立演进与计费；代价是多一跳调用，且子应用需要自己处理输入/输出契约（`query` 文本）。

两种模式不是互斥的：开放创作留在宿主，成熟的标准链路逐步沉淀为垂直 App。

## 9. 指挥官自动进化如何融合

### 9.1 定位

**自进化 = App 目录的供给管线，不是运行时 Agent 的自我修改。**

- 进化对象永远是 **App（持久化产品资产）**：新建垂直 App，或给已发布 App 打补丁（新版本）；
- 运行时 Agent（含指挥官派发的子代理）只负责产生信号（失败、反馈、任务片段），**不被原地改写**；
- 新能力要经过审批/质量门禁/版本化才进入目录，随后才可能被指挥官路由到。

### 9.2 现有实现（2026-10-28）

| 能力 | 入口 | 行为 |
|---|---|---|
| 重复任务检测 | 巩固阶段 `_phase_agent_gap_proposal` → `AgentEvolutionService.mine_repeated_tasks` | 按 `task_signature` 聚类 ≥3 次；过滤问候/空分类闲聊；同时覆盖成功与失败任务 |
| 完整草稿生成 | `AgentEvolutionService.build_draft` | LLM（`agent_evolution` 功能键 + `vertical_agent_draft_prompt`）生成提示词/工具/知识库/画像；模型不可用时用确定性兜底（模板提示词 + 关键词命中工具）。草稿不完整则不建 App |
| 去重与状态 | `agent_evolution_state` | 同一签名唯一；相似度 ≥0.9 视为重复不建新 App；提案批准后自动回填 app_id |
| 提案审批 → 建 App | `AgentCreationProposalService.approve` | 管理员批准后创建并发布平台 App（`created_by_admin=审批人`），画像含 `evolution_managed=true` |
| 存量 App 持续进化 | `AgentEvolutionService._evolve_existing` → `AppService.evolve_platform_agent` | 只进化 `evolution_managed` 的平台 App；样本比上次多 ≥3 且距上次 ≥3 天才触发；补丁覆盖 App 全部可配置面（workflow_id 除外）；质量门禁 + 版本回滚 |
| 质量信号 | `QualityInsightService`（task_episodes / feedback / agent_health） | 提供失败归因、健康度与看板 |
| 技能证据（2026-11-27） | `SkillEmergence.find_active_skill_by_signature` → `AgentEvolutionService.build_draft` | 同一 `task_signature` 的 ACTIVE 涌现技能作为「已验证流程」注入草稿；`agent_metadata.source_skill_ids` 记录来源，App 执行时回写技能使用；不直接绑定 `App.skills`（那是 SkillPackage 域） |

### 9.3 融合原则

1. **进化产物只能是 App**：新提案 = 新垂直 App；改进 = 既有 App 的新版本。禁止为临时子代理建 App 记录。
2. **先查重再建新**：提案前用 `find_similar_agents` 判断是否已有相近能力；相似度高时**转为对既有 App 的 patch**，而不是再建一个空壳。
3. **提案必须带完整配置**：`draft_config` 至少包含 `preset_prompt + tools/knowledge_base_ids/workflows + model_config + agent_metadata(capabilities/task_types/primary_pool)`。只写 name/description 的提案会产出空壳，不能进入路由池。
4. **画像与配置同批交付**：`agent_metadata` 是路由画像，缺失即等于“建了但没人用”；审批通过前校验必填。
5. **审批与门禁不放宽**：新建走管理员审批；存量进化走质量门禁 + 版本回滚；进化不得修改审批/授权规则本身；新加工具仍受用户/管理员审批面约束。
6. **发布后必须闭环**：按 App 观测 `agent_health`、调用量、任务成功率与反馈；长期无调用或质量下降 → 合并/回滚/下架（当前只到健康度，尚无自动退役）。

### 9.4 建议管线

```
运行时信号（失败/反馈/任务片段）
  → 聚类（task_signature + 能力指纹）
  → 查重（find_similar_agents）
      ├─ 相似度高 → 对既有 App 生成 patch（evolve_platform_agent，质量门禁）
      ├─ 无匹配且有完整配置 → 新垂直 App 提案（管理员审批 → 发布）
      └─ 无匹配但配置拼不齐 → 只记「能力缺口」洞察，不建 App
  → 发布 → 指挥官按 agent_metadata 路由
  → 观测（健康度/使用率/反馈）→ 保留 / 回滚 / 下架
```

### 9.5 当前状态与剩余缺口

已落地（2026-10-28）：
1. ✅ 草稿完整化：不再写薄提案；无有效提示词或配置拼不齐时只记状态、不建 App；
2. ✅ 去重与状态：签名唯一 + 相似度阈值跳过重复建设，审批通过自动回填 app_id；
3. ✅ 持续进化：样本积累后自动补提示词/工具/知识库/模型/画像，质量门禁拦截退化，版本可回滚；
4. ✅ 身份统一：进化审计的 actor 使用「小钰」身份锚点 App id（见 §10）。

剩余缺口：
1. ✅ 审批落库字段已补齐（2026-10-28）：创建链路透传 `skills / mcp_bindings / mcp_tool_snapshots / agent_bindings / retrieval_config / long_term_memory` 等全部可配置面（`workflow_id` 除外）；
2. ✅ 自动退役（2026-10-28）：`evolution_managed` 平台 App 若 30 天无任何任务片段引用且发布满 7 天，自动下架（`retire_platform_agent`，保留记录与版本）；
3. ✅ 进化可观测性：`GET /admin/agent-evolution` + 管理端独立页「观测中心 → 自进化观测」（`/admin/observability/agent-evolution`）。2026-11-26 重做：沉淀/样本/进化/解决率指标卡、按任务签名分组的进化档案（App 状态、样本、进化次数、App 使用、解决率进度条、最近进化相对时间、最近一次失败高亮）、筛选（全部/已发布/未发布/有异常）与搜索分页；`last_evolved_at` 按 naive UTC 解析（无时区后缀，避免 8 小时偏移）；
4. ✅ 成本控制（2026-10-28）：草稿生成 LLM 按账号每日上限 20 次（Redis 计数），超限自动降级为确定性兜底；命中率统计仍未做。

## 10. 身份边界：小钰 = 指挥官 = 全局调度者

- **小钰是产品人格与调度主体**：她直接面对用户，既能自己回答，也能调用工具、调用已发布应用（子应用）、派发子代理。系统内部把这一层叫 Conductor / 指挥官，但对外始终是「小钰」。
- **`app` 表里名为「小钰」的记录只是身份锚点**（`assistant_agent_resolver` 按名称解析，给会话/定时任务提供 `app_id` 归属），**不是“小钰这个 App”**；它不在 Agent 池里，也不是可路由的垂直能力。
- **边界表述**：小钰（调度者）→ 调用工具 / 调用 App（垂直能力）/ 派发子代理；App 和工具都是被调用方，不是小钰本身。
- 代码对应：小钰的运行时由 `AssistantAgentService` 组装（模型走公共 AI 配置 `assistant_agent`，工具动态挂载），不读取锚点 App 的 AppConfig；锚点 App 为空是有意为之。
