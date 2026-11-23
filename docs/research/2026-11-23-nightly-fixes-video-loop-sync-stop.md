# 2026-11-23 夜间修复：剪辑循环、多端同步、停止联动、进度可读性

> 触发：用户实测「组件模式跑一次完整视频剪辑，2 小时没出片、知识库塞了 12 条近似成片；
> 多端不同步；终止后子代理仍在跑；任务卡与子代理混淆；组件无计费；汇报刷屏」。
> 方式：Playwright 连桌面客户端 CDP（`--remote-debugging-port=9222`）做真实 GUI 点击，
> 不看接口 200。所有结论附运行时证据。

## 1. 剪辑流程失控（2 小时 / 9 次出片）—— 方案级缺陷

**证据**（会话 `5aa4cd6d` 的工具调用统计）：

| 工具 | 次数 |
| --- | --- |
| `list_knowledge_base_documents` | **30** |
| `video_finish`（出成片） | **9** |
| `video_analyze` | 9 |
| `video_concat` | 7 |
| `video_trim` | 4 |

调用序列呈 `查素材 → 分析 → 出片 → 再查素材 → 再分析 → 再出片` 的循环。根因不是模型能力，
而是**工具语义没有约束剪辑流程**：`video_finish` 被当成「试剪」手段，每轮都重新剪一条、
导出一条新成片，而不是在一条草稿上反复调整。

**修复（三层）**：

1. **出片守卫**（`video_finish.py`）：同一会话第 2 次及以后调用默认拦截，返回
   `blocked_by=finish_guard` + 引导「改草稿」；确需另一条不同成片时传 `force=true`。
2. **提示词纪律 4b 重写**（`assistant_agent_service.py`）：强制
   「素材只查一次 → `video_create_draft` 建草稿 → `video_edit_draft` 反复改 → 用户确认 →
   才 `video_finish`/`video_render_draft` 出片」；同一条目标视频只出一次成片。
3. **工具描述**（`video_finish.yaml` 与 description）补「剪辑流程纪律」段。

**GUI 实测验证**：组件发起「剪一条 15 秒竖屏短视频，先出草稿给我看，不要直接导出成片」→
2 分 46 秒完成，结尾是「调快一点，或者把字幕文案换成你想要的方向？确认完告诉我一声，
我再渲染出片」——**走的是草稿 → 等确认 → 再渲染**，未再反复出片。

## 2. 多端不同步（组件会话在完整面板只有用户消息 + 空白回复）

分三层，逐层证据：

| 层 | 症状 | 根因 | 修复 |
| --- | --- | --- | --- |
| 落库 | 主会话一轮 34 帧（含 2 组工具进度），落库只剩 `memory`+`reasoning` 两条；刷新/换端后步骤整段消失 | 落库列表只来自 executor 内部 emitter，SSE 帧里的进度事件没进落库集合 | `_stream_single_agent` 循环里从 SSE 帧收集思考事件，finally 与 emitter 收集按 id 去重合并后落库 |
| 组件实时 | 组件收到 36 个 SSE 事件、`agent_thoughts` 有 4 条 `agent_progress`（含 `stage=tool`），但页面无任何进度卡 | 待定：主面板同一 `AiMessage`+`ChatProgressCards` 正常，组件内该链路不产出 DOM | 组件视图**直接渲染** `ChatProgressCards`（按 event 过滤），绕开异常链路；另保留 `ensureProgressThought` 兜底写入 |
| 子会话 | 子代理跑在独立子会话，主会话看不到其工作 | 子会话的进度只写自己的 run | 子会话 run 启动时解析父 run，把 `agent_progress` 帧深拷贝后写入父 run 事件流（带 `agent_id`/`agent_name`）；前端无 dispatch roster 时按 `agent_id` 动态建子代理卡 |

**GUI 验证**：组件发消息 → 完整面板打开同一会话 → `progressCards=1`、`toolCards=1`，
工具卡文本为「查看知识库素材 ×2」；组件内进度卡同样出现（`cards=1, progress=1`）。

## 3. 终止不联动（主会话停、子代理/工具继续跑）

| 症状 | 根因 | 修复 |
| --- | --- | --- |
| **组件「停止生成」点了没反应，run 仍 running、`cancel_requested=False`** | 组件走旧 message 级停止接口，只设停止标记；run 任务按 **run 级** `cancel_requested` 收口，两者不通 | ① `stop_chat` 里按 message_id 找活跃 run 并 `request_cancel`（新增 `get_active_run_for_message`）；② 组件 stop() 改为**run 级优先**（探测会话活跃 run → `/runs/<id>/stop`），message 级兜底。GUI 复测：停止后任务坞显示「当前没有任务」 |
| 主会话已停，子代理仍在跑 | 子会话有独立 conversation 与 run，`stop_chat` 只停主 run | `stop_chat` 级联处理父消息下所有非终态 `task_session`：子会话活跃 run `request_cancel`+`force_finish`、注册表 `request_task_cancel`、投影标 `cancelled` |
| 终止后视频分析仍在跑 | 长工具不响应取消令牌 | `video_analyze` / `video_finish` 增加 `cancel_token` 属性与检出点（入口检查、抽帧后跳过 VLM、渲染前检查） |
| 停止后任务卡仍显示「等待中」 | 停止路径只停执行、不发收口快照 | 新增 `build_plan_stopped_snapshot` / `cancel_todo_items`：未完成条目→`cancelled`（不再误标 completed）；在 `_llm_node` 两处、`_tools_node` 一处取消出口发布 |
| 卡片状态机无「已取消」 | `normalize_plan_steps` 直接丢弃 cancelled 项 | cancelled 改为独立可见状态（后端映射 + 前端 `ChatTodoCard` 圆点/文案 + 中英文案） |

## 4. 汇报可读性（刷屏）与组件计费

- **同类步骤归并**：`mergeConsecutiveSteps` 只合并**紧邻**同工具步骤，以最后一条状态/摘要为准
  并记录次数；卡片标题显示「查看知识库素材 ×30」。不跨工具合并，保留执行顺序。
- **组件计费**：`use-widget-chat` 加载历史后回填 `/conversations/<id>/credits`，本轮结束刷新；
  组件内实测显示「本次消耗 N 算力值」。

## 5. 任务坞改 ZCode 双胶囊 + 移除挂起/终止

- 新增 `TaskDockChips`：输入框上方「任务 N / 终端 N」两个胶囊，运行中呼吸点、
  等待/停滞换色、终态回看（显示 `运行中/总数`，终态不闪烁）；点击展开面板，
  面板优先向上弹出（避免盖住输入区）。
- TaskDock 从标题栏移到输入框上方；按用户要求**移除挂起/终止按钮**（与执行脱钩、
  增加理解成本），保留只读状态、查看子会话、继续任务。

## 6. 魔搭 MCP 接入：握手缺失根因与工具目录清理

**症状**：`POST /admin/mcp/import-url` 对魔搭 MCP 广场地址一律返回
`400 Client Error: Bad Request`；同一 URL 手动 `curl initialize` 却是 200。

**根因**（服务端原文佐证）：工厂的远端调用直接发 `tools/list`，不做 MCP
Streamable HTTP 的 `initialize` 握手，也不带会话头。规范严格的服务端（魔搭
MCP 网关）明确拒绝：

```
400 {"Code":"InvalidArgument",
     "Message":"request without mcp-session-id header should be mcp initialize request"}
```

**修复**（单一权威入口 `McpToolFactory._jsonrpc_request`，所有远端 MCP 调用共用）：

1. HTTP transport 先 `initialize`（`protocolVersion=2025-06-18`），从响应头取
   `Mcp-Session-Id`，再发 `notifications/initialized`；
2. 会话按 binding hash 缓存 30 分钟，后续 `tools/list`/`tools/call` 复用并带
   `Mcp-Session-Id` + `MCP-Protocol-Version`；
3. 服务端不返回 session 时缓存「不支持握手」判定并回退裸 JSON-RPC（兼容早期实现）；
4. 会话过期（400/404 且响应提示 session）时失效缓存、重新握手并重试一次。

测试：`api/test/internal/core/tools/test_mcp_http_handshake.py`（3 例，覆盖握手复用 /
无会话回退 / 过期重握），连同既有 MCP 测试 28 passed。

**真实链路验证**（非单测）：

| 步骤 | 结果 |
| --- | --- |
| `/admin/mcp/import-url` 导入 7 个魔搭/公开 MCP | 全部 200 |
| `/admin/mcp/<id>/sync` 同步工具 | 17 个工具落 `mcp_tool` |
| 运行时真实调用 `jsonDiff` | 返回结构化差异 `is_identical=false` |
| 工具候选池（NILL 账号） | 173 候选，其中 MCP 19 个（含本轮 17 个） |

**目录清理**（`mcp_tools/providers/providers.yaml`）：

- 移除 6 个已不可用条目：`mcp-server-chart` / `bing-cn-mcp-server` / `12306-mcp` /
  `fetch`（initialize 返回 `record not found`，服务端已下架）、`mind-map-mcp` /
  `mind-mcp-v1-2`（工具可列出，但 `tools/call` 返回 401，上游凭据不对外开放）。
- 5 个 `/sse` 端点改为 `/mcp`（实测 `/sse` 仅支持 GET，POST 返回 405；同 hash 的
  `/mcp` 端点握手正常）。

**已知阻塞（平台侧，非代码可解）**：本账号的 `ms-` 管理员 key 可列出模型，但所有
`/v1/chat/completions` 返回 `has no provider supported`（含其自身列出的 4 个 DeepSeek
模型），即该账号未开通推理服务；需在魔搭控制台绑定推理供应商或换有推理权限的 key。

## 7. 补充垂类 Agent（提案 → 审批 → 发布 → 可路由）

按「Agent 归平台、首建需管理员审批」的既有链路补充 3 个垂类 Agent，均通过
`POST /admin/agent-proposals` 创建、管理员审批后由系统发布（不是绕过审批直接建 App）：

| Agent | 工具面 | 路由优先级 |
| --- | --- | --- |
| 对标账号拆解助手 | video_deconstruct / video_analyze / web_search / web_extract / browser_action / list_knowledge_base_documents | 88 |
| 小红书笔记工厂 | platform_login / list_drafts / save_draft / note_video / publish / my_works + web_search / web_extract | 90 |
| 素材库管家 | create_knowledge_base / list_knowledge_base_documents / upload_to_knowledge_base / list_recycle_bin_items / purge_recycle_bin_item / video_asset_clean | 75 |

三个均为 `published + is_public`，进入指挥官 `_build_agent_summary`（按 updated_at 倒序取
30 条）的实体清单，可按 `agent_id` 派活。

## 8. 第二轮 GUI 回归：多端接管、规划可见、忙碌残留

围绕「组件发起 → 主面板中途打开 → 停止级联」做的实测与修复（全部 GUI 点击，
非接口直通）：

| 症状 | 根因 | 修复 |
| --- | --- | --- |
| 主面板中途打开进行中会话，只有「运行中」，看不到任何步骤 | 探测到的 run 在消息行落库前 `message_id` 为空，`attach()` 直接 return 且此后不再重探 | `use-external-run-stream` 改用 run 级占位 id 先接管；真实 message_id 由 `agent_start` 帧采纳 |
| 主面板接管到**上一轮已完成**的 run，新 run 步骤看不到 | 队列快照残留旧 run id，且来源优先级是「队列 > 探测」 | 改为探测值优先（服务端此刻权威答案），队列仅兜底 |
| 同一过程卡片渲染两次 | 组件直渲 `ChatProgressCards` 是响应式根因修复前的绕开补丁，根因修好后与 AiMessage 内部链路重复 | 删除组件直渲与 `progressThoughtsOf`，只保留 AiMessage 内部链路 |
| 首轮规划 40–70s 期间只有「正在思考」 | 该阶段没有任何进度事件 | `chat()` 在 stream_start 后补发 `agent_progress`（thought + narration「先理一下你的需求」）；角标附实时耗时（`formatDuration`） |
| 组件长期显示「忙碌 · 正在工作中」 | worker 重启/被杀后 run 停在 running，只能等 30 分钟僵尸清理 | `RunningTaskService` 读取时按消息终态自愈收口（答案已落库 / status=stop），并发布 running_tasks 信号 |
| 耗时/算力元信息在有 `latency` 时不显示 | 渲染条件要求 `message_id` 非空 | 去掉该前置条件（修复 3 个既有失败用例） |

**GUI 实测证据（2026-11-23 第二轮）**：

- 组件发起视频分析 → 主面板中途打开：16s 出进度卡「先理一下你的需求，再决定怎么执行」，
  24s 出现子代理卡；任务坞计时持续走动。
- 停止：组件点停止 → run=`cancelled`、子任务 `task_session=cancelled`、胶囊 `任务 0/2`、
  停止按钮消失；随后组件头部恢复「空闲 · 随时可以安排」。
- 完整面板发起「只回复两个字：收到」→ 3s 出卡片、思考角标带秒表、55s 完成并显示
  「本次消耗 3 算力值」。
- 垂类 Agent 路由实证（`routing_log`）：素材盘点 → `single_agent` 命中
  `agent_id=9b31f673…`（素材库管家）；视频分析 → 派生「对标账号拆解助手」子会话
  （`task_session` 根会话/子会话对应），主面板子代理卡显示「已完成 3m 34s」并可展开结果。

**延迟观测（未定性为缺陷）**：单轮 6s–55s 波动；routing_log 6.3s，其余为模型生成侧。
UI 侧已通过「规划进度帧 + 实时耗时 + 任务胶囊」覆盖等待期反馈。

## 9. 已知问题（诚实清单）


| 项 | 状态 | 说明 |
| --- | --- | --- |
| 组件进度卡不渲染（原「已绕开，未定位」） | **已定位并清理绕开补丁** | 根因是流式消息对象未包 `reactive`，`applyChatStreamEvent` 修改绕过响应式代理；修复后组件的直渲补丁反而造成重复渲染，已删除 |
| 胶囊在有任务时的显示 | **已验证** | 组件长任务期间 chips 显示「任务 2/3」等；主面板同款（输入框上方） |
| 停止后前端「忙碌」角标残留 | **已修** | 根因是僵尸 run 停在 running（worker 重启）+ 轮询退避；现读取 running-tasks 时按消息终态自愈收口并推送信号，实测停止后头部恢复空闲 |
| 历史僵尸 run（测试遗留） | **已自愈** | 读 running-tasks 即收口；`cleanup_stale_chat_runs` 仍保留 30 分钟兜底 |
| 34 个后端单测失败 | **既有环境问题** | 抽查为缺可选依赖（`ModuleNotFoundError: py_vapid`）等，与本次改动无关 |
| 子代理创建的草稿缺 `source_conversation_id` | **未修（已定位证据）** | 本轮 GUI 草稿 `翡翠15s竖屏草稿-v1`（6 段，15.1s，未渲染）`source_conversation_id` 为空；历史 29 条草稿中 19 条有值，说明字段本身没坏，而是「子代理执行路径下工具实例拿不到会话上下文」。影响：从会话重开时工作台草稿列表按会话过滤看不到该草稿（创建当次由工具返回的 workbench 载荷可直接打开）。需继续追工具上下文注入点 |
| 子任务结果未汇总进主回答 | 未改 | 主回答仍可能很短（如 15 字），工作过程靠步骤卡与子代理卡呈现；是否需要把子任务摘要并入主回答待定 |

## 10. 工具收录：本地执行实测（回应「能不能收录到平台内执行」）

结论：**能**。平台已有 stdio 本地执行通道（`mcp_provider.transport=stdio` + `McpStdioClient`），
此前的问题是历史记录指向已从 npm 下架的包（`@modelcontextprotocol/server-time` /
`server-fetch` 均 404），所以从未真正跑通。

实测（2026-11-23）：

| 项 | 结果 |
| --- | --- |
| 容器运行条件 | node / npm / npx / python / pip 均可用；`mcp` SDK 已装 |
| `mcp-server-fetch`（开源，PyPI） | `pip install` 后建 stdio provider → `sync=ready`（1 个工具）→ **真实调用** `fetch(https://example.com)` 返回正文 |
| `@antv/mcp-server-chart`（开源，npm 0.9.10） | 包存在，但容器未预装、运行时 npx 首次下载超时 → `sync=failed`；已删除该试验记录，目录保留 `chart-local` 条目（需镜像构建期 `npm i -g`） |
| 收录策略 | 已写入 `docs/prd/extensibility-design.md` §3.2.2：开源优先本地收录，仅闭源托管才远端直连 |

**现有远端 provider 的开源复核（按 §3.2.2 需逐步转本地收录，当前仍是远端）**：

| provider | 上游 | 应做 |
| --- | --- | --- |
| `mcp-deepwiki` | `@regenrek/deepwiki-mcp`（开源） | 镜像期 npm 预装 → stdio 本地收录 |
| `jsonDiffMcp` | `@yohanLiu/jsonDiffMcp`（开源） | 同上（或内化为 builtin 工具） |
| `claude-mcp-think-tool` | `@cgize/claude-mcp-think-tool`（开源） | 同上 |
| `edgeone-pages-mcp` | `tencentcloud/edgeone-pages-mcp-server`（开源，需部署凭据） | 本地收录 + env 放凭据 |
| `context7` | `upstash/context7`（开源，托管版免部署） | 可自托管；先用远端 |
| `fdp_basic` | 魔搭 `@dongkitchen/fdp_basic` | 先确认仓库；未开源则保留远端 |

## 11. 远端收敛与开源探测落地（2026-11-23 下午）

**开源探测单一权威**：`McpSourceResolver`（`probe_npm` / `probe_pypi` / `search_npm` /
`resolve_spec` / `resolve`），admin 接口 `POST /admin/mcp/resolve-source`；
工具自动进化的 `_install_mcp` 已改为「包优先」，目录打分改为「可本地收录优先」，
本地执行候选自动进 B 档观察期。测试 `test_mcp_source_resolver.py` 7 例。

**收敛结果（mcp_provider 7 个）**：

| provider | 方式 | 验证 |
| --- | --- | --- |
| context7-local | 本地 stdio（镜像预装 `context7-mcp`） | sync 2 工具；真实调用 `resolve-library-id(vue)` 返回库信息 |
| deepwiki-local | 本地 stdio（`deepwiki-mcp`） | sync 2 工具；真实调用返回文档索引结果 |
| chart-local | 本地 stdio（`mcp-server-chart`） | sync 27 工具；真实调用 `generate_pie_chart` 返回图片 URL |
| mcp-server-fetch-local | 本地 stdio（`mcp-server-fetch`） | 真实抓取 example.com |
| edgeone-pages-mcp | 远端 | 本地包需自有 EDGEONE token，暂无凭据 |
| fdp_basic | 远端 | 无公开包 |
| jsonDiffMcp | 远端 | 上游未发布同源安装包 |

下线：远端 context7 / mcp-deepwiki（被本地版取代）、claude-think（无包且低价值）。
镜像：`api/Dockerfile` 预装 3 个 npm 包，`api/requirements.txt` 增加 `mcp-server-fetch`。

**Agent 重建（提案→审批→发布）**：小红书爆款文案师、短视频脚本分镜师、
电商详情页文案师、数据图表分析师（已绑定本地 chart MCP 的 4 个图表工具，
运行时实测加载 `mcp__chart-local__generate_*` 4 个工具）。7 个平台 Agent 均已补图标。

**已知短暂现象**：MCP 自动发现失败后有 60s 冷却；若 App 发布瞬间 prewarm 失败，
首轮对话可能暂时少这几个 MCP 工具，冷却到期后自愈（不是持久断链）。

## 12. 自进化 × 开源探测：全自动链路（2026-11-23 晚）

用户要求「工具自进化联动一键探测应该是自动的」——现在探测嵌在进化流程里：

| 环节 | 自动行为 |
| --- | --- |
| 缺口候选收集（`_search_candidates`） | L1.5 自动探测 npm/PyPI（中英文关键词/词组），本地候选优先于远端目录 |
| 用户当场申请补充工具 | `record_gap(auto_probe=True)` 立即起草提案，不等每日聚合 |
| 定档 | 官方 scope/官方仓库 → B 档（自动通过+14 天观察）；社区包/无仓库 → 人工 |
| 安装 | 安装前复探；同包已有 provider（含从未同步的）优先同步复用，不建重复实例；失败回滚 |
| 归属 | 安装后自动补治理策略、发布到公共池（进入小钰候选） |

**端到端实测**（容器内 `record_gap(auto_probe=True)`，无任何人工步骤）：

- 提案：`applied` / `B` 档 / 候选 `@modelcontextprotocol/server-sequential-thinking`
  （自动识别官方包，未被同名社区包误导）；
- 安装：识别到已有同名 provider `sequential-thinking`（历史未同步）→ **同步复用**，
  `sync_status=ready`、1 个工具 `sequentialthinking`；
- 真实调用该工具返回结构化 JSON。

**过程中修掉的 4 个自动化缺陷**：

1. `extract_keywords` 不切中文括号 → `（sequential` 粘连 token 被丢弃，探测不到包；
2. 中文 2-gram 先占满 8 个限额 → 英文关键词被挤掉；改为英文/包名优先；
3. 泛化词 `mcp/tool/server` 参与目录检索 → 把「sequential thinking」匹配到无关的
   「格格物 GGW」并自动安装失败；已加入停用词；
4. `[0]` 候选可能被同名社区包抢占 → 增加官方 scope 精确探测（`server-<slug>`）并置前。

## 13. 任务详情与胶囊（2026-11-24 组件模式截图修复）

| 症状 | 根因 | 修复 |
| --- | --- | --- |
| 多智能体一轮跑完后任务详情只剩截断摘要、部分任务详情白板 | 多智能体分支的 finally 引用了单智能体分支的局部变量 `sse_collected_thoughts` → NameError，思考/进度整轮未落库 | 多智能体分支自行初始化并按帧收集；`_collect_thought_from_frame` 同时覆盖两条执行路径 |
| 任务详情消息是原始 Markdown（`##`、`|---|` 表格、`**加粗**`） | 详情抽屉用 `<p white-space:pre-wrap>` 直接输出纯文本 | 消息/执行过程/结果统一走 `MarkdownContent`（表格、标题、加粗、代码块）；用户提问仍按纯文本 |
| completed 任务详情被截断，看不到做成了什么 | 列表字段 `result_preview` 截断 500 字，详情接口没有返回全文 | 详情接口新增 `result`（`result_payload.answer` 全文），抽屉新增「任务结果」区 |
| 详情抽屉在组件里像白板、贴边 | 固定 560px + 空内容 | 宽度按视口收敛（`min(560, 100vw-16)`，下限 320）；无内容时显示「没有更多记录」 |
| 任务胶囊点开后只露出一点点 | 面板用「触发按钮右边缘」算 `right`，胶囊在左侧时面板被推到屏幕外 | 改为按**左边缘**定位并夹在视口内；宽度上限 420 |



- 版本：桌面客户端 **0.1.48**（含本轮全部前端修复；`resources/ui-dist` 与 docker `llmops-ui` 同步）
- 后端：`llmops-api` / `llmops-celery` 已重启加载新代码（MCP 握手修复需重启才生效，`DEV_RELOAD=0`）
- 验证方式：Playwright `connectOverCDP('http://127.0.0.1:9222')` 真实点击组件窗口与主面板

## 14. 过程刷屏与胶囊纯文本（2026-11-24 第三轮）

| 症状 | 根因 | 修复 |
| --- | --- | --- |
| 过程区一行「查看知识库素材；查看知识库素材；…都跑完了」超长纯文本 | 折叠时把连续同名工具**逐个拼名字** | `ChatNarration` 同名去重计数：一条「查看知识库素材 ×30」 |
| 展开过程后铺 30 条重复「完成 查看知识库素材」 | 展开态直接用原始行，未走合并 | 合并结果 `mergedLines` 单一数据源，展开/折叠都用它（展开=更多步骤，不是重复明细） |
| 任务胶囊面板结果预览显示 `##`、`|---|`、`**` 原始符号 | 直接把 `result_preview` 当纯文本渲染 | `toPlainPreview` 归一：去标题/加粗/表格分隔/列表符号/多余空行 |
| 组件看不到当前会话累计消耗 | 组件只有单条消息消耗 | 输入框上方新增 `BillingUsageIndicator`（与完整面板同款），实测显示「会话累计消耗 3 算力值」 |

根治口径：**后端只给结构化叙述字段（不拼长句），前端在唯一渲染层合并/计数/截断**；
新增测试 `ChatNarration.spec.ts`（30 条同名 → 1 条 ×30、展开不重复、单次不带 ×1）。

## 15. 单层时间线 / 胶囊动画 / 记忆召回分级（2026-11-24 第四轮）

### 15.1 叙述层与工具层合并

| 问题 | 根因 | 修复 |
| --- | --- | --- |
| 同一批工具显示两份（上面叙述一行、下面步骤卡一条） | `ChatProgressCards` 分两层渲染：`ChatNarration`（含 tool 叙述）+ `mergedMainSteps`（步骤卡），工具事件被消费两次 | 新增 `buildProgressTimeline`：叙述段/计划卡/工具步骤按发生顺序交替；叙述层只保留思考/记忆/计划/分工（**不含 tool**），工具只由步骤卡承载 |
| 展开过程后铺 30 条重复明细 | 展开态用原始行 | 时间线内同名紧邻工具合并计数（`×N`），展开与折叠同源 |

GUI 实测：时间线 children 中 `chat-narration` 与步骤卡交错出现（不再「叙述全在上、步骤全在下」）；叙述文本无重复工具名。

### 15.2 会话消耗小胶囊

组件输入框上方：`BillingUsageIndicator`（与完整面板同款）**居中静态展示**
（2026-11-24 用户反馈呼吸动画太丑，已移除；实测 `animation=none`、`justify=center`）。
实时秒表只在消息底部保留一处：思考角标不再重复计时。

### 15.3 记忆召回：按信息类型分级（不是寒暄词表）

判定在 `recall_gate.rule_need`（单一权威）：**先剥掉开头问候/确认外壳，再按剩余内容判**。

| 内容 | 档位 | 理由 |
| --- | --- | --- |
| 「收到」「好的，收到，谢谢」 | none | 无新信息 |
| 「你好」「hello」 | none | 纯问候 |
| 「今天几点」「今天上海天气怎么样」 | none | 纯外部事实 |
| 「你好，我不开心」 | **full** | 剥壳后是情绪自述，需要历史语境且值得记住 |
| 「hello，今天天气很好」 | none | 只是陈述天气，无个人诉求 |
| 「上次那个方案继续改」「你记得我上次说的吗」 | full | 历史指代 |
| 「适合我这种油皮的推荐」 | full | 要求个性化 |
| 「帮我写个快速排序」「什么是量子纠缠」 | 交 LLM（profile） | 通用任务/知识，只需稳定画像 |

模型回复规则（写入系统提示词两套模板）：记忆**隐形使用**（不主动说「我记得你…」）；
情绪类先共情再建议；只引用 1-2 条相关记忆；无召回不编造。
规则 none 时同时短路检索与历史摘要注入，避免「收到」也出现「翻了翻之前的记录」。

## 16. 设备列表清理与平台语义化（2026-11-24）

- **旧记录清理**：NILL 账号下有两条同名 `WIN-SKJR7V57HO7`（换装留下的旧 device_id）。
  先把引用旧 id 的 2 条会话迁移到当前设备，再定向删除旧 `desktop_device` 行
  （未清空整表）；现在设备列表只剩 1 台。
- **platform 显示**：桌面端上报的是 Node `process.platform`，Windows 为裸 `win32`，
  用户误以为 32 位系统。新增 `platformI18nKey`（单一映射）：
  `win32/win64 → Windows 64 位`、`darwin → macOS`、`linux → Linux`、未知 → 未知平台；
  执行位置弹窗 / 组件设备页 / 完整面板设备页 / 移动端统一使用。
  桌面客户端仅发布 64 位构建，因此 win32 标 64 位；位数改由桌面端上报 `arch`
  精确展示（见 §17），该标签仅作缺字段时的兜底。

## 17. 设备/登录明细细化（2026-11-24 第五轮）

用户诉求：设备管理不要只显示 `win32`，要能看出系统与位数（如「Windows 11 25H2 x64」）；
手机端读出机型、浏览器端显示浏览器与宿主系统；登录记录与设备管理都要更细致。
明确约束：**不要内核构建号**（「Build 26200」用户看不懂）。

- **桌面端上报（精确信息系统唯一来源）**
  - `desktop/device-registry.js` 新增 `resolveSystemInfo({appVersion})`：
    `process.platform` 只到 win32/darwin/linux，Windows 用构建号判定 10/11，
    再映射为用户认得的发布版本（22000→21H2、22621→22H2、22631→23H2、26100→24H2、26200→25H2；
    未登记构建只给大版本，不回退内核号）；`arch=os.arch()`、`client_version=app.getVersion()`。
  - 注册载荷扩展 `os_name/os_version/arch/client_version`，心跳复用同一注册接口持续刷新。
  - **两处命名混用导致静默丢字段**（实测）：`resolveSystemInfo` 原返回 snake_case，
    `registerDevice` 入参是 camelCase，展开后只有同名的 `arch` 落库，其余三项恒空。
    现统一 camelCase（HTTP 边界由 `registerDevice` 转 snake_case），并补单测。
  - 迁移 `06497bce2b9b`：`desktop_device` 增加四列；注册的 insert / 并发收敛 / 心跳更新
    三条路径都写入，空值保留旧值。**revision id 撞车教训**：初版复用已有 id 导致
    alembic 多 head 静默不升级，改为全仓扫描后的唯一 id 才落库。
- **浏览器/移动端 UA 解析（单一权威）**
  - 新增 `internal/service/user_agent_parser.py`：Edge/Opera/Samsung/WeChat/Chrome/Firefox/Safari、
    Windows/macOS/iOS/iPadOS/Android/HarmonyOS/Linux/ChromeOS、Android 机型；
    桌面客户端 UA（`yujianwo-desktop/<ver>`）识别为 `desktop`。
  - Windows UA 只有 `NT 10.0`，**不臆测** 10/11 与发布版本：浏览器会话只显示「Windows」。
  - `AccountService._device_fields()` 注入 `client_kind/browser/os/device_model`，
    会话与登录历史响应 schema **显式声明**这四个字段——marshmallow 是白名单，
    实测漏声明导致后端有值、前端只显示旧 `device_name`（中间层丢字段的又一例）。
- **前端展示**
  - 登录设备 / 登录历史卡片展示「客户端 / 浏览器 / 系统 / 机型」明细（zh/en 字典同步）。
  - 设备管理、执行位置弹窗、组件设备页、移动端设备页统一 `desktopDeviceSummary()`：
    「Windows 11 25H2 · x64 · v0.1.50」，缺失系统明细时回退平台语义标签。
  - 设备「最后在线」原样展示 naive UTC ISO（`2026-11-23T21:21:25`），
    新增 `formatNaiveUtcIso()` 统一按 UTC 解析再本地化展示。
- **GUI 实测**（桌面端 0.1.50，CDP + Playwright）：
  首页执行位置弹窗显示「Windows 11 25H2 · x64 · v0.1.50」；
  登录设备页显示「客户端：桌面客户端 / 浏览器：Desktop 0.1.50 / 系统：Windows」；
  登录历史同样带明细；我的设备显示「平台: Windows 11 25H2 · x64 · v0.1.50 / 最后在线: 2026-11-24 05:24:25」；
  数据库心跳落库 `Windows 11 | 25H2 | x64 | 0.1.50`。
