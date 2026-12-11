# browser_session_routes 路由

> 由 `api/scripts/api_contract.py` 从源码静态扫描生成，**禁止手改**。
> 重新生成：`python api/scripts/api_contract.py generate`；校验：`python api/scripts/api_contract.py check`。
>
> 参数写法：`loc(name:type!, ...)`；`!` 表示代码中明确必填，**无标记不代表可选**（可能无法从代码确定）。
> 响应：`SchemaName` / `{key1, key2}` / `null` / `unknown`。
> 完整定义（含类型、枚举、nullable）以 `docs/api/openapi.yaml` 为准。

- 源码：`app/http/browser_session_routes.py`
- 路由数：5
- 鉴权分布：public 5

| Method | Path | 鉴权 | 参数 | 响应 | 摘要 |
|---|---|---|---|---|---|
| GET | `/space/browser-sessions/{session_id}` | public | path(session_id:str!); query(device_id:?, tab:?) | unknown | — |
| POST | `/space/browser-sessions/{session_id}/action` | public | path(session_id:str!); query(device_id:?); body(device_id:?, x:?, y:?, action:?, url:?, selector:?, text:?, wait_ms:?, key:?, tab:?) | unknown | 工作台手动浏览器操作（导航/后退/刷新/点击/输入等） |
| POST | `/space/browser-sessions/{session_id}/close` | public | path(session_id:str!); query(device_id:?) | unknown | — |
| GET | `/space/browser-sessions/{session_id}/handoff` | public | path(session_id:str!) | unknown | 当前会话是否在等待用户完成页面操作（验证码/登录） |
| POST | `/space/browser-sessions/{session_id}/handoff/continue` | public | path(session_id:str!) | unknown | 用户完成页面操作后点「继续」：确认并唤醒等待中的 Agent |
