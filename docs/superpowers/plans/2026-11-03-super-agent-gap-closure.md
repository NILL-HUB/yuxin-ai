# Super-agent 六块短板补齐实施计划（事件源 / 判断 / 授权 / 工作单元 / 副作用 / 注意力）

- 日期：2026-11-03
- 状态：**已落地（2026-11-03）**；偏差见下方「落地记录」
- 关联调研：[DeepSeek Super-agent 调研与对照评估](../research/2026-11-03-deepseek-super-agent-assessment.md)
- 关联产品文档：[主动式 Agent 生态设计](../prd/proactive-agent-ecosystem.md)
- 目标模块：`api/internal/service/*`、`api/internal/model/*`、`api/internal/task/*`、`api/internal/migration/versions/*`、`api/internal/core/proactive/*`、`api/internal/core/prompts/*`、`ui/src/user/views/space/approvals/*`

## 落地记录（2026-11-03）

| 能力 | 已落地 | 入口 |
|---|---|---|
| 工作单元 | `work_item` / `work_mandate` / `work_item_event` 三表；WorkItemService 状态机、对账、清理；chat_run / schedule_run / task_session / tool_confirmation 全部接线 | `GET/POST /work-items*`；`internal.task.work_item_tasks.*` |
| 授权 | MandateService 策略版本（工具治理 + 五类后果 + 用户工具授权 + 代码红线）与恢复前复核；审批创建即写 Mandate | `ToolConfirmationService._attach_work_item`、`WorkItemService.resume` |
| 副作用 | `effect` 表 + dispatcher（10s）+ 幂等/保序/退避/重启恢复；已接 `deliver`（审批通知）与 `launch`（定时任务派发） | `internal.task.effect_tasks.dispatch_effects` |
| 事件源 | `ProactiveSourceRegistry` 注册 7 类内部事件；调用方统一 `run_source(kind, **kwargs)` | `ProactiveEventService.run_source` |
| 判断 | `ProactiveAssessmentService` + `proactive_assessment` feature + YAML prompt + 异步研判任务；模糊候选先 shadow、accept 后升级 feed，observe 只记 would_accept | `internal.task.proactive_assessment_tasks.assess_proactive_feed` |
| 注意力 | `requires_action` / `attention_rank` 字段与索引；feed 排序按注意力等级；`/proactive-feed/attention-count`；审批页新增「工作项」页签（恢复/取消/时间线） | 审批页 `WorkItemsPanel.vue` |

**明确偏差（不做的部分，避免留下半成品）**：

- Effect 只注册 `deliver` / `launch` 两个有真实调用方的 kind；`reply` / `relay` 未接入，不注册空 kind。
- `ProactiveActionExecutor` 本期不做；`autonomous` 仍统一降级为 `confirm`，不产出 `execute`，因此没有「决策说执行、系统不执行」的死路径。
- `task_session` 只记录工作项，不自动重跑（缺少可序列化 Agent 上下文）；UI 不显示「恢复」按钮。
- 外部事件源（邮件/日历/IM）未接；Source 注册表当前覆盖 7 类内部事件。

**验证**：主动式/工作项/Effect/审批/定时任务等 127 项后端测试通过；缓存相关 25 项测试通过；UI `type-check` 与 i18n parity 通过；`verify_migration_upgrade.py` 真库升级到 `w3c4d5e6f7a8`；真库 smoke 覆盖 WorkItem 状态机、Effect 入队、审批创建 → WorkItem/Mandate/Effect 三件套。

## 0. 一句话目标

不改底座、不换 LangGraph、不引入 DeepSeek Harness；把六块短板收敛到现有架构的**单一权威入口**：`WorkItemService`（工作单元）、`MandateService`（授权快照）、`EffectService`（副作用队列）、`ProactiveSourceRegistry`（事件源）、`ProactiveAssessmentService`（模型研判）、`AttentionPolicy`（注意力预算）。先做「可记录、可恢复、可复核」，再做「可自治执行」。

## 1. 现状判定：轮胎还是补丁

| 短板 | 现状 | 判定 | 处置 |
|---|---|---|---|
| 事件源 | `ProactiveEventService.ingest` 是统一入口，但 7 类事件是硬编码方法 | 轮胎 + 少量补丁 | 抽出 Source kind，保留 ingest 入口，不重建 |
| 判断 | `ProactiveDecisionService` 是单一纯策略，但只有规则、没有模型研判 | 轮胎缺一层 | 在规则之后加 Assessment，不替换规则 |
| 授权 | `ActionReviewService` + `user_tool_grant` + 管理员强制确认是单一策略链；但工具确认有两个创建路径（`FunctionCallAgent` 直接 ORM、`ProactiveActionService` 走 BaseService） | 轮胎 + 补丁 | 先把确认创建收敛到 `ToolConfirmationService`，再加 Mandate 快照，不新建权限系统 |
| 工作单元 | `ChatRunService`（Redis）、`ScheduleTaskRun`、`TaskSession`、`ToolConfirmation` 四套记录 | **补丁组成的轮胎** | 新建持久化 WorkItem 生命周期投影，现有记录作为执行明细；不新建执行器 |
| 副作用 | Celery + 直接调用 + 局部重试，没有统一 outbox | 缺轮胎 | 新建 EffectService，先覆盖编排类副作用（reply/launch/deliver/relay） |
| 注意力 | `ProactiveDeliveryService` 已是单一投递入口，但排序/长度/一次一问散落 | 轮胎 + 补丁 | 在现有 decision/delivery 上加 AttentionPolicy，不新建通道 |

判定依据（实测）：

- `ProactiveEventService` 被 `knowledge_indexing_service`、`recycle_bin_service`、`schedule_execution_service`、`consolidation_tasks` 调用，写入路径集中；但事件源逻辑分散在 7 个 `check_*`/`report_*` 方法。
- `ActionReviewService.review` 被工具确认与主动动作复用，规则链完整；但授权粒度是账号级全局开关。
- `ChatRunService`、`ScheduleTaskRun`、`TaskSession`、`ToolConfirmation` 各自维护状态，没有统一「需要人处理 / 可恢复 / 已结束」视图。

## 2. 目标形态

### 2.1 六个单一权威入口

| 能力 | 单一权威 | 职责边界 |
|---|---|---|
| 工作单元 | `WorkItemService` | 持久化生命周期投影：queued/running/waiting_person/review/blocked/failed/done/cancelled；不执行任务，只记录与编排恢复 |
| 授权 | `MandateService` | 不可变授权快照：scope/strength/policy_version/matched_rules/expires_at；恢复前复核 |
| 副作用 | `EffectService` | 编排类副作用的持久队列：幂等 key、保序、退避、重启恢复；不替代 Celery，Celery 仍是调度器 |
| 事件源 | `ProactiveSourceRegistry` | 进程内注册的 Source kind；不做 npm 式动态加载 |
| 判断 | `ProactiveAssessmentService` | 规则 Gate 之后的模型研判；只处理「模棱两可」的候选，可关闭 |
| 注意力 | `AttentionPolicy` | 统一计算 `requires_action / attention_rank / 消息长度 / 一次一问`；挂在 `ProactiveDecisionService` 与 `ProactiveDeliveryService` 上 |

### 2.2 明确不做什么

- 不把 dsh/Cordis 作为运行时底座，不重写 LangGraph / FunctionCallAgent。
- 不做 npm 任意插件加载；Source 只允许代码内注册。
- 不新建第二套 Agent 执行器；WorkItem 只做生命周期投影与恢复编排。
- 不同步改造所有外部工具调用；Outbox 先覆盖编排类副作用（回复、启动、投递、转发），模型工具调用仍在 Agent 循环内同步执行。
- 不在本期接邮件/日历/IM 等外部事件源；只预留 Source 协议。
- 不把「autonomous execute」直接放开到所有动作；只对注册过的、可逆的、低风险动作开放。

### 2.3 与 2026-11-03 缓存命中率优化的相性

缓存优化已经落地（`feat(agent): 稳定 prompt 前缀并修复缓存命中度量`）：system 只保留稳定内容，记忆/当前时间移到当前用户消息，历史 append-only，工具数组稳定排序，新增 `prefix_fingerprint` 与按模型命中率报表。因此本计划增加一条硬约束：

- **任何新 prompt 段必须是静态 P0/P1 内容**，由 `FunctionCallAgent._long_term_memory_recall_node` 统一组装；禁止在 service/executor 层按轮次追加 system 内容，否则会直接破坏已稳定的前缀。
- **WorkItem / Mandate / Effect 是缓存中性的**：只写 DB/授权/编排，不进入 system prompt；工作项状态、Mandate、最近报告只展示在 UI 或工具结果里。
- **Attention 与缓存同向**：减少主动消息数量与长度、减少无效历史，既降低打扰也降低 token。
- **Assessment 是新增的未缓存 LLM 调用**：事件内容每次不同，无法复用主对话前缀；必须最后做、默认关闭/observe，先看命中率与成本报表再决定是否开启。
- **Source registry 是缓存中性的**：只增加事件入口，不进入 prompt；可以独立推进。
- **验收新增前缀回归**：每个阶段完成后跑 `prefix_fingerprint` 单测；同一会话相邻轮次的 system + tools 指纹不变（预期变更块除外）。

**建议执行顺序（按收益/风险重排）**：

1. P0 + P1：WorkItem + Mandate（可靠性/安全，零缓存成本）
2. P2：Effect outbox（防重复外发/启动，零缓存成本）
3. P4：Attention（降噪/降 token，与缓存同向，改动小）
4. P3.1：Source registry（感知扩展，缓存中性）
5. P3.2：Assessment + ProactiveActionExecutor（新增 LLM 成本，最后做；默认 observe/关闭）

**改造收益重估（缓存优化后）**：

| 改造 | 收益 | 成本/风险 | 缓存相性 | 结论 |
|---|---|---|---|---|
| WorkItem | 长任务可恢复、待人事项统一、执行可审计 | 双写一致性、表增长 | 中性 | **先做**；缓存降低单次成本后，可靠性成为主瓶颈 |
| Mandate | 按工作项授权、恢复前复核、策略变更可解释 | 策略版本计算、旧授权迁移 | 中性 | **先做**；安全收益不随缓存变化 |
| Effect | 防重复外发/重复启动、重启可恢复 | dispatcher、幂等 handler | 中性 | **先做**；与缓存无关，但直接影响信任 |
| Source registry | 感知扩展、事件源可插拔 | 重构 7 处调用方 | 中性 | 次优先；外部源后置 |
| Assessment | 提升模糊事件判断质量 | **新增未缓存 LLM 调用**、延迟/成本 | 负向 | **最后做**；默认 observe/关闭，先看报表 |
| Attention | 降噪、降 token、提升响应率 | UI/排序改动 | 正向 | **提前做**；与缓存同向，收益叠加 |

**一句话重估**：缓存优化把「单次模型调用成本」降下来了，改造的重心应从「省 token」转向「可靠性、授权边界、注意力质量」；Assessment 这类新增未缓存调用的项不应抢跑，WorkItem/Mandate/Effect/Attention 才是当前性价比最高的组合。

## 3. 分阶段总览

| 阶段 | 主题 | 目标 | 预估 |
|---|---|---|---|
| P0 | 基础设施 | 表、模型、服务骨架，不改行为 | 2–3 天 |
| P1 | 工作单元 + 授权 | WorkItem 投影 + Mandate 快照 + 四类现有记录接线 | 5–7 天 |
| P2 | 副作用 | Effect 队列 + 编排类副作用接入 + 幂等/保序/恢复 | 4–6 天 |
| P3 | 事件源 + 判断 | Source registry + Assessment + observe 模式 + 首个 ProactiveActionExecutor | 5–7 天 |
| P4 | 注意力 | 排序、长度、一次一问、统计、审批页 UI | 3–4 天 |
| P5 | 验收与收尾 | 端到端、chaos、接线审计、文档同步、graphify | 2–3 天 |

硬约束（每个阶段都必须满足）：

- 新增表/列/路由/任务必须同时有写路径、读路径、入口；按 §9 接线表自检。
- 新增配置一律走 `global_control_config` 或 `public_ai_feature_config`，不新增业务 env。
- 新增 prompt 一律走 `api/internal/core/prompts/*.yaml` + `index.yaml`，不硬编码在 `.py`。
- 离线开发模式：旧数据一次性迁移/回填，运行时不留兼容分支；不重置整库。
- 每个阶段独立提交，中文 commit，按 `feat(scope): ...` / `fix(scope): ...` / `docs: ...`。

---

## 4. 阶段 P0：基础设施与迁移

### P0-1 数据模型

新增表：

**`work_item`（工作单元生命周期投影）**

| 字段 | 类型 | 说明 |
|---|---|---|
| `id` | UUID PK | |
| `owner_account_id` | UUID FK account | 归属账号 |
| `kind` | String(32) | `chat_run` / `schedule_run` / `task_session` / `tool_confirmation` / `proactive_action` |
| `ref_id` | String(64) | 对应执行记录 id；唯一约束 `(kind, ref_id)` |
| `parent_work_item_id` | UUID nullable | 子任务/审批归属 |
| `conversation_id` / `message_id` | UUID nullable | 会话定位 |
| `title` | String(255) | 用户可见标题 |
| `summary` | Text | 最近一次进展/结果 |
| `state` | String(32) | 见 §5.1 状态机 |
| `state_reason` | Text | 为什么处于该状态 |
| `mandate_id` | UUID nullable | 对应 `work_mandate` |
| `assignment` | JSONB | `{executor_kind, executor_id, desktop_device_id, run_id}` |
| `last_report` | JSONB | `{kind: progress/waiting/ready/blocked/failed/dropped, summary, at}` |
| `resume` | JSONB | `{kind, token, payload}`；只存恢复所需最小信息，不存敏感原文 |
| `priority` | String(16) | `high/normal/low` |
| `expires_at` | DateTime nullable | 工作项 TTL |
| `ended_at` | DateTime nullable | |
| `created_at` / `updated_at` | DateTime | |

索引：`(owner_account_id, state, updated_at)`、`(kind, ref_id)` 唯一、`(owner_account_id, state, priority, updated_at)`。

**`work_mandate`（不可变授权快照）**

| 字段 | 类型 | 说明 |
|---|---|---|
| `id` | UUID PK | |
| `work_item_id` | UUID FK work_item unique | 一个工作项一份 Mandate |
| `owner_account_id` | UUID FK account | |
| `strength` | String(16) | `explicit` / `inferred` |
| `scope` | String(32) | `task` / `conversation` / `tool` |
| `policy_version` | String(64) | 授权策略版本（哈希） |
| `matched_rules` | JSONB | 命中的规则/后果/工具名 |
| `consequence` | String(32) | 五类后果之一 |
| `tool_name` | String(128) | 可空 |
| `expires_at` | DateTime nullable | |
| `revoked_at` | DateTime nullable | |
| `revoke_reason` | Text | |
| `created_at` | DateTime | |

**`work_item_event`（追加式状态日志）**

`id`、`work_item_id`、`event_type`、`from_state`、`to_state`、`reason`、`actor_type`（`user`/`agent`/`system`）、`payload` JSONB、`created_at`。只追加，不更新。

**`effect`（编排类副作用队列）**

| 字段 | 类型 | 说明 |
|---|---|---|
| `id` | UUID PK | |
| `kind` | String(64) | `reply` / `launch` / `deliver` / `relay` |
| `dedupe_key` | String(255) | 幂等键；唯一约束 `(kind, dedupe_key)` |
| `payload` | JSONB | 执行参数 |
| `status` | String(16) | `pending` / `running` / `succeeded` / `failed` / `dropped` |
| `attempts` | Integer | |
| `max_attempts` | Integer | 默认 5 |
| `due_at` | DateTime | 下次可执行时间 |
| `order_key` | String(128) | 同 key 保序（如 `work_item:<id>:<conversation>`） |
| `last_error` | Text | |
| `created_at` / `updated_at` / `completed_at` | DateTime | |

索引：`(status, due_at)`、`(order_key, created_at)`。

**现有表增量列（P0）**

- `schedule_task_run.work_item_id` UUID nullable，索引。
- `task_session.work_item_id` UUID nullable，索引。
- `tool_confirmation.work_item_id` UUID nullable，索引。
- `proactive_feed.work_item_id` UUID nullable（confirm 类动态挂到工作项时使用）。

> `proactive_feed.requires_action` / `attention_rank` 放到 P4 的 `w3` 迁移，避免 P0 提前引入未消费字段。

### P0-2 模型与服务骨架

新增：

- `api/internal/model/work_item.py`（`WorkItem`、`WorkMandate`、`WorkItemEvent`）
- `api/internal/model/effect.py`（`Effect`）
- `api/internal/service/work_item_service.py`（纯状态机 + CRUD；P1 再接线）
- `api/internal/service/mandate_service.py`（P1 实现策略版本与复核）
- `api/internal/service/effect_service.py`（P2 实现 dispatcher）

> Source / Attention / Assessment prompt 与 feature key 分别留到 P3/P4 再创建，避免未消费代码和「配了不生效」进入主干。

### P0-3 迁移

- 新迁移 `w1..._work_item_foundation.py`：建 `work_item` / `work_mandate` / `work_item_event`，加现有表列与索引。
- 新迁移 `w2..._effect_outbox.py`：建 `effect`。
- `down_revision` 链：`w1` 指向当前 head `f7e8d9c0b1a2`，`w2` 指向 `w1`。
- 一次性回填（只回填未结束记录，不碰历史完成记录）：
  - `tool_confirmation` 中 `status='pending'` → `tool_confirmation` 工作项，状态 `waiting_person`。
  - `schedule_task_run` 中 `status='running'` → `schedule_run` 工作项，状态 `running`。
  - `task_session` 中 `status IN ('pending','running')` → `task_session` 工作项，状态 `queued`/`running`。
  - Redis 中的 chat run 无法在 SQL 迁移中回填；由 P1 的 `ChatRunService` 写入路径补建，不回填历史。
- 回填写成迁移内的一次性 SQL/服务调用，不在业务运行时写兼容分支。

### P0-4 测试

- `api/test/internal/service/test_work_item_state_machine.py`：合法/非法转移、终态不可逆、`needs_person` 计算。
- `api/test/internal/service/test_effect_service.py`：幂等 key、同 key 替换、保序、退避、最大次数。
- `api/test/internal/migration/test_migration_graph_integrity.py`：跑既有守卫，确认单 head。
- `api/scripts/verify_migration_upgrade.py`：真库升级验证。

**P0 验收**：迁移在全新库与现有库都能升级到单 head；服务单测全绿；不改变任何现有 API 行为。

---

## 5. 阶段 P1：工作单元 + 授权

### 5.1 WorkItem 状态机

| 状态 | 含义 | 进入条件 | 离开 |
|---|---|---|---|
| `queued` | 已创建未执行 | 新工作项 / 重试排队 | `running` / `cancelled` |
| `running` | 执行中 | 执行器已启动 | `waiting_person` / `review` / `blocked` / `failed` / `done` / `cancelled` |
| `waiting_person` | 等人确认/回答 | 审批待确认、需要用户输入 | `running`（确认/回答）/ `cancelled` |
| `review` | 等用户验收 | 执行器报告 ready | `done` / `running`（要求修改） |
| `blocked` | 受阻 | 执行器报告 blocked / 授权失效 / 设备离线 | `running`（恢复）/ `cancelled` |
| `failed` | 失败 | 执行器报告 failed / 不可重试错误 | `running`（重试）/ `cancelled` |
| `done` | 完成 | 结果已交付 | 终态 |
| `cancelled` | 取消/停止/过期 | 用户停止、审批过期、工作项 TTL | 终态 |

`needs_person = state in {waiting_person, review, blocked, failed}`；`resumable = state in {blocked, failed, waiting_person}` 且 `resume` 非空。

### 5.2 先收敛确认创建路径（P1-0）

现状有两个绕过 `ToolConfirmationService.create_confirmation` 的创建路径：

- `FunctionCallAgent._create_tool_confirmation` 直接 `ToolConfirmation(...)` + `session.add`；
- `ProactiveActionService.prepare_schedule_reenable/retry` 直接 `self.create(ToolConfirmation, ...)`。

这会导致 WorkItem/Mandate 只能覆盖一部分审批。P1 第一步必须收敛：

- 扩展 `ToolConfirmationService.create_confirmation` 签名，接收 `review_decision`、`source`（`agent` / `proactive` / `system`）、`resume_context`、`work_item_id`；
- `FunctionCallAgent._create_tool_confirmation` 改为调用该入口，不再直接 ORM；
- `ProactiveActionService.prepare_*` 改为调用该入口；
- 删除直接 `ToolConfirmation(...)` / `self.create(ToolConfirmation, ...)` 的创建代码；
- 测试断言三个调用路径（Agent 工具确认 / 主动动作 / 系统确认）都产生 WorkItem 与 Mandate。

### 5.3 四类现有记录的接线

| 现有记录 | 创建入口 | 状态映射 | 恢复入口 |
|---|---|---|---|
| `ChatRunService`（Redis） | `schedule_assistant_routes._create_chat_run` | queued→queued；running→running；completed→done；failed→failed；cancelled/force_closed→cancelled | `POST /assistant-agent/chat/runs/<id>/resume`（已有）；WorkItem 记录 `resume={kind:"chat_run", token}` |
| `ScheduleTaskRun` | `ScheduleExecutionService._create_run` | running→running；success→done；failed→failed | `ProactiveActionService.prepare_schedule_retry` / 定时任务页手动重试 |
| `TaskSession` | `TaskSessionService.register_plan` | pending→queued；running→running；completed→done；failed→failed | 本期只记录，不自动重跑（缺少可序列化 Agent 上下文）；`resume` 留空，UI 显示「查看详情」 |
| `ToolConfirmation` | `ToolConfirmationService.create_confirmation` | pending→waiting_person；confirmed→running（有父工作项/Agent 续跑）或 done（独立预执行动作）；cancelled/expired→cancelled | `confirm` / `cancel`（已有） |

接线细节：

- `TaskSession` 没有 `account_id`，创建 WorkItem 时经 `root_conversation_id` 查询 `conversation.account_id`；不允许把账号写成空值。
- `chat_run` 恢复优先读 `ChatRunService` 的 Redis 状态；Redis 状态已过期时，`GET /work-items/<id>` 的 `resume.token` 作为持久化兜底（这是耐久性兜底，不是旧数据兼容分支）。
- `tool_confirmation` 的 WorkItem 由 `create_confirmation` 创建；`ProactiveActionService.prepare_*` 也走同一入口，不重复建工作项。

实现要求：

- 状态转移只允许通过 `WorkItemService.transition(work_item_id, to_state, reason, report=None, actor_type=...)`，禁止各调用点直接 UPDATE `work_item.state`。
- 同一次业务写入与 WorkItem 转移放在同一事务（或同一 `auto_commit` 块），避免双写不一致。
- 增加一个每日/每小时的 `reconcile_work_items` Celery 任务：扫描底层记录状态与 WorkItem 状态不一致的项，修正并记录 `work_item_event`；只做修正，不执行任务。
- 增加 `cleanup_work_items` Celery 任务：终态 `done/cancelled` 保留 30 天（`global_control_config.work_item_retention_days`），`work_item_event` 同步清理；活跃/待人工作项永不删除。
- `work_item_event` 只追加；状态转移、恢复、授权复核、停止都写一条。

### 5.4 MandateService

**创建时机**

- `tool_confirmation` 创建时：若属于某个 WorkItem，则创建 Mandate，`scope="task"`、`strength=explicit`（用户直接发起）或 `inferred`（主动建议）、`matched_rules=ActionReviewDecision.rule_hits`、`consequence`、`tool_name`、`expires_at` 与确认记录一致。
- `proactive_action` 创建时：`strength=inferred`，`matched_rules` 记录触发的主动事件 kind/source_id。
- `chat_run` / `schedule_run` 本身不创建 Mandate（它们不是授权动作）；当它们触发工具确认时，再创建。

**策略版本**

`MandateService.current_policy_version(account_id)` 返回 SHA-256 前 16 位，输入为：

- `ACTION_POLICY_SCHEMA_VERSION` 常量（代码内红线变更时手动 +1）；
- `tool_governance_policy` 启用行的 `(tool_id, enabled, require_confirmation, risk_level, updated_at)` 排序；
- `account_setting` 的五类 `grant_*` 值；
- `user_tool_grant` 该账号的 `(tool_name, consequence, updated_at)` 排序；
- `ToolPolicy` 静态红线列表的版本常量。

不新增版本表；按账号缓存 60 秒（进程内 LRU 即可），写路径不主动失效，靠 TTL 与恢复前复核兜底。

**复核**

`MandateService.revalidate(mandate) -> MandateCheck`：

- `expired` → 拒绝，工作项转 `waiting_person`，理由「授权已过期，请重新确认」。
- `policy_version` 变化 → 拒绝，工作项转 `waiting_person`，理由「授权策略已变更，请重新确认」；不自动撤销历史 Mandate。
- `revoked_at` 非空 → 拒绝。
- 通过 → 允许恢复。

复核在 `WorkItemService.resume` 与 `ProactiveActionService.execute` 前调用；失败时不执行，不静默降级。`ToolConfirmationService.confirm` 是授权产生动作本身，不做复核。

### 5.5 API

- `GET /work-items?state=needs_person&page=&page_size=`：当前账号需要人处理的工作项。
- `GET /work-items/<id>`：详情（状态、Mandate、最近报告、恢复能力）。
- `POST /work-items/<id>/resume`：按 `resume.kind` 分发；chat_run 调已有 resume 路由逻辑，schedule_run 调 `ProactiveActionService`，其余返回 409 并说明不可恢复。
- `POST /work-items/<id>/cancel`：停止/取消，写 `work_item_event`。
- 路由注册在 `register_routes`，权限走当前账号归属校验；复用现有用户鉴权，不新增权限点。

### 5.6 测试

- 状态机矩阵：8 状态 × 合法/非法转移。
- 四类记录接线：创建/终态/异常/重启后状态一致。
- Mandate：策略版本变化、过期、撤销、复核通过/拒绝。
- 并发：同一工作项重复 resume 只执行一次（`resume` 幂等键）。
- 回填：迁移后 pending 审批与 running run 都能查到工作项。

**P1 验收**：所有新长任务与待审批项都有 WorkItem；`GET /work-items?state=needs_person` 能覆盖审批中心现有「待处理」；策略变更后恢复会停在「请重新确认」，不会带旧授权继续执行。

---

## 6. 阶段 P2：副作用 Outbox

### 6.1 范围

只覆盖**编排类副作用**，不覆盖 Agent 循环内的同步工具调用：

| kind | 典型场景 | 幂等键 |
|---|---|---|
| `reply` | WS/站内通知、短信、推送、IM 回复、邮件通知 | `work_item:<id>:<channel>:<content_hash>` |
| `launch` | 启动 chat run、schedule run、proactive action | `work_item:<id>:<action>:<attempt_scope>` |
| `deliver` | 投递待审批/待回答提醒 | `work_item:<id>:<delivery_level>:<date>` |
| `relay` | 内部事件转发（如审批决议、任务终态） | `event:<event_id>:<consumer>` |

### 6.2 EffectService

- `enqueue(kind, dedupe_key, payload, *, order_key="", due_at=None, max_attempts=5)`：事务内写入 `effect`；同 `(kind, dedupe_key)` 已存在且未终态时替换 payload，不重复入队。
- `dispatch_due(limit=50)`：`SELECT ... WHERE status='pending' AND due_at<=now() ORDER BY order_key, created_at FOR UPDATE SKIP LOCKED`；逐条执行已注册 handler。
- `register_handler(kind, handler)`：handler 返回 `succeeded` / `retry` / `dropped`；异常按 `retry` 处理。
- 退避：1s → 2s → 4s → … 上限 300s；`max_attempts` 后 `failed`，写 `last_error`，不再自动重试。
- 保序：同一 `order_key` 上一条未成功时，后一条不执行（`dropped` 视为已结束）；不同 `order_key` 可并行。
- 重启恢复：dispatcher 启动时把 `running` 超过 10 分钟的项重置为 `pending`（可能重复执行，因此 handler 必须幂等）。
- 保留：终态 `succeeded/failed/dropped` 保留 30 天（`global_control_config.effect_retention_days`），由 dispatcher 顺带清理，避免队列表无限增长。
- 可观测：`effect` 按 kind/status 统计；接入 admin 只读面板或复用现有健康检查。

### 6.3 Celery

- 新增 `api/internal/task/effect_tasks.py`：`dispatch_effects`，每 5 秒/10 秒由 beat 触发（按现有 `beat_schedule` 追加）。
- `TASK_MODULES` 登记 + 显式 import；派发点只有 beat，不需要业务 `delay()`。
- dispatcher 处理上限与并发从 `global_control_config` 读取（新增 `effect_dispatch` section），不新增 env。

### 6.4 接入点

优先接三类高风险/高重复场景：

1. `ProactiveDeliveryService._deliver_ws` → `reply` effect（站内提醒）；WS 失败可重试，不阻塞业务；投递结果由 handler 回写 `payload.delivery`，publish 返回 `queued` 而不是 `sent`。
2. `schedule_execution_service._finish_run` 的 `_push_notification`（推送/短信）→ `reply` effect；`_publish_feed` 仍直接落库（数据库写入不进 outbox）。
3. `ProactiveActionService.execute` 的 `schedule_task_execute.delay` → `launch` effect；确认后只派发一次。
4. `ApprovalResumeService.maybe_resume` → `launch` effect；防止重复续跑。

不同步改造所有工具调用；后续若要把「对外发送/发布/支付」也纳入，按同一 `EffectService` 增 kind，不新建第二套队列。

### 6.5 测试

- 幂等：同 key 入队两次只一条；重试不重复发送（handler 计数）。
- 保序：同 order_key 三条，前一条失败时后两条等待；前一条 dropped 后继续。
- 退避：attempts/due_at 按预期增长；max_attempts 后 failed。
- 重启：模拟 dispatcher 崩溃，running 重置后继续；handler 幂等断言只执行一次实际外发。
- 集成：确认审批 → launch effect → 任务只启动一次；WS 断线重连 → reply effect 不重复。

**P2 验收**：在「kill worker mid-send + 重启」的 chaos 用例中，同一 `dedupe_key` 的实际外发次数 ≤ 1；所有 effect 有终态与错误原因。

---

## 7. 阶段 P3：事件源 + 判断

### 7.1 Source registry

新增 `api/internal/core/proactive/source.py`：

- `ProactiveSourceKind` Protocol：`kind`、`default_priority`、`build_event(payload, account_id) -> ProactiveEvent`；拉取型额外实现 `collect(account_id, cursor) -> (events, next_cursor)`。
- `ProactiveSourceRegistry`：`register(kind, source)`、`get(kind)`、`kinds()`；只允许代码内注册，启动时断言 kind 唯一。
- 保留 `ProactiveEventService.ingest` 作为唯一 ingress；新增 `ingest_from(kind, payload, account_id)` 做 normalize + ingest。

把现有 7 类事件迁为 source：

| source kind | 现有方法 | 类型 | 稳定 source_id |
|---|---|---|---|
| `quota` | `check_quota_low` | pull | `quota:<account>:<period>` |
| `device_offline` | `report_device_offline` | push | `device:<device_id>:<date>` |
| `goal_stalled` | `check_stalled_goals` | pull | `goal:<goal_id>:<stalled_at>` |
| `membership_expiry` | `check_membership_expiring` | pull | `membership:<account>:<expiry_date>` |
| `storage_quota` | `check_storage_quota` | pull | `storage:<account>:<date>` |
| `recycle_purged` | `report_recycle_auto_purged` | push | `recycle:<item_id>` |
| `document_index_failed` | `report_document_index_failed` | push | `document:<document_id>` |
| `schedule_failure` | `schedule_execution_service._publish_failure_streak` | push | `schedule:<task_id>:<consecutive>` |

实施要求：

- 调用方改为 `ProactiveEventService.ingest_from(kind, payload, account_id)`；旧 `check_*`/`report_*` 方法在同一提交内删除，不保留委托包装。
- pull 型 source 由现有 Celery 定时任务调用（复用 `consolidation_tasks` / 新增 `proactive_source_tasks`）；本期不接外部事件源，不建 cursor 表。
- 去重继续用 `proactive_feed` 的 `(owner_account_id, source_type, source_id)` 唯一约束；source_id 必须稳定，禁止用随机 UUID。
- 唤醒预算仍在 `ProactiveEventService._consume_wake_budget`，不下放到 source。

### 7.2 ProactiveAssessmentService

新增 `api/internal/service/proactive_assessment_service.py`，并同时登记：

- `api/internal/core/prompts/proactive/assessment.yaml` + `index.yaml`（`PromptSyncService` 同步到 `prompt_template`，admin 可编辑）；
- `PublicAIFeatureService._BUILTIN_FEATURES` 增加 `proactive_assessment`（`feature_category="chat"`、`fallback_tier="1"`、`billable=False`），与读取点同批交付，避免「配了不生效」。

服务接口：

- `assess(event, *, level, context) -> Assessment`：调用 `LanguageModelService.get_feature_model("proactive_assessment")`，结构化输出 `{action: accept|ignore|unavailable, confidence: float, reason_code: str, user_value: str}`。
- 输入：事件 kind/title/summary/reason、用户档位、近 30 天同类事件接受/忽略统计、当前静默时段；不注入完整对话历史。
- 输出写回 `proactive_feed.payload.assessment`，并保留 `provisional_decision` 便于对比。
- 失败/未绑定：不执行 `accept`，降级为规则决策；记录 `assessment_error`，不阻塞事件源。

**异步化**：

- `ProactiveDecisionService.decide` 增加 `needs_assessment: bool` 与 `provisional_action`。
- `ProactiveEventService.ingest` 在需要研判时先以 `shadow` 状态落库（`payload.assessment_status="pending"`），再派发 `proactive_assessment_task`。
- 新增 `api/internal/task/proactive_assessment_tasks.py`：按 feed item id 加载、研判、更新 action/delivery；重复派发以 `assessment_status` 防重。
- `TASK_MODULES` 登记 + 派发点（`ingest` 内 `delay()`）；不新增 beat 项。

**observe 模式**：

- `results_only` / 未达 `opportunities` 档位时，即使 Assessment 返回 `accept`，只写 `payload.would_accept=true`，不投递到 L2/L3。
- `autonomous` 档位只有 `action=execute` 且动作在 `ProactiveActionExecutor` 注册表中才执行；否则降级为 `confirm`。

### 7.3 ProactiveActionExecutor（闭合 autonomous execute 断链）

新增 `api/internal/service/proactive_action_executor.py`：

- 注册表：`action_type -> handler`；首批只注册 `schedule_reenable` / `schedule_retry`（复用 `ProactiveActionService`）。
- 准入：`risk=safe`、`reversible=true`、`requires_action=false` 才允许 `execute`；其余一律 `confirm`。
- 执行：通过 `EffectService.enqueue("launch", ...)` 派发，结果写回 `proactive_feed.payload.action_result` 与 WorkItem。
- 未注册动作：`execute` 决策（P3 随执行器引入）降级为 `confirm`，不再出现「决策说执行、系统不执行」的静默断链。

### 7.4 测试

- Source registry：kind 唯一、normalize、稳定 source_id、重复事件只一条。
- Assessment：mock LLM 的 accept/ignore/unavailable；observe 模式只记录不投递；模型失败降级；重复任务只研判一次。
- ActionExecutor：注册动作执行一次；未注册动作降级 confirm；执行失败写回原因。
- 矩阵：8 类 source × 3 档位 × 3 种 assessment 输出 × observe/auto。

**P3 验收**：新增事件源只需新增一个 source 类并注册，不再改 `ProactiveEventService`；`autonomous` 档位下已注册动作能真正执行并留下结果，未注册动作明确降级为确认。

---

## 8. 阶段 P4：注意力

### 8.1 排序与分级

- P4 迁移 `w3c4d5e6f7a8_proactive_attention` 增加：
  - `proactive_feed.requires_action` Boolean not null default false；
  - `proactive_feed.attention_rank` SmallInteger not null default 0；
  - 索引 `(owner_account_id, status, requires_action, created_at)`、`(owner_account_id, attention_rank, created_at)`。
- `requires_action` 与 `attention_rank` 在 publish 时写入；Assessment 异步更新 action 时必须同步重算 `attention_rank`：
  - `attention_rank=3`：`decision=confirm/execute` 或 `requires_action=true`；
  - `2`：L2/L3 投递；
  - `1`：普通 feed；
  - `0`：shadow。
- `ProactiveFeedService.list_items` 默认排序改为 `attention_rank DESC, priority DESC, created_at DESC`；新增 `scope=attention`（只返回 `requires_action=true`）。
- `unread_count` 保持只统计用户可见 unread；新增 `attention_count` 供侧栏/审批页使用。

### 8.2 消息策略

新增 `api/internal/core/proactive/attention.py`：

- `build_attention_copy(item, level) -> AttentionCopy`：标题 ≤ 40 字、摘要 ≤ 200 字、只保留一个行动项、附「为什么现在找你」的 reason 一行。
- L2/L3 只发 `build_attention_copy` 的短文案；完整内容留在动态流详情。
- 不在服务端做「问号计数」等脆弱规则；一次一问写进 prompt 与结构化输出约束。

### 8.3 Prompt

- 在 `api/internal/core/prompts/system_prompts.yaml` 新增 key `agent_communication_policy`（走 `SystemPromptLibraryService` 同步，admin 可编辑；不硬编码）：
  - 只在「人必须行动」或「有可用结果」时说话；
  - 一次只问一个具体问题；
  - 主动消息默认一句、上限 100 字；
  - 不靠追加解释消息弥补噪音。
- 注入点：作为**静态 P0 段**放进 `agent_system_prompt_template`，或作为首页助手 `preset_prompt` 的静态 P1 段；无论哪种，都由 `FunctionCallAgent._long_term_memory_recall_node` 统一组装。**禁止在 `AssistantAgentService` / executor 层再追加 system 内容**（会破坏 2026-11-03 已稳定的缓存前缀）。
- 新增 `api/test/internal/core/prompts/test_communication_policy.py`：断言首页助手 prompt 含该段；并跑 `test_prefix_fingerprint.py`，确认同一会话相邻轮次指纹不变。

### 8.4 UI

- 审批页「小钰需要你决定」按 `attention_rank` 排序；普通动态折叠到「今天替你做了什么」。
- 侧栏未读角标区分「待你处理」与「新动态」两个计数（如成本过高，先只加 `attention_count`）。
- 工作项详情抽屉：状态、Mandate、最近报告、恢复/取消按钮；不可恢复时说明原因。
- 所有文案走 i18n，zh-CN / en-US 同步；运行 parity 测试。

### 8.5 测试

- 排序：attention_rank 3/2/1/0 顺序正确；同 rank 按 priority/时间。
- 文案：长度上限、单行动项、reason 必填；超长内容进详情不进推送。
- UI：审批页只列待人项；工作项抽屉恢复/取消。
- i18n：新增文案在 zh-CN / en-US 同步，运行 `npx vitest run src/i18n/__tests__/parity.spec.ts`。

**P4 验收**：审批页首屏只出现需要人处理的事项；L2/L3 文案不超过上限；用户能在工作项抽屉看到「为什么找我 / 我能做什么 / 恢复或取消」。

---

## 9. 接线表（逐项点名入口）

| 新符号 | 写入路径 | 读取路径 | 触发入口 | 测试 |
|---|---|---|---|---|
| `WorkItemService` | 四类记录创建/终态 | `GET /work-items`、审批页、工作项抽屉 | 用户发起/定时/审批/主动 | 状态机 + 集成 |
| `WorkMandate` | 审批/主动动作创建 | `GET /work-items/<id>`、恢复前复核 | 审批确认/恢复 | 授权矩阵 |
| `WorkItemEvent` | 每次状态转移 | 工作项详情时间线 | 同上 | 追加式断言 |
| `EffectService` | 编排副作用入队 | dispatcher、admin 统计 | 审批/推送/派发 | 幂等/保序/chaos |
| `ProactiveSourceRegistry` | 启动注册 | `ingest_from` | 7 类事件调用方 | source 矩阵 |
| `ProactiveAssessmentService` | assessment task | feed payload | `ingest` 派发 | mock LLM 矩阵 |
| `ProactiveActionExecutor` | execute 结果 | feed/WorkItem | autonomous 决策 | 注册/降级 |
| `AttentionPolicy` | publish/推送 | 审批页/侧栏 | 主动动态 | 排序/文案 |

## 10. 数据库迁移与回填

| 迁移 | 内容 | down_revision |
|---|---|---|
| `w1a2b3c4d5e6_work_item_foundation` | `work_item` / `work_mandate` / `work_item_event` + 现有表列 | `f7e8d9c0b1a2`（当前 head） |
| `w2b3c4d5e6f7_effect_outbox` | `effect` 表 | `w1a2b3c4d5e6` |
| `w3c4d5e6f7a8_proactive_attention` | `requires_action` / `attention_rank` / 索引 | `w2b3c4d5e6f7` |

> revision id 已实测未被占用；落地时以 `graph_guard` 的单 head 校验为准。

要求：

- revision id 全局唯一；提交前跑 `api/test/internal/migration/test_migration_graph_integrity.py` 和 `api/scripts/verify_migration_upgrade.py`。
- 回填只处理未结束记录；历史完成记录不迁移，不写运行时兼容分支。
- 回填分批（每批 500），避免长事务锁表。
- 迁移后单 head，不得多分支。

## 11. 测试矩阵

| 维度 | 组合 |
|---|---|
| WorkItem 状态 | 8 状态 × 合法/非法转移 × 终态不可逆 |
| 四类记录 | chat_run / schedule_run / task_session / tool_confirmation × 创建/成功/失败/取消/重启 |
| Mandate | 显式/推断 × task/conversation/tool × 过期/策略变更/撤销 |
| Effect | reply/launch/deliver/relay × 幂等/保序/退避/最大次数/重启 |
| Source | 8 类 source × 重复事件/缺字段/预算耗尽 |
| Assessment | accept/ignore/unavailable × observe/auto × 模型失败 |
| ActionExecutor | 已注册/未注册 × safe/高风险 × 成功/失败 |
| Attention | rank 3/2/1/0 × 排序/长度/单行动项 |
| 端到端 | 长任务→WorkItem→审批→Mandate→恢复；主动事件→Assessment→Action→Effect |

## 12. 风险与回滚

| 风险 | 影响 | 缓解 |
|---|---|---|
| WorkItem 与底层状态双写不一致 | 工作项状态失真 | 单一 `transition` 入口 + 每小时 reconciler + `work_item_event` 审计 |
| Mandate 策略版本哈希开销 | 审批/恢复变慢 | 按账号 60s 缓存；只在创建/恢复时计算 |
| Assessment 成本/延迟 | 主动事件变慢/变贵 | 只研判模棱两可候选；异步 task；feature 可关闭；失败降级规则 |
| Effect 重复执行 | 重复发送/重复启动 | dedupe_key + handler 幂等 + chaos 测试 |
| Source 重构破坏调用方 | 主动事件丢失 | 同一提交改完所有调用方并删旧方法；source 矩阵测试 |
| 迁移回填锁表 | 升级变慢 | 分批 + 只回填未结束记录 |
| UI 改动范围扩大 | 交付延期 | 后端先交付；UI 只做排序/抽屉，不重做审批中心 |

回滚策略：

- 每个阶段独立提交，可按阶段 revert。
- 新表/新列可保留但停用；`work_item` 不参与执行时，现有链路不受影响。
- `effect` dispatcher 可通过 `global_control_config.effect_dispatch.enabled=false` 停用，业务回退到直接调用（仅在回滚期临时使用，需标 `PATCH(effect): 回滚期临时直调，收编回 EffectService`）。
- Assessment 可通过 `public_ai_feature_config` 关闭，自动回退规则决策。

## 13. 不在本期范围

- 外部事件源（邮件/日历/IM/Webhook）的实际接入。
- 跨 Source 的 Thread / Correlation 模型。
- 把 Agent 循环内所有工具调用改成异步 Outbox。
- 全量重写 ChatRunService / TaskSession / ScheduleTaskRun。
- 自动合并、PR 工作流、dsh 执行器接入。
- 工单级独立目录/workspace（复用现有沙箱与本机工作区；后续单列）。

## 14. 提交拆分建议

1. `feat(work-item): 新增工作项/授权快照/事件日志表与状态机`（P0 + P1 骨架）
2. `feat(work-item): 接线对话运行/定时运行/任务会话/审批`
3. `feat(mandate): 授权策略版本与恢复前复核`
4. `feat(effect): 编排类副作用持久队列与 dispatcher`
5. `feat(proactive): 事件源注册表与 7 类内部事件迁移`
6. `feat(proactive): 模型研判、observe 模式与动作执行器`
7. `feat(proactive): 注意力排序/文案与审批页工作项入口`
8. `docs: 同步主动式架构、路线图与调研结论`

每个提交必须带对应测试；迁移提交单独提交，先跑迁移图守卫。

## 15. 审核点（请重点确认）

1. **WorkItem 的定位**：接受「持久化生命周期投影 + 现有执行器不变」，还是要求直接替换 ChatRun/TaskSession 的状态？
2. **Outbox 范围**：先覆盖编排类副作用（reply/launch/deliver/relay），暂不覆盖 Agent 工具调用，是否同意？
3. **自治边界**：`autonomous execute` 首批只开放 `schedule_reenable` / `schedule_retry`，其余降级为 confirm，是否同意？
4. **TaskSession 恢复**：本期只记录不自动重跑（缺少可序列化 Agent 上下文），是否接受？
5. **外部事件源**：本期只留协议、不接邮件/日历/IM，是否接受？
