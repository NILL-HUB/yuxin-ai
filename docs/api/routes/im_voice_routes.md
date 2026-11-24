# im_voice_routes 路由

> 由 `api/scripts/api_contract.py` 从源码静态扫描生成，**禁止手改**。
> 重新生成：`python api/scripts/api_contract.py generate`；校验：`python api/scripts/api_contract.py check`。
>
> 参数写法：`loc(name:type!, ...)`；`!` 表示代码中明确必填，**无标记不代表可选**（可能无法从代码确定）。
> 响应：`SchemaName` / `{key1, key2}` / `null` / `unknown`。
> 完整定义（含类型、枚举、nullable）以 `docs/api/openapi.yaml` 为准。

- 源码：`app/http/im_voice_routes.py`
- 路由数：5
- 鉴权分布：public 5

| Method | Path | 鉴权 | 参数 | 响应 | 摘要 |
|---|---|---|---|---|---|
| POST | `/im/dingtalk/webhook` | public | query(timestamp:str, sign:str) | {replies} | — |
| POST | `/im/feishu/webhook` | public | — | {replies} | — |
| POST | `/im/line/webhook` | public | — | {replies} | — |
| GET | `/im/whatsapp/webhook` | public | query(hub.mode:?, hub.verify_token:?, hub.challenge:?) | unknown | — |
| POST | `/im/whatsapp/webhook` | public | — | {replies} | — |
