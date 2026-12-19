# 存储层与读取路径 -- 代码实现

> 本文档为主架构文档的子模块，包含存储分级、读取路径、漏斗压缩、Memory Digest 的完整代码实现。
>
> **注意**：源文档存在换行符合并问题（所有换行符被替换为空格），导致代码块的缩进和分行可能不完美。代码逻辑和内容完整，但建议配合原始源文档阅读以获取最佳格式。

> **v5.6 实现更新（2026-10-21）— 检索访问反馈闭环**
>
> - `MemoryRetriever.retrieve` 在返回最终结果前调用
>   `touch_memory_access(driver, owner_key, node_ids)`，对命中且属于该主体的
>   `:MemoryNode` 批量回写 `access_count += 1` 与 `last_accessed`。
> - 只在**最终返回集**上回写（早停/机密切分之后），不记录召回候选；
>   System 1 返回的是 Digest 文本、无具体节点，不回写。
> - best-effort：失败只记日志，绝不影响召回结果。
> - 意义：为 SalienceScorer 的复述强化与 Hebbian 衰减提供真实读取信号。

> **v5.39 清理既有测试债：42 → 12（2026-11-11）**
>
> 全量 5480 passed / 42 failed。先做对照（撤掉 v5.38 的 FK 再跑）证明**全部与迁移无关**，
> 再按根因批量修，已修 **30 个**，并顺手改掉两个真实实现 bug：
>
> **真实 bug（生产会 500）**
> - `admin_routes_2.async_admin_workflow_publish` 引用了**未定义的 `account`** →
>   `NameError`，工作流发布接口必然 500。改为 `_resolve_admin_operator()` 取审计身份
>   （权限由全局 admin RBAC 门禁负责）。
> - `support._resolve_admin_operator` 用 `admin.get("id")`，对测试替身常用的
>   `SimpleNamespace` 会 `AttributeError`；改为 dict/对象两种形态都兼容。
>
> **测试漂移（实现改名/迁移后测试没跟）**
> - `_generate_summary_and_update`（已删）→ 分段摘要迁到 `_schedule_segment_close`，
>   且**不再依赖长期记忆开关**（19 个用例的断言同步）；
> - `TokenBufferMemory`（已删）→ `ContextOrchestrator`（5 处 mock 替换）；
> - 管理端 fake service 统一缺 `admin_user_id` 审计参数（create/update/delete/set_enabled/
>   batch_update_risk 等，6 处）；
> - 草稿 apply 已收口到 `AdminWorkspaceService`（BFF 统一），旧用例逐一 mock
>   AgentService/DraftService/BoardExecutor 的写法重写为「委托给 workspace」；
> - `_DummyQuery` / `_UploadQuery` / `_FakePrincipal` 等替身缺新代码会调用的方法/字段
>   （`first/all/scalar/count`、`all`、`admin_user_id`）。
>
> **剩余 12 个（未修，需单独判断）**：`asgi_app` 1（500）、`module_singletons` 1、
> `user_routes_9` 2（fake driver `session_obj` 为 None）、`account_service` 1（字典断言）、
> `embeddings_service` 2（lambda 缺 `query_embedding_cache`）、`tool_confirmation_suspend` 1、
> `recycle_bin_quota_release` 1（AttributeError 已修，断言仍不符）、
> `schedule_execution_service_admin_agent` 1（断言分支未走到）、
> `tool_pool_governance_integration` 2（**mcp 工具未出现在池里，疑似真实断链**）、
> `admin_agent_board_tools` 1、`tool_credential_encryptor` 1（凭证解密失败，疑密钥变更）。
> 其中「mcp 工具池缺失」与「asgi 500」建议优先查，可能是真实缺陷而非测试漂移。

> **v5.38 补齐 conversation/message 归属外键（2026-11-11）**
>
> v5.37 清理时暴露的根源：`conversation.created_by` / `message.created_by` **没有外键**，
> `message` 表更是一条 FK 都没有（连 `conversation_id` 都无约束）。
> 后果：删账号既不报错也不级联 → 对话/消息变成指向不存在账号的空壳，仍留在列表里
> （本次清出孤儿对话 579 / 孤儿消息 760）；删对话也不会删消息。
>
> 迁移 `z9c1b2a3d4e5` 补三条 FK（全部 `ON DELETE CASCADE`），并清理加约束前的存量孤儿：
>
> | 约束 | 语义 |
> |---|---|
> | `fk_message_conversation_id` | `message.conversation_id → conversation(id)`：删对话即删消息（根治孤儿消息） |
> | `fk_message_created_by` | `message.created_by → account(id)`：删账号即删消息 |
> | `fk_conversation_created_by` | `conversation.created_by → account(id)`：删账号即删对话（该列可空，访客/系统会话不受影响） |
>
> 配套三个索引（级联删除与按人查询都依赖）。迁移图守卫 5 passed。
>
> 实测级联：建账号+对话+消息后删账号 → 对话 0 / 消息 0；建对话+消息后删对话 →
> 该对话消息 0。以后删账号不再需要手动清孤儿（`purge_non_production_accounts.py`
> 里的孤儿清理保留为兜底，覆盖历史残留）。

> **v5.37 账号清理：147 → 4（2026-11-11）**
>
> 记忆清空后账号列表仍有 147 个（93 个 email 为空），继续按主体清理到 **4 个**：
>
> | 保留 | 用途 |
> |---|---|
> | `admin@example.com`（超级管理员） | 管理后台登录 |
> | `nill.accept@example.com`（NILL） | 常用测试用户，11 条真实画像 |
> | `realpath_p0@realpath2.local`（林小雨） | 召回评估基线 41 条 |
> | `xiaobai@novice.local`（非技术用户） | 真实走查 21 条 |
>
> 删除 **143 个账号 + 2008 行关联数据**，并清孤儿对话 579 / 消息 760
> （`conversation.created_by` / `message.created_by` **没有 FK 到 account**，
> 删账号不会自动清，会在对话列表留下空壳——这一步必须显式做）。
>
> 删除顺序按依赖分层（否则 FK 报错）：
> 1. **二级子表**（无 account 列，需经父表子查询）：`work_item_event`、
>    `knowledge_segment_embedding_1024/1536`；
> 2. **直接引用 account 的表**（子→父）：知识库 segment/document/base → 工作项
>    mandate/item → 定时任务 run/task → 记忆 → app → 审计/路由日志 → 平台草稿/会话；
> 3. 最后删 account；
> 4. 清孤儿对话/消息。
>
> 归档 `purge_non_production_accounts.py`：必须显式 `--keep-email` 才允许执行，
> 默认 dry-run 会列出每个账号的 KEEP/DROP 与各表待删行数。
> 最终：accounts 147→**4**、conversations 746→167、messages 1295→535、
> memories_active **73**、Neo4j 记忆节点 76、问法向量 666 行、图孤儿 0。

> **v5.36 彻底重置：全库 2640 → 73 条，从新规范重新开始（2026-11-11）**
>
> 前提：当前无真实用户在用，历史数据里压测/自动化测试/一次性验证产生的记忆占比极高。
> 按「从新规范重新写入」的口径做了一次彻底清理，**只保留三份有价值语料**：
>
> | 保留 | 条数 | 用途 |
> |---|---:|---|
> | 林小雨 `realpath_p0@realpath2.local` | 41 | 召回评估基线（真实写入链路语料） |
> | 非技术用户 `xiaobai@novice.local` | 21 | 真实走查语料（20 条生活化对话 + 1 条摘要） |
> | NILL | 11 | 真实画像（见下） |
> | **合计** | **73** | 锚点覆盖 **73/73**、问法向量齐备 |
>
> **NILL 梳理结果（147 → 11）**：保留全部「真实画像」，删除 136 条功能测试流水与测试假设：
> - 保留：AI 系统架构工程师身份 / Tesla Model Y / 每周五写周报（四段式）/ 周末爬山 /
>   回答简洁先给结论 / 周报要点式 / 视频草稿先审阅再出片 / 交付文档固定文件名 +
>   不重建已有文件 / 新闻最多三条摘要优先 AI / 小红书 1 万粉目标 / 写内容先结论再三条要点。
> - 删除：127 条 diary（「把产物存入知识库」「删掉星空壁纸偏好」「调用 memory_remove」
>   这类操作流水）+ 测试密码记录（含 secret）+ `os_workspace_scope` 授权测试 +
>   翻译风格测试 + `schedule_result` 反馈测试 + 星空壁纸测试假设。
>
> 其他清理：synth 压测语料 869 条、email 为空的自动化测试账号 376 条
> （SchedObs / qatest / e2e / dbgui）、`@local.invalid` 30 条、qa_user 21 条、
> 旧版 `realpath.local` 语料 240 条、admin 测试账号 22 条；反向孤儿 36 条（PG 有、图无）。
>
> 归档可复用脚本 `purge_non_production_memories.py`：按**主体白名单**清理（默认 dry-run，
> 必须显式 `--keep-email/--keep-name` 才允许执行，防止手滑清库），删除 PG 行并同步
> 清 Neo4j 节点。与 `clean_garbage_memories.py`（按内容判垃圾）、
> `clean_orphan_graph_nodes.py`（清图孤儿）三者分工明确、互不重叠。

> **v5.35 数据卫生：垃圾记忆与孤儿图节点清理（2026-11-11）**
>
> 两个可重复运行的清理脚本（默认 dry-run，需 `--apply`）：
>
> **① `clean_garbage_memories.py`（PG 侧，删 99 条）**
> 判据只针对「确定无信息量」，**不按长度判**——首版曾把「用户住在杭州」「用户喜欢吃苹果」
> 这类短句列入候选，实际是高价值画像，已明确排除：
> - A 探针（60）：`只回复…`、`不要调用任何工具`、`1+1等于几`、`未获得有效回答`、
>   `心跳正常`、`请检查当前平台 Agent 池` —— 链路自测语或失败对话记录；
> - B 状态占位（2）：`没有进行任何活动`、`本次未完成`、`任务中断`、`任务执行失败`；
> - C 重复副本（37）：同主体 + 同内容多副本，保留最早一条。
>
> 执行结果：active 2640 → **2541**；验证 `probe_left=0`、`status_placeholder_left=0`、
> `dup_groups_left=0`，画像保留（「用户住在杭州」1 条、「美式咖啡」25 条未受影响）。
>
> **② `clean_orphan_graph_nodes.py`（Neo4j 侧，删 379 个孤儿）**
> 历史删除记忆只删 PG 行（子表 FK CASCADE 会清向量与问法向量），**图节点漏删**：
> 5356 个 MemoryNode 里 379 个是记忆类孤儿（diary 118 / episode 203 / preference 17 /
> habit 11 / identity 16 / aversion 9 / capability 2 / semantic 3）。
> **`entity` 节点（2394 个）不碰**——Entity 是「只存图、无 PG 投影」的设计，
> 删了会破坏关系网络；这也是首版「孤儿 2773」里 2394 的来源，必须按类型白名单判。
>
> **已知残留（未修）**：清理后 PG 有 2645 条 `embedding_node_id`，Neo4j 记忆类节点
> 2443 个 —— 约 **202 条记忆「PG 有、图无」**（历史误删或迁移丢失）。影响：图通道与
> 图扩展召回不到它们，但向量通道与字面通道仍可用（召回不至于完全失效）。
> 要修需重建图节点（成本高、收益低），暂记录不做。

> **v5.34 模糊提问反问 + A/B 澄清卡片（2026-11-11）**
>
> 承接 v5.33 的结论（单轮模糊指代不能靠猜）：既然画像展开会挑错对象，那就**反问**。
>
> **触发条件**（`MemoryRetriever._detect_clarify`，唯一判定点）：
> - rerank top1 < `retrieval.clarify_top1_max`（0.01）——正常召回在 0.02–0.9，模糊只有千分位；
> - 提问 ≤24 字、非寒暄/元问题/自省；`temporal` 只排除真正的回顾问句（「我昨天做了什么」），
>   「最近最要紧的事顺吗」含「最近」也照样触发；
> - 至少 2 个可用候选（`label` 由记忆内容清洗：去掉「用户：/助手：」前后缀、截 28 字）。
>
> **契约**：`MemoryRecallOutcome.clarify` + `clarify_payload()` → `{reason, query, options:[{id,label}]}`。
> 只带结构化选项与原问题，**不带任何展示文案**（标题/按钮由前端 i18n 渲染）；
> 事件 `memory_clarify_required`（用户端 QueueEvent 与 admin 枚举各一份，契约独立）。
>
> **澄清优先于机密确认**（冒烟实测）：首版两者同时弹，用户面对「选哪件事」和
> 「是否允许读取密码」两张卡，模型还追问机密授权。现改为 clarify 时清空记忆正文、
> 不发确认帧、只注入「先反问确认」指令。
>
> **统一组件**：`shared/components/chat/ChatClarifyCard.vue` + `shared/models/memory-clarify.ts`
> + `shared/views/chat-stream.ts` 的事件分支 —— 用户端 HomeView 与管理端 PreviewDebugChat
> 引用同一份，选 A/B 按 i18n 模板拼「关于「X」，原问题」直接发送，选「都不是」回填原问题。
>
> **实测**：
> - 触发准确性：4 条模糊样本 3 条触发（「这样搭配着行吗」0.0011、「要翻译件吗」0.00065、
>   「最近最要紧的事顺吗」0.0062），2 条正常召回**全部不触发**（0.025 / 0.020，无假阳性）；
> - 端到端（浏览器）：卡片出现 → A/B 是「减脂」「季度总结」→ 点 A 后 DB 里出现
>   「关于「用户想减脂；…」，这样搭配着行吗」；模型回答是反问句
>   （「『这样搭配』具体指什么呢？方便补充一下方向吗，比如：① 穿搭 ② 饮食 ③ 设备组合…」）。
>
> **已知局限**：「小孩去要准备什么呀」的 top1 是 0.31（交叉编码器自信但错），阈值识别不到，
> 不会反问。这类只能靠「答案自洽性检查」（让模型判断记忆是否真回答了问题），成本高，未做。
>
> 顺带修了冒烟暴露的既有断链：`AppConfigService.get_langchain_tools_by_mcp_bindings`
> 体内引用未定义的 `billing_context` —— 调用方传了会 `TypeError`、不传会 `NameError`，
> 两条路都被静默吞掉（MCP 工具加载不出来，表现为「任务执行失败」）。

> **v5.33 召回等待预算按指挥官复杂度动态化 + 画像展开实验（结论：不做）**
>
> **一、召回等待预算动态化（已落地；2026-12-19 随查询理解改绑 DeepSeek 放宽）**
>
> `MemoryRecallHandle.result(timeout)` 的等待预算改为按指挥官复杂度分档
> （`assistant_agent_service._recall_wait_budget_for_complexity`）：
>
> | 复杂度 | 等待预算 | 理由 |
> |---|---:|---|
> | `simple`（直达回答） | 14.0s | 查询理解改绑 DeepSeek（超时 12s）后需容纳单次翻译/消解；实际完成即返回，不固定等满 |
> | `moderate` / `medium`（占位值） | 17.0s | 与 `MemoryRecallPolicy` 普通档 18s 保持余量 |
> | `complex`（多 Agent / 长任务） | 22.0s | 任务本身要跑很久，记忆多等几秒不可感知；复杂任务恰恰最依赖长期记忆（目标/偏好/约束） |
> | 未知 / 空 | `None` | 沿用 `MemoryRecallPolicy` 按提问类型算出的预算（外部 14s / 普通 18s / 开放式 20s / 深回忆 30s） |
>
> 语义仍是「从召回启动时刻算起的总预算」——指挥官决策/工具装配已消耗的时间自动抵扣，
> 复杂任务不会在已等待时长上再叠一整份超时。占位决策写的 `medium` 与 `moderate` 同档；
> 召回线程实际完成即返回，不会因预算放宽而固定等满。
>
> **二、画像展开（实验后回滚，未上线）**
>
> 思路：单轮模糊提问（「这样搭配着行吗」「要翻译件吗」）与记忆零共享词，用画像把它补成
> 自包含问题，**只在级联兜底时**（原查询本来就要空注入）追加一条查询。
>
> 关键发现（值得记住）：**低分的根因是 query 本身太模糊，不是交叉编码器不行**。
> 「要翻译件吗」展开成「办日本三年多次签证需要翻译件吗」后，rerank 从 **0.0044 → 0.904**；
> 语义上确实命中了签证记忆。
>
> 但**多候选时必挑错**（实测 4 条）：
> - 「最近最要紧的事顺吗」→ 8 条画像里挑中「戒零食」，而不是 OKR；
> - 「这样搭配着行吗」→ 挑中「拿铁+香蕉面包」，而不是血脂/橄榄油；
> - 「小孩去要准备什么」→ 挑中「带女儿去莫干山」，而不是亲子游泳课；
> - 「要翻译件吗」→ 唯一正确的（画像里签证独一份），但别名回填后它本来就能命中。
>
> 全量 114 条对比（带 vs 不带级联）：**96.5% vs 96.5%**，一条没救回、也没打坏，
> 只有平均注入 4.7→4.6。级联阈值同时试过 0.01（让模糊查询也触发），同样无差异。
> 结论：**净收益为 0，成本是每次模糊查询多两次 LLM 调用 → 回滚**。
>
> 方法论教训：这类「指代不明」本质是**信息不足**（用户没说在指哪件事），不是检索不够强；
> 人类也需要追问。真正的解法是**多轮上下文**（coref 已能处理，见 v5.27 实测
> 「换成橄榄油这样搭配着控制血脂行吗」→ 命中），而不是让模型猜单轮的意图。
>
> 保留的副产品：`MemoryQueryRewriter._complete()`——把 rewrite / resolve 里重复的
> 「提交线程池 + 超时 + 规范化」收敛成一个执行器（带背压与统一日志 tag）。

> **v5.32 时间线浏览器冒烟：两个前端 bug（2026-11-11）**
>
> 冒烟方式（可复用）：`docker/ui-dev.sh` 切 dev → 宿主 Playwright（`chromium.launch({channel:'chrome'})`，
> 不走容器内的 browser-worker，它拒本机地址）→ 打开 `/` 后用
> `localStorage.setItem('credential', JSON.stringify({access_token, expire_at}))` 注入登录态
> → 访问 `/memory` → 点 `[data-testid="mem-tab-timeline"]`。dev 模式 API 走 `/api` 前缀
> （Vite proxy 剥掉后再转后端），生产 nginx 同前缀。
>
> 查出并修：
> 1. **时间线正文从未渲染**（存量）：`PlainTextBlock` 的 prop 是 `content`，时间线一直写
>    `:text` → 摘要与流水只有标签/按钮、没有正文。前端单测只数元素个数、不查内容，
>    所以一直没发现。三处全改 `:content`，并给测试补「正文真的在里面」的断言。
> 2. **技能空状态串到时间线 tab**：技能 `<section>` 用 `v-else` 挂在 digest 的
>    `v-if/v-else-if` 链上，切到时间线（独立 `v-if`）时链条全 false → 技能区块也显示。
>    改为 `v-else-if="activeTab === 'skills'"`。
> 3. 顺带给 `.mem-timeline-item` 设 `line-height: 1.7`（继承的 1.15 倍对中文长句偏挤）。
>
> 冒烟结果（1280×950，novice 账号）：记忆摘要 5 行正文 +「展开 17 条流水」，点开 17 条，
> 无 JS 错误、无 skills 泄漏；dev 与重新构建的生产 UI（HTTP 200）两份都验过。

> **v5.31 别名保留核心实体 + 评估口径的一次波动说明（2026-11-11）**
>
> `memory_anchor.yaml` 的 aliases 改为**五类、核心实体优先且不可省**（详见下条
> v5.30 的「已知不足」）：保留人/物/品牌/软件/地点/金额/时间点原词，再补口语同义词、
> 上位词、场景、动作；显式禁止「把具体名词换成抽象类目」。
> 解析上限 alias/questions 各 10。回填脚本覆盖 diary（此前 `<> 'diary'` 会漏）。
>
> 效果（真实走查 20 条）：平均别名 6.1 → **9.2** 个，核心实体全部保留
> （沙发/猫抓板/老婆/媳妇/家具/电动车/后胎/春游费/120块/漫长的季节/兰州拉面）；
> 召回仍 **20/20（100%）**，注入 1.25 条。
>
> **评估语料上出现一次 2.6pp 波动**：99.1% → 96.5%（colloquial 97.4→92.1、
> followup 100→97.4），注入 4.2→4.7 条。核对后确认**不是别名退化**——4 条失败
> （「这样搭配着行吗」↔ 血脂/橄榄油、「要翻译件吗」↔ 日本签证、「小孩去要准备什么」↔
> 游泳课、「最近最要紧的事顺吗」↔ OKR）的 target 别名都完整包含核心实体
> （血脂/橄榄油/深海鱼、日本/樱花/签证、亲子游泳课/游泳班、OKR/转化率）。
> 它们共同点是**需要常识推理才能对上**（「搭配」→饮食、「翻译件」→签证材料、
> 「小孩去」→游泳课、「最要紧的事」→OKR），与别名无关。
>
> 结论：38 条语料里 1 条 = 2.6pp，这类「隐晦指代」样本本身就在成功/失败边界上，
> 且别名重新生成带随机性 → 评估分数会在 ±2-3pp 内抖动。**判据仍以真实走查为准**
> （20/20），评估语料继续只做「不退化」守门；要治这类样本需要更强的语义信号
> （如把「隐晦指代问法」也纳入写入侧的问法生成），不是靠回滚别名。

> **v5.30 非技术用户真实走查：暴露 2 个真 bug，召回 60%→100%（2026-11-10）**
>
> 此前的 99.1% 有一个**测量偏差**：评估语料的问法是用 LLM「看着记忆」生成的，天然
> 与记忆对得上。这轮换成真人日常口气：新建独立账号（`novice.local`，完全避开旧
> 语料）、20 条生活化对话走真实 `write_from_conversation`、再用**换说法**的口语提问
> （「猫又拆家了」「车胎啥毛病」「银行卡那事办了没」「我养的花咋样了」）。
>
> 结果与两个真 bug：
>
> **① 问法向量在 FULL/SUMMARY 路径一直写不进去（严重）**
> `_attach_anchors` 对 FULL/SUMMARY 传的是**图节点 id**（这两条路径的返回值里
> `memory_id` 就是 node_id，没有 `projection_id`），而问法表外键指向 `user_memory.id`
> → 每条 INSERT 都 `ForeignKeyViolation`，异常被静默吞掉。所以真实生产写入的
> question 向量**一直是空的**；只有回填脚本（传 PG id）和 diary 路径（有 projection_id）
> 正常。修法：`_upsert_question_vectors` 内**先用 owner 谓词把 id 解析成 `user_memory.id`**
> （`id::text = :mid OR embedding_node_id = :mid`），调用方不必知道 id 语义。
> 修复后 20/20 条写入都带 8–10 条问法向量。
>
> **② diary 补召只取前 5 条，目标进不了 rerank**
> 真实走查召回仅 **60%**（12/20），失败 8 条全部 `rank_rr=0`——目标连 rerank 列表
> 都没进。原因：`_append_diary_recall` 的 `max_items=5`，而同一用户的近期日记多且
> 同质（都是「用户：…；助手：…」），目标常排在 6 名之外。放宽到 **20**（与 episode
> 补召的 50 同思路：视图内已按语义排序，补够数量后交给 rerank 与门槛裁）。
>
> 修复后：**召回 20/20（100%）**，且注入极精准——17 条只注入 1 条、3 条注入 2 条，
> 不是靠「多塞几条」蒙中。写入侧 20/20 带别名（6 个）+ 问法（8–10 条）+ 向量。
>
> 方法学结论：**评估语料适合回归、不适合测上限**。真实走查（独立账号 + 口语写法 +
> 换说法提问）才是硬指标；以后调优应以它为验收口径，评估语料只做「不退化」守门。
>
> 已知不足（本版未改）：别名仍会过度泛化，把核心实体换成上位词——「家具」写成
> 「家居/采购」、银行卡写成「账户/取钱」、快递写成「包裹/柜子」。这次靠问法向量 +
> 交叉编码器补上了，但字面通道没兜住。若要提升，应改 `memory_anchor.yaml` 允许并
> 要求「核心实体/对象」原样保留（属写入侧 prompt 调整）。

> **v5.29 时间线分层：日摘要为主、流水折叠、周/月摘要独立（2026-11-10）**
>
> 修两处展示错位（用户侧时间线页签）：
> 1. **混排**：`GET /memory/timeline` 此前不筛 `digest_kind`，raw 流水与
>    daily/weekly/monthly 摘要在同一条时间线里重复呈现（同一天「原始流水 + 当天摘要」）；
> 2. **日期错位**：按 `created_at` 分组，而 daily/weekly 是**次日/次周**由 consolidation
>    生成的，摘要被挂到「生成那天」而不是它总结的那几天。
>
> 改动：
> - 路由改为复用 `DiaryTimeline.query`（此前在路由里重写了一套 SQL 做时间窗聚合，
>   属于第二套实现，已删除）；分组抽成模块级 `_group_diary_timeline` 以便单测。
> - 返回结构：`days[].summary`（当天 daily 摘要，无则 null）、`days[].items`（当天 raw）、
>   `periods`（weekly/monthly，跨期 → 前端「阶段回顾」小节）。
> - 分组日期用 `period_start`（缺省回退 `day`）；时间窗按 `period_end` 判重叠
>   （周/月摘要的 start 可能早于窗口，但覆盖到窗口内就该显示）。
> - `milestone` 归**当天条目**（它是「那天发生的事」）：此前塞进「阶段回顾」，
>   语义错位且会把里程碑堆满一节。
> - `DiaryTimeline.query` 补返回 `created_at`：同日多条 daily（consolidation 重跑）
>   按时间保留最新一条——此前新旧不可知，只能碰运气。
> - 前端：日摘要常显 + 流水默认折叠（「展开 N 条流水」）+ 阶段回顾小节 + 里程碑标签；
>   i18n 双语键同步（`timelinePeriods/Daily/Weekly/Monthly/Milestone/Expand/Collapse`）。
>
> 实测（真实账号：17 raw + 1 daily + 6 milestone）：分层前 = 一天 24 条混排；
> 分层后 = `days[{2026-11-09, total=24, summary=<daily>, items=23}]`、`periods=[]`。
>
> **已知局限（不掩盖）**：daily 摘要的覆盖度取决于 consolidation 的 `_distill_diary`
> ——实测 17 条不同主题的 raw 只提炼出一句话（只覆盖其中一件）。所以前端把 raw 流水
> 做成可展开而不是丢弃：摘要不完整时用户仍能看到明细。要提升摘要覆盖率，应改
> `_distill_diary` 的 prompt 让它按主题分条输出（属 consolidation 侧改动，本版未做）。

> **v5.28 diary 也挂锚点：写入侧与召回侧在「当天说的话」上对齐（2026-11-10）**
>
> v5.27 的 99.1% 只覆盖 episode/画像类型（评估语料显式排除了 diary）。用**真实
> `write_from_conversation`** 实测发现写成 `diary` 的轮次 `aliases/questions` 全空、
> `qvec=0`——而 `EncodingPolicy` 会把日常大多数轮次短路进日记。后果：用户当天说的事
> 换个说法追问就召不回（「学陶艺」三条口语 probe 全 miss）。
>
> 修法（**不做第二条写入路径**，全部复用既有入口）：
> - `write_diary_path(embedding=...)`：日记改用 `upsert_memory_projection` 的幂等投影写向量
>   （与其它记忆同一套分表逻辑）；失败只记日志，不回滚已落库的日记。
> - `MemoryWriteService._write_diary`：生成 summary 向量 + 调 `_attach_anchors`（传 summary，
>   因为它已 strip 系统失败段落并截断）。三条写入路径（full/summary/diary）现在都挂锚点。
> - `MemoryRetriever._append_diary_recall`：**只补时间窗内（7 天）**的 diary，窗口外仍靠
>   consolidation 提炼成 Episode（那时它有长期锚点）。补召实现与 episode 补召共用
>   `_append_view_recall`（唯一实现，不是第二条通道）。
> - `_append_view_recall` 在**聚合处**统一做时间窗兜底：各通道对 `time_cutoff` 的支持不一致
>   （词面倒排没有时间维度），不能让某个分支绕过窗口。
> - `_question_vector_recall` 补上 `time_cutoff`（此前该分支没接，会绕过时间窗）。
>
> 实测（真实写入链路，一条全新的日记）：
> `aliases=6`（手工/玩泥巴/捏泥/解压/周末活动/手艺课）、`questions=9`、`qvec=9`；
> probe「捏泥巴还顺利吗」「周末那个手工课怎么样了」「城西那家工作室好玩吗」**3/3 命中**
> （改前 0/3）。回归：单轮严格口径仍 **99.1%**（direct 100 / colloquial 97.4 / followup 100），
> 平均注入 4.2 条。

> **v5.27 问法向量通道 + 召回链路的四个结构性缺陷（2026-11-10，以代码为准）**
>
> 本版把「写入侧锚点」真正接进召回，并修掉四个让端到端分数与候选级严重背离的缺陷。
> 真实写入链路语料 38 条记忆 / 114 条冻结问法（direct·colloquial·followup 各 38），
> id 级命中；每一步都是**单变量实测**（查询集冻在
> `api/tmp/memory_eval/queries_realpath2.json`，脚本见 `api/scripts/memory_eval/`）：
>
> | 阶段 | overall | direct | colloquial | followup |
> |---|---:|---:|---:|---:|
> | 仅锚点字面（v5.25/v5.26 基线） | 67.5% | 100% | 47.4% | 55.3% |
> | 修好问法通道 SQL 别名 bug | 76.3% | 100% | 78.9% | 50.0% |
> | + rerank 文档改为「检索表示」 | 79.8% | 100% | 86.8% | 52.6% |
> | + 追问全链路改用消解句（`effective_query`） | 90.4% | 100% | 86.8% | 84.2% |
> | + rerank 门槛量纲修正 | 93.9% | 100% | 89.5% | 92.1% |
> | + 候选 ID 空间归一（去重） | 96.5% | 100% | 94.7% | 94.7% |
> | + 问法覆盖 8 类语用意图（8–10 条） | 97.4% | 100% | 97.4% | 94.7% |
> | + 消解确定性兜底 / coref 选对象优先级 | **99.1%** | **100%** | **97.4%** | **100%** |
>
> 另一口径（`eval_followup_two_turn`，38 条追问）：第一轮跑真实召回、把结果当「助手上一轮
> 回答」再问追问——**followup 100%**（37/38 的第一轮召回本就带回了 target，说明断点确实
> 在「追问没接上上一轮的实体」，而不是召回能力）。
>
> - **问法向量通道**（`user_memory_question_embedding_1536`，迁移 `z5e6f7a8b9c0`）：
>   写入时为每条记忆生成 8–10 条「用户可能怎么问」，逐条向量化；召回时查询直接与
>   **问法**比余弦（每条记忆取其问法最高分），而不是与记忆摘要比。`MemoryAnchorService._upsert_question_vectors`
>   负责写（先删后插，幂等），`MemoryRetriever._question_vector_recall` 负责读（视图/层级过滤与其它分支同源）。
> - **SQL 别名 bug（曾让通道全程失效）**：owner 谓词原先用 `pg_sql_predicate("q")`，但 SQL 里 `q`
>   是**问法表**别名，生成的是 `q.owner_type` → 每查必抛 `UndefinedColumn`，且 PG 事务进入
>   aborted 后同一 session 的**所有**检索级联失败（端点 57% 的直接原因）。已改为 `um`，并在
>   异常分支 `rollback()`，禁止任何分支把事务污染扩散出去。
> - **rerank 文档 = 检索表示（唯一入口 `MemoryReranker._document_text`）**：文档 = 摘要（≤600 字）
>   \+ 可能问法 + 触发词 + 原文细节句（总 ≤1000 字）。此前只用 `content`，而写入侧摘要恰好剥掉了
>   用户口语的表层词，问法通道捞回的候选被交叉编码器打成低分、在 top_k 截断时丢掉
>   （并集候选 82.5% → 重排后 78.9%）。锚点由 `MemoryRetriever._attach_search_anchors` 在
>   **重排前统一批量补齐**，不依赖各召回分支的 SELECT 列表（避免「某通道看不到锚点」的按通道分叉）。
> - **追问的有效查询（`effective_query`）**：指代消解产出的句子是本轮真正该检索的那一句，
>   现在贯穿**深检 / episode 补召 / 重排 / 冷层补召**四处。此前只有首轮深检用原句、重排也用原句
>   （「那它多少钱？」没有内容词 → 交叉编码器认为全都不相关 → 排序退化）。同时新增
>   `MemoryRecallPolicy.with_query(plan, query)`：只重算依赖查询文本的判定
>   （`topic_terms` / `self_reference` / `open_ended_recall`），保留调用方指定的 views / min_score /
>   profile_only。此前 plan 的 `topic_terms` 来自原句，几乎为空 → `matches_query_topic` 把相关记忆
>   按「无字面命中」整批挡掉（followup 候选级 81.6%、端到端仅 52.6%）。
> - **rerank 门槛量纲修正**（`RerankConfig`）：`floor_ratio` 0→**0.02**、`floor_absolute` 1e-3→**1e-4**、
>   `escalate_below` 1e-3→**1e-4**。bge-reranker-v2-m3 对中文口语的相关项只给 6e-4~4e-3、无关项 1e-5
>   量级（同 query 内可比），旧的 1e-3 绝对门槛把 rerank 排第 3–5 名的目标全部砍掉（12 条失败里 9 条如此）；
>   而 1e-5 又正好与无关项同量级，会放噪声进来——1e-4 落在两者之间的空隙里。
>   **同一 query 内的相对门槛是有效判据**：此前「相对门槛会滤掉次相关」的结论来自多查询并集
>   （不同 query 的分混在一起），并集后统一用同一有效 query 重排后该场景已不存在。
> - **候选 ID 空间归一（`_canonicalize_candidate_ids`）**：同一条记忆在不同通道以不同 ID 暴露——
>   BM25/向量/图扩展返回 Neo4j `node_id`（`user_memory.embedding_node_id`），词面通道与问法向量
>   通道返回 PG uuid。不归一时长 12 条注入里有 6 对内容完全相同的候选，**top_k 被悄悄砍半**。
>   现统一到 node_id（访问反馈 `touch_memory_access` 按 `n.node_id` 匹配、图扩展与证据链也以它为主键；
>   `GET /memory/<id>` 同样按 node_id 查，归一带头修掉了「词面/问法召回的记忆点进详情 404」）。
> - **多轮上下文补齐（`_recent_dialogue`）**：追问消解的输入从「最近 2 条用户提问」改为
>   「最近 3 轮对话（用户 + 助手回复）」。实体通常落在助手上一句回答里，而用户追问会省略它——
>   只喂用户提问会让「A→B→C」链条在 B 处断掉。`memory_coreference.yaml` 同时补了
>   「省略话题」这一类补全（不只是指代词替换），history 预算放宽到 6 段/400 字。
>   实测：`走路到湖边要多久？`（上一轮只给「哪家能自己开火？」）失败；换成含实体的一轮后
>   coref 输出「我想去大理住5天，洱海边能做饭的民宿走路到湖边要多久」→ **命中**。
> - **消解确定性兜底（`_coref_queries`）**：模型「无产出」是常见形态（认为无需改写 / 输出与原句
>   相同 / 超时 / 并发超限），此时追问本身无内容词，原句检索必然空手。兜底 = 「上一轮用户提问 +
>   本轮追问」拼接为附加查询（只复述上一轮已有的词、不生成新事实、不替换主查询）。
>   顺带修 `_normalize`：比较原句时未做同样的去标点，导致「只少个问号」被当成有效改写。
> - **coref 选对象优先级（`memory_coreference.yaml`）**：① 先用用户上一轮提问里的对象；
>   ② 只有那里也没有时才看助手回答，且必须挑与本轮追问**最相关**的一条（助手回答常含多条记忆，
>   旧 prompt 会让模型拿第一条）；③ 输出必须保留追问本身的疑问点/谓语，不得改写话题。
> - **剩余失败构成（99.1% 之后）**：只剩 1 条——无 history 的
>   「小孩去要准备什么呀？」↔「秋季亲子游泳课」，纯语义鸿沟（人类也需要上下文）。
>   单轮严格口径（history 只给残缺的用户提问）下 overall **99.1%**（direct 100 / colloquial 97.4 /
>   followup 100），id 级与内容级一致，平均注入 4.3 条。

> **v5.26 问题锚点的边界：数量与「具象度」都不再涨（2026-11-10）**
>
> 两种变体都实测过，**都在噪声范围内**（n=114，1 条 = 0.9pp）：
>
> | 变体 | 总体 | colloquial | followup |
> |---|---:|---:|---:|
> | 3–5 条（通用句式） | **67.5%** | **47.4%** | 55.3% |
> | 6–8 条（通用句式） | 66.7% | 47.4% | 52.6% |
> | 6–8 条（**必须带对象**的具象问法） | 64.0% | 47.4% | 44.7% |
>
> 结论：**colloquial 卡在 47.4%**——无论加多少条、写得多具体都不动。这说明剩余的
> 52.6% 不是「锚点不够」，而是**用户问法与记忆之间没有可枚举的字符串桥**：
> 「这周菜还够吃吗」与「在盒马买西兰花、胡萝卜、鸡胸肉」之间只存在语义关系。
>
> 因此写入侧对齐的最优解停在：**别名 8 个 + 用户原话 + 问题锚点 6–8 条**（本轮保留具象版，
> 判别力更好，数值差异在噪声内）。要突破 47.4%，必须上**语义匹配**（把问法也向量化做
> 多向量检索，或对候选做一次 LLM 相关性判定），成本与延迟需另行评估。

> **v5.25 问题式锚点：写入时生成「用户可能怎么问」（2026-11-10）**
>
> 别名只能覆盖「单词级」别称，救不了带语气与意图的口语问法（「这周菜还够吃吗」）。
> 因此 `memory_anchor` 提示词增加第三个输出 **`questions`**：3–5 个「用户以后真的会这么问」
> 的口语问句（保留「够不够/怎么样/在哪/多久/为啥」这类意图词，且**不复述原文名词**），
> 写入 `user_memory.metadata.questions` 并纳入词面索引。
>
> 实测（38 条真实写入链路记忆 / 114 问法，同一批数据逐级加码）：
>
> | 轮次 | 总体 | direct | **colloquial** | followup |
> |---|---:|---:|---:|---:|
> | 真实链路基线 | 45.3% | 98.5%* | **5.8%** | 31.6% |
> | + 8 个别名 + 原话进索引 | 59.6% | 100% | 28.9% | 50.0% |
> | **+ 问题式锚点** | **67.5%** | **100%** | **47.4%** | 55.3% |
>
> \* 基线的 direct 用的是另一批 206 条记忆，非严格同批；口径差异已在上表注明。
>
> **colloquial 从 5.8% 提到 47.4%（8 倍）**，且全部来自写入侧（不改检索算法）——
> 这就是「写入侧与召回侧对齐」的实际含义：**写的时候就把用户可能的问法记下来**。
>
> 剩余：followup 55.3%（指代消解 + 追问改写仍不够）、identity 33.3%（样本仅 3 条）。
> 下一步可试：问题锚点 3–5 → 6–8 条，并把「用户可能问法」用于 rerank 的查询侧扩展。

> **v5.24 写入侧与召回侧对齐：触发词扩到 5–8 个 + 用户原话进索引（2026-11-10）**
>
> 用户要求「写入侧和召回侧要能对得上」。两处改动都在写入侧，不改检索算法：
>
> 1. **触发词从 3 个扩到 5–8 个**，且必须覆盖四类：上位词/类别、口语别称、场景/目的、
>    动作（`memory_anchor` 提示词）。窄同义词救不了「这周菜还够吃吗」这类问法。
> 2. **用户原话（`raw_content`）也进词面索引**：摘要会抹掉的字面词，原话里都还在——
>    用户复述自己说过的话时字面必然命中。
>
> 实测（38 条真实写入链路记忆 / 114 条问法）：
>
> | 指标 | 3 个别名 | 8 个别名 + 原话进索引 |
> |---|---:|---:|
> | 总体 | 46.5% | **59.6%** |
> | direct | 92.1% | **100%** |
> | **colloquial** | 18.4% | **28.9%** |
> | followup | 28.9% | **50.0%** |
>
> 对比最初的真实链路基线（45.3% / colloquial 5.8%）：**colloquial 提升 5 倍**。
>
> 判断：写入侧对齐还能继续挤（别名 12 个、把「用户可能问法」直接写进 metadata），
> 但**口语问法到 98% 靠字面匹配不可能**——剩下的是纯语义改写（「菜」↔「西兰花」），
> 需要更强的语义匹配（LLM 判相关 / 更好的 embedding），成本与延迟都要另算。

> **v5.23 补全两个陪伴向缺口：常驻块的「关系与近况」+ 用户侧时间线（2026-11-10）**
>
> **① 常驻块补「关系与近况」**（`DigestManager._fetch_relationship`）：Digest 是常驻注入块，
> 此前只有画像/技能/任务，缺陪伴类最关心的两块——**用户希望怎么被对待**
> （`meta_instruction` 类相处方式偏好）与**最近的情绪状态**（近 3 天日记里的一次经历）。
> 两者都从既有数据派生，不新建表。
>
> 踩坑：模板里加了 `{relationship}` 段后，**LLM 精炼会把它合并进「近期事件」**而丢掉；
> 因此 `_ensure_relationship_section` 在精炼后按原文补回（放在「用户画像」之后）——
> 已验证最终摘要包含该段。
>
> **② 用户侧时间线**（`GET /memory/timeline` + 用户记忆页第四个页签）：
> 图谱只能按 `memory_type` 聚类看，**没有时间维度**；时间线按天聚合 `diary` 行
> （复用日记层，不新建表/写路径），前端沿用同一隐私锁与权限。
> 顺手把该页三个硬编码中文页签名（图谱/摘要/技能）改成 i18n 键，并给页签加
> `data-testid` 便于测试。
>
> 验证：后端 `_fetch_relationship` 返回近况、`/memory/timeline` 数据源正确；
> 前端 `MemoryView.spec.ts` 7 项通过（含新增时间线用例）、i18n parity 7 项通过；
> 后端 573 项记忆测试全绿。

> **v5.22 显式画像陈述直接升级记忆类型（2026-11-10）**
>
> 实测：对话写入路径只产 `episode` + `diary`，画像类型只能由 Agent `memory_add` 产生——
> 纯对话用户的 `profile` 视图**永远是空的**，而约 90% 的查询被判成 factual
> （视图 = profile + knowledge），只能靠 episode 补召兜底。
>
> 处置：`MemoryWriteService._upgrade_to_profile_type` — 显式检测命中
> `preference/habit/identity/goal/aversion/capability` 时，把这条记忆的 `memory_type`
> **原地升级**为该类型（Neo4j 节点 + PG 投影同步），而不是再写一条画像记忆。
>
> 为什么不是「另写一条」：那会给同一件事造出两个 Episode / 两行投影，形成两套并行表示。
> 视图层本来就支持「`Episode` 标签 + 画像 memory_type」
> （`PREDEFINED_VIEWS["profile"].episode_memory_types`），改类型即可被 profile 视图与
> 向量/词面分支命中，`ProfileGraphService` 仍会据此派生 Trait/Preference。
>
> 已验证（端到端真实写入）：三条显式陈述分别落成
> `preference` / `habit` / `identity`，不再全是 episode。

> **v5.21 记忆锚点：触发词 + 记忆点（2026-11-09/10）**
>
> 真实写入链路语料暴露的核心缺口：direct 98.5% 但 **colloquial 5.8%**——用户口语用
> 上位词/别称（「这周菜还够吃吗」vs 记忆「在盒马买西兰花、胡萝卜、鸡胸肉」），零共享词，
> 向量也拉不回来。参照情感陪伴类产品的 Lorebook（SillyTavern World Info）做法补齐：
>
> - **`MemoryAnchorService`**（`memory_anchor` 提示词）：写入后为每条记忆生成
>   - `aliases`：2–4 个「用户可能怎么称呼这件事」的触发词（含单字上位词：菜/钱/房/娃）；
>   - `memory_point`：原话里最有画面感的一句（逐字，≤30 字）——既是检索锚点，
>     也是产品上「它真的记得」的可见证据；
>   两者写进 `user_memory.metadata`，不改 content、不影响其它通道。
> - **词面通道**：索引 content + aliases + memory_point；触发词按**子串**匹配
>   （Lorebook 语义，单字别名权重减半）——分词会把「菜」当单字丢掉，子串匹配才救得回。
> - 写入钩子：`_write_full` / `_write_summary` 落库后按 `projection_id`（回退节点 id）挂载；
>   失败静默，不影响写入主流程。
>
> 已验证（第二批真实链路语料）：**57/57 条落库记忆全部带锚点**；
> 别名命中生效（「陪读的事」→ 命中「每晚陪女儿做20分钟亲子阅读」那条）。
> 全量召回对比待该批语料扫描完成后补测。
>
> **更正（2026-11-10）**：**用户侧记忆页早就存在**——`ui/src/user/views/settings/MemoryView.vue`
> （1290 行）+ `MemoryGraphView.vue` / `MemoryNodeDetail.vue`，带**隐私 PIN 锁**
> （`/account/privacy/verify` 签发 `X-Privacy-Token`，10 分钟，scope=memory；
> 未设置隐私密码时放行），支持图谱聚类浏览、节点详情、编辑、软删除；对应后端
> `user_routes_9.py` 的 `/memory/graph/<user_id>`、`/memory/<id>`、`/memory/<id>/edit`、
> `/memory/<id>/soft-delete` 等。此前文档写「用户侧没有回看」是**错误判断**，已删除。
>
> 真正仍缺的只有：**常驻记忆块**（性格/关系/最近情绪，Agent 可维护、始终注入）——
> 目前每次召回都是「按问题取 N 条」，没有常驻块；以及**时间线视图**（现只有按类型聚类，
> diary 作为其中一个聚类）。

> **v5.20 注入格式实验（2026-11-09）— 标注/序号/类型前缀均无收益**
>
> 冲突题（问当前值）三种展示层改造，答案正确率：
>
> | 方案 | 答案正确 |
> |---|---:|
> | 现状（纯文本 12 条） | **75.0%** |
> | 「原来A现在B」→「（当前）B；（原为）A 已作废」 | 70.0% |
> | 序号 + 类型前缀（`1. [习惯] …`） | 70.0% |
>
> 结论：**展示层改写无用**。抽样发现剩余 25% 失败的主因是**同一主题存在多条不同值的记忆**
> （记账同时有「支付宝账本/随手记/飞书表格」、工具同时有「飞书文档/多维表格/OKR 看板」），
> 对人也一样有歧义——这是**语料本身的冲突**，不是模型分不清。
>
> 两个推论：
> 1. 冲突消解必须发生在**写入侧**（新值写入时把同主题旧记忆标 superseded），展示层补救无效；
> 2. 当前冲突题集无法再用来调优（gold 本身有歧义），要验证写入侧改动必须先重建
>    「一题一答案、显式新旧链」的干净冲突集。

> **v5.19 注入条数 5→12（2026-11-09）— 答案正确率显著提升**
>
> 端到端 QA 暴露：我们平均只注入 ~90 字符（约 45 tokens），而 Mem0 单查询约 7k tokens；
> 需要多条证据的题型（多跳、冲突时效）因此吃亏。`RetrievalConfig.assemble_max_items`
> 定为 **12**（`_assemble_text` 上限 + `gated_recall` 的 `top_k` 同步），仍受 `max_chars=6000` 约束。
>
> | 任务 | 检索达标 | 答案正确 |
> |---|---|---|
> | 单跳 | 94.7% → **99.0%** | 76.0% → **80.0%** |
> | 多跳（2 条组合） | 80.0% → **93.3%** | 73.3% → 73.3% |
> | 冲突时效（问当前值） | 92.5% → 92.5% | 60.0% → **75.0%** |
>
> 另测「注入前把『原来A现在改成B』标注成『（当前）B；（原为）A 已作废』」：
> 答案正确率 70.0% < 未标注 75.0%，**无收益，不采纳**（失败样本多是「多条相似记忆并存」，
> 不是「单句里分不清新旧」）。真正的解法在写入侧做冲突消解（superseded 标记 + 只留当前值），
> 不是展示层改写。
>
> **2026-12-19 口径修正与扩容**：上述「~90 字符 / 约 45 tokens」来自旧 `qa_eval.py` 把
> `len(ctx)//2` 记作 `ctx_tokens` 又写入 `avg_ctx_chars`、且答案 prompt 把 ctx 截到
> 3000 字符；同语料复测基线实际注入 10.8 条 / 718.6 字符 / 733.8 cl100k token/题。
> 2026-12-19 起 `assemble_max_items` 12→**20**、枚举查询放宽到 **32** 条、词面通道
> `lexical.top_k` 20→**80**、`assemble_per_item` 配置化；新基准 1000 条/108 题平均注入
> **18.3 条 / 1261.6 字符 / 1263.5 token**，同主题长偏好 30/30 条全部注入（4392.7 字符）。
> 详见本节末尾「2026-12-19 召回精度 / 延迟 / 注入体积升级」。

> **v5.18 Embedding 模型 A/B（2026-11-09）— bge-m3 不弱，换 Qwen 反而更差**
>
> 按 owner 隔离的纯向量召回（3 用户 × 40 条问法 = 120 条，同一语料、无 rerank）：
>
> | 模型 | 维度 | top-1 | top-5 |
> |---|---:|---:|---:|
> | **BAAI/bge-m3（现行）** | 1024 | 53.3% | **82.5%** |
> | Qwen/Qwen3-Embedding-4B | 2560 | 54.2% | 77.5% |
> | Qwen/Qwen3-Embedding-8B | 4096 | 53.3% | 73.3% |
>
> 结论：**「免费模型一定差」在本语料上不成立**——bge-m3 的 top-5 召回最好，Qwen 系
> 只在 top-1 上略优（4B +0.9pp）但 top-5 明显更低。切 Qwen 需要 4096 维新表 + 全量
> 重嵌入，换来的是 top-5 下降 5–9pp，**不划算，维持 bge-m3**。
>
> 可能的解释：同质记忆（同一用户的生活记录）需要的是细粒度区分，bge-m3 的多语言
> 稠密表示在这里更稳；Qwen3-Embedding 的指令化训练偏向"主题匹配"，反而把同主题的
> 不同事实拉到一起。

> **v5.17 两个方向被证伪（2026-11-09）**
>
> 1. **HyDE（问题改写成记忆式陈述再检索）无效**：200 条口语改写问法上，
>    全链路 base 63.0% vs with_hyde 62.5%（救回 0、打坏 1）。
>    原因很直接：候选池已是「该用户全部 200 条记忆」，换一种说法检索**加不进新候选**，
>    只能影响排序——而排序用的是原查询。HyDE 只在「池子装不下全部记忆」时才有意义。
> 2. **分片/选片**（见 v5.12）：目标分片命中 @1=22.3%/@2=50.0% ≈ 随机。
>
> 至此检索侧的候选生成、排序、查询改写三条线都已探到边界。剩余差距集中在
> **「完全不复述关键词」的口语改写**（65.2%），其中相当比例是语料噪声
> （诊断显示这类问法里 memory_vague 占比最高）。

> **v5.16 语料修正后的复测（2026-11-09）— 82.1%**
>
> v5.15 的 followup 只有 39.8%，诊断发现**四成样本本身不可回答**（合成追问漂移，
> 目标记忆答不了那个问题）。重生成 followup（强制「追问的答案必须在该记忆里」）后：
> 可回答率 **59/60**，id 级命中 **39.8% → 82.2%**。
>
> 修正后的全量（1800 条 = 600 × 3 类）：
>
> | 类型 | id 级命中 |
> |---|---:|
> | direct（带实体词） | 99.0% |
> | followup（依赖上一轮、答案在记忆内） | **82.2%** |
> | colloquial（口语改写、不复述关键词） | 65.2% |
> | **总体** | **82.1%** |
>
> **教训**：v5.15 里"followup 只有 39.8%"是**基准噪声**，不是检索缺陷；
> 真实瓶颈只剩「完全不复述关键词」的口语改写（65.2%）。

> **v5.15 全量复测（2026-11-09）— 200 条记忆/用户下 id 级 71.9%**
>
> 1579 条真实感问法（3 用户 × 200 条记忆）跑完整生产链路（`retrieve`），按
> **目标记忆是否真的进入 top-5** 统计：
>
> | 问法类型 | n | id 级命中 |
> |---|---:|---:|
> | direct（带实体词，像真人） | 600 | **99.0%** |
> | colloquial（口语改写、不复述关键词） | 600 | 65.2% |
> | followup（依赖上一轮的追问） | 379 | 39.8% |
> | **总体** | 1579 | **71.9%** |
>
> 对照本轮优化起点（候选池 40）：26.6% → **71.9%**（约 2.7 倍）。
> followup 的 39.8% 里约四成是合成追问本身漂移（诊断：9/21 为 memory_vague），
> 真实值高于此数。**结论：用户提到实体时召回已基本解决（99%），
> 剩余空间集中在「完全不复述关键词」与「纯指代追问」两类。**

> **v5.14 实现更新（2026-11-09）— 补召三处修复 + 429 退避重试**
>
> 诊断显示剩余损失里 14.2% 是「目标没进候选池」，抽 10 条全部是 **episode 被
> `profile` 视图排除**（FACTUAL 意图只查画像/知识）。`_append_episode_recall` 本该兜住，
> 但有三处使它失效：
>
> 1. 补召用的是**原始** `options`（`top_k=5`）→ 只看 5 条 episode；改为传扩过的
>    `search_options`（`top_k=200`）。
> 2. 补召前用 `score >= plan.min_score` 过滤 → 字面无关但语义相关的 episode 被提前滤掉；
>    改为只挡「完全无分」（相关性交给 rerank 判定）。
> 3. 硬截断 3 条（后改 6）→ 目标排第 7 位就永远补不进来；放宽到 **50**
>    （总量仍受 `search_options.top_k` 约束）。
>
> 同一批 12 条 `not_in_pool` 样本：**救回 2 → 6 条**。
>
> 另修 **rerank 429/5xx 静默降级**：高并发时 SiliconFlow 返回 429，rerank 是 fail-open 的，
> 不重试就会悄悄退回原顺序（线上表现为「多会话并发时记忆质量无声下降」）。
> 已加 0.2s/0.6s 两轮退避重试。

> **v5.13 诊断（2026-11-09）— 剩余损失不在重排**
>
> 在 200 条记忆/用户的语料上随机抽 120 条问法，逐条判断「目标记忆能否回答这个问题」
> 与「注入的 top-5 里有没有能回答的」：
>
> | 分类 | 占比 | 含义 |
> |---|---:|---|
> | hit（目标进 top-5） | **70.8%** | 正常 |
> | not_in_pool | 14.2% | 候选生成没捞到 |
> | memory_vague（目标答不了这问题） | 12.5% | 语料/问法噪声，非检索缺陷 |
> | top5_ok（别的记忆答了） | 2.5% | 标注口径问题 |
> | **rerank_miss** | **0%** | 重排没有漏过任何「目标可回答」的样本 |
>
> 结论：**重排已经不是瓶颈**（样本内零漏排）。剩余空间在候选生成（14.2%）与语料质量（12.5%）；
> 分类型看 followup 只有 42.9%，其中 9/21 是 memory_vague（合成追问本身漂移），
> direct 88.5%、colloquial 63.8%。
> 另注：关键词口径（49.1%）低于 id 口径（70.8%），因为口语改写问法与记忆原文没有共同词——
> 对外报数应以 id 口径为准，关键词口径只用于跨版本同口径对比。

> **v5.12 实现更新（2026-11-09）— 候选池按「覆盖全部记忆」定，重排分批并发**
>
> 推翻此前「池子扩了没用」的结论：那次只扩了池、没同步扩重排上限，池尾候选永远排在
> 重排结果之后、结构上不可召回。同批查询在 269 条记忆上的实测：
>
> | 候选池 | 池内召回 | 池内 top-5 | 端到端 |
> |---|---:|---:|---:|
> | 40 | 22.5% | 62.5% | 26.6% |
> | 100 | 40.0% | 62.5% | 25.0% |
> | 200 | 72.5% | 72.4% | **52.5%** |
> | 全部（269） | 97.5% | 59.0% | **57.5%** |
>
> 处置：`retrieve` 的候选池由 `top_k×8=40` 改为 **200**（覆盖重度用户全部记忆）；
> `RerankConfig.top_n` 40→**300**、新增 `batch_size=50` 按批**并发**调用
> （200 条单次 2.1–2.8s → 4×50 并发约 0.6–0.8s）。
> 1579 条真实感语料（200 条记忆/用户）端到端：**18.6% → 49.1%**（空注入 0）。
>
> **分片选片方向已被证伪**：KMeans 分 5 片 + LLM 读分片汇总选片，目标所在分片命中
> `@1=22.3% / @2=50.0%`，随机基线是 20%/40%——几乎没有区分力；rerank 选片 25.7%/42.0%。
> 因此不再投入分片/选片工程，候选池扩容 + 分批重排是当前最优解。

> **v5.11 实现更新（2026-11-09）— 词面/实体通道 + 多轮指代消解**
>
> - **词面/实体通道**（`LexicalRecallService`，新增第五个召回分支）：jieba 分词 + IDF，
>   按主体建倒排索引（Redis 缓存 `memory:lexical_index:{owner}`，TTL 600s），
>   索引内含 `content` 与 `memory_type`，**遵守与其它分支相同的视图类型约束**。
>   动因：Neo4j 全文索引用 standard 分析器，整句短语在中文自然问句上恒空，BM25 分支长期
>   失效；实测（1579 条真实感语料、200 条记忆/用户）词面通道在「带实体词」问法上 39.5%
>   反超向量 29.5%，并集把端到端从 **18.6% → 26.6%**（direct 29.5%→45.2%、
>   followup 11.1%→17.2%），小语料（20 条/用户）**98.6% 不回退**。
> - **多轮指代消解**（`memory_coreference` 提示词 + `MemoryQueryRewriter.resolve`）：
>   从会话最近 2 条用户提问取历史，把追问补成自包含查询，作为**无条件并集**的额外查询
>   （不是兜底）。few-shot 提示词是关键——纯指令式在 120 条真实追问上仅 6.7% 会改写。
>   实测 200 条追问 22.5%→23.0%（必要但不充分：修好查询后仍受候选生成瓶颈限制）。
> - 配置：`memory_settings.lexical`（enabled/top_k/index_ttl_seconds）。

> **v5.10 实现更新（2026-11-08）— 多查询级联召回 + 相关性门槛收口**
>
> - **多查询级联**（`MemoryQueryRewriter` + `retrieve(extra_query_provider=...)`）：
>   原查询深检 + rerank 后，只有「按绝对下限一条都留不下」时才用改写查询补候选，
>   合并后仍用**原查询** rerank。改写模型由公共 AI 配置 `memory_query_rewrite` 绑定
>   （当前 `deepseek/deepseek-v4.1-flash`，2026-12-19 回绑，单次约 2.5–5.5s、p95 7.5–8.3s；此前短期绑定的
>   GLM-4-9B 实测严格可用率不足）；提示词在
>   `internal/core/prompts/memory/query_rewrite.yaml`（admin 可覆盖）；超时 12s /
>   空 / 未绑定一律退回单查询。
>   **常开并集被实测否掉**：真实数据救回 15、打坏 25（噪声候选挤掉真目标）。
> - **相关性门槛单一权威**：删除 `retrieve_for_chat._collect` 里的第二道混合分门槛
>   （与 `apply_recall_plan` 的 rerank 量纲门槛重复，会把 rerank 排进前 5 的候选滤掉）；
>   `floor_ratio` 改 0（只用绝对下限 1e-3），避免并集出现强候选时把其余相关项全滤空。
> - **策略性召回不吃 rerank 门槛**：`recall_segment=episode_supplement` 与
>   `is_old_memory`（冷层）同口径——补召已由 `plan.min_score` 在混合分量纲筛过。
> - 回收站快照修复：`_row_to_dict` 把 pgvector 的 ndarray 转 list，否则**带向量的记忆
>   无法删除**（`Object of type ndarray is not JSON serializable`）。
>
> 实测（生产参数 5/6000）：合成 717 条语义 **98.9%**（habit/goal/episode 100%）；
> 真实 408 条语义 **95.2%**（清理 21 条任务配置类废记忆后）。

> **v5.9 实现更新（2026-11-07）— 交叉编码器重排成为排序单一权威**
>
> 实测（717 条合成语料 + 416 条真实问法，生产参数 `top_k=5` / `max_chars=6000`）
> 修正了三处「代码在、但运行时没生效」的检索缺陷：
>
> - **排序主键改为 rerank 分**（`MemoryReranker.rerank`）：原融合式
>   `score = max(rerank, pre_score*0.8)` 让重排**恒不生效**——混合分全挤在
>   0.36–0.56 窄带，而交叉编码器给无关项 1e-5、相关项 0.2 量级，`pre*0.8` 恒大于
>   rerank。同批 120 条实测 top-5 命中：原混合分 **38.5%** → 交叉编码器 **100%**
>   （中位名次 7→1）。`item.score` 仍保留混合分，供下游量纲一致的门槛使用。
> - **相关性门槛与排序权威同量纲**（`apply_recall_plan`）：有 rerank 分时门槛改用
>   `max(最高分×floor_ratio 2%, floor_absolute 0.1% 概率)`；否则沿用
>   `max(min_score, 最高分×score_ratio)`。修复前 40 条失败样本里 33 条是
>   「rerank 排第 1、被混合分门槛滤掉」。
> - **重排模型与预算**（`RerankConfig`，模型取自模型池 `model_type='rerank'`）：
>   `Qwen/Qwen3-Reranker-8B` 处理 20 条候选要 6–35s（3s 超时下约 30% 查询静默
>   fail-open），换 `BAAI/bge-reranker-v2-m3` 后 20 条 0.39s、质量等价（top-5 均
>   100%）；`timeout_seconds` 3→5、`top_n` 20→40（覆盖 `top_k×8` 的整池）。
> - **视图路由**：`TEMPORAL` 由 `[diary, episodes]` 改为 `[diary, episodes, profile]`
>   ——「你固定哪天出门采买」被判成 temporal，答案是习惯记忆，只查日记/事件会
>   结构上不可召回（habit 失败样本 15/45 因此丢）。
> - **BM25 仍用短语模式**（`sanitize_fulltext_phrase`）：实测中文自然问句命中率≈0，
>   但改 jieba 分词 OR 反而更差（200 条对照 89.0%→83.5%，Entity 等短文本节点被
>   交叉编码器排到真目标前）。该通道定位为「精确命中」，语义召回由向量 + rerank 负责。
>
> 效果（合成语料 717 条）：关键词命中 73.1% → **95.8%**、语义判分 **96.5%**；
> 真实账号集（52 记忆/416 问法）：78.8% → **89.9%**（语义 91.3%）。

> **v5.7 实现更新（2026-10-24）— 对话召回相关性止血（以代码为准）**
>
> 真机缺陷：定时任务「搜新闻并汇报三条」召回「抄经佛歌视频」等个人记忆，
> 过程区显示「我记得你…」。根因不是模型幻觉，而是外部资讯查询走了
> FACTUAL → profile/episodes 深检，且中文 BM25 / 时间衰减 / 相关性门槛同时失效。
>
> - **单一策略入口**：新增 `MemoryRecallPolicy.build(query, owner_key)`，产出不可变
>   `MemoryRecallPlan`（`intent / views / profile_only / topic_terms / min_score /
>   score_ratio / include_goals / allow_digest_fallback / self_reference /
>   open_ended_recall`）。`MemoryRetriever` 与
>   `AssistantAgentService` 只执行 plan，不再各自判断 query；新增查询类型只改策略 +
>   矩阵测试，不再改多处入口。对应规范见根目录 `AGENTS.md`
>   「全局归因与架构级修复」。
> - **外部资讯＝画像证据 + 主题过滤**（不是“无记忆”）：policy 对新闻/资讯/天气/搜索等
>   外部查询把视图收窄到 **`profile` + `episodes`**——`profile`（User/Trait/Preference）
>   加 Episode 中带 `explicit_category` 的显式偏好陈述；普通 Episode（视频/周报流水）
>   由 `MemoryRetriever._is_profile_evidence` 挡掉，因此放开 episodes 不会污染；
>   **排除 diary/knowledge**。用户明确回忆过去（「你记得/上次/之前说…」）时仍放开全视图。
>   候选画像必须含查询主题词（如「新闻/AI/天气/上海」）或语义分 **≥ 0.65**
>   （`EXTERNAL_SEMANTIC_FLOOR`）才注入，因此「简洁三条、优先 AI、深度解读」等新闻偏好
>   会生效，而「做视频/写周报」等无关画像不会被带进来；profile-only 未命中时**不回退整份
>   Digest**。`AssistantAgentService` 的 `UserGoalService.build_context` 由
>   `plan.include_goals` 决定，新闻/天气偏好仍通过 `profile` 召回。
> - **BM25 短语查询**：`_tkg_recall` 改用 `sanitize_fulltext_phrase()`（Lucene
>   phrase），不再用默认 OR。CJK 分析器会把中文切成单字，OR 会让「搜新闻并汇报三条」
>   命中所有含「新/闻/报/三」的无关记忆。
> - **BM25 分数归一化**：原始 BM25 分随查询长度/词频变化（实测 9.4），直接喂给
>   `_hybrid_score` 会被 clamp 成 1.0，多条并列第一。现按本次查询最高分归一化到
>   [0,1] 后再融合。
> - **时间衰减修复**：Neo4j 的 `created_at` 是 ISO 字符串，`_tkg_recall` 原先
>   非 datetime 就回退成 now，导致旧记忆衰减恒为 1.0。现统一走
>   `_coerce_datetime()` 解析后再算衰减。
> - **相关性门槛**：`retrieve_for_chat` 只保留「绝对分 ≥ 0.35 且 ≥ 最高分 95%」
>   的条目；同档偏好之间向量分只差 0.01~0.05，绝对阈值无法区分「周报」与
>   「视频」，相对阈值让真正命中的 top1 单独进入上下文。
> - **过程叙述**：`extract_memory_items` 保持注入顺序（不再优先 bullet），并跳过
>   `## 用户长期目标` 段——目标是 prompt 上下文，不是「我记得你」的记忆条目。
> - 回归：`test_recall_policy.py`、`test_fulltext_query_sanitizer.py`、
>   `test_retriever.py`、`test_retriever_view_filter.py`、`test_user_progress.py`；
>   真机新闻/视频/周报三查询与定时任务均已复测。
>
> **v5.8 实现更新（2026-10-27）— 召回策略字段、Digest 单一权威与记忆生命周期一致性（以代码为准）**
>
> - **`MemoryRecallPlan` 新增字段与语义**（`api/internal/service/memory/recall_policy.py`）：
>   - `self_reference`：查询是否「关于用户自己」。由 `_is_self_referential` 判定；**任务型祈使句**
>     （「帮我写一个快速排序」等，`_TASK_REQUEST_MARKERS`）里的「我」只是主语，不算自我指涉，
>     除非同时含明确回忆 cue（`_OPEN_ENDED_RECALL_MARKERS`）。
>   - `open_ended_recall`：开放式记忆追问（「你记得我什么」「我上次说的新闻」「我的画像」等）。
>     `matches_query_topic` 对这类查询**不做题材过滤**——答案本来就是「关于我的所有相关记忆」；
>     普通第一人称属性问句（「我最喜欢喝什么」）仍要过主题相关性。
>   - `digest_allowed(digest_text)`（System 1 闸门）：只有 `allow_digest_fallback=True`
>     且（`intent in (greeting, meta)` 或 `self_reference` 或无主题词或 Digest 含主题词）才放行整份 Digest。
>   - `matches_external_topic(content, score)`（profile-only 分支）：必须命中主题词或语义分
>     ≥ `EXTERNAL_SEMANTIC_FLOOR=0.65`；无主题词（只说了「搜一下」）宁可不用记忆。
>   - `matches_query_topic(content, score)`（非外部查询）：寒暄/元问题/开放式追问放行；
>     其余必须命中主题词或语义分 ≥ `GENERAL_SEMANTIC_FLOOR=0.65`（两个常量当前同值，但语义分离，
>     分别对应外部资讯与一般查询，禁止合并成一处隐式口径）。
>   - 阈值常量与谓词只存在于 recall_policy，`retriever.apply_recall_plan` 只执行 plan，
>     调用点不得再写 `if query contains ...`。
> - **Digest 实质判定单一权威 `digest_has_substance(text)`**（`retriever.py`）：
>   占位摘要（全"暂无"）、纯元数据行、PII 类型说明行返回 False。`_system1_fast_path`
>   只调用该函数，**不再叠加 `len > 50` 字符数门槛**——历史缺陷让「用户画像：偏好：最喜欢蓝色」
>   这类真实但简短的摘要被判未命中，self_reference 查询拿不到 Digest。
> - **记忆生命周期一致性（`memory_governor.py` / `recycle_bin_handlers.py`）**：
>   - **编辑**：新版本 id 必须是 **UUID**（历史 `mem_xxx` 会让回收站/向量/API 的 UUID 解析全部失败）；
>     复制旧节点的业务属性（`memory_type` / `explicit_*` / owner / day…），排除身份/生命周期字段；
>     旧节点置 `is_active=false`、`t_invalidated_at`、`status='superseded'` 并建 `SUPERSEDED_BY`；
>     **同步重建 pgvector 投影**（新 `embedding_node_id == 图节点 node_id`，先建新行再删旧行），
>     历史实现只删不建，编辑后的记忆在向量召回路里消失。
>   - **软删**：先写平台回收站（**失败抛 `MemoryRecycleBinError` → 路由 500，不假装 deleted=true**）；
>     Neo4j 置 `is_active=false` + `deleted_at`（按 `MemoryOwnerKey` 主体谓词约束归属）；
>     pgvector **保留行与向量，只置 `status='deleted'`**（检索只认 active），恢复时可原样翻回、无需重新 embedding；
>     Redis 清缓存 + 重同步派生画像。
>   - **彻底删除**：Neo4j `DETACH DELETE`（同样带主体谓词）、删除 pgvector 行、清理该节点的回收站 pending 条目。
>   - **回收站恢复**：Neo4j 必须按 **`embedding_node_id`（图节点 id）** 匹配并清 `deleted_at`/`t_invalidated_at`；
>     `user_memory` 行仍在则恢复 `status='active'`，缺失则按快照重建。历史缺陷用 `main.id`（user_memory.id）匹配，
>     出现「接口返回 restored、节点仍是 is_active=false」。
>   - 回收站快照支持**仅图节点**（Entity/Skill 等无投影行）：`main.neo4j_only=true`，避免软删静默跳过。
> - **管理端记忆列表**：`AdminMemoryReadService` 的 `page_size` 上限 100，并在计数与查询上显式
>   `coalesce(n.is_active, true)`，软删节点不再出现在管理端列表。
>
> **v5.4 实现更新（2026-10-19）— 日记与长期记忆分离（以代码为准）**
>
> - **新增 `diary` 视图**（`PREDEFINED_VIEWS["diary"]`，图标签 `Diary`、PG `memory_type='diary'`）：
>   记录"今天用户干了什么"的活动流水，**不参与事实/情景召回**。
> - **意图映射**：`TEMPORAL` → `["diary","episodes"]`；`REFLECTION` → 增加 `diary`；
>   `FACTUAL` 不含 diary（事实提问不再被活动流水污染）。
> - **时间窗**：时间/回顾类提问按时间词收窄检索（今天=1 天、昨天=2、前天=3、本周/最近=7），
>   由 `policy_router.resolve_time_window_days()` 给出、`retrieve_for_chat` 透传到
>   `RetrievalOptions.time_range_days`。事实类提问**不加**时间窗。
> - **Digest 不再包含「最近 10 条 Episode」**：近期事件段改为一句指引（问「我今天做了什么」
>   走 diary 视图）。原因：那些 Episode 是每条回复的摘要，与对话历史重复，且挤占召回预算。
>
> **v5.5 实现更新（2026-10-20）— 长期记忆只存要点**
>
> - Episode 的 `content` 与向量都是 `generate_summary()` 提炼的**要点**；FULL 的原文
>   只写节点 `raw_content` 留档，**不参与召回、不进向量**（详见 01 的 v5.5 注）。
> - 管理端读入口：`memory/list?type=episode|diary|all`；`memory_stats` 新增 `diaries`
>   且 `total_nodes` 不含 `:Diary`（详见 §6.6）。
>
> **v5.1 设计更新（2026-07-09）**
>
> - **MemoryDigest 替代 token_buffer_memory 的记忆注入部分**：recent_messages 和 distant_summary 仍由对话管理负责，MemoryDigest 只负责记忆摘要部分。
> - **MemoryRetriever 替代 recall_relevant_memories**：旧函数和 user_memory_retrieval_tool 内部调用切换到 MemoryRetriever。
> - **新增图可视化**：用户通过图数据库可视化界面事后管理记忆（CRUD），无需逐条确认。
> - **新增降级策略**：每个依赖（Neo4j/PostgreSQL pgvector/Celery/Redis）挂掉时的降级行为明确定义。
> - **完全替代旧系统**：不做向后兼容，旧代码删除。

---

## 5. 存储层 — 分级与持久化

### 5.1 四级存储分层

灵感来源：人脑记忆的多存储模型（Atkinson-Shiffrin）与赫布突触可塑性理论。

| 层级 | 名称 | 存储介质 | 典型容量 | 访问延迟 | 示例内容 |
|------|------|----------|----------|----------|----------|
| L0 | 工作缓冲 | Redis | 64 KB / 会话 | <1 ms | 当前会话上下文窗口 |
| L1 | 热记忆 | Neo4j + PostgreSQL pgvector | ~10 K 条 / 用户 | <10 ms | 近 7 天高权重记忆 |
| L2 | 温记忆 | Neo4j + PostgreSQL pgvector（压缩索引） | ~100 K 条 / 用户 | <50 ms | 7-90 天中等权重 |
| L3 | 冷记忆 | S3 / 对象存储 | 无上限 | 100-500 ms | 90 天以上、低权重归档 |

**权重 → 层级映射规则**（由 `HebbianDecay.determine_tier` 实现）：

- `weight >= 0.7` → L1（热）
- `0.3 <= weight < 0.7` → L2（温）
- `weight < 0.3` → L3（冷）

### 5.2 HebbianDecay 完整 Python 实现

```python
from __future__ import annotations
import math
import enum
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Optional
from pydantic import BaseModel, Field
from neo4j import AsyncDriver, AsyncSession


# ── 枚举与配置 ──────────────────────────────────────────────
class StorageTier(enum.IntEnum):
    """
    存储层级枚举
    """

    HOT = 1
    # L1 热记忆
    WARM = 2  # L2 温记忆
    COLD = 3  # L3 冷记忆

    class DecayConfig(BaseModel):
        """
        赫布衰减配置
        """

        # 时间衰减速率（越大衰减越快）
        lambda_decay: float = Field(
            default=0.05, ge=0.0, le=1.0, description="时间衰减系数，控制遗忘曲线斜率"
        )
        # 共现增强系数
        alpha_cooccurrence: float = Field(
            default=0.2, ge=0.0, le=1.0, description="近期共现增强系数"
        )
        # 干扰惩罚系数
        beta_interference: float = Field(
            default=0.15, ge=0.0, le=1.0, description="语义竞争干扰惩罚系数"
        )
        # 共现时间窗口（小时）
        cooccurrence_window_hours: int = Field(
            default=168, ge=1, description="共现统计的时间窗口，默认 7 天"
        )
        # 层级阈值
        hot_threshold: float = Field(default=0.7, ge=0.0, le=1.0)
        warm_threshold: float = Field(default=0.3, ge=0.0, le=1.0)

        class MemoryEdge(BaseModel):
            """
            记忆边的运行时表示
            """

            edge_id: str
            source_id: str
            target_id: str
            relation_type: str
            weight: float = Field(default=1.0)
            created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
            last_accessed_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
            access_count: int = Field(default=1)
            cooccurrence_count: int = Field(default=0)

            # ── 核心类 ──────────────────────────────────────────────────
            class HebbianDecay:
                """
                赫布权重衰减器 — 根据时间/共现/干扰动态计算边权重并决定存储层级。      设计灵感：赫布学习规则 "一起激活的神经元连接更强"，     结合 Ebbinghaus 遗忘曲线实现自然衰减。
                """

                def __init__(self, config: DecayConfig) -> None:
                    """
                    初始化衰减器。          Args:
                    config: 衰减参数配置。"""
                    self._config = config

                    def compute_weight(
                        self, edge: MemoryEdge, now: Optional[datetime] = None
                    ) -> float:
                        """
                        计算边的当前综合权重。
                        综合权重 = 基础权重 × 时间衰减 × 共现增强 × 干扰惩罚
                        时间衰减: exp(-lambda * days_since_access)
                        共现增强: (1 + alpha * recent_cooccurrence_count)
                        干扰惩罚: 1 / (1 + beta * competitor_count)
                        Args:
                        edge: 待计算的边。
                        now: 当前时间，默认 UTC 当前时刻。
                        Returns:
                        归一化到 [0, 1] 的综合权重。
                        """
                        if now is None:
                            now = datetime.now(timezone.utc)
                            cfg = self._config
                            # ---- 1. 时间衰减 ----
                            days_elapsed = max(
                                0.0, (now - edge.last_accessed_at).total_seconds() / 86400.0
                            )
                            time_factor = math.exp(-cfg.lambda_decay * days_elapsed)
                            # ---- 2. 共现增强 ----
                            cooccurrence_factor = (
                                1.0 + cfg.alpha_cooccurrence * edge.cooccurrence_count
                            )
                            # ---- 3. 干扰惩罚（假设 competitor_count 保留在 edge 上）----
                            competitor_count = getattr(edge, "competitor_count", 0)
                            interference_factor = 1.0 / (
                                1.0 + cfg.beta_interference * competitor_count
                            )
                            # ---- 综合计算 ----
                            raw = (
                                edge.weight
                                * time_factor
                                * cooccurrence_factor
                                * interference_factor
                            )
                            # Sigmoid 归一化到 [0, 1]
                            normalized = 1.0 / (1.0 + math.exp(-5.0 * (raw - 0.5)))
                            return max(0.0, min(1.0, normalized))

                        def determine_tier(self, weight: float) -> StorageTier:
                            """
                            根据权重判定存储层级。          Args:
                            weight: 由 compute_weight 计算出的综合权重 [0, 1]。          Returns:
                            对应的存储层级枚举。"""
                            if weight >= self._config.hot_threshold:
                                return StorageTier.HOT
                            elif weight >= self._config.warm_threshold:
                                return StorageTier.WARM
                            else:
                                return StorageTier.COLD

                            async def batch_update_weights(
                                self,
                                edges: list[MemoryEdge],
                                neo4j_driver: AsyncDriver,
                                batch_size: int = 500,
                            ) -> dict[StorageTier, int]:
                                """
                                批量扫描并更新边权重及存储层级。
                                从 Neo4j 读取所有边，计算新权重，批量写回边权重和层级标签。
                                Args:
                                edges: 待处理的边列表。
                                neo4j_driver: Neo4j 异步驱动。
                                batch_size: 每批写入数量，控制事务大小。
                                Returns:
                                各层级迁移计数 {层级: 数量}。
                                """
                                now = datetime.now(timezone.utc)
                                tier_counts: dict[StorageTier, int] = {t: 0 for t in StorageTier}
                                # 按 batch_size 分组处理
                                for i in range(0, len(edges), batch_size):
                                    batch = edges[i : i + batch_size]
                                    updates: list[dict] = []
                                    for edge in batch:
                                        new_weight = self.compute_weight(edge, now)
                                        tier = self.determine_tier(new_weight)
                                        tier_counts[tier] += 1
                                        updates.append(
                                            {
                                                "edge_id": edge.edge_id,
                                                "source_id": edge.source_id,
                                                "target_id": edge.target_id,
                                                "weight": new_weight,
                                                "tier": tier.name,
                                                "last_accessed_at": edge.last_accessed_at.isoformat(),
                                            }
                                        )
                                        # Neo4j 批量 Cypher 写入
                                        cypher = """
                                        UNWIND $updates AS u
                                        MATCH (a:MemoryNode {id: u.source_id})-[r]->(b:MemoryNode {id: u.target_id})
                                        SET r.weight = u.weight,                 r.storage_tier = u.tier,                 r.last_accessed_at = datetime(u.last_accessed_at)
                                        RETURN count(r) AS updated             """
                                        async with neo4j_driver.session() as session:
                                            await session.run(cypher, updates=updates)
                                            return tier_counts
```

> **实际实现（2026-11-05）**：`_batch_cypher_update` 同时更新边权重与**源/目标各端**
> 的节点层级——但只对 `Episode` / `Diary` 生效；`Entity` 节点跨记忆共享，单条边衰减
> 不得把实体整体打入冷层。召回只读 `storage_tier IN ['hot','warm']`，因此层级迁移
> 就是「遗忘」的生效点：冷的原始数据仍保留，可恢复。
>
> **显著性注意力**：写入时的 `salience_score` 会落到 Episode 节点属性与
> `user_memory.metadata`；召回融合分 = `hybrid * time_decay * (1 + 0.15 * salience)`。
> 上限 15%，只做同等相关性下的排序微调，主题相关性过滤仍然优先。
>
> **强化与遗忘闭环（2026-11-05 补齐）**：
> - **用进废退**：召回命中后 `touch_memory_access` 同时回写节点 `last_accessed` 与
>   `Episode`/`Diary` 出边的 `last_accessed_at`/`access_count`。此前只回写节点、
>   从不刷新边，边权重与「是否被使用」无关地单调衰减，最终全库降为 cold。
> - **无关联记忆也遗忘**：`compute_node_tier` 按节点自身 `last_accessed`（回退
>   `created_at`）用同一 λ 与类别豁免计算层级；最终 tier = **max(边层级, 节点时间层级)**。
>   覆盖「实体抽取为空 / 关系未写入」的孤儿记忆（实测 qatest 29 条 Episode 中 24 条无边）。
> - **节点层级取最强入射边**：同一 Episode 多条边时先聚合 `hot > warm > cold` 再写一次，
>   消除「最后一条边决定层级」的非确定性；`Entity` 不写 tier。
> - **投影镜像**：巩固任务把节点层级写回 `user_memory.metadata.storage_tier`；向量召回
>   SQL 与图分支（`MemoryRetriever._recallable_clause`，BM25/社区/图扩展共用）都按
>   `hot|warm` 过滤，冷记忆不会从语义或图扩展旁路重新进入结果。
> - **P1 在途**：热集合硬上限、容量快照；当前按主体每次最多扫描 5000 个节点，触顶会告警。
>
> **冷层深召回与曲线校准（2026-11-05 确认）**：
> - 阈值校准为 **hot≈7 天 / warm≈7–92 天 / cold≈92 天+**（λ=0.05，
>   `warm_threshold=0.01`）。历史值 0.3 会在 24 天进冷，与本文 L2「7–90 天」不符。
> - `salience_decay_relief=0.5`：`λ_eff = λ * (1 - 0.5 * salience)`，高显著记忆衰减更慢；
>   显著性不再只影响召回排序，也参与巩固强度。
> - **cold 不是永久删除**：`MemoryRecallPlan.allow_cold` 在显式回忆（很久以前/曾经/还记得）
>   或首轮结果不足时触发第二段 cold-only 检索（`tier_mode='cold'`），结果标注
>   「（较早记忆）」并跳过 `min_score`（时间衰减必然低分）；命中后下一轮巩固按访问
>   时间自然升温。cold 只在常规检索中默认不注入，不是不可读。
> - **monthly 摘要** `retention='permanent'`：不参与自动降级/清理，可被容量治理下沉 cold。
> - **连续保留分**：`RetentionPolicy.evaluate()` 是唯一遗忘曲线（λ / 类别豁免 /
>   显著性调节 / 永久层）。`HebbianDecay.compute_node_tier` 与
>   `MemoryRetriever._time_decay` 共用它，`time_decay_half_life_hours` 第二套曲线已删除。
> - **再巩固**：cold 命中后 `reconsolidate_cold_nodes` 升 hot、刷新访问、显著性 +0.1
>   （上限 1.0），并同步 PG 投影。
> - **召回需求判定门（2026-11-15，`memory/recall_gate.py`）**：每条用户消息在检索**之前**
>   先判三档——`none`（寒暄/时间/纯任务 → **什么都不注入**）/ `profile`（只注入画像）/
>   `full`（完整召回）。规则快路径只判「确定无个人指涉」的寒暄与时间（毫秒级，省一次 LLM），
>   其余交 LLM（`memory_entity_extraction` 的 feature model，实测一次约 5.6s，
>   **超时 8s**，**超时/失败 fail-open 到 full**，绝不因判定失败而失忆），
>   结果按 query 缓存 5 分钟。判定与检索**并行**（`none` 时丢弃检索结果），
>   总延迟 ≈ max(判定, 检索)。此前无此门，导致「问现在几点」也召回画像流水。
>   **不要给判定调用加 `max_tokens`**：实测 `max_tokens=24` 时 reasoning 阶段把额度吃光、
>   content 恒为空 → 五条 query 全部 fallback 到 `full`（等于判定门失效）。
> - **三档在注入链路上真的不同（2026-11-15 修正）**：`start_user_memory_recall._do_retrieve` 里
>   `none` → 空；`profile` → `_profile_only_outcome` 只读编译层摘要（`DigestManager.get_digest`，
>   实测该账号 739 字画像、零多通道检索）；`full` → 完整检索。此前 profile 与 full 走同一条
>   检索，三档只实现了两档：通用任务（「帮我写个快速排序」）召回一堆历史片段，正文却用不上，
>   过程区还报「翻了翻之前的记录」。注意 `_profile_only_outcome` **刻意不走** `digest_allowed`
>   的主题闸门——画像注入不要求与当前问题同主题；Digest 是编译层产物（画像/摘要，非对话流水）。
>   Digest 缓存 miss **不在召回路径重建**（实测重建 47s），交给 Celery `refresh_memory_digest`；
>   拿不到摘要时注入空，不编造。
> - **无召回 → 不发记忆进度帧（2026-11-15）**：`build_memory_progress_thought` 在抽不出任何
>   可展示条目时返回 `None`，`function_call_agent` / `react_agent` / `direct_answer_executor`
>   三个调用方都不发帧。否则前端会在 `stage=memory` 事件上渲染「已回忆相关信息」，
>   而正文根本没用到记忆——用户看到「它说回忆了，答得却牛头不对马嘴」。
>   用户面的记忆表达**只有一处**：行式工作日志的「回忆 N 条」行（`ChatWorkLogRow`，带真实条目时才显示）；旧 `ChatNarration` 模板句与 `ChatProgressCards` 通用回忆文案已删除。
> - **日记只记用户侧（2026-11-15）**：`_write_diary` 的 content 改为 `用户问过：{query}`，
>   **不再拼助手回答**（助手回答是生成结果，注入 system prompt 后模型会复述
>   「我记得你之前提到过：用户：…；助手：…」）。日记召回同时收窄到
>   `intent ∈ (reflection, meta)` 或 `open_ended_recall`（原实现任何查询都补 20 条）。
> - **深回忆（无预算深检，2026-11-14）**：用户**显式**说「你是不是忘了 / 再仔细想想 /
>   我说过什么」时（`MemoryRecallPolicy.is_deep_recall()`，15 个 marker），
>   plan 为 `deep_recall=True` → 预算提到 `DEEP_RECALL_BUDGET_SECONDS=30s`
>   （2026-12-19 由 20s 同步放宽；不被常规档 12–18s 截断）、`tier_mode='all'`（hot+warm+cold 全域）、
>   `cold_top_k` 3→10；命中的冷层由既有 `reconsolidate_cold_nodes` 抽回 hot
>   （含显著性 +0.1 与 PG 投影同步，**不另写 tier 提升**）。
>   普通提问不进入该档——否则每次要等 30s，进度条体验会很差。
> - **归档不等于删除**：`archive_owner_cold_nodes` 只写 `archived_at` 与对象存储备份，
>   **不再把 `is_active` 置 false**；cold 节点仍可被显式深回忆读取，归档仅用于
>   异地备份/导出。

#### 5.2.1 节点删除与编辑策略（配合图可视化）

HebbianDecay 仅负责权重计算与层级迁移，节点删除/编辑由图可视化界面触发，分以下三种策略：

- **软删除**（用户在图可视化界面点"删除"）：先入平台回收站快照（可恢复；**入站失败整体失败**，不静默降级）→ Neo4j `is_active=false` + `deleted_at` → `user_memory` 投影行**保留**、仅置 `status='deleted'`（pgvector 行与向量保留，检索只认 `status='active'`）→ Redis 清缓存 → 重同步派生画像。图谱接口按 `is_active = true` 过滤，节点不再出现在图中，也不参与检索；恢复时只需翻转状态，无需重新 embedding。
- **彻底删除**（用户点"彻底删除"）：Neo4j `DETACH DELETE`（带主体归属谓词）+ 删除 `user_memory` 行 + 清理该节点的回收站 pending 条目。不可恢复（同样触发派生画像重同步）。
- **编辑**：创建新节点（**UUID id**，复制旧节点业务属性）+ 旧节点 `is_active=false`、`t_invalidated_at=now`、`status='superseded'` + `SUPERSEDED_BY` 关系；新投影写入 pgvector（`embedding_node_id == 新图节点 id`）后才删旧投影行。

软删除的记忆 30 天后自动彻底清理（由 Celery 周期任务执行）。

### 5.3 冷存储与 Key 重建

```python
from __future__ import annotations
import json
import gzip
import logging
from datetime import datetime, timezone
from typing import Optional
from dataclasses import dataclass, field
import boto3
from botocore.exceptions import ClientError
from pydantic import BaseModel, Field
from neo4j import AsyncDriver

logger = logging.getLogger(__name__)


# ── 冷存储条目模型 ──────────────────────────────────────────
class ColdStorageEntry(BaseModel):
    """
    冷存储归档条目
    """

    memory_id: str
    user_id: str
    content: str
    embedding: list[float] = Field(default_factory=list)
    metadata: dict = Field(default_factory=dict)
    archived_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    original_weight: float = 0.0
    storage_tier: str = "COLD"

    @dataclass
    class RebuildResult:
        """
        Key 重建结果
        """

        total_scanned: int = 0
        rebuilt_keys: int = 0
        statistical_skills: int = 0
        errors: list[str] = field(default_factory=list)

        class ColdStorageManager:
            """
            冷存储管理器 — 管理 L3 冷记忆的 S3 归档与 Key 重建。
            三种冷存储激活策略：
            1. global_traverse: 全量遍历冷存储，按需拉回热层
            2. rebuild_key_from_value: 从值内容重建 Key（主题提取）
            3. statistical_mining: 统计挖掘冷存储中的潜在模式
            """

            def __init__(
                self,
                s3_bucket: str,
                s3_prefix: str = "cold-memories/",
                neo4j_driver: Optional[AsyncDriver] = None,
                aws_region: str = "us-east-1",
            ) -> None:
                """
                初始化冷存储管理器。
                Args:
                s3_bucket: S3 桶名。
                s3_prefix: S3 对象键前缀。
                neo4j_driver: Neo4j 异步驱动（可选，用于重建时回写）。
                aws_region: AWS 区域。
                """
                self._bucket = s3_bucket
                self._prefix = s3_prefix
                self._neo4j = neo4j_driver
                self._s3_client = boto3.client("s3", region_name=aws_region)

                # ── S3 归档读写 ──────────────────────────────────────
                async def archive(self, entry: ColdStorageEntry) -> str:
                    """
                    将冷记忆条目写入 S3 归档。
                    以 gzip 压缩 JSON 格式存储，键路径为:
                    {prefix}{user_id}/{year}/{month}/{memory_id}.json.gz
                    Args:
                    entry: 待归档的冷存储条目。
                    Returns:
                    S3 对象键。
                    """
                    key = (
                        f"{self._prefix}{entry.user_id}/"
                        f"{entry.archived_at.year}/{entry.archived_at.month:02d}/"
                        f"{entry.memory_id}.json.gz"
                    )
                    payload = gzip.compress(entry.model_dump_json().encode("utf-8"))
                    self._s3_client.put_object(Bucket=self._bucket, Key=key, Body=payload)
                    logger.info("Cold memory archived: %s", key)
                    return key

                    async def read_archive(self, s3_key: str) -> Optional[ColdStorageEntry]:
                        """
                        从 S3 读取并解压冷记忆条目。
                        Args:
                        s3_key: S3 对象键。
                        Returns:
                        解析后的条目，或 None（对象不存在）。
                        """
                        try:
                            response = self._s3_client.get_object(Bucket=self._bucket, Key=s3_key)
                            raw = gzip.decompress(response["Body"].read())
                            return ColdStorageEntry.model_validate_json(raw)
                        except ClientError as e:
                            if e.response["Error"]["Code"] == "NoSuchKey":
                                logger.warning("Cold archive not found: %s", s3_key)
                                return None
                                raise

                        async def list_user_archives(
                            self,
                            user_id: str,
                            year: Optional[int] = None,
                        ) -> list[str]:
                            """
                            列出用户的所有冷归档 S3 键。
                            Args:
                            user_id: 用户 ID。
                            year: 可选，限定年份。
                            Returns:
                            S3 对象键列表。
                            """
                            prefix = f"{self._prefix}{user_id}/"
                            if year is not None:
                                prefix += f"{year}/"
                                paginator = self._s3_client.get_paginator("list_objects_v2")
                                keys: list[str] = []
                                for page in paginator.paginate(Bucket=self._bucket, Prefix=prefix):
                                    for obj in page.get("Contents", []):
                                        keys.append(obj["Key"])
                                        return keys
                                        # ── Key 重建策略 ─────────────────────────────────────

                            async def global_traverse(
                                self,
                                user_id: str,
                                threshold_weight: float = 0.5,
                            ) -> RebuildResult:
                                """
                                策略 1: 全量遍历冷存储，将权重可能回升的条目标记为待恢复。
                                遍历用户所有冷归档，基于访问统计和共现信息计算"恢复潜力分"，
                                超过阈值的标记回 Neo4j 热层。
                                Args:
                                user_id: 用户 ID。
                                threshold_weight: 恢复权重阈值。
                                Returns:
                                重建结果统计。
                                """
                                result = RebuildResult()
                                s3_keys = await self.list_user_archives(user_id)
                                result.total_scanned = len(s3_keys)
                                for key in s3_keys:
                                    try:
                                        entry = await self.read_archive(key)
                                        if entry is None:
                                            continue
                                            # 简易恢复判定：原始权重 + 共现加分
                                            recovery_score = entry.original_weight
                                            metadata_boost = (
                                                entry.metadata.get("cooccurrence_count", 0) * 0.05
                                            )
                                            if recovery_score + metadata_boost >= threshold_weight:
                                                if self._neo4j:
                                                    await self._restore_to_neo4j(entry)
                                                    result.rebuilt_keys += 1
                                    except Exception as e:
                                        result.errors.append(f"{key}: {e}")
                                        return result

                                async def rebuild_key_from_value(
                                    self, entry: ColdStorageEntry
                                ) -> Optional[str]:
                                    """
                                    策略 2: 从值内容重建 Key — 对归档内容做主题提取，重建语义索引。
                                    Args:
                                    entry: 冷存储条目。
                                    Returns:
                                    提取的主题 Key，或 None。
                                    """
                                    # 在生产中会调用 LLM 或关键词提取，此处为简化实现
                                    content = entry.content[:500]
                                    # 使用 TF 简易提取 Top-3 关键词作为重建 Key
                                    from collections import Counter
                                    import re

                                    words = re.findall(r"\b[a-zA-Z]{3,}\b", content.lower())
                                    stop_words = {
                                        "the",
                                        "and",
                                        "for",
                                        "are",
                                        "but",
                                        "not",
                                        "you",
                                        "all",
                                    }
                                    filtered = [w for w in words if w not in stop_words]
                                    top_words = [w for w, _ in Counter(filtered).most_common(3)]
                                    return "|".join(top_words) if top_words else None

                                    async def statistical_mining(
                                        self,
                                        user_id: str,
                                        min_support: int = 3,
                                    ) -> list[dict]:
                                        """
                                        策略 3: 统计挖掘冷存储中的潜在技能模式。
                                        扫描冷归档，统计高频行为序列，返回候选模式列表。
                                        Args:
                                        user_id: 用户 ID。
                                        min_support: 最小支持度（出现次数）。
                                        Returns:
                                        候选模式列表 [{"pattern": ..., "count": ..., "keys": [...]}, ...]
                                        """
                                        s3_keys = await self.list_user_archives(user_id)
                                        from collections import Counter

                                        pattern_counter: Counter = Counter()
                                        entries_by_key: dict[str, list[str]] = {}
                                        for key in s3_keys:
                                            entry = await self.read_archive(key)
                                            if entry is None:
                                                continue
                                                rebuilt_key = await self.rebuild_key_from_value(
                                                    entry
                                                )
                                                if rebuilt_key:
                                                    pattern_counter[rebuilt_key] += 1
                                                    entries_by_key.setdefault(
                                                        rebuilt_key, []
                                                    ).append(entry.memory_id)
                                                    candidates = [
                                                        {
                                                            "pattern": p,
                                                            "count": c,
                                                            "keys": entries_by_key.get(p, []),
                                                        }
                                                        for p, c in pattern_counter.items()
                                                        if c >= min_support
                                                    ]
                                                    return sorted(
                                                        candidates,
                                                        key=lambda x: x["count"],
                                                        reverse=True,
                                                    )

                                        async def _restore_to_neo4j(
                                            self, entry: ColdStorageEntry
                                        ) -> None:
                                            """
                                            将冷条目恢复到 Neo4j 热层。
                                            """
                                            if self._neo4j is None:
                                                return
                                                cypher = """
                                                MERGE (n:MemoryNode {id: $id})
                                                SET n.content = $content,
                                                n.weight = $weight,
                                                n.storage_tier = 'HOT',
                                                n.restored_at = datetime(),
                                                n += $metadata
                                                """
                                                async with self._neo4j.session() as session:
                                                    await session.run(
                                                        cypher,
                                                        id=entry.memory_id,
                                                        content=entry.content,
                                                        weight=entry.original_weight,
                                                        metadata=entry.metadata,
                                                    )
```

---

## 6. 读取路径 — 召回与压缩

### 6.1 总流程图
灵感来源：Kahneman 双系统理论 — System 1 快速直觉，System 2 深度推理。

```
用户查询 (query)     │     ▼ ┌──────────────┐     命中 Digest 缓存? │ PolicyRouter │──Yes──▶ _system1_fast_path ──▶ 直接返回 └──────┬───────┘        │ No        ▼ ┌──────────────────────────────────────────────────┐ │              _system2_deep_search                │ │                                                  │ │  ① TKG 粗召回（Cypher 图遍历 + BM25）           │ │       │                                          │ │       ▼                                          │ │  ② 向量精召回（pgvector HNSW 相似度搜索）        │ │       │                                          │ │       ▼                                          │ │  ③ SpreadActivation 图扩展（发现间接关联）       │ │       │                                          │ │       ▼                                          │ │  ④ _hybrid_score 混合评分（cos+bm25+graph）      │ │       │                                          │ │       ▼                                          │ │  ⑤ _evidence_accumulation（去重+排序+Early Stop）│ │       │                                          │ │       ▼                                          │ │  ⑥ FunnelCompressor（LLM 压缩为 ≤ budget tokens）│ └──────────────────┬───────────────────────────────┘                    │                    ▼            结构化摘要注入 Prompt
```

### 6.2 MemoryRetriever 完整 Python 实现

> **替代说明（v5.1）**：MemoryRetriever **完全替代** 旧系统的 `recall_relevant_memories`。
> - 旧函数 `recall_relevant_memories`（UserMemoryService）已删除，调用方统一切换到 `MemoryRetriever.retrieve`。
> - LangChain 工具 `user_memory_retrieval_tool` 的**接口签名保持不变**，仅内部实现替换为调用 MemoryRetriever，对上层 Agent 透明。
> - 旧的 Weaviate `UserMemory` collection 检索路径已删除，向量检索统一走 PostgreSQL pgvector（`user_memory.embedding` 列）。
> - 从 Weaviate 单路向量检索，升级为 TKG 图遍历（Neo4j BM25）+ pgvector 向量相似度的混合检索 + SpreadActivation 图扩展。

> **社区主题召回注记（v5.3, 2026-09）**：上述 6.1 流程图在真实实现中于 ① TKG 粗召回 与
> ③ 图扩展 之间插入了 **Community 主题级召回**（`_community_recall`）：
> - 使用 `communityFullText` 全文索引在 `(:Community)` 上按查询主题粗召回；
> - 命中主题以 `source="community_theme"` 纳入候选；
> - 主题成员（SemanticMemory/Entity）由随后的 SpreadActivation 沿
>   `TOPIC_OF`/`MEMBER_OF` 边拉起，形成「主题→成员」间接证据链；
> - Community 节点不带 `:MemoryNode` 标签，不参与 memoryFullText 召回，无重复。

> **全文查询串清洗注记（2026-10-14 已落地）**：`db.index.fulltext.queryNodes()` 走 **Lucene 语法**，
> 而三处调用（`_tkg_recall` 的 `memoryFullText`、`_community_recall` 的 `communityFullText`、
> `EntityResolver._retrieve_candidates` 的 `entityFullText`）此前都直接绑定**用户原文**——原文里的
> `：`/`（）`/`/`/`1)` 会被当成查询语法，索引报 `52U00 Could not parse the given fulltext search
> query`，整条 BM25 召回静默返回空（只留一行 warning，记忆召回质量悄悄下降、无用户可见症状）。
>
> 现由单一入口 `internal/service/memory/fulltext_query.py::sanitize_fulltext_query()` 统一清洗：
> 按「字母/数字/汉字/下划线」切词元 → 空格连接（Lucene 默认 OR）→ 词元数 ≤24、单词元 ≤32 字符；
> 清洗后为空则**跳过该检索分支**（空查询同样会报解析错误）。三处调用点均改为绑定清洗后的串。

> **主体化检索注记（P3b, 2026-09 已落地）**：检索的三路召回一律按**主体身份**过滤，
> 用户端与 admin 端逐层切分、互不串扰（`MemoryRetriever.retrieve(query, owner_key, options)`）：
>
> - **PG 向量分支**：`owner_type='user'` 时按 `owner_account_id` 过滤；`owner_type='admin'` 时按
>   `owner_admin_user_id` [+ `owner_agent_id`] 过滤。谓词由 `MemoryOwnerKey.pg_sql_predicate("v")`
>   产出（返回 `(where, binds)`，无 agent 的 admin 用 `IS NULL` 而非 `= NULL`）。
> - **Neo4j 图分支**（Episode / Entity / MemoryNode / Community / Skill）：**属性级分离**——
>   用户端命中属性 `user_id`（裸 UUID），admin 端命中属性 `admin_user_id` [+ `agent_id`]，
>   由 `MemoryOwnerKey.neo4j_filter_condition(alias)` 产出谓词、`neo4j_props()` 产出绑定。
>
> **用户主体下两者与改造前逐字节等价**（`user_id` 属性名 + 裸 UUID 值均未变），故存量结果集不变。
> 上述 §6.2/§6.5 内嵌的 Python 代码块为**早期实现示意**（含 `AsyncDriver`、裸 `user_id` 形参等），
> 与当前签名不符；当前实现以 `api/internal/service/memory/` 下的源码为准。
> 其中清单里的 `QueryIntent`（factual/temporal/relational/action/reflection）即当前实现的
> `policy_router.ConversationIntent`（已扩展为 7 类，含 greeting/meta）；模型层曾有的同名枚举
> （factual/procedural/episodic/preference，从未被消费）已于 2026-10-04 删除。

> **策略路由与视图限定（2026-10-04 落地）**：System 1/2 的**选路**与检索**视图子集**不再由
> 调用方各自决定，统一收敛到 `MemoryRetriever`：
>
> - `route_policy(query, owner_key)`：`PolicyRouter`（**规则分类**，`llm_available=False`，不占
>   对话召回预算，且助手链路为「会话开始即启动、注入点再取回」）产出「意图 → `select_views` 视图子集 + `should_use_system2` 选路」；
>   异常退化为不限视图 + 摘要优先（fail-open）。召回预算由 `MemoryRecallPolicy.recall_budget_for_plan(plan)`
>   分档（2026-12-19 当前：开放式回忆 20s / 普通 18s / 外部资讯 14s / 深回忆 30s），按「启动时刻起算」抵扣下游耗时；
>   超预算返回已就绪 Digest（摘要闸门允许时），并累计 `memory_recall_timeout_total`。
> - `retrieve_for_chat(query, owner_key)`：**用户侧（`user_memory_recall`）与 admin 侧
>   （`admin_memory_recall`）共用的对话召回入口**——prefer_deep 时「深检优先、空则摘要兜底」，
>   否则「摘要优先、空则深检」；返回文本按 `max_chars` 截断。
> - 视图子集经 `RetrievalOptions.view_names` 下推到**四个召回分支**（TKG 标签谓词 /
>   pgvector `user_memory.memory_type` / Community 标签 / 图扩展节点标签），**不允许任何分支绕过**；
>   `view_names` 为空 = 不限视图（与接线前行为一致），非法视图名 fail-closed。
> - **意图 → 视图映射**（`PolicyRouter.select_views`，检索视图限制的唯一事实源）：
>   greeting=`profile`；temporal=`episodes`；relational=`relations`；action=`profile,skills`；
>   reflection=`profile,episodes,knowledge,themes`；meta=全部视图；
>   **factual=`profile,episodes,knowledge`**（2026-10-12 起纳入 profile/episodes——事实型提问
>   常**关于用户自己**：「我的车牌尾号是多少」「我喜欢什么样的回答风格」；只查 knowledge
>   会让深检 0 条、仅靠摘要兜底）。
> - `PREDEFINED_VIEWS` 的标签/边名已**照实**取自真实 schema（`migration/neo4j_init.cypher` +
>   各写入点）：profile=`User/Trait/Preference`、episodes=`Episode`、skills=`Skill`、
>   relations=`Entity`、knowledge=`SemanticMemory`、themes=`Community`（**新增第 6 个视图**，
>   P5 主题层；REFLECTION 意图已纳入它）。
> - REST `POST /memory/retrieve` 回填真实 `intent` 字段，并可按需传 `view_names` 复现/排查；
>   缺省不传 = 不限视图（保持「召回测试」探针语义）。
>
> - `retrieve()` 新增 `prefer_deep` 选项（跳过 System 1 直连深检），供策略路由与 REST 复用；
>   `time_range_days` 同样下推到四个分支（TKG / Community 按节点 `created_at`，pgvector 按
>   `user_memory.created_at`，图扩展按节点时间戳；无 `created_at` 的节点宽容放行，不静默丢数据）。
>
> **记忆敏感度分级与读取确认（2026-10-05 落地）**：记忆按敏感度分两级——仅**机密**需要确认，
> 其余一律不需要（这是「不让用户为日常记忆反复确认」的落点）。
>
> - **机密（confidential）**：身份证号 / 手机号 / 银行卡号 / 邮箱 / 密码口令 / 验证码 / 密钥；
>   **normal（普通）**：其余全部。
> - **单一定义**：`api/internal/service/memory/sensitivity.py`（`PII_PATTERNS` 与
>   `MemoryGovernor.filter_pii` 的脱敏共用同一张正则表；`classify()` 分级、`is_read_confirmation()` 判确认语）。
> - **写入落库**：Episode 节点 `sensitivity` / `sensitivity_types` 属性 + `user_memory.metadata` 同名字段
>   （`ledger_writer` 的 full / summary / curated 三条路径一致）。
> - **读取约束（四条路径都不许绕过）**：① 对话召回的注入文本默认剔除机密，命中时附「先请用户确认，
>   确认后系统自动注入、无需调用工具」给模型的系统提示；② 放行只认两条通道——用户短句确认（如「确认读取」）
>   或确认卡片授权（见下节，TTL 内白名单放行）；
>   ③ Digest 的画像 / 近期事件分节排除机密并附说明；④ 画像落库同步 `sync_from_explicit_episodes`
>   不再把机密 Episode 抄成 Trait / Preference 节点。
> - **边界**：确认是「用户对自己记忆」的两步 UX，不是跨主体授权——跨主体隔离仍由 `MemoryOwnerKey` 负责；
>   同一会话里用户自己刚说过的话不在该门内（属对话历史，非记忆召回）。
> - **指挥官联动**：路由决策看不到记忆内容，故提示词明确「涉及用户自身信息的问题不得以信息不足要求澄清」，
>   机密确认一律由执行侧承接，指挥官不额外增加确认步骤。
>
> **结构化确认卡片与短时授权（2026-10-05 落地，取代纯自然语言确认）**
>
> - **结构化出口**：召回命中机密且未获授权时，`retrieve_for_chat` 把条目写入
>   `status["withheld"]`（`memory_id` / `types` / 中文 `label` / 脱敏 `preview`，序列化单点
>   `WithheldConfidential.to_dict()`），由 `confidential_gate.gated_recall` 组装为
>   `MemoryRecallOutcome`（`api/internal/entity/memory_recall_entity.py`）并创建确认记录。
>   上层 SSE 出口发事件 `memory_confirmation_required`（用户端 `QueueEvent`、
>   管理端 `AdminAgentChatEvent`），payload 形状同源：`confirmation_payload()` →
>   `{confirmation_id, memory_items, count}`。**键名是 `memory_items` 而非 `items`**——用户端流里
>   `items` 已属子任务契约（`SubtaskPlanItem[]`），同名不同形状会让前端类型系统无法区分。
> - **放行策略单点**：`ConfidentialAccess`（`allow_all`=用户对话中明确确认；`ids`=卡片授权白名单），
>   `MemoryRetriever._split_confidential` 是唯一判定点——两条确认通道在此汇合，不存在第二套读取判定。
> - **确认状态**：`MemoryReadConfirmationService`（`internal/service/memory/read_confirmation_service.py`，
>   Redis 单例，`@inject + @dataclass` 字段注入）。记录键 `memory:read-confirm:<id>`、授权集合
>   `memory:read-auth:<owner_key>`，两者 TTL 30 分钟。**不建表**：确认是短时效交互态；需要长期审计留痕的
>   `tool_confirmation`（工具高风险执行）语义不同，**不复用同一张表**，避免把工具名/额度等列语义污染成"记忆读取"。
>
> **隐私密码 + 机密记忆静态加密（2026-10-21 落地）**
>
> - **隐私密码**：`account_setting` 保存 6 位 PIN 哈希；记忆接口在设置 PIN 后要求
>   `X-Privacy-Token`（10 分钟 Redis 令牌，`memory` scope 同时覆盖 `secret_reveal`）。
> - **写入加密（当前落点：小钰主动写入 `write_agent_curated`）**：`memory_type=secret/confidential`
>   或命中敏感正则的内容做 Fernet 加密：`content` 存密文、`content_preview` 存打码预览、
>   `summary` 存预览；PG 投影行 `content` 同为密文，`metadata_.content_preview` 为预览。
>   **系统自动写入路径（`_create_episode_node`）本期仍按原文 + `sensitivity` 元数据存储**，
>   不在此次加密范围内（后续可复用同一服务扩展到该路径）。
> - **读取解密**：图谱/列表经 `sanitize_record` 只返回预览；详情在 `secret_reveal` 令牌有效时
>   解密；`MemoryRetriever._split_confidential` 对密文内容先按机密处理，放行后才解密注入。
>   未授权时下发的 preview 是占位符，不是密文。
> - **加密入口**：复用 `tool_credential_encryptor`（Fernet），不新建第二套加密；历史明文机密记忆
>   仍按原文处理，新写入即加密（回填脚本未纳入本期）。
> - **端点**：用户侧 `GET /memory/confirmations/<id>`、`POST .../confirm|cancel`（主体键由 JWT 强制
>   为 `for_user`）；管理端 `GET /admin/agents/<agent_id>/memory/confirmations/<id>` 与
>   `POST .../confirm|cancel`（`for_admin` 主体键 + Agent 归属校验；权限沿用既有
>   `agent_pool:read` / `agent_pool:manage` 映射，未新增权限点）。跨主体 / 过期 / 不存在一律 404。
> - **前端接入范围**：`ui/src/shared/components/MemoryConfirmationCard.vue`（基于 AppCard / AppButton / AppTag
>   基座，类型标签走 i18n `memoryConfirmation.types.*`）渲染于首页助手 `HomeView.vue` 与管理端
>   `admin/agents/ChatView.vue`；点「允许读取」后自动重发上一问（复用各自既有发送链路，未新增第三条发送路径）。
>   **未接入**：WebApp 预览 / 「我的应用」 / 应用商店预览 / 应用调试等入口——其后端链路当前不发该事件，
>   这些入口仍只保留召回文本里的"请先确认"提示（功能不退化，只是没有卡片）。
> - **fail-open 两道防线**：确认服务取不到（DI 未绑定 / Redis 不可用）只退化为「无卡片、保留文本提示」，
>   绝不牵连召回本身——历史缺陷：服务获取异常冒泡到召回层被吞，使整段召回结果为空（真机定位并修复）。
> - **实测时延与已知缺口**（真机 2026-10-05，`retrieve_for_chat` 连续 5 次）：摘要快路径 ~0ms；
>   深检中位 0.48s、最大 6.08s（嵌入/图查询抖动）。当时对话召回上限据此从 1.2s 放宽到 2.5s；
>   后续已按提问类型/复杂度分档放宽（2026-12-19 当前值见 `MemoryRecallPolicy`：外部资讯 14s /
>   普通 18s / 开放式回忆 20s / 深回忆 30s；指挥官复杂度档 simple 14s / moderate·medium 17s /
>   complex 22s，实际完成即返回）。
> - **助手链路：召回早启动 + 晚取回**（`MemoryRecallHandle`）：深检抖动若发生在"要注入"的那一刻
>   会直接变成用户等待，且超预算就空手而归（真机表现：同一问句"第一次没卡片、再问才有"）。
>   故 `AssistantAgentService.chat` 在**会话解析后立即启动**召回（守护线程），在注入点按当前档位
>   预算取回——中间的指挥官 LLM 决策 / 工具装配（秒级）正好把抖动吸收掉。
>   admin / WebApp / 应用调试入口为同步召回，复用同一 `MemoryRecallPolicy` 分档预算
>   （admin 可由 `max_wait_seconds` 显式覆盖）。
> - **摘要实质判定（`digest_has_substance`）三类跳过**：① 键名属元数据（更新/时间/规则/说明…）；
>   ② 值只是日期或数字；③ 值只是 PII 标签枚举（模板固定的「机密记忆：身份证/手机号/…」说明行，
>   按 `PII_TYPE_LABELS` 的标签原子 + 去尾"号"变体比对，不维护关键词表）。真机缺陷（2026-10-05）：
>   说明行曾被当成内容 → 占位摘要被判为命中 → **摘要优先的意图不再深检**，记忆读回只剩占位文本，
>   机密记忆也永远走不到机密闸门（卡片不出现）。

```python
from __future__ import annotations
import math
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Optional
from pydantic import BaseModel, Field
from neo4j import AsyncDriver, AsyncSession
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import text
from openai import AsyncOpenAI

logger = logging.getLogger(__name__)


# ── 枚举与配置 ──────────────────────────────────────────────
class QueryIntent(str, Enum):
    """
    查询意图分类
    """

    FACTUAL = "factual"
    # 事实查询
    TEMPORAL = "temporal"
    # 时间相关
    RELATIONAL = "relational"
    # 关系查询
    ACTION = "action"
    # 行动指令
    REFLECTION = "reflection"

    # 自省/总结
    class RetrievalOptions(BaseModel):
        """
        检索选项
        """

        top_k: int = Field(default=20, ge=1, le=200, description="最大返回数量")
        time_range_days: Optional[int] = Field(default=None, description="时间范围限制")
        view_names: list[str] = Field(default_factory=list, description="限定查询的视图列表")
        require_evidence: bool = Field(default=False, description="是否要求证据链")
        budget_tokens: int = Field(default=2000, ge=100, le=8000, description="输出 token 预算")

        class RetrievalConfig(BaseModel):
            """
            检索配置
            """

            # 混合评分权重
            w_cosine: float = Field(default=0.4, ge=0.0, le=1.0)
            w_bm25: float = Field(default=0.3, ge=0.0, le=1.0)
            w_graph: float = Field(default=0.3, ge=0.0, le=1.0)
            # 时间衰减半衰期（小时）
            time_decay_half_life_hours: float = Field(default=168.0, ge=1.0)
            # Early Stop 参数
            early_stop_top_k: int = Field(default=10, ge=1)
            early_stop_score_gap: float = Field(default=0.15, ge=0.0, le=1.0)
            # pgvector: 向量存储在 user_memory.embedding 列，无需 collection_name
            # 向量维度
            embedding_dim: int = Field(default=1536)

            class RetrievalResult(BaseModel):
                """
                单条检索结果
                """

                memory_id: str
                content: str
                score: float
                source: str = Field(
                    default="hybrid", description="来源: semantic/bm25/graph/hybrid"
                )
                timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
                metadata: dict = Field(default_factory=dict)
                evidence_chain: list[str] = Field(default_factory=list, description="证据链路径")

                # ── 核心类 ──────────────────────────────────────────────────
                class MemoryRetriever:
                    """
                    混合检索器 — 融合语义/关键词/图三通道。      实现 System 1（快速缓存路径）和 System 2（深度搜索路径）的双路架构。"""

                    def __init__(
                        self,
                        neo4j: AsyncDriver,
                        db_session: AsyncSession,
                        config: RetrievalConfig,
                        llm_client: Optional[AsyncOpenAI] = None,
                    ) -> None:
                        """
                        初始化检索器。
                        Args:
                        neo4j: Neo4j 异步驱动。
                        db_session: SQLAlchemy 异步会话（用于 pgvector 向量检索）。
                        config: 检索配置。
                        llm_client: LLM 客户端（用于意图分类，可选）。
                        """
                        self._neo4j = neo4j
                        self._db_session = db_session
                        self._config = config
                        self._llm = llm_client

                        async def retrieve(
                            self,
                            query: str,
                            user_id: str,
                            options: Optional[RetrievalOptions] = None,
                        ) -> list[RetrievalResult]:
                            """
                            主检索入口，实现 System 1/System 2 路由。
                            先尝试 System 1 快速路径（Digest 缓存），未命中则走
                            System 2 深度搜索。
                            Args:
                            query: 用户查询文本。
                            user_id: 用户 ID。
                            options: 检索选项，默认使用配置中的默认值。
                            Returns:
                            按分数降序排列的检索结果列表。
                            """
                            if options is None:
                                options = RetrievalOptions()
                                # 尝试 System 1
                                fast_result = await self._system1_fast_path(query, user_id)
                                if fast_result is not None:
                                    return [
                                        RetrievalResult(
                                            memory_id="digest",
                                            content=fast_result,
                                            score=1.0,
                                            source="digest_cache",
                                        )
                                    ]
                                    # System 2 深度搜索
                                    results = await self._system2_deep_search(
                                        query, user_id, options
                                    )
                                    return results

                            async def _system1_fast_path(
                                self,
                                query: str,
                                user_id: str,
                            ) -> Optional[str]:
                                """
                                快速路径：从 Digest 缓存返回。
                                通过 Redis 获取预计算的 Digest 摘要。
                                如果 Digest 缓存存在且未过期，直接返回摘要文本。
                                Args:
                                query: 用户查询。
                                user_id: 用户 ID。
                                Returns:
                                Digest 文本，或 None（缓存未命中）。
                                """
                                # 此处简化为直接返回 None；实际由 DigestManager 提供
                                # 生产中: return await self._digest_manager.get_digest(user_id)
                                return None

                                async def _system2_deep_search(
                                    self,
                                    query: str,
                                    user_id: str,
                                    options: RetrievalOptions,
                                ) -> list[RetrievalResult]:
                                    """
                                    慢速路径：TKG 粗召回 → 向量精召回 → 图扩展 → 混合评分 → Early Stop。
                                    Args:
                                    query: 用户查询。
                                    user_id: 用户 ID。
                                    options: 检索选项。
                                    Returns:
                                    深度检索结果列表。
                                    """
                                    all_candidates: dict[str, RetrievalResult] = {}
                                    # ① TKG 粗召回（Neo4j Cypher + BM25 索引）
                                    tkg_results = await self._tkg_recall(
                                        query, user_id, options.top_k * 2
                                    )
                                    for r in tkg_results:
                                        all_candidates[r.memory_id] = r
                                        # ② 向量精召回（pgvector）
                                        query_embed = await self._embed_query(query)
                                        vector_results = await self._vector_recall(
                                            query_embed, user_id, options.top_k * 2
                                        )
                                        for r in vector_results:
                                            if r.memory_id in all_candidates:
                                                # 合并分数
                                                existing = all_candidates[r.memory_id]
                                                r.score = max(existing.score, r.score)
                                                r.source = "hybrid"
                                                all_candidates[r.memory_id] = r
                                                # ③ 图扩展激活
                                                start_ids = [
                                                    r.memory_id
                                                    for r in list(all_candidates.values())[:5]
                                                ]
                                                spread_results = await self._graph_spread(
                                                    start_ids, top_k=options.top_k
                                                )
                                                for node_id, activation in spread_results:
                                                    if node_id not in all_candidates:
                                                        all_candidates[node_id] = RetrievalResult(
                                                            memory_id=node_id,
                                                            content="",
                                                            score=activation * 0.8,
                                                            # 图扩展分数打折
                                                            source="graph_spread",
                                                        )
                                                        # ④ 混合评分
                                                        scored = []
                                                        for mid, result in all_candidates.items():
                                                            # 获取完整内容用于评分
                                                            node_data = await self._get_node_data(
                                                                mid
                                                            )
                                                            if node_data:
                                                                result.content = node_data.get(
                                                                    "content", ""
                                                                )
                                                                result.timestamp = node_data.get(
                                                                    "timestamp", result.timestamp
                                                                )
                                                                result.metadata = node_data.get(
                                                                    "metadata", {}
                                                                )
                                                                hybrid = self._hybrid_score(
                                                                    result, query_embed, query
                                                                )
                                                                time_decayed = (
                                                                    hybrid
                                                                    * self._time_decay(
                                                                        result.timestamp
                                                                    )
                                                                )
                                                                result.score = time_decayed
                                                                scored.append(result)
                                                                # ⑤ 排序 + Early Stop
                                                                scored.sort(
                                                                    key=lambda x: x.score,
                                                                    reverse=True,
                                                                )
                                                                final = self._apply_early_stop(
                                                                    scored, options.top_k
                                                                )
                                                                return final[: options.top_k]

                                    async def _tkg_recall(
                                        self,
                                        query: str,
                                        user_id: str,
                                        top_k: int,
                                    ) -> list[RetrievalResult]:
                                        """
                                        TKG 粗召回 — Neo4j 全文索引 + BM25。
                                        """
                                        cypher = """
                                        CALL db.index.fulltext.queryNodes("memoryFullText", $query)
                                        YIELD node, score
                                        WHERE node.user_id = $user_id           AND (node.storage_tier IS NULL OR node.storage_tier IN ['HOT', 'WARM'])
                                        RETURN node.id AS memory_id,                node.content AS content,                node.created_at AS timestamp,                node,                score AS bm25_score
                                        ORDER BY score DESC
                                        LIMIT $limit
                                        """
                                        async with self._neo4j.session() as session:
                                            result = await session.run(
                                                cypher, query=query, user_id=user_id, limit=top_k
                                            )
                                            records = await result.data()
                                            return [
                                                RetrievalResult(
                                                    memory_id=r["memory_id"],
                                                    content=r["content"] or "",
                                                    score=r["bm25_score"],
                                                    source="bm25",
                                                    timestamp=r["timestamp"],
                                                )
                                                for r in records
                                            ]

                                        async def _vector_recall(
                                            self,
                                            query_embedding: list[float],
                                            user_id: str,
                                            top_k: int,
                                        ) -> list[RetrievalResult]:
                                            """
                                            向量精召回 — pgvector HNSW 相似度搜索。
                                            """
                                            # pgvector: 在 user_memory.embedding 列上执行余弦距离查询
                                            stmt = text("""
                                                SELECT memory_id, content,
                                                       1 - (embedding <=> CAST(:query_embedding AS vector)) AS score,
                                                       metadata
                                                FROM user_memory
                                                WHERE owner_account_id = :user_id
                                                ORDER BY embedding <=> CAST(:query_embedding AS vector)
                                                LIMIT :top_k
                                            """)
                                            result = await self._db_session.execute(stmt, {
                                                "query_embedding": str(query_embedding),
                                                "user_id": user_id,
                                                "top_k": top_k,
                                            })
                                            rows = result.fetchall()
                                            return [
                                                RetrievalResult(
                                                    memory_id=str(row[0]),
                                                    content=row[1] or "",
                                                    score=float(row[2]),
                                                    source="semantic",
                                                    metadata=row[3] or {},
                                                )
                                                for row in rows
                                            ]

                                            async def _graph_spread(
                                                self,
                                                start_ids: list[str],
                                                top_k: int = 20,
                                            ) -> list[tuple[str, float]]:
                                                """
                                                图扩展 — 委托 SpreadActivation。
                                                """
                                                spread = SpreadActivation(
                                                    self._neo4j, SpreadConfig()
                                                )
                                                return await spread.activate(start_ids, top_k)

                                                async def _embed_query(
                                                    self, text: str
                                                ) -> list[float]:
                                                    """
                                                    将查询文本转为嵌入向量。
                                                    """
                                                    # 生产中调用 embedding 模型
                                                    # response = await self._llm.embeddings.create(model="...", input=text)
                                                    # return response.data[0].embedding
                                                    return [0.0] * self._config.embedding_dim

                                                    async def _get_node_data(
                                                        self, node_id: str
                                                    ) -> Optional[dict]:
                                                        """
                                                        从 Neo4j 获取节点完整数据。
                                                        """
                                                        cypher = """
                                                        MATCH (n:MemoryNode {id: $id})
                                                        RETURN n.content AS content,
                                                        n.created_at AS timestamp,
                                                        properties(n) AS metadata
                                                        """
                                                        async with self._neo4j.session() as session:
                                                            result = await session.run(
                                                                cypher, id=node_id
                                                            )
                                                            records = await result.data()
                                                            return records[0] if records else None

                                                        def _hybrid_score(
                                                            self,
                                                            result: RetrievalResult,
                                                            query_embed: list[float],
                                                            query_text: str,
                                                        ) -> float:
                                                            """
                                                            混合检索评分: w_cosine * cos_sim + w_bm25 * bm25 + w_graph * graph。
                                                            根据来源类型分配权重，缺失通道权重重分配到其余通道。
                                                            Args:
                                                            result: 检索结果（已含来源和原始分数）。
                                                            query_embed: 查询嵌入向量。
                                                            query_text: 查询文本。
                                                            Returns:
                                                            归一化混合分数 [0, 1]。
                                                            """
                                                            cfg = self._config
                                                            # 确定各通道分数
                                                            cos_score = 0.0
                                                            bm25_score = 0.0
                                                            graph_score = 0.0
                                                            if result.source == "semantic":
                                                                cos_score = result.score
                                                            elif result.source == "bm25":
                                                                bm25_score = result.score
                                                            elif result.source in (
                                                                "graph_spread",
                                                                "graph",
                                                            ):
                                                                graph_score = result.score
                                                            elif result.source == "hybrid":
                                                                cos_score = bm25_score = (
                                                                    graph_score
                                                                ) = result.score
                                                                # 缺失通道权重重分配
                                                                weights = {}
                                                                total_w = 0.0
                                                                for name, score, w in [
                                                                    (
                                                                        "cos",
                                                                        cos_score,
                                                                        cfg.w_cosine,
                                                                    ),
                                                                    (
                                                                        "bm25",
                                                                        bm25_score,
                                                                        cfg.w_bm25,
                                                                    ),
                                                                    (
                                                                        "graph",
                                                                        graph_score,
                                                                        cfg.w_graph,
                                                                    ),
                                                                ]:
                                                                    if score > 0:
                                                                        weights[name] = w
                                                                        total_w += w
                                                                        if total_w == 0:
                                                                            return 0.0
                                                                            # 归一化权重
                                                                            final = 0.0
                                                                            for name, score, w in [
                                                                                (
                                                                                    "cos",
                                                                                    cos_score,
                                                                                    cfg.w_cosine,
                                                                                ),
                                                                                (
                                                                                    "bm25",
                                                                                    bm25_score,
                                                                                    cfg.w_bm25,
                                                                                ),
                                                                                (
                                                                                    "graph",
                                                                                    graph_score,
                                                                                    cfg.w_graph,
                                                                                ),
                                                                            ]:
                                                                                if name in weights:
                                                                                    final += score * (
                                                                                        w / total_w
                                                                                    )
                                                                                    return max(
                                                                                        0.0,
                                                                                        min(
                                                                                            1.0,
                                                                                            final,
                                                                                        ),
                                                                                    )

                                                            def _time_decay(
                                                                self,
                                                                timestamp: datetime,
                                                                now: Optional[datetime] = None,
                                                            ) -> float:
                                                                """
                                                                时间衰减: 0.995^hours_elapsed。
                                                                使用指数衰减模型，半衰期由配置决定。
                                                                decay = 0.995^(hours / half_life_hours * ln(0.5) / ln(0.995))
                                                                Args:
                                                                timestamp: 记忆时间戳。
                                                                now: 当前时间，默认 UTC 当前。
                                                                Returns:
                                                                衰减系数 [0, 1]。
                                                                """
                                                                if now is None:
                                                                    now = datetime.now(timezone.utc)
                                                                    hours_elapsed = max(
                                                                        0.0,
                                                                        (
                                                                            now - timestamp
                                                                        ).total_seconds()
                                                                        / 3600.0,
                                                                    )
                                                                    # 使用配置的半衰期计算
                                                                    half_life = (
                                                                        self._config.time_decay_half_life_hours
                                                                    )
                                                                    decay = 0.5 ** (
                                                                        hours_elapsed / half_life
                                                                    )
                                                                    return max(
                                                                        0.01, decay
                                                                    )  # 保留最低 1% 以防完全消失

                                                                def _apply_early_stop(
                                                                    self,
                                                                    scored: list[RetrievalResult],
                                                                    top_k: int,
                                                                ) -> list[RetrievalResult]:
                                                                    """
                                                                    Early Stop: 当 top_k+1 的分数与 top_k 差距超过阈值时提前截断。
                                                                    Args:
                                                                    scored: 已排序的检索结果。
                                                                    top_k: 最大返回数。
                                                                    Returns:
                                                                    截断后的结果列表。
                                                                    """
                                                                    if len(scored) <= top_k:
                                                                        return scored
                                                                        gap = (
                                                                            self._config.early_stop_score_gap
                                                                        )
                                                                        cutoff = min(
                                                                            top_k, len(scored) - 1
                                                                        )
                                                                        # 检查 cutoff 之后的分数是否显著下降
                                                                        if cutoff < len(scored) - 1:
                                                                            top_score = scored[
                                                                                cutoff - 1
                                                                            ].score
                                                                            next_score = scored[
                                                                                cutoff
                                                                            ].score
                                                                            if (
                                                                                top_score
                                                                                - next_score
                                                                                > gap
                                                                            ):
                                                                                return scored[
                                                                                    :cutoff
                                                                                ]
                                                                                return scored[
                                                                                    :top_k
                                                                                ]
```

### 6.3 SpreadActivation 完整 Python 实现

```python
from __future__ import annotations
import math
import logging
from dataclasses import dataclass
from typing import Optional
from pydantic import BaseModel, Field
from neo4j import AsyncDriver

logger = logging.getLogger(__name__)


class SpreadConfig(BaseModel):
    """
    图扩展激活配置
    """

    max_hops: int = Field(default=3, ge=1, le=6, description="最大跳数")
    activation_decay: float = Field(default=0.5, ge=0.0, le=1.0, description="每跳衰减系数")
    min_activation: float = Field(default=0.01, ge=0.0, le=1.0, description="最低激活阈值")
    edge_weight_multiplier: float = Field(default=1.0, ge=0.0, le=5.0)
    top_k: int = Field(default=20, ge=1, le=100)

    class SpreadActivation:
        """
        图扩展激活 — 从起始节点沿边扩展发现间接关联。      灵感来源：认知科学中的扩散激活理论（Collins & Loftus, 1975）—     概念网络中激活信号沿语义关联路径扩散，距离越远激活越弱。
        """

        def __init__(
            self,
            neo4j_driver: AsyncDriver,
            config: Optional[SpreadConfig] = None,
        ) -> None:
            """
            初始化图扩展器。
            Args:
            neo4j_driver: Neo4j 异步驱动。
            config: 扩展配置，默认使用 SpreadConfig 默认值。
            """
            self._neo4j = neo4j_driver
            self._config = config or SpreadConfig()

            async def activate(
                self,
                start_nodes: list[str],
                top_k: int = 20,
            ) -> list[tuple[str, float]]:
                """
                从起始节点沿边扩展，返回激活值排序的 (node_id, activation) 列表。
                使用 Neo4j Cypher 实现多跳遍历，每跳衰减激活值。
                Args:
                start_nodes: 起始节点 ID 列表。
                top_k: 返回的最大节点数。
                Returns:
                按激活值降序排列的 (node_id, activation) 元组列表。
                """
                cfg = self._config
                top_k = min(top_k, cfg.top_k)
                # 使用纯 Cypher 实现多跳扩散激活
                # 为每跳生成独立的 MATCH-WITH 阶段
                hop_queries = []
                params: dict = {"start_nodes": start_nodes, "top_k": top_k}
                for hop in range(1, cfg.max_hops + 1):
                    hop_alias = f"h{hop}"
                    decay_factor = cfg.activation_decay**hop
                    params[f"decay_{hop}"] = decay_factor
                    if hop == 1:
                        hop_queries.append(
                            f"""
                        MATCH (start:MemoryNode) WHERE start.id IN $start_nodes
                        CALL {{
                        WITH start
                        MATCH (start)-[r]->(next:MemoryNode)
                        RETURN next, r.weight AS edge_weight                 }} IN TRANSACTIONS OF 100 ROWS
                        RETURN next.id AS node_id,                        r.weight * $decay_{hop} AS activation                 """
                        )
                    else:
                        prev_alias = f"h{hop - 1}"
                        hop_queries.append(
                            f"""
                        WITH {prev_alias}
                        CALL {{
                        WITH {prev_alias}
                        MATCH (prev_node:MemoryNode {{id: {prev_alias}.node_id}})-[r]->(next:MemoryNode)
                        WHERE next.id <> {prev_alias}.node_id
                        RETURN next, r.weight AS edge_weight                 }} IN TRANSACTIONS OF 100 ROWS
                        RETURN next.id AS node_id,                        {prev_alias}.activation * r.weight * $decay_{hop} AS activation                 """
                        )
                        # 合并为带 UNION 的完整查询，收集所有 hop 结果
                        union_parts = []
                        for i, hq in enumerate(hop_queries):
                            clean = hq.strip()
                            union_parts.append(clean)
                            full_query = "\n\nUNION ALL\n\n".join(union_parts) + "\n\n"
                            # 外层聚合
                            full_query += """
                            WITH node_id, sum(activation) AS total_activation
                            WHERE total_activation >= $min_activation
                            RETURN node_id, total_activation AS activation
                            ORDER BY activation DESC
                            LIMIT $top_k         """
                            params["min_activation"] = cfg.min_activation
                            try:
                                async with self._neo4j.session() as session:
                                    result = await session.run(full_query, **params)
                                    records = await result.data()
                                    return [(r["node_id"], r["activation"]) for r in records]
                            except Exception as e:
                                logger.warning(
                                    "SpreadActivation Cypher failed, falling back to iterative: %s",
                                    e,
                                )
                                return await self._fallback_iterative(start_nodes, top_k)

                async def _fallback_iterative(
                    self,
                    start_nodes: list[str],
                    top_k: int,
                ) -> list[tuple[str, float]]:
                    """
                    迭代式回退实现 — 逐跳查询并合并结果。
                    当复杂 Cypher 执行失败时使用。
                    Args:
                    start_nodes: 起始节点 ID。
                    top_k: 最大返回数。
                    Returns:
                    (node_id, activation) 列表。
                    """
                    cfg = self._config
                    activations: dict[str, float] = {}
                    # 初始化
                    current_frontier: list[tuple[str, float]] = [(nid, 1.0) for nid in start_nodes]
                    visited: set[str] = set(start_nodes)
                    for hop in range(1, cfg.max_hops + 1):
                        decay = cfg.activation_decay**hop
                        next_frontier: list[tuple[str, float]] = []
                        for node_id, base_act in current_frontier:
                            cypher = """
                            MATCH (src:MemoryNode {id: $src_id})-[r]->(tgt:MemoryNode)
                            WHERE NOT tgt.id IN $visited
                            RETURN tgt.id AS tgt_id, r.weight AS edge_w
                            """
                            async with self._neo4j.session() as session:
                                result = await session.run(
                                    cypher, src_id=node_id, visited=list(visited)
                                )
                                records = await result.data()
                                for rec in records:
                                    tgt_id = rec["tgt_id"]
                                    edge_w = rec["edge_w"] or 1.0
                                    act = base_act * edge_w * decay
                                    if act < cfg.min_activation:
                                        continue
                                        # 多路径激活取最大值
                                        if tgt_id not in activations or act > activations[tgt_id]:
                                            activations[tgt_id] = act
                                            if tgt_id not in visited:
                                                next_frontier.append((tgt_id, act))
                                                visited.add(tgt_id)
                                                current_frontier = next_frontier
                                                if not current_frontier:
                                                    break
                                                    sorted_results = sorted(
                                                        activations.items(),
                                                        key=lambda x: x[1],
                                                        reverse=True,
                                                    )
                                                    return sorted_results[:top_k]
```

### 6.4 FunnelCompressor 完整 Python 实现

```python
from __future__ import annotations
import logging
from datetime import datetime, timezone
from enum import Enum
from typing import Optional
from pydantic import BaseModel, Field
from openai import AsyncOpenAI

logger = logging.getLogger(__name__)


class FunnelLayer(str, Enum):
    """
    漏斗层级
    """

    RAW = "raw"
    # Layer 0: 原始召回
    DEDUP = "dedup"
    # Layer 1: 去重
    SCORED = "scored"
    # Layer 2: 评分排序
    EVIDENCE = "evidence"
    # Layer 3: 证据累积
    COMPRESSED = "compressed"  # Layer 4: LLM 压缩
    FINAL = "final"

    # Layer 5: 最终输出
    class FunnelConfig(BaseModel):
        """
        漏斗压缩配置
        """

        # 证据累积
        dedup_similarity_threshold: float = Field(default=0.85, ge=0.0, le=1.0)
        evidence_max_items: int = Field(default=30, ge=1)
        # Early Stop
        early_stop_confidence: float = Field(default=0.9, ge=0.0, le=1.0)
        early_stop_min_items: int = Field(default=3, ge=1)
        # LLM 压缩
        llm_model: str = Field(default="gpt-4o-mini")
        llm_temperature: float = Field(default=0.0, ge=0.0, le=2.0)
        llm_max_tokens: int = Field(default=2000, ge=100)
        compression_prompt_template: str = Field(
            default=""" 请将以下记忆证据压缩为结构化摘要。要求： 1. 保留关键事实、时间、人物、数量 2. 按主题分组，使用有序列表 3. 丢弃冗余和低相关内容 4. 输出控制在 {budget} tokens 以内
        ## 证据列表 {evidence} """
        )

        class EvidenceItem(BaseModel):
            """
            证据条目
            """

            content: str
            score: float
            source: str
            timestamp: Optional[datetime] = None
            memory_id: str = ""

            class FunnelCompressor:
                """
                五层漏斗压缩 — 将大量召回结果压缩为可注入的结构化摘要。
                漏斗层级:
                Layer 0 (RAW): 原始召回结果
                Layer 1 (DEDUP): 语义去重
                Layer 2 (SCORED): 加权评分排序
                Layer 3 (EVIDENCE): 证据累积 + Early Stop
                Layer 4 (COMPRESSED): LLM 压缩
                Layer 5 (FINAL): 最终输出
                """

                def __init__(
                    self,
                    llm_client: AsyncOpenAI,
                    config: Optional[FunnelConfig] = None,
                ) -> None:
                    """
                    初始化漏斗压缩器。
                    Args:
                    llm_client: OpenAI 异步客户端。
                    config: 压缩配置，默认使用默认值。
                    """
                    self._llm = llm_client
                    self._config = config or FunnelConfig()

                    async def compress(
                        self,
                        candidates: list["RetrievalResult"],
                        budget_tokens: int = 2000,
                    ) -> str:
                        """
                        主压缩入口 — 将召回结果通过五层漏斗压缩为结构化摘要。
                        Args:
                        candidates: 检索结果列表。
                        budget_tokens: 输出 token 预算。
                        Returns:
                        压缩后的结构化摘要文本。
                        """
                        if not candidates:
                            return ""
                            # Layer 0 → Layer 1: 去重
                            deduped = self._deduplicate(candidates)
                            # Layer 1 → Layer 2: 评分排序
                            scored = self._re_score(deduped)
                            # Layer 2 → Layer 3: 证据累积 + Early Stop
                            evidence = await self._evidence_accumulation(scored)
                            if not evidence:
                                return ""
                                # Early Stop 检查
                                if self._check_early_stop(evidence):
                                    logger.info(
                                        "Early Stop triggered, evidence count=%d", len(evidence)
                                    )
                                    return self._format_evidence(
                                        evidence[: self._config.early_stop_min_items]
                                    )
                                    # Layer 3 → Layer 4: LLM 压缩
                                    compressed = await self._llm_compress(evidence, budget_tokens)
                                    # Layer 5: 最终输出
                                    return compressed

                        def _deduplicate(
                            self,
                            candidates: list["RetrievalResult"],
                        ) -> list["RetrievalResult"]:
                            """
                            Layer 1: 语义去重 — 基于内容的简易文本去重。
                            使用编辑距离比率作为去重依据。在生产中可替换为
                            向量余弦相似度去重。
                            Args:
                            candidates: 原始候选列表。
                            Returns:
                            去重后的列表。
                            """
                            threshold = self._config.dedup_similarity_threshold
                            kept: list["RetrievalResult"] = []
                            seen_contents: list[str] = []
                            for c in candidates:
                                is_dup = False
                                for seen in seen_contents:
                                    sim = self._text_similarity(c.content, seen)
                                    if sim >= threshold:
                                        is_dup = True
                                        break
                                        if not is_dup:
                                            kept.append(c)
                                            seen_contents.append(c.content)
                                            return kept

                                            @staticmethod
                                            def _text_similarity(a: str, b: str) -> float:
                                                """
                                                计算两个文本的简易相似度（最长公共子序列比率）。
                                                """
                                                if not a or not b:
                                                    return 0.0
                                                    # 使用集合交集比率（快速近似）
                                                    set_a = set(a.lower().split())
                                                    set_b = set(b.lower().split())
                                                    if not set_a or not set_b:
                                                        return 0.0
                                                        intersection = set_a & set_b
                                                        union = set_a | set_b
                                                        return len(intersection) / len(union)

                                                def _re_score(
                                                    self,
                                                    candidates: list["RetrievalResult"],
                                                ) -> list["RetrievalResult"]:
                                                    """
                                                    Layer 2: 重新评分排序。
                                                    综合原始分数和时间新鲜度进行二次排序。
                                                    Args:
                                                    candidates: 去重后的候选列表。
                                                    Returns:
                                                    排序后的列表。
                                                    """
                                                    now = datetime.now(timezone.utc)
                                                    for c in candidates:
                                                        hours_age = max(
                                                            0.0,
                                                            (now - c.timestamp).total_seconds()
                                                            / 3600.0,
                                                        )
                                                        freshness = 0.99**hours_age
                                                        # 新鲜度衰减
                                                        c.score = c.score * (0.7 + 0.3 * freshness)
                                                        return sorted(
                                                            candidates,
                                                            key=lambda x: x.score,
                                                            reverse=True,
                                                        )

                                                    async def _evidence_accumulation(
                                                        self,
                                                        candidates: list["RetrievalResult"],
                                                    ) -> list[EvidenceItem]:
                                                        """
                                                        Layer 2-3: 证据累积 — 将候选转为证据条目，限制最大数量。
                                                        Args:
                                                        candidates: 排序后的候选列表。
                                                        Returns:
                                                        证据条目列表。
                                                        """
                                                        max_items = self._config.evidence_max_items
                                                        evidence = []
                                                        for c in candidates[:max_items]:
                                                            evidence.append(
                                                                EvidenceItem(
                                                                    content=c.content,
                                                                    score=c.score,
                                                                    source=c.source,
                                                                    timestamp=c.timestamp,
                                                                    memory_id=c.memory_id,
                                                                )
                                                            )
                                                            return evidence

                                                        def _check_early_stop(
                                                            self, evidence: list[EvidenceItem]
                                                        ) -> bool:
                                                            """
                                                            Early Stop 判定逻辑。
                                                            当满足以下条件之一时触发 Early Stop:
                                                            1. 证据条目数 < early_stop_min_items
                                                            2. Top-1 证据分数 > confidence 阈值 且 条目数 <= 2x min_items
                                                            Args:
                                                            evidence: 证据列表。
                                                            Returns:
                                                            是否触发 Early Stop。
                                                            """
                                                            cfg = self._config
                                                            if (
                                                                len(evidence)
                                                                <= cfg.early_stop_min_items
                                                            ):
                                                                return True
                                                                if (
                                                                    evidence[0].score
                                                                    >= cfg.early_stop_confidence
                                                                ):
                                                                    if (
                                                                        len(evidence)
                                                                        <= cfg.early_stop_min_items
                                                                        * 2
                                                                    ):
                                                                        return True
                                                                        return False

                                                                        @staticmethod
                                                                        def _format_evidence(
                                                                            evidence: list[
                                                                                EvidenceItem
                                                                            ],
                                                                        ) -> str:
                                                                            """
                                                                            将证据格式化为简洁文本（Early Stop 时使用）。
                                                                            """
                                                                            lines = []
                                                                            for i, e in enumerate(
                                                                                evidence, 1
                                                                            ):
                                                                                lines.append(
                                                                                    f"{i}. [score={e.score:.3f}] {e.content[:200]}"
                                                                                )
                                                                                return "\n".join(
                                                                                    lines
                                                                                )

                                                                            async def _llm_compress(
                                                                                self,
                                                                                evidence: list[
                                                                                    EvidenceItem
                                                                                ],
                                                                                budget_tokens: int,
                                                                            ) -> str:
                                                                                """
                                                                                Layer 4: LLM 压缩为结构化摘要。
                                                                                将证据列表送入 LLM，要求压缩到指定 token 预算内。
                                                                                Args:
                                                                                evidence: 证据列表。
                                                                                budget_tokens: token 预算。
                                                                                Returns:
                                                                                LLM 压缩后的摘要文本。
                                                                                """
                                                                                evidence_text = "\n".join(
                                                                                    f"- [{e.source}|{e.score:.2f}] {e.content[:300]}"
                                                                                    for e in evidence
                                                                                )
                                                                                prompt = self._config.compression_prompt_template.format(
                                                                                    budget=budget_tokens,
                                                                                    evidence=evidence_text,
                                                                                )
                                                                                try:
                                                                                    response = await self._llm.chat.completions.create(
                                                                                        model=self._config.llm_model,
                                                                                        messages=[
                                                                                            {
                                                                                                "role": "user",
                                                                                                "content": prompt,
                                                                                            }
                                                                                        ],
                                                                                        temperature=self._config.llm_temperature,
                                                                                        max_tokens=self._config.llm_max_tokens,
                                                                                    )
                                                                                    return (
                                                                                        response.choices[
                                                                                            0
                                                                                        ].message.content
                                                                                        or ""
                                                                                    )
                                                                                except (
                                                                                    Exception
                                                                                ) as e:
                                                                                    logger.error(
                                                                                        "LLM compress failed: %s, fallback to raw",
                                                                                        e,
                                                                                    )
                                                                                    return self._format_evidence(
                                                                                        evidence[
                                                                                            :10
                                                                                        ]
                                                                                    )
```

### 6.5 DigestManager 完整 Python 实现

> **⚠️ 配置以代码为准（ADMIN-P3c-3）**：本节代码片段为设计期示例（含 `AsyncDriver` 等），
> **不代表当前实现**。`DigestConfig` 的**唯一事实源**是
> `api/internal/config/memory_settings.py`（`settings.digest`）——其 `cache_ttl_seconds`
> 默认 **86400**（变更驱动重建 + 长 TTL 兜底）。本节示例里的 `300` 与曾在
> `internal/model/memory_models.py` 的第二份死副本同源，该死副本已于 ADMIN-P3c-3 删除（C2）。

> **输出格式与缓存版本（2026-10-28）**：Digest 对外文本是 **Markdown**（`# 用户记忆摘要` +
> `## 用户画像/已习得技能/长期主题/近期事件/待办任务` + `-` 列表），`/memory` 摘要页按 Markdown 渲染。
> 两条渲染路径统一：模板 `memory_digest_template` 直接是 Markdown 模板；LLM 精炼 prompt
> `memory_digest_refine_prompt` 明确要求 Markdown，且 `_render_digest` 用 `is_markdown_digest()`
> 校验 LLM 结果（缺 ATX 标题或含 `【】`/`== x ==` 即回退模板）。
> 缓存键由 `build_digest_cache_key()` 单一构造为 `memory:digest:v2:{owner_key}`，`v2` 是输出格式版本；
> 格式再升级只递增 `DIGEST_FORMAT_VERSION`，旧缓存自然 miss 重建，**不需要清空用户记忆**。
> 画像分组渲染（`DigestManager._render_explicit_profile` 与 `ProfileGraphService.get_profile_text`）
> 同为 `- **偏好**：…` 形式，不再产出 `【偏好】`。
> 过渡补丁：`ui/src/user/views/settings/MemoryView.vue` 的 `normalizeLegacyDigest` 会把旧格式
> （`【x】` / `== x ==`）保守转换为 Markdown 供展示，收编计划是旧缓存 TTL（≤1 天）全部过期后删除。

> **替代说明（v5.1）**：MemoryDigest（DigestManager）**只替代** `token_buffer_memory` 中的 `relevant_facts`（原 relevant_facts 500 tokens 部分），不接管整个对话缓冲。
>
> - **属于记忆系统（DigestManager 负责）**：用户画像 / 已习得技能 / 近期事件 / 待办任务的结构化摘要（≤ 2K tokens），由 Neo4j 重建 + Redis 缓存。
> - **不属于记忆系统（仍由对话管理负责）**：
>   - `recent_messages`（最近 20 条消息原文）— 由对话管理维护的滑动窗口。
>   - `distant_summary`（远期摘要 1000 tokens）— 由对话管理维护的会话级长程摘要。
> - **注入位置**：Digest 通过 `ResultSynthesizer` 注入 system prompt 的"记忆区段"，与 `recent_messages`、`distant_summary` 区段并列，互不覆盖。
> - **旧链路删除**：旧系统的 `token_buffer_memory.get_relevant_facts` → `recall_relevant_memories` → Weaviate `UserMemory` 检索链路**已删除**，替换为 `MemoryDigest` → Redis 缓存 → Neo4j 重建。

```python
from __future__ import annotations
import json
import logging
import time
from datetime import datetime, timezone
from typing import Optional
import redis.asyncio as aioredis
from pydantic import BaseModel, Field
from neo4j import AsyncDriver
from openai import AsyncOpenAI

logger = logging.getLogger(__name__)


# ── 配置 ──────────────────────────────────────────────────
class DigestConfig(BaseModel):
    """
    Digest 配置
    """

    # Redis 缓存
    cache_ttl_seconds: int = Field(default=300, ge=60, description="Digest 缓存过期时间")
    cache_key_prefix: str = Field(default="memory:digest:", description="Redis 键前缀")
    # 渲染控制
    max_tokens: int = Field(default=2000, ge=500, le=8000, description="Digest 最大 token 数")
    profile_max_items: int = Field(default=5, ge=1)
    skills_max_items: int = Field(default=10, ge=1)
    tasks_max_items: int = Field(default=5, ge=1)
    # LLM
    render_model: str = Field(default="gpt-4o-mini")
    render_temperature: float = Field(default=0.0)
    # ── Digest 模板 ────────────────────────────────────────────
    DIGEST_TEMPLATE = """
      ## 用户画像 {profile}  ## 已习得技能 {skills}  ## 近期事件 {events}  ## 待办任务 {tasks} """

    # ── 核心类 ──────────────────────────────────────────────────
    class DigestManager:
        """
        Memory Digest 管理器 — 维护固定大小的记忆摘要视图。
        Digest 是用户记忆系统的"快照摘要"，用于 System 1 快速路径。
        定期从 TKG、Skill Pool 和近期 Episode 重建。
        缓存策略:
        - Redis Key: {prefix}{user_id}
        - Value: JSON {"text": "...", "tokens": N, "updated_at": "..."}
        - TTL: 由配置决定（默认 5 分钟）
        """

        def __init__(
            self,
            redis: aioredis.Redis,
            neo4j: AsyncDriver,
            llm_client: AsyncOpenAI,
            config: Optional[DigestConfig] = None,
        ) -> None:
            """
            初始化 Digest 管理器。
            Args:
            redis: Redis 异步客户端。
            neo4j: Neo4j 异步驱动。
            llm_client: OpenAI 异步客户端。
            config: Digest 配置。
            """
            self._redis = redis
            self._neo4j = neo4j
            self._llm = llm_client
            self._config = config or DigestConfig()

            async def get_digest(self, user_id: str) -> str:
                """
                获取当前 Digest，缓存未过期则直接返回。
                Args:
                user_id: 用户 ID。
                Returns:
                Digest 文本。缓存未命中时返回空字符串。
                """
                cache_key = f"{self._config.cache_key_prefix}{user_id}"
                cached = await self._redis.get(cache_key)
                if cached:
                    data = json.loads(cached)
                    logger.debug("Digest cache hit for user %s", user_id)
                    return data.get("text", "")
                    # 缓存未命中，触发异步重建
                    logger.debug("Digest cache miss for user %s, rebuilding", user_id)
                    try:
                        digest = await self.update_digest(user_id)
                        return digest
                    except Exception as e:
                        logger.error("Digest rebuild failed for user %s: %s", user_id, e)
                        return ""

                async def update_digest(self, user_id: str) -> str:
                    """
                    重建 Digest：从 TKG + Skill Pool + 近期 Episode 生成。
                    步骤:
                    1. 从 Neo4j 获取用户画像节点
                    2. 从 Neo4j 获取 Skill Pool（已涌现技能）
                    3. 从 Neo4j 获取近期 Episode（按时间排序）
                    4. 从 Neo4j 获取待办任务
                    5. 渲染 Digest 模板
                    6. 计算并检查 token 数
                    7. 写入 Redis 缓存
                    Args:
                    user_id: 用户 ID。
                    Returns:
                    渲染后的 Digest 文本。
                    """
                    # 1. 用户画像
                    profile = await self._fetch_profile(user_id)
                    # 2. 技能
                    skills = await self._fetch_skills(user_id)
                    # 3. 近期事件（2026-10-19 起不再注入 Episode 摘要，改为一句日记指引）
                    events = "（近期活动按时间记录在日记中；需要回顾时直接问「我今天/最近做了什么」）"
                    # 4. 待办
                    tasks = await self._fetch_tasks(user_id)
                    # 5. 渲染
                    digest_text = await self._render_digest(profile, skills, events, tasks)
                    # 6. Token 计数
                    token_count = await self._count_tokens(digest_text)
                    if token_count > self._config.max_tokens:
                        digest_text = await self._truncate_digest(
                            digest_text, self._config.max_tokens
                        )
                        # 7. 缓存
                        cache_key = f"{self._config.cache_key_prefix}{user_id}"
                        cache_value = json.dumps(
                            {
                                "text": digest_text,
                                "tokens": token_count,
                                "updated_at": datetime.now(timezone.utc).isoformat(),
                            }
                        )
                        await self._redis.set(
                            cache_key, cache_value, ex=self._config.cache_ttl_seconds
                        )
                        logger.info("Digest updated for user %s: %d tokens", user_id, token_count)
                        return digest_text

                    async def _fetch_profile(self, user_id: str) -> str:
                        """
                        从 Neo4j 获取用户画像摘要。
                        """
                        cypher = """
                        MATCH (u:User {id: $user_id})
                        OPTIONAL MATCH (u)-[:HAS_TRAIT]->(t:Trait)
                        OPTIONAL MATCH (u)-[:HAS_PREFERENCE]->(p:Preference)
                        RETURN u.name AS name,                collect(DISTINCT t.name) AS traits,                collect(DISTINCT p.name) AS preferences
                        LIMIT 1         """
                        async with self._neo4j.session() as session:
                            result = await session.run(cypher, user_id=user_id)
                            records = await result.data()
                            if not records:
                                return "暂无用户画像数据"
                                r = records[0]
                                traits_str = ", ".join(
                                    r["traits"][: self._config.profile_max_items]
                                )
                                prefs_str = ", ".join(
                                    r["preferences"][: self._config.profile_max_items]
                                )
                                return f"姓名: {r['name']}, 特质: {traits_str}, 偏好: {prefs_str}"

                        async def _fetch_skills(self, user_id: str) -> str:
                            """
                            从 Neo4j 获取用户的 Skill Pool。
                            """
                            cypher = """
                            MATCH (s:Skill)-[:BELONGS_TO]->(u:User {id: $user_id})
                            WHERE s.status = 'active'
                            RETURN s.name AS name, s.maturity AS maturity,                s.use_count AS use_count
                            ORDER BY s.maturity DESC
                            LIMIT $limit
                            """
                            async with self._neo4j.session() as session:
                                result = await session.run(
                                    cypher, user_id=user_id, limit=self._config.skills_max_items
                                )
                                records = await result.data()
                                if not records:
                                    return "暂无已习得技能"
                                    lines = []
                                    for r in records:
                                        lines.append(
                                            f"- {r['name']} (成熟度: {r['maturity']:.1f}, "
                                            f"使用: {r['use_count']}次)"
                                        )
                                        return "\n".join(lines)

                                async def _fetch_tasks(self, user_id: str) -> str:
                                    """
                                    从 Neo4j 获取待办任务。
                                    """
                                    cypher = """
                                    MATCH (t:Task)-[:ASSIGNED_TO]->(u:User {id: $user_id})
                                    WHERE t.status = 'pending'
                                    RETURN t.content AS content, t.due_date AS due
                                    ORDER BY t.due_date ASC NULLS LAST
                                    LIMIT $limit
                                    """
                                    async with self._neo4j.session() as session:
                                        result = await session.run(
                                            cypher,
                                            user_id=user_id,
                                            limit=self._config.tasks_max_items,
                                        )
                                        records = await result.data()
                                        if not records:
                                            return "暂无待办任务"
                                            lines = []
                                            for r in records:
                                                due_str = (
                                                    r["due"].strftime("%m-%d")
                                                    if r["due"]
                                                    else "无截止"
                                                )
                                                lines.append(
                                                    f"- {r['content'][:80]} (截止: {due_str})"
                                                )
                                                return "\n".join(lines)

                                    async def _render_digest(
                                        self,
                                        profile: str,
                                        skills: str,
                                        events: str,
                                        tasks: str,
                                    ) -> str:
                                        """
                                        渲染 Digest 文本，控制在 2K tokens 内。
                                        Args:
                                        profile: 用户画像文本。
                                        skills: 技能列表文本。
                                        events: 近期事件文本。
                                        tasks: 待办任务文本。
                                        Returns:
                                        渲染后的 Digest 文本。
                                        """
                                        text = DIGEST_TEMPLATE.format(
                                            profile=profile,
                                            skills=skills,
                                            events=events,
                                            tasks=tasks,
                                        )
                                        return text

                                        async def _count_tokens(self, text: str) -> int:
                                            """
                                            计算文本的 token 数量。
                                            使用简易估算: 1 token ≈ 1.5 个中文字符 / 4 个英文字符。
                                            生产中应使用 tiktoken。
                                            Args:
                                            text: 待计数的文本。
                                            Returns:
                                            估算的 token 数。
                                            """
                                            try:
                                                import tiktoken

                                                enc = tiktoken.encoding_for_model(
                                                    self._config.render_model
                                                )
                                                return len(enc.encode(text))
                                            except ImportError:
                                                # 回退: 简易估算
                                                cn_chars = sum(
                                                    1 for c in text if "\u4e00" <= c <= "\u9fff"
                                                )
                                                en_chars = len(text) - cn_chars
                                                return int(cn_chars / 1.5 + en_chars / 4.0)

                                            async def _truncate_digest(
                                                self, text: str, max_tokens: int
                                            ) -> str:
                                                """
                                                截断 Digest 以满足 token 预算。
                                                逐段截断，优先保留画像和技能。
                                                Args:
                                                text: 原始 Digest 文本。
                                                max_tokens: 最大 token 数。
                                                Returns:
                                                截断后的文本。
                                                """
                                                sections = text.split("\n## ")
                                                result_parts = []
                                                current_tokens = 0
                                                for section in sections:
                                                    section_tokens = await self._count_tokens(
                                                        section
                                                    )
                                                    if (
                                                        current_tokens + section_tokens
                                                        <= max_tokens
                                                    ):
                                                        result_parts.append(section)
                                                        current_tokens += section_tokens
                                                    else:
                                                        break
                                                        return "\n## ".join(result_parts)
```

### 6.6 admin / Agent 记忆读入口（ADMIN-P4 已落地）

用户侧召回由 `MemoryRetriever` 等负责；管理页需要的是「这个主体记得什么」的**只读视图**，
与召回链路分离：`api/internal/service/memory/admin_memory_read.py` 的 `AdminMemoryReadService`。

| 方法 | 返回 | 说明 |
| --- | --- | --- |
| `memory_stats(admin_user_id, agent_id=None)` | `{total_nodes, episodes, diaries, skills, recent_memories}` | Neo4j 按主体谓词计数 + 抽样最近 5 条 Episode（`ORDER BY n.updated_at DESC`）。`total_nodes` **不含** `:Diary`；日记单独以 `diaries` 返回 |
| `list_memories(admin_user_id, agent_id=None, page, page_size, memory_type="episode")` | `{items: [{id, title, content, updated_at}], total}` | `memory_type` 控制标签：`episode`（默认长期）/ `diary`（今天干了什么）/ `all`（两者）；未知值回落 `episode`。`title` 取节点 `summary` |

**双维度（2026-10-20）**：长期记忆与日记在管理页分开查看——长期列表默认只看
`:Episode`，日记切到 `type=diary` 看 `:Diary`（含 `day` 属性、30 天留存）。
前端在 `ui/src/admin/views/agents/ChatView.vue` 的记忆面板提供单选切换，
统计卡四格为「记忆节点 / 事件片段 / 日记 / 技能」。

**主体与谓词**：一律走 `MemoryOwnerKey.for_admin(admin_user_id, agent_id=...)`——
admin 没有 account，绝不能伪造 `for_user`。归属谓词由
`neo4j_filter_condition("n")` 产出、参数由 `neo4j_props()` 绑定（与写入侧同源）。

**只读 + fail-open**：驱动获取失败或任一查询抛异常，一律返回**零值空结构**
（页面显示空态），绝不让管理页因记忆引擎故障而 500；本服务**不提供任何写能力**。

**HTTP 入口**（`admin_routes_7.py`，`agent_pool:read`，先经 `get_agent` 归属校验）：

- `GET /admin/agents/<agent_id>/memory/stats`
- `GET /admin/agents/<agent_id>/memory/list?page=&page_size=&type=episode|diary|all`

真库实测（2026-10-20）：某 admin+agent 主体 `list_memories(type=episode)=0 /
type=diary=3 / type=all=3`，`memory_stats` 返回 `total_nodes=6（不含日记）/
episodes=0 / diaries=3`；`POST /admin/memory/gdpr-delete` 按主体清除后归零。
契约见 [docs/api/admin-agents-api.md §9](../../api/admin-agents-api.md)。

---

### 6.7 召回文本时间锚点与自我指涉来源追溯（2026-11-24）

**问题**（I-001）：记忆原文含「后天上午十点」这类相对时间，召回文本却不带
「哪一天记录的」；模型无法换算，且用户追问「你从哪看到的」时只拿到画像
Digest（不含日程/任务），于是把真实存在的定时任务当幻觉否认。

**a) 每条召回记忆带记录日期**

- `MemoryRetriever._assemble_text` 为每条结果加前缀
  `（记录于 YYYY-MM-DD）`（业务时区；cold 命中保留「（较早记忆）」）。
- 时间来源不可信的通道不伪造锚点：词面倒排（lexical）拿不到 `created_at`，
  构造结果时标 `metadata["timestamp_estimated"]=True`，展示侧跳过锚点。
- `_coerce_datetime` 补 `neo4j.time.DateTime.to_native()`：此前驱动返回的
  时间对象被当成「无时间」回退成 now，「记录于」会全部显示为当天。
- `DigestManager` 的条目渲染同样带锚点：显式画像分组
  （`_render_explicit_profile`）、相处方式/近况（`_fetch_relationship`）、
  图任务（`_fetch_tasks`）均在条目末尾追加 `（记录于 YYYY-MM-DD）`。
  **2026-12-18 起 `_fetch_tasks` 不再直查 PG `work_item`**：活跃工作项统一由
  `TurnContextSourceService` 的 `work_items` source 装配（admin `turn_context` 开关/预算控制），
  避免 Digest 形成绕过开关的第二套注入路径（真实模型 A/B 实测发现并修复）。

**b) 自我指涉查询追加「可核对的真实记录」**

`MemoryRecallPolicy` 判出 `plan.self_reference=True` 时，
`user_memory_recall._with_source_trace` 在召回结果后追加
`api/internal/service/memory/recall_source_trace.py` 的
`build_source_trace(owner_key, topic_terms=...)`：

| 数据 | 查询条件 | 条数 |
|---|---|---|
| 未完成定时任务 | `owner_type='user'` + `enabled` + `status='active'` + `next_run_at IS NOT NULL`，按 `next_run_at` 升序 | 最多 3 |
| 近 3 天日记 | `user_memory.memory_type='diary'` + `status='active'` + `created_at >= now-3d` | 补足到总上限 5 |

- 段落标题固定为「以下是可核对的真实记录（系统数据，非模型推断）：」，
  条目带绝对执行时间与记录日期；
- 有 `topic_terms` 时优先只保留与查询主题相关的记录（一条都不相关则回退
  最近记录，保证「你从哪看到的」这类无主题追问仍有来源可查）；重复行去重；
- 敏感内容先经 `text_redaction.redact_sensitive_text` 脱敏，再按
  `sensitivity.classify` 判定，机密条目不注入；
- 两段查询各自 try/except + 日志，任一失败只少一段，绝不影响主召回；
- 接线点覆盖三条出口：`digest_partial_outcome`（超时兜底）、
  `_profile_only_outcome`（profile 档）、完整检索结果（full 档），
  统一经 `start_user_memory_recall` / `recall_user_memory_for_chat` 生效。

---

## 图可视化与用户记忆管理

用户通过图数据库可视化界面管理自己的记忆，无需逐条确认。这是新系统利用图数据库天然优势提供的能力，旧系统的扁平列表无法实现。

### 三层交互设计

```
第一层：聚类视图（默认入口）
  - 按 memory_type 聚类显示 6 个大区块：画像 / 偏好 / 关系 / 事件 / 项目 / 密钥
  - 每个区块显示节点数量 + 最近更新时间
  - 用户点击某个区块进入第二层

第二层：子图视图
  - 展开某个聚类内的记忆节点和关联边
  - 节点按 HebbianDecay 权重排列——高权重大，低权重小
  - 节点颜色按 Tier 分层：HOT(红) / WARM(橙) / COLD(灰)
  - 用户可以拖拽、缩放、点击节点查看详情

第三层：节点详情
  - 点击节点弹出详情面板：
    记忆内容 / 类型 / 置信度 / 来源对话 / 创建时间 / 最后访问时间
    关联节点列表 / 关联强度
    操作按钮：编辑 / 删除 / 降低权重 / 标记为"不再重要"
```

### 节点操作策略

| 操作 | 行为 | 图上效果 |
|---|---|---|
| 删除（软删除） | 先入平台回收站快照（`recycle_bin`，默认 30 天；入站失败整体失败）→ Neo4j `is_active=false` + `deleted_at` → `user_memory` 投影行**保留**、置 `status='deleted'`（向量保留）→ Redis 清缓存 → 重同步派生画像 | 节点从图谱/检索中消失（图谱接口按 `is_active = true` 过滤），回收站内可恢复 |
| 彻底删除 | Neo4j `DETACH DELETE`（带主体谓词）+ 删除 `user_memory` 行 + 清理回收站 pending 条目（同样触发派生画像重同步） | 节点和关联边从图中消失，不可恢复 |
| 降低权重 | 手动触发 HebbianDecay 强制降级 | 节点缩小，颜色变灰 |
| 编辑内容 | 创建新节点（UUID，复制业务属性）+ 旧节点 `is_active=false` / `t_invalidated_at=now` / `status='superseded'`；重建 pgvector 投影 | 旧节点变灰，新节点出现，有"更新自"虚线 |

软删除的记忆 30 天后自动彻底清理。

> **读取侧 `is_active` 覆盖（2026-10-12 修复）**：软删必须让记忆在所有读取路径消失，否则「删了还在」。
> 现已覆盖：召回四通道（TKG / pgvector / 图扩展 / Community，`is_active <> false`）、图谱接口
> （`is_active = true`）、Digest 的近期事件 / 待办任务 / 实体画像 / 显式陈述四段查询、画像节点渲染
> （`get_profile_text`）。历史缺口：Digest 的这几段只按 `storage_tier`/`type` 过滤，实测软删 113 条情景后
> 摘要仍渲染出已删内容。
>
> **派生画像不得比来源活得久**：Trait/Preference 由显式陈述 Episode 派生，删除记忆时
> `MemoryGovernor` 会重同步画像；`sync_from_explicit_episodes` 同时把「sources 非空且无一来源仍活跃」
> 的陈旧画像节点标记 `is_active=false`（保守口径：无 sources 的历史节点不动）。
>
> **写入侧 `is_active` 必须显式写**：系统写入路径（Episode/Entity）与 `profile_graph` 都带
> `is_active: true`；`write_agent_curated`（Agent「记住」路径）此前漏写 → 用户显式记住的记忆
> 在图谱里不可见（图谱接口按 `= true` 过滤，NULL 不命中）。

### 性能保障

- 聚类视图最多渲染 6 个区块，无性能问题
- 子图视图限制单次渲染 ≤ 200 节点，超出时按权重截断并提示"显示前 200 条记忆"
- 搜索栏支持按类型、时间范围、关键词筛选
- 图渲染使用前端力导向布局（d3-force 或 vis-network），节点数 > 200 时启用 LOD（Level of Detail）降级

---

## 降级策略

新系统引入 Neo4j、PostgreSQL pgvector、Celery、Redis 四个依赖。每个依赖挂掉时的降级行为：

| 依赖故障 | 写入影响 | 检索影响 | 可视化影响 | 其他影响 |
|---|---|---|---|---|
| Neo4j 挂了 | 记忆事件暂存 Redis 队列，恢复后回放 | 跳过 TKG 图遍历，仅走 pgvector 向量检索 | 显示"记忆图谱暂时不可用"，回退扁平列表 | 巩固任务跳过 |
| PostgreSQL 向量检索不可用（pgvector） | 只写 Neo4j TKG，不写向量 | 跳过向量检索，仅走 TKG 图遍历（Graph-only 模式） | 可用（基于 Neo4j） | Digest 从 Neo4j 直接构建 |
| Celery 没跑 | 读写正常 | 读写正常 | 可用 | 巩固不触发（记忆不整理）；Digest 从 Neo4j 重建（不靠定时刷新） |
| Redis 挂了 | 读写正常（设置回退默认值） | Digest 每次从 Neo4j 重建（延迟增加） | 可用 | Celery broker 失效，巩固暂停 |

### 极端情况：全部新依赖不可用

当 Neo4j + PostgreSQL pgvector + Celery 全部不可用时（如冷启动未配置），记忆功能完全不可用，但**对话功能正常**——对话只是没有记忆注入，不会崩溃。系统启动时检查 Neo4j 连接，不可用则标记 `memory_engine_enabled=False`，跳过所有记忆相关逻辑。

---

## 旧系统替代说明

本存储与检索路径完全替代以下旧系统组件：

| 旧组件 | 替代物 | 说明 |
|---|---|---|
| recall_relevant_memories (UserMemoryService) | MemoryRetriever | 从 pgvector 单路向量检索升级为 TKG 图遍历 + pgvector 向量混合检索 |
| token_buffer_memory.get_relevant_facts | MemoryDigest | 从实时检索 500 tokens 升级为预计算 ~2K tokens 结构化摘要 |
| token_buffer_memory (recent_messages) | 保留（对话管理职责） | 不属于记忆系统，仍由对话管理负责 |
| token_buffer_memory (distant_summary) | 保留（对话管理职责） | 不属于记忆系统，仍由对话管理负责 |
| MemoryVectorService (旧 pgvector) | PostgreSQL pgvector 向量存储 | 记忆向量迁移到 user_memory.embedding 列 |
| user_memory_retrieval_tool | 内部切换到 MemoryRetriever | LangChain 工具接口不变，内部实现替换 |
| MemoryConfirmationCard.vue | 图可视化界面 | 从逐条确认卡片升级为全局图管理 |

---

## Neo4j schema 的真实生效点

> **约束与索引由 `api/internal/extension/neo4j_extension.py::_ensure_constraints_and_indexes`
> 在应用启动时幂等创建**（含 Task 2b 新增的 admin 侧 2 条唯一约束 `entity_name_admin_unique` /
> `community_key_admin_unique` 与 4 个 `*_admin_user_id_idx` 索引）。
> 当前 extension 实际创建 **4 条约束 + 5 个索引**（含 1 个全文索引）。
> `api/internal/migration/neo4j_init.cypher` **当前全仓零引用（死文件）**，且其清单与 extension
> 实际创建的**不一致**（它声明了 **6 条约束 + 16 个索引**）。
> **新增约束必须加到 extension**；该 `.cypher` 的处置（对齐或删除）列入 P3c。

---

## ADMIN-P3b 已知缺口（主体身份切分未闭合项）

以下均**不影响用户端**（用户主体下与改造前等价），且因 **admin 写路径尚未接线**而未在生产触发；
待 P3c 接入 admin / Agent 记忆读写时须逐项收敛。
（例外：**缺口二、三、九、十六已修复**，保留编号以维持与既有引用的对应关系。）

> **修复进度（2026-09-20）**：ADMIN-P3c-1 修复缺口二；ADMIN-P3c-2 修复缺口九、十六；
> **ADMIN-P3c-3 修复缺口五、七、十一、十二，并登记 C2（`DigestConfig` 死副本，已删除）**；
> **ADMIN-P3c-4 修复缺口一、四、六、八、十三、十四（a/b/c），C4 冷存储接线**。
> 剩余开放：缺口十（Redis 键约定，docstring 已固化）、十五（`EntityResolver` 接线，待产品决策）。

### 缺口一（已修复，2026-09-20，ADMIN-P3c-4）：图扩展与节点详情无主体谓词

`SpreadActivation.activate(start_ids, top_k)` 与 `MemoryRetriever._get_node_data`
**只按 `node_id` 匹配，不带主体谓词**。当前因节点 id 全局唯一且起点来自已过滤的召回结果，
实际风险低；但引入 admin / Agent 主体后，若扩展路径跨到其它主体节点，会形成**跨主体泄漏**。

**修复**：`activate` / `_cypher_multi_hop` / `_fallback_iterative` / `_query_neighbors` 增加可选
`owner_key` 参数（缺省空串 = 无谓词，历史行为等价）；非空时起点与扩展节点均按
`MemoryOwnerKey.neo4j_filter_condition` 约束。`retriever._get_node_data(node_id, owner_key="")`
同款主体谓词；`_graph_spread` 从 `_system2_deep_search`（已有 owner_key）透传。

### 缺口二（已修复，2026-09-19，ADMIN-P3c-1）：PG 侧 `owner_account_id` NOT NULL 阻塞 admin 记忆落库

`user_memory.owner_account_id` 与向量分表 `user_memory_embedding_{dim}.owner_account_id` 原为
**NOT NULL**；admin 主体该列为 NULL，`LedgerWriter._upsert_vector` 因此在 account 为空时主动
return None 跳过写入，形成「图节点已建、投影行缺失」的键值互补破坏。

**修复**：迁移 `z3c4d5e6f7a8`（`down_revision=y2b3c4d5e6f8`）把主表与全部分表（动态表名走
`information_schema` 扫描）的 `owner_account_id` 改为可空，并以 `ck_<table>_owner_subject`
把约束语义升级为「按主体类型非空」：

    owner_type='user'  ⇒ owner_account_id      IS NOT NULL
    owner_type='admin' ⇒ owner_admin_user_id   IS NOT NULL

新建维度分表由 `EmbeddingTableRouter.ensure_tables_for_dimension()` 的 DDL 直接带同款 CHECK
（与迁移同名同语义，避免新维度重复踩坑）。`_upsert_vector` 的跳过条件随之从「account 为空」
改为「**主体无法解析**」；`UserMemory.owner_account_id` 模型侧同步改 `nullable=True`。

真库实测：迁移在 api 容器内 `upgrade head` 成功；主表 + 两张分表（1024/1536）均落 CHECK；
admin 主体行（`owner_account_id=NULL`）可成功插入，非法 user 行（缺 account）被拒。

### 缺口三（已修复，2026-09）：Neo4j 唯一约束对「管理员级」节点失效

Neo4j 多属性唯一约束**要求约束内所有属性都存在**才施加。修复前 admin 侧约束
`(name, admin_user_id, agent_id)` 对「管理员级」（admin 无 agent、不写 `agent_id`）**整条豁免**——
实测同名同 admin 的无 agent 节点可重复创建成功；带 agent 的三元节点则正确报 `22N79`。

**修复**（哨兵值方案）：给 admin 节点**始终**写 `agent_id` 属性——Agent 级写真实 UUID，
管理员级写 `NEO4J_ADMIN_LEVEL_AGENT_SENTINEL = "__admin_level__"`（定义于
`api/internal/entity/memory_owner_entity.py`，由 `MemoryOwnerKey.neo4j_props()` 统一产出）。
属性恒存在 ⇒ 约束对两级同时生效，且「管理员级」与「Agent 级」仍互斥（哨兵 != 任何 UUID 字面量）。
读侧 `neo4j_filter_condition()` 两级均用 `agent_id = $agent_id`（管理员级绑定哨兵）。

约定随之从「**属性缺失**即管理员级」改为「**`agent_id` 等于哨兵**即管理员级」：**判断管理员级须比对哨兵，
不得再用 `IS NULL`**。修复上线时点上 admin 节点数为 0（零迁移窗口），故无存量数据受影响；
真库实测确认同名同 admin 的管理员级节点现报 `22N79`。

### 缺口四（已修复，2026-09-20，ADMIN-P3c-4）：`DigestManager._fetch_profile` 委派未主体化

`DigestManager._fetch_profile` 把 `owner_key` 原样递给
`ProfileGraphService.get_profile_text/sync_from_explicit_episodes`，而该服务 Cypher 为
`MATCH (e:Episode {user_id: $user_id})`——把 owner_key 当**属性值**用。用户态等价；
admin 主体下查不到，会回退到已正确主体化的 `_fetch_explicit_memories`。

**修复**（`profile_graph.py` 全方法主体化）：`ensure_user` / `sync_from_explicit_episodes` /
`get_profile_text` / `mark_user_inactive` / `_upsert_cypher` / `_upsert_params` 改走
`MemoryOwnerKey`——用户态 `parse(裸uuid)` 产物 == 历史 `user_id` 字面量（逐字节等价），
admin 态写 `admin_user_id` + `agent_id` 属性（画像节点与写侧同源）。

### 缺口五（已修复，2026-09-19，ADMIN-P3c-3）：`Skill` 节点的 `MERGE` 键不含归属

`SkillEmergence._persist_skill` 用 `MERGE (s:Skill {id: $skill_id})`，而 `skill_id = f"skill_{md5(name)[:12]}"`
——**不同主体的同名技能算出同一 skill_id**。实测：先写 `{user_id: u1}` 再写 `{admin_user_id: a1}`，
同一 `id` 节点会变成**同时带两个归属属性**的混装节点（违反属性分离；Task 8 的
`test_neo4j_no_mixed_owner_nodes` 会报出）。纯用户态下与改造前一致，**非本次引入**。

**修复**：`MERGE` 键并入主体属性——按主体动态拼 `owner_pattern`，与 `id` 一同参与匹配：

    owner_pattern = ", ".join(f"{name}: ${name}" for name in owner.neo4j_props())
    MERGE (s:Skill {{id: $skill_id, {owner_pattern}}}) ... SET s += $owner_props

绑定字典在原有参数上追加 `owner.neo4j_props()`。用户主体产物与历史逐字节等价（属性仍是 `user_id`），
admin 主体因 `agent_id` 恒写哨兵而两级键不同。真图实测：同名同 `id` 但归属不同的两条写入现产出
**2 个独立节点**（修复前为 1 个混装节点），探针残留 leftover=0。

### 缺口六（已修复，2026-09-20，ADMIN-P3c-4）：`CommunityInductionEngine._collect_eligible` 的 `$cutoff` 未绑定

`cypher_groups` 引用 `$cutoff` 但绑定字典只给归属参数。实测真实 Neo4j 报
`Neo.ClientError.Statement.ParameterMissing`，异常被吞 → `groups = []` → **Entity 聚合候选恒为空**。
改造前既有；P3c-3 刻意未修（补绑定会把候选从「恒空」变为「有值」，改变用户态行为）。

**修复**：Entity 分支绑定补上 `cutoff`（与 SemanticMemory 分支一致）：
`session.run(cypher_groups, {"cutoff": cutoff.isoformat(), **owner.neo4j_props()})`。
**行为变更（已披露）**：Entity 聚合候选从恒空恢复为有值——这是修复 bug（原设计意图），
用户态与 admin 态均生效。真图实测同一查询现产出 **5 个 entity_group 候选**（修复前恒空）。

### 缺口七（已修复，2026-09-19，ADMIN-P3c-3）：`SkillEmergence._node_to_skill` 只读 `user_id`

admin 主体节点的归属属性是 `admin_user_id`，该处取到空串 → `_persist_skill` 内
`MemoryOwnerKey.parse("")` 抛错被吞 → admin 下 `curate_skills` 的「读→改→写」回路**写不回**
（`scanned` 仍自增，属静默假成功）。

**修复**：`_node_to_skill` 改走 `MemoryOwnerKey.from_neo4j_props(node)`（与写侧 `neo4j_props()`
互逆的访问器），按主体属性还原出 `owner.to_key()` 作为 `Skill.user_id`；无任何归属属性的节点
抛 `MemoryOwnerKeyError`，被本方法 `except` 捕获 → 返回 `None`。`curate_skills` 的
`scanned += 1` **位于 `None` 检查之后**，故无归属节点既不被处理、也不计入 `scanned`
——不再是「静默假成功」。用户主体产物与历史逐字节等价。

### 缺口八（已修复，2026-09-20，ADMIN-P3c-4 → ADMIN-P4 补入口）：`gdpr_delete` 无调用方 + 用户注销路径不清 Redis

`MemoryGovernor.gdpr_delete`（含 `_clear_all_user_cache`）**当时无生产调用方**（ADMIN-P4 起
由管理端路由直接调用，见下「补入口」）；用户注销路径
`AdminCustomerUserService._cleanup_user_runtime_data` 做 PG + Neo4j 清理但**完全不碰 Redis**，
故注销后 `memory:digest:` / `skill:*` / `nudge:*` 等键只能靠 TTL 兜底存活（digest 最久 86400s）。

**修复（P3c-4；2026-09-30 迁移时点）**：清理动作现统一收敛到**账号到期销毁阶段**——
用户删除改为「进入回收站 + 锁定（`status='recycled'`），不清任何数据」（见 `docs/prd/modules/05-security-risk-decisions.md` §21.1），
留存期（人工手动删默认 7 天）到期后由 `purge_account`（`api/internal/service/recycle_bin_handlers.py`）
一次性清理 PG `user_memory`、Neo4j 图节点（含独占 Skill 与画像节点）与 Redis 主体键
（`MemoryGovernor._clear_all_user_cache(str(account_id))`，用户态 owner_key=裸 UUID，与历史键逐字节一致）。
原 `AdminCustomerUserService._cleanup_user_runtime_data` 已随该改造删除；注销入口
`AdminCustomerUserService.delete_customer_user` 现只做「锁定 + 入回收站」，不做任何数据清理。

**补入口（ADMIN-P4，2026-09-20）**：`POST /admin/memory/gdpr-delete`（`admin_routes_7.py`，
`agent_pool:manage`）——路由收主体分解字段（`subject_type` / `subject_id` / `agent_id`），
服务端构造 `MemoryOwnerKey` 后交 `MemoryGovernor.gdpr_delete` 执行，返回
`{owner_key, stats}`。真库实测：`subject_type=agent` 删除 admin+agent 主体 Episode 节点
返回 `neo4j_nodes:1`，随后记忆读 API stats 归零。契约见
[docs/api/admin-agents-api.md §9](../../api/admin-agents-api.md)。

### 缺口九（已修复，2026-09-19，ADMIN-P3c-2）：`_verify_owner` / `edit_memory` / `gdpr_delete` 的 Neo4j 侧仅支持用户主体

三处原固定用属性 `user_id`；admin 主体下 fail-closed（返回 False / 0，不会误删）但功能不可用。

**修复**：统一改走 `MemoryOwnerKey` 访问器（与写入侧同源，P3b 属性级分离）：

- `_verify_owner` 用 `neo4j_filter_condition("n")` 产谓词 + `neo4j_props()` 绑定；
  主体键非法时仍 fail-closed（不查库直接 `False`）。
- `gdpr_delete` 的 Neo4j 起点由 `MATCH (u:User {id: $owner_key})` 改为按主体谓词
  匹配归属节点——用户态与 admin / Agent 主体均被覆盖（管理员级 `agent_id` 为哨兵，
  由 `neo4j_props()` 统一产出）。

### 缺口十：主体键的 Redis 键必须以 `:` 与前后缀分隔（约定）

`_clear_all_user_cache` 用 `*:{owner_key}` 与 `*:{owner_key}:*` 两个精确模式。
**新增含主体键的 Redis 键时必须确保以 `:` 分隔**，否则不会被 GDPR 清理命中（与 C3 同类失效）。
把主体混入哈希的键（如 `schedule_suggestion:{md5}`）天然无法被通配命中。
该约定已于 ADMIN-P3c-3 写入 `_clear_all_user_cache` 的 docstring（含「混入哈希的键需各自实现清理」）。

### 缺口十一（已修复，2026-09-19，ADMIN-P3c-3）：`gdpr_delete` 的 `stats["redis_keys"]` 重复计数

`_clear_all_user_cache` 的 `len(keys)` 会把同时命中「精确 digest 键」与 `*:{owner_key}` 通配的键计两次。
`delete(*keys)` 幂等，**不影响清理正确性**，仅统计偏大；该路径当前不可达。

**修复**：收集完三个模式命中的键后按序去重——`keys = list(dict.fromkeys(keys))`，再 `delete` 并返回
`len(keys)`，`stats["redis_keys"]` 不再重复计数。

### 缺口十二（已修复，2026-09-19，ADMIN-P3c-3）：`skill:stats:{owner}` 无 TTL，未命中残留可累积

`SkillEmergence.bump_use` 写 `skill:stats:{owner}` 未设过期。C1 修复后 flush 改为**按 skill_id 粒度清理**，
未命中的技能统计（节点已删 / legacy 未回填）会**永久滞留**。建议补 TTL 或做超期清理。

**修复**：`bump_use` 在写入后补兜底 TTL——`pipe.expire(key, self._config.skill_stats_ttl_seconds)`，
新增配置项 `SkillConfig.skill_stats_ttl_seconds` 默认 **90 天**（`90 * 86400`）。正常路径仍由
`curate_skills` 的 `_clear_skill_stats` 主动清理，TTL 只兜底异常残留。

### 不适用（P3c 待办，非缺陷）

admin / Agent 记忆的**读写调用方**接入（`AdminAgentPrincipal` → `MemoryOwnerKey.for_admin(...)`，
含 `LedgerWriter` 写侧与召回读侧）、C2（`DigestConfig` 配置双源）、C4（冷存储 `list_user_archives()`
空实现）——均属 P3c 实施范围。

> **已落地（ADMIN-P3c-2 / P3c-3 / P3c-4）**：admin 读写调用方接入已完成（P3c-2，见 `execution-roadmap.md`）；
> **C2**：`internal/model/memory_models.py` 中的第二份 `DigestConfig` 死副本**已于 P3c-3 删除**，
> 配置唯一事实源为 `api/internal/config/memory_settings.py`（`settings.digest`，
> `cache_ttl_seconds` 默认 **86400**）；**C4**：冷存储已主体化且已接线（详见缺口十五；
> `list_user_archives` 因端口无列举能力仍恒空）。

### 缺口十三（已修复，2026-09-20，ADMIN-P3c-4）：其余用户读端点的 Neo4j 查询未主体化（既有读端口）

`user_routes_9.py` 的 `/memory/graph`、`/memory/graph/<uid>/cluster/<type>`、`/memory/<id>` 详情、
`/memory/skills` 等**用户读端点**仍硬编码属性 `user_id`（非经 `MemoryOwnerKey` 访问器）。
用户态等价、admin 无读入口，故无运行时影响；但属「读路径主体化」未覆盖的既有读端口。

**修复**：四处改走 `MemoryOwnerKey.for_user(account.id)` → `neo4j_filter_condition("n")` +
`neo4j_props()` 绑定。用户态产物与历史 `user_id = $user_id` 逐字节等价；
`/memory/<id>` 详情保留 `OR n.user_id IS NULL` 豁免语义。

### 缺口十四（已修复，2026-09-20，ADMIN-P3c-4）：以下写/读路径模块仍硬编码 `user_id` 属性（P3b 文件范围外）

`write_time_conflict_resolver.py`（生产写路径，经 `MemoryWriteService` 调用）、
`post_execution_hook.py::_fetch_recent_episodes`、`entity_resolution.py`（`EntityResolver`）
均仍以属性 `user_id` 直接写入/查询。用户态等价；admin 写路径未接线前无影响，但 P3c 接入时应统一改走访问器。

**修复**（a/b/c 三项）：
- a. `write_time_conflict_resolver._query_candidates`：参数 `user_id` 语义升级为主体键字符串，
  内部 `MemoryOwnerKey.parse` 产归属谓词（用户态逐字节等价；admin 态 `admin_user_id` + `agent_id`）。
- b. `post_execution_hook._fetch_recent_episodes`：Episode 按主体谓词查询（同 a）。
- c. `entity_resolution._retrieve_candidates`：直接匹配 + 全文索引均按主体归属过滤（同 a）。

> **已收敛部分（ADMIN-P3c-1）**：`ledger_writer.py` 的 Neo4j 写路径**已主体化**——
> `_create_episode_node` / `_merge_entity_node` / `_increment_entity_access` /
> `_increment_cooccurrence` / `write_agent_curated` / `invalidate_agent_curated` 均改走
> `_owner_props()`（内部调 `MemoryOwnerKey.neo4j_props()`）；用户态不传主体键时回落历史
> `user_id` 字面量，逐字节等价。此条不再适用于 `ledger_writer.py`。

### 缺口十五：`EntityResolver` 无注入消费点（未接线模块）

`entity_resolution.py` 的 `EntityResolver` 全仓仅 DI 注册、**无注入消费点**，且归属查询
已按主体键主体化（P3c-4 缺口十四c）。属「已提供、未接入」——接线点（写入热路径 or
consolidation RESOLVE 阶段）**待产品决策**，本批不强行接入（避免改变用户态实体写入行为）。

> **部分收敛（ADMIN-P3c-3 / P3c-4）**：`ColdStorageManager` **已主体化且已接线**——
> `archive()` 改走 `upload_local_file(source_path, target_key)` 保 target_key，对象键
> `{prefix}{owner}/{year}/{month}/{node_id}.json.gz` **真正落盘**（P3c-4 修复了此前
> `upload_bytes_without_record` 只收 basename 的路径丢失）；新增
> `archive_owner_cold_nodes(owner_key)`，在 `consolidation_tasks.run_daily_consolidation`
> 每个主体循环末尾调用（生产触发路径）。`EntityResolver` 仍未接线（见上）。

### 缺口十六（已修复，2026-09-19，ADMIN-P3c-2）：`_delete_all_pgvector_rows` 仅按 `owner_account_id` 过滤、未追加 `owner_type`

`MemoryGovernor._delete_all_pgvector_rows` 原只按 `owner_account_id == owner_key` 过滤。
缺口二修复后 admin 行可落库（该列为 NULL），该漏删从「无害 fail-safe」升级为
**admin 记忆无法被 GDPR 删除**。

**修复**：改用 `MemoryOwnerKey.pg_filter_conditions(UserMemory)`（含 `owner_type`），
用户态与 admin 主体均按各自归属列精确匹配。


## 来源置信对召回排序的影响（2026-11-28）

- `_attention_boost`（显著性，1.0–1.15）之后新增 `_source_confidence_factor(metadata)`：
  读取 `metadata.fact_confidence`（用户明确陈述 0.9 / 工具结果 0.8 / 系统观察 0.7 / 模型推断 0.6，缺失按 0.8），
  返回 `0.95 + 0.1 × conf`；
- 最终分：`hybrid × freshness × attention × confidence`。设计约束与显著性一致：只做同等相关性下的
  排序微调，**不改变主题相关性过滤**，也不把低置信事实排除出召回。

## 2026-11-28 审计修复（检索/巩固）

- **聚合体可召回**：`knowledge` 视图补 `pg_memory_types=["semantic"]`。此前主题聚合体写
  `memory_type='semantic'` 但没有任何视图包含它，向量/词面/问法三通道全过滤，而原 Episode
  已归档——聚合在运行时等于「删记忆」。实测用语义内容原文查询已能命中。
- **失效入口收敛**：新增 `memory_invalidation.invalidate_memory_nodes` 作为「图节点失效 →
  PG 投影失效」的**单一权威入口**（图 + PG 一次完成，支持 owner 谓词/extra_props），
  写时冲突、批量冲突、聚合归档、冗余合并四处统一调用；同时在该入口失效词面索引缓存
  （`LexicalRecallService.invalidate`），避免归档后 TTL 内仍被词面通道召回。
- **候选池不变量**：候选池上限改为 `rerank.top_n`（此前池 500 > top_n 300，池尾无 rerank
  分被门槛整批丢弃，「扩池」端到端无效）。
- **Phase4 不再空转**：改为读 `EmbeddingTableRouter` 维度分表（旧列 `user_memory.embedding`
  实测 1059/1110 为空）。
- **日记提炼失败可重试**：LLM 超时/异常/摘要写入失败保留 `processed=false`（report 新增
  `failed_days`），不再一天失败就永久跳过周/月摘要并在 30 天后被 purge。
- **主题聚合去重**：同内容 active semantic 已存在时跳过持久化。
- **孤儿投影对账**：`scripts/memory_eval/audit_orphan_projections.py`（默认报告、`--delete`
  定向清理；实测 1067 投影中 3 条孤儿）。

## 2026-12-19 召回精度 / 延迟 / 注入体积升级（1000 条基准实测）

### 基准与口径

新增 `api/scripts/memory_eval/memory_system_benchmark.py`（隔离账号 `memopt_bench@memopt.local`，
跑完可用 `--cleanup` 清理；同一脚本/语料/模型栈做前后对比）：

- **语料**：确定性生成 1000 条真实落库记忆（全部走 `LedgerWriter.write_agent_curated` 的
  Neo4j 节点 + PG 投影/向量分表写入，仅批量预计算 embedding 免逐条 API 往返），覆盖
  identity/health/preference/habit/goal/relationship/episode，包含 200–320 字长证据、
  40 组多跳配对、60 条信息更新、30 条同主题装修长偏好、130 条噪声事件；
- **题集**：108 道冻结题 = direct / colloquial / crosslingual / negation / conflict /
  followup / multihop 各 15 + open_long 3（同一组 30 条长偏好，3 种问法）；
- **指标**：`retrieval_full`（所需证据全覆盖；多跳=2 条都要在注入文本中命中校验标记，
  同一目标 B 的校验标记已改为只出现在 B 的 `分机号是8000`，避免 A 也含人名导致误判）、
  `answer_correct`（LLM judge 用完整 ctx + 对话历史作答/判定）、注入条数/字符数/
  `cl100k_base` token 估算、端到端 `retrieve_for_chat` 延迟（4 并发，含 rerank）；
- **口径修正**：旧 `qa_eval.py` 把 `len(ctx)//2` 当 token 且答案 prompt 截 ctx 3000 字符；
  新脚本答案 prompt 用完整 ctx 并把 `history` 纳入（追问已有历史上下文才可答），
  `avg_ctx_chars` 与 token 分开统计。

### 同语料同题集前后对比

| 指标 | 基线（优化前） | 优化后 | 变化 |
|---|---:|---:|---:|
| retrieval_full | 59.3% | **100.0%** | +40.7pp |
| answer_correct（非 open_long） | 61.0% | **99.0%** | +38.0pp |
| 平均注入条数 | 10.8 | **18.3** | +69.4% |
| 平均注入字符 | 718.6 | **1261.6** | +75.6% |
| 平均注入 token（cl100k） | 733.8 | **1263.5** | +72.2% |
| 延迟 p50 | 2713.6ms | **2040.2ms** | -24.8% |
| 延迟 p95 | 10019.2ms | **4608.9ms** | -54.0% |

分题型（检索 / 答案，基线 → 优化后）：

| 题型 | retrieval_full | answer_correct |
|---|---|---|
| direct | 73.3% → **100%** | 73.3% → **100%** |
| colloquial | 66.7% → **100%** | 66.7% → **100%** |
| crosslingual | 53.3% → **100%** | 53.3% → **100%** |
| followup | 53.3% → **100%** | 53.3% → **100%** |
| multihop（需 A+B 全覆盖） | 0% → **100%** | 0% → **100%** |
| negation | 80% → **100%** | 80% → **93.3%**（1 例 judge 判否但答案含「不对」） |
| conflict | 100% → 100% | 100% → 100% |
| open_long（30 条长偏好） | 覆盖 33.3%（10/30） | 覆盖 100%（30/30；答案提及 10 → 27.7 项） |

### 注入体积结论（回答「是不是只有 45 token / 系统太窄」）

1. **不是系统只有 45 token 容量**：旧口径把 `len(ctx)//2` 误写进 `avg_ctx_chars`，且
   答案 prompt 只把 ctx 截到 3000 字符；同时旧语料每条只有 15–60 字单事实。复测同一
   1000 条混合基准，优化前实际平均注入 718.6 字符 / 733.8 token（10.8 条），
   `max_chars=6000` 只用到约 12%。
2. **真正卡住体积的是条数上限与词面候选宽度**：`assemble_max_items=12` 让 open_long
   只能注入 10/30 条；同时 6000 字符预算远未用满。调整为：
   - `RetrievalConfig.assemble_max_items` 12→**20**（`gated_recall` 的 top_k 同步 20）；
   - `assemble_per_item` 配置化（默认 600 字符，`_assemble_text` 读取，不再写死参数）；
   - 枚举/汇总型问句（`MemoryRecallPolicy.enumeration_recall`，如「我有哪些偏好」
     「总结装修要求」「列出所有目标」）装配上限放宽至 **32** 条，仍受 `max_chars=6000`
     截断；外部资讯（profile_only）不触发该扩张；
   - `LexicalConfig.top_k` 20→**80**：dense 语料下同主题多条证据都能进候选池；
   - 结果：平均注入 18.3 条 / 1261.6 字符 / 1263.5 token（较基线 +72% token，约为旧
     45 token 报告的 **28 倍**），open_long 30 条 / 4392.7 字符全部注入且未撞 6000 上限。

### 精度根因与修复

1. **多通道证据融合（此前去重丢证据）**：`_system2_deep_search` 原各通道写
   `if mem_id in all_candidates: continue`；语义先入池时，词面 top1（如「青禾小馆29号店」）
   被跳过，keyword 权重在 `_hybrid_score` 完全失效 → 否定题 pool miss 20%。
   现在 `_accumulate_channel_candidate` 把每个候选的 `metadata.channel_scores`
   （semantic/keyword/graph 各通道最大分）合并，`_canonicalize_candidate_ids` 在 PG uuid
   与 node_id 双身份归一时也合并全部通道证据；`_hybrid_score` 直接按融合后的通道分加权。
2. **重排尾部饥饿**：事实型查询主检索 300 + episode 补召 300 = 600 条，但 rerank 只给前
   300 条打分；旧 `_select_candidates` 按 source 顺序填满名额，episode 补召永远落在未打分
   tail，随后被 `apply_recall_plan` 的 rerank 门槛当 0 分过滤（实测 `n=600/scored=300`，
   目标 post rank 433）。改为按 `metadata.recall_segment`（episode_supplement /
   diary_supplement / bridge / 主检索）**轮转配额**，保证补召与主检索都有头部候选进
   交叉编码器，同时保持每组内部混合分排序。
3. **词面桥接补召（多跳）**：多跳题首轮常只知道 A（项目→负责人），第二跳 B 只含负责人
   姓名；新增 `LexicalRecallService.rare_tokens`（取不在原查询内、IDF ≥ 最高值 65% 的稀有
   词）与 `MemoryRetriever._append_bridge_recall`（从各召回组头条提稀有实体做词面
   cross-hit，已在池内的候选合并 keyword 分 + `bridge_hit` 标记，避免漏过 rerank 名额）；
   仅当桥接词真的有命中时才把稀有词附加到交叉编码器的查询侧（`effective_query + rare`），
   使 B 从 rank 12+ 稳定升到注入窗口内；A/B 现在 100% 覆盖。
4. **跨语言检索**：新增 prompt `memory_crosslingual`（`api/internal/core/prompts/memory/
   crosslingual_rewrite.yaml`，已在 `index.yaml` 登记）；`MemoryQueryRewriter.translate_to_chinese`
   与改写/消解共用快速模型与超时/并发闸；`MemoryRetriever._is_crosslingual_query` 检测英文/
   混合语言主导的问句并翻译为中文检索查询（英文对照：`latin >= max(6, cjk*2)`），翻译成功
   后作为本轮有效查询，不再拿英文原句重复检索；英文→中文跨语言 retrieval_full 53.3%→100%。
5. **召回门延迟**：`RecallGate.rule_need` 新增第一人称个人事实快路径
   （`_PERSONAL_FACT_RE`：我的/我在/我名下/团队/项目/我的车牌…以及英文 my / am I / do I；
   风格元偏好「回答风格」等仍交 LLM 判 profile），个人事实查询毫秒级返回 full，避免
   LLM 判定 4–5s 拖进对话预算；并发/缓存语义保持不变（失败仍 fail-open 到 full）。
6. **意图规则词边界**：`PolicyRouter._rule_classify` 的英文关键词改为词边界匹配，修复
   `hi` 命中 `Thinking/this/which` 导致英文 book 题被误判成 GREETING、视图退化为仅 profile。
7. **注入文本信息更新标注**：`_annotate_update_statements` 移入生产 `_assemble_text`，
   把「原来A…现在改成B」确定性标注为「（当前）B；（原为）A（已作废）」（此前只在评测脚本
   `qa_eval --annotate`），供答案模型分辨时效；对非更新句式零改写。
8. **查询理解热路径模型绑定（2026-12-19）**：先由迁移
   `e4c5d6e7f8a9_bind_memory_query_rewrite_fast_model` 将 `memory_query_rewrite` 绑到活跃
   快速小模型 GLM-4-9B（约 0.3–1.1s）；实测 100 条/类严格可用率翻译 89% / 消解 90% /
   改写 73%（judge 90% / 99% / 60%），不改写锚点/会新增事实，**不保证 100% 完成**。
   按用户决定由迁移 `c4f2a7d9e1b3_rebind_memory_query_rewrite_deepseek` 回绑活跃
   `deepseek/deepseek-v4.1-flash`，并把 `QueryRewriteConfig.timeout_seconds` 2.5→12s、
   召回分档预算 10/6/5/20→20/18/14/30s、指挥官复杂度等待预算 2.5/6/10→14/17/22s，
   避免外层等待先于模型超时截断；两条迁移都按 provider/model_name 查活跃模型、不硬编码
   环境 UUID、模型中不存在时安全 no-op，admin 仍可改绑。

### 延迟修复与实测阶段

- `MemoryRetriever._query_embedding_cache`（实例级）：一次召回内主检索 + episode 补召 +
  diary 补召共用同一查询句的向量，避免 3 次 remote embedding（基线 3.06 calls/query，
  累计均值 3778ms）；补充/桥接通道再走缓存不再重复请求。
- `retrieve` 的 eager 查询去重：与 effective_query 相同的附加查询不再重复深检+重排
  （追问指代消解结果等于主查询时，原实现会重复搜一次再 rerank 一次）；跨语言翻译同理。
- 补召通道本身走 `_system2_deep_search` 但共享 query_embedding 缓存；`_append_diary_recall`
  平均 ~17ms，`episode` 补召 ~165ms（基线 ~1.1s 因重复 embedding）。
- 预测器 SQL 查询改 UUID 索引 cast（`account_id = CAST(:a AS uuid)`）去掉 `::text` 全表扫描。
- 实测（1000 条/108 题，4 并发 `retrieve_for_chat`）：p50 2713.6→**2040.2ms**，
  p95 10019.2→**4608.9ms**；各题型延迟 p50：direct 1496ms / colloquial 1409ms /
  conflict 1607ms / followup 2785ms（含指代消解 GLM ~1.3s）/ crosslingual 2318ms
  （含翻译 0.3–1.1s）/ multihop 2138ms。
- 边界：上述是**召回链路**的端到端延迟；记忆写入/巩固是后台异步任务，本轮未改其
  调用结构（原并行提取与锚点预算保持），因此不把它计入“用户对话延迟”对比。

### 2026-12-19 追加：清洁单请求/召回入口实测与 Digest 冷启动修复

- **清洁单请求**（GLM 压测冷却后，24 题/8 题型各 3，串行 `retrieve_for_chat`）：
  retrieval_full 100%，p50 **2154.4ms** / p95 **3901.1ms** / max 6289.5ms。
  分题型 p50：direct 1424、colloquial 1390、conflict 1384、negation 1260、
  multihop 1506、crosslingual 2114、followup 2154、open_long 2103 ms。
- **发现并修复召回入口同步重建 Digest 的延迟 bug（2026-12-19）**：
  `digest_partial_outcome` 在召回线程启动前调用
  `DigestManager.get_digest(owner_key)`（默认 `allow_rebuild=True`），冷缓存时同步
  重建 Digest，实测首个「我的车牌号是多少？」阻塞 **38.1s**，与函数文档「只做一次
  Redis 读取、毫秒级」及 6s 召回预算冲突。已改 `allow_rebuild=False`（与
  `_system1_fast_path` 一致），同一冷缓存 query 降至 **1503ms**；补单测
  `test_digest_partial_outcome_never_synchronously_rebuilds`。
- **召回入口剩余边界**：冷 Digest 状态下 `recall_user_memory_for_chat` 个人事实组
  p50 2933ms / p95 6002ms，6/8 有文本；2/8 因深检在 6s 预算耗尽时返回空（冷 Digest
  无兜底文本 + 供应商尾延迟）；generic 任务 LLM gate 组 p50 3444ms / p95 6002ms；
  寒暄/时间规则 none 组 0.5ms。进一步优化方向：cache miss 时异步预热 Digest/返回
  部分检索、embedding 尾延迟治理、把查询理解与首轮检索并行。
- **GLM-4-9B 查询理解专项（首轮历史，2026-12-19；已被 DeepSeek 回绑取代，见下条与报告 §4）**（100 条/类直连 + 60 条/类下游 + 8/20 并发）：原始输出
  100% 非异常，但生产 2.5s 严格可用率翻译 89% / 消解 90% / 改写 73%，judge 通过率
  90% / 99% / 60%；下游 retrieval_full 跨语言/追问均 100%（靠原查询回退、
  `prev+query` 兜底与多通道）；8 并发消解可用 68.8%，20 连续突发下会大面积跳过。
  详见 `docs/research/2026-12-19-memory-latency-precision-benchmark.md §3`。
- **DeepSeek 回绑 + 指代锚点守卫 + 12s 超时（2026-12-19 终稿）**：迁移
  `c4f2a7d9e1b3` 把 `memory_query_rewrite` 回绑活跃 `deepseek/deepseek-v4.1-flash`，
  `QueryRewriteConfig.timeout_seconds` 2.5→12s；召回分档预算 20/18/14/30s、指挥官
  复杂度等待预算 14/17/22s；`MemoryQueryRewriter.resolve` 新增历史引号实体锚点校验
  （丢失时退回确定性「上一轮提问+本轮追问」兜底，不再让残缺消解结果替换查询）。
  100 条/类直连（10s 阈值实测）：翻译 **100%**、消解 **95%**（5 条丢 `Project xxx`
  锚点，守卫修复后 5/5 检索命中）、改写 **97%**（3 条 10.2–10.4s 略超 10s，按 12s
  终稿口径 100%）；独立 GLM-5.3 judge 复评 100% / 99% / 90%（GLM-4-9B 96% / 97% /
  68%）；延迟 p50 3.5–5.4s、p95 6.4–8.3s、max 10.4s。下游 followup 60 条
  96.7%→**100%**、跨语言 60 条 100%；清洁单请求 24 题 100%，p50 1545.7ms /
  p95 6526.9ms；冷 Digest 召回入口个人事实组 8/8 有文本（p50 1345ms）。108 题同口径
  复测：retrieval_full 100%、answer 99%（唯一失败为 judge 误判正确答案）、平均注入
  18.4 条 / 1269.0 cl100k token、p50 1549.4ms / p95 7350.6ms（p95 受跨语言/追问的
  DeepSeek 调用影响）；open_long 答案提及 30.0/30。并发：8 并发翻译 100% / 消解 96.9% /
  改写 100%，20 连续突发受共享 8 线程池 + 16 在途上限与 12s 排队超时限制（约 47–50%
  成功、改写 0%，按 fail-open 回退原查询/`prev+query`）——这是当前容量边界。完整报告见
  `docs/research/2026-12-19-memory-latency-precision-benchmark.md §4`。

### 2026-12-19 追加：召回纯函数缓存系统（查询理解 / rerank / 复用既有查询向量缓存）

- **目标与边界**：重复/重试/多入口重放不再从零调用 DeepSeek 查询理解（3.5–5.4s）、
  远程 embedding（均值 0.46s、尾延迟最高 7.7s）与 rerank（约 0.88s）。只缓存纯函数中间
  结果，**不缓存最终记忆文本/条目**（记忆删除/编辑/机密切换后每轮仍真实检索，避免陈旧召回）。
- **实现（单一权威 `internal/service/memory/recall_cache.py` + 既有 embedding 入口）**：
  1. 查询理解：`MemoryQueryRewriter._complete` 按
     `memory:recall_cache:v1:qu:{owner}:{sha(tag|model_signature|prompt|original)}`
     缓存规范化结果，TTL 7 天；模型 provider/model/pool_id、提示词或原句变化自然失配；
     owner 作用域，`MemoryGovernor._clear_user_cache` 调用 `purge_owner` 清理。
  2. rerank 整批分数：`MemoryReranker.rerank` 按
     `memory:recall_cache:v1:rerank:{owner}:{sha(model|query[:1000]|canonical_docs)}`
     存 float32 packed base64（一个 query 一条记录 ~1.6KB；候选文档按文本 canonical 排序，
     交叉编码器分数与顺序无关，检索轮转顺序抖动不会整批失配；文档内容变化自动失配）；
     TTL 7 天。
  3. 查询向量：复用既有权威入口 `EmbeddingsService.embed_query_cached`（model/provider/
     dimension 作用域 + 文本 sha256 + TTL 1h），`MemoryRetriever._embed_query` 改走该入口，
     不新建第二套向量缓存；实例级 L1 缓存保留。
  配置：`memory_settings.RecallCacheConfig`（enabled / query_understanding_ttl_seconds /
  rerank_ttl_seconds / key_prefix）；Redis 不可用/异常全部 fail-open 回落原计算。
- **真实 A/B**（1000 条种子、24 题 8 题型各 3、串行 new retriever/题，详见报告 §5）：
  cache_off 墙钟 79.5s、p50 1863.8ms / p95 7217.6ms / mean 3311.3ms（retrieval 100%）；
  cache_on_cold 90.5s、p50 1851.7ms（与基线持平，upstream DeepSeek/embedding 尾延迟波动）、
  qu 0/7 命中、rerank 0/7200 命中、新建 24 个查询向量键；
  cache_on_warm **9.1s**、p50 **369.7ms** / p95 **484.6ms** / mean **378.7ms**
  （retrieval 100%；qu 7/7、rerank 7200/7200、查询向量新建 0；逐题中位加速 **6.82×**、
  均值 8.92×、最大 20.06×；阶段均值 `_eager_queries` 1569.9→0.3ms、
  `_embed_query` 464.4→0.6ms、`_maybe_rerank` 884.3→16.6ms、`_system2_deep_search`
  818.6→319.1ms，剩余为未缓存的 Neo4j/PG/graph_spread/episode 补召）。
- **热点并发**（已预热同一查询 32 次/组、20 并发）：跨语言/追问均 **32/32 成功**（100%），
  p50 2809.7 / 2829.4ms、p95 3734.8 / 3806.6ms；qu 命中 32/32、rerank 9600/9600。
  未预热的不同查询 20 突发仍受共享线程池/12s 排队超时约束（边界不变）。
- **新鲜度探测与顺带修复**：预热后 `hard_delete_memory` 删除目标，主体缓存键 4→0，
  再查 `covered=false`、无内容泄漏（真实重算 7702ms）。探测同时暴露既有断链：
  `MemoryGovernor._clear_user_cache` 未失效 `LexicalRecallService` 词面索引缓存
  （TTL 600s，删记忆后词面通道仍可能召回已删内容）；已在 `_clear_user_cache` 单一入口
  补 `LexicalRecallService().invalidate(owner_key)`，复测通过。
- **不做最终结果缓存**：删除/编辑/机密授权路径多，结果缓存一旦漏失效即召回已删或越权
  记忆；当前热路径已 ~0.37s，若未来要 <100ms 需先建立 owner 记忆 epoch 失效链再单独评估。

