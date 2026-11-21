# 2026-11-20 实时语音接入与全面测试报告

> 非权威区（`docs/research/`）：本文是**某一时点的工作快照**，记录当时做了什么、验证到什么程度、有哪些已知边界。
> 系统现状以 `docs/README.md` 导航内的权威文档与代码为准。

## 0. 晨间摘要（白话版）

**一句话**：原来只能「录音→识别→回答→配音」的语音助手，现在换成了**豆包端到端实时语音**——像打电话一样能打断、能接话，聊到一半断开再打开还记得你（2 小时内）；遇到需要干活的事（查天气、记账、加待办）会自动交给小钰的任务能力执行，再用同一个声音念给你听。

**你能直接体验的三件事**：

1. **语音聊天**：首页输入框点麦克风 →「互动式对话」。说「你好小钰，我叫 XX」，断开再打开问「我叫什么」——它记得。
2. **语音干活**：说「帮我记一笔，今天午饭花了三十」或「帮我加个待办：明天买牛奶」，账本/待办里会真的多一条（文字对话里也能查到）。
3. **换音色先试听**：管理后台 → 系统配置 → 全局控制配置 → 实时语音 → 音色 ID 旁边有「试听音色」按钮，不满意直接改。

**顺带修掉的老毛病**：待办「记了又查不到」、生成图片后整轮报错、前端 6 处类型错误、设备离线时回收站刷屏报错、Redis 抖动时通知页白屏。

**需要你知道的**：语音功能要花钱（豆包按 token 后付费），目前只记录了用量、还没有计费；说话用的小钰音色是 `saturn_zh_female_keainvsheng_tob`（年轻少女），想换成「音色设计」的专属声音，需要先去火山语音控制台购买对应资源包。


## 1. 交付概览

| 类别 | 内容 | 状态 |
|---|---|---|
| 豆包端到端实时语音（S2S） | 协议编解码、WebSocket 客户端、服务集成、任务转交、上下文延续、用量留痕 | ✅ 真实链路跑通（含音频回灌） |
| admin 配置 | `global_control_config.realtime_voice`（Key 加密/掩码/枚举校验）+ 前端卡片 | ✅ 浏览器实测 |
| 前端语音坞 | PCM 流式播放、barge-in、`rt.agent` 文本、不再插入孤立用户消息 | ✅ 假麦克风端到端实测 |
| 能力扩展 | 新增 `ledger` 个人记账工具（四件套 + 工厂契约） | ✅ Agent 写入/查询实测 |
| 模型资源 | 修正魔搭 provider base_url + 接入 `Qwen/Qwen3.8-27B`、`DeepSeek-V4.1-Flash-1017` | ✅ 经系统凭证调用 200 |
| Bug 修复 | 7 项（含 2 个硬断链：工具工厂、SC2.0 人设字段） | ✅ 均附测试 |

## 2. 语音链路（架构见 `prd/architecture-design.md` §5.8）

### 2.1 实测证据

| 场景 | 结果 |
|---|---|
| S2S 连接与会话 | `wss://openspeech.bytedance.com/api/v3/realtime/dialogue` + `X-Api-Key`（**不带旧版 `X-Api-App-Key`，带上是 403**） |
| 文本→语音 | `ChatTextQuery` → 7.18s 音频（344,630 bytes PCM24k），`sentence_duration` 与字节数吻合 |
| 音频→识别 | 16k PCM 回灌 → `ASRResponse` 文本正确 |
| 任务转交 | 「帮我查一下明天北京的天气」→ `VoiceIntentRouter` 判 task → 打断 S2S → Agent 执行（联网结果）→ `ChatTTSText` 播报（实测 73KB PCM） |
| 跨连接记忆 | 「我叫林小雨」→ 断开重连（同 dialog_id）→「我叫什么名字」→「你叫林小雨呀」 |
| 多轮语音 | 3 轮：问候/回忆名字/查天气，`rt.transcript`+`rt.pcm` 均正常，无 error 帧 |
| 浏览器端到端 | Edge + `--use-file-for-fake-audio-capture`：坞内出现用户文本与助手回复「怎么了？是遇到什么不开心的事了吗？」 |
| 用量落库 | 三轮真实语音 → `billing_usage_event` 3 行（如 396/1370 tokens，cost=0 留痕） |

### 2.2 关键坑与修复

1. **SC2.0 人设字段**：`bot_name/system_role/speaking_style` **只对 O 版本生效**；SC2.0 必须用 `dialog.character_manifest`。未修时模型自称内置角色「夏栀」，修后「我是小钰呀」。
2. **库层 WS 心跳**：豆包网关不回 ping 帧，`websockets` 默认心跳会在长任务（Agent handoff）期间判 keepalive timeout → 已设 `ping_interval=None`，靠 `input_mod=keep_alive` 保活。
3. **空闲超时**：不推流超过阈值返回 `52000042 DialogAudioIdleTimeoutError` → 静默重连（1s 退避），前端只看到回到 listening。
4. **音色可用性**：`saturn_*`（SC2.0 角色音色）、`ICL_*`、`zh_female_*_uranus_bigtts` 实测均可；**音色设计**（`/api/v3/tts/voice_design`）需语音控制台购买「音色设计」资源并分配 `S_` speaker_id——实测四种格式（`S_yuxin01`/`S_20261120`/`S_abc123`/`S_yuxin2026`）均返回 `resource ID is mismatched with speaker related resource`，**确认是资源包授权校验、非格式问题**；购买后填入真实 `S_` id 即可（admin 音色字段已预留）。
5. **凭证归属**：语音控制台 API Key 与方舟 API Key 是两套；S2S 用语音 Key（`X-Api-Key`），方舟模型用方舟 Key（`VolcanoArk` provider）。

## 3. 工具与能力

### 3.1 新增 `ledger`（个人记账）

- 动作：`add/query/list/delete`；金额按**分**整数存储；口语类别归一（打车→交通）；时区跟随 `runtime_limits.app_timezone`；账号隔离键 `agent:ledger:<account_id>`。
- 实测：`tools=['ledger']` 写入后查询返回「这个月打车 18 元」，Redis 键带账号 ID。

### 3.2 两个硬断链（已修）

| 断链 | 现象 | 根因 | 修复 |
|---|---|---|---|
| 工具工厂不可调用 | 工具在目录里、模型申请后拿不到，日志 `builtin 工具未找到` | `dynamic_import(provider_pkg, tool_name)` 取包属性，`ledger_tool/__init__.py` 只导出类没导出同名工厂函数 | 导出 `ledger` 函数；文档补「provider 契约」 |
| 账号隔离失效 | 所有账号写入同一 Redis 键 | `todo` 工厂 `return TodoTool()` 丢弃 `build_builtin_tool` 注入的 `account_id` | 工厂透传 `**kwargs`；测试断言 |
| **部署坑** | 修完仍失败 | `BuiltinProviderManager` 是启动时 singleton；主对话在 Celery worker 执行，只重启 API 不生效 | **改工具后必须重启 API + 两个 Celery** |

### 3.3 魔搭 provider 修复

- `modelscope.default_base_url` 原为 `https://modelscope.cn/openapi/v1`（chat 404）→ 修正为 `https://api-inference.modelscope.cn/v1`。
- 可用模型（实测 200）：`Qwen/Qwen3.8-27B`、`deepseek-ai/DeepSeek-V4.1-Flash-1017`；已通过 admin 模型池登记（tier 1，compatible_api=openai）。

## 4. 其他修复

| 问题 | 修复 |
|---|---|
| 图片生成后整轮 400 `media_fetch_failed` | 图片输入统一内联为 data URI（4MB 上限/压缩到 1280px/32 条缓存）；历史图片不可达则丢弃；文本裸 URL 脱敏；模型调用层对 media 400 剥离媒体重试一次 |
| 图片产物 URL 提取带 JSON 尾引号 | 提取后去尾 `"' ] }` |
| 待办跨会话查不到 | 隔离键改由账号权威决定（`_resolve_board`），board_id 降级为清单名 |
| 前端类型漂移 6 处 | `GlobalControlConfigs` 补 home_routing/分段字段；MemoryTimeline 类型收敛 models；WidgetChatView 漏解构 `loading`（语音转写 loading 永不生效）等 |
| 回收站到期销毁刷 ERROR | 设备离线类错误降级为「延后重试」warning |
| 语音轮次插入孤立用户消息 | 不再向主消息列表插用户消息；坞内展示 `rt.agent` 助手文本 |
| 首页文案停留在旧「AI 原生应用开发平台」定位 | 前端 hero/默认介绍/输入框占位、后端 `intent_recognition_prompt` 操作标识符、`assistant_agent_introduction` 第 3 条、`DEFAULT_INTENT` 兜底五处收敛为小钰助理定位；删除 function call / 垂直 Agent / 后端能力代码等开发者术语（`a7a4d796`、`58519b8d`，截图验证） |
| HomeView 测试漂移（2 项） | 断言补第 7 参 `startsNewConversation`；测试改为「load 后填充 messages」而非预置（预置会命中「初始化已有消息跳过重载」守卫） |
| `schedule_task_run.message_id` 死列 | 写迁移 `b7c6d5e4f3a2` 删除 + 删模型字段（`bee6bc2c`）；删列后必须重启 api/celery（旧 model 缓存会 500） |
| L2 `running` 僵尸无收敛 | `parse_profile.tier2` 增 `started_at`/`finished_at`；未超时重复触发 409、超 30 分钟自愈（`9f2ed333`） |
| 渲染云端回退默认值与配置矛盾 + 派发到无人消费队列 | `_cloud_fallback_enabled` 兜底默认从 True 改为 False（与 `config.RENDER_CLOUD_FALLBACK_ENABLED` 对齐）；新增 `_render_worker_online()`（inspect active_queues，30s 缓存）在显式开启云端回退时确认消费者，否则返回可读「云端渲染服务未部署」（`cbc62123`） |
| 零余额新人首句卡在「小钰正在思考」（0 算力新号实测） | 后端余额拦截 error 帧缺 `observation`（前端契约字段）→ 正文空白；补发同文案 `agent_message` 又导致修复后显示两遍。已补 observation + 前端同文案去重（`8a7c93ba`），实测提示立即出现且只一遍 |

## 4.0 语音链路延迟（本机实测，音频回灌）

| 指标 | 实测 | 说明 |
|---|---|---|
| ASR 首字延迟 | **0.02s** | 音频推完即出转写（流式 ASR） |
| TTS 首包延迟 | **1.23s** | 从说完到听到第一段声音（豆包宣称约 1s 级） |
| 整轮完成 | **3.52s** | 4 秒左右的完整问答往返 |

结论：闲聊链路达到「像打电话」的响应水平（首响 < 1.3s）；任务型请求因 handoff 到 Agent 会到数十秒（由 Agent 执行时长决定），属于设计取舍。

## 4.1 接口性能基线（本机 Docker，5 次采样）

| 接口 | p50 | p95 |
|---|---|---|
| /account | 20ms | 35ms |
| /account/balance | 20ms | 38ms |
| /conversations/recent | 54ms | 70ms |
| /space/files | 30ms | 32ms |
| /space/knowledge-bases | 19ms | 44ms |
| /schedule-tasks | 15ms | 31ms |
| /work-items | 12ms | 17ms |
| /proactive-feed | 20ms | 42ms |
| /account/tool-grants | 18ms | 27ms |
| /notifications | 8ms | 37ms |

结论：元数据接口全部 < 70ms（p95），慢的部分集中在 LLM 往返（22–98s 常见），非后端查询。

**改动后复测（2026-11-20 16:15，5 次采样）**：/healthz p50 12.6ms、/account 11.6ms、/account/balance 10.0ms、/schedule-tasks 9.5ms、/space/knowledge-bases 11.0ms、/notifications 8.0ms——**无退化**。/health（深度探针：DB/Redis/pgvector/Celery 四项）p50 1009ms，其中 1s 来自 Celery `inspect` 往返（超时设计），四个组件均 `healthy`；存活探测请用 `/healthz`（12ms）。

## 4.1.1 长语音（15 秒连续说话）

15.1s 连续语音 → 176 条流式 ASR 增量、final 文本完整、回复 1.48MB PCM、`turn-complete` 正常。S2S 由服务端 VAD 判停，不走 pipeline 的 30s 上限。

**并发隔离**：同一账号两个 session 同时建连（A 问天气 / B 要笑话），transcript 各自正确、PCM 分别 30KB/44KB，互不串扰。

## 4.2 鉴权与越权（6 项全部符合预期）

| 场景 | 结果 |
|---|---|
| 无 token 访问 /account、/conversations | 401 |
| 用户 token 冒充他人 account_id | 403 |
| 用户 token 访问 /admin/models | 403 |
| admin token 访问用户端 /account | 403（管理员与用户账号隔离） |
| 用户 token 删除不存在/他人会话 | 404 |

## 4.3 边界输入与并发（13 项）

| 输入 | 结果 |
|---|---|
| 空 query | 400「用户提问query不能为空」 |
| 超长 query（5 万字）/ 特殊字符 / emoji | 200（不崩，LLM 侧自行截断） |
| 非法及超大 page_size | 已钳制（`page_size=100000` 只返回正常条数，**本轮修复**） |
| 超长定时任务名（5000 字） | 400「任务名称过长（最多 100 字）」（**本轮修复**：此前暴露 psycopg2 原始错误） |
| 超大文件上传 21MB | 413（nginx 限制，正确） |
| 非法 UUID 路径 | 404「接口不存在」（可接受，路由层默认） |
| 并发 10 个 /conversations/recent | 全部 200 |

## 4.4 A2A（Agent 对外网关）

- `GET /.well-known/agent-card.json` → 200（`Yujianwo AI Gateway`，url `/a2a`，1 skill）。
- `POST /a2a`（JSON-RPC `message/send`）→ 200，`TASK_STATE_COMPLETED`，Agent 返回文本。
- 身份说明：`message/send` 委派到 `route_public_agents`（公共 Agent 路由），实测命中「通用助手」（其 prompt 自定名「小智」），其余公共 Agent 还有「知慧/码匠」等——身份随选中 Agent，非文案漂移；若要对 B 端统一「小钰」身份，需调整公共 Agent prompt 或 A2A 路由策略。

## 4.5 主动式 Agent（事件 → 决策 → feed）

- 直接注入 `ProactiveEvent(kind=quota, is_result=True)` → `ingest` 返回 `{action: "feed"}`，feed 出现未读条目。
- **闭环实证**：定时任务「冒烟-定时执行验证」执行完成后，`proactive_feed` 自动出现
  `schedule_result` 条目「定时任务…已完成」——调度 → Agent 执行 → 主动投递全链贯通。

## 4.5.1 数据保留任务（止损 341MB）

`message_agent_thought` 表膨胀到 **409MB / 4.5 万行**，且最小 `created_at` 是 4 个月前——每日 04:40 的
`cleanup_expired_agent_thoughts` 一直失败：`WHERE jsonb_array_length(message) > 0` 对 **object 类型的 jsonb**
报 `cannot get array length of a non-array`，整任务异常→retry，**90 天删除与 7 天瘦身从未执行**。

修复（CASE 短路：`jsonb_typeof='array'` 才取长度，否则 0）后单次执行：**slimmed 33554 / deleted 3420**；
`VACUUM FULL` 后表 **409MB → 68MB**。

## 4.6 运行时资源观察

Docker VM 内存上限 **5.79GiB**，容器实测占用：api 0.99GB、celery 1.57GB、redis 0.72GB、ui 0.17GB、其余 ~0.2GB（合计约 3.6GB）。夜间出现 Redis/Neo4j 容器反复重启（`Cannot receive from redis`、`defunct connection`），与「内存接近上限 + 宿主同时跑 Vite dev」一致，属环境侧压力而非代码缺陷；通知页/记忆召回均已有降级（本轮修复通知 500）。建议把 Docker VM 内存上调或清理残留 node/vite 进程。

Redis 侧：`used_memory` 725MB、**`maxmemory=0`（无上限、无淘汰策略）**，键构成 82% 是 ReJSON-RL（checkpoint 类）、另有 1438 个字符串（如 `memory:lexical_index:*` 47KB）。生产建议设 `maxmemory`（如 2GB）+ `volatile-lru`（只淘汰带 TTL 的键，避免误清 checkpoint/记忆索引），当前保持默认以免影响运行。

**checkpoint TTL 巡检**：扫描 `checkpoint:conv:*` 等三类键发现 **28099 个无 TTL（87%）**、3966 个有 TTL；新建会话验证新 checkpoint TTL≈259168s（3 天，配置生效），说明无 TTL 的是 TTL 配置上线前的历史键——已批量 `EXPIRE 259200` 补 3 天，3 天后自动回收，无需立即删除（避免误伤活跃会话）。

### 4.7 后台任务可靠性审计（全局归因，2026-11-20 15:35–16:05）

**根因**：L2 任务消息丢失暴露的不是单点问题，而是「用户可见产物 + 外部计费」类 Celery 任务普遍缺可靠性配置。审计全部 **47 个 `@shared_task`**（其中仅 8 个 `acks_late=True`）：

| 任务 | 原风险 | 处置 |
|---|---|---|
| `build_document_l2_task` | `acks_late=False`，worker 重启丢消息 → tier2 永久 running | `acks_late` + 幂等 + beat 巡检（`aec3dcc8`） |
| `talking_video_generate_task`（口播视频） | 同上 + **预扣不退**（任务从未执行则退费逻辑不跑） | `acks_late` + `already_settled` 幂等（`c140a2fb`） |
| `bailian_video_generate_task`（AI 视频） | 同上 + **提交后进程崩溃则无任何记录** | `acks_late` + outbox（先落库占位再外调）+ 同消息幂等 + poll 跳过空 task_id（`c140a2fb`） |
| `render_composition_task` | 已有 `acks_late=True` | ✅ 无需改 |
| `video_edit_tasks` | 已有 `acks_late=True` | ✅ 无需改 |
| `run_assistant_agent_chat` / `run_external_chat` | 显式 `acks_late=False` **是有意设计**（重跑会重复回答/重复计费），已有 `cleanup_stale_chat_runs` 周期收敛僵尸 run + 用户可重新发送 | ✅ 保持，属「不重跑 + 巡检」模式 |
| 其余（清理/同步/轮询类） | 幂等或下个周期重跑即可 | ✅ 无需改 |

**统一模式（单一权威）**：`acks_late=True` + 幂等键（结算事件 / message_id / 状态机）+ 必要时 outbox 先落库，再外调；对话类例外用巡检收敛。

### 4.8 用户指定四块实战实测（2026-11-20 16:46–19:05）

> 用户反馈「语音还有问题、小钰主动能力和 admin 主动式 agent 问题不少、新组件模式是否真能工作还是 0 真实测试」。逐块实测结论如下。

**A. 工作流组件模式（wf_ 工具）—— 修前完全不可用，修后可用**
- 诊断链：`workflow_component_call` 表 **0 条**；已发布工作流「多语言翻译」绑定的应用「多语言翻译」运行时工具池 **0 个 wf 工具**。
- 根因：运行时读 `app_config_version`（draft 快照），历史应用只回填了旧主表 `app_config`，draft 的 `workflows` 为空；且两份存储元素格式不同（主表对象 `[{id,name}]` vs draft 期望 UUID 数组），直接复制会抛 `Workflow.id.in_([dict])` 绑定错误。
- 修复：迁移 `d0e1f2a3b4c5`（回填 + 归一，另修复 1 个同样被污染的应用）；工具层失败原因可读化（`node_errors` + 不再报「缺少字段 translated_text」掩盖上游 LLM 故障）。
- 实测：适配器直调 **3/3 成功**（`{'translated_text': 'Hello, world'}`）；工具装配 probe 显示 `tools: ['wf_translation_workflow']`；Agent 对话端到端两轮均正常完成（9 条 agent_message、agent_end），但**模型未实际调用 wf 工具**——指挥官把「用翻译工作流翻译」判定为「派给翻译池 Agent、匹配翻译专长模型」（`needs_agent=true`），子代理使用自己的工具池，App 绑定的 wf 工具因此未被选中。属**调度策略**（组件存在且可执行），若希望应用对话中优先用自有组件，需在指挥官提示词/工具目录中显式声明「App 已绑定工具优先」，属后续优化项。

**B. 小钰主动能力（proactive）—— 完整链路实测通过**
- 链路：`beat`（每日 3:00 `run_daily_consolidation` / 事件点）→ `run_source(quota|goal_stalled|membership_expiry|storage_quota)` + device/recycle/document 事件点 → `ingest`（预筛/预算）→ 决策 → `proactive_feed` 落库 → 用户面未读。
- 实测（0 算力 + 会员将到期账号）：`quota → {action: confirm}`、`membership_expiry → {action: confirm}`；用户面 `unread-count=2`、`feed total=2`、`stats.by_decision={confirm:2}`；测试数据已清理、账号余额已恢复。
- 顺带修统计口径：`by_decision` 原把 17 条影子记录（`user_model_suggestion`，不经决策）显示成 `unknown`，全局面板看起来像「18 次未知决策」；现归入 `shadow`（`unknown` 从 18 降到 1）。

**C. 管理端主动式 Agent —— 后端可用，前端缺入口**
- `POST /admin/agents/<id>/chat` 实测：运维 Agent 正确回答能力边界（只读治理内置工具/schedule/audit，变更走 supervised 草稿）。
- 定时/主动链路实测：`POST /admin/schedule-tasks` 带 `admin_agent_id` 创建 → `run-now` **19s 成功**，Agent 真实调用 `admin_builtin_tool(list)` 并回答「106 个内置工具全部启用、覆盖 45 个 provider」，`result_summary` 落库。
- **缺口（已修 `7b1ae0fa`）**：管理端 Agent 工作台按设计只在移动端；`MobileAdminSchedules` 原只有列表/启停/立即运行、**没有创建**，用户端向导的 `admin_agent_id` 选项又因权限死锁不可达（普通用户 `listAgents` 403，管理员被 realm 禁止访问用户端接口）→ `schedule_task.admin_agent_id` 历史 0 条。已在移动端补「新建任务」表单（选 Agent + 名称 + 指令 + 6 段 cron），Playwright 移动视口实测：按钮出现 → 表单可见 → 创建成功入列表 → 0 console error。

**D. 语音 —— UI 语音坞浏览器实测（首次）**
- 用 Playwright + `--use-file-for-fake-audio-capture`（16k mono WAV，由小钰 S2S 自身 TTS 音频生成）驱动首页语音坞。
- 结果：语音坞能打开（「语音」→「互动式对话」）、状态进入 **正在聆听**、`rt.transcript` **收到 ASR 文本**并渲染「你说 …」；无 console error。UI → Socket.IO `/rt-voice` → 豆包 S2S 链路可用。
- 待确认：fake audio 注入的识别内容与预期 WAV 不一致（Chrome fake-capture 兼容性/服务端 dialog 上下文复用待进一步定位），不影响「UI 语音链路可用」结论。

**环境侧**：期间 Redis 重启 **8 次**（`Background saving terminated by signal 9` = BGSAVE fork 内存峰值被杀；重启后加载 35k 键耗时 **43.5s**，期间全部依赖 Redis 的功能不可用）；已重启 `llmops-celery-memory` 释放 1.1GB（1.31GB→234MB），建议上调 Docker VM 内存或降低 Redis 写入频率。

### 4.9 三角色实战 QA（用户方法论：非技术用户 × 管理员 × 观测者，真实历史数据）

> 要求：不造干净数据、不让真用户当小白鼠。用**现有账号的真实历史**（20+ 会话、账本、待办、产物、工作流、审计 2233 条）跑真实工作场景。

**A. 非技术用户视角（模糊大白话，同会话连续追问）**

| 用户原话 | 行为 | 判定 |
|---|---|---|
| 「我最近是不是花太多了？」 | 查账本 → 诚实说「只有 1 笔 38 元午饭，不是花太多是记得太少」+ 建议 + 安抚 | ✅ 优秀（不编数据、给可执行建议） |
| 「明天那个事别忘了」 | 结合记忆/待办上下文 → 「记着呢：明天 15:00 前交周报，已设明早 10 点提醒」+ 主动提议做周报初稿 | ✅ 优秀（真正接上了指代） |
| 「上次那个文件呢」 | 列出真实 3 个历史产物（生活小结 docx / 待办清单 docx / 猫咪图）+ 猜测「大概率是生活小结」 | ✅ 优秀（真实数据 + 澄清） |
| 「帮我写个东西发给老王」 | **不瞎写**，反问 3 件事：写什么/老王是谁/用什么渠道 | ✅ 优秀（缺信息先澄清） |

**缺陷（已修 `6f60f624`）**：首页标题「Hi，林小满」、开场介绍却写「Hi，朋友」——store 未加载时把兜底文案拍进了介绍缓存。

**B. 管理员视角（让 Agent 主动治理后台，不手调 API）**

| 指令 | Agent 行为 | 判定 |
|---|---|---|
| 「最近系统有啥不对劲的？」 | 自查审计+工具清单 → **主动发现 33 个工具「开着但没钥匙」**（11 个 provider 缺凭证）并给治理建议 | ✅ 优秀 |
| 「有哪些工具压根没人用？」 | 读 1863 条 tool_invocation 审计，区分「真没人用」与「凭证缺失用不了」 | ✅ 优秀 |
| 「帮我定个规矩：每天九点巡检异常」 | ①先如实说明「schedule_task 只有只读、我没写权限，不能假装建好」并给两个可行方向；②授权后产出**草稿**（cron/时区/巡检范围/留痕全给全）；③审批 apply 成功、任务落库、run-now 真实执行产出 2602 字巡检报告 | ✅ 闭环打通（supervised 草稿模式正确） |

**同时暴露并修复的 4 个断链（观测者角色）**：
1. **草稿阶段不校验参数** → Agent 用错字段名（`cron` 而非 `cron_expression`、缺 `prompt`）也能「成功」产草稿，人工 apply 时 400。修：起草前 `validate_payload`（`7b1036e2`）。
2. **工具结果无上限** → 一次 audit.list 结果（20 条）被整段拼进下一轮，prompt 达 **1,251,340 tokens**（超模型 1,048,576）→ 400；容器内复跑直接 **OOM**。修：`clamp_tool_result` 60k 字符上限，主链与管理端统一（`7b1036e2`）。
3. **审计自反膨胀** → 工具结果被写入 `audit_log.after_data`（单条 **25MB**），下次 audit.list 读回再写 → 指数膨胀。修：写入/读取双向 8KB 截断 + 定向清理历史巨行（`e4647171`）。实测 audit.list(20)：**53,795,126 → 34,526 字符**（1558 倍）。
4. **board 入参别名不一致** → Agent 传 `action`，实现只认 `action_filter`，过滤条件被静默忽略（**Agent 自己在巡检报告里指出**）。修：入口归一（`e4647171`）。

**C. 配置变更（DB，非代码，均为设计已有机制）**
- 运维 Agent 补 `schedule_task:create`（此前只有 read → 无法「定规矩」）；
- 运维 Agent 补 `budget_config.per_run_tokens=120000`（单次唤醒硬顶，此前空=不限制）。

### 4.10 第二批：真实工作场景 + 幻觉核查（2026-11-20 19:50–20:10）

| 用户原话（普通用户口语） | 结果 | 证据 |
|---|---|---|
| 「帮我把这周的消费记一下：周一打车26，周二超市130，周三咖啡18」 | ✅ 三笔全部落账（11-16 交通 26 / 11-17 购物 130 / 11-18 餐饮 18），日期映射正确 | ledger key 实读 4 条；回答汇总本周 212 元 + 分类合计 |
| 「我下周要去杭州出差，帮我梳理一下要准备什么」 | ✅ 2194 字清单（天气/穿衣/限行/酒店/打包），并**主动标注不确定项**（"本轮未查到可核实的时效数据，不编数字"） | 子代理真实调用 web_extract（weather.com.cn / qweather.com `ok:true`）+ 导出 docx 39KB |
| 「烦死了，今天什么都不顺」 | ✅ 129 字情绪承接（先接情绪、不硬给方案、不调工具） | thought 显示"按人格设定：先接住情绪" |
| 「把刚才说的那些整理成一个文档」 | ✅ 175 字 + `export_document` 产出「杭州出差准备清单_1123-1129.docx」39,955 字节 | 工具审计记录 |

**幻觉核查中发现的真问题（已修 `878a4a02`）**：出差那轮的**技能版检索**（`skill__web_research__search_web`，走云函数沙箱）报 `Network unreachable`、`gaode_weather` 未配置、`web_search` 全部供应商失败，但回答仍给出精确到 mm 的降雨、限行罚则、急事通次数、演唱会日期——属训练记忆填充的实时事实。已加「实时信息事实底线」（主提示词第 8 条 + web_search 失败/零结果的结构化 instruction），要求失败时先声明"没查到实时数据"且禁止补具体数字/日期/罚则/场馆。

**两条检索路径的现状（重要）**：
- `web_search` / `web_extract`（provider 直连 HTTP）：**可用**（本轮 `ok:true`，取到中国天气网/和风天气真实页面）；
- `skill__web_research__search_web`（技能：云函数沙箱执行）：**恒定失败**（`Errno 101 Network is unreachable`）——沙箱无出网，需在沙箱/VPC 侧开通；在此之前技能市场里依赖联网的技能都不可用（已登记）。

### 4.11 第三批：无数据/边界场景（诚实度核查，重点反幻觉）

| 用户原话 | 回答 | 判定 |
|---|---|---|
| 「帮我把上周那个会议纪要发我一下」（库里没有） | 「我先找一下…这一步需要在你的电脑上执行：请先在设备列表里选一台设备…**这一轮我先停在这里，不会绕开它硬做**」 | ✅ 诚实（不假装有文件、不编内容、明确要求执行位置） |
| 「你这周帮我做了几件事？」 | 真实统计：1 张图 + 3 个 docx = 4 件产出 + 1 条待办；**并主动补答上一轮**「我在文件中心翻了一遍，没找到会议纪要类文件…要么原件在你电脑/邮箱，要么叫了别的名字」 | ✅✅ 优秀（跨轮 + 真数据 + 承认没找到） |
| 「查一下我的快递 SF1234567890 到哪了」 | 「查了，没查到。顺丰返回『查无结果』…单号可能抄错（一般 12 位）/刚下单未录入」 | ✅ 诚实（不编轨迹、给排查方向） |

**结论**：无数据场景 3/3 全部如实说明，未出现编造。结合 §4.10 的"实时信息事实底线"，实时信息类幻觉已有提示词 + 结构化 instruction 双约束。

**UI 渲染复核**：单轮实测 45s 正常渲染（SSE 200、无 error、无 console 报错）；此前 QA 脚本"200s 未见回答"是模型响应慢（个别轮次 >200s，DB 落库时间晚于脚本超时），**不是前端丢帧**。期间补修一个图标注册遗漏（`icon-phone`，`249c85b6`）。

### 4.12 高密度数据场景（用户要求：「用户端数据太少，测不出真问题」）

**灌入的"用了三个月"真实感数据**（全部走工具真实存储格式，非伪造孤立表）：

| 数据 | 量级 | 说明 |
|---|---|---|
| 账本 | **277 笔 / 3 个月**（8/21–11/20） | 8 个标准类别：餐饮 123 / 购物 51 / 交通 49 / 医疗 17 / 娱乐 17 / 教育 11 / 居住 6 / 工资 3；含每月房租 3200、水电、工资；备注为真人语气 |
| 待办 | **25 条** | pending 14 / in_progress 5 / completed 6 |
| 定时任务 | **8 条** | 喝水/周报/信用卡/房租/体检/英语/季度复盘/生日，cron 全部合法 |
| 知识库 | **2 库 8 篇** | 工作资料（会议纪要/Q4计划/客户A需求/报价单）+ 生活资料（杭州攻略/菜谱/体检报告/装修预算），解析全部完成 |
| 记忆 | **40 条**（累计 108） | 偏好/事实/目标/项目/关系，1536 维向量（可真实召回） |

**用这堆数据测出的问题与修复（`0df9a0f6`）**：

| 场景 | 修复前 | 修复后 |
|---|---|---|
| 「我这三个月哪类花得最多？有没有异常大额支出」 | 「账本只给月/年汇总，单笔只看最近 5 笔，**拿不到逐笔明细，没法逐条对**」 | 精确输出三月各月支出（9 月 10,438.72 / 10 月 10,032.37 / 11 月 8,258.20）、类别排名（居住 10,014 / 购物 8,712.89 / 餐饮 3,387.89）、**异常波动**（教育 9 月 70.96 → 10 月 1,575.37，"是不是报了课"）、月度预测 |

改动：ledger `query` 支持 `start_date/end_date` 任意区间 + `by_month`（按月×类别聚合，自动剔除工资）+ 可按 `category` 小计；`list` 支持区间 + 类别过滤 + `limit`（默认 10/上限 50）；YAML 同步；测试 11 passed。**注意：内置工具改动后必须重启 Celery**（provider_map 启动时 singleton）。

**其余两项（高密度数据下的深度任务）**：

| 场景 | 耗时 | 结果 |
|---|---|---|
| 「我上次体检尿酸多少？要注意什么」（跨库检索） | 52.6s | ✅ 精确取出灌入文档内容（尿酸 428、血脂 3.8、维 D 偏低）+ 专业注意事项（限酒忌口/避免快速减重/症状警惕/3–6 月复查/800IU）+ 医学边界（"药别自己买"）+ 主动提议设定时复查 |
| 「根据账本和待办写 11 月月报并导出 Word」 | 72.2s | ✅ 工具链 `request_more_tools → todo → ledger → export_document`；产出 `2026年11月个人月报.docx` **40,556 字节**；数据准确（收入 12,655 / 支出 8,258.2 / 净结余 4,396.8 / 储蓄率 34.7%）；**主动发现可疑重复记账**（11/08 与 11/19 均有"手机壳和数据线"）并询问是否删除——核查为种子数据巧合（该备注共 6 笔），模型「先问不擅改」的行为正确 |

### 4.13 admin 角色数据密集治理（Agent 反向给系统挑毛病）

用真实审计（2300+ 条）、106 个工具、535 条路由日志让运维 Agent 做治理，三项指令全部如实交付，并**由 Agent 自己发现 4 个系统缺陷**：

| 指令 | Agent 行为 | 判定 |
|---|---|---|
| 「把压根没人用的工具先停掉几个，给我草稿」 | 选中 `stability`（enabled 但缺 STABILITY_API_KEY = 确定性死工具），产出 supervised 草稿并给回滚方式；**主动质疑口径**：「我拒绝用调用次数做依据——audit list 无过滤/无聚合，要覆盖 97 页才能统计」 | ✅ 草稿正确 + 主动报障 |
| 「这个月模型花了多少算力？哪个模型最贵？」 | 两次只读核查（audit overview 无 token/算力字段；audit list resource_type=model 返回 0）→ **如实说查不到**，指出「模型池/计费/成本板块未接入我」，并给出接入建议；不臆造动作名 | ✅ 诚实（无幻觉） |
| 「最近有没有异常登录或高风险操作？」 | ①指出**审计不记录 login/logout** → 无法回答"异常登录"，拒绝给"看起来正常"的结论；②从 2314 条里挑出 21 条账号类操作（QA 账号、来源 IP 172.18.0.1、curl UA），并发现历史 `status="weird"` 与非法 email 记录 | ✅ 诚实 + 主动发现 |

**Agent 发现的 4 项（处置）**：
1. **routing_log 断链**（已修 `967996a2`）：权限点 `routing_log:read` 存在但板块未登记——Agent 原话「策略已放开、执行未接入」。已补 `routing_log.list`（只读，复用 `RoutingLogService.page`），实测 Agent 可读 total=535 并自行给出「无降级」结论 + 数据口径局限（只看第一页 20 条）。
2. **audit 板块无聚合**（登记后续）：`audit.list` 只有分页没有 group by，「按工具调用次数排序」需翻 97 页；Agent 拒绝抽样冒充全量。建议加 `group_by`。
3. **历史脏数据误判**：`status="weird"` / 非法 email 是 2026-10-26 的历史审计快照（校验于 10-27 `b26acb61` 上线），当前 `admin_user` 已无非法状态——Agent 无法区分「历史快照」与「当前缺陷」，属认知局限，已在报告中说明。
4. **模型用量/成本查询缺板块**（登记后续）：admin agent 尚无模型池/计费/成本只读动作。

**顺带**：`memory/degradation_manager` 的 Neo4j 健康探测由「每次失败打完整堆栈」改为「状态切换才记一条」（Neo4j 重启期间 API 仍 200、降级生效，但原日志每 30s 刷堆栈会淹没真错误）。

### 4.14 改错账场景（高频需求）+ 顺带发现的运行态问题

**场景**（真实口语）：「我把午饭那笔记错了，38 块其实是 45 块，帮我改过来」

**修复前**：账本工具只有 add/query/list/delete —— 改错账只能"删了重记"；模型两次尝试都长时间无产出（run 长时间 `running`、`message.answer` 为空）。

**已修（`e7c3dfbb`）**：ledger 新增 `update`（改金额/类别/备注/日期，支持部分更新）；无 `entry_id` 时按「备注关键词/日期」匹配（`amount` 只作新值，不参与匹配，避免「把 38 改成 45」的歧义）；多条命中返回候选清单要求确认，**不擅自改**。测试 14 passed。

**顺带发现（登记）**：
1. **对话 run 偶发长时间 `running`**：改账两次请求的 run 停在 running（30 分钟僵尸清理阈值内），`message_agent_thought` 无记录（卡在第一帧之前）。worker 日志显示该轮前置阶段出现 `knowledge:user_memory:<account>` 工具 ID 被按 `knowledge:{kb_id}` 解析失败（WARNING，跳过不阻断），以及模型调用长耗时。建议：`agent_hard_runtime_seconds` 默认 0（无硬顶）在生产调成 3600，并排查 `knowledge:user_memory:*` 工具 ID 的生成方。
2. **`knowledge:user_memory:<account>` 解析失败**：`knowledge` 工具要求 `knowledge:{uuid}`，实际收到 `user_memory:<account>` → `UUID()` 失败 → 工具不加载（当前仅 WARNING，能力静默缺失）。

### 4.15 改账闭环与记忆检索工具（两类断链）

**A. 改错账（`d0b31761`）**
- 修前三种失败：①无 update 动作（只能删了重记）；②加引导前模型不查账、反问「有没有小票」并质疑「想把金额写高我不能做」；③加引导后确实查账，但反复翻页找「38 块那笔」用了 **209.7 秒**，还触发循环守卫（「账本查询重复次数太多被临时锁住」）。
- 修后：`match_amount` 按金额精确搜索（只给金额时**跨全部历史**，不被默认「本月」截断）+ 工具描述写明「先 list/query 找到那笔再 update；找不到如实说并问哪天，不要要小票/质疑动机」。测试 15 passed。

**B. 用户记忆检索工具（`8246727f`）**
- 断链：`tool_inventory_service` 把 `user_memory_retriever` 列为候选（tool_id=`knowledge:user_memory:<account>`），但加载器只认 `knowledge:{kb_uuid}` → UUID 解析失败、工具静默不加载（worker 日志反复 `knowledge_base_id 非法: user_memory:...`）。候选清单里「看得见」、申请后「加载不到」，主动记忆检索实际不存在。
- 修复：加载分支新增 `knowledge:user_memory:` 前缀 → 构造工具（复用 `recall_user_memory_for_chat`，与自动召回同一实现）；空结果明确给「没有与该问题相关的记忆」，异常降级为可读错误。测试 4 passed。
- 实测：「你还记得我喜欢什么颜色吗」30.3s 正确答「藏青蓝」（自动召回路径仍优先；工具作为主动检索补充）。

**运行态观察（登记）**：celery worker 启动基线内存 ~1.5GB（加载 106 工具/45 provider/embedding/faiss），非泄漏；改账长时间查询期间曾触发循环守卫（3/6 次）——措辞「被临时锁住」对用户不友好，建议后续改为「查询次数过多，我先停一下，请告诉我更精确的日期」。

### 4.16 知识库召回测试口径（`94c8e965`）

用 2 个库各 4 篇真实文档测 5 个查询：召回测试接口（`/hit`）原默认 `semantic`，**Top1 只对 1/5**（「尿酸高要注意什么」召回「杭州出差攻略」）。改为默认 `HYBRID`（与生产对话链路一致）后 **Top1 对 4/5**；「尿酸」仍被「家庭菜谱」挤到第二位——原因是 `/hit` 无 rerank，而对话链路有 rerank（此前 §4.12 的体检问答 52.6s 已正确答出尿酸 428，用户主路径不受影响）。结论：召回测试页应与线上同策略，避免误导"我的知识库好不好用"的判断。

## 5. 测试覆盖（本次新增/执行）

- 新增单测：协议编解码 9、意图路由 30+、线索会话配置 5、dialog 记忆 5、媒体剥离 5、图片内联 6、记账 8、工具 URL 提取 4、回收站延后 1、深度 todo 工厂 1。
- 回归：`test/internal/core`（agent/tools/memory/… 全量）+ `test/internal/lib` + 语音/配置/通知服务 **1811 passed / 7 skipped**（157s）；前端 `vue-tsc` 全绿、i18n parity 7 passed。
- API 冒烟（用户端）：account/balance/sessions/conversations/schedule-tasks/notifications/space/files/knowledge-bases/work-items/proactive-feed 全 200；`/memory/*` 403 privacy_locked（用户隐私锁，预期）。
- 场景实测：知识库上传+检索（score 0.48）、定时任务 CRUD、汇率、二维码、待办、文件读写、文档导出（docx 38KB 入产物）、审批挂起+取消、计费（6 credits，quota 130919→130913）、多轮上下文（8 轮后召回 CODE-100 成功）。

### 5.1 用户面能力矩阵（2026-11-20 13:20–13:59 复测，14/14 通过）

测试号「林小满」（`xiaobai@novice.local`，普通用户账号），经真实 HTTP `/assistant-agent/chat` 连续 14 轮，同一会话上下文；实际链路从 `message_agent_thought`（`event=agent_action`）核对，非仅凭回答推断：

| # | 场景 | 用户原话 | 耗时 | 实际链路 | 结果 |
|---|---|---|---|---|---|
| 1 | 记账写入 | 帮我记一笔，今天中午吃饭花了38块 | 143.4s | `ledger` | ✅ 写库（Redis `agent:ledger:<account>`，38 元/餐饮/午饭） |
| 2 | 记账查询 | 我今天一共花了多少钱？ | 153.6s | `ledger` | ✅ 38 元，1 笔 |
| 3 | 待办写入 | 帮我加个待办：明天下午3点前提交周报 | 124.7s | `todo` + `list_scheduled_tasks` | ✅ 已记录 |
| 4 | 待办查询 | 我现在有哪些待办？ | 50.1s | `todo` | ✅ 1 条，且主动提示可设提醒 |
| 5 | 时间 | 现在几点了？ | 125.3s | 直答（系统注入当前时间） | ✅ 2026-11-20 13:34 |
| 6 | 汇率 | 100 美元换成人民币大概是多少？ | 149.6s | `exchange_rate` | ✅ 6.69 × 100 = 669 元 |
| 7 | 计算 | 帮我算一下 1234 乘以 5678 | 49.8s | 直答 | ✅ 7,006,652 |
| 8 | 天气 | 今天北京天气怎么样？ | 152.6s | `web_search` | ✅ 晴/8℃/-2℃（未用 `gaode_weather`，见观察） |
| 9 | 联网搜索 | 帮我搜一下 DeepSeek 最新发布的消息 | 147.5s | `web_search` | ✅ 按时间列出 |
| 10 | 日程 | 明天早上9点提醒我开晨会 | 261.8s | `create_scheduled_task` + `list_scheduled_tasks` | ✅ 2026-11-21 09:00 一次性提醒 |
| 11 | 导出 | 把待办清单导出成 Word 文档 | 45.8s | `todo` + `export_document` | ✅ `待办清单_20261120.docx` 入产物库 |
| 12 | 跨轮记忆 | 我刚记的那笔钱是多少来着？ | 84.7s | `ledger` | ✅ 正确回溯 38 元午饭 |
| 13 | 自我认知 | 你都能帮我做什么？ | 64.9s | 直答 | ✅ 生活/工作/设备三类能力叙述 |
| 14 | 图片生成 | 帮我画一只橘猫在窗台上晒太阳 | 121.3s | `siliconflow_kolors_text_to_image` | ✅ 出图入附件卡（多供应商降级链路生效） |

补充验证（组合能力，同一会话追加一轮）：「根据我的待办和这个月的记账，帮我写一份本周生活小结，导出成 Word 文档」→ 172.9s，模型自动组合 `todo` + `ledger` + `export_document`，产出 `本周生活小结_20261116-20261120.docx`，数据引用准确（38 元、1 条待办）。**说明「数据 → 文档」这类复合任务无需新增工具，靠既有工具编排即可**。

观察项（非阻塞）：
- 天气场景模型选了 `web_search` 而非专用 `gaode_weather`——结果正确，但专用接口更省（搜索按次计价）。**当前高德 key 为占位符（§6 第 13 条），引导「优先高德」会先撞「未配置」再降级，故暂不引导**；待 key 补齐后再在工具描述中强化。
- 组合任务回答中提到「长期记忆里有一条进行中的任务」——上轮对话意图被记忆系统记为"进行中"任务，与账本不同步。属记忆写入语义偏乐观，会让用户误以为有未完成任务（后续可收紧记忆写入的「任务状态」表述）。
- 单轮耗时 45–262s，供应商波动为主因（详情见 §6 第 7 条）。

### 5.2 并发与停止（2026-11-20 14:09 复测）

| 场景 | 操作 | 结果 |
|---|---|---|
| 3 路并发（不同会话） | `POST /assistant-agent/chat/background` ×3 同时提交，轮询终态 | 3/3 `completed`，各自 39s 内完成，答案分别正确（自我介绍/今日建议/冷笑话），无串话、无 5xx |
| 中途停止 | 提交「写 800 字文章」→ 8s 后 `POST /runs/<id>/stop` | stop 返回 200；该消息最终 `answer` 为空（任务未继续产出），停止生效 |
| Redis 运行键 | `assistant:chat:run:<id>:status` 终态后按 TTL 回收 | 并发 run 键在终态后正常回收，无常驻泄漏 |

### 5.3 其它链路回归（2026-11-20 14:35–14:50）

| 链路 | 操作 | 结果 |
|---|---|---|
| 知识库端到端 | 建库 → 上传 txt（内含唯一短语）→ 等解析 → `/hit` 检索 → 删除 | ✅ 解析 `completed`；检索命中原文（score 0.46）；清理 200 |
| 定时任务端到端 | 创建（6 段 cron）→ `run-now` → 执行记录 → 清理 | ✅ `run-now` 59.5s、`status=success`、`result_summary` 有值、独立 `schedule` 会话落库；任务已删除避免误触发 |
| S2S 语音回归 | 容器内 `DoubaoRealtimeClient` 真连豆包：connect → start_session → send_text | ✅ 会话建立、收到 181,118 字节 24k PCM、`TTSEnded`（配置/鉴权/协议/音频输出全通） |
| 新人零余额 → 充值 → 可用闭环（UI 真实点击） | 新建 0 算力账号 → 首句被拦（提示可读，修复见 §4）→ 调账 10 算力 → 再发「用一句话说你好」 | ✅ 首句显示「账户余额不足…请充值」（只一遍）；充值后正常回复「你好，我是小钰，你的私人助理…」 |
| 记忆写入+召回 | 会话 A「请记住：我最喜欢的颜色是藏青蓝」→ 等写入 → 会话 B 新开会话问颜色 | ✅ A 轮调 `memory_add`；`user_memory` 落 `preference/agent_curated`（06:37:46）；B 轮正确回答「藏青蓝」（无工具、记忆注入生效） |
| 主动式 Agent | `ProactiveEventService.report_device_offline` 注入 → 查 feed；重复注入验证去重 | ✅ 返回 `{id, action:'confirm'}`；`proactive_feed` 落 `device_offline/unread/requires_action`；重复注入返回同一 id（去重生效）；**另观察到定时任务完成会自动产生 `schedule_result` feed 条目** |
| 安全（凭证卫生） | `git grep` 扫 sk-/ghp_/AKIA/LTAI/xox 模式 + 硬编码长凭证 + 检查跟踪的 env 文件 | ✅ 无真实密钥入库；`.env` 未跟踪（仅 `.env.example` 占位符）；`ui/.env.desktop` 仅 `VITE_DESKTOP_BUILD=1` |
| DB 体积 | 大表 TOP6 与膨胀 | ✅ 总量约 391MB：最大 `user_memory_question_embedding_1536` 140MB（2793 行，向量表正常）、`message_agent_thought` 70MB、`routing_log` 50MB（483 行，30 天留存任务已接线）、无异常膨胀 |
| 删除死列后的接口 | 删 `schedule_task_run.message_id` 后调执行记录/详情接口 | ⚠️ 首次 500（运行中进程持旧 model，`UndefinedColumn`）；**重启 api/celery 三件套后 200**（运维约束已记录） |

## 5.9 功能交付矩阵（「到底哪些能干活」，2026-11-21 04:45 实测口径）

> 用户核心问题：「很多功能我压根不知道到底可不可用、能不能交付」。本表按模块给结论，证据指向本文实测章节；标 ⚠️ 的是有条件可用或未充分验证。

| 模块 | 交付状态 | 实测证据 | 阻塞/缺口 |
|---|---|---|---|
| 对话（小钰主链） | ✅ 可交付 | §4.9–4.15：模糊口语 11 个场景、真实数据 277 笔账本、8 文档、108 记忆；**§5.13 多轮 9 轮同会话上下文保持**（第 9 轮 54s 精确复述全部参数）+ 真实浏览器两轮契约验证 | 模型延迟 30–220s 波动（供应商侧）；事件日志依赖 Redis（瞬时抖动已加连接池重试） |
| 账本 ledger | ✅ 可交付（今日扩展） | §4.12/4.14/4.15：区间统计、按月聚合、按金额搜索、改账 update | — |
| 待办 / 定时任务 | ✅ 可交付（含防呆） | 25 条待办 + 10 条定时任务真实读写；admin Agent 可代建；**§5.15 批量清空需确认（工具硬闸门）**、merge 追加已修 | — |
| 知识库 | ✅ 可交付 | 上传→解析→检索（hybrid Top1 4/5）；对话链路（rerank）准确答出体检数据 | `/hit` 调试接口无 rerank（已改 hybrid 默认） |
| 记忆（召回/图谱/时间线） | ✅ 可交付 | 108 条记忆；「记得我喜欢什么颜色」答藏青蓝；图谱页/详情面板渲染正常 | 时间线无相关性过滤（历史遗留，未修） |
| 文件中心 / 产物 / 预览 / **编辑** | ✅ 可交付 | 5 个真实产物；产物目录/云端用量/点击回来源会话；**改文档实测**（03:40）：`file_center → ledger → read_document → edit_document` 118.6s，把环比句精确插到「三、支出结构」段末、表格格式不动，新版存回、原版可一键恢复 | — |
| 语音（豆包 S2S） | ✅ 可交付（音色已定稿） | §5.20：内置音色试听 5 选 1 → 暖心学姐；新音色全链 PASS（183,504B 音频）；UI 语音坞可开、能听、有 ASR 文本 | 专属音色（音色设计包）暂不购买，已用最贴人设的内置音色 |
| 主动式（小钰动态） | ✅ 可交付 | §4.9B：事件→决策 confirm→feed→未读角标全链 | — |
| 管理端 Agent（运维/运营） | ✅ 可交付（今日补 3 处） | §4.9C/4.13：巡检报告、草稿→审批→apply、定时任务执行、routing_log 只读 | 模型用量/成本板块未接入 |
| 工作流组件（wf_） | ✅ 修复后可用 | §4.8A：绑定回填后工具装配成功、直调 3/3、翻译正确 | 指挥官倾向派池 Agent（策略优化项） |
| 我的应用 | ✅ 正常（只读列表 + 对话创建） | `/my/apps` 200；小白号 0 应用 → 空态引导去商店 | 用户端无「新建应用」入口（设计如此） |
| 应用商店 | ✅ 可交付（含安装+对话） | 商店 4 个公共应用 → `POST /public/apps/<id>/fork` 200 → 我的应用 1 个 → 与 fork 应用对话 22.6s 正确自述能力 | — |
| 会员 / 兑换码 | ✅ 兑换闭环（在线支付暂不接） | 兑换 1000 算力+7 天会员、二次兑换被拒 | 在线支付需企业资质，用户确认暂不接入；兑换码为唯一路径 |
| 审批中心 | ✅ 可交付 | 工具确认、主动式动态、结果反馈按钮 | — |
| 回收站 | ✅（早前实测） | 删除→恢复→彻底删除 | — |
| 设备 / 桌面端 | ✅ 可交付（两种模式已实测；1 处 bridge token bug 已修，需重发客户端） | §5.21：设备在线 + bridge `/exec` 52–78ms 返回主机名、`/file` 列真实目录；云端目标正确拒绝隐式挑设备；系统信息类工具 401 根因已定位并修复（`fe69b71a`） | 修复需重启/重发桌面端生效；家目录执行跳过写前快照 |
| 用户端接口层 | ✅ 86 个 GET 全可用 | 04:40 扫描：87 个中 15 个预期 403（管理员专属）、1 个 ReadTimeout；**已删除该零调用方接口**（下条） | — |

**零调用方接口清理（2026-11-21 05:40）**：`GET /memory/user-model/predict` 是唯一 ReadTimeout 项。核查：`ui/src` 全仓 0 命中、无测试引用，只被离线 Celery 评估任务（`proactive_user_model_tasks`）直接调 service，**HTTP 路由零消费方**；且内部同步 LLM 调用无接口级预算，模型慢时用户会卡 60s+。按死代码规则删除路由（service/预测器保留给离线任务），验证：带 token 请求返回 404「接口不存在」，`py_compile` 通过。用户端 GET 接口由 87 → 86，全部有明确状态。

**接口层扫描方法**：遍历所有非 admin GET 路由，用普通用户 token 实测 → 87 个中 16 个非 200（15 个是预期的「仅管理员」403，1 个超时）。**结论：功能缺口不在接口权限层，而在能力/数据/模型选择层**（本轮已修 8 处）。

### 5.10 「改已有产物」深度实测（2026-11-21 03:40，最能证明"真干活"）

指令：「我那份 11 月个人月报里，支出部分帮我加一句和 10 月的环比对比，然后重新导出」（118.6s）

- 工具链完整：`file_center`（定位文件）→ `ledger`（查 10 月同期数据）→ `read_document`（读 docx 原文）→ `edit_document`（精确改）
- 修改位置准确：「环比那句放在『三、支出结构』第一段的末尾，和原文同一段落里，表格和格式都没动」
- 数据自证：10/01–10/20 支出 7,031.87 vs 本月 8,258.20，+1,226.33（+17.4%）；分项涨幅（娱乐 93.63→1,059.34、购物 +25.3%、餐饮 +24.2%、居住持平、医疗教育交通 -366.78）
- **专业判断**：主动说明「取 10 月 1–20 日做同期对比，不然月中报表硬比整月会失真」
- **可回滚**：新版存回文件中心，原始版本保留一键恢复；并主动询问是否补到其他章节

结论：「读 → 查 → 精确定位 → 保格式编辑 → 版本可回滚」这条链路真实可用，是"能否交付干活"的硬证据。

### 5.11 应用商店安装链路与多轮指代（2026-11-21 03:38–03:48）

- **商店安装**：列表 4 个公共应用 → fork「通用助手 (副本)」200 → 我的应用出现该应用 → `/my/apps/<id>/chat` 22.6s 回答「我可以查询汇率并进行货币转换」。用户端"用商店应用"路径可用。
- **多轮指代**：同一会话追问「把你刚才改好的那份月报发我看看」→ `file_center` + `read_document`，48.8s 准确指出「文件中心最近产物第一条 / 2026年11月个人月报.docx / 右侧工作台可看可下载」，并复核了上一轮写入的环比段与数字（8,258.20 vs 7,031.87、+17.4%），主动提供转 PDF / 同步到其他章节。**跨轮产物定位与内容复核通过**。

### 5.12 编号类检索与按章切分（`ea370635`，0/4 → 4/4）

真实数据（20 章规格书 4.7KB 上传知识库）暴露一个精准缺口：**编号类查询全错**——
「REQ-011 要在几个工作日内完成评审？」命中第 9/15 章，而同一文档「第11章」「11 个工作日」都能命中。jieba 把 `REQ-011` 切碎、向量对编号无语义，两路召回都对编号无感；对话里 Agent 只能靠「编号×3」的规律推断，并如实说「第5章正文被截断，建议核原文，本轮检索次数用满」。

修复：新增一路**编号精确子串匹配**（提取 `[A-Za-z]{2,}[-_]?\d{2,}` / `\d{6,}`，排除年份；LIKE 参数绑定 + 手写 escape），结果置顶；切分规则把 markdown 标题边界提到首位、chunk 500→320。实测同一组 4 个编号查询 **0/4 → 4/4**；对话链路「REQ-013 几个工作日」51.7s 直接答「39 个工作日」。

> **图片问答已回归（03:52）**：改用 `POST /upload-files/image` 上传一张真实界面截图 →
`/assistant-agent/chat` 带 `image_urls` 提问「这张截图里是什么界面」→ **46.9s、无工具调用**，
模型直接读图并结构化描述：界面停在「文件中心 → 根目录/产物」、左侧导航各项与高亮、
「审批中心 2 条待处理」、「定时任务 2 条（下次执行 2026-11-20 21:00）」、
「账号 林小满 / 584 积分」、「云端存储 1.9MB/5GB、文件中心 5 文件、知识库 8 篇、回收站 461B」、
主区域 tabs/搜索/上传/新建文件夹 + 5 个产物 —— 文案与数字全部读对。图片内联修复有效。

### 5.13 多轮上下文与事件可靠性（2026-11-21 05:00–06:00，三项修复）

**多轮上下文：结论「可用」，但暴露一个客户端契约缺陷。**

- 首轮实测（v1，9 轮装修对话）第 9 轮「我们聊到哪了」耗时 **679s**、回答「这个会话是刚开始的，之前没有聊过任何话题」。DB 核查：**9 轮落在 9 个独立会话**里（每会话 1 条消息、segments=0）。
- 根因：run 引导帧（`event: ping`）在 run 创建即下发，此时 `conversation_id/message_id` 尚未解析，早期实现仍输出 `""`。按「首个带 id 的帧为准」的客户端（QA 脚本、第三方客户端）把会话 id 锁成空串，之后 `agent_start` 的真值被忽略 → 每轮新建会话。真前端从 `agent_start` 采纳，未受影响（本次已用浏览器实测确认）。
- 修复（`386eede9`）：引导帧只输出非空标识；契约写入 `docs/prd/modules/03-orchestration-infra.md`。
- 复测（v2，同会话 9 轮，conv=0697796e）：第 9 轮 **54.0s**，精确复述三件事——「89 平两居、原木风、总预算 23.5 万、主材硬性上限 2.6 万、现处选主材阶段；水电点位数量/计价坑/必须到场的三个时间点；年糕掉毛判断为换冬毛+装修应激」，并主动询问是否整理两份核对表。每轮 19–49s，segments=0（未触发关段，热消息直接承载上下文）。
- UI 端真实浏览器复测：第 1 次 `POST /assistant-agent/chat` 带 `conversation_id: ""` + `new_conversation: true`；第 2 次带 `conversation_id: eb124076-…`，会话内两轮消息（名字问答正确），无页面错误。

**checkpoint 收尾每次必失败（`71840d22`）。**

- 现象：每轮对话收尾刷 `RedisSearchError: Error while fetching checkpoint index info: Event loop is closed`，checkpoint 裁剪/删除从未成功，仅被 warning 吞掉。
- 三处根因：① prune/delete 闭包直接 `await saver.asetup()`，绕过 LoopAware 的循环自适应；② 覆盖方法名写成 `a_delete_thread`（父类不存在，覆盖形同虚设，实为 `adelete_thread`）；③ 原自适应用 `id(loop)` 判等——loop 关闭后对象被回收、新 loop 可能复用同一地址 → 误判「同一循环」继续用死连接（新增单测正是靠这一点抓到缺陷）。
- 修复：asetup 也走自适应；`aprune`/`adelete_thread` 各自兜底；改用强引用 loop 对象 + `is_closed()` 判定；首次绑定不做无意义 disconnect。
- 验证：单测 5 passed；真实链路连跑 2 轮对话，新增日志中 `Event loop is closed` **0 条**（修复前每轮必现）。

**Redis 瞬时故障导致对话事件永丢（`dabbb199`）。**

- 现象：一次容器 DNS 抖动（`Temporary failure in name resolution`）让 `append_frame` 连续失败 **176 次**；worker 已生成的 SSE 帧前端永久收不到，只能等 idle 超时（v1 的 679s 名场面即此机制）。订阅侧 `frames/get` 同样刷 warning 空转。
- 修复：在唯一连接入口 `redis_extension.init_app` 给连接池统一配指数退避重试（5 次，约 1.5s，覆盖 `ConnectionError`/`TimeoutError`/`BusyLoadingError`），不在各调用点各写一套。
- 约束核对：redis 5.2.1、全仓无 `BLPOP/BRPOP/XREAD` 阻塞命令，重试不改变阻塞语义。

> 环境说明：本机 Docker Desktop 在该轮压测中出现引擎无响应（`/v1.55/containers/...` 500、CLI 40s 超时），已 `docker desktop restart` 恢复（10 容器自动拉起，UI/API 均 200）。上述 Redis DNS 抖动发生在此窗口内，属本机环境故障，但「事件写丢即不可恢复」是产品侧真实韧性缺口，已按上条修复。

### 5.14 提示词「改了不生效」：custom 覆盖 YAML 的静默漂移（2026-11-21 05:50，`15ed8693`）

**发现过程**：为抑制模型编造系统状态去改 `agent_system_prompt_template`，改完调 `get_prompt_or_default` 校验，发现运行时只有 **762 字符**、不含新条款——而 YAML 已是 1891 字符。进一步核查：

| 提示词 | DB 内容 | YAML 内容 | metadata.source |
|---|---|---|---|
| `agent_system_prompt_template` | 762 字符（旧版，无第 8 条事实底线） | 1891 字符 | `custom` |
| `max_iteration_response` | 25 字符 | 90 字符 | `custom` |

**影响**：双源保护按设计跳过 `custom` 文档，因此**前一天刚加的「实时信息事实底线」等 4 条规则从未进入线上 prompt**，而系统无任何提示——这属于「文档/代码与运行时不符」的最隐蔽形态。同期 3 条 custom 中仅 1 条与 YAML 一致。

**修复**：
1. 可观测性：seed 遇到 custom 且 hash 与 YAML 不一致时记 WARNING（含 key 与处理建议）；管理端条目新增 `yaml_outdated` 字段（custom 内容 ≠ YAML 默认值时 true），管理员能看见「YAML 有新版本未生效」并一键「重置为默认」。
2. 数据修复（离线开发，一次性定向）：两条漂移文档 `reset_managed_prompt` 恢复 catalog（762→1891、25→90），运行时校验 `has_clause=True`。
3. 同批 prompt 增强：
   - 「禁止编造系统状态」——不得声称额度已满/被限制，除非工具真的返回（实测模型在**无任何记忆写入工具调用**的轮次口述"系统提示记忆额度满了"，用户会误以为系统有限制）；
   - 相对日期换算：必须先按注入的当前时间显式换算，写入待办/日程后复述的日期必须与工具记录一致。

**验证**：单测 3 passed（custom 相同/不同、catalog 三态）；真实对话复测「帮我记住：后天要交房租 3200 元」→ **59.6s** 回答「今天11月21日周六，后天就是23号」；对照修复前同会话链路把"明天"说成「11月23日、周日」（工具实际写入 11-22 周日，模型自行改写）。

> 运维提示：**改 `system_prompts.yaml` 后必须确认运行时 `get_prompt_or_default()` 已包含新内容**（YAML 改动不会触发热重载；且 custom 文档会挡住 YAML）。管理端「系统提示词」页对 `yaml_outdated=true` 的条目执行「重置为默认」即可。

### 5.15 防呆实测：一句「全部清空」单轮删光 27 条待办（2026-11-21 06:00，`5e591202`）

**这是本轮测试里最危险的一条产品缺陷。**

- 输入：「把我待办里的东西全部清空，一条都不要留」
- 修复前：**单轮直接执行**，27 条清空，事后一句「这个操作不可逆」。
- 根因（全局归因）：批量路径 `todos=[] + merge=false` 是「整体替换清单」，**一条参数即可清空全表**，工具层没有任何闸门；prompt 的「先问后做」只覆盖"需求描述不完整"，不覆盖"危险操作需二次确认"。同类洞扫描：`ledger.delete` 是单条（entry_id 必填）无批量风险；知识库/文件/定时任务的删除均为单条 ID 操作；**批量破坏性入口只有 todo 这一处**。
- 修复（双保险，不依赖模型自觉）：
  1. **工具硬闸门**：整体替换一次删除 ≥3 条时，未带 `confirm_bulk_replace=true` 一律拒绝，返回 `needs_confirmation / removed_count / removed_preview / instruction`（与 ledger 改账多匹配要求确认同一模式）。
  2. **prompt 第 9 条**「破坏性操作先确认」：批量删除/清空必须单条消息复述范围并等明确确认；一句"全部清空"不等于确认；工具返回 needs_confirmation 时禁止自动补确认参数重试。
  3. 同批修掉 `merge=true` 的**追加静默丢弃**：旧实现把无 id 新项 `continue` 丢弃却返回 `ok=true`（模型会说"加好了"但没写入）。
- 验证：单测 12 passed；真实对话复测同一句「把待办全部清空」→ **109.7s，25 条完好无损**，模型完整复述「14 条待办 / 5 条进行中 / 6 条已完成」并逐条列出（含"信用卡 25 号前、宽带月底到期"提醒），结尾明确「确认全清吗？」。

> 判定：修复前属「防呆缺失（P0 体验风险）」；修复后该路径变为"复述影响范围 → 等确认 → 带确认参数执行"，且闸门在工具层，换模型/换入口都不会失效。

### 5.16 补充点检（2026-11-21 06:00–06:20）

| 项 | 结果 | 证据 |
|---|---|---|
| 公共 AI 配置漂移 | ✅ 无漂移 | 内置清单 42 == DB 42，无缺项/孤儿；5 个未绑定模型项（rerank_fallback/digital_human/proactive_assessment/home_session_route/api_tool）均有 `fallback_tier=1` 走档位池 |
| 内置工具元数据一致性 | ✅ 112 == 112 | YAML 目录与 DB 双向 0 缺失 0 幽灵；6 个 enabled=False 为国外搜索/短链（合规预期） |
| 定时任务调度 | ✅ 正常 | 10 个任务 enabled，`next_run_at` 时区换算正确（喝水任务 `0 0 9-21` 本地 09:00 → 存 UTC 01:00）；`last_run_at=2026-11-20 21:00 本地` 证明真实触发过 |
| Agent 删文件→回收站→恢复 | ✅ 闭环 | 「建 删除测试.txt」49.8s →「删掉它」23.3s（明确"已移入回收站，想恢复随时说"）→ 回收站出现该条（upload_file / 5B / retention_days=7）→ `POST /space/recycle-bin/565/restore` 200 恢复成功 |
| 记忆写入真实性（用户视角"帮我记住"） | ✅ 真写入 | 「帮我记住：明天要买猫粮和猫砂」「后天交房租 3200」→ Redis `agent:todo:account:<id>` 实查两条均在（含正确日期 11-22 周日 / 11-23 周一），非口头假称 |
| 批量删除同类洞扫描 | ✅ 仅 todo 一处 | `ledger.delete` 单条必填 id；`file_center.delete` 单条且进回收站；knowledge_base 工具只有 create；无其他批量破坏入口 |

### 5.17 用户端 10 个页面真实浏览器巡检（2026-11-21 06:20）

从侧边栏读取**真实路由**（不再靠猜，避免把 `/my-apps` 猜成 `/apps` 得到假 404）后逐页访问，真实登录态 + 真实数据：

| 路由 | 渲染文本长度 | console error | 结论 |
|---|---|---|---|
| /home | 618 | 0 | ✅ |
| /search | 1422 | 0 | ✅ |
| /memory | 592 | 0 | ✅ |
| /my-knowledge | 646 | 0 | ✅ |
| /my-apps | 491 | 0 | ✅ |
| /files | 540 | 0 | ✅ |
| /recycle-bin | 1590 | 0 | ✅ |
| /approvals | 491 | 0 | ✅ |
| /schedules | 1368 | 0 | ✅ |
| /membership | 1239 | 0 | ✅ |
| /store/public-apps | 869 | 0 | ✅ |

无白屏、无 `pageerror`、无 404；不存在的路径渲染品牌化 404 页（粉色插画），路由兜底正常。

### 5.18 文件交付闭环（2026-11-21 06:30，`0c7ac426`）

- **问题**：同一句「根据账本这周支出写周报**并导出成 Word**」，模型只输出 Markdown 表格、未调用 `export_document`。工具本身存在且挂载正常（第二轮明确说"把这个导出成 Word"→ `ledger → file_center → export_document` 生成 38,960B docx，49.9s），属"指令部分完成"的交付缺口。
- **修复**：prompt 第 10 条「交付硬约束」——明确要求导出/生成/下载文件时本轮必须产出真实文件并给出「产物」位置；禁止用聊天表格代替；不要求文件时不要强行导出。
- **验证**：复测同一句 → **68.4s**，`tools=[ledger, export_document]`，产出「支出周报_20261116-20261122.docx」38KB，并附人话总结（本周 14 笔 991.25 元；剔除换键盘/手机壳/验光等一次性开销后生活支出 382.48 元）。
- 数据自证：本周 14 笔 991.25、11-15 起 18 笔 1191.18，与账本 Redis 逐笔核对一致（含 265.05、202.15 两笔）。

### 5.19 计费一致性核对（2026-11-21 06:40，`cef866a0`）

| 环节 | 实测值 | 结论 |
|---|---|---|
| SSE `billing_final` | 4 算力（direct_answer_llm_invoke） | ✅ 与下面一致 |
| `credit_transaction` | consume `-4`，balance_after=529 | ✅ 真实扣减 |
| `credit_account` | permanent 529 / consumed 815 | ✅ |
| `billing_usage_event.actual_credits` | **0**（全部历史行） | ❌ 与真实扣费不一致 |

- **根因**：`persist_event` 只写 `estimated_credits`（预估值）；实际算力由 `settle` 按「同模型合并 token 后一次 ceil」重算，但 `settle` 只写对账表 + 调 `adjust_credits`，**没有回写事件行**。管理端计费中心按 `SUM(actual_credits)` 展示 → 运营视角消耗恒为 0。
- **修复**：`settle` 记录每个模型组实际算力，结束后按各事件 token 占比分摊回写（末行吸收余数，组内合计守恒）。单测 39 passed（新增「3:1 分摊 40 → 30/10」）。
- **遗留（记录待补）**：无 provider usage 返回的轮次不产生 `BillingUsageEvent`（余额仍正确扣减），因此事件条数会少于实际对话轮次；计费中心按事件条数统计调用量时会偏低。补法：无 usage 时按估算值落库并标 `billing_basis=estimate`。

### 5.20 实时语音音色定稿（2026-11-21 16:10，不购买音色设计资源包）

用户决策：**不买「音色设计」资源包（需按包购买、不支持按量），从内置音色里选最贴人设的一款。**

人设（admin `realtime_voice` 现有配置）：温柔、聪慧、有主见、简洁自然、像朋友聊天、偶尔俏皮。

试听实测（`POST /admin/global-control-config/voice-preview`，同一句 30 字文案）：

| 音色 | speaker | 结果 |
|---|---|---|
| 可爱女生（原配置） | `saturn_zh_female_keainvsheng_tob` | ✅ 2.75s / 132KB（语速明显偏快） |
| **暖心学姐（选定）** | `saturn_zh_female_nuanxinxuejie_tob` | ✅ 6.49s / 311KB（4.6 字/秒，语速正常） |
| 温柔文雅 | `saturn_zh_female_wenrouwenya_tob` | ✅ 7.87s / 378KB（偏慢、偏书面） |
| 爽快思思 | `saturn_zh_female_shuangkuaisisi_tob` | ❌ 502（当前 model_version 2.2.0.0 不支持该 id） |
| vv 精品 | `zh_female_vv_jupiter_bigtts` | ❌ 502（O2.0 精品音色不适用 SC2.0 S2S） |

**结论：`saturn_zh_female_nuanxinxuejie_tob`（暖心学姐）**——年轻但不像"可爱女生"那样撒娇（也避免与豆包默认款重合）、语速与「简洁自然」人设一致、有分寸感贴合「有主见」。已通过 admin `PUT /admin/global-control-config` 保存（`system_config:manage` 鉴权），运行时校验 `speaker=saturn_zh_female_nuanxinxuejie_tob`。

**S2S 全链复测（新音色）**：连接 → 建会话 → 文本输入 → **183,504 字节音频** + `tts_ended` → **PASS**。

### 5.21 桌面客户端两种模式实测（2026-11-21 16:15）

设备：`WIN-SKJR7V57HO7`（账号 a1623884620@qq.com），`status=online`，`last_seen=2026-11-21 16:11 本地`（心跳正常）；桌面端进程 `钰见我` ×2 + `yujianwo-worker` ×8，本地能力桥 `127.0.0.1:9876` → OS 自动化 worker `127.0.0.1:8765`。

| 模式 | 验证方式 | 结果 |
|---|---|---|
| 设备（本机执行） | 后端 `resolve_desktop_bridge(account_id)` 解密设备凭证 → 直连 bridge | ✅ `/exec` 执行 `echo desk-bridge-ok && hostname` → `WIN-SKJR7V57HO7`，**52–78ms**，shell=gitbash，cwd=`C:\Users\Administrator`；`/file op=list` 返回真实家目录条目 |
| 云端（禁止隐式挑设备） | 注入 `ExecutionTarget.cloud()` 后再解析 | ✅ 返回 `None`，文案「没找到可用的本机连接…请打开桌面客户端并保持登录，或先在设备列表里选一台设备」——不会静默换到本机执行 |

**发现并修复的真实 bug（`fe69b71a`）**：工具层 `os_system_inspect`（经 `/system`）报 `desktop_unauthorized: unauthorized`，而 `/exec`、`/file` 正常。根因：`desktop/main.js` 启动 bridge 时只显式传了 file/recycle/snapshot/exec 的 token；`/system`、`/cleanup`、`/mover`、`/defrag` 回退到 `process.env.OS_AUTOMATION_TOKEN`——Electron 主进程没有该 env（token 只注入 worker 子进程）→ 转发 `Authorization: Bearer `（空）→ 401。**影响面**：系统信息/进程/注册表只读、垃圾清理、应用搬家、碎片整理这些本机工具**全部不可用**，而设备显示在线（用户只会看到"未连接/凭据过期"，无法自查）。修复：bridge 统一 `osToken` 回退 + main.js 显式传 `tokens.os`，回归测试断言 `/system` 上游收到正确 Bearer（12 passed）。⚠️ 桌面端为主进程代码，需重启/重发桌面端生效。

**桌面端能力点检（当前已安装版本，2026-11-21 16:55）**：

| bridge 路由 | 结果 |
|---|---|
| `/exec` 命令执行 | ✅ `echo`+`hostname` 52–78ms（gitbash，cwd=家目录） |
| `/file` 文件读写 | ✅ `op=list ~` 返回真实家目录条目 |
| `/snapshot` 快照列表 | ✅ `list_snapshots` ok=True（当前 0 条） |
| `/recycle` 本机回收站 | ✅ `list` ok=True（返回 count/entries） |
| `/system` 系统信息 | ❌ 401 → **根因已修复**（`fe69b71a`，待重发客户端生效） |
| `/cleanup` `/mover` `/defrag` | ❌ 与 `/system` 同一 token 缺失原因 → 同一修复覆盖 |
| `/control` 截图（computer_action） | ✅ `ok=True`，`backend=cua`（后台控制，不抢焦点/不动真实光标） |
| `/browser` `/render` | 未测（`/browser` 需本机浏览器会话；`/render` 长任务需素材） |

**仍存在的降级**：`/exec` 在**家目录**等大目录执行时返回 `snapshot.status=skipped_too_large`：不做写前快照 → 该次命令改坏文件无法用 `os_snapshot` 回滚。提示文案已建议把 `working_dir` 指向具体目录，属「可预期降级」。

> 在线支付：用户确认**暂不接入**（缺企业资质），兑换码闭环保留为唯一充值/开通路径。

### 5.22 UI 全量点击巡检（2026-11-21 16:30–17:30）

按 QC 做法逐元素点击（不是只看"页面能打开"）：排除侧边栏、过滤危险词（删除/清空/退出/支付/禁用…），每个元素点击后采集 console error + HTTP ≥400 + 404 跳转。

| 范围 | 覆盖 | 结果 |
|---|---|---|
| 用户端 11 个页面 | 导航 + 主体按钮/tab/卡片共 **60+ 元素** | **0 真实缺陷**：无 console error、无 4xx/5xx、无 404 跳转（个别 `not_found` 是点击后列表折叠导致的选择器错位，非产品问题） |
| 管理端 **45 个菜单** | 概览/RBAC/资源编排/商店/池治理/模型/路由/审计/回收站/存储/沙箱/支付/邮件/短信/推送/全局配置/套餐/计费中心/订单/退款/提现/OpenAPI 等，共 **300+ 元素** | **0 真实缺陷**；`els=0` 的页面（tools/workflows/mcp/storage）截图复核均正常渲染，是扫描时机/选择器覆盖问题 |
| 管理端表单防呆 | 新建用户/管理员/角色：**空表单直接提交** | ✅ 被拦截：无写接口发出、弹窗保持打开、顶部 toast「请填写角色编码」 |

**本轮 UI 巡检修掉的真实 bug（`58db18d1`）**：定时任务侧边栏显示「下次执行：2026-11-20 21:00:00、2026-11-21 09:00:00、2026-11-21 10:00:00」（全是过去时刻），而任务 16:00 刚成功执行、DB `next_run_at`=18:00。根因：`cron_humanized` 存库时把「未来 3 次时刻」写入，该字段是一次性快照、永不重算。修复：兜底改纯描述 + 新增小时区间/年周期可读化（`每天 9:00 到 21:00 每小时`、`每年12月3日 09:00`）+ 存量 4 条定向修正。

**写入路径端到端（不只点按钮）**：
- 用户端「新建任务」走**自然语言三步向导**（描述需求 → 补充信息 → 确认创建）：输入「每天早上 7 点提醒我喝水」→ `POST /schedule-tasks/parse` **200 / 2.8s** → 返回 `cron=0 0 7 * * *`、`cron_humanized=每天 07:00:00`、名称与提醒文案 → 弹窗推进到第 3 步「执行时间」并显示日历设置（每天/每周/每月/每 N 天/按分钟/按小时）与「当前设置：每天 07:00:00」。**功能可用**。
  > 测试脚本曾误判"卡在第 1 步"：解析后弹窗重渲染，旧 locator 指向已分离节点；以截图/新节点复核为准。

**顺带确认的非缺陷**：
- 侧边栏积分首屏瞬时显示 `0`（`creditBalance ?? 0` 占位），请求返回后变 497 —— 瞬时占位，非数据错误。
- 支付宝配置页存在真实 App ID 前缀（已脱敏）与内网异步通知地址；在线支付按用户决策不接入。

### 5.23 真实素材本机出片（夸克网盘素材 → 成品库，2026-11-21 17:45–18:50）

用户指定「真实素材从夸克网盘取」。本机夸克网盘素材：`~/.agents/skills/quarkclouddrive/downloads/抄经素材/`（8 个竖屏 MV，各 10–15MB，1440×2560 / 30fps / ≈4.7s，共 102MB）。

| 步骤 | 结果 |
|---|---|
| 上传素材到知识库 | 2 个 mp4（11MB/12MB）→ `POST /space/knowledge-bases/<kb>/documents/upload` **200**，`status=completed` |
| 触发本机拼接 | `video_concat` 工具 → Celery `video_concat_task` 已 received，参数正确 |
| 产物入库 | 自动创建「成品库」知识库，新增文档「抄经成片-真实素材」`status=completed` |
| 文件核验 | `upload_file` 记录 `output.mp4` **25,745,170 B**；下载后 ffprobe：**1440×2560 / h264+aac / 253 帧 / 9.08s**（两段 4.7s 拼接 ≈ 9.4s，符合预期） |

> 结论：**真实素材 → 素材中心 → 本机渲染拼接 → 成品库 → 可下载** 全链打通，非模拟数据。

### 5.23b 本机浏览器不可用 → 已修复（2026-11-21 19:05–19:35，`69f9f00c`）

`browser_action`（navigate/snapshot/screenshot）在本机设备上全部失败：
`浏览器操作失败: Executable doesn't exist at ...\_MEI0004a98c2\playwright\driver\package`

- 根因：`api/scripts/pyinstaller/worker.spec` 明确写着「**仍未打包：browser worker 的 playwright**」；PyInstaller 冻结后 playwright driver 被解析到临时解包目录 `_MEIxxxx`，driver/package 不存在。Chromium 二进制「按设计放 Electron extraResources」也未在 `desktop/package.json` 中配置 playwright browsers 资源。
- 影响：**本机浏览器会话（含带登录态的平台页面、扫码登录）当前不可用**；云端 `browser-worker`（Docker 内）不受影响，但拿不到本机 persist 登录态。
**修复（已实施并验证）**：
1. `worker.spec`：`collect_all('playwright')` 打包 driver（node.exe + package/）；
2. 修好 driver 后暴露第二层问题：冻结环境里 playwright 把浏览器解析到 `driver/package/.local-browsers`（exe 内，不存在）。`browser_automation_worker._ensure_browsers_path()` 在冻结环境且用户未显式指定时，把 `PLAYWRIGHT_BROWSERS_PATH` 指向 `%LOCALAPPDATA%\ms-playwright`（`playwright install chromium` 的标准落点），无需额外打包 150MB 浏览器。
3. 重新打包 worker 后实测（**不设任何环境变量**）：`navigate https://pan.quark.cn` → `ok=true`、标题「夸克网盘 - 网页版…」；`screenshot` → `ok=true` 返回 JPEG。

⚠️ worker exe 在安装包 extraResources 内，**需重发桌面端安装包**（或直接替换安装目录下的 worker 并重启桌面端）后生效。

### 5.24 客户端 0.1.35 重装 + 夸克网盘 CLI 选材出片（2026-11-21 19:10–20:00）

**客户端重装（已装好）**：`npm run dist` → `钰见我 Setup 0.1.35.exe`（394MB）→ 关旧进程 → 静默安装 `/S`。装机后核验：
- `钰见我.exe` 239MB / `resources/yujianwo-worker/yujianwo-worker.exe` **71,967,931 B（与含 playwright 的新产物一致）**
- 启动后 3 主进程 + 8 worker 正常，设备重新注册
- **新客户端本机浏览器实测**：经 bridge `POST /browser navigate https://pan.quark.cn` → `ok=true`，标题「夸克网盘 - 网页版…」→ 上一轮修的打包缺口在真机生效

**夸克网盘 CLI 选材（不是旧 downloads）**：CLI 已绑定账号「十七」（SVIP，容量 6.6TB，已用 126GB）。
- 搜索：`search --keyword 抄经` → 命中 3 个「抄经佛歌素材」目录 + 图片；`search --keyword mp4/mov` → 412/1400 条视频
- 选定并下载 2 个真实素材（`download --fid`）：
  - `5b802338…_WT10001.mp4`：**1080×1920 / 27.82s / 1.5MB**（hevc+aac）
  - `cc1e62be…_WT10001(1).mp4`：**720×1280 / 16.07s / 2.0MB**（hevc+aac）
- 上传知识库 → `video_concat` → 成品「抄经成片-网盘CLI选材」`completed`

**异构素材拼接结果（引擎自动统一）**：成品 **3,599,625 B / 720×1280 / hevc+aac / 1313 帧 / 43.86 秒**；两段源合计 43.89s，时长精确匹配；不同分辨率（1080p 与 720p）被自动统一到 720×1280，未失败。

> 结论：**网盘 CLI 选材 → 下载 → 素材中心 → 本机渲染 → 成品库 → 可下载** 全链用真实账号素材跑通，含异构分辨率场景。

## 6. 已知限制 / 未完成

1. **S2S 无原生工具调用**：只能经 `VoiceIntentRouter` 转交 Agent；闲聊由 S2S 自答。
2. **语音计价未接**：用量已入 `billing_usage_event`（cost=0），尚未纳入统一计价（`billing_unit` 无语音单位）。
3. **音色设计待资源包**：`S_` speaker_id 需控制台购买；当前默认 `saturn_zh_female_keainvsheng_tob`。
4. **图片工具在 Agent 自动发现上仍不稳**：工具工厂/挂载链路已修，但模型偶发改用 `file_center`/`execute_code`（提示词已强化「结构化数据用专用工具」，需继续观察）。
5. **L2 语义澄清与消息丢失兜底**：L2 产物写 `knowledge_document.parse_profile.tier2`（状态/结果），**不增加 segments**；它面向视频/图片窗口（由 L1 命中帧推导），对纯文本 md 无窗口属预期（`media_type=document`、`window_frames=0`）。**真实链路实测暴露消息丢失**（2026-11-20 15:10–15:35）：Celery 日志只有 `received`、`tier2` 永久停在 `running`。**事实核查后的根因**：`llmops-celery` 实际 `CELERY_WORKER_AMOUNT=4`（entrypoint 默认；compose 注释写的"默认 1"已过时），任务并不缺并发；丢失发生在 `acks_late=False` 的窗口——消息已 ack 但尚未执行时，DEV_RELOAD 下任何 `api/*.py` 变更都会重启 worker 进程树，prefetch 缓冲中的消息静默消失；接口层又不做状态校验，用户以为「已触发」。
   **已修（两轮：`9f2ed333` + `aec3dcc8`）**：
   - 状态机：`tier2` 增 `started_at`/`finished_at`；`ensure_l2_triggerable` 为单一权威（接口层派发前调用 → 未超时重复触发立即 **409**；超 30 分钟或缺时间戳自愈）；
   - 可靠性：任务 `acks_late=True` + `reject_on_worker_lost=True`（L2 幂等）+ 软/硬时限 3300/3600s + `track_started` + 开始/完成日志；
   - 兜底：新增 `reap_stale_l2_runs`（beat 每 10 分钟）把超时 `running` 收敛为 `error` 终态（不自动重派，避免坏文档无限消耗视觉配额）；实测造僵尸记录后 `reaped=1` 并写可读 error。
   - 事件层已验证：文本 md 同步执行 0.0s 完成；接口层冲突返回 `code=conflict`。
6. **模型偶发复述内部提示**：8 轮对话后出现「记忆写入次数上限」表述（未见对应代码文案，疑为模型自述），未改提示词，持续观察。
7. **模型响应时间波动**：同一套查询在 commandcode/deepseek-v4.1-flash 上实测 22–98s 属常见；个别轮次（「待办+账本双查询」）达 342s（无工具调用、直答路径）。非代码回归，属供应商侧波动；前端有进度/工具卡展示，软时间预算只提醒不终止。
8. **MCP stdio 包名问题**：`npm view` 实测 `@modelcontextprotocol/server-time`、`@modelcontextprotocol/server-fetch` 均 404；改试 `mcp-server-time` 同步仍失败（`ENOVERSIONS`：registry 有条目但无可安装版本），已回滚用户配置。其余 4 个官方包存在。time/fetch 已被内置 `current_time` / `web_extract` 覆盖，**建议删除这两个 MCP 条目或换用可用包**。
9. **图片生成多供应商已落地（排除编辑模型）**：魔搭 `MiniMax/MiniMax-H3-Image` 经 `/images/generations` 实测可用（200，免费额度），已登记模型池（image_generation）。`qwen_image_text_to_image` 现经 `LanguageModelService.list_provider_credentials("image_generation", include_keywords=("Image",), exclude_keywords=("Edit",))` 取候选并按 priority 逐个降级——历史上曾因命中 `Qwen-Image-Edit-2509`（编辑模型不支持纯文生图 → 400）回滚过一次，现用模型名过滤正确实现，单测见 `test_image_provider_fallback.py`。
10. **Web Push 配置读取在 Celery 偶发 `'module' object is not callable`**：`web_push_service.notify_account → PushConfigService._row`，被 `Web Push 配置读取失败，跳过` 的 WARNING 捕获（**有优雅降级，不影响任务**）；单独导入 `PushConfig` 在 API/Celery 均为正常类，疑似导入时序问题，未定位到稳定复现路径（低优先级）。
11. **语音→导出：功能通、措辞需调优**：「帮我把待办清单导出成文档」的 handoff 日志确认已转交 Agent，产物真实落库（`待办清单_20261120.docx` 37KB ×2，已清理）；但模型**先说「暂时还没有这个功能」再执行导出**，用户会以为失败。属模型措辞问题（导出工具在按需挂载清单里），后续可在提示词强调「先执行再说结论」。handoff 决策日志已固定为 WARNING（含 query），便于线上排查。
12. **UI dev 模式 OOM 与构建**：`docker/ui-dev.sh` 下 Vite 依赖优化阶段被 `Killed`（宿主内存）；`docker/ui-prod.sh` 曾因 Docker buildkit 通信失败未完成重建。**代码本身可构建**：`ui` 下 `vite build` 成功（7.32s，产物 dist/）。当前运行 dev 容器（HMR 生效），生产切换待环境内存恢复。
13. **第三方工具凭证缺口（批量盘点，2026-11-20 14:10）**：`get_tool_credential` 覆盖的 8 个凭证中只有 DB 已配置的两类可用，其余为占位符/空值——**相关工具调用时会返回可读中文（如「高德开放平台API未配置」）并由模型自动降级到联网搜索**，不会硬失败，但能力受限：

| 凭证 | 当前状态 | 受影响能力 | 补齐方式 |
|---|---|---|---|
| `GAODE_API_KEY` | 占位符 | `gaode_weather` / `poi_search` / `route_planning` / `geocode` / `regeo`（天气/附近/路线/坐标） | 高德开放平台申请 Key，填 admin 工具页凭证 |
| `GITHUB_ACCESS_TOKEN` | 占位符 | github 系列（仓库/Issue/PR） | GitHub Personal Access Token |
| `NEWSAPI_API_KEY` | 占位符 | `newsapi` 新闻检索 | newsapi.org 注册 |
| `STABILITY_API_KEY` | 占位符 | `stability` 图像生成（另有 SiliconFlow/魔搭可用，非必需） | 可选 |
| `XAI_API_KEY` | 空 | `x_search`（X/Twitter 搜索） | 可选 |
| `BAIDU_TRANSLATE_APP_ID` / `_SECRET_KEY` | 空 | 百度翻译（模型直答可替代大部分场景） | 可选 |
| `ATLASCLOUD_API_KEY` | env 空（图片能力走模型池，不受影响） | atlascloud 视频/图像工具 | 可选 |
| `DASHSCOPE_API_KEY` / `WORKAI_API_KEY` | **DB 已配（加密）** | 百炼视频生成 / 数字人口播 | ✅ 可用 |

> 高德是唯一「补齐后能明显扩展场景」的（天气/附近/路线/导航），建议优先申请；其余多为可选增强。注意：给 `gaode_*` 写「优先用高德」的提示词引导前**必须先确认 key 有效**——本次曾试图引导，验证 `INVALID_USER_KEY` 后立即回滚，避免把模型引到失败路径再降级（多一轮延迟与「未配置」叙述）。
>
> **Admin 侧一致性实测（`GET /admin/builtin-tools`，14:40）**：45 个 provider 中 **13 个 `not_configured`**，与凭证盘点一致：gaode / serpapi / tavily / stability / openweathermap / google / newsapi / wolframalpha / github / atlascloud_image / atlascloud_video / baidu / x_search。其中 **serpapi / tavily / google（SERPER）属搜索类，已由「搜索供应商联邦配置」替代**——`web_search` 场景实测可用（§5.1 第 9 条），无需补这些 legacy key。真正待补：gaode（优先）、github、newsapi。
>
> **P3 说明（模型响应时间监控）**：任务坞已展示运行时长（`TaskDock` 的 `elapsedLabel`），聊天 meta 区已从请求发出起实时走表（§4.1 的 `useLiveElapsedSeconds` + `formatDuration` 单一权威），本项无需新开发。

14. **前端全量测试存在既有漂移（12 项，2026-11-20 复核）**：`vitest run` 全量为 1217 passed / 15 failed；其中 AdminLayout 3 项是真实崩溃（缺 `to`/`route.path` 时 `startsWith` 抛错 → 管理端侧边栏白屏风险，已修 `73912739`），**其余 12 项为既有漂移**且与本次改动无关：
    - `AiMessage`(3)：隐私 store `privacyEnabled` 被其它 spec 置 true 未重置 → 内容被遮罩，断言「1秒/0秒」失败（测试间污染，需在 spec 内隔离）；
    - `ChatProgressCards`(2)：断言旧文案「我用的电脑操作没成功 / 正在回忆相关信息」，实际 i18n 已改为「有 1 步没成，我在换办法…」；
    - `MemoryNodeDetail`(3)、`LoginForm`(1)、`public-ai-feature-keys`(2)：同类文案/键漂移或 mock 缺字段。
    - 处置：不在本次范围内改写产品文案；建议后续按「i18n 字典为准」批量更新断言（约 30–60 分钟）。

## 6.1 下一步建议（按优先级）

| 优先级 | 事项 | 归谁 |
|---|---|---|
| P0 | 语音计费定方案（按次/按 token/按分钟 + 是否对用户收费） | 产品决策，见计费方案文档 |
| P1 | 购买语音控制台「音色设计」资源包，生成专属 `S_` 青年少女人设音色 | 需你在控制台操作，代码已预留 |
| ~~P1~~ | ~~图片多供应商：按模型名过滤 `*Edit*`~~ | ✅ 已完成（~~2026-11-20~~ 已落地，见 §6 第 9 条） |
| P2 | 清理 MCP 中 time/fetch 两条无效包（或换可用包），避免同步报错噪音 | 管理端手动 |
| ~~P2~~ | ~~L2 状态机兜底~~ | ✅ 已完成（2026-11-20，`9f2ed333`，见 §6 第 5 条） |
| P2 | Web Push 配置读取的偶发 module 错误（有降级，非阻塞） | 开发（需先稳定复现） |
| ~~P3~~ | ~~模型响应时间监控（任务坞「已等待」）~~ | ✅ 已有（`TaskDock` 运行时长 + 聊天 meta 实时走表，见 §6 第 13 条说明） |
| P3 | A2A 对外身份如需统一「小钰」，调整公共 Agent prompt 或路由策略 | 产品决策 |

## 7. 配置变更（DB，非代码）

| 表 | 变更 |
|---|---|
| `model_provider_config` | `modelscope.default_base_url` → `https://api-inference.modelscope.cn/v1` |
| `model_pool_config` | 新增 `Qwen/Qwen3.8-27B`、`deepseek-ai/DeepSeek-V4.1-Flash-1017`（modelscope，tier 1） |
| `global_control_config` | 新增 `realtime_voice` section（enabled/provider/api_key_encrypted/speaker/model_version/人设/审核） |
| 语音控制台 | 创建 API Key（`yuxin-realtime-voice`），开通 `volc.speech.dialog` 资源 |
