# 钰见我 · 产品总纲

> **状态**：核心产品文档（权威）｜**版本**：v1.0｜**日期**：2026-09-11
> **定位**：本文档统一回答「这是什么产品、要做什么、做到哪了、还要做什么」。**产品形态、功能体系、愿景、发展路径以本文为准**；架构实现细节见 [architecture-design.md](./architecture-design.md)，模块细节见 [modules/](./modules/)。
> **真实性原则**：本文档对每个功能标注**经代码验证的落地状态**（含「壳子/断链」判定），并对一切"文档说已实现、实际不通"的情形明确标注，杜绝虚有图表。

---

## 一、产品形态

### 1.1 时代命题：万物智联

互联网形态正在从「**万物互联**」（设备能联网）升级为「**万物智联**」（设备听一句话就自己动）。

- App 会越来越少，最终收敛为**单一 AI 入口**：你说一句话，它替你点外卖、叫车、开空调、下单。
- **谁掌握入口，谁掌握流量**。这是大厂宁可砸钱也要守住生态的根本原因。
- 不具备「开放接口给 AI 入口」能力的软件，在 AI 时代将被淘汰。

### 1.2 系统形态

**钰见我** 是一个 **面向「钰字辈」合伙人的线上生态赋能系统**。

| 维度 | 内容 |
|---|---|
| **品牌名** | 钰见我 |
| **AI 助理身份** | 小钰（系统的统一入口与人格化形象） |
| **服务对象** | 钰字辈合伙人 |
| **核心目的** | 一个人跑断腿帮不了几个人；有小钰在，她能解决所有人电脑上 90% 的问题，并解决工作痛点与流量获取难题 |
| **壁垒设计** | 线下：已跑起来的供应链矩阵（短期无法追赶）；线上：合伙人的数字资产 + 用户生态（无法被抄走） |

### 1.3 差异化定位

> 本系统**不是**「又一个通用 Agent 调度平台」。调度、编排、工具池等能力是**实现生态赋能的技术底座**，不是产品目标本身。（历史表述已归档澄清，见 [architecture-design.md §1](./architecture-design.md)）
>
> 主动式 Agent 形态（对标 Instinct 的能力取舍、目标环境差异变量、独立 App 入口决策、优劣势与警戒线）见 [proactive-agent-ecosystem.md](./proactive-agent-ecosystem.md)。

---

## 二、功能体系

功能按「小钰能替合伙人干什么」分为四层：

```text
┌─────────────────────────────────────────────────────────┐
│  L4  生态层  合伙人分身 · 内容板块 · 分销体系 · AI+硬件      │
│      （让能力与流量在合伙人之间流转、变现）                   │
├─────────────────────────────────────────────────────────┤
│  L3  入口层  小钰（语音交互 / 页面交互 双模态）              │
│      （统一 AI 入口，自然语言即操作）                        │
├─────────────────────────────────────────────────────────┤
│  L2  能力层  内容生成 · 设备控制 · 知识库 · 生活服务          │
│      （真正替合伙人干活）                                   │
├─────────────────────────────────────────────────────────┤
│  L1  底座层  Agent 编排 · 工具池 · 记忆 · 模型路由 · 计费     │
│      （支撑上述一切的技术基座）                              │
└─────────────────────────────────────────────────────────┘
```

### L2 能力层（替合伙人干活）

| 能力 | 说明 |
|---|---|
| **内容生成** | 做 PPT / 文档 / 表格、改图片、自动做短视频、**口播视频**、做小红书图文 |
| **设备控制** | 操作本机（后台优先，不抢焦点）、修软件故障、改系统设置、定时任务 |
| **知识库** | 存所有文件（含视频素材）；做视频时讨论细节→自翻素材→出片预览→改 |
| **生活服务** | 叫滴滴、点外卖、下单购物（美团/高德等接口） |
| **安全兜底** | 回收站 + 快照：改坏回滚、删错找回，且小钰可自主执行 |

### L4 生态层（能力与流量流转）

| 板块 | 说明 |
|---|---|
| **合伙人分身** | 合伙人把特长/经验打包成「分身」上架，他人按需调用并付费；需审核、可自定价、可更新版本 |
| **内容板块** | 合伙人发图文、上新品、展示内容（类小红书），拓展性强 |
| **分销体系** | 会员才有资格；注册绑定上级；**一级分销**（A→B，B→C 与 A 无关）；B 消费 A 拿 20%，满 5 人升 30%（含前 5 人）；佣金可提现或消费 |
| **AI + 硬件** | 接入 AI 手表/空调/热水器等；硬件供应商成为合伙人进入供应链矩阵 |

---

## 三、当前落地状态（经代码验证）

> 判定标准：
> - ✅ **真可用**：端到端链路完整，已验证可跑通
> - ⚠️ **半可用/断链**：有实现但关键环节缺失或不通
> - ⛔ **未实现**：无对应实现
> - 🎭 **壳子**：有 UI 但无真实后端，或前端用假数据冒充
>
> ⚠️ **2026-09-29 补充（务必先读）**：本表的「✅」多数来自**系统性单测或当时带本地桌面端的联调**，**不等于「当前 Web-only 环境真能跑」**。已由 [能力可用性与用户链路体检（Web 环境）](../research/2026-09-29-capability-and-user-path-audit.md) 以真实用户请求复核，发现**工具调用主干当前不通**（§三-6 等）——凡涉及"调用工具/产出文件/控制设备/渲染成片"的结论，**以体检文档为准**。
>
> ✅ **2026-10-19 复验（本表仍有效，但已重新实测）**：以「桌面端在线」为环境重跑端到端验收——**14 项用例 PASS 11 / FAIL 0 / SKIP 3**，并实测了用户核心场景「一条消息：学风格 → 建草稿 → 出片 → 自检」。证据、修复项与遗留缺口见 [端到端验收与交付报告（2026-10-19）](../research/2026-10-19-delivery-verification-report.md)。

| # | 功能 | 状态 | 说明（证据） |
|---|---|---|---|
| 1 | 注册 → 登录 → 首页助手流式对话 | ✅ 真可用（仅纯文本轮次） | 注册/登录/SSE 流式全链路；真实 LLM。⚠️ **2026-09-29 实测**：纯文本轮次 ✅；**一旦需要调用工具即失败**（默认 chat 模型未声明工具调用能力 → 工具不执行、原生标记泄漏为正文），见体检文档 §4。**2026-10-09 新增**：用户面任务进度叙述层——`agent_progress` 事件只给用户看「口语化步骤 + 多智能体卡片实时明细」，思维链/英文工具名/工具参数/原始结果默认不再渲染（技术细节仅管理端调试面可见），见 [03 模块 §15.7](./modules/03-orchestration-infra.md) |
| 2 | 知识库上传 → 解析入库 → RAG 检索 | ✅ 真可用 | pgvector 索引 + hybrid 检索；⚠️ 大文件同步索引会阻塞请求。**2026-10-06 修复/补齐**：PPTX 进入上传白名单（此前被拒）、PDF 改走轻量 pypdf 抽取（此前因缺 pdfminer/pi-heif 等依赖必失败）、召回测试 API 参数契约修复（此前必然 500）；支持格式 md/doc/docx/ppt/pptx/txt/pdf/csv/xls/xlsx/html/图片/音视频 |
| 3 | 应用商店 → fork → A2A 调用他人应用 | ✅ 真可用 | `fork_public_app` + `route_public_agents` 真实调用 |
| 4 | 定时任务：创建 → 到点执行 | ✅ 真可用 | Celery beat 注册 `run-scheduled-tasks` 每分钟 |
| 5 | 分销：邀请码 → 绑定 → 佣金 → 提现 | ✅ 真可用 | 全链路已实现；受 `ENABLE_DISTRIBUTION` 开关控制（当前 DB 已开启 True）；**2026-12-19 提现与退款完善**：提现必须填收款信息（持卡人姓名/手机号/开户行/银行卡号，统一校验与用户端脱敏），admin 审核通过=确认线下打款并登记 `payout_note`；售后退款默认原付款账户返还（余额→余额；微信/支付宝→自动渠道退款，失败/未启用转 `manual_pending` 人工登记），套餐已使用则按当前 `credits_per_yuan` 汇率折算已消耗算力扣除（有消耗最低扣 0.10 元），权益按剩余回收；用户端网页/桌面/移动端均补齐提现与退款入口（详见 [分销/余额/订单 API](../api/commerce-distribution-api.md)） |
| 6 | 内容生成：PPT/文档/表格/改图/短视频/口播视频 | ✅ **短视频全链已打通（2026-10-19 一条消息真机验收）**；**口播视频已接通（2026-10-21 小狐狸通道实测出片）**；办公文件生成**已可产出并回传文件中心** | **自动做短视频 ✅**，四条路径均可用：① **AI 生成**（无素材从文字出片）经百炼/通义万相 `bailian_video_generate`；② **脚本渲染成片** `render_video`（本机渲染经桌面端 render worker，见 §三-9）；③ **素材剪辑** `video_trim` / `video_concat` / `video_subtitle`；④ **成片精修** `video_finish`（多段素材一次编码成可发布短视频）。**2026-10-14 合格化**：`video_finish` 补齐**开场大标题（`role=title` 双样式 ASS）+ 画中画/贴纸（`overlays` 锚点+时间窗）+ BGM（强制项）**（真机成片 1080×1920/21.2s，-14.51 LUFS）。**2026-10-17 草稿链**：`video_create_draft` 把编辑计划持久化为**可编辑草稿**，右侧工作台可视化编辑（时间轴胶片条/监视器/路径编辑），`POST /video-drafts/<id>/render` **提交即返回**、Celery 异步执行、工作台轮询收敛；2026-10-18 起渲染引擎补齐**变速曲线 / 光流补帧（minterpolate）/ 17 种转场 / 8 种调色**。**2026-10-19 端到端**：单条消息「学风格 → 建草稿 → 出片 → ffprobe 自检」全自主走完。**「做 PPT/文档/表格」**：代码沙箱（[admin 沙箱配置中心](./modules/10-sandbox-runtime.md)）三后端可用，且**产物已回传**——`execute_code` 执行后回收沙箱内新增文件并入库文件中心「产物/」（`source=artifact`，≤20 个/50MB，失败以 `artifact_failures` 回报模型），**2026-10-19 实测回收成功**（详见 [模块 10 §10](./modules/10-sandbox-runtime.md)）。改图有模型支撑（未实测）。**口播视频（2026-10-20）**：`create_talking_video` 用**用户上传的视频素材 + 文稿**生成口播成片——百炼 `bl video ref` 口型驱动、CosyVoice2 分段配音、ASS 精确时间轴字幕、可选 BGM、应用层「AI 生成」标识；异步任务完成后成品入成品库并回填对话。工具级端到端与真实对话派发均已实测（成片 720×1280/3.67s）；**当前受百炼免费额度限制**（`AllocationQuota.FreeTierOnly`，控制台关闭「仅用免费额度」或充值后可用）。**2026-10-21 小狐狸（WorkAI）通道接入**：新增 `provider=workai`（小狐狸 TTS + 单次对口型），真实链路已出片（1080×1920 / 7.38s / 2.33MB，SRT 字幕 + 「AI 生成」标识，成品入库）；`auto` 在小狐狸凭证存在时优先走它，凭证在 admin 工具凭证 `WORKAI_API_KEY`。⚠️ 上游遗留的 `atlascloud_*` 第三方接入未配置凭证（admin 凭证页显示 `not_configured`），不构成可用能力 |
| 7 | 语音交互（实时/ASR/TTS） | ✅ 真可用（**2026-11-20 双链路**：豆包端到端实时语音全双工 + 串联管线兜底） | **豆包 S2S**：16k 上行/24k 下行流式、模型自动判停与打断、闲聊自答；任务型请求由 `VoiceIntentRouter` 转交 Agent 执行、结果用 `ChatTTSText` 交回豆包播报（实测「查明天北京天气」Agent 联网结果被语音播报）。音色默认 `saturn_zh_female_keainvsheng_tob`（年轻少女），可在 admin 全局控制配置切换；**音色设计**（专属 `S_` 音色）需语音控制台购买资源包，未购买时不可用。配置：`/admin/global-control-config` →「实时语音」，Key 加密入库、只回显 `***` |
| 8 | 设备控制：**桌面端面板直接操作**（回收站/快照） | ✅ 真可用 | 桌面端 IPC → 本机 worker |
| 9 | 设备控制：**对话里让小钰操作电脑** | ✅ 真可用（**前置：桌面端在线**） | §4.1 断链已修复：桌面端登录后注册设备，服务端按账号动态解析 bridge（端到端实测通过）。⚠️ **2026-09-29**：当前 `desktop_device` **无在线设备**、静态回退宿主机端点 refused → **Web-only 环境不可用**；且受 §三-1 工具调用主干影响，对话内触发亦不通。**2026-11-01 执行位置解耦**：Web/手机未选设备=云端（浏览器走容器 worker）；本机文件/终端/电脑控制必须先选设备，后端不再隐式挑默认设备（`ExecutionTarget`，见 [09 §1e.1](modules/09-desktop-client.md)） |
| 10 | 电脑控制"不打扰本机"（后台控制） | ✅ 真可用（**前置：桌面端在线**） | §4.2 已闭环：桌面端主进程托管 cua-driver daemon + 二进制随包分发（实测背景点击不抢焦点/不动真实光标） |
| 11 | 知识库视频素材 | ✅ 真可用 | P2A/P2B 已落地：视频抽关键帧 + 视觉描述、音频 ASR 转写、图片 OCR+摘要，产物写 Segment 并向量化（可被语义检索）；分片上传支持 GB 级素材（流式合并，不整文件入内存）。P3 已补：视频音轨 ASR 转写 + 关键帧留存（`frame_url`）、关键帧视觉向量索引（`video_visual_embedding` 表 + `VisualEmbeddingService`，支持以图搜图与文本跨模态召图）、检索工具分区/媒体类型/标签/相似度阈值过滤、L2 按需解析（视频逐帧视觉详述）。P4 已补：视频轻量剪辑三件套（`video_trim` / `video_concat` / `video_subtitle`，对话内触发、Celery 异步执行、产物存成品库）+ **对话内成片预览**（同步产物由工具返回值携带可播放地址、异步行 Celery 完成后双通道回填，前端内联播放）；`video_trim` 额外支持 `segment_index`（1-based）**按 L1 时间线段落选段**（读 `source=vision_timeline` 段落定位，实现「时间线叙述 → 直接掐段」）。**2026-10-06 补充**：AI 视频生成（`bailian_video_generate`）与渲染成片（`render_video`）已接入同一成品库与对话内预览范式——「文档/素材/文字 → 成片」闭环打通。**2026-10-17/18 补充**：**可视化成片编辑器已落地在右侧工作台**（不再只是「对话内预览」）——多帧胶片条轨道 + 刻度尺 + 播放头 + 画面监视器（拖到哪看到哪）+ 连续播放预览（Canvas 实时合成，rAF 主时钟）+ 时间几何单权威 `ui/src/shared/views/video-plan.ts`（与后端 `ffmpeg_finish` 交叉校验「子弹时间」2.464s 输出一致）；**精细时间轴编辑**已具备。2026-12-16 已补：本地声学说话人分离（`speaker`/`speaker_index`）、ffmpeg 场景切点检测与 `scene_shot` 规划（见 [modules/02-knowledge-base.md §11.22](./modules/02-knowledge-base.md#1122-2026-12-16-第二轮能力补齐19-项全部落地)）；L2 仍按时间窗口密抽，未实现按场景切点选帧 |
| 12 | 我的应用列表 | ✅ 真可用 | `my-apps/ListView.vue` 已接真实接口 `GET /my/apps`；来源为**本人从应用商店添加（fork）**，且**仅展示 `status=published`**（草稿不上架）；对话页复用现成 agent 聊天框，后端 agent = 用户长期记忆 + 应用工具/知识库/上下文。管理员分配应用功能已下线（`AppAssignment` 表与相关权限/审计已移除） |
| 13 | 知识库「外部数据源」弹窗 | ✅ 真可用 | 弹窗已接真实接口；凭证明文落库/回传、授权不落库、级联清理缺失已修复，并新增定时自动同步 |
| 14 | 工作流商店预览 | ✅ 真可用（预览保留） | 预览：`AdminWorkflowsView`「预览」按钮跳转 `admin-store-workflows-preview` → `store/workflows/PreviewView.vue`（走真实 `/admin/workflows/*` 只读接口）。**2026-10-24 清理**：用户端工作流广场与 `/admin/store/workflows` 假上架页已删除——「上架」只写 `workflow.is_public` 且无任何读取点；工作流管理统一留在 `/admin/workflows` |
| 15 | 用户共创 Studio | 已删除（由合伙人分身取代） | `/studio` 占位页已删除，避免「看起来能用的空功能」；创作入口统一到 `/personas`（L0–L3） |
| 16 | 合伙人分身：审核/自定价/版本分发 | ✅ 内部 v1 已落地 | `/personas` 创作（L0/L1/L2/L3）→ 自动/人工审核 → 冷启动 → 按次计费（现有算力，平台抽成 20%）→ 创作者记忆/知识库/Skills 继承 → 版本管理 + 一键回滚（运行时与名称/简介/图标/知识库/开场白一起恢复）；内容板块/对外 A2A/创作者等级/面向购买者的版本分发未实现 |
| 17 | 内容板块（图文/上新/展示） | ⛔ 未实现 | 无后端模型与服务 |
| 18 | 小红书图文生成 | ⛔ 未实现 | 无相关能力 |
| 19 | 生活服务：高德 | ✅ 真可用 | gaode_poi_search |
| 20 | 生活服务：滴滴/美团 | ⛔ 未实现 | 无对应接入 |
| 21 | 手机端 | ⚠️ 部分可用（2026-10-31） | Capacitor/H5 壳 + 会话与执行位置 + 设备远程执行 + **任务化对话（提交后断线继续，run 状态轮询/重连/显式取消）** + 审批中心（待处理 + 小钰动态 + 未读角标）+ 定时任务会话；对话已接图片/语音/产物预览。未做：原生推送 SDK、iOS 出包、设备网关长连接、移动端管理面（知识库/文件/应用/工作台） | `mobile/`、`11-mobile-client.md` |
| 22 | AI + 硬件 | ⛔ 未实现 | 远期 |
| 23 | 首页意图推荐（recommended_agents/tools） | ✅ 真可用 | 已修复：`HomeService._build_intent_recommendations` 复用编排主链路候选收集器真实产出推荐 Agent（`AgentCandidateCollector.collect_by_pools` 按子池+query 打分取 Top3）与推荐工具（`ToolCandidateCollector` + `ToolSelectorService` 关键词/LLM 选择取 Top5）；schema 补全四个字段（此前被 marshmallow 静默丢弃）；前端首页渲染「推荐 Agent / 推荐工具」并可点击发起对话 |
| 24 | AI 助手计费 | ✅ 真可用 | §4.3 已修复：`account_id` 由路由层显式传入，计费真实触发（含单测覆盖） |
| 25 | 资源删除 → 回收站 → 恢复 / 到期销毁 | ✅ 真可用 | 15 种资源类型统一经 `RecycleBinService` 入站（快照 + 可恢复）；留存期：人工手动删 7 天、Agent 代删 30 天，到期由 celery 每小时 `purge_and_cleanup_expired` 彻底销毁并同步删除 `expired` 记录行（单轮上限 200 条）；列表不加载完整快照（`defer(snapshot)`），恢复知识库/文档后异步重建文本与视觉向量。**2026-10-21 新增**：用户可在回收站对待销毁条目执行「彻底删除」（不可恢复、立即释放云端容量）；管理端回收站同步支持主动彻底删除（含 admin-only 资源）；小钰也可调用 `purge_recycle_bin_item`，但该工具登记为逐次确认，必须用户批准。**账号删除 = 入回收站 + 立即锁定**（用户当即无法登录，数据与资产完整保留，留存期内随时可恢复；到期销毁时全量清空账号资产与附属数据，不留孤儿）。架构见 `modules/05-security-risk-decisions.md` §21.1 |
| 26 | 知识库「云端 / 本机」存储位置与设备私有可见性 | ✅ 真可用（2026-10-18 落地，2026-10-19 复验） | 创建/更新知识库可选 `storage_location`（cloud/local）；**本机库 = 设备私有**——写入 `local_device_id`（+ 可选 `local_root` 自定义目录，不改则用默认目录），仅在**该设备的客户端**可见（服务端按 `X-Device-Id` 过滤，其他设备列表不含、直连按 404 处理：`knowledge_mcp_routes` 的 `before_request` 可见性中间件 + `list_user_content_bases(requester_device_id=…)`）。**设计要点**：过滤只作用于「用户面按设备列资源」，**Agent 路径（service 级）不过滤**——手机端等**其他设备控制本机**时，小钰仍能正常读到这些本机内容；云端库则全设备可见。历史遗留本机库由迁移 `c8e2f3a4b5d6` 回填所属设备。 |
| 27 | 存储容量与本地/云端文件中心 | ✅ **Web 容量卡片/统计已落地（2026-10-21）**；桌面本机文件需安装新版客户端 | **统一云端配额**：文件中心与知识库共用 `StorageQuotaService`，云端都计费、本机不占；`GET /space/storage/usage` 新增云端文件中心/知识库/其他 + 本机知识库/设备拆分；`StorageUsageCard` 同时用于知识库详情与文件中心，文案统一“云端存储”。**本机文件中心（桌面端）**：`文档/钰见我本地素材/文件中心` 实时目录，上传=本地复制（不经服务端字节）、打开按路径、移动/删除提示；Web 只列云端。**本机知识库**：桌面端复制到库根后 `local-import` 登记，不扣配额；Web 直传/分片对本地库明确拒绝。**管理端**：`/admin/storage` 新增平台容量统计卡片（云端文件中心/知识库/其他、用户本机/服务器本地、后端分布、Top 账号；不做容量计费）。**2026-10-28 全局容量账本**：`/space/storage/usage` 新增回收站分类 `recycle_bytes`（回收站条目 `size_bytes` 来自迁移 `a7c1e9f2b4d6`）；新增 `GET /space/storage/knowledge-bases` 按库拆分（独占/共享双列，文件中心优先、跨库按最早引用归属）；`StorageUsageCard` 增加回收站行（去清理）与知识库 drill-down 弹窗；回收站页展示单条体积、总占用与账号上限。**账号级回收站上限**（admin「全局控制配置 → 回收站容量管理」，默认总配额 20%/封顶 20GiB/下限 1GiB，可关闭）：超限按最旧优先彻底销毁旧条目，单条超限直接永久删除并释放配额，自动清理写审计；每小时巡检继续收敛，并写 `storage_recycle_auto_purge` 主动动态。**预警与引导**：80% 软提醒 / 90% 高优先级（摘要带回收站占用），配额不足文案引导先清回收站或扩容，删除回执提示“超限已直接永久删除/自动清理了几项”。⚠️ 桌面端需重发；旧客户端自动隐藏本机入口 |
| 28 | 主题跨设备 + 隐私密码 + 小钰代改账号设置 | ✅ 真可用（2026-10-21 落地并接口冒烟） | **主题**写入 `account_setting.theme`，`/account` 返回，前端设置弹窗新增「外观」页签；换设备登录自动恢复。**admin 端主题独立**：使用 `yujianwo-admin-theme` 独立存储与独立状态，仅本机持久化，不写用户账号主题；admin 侧边栏提供浅色/暗色切换按钮，用户端切换不会再把 admin 的 Arco 组件带暗。**隐私密码**为 6 位独立 PIN（PBKDF2，连续 5 次错误锁 5 分钟），设置后记忆图谱/详情/编辑/删除/巩固/摘要必须带 10 分钟 `X-Privacy-Token`；机密记忆确认卡也要求 PIN。**机密记忆**（小钰主动写入的 `memory_type=secret/confidential`，或正文命中敏感正则）写入即 Fernet 加密，图谱/列表只给打码预览，授权详情/召回才解密（系统自动写入路径本期仍为原文 + sensitivity 元数据）；会话消息按同一正则默认打码，「查看明文」验证后展开当前条（展示层隐私，服务端记忆锁另行强制）。**小钰代改**新增 `account_tools`：主题/昵称/头像/邮箱/密码；改邮箱/密码为高风险逐次确认，敏感参数在确认记录/审计/工具卡统一脱敏。**记忆图谱分类点击**修复（curated 节点补 `id` + 历史数据兜底），diary 显示名改为「短期日记」。 |
| 29 | 会话过程工作日志与「活人感」叙述 | ✅ 真可用（2026-10-23 叙述层；2026-12-17 改行式工作日志） | `agent_progress` 结构化 `narration` + Work Log 行契约（`row_id`/`turn_id`/`row_kind`，历史回放读取补齐）；用户面 `ChatWorkLog` 以单行日志呈现「思考 / 回忆 / 计划 / 工具 / 子任务」，按发生顺序交错、点击行展开（不再卡片堆叠与模板旁白）：思考行直接显示模型前言/中文推理摘要或异步摘要原文；记忆行只显示「回忆 N 条」（真实 `user_memory` 脱敏摘要才出现）；工具行显示中文名 + 结果摘要，参数/输出预览/原始结果仅在展开区；失败/停止以状态点+事实字呈现；工具确认/记忆确认与确认卡同屏（默认显示人话计划与风险等级，技术参数折叠）；`request_clarification` 主动澄清（问题与可点选项走 `ChatToolCallCard`，点击即发送）；每批工具结束后异步生成一句整轮口语摘要（独立线程、revision 防乱序、不阻塞主流式）；修复 checkpoint 跨轮 `todo_steps` 重发旧计划；**2026-12-18 补齐人格/记忆表达层**：`prompt_policy.py` 消费 `ConversationProfile.prompt_policy`，主模型系统提示词按「身份与人格（系统知识库原文）→ 表达纪律 → 记忆自然表达 → 操作规则」分层，进度旁白按 `entry_kind` 仅在用户端共享表达纪律（其它入口中性），新增 `user_persona_expression_guidance` / `memory_expression_guidance` 可管理 seed。 |
| 30 | 站点备案信息（ICP / 公安备案） | ✅ 真可用（2026-11-29 扩到全端首屏） | 展示 `赣ICP备2024039481号-5` 与 `赣公网安备36050202000674号`，覆盖**用户登录页、手机 H5 登录、管理端登录页、移动端「我的」、用户首页页脚**（此前只有首页）。**单一配置源**：`global_control_config.site_filing`（前缀 / 编号 / 序号 / 查询链接分离），admin「全局控制配置 → 站点备案」可改，含「ICP 备案序号」字段（`-5` 是主体下第 5 个网站的序号，属备案号组成部分，可清空）。公开只读接口 `GET /site/filing`（无需登录）。写入校验：编号 4–32 位数字/字母（不含短横线，防序号错填）、序号形如 `-5`、链接仅 http(s)。前端渲染唯一实现 `shared/components/SiteFilingFooter.vue` + `shared/hooks/use-site-filing.ts`（拼装规则有单测），接口不可用时回退内置默认。 |
| 31 | 手机远程控制电脑（远程桌面） | ⛔ 未实现（**基础设施阻塞，2026-12-11 决定暂缓**） | 对标 WorkBuddy 5.13.0「远程控制」：桌面端「设置-设备连接」授权后，App 首页进入全屏、手机直接操作电脑桌面，并支持多显示屏切换与防窥屏保（电脑本地黑屏，真实画面只在手机）。**能力盘点**：输入注入（`computer_action` 的 move/click/scroll/type/press/hotkey）与设备授权（`desktop_device` + bridge token + 设备网关）**已具备**；缺**连续画面串流**（现有仅单帧 `screenshot`/`capture`）与移动端播放器/触摸映射。**方案（未启动）**：P0 截图轮询 1~2fps （3~5 天，零新增基础设施）→ P1 WebRTC + TURN 中继（1~2 周）→ P2 多屏/防窥（3~5 天）。**暂缓原因（用户口径，2026-12-11）**：现服务器为 **4H4G3M 轻量云**——3M 上行按 720p@15fps≈1Mbps/会话仅够 ~2 路并发，4G 内存也已被 Celery 锯齿吃满，跑不动。**恢复条件**：带宽/内存扩容，或先验证 P2P 直连占比（同局域网/公网打洞成功可绕开中继流量）；另需评估远程控制类合规（实名/操作留痕/审计）并沿用 Beta 灰测定位（WorkBuddy 上线后亦曾下线再回归）。 |
---

## 四、曾经失效的问题（已修复）

> 这几项曾**文档宣称已实现、实际不通或静默失效**，是"皮套壳子"风险的集中区。
> 下列 §4.1 ~ §4.4 已于本轮全部修复并端到端验证。

### 4.1 【最严重】桌面端 ↔ 服务端 Token 断链（✅ 已修复）

**原现象**：在对话里让小钰操作你的电脑（读文件、改配置、回收站），**实际调用不通**。只有桌面端自身面板点按钮能用。

**原根因**：
- 桌面端启动时用 `crypto.randomBytes` **随机生成** worker/bridge token，仅注入本机 worker 环境变量。
- 服务端要通过 `DESKTOP_BRIDGE_URL` / `DESKTOP_BRIDGE_TOKEN` **静态配置**才能调用。
- **随机值无法与静态配置对齐**，且桌面端**从不向服务端上报 token**。

**修复实现**（登录即设备注册，落地 [desktop-sandbox-routing-plan.md](../research/desktop-sandbox-routing-plan.md) §4.1.1 设计）：

| 层 | 改动 |
|---|---|
| 服务端存储 | 新增 `desktop_device` 表（[desktop_device.py](file:///d:/DEMO/openagent-main/api/internal/model/desktop_device.py)）+ 迁移 `l6a7b8c9d0e1`；token 经 Fernet 加密存储 |
| 服务端服务 | [desktop_device_service.py](file:///d:/DEMO/openagent-main/api/internal/service/desktop_device_service.py)：register 幂等 UPSERT / resolve_bridge 按账号取默认在线设备 / list / revoke |
| 服务端解析 | [desktop_bridge_resolver.py](file:///d:/DEMO/openagent-main/api/internal/service/desktop_bridge_resolver.py)：动态（按账号）优先，静态环境变量回退 |
| 工具层 | `os_file_task` / `os_recycle_bin` / `os_snapshot` / `os_terminal` / `computer_action` 统一经 resolver 解析 bridge；`computer_action` 新增 `requester` 字段并在 [assistant_agent_service.py](file:///d:/DEMO/openagent-main/api/internal/service/assistant_agent_service.py) 注入 `account_id` |
| 服务端路由 | `POST /desktop/devices/register`、`GET /desktop/devices`、`POST /desktop/devices/<id>/revoke` |
| 桌面端 | [device-registry.js](file:///d:/DEMO/openagent-main/desktop/device-registry.js)：持久化稳定 `device_id`、推导桥对外地址（默认 `http://host.docker.internal:9876`）、登录后上报；main.js 在 set-credential 后触发注册 |

**已实测**：容器内经 `host.docker.internal` 可达宿主机回环 bridge（HTTP 实测 200）；端到端（注册设备 → 工具按账号解析 → 命中宿主机 `/control`、`/file` 且 token 正确）全部通过。

### 4.2 电脑控制"不打扰本机"（✅ 已闭环）

cua-driver 后台控制后端**已实现并通过实测**（后台点击时真实光标全程未动、前台窗口未切换，回执 `delivery.mode=background` / `route=synthetic_events`）。本轮补齐了集成三件套：

1. ✅ 桌面端主进程托管 daemon（[cua-driver-host.js](file:///d:/DEMO/openagent-main/desktop/cua-driver-host.js)：`resolveCuaDriverExe` 定位 → `serve` 常驻 → 就绪探测；退出时停 daemon）。
2. ✅ 打包进安装包（[stage-cua-driver.js](file:///d:/DEMO/openagent-main/desktop/scripts/stage-cua-driver.js) + electron-builder `extraResources` → `resources/cua-driver/`；CI 先装再 stage）。
3. ✅ token/设备链路已随 §4.1 打通（worker 由 `COMPUTER_CONTROL_TOKEN` 鉴权，服务端按账号解析 bridge）。

后端选择：`COMPUTER_CONTROL_BACKEND=auto`（默认）在 daemon 可达时用 cua，否则回退 pyautogui（前台全局模拟，会抢焦点）。

### 4.3 AI 计费静默失效（✅ 已修复）

原问题：`ai_service._get_account_id()` 固定返回 `None`，导致 prompt 优化/代码助手/schema 助手的 `charge_for_feature` **永不执行**。
修复：`optimize_prompt` / `code_assistant_chat` / `openapi_schema_assistant_chat` / `mcp_schema_assistant_chat` 四个 classmethod 增加 `account_id` 形参，由路由层传入 `account.id`；已补单测覆盖计费真实触发。

### 4.4 前端 mock 冒充真实功能（✅ 已修复）

- ✅ [my-apps/ListView.vue](file:///d:/DEMO/openagent-main/ui/src/user/views/space/my-apps/ListView.vue)：原整页 9 条硬编码假应用已删除，`loadApps` 改为真实调用 `GET /my/apps`。
- ✅ [ExternalDataSourceModal.vue](file:///d:/DEMO/openagent-main/ui/src/user/views/space/datasets/components/ExternalDataSourceModal.vue)：原新建/同步/解绑全走 `setTimeout` 假成功已删除，改为调用真实 `/external-data-sources` 接口；同时删除不可用的独立页面与路由，弹窗成为唯一真实入口。

后端安全与一致性同步加固（本次随外部数据源接线一并完成）：

| 缺口 | 修复 |
|---|---|
| 凭证明文落库/回传 | 新增 `external_data_source_credentials`（Fernet 加密/解密/脱敏）；落库前加密、调连接器前解密、API 返回前脱敏；迁移 `m7b8c9d0e1f2` 回填历史数据 |
| 授权不落库 | `authorize_data_source` 合并 `auth_config` 并加密落库，避免「先创建后授权」丢凭证 |
| 删除数据源留孤儿 | `physical_delete_external_data_source` 按 `source_type + source_id` 级联清理文档/分段/向量/上传文件 |
| 无定时同步 | 新增 Celery 任务 `run_external_data_source_auto_sync`（每 6 小时，单条失败不阻塞） |
| 未实现类型 | 移除 `enterprise_knowledge`（枚举/工厂/前端/i18n） |
| GitHub 授权字段错位 | `authorize` 兼容 `personal_access_token`，前端合并为 `owner/repo` 单栏 |

---

## 五、愿景与发展路径

### 5.1 终局愿景

**小钰成为全国流量入口**。上下两条生态链同时跑起来：

```text
线下：供应链矩阵（短期无法追赶的壁垒）
线上：AI 生态 + 合伙人数字资产 + 已积累的用户生态（无法被抄走）
        ↓
    完整的万物智联闭环
```

### 5.2 分阶段路径

| 阶段 | 目标 | 关键交付 |
|---|---|---|
| **P1 底座夯实**（当前） | 让已有能力**真正可用**，消灭壳子与断链 | ✅ 设备 token 链路；✅ AI 计费；✅ cua-driver 打包托管；✅ my-apps 接通；✅ 外部数据源硬化 |
| **P2 生态闭环** | 打通合伙人变现 | 分身审核流、自定价、版本分发；内容板块（图文/上新/展示） |
| **P3 入口延伸** | 手机端 + 生活服务 | 手机端上线；滴滴/美团等生活服务接入 |
| **P4 万物智联** | AI + 硬件 | AI 手表/空调/热水器接入；硬件供应商进入供应链矩阵 |
| **P5 流量入口** | 成为全国入口 | 私域直播与小钰联动；生态规模化 |

### 5.3 当前阶段（P1）优先级

> 核心原则：**先让已宣称的能力变成真的，再谈新功能。** 一个能用的功能胜过十个壳子。

1. ✅ 修复设备 Token 断链（§4.1）——"小钰能替你操作电脑"已成立
2. ✅ cua-driver 集成与打包（§4.2）——"不打扰本机"已闭环
3. ✅ 修复 AI 计费（§4.3）——计费已真实触发
4. ✅ 前端 my-apps 接通真实接口（§4.4）——已消灭该壳子
5. ✅ 前端外部数据源接通真实接口 + 后端加固（§4.4）——已消灭最后一个显眼壳子
6. ✅ 工作流商店预览路由修复（§三-14）——预览按钮已接通真实只读视图，死链已清除；2026-10-24 进一步删除工作流商店假上架页与广场残留
7. ✅ 首页推荐池真实化（§三-23）——推荐 Agent / 工具由编排主链路候选收集器真实产出
8. 🟡 Studio 占位页处理：要么实现，要么移除侧边栏入口

---

## 六、文档阅读顺序

| 想了解 | 看哪里 |
|---|---|
| 产品是什么、要做什么、做到哪了 | **本文档** |
| 技术架构与模块设计 | [architecture-design.md](./architecture-design.md) |
| 各模块实现细节 | [modules/](./modules/) |
| 记忆系统设计 | [memory-system/](./memory-system/) |
| 接口契约 | [api/](../api/) |
| 演进任务状态 | [execution-roadmap.md](./execution-roadmap.md) |
