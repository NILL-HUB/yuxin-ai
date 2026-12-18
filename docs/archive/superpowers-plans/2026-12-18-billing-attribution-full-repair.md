# 计费归因与断链全量修复实施计划（2026-12-18）

> 实施状态（2026-12-18）：已完成并落地（触发归因上下文 + 统一记账/平台成本事件 + 线程/Celery 上下文传播 + 公共 AI 配置口径同步与死项清理），本文件归档仅作历史记录。

## 目标（按用户 2026-12-18 口径）
1. **会话内自然衍生（A）**：用户提问后同轮产生的 LLM 调用由用户承担，必须归因到 `message_id/conversation_id` 并进入该轮/会话消耗统计。
2. **用户主动操作（B）**：用户显式点击/发起的独立 AI 操作由用户承担，归因到对应操作。
3. **用户委托的主动式/定时任务工作（D）**：用户创建/启用的定时任务执行链、小钰主动研判/动态/主动行动、用户专属记忆后台工作，由该用户承担，归因到 `schedule_run_id / proactive_feed_id / activity_id` 等活动记录，不归平台。
4. **平台承担（C）**：仅无具体用户受益/归属的平台治理与基础设施（如 `admin_agent`、平台质量归因、被动预热），不扣用户，但要写 `account_id=NULL` 平台成本事件。
5. 同一 feature_key 跨触发源时，由**统一触发上下文 `trigger_kind`** 约束：`platform` 永不扣用户，用户触发按 `billable` 扣用户；不靠散落 `if`。

## 实施阶段

### 1. 计费上下文与统一内核
- `model_failover_context.py`：新增 `trigger_kind`（`user_turn/user_action/user_delegated/platform`）、`activity_kind/activity_id`；新增 `propagate_context` 工具供线程池/Celery 传递。
- `charge_for_feature`（`usage_utils.py`）：
  - 自动从上下文补齐 `account_id / message_id / activity_id / trigger_kind`；
  - 用户触发且 `billable=true`：扣用户并写 `BillingUsageEvent`（`task_id=message_id/activity_id`）；
  - 平台触发/`billable=false`/无账号：不扣用户，写平台成本事件（`account_id=None`、`estimated_credits/cost_credits` 尽量用定价引擎计算）；
  - 显式调用点未传 `message_id` 时自动取上下文归因，修复摘要/旁白/重排/视觉/标签等孤立扣费。
- LLM 层 `_record_llm_feature_usage`：不再在无账号时直接跳过；按上下文触发类型记录用户扣费或平台成本；排除清单继续防止与显式扣费重复。

### 2. 断链：上下文透传到线程/Celery/主动式/定时任务
- 记忆召回线程（`user_memory_recall.py`）：把线程启动移到消息创建后，并用 `copy_context` 传播计费上下文到 recall/gate 线程池。
- 摘要旁白线程（`turn_narration_summarizer.py`）：在线程池提交时复制上下文，使 `thought_summary` 归因到消息。
- 主页会话路由（`home_session_router.py`）：服务入口设置用户上下文、线程池复制上下文，避免无归因扣费。
- 记忆写入 Celery 任务（`memory_write_tasks.py`）：`_write_memory_impl` 内按 payload 恢复 `model_failover_scope`（`user_delegated`，account/conversation/message）；admin 主体按平台；digest 刷新任务携带并恢复归因。
- 主动式研判任务（`proactive_assessment_tasks.py`）：`owner_account_id` + `proactive_feed_id` 设 `user_delegated` 上下文，用户承担并挂 feed 活动。
- 定时任务执行（`schedule_execution_service.py`）：执行链设置 `user_delegated` 上下文，携带 `schedule_run_id` 与 conversation；`AssistantAgentService.chat` 保留/继承外层活动字段。
- `AgentTaskExecutor._evaluate_completion` / `DirectAnswerExecutor.execute` 等直接 LLM 调用补齐计费上下文（按 config/account/message 字段）。
- 平台后台任务（如记忆巩固批处理、`quality_attribution` 等）：显式标 `trigger_kind="platform"`，只写平台成本不扣用户。
- 线程/异步入口统一封装 `with_current_billing_context(fn)`（或 copy_context），禁止各写一套。

### 3. 公共 AI 配置清理与迁移
- 同步新标准到 `_BUILTIN_FEATURES`：
  - 用户/会话/主动/定时/记忆工作类→ `billable=true`（按新口径），清理代码种子与 DB 不一致；
  - 明确平台项→ `billable=false`（`proactive_assessment` 改用户承担；`intent_recognition`/`pool_intent_resolution` 被动首页加载 保留平台；`quality_attribution` 平台）；
  - 删除 `admin_agent` 配置种子 + DB 行（`AdminAgentChatService` 改用用户端主模型解析且平台成本；不再绑定 admin_agent）；
  - 删除 `memory_policy_routing` 死配置（种子 + DB 行）；
  - 补齐 `FEATURE_CATEGORIES`（`chat`/`generation`）、单条更新模型类型兼容校验、`last_called_at` 在 `get_feature_credentials`/主模型解析补齐。
  - 写 Alembic 迁移同步 billable/description/fallback 与清理废弃行（down_revision 取当前单 head，revision 唯一）。
- 计费-only 模型绑定项（generation/digital_human/persona_call 等）保留计费开关，标记/隐藏模型绑定（前端/接口约束，不改变计费）。
- 补单测覆盖新账本字段、触发分类矩阵、迁移。

### 4. 验证
- 后端定向回归（计费/公共 AI/记忆/主动/定时/Agent/执行器）。
- 容器重启后真实 DB 查询验证：新扣费事件带 message/activity 归因，后台任务不扣用户但有 platform 成本事件；必要时真实对话冒烟。
- 同步 docs/README 与关联架构文档，提交。
