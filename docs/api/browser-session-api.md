# 浏览器会话画面 API（用户端）

右侧工作台在浏览器自动化执行时展示当前页面截图。`session_id` 就是平台会话 id
（`conversation_id`），与 `browser_action` 工具传给 browser worker 的 `session_id`
同键；服务端按会话归属校验，不能跨会话读取。

> 本接口只读/关闭**已经存在**的浏览器会话，不会新建 Chromium。没有会话时返回
> `ok=false` + `error_code=no_session`，前端显示「浏览器会话已结束」。

## GET `/space/browser-sessions/<session_id>`

Query：

| 参数 | 必填 | 说明 |
|---|---|---|
| `device_id` | 否 | 会话绑定的桌面设备；缺省读 `conversation.desktop_device_id`，再空则按默认在线设备解析 |

响应 `data`：

```json
{
  "ok": true,
  "session_id": "8f3c...",
  "url": "https://example.com/login",
  "title": "Login",
  "image_data_url": "data:image/jpeg;base64,...",
  "width": 1280,
  "height": 800
}
```

失败（会话不存在/已结束）：

```json
{
  "ok": false,
  "session_id": "8f3c...",
  "error": "浏览器会话不存在或已结束",
  "error_code": "no_session"
}
```

归属不符或会话不存在 → HTTP 404（不泄露他人会话是否存在）。

## POST `/space/browser-sessions/<session_id>/close`

主动关闭浏览器会话（释放 Chromium context）。Query 同上 `device_id`。

```json
{ "ok": true, "session_id": "8f3c...", "error": "" }
```

## 实现边界

- 后端：`internal/service/browser_session_service.py`（归属校验 + 经
  `call_host_worker` 调 `/browser` 的 `screenshot`/`close`）；路由
  `app/http/browser_session_routes.py`。
- Worker：`scripts/browser_automation_worker.py` 按 `session_id` 持久持有页面，
  空闲 10 分钟回收；`screenshot` 返回 JPEG data URL。
- 前端：`ui/src/shared/services/browser-session.ts` 与
  `ui/src/shared/components/workbench/panels/BrowserSessionPanel.vue`（2s 轮询，
  页面不可见时暂停）。
