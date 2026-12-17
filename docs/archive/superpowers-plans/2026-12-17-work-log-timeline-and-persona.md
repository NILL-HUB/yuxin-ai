# 工作日志时间线（Turn / Row）与用户端表达层实施计划

- 日期：2026-12-17
- 状态：**已落地（2026-12-17；人格层/记忆自然化 2026-12-18 补齐）**——Phase 0–4 全部完成：行式工作日志、真机验收、模板旁白退场，以及主模型人格提示词单一权威接入与记忆自然化表达。
- 相关模块：`api/internal/core/agent/user_progress.py`、`api/internal/core/agent/agents/function_call_agent.py`、`api/internal/task/assistant_agent_tasks.py`、`ui/src/shared/views/chat-progress.ts`、`ui/src/shared/views/chat-stream.ts`、`ui/src/shared/components/chat/*`、`ui/src/shared/i18n/messages/*/chat.ts`、`ui/src/user/views/chat/*`、`api/internal/core/prompts/*`

## 1. 问题事实（2026-12-17 核对）

### 1.1 上一轮没有改内容回传 UI

2026-12-15 的「对话入口统一」8 个提交（`be465868`、`0e45e4bb`、`460f3fc3`、`aa41b8de`、`a3dce807`、`cd133799`、`a51a6cd9`、`bc4841cb`）修改列里 `ui/src` 文件数为 **0**。这一轮改的是：

- `ConversationProfile` 注册表与人格隔离；
- admin_agent 接入 run 帧底座与属主鉴权；
- AppRuntimeService 共用 runner；
- task payload / `send_run_task` 提交统一；
- 邮件、后台唤醒、工作项恢复的队列派发补齐。

这些是后端链路整理，不改变对话里「工作过程」长什么样。用户端进度组件最后一次实质修改是 2026-12-11（`fe5ebfaa`），早于上一轮；`workSegments`、`row_kind`、`TurnContext` 在全仓 `ui/src` 与 `api/internal/core/agent` 中零命中。用户手动测试看不出区别，是因为这一块根本没有改。

### 1.2 当前内容回传实际走的是旧卡片栈

| 层 | 现状 |
|---|---|
| 后端进度载荷 | `api/internal/core/agent/user_progress.py` 的 `build_progress_thought` / `build_plan_progress_thought` / `build_narration_cue` / `_derive_narration` 等输出 v2 进度载荷（steps、tool_kind、command、parallel_group、narration、memory 等） |
| 前端归组 | `ui/src/shared/views/chat-progress.ts` 按 `event_id` 合并进度条目，生成 `planEntries` / `mainStepEntries` / `agentCards`，再拼 `buildProgressTimeline` / `buildRunActivity` |
| 前端渲染 | `ui/src/shared/components/chat/ChatProgressCards.vue` 装配 `ChatTodoCard` / `ChatStepCard` / `ChatToolCallCard` / `ChatNarration` / `ChatReasoningBlock` / `ChatRunActivityCapsule` 等卡片与胶囊 |
| 固定模板文案 | `ui/src/shared/i18n/messages/zh-CN/chat.ts`：`有 {count} 步没成，我在换办法`、`翻了翻之前的记录（{count} 条）`、`同批 {index}/{total}` 等 |

截图里的「已停止 用时 1 分 51 秒 5 步·5 个工具 / 收起工作细节」+「有 2 步没成，我在换办法」+「过程 / 回忆 / 统一网页搜索 ×2 / 网页研究·网页检索 / 网页内容提取 ×2」正是上述旧组件组合，不是新链路。

### 1.3 与 ZCode 源码级实现的对齐缺口

2026-12-15 只整理过 ZCode 的设计文档/调研笔记（`docs/chat/conversation-turn-view-model.md`、`transcript-storage`、`timeline-resolver`、`ToolCallBlocks` 等路径记录在调研记忆中），**没有把 ZCode 实现源码落地对读，也没有据此写代码**。

本机已安装 ZCode 客户端 `resources/app.asar` 中存在真正的打包实现（无 source map，压缩 JS，但可解包读取）：

- `out/host/index.js`、`out/main/chunk-DREVA5LZ.js`：`workSegments`（`segmentId / triggerEntityId / startedAt / endedAt / activeMs` 挂在 `turnHeader` 上）、timeline row 投影（`kind` 含 `turnHeader / userInput / assistantText` 等）、`row_kind` 校验/错误分类；
- `out/renderer/assets/styles-7PG7NJkP.js`：按 `workSegments` / `orderedRows` 分组渲染的 renderer 实现。

当前 GitHub 域名在本机 DNS 解析失败（`Could not resolve host: github.com`），但本地安装包已经能提供源码级对照，不需要只凭文档猜。

关键结构差异：

| 维度 | ZCode 实现 | 我们当前实现 |
|---|---|---|
| 视图模型 | 以 Turn 为单位，`workSegments` + 有序 `rows[]`，行带 `kind / placement / order` | 以 `event_id` 归并进度载荷，前端临时拼卡片/胶囊 |
| 工具展示 | 单行摘要 row + 按工具类型定制的 renderer；展开才显示详情 | `ChatToolCallCard` 卡片 / `ChatStepCard` 卡片堆叠 |
| 思考内容 | 流式单行折叠，完成变耗时摘要，可展开原文 | `ChatReasoningBlock` + 折叠思考过程可用，但仍混在卡片栈中 |
| 模板旁白 | 不生成固定模板旁白，日志即事实 | 后端 narration cue + 前端 i18n 模板（「有 N 步没成，我在换办法」等） |
| 排序/归属 | 统一 resolver 产出 `rows`，不猜「最近一条 assistant」 | 组件内按 `position` / 工具批 / 时间拼装，刷新和实时路径各一套 |

## 2. 目标与非目标

### 目标

1. **结构先行**：把用户端对话的工作过程改为「单行工作日志」视图——按时间顺序、单行步骤、单行思考、单行工具摘要，不堆卡片、不抽离时序。
2. **单一权威**：后端产出的时间线契约（Turn/Row）成为唯一事实源，实时流与历史回放走同一投影；前端不再用 `ChatProgressCards` 的卡片栈做主视图。
3. **用户端表达层去模板化（后置到 Phase 3）**：面向用户的小钰回复与过程旁白由模型按人格规范生成；仅在 `user_assistant` 入口；管理端/开发者端保持工具化中性。
4. **真实可见的验收**：用真实安装版客户端 + 真实对话（含截图里同类失败/停止场景）验证，截图里必须看到行式工作日志，而不是旧卡片栈。

### 非目标

- 不照搬 ZCode 的中性开发者工具风（用户 2026-12-15 明确排斥「人机味」）。
- 不重做对话入口/run 派发（2026-12-15 已完成，不在本计划范围）。
- 不给管理端、admin_agent、开发者调试入口注入小钰人格。
- 不引入旧卡片与行视图并存的双轨回退（离线开发模式，直接替换、旧数据不保兼容）。

## 3. 实施阶段（每阶段 TDD，独立提交）

### Phase 0：源码级对照与基线冻结

- 解包/读取本机 ZCode asar 涉及 `workSegments`、`row_kind`、`orderedRows`、renderer 的代码，记录最小可复用的数据结构与排序规则（放 `docs/research/zcode-work-log-source-audit.md`，非权威调研）。
- 冻结当前旧 UI 的结构基线：从真实运行客户端保存一份「失败 + 停止」场景的 DOM/截图（如截图中的搜索失败停止场景），作为回归断言来源。
- 输出字段对照表，确认本仓需要新增的 row contract；不改产品代码。

### Phase 1：后端时间线契约（Turn / Row）与稳定序号

- 在 `api/internal/core/agent/` 新增单一时间线对象（暂命名 `WorkTimelineBuilder` / `WorkLogRow`），由 Agent 事件产出稳定有序的 rows；字段至少覆盖：
  `turn_id` / `row_id` / `seq` / `kind`（tool / thought / plan / memory / subagent / background_result / assistant_text / user_input / error / stopped）/ `placement` / `status` / `started_at` / `ended_at` / `duration_ms` / 显示字段。
- `user_progress.py` 的 v2 进度载荷保留为渲染数据源之一，但不再让前端凭 `event_id` 猜测归属与排序；同一 row 的 running → 终态原地更新，保证刷新回放与实时流结果一致。
- 历史消息回放复用同一投影：存在数据库的 thinking/progress 载荷经 resolver 投影出同一份 rows（不改变已存业务语义；旧数据做定向清理或按新格式重新生成，不写兼容回退）。
- 守卫：单元/契约测试覆盖单批多工具、失败、停止、并发子任务、刷新回放顺序；全仓搜索确认唯一权威入口。

### Phase 2：用户端行式工作日志 UI（核心可见改造）

- 新增行渲染组件层（如 `ui/src/shared/components/chat/worklog/`）：`WorkLog` 容器 + 行类型 renderer（tool / thought / memory / plan / subagent / error / stopped），默认全部是单行摘要，点击展开详情；工具按类型显示一行可读摘要（搜索、文件、终端等）。
- 在用户端对话消息中替换 `ChatProgressCards.vue` 的卡片栈主视图；移除截图中的固定模板旁白（`有 N 步没成，我在换办法`、`同批 i/N` 作为视觉装饰的重复提示等），状态用明确的事实行（停止原因、失败原因、已用时）。
- 思考过程行化：流式时一行折叠 + 当前摘要横向更新；完成后显示耗时行，可展开原文；不再作为独立大卡片。
- 历史回放与实时流统一走同一 `rows` 数据；删除被替换后零调用方的旧卡片装配分支（逐符号查调用方，不允许双轨）。
- 现有用户端入口共用组件层自动生效（桌面/Web/移动端），管理端 technical 模式保留工具化展示，不被小钰人格化文案污染。

### Phase 3：用户端人格表达与模板退场

- 确立用户端表达层单一权威 prompt（位于 `api/internal/core/prompts/`，按既有系统提示词/YAML 规范管理，不硬编码在 `.py`）；只在 `allows_user_persona=True` 的 `user_assistant` 入口注入。
- 过程旁白若是模型生成，必须和真实工具结果同源、失败时如实说、不能编造进展；模板旁白从用户路径移除。
- 记忆内容在用户端自然引用，不暴露内部术语（「召回」「条目」），管理端/开发者端不变。
- 守卫测试：admin/developer 入口不引用用户人格 prompt、不出现小钰身份文案；用户端保留；文案词典 zh-CN/en-US 键同步（`i18n parity` 测试）。

### Phase 4：真实安装版客户端 E2E 验收

- 重建 UI 镜像并重新打包 Dev 客户端；在真实安装版客户端里发一条与截图同类的长任务对话（至少包含工具失败/停止），截图对比：
  - 工作过程是单行日志行（工具单行摘要、思考折叠行、失败事实行），不是「过程/回忆/网页研究」卡片堆叠；
  - 停止后状态可见、不剩余转圈卡片；
  - 刷新页面回放与实时一致；
  - 用户端回复为口语化人格表达，不带模板旁白。
- 运行相关后端与前端测试；真实容器重启加载新代码；不得用静态截图或仅单测代替真实客户端验证。

## 4. 验收清单

- [x] 截图中的旧卡片栈/模板旁白从用户路径消失，单行工作日志在真实安装版客户端可见（2026-12-17 Dev 0.1.60：历史停止/失败会话 + 实时终端工具会话，均验证无 `chat-progress-cards`）
- [x] 实时流与历史回放走同一 `buildWorkLogRows` 投影；单测覆盖顺序/状态，真机两场景均可见行日志
- [x] 后端单一 `work_log.py` 行契约/历史补齐 helper（三个消息 schema 出口），前端单一 `work-log.ts` 投影与 `ChatWorkLog` 渲染
- [x] 失败、停止、连续工具批、子代理场景有自动化测试（后端 work_log 契约 7 项、前端 work-log/ChatWorkLog 等；全量前端 1433 passed）与真机截图证据
- [x] 用户端模板旁白退场（删除旧卡片组件与 `chat.narration.*`/`chat.progress.overview.*` 模板键；思考行直接显示模型/异步摘要文本）；管理端/开发者端保持工具化中性
- [x] `user_assistant` 主模型人格提示词单一权威接入与记忆自然化改造（2026-12-18）：`core/agent/prompt_policy.py` 消费 `ConversationProfile.prompt_policy`；主提示词人格层置顶（身份认知 → 表达纪律 → 记忆自然表达 → Markdown/实时/工具规则）；旁白摘要按 `entry_kind` 共享表达层/其它入口保持中性；首页开场介绍 `assistant_agent_introduction` 也接入 `prompt_policy`（表达层注入、模板只留格式契约、`include_memory_guidance=False`）；管理端/开发者端隔离守卫通过
- [x] 相关架构文档与 `docs/README.md` 导航同步；完成后 graphify 更新
