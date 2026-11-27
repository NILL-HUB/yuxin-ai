# home_misc_routes 路由

> 由 `api/scripts/api_contract.py` 从源码静态扫描生成，**禁止手改**。
> 重新生成：`python api/scripts/api_contract.py generate`；校验：`python api/scripts/api_contract.py check`。
>
> 参数写法：`loc(name:type!, ...)`；`!` 表示代码中明确必填，**无标记不代表可选**（可能无法从代码确定）。
> 响应：`SchemaName` / `{key1, key2}` / `null` / `unknown`。
> 完整定义（含类型、枚举、nullable）以 `docs/api/openapi.yaml` 为准。

- 源码：`app/http/home_misc_routes.py`
- 路由数：41
- 鉴权分布：user 32、public 9

| Method | Path | 鉴权 | 参数 | 响应 | 摘要 |
|---|---|---|---|---|---|
| GET | `/account/action-grants` | user | — | unknown | 用户可见的后果授权（读/本机写/对外发送/花钱/删除） |
| PUT | `/account/action-grants` | user | — | unknown | 更新后果授权；资金类开关不改变「必须确认」策略 |
| GET | `/account/tool-grants` | user | — | {list} | 用户级「以后不再询问」授权列表（按工具，非工具清单展示） |
| DELETE | `/account/tool-grants/{tool_name}` | user | path(tool_name:str!) | {revoked} | 撤销某个工具的「以后不再询问」授权（恢复逐次确认） |
| POST | `/account/undo` | user | body(conversation_id:?) | unknown | 撤销最近一步；下一步操作后该槽位已被覆盖（404） |
| GET | `/account/undo-current` | user | query(conversation_id:?) | null | 当前可撤销的最近一步（无则返回 null） |
| GET | `/analysis/{app_id}` | user | path(app_id:str!) | unknown | async 获取应用统计分析 |
| GET | `/goals` | user | query(status:?, limit:?) | {list} | 当前用户的长期目标列表 |
| GET | `/goals/{goal_id}` | user | path(goal_id:str!) | {progress} | 目标详情：基础信息 + 进展时间线 |
| POST | `/goals/{goal_id}/progress` | user | path(goal_id:str!); body(note:?) | unknown | 记录一条目标进展 |
| GET | `/health` | public | — | unknown | async 健康检查接口（无需认证，探测数据库/缓存等依赖） |
| GET | `/healthz` | public | — | {service, status} | async 轻量存活检查（不探测外部依赖） |
| GET | `/home/intent` | user | — | GetIntentResp | async 获取用户意图识别结果 |
| GET | `/language-models` | user | — | unknown | async 获取全部语言模型提供商 |
| GET | `/language-models/{provider_name}/icon` | public | path(provider_name:str!) | unknown | async 获取语言模型提供商图标 |
| GET | `/language-models/{provider_name}/{model_name}` | user | path(provider_name:str!, model_name:str!) | unknown | async 获取语言模型详情 |
| GET | `/metrics` | public | — | unknown | async Prometheus 指标暴露（无需鉴权） |
| GET | `/notifications` | user | query(page:int, limit:int, type:?) | {list, paginator} | async 获取用户通知列表 |
| DELETE | `/notifications/{notification_id}` | user | path(notification_id:str!) | null | async 删除通知 |
| POST | `/notifications/{notification_id}/read` | user | path(notification_id:str!) | null | async 标记通知为已读 |
| GET | `/ping` | public | — | {pong} | async 心跳检查 |
| GET | `/proactive-feed` | user | query(page:int, page_size:int, status:?, scope:?, kind:?) | {list, page, page_size, total} | 获取小钰动态（默认全部状态，按时间倒序） |
| GET | `/proactive-feed/attention-count` | user | — | {count} | 待人处理数量（只算 confirm/execute/requires_action） |
| POST | `/proactive-feed/read-all` | user | body(kind:?) | {updated} | 把未读动态全部标为已读（可按类型） |
| GET | `/proactive-feed/settings` | user | — | {active_profile, auto_adjust, level, levels, quiet_hours, timezone} | 主动性档位（N2）：results_only / opportunities / autonomous |
| PUT | `/proactive-feed/settings` | user | body(timezone:?, quiet_hours:?, level:?, auto_adjust:?) | {auto_adjust, level, quiet_hours, timezone} | 更新主动性档位与静默时段（均可选，未传则保持原值） |
| GET | `/proactive-feed/stats` | user | query(days:int) | unknown | 用户视图：近 N 天小钰共判断多少次、展示多少、静默多少 |
| GET | `/proactive-feed/trust-stats` | user | query(days:int) | unknown | 信任账本可视化：近 N 天有用/没用计数 |
| GET | `/proactive-feed/unread-count` | user | — | {count} | 未读动态数（侧栏角标；只算用户可见的 unread） |
| POST | `/proactive-feed/{item_id}/dismiss` | user | path(item_id:str!) | unknown | 真正处理掉一条动态（知道了/不再提醒）：落 dismissed，刷新后不再出现 |
| POST | `/proactive-feed/{item_id}/feedback` | user | path(item_id:str!); body(action:?) | unknown | 信任账本：useful / not_useful / mute_kind |
| POST | `/proactive-feed/{item_id}/read` | user | path(item_id:str!) | unknown | 标记单条动态为已读 |
| GET | `/site/filing` | public | — | unknown | 公开站点备案信息（用户端页脚展示；管理员在全局控制配置维护） |
| GET | `/storage/local/{key}` | public | path(key:str!); query(download:?, exp:?, sig:?) | unknown | async 提供本地存储文件的 HTTP 访问（始终启用，支持运行时切换 local 后端） |
| GET | `/tags` | user | query(current_page:int, page_size:int, tag_type:?, search_word:?) | {list, paginator} | async 获取标签列表 |
| POST | `/tags` | user | body(name:?, description:?, tag_type:?) | {id} | async 创建标签 |
| GET | `/tags/dimensions` | public | — | GetTagDimensionsResp | async 获取标签维度 |
| GET | `/tags/hot` | public | — | GetHotTagsResp | async 获取热门标签 |
| GET | `/tags/{tag_id}` | user | path(tag_id:str!) | TagResp | async 获取标签详情 |
| POST | `/tags/{tag_id}` | user | path(tag_id:str!); body(name:?, description:?) | null | async 更新标签 |
| POST | `/tags/{tag_id}/delete` | user | path(tag_id:str!) | null | async 删除标签 |
