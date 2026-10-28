# App 与 Agent 的边界

> 本文档定义「应用（App）」与「Agent」的职责边界，是判断“新需求该建 App 还是建 Agent”的唯一口径；同时说明 Agent 池/指挥官的选择机制与「垂直 App」模式。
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
- **工作流应用**：`app_type=workflow` 时 App 直接执行工作流，不存在“对话 Agent”包装。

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
