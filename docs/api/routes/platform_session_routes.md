# platform_session_routes 路由

> 由 `api/scripts/api_contract.py` 从源码静态扫描生成，**禁止手改**。
> 重新生成：`python api/scripts/api_contract.py generate`；校验：`python api/scripts/api_contract.py check`。
>
> 参数写法：`loc(name:type!, ...)`；`!` 表示代码中明确必填，**无标记不代表可选**（可能无法从代码确定）。
> 响应：`SchemaName` / `{key1, key2}` / `null` / `unknown`。
> 完整定义（含类型、枚举、nullable）以 `docs/api/openapi.yaml` 为准。

- 源码：`app/http/platform_session_routes.py`
- 路由数：6
- 鉴权分布：user 6

| Method | Path | 鉴权 | 参数 | 响应 | 摘要 |
|---|---|---|---|---|---|
| GET | `/platform-sessions` | user | — | {platforms, sessions} | 登录态列表（脱敏）+ 平台目录。绝不回传 cookie 或加密串 |
| POST | `/platform-sessions` | user | body(storage_state:?, platform:?, device_id:?) | unknown | 桌面端上报登录态（storage_state） |
| DELETE | `/platform-sessions/{platform}` | user | path(platform:str!) | {platform, removed} | 退出登录：删除登录态记录 |
| POST | `/platform-sessions/{platform}/expire` | user | path(platform:str!); body(reason:?) | unknown | 标记登录态失效（带登录态执行的任务判定 401/跳登录页时调用） |
| POST | `/platform-sessions/{platform}/qr` | user | path(platform:str!); body(clear:?, qr_image:?) | unknown | 桌面端上报登录二维码（data URL）或清除（{"clear": true}） |
| POST | `/platform-sessions/{platform}/verify` | user | path(platform:str!) | unknown | 记录一次成功校验（由带登录态执行的任务在成功时调用） |
