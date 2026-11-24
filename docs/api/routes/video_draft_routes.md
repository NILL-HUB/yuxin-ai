# video_draft_routes 路由

> 由 `api/scripts/api_contract.py` 从源码静态扫描生成，**禁止手改**。
> 重新生成：`python api/scripts/api_contract.py generate`；校验：`python api/scripts/api_contract.py check`。
>
> 参数写法：`loc(name:type!, ...)`；`!` 表示代码中明确必填，**无标记不代表可选**（可能无法从代码确定）。
> 响应：`SchemaName` / `{key1, key2}` / `null` / `unknown`。
> 完整定义（含类型、枚举、nullable）以 `docs/api/openapi.yaml` 为准。

- 源码：`app/http/video_draft_routes.py`
- 路由数：5
- 鉴权分布：public 5

| Method | Path | 鉴权 | 参数 | 响应 | 摘要 |
|---|---|---|---|---|---|
| GET | `/video-drafts` | public | query(limit:?, status:?, conversation_id:?) | {drafts} | — |
| GET | `/video-drafts/{draft_id}` | public | path(draft_id:str!) | unknown | — |
| PATCH | `/video-drafts/{draft_id}` | public | path(draft_id:str!); body(edits:?, change_summary:?) | unknown | — |
| POST | `/video-drafts/{draft_id}/render` | public | path(draft_id:str!) | unknown | 提交草稿渲染（**异步**：置 rendering + 派发 Celery，立即返回） |
| POST | `/video-drafts/{draft_id}/rollback` | public | path(draft_id:str!); body(version:?) | unknown | — |
