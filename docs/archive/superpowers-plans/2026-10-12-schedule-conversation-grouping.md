# 定时任务会话：按任务聚合 + 日期展开 + 可续聊（含幽灵 app 根治）

> 状态：**已落地**（2026-10-12，提交 c1366679 / 3ed48433 / 2255b940 / 2fe22493 / d4152507）
> 验收：单次任务不进会话列表；多次任务聚合为一条卡（含频率）→ 展开日期 → 点进某次执行可看上下文并继续对话；可在会话里改进任务；幽灵 app 根治。

## 一、用户需求（原始描述）

1. 单次执行的定时任务**不用**出现在会话列表里
2. 多次执行（如每周五）的出现在会话列表，**按日期聚合展示**：列表上展示「XX 周五执行 XX 任务」
3. 点进去展开「10月1日、10月2日」这种日期列表
4. 点某一天 → 看**详细的执行上下文**
5. **回复任务、改进任务**与正常对话会话功能相同

## 二、现状（实测事实，决定方案形态）

| 事实 | 证据 |
|---|---|
| 每次执行新建一条 `invoke_from=schedule` 会话，`name` 由 prompt 派生 | `schedule_execution_service._create_schedule_conversation`；`conversation_service._generate_conversation_name_and_update` |
| **会话与任务零关联** | `schedule_task_run.message_id` 248 条**全为 NULL**、无 `conversation_id`；`conversation` 无 `schedule_task_id` |
| **once 任务执行后 task 与 runs 被物理删除**（回收站 7 天） | `_archive_once_task` → `RecycleBinService.delete_resource` → `physical_delete_schedule_task` 删 runs + task |
| 前端**无条件拦截**打开 schedule 会话 | `LayoutSidebar.vue:236,260`、`RecentConversationsGlobalPopover.vue:85,103`、`ConversationSearchView.openConversation` |
| 后端**能读**（只校验归属+未删除） | `conversation_service.get_conversation` / `get_conversation_messages_with_page` |
| 续聊有两处硬阻断 | `assistant_agent_service._resolve_assistant_agent_conversation` 的 `allowed_invoke_from` 为**全等**判定，默认只允许 `assistant_agent`；`/assistant-agent/chat` 在 HTTP 层不传 `invoke_from` |
| `chat()` 固定 `sync_active=True` | 续聊 schedule 会话会把 `account.assistant_agent_conversation_id` 切走（schedule 执行路径有 finally 恢复，普通请求没有） |
| **幽灵 app** | `.env` `ASSISTANT_AGENT_ID=08c1d69d-…` 在 `app` 表**不存在**；迁移 `k5f6a7b8c9d0` 注释写明「小钰」是**权威解析键**本应存在，其改名 UPDATE 静默匹配 0 行不报错；`ASSISTANT_AGENT_ID` 另有 4 处**绕过解析器**直读（`conversation_service:755/1357`、`a2a:67/114`、`conversation_routes:49`） |
| 前端已有可复用交互 | `space/schedules/ListView.vue:135-154, 277-417`（展开行 + 惰性加载） |

## 三、改动清单

### A. 幽灵 app 根治（前置）
1. **seed 迁移**（幂等，仿 `k5f6a7b8c9d0`）：不存在「小钰」时插入 `app` 记录
   - `account_id=NULL`（平台级，模型注释支持；`app.account` 各处有空值守卫）
   - `status=draft`（零对外能力：不生成 token、`/web-apps` 不可用）
   - `is_public=False`（不进 Agent 池 `agent_pool_service:81` / 公共索引 `upsert_public_app`）
2. **收敛 5 处 env 直读 → 权威解析器**：两处列表补 app_ids 用 `try_resolve_assistant_agent_app_id(self.db)`；A2A 两处同；`conversation_routes:49` 传参与 service `assistant_agent_id` 形参**一并删除**
3. **解析器加固**：env 兜底前**校验该 id 对应 app 是否存在**，不存在则 warning 并继续按名称解析 → 幽灵 id 不再静默生效

### B. 数据关联
- `conversation` 加 `schedule_task_id`（关联活跃任务）+ `schedule_trigger_type`（**快照**，once 排除用；任务删除后仍可判断）+ 复合索引
- `_create_schedule_conversation(account, task)` 写入两列（唯一调用点 `_run_assistant_chat`）
- **不加** `schedule_task_run.conversation_id`（会话侧已自包含，避免双写漂移）

### C. 后端接口
- 新增 `GET /conversations/schedule-groups`：按 `schedule_task_id` 聚合（过滤 `trigger_type <> 'once'` 且 `schedule_task_id IS NOT NULL`）→ 任务名/频率/执行次数/最后执行 + 按**业务时区**分组的日期列表（每天 count + 当天最近会话 id）
- 新增 `GET /conversations/schedule-groups/<task_id>/runs?date=`：某天执行明细（时刻 + 问/答摘要 + conversation_id）
- **契约变更**：`/conversations/recent` 不再返回逐条 schedule 会话（由任务卡承载）→ 影响 3 处前端入口 + 3 个 spec

### D. 放开读取与续聊
- `allowed_invoke_from` 由**全等**改为**允许集合**（默认 `{assistant_agent}`）；读消息放开到 `{assistant_agent, schedule}`；核对现有 3 个调用方
- `chat()` 落 `Message.invoke_from` 以**会话自身来源**为准
- `sync_active` 仅当会话是 `assistant_agent` 时才切换账号助手会话指针

### E. 「改进任务」工具
- 新增 builtin 工具 `update_scheduled_task`（服务层 `update_task` 已齐备）：改 `prompt`/`cron_expression`/`name`/`enabled`
- 四件套（py + yaml + positions.yaml + `__init__.py`）+ `providers.yaml` 登记核对 + 助手工具白名单
- 工具描述内置纪律：改前先 `list` 确认目标、改后复述"改前→改后"

### F. 前端
- schedule 会话改为**任务聚合卡**（「早间行业新闻 · 每天 09:00」）→ 就地展开日期 → 当天执行 → 点某次进会话（可续聊）
- **三处入口一致**：`LayoutSidebar`、`RecentConversationsGlobalPopover`、`ConversationSearchView`
- i18n 新增键 zh/en 成对；同步 3 个受影响 spec

### G. 历史数据
- 迁移**不回溯**：270 条孤儿会话（`schedule_task_id IS NULL`）不进聚合列表、不再显示"点了弹提示"的卡片；**数据保留不删**

## 四、明确不做
- once 任务的运行记录保留（归档即删是既有设计）→ 结果靠**站内通知**（`_finish_run` 已在推送）+ 会话数据
- 不改 `/conversations/recent` 的"混排最近会话"定位

## 五、全局自检（每步收尾必做）
1. **影响面**：新增/改名/改签名的符号全仓搜引用（排除 `api/test/**` 与文档），逐个核对 —— 重点：`allowed_invoke_from` 语义、`chat()` 消息来源、`sync_active` 条件、`_create_schedule_conversation` 签名、`assistant_agent_id` 参数删除、`/conversations/recent` 契约
2. **死代码清理**：`conversationNotOpenable` i18n 键（引用清零后删）、`assistant_agent_id` 形参、前端 schedule 逐条分支与样式、后端 `GetRecentConversationsResp`（零引用死代码）；删前确认无字符串反射/注册表/YAML 动态引用
3. **连带断链修复**：A 后确认列表 `app_name` 有值、A2A 排除正确；D 后确认 `approval_resume`/`realtime_voice` 等其它 `chat()` 调用方未受影响；迁移用 `graph_guard.py` 校验单 head/无环/无悬空/revision 唯一
4. **无套娃兼容**：不写"新字段空则回退旧字段"；幽灵 app 走**收敛**（5 处 → 1 处权威）
5. **文档同步**：`docs/prd/modules/03-orchestration-infra.md`、`product-vision.md`、必要时 `docs/README.md`

## 六、执行顺序与验证
1. A → B → C → D → E → F → G，每步独立提交
2. 单测：聚合查询、once 过滤、续聊放行、`sync_active` 不变、update 工具、解析器拒绝幽灵 id
3. **真机端到端**：建"每分钟"任务跑几次 → 聚合卡 → 展开日期 → 点进会话 → 续聊 → 让 Agent 改任务（内容+频率）→ 回查任务已变；单次任务确认不进列表；助手会话与 A2A 委派回归正常
4. 全量回归（后端 + 前端）+ 重建 UI 后浏览器复核
