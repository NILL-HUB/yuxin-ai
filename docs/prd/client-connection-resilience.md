# 客户端连接韧性：健康探针与断网恢复

> 实现：`ui/src/shared/services/connection-watchdog.ts`（单一权威入口）
> 最后核对：2026-12-10（代码为准）

## 一、问题：断网稍久，连接就"死了"

改造前实测（Playwright 模拟断网）：

| 断网时长 | 结果 |
|---|---|
| 6 秒 | ✅ 自动重连（socket.io 重试窗口内） |
| **30 秒** | ❌ **未重连（连接已放弃）**，直到刷新页面/重开应用 |

根因（逐条代码核对）：

| 通道 | 原配置 | 后果 |
|---|---|---|
| 实时信号 Socket.IO | `reconnectionAttempts: 5`（约 10–20s），**无 `reconnect_failed` 处理** | 超时后内部重连管理器停摆，永不恢复 |
| 对话流 SSE | 游标续传 `maxRetries: 3`（约 7s） | 耗尽后只提示「连接中断」，不再续传 |
| `online` 网络恢复事件 | **全仓零监听** | 网络恢复瞬间不触发任何动作 |
| 普通 HTTP | 无重试 | 直接报错，需手动重试 |
| 桌面设备网关（Node） | 无限指数退避，封顶 60s | ✅ 本来就能自愈 |
| 手机设备网关 | `reconnectionAttempts: Infinity` | ✅ 本来就能自愈 |

## 二、方案：前台感知的健康探针

```
任一通道报告连接层失败
        ↓
  探针进入 pending（幂等：不重复启动）
        ↓
  ┌─ 后台/最小化 → 不探测（省用户资源），保留 pending
  └─ 前台 → 立即探测（带抖动）
        ↓
  每轮 GET /ping（纯内存 3–4ms，不走 DB）
        ↓ 失败
  指数退避 2s → 4s → 8s → 16s → 30s（±35% 抖动），无限次
        ↓ 成功
  串行队列广播「已恢复」：整体前置随机 0.3–2.5s + 每步间隔 0.12–0.6s
        ↓
  各订阅者按序执行：重建 realtime socket → 唤醒轮询 → 重接管进行中的 run
```

### 三条硬约束（产品要求）

1. **只在应用前台时探测**——后台挂着不烧用户资源；回到前台说明用户要看状态了，才工作。
2. **一直定期探测直到恢复**（不是试几次就算了）。
3. **恢复动作排队 + 抖动**——服务器刚恢复时若有大量在线用户同时拉流，会把刚起来的服务再打挂（惊群效应）。

### 为什么探针用 `/ping` 而不是 `/health`

`/health` 会探测 DB/Redis（实测约 **1.05s**）；`/ping` 是纯内存 `{pong}`（实测 **3–4ms**）。
探针要在恢复瞬间高频尝试，必须用最轻的端点。

## 三、前台判定（三端不同，不可混用）

| 端 | 判据 | 原因 |
|---|---|---|
| 浏览器 | `document.visibilityState === 'visible'` | 标签页切走 = 后台 |
| 桌面客户端 | 同上（Electron 窗口最小化时 Chromium 报 `hidden`） | 与「挂在后台」语义一致 |
| **手机 App** | Capacitor `App.addListener('appStateChange', ({isActive}))` | **不能用 visibilityState**：Capacitor 的 `onPause` 只通知插件、不暂停 WebView（见 `BridgeActivity.onPause`），切后台后 WebView 可能一直报 `visible` |

> 手机端若 App 插件不可用，退化为「始终视为前台」（宁可多探也不漏恢复）。

## 四、谁上报失败（口径：宁窄勿宽）

统一入口 `reportConnectionFailure(source)`，只在**确认连不上服务端**时调用：

| 来源 | 触发点 |
|---|---|
| `realtime-signal:disconnect` | socket 断开（排除 `io client disconnect` 主动断开） |
| `realtime-signal:connect_error` | 连接失败 |
| `realtime-signal:reconnect_failed` | **5 次重试耗尽**（原致命点） |
| `http` | `fetch` 抛网络层错误（`TypeError: Failed to fetch` / `Load failed`） |
| `adaptive-polling` | 轮询请求连接层失败 |
| `chat-stream` | 对话流续传耗尽（`exhausted` / `gone`） |

**不算连接失败**（不启动探针）：

- 用户点停止 → `AbortError`
- 请求超时（服务端可能只是慢）
- 4xx/5xx 业务错误（服务端明确回了业务码，说明连接是通的）
- 余额不足、参数非法等业务异常

判定函数：`isConnectionLevelError(error)`（`connection-watchdog.ts`）。

## 五、恢复后做什么（拉流刷新）

按「轻 → 重」顺序注册，探针串行执行：

| 订阅者 | 动作 | 为什么 |
|---|---|---|
| `realtime-signal` | **销毁并重建** Socket.IO 实例 | `reconnect_failed` 后内部管理器停摆，`connect()` 只试一次；重建才重置配额 |
| `use-adaptive-polling`（全部轮询器） | `wake()` 立即补一次 | 把断网期间的状态差一次性追上 |
| `use-external-run-stream` | `refreshProbe()` 重新接管进行中的 run | 对话流续传耗尽后，run 可能仍在后台执行，需按游标回放补齐 |

> 重活（全量刷新列表）交给各页面**已有**的轮询 `wake()`，探针里不直接拉全量——
> 否则恢复瞬间的请求量不可控。

## 六、防惊群细节（服务器侧同时恢复时的保护）

| 环节 | 保护 |
|---|---|
| 首次探测 | 延迟 2s（±35%）再探，不在断网瞬间狂探 |
| 每轮探测 | 指数退避 2→30s，每次 ±35% 抖动 |
| 回前台补探 | 0–800ms 随机延迟 |
| 恢复前置 | 探测成功后再随机等 0.3–2.5s（此时服务端常还有排队请求） |
| 恢复动作之间 | 串行执行，每步间隔 0.12–0.6s |
| 重复上报 | 幂等：pending 期间不再启动第二轮 |
| 恢复期间的新失败 | 忽略（socket 重连本身会短暂 `connect_error`，不该打断队列） |

## 七、验证

**单测**（`ui/src/shared/services/__tests__/connection-watchdog.spec.ts`，7 项）：

- 报告失败后探测，命中 `/ping` 广播恢复（且只广播一次）
- 探测失败继续退避重试（推进 60s 断言 ≥3 次）
- **后台不探测**；回前台立即补探
- 恢复广播**串行**（断言 second 不早于 first-end）
- 重复上报不启动第二轮
- 业务错误/取消/超时不算连接失败
- 探测请求带超时且 `cache: no-store`

**真机实测**（Playwright 断网 30s）：

```
连接建立后 websocket 数: 1
恢复后新建 websocket: 2
判定: PASS 自动重连成功
```

改造前同一脚本结果为「未重连（连接已放弃）」。

## 八、排障

| 现象 | 查 |
|---|---|
| 断网恢复后实时推送不来 | 浏览器/桌面控制台搜 `[connection-watchdog]`：有无「检测到连接失败」；有则探针在等，看 `/ping` 是否仍失败 |
| 探针不工作（后台） | 预期行为：最小化/切后台不探测。回到前台 0.8s 内补探 |
| 手机端后台仍在探测 | 说明 `App` 插件未绑定成功（`appStateChange` 未生效）→ 检查 `@capacitor/app` 是否可用 |
| 恢复后连上又断 | 查是否被重复上报打断：恢复广播期间的上报是忽略的；若反复出现，看服务端是否仍在重启 |
