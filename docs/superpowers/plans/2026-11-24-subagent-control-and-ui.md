# 子代理掌控与任务流 UI（参照 ZCode 4.0 开源实现）

> 状态：**阶段 1（后端骨架 + 审批复活）与阶段 2 核心（实时子代理卡 + 小钰玉环符号 + 任务坞）已落地**（2026-11-24）；阶段 3（可选泳道视图）与阶段 4 剩余项未做。落地细节见
> `docs/prd/modules/01-agent-tool-pool.md` 的「子代理掌控」一节。
> 原始状态：计划评审（2026-11-24，用户已敲定：主代理工具化 + 增强现有组件 + 先看源码再定计划）。
> 参照仓库：`zai-org/ZCode`（开源，TypeScript）。本计划引用的 ZCode 设计均来自源码：
> - `packages/session-control/src/CONTRACT.md`（会话控制契约）
> - `packages/session-control/src/contract/observation.ts`（9 态状态机 / 快照水位 / wait 契约）
> - `packages/session-control/src/domain/operation-outcome.ts`（settled 判定）
> 我们栈是 **Python(Quart/Agent) + Vue3(TS)**，以下为**语义对齐**而非照抄代码。

## 一、ZCode 的设计精华（值得照搬的部分）

### 1. 安全边界：模型输入只带 `sessionId`
- 工具面**只暴露 `sessionId`**；完整会话引用（kind/workspace/project）只存在于端口层，由 `sessions.resolveSession` 解析。
- **模型输入不能提供身份、权限或 trace**；`requestId` 是端口必填幂等键，**模型不提供**——工具层注入 `retryOf ?? toolCallId`，回执把 requestId 返回给模型用于对账。
- 启发：我们的子代理工具**不能**让模型传 device_id / 权限 / 任意路径；只能传子代理标识 + 内容。

### 2. 9 态状态机（`operationStatusSchema`）
```text
unknown | idle | accepted | queued | running | completed | interrupted | failed | needs_attention
```
- **settled（可视为完成）**：`completed | interrupted | failed | needs_attention`
- `accepted/queued/running/idle` **不算完成**
- 启发：我们现在的子代理状态（pending/running/success/error/cancelled）**缺 `needs_attention`**——子代理需要人/主代理介入时无法表达。

### 3. attention 结构化（子代理「求助」通道）
```ts
attention?: { kind: 'approval' | 'question', message?: string, url?: string }
```
- 启发：子代理卡住（要确认/要答案）时，前端可显示「需要你决定」并就地响应；主代理也能据此催办或代答。

### 4. wait 语义（`WaitSessions`）
- `mode: any | all`；`timeoutMs: 0..300000`（默认 30s）；`timeoutMs=0` 只读初始快照并立即判定。
- 每个 operation = `{sessionId, commandId}`；**回执里的 operation 可原样放回**（session + sessionId + commandId）。
- 授权先行：**先授权全部目标，再打开一致快照**；self-wait 与重复 operation 在访问端口前拒绝。
- 返回：满足条件 → 快照；未满足 → `timed_out`；失效（换代/断连/缺口）→ `unknown`；取消 → `cancelled`（**取消只影响观察，不停止目标**）。
- 启发：我们的 `wait_subagent` 必须有 timeout、any/all、超时/失效/取消三态，且默认短超时（避免主代理长阻塞）。

### 5. 快照水位（防乱序/重复）
- 每个快照带 `epoch + revision`；adapter 必须交付**同 epoch、严格递增 revision**；重复事件去重；换代/断连/缺口 → `invalidated`。
- **已确认终态不能因流正常结束退回 unknown**。
- 启发：我们的 run 事件流（SSE/socket）需要等价的水位机制，否则「先 completed 后 running」的乱序会让前端状态闪回。

### 6. 投递与执行分离（admission / delivery）
- `send` 返回 `{session, operation, admission, delivery}`——**投递成功 ≠ 已执行**。
- 启发：我们的「催办」要区分「消息已入队」和「子代理已读到」；UI 上不能一投递就显示「已催办成功」。

## 二、我们现状与缺口（实测）

| 能力 | 现状 | 位置 |
|---|---|---|
| 多子任务执行 | 编排器按 TaskPlan 自动拆（multi_agent / parallel / sequential），非主代理主动派单 | `multi_agent_executor.py` |
| 子代理状态 | pending/running/success/error/cancelled（**缺 needs_attention 与水位**） | `ChatAgentCard.vue`、subtask 事件 |
| 子代理前端卡 | 有（状态点/摘要/耗时/明细折叠/running 自动展开） | `ChatAgentCard.vue` |
| 任务坞 | 有（主任务/子代理/终端、挂起/终止/继续、终态胶囊） | `TaskDock.vue` |
| 生命周期 | 有（无硬超时、lost/stalled、孤儿收敛、resume/消息排队、idle wake 完成回报） | `constraint-subagent-lifecycle` |
| **主代理工具** | **无** spawn / send / wait / list | —— |
| **状态机** | 缺 `needs_attention` + `accepted/idle` 区分 + 快照水位 | —— |

## 三、实施方案（四阶段）

### 阶段 1：后端状态机与四工具

**1.1 状态机（对齐 ZCode，落地到我们的事件/存储）**
```
subagent_run.status ∈ {accepted, queued, running, idle, completed, interrupted, failed, needs_attention}
```
- 由现有子任务事件映射：开始→running；等审批→needs_attention(kind=approval)；等回答→needs_attention(kind=question)；正常结束→completed；用户停止→interrupted；异常→failed。
- 每次状态变更写 `revision`（单调递增）+ `epoch`（父 run 标识）；前端按 revision 丢弃旧事件。

**1.2 四工具（builtin，主代理可调用）**

| 工具 | 入参（模型面） | 出参 | 语义 |
|---|---|---|---|
| `spawn_subagent` | `prompt`（必填）、`name`、`tools?`（白名单名，不给 id） | `{subagent_id, status}` **立即返回** | 后台起一个子代理；注册到父 run；权限/工具名由服务端校验 |
| `send_to_subagent` | `subagent_id`、`message` | `{accepted: bool, status}` | 投递给子代理的**消息队列**（复用现有排队机制），进入其下一轮或检查点读取 |
| `wait_subagent` | `subagent_id`、`mode(any/all)`、`timeout_ms(0..300000, 默认30000)` | `{status, summary?, timed_out?, attention?}` | 阻塞等待；`mode/重复 id/self-wait` 先校验；`timeout=0` 只读当前快照 |
| `list_subagents` | `parent_run_id?`（缺省=当前） | `[{id,name,status,summary,attention,elapsed}]` | 供主代理决策：谁在跑、谁卡住、谁已完成 |

**1.3 幂等与安全**
- 工具层注入 `request_id = retry_of ?? tool_call_id`；重复投递由服务端按 request_id 去重（不依赖模型）。
- 模型只能传 `subagent_id`（服务端从父 run 解析归属）；**不接受** device_id / 权限 / 任意 conversation_id。

**1.4 通知**
- 子代理终态 → idle wake 唤醒主代理（复用现有机制）；唤醒内容含 `subagent_id + status + summary`，不带完整上下文。

### 阶段 2：前端「子代理三件套」（照 ZCode 4.0 源码结构，Vue 重写）

ZCode 4.0 的子代理 UI 由三个共用件组成（源码 `packages/ui/src/components/workflow-timeline/` + `app-shell/`）：

| 件 | ZCode 源码 | 我们的实现 |
|---|---|---|
| **瓦片脸** `WorkflowAgentFace` | 应用图标方块去 Z + 两只眼；`FACE_COLORS` 九色（#54B9A6/#F19D38/#6464EF/#885CF5/#3C82F6/#ED712E/#EB4699/#5BC67A/#EA4045），`avatarIndex` 取色（第十起循环），无编号按名散列；**表情读 status**（`faceState`），随机小动作只改 SVG 属性（`workflow-face-motion`） | 新建 `SubagentFace.vue`（内联 SVG，路径照搬；表情状态机用 requestAnimationFrame/WAAPI，Vue 不做每帧 re-render） |
| **药丸** `WorkflowAgentPill` | 脸 + 名字 + 右侧 **14px 尾槽**（状态标记与 ↗ 共用一格：悬停时标记缩出、↗ 缩入）；可打开时整枚是按钮，**悬停四件事**＝底色抬级 / 头像色相内描边 / 头像放大加深 / 尾槽换 ↗；`pending` 与无状态逐像素相同 | 新建 `SubagentPill.vue`；对话流里子代理默认显示为药丸（替代现在直接铺开的卡） |
| **名册** `SubagentDirectorySidePane` | 侧栏列出 running + ended 子代理（脸 + 类型 + 标题 + 相对时间）；点击 `buildSubagentDirectoryOpenRequest` → **只读子会话侧栏**（`SessionPane` 带 `rootSessionId`/`openTrigger="subagent"`/`readOnly`） | 新建 `SubagentDirectory.vue`（可挂 TaskDock 的「子代理」页签或右侧工作台）；需要**子代理独立会话**才能点开——这依赖阶段 1 把每个子代理落为独立 run/session |

**同时保留并增强我们已有件**：
- `ChatAgentCard`：加 `needs_attention` 徽标（黄，"需要你决定" + attention.message/url）+ 耗时 + 工具调用数；就地催办输入（显示「已投递 / 已收到」两段）
- `TaskDock`：子代理按父 run 分组；「等待中」指示
- `ChatMessageTimeline`：spawn / completed / failed / needs_attention 四个锚点

### 阶段 3：任务流状态语义与动画（照 TodoPanel）

源码 `packages/ui/src/TodoPanel.tsx` 的可照搬细节：
- 三态样式分级：`pending` 最弱色 / `in_progress` **动态渐变文字（animated-gradient-text）** / `completed` 弱化 + **删除线**
- **动态渐变只在 streaming 时启用**：任务停止/结束后若 plan 残留 in_progress，降级为普通文本（否则面板永远显示 loading）—— 这是他们踩过的 bug，注释写明
- **全部完成 → 隐藏面板**（避免用户误以为还有待办）

我们的 `ChatTodoCard`/进度卡按此对齐；颜色全部走主题 token（`--aicss-*`），不硬编码 ZCode 的 HEX（脸的颜色是**身份色**，可作为例外用固定九色，但需在组件内集中定义）。

### 阶段 4：主代理提示词与预算
- 智能体模板加「子代理纪律」：可并行的独立子任务才 spawn；发现方向偏/无产出时 send；依赖结果时 wait（短超时）；needs_attention 时先看 attention 再决定代答或升级给用户
- 预算护栏：单父 run 子代理上限、spawn 前查预算、wait 总时长占软预算比例

## 四、已敲定的决策（2026-11-24 用户确认，替代原评审项）

| # | 决策 | 落地方式 |
|---|---|---|
| 1 | **执行载体：优先复用** | spawn 复用 `MultiAgentExecutor` 的单子任务执行路径，不新建执行器 |
| 2 | **状态存储：复用现有架构池设计** | 子代理身份/工具能力走既有 `sub_pool_definition(pool_type='agent')` 与 `subagent_identity_service`；状态复用现有子任务事件/run 记录，不新增独立表（不足再评估迁移） |
| 3 | **催办：与 ZCode 一致** | 消息投递到子代理的**消息队列**，在其「下一轮/检查点」读取；返回 admission/delivery 两段状态 |
| 4 | **wait 超时：按类型分档** | 轻任务（查询/检索）30s；中任务（文件/网络/常规工具）120s；重任务（视频/长任务/设备后台）300s；上限仍 300s，`timeout=0` 只读快照 |
| 5 | **needs_attention：两边都弹** | 子代理要确认时**同时**产出：①会话内 `needs_attention` 卡；②审批中心条目（复用 tool_confirmation）。**用户在** → 会话内确认即处理，审批条目同步为已处理；**用户不在** → 审批中心确认后，会话内卡片消失、子代理**复活续跑**（复用 resume 机制） |
| 6 | **UI：不抄瓦片脸** | 不照搬九色瓦片脸；基于**小钰人设**设计独有符号（方案见下）。密度由实现方按信息层级决定 |

### 小钰专属子代理符号（设计约束）
- 符号语言：小钰是「生活和工作都能搭把手」的助手，子代理应表现为**「小钰的分身」**而非通用机器人
- 方向（待细化视觉稿）：以「钰」的篆印/印泥红为品牌锚点，分身用**印章/签条**式小标记（如朱文小方印 + 短名），状态用印色浓淡与描边表达（运行=实印、等待=虚印、完成=淡印、求助=印上加点）
- 硬约束：颜色只用主题 token（`--aicss-*`/`--tw-*`）；能力色（九色身份色）如需保留，集中在组件内定义且**不引入 ZCode 的色板**；动画用 WAAPI、不每帧 re-render

## 五、原评审项（保留作背景）

1. **执行载体**：复用 `MultiAgentExecutor` 单子任务路径（推荐）还是新建执行器？
2. **状态存储**：复用现有 subtask_registry/run 事件（推荐先查持久化程度）还是新建 `subagent_run` 表（需迁移）？
3. **催办语义**：投递到「下一轮/检查点」读取（推荐，与 ZCode 一致）还是中断当前轮重规划？
4. **wait 默认超时**：30s（ZCode 值）是否适合我们的长任务场景？是否要按工具类型分档？
5. **needs_attention 与现有审批/澄清卡的关系**：子代理要确认时，是走现有审批中心还是新卡类型？
6. **UI 密度**：状态/耗时/工具数/催办是否全塞卡内（可折叠默认收起？）

## 五、验收标准

- 一次对话内：spawn 2 个子代理 → wait A（any/all）→ 根据 A 结果 send B → wait B → 汇总；全程无 sleep/轮询
- 子代理进入 needs_attention 时，前端显示原因，主代理可代答或升级
- 乱序/重复事件不会让前端状态闪回（revision 水位）
- 断链审查：四工具挂载点、send 队列消费、wait 终态通知、list 数据源逐一点名
- 回归：multi_agent 三模式不受影响；i18n parity；构建通过

## 六、ZCode 源码索引（后续实现时对照）

| 主题 | ZCode 文件 |
|---|---|
| 契约总纲（安全边界/幂等/wait/水位） | `packages/session-control/src/CONTRACT.md` |
| 9 态与快照/wait 参数 | `packages/session-control/src/contract/observation.ts` |
| settled 判定 | `packages/session-control/src/domain/operation-outcome.ts` |
| 方法契约（CLI 8 / App 12） | `packages/session-control/src/contract/{app,cli,common,results}.ts` |
| 用例层 | `packages/session-control/src/application/{app,cli,common}` |
| 前端（待读） | `packages/ui`、`packages/share-ui`、`packages/stream-animate` |
