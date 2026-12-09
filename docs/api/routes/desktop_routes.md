# desktop_routes 路由

> 由 `api/scripts/api_contract.py` 从源码静态扫描生成，**禁止手改**。
> 重新生成：`python api/scripts/api_contract.py generate`；校验：`python api/scripts/api_contract.py check`。
>
> 参数写法：`loc(name:type!, ...)`；`!` 表示代码中明确必填，**无标记不代表可选**（可能无法从代码确定）。
> 响应：`SchemaName` / `{key1, key2}` / `null` / `unknown`。
> 完整定义（含类型、枚举、nullable）以 `docs/api/openapi.yaml` 为准。

- 源码：`app/http/desktop_routes.py`
- 路由数：9
- 鉴权分布：public 5、user 4

| Method | Path | 鉴权 | 参数 | 响应 | 摘要 |
|---|---|---|---|---|---|
| GET | `/app-update-manifest` | public | — | unknown | App 更新门控清单（公开、无鉴权） |
| GET | `/client-downloads` | public | — | unknown | 返回桌面客户端 / Android App 的下载信息（公开、无鉴权） |
| GET | `/desktop-config` | public | — | {api_origin, api_prefix, app_name} | 返回桌面客户端连接地址：优先 admin 配置的 api_origin（desktop_client_config 表）， |
| GET | `/desktop/devices` | user | query(include_revoked:?) | unknown | 列出当前账号已注册的桌面设备（token 脱敏） |
| POST | `/desktop/devices/register` | user | body(device_id:?, bridge_origin:?, bridge_token:?, name:?, platform:?, os_name:?, os_version:?, arch:?, client_version:?) | unknown | 桌面端登录后注册设备：上报 bridge 地址与访问 token（服务端加密存储） |
| PATCH | `/desktop/devices/{device_id}` | user | path(device_id:str!); body(name:?, is_default:?) | unknown | 更新设备展示名 / 默认标记（重命名、设为默认；仅限本人设备） |
| POST | `/desktop/devices/{device_id}/revoke` | user | path(device_id:str!) | {revoked} | 吊销设备：吊销后服务端不再向该设备转发本机操作 |
| POST | `/desktop/gateway/result` | public | body(result:?, device_id:?, request_id:?, ok:?, error:?) | {accepted} | 设备网关结果回传（设备侧调用）：Bearer = 该设备的 bridge_token |
| GET | `/desktop/update-manifest` | public | — | unknown | 返回更新推送门控清单：{enabled, feed_url} |
