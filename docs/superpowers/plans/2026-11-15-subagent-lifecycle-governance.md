# 子代理生命周期治理（2026-11-15，v2：对齐 ZCode 设计）

> v1 曾用「2 小时未结束即标失败」的硬闸门，属于按症状砍逻辑：长程任务
> （构建、仿真、批量抓取）合法地跑几小时甚至更久。本版按 ZCode 开源实现
> （`zai-org/ZCode`，Apache-2.0）的生命周期语义重写，**不设任务时长上限**。

## 一、ZCode 的做法（源码结论）

来源：
- `apps/zcode-cli/packages/core/src/runtime-task/registry.ts`
- `apps/zcode-cli/packages/core/src/subagent/background-stall.ts`
- `apps/zcode-cli/packages/core/src/subagent/runner.ts`
- `docs/cli-background-subagent-wake-plan.md`
- `docs/task-output-contract.md`
- `docs/superpowers/plans/2026-07-03-subagent-nested-background-bash-lifecycle.md`

| 机制 | 设计要点 |
|---|---|
| 任务状态机 | `running / completed / failed / cancelled / killed / stopped / lost`；`lost` = 执行进程已不在（可回查输出）。 |
| 前台→后台 | 同一个子代理执行**连续迁移**：前台 `run()` 与后台 `start()` 都登记到 `RuntimeTaskRegistry`；前台用 `runAgentToCompletion()` 与 `waitForBackgroundRequest()` 做 race，转后台后**同一 completion promise 继续跑**，不重启。`subagents.autoBackgroundMs` 只控制何时转后台（默认关闭），不是杀任务。 |
| 长任务 | **没有总时长超时**。只有 `background-stall`：进展 = 新模型请求/回复 + 工具开始/结束（Bash 心跳、流式 token 不算）；15 分钟无进展首次提醒，之后指数退避（上限 4h），**只通知主代理**；主代理决定继续等还是 `TaskStop`。等待用户审批不算停滞。 |
| 取消 | `TaskStop` 只停指定任务，不影响父 turn/其它子代理；子代理被显式取消时，才级联取消它内部的后台命令。 |
| 结果回报 | 子任务完成后写 artifact（metadata/output/transcript），更新 registry 终态与 `notified`，并向父会话投递 `<task-notification>`：父 turn 活跃时在下一次请求前 drain；父 turn 已 idle 时由 **idle wake** 自动发起一次 model-only turn，让主代理继续处理。 |
| 任务胶囊 | 任务中心保留终态任务（含输出、活动、子会话），可展开、可继续发消息（`/tasks message`）、可从保存的 child session 恢复（`/tasks resume`）。 |
| 幂等 | notification 按 `taskId + toolUseId + terminal status` 去重；claim/drain 原子，active drain 与 idle wake 共用同一队列。 |
| 子代理内嵌套任务 | child runtime 结束即 `seal`：nested Bash 完成只做 terminal cleanup/artifact，不唤醒已结束的 child、不回写父结果；仅显式取消时级联取消。 |

## 二、我们的差距（实测）

| 层 | 问题 |
|---|---|
| 执行层 | `MultiAgentExecutor` 把协调器放在 daemon 线程；用户停止/异常/进程退出时主流程直接返回，线程被遗弃，`task_session` 的 `pending/running` 无人收尾。 |
| 状态机 | 只有 `pending/running/completed/failed`；缺 `lost`（执行已中断）与 `stalled`（无进展）。`finalize_missing_cards` 只补 SSE 卡片，不写 DB。 |
| 取消 | `RunningTaskService.cancel(subtask)` 曾调用 `stop_chat(parent)`——会**误杀整轮**；且 `registry.cancel(parent_id)` 的令牌是进程内 dict，API 进程取消不到 Celery 进程；不更新 `task_session.status` → 「终止了还在」。 |
| 挂起 | 只写 Redis `paused`；owner 已死时形成「假暂停」。 |
| 展示 | `_subtasks` 只列 `pending/running`，完成即消失；`child_conversation_id` / `result_payload` 无入口。 |
| 巡检 | 无「无主任务」收敛，`pending` 历史残留常驻。 |

## 三、改造原则（本方案）

1. **不按运行时长杀任务**。任何清理/收敛只看两类事实：
   - **无主**：主 run 已不在活跃集合（进程崩溃/被重启/消息丢失）→ 子任务 `lost`；
   - **停滞**：owner 仍在跑、但长时间无进展 → 展示 `stalled` 提醒，**不终止**。
2. **取消只作用于目标**：用户终止单个子代理 = 只取消该任务；主 run 停止才级联取消（当前架构下线程随 run 结束）。
3. **状态只由事实驱动**：`complete/failed/cancelled/lost` 由执行侧或所有者收尾写入；展示层不猜测、不伪造运行态。
4. **终态可回查**：结果与子会话保留，任务坞可展开/进入。

## 四、实施（P0，已落地）

- [x] `task_session` 新增 `lost` 语义：`TaskSessionService.finish_message(status="lost")`、`mark_cancelled`。
- [x] 主 run 收尾：`_persist_assistant_thoughts` 级联——用户停止 → `cancelled`；正常/异常 → 未收尾子任务 `lost`（不判失败）。
- [x] 孤儿巡检：`TaskSessionService.sweep_orphans(active_message_ids)`，只收敛「主 run 已不在活跃集合」的 `pending/running`；`ChatRunService.list_active_message_ids()` 为唯一判据；每 15 分钟由 `cleanup_stale_chat_runs` 执行。**无时长上限**。
- [x] 停滞提醒：`RunningTaskService._subtasks` 合并 `SubtaskRegistryService.snapshot()` 的 `last_activity_at` / `stall_warning`，展示为 `stalled`（不写 DB、不终止）。
- [x] 按子任务取消：`SubtaskRegistryService.request_task_cancel/is_task_cancelled`（Redis 标记，执行侧 1s 节流读取）；`_SubtaskTaskExecutor` 在事件回调命中后抛 `SubtaskCancelledError` → 该任务 `cancelled`，同轮其它任务继续；`RunningTaskService.cancel(subtask)` 不再调用 `stop_chat(parent)`。
- [x] 任务坞保留终态：`_subtasks` 返回最近一轮主消息的全部子任务（含终态、结果摘要、子会话 id），上限 10；前端新增 `stalled/lost` 状态、结果展开、「查看子会话」。

## 五、后续（P1，已落地，2026-11-15）

- [x] **后台托管（进程内）**：协调器线程在父 run 结束后不再被取消/遗弃，继续执行到终态；
      正常完成时 join，异常/超时后线程继续（Celery 进程常驻期间有效）。
- [x] **idle wake**：`BackgroundTaskWakeService` 在协调器结束与 run 收尾幂等唤醒父会话；
      父回复已生成时只标记 `notified`（防重复回复），未生成时以 `[后台任务完成]` 续跑。
- [x] **子代理消息**：`/tasks/<id>/messages` 排队到 `result_payload.pending_messages`，
      下一轮 resume 消费；`mark_completed` 合并 payload 不冲掉排队消息。
- [x] **从 child session 恢复**：`/tasks/<id>/resume` 在子会话续跑；
      `auto_resume_lost_subtasks`（默认关）开启后巡检自动恢复最近 3 条无主任务。
- [ ] **跨进程真断点恢复**（愿景）：进程重启后从 LangGraph checkpoint 续跑而不重放；
      需要子任务执行上下文可重建 + 副作用幂等，ZCode P0 同样不做（其 P0 明确
      “进程重启后恢复正在运行的 background subagent”为非目标）。

## 六、验收

- [x] 长任务不被巡检/收尾杀掉；只有无主或用户明确终止才结束（无时长闸门）。
- [x] 用户终止单个子代理：该任务立即消失，其它子代理与主 turn 继续（QQ 邮件链路实测）。
- [x] 主 run 崩溃/重启：子任务进入 `lost`，结果与子会话仍可查看。
- [x] 无进展：`stalled` 提醒（纯函数 `_stall_transition` 单测覆盖，含审批等待不误报）；
      任务继续运行、不被终止。
- [x] 任务坞：终态子任务可展开结果、打开子会话、点「继续」。
- [ ] 任务坞可展开已完成子代理结果，并可打开其子会话。
