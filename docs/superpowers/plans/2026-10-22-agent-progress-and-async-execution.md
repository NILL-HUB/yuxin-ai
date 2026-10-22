# 小钰会话进度与异步执行改造计划

- 日期：2026-10-22
- 状态：**阶段 1–4a 已落地（2026-10-22）**；自动续跑与阶段 4b（事件信封/子代理子会话/硬取消）未实现（本计划保留在 `docs/superpowers/plans/` 作为在途项）
- 相关模块：`api/internal/core/agent/*`、`api/internal/service/executors/*`、`api/internal/core/tools/builtin_tools/providers/*`、`desktop/bridge.js`、`api/scripts/os_automation_worker.py`、`ui/src/components/chat/*`、`ui/src/views/shared/chat-*.ts`

## 1. 目标

用户在会话里要能看清四件事，并且 Agent 不被单步工具卡死：

1. **在跑什么**：当前步骤、工具/命令、子代理分工；
2. **跑到哪了**：步骤完成度、同批/并行情况、已用时；
3. **跑得怎么样**：成功/失败、退出码、结果摘要、有界输出预览；
4. **不互相阻塞**：子代理并行、终端/沙箱长任务可异步串流，Agent 能继续思考/调整。

## 2. 现状与断点（2026-10-22 核对）

| 断点 | 位置 | 影响 |
|---|---|---|
| 工具串行执行 | `FunctionCallAgent._tools_node`（`function_call_agent.py` 的 `for call_index, tool_call in enumerate(tool_calls)` + `tool.invoke`） | 同一批多个工具逐个跑；单个长命令期间 Agent 无法继续思考 |
| 工具 I/O 阻塞式请求/响应 | `worker_client.call_host_worker`（`urllib` 一次读完 JSON）、`os_terminal._run`、`execute_code` → `e2b_protocol_sandbox_backend.execute` | 终端/沙箱只有最终输出，没有 stdout/stderr 增量 |
| 进度载荷无「可视化」字段 | `user_progress.build_progress_thought` 原字段仅 stage/status/tool_label/steps/agents/reason/text/duration_ms | 前端只能显示「正在使用某工具」，看不到命令/输出/退出码 |
| 单消费者事件总线 | `AgentQueueManager.publish` + `single_agent_executor` 的单条 `sse_queue` | 并行任务的多路事件没有扇出/序号；部分事件（如 subtask 协议事件）被忽略 |
| 子代理内层进度有限 | `multi_agent_executor` 仅放行 `agent_progress`/审批事件；deepagents `task` 只有 start/finish（`deep_timeline_middleware.py`） | 子代理卡看不到内层终端/沙箱细节 |
| 无后台任务与续跑 | 无 worker 后台任务注册表/通知事件 | 长命令不能「先返回、完成后唤醒父会话」 |

## 3. 阶段 1：进度契约 v2 + 语义化卡片（已落地 2026-10-22）

### 3.1 后端

- `user_progress.py` 新增 `build_tool_call_display_payload`（running：命令/代码/目录/Shell）与
  `build_tool_display_payload`（终态：退出码、stdout/stderr 末尾预览、结果摘要）。
  - 输出**有界**：最多 20 行 / 2000 字符；命令最多 1200 字符；摘要最多 160 字符。
  - 命令/代码里的 `token/password/secret/api-key/authorization` 形态打码。
  - 终端/沙箱/搜索/文件分类（`tool_kind`），前端据此选卡片。
- `build_progress_thought` / `build_tool_progress_thought` 新增字段：
  `summary`、`detail`、`tool_kind`、`command`、`cwd`、`shell`、`exit_code`、
  `output_preview`、`output_lines`、`output_truncated`、`parallel_group/index/total`。
  仍全部承载在 `tool_input.progress`，**零迁移**。
- `FunctionCallAgent._tools_node`：
  - running 事件带命令/代码与 `同批 i/N`；
  - 终态事件带 `build_tool_display_payload`（`tool_args` 兜底，保证终态不丢命令）。

### 3.2 前端

- `TaskProgressPayload` 扩展上述字段；`collectProgressEntries` 改为**按字段合并**（running→终态的
  命令/目录/同批信息不丢）。
- 新增组件：
  - `ChatTerminalCard.vue`：终端/沙箱卡（命令、目录、Shell、退出码、有界输出预览、截断提示）；
  - `ChatStepCard.vue`：按 `tool_kind` 在终端卡与通用工具卡之间选择（主步骤与子代理明细共用）；
  - `ChatTaskOverview.vue`：任务总览条（进行中数量、子代理并行数、步骤完成度/进度条、失败数）。
- `ChatProgressCards.vue` 顶部加总览条；主步骤/子代理明细统一走 `ChatStepCard`。
- `ChatAgentCard.vue` 摘要升级为「状态 + 步骤数」；`ChatToolCallCard.vue` 展示结果摘要与同批徽标。
- i18n 双语补齐 `chat.progress.overview/terminal/agentSummary/batchIndex`。

### 3.3 验证

- 后端：`test_user_progress.py` 新增 8 例（打码、末尾预览、超时/失败摘要、命令兜底、沙箱、同批字段）；
  `test_function_call_and_react_agent.py` 42 例通过；user_action/disk_card/wiring/deep_timeline 24 例通过。
- 前端：新增 `ChatTerminalCard.spec.ts`（5 例）、`ChatTaskOverview.spec.ts`（3 例）、
  `chat-progress.spec.ts` 字段合并 1 例；i18n parity 通过；相关卡片测试全通过。
- 说明：本次未改 worker/SSE 协议，因此**没有**真正的 stdout 增量与后台任务；阶段 2/3 补齐。

## 4. 阶段 2：工具输出流式化（已落地 2026-10-22）

**实现与验证（2026-10-22）**：
- worker `os_automation_worker.py`：新增 `/exec_stream`（NDJSON：`start` → `stdout`/`stderr` → `result`）；
  `_exec_operation` 增加可选 `stream_callback`，复用同一执行/快照/删除守卫/超时语义，
  双 reader 线程 + 队列避免 Windows PIPE 死锁；增量回传上限 256KB，最终结果仍走完整截断输出。
- 桥 `desktop/bridge.js`：新增 `/exec_stream` 路由并原样转发上游 Content-Type。
- API `worker_client.py`：抽出 `resolve_direct_worker`（与 `call_host_worker` 共用目标解析），
  新增 `stream_host_worker`：逐行解析 NDJSON 并回调；**仅在「命令未开始」时返回 `fallback: exec`**
  （旧桥/网关/连接失败），一旦收到帧（命令已执行）流中断即报错，**禁止回退重跑**。
- 工具 `os_terminal.py`：Agent 注入 emitter 时走 `/exec_stream`，否则保持一次性 `/exec`；
  新增 `tool_output_stream.py` contextvar 作为 Agent→工具的输出通道。
- 事件：`FunctionCallAgent._build_tool_output_emitter` 按 0.5s 节流合并增量帧，发布
  `partial=True` 的 `agent_progress`（ephemeral，不写 Redis）；终态事件带完整预览并正常落库；
  `conversation_service._is_partial_progress_thought` 跳过 partial 落库；前端终端卡显示「实时输出」。
- **真机验证**：真实账号执行 `for i in 1..6; do echo tick-$i; sleep 1; done`，SSE 收到
  6 条 partial（t=3.3→8.4，行数 1→6、预览逐行增长）+ 终态（exit_code=0）；DB
  `message_agent_thought` 中 `partial=true` 行数为 **0**；桌面端 UI 实测输出 `live-1…live-8`
  逐秒增长并显示「实时输出」，结束后收起为终态。
- 测试：worker `_exec_operation` 流式回调、`stream_host_worker` 四例（转发/回退/中断不回退/网关跳过）、
  `os_terminal` 流式与回退、emitter partial 载荷、`_is_partial_progress_thought`、前端终端卡实时标签。

目标：长命令/沙箱执行时，用户面每 ~500ms 看到末尾输出，而不是等结束。

1. **worker 侧**（`api/scripts/os_automation_worker.py`）：
   - 新增 `/exec_stream`（或 `/exec` 带 `stream=1`）：以 NDJSON 逐行输出
     `{"type":"start|stdout|stderr|exit","data":...,"seq":N}`；
   - 保留现有 `/exec` 的「一次性 JSON + 写前快照 + 改动清单」语义（兼容旧客户端）。
2. **桥**（`desktop/bridge.js`）：新增 `/exec_stream` 路由，按 chunk 透传（不缓冲整包）。
3. **API 客户端**（`worker_client.py`）：新增 `stream_host_worker`，按行读取 NDJSON 并回调；
   超时/取消沿用现有约定。
4. **工具**（`os_terminal.py`）：通过 `contextvars` 注入 `on_output` 回调（由 Agent 在调用前设置），
   把增量输出转成 `agent_progress` 的 `output_preview` 更新；`execute_code`/E2B 优先用 SDK 的
   stdout/stderr 回调，腾讯云 SCF 等无流式后端退化为「开始/耗时/结束」心跳。
5. **事件与持久化**：
   - 增量事件带 `partial: true`；`conversation_service.save_agent_thoughts` **跳过 partial**，
     只落终态（避免 DB 行爆炸）；SSE 正常转发，前端按 event_id 原地更新；
   - 预览节流：最多 2 次/秒、只取末尾 20 行 / 2000 字符；完整输出仍在最终工具结果里。
6. **验收**：`npm install` 类长命令能看到滚动输出；刷新页面看到终态预览；DB 只有终态行。

## 5. 阶段 3：后台任务与父会话续跑（阶段 3a/3b 已落地 2026-10-22；自动续跑未实现）

目标：长命令/长沙箱任务不阻塞本轮；完成后通知并唤醒父会话（对齐 ZCode 的 background bash + task notification）。

**3a 已落地（2026-10-22）**：
- worker：新增 `/exec_background`（启动即返回 `task_id`）、`/exec_status`（状态 + 有界输出预览 +
  完成后的完整结果）、`/exec_kill`（杀进程树；Popen 前到达的 kill 用 `kill_requested` 兜底）。
  任务注册表 TTL 30 分钟、输出有界（末尾 ~400k 字符）；与 `/exec` 共用快照/删除守卫/超时语义
  （`_exec_operation` 新增 `on_started` 回调登记进程句柄）。
- 桥：新增三条路由（同一 os worker 端口/token）。
- 工具：`os_terminal` 新增 `background` / `task_id` / `kill`；`command` 改为可选（task_id 查询时留空）。
  后台启动成功后调用 Agent 注入的 registrar；无 Agent 上下文时任务照跑，靠 task_id 查询。
- Agent：`_build_tool_background_registrar` 启动 daemon watcher，每 1.5s 轮询 `/exec_status`，
  增量输出以 `partial=True` 发布（ephemeral），终态发布 success/error + 完整结果；
  **后台任务的查询/停止调用不再生成用户面进度卡**（避免每次轮询刷一张空卡）。
- 前端：终端卡显示「后台任务」徽标 / 「后台任务运行中|已完成|失败」标题 / 任务 ID；
  运行中提供「停止任务」按钮（把停止指令作为一条用户消息发回给小钰，复用既有 send 通道）。
- **真机验证**：真实账号后台执行 10 秒循环 → 启动事件 t=4.5s（立即返回）、6 条 partial
  （t=6.0→13.5，行数 2→9）、终态 t=15.0s（10 行、exit_code=0）；Agent 在等待期间用
  `os_terminal(task_id=...)` 轮询 4 次，均正常返回，用户面只保留一张后台卡。桌面 UI 实测：
  徽标/停止按钮/「实时输出」逐秒增长（2→8 行），完成后变为「后台任务已完成」。
- **3b 已落地（2026-10-22，持久化 + 实时轮询 + 一键续跑）**：
  - `AgentConfig.message_id`（single/multi 两条执行路径均注入）；`FunctionCallAgent._persist_background_completion`
    在本轮结束后把后台任务终态 `agent_progress` 补写为 `MessageAgentThought`（按 event_id+终态去重），
    刷新会话仍能看到「后台任务已完成」与输出。
  - `GET /assistant-agent/background-tasks/<task_id>` → `AssistantAgentService.get_background_task_status`
    （账号解析 bridge → worker `/exec_status`，返回与 agent_progress 同构的展示载荷）。
  - 前端 `ChatProgressCards` 对仍在运行的后台卡每 2s 轮询该接口（连续失败 3 次停止），SSE 结束后
    卡片仍能更新到终态；完成后卡片提供「继续处理」按钮（把 task_id 与续跑指令作为用户消息发回，
    复用既有 send 通道）。
  - **真机验证**：要求模型「启动后立即结束本轮」→ SSE 在 t=27.7s 结束（任务仍在跑，流内无终态）；
    任务完成后 DB 该消息出现 2 条 background 进度（终态 success / exit_code=0 / 12 行输出），
    partial 行数为 0；刷新页面后台卡显示「后台任务已完成 · 12秒」；「继续处理」点击后小钰重新
    查询 task_id 并给出 bg-12 的汇总。前端轮询逻辑另有单测覆盖（mock 状态接口 + fake timers）。
- **仍未做（边界）**：**自动续跑**（任务完成时自动创建一轮 LLM 调用/从 checkpoint 唤醒父会话）未实现，
  目前是「持久化 + 页面轮询 + 一键继续」；沙箱（E2B/SCF）的 stdout 回调同样未接线。自动续跑若要做，
  建议用隐藏的 synthetic turn + checkpoint resume，并加每任务幂等锁，避免重复烧 token。

原计划项：
1. **worker 任务注册表**：`/exec_background`（立即返回 `task_id`）、`/exec_status`、`/exec_kill`；
   输出写有界环形缓冲/临时文件，进程树随宿主退出清理。
2. **桥与 API**：`bridge.js` 增路由；新增 `BackgroundTaskService`（Redis/DB 记录 task_id、会话、状态、
   输出路径），后台线程按 1s 轮询 worker 状态并写事件。
3. **通知与续跑**：
   - 完成时发布 `AGENT_PROGRESS` 终态 + `BACKGROUND_TASK_DONE` 通知事件；
   - 会话仍在本轮 → 事件进同一 SSE；本轮已结束 → 落库并在用户下次打开会话时展示；
   - 需要 Agent 继续处理时，复用审批「挂起-复活」的 checkpoint 续跑轨道
     （`ApprovalResumeService` 模式，`resume_context` 注入工具结果）。
4. **前端**：后台任务卡（状态/耗时/输出预览/停止按钮）；完成通知以对话内卡片呈现。
5. **取消/超时**：硬取消走 `/exec_kill`（杀进程树）；子代理沿用 AbortSignal + 不活跃看门狗。

## 6. 阶段 4：并行工具调度与子代理子会话（4a 已落地 2026-10-22；4b 未实现）

**4a 已落地（2026-10-22）**：
- 并行安全判定：`FunctionCallAgent._PARALLEL_SAFE_TOOL_NAMES`（`web_search` /
  `search_knowledge_base` / `recall_dataset` / `ToolPolicy.dataset_retrieval_tool_name`）
  + 工具 `metadata.parallel_safe=True` 显式声明；危险工具一律拒绝。
- `_tools_node` 在**同一批全部为只读检索工具**时走并行快路径：先整批发布 running（同批 i/N），
  再用 `ThreadPoolExecutor`（最多 4 并发）执行 `tool.invoke`；每个任务经
  `run_in_app_context` 获得独立 app context 与调用方 contextvars；ToolMessage、技术事件与终态进度
  按**原调用顺序**回填。有副作用/需审批/会改 todo/skill 状态的工具仍走串行主循环。
- 测试：`threading.Barrier(2)` 证明两个工具必须同时在跑（串行会超时失败）+ ToolMessage 顺序不变；
  `os_terminal` 等非安全工具判定为 False、不会进入并行分支；相关后端 99 例通过。
- **E2E 尝试被上游模型 key 阻断**：OpenCode 返回 `401 api_key_expired`，Agent 未能进入工具调用
  （与应用/并行分支无关）；并行执行目前由单测 + app context 真实路径覆盖，待模型 key 恢复后补真机。

4b 未实现：
1. **事件信封**：`seq + revision + row_id + parent_id + lane`，SSE 支持快照 + 增量（gap 重订阅）；
   解决多端/断线状态收敛与并行 lane 渲染。
2. **子代理子会话**：子代理事件镜像到父卡但独立 row（不物化成父的工具行）；父卡只保留摘要，
   点击展开子会话明细（对齐 ZCode `subagent-session-directory`）。
3. **硬取消**：为每个并行工具/子代理保留取消句柄，用户停止时真正中断（不是软超时）。
   （当前并行工具依赖各自 HTTP 超时，用户停止不能中断已发出的检索请求。）

## 7. 参考

- ZCode 开源仓库：`https://github.com/zai-org/ZCode`（Apache-2.0）。可借鉴的已查证模式：
  - 工具卡四事件（scheduled→started→result/error）同 row 原位更新、参数流只预览不执行；
  - 终端 stdout/stderr 落文件 + 有界尾窗（前台 ~1s 轮询、展开最多 5 行、吸底）；
  - 后台 bash 超时自动转后台、完成后以 task notification 唤醒父会话；
  - todo 由工具结果投影、整体替换不累加；
  - 子代理独立 session、父卡只留摘要；不可见会话高频 delta 合并。
- 本仓库既有机制：`AgentQueueManager`、审批挂起-复活（`ApprovalResumeService`）、
  `user_progress` 单一进度权威、`ChatCollapsibleCard` 卡片基座。

## 8. 风险与回滚

- 阶段 1 只加字段/组件，不改协议：回滚只需还原 `user_progress`/`function_call_agent`/前端组件。
- 阶段 2 涉及 worker 协议：新增端点而非改旧端点，旧客户端不受影响；桥与 API 都做能力探测。
- 阶段 3 的后台任务必须限流、限额、可停止；输出落盘要有容量上限与清理策略。
- 阶段 4 的并行调度必须先做依赖/副作用判定，宁少勿错（并行只对显式 `parallel_safe` 工具开放）。
