# 会话上下文治理与嵌套任务会话实施计划

- 日期：2026-10-29
- 状态：**P0–P5 已落地（2026-10-29）**；真实 1000 轮 soak 按用户要求延后（已用有界性单测覆盖核心约束）
- 设计规格：[会话上下文治理与嵌套任务会话（设计）](../specs/2026-10-29-session-context-and-nested-sessions-design.md)
- 相关模块：`api/internal/core/memory/*`、`api/internal/core/agent/*`、`api/internal/service/*`、`api/internal/model/*`、`api/internal/migration/versions/*`、`ui/src/shared/components/chat/*`、`ui/src/shared/views/*`

## 0. 交付总览

**2026-10-29 落地记录**

- P0：摘要截断方向、token 估算锚点、checkpoint TTL/裁剪/级联清理、microcompact、复合索引 + `message_seq`、请求级数据保留任务（含 artifact 清理）均已落地。
- P1：`core/context/` 编排器、预算、账本落地；assistant / direct_answer / app_debug / intent / openapi / wechat / web_app 全部接入；admin `context_budget` 板块已加。
- P2：`conversation_segment` + `conversation.fact_ledger` + 增量摘要 + 跨段召回（关键词/新近度）+ 手动 `/conversations/<id>/compact` 已落地；旧摘要三列已删除。
- P3：工具结果分档、`context_artifact`、`read_artifact`、旧结果折叠、prompt 安全阀改 token 已落地。
- P4：`task_session` 投影、任务详情 API + 前端抽屉、按需 detach、完成时写回子会话、列表/记忆/回收站边界已落地。
- 仍在收尾：真实 1000 轮 soak 按用户要求**延后**；已落地的是「1000 轮每轮预算有界 + 分段只读最近 K/召回 M」的单测。向量召回、子会话计费 roll-up、子会话内容从用户检索排除、detach 后实时改跑子会话为后续项。


| 阶段 | 主题 | 目标 | 预估 |
|---|---|---|---|
| P0 | 止血 | 修真实 bug、堵无界增长，不改架构 | 1–2 天 |
| P1 | 单一权威 | `ContextOrchestrator` 接管全部上下文构建，收编 5 处并行裁剪 | 3–5 天 |
| P2 | 分段摘要 | `conversation_segment` + 事实台账 + 按压力触发 + 跨段召回 | 3–5 天 |
| P3 | 工具结果生命周期 | 分档、折叠、artifact 化、`read_artifact`、checkpoint 瘦身 | 3–4 天 |
| P4 | 嵌套任务会话 | `task_session` 投影 → 只读详情 → 按需 detach | 4–6 天 |
| P5 | 验收与收尾 | 1000 轮压测、接线审计、文档同步 | 2–3 天 |

硬约束（每个阶段都必须满足）：

- 上下文构建只允许一个入口，禁止在调用点新增 `trim_messages` / 摘要 / 工具截断；
- 子任务执行态唯一权威是 `SubtaskRegistryService`，`task_session` 只做持久投影；
- 新增配置一律走 `global_control_config`（不新增业务 env）；
- 新增表/列/路由/工具/任务必须同时有写路径、读路径、入口，按 §7 接线表自检；
- 离线开发模式：旧字段一次性迁移后删除，运行时不留兼容分支。

---

## 1. 阶段 0：止血（不改变架构）

### P0-1 修复摘要截断方向与失败覆盖

**改动**

- `api/internal/core/memory/token_buffer_memory.py`
  - `_truncate_text_to_tokens` 的调用方改为「保留最新」：`distant_summary` 拼接顺序与截断方向一致（优先保留当前 `summary`，其次最近段，最旧段最先丢）；
  - 明确 `get_distant_summary` 的拼接顺序为「旧段 → 新段 → 当前 summary」，截断改从尾部保留。
- `api/internal/service/conversation_service.py`
  - `_generate_summary_and_update`：摘要生成失败或空串时**不更新** `summary`，不打日志噪音之外不做兜底文字；
  - 摘要长度超过硬上限时先做二次压缩，而不是交给出口截断。

**测试**

- 新增 `api/test/internal/core/memory/test_summary_truncation.py`：超长 `distant_summaries + summary` 时断言最新 summary 保留、最旧段先丢；
- 扩展 `test_conversation_service.py`：摘要抛错时 `conversation.summary` 不变。

**验收**

- 构造 5 段摘要 + 1 条最新 summary，总长超 1000 token：最新 summary 完整在结果中；最旧段被截断。

### P0-2 token 锚点与估算统一

**改动**

- 新增 `api/internal/core/memory/token_estimate.py`（P1 会迁入 `core/context/`）：
  - `ESTIMATED_TOKEN_CHAR_DIVISOR = 3`；
  - `estimate_messages_tokens(messages)`：文本 + reasoning + assistant tool call 的 `name + JSON(input)`；
  - `resolve_baseline_tokens(provider_usage, messages_since_baseline)`：有 provider usage 时用真实值 + 只估增量，否则全量估算。
- `token_buffer_memory._get_total_token_budget()`：改为 `effective = context_window - min(max_output, 21_000)`，不再使用固定 `0.3`；
- 记录 `token_source`（provider_usage / estimate）到日志，便于核对。

**测试**

- 估算器单测：中文/英文/工具调用/reasoning/异常 JSON 五类；
- 预算单测：128k 与 200k 窗口下的 effective 值。

**验收**

- 日志中每轮出现 `token_source`；同一会话在 provider usage 可用时，基线不再随轮次漂移。

### P0-3 Checkpoint TTL、清理与级联

**改动**

- `api/internal/core/agent/checkpointer.py`：构造 `AsyncRedisSaver` 时传 `ttl`（默认 3 天，来源 admin `context_budget.checkpoint_ttl_days`，读不到用默认）；
- 会话删除/回收站彻底删除路径调用 `a_delete_thread`；
- 新增每会话 checkpoint 数量上限的清理任务（Celery），并在 `celery_app.TASK_MODULES` 登记 + 补派发点。

**测试**

- `api/test/internal/core/agent/test_checkpointer_ttl.py`：构造参数包含 ttl；
- 删除会话用例断言 `a_delete_thread` 被调用；
- 清理任务单测：保留最近 N 个、旧数据被删。

**验收**

- 开启会话级 checkpoint 跑 50 轮，Redis 单会话 key 数与字节数不随轮次线性增长（脚本见 P5-1）。

### P0-4 Microcompact 前置

**改动**

- `api/internal/core/context_compression/`：
  - 新增 `keep_recent_groups`（默认 5）、`threshold_ratio=0.9`、`min_token_savings=256`；
  - 按「工具批次」分组，整组清理，保持 `tool_call_id` 配对；
  - 清理内容替换为 `[旧工具结果已清理]` + 工具名 + 原始大小，不删除持久化原始结果。
- `function_call_agent._tools_node` / `_llm_node`：在字符安全阀之前先跑 microcompact；
- `direct_answer_executor` 同步接入。

**测试**

- 单测：保留最近 5 组、更早被清、tool pair 完整、节省小于阈值不生效；
- 回归：`test_function_call_and_react_agent.py` 全量。

**验收**

- 构造 20 组工具结果、超阈值：前 15 组变占位符，后 5 组原文；prompt 中不存在孤立 `ToolMessage`。

### P0-5 消息复合索引与计数器

**改动**

- 迁移：`message` 增加部分索引 `(conversation_id, created_at DESC) WHERE is_deleted = false`；
- `conversation` 增加 `message_seq`，消息创建处（统一入口）自增；
- `_count_conversation_messages` 的热路径改用 `message_seq`（保留 COUNT 仅用于校准/迁移）。

**测试**

- 迁移单测（`graph_guard` 单 head）；
- 查询计划断言（可选：`EXPLAIN` 使用新索引）。

**验收**

- 1000 轮会话下 `build_context` 不再出现全量 `COUNT(*)`。

### P0-6 请求级数据保留策略

**改动**

- `global_control_config` 新增 `data_retention` section：`agent_thought_days`、`routing_log_days`、`checkpoint_ttl_days`；
- 新增保留任务：清理超期 `message_agent_thought`、`routing_log`；对「已封口」消息的 `model_request` 类快照只保留 `message_count`；
- Celery 登记 + 派发点 + admin 编辑入口。

**测试**

- 保留任务单测（按日期与按条数两种口径）；
- admin 配置读写测试。

**验收**

- 连续 200 轮后，`message_agent_thought` 行数与字节数受配置上限约束，不再线性增长。

---

## 2. 阶段 1：上下文单一权威

### P1-1 新建 `core/context/` 骨架

**改动**

- 新增 `api/internal/core/context/`：
  - `budget.py`：`ContextBudget` + 从模型窗口派生；
  - `ledger.py`：各层实际 token / 动作计数；
  - `orchestrator.py`：`ContextOrchestrator.build_turn()`（先用现有 20 条 + 摘要实现，行为等价）；
  - `token_estimate.py`：从 P0-2 迁入；
- 单元测试覆盖预算、降级顺序、ledger 结构。

**验收**

- 不改任何调用方的情况下，单测证明 `build_turn` 与旧 `build_context` 输出等价。

### P1-2 主链路接入

**改动**

- `assistant_agent_service.py`：`TokenBufferMemory` 替换为 `ContextOrchestrator`；
- `multi_agent_executor` / `single_agent_executor` / `direct_answer_executor` 只消费 `PromptBundle`；
- 删除 `TokenBufferMemory`（不保留别名/兼容分支）。

**验收**

- 全仓 `grep TokenBufferMemory` 仅剩测试或零命中；
- 对话主链路（单代理/多代理/直答/调试）回归通过。

### P1-3 收编 5 处并行裁剪

**改动（逐一改到 orchestrator，删除原实现）**

- `app_debug_service.py:638` / `:297`；
- `assistant_agent_service.py:3609`（辅助 Agent 介绍提示词）；
- `intent_recognition_service.py:72`；
- `direct_answer_executor.py:626`；
- `function_call_agent.py:1309/2195` 的工具压缩改为调用统一策略。

**验收**

- 全仓（排除 orchestrator 与最终安全阀）无新增 `trim_messages` / `compress_*` 调用；
- 用调用方搜索确认没有孤儿函数残留。

### P1-4 Admin `context_budget` 配置

**改动**

- `global_control_config` 新增 section：各层比例、`compact_buffer_tokens`、`microcompact_ratio`、`keep_recent_groups`、`checkpoint_ttl_days`、`prompt_safety_ratio`；
- admin 页面新增表单（复用既有 `GlobalControlConfigView`）；
- 运行时读取点：orchestrator / checkpointer / microcompact。

**验收**

- 改比例后下一轮生效（有缓存 TTL）；非法值回退默认并记 warning。

### P1-5 账本可观测

**改动**

- 迁移：`message.context_ledger JSONB NULL`；
- 每轮写结构化日志 + 落库（可采样）；
- admin 调试面展示最近 N 轮 ledger（只读）。

**验收**

- 能从账本回答「本轮 system/recent/summary/tools 各多少 token、折叠几次、是否压缩」。

---

## 3. 阶段 2：分段摘要与长会话

### P2-1 迁移

**改动**

- 建 `conversation_segment`、`task_session`（P4 使用，先建表）；
- `conversation` 加 `parent_conversation_id` / `root_conversation_id` / `session_kind` / `depth` / `message_seq` / `fact_ledger`；
- 回填：现有 `conversation.summary` → 一条 `seq=1` 的段；`message_seq = COUNT(message)`；
- 删除 `summary` / `distant_summaries` / `last_summarized_message_index`；
- 全仓改读写点（含 `app_debug_service`、`conversation_service` 列表/摘要路径）。

**验收**

- `graph_guard` 单 head；全新库 `alembic upgrade head` 成功；
- 全仓 grep 旧三列零命中。

### P2-2 `SegmentService` 与事实台账

**改动**

- 新增 `api/internal/service/context_segment_service.py`：
  - `close_segment(conversation, summary, facts, end_message_id)`：单事务、幂等（`seq` 唯一）；
  - `list_segments(conversation_id, limit)`；
  - `merge_facts(conversation, new_facts)`：覆盖语义、去重、硬上限；
  - `recent_segment(conversation_id)`；
- 段关闭用行锁/咨询锁，双设备并发只关一次。

**测试**

- 并发关段只产生一条；事实合并覆盖旧值；超上限淘汰最旧低权重项。

### P2-3 增量摘要与失败语义

**改动**

- 摘要输入 = 上一段 summary + 保留段之前的消息批次；不再每轮重写；
- `query_source=compact` 禁止递归压缩；
- PTL 重试：按最旧轮次丢弃，最多 3 次；
- 失败不覆盖、不推进边界。

**验收**

- 1000 轮合成会话摘要调用 ≤ 100 次；
- 摘要失败时段行与 `fact_ledger` 不变。

### P2-4 上下文改读分段 + 召回

**改动**

- `orchestrator.build_turn`：当前段最近 K 条 + 最近段摘要 + 事实台账 + top-M 段摘要；
- 召回优先复用现有向量能力；缺失时关键词 + 时间衰减；
- 降级顺序按设计 §4.3。

**验收**

- 第 500 轮问第 20 轮的事实，能通过台账或第 1 段命中；
- prompt 构建不读取全部段（只读最近 K + top-M）。

### P2-5 触发与手动压缩入口

**改动**

- 触发：`effective - 13_000`、段内 ≥ 60 条、话题切换、模型降档、手动；
- 手动入口：`POST /conversations/<id>/compact`（用户端可隐藏，管理端/调试可用）；
- 前端：压缩完成后在消息流插入一条「上下文已整理」分隔（结构化字段，前端 i18n）。

**验收**

- 长任务第二轮模型请求前触发 `mid_turn` 压缩；streaming 中途不触发；
- 手动压缩后下一轮 prompt 只含边界后内容。

---

## 4. 阶段 3：工具结果生命周期

### P3-1 分档策略

**改动**

- 新增 `ToolResultPolicy`（`core/context/tool_policy.py`）：
  - `<1.5k` 原文；`1.5k–12k` 结构压缩；`>12k` artifact 化；
- 增强 `context_compression`：保留 schema、错误项、首尾样本、统计摘要；压缩失败原样放行。

**验收**

- 三类样例输出分别得到原文/压缩/artifact 引用；压缩失败不阻塞工具。

### P3-2 `read_artifact` 工具

**改动**

- 新增 builtin 工具 `read_artifact`（`.py` + `.yaml` + `providers.yaml` 登记 + 运行时挂载点）；
- 工具描述明确：何时需要回读、分页参数、返回上限；
- 权限：仅允许读取当前会话/任务链路的 artifact（校验 `root_conversation_id`）。

**验收**

- 工具可从对话内被调用；越权读取被拒绝；四件套齐全且挂载点有测试。

### P3-3 旧工具结果折叠

**改动**

- `fold_stale_tool_results()`：每轮模型请求前，保留最近 5 组，更早替换为占位（tool_call_id/工具名/摘要/artifact 句柄）；
- 禁止拆开 `tool_use`/`tool_result`；
- 折叠只改 provider 投影，不改持久化原始结果。

**验收**

- 单轮 30 次工具调用后，prompt token 稳定在预算内；tool pair 完整；原始结果仍可回读。

### P3-4 安全阀与 checkpoint 瘦身

**改动**

- `_bound_prompt_messages` 改为 token 预算（`effective × 0.6`），字符安全阀仅兜底；
- checkpoint state 只存折叠后的消息；
- 增加 checkpoint 体积指标。

**验收**

- 中文 200k 字符场景不再超过 128k 模型窗口；单轮 30 工具的 checkpoint 体积下降 ≥ 50%。

---

## 5. 阶段 4：嵌套任务会话

### P4-1 `task_session` 投影

**改动**

- 表已在 P2-1 建好；本任务补写入：
  - `SubtaskRegistryService.register_plan` → 批量创建 `pending` 行；
  - `mark_running` / `mark_completed` → 更新状态、摘要、tokens/cost；
  - 失败/取消 → 终态；
- 唯一键幂等，resume 不重复建行。

**验收**

- 一轮多代理执行后，`task_session` 行数与 `TaskPlanItem` 一致；
- 重复 resume 不产生重复行。

### P4-2 只读任务详情

**改动**

- `GET /conversations/<root>/tasks` 与 `GET .../tasks/<task_session_id>`；
- inline 详情从 `message_agent_thought` 按 `agent_id` 过滤（进度载荷已有 `agent_id`）；
- 前端：`ChatAgentCard` 增加「展开」，右侧 drawer 只读展示完整过程；i18n 双语。

**验收**

- 不改执行链路即可回看历史子任务；drawer 不产生新会话；移动端二级页面可用。

### P4-3 Detach（提升为子会话）

**改动**

- `POST /conversations/<root>/tasks/<task_session_id>/detach`：幂等创建 child conversation（`session_kind=sub_agent`、`parent/root/parent_message_id`、`depth+1`）；
- 启用稳定 checkpoint `conv:<child_id>`；
- 子会话复用现有 stream 端点；
- 深度上限 2、每轮 detached 上限 3。

**验收**

- 同一任务重复 detach 只建一个子会话；
- 子会话崩溃后可 resume；父会话不受影响。

### P4-4 回报契约与卡片

**改动**

- 子任务结束写 `task_session.result_payload`；父会话卡片收口；
- 父消息最终聚合回答逻辑不变（`_aggregate`）；
- 审批/交互事件始终路由到 root；
- 子会话追加指令的结果以「追加回报」写回父卡片，不新增父 user message。

**验收**

- 父上下文每任务增长 ≤ 300 token；审批卡只在主会话出现；父最终回答与现行为一致。

### P4-5 边界过滤（硬约束）

**改动（逐项 + 测试）**

1. 会话列表：默认排除 `parent_conversation_id IS NOT NULL`；新增 `invoke_from=sub_agent`；
2. 记忆/日记：只认 root，子会话 `memory_eligible=false`；
3. 计费：子会话 usage roll-up 到 root message；
4. 回收站：父删子删，子不进列表；
5. 权限/分享：子会话无分享入口，继承 root；
6. 检索/主动式：子会话 `visibility=internal`，默认不召回；
7. 工作台：artifact 增 `root_conversation_id`，跨 scope 读取校验 link。

**验收**

- 每项都有单测；子会话 0 条进入会话列表、日记、长期记忆、用户检索。

### P4-6 自动提升与移动端

**改动**

- 运行超 60s 或计划预估长任务 → 自动 detach（可 admin 关闭）；
- 移动端任务详情二级页面；
- 与主动式 Agent 的通知边界：子任务完成不单独打扰用户，除非任务被标记为「用户关注」。

**验收**

- 自动 detach 只在长任务发生；每轮不超过 3 个；移动端可返回主会话。

---

## 6. 迁移与数据

- 所有迁移遵循：`down_revision` 指向已跟踪文件、`revision` 全局唯一、单 head（`api/internal/migration/graph_guard.py`）；
- P2-1 是唯一结构性迁移；P0-5 / P1-5 的列与索引各自独立迁移，避免一个巨型迁移；
- 旧数据只做**一次性回填**（summary → 段、message_seq），不做运行时兼容；
- 回滚：每个迁移提供 `downgrade`；开发环境可用备份恢复。生产发布前先在全新库跑 `alembic upgrade head`。

## 7. 接线审查表（新增产物 → 入口）

| 新增产物 | 写路径 | 读路径 / 入口 | 必查 |
|---|---|---|---|
| `conversation_segment` | `SegmentService.close_segment` | `ContextOrchestrator.build_turn` | 事务、幂等、并发锁 |
| `conversation.fact_ledger` | `SegmentService.merge_facts` | orchestrator | 覆盖语义、上限 |
| `conversation.message_seq` | 消息创建统一入口 | 列表/上下文构建 | 无旁路写入 |
| `task_session` | registry 状态回调 | tasks API / 列表过滤 | 幂等、终态 |
| `message.context_ledger` | orchestrator observe | admin 调试面 | 采样、大小上限 |
| `read_artifact` 工具 | 工具实现 + providers 登记 | `assistant_agent_service` 挂载点 | 四件套 + 越权校验 |
| `context_budget` 配置 | admin 表单 | orchestrator / checkpointer / microcompact | 成对交付 |
| `/conversations/<id>/compact` | 路由函数 | `register_routes` + 前端/调试入口 | 权限、审计 |
| `/conversations/<root>/tasks*` | 路由函数 | `register_routes` + 前端 | 归属校验 |
| 保留任务 | Celery `TASK_MODULES` | 定时派发点 | 登记 + 触发 |
| detach | 路由 + `TaskSessionService` | 前端卡片 | 深度/数量上限 |

## 8. 测试与压测

### 8.1 单元 / 集成

- `test_context_budget.py`、`test_context_ledger.py`、`test_segment_service.py`、`test_fact_ledger.py`、`test_tool_result_policy.py`、`test_task_session_service.py`；
- 迁移测试：`test_migration_graph_integrity.py` + 新迁移单测；
- 回归：`test_assistant_agent_service.py`、`test_function_call_and_react_agent.py`、`test_conversation_service.py`、`test_multi_agent_executor.py`。

### 8.2 1000 轮合成压测（P5-1）

- 脚本：模拟 1000 轮 QA（含 20% 带工具、每 50 轮注入一次长事实），mock provider；
- 采集：prompt 构建 p95、prompt token 分布、摘要调用次数、Redis checkpoint 字节、DB 行数；
- 通过线见设计 §8。

### 8.3 真机验收

- 一条真实长会话（≥ 200 轮）跑完，检查：页面加载、滚动、压缩分隔、记忆未污染、计费口径、会话列表；
- 多代理一轮：卡片 → 展开 → 详情 → detach → 返回主会话。

## 9. 提交拆分（中文 commit）

1. `fix(context): 修复摘要截断方向与失败覆盖`
2. `fix(context): checkpoint 增加 TTL 与会话清理`
3. `feat(context): 工具结果 microcompact 前置与阈值策略`
4. `feat(context): 新增 token 估算锚点与预算派生`
5. `feat(context): 引入上下文编排器并收编并行裁剪`
6. `feat(admin): 新增 context_budget 配置板块`
7. `feat(context): 新增会话分段与事实台账`
8. `feat(context): 增量摘要与按压力触发压缩`
9. `feat(context): 工具结果分档折叠与 artifact 回读`
10. `feat(session): 新增 task_session 投影与只读任务详情`
11. `feat(session): 长任务按需提升为子会话`
12. `feat(session): 隔离子会话的列表/记忆/计费/检索边界`
13. `test(context): 1000 轮会话压测与召回验收`
14. `docs: 同步会话上下文架构与文档导航`

每个提交独立可测；阶段之间不交叉提交，避免回滚困难。

## 10. 完成判定与文档同步

全部完成后必须：

- 更新 `docs/prd/architecture-design.md`（新增上下文编排器与任务会话层）；
- 更新 `docs/prd/modules/03-orchestration-infra.md`（任务会话与播报/审批边界）；
- 如记忆写入路径变化，同步 `docs/prd/memory-system/*`；
- 更新 `docs/README.md`：把本计划与设计规格从「在途」改为「已完成并归档」，移入 `docs/archive/superpowers-{plans,specs}/`；
- 运行 `python -m graphify update .`；
- 回复中点名关键入口（如「分段压缩入口：`ContextOrchestrator.compact()`；任务详情：`GET /conversations/<root>/tasks/<id>`」）。

## 11. 风险与回滚

| 风险 | 触发信号 | 回滚 |
|---|---|---|
| 分段摘要质量下降 | 长程召回验收 < 90% | admin 关闭 `context_budget.enabled`（只退化为「近期原文 + 台账」，仍用新表），回滚摘要 prompt |
| artifact 化导致模型不读 | 工具后回答缺失关键内容 | 调低 artifact 阈值 / 关闭 artifact 分档，保留结构压缩 |
| detach 过度 | 子会话数量异常 | 关闭自动 detach；只保留手动 |
| 计费口径错误 | 对账差异 | 关闭子会话写路径，inline 模式继续 |
| 迁移失败 | `alembic upgrade head` 报错 | 迁移前备份；`downgrade` 回滚；全新库重跑验证 |

**回滚原则**：功能开关只能关闭「新行为」，不能关闭「新数据结构」；数据回滚只走迁移，不允许运行时双读。
