# Agent 韧性重构：从硬限制到分层恢复（2026-11-02）

## 1. 问题陈述

用户实测「登录 commandcode.ai 查余额」：Agent 反复重填同一表单数十轮，报告 Cloudflare
Turnstile 拦截后仍不结束，点停止等不到终态。上一轮修复加了三条硬限制（Captcha 一次即停、
20 次动作预算、1800 秒墙钟）。这些限制解决了当下症状，但用户指出：**硬限制会误伤**——
网络抖动本可重试成功、流程本需多次交互时，硬限制会让 Agent 绕路或直接宣告失败。

真正的问题不是「缺一个上限」，而是系统缺少**失败语义**与**分层恢复**：

| 层 | 现状 | 后果 |
|---|---|---|
| 模型网关 | 有 Key/模型兜底，但重试零退避、无 Retry-After、无 jitter、对用户不可见 | 5 次瞬时重试后在 1 秒内烧完，网络抖动变成任务失败 |
| Agent 循环 | 无工具级重试；任何模型异常终止整轮；失败只写通用中文 | 瞬时错误直接失败，用户不知道能不能重试 |
| 工具契约 | 错误只有自由文本 `工具执行出错: ...`；无 `retryable`/幂等声明 | 模型盲目重试或不重试，全凭运气 |
| 循环控制 | 用 `hard_stop` 和动作计数直接结束整个任务 | 验证码/重复动作误伤整轮，模型没有改路的机会 |
| 停止/预算 | 硬墙钟直接杀任务；无软提醒、无部分结果交接 | 长任务在最后一刻被杀，用户只看到「失败」 |
| 可观测 | 重试、错误分类、预算消耗都不进事件流 | 排查只能翻日志，产品无法给出「正在重试」「可继续」 |

## 2. ZCode 成熟实现的关键取舍（本地 `resources/glm/zcode.cjs` / `app.asar` 实测）

- **错误分类是协议的一部分**：`model_request_failed` 携带 `retryable`，`model_retry_scheduled`
  携带 `attempt / maxAttempts / delayMs / statusCode`；UI 有 `apiRetry` 状态对象。
- **只重试瞬时错误**：`rate_limited / provider_overloaded / server_error / network_error /
  timeout / stream_idle_timeout` 可重试；`auth_failed / invalid_request / context_exceeded /
  cancelled` 不可重试。配额耗尽类业务码明确标记 `retryable:false`（换模型而不是重试）。
- **退避可被服务端约束**：指数退避 + `retry-after / retry-after-ms`（上限 60s），
  默认 `maxRetries=2`（AI SDK 层），尊重 abort signal。
- **工具错误不是任务错误**：工具失败以 `is_error:true` 的 tool_result 回灌模型，
  由模型决定换工具/改参数，**不结束 turn**。
- **停止是状态机**：`phase / canStop / stopState(idle|stoppable|stopping) / stopTargetKind`，
  另有 `checkpoint/rewind/streamRecovery` 支撑断流恢复。
- **上下文压缩有触发原因**：`manual/auto/partial/reactive/session_memory`，超窗时
  「压缩后重试」而不是失败。
- **循环上限不是行为控制**：`maxTurns` 是子代理的可选资源上限，主循环靠
  「工具结果 + 停止状态 + 压缩」推进，而不是靠一个计数突然终止任务。

## 3. 设计：Agent Resilience Layer（分层，单一权威）

```
L1 模型网关  model_gateway_resilience：错误归一 + 退避重试 + Key/模型兜底（已有，补退避/可观测）
L2 Agent 运行  failure_policy + tool_invoke_with_retry：瞬时错误重试，永久错误交回模型
L3 工具契约  structured_error：retryable / idempotent / agent_directive（stop_tool/handoff）
L4 循环控制  action_loop_guard + soft budget：重复动作拦截、预算软提醒、绝对上限只做安全网
L5 产品语义  failure_hint / resume：用户看到「正在重试 / 可继续 / 需人工」，而不是「失败了」
```

### 3.1 错误分类（唯一权威：`internal/core/agent/failure_policy.py`）

```python
FailureInfo(kind, source, retryable, code, user_hint, retry_after_ms)
kind ∈ transient | rate_limit | overloaded | timeout | auth | invalid | context_exceeded
     | capability_unavailable | blocked | cancelled | unknown
```

- 分类依据：异常类型/状态码/文本；工具结果 `error_code / retryable / hard_stop / blocked`。
- 模型网关已有 provider 级分类（状态码、业务码、Key 熔断），保留在
  `language_model_service`（它的输出是「换哪个模型」）；`failure_policy` 输出的是
  「任务层该怎么反应」。两者共用 `retry_delay_ms / extract_retry_after_ms`，不复制退避算法。
- 用户文案与错误码由 `failure_utils.build_failure_observation` 统一产出，禁止各处手写。

### 3.2 模型调用：退避重试 + 可见状态

- 当前 `max_retries=0` 是为了避免 LangChain 内部重复扣费/重复推送，保留；重试仍由
  `RuntimeFallbackLanguageModelProxy` 负责。
- 每次重试前：`delay = min(base * 2^(attempt-1), cap)` + 20% jitter；若响应带
  `retry-after(-ms)` 则优先，且不超过 30s；异步链路用 `asyncio.sleep`，同步链路用
  `time.sleep`（单次上限 3s，总退避上限 ~10s）。
- 不可重试错误（401/403/404/400/422/配额耗尽/取消）立即进入下一跳或失败，不空转。
- 重试事件写入 `routing_log`（已有 failover reporter），前端暂不新增 UI（P2 补
  `model_retry` 卡片，与 ZCode 的 `apiRetry` 同语义）。

### 3.3 工具调用：结构化错误 + 条件重试

- 工具异常 → `classify_exception`；仅当 **瞬时错误 + 幂等调用** 才自动重试，
  默认 2 次（总 3 次），退避 0.4s/1s，期间检查 CancelToken。
- 幂等判定集中在 `failure_policy.IDEMPOTENT_TOOL_NAMES` 与
  `is_idempotent_tool_call`（浏览器仅 navigate/snapshot/back/scroll/wait；
  click/type/press 不算幂等；写文件/发布/支付/终端执行永不自动重试）。
- 非幂等工具失败：结果仍回灌模型，但带 `retryable/reason/next_action`，
  由模型决定是否重试或换方案——**不替模型做危险决定**。
- 工具结果统一可携带：
  ```json
  {"ok": false, "error_code": "browser_timeout", "retryable": true,
   "agent_directive": {"stop_tool": "browser_action", "handoff": "user", "reason": "captcha"}}
  ```

### 3.4 循环控制：从「硬停止」改为「作用域停止 + 交接」

- **Captcha**：不再 `hard_stop`。返回 `blocked=true + directive.stop_tool`，本轮不再
  执行该工具的后续调用，但**回到 LLM**让它解释并交接（桌面设备/本机 Chrome/用户手动完成）。
  同一验证码动作重复 2 次仍不收敛才由循环守卫收口并输出交接文案。
- **动作预算**：默认上限 20 → 60（安全网）。到 80% 注入「接近上限，请收尾」提示；
  到 100% 才结束，并明确告知「已执行 N 步，可继续」。
- **重复动作守卫**：按 `(tool, 规范化参数)` 计数；同一签名第 3 次直接返回
  `agent_directive.stop_signature`，不执行，并把此前的失败原因回灌给模型。
  这替代「20 次一律停」的粗粒度限制。
- `hard_stop` 仅保留给**能力不可用**（桌面端离线、云端未配置浏览器）与
  **绝对安全上限**；语义收窄为「本任务依赖的能力不存在」。

### 3.5 时间预算：软硬两段

- 软预算（默认 80% 硬上限）：向工具结果追加系统提示「接近本轮时间上限，请优先收尾」，
  不打断执行；硬预算到点才 `force_finish`（已有看门狗）。
- 默认硬上限保持 admin 可调（1800s），文档明确「这是兜底，不是任务尺寸建议」。

### 3.6 失败后的可恢复性（V1 已实现，图状态续跑为 P2）

- **V1（已实现）**：run 状态记录 `failure_kind / retryable`；失败/超时事件把可读原因与
  `error_code` 推给前端，`RunFailureBanner` 提供「继续执行」。续跑以**会话上下文**为基础
  （历史中已有已完成步骤与工具结果），与服务端提示词一起避免重复已完成步骤；
  与普通提交共享停止/计费/落库语义，不维护第二条流式管线。
  **实测约束**：继续提示必须携带原始任务（`继续上次未完成的任务：<原始 query>`）；
  裸「继续」会被指挥官判为需澄清（实测返回「没有上文」）。
- **P2（已实现，带闸门）**：`resume_token` = `thread_id + agent`；仅当 checkpoint
  同时满足「pending_writes 非空 + next 非空」（真正的 super-step 边界崩溃）才宣传可续跑，
  路由 `POST /assistant-agent/chat/runs/<id>/resume` → `chat(resume=True)` →
  `agent.resume()`（不注入新输入）。**实测限制**：节点内部异常只留下 pending_writes，
  `next` 为空，`ainvoke(None)` 不会重跑该节点——这类失败走「会话上下文继续」，
  不做假续跑。工具执行登记表可作为后续「工具级断点」依据。

## 4. 实施分期

**P0（本次）**
1. `failure_policy.py`：分类、退避、幂等策略、动作签名。
2. 模型网关：补退避 + Retry-After + 抖动（同步/异步/流式四类入口）。
3. `_tools_node`：瞬时重试、结构化错误、重复动作守卫、`agent_directive`。
4. 浏览器：Captcha 改 directive（不硬停）、预算 60 + 80% 提醒、错误分类可重试。
5. 失败文案：按错误类别给出可操作提示与 `error_code`。
6. 软时间预算提示。
7. 测试：分类矩阵、退避、工具重试、守卫、Captcha 交接、预算提醒。

**P1（已实现）**：`model_retry` 可见事件（`retry_notifier` → 进度行）、失败/超时提示条 +
「继续执行」（会话上下文续跑）、多智能体继承软时间预算。
**P2（已实现）**：reactive compaction（超窗压缩后重试一次）、resume_token + 图状态续跑
（带 `next` 闸门；节点内异常回退上下文继续）、`invoke_from` 默认值修复。
**补充优化（本轮）**：MCP 只读注解纳入幂等重试、MCP 发现 60s 冷却与简洁日志、
os_terminal 轮询豁免循环守卫、流结束无 error 帧时按 run 终态兜底提示。
**工具级续跑现状**：`tool_execution_registry` 已实现结果重放（done → 跳过执行重放结果；
running → 返回「已发起但结果未知」交模型判断），但它只在**真图续跑**（checkpoint `next`
非空）时可达；节点内部异常 `next` 为空，走不到这条路径。结论：不再新建工具级续跑，
现有机制只在崩溃重放场景生效。
**仍未做**：跨进程故障注入演练（需要故障注入环境）。

## 5. 验收标准（模拟用户实测）

| 场景 | 期望 |
|---|---|
| 正常浏览器任务（example.com） | 不触发任何限制，正常读完即答 |
| 验证码页面 | 不无限重填；给出「需人工验证/改用本机」的交接结论，run 正常结束 |
| 网络抖动（故障注入：前 2 次连接失败） | 自动退避重试后成功，用户无感或看到「正在重试」 |
| 永久错误（401/404/非法参数） | 不重试，立即给出明确原因与下一步 |
| 长任务预算 | 80% 有收尾提示；到顶有「已执行 N 步，可继续」而非静默失败 |
| 用户停止 | 8s 内终态；停止后不再产生工具调用 |

## 6. 明确不做

- 不引入第二套「模型重试器」：模型层只扩展既有 `RuntimeFallbackLanguageModelProxy`。
- 不自动重试有副作用的工具（点击/输入/发布/支付/终端写操作），避免重复执行。
- 不再用提示词里的「最多 N 次」作为主要控制手段；提示词只描述语义，控制交给循环守卫。
