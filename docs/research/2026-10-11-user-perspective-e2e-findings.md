# 用户视角全链路测试审计（2026-10-11 凌晨）

> 类型：**内部审计快照**（非权威）。测试者以「不懂技术的普通用户」视角，经真实 API 链路
> 使用系统（用户 NILL / 管理员 admin），覆盖 基础问答 → 联网搜索 → 记忆 → 文档 → 图片 → 定时任务，
> 并联动 admin 端维护。本文档记录实测结论、已修复项与待修复缺陷（含证据与修复线索）。

## 一、结论（TLDR）

- **核心链路全部实测可用**：对话、联网搜索（带来源标注）、**记忆系统（写入/跨会话召回/偏好即时生效）**、
  定时任务（自然语言解析 + 排期）、图片上传（COS）。
- **首轮修复 1 个 P0**（审批确认/取消 HTTP 500）+ **3 项配置缺陷**（视觉链路），已提交。
- **第二轮（2026-10-11 下午）已修复全部遗留缺陷**，并额外发现并修复 1 个更深的视觉断链：
  ① `DeepSeek-v4.1-flash` 上游实测**确有识图能力**，缺的是模型行 `capabilities` 里的视觉标签（配置）；
  ② **当前轮上传的图片从未进入模型**——`AgentTaskExecutor` 把图片列表硬编码为空，
  导致「首轮发图必丢、只有下一轮从历史读回才可见」（代码）。
  详见 §3.1 与 §4 的「第二轮修复」。
- 记忆系统的体验超出预期：写入→跨会话准确召回→新偏好**下一条即生效**，且回答风格自动切换。

## 二、实测通过的能力（附证据）

| 场景 | 结果 | 证据 |
|---|---|---|
| 基础问答 | ✅ 优秀 | 结构化自我介绍（能力清单表 + 贴心说明）；主动提及已记住的既有偏好（"每天 22:00 汇总"） |
| 联网搜索 | ✅ 优秀 | 2 次 `web_search` 调用；回答含获奖者 + 成果意义 + **近五年诺奖回顾表** + **信息来源标注**（新华社/新浪等）+ 主动追问 |
| **记忆系统** | ✅✅ 超预期 | 3 次 `memory_add` 写入（身份/技术栈/风格）；**新会话准确召回全部**；"简洁+结论先行"偏好**下一条回答即生效** |
| 定时任务 | ✅ 可用 | 自然语言 → `0 0 9 * * *`（6 段）+ "每天早上 09:00:00" + 自动生成任务名；**主动追问缺失字段**（"关注哪个行业？"）；创建成功且 `next_run_at` 已排期 |
| 图片上传 | ✅ 可用 | `POST /upload-files/image` → 真实腾讯云 COS 落库 |
| 多轮上下文 | ✅ 正常 | 同会话连续"搜索→记忆→召回"上下文连贯 |

## 三、已修复项（本轮）

### P0：审批确认/取消返回 HTTP 500（已修 + 回归测试 + 提交 `626b493f`）

- **现象**：审批中心「确认/取消」**首次状态转换返回 500**（业务已写入但响应失败，前端显示报错）；
  已终态记录二次调用返回 200，掩盖了问题。
- **根因**：`confirm/cancel` 的 `auto_commit` 归还 session 后对象属性过期脱管，路由层
  `_dump_confirmation_in_thread` 序列化访问属性 → `DetachedInstanceError`。
  （历史修复只解决了「查询与序列化同线程」，未覆盖「写方法提交后对象脱管」。）
- **修复**：提交后重新查询拿 attached 实例（事件派发/续跑/返回值统一使用）。
- **测试逃逸原因**：单测用 stub session，`commit` 不触发脱管 → 本次同步修正 stub 语义
  （序列耗尽重复最后一次结果，贴近真实 DB）。
- **验证**：service 层 DUMP OK；重启后 HTTP 实测 200。

### 配置修复：视觉（图片）链路 3 项（作为「管理员维护」执行）

| 配置 | 修复前 | 修复后 | 说明 |
|---|---|---|---|
| `vision_analyze` 功能绑定 | `opencode/deepseek-v4.1-flash`（**无视觉能力**） | 保留 VolcanoArk 绑定（注：该 feature 用于后台视觉分析，非对话图片入口） | 绑定时**不校验模型视觉能力**，配错后用户侧直接炸 |
| `vision_fallback`（视觉兜底） | 空 `{"provider":"","model":""}` | `tongyi/qwen3.6-flash`（**实测 key 有效、视觉调用成功**） | 原首选方案 VolcanoArk 的 key 形如 AK（36 位），调用返回 401 |
| `image_request_policy` | `strict`（不支持视觉**直接拒绝**，不尝试兜底） | `auto_upgrade` | **注意：该值经 env 覆盖生效**（见 P1-c） |

修复后行为变化：用户发图**不再被直接拒绝**，系统正确走到视觉兜底模型（进入 P1-a 场景）。

## 三·补、第二轮修复（2026-10-11 下午，全部遗留项闭环）

### 3.1 视觉链路：上游能力核实 + 两层真实缺陷

**核实结论（实测）**：向两个上游直发含图请求，`deepseek-v4.1-flash` 均正确读出图片文字
（commandcode `api.commandcode.ai/provider/v1` 与 opencode `opencode.ai/zen/go/v1`，
响应均为「HELLO NILL - TEST IMAGE / Secret Code: ALPHA-2026」）——**模型本身有识图能力**，
问题在平台侧的配置与代码。注意上游网关有 Cloudflare 风控，非浏览器 UA 会被拦（`error code: 1010`）。

| 层 | 缺陷 | 修复 |
|---|---|---|
| 配置 | 两个 `deepseek-v4.1-flash` 模型行的 `capabilities` 无视觉关键词 → `ModelFeature.IMAGE_INPUT` 判定为假 → 带图请求被降级/拒绝 | 经 admin 接口为两行补 `vision` 标签（`PATCH /admin/models/<id>`，缓存自动失效） |
| 代码① | `resolve_runtime_language_model` 的 auto_upgrade 分支用 `fallback_model_config` 构造兜底 LLM 时**未加载该模型 key** → 401 `You didn't provide an API key`（P1-a） | 兜底构造前调用 `_try_load_key_overrides_for_config(fallback_model_config)`，与主路径对称 |
| 代码② | **当前轮图片从未进入模型**：`AgentTaskExecutor._run_once` 把 `convert_to_human_message(query, [])` 的图片列表**硬编码为空**；`SingleAgentExecutor`/`MultiAgentExecutor`/`DirectAnswerExecutor` 全链路都没有 `image_urls` 字段 | 新增 `image_urls` 并逐层透传（service → executor → AgentTaskExecutor → 首条 HumanMessage），direct_answer 同步支持多模态分块 |

**实测验证**：新建用户 + 全新会话首轮发图 → 模型准确读出图片内容（含颜色与版式描述）；
`AgentTaskExecutor` 回归测试钉住「本轮图片必须进入 HumanMessage、无图时保持空列表」。

### 3.2 env → admin 覆盖点清理（P1-c 全景）

审计结论：`global_control_config` 各 section 的消费者**已是 admin 权威**（env 仅在 DB 不可用时兜底），
但视觉两项为「env 优先」且 Flask 配置默认值（`strict`）恒存在，使 admin 配置**永不可达**。已处理：

| 项 | 处理 |
|---|---|
| `IMAGE_REQUEST_POLICY` / `VISION_FALLBACK_*` | 反转为 **admin 优先 → env 首启兜底 → 默认**；删除「入口级 env 前缀」覆盖（零生产使用） |
| `LLM_REQUEST_TIMEOUT` | 反转：模型配置（admin 模型池 attributes）优先，env 仅兜底；删除「清除 request_timeout」的兼容逻辑 |
| `GPT_TRANSCRIBE_ENABLED/MODEL` | 反转：admin 配置的 ASR 模型优先，env 仅首启兜底 |
| `runtime_limits`（新板块） | `AGENT_LISTEN_TIMEOUT_SECONDS` / `TOOL_CONFIRMATION_WAIT_SECONDS` / `MIDTURN_REDIRECT_TTL_SECONDS` / `SCHEDULE_STALE_RUN_HOURS` / `APP_TIMEZONE` 五项 env-only 业务参数收编进 admin（含时区合法性校验 + 30s 进程内缓存 + admin 更新即失效） |
| 死/误导 env | `.env.example` 删除 `SANDBOX_*`（5 项零读取）、`AGENT_CHECKPOINT_BY_CONVERSATION`；`docker-compose.yaml` 删除 `SKILL_CATALOG_SYNC_ENABLED`、`AGENT_CHECKPOINT_BY_CONVERSATION`（代码已不读取，属误导） |
| 反向断链 | 回收站链路的 `OS_AUTOMATION_URL/TOKEN` 改走 `get_tool_credential`（admin 凭证优先），此前管理员在 `/admin/tools` 配的 host_os 凭证在这条链路上不生效 |

未迁 admin 的项（需「admin 板块 + UI」成对交付，登记为待办）：`CONTEXT_COMPRESSION_*`（7 项，
其中模型名应改为 admin 模型绑定）、`OUTBOUND_WEBHOOK_*`、`ALLOW_MOCK_PAYMENT`、`RENDER_*`、
IM/OAuth 第三方凭证板块、`STORAGE_BACKEND` 历史归属后端、`DESKTOP_GATEWAY_MODE` 的 UI 暴露。

### 3.3 其余缺陷修复

| 编号 | 缺陷 | 修复 |
|---|---|---|
| P1-b | 对话内无法创建定时任务（`builtin_tool` 无定时类工具） | 新增 `schedule_tool` provider（`create_scheduled_task` / `list_scheduled_tasks`），四件套 + `providers.yaml` 登记 + 运行时挂载点；5 段 cron 自动补秒位；cron 可读化（`0 30 8 * * 1` → 「每周一 08:30」）。**入口：对话内直接说「每天 9 点…」** |
| P2-a | 审批文案含 `execute_code` 等内部标识 | 新增「工具 → 用户可读动作」映射（如「在隔离环境中运行一段代码」），审批卡片/推送/审批中心统一以动作开头，工具名降级为括注；取消/超时文案同步用户化 |
| P2-b | 结构化输出对无能力模型每次先 400 再降级（日志洪水） | 新增按模型（名 + base_url）的能力探测缓存（TTL 1h）：确认不支持后直接走 JSON 文本路径，不再重复发注定 400 的请求 |
| P3 | 非法编码请求体返回 500 | 注册 `UnicodeDecodeError` 处理器 → 400 `invalid_encoding`，只记一条 warning（不再打整段堆栈） |

## 三·补2、第三轮修复（2026-10-11 晚，继续实测驱动）

在「继续跑未覆盖链路」过程中又发现并修复 6 个真实缺陷（全部为实测触发，非推测）：

| # | 缺陷（实测证据） | 根因与修复 |
|---|---|---|
| 1 | 文档导出：Agent 只能在本机装依赖跑脚本 | 新增平台侧 `export_document`（docx/xlsx/pptx/pdf，开源库渲染）+ 挂载点 + 单测；实测三格式对话内导出成功并可下载校验 |
| 2 | **上游 400 `Too many images in request: 104 > 64`**：会话发过几张图后，**整个对话再也发不出消息** | 两条路径都在无上限回放历史图片：①`TokenBufferMemory` 历史回放（按「由新到旧」预算封顶 8 张，单一实现供两条读取路径共用）；②**会话级 checkpoint 会把历史轮次的图片块带进下一轮**（`prune_message_images` 在三个 LLM 调用点统一裁剪：只保留最近 2 条消息的图片、总量 ≤16，其余降级为 `[图片]` 占位）；另在 `convert_to_human_message`（所有入口构造多模态消息的唯一出口）加单请求上限 16 张 |
| 3 | 图片编辑：能力存在但**用户看不到图** | ①三个 qwen 图片工具各写一套返回值（文本/多行 URL），前端只认 `ok+artifacts` → 新增 `image_result.build_image_result` 统一信封（单一构造入口）；②`qwen_image_edit_2509` **未挂载**在助手运行时工具里、关键词也命中不到「帮我把它去掉」这类口语 → 固定挂载 + 补齐口语关键词；实测：对话内改图成功并返回图片卡片 |
| 4 | 渲染纯画面视频时日志出现「视频音轨抽取失败」整段堆栈（**看起来像故障，实为正常降级**） | `extract_video_audio` 区分「视频无音轨」这一正常情形；视频解析按 info 记一行；字幕兜底给用户可读提示（原为裸 RuntimeError 文案） |
| 5 | `PATCH /admin/agents/<id>` 授权 **500**（写成功、响应失败） | `auto_commit` 归还 session 后 ORM 对象脱管，路由跨线程 `_dump_agent` 访问 `updated_at` → DetachedInstanceError（与审批 P0 同型）；改为「同线程内重新查询 + 序列化」（create/update 两处） |
| 6 | admin Agent 读到的内置工具清单**字段全为 null**（id/provider/enabled/source/凭证状态全丢） | `builtin_tool` 板按「扁平工具」读取，而 `BuiltinToolService.get_builtin_tools()` 返回的是**按 provider 分组**结构（凭证状态挂在 provider 级）→ 按真实结构展开为「一工具一行」并带上凭证状态；实测：Agent 现能如实回答「77 个工具中 33 个未配置凭证，缺哪些 key」 |
| 7 | **画像库同步长期静默失效** | `profile_graph.sync_from_explicit_episodes` 的 Cypher 里用 `#` 作行注释（Cypher 只认 `//`）→ 查询恒语法错误、被 try/except 吞成一条 warning；已修 + 新增 `test_cypher_comment_guard.py` 全仓守卫（防复发） |

**本轮未覆盖验证结论**：文档上传→对话引用（✅ 正确读出上传文件的三项事实）、图片编辑（✅ 改图并回传）、
视频生成（✅ 8 秒竖屏渲染完成并入库成品库，无音轨视频不再报错）、admin Agent 自治（✅ 授权后读取真实平台状态并汇报）。

---

## 三·补3、第四轮：审批链路专项（用户提问驱动）

用户问「为什么每个任务都要审批」后做的专项排查与整改（**审批只针对 11 个高风险工具**，
其余工具从不弹卡；实测审批记录只落在 execute_code / computer_action / browser_action / run_os_task 上）。

| # | 发现 | 处置 |
|---|---|---|
| 1 | **智能审批（免确认）功能形同虚设**：管理端建策略时 `tool_name` 存**显示名**（「高德天气查询」）、`tool_id` 才是工具代码（`gaode_weather`），而运行时用工具代码只匹配 `tool_name` → 高风险工具（英文代码名）的策略**永不命中**（实测 `should_auto_approve('gaode_weather')=False`，用中文显示名查才 True） | `SmartApprovalPolicyService` 改为 **tool_name / tool_id 双列匹配**；新增断言匹配列的回归用例 |
| 2 | 沙箱跑代码需审批（用户判断：跑在沙箱里不污染本地，应直接放行） | 按 admin 既有治理机制为 `execute_code` 建策略（`require_confirmation=false`）→ 智能审批自动放行；**危险容器命令仍拦截**（`--privileged`/宿主挂载等）。实测：沙箱跑 Python 一次通过、无审批卡 |
| 3 | **路由日志 `tool_candidates` 列恒为空**（用户据此怀疑「工具池没生效」） | 实为**观测缺陷**：该列只由 `decide()` 内 finalize 写，而助手链路收尾会再 finalize 一次（不传这些字段）→ 列恒空；`routing_decision` 里的 `tool_subset` 一直是有的（实测 3 个工具）。已在收尾 finalize 补写 `tool_candidates / filtered_out_tools / agent_candidates / task_classification`；实测现在能看到真实选择结果（如 `['python-debugpy','execute_code','wolframalpha_query']`） |
| 4 | `create_pending` 的 `message_id` 空串 → `invalid input syntax for type uuid: ""` → 整条路由日志创建失败并打堆栈 warning | 空串归一为 None |
| 5 | 审批中心无限累积历史（**已决议记录永不删除**，实测残留 8 月老记录，用户反馈「很杂乱」） | 兜底扫描任务内新增留存清理：已决议记录超 30 天物理删除（决议留痕在 `tool_invocation_audit`，不丢审计）；本次另按用户要求清掉 49 条 `run_os_task` 历史记录 |

**关于「工具池/Agent 池是否生效」的结论**：两者都生效——工具池（`ENABLE_TOOL_POOL_RETRIEVAL=true`）
实测能为「导出成 Word」选出 `export_document`、为沙箱任务选出 `execute_code`；
Agent 池（`ENABLE_AGENT_METADATA_ROUTING=true`）在路由日志里可见候选与计划。
之前「文档任务一直用沙箱」的真实原因是：**当时没有专用工具**（本轮才补 export_document 与图片编辑），
且补上后未固定挂载、口语关键词命中不到；工具池是「给候选 + 由模型选择」，不是硬路由。

---

## 三·补4、第五轮：工具池「关键词 + LLM 语义兜底」专项核查

用户追问「关键词未命中时不是会用 LLM 挑工具吗，为什么还是没命中文档工具」。核查结论：

**机制本身在工作**（实测 6 类文档查询，`export_document` 均被关键词命中并排在首位；
关键词完全未命中的查询如「帮我做一份交付材料，对方要能直接打印」→ LLM 语义兜底选出
`export_document` + `docx` + `pdf`，`match_type=llm`）。

**用户看到「没命中文档工具」的真实原因是两条**：

1. **当时平台没有文档导出工具，只有 `docx` 提示词型技能**：`docx` 技能（`executor_type: prompt`）
   的 `task_keywords` 是 `['Word','DOCX','Documents','Office','Productivity']`——「导出成 Word 文档」
   会**关键词命中这个技能**，但提示词型技能的执行方式就是「教模型写脚本」，模型于是去沙箱跑
   `execute_code`。**工具池命中了，只是命中的那个"工具"的实现本身就是跑脚本**——这正是
   「有工具却一直在用沙箱」的观感来源。
2. **宽松关键词命中会挤占 LLM 名额（已修）**：`description` 子串匹配（最宽松的一层）与
   `task_keywords`/`tool_name`（高精度）共用一个预算，宽松命中一旦占满 `max_tools` 就
   **完全跳过 LLM**（原实现 `len(keyword_hits) >= max_tools` 即提前返回）。
   现按强弱分离：高精度命中占满预算时保持零 LLM 调用（快通道价值不变）；
   强命中不足或只有宽松命中时，**LLM 语义选择优先**、宽松命中只在预算有剩时补位。
   回归用例：`test_tool_selector_service.py::TestWeakKeywordDoesNotStarveLlmFallback`。

**遗留（属成本档位，非机制缺陷）**：简单任务档 `max_tool_count=3`（`cost_policy_service`：
简单 3 / 中等 6 / 复杂 10 / 低预算 4）。复合查询（如「查天气后整理成交付材料」）里两个天气
工具占掉 2 个名额后，语义通道只剩 1 个——实测补的是 `web_search` 而非文档工具。
若希望复合意图更稳，可上调简单档名额（需产品/成本权衡）。

---

## 三·补5、第六轮：定时任务 / 视频剪辑 / admin 草稿链路（继续跑未覆盖测试）

继续按「未覆盖清单」跑链路，又发现并修复 6 个真实缺陷：

| # | 缺陷（实测证据） | 根因与修复 |
|---|---|---|
| 1 | **定时任务执行锁从未释放**（高危）：1 分钟任务跑一次后被锁占到 TTL 过期，期间每分钟的触发全部「正在执行中，跳过重入」；日任务当天不再执行 | `execute_task` 的 finally 调 `self._release_lock(lock_key, lock_token)`，而该方法是 staticmethod（签名含 `redis_client`）→ `TypeError` 被 except 吞成一条 warning，锁从未真正删除。已补 `self.redis_client` 实参；新增**行为级**回归（跑完/抛错两种情况都断言锁已删除）——既有测试只 inspect 源码文本，因此漏掉了签名错配。实测：清残留锁后 17:26 再次成功执行、17:27 又起新 run |
| 2 | 视频剪辑：模型把知识库**名称**「成品库」当 UUID 传 → `invalid input syntax for type uuid: "成品库"` → **事务中止**（后续语句全部 InFailedSqlTransaction）→ 字幕任务不可读地失败 | 新增 `KnowledgeBaseService.resolve_kb_and_document_refs`（**UUID 与名称都接受**；同名时优先系统预置成品库；找不到给可读错误列可选项），四个视频编辑工具统一走 `_refs.resolve_refs`（单一实现）；任务侧 `_delegate` 异常先回滚事务，避免 aborted 事务连带失败 |
| 3 | 静音视频的「无音轨」判定失效：字幕任务三连败并重试 | 判定只扫 stderr 前 200 字符，而 ffmpeg 先打一大段 banner、真正的 `does not contain any stream` 在末尾 → 漏判。改为扫**完整 stderr**（含 `matches no streams`），实测静音视频现返回「视频无音轨」 |
| 4 | 视频剪辑异步任务失败**只进日志**：工具已回「已提交后台处理」，用户永远等不到结果也不知道原因 | 复用渲染链路的 `document_index_notification` 通道新增失败回告（`notify_video_edit_failed`），四个任务统一接入；可读原因出现在用户侧 |
| 5 | **admin Agent 的 supervised 写操作是死胡同**：草稿能生成、能列出，但**没有「应用」入口**（`AdminChangeDraftService.apply_draft` 零调用方，apply 请求 404）——Agent 却告诉管理员「去审批界面点应用」 | 补 `POST /admin/agents/<id>/drafts/<draft_id>/apply`（先落台账再执行板块动作）与 `/rollback`；前端 admin Agent 对话页新增「待批准变更」面板（应用/回滚 + 双语文案）。实测闭环：草稿 applied + `url_shortener` 真被停用（`source=custom` 防 YAML 覆盖） |
| 6 | 草稿 payload 缺 `tool_id`（Agent 只给 `name/provider`）→ 应用时必失败 | `update_enabled` 的工具引用改为**支持 id 或 name(+provider)**（唯一时解析，同名多 provider 要求补充）；实测按名称应用成功 |

**顺带修复的用户可读性**：本机能力失败时桥返回裸 `unauthorized` → 翻译为「桌面端未连接或凭据已过期：请打开桌面端并登录…」（保留 `error_code=desktop_unauthorized` 与 `detail` 供排障）。

**桌面端环境发现（非本次改动引入，需人工处理）**：客户端进程在运行且**库中 token 直连桥是通的**，但 `desktop_device.last_seen_at` 停在 00:44（租约 `DEVICE_ONLINE_TTL_SECONDS=180s`）→ 服务端判定离线 → 回退静态 token → 桥拒收。根因在客户端侧：`credential.bin` 不存在（safeStorage 持久化未成功）→ 重启后无凭证、不注册设备，需**在桌面端 GUI 登录一次**恢复（Agent 无法代做 GUI 登录）。

**本轮完成的链路验证**：记忆（写入 / 清指针后的**真跨会话召回** / 机密确认卡片 / 敏感度落库）、定时任务真到点执行（含结果回投会话）、审批全链路（触发→挂起→审批中心确认→**复活续跑**并如实报告执行失败）、视频裁剪提交、admin Agent 自治读写（含草稿闭环）。

---

## 四、首轮待修复清单（**均已修复，保留为历史记录**；修复明细见 §三·补）

### P1-a：视觉兜底链路未注入 API key（图片功能最终不可用）

- **现象**：自动升级到兜底模型后调用返回 `401 - You didn't provide an API key`
  （切换为 key 实测有效的 tongyi 后依旧，证明不是 key 本身问题）。
- **定位线索**：`resolve_runtime_language_model` 的 key 加载
  （`_try_load_key_overrides_for_config`）只针对**原始模型配置**执行（line 1352）；
  进入 `auto_upgrade` 分支后用 `fallback_model_config` 构造兜底 LLM 时**疑似未重新加载该模型的 key**。
- **影响**：上传图片 + 提问的真实用户场景最终失败（"帮我处理这张图"第一颗子弹哑火）。
- **建议修复点**：兜底 LLM 构造前对 `fallback_model_config` 调用 key 加载（与主路径对称）。

### P1-b：Agent 无法创建定时任务（对话内无工具）

- **现象**：用户说「每天早上 9 点提醒我看行业新闻」→ Agent 记录偏好 + **当场执行一次**，
  **未创建任何定时任务**（DB 无记录）→ 明早不会有主动汇报，用户期望落空。
- **证据**：`builtin_tool` 表**无任何定时/提醒类工具**（查询 0 行）；
  定时任务功能本身完整（`schedule_task` 表 + `/schedule-tasks` 全套 API + 自然语言解析）。
- **影响**：「主动帮用户干活」的核心承诺在对话内不可达（只能用户手动画页创建）。
- **建议修复点**：将定时任务创建暴露为 Agent 工具（复用 `ScheduleIntentParser` + `create_task`）。

### P1-c：配置双源——env 优先级高于 admin 配置（管理员改了不生效）

- **现象**：admin 页/接口把 `image_request_policy` 改为 `auto_upgrade`（DB 已写入），
  但运行时仍读 `strict` —— 因为 **`api/.env` 里有 `IMAGE_REQUEST_POLICY=strict`**，
  读取优先级为 `入口级 env > 全局 env > admin 配置`；
  最终由测试者改 `.env` + 重建容器才生效。
- **同类**：`VISION_FALLBACK_PROVIDER/MODEL` 等业务策略同样 env 优先。
- **影响**：违反仓库「系统配置统一走 admin」规则；管理员无法通过 admin 生效此类策略，且无提示。
- **建议**：业务策略类 env 收敛为「admin 优先（env 仅首启兜底）」或直接移除（对齐既有规则），
  并对存量 env 条目做迁移/登记。

### P2-a：文档导出意图的工具选择不优 + 审批文案技术化

- **现象**：用户说「导出成 Word 文档」→ Agent 选择 `os_terminal`，执行
  `pip install python-docx` + 本机 Python 脚本 → 触发高危审批。
- **问题**：① 导出文档不应依赖在用户机器装依赖（应走平台文档能力/云端渲染）；
  ② 审批提示文案含 `execute_code`、「审批中心」等术语——目标用户（不懂技术）无法理解。
- **修复线索**：为文档导出提供专用工具；审批提示改为用户语言（"需要你确认一次高风险操作"）。

### P2-b：结构化输出对无能力模型每次先 400 再降级（日志洪水 + 无谓往返）

- **现象**：`deepseek-v4.1-flash` 不支持 `response_format`，结构化调用每次先报
  `400 - This response_format type is unavailable now`，再降级为 JSON 文本解析。
- **实测**：测试期间（05:11-05:15）日志中该 WARNING **每分钟多条**。
- **影响**：记忆评分等结构化场景每次多一次失败往返（延迟） + 日志噪音；
  功能有降级兜底未中断。
- **建议**：结构化调用前探测/缓存模型能力，或为结构化密集的 feature 绑定支持该能力的模型。

### P2-c：审批落库与对话提示存在秒级时序空窗

- **现象**：对话输出「已暂停，请去审批中心确认」时立即查询审批列表可能为**空**（记录稍后才可见）。
- **影响**：手快的用户点进审批中心看到空列表，误以为系统出错（数秒后自行消失）。

### P3：非法编码请求体返回 500（应为 400）

- **现象**：非 UTF-8（如 GBK 中文）请求体 → `UnicodeDecodeError` → **500**。
- **根因**：`request.get_json(force=True, silent=True)` 的 `silent` 不覆盖底层解码异常。
- **影响**：正常客户端（浏览器/SDK 均发 UTF-8）影响小；但异常输入应返回 4xx。

## 五、未覆盖 / 待续

- **图片编辑**（"把图片上的 XX P 掉"）—— 被 P1-a 阻塞（先修 key 注入）。
- **视频剪辑链路**（素材获取 → 渲染 → 成品）—— 未测试（含渲染 worker）。
- **admin agent 无人值守自治**（`admin_agent` feature 已确认 enabled+bound，含 `AutomationLevel`
  与 board tools）—— 未跑完整自治流程。
- 文档上传 → 对话引用处理（知识库入库链路）—— 未测试。

## 六、建议优先级

1. **修 P1-a**（视觉兜底 key 注入）—— 一行级修复，修完图片链路即可全通；
2. **修 P1-b**（定时任务工具）—— 补齐「主动干活」承诺；
3. **处理 P1-c**（env/admin 优先级）—— 对齐「配置统一走 admin」规则；
4. P2 系列（文档工具选择、结构化探测、审批时序、错误码）按迭代排期。
