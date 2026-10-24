# 质量信号事实层（P0）实施计划

- 日期：2026-10-24
- 状态：已完成（2026-10-24）
- 目标：为「任务能否一次解决、卡在哪、为什么失败」建立可观测的事实层，是后续 Agent/应用/工作流自进化的前置条件。

## 1. 背景（实测现状）

自进化方案要求用执行过程信号驱动改进，但当前信号层存在四个污染源：

| 问题 | 位置 | 后果 |
|---|---|---|
| 工具审计硬编码成功 | `AssistantAgentService._persist_tool_invocation_audits` 固定 `decision="success"` | 工具成功率恒 100%，`BehaviorSignalCollector._collect_tools` 的 `failed` 恒 0 |
| 消息无成功/失败终态 | `MessageStatus` 仅 `normal/stop/timeout/error`；`save_agent_thoughts` 只写中断类状态 | 「解决了」只能靠「没报错 + answer 非空」推断 |
| 用户离开不可识别 | SSE 断开只设 stop flag，`finally` 落库已收集内容，不保证写 `stop` | 关页离开与正常结束无法区分 |
| 子任务自评不落库 | `agent_task_executor._evaluate_completion` 仅在可疑时调用，结果只在内存喂 `repair_plan` | 大多数任务成败无记录 |

另：`message_agent_thought` 已落库 `AGENT_PROGRESS`（含 `progress.status` / `progress.reason`），与 `AGENT_ACTION` 共用 `event_id`，可作为工具成败的权威来源。

## 2. 范围

### 本期（P0）

1. 工具调用审计写真实状态（不新增表）。
2. `message` 新增终态字段 `outcome` / `end_reason`（不改 `status` 语义）。
3. 新增 `task_episode` 表：一次用户请求 → 最终交付的聚合单元，含 Agent 版本锚点与规则归因。
4. 纠正信号绑定到上一条回答（`PostExecutionHook`）。
5. 重问检测使用 embedding 相似度（离线阶段），不再用字符重叠。

### 非目标（P1/P2，本期不做）

- LLM 失败归因分类器（本期只做规则归因）。
- 用户点赞/点踩入口与 API。
- 进化提案队列、回归集、影子运行、灰度发布。
- Agent 执行侧实例化（`agent_pool` → 独立 `AgentConfig`）—— 属另一条 P0，单独计划。
- `create_agent` / `create_workflow` 工具。

## 3. 设计

### 3.1 工具调用审计真实状态

**数据源**：`agent_thoughts` 中同 `event_id` 的 `AGENT_PROGRESS` 事件，载荷为 `tool_input.progress.{status,reason}`（`internal/core/agent/user_progress.py`）。

**映射**：

| progress.status | progress.reason | audit decision |
|---|---|---|
| success | （空） | `success` |
| success | `replayed` | `success` |
| error | `blocked` | `blocked` |
| error | `cancelled` | `cancelled` |
| error | `timeout` | `timeout` |
| error | `interrupted` | `interrupted` |
| error | 其他/空 | `failed` |
| 无对应 progress（旧数据/异常） | — | `unknown` |

**实现**：先扫一遍 `agent_thoughts` 建 `event_id → 最终 progress` 索引（同 id 取最后一条），再写审计。`ToolInvocationAuditService.record` 增加 `failure_reason` 可选参数，写入 `after_data.failure_reason`。

**兼容**：`decision` 取值扩展为多枚举。消费方仅 `BehaviorSignalCollector._collect_tools`（`success` 计成功、非空非 success 计失败），语义正确。管理端审计查询按 `action/resource_type` 过滤，不依赖 decision 枚举。

### 3.2 message 终态

新增列（不改变 `status`）：

- `outcome` String(32)，默认 `'pending'`：`pending / resolved / unresolved / failed / abandoned`
- `end_reason` String(64)，默认 `''`：`error / timeout / user_stop / empty_answer / blocked / client_disconnect`

**判定规则（P0，只写有证据的结论）**：

| 条件 | outcome | end_reason |
|---|---|---|
| `status=error` | `failed` | `error` |
| `status=timeout` | `failed` | `timeout` |
| `status=stop` | `abandoned` | `user_stop` |
| answer 为空且无 AGENT_MESSAGE | `failed` | `empty_answer` |
| 全部子任务 blocked 且无有效结果 | `failed` | `blocked` |
| 其余（正常结束） | `pending` | `''` |

**不虚报成功**：正常结束只写 `pending`，由后续离线信号（纠正/重问/复访）回填 `resolved` 或 `unresolved`。

**客户端断开**：SSE `GeneratorExit` 时写 `abandoned / client_disconnect`，与用户主动停止区分。

### 3.3 task_episode

新表 `task_episode`，一行对应一条 `message`（唯一）。

| 列 | 类型 | 说明 |
|---|---|---|
| `id` | UUID PK | |
| `account_id` | UUID, idx | |
| `conversation_id` | UUID, idx | |
| `message_id` | UUID, unique | 关联 message |
| `app_id` | UUID | 执行主体 |
| `app_config_id` | UUID nullable | 版本锚点（AppConfigVersion 关联） |
| `invoke_from` | String(64) | 入口 |
| `task_category` | String(64) | 路由 intent / task_type |
| `task_signature` | String(255) | 归一化 query（P1 升级为向量） |
| `outcome` | String(32), idx | 同 3.2 |
| `end_reason` | String(64) | |
| `attribution` | String(32) | 规则归因，见下 |
| `tool_calls` | Integer | |
| `tool_failures` | Integer | decision 非 success 的条数 |
| `tool_blocked` | Integer | decision=blocked 的条数 |
| `subtask_total` / `subtask_failed` | Integer | 子任务统计 |
| `latency_ms` | Integer | |
| `total_token_count` / `total_price` | Integer / Numeric | 成本 |
| `user_reaction` | JSONB | `{correction: bool, repeated: bool, stopped: bool, ...}` |
| `created_at` / `updated_at` | DateTime | |

索引：`(account_id, created_at)`、`(outcome, created_at)`、`(task_category, created_at)`、`message_id` 唯一。

**归因（P0 规则）**：

| 信号 | attribution |
|---|---|
| 子任务 blocked 原因含「缺少/没有/无法获取」 | `capability_gap` |
| 工具失败数 > 0 且占比 ≥ 50% | `tool_failure` |
| `end_reason=timeout` 或 error 含超时 | `execution_instability` |
| answer 为空 | `execution_instability` |
| 用户纠正且原回答非空 | `result_unacceptable` |
| 其他 | `''`（未知，留给 P1 LLM 归因） |

**写入点**：`AssistantAgentService._persist_assistant_thoughts` 末尾（消息终态已确定、thoughts 已落库）。该收口覆盖 insufficient_balance / direct_answer / multi_agent / reject_or_confirm / single_agent 五条分支。

### 3.4 纠正信号绑定

`PostExecutionHook.maybe_trigger_emergence` 已拿到 `query / ai_response / conversation_id`。命中 `_CORRECTION_SIGNALS` 时：

1. 查该会话最近一条 `message`（创建时间早于本轮的）。
2. 更新其 `task_episode.user_reaction` 追加 `correction=true`、`correction_terms`。
3. 原 `outcome=pending` 或 `resolved` 的 episode，改为 `unresolved`，`attribution=result_unacceptable`。

失败静默，不影响主流程（与现有 hook 同策略）。

### 3.5 重问检测（embedding）

在 `ConsolidationEngine` 增加 `repeat_detection` 阶段（在 `behavior_digest` 之前）：

1. 取近 30 天、每账号最近 N 条 `task_episode.task_signature`。
2. 用 `EmbeddingsService.embeddings.embed_query` 计算向量（批量、失败降级跳过）。
3. 相邻两条相似度 ≥ 0.9 且间隔 ≤ 24h，判定为重复提问：前一条 `outcome=pending` → `unresolved`，`attribution=result_unacceptable`，`user_reaction.repeated=true`。
4. 结果写回 `task_episode`，不新建表。

成本控制：仅处理有 `pending` episode 的账号；单次上限可配（默认 200 条）；embedding 失败静默降级。

## 4. 实施步骤（每步独立提交）

| # | 内容 | 测试 |
|---|---|---|
| 1 | 审计真实状态：`_persist_tool_invocation_audits` + `ToolInvocationAuditService.record(failure_reason)` | 单测：success/blocked/timeout/unknown 四类映射 |
| 2 | 迁移：`message.outcome/end_reason` + `task_episode` 表；模型与写入 | 单测：outcome 判定表全分支；episode 落库字段 |
| 3 | 纠正标签绑定 | 单测：命中关键词 → 上一条 episode 更新为 unresolved |
| 4 | 重问检测 embedding 阶段 | 单测：相似度阈值命中/未命中；embedding 异常降级 |

## 5. 风险与约束

- **迁移 head**：worktree 存在并行在途、未纳入 git 的迁移 `o2b3c4d5e6f7`（`down_revision=n1a2b3c4d5e6`）。本计划新迁移接**已跟踪**的 `n1a2b3c4d5e6`，保证全新 clone 可升级；合并并行分支时必须把新迁移改接 `o2b3c4d5e6f7` 并收敛为单 head。
- **覆盖范围**：episode 写入点在助手链路收口，非助手链路（debugger/webapp/openapi）本期不覆盖，字段留空由后续补齐。
- **不虚报**：`resolved` 需离线信号确认，P0 正常结束只写 `pending`。
- **性能**：审计映射为内存遍历；episode 写入一次 DB insert；重问检测在离线 Celery，不阻塞对话。

## 6. 验收

- 工具调用失败后，`audit_log.after_data.decision` 不再恒为 `success`，`BehaviorSignalCollector` 能统计到 `failed`。
- 错误/超时/停止的消息，`message.outcome` 分别为 `failed/failed/abandoned`，`end_reason` 正确。
- 每条助手消息有且仅有一条 `task_episode`，`tool_calls ≥ tool_failures + tool_blocked`（不重复计数）。
- 用户回复「不对，重新来」后，上一轮 episode 变为 `unresolved` + `result_unacceptable`。
- 离线重问检测能识别 24h 内相似度 ≥0.9 的重复提问。
- 迁移图在全新 clone 上 `alembic upgrade head` 成功（单链），合并后收敛单 head。

## 7. 落地结果（2026-10-24）

| 提交 | 内容 | 关键入口 |
|---|---|---|
| `ce4739d5` | 工具审计真实状态 | `AssistantAgentService._persist_tool_invocation_audits` → `audit_log.after_data.decision/failure_reason` |
| （随本计划） | message 终态 + task_episode | `message.outcome/end_reason`；`TaskEpisodeService.persist_for_message`；迁移 `p4e5f6a7b8c9` |
| `3a526454` | 纠正信号绑定 | `PostExecutionHook._record_correction` → 上一条 `task_episode.user_reaction` |
| `6a2978c0` | 重问检测 | `ConsolidationEngine._phase_repeat_detection` → `TaskEpisodeService.detect_repeats` |
| `a05918d6` | 读取路径 | `BehaviorSignalCollector._collect_episodes`；消息列表 `outcome/end_reason` |

测试：`test_quality_signal_facts.py`、`test_task_episode_service.py`、
`test_post_execution_hook_correction.py` 共 46+ 条；记忆子系统 483 条回归通过。

已知限制（后续阶段）：
- `task_episode` 写入只覆盖助手链路（`_persist_assistant_thoughts`）；debugger/webapp/openapi 未覆盖。
- 归因仅有规则版；LLM 失败归因、点赞/点踩入口、提案队列/回归集/灰度未实现。
- worktree 存在并行在途、未跟踪迁移 `o2b3c4d5e6f7`；合并时必须与 `p4e5f6a7b8c9` 收敛为单 head。
- 前端尚未展示 `outcome`；订阅与反馈入口为下一步。
