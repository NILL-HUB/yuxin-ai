# A2A 入站协议（JSON-RPC 2.0）

> 对应实现：`api/app/http/a2a_routes.py`（HTTP 边界）、`api/internal/service/a2a_gateway_service.py`（网关）、`api/internal/core/agent/adapters/hermes/a2a_protocol.py`（协议结构与文本提取）。
> 本文档只描述**入站**（外部 A2A 对端调用本平台）；出站工具 `a2a_send_message` 见 §4。

## 1. 端点

| 方法/路径 | 说明 |
|---|---|
| `GET /.well-known/agent-card.json` | Agent Card 发现。返回 `name` / `description` / `url` / `version` / `supportedInterfaces`（`protocolBinding=JSONRPC`、`protocolVersion=1.0`）/ `capabilities` / `defaultInputModes=text/plain` / `defaultOutputModes=text/plain` / `skills`（由公共 Agent 名称生成，最多 50 个） |
| `POST /a2a` | JSON-RPC 2.0 方法入口：`message/send`、`tasks/get`、`tasks/cancel`、`message/stream` |

**鉴权**：可选 Bearer。设置环境变量 `A2A_API_TOKEN` 后启用；`Authorization: Bearer <token>` 用 `hmac.compare_digest` 比对。未设置 = 不鉴权。
未授权时 `/a2a` 返回 HTTP 401 + 裸 JSON-RPC error（`code=-32000`）；Agent Card 端点返回业务信封 `{"code":"unauthorized"}`（HTTP 401）。

## 2. 响应必须是裸 JSON-RPC 对象

`/a2a` 是**协议端点**，响应体只有三种形态，**不得套业务信封** `{code,message,data}`：

```json
{"jsonrpc":"2.0","id":1,"result":{...}}
{"jsonrpc":"2.0","id":1,"error":{"code":-32602,"message":"Invalid params"}}
{"jsonrpc":"2.0","id":1,"result":{"task":{...}}}
```

实现：`_jsonrpc_response` / `_jsonrpc_error` 是 `/a2a` 的唯一出口；网关服务已返回完整 JSON-RPC 对象时直接透传（`_jsonrpc_response(result)`），不再用 `_ok()` 包裹。业务路由的错误结构不受影响。

为支持「JSON 语法错误」与「合法 JSON 但不是对象」的区分，`/a2a` 从全局 JSON 对象守卫豁免（`asgi_app._require_json_object_body` 对 `path == "/a2a"` 精确放行），路由自行读取原始 body 解析。

## 3. 方法契约

### 3.1 `message/send`

请求：

```json
{
  "jsonrpc": "2.0",
  "id": 1,
  "method": "message/send",
  "params": {
    "message": {
      "role": "ROLE_USER",
      "parts": [{"text": "帮我总结这份资料"}],
      "messageId": "optional"
    }
  }
}
```

- 文本提取兼容 A2A v1.0 与 v0.3 Part 形状：`part.text`、`part.kind=="text"`、`part.url`（渲染为 `[file: 文件名] URL`）、`part.data`（JSON 渲染）。
- `message.text` 为空 → `error.code=-32602`。
- 成功时 `result` 为 `{"task": {...}}`（`send_message_response` 对带 `id`+`status` 的 Task 做 oneof 包装）：`task.id`、`task.status.state`、`task.createdAt`、`task.updatedAt`、`task.messages`。
- 网关内部委派 `PublicAgentA2AService.route_public_agents(query, limit=3)`，把公共 Agent 的结果拼成文本；委派异常时仍返回 `result.task.status.state=TASK_STATE_FAILED`，错误文本放在 `status.message.parts[0].text`（不抛 HTTP 500）。

### 3.2 `tasks/get`

请求：`{"jsonrpc":"2.0","id":2,"method":"tasks/get","params":{"id":"task-xxx"}}`（也接受 `taskId`）。

- 任务在网关进程内字典中（`A2AGatewayService._tasks`），**非持久化**；服务重启或跨 worker 不可见。
- 不存在 → `error.code=-32001`（`ERR_TASK_NOT_FOUND`）。

### 3.3 `tasks/cancel`

请求同上。任务不存在 → `error.code=-32001`；存在时返回 `result.task.status.state`（已在 WORKING 或被上游确认取消则置 `TASK_STATE_CANCELED`）。取消是否真正生效取决于 `PublicAgentA2AService.cancel_task()` 是否可用（`hasattr` 保护），不可用时仅翻转本地状态。

### 3.4 `message/stream`

与 `message/send` 相同委派，返回 **SSE**：

```
event: statusUpdate
data: {"task":{"id":"pending","status":{"state":"TASK_STATE_WORKING"}}}

event: message
data: {"task":{...最终 Task...}}
```

失败时第二帧为 `event: message`，`task.status.state=TASK_STATE_FAILED` 并带错误文本。
注意：Agent Card 的 `capabilities.streaming` 当前固定为 `false`（`build_agent_card` 常量），与端点实际支持 `message/stream` 并存；对端应以能力声明为准做降级。

## 4. 任务状态枚举

`TASK_STATE_SUBMITTED` / `TASK_STATE_WORKING` / `TASK_STATE_COMPLETED` / `TASK_STATE_FAILED` / `TASK_STATE_INPUT_REQUIRED` / `TASK_STATE_CANCELED`（定义于 `a2a_protocol.py`）。

## 5. 错误码

| code | 场景 | HTTP |
|---|---|---|
| `-32700` | body 为空或 JSON 语法错误 | 400 |
| `-32600` | 合法 JSON 但不是对象 / `jsonrpc != "2.0"` / `method` 缺失或非字符串 | 200（JSON-RPC 语义） |
| `-32602` | `params` 不是对象 / `message/send` 文本为空 / `tasks/cancel` 任务 id 为空 | 200 |
| `-32601` | 未知方法 | 200 |
| `-32001` | `tasks/get` 任务不存在 | 200 |
| `-32000` | Bearer 鉴权失败 | 401 |

> 协议层错误一律返回 200 + `error`（JSON-RPC 2.0 惯例），只有「body 无法解析」与「鉴权失败」保留 4xx；这是与业务路由（HTTP 4xx + 业务信封）刻意不同的契约。

## 6. 出站能力（供对照）

`A2AGatewayService.create_outbound_send_tool()` 提供 `a2a_send_message(endpoint, text)` builtin 工具，经 `a2a_client.send_message_text()` 调用外部 A2A 端点。该工具是否挂载取决于 Agent 工具面装配，不属于本文档描述的入站契约。
