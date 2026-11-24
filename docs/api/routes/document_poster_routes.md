# document_poster_routes 路由

> 由 `api/scripts/api_contract.py` 从源码静态扫描生成，**禁止手改**。
> 重新生成：`python api/scripts/api_contract.py generate`；校验：`python api/scripts/api_contract.py check`。
>
> 参数写法：`loc(name:type!, ...)`；`!` 表示代码中明确必填，**无标记不代表可选**（可能无法从代码确定）。
> 响应：`SchemaName` / `{key1, key2}` / `null` / `unknown`。
> 完整定义（含类型、枚举、nullable）以 `docs/api/openapi.yaml` 为准。

- 源码：`app/http/document_poster_routes.py`
- 路由数：3
- 鉴权分布：user 3

| Method | Path | 鉴权 | 参数 | 响应 | 摘要 |
|---|---|---|---|---|---|
| GET | `/documents/{document_id}/play-url` | user | path(document_id:str!) | unknown | 素材可播放直链（签名 URL）——时间轴预览播放器用 |
| GET | `/documents/{document_id}/poster` | user | path(document_id:str!); query(at:str) | unknown | — |
| GET | `/documents/{document_id}/poster-strip` | user | path(document_id:str!); query(start:str, duration:str) | unknown | 片段多帧胶片条（时间轴块底图）：?start=<秒>&duration=<秒> |
