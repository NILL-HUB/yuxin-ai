# 全量工具执行 Runtime 与 Run 终态收口（对照 ZCode 4.0 源码，v3）

> 状态：**已落地（v3，2026-11-26）**——Wave 0–5 全部实施完成；唯一保留的偏差是
> “Bash 超时自动转后台”没有做成自动重跑/进程交接，原因与替代路径见第十节。
> 落地要点：单一 ToolRuntime + CancelBus（含 abort 回调关句柄）+ 工具执行契约落库并在
> admin 工具治理页可编辑 + `process_runner` 进程组杀树 + 设备 `/exec_kill` 远程停止 +
> 统一 HttpClient + 消息 timeout/stop/error 终态 + 工具指标与运行时诊断 + CI 守卫。
> v1 只覆盖网络工具；v2 扩到全量但提出“通用进程隔离”；v3 对照 `zai-org/ZCode` 源码后
> **否决通用进程隔离**，改为 ZCode 同款模型：单一 ToolExecutor + 每工具超时/取消声明 +
> AbortSignal/CancelToken + 子进程杀树 + 后台任务 + 单一 Run 终态。

## 一、ZCode 源码实证（为什么它不会出现同类卡死）

参照仓库：`zai-org/ZCode`（TypeScript，2026-11-23 最新）。核心文件：

| ZCode 源码 | 设计 | 对我们的启示 |
|---|---|---|
| `apps/zcode-cli/packages/core/src/tool/executor/call-runner.ts` | 所有工具调用走一个 `executeToolCall`：权限 → hooks → 输入校验 → 超时/取消 → handler → 输出校验/序列化 → 事件/遥测 → 后台任务跟踪 | 我们也必须只有一个执行入口，而不是 6 处 `tool.invoke` |
| `.../executor/timeout.ts` | `ToolDeadline`：可暂停的墙钟；`executeWithTimeout` 在超时/取消时 `abortController.abort()` 并返回结构化 `ToolTimeout/ToolCancelled`；`resolveTimeoutMs` 读工具声明 | 超时不是“调大 timeout”，是**每次调用有 deadline + 取消信号** |
| `.../contracts/src/tools/contract.ts` | 每个工具声明 `timeout`（`kind:none` 或 default/max/allowCallOverride/cleanupGraceMs）、`cancellation`（supported/cleanup/userVisibleMessage）、`readOnly/destructive/concurrentSafe/riskLevel/needsApproval/sideEffectScope` | 工具管理=**声明式契约**，不是每个工具自己写一套 |
| `.../tool/executor/batch-runner.ts` | 并行批只按调度分组，统一传 `signal`；`turnControl.stopTurnAfterResult` 显式终止后续组 | 我们当前的 `ThreadPoolExecutor` 没有安全分组/取消总线 |
| `.../tool/scheduler.ts` | `readOnly/destructive/concurrentSafe/sideEffectScope` → 并行分组；默认最大并发 10；拓扑排序 | 不能把所有工具无差别并发，破坏性工具必须串行 |
| `.../tool/executor/background-tasks.ts` | 后台任务跟踪：started/completed/lost、快照/等待/通知；工具返回 `backgroundTaskId` | 长任务不该占前台，超时可转后台而不是杀 |
| `.../handlers/bash.ts` + `.../adapters/src/exec/node-execution-adapter-process.ts` | Bash 默认 120s、最大 600s；超时**自动转后台**（`auto_on_timeout`），未转后台时按进程组杀树（POSIX process group / Windows Job/taskkill） | 长命令靠后台任务，不靠无限等待；子进程必须杀树 |
| `.../adapters/src/fs/index.ts` | ripgrep 搜索放 Worker，stop/超时可 `terminate()` | 本地重计算也要可终止的执行单元 |
| `.../adapters/src/mcp/index.ts` / `stdio-transport.ts` | MCP stdio 进程树终止 | MCP/CLI 类工具必须进程组管理 |
| `docs/agent-tool-relaxed-execution-policy.md` | 工具失败不自动跳过后续组；turn stop 才终止后续 | 失败与取消语义分开，不能一刀切 |

ZCode 的执行模式总结：

1. **单进程、异步、AbortSignal**：工具在 Agent 进程内执行，所有 I/O 接受取消信号；
2. **每工具声明超时与取消策略**，超时/停止时 abort，handler 自己清理；子进程工具杀进程树；
3. **长任务转后台**（Bash auto-on-timeout、后台 Agent/Workflow），前台只拿 task id；
4. **没有“所有工具统一子进程隔离”**；进程隔离只出现在工具内部需要运行外部进程的地方；
5. **工具契约还包含并发安全/只读/破坏性/审批**，调度器据此决定并行组。

## 二、我们的差距（实测，2026-11-25）

| 项 | 我们 | ZCode |
|---|---|---|
| 工具执行入口 | `tool.invoke()` 4 类入口、至少 6 处 | 一个 `executeToolCall` |
| 超时 | 各工具自己写；30/31 网络文件无 timeout | 每个 ToolEntry 声明 timeout policy |
| 取消 | 31 处 `is_cancelled()`，只在调用之间 | AbortSignal 贯穿 handler，timeout/cancel 直接 abort |
| 子进程 | skills/MCP/CLI/render 各自 Popen，零散 timeout | 统一进程组/Job 杀树 |
| 长任务 | 部分有 job，部分前台阻塞 | 超时自动转后台 + tracker |
| 调度 | ThreadPoolExecutor 固定 4，无安全分组 | 按 readOnly/destructive/concurrentSafe 分组 |
| 终态 | finish/force_finish/cleanup/异常多路 | Runner 统一收口 + 事件投影 |
| 工具契约 | 名称/描述/参数/关键词为主 | 超时/取消/并发/风险/审批/输出预算完整 |
| 前端 | 7 个 AiMessage 入口，4 个接终态 | 统一 Event 投影 |

实测规模：166 个 YAML（含清单）、66 个 `_run`、31 个网络文件、31 处 `is_cancelled()`、
458 条历史消息残留 running 进度、8 个子代理卡 10h+。

## 三、Python 与 ZCode 的关键差异（不能照抄的部分）

ZCode 能“单进程 + AbortSignal”是因为 Node I/O 原生可取消；我们的工具是同步 `_run`，
跑在线程里，**线程无法被安全 abort**。因此：

| 差异 | 处理 |
|---|---|
| 线程无法强杀 | 默认：deadline 到点后返回结构化超时，标记结果 `unknown`，线程后台收尾；不假装已停止 |
| HTTP 库不支持 AbortSignal | 统一 `HttpClient`（总 deadline + 可关闭连接）；迁移后不再裸用 urllib/requests |
| 子进程工具 | 复用/统一进程组 kill（POSIX process group、Windows `taskkill /T /F` / Job Object） |
| 仅剩的不可取消 C 调用 | 小名单 `ProcessAdapter`（spawn 子进程，超时/取消 kill）；**不推广到全部工具** |
| 模型调用在工具内部（vision 等） | deadline 要能“暂停排队时间”，否则内部模型排队会被误判超时（ZCode 的 `ToolDeadline.pause/resume`） |
| 长任务 | 统一 JobAdapter/BackgroundTaskTracker；超时转后台，不杀 |

## 四、目标架构（对齐 ZCode，适配 Python）

```text
Agent tool call（唯一入口）
        │
        ▼
┌─────────────────────────────────────────────────────┐
│ ToolExecutor（单一权威，api/internal/core/agent/tool/）│
│  1 resolve entry + input validate                    │
│  2 permission / confirmation / hooks                 │
│  3 ToolDeadline（可暂停）+ CancelToken               │
│  4 handler（sync/async adapter）                     │
│  5 output validate/serialize + events/telemetry      │
│  6 background tracker（长任务）                       │
└───────┬───────────────────────┬──────────────────────┘
        │                       │
        ▼                       ▼
 HttpClient（唯一网络出口）   ExecutionAdapter
 总 deadline + DNS 超时        ├ ThreadAdapter（协作式）
                              ├ ProcessAdapter（杀进程组）
                              ├ RemoteAdapter（cancel 接口）
                              └ JobAdapter（后台任务）

ToolScheduler：readOnly/destructive/concurrentSafe → parallelGroups
RunFinalizer：finish/force_finish/cleanup/异常 → 唯一终态入口
```

### 4.1 工具契约（ToolContract，单一事实源）

每个工具必须声明（YAML seed + DB 元数据 + admin 工具治理页可编辑）：

| 字段 | 示例/默认 | 用途 |
|---|---|---|
| `read_only` | false | 调度/权限 |
| `destructive` | false | 禁止并行、审批 |
| `concurrent_safe` | false | 并行分组 |
| `side_effect_scope` | `none/read/write/external` | 调度/失败语义 |
| `risk_level` | safe/low/medium/high/sensitive/dangerous | 审批 |
| `needs_approval` | false | 权限 |
| `timeout.kind` | `timed` / `none` | 无超时仅限元工具 |
| `timeout.default_ms` | 60s（网络）/30s（DB）/按工具 | deadline |
| `timeout.max_ms` | 工具上限 | 防模型传大值 |
| `timeout.allow_call_override` | false | 仅 Bash 类 |
| `timeout.cleanup_grace_ms` | 0 | 取消清理预算 |
| `cancellation.supported` | true | 是否响应 CancelToken |
| `cancellation.cleanup` | `none/best_effort/required` | 取消后清理 |
| `cancellation.user_visible_message` | 文案 | UI 错误 |
| `background_capable` | false | 超时转后台 |
| `max_output_bytes` | 默认 | 结果预算 |
| `describe_unsettled_call` | 可选 | 写操作超时后告诉模型“结果未知”，防重复 |

工具来源策略：
- builtin：YAML seed + admin 覆盖；
- API/MCP/CLI/skill：按 source_type 默认表 + provider 级覆盖；未声明走保守默认（串行、timed）。
- 未分类/无 policy：CI 失败；过渡期默认串行 + 120s 并告警。

### 4.2 执行语义

- **超时**：deadline 到 → `ToolTimeout`（含 cleanup policy、queued_ms、timeout_ms），取消令牌置位；
  handler 继续跑则结果标 `unknown`，**不自动重试**（尤其写操作）。
- **用户停止**：CancelToken → abort 活跃工具（HTTP close / 进程组 kill / remote cancel）；
  无法确认远端停止 → `unknown`，保留任务卡，不谎报 cancelled。
- **长任务**：`background_capable=true` 且超时 → 转后台（Bash auto_on_timeout 同语义），
  返回 `backgroundTaskId`；由 tracker 发 started/completed/lost 与通知。
- **写操作**：声明 `describe_unsettled_call`，超时/取消时给模型“请求可能已受理”的对账说明，
  禁止模型盲目重发。
- **deadline 暂停**：工具内部模型请求排队时暂停计时（对齐 ZCode `ToolDeadline.pause/resume`），
  只对内部模型调用生效，避免把平台排队算成工具慢。

### 4.3 调度

- `ToolScheduler` 读工具契约生成 `parallelGroups`：
  - `destructive=true` 或 `concurrent_safe=false` → 串行；
  - `read_only=true` 或 `side_effect_scope=none` → 可并行；
  - 默认最大并发 10（可配置），低于 ZCode 的无限默认，避免打爆下游。
- 一批中一个普通失败不再跳过后续组（对齐 ZCode relaxed policy）；只有显式 `stop_turn` 才终止后续。

### 4.4 终态

唯一 `RunFinalizer`（`ChatRunService.finalize`）负责 run/message/progress/SSE/subagent/信号；
`finish/force_finish/cleanup` 全收敛；任何路径不允许再直接写 run 终态。

## 五、重构影响面与自审（重点）

### 5.1 对现有代码的影响

| 改动 | 影响面 | 风险 | 处理 |
|---|---|---|---|
| 统一 ToolExecutor | 4 类入口、6 处 invoke、相关单测 | 签名/返回值/异常语义变化 | 先 observe；保留返回结构；入口级契约测试 |
| 增加工具契约字段 | builtin YAML、DB 元数据、admin 工具治理页、API/MCP/CLI/skill 默认表 | 迁移遗漏 → 工具无 policy 或默认串行性能下降 | 初始化脚本全量盘点；缺失→CI 失败；admin 可编辑 |
| 调度安全分组 | function_call_agent 并行批 | 破坏性工具被并行、或全串行变慢 | 先按 source 保守默认；逐工具标注；压测 |
| 统一 HttpClient | 31 个网络文件 | headers/重定向/编码/代理差异 | 每 provider 响应快照对比；适配层 |
| 进程组 kill | skills、MCP、CLI、code exec、render | Windows 树、管道死锁、孤儿 | 复用 skill_executor/worker 既有实现；跨平台测试 |
| 后台任务转交 | Bash 类、长任务工具、任务坞 | 超时转后台后重复执行/丢结果 | tracker 唯一登记；结果/task id 幂等 |
| 终态 finalize | 6+ finish、4 force_finish、调度/工作项 | 双重收尾、状态覆盖 | 幂等 finalized；只降不升；并发测试 |
| 前端 terminalStatus | 7 个 AiMessage 入口 | 各端状态不一致 | 共享组件 + 矩阵测试 |
| 工具契约 admin 编辑 | 工具治理页、RBAC | 管理员改坏超时/并发 | 校验范围、默认值、审计、二次确认 |

### 5.2 隐藏隐患清单（必须逐项验证）

1. **Python 线程不可 kill**：deadline 只能让调用方返回，不能停止线程；结果必须标 `unknown`，
   不能标 `success/cancelled`；线程泄漏要有限流/告警。
2. **进程隔离上下文丢失**：只允许不依赖 execution_target/subagent_host/privacy/DB 的工具进入
   ProcessAdapter；其余用 ThreadAdapter/RemoteAdapter。**不得把通用隔离当默认**。
3. **进度事件丢失**：ThreadAdapter/RemoteAdapter 保留 emitter；ProcessAdapter 不接实时进度工具。
4. **计费/审计重复**：runtime 按 `tool_call_id` 幂等；超时/取消记 unknown，不自动重试写操作。
5. **checkpoint 重放**：被 kill/超时的工具写 `unknown`，复用 `tool_execution_registry`，禁止重放副作用。
6. **长任务误杀**：`background_capable`/`JobAdapter` 优先；不得把视频/口播/设备后台纳入前台硬顶。
7. **调度变慢**：缺省 `concurrent_safe=false` 会让批处理串行；需要先盘点常见只读工具并标注，
   观察 P95 后再收紧。
8. **工具确认绕过**：权限/确认仍在 executor 之前，runtime 不执行未批准的 `needs_approval` 工具。
9. **超时与模型排队混淆**：内部模型排队需暂停 deadline，否则把限流误判为工具慢（ZCode 已解决）。
10. **Windows 进程树**：`taskkill /T /F`、Job Object、管道输出落文件；不能只 kill 父进程。
11. **MCP/CLI 双重隔离**：不要在外层再套 ProcessAdapter；直接给其客户端进程组超时/取消。
12. **测试替身**：现有单测大量 patch `tool.invoke`；统一入口后要改测试 helper，避免“单测绿、真实断链”。

### 5.3 判定

- v2 的“所有工具统一进程隔离”**不可优雅落地**（上下文/进度/计费/Windows/嵌套死锁），已否决；
- 正确路线是 ZCode 式 **单 Executor + 契约 + deadline/abort + 进程组/远程取消 + 后台任务**；
- 对 Python 的不可取消同步工具，保留一个**极小的 ProcessAdapter 白名单**作为最后手段，
  并在计划中逐项登记理由，不默认开启。

## 六、分波次落地

**Wave 0：工具盘点 + 契约（不改行为）** ✅ 已落地（策略盘点脚本 + 契约字段 + admin 编辑）
- 166 YAML/66 `_run` 全量清单：source_type、read_only/destructive/concurrent_safe、
  现有超时、取消能力、是否长任务；
- `ToolContract` 模型 + YAML seed + DB 元数据 + admin 工具治理页字段；
- 未声明工具默认串行 + 120s，并输出清单；
- 产出 `docs/research/2026-11-25-tool-timeout-inventory.md`。

**Wave 1：ToolExecutor 收编 + RunFinalizer + CancelBus + Subagent beat** ✅ 已落地
- 所有 invoke 入口走 executor；统一权限/hook/事件/遥测顺序；
- `RunFinalizer` 唯一终态；子代理 `host_epoch` + beat 巡检；
- 验收：停止 ≤3s 终态；重启后 1 分钟无假 running。

**Wave 2：HttpClient + 网络工具** ✅ 已落地（24 个 requests provider 全部切换 http_compat）
- 31 个网络文件迁移；禁止裸网络库；每个工具声明 timeout；
- 验收：DNS 黑洞/慢速滴流/无限重定向都在 deadline 内返回。

**Wave 3：ExecutionAdapter（子进程/远程/后台）** ✅ 已落地（自动转后台见第十节偏差 1）
- skills/MCP/CLI/code exec/render：进程组 + 杀树 + 输出落文件；
- Bash 类 auto-on-timeout 转后台（对齐 ZCode）；长任务 JobAdapter；
- 设备/浏览器/沙箱：RemoteAdapter + cancel ack；
- 验收：sleep 脚本、卡死子进程、递归树 kill、长任务转后台、远端 cancel/unknown。

**Wave 4：调度与前端** ✅ 契约/并发/终态矩阵已落地；并行分组调度（ToolScheduler）按第十节偏差 2 暂缓
- ToolScheduler 并行分组（readOnly/destructive/concurrentSafe）；
- 7 个前端入口统一 terminalStatus；进度卡矩阵测试。

**Wave 5：可观测 + CI + 收尾** ✅ 已落地
- 工具耗时/超时/取消/unknown 指标；超时栈；管理端诊断；
- CI：工具必须有 policy、禁止裸 `tool.invoke`、禁止裸网络库、子进程必须进程组超时；
- 删除被取代的散装超时/取消代码，登记收编。

## 七、验收指标

1. 工具执行只经 ToolExecutor（全仓 `tool.invoke(`=1 处）；
2. 100% 工具有契约（timeout/cancellation/concurrency）；未分类 CI 失败；
3. 用户停止 ≤3s：活跃工具 abort、run/message/progress 终态、SSE 终止帧、远程 cancel/unknown；
4. 超时/卡死/杀进程后：0 条永久 running 进度；0 个活动 run 残留；不自动重试写操作；
5. 长任务不被前台预算误杀，超时可转后台且任务坞可追踪；
6. 7 个对话入口 stop/timeout/error 矩阵全绿；
7. 压测：50 并发慢工具 + 中途停止，无线程/进程/连接泄漏、无重复计费。

## 八、明确不做

- 不做“所有工具统一进程隔离”（ZCode 也不这么做）；
- 不用 ctypes 强杀线程；
- 不把全局硬顶当解药；
- 不靠调大 timeout；
- 不在各工具继续散写超时/取消；
- 不加旧状态机兼容层。

## 九、已决策（原待确认项，2026-11-26 实施时确定）

1. 远程 cancel：设备流预生成 `task_id` 并调用 `/exec_kill`；`start` 帧必须回传同一
   `task_id`，否则按协议不匹配明确失败。新系统不保留旧 worker/旧桥兼容层（无真实用户），
   设备端 worker 必须同版本发布。
2. 视频/口播/批量分析继续走既有长任务/后台 job 模型，不并入前台预算。
3. 工具契约字段已进 admin 工具治理页（含范围校验、审计日志与本进程缓存失效）。

## 十、实施偏差登记（2026-11-26）

1. **Bash 超时自动转后台未实现自动交接**：现有设备 worker 在超时时杀整棵进程树，
   自动转后台需要把仍在运行的进程连同输出句柄移交给后台注册表，否则只能“重跑”，
   会产生重复副作用。当前替代路径：`os_terminal(background=true)` / `host_background_job`
   显式后台执行 + 前台 300s 预算；本次不引入自动重跑。
2. **ToolScheduler 并行分组未接入**：当前并行批是“全有或全无”（仅只读白名单），
   `max_concurrency` 已在 Runtime 侧生效。适配我们路由架构的调度设计见
   `2026-11-26-tool-scheduling-with-routing.md`（待评审）：不套“不可并发=全局串行”，
   改按 `scope_key` 资源冲突分轮，路由/工具池层零改动。
3. **远程取消 ack 的边界**：浏览器 `cancel` 动作与设备 `/exec_kill` 均为“请求已发送”，
   worker 侧最终状态通过结果帧/查询回传；超时结果统一标记 uncertain，不自动重试写操作。
4. **旧协议兼容已删除**（2026-11-26）：非 NDJSON、缺 `task_id`、start 帧不回传停止句柄
   一律返回 `worker_protocol_mismatch`，不回退 `/exec` 重跑（避免重复副作用）。

## 十一、Bash 超时转后台收益评估（2026-11-26）

数据源：`message_agent_thought`（截至 2026-11-26，`tool='os_terminal'` 全部历史 1060 次）：

| 指标 | 实测 |
|---|---|
| 前台命令耗时 ≥60s | 3 次（75s / 101s / 66s） |
| ≥120s | 0 次 |
| ≥240s | 0 次（前台预算上界 300s） |
| 显式 `background=true` | 1 次 |
| `host_background_job` 调用 | 0 次 |
| `timeout_seconds` 分布 | 空（默认 300s）763、60s 92、90s 82、300s 1 |

结论：实际使用中前台命令几乎不接近 300s 预算，历史 0 次因前台超时被杀；自动转后台
收益低，而“自动交接”需要改 `/exec_stream`（超时不杀、把 Popen/reader/输出缓冲移交后台
任务表），触及历史上最脆弱的双 reader/PIPE 并发层，风险大于收益。**决定暂不实现**，
保留显式 `background=true` / `host_background_job` 路径。

复查条件（满足任一再立项）：管理端「运行时诊断」中 `os_terminal` 超时 ≥5 次/周，
或超时率 ≥1%；或有明确业务场景需要“未预判到长任务也不被杀”。
