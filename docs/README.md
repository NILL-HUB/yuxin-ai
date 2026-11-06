# 钰见我 文档导航

> 本文档索引当前生效的架构与设计文档。历史执行记录、已完成规划的路线图已移入 [docs/archive](./archive/README.md)，不再出现在导航中；导航内的每篇文档都应与真实代码保持一致（AGENTS.md「架构文档同步」规则强制）。

## 从这里开始

- [**产品总纲**](prd/product-vision.md)：产品形态、功能体系、**经代码验证的落地状态**（含壳子/断链判定）、愿景与发展路径 —— **产品问题的第一入口**

## 项目文档

- [架构设计](prd/architecture-design.md)：核心架构、模块设计、产品形态与生态蓝图
- [App 与 Agent 的边界](prd/app-agent-boundary.md)：App=持久化产品与配置容器、Agent=单次执行体；判定规则、代码映射与反模式（新需求“建 App 还是建 Agent”的唯一口径）
- [主动式 Agent 生态设计](prd/proactive-agent-ecosystem.md)：Personal Agent 本质与五层能力栈（感知/记忆/判断/行动/表达）、逐层现状诊断与断链清单、**推进次序（记忆优先、表达后置）**、记忆系统专项要求、Instinct 对标与本土化、入口与宿主决策、优劣势与警戒线
- [演进任务与执行路线](prd/execution-roadmap.md)：阶段任务与完成状态（唯一仍在维护的 roadmap）
- [扩展性设计](prd/extensibility-design.md)：第三方能力接入机制（工具池/治理/OS 自动化）
- [知识库产品形态设计](prd/knowledge-base-product-form-design.md)：素材中心 / 分级解析 / 容量商业化（KB-P1、KB-P2A、KB-P2B、KB-P3 已落地；KB-P3.5–P3.8 为增量；KB-P4、KB-P5 已完成）
- [记忆写入优化设计](prd/memory-write-optimization-design.md)

## 子模块文档

- [Agent 池与工具池](prd/modules/01-agent-tool-pool.md)
- [知识库双层设计](prd/modules/02-knowledge-base.md)
- [Conductor 编排、执行协调与可观测性](prd/modules/03-orchestration-infra.md)
- [合伙人分身与内容板块（生态赋能）](prd/modules/04-social-creator.md)
- [安全要求与风险决策](prd/modules/05-security-risk-decisions.md)
- [文件存储与对象存储](prd/modules/06-file-storage.md)
- [公共 AI 资源配置](prd/modules/07-public-ai-config.md)
- [OS 自动化与设备 Agent](prd/modules/08-os-automation.md)
- [Windows 桌面客户端（设备 Agent 宿主壳）](prd/modules/09-desktop-client.md)
- [沙箱运行时（admin 统一配置与多后端热切换）](prd/modules/10-sandbox-runtime.md)
- [移动端客户端（APP 标准与落地状态）](prd/modules/11-mobile-client.md)：云端优先的对话入口 + 设备按需；会话列表（云端/设备混排 + 时间分区 + 位置与运行状态徽标 + 排序切换）、移动端专属消息流（图片/语音/产物预览 + 任务详情）、**任务化对话（提交后断线继续，run 状态轮询/重连/显式取消）**、环境选择式新建会话、定时任务会话聚合、**审批中心（待处理 + 小钰动态 + 未读角标）**、新手引导（导航形态/主题）、会话板块（有会话的位置才出现）；**UI、审批/动态与任务化对话已落地（2026-10-31），原生推送/iOS 出包未做**

## 记忆系统

- [概览](prd/memory-system/00-overview.md)
- [数据模型与写入路径](prd/memory-system/01-data-models-and-write-path.md)
- [存储层与读取路径](prd/memory-system/02-storage-and-retrieval.md)
- [巩固引擎、技能池、Policy 层与 API](prd/memory-system/03-consolidation-skill-policy-api.md)

## 接口与规范

- [前端源码三端分区规范](prd/frontend-source-layout.md)：`ui/src` 四块分层（shared/user/admin/mobile）的归属判据、依赖方向与 ESLint 强制规则；**阶段 1–3 已完成（2026-10-25）**——物理分区、admin 专属模块归位、桌面构建排除 admin 与 nginx 管理端白名单
- [RBAC 权限模型](rbac.md)
- [单机 4C4G 部署与资源规划](deployment-single-node.md)：服务裁减清单、渲染资源分配与闸门、内存超卖风险（含实测数值）
- [分销/余额/订单 API](api/commerce-distribution-api.md)
- [A2A 入站协议（JSON-RPC 2.0）](api/a2a-protocol.md)
- [审计日志 API](api/audit-log-api.md)
- [管理端 Agent API](api/admin-agents-api.md)
- [管理员 Agent 工作台 API](api/admin-workspace-api.md)：统一总览/待办/运行记录 BFF、待办类型与决议权限、chat/invoke/schedule 三类 run、移动端远程控制台入口
- [存储容量 API（用户端）](api/storage-api.md)：`/space/storage/usage` 四分类（含回收站）、按知识库拆分（独占/共享）、回收站 `size_bytes` 与账号级上限
- [浏览器会话画面 API（用户端）](api/browser-session-api.md)：`/space/browser-sessions/<conversation_id>` 只读截图与关闭会话；右侧工作台浏览器作业面、按会话归属校验、无会话不新建 Chromium

## 调研与计划归档

- [调研文档](research/)：外部项目调研（Hermes 等）与内部审计快照，结论供参考、不代表当前实现
  - [**记忆召回规模基准（2026-11-05）**](research/2026-11-05-memory-recall-scale-benchmark.md)：对 `qatest2026` 克隆 141→2,961 条记忆实测 `/memory/retrieve`——旧 2.5s 预算下普通查询 p50 2.0–3.6s、外部资讯 p95 3–5.2s，**大量轮次必然超时返回空**；根因是每次召回重复调用 embedding API（1–2s，`CacheBackedEmbeddings` 默认不缓存 query）；开启 query 缓存后 p50 降至 75–160ms，规模 0→3,000 条不恶化；开放式回忆走 Digest 快路径稳定 10–15ms。含方法、限制（未克隆关系边）与对预算/兜底的直接结论
  - [**TencentDB Agent Memory 调研与本系统记忆系统对照（2026-11-05）**](research/2026-11-05-tencentdb-agent-memory-comparison.md)：核实腾讯 `TencentCloud/TencentDB-Agent-Memory`（MIT，`v2.0.1-beta.1`）是「团队级记忆资产中枢」——Chat Memory（L0 对话/L1 原子/L2 场景 md/L3 persona md）+ Skill + Wiki + CodeGraph 四类资产，配透明 LLM 代理（改 base URL 零代码接入）与治理面板；与本系统逐项对照后判定**不同赛道、非替代关系**；最值得吸收：L1 抽取 prompt 四条硬约束（独立完整/归纳合并/背景只读/AI 输出不提取）、记忆生成溯源（prompt 版本+hash+输入输出引用）、「稳定层注入+低层工具查询」分层、工具结果外化+任务图（MMD）上下文卸载、BM25-first 降级；**不建议照搬**透明代理主接入、md 场景文件作主存储、SQLite 单机、LLM 自评 priority。**实测（2026-11-05，真实数据）**：P0-1 长消息独立性 +5.3pp/长度 +24.8%、碎片短消息 +20.3pp（真实收益 8–10%，非 18%）；P1-4 注入分层被证伪（Digest 370 token > 注入 162.5 token、`need_tool=0`），并暴露 **40–47% 查询全链路召不回目标记忆**（数据在库、System 1 短路深检、factual 视图文档漂移）。**其余 P 级实测**：P0-2 原文可追溯 100%/Prompt 链路 0%；P0-3 失效节点 564/演变边 0/Digest 无变化；P1-5 压缩 17.6% 但 `actual` 全 0 不可度量；P1-6 降级策略零调用、静默降级；P2-9 无评估集；归纳出「先度量→修召回→补溯源→再做体验」的闭环顺序，P1-4/P2-7/P2-8 明确不做
  - [**管理员 Agent 自动化工作台调研（2026-11-06）**](research/2026-11-06-admin-agent-workspace-research.md)：盘点管理端 Agent 独立子域（admin_agent/独立会话/三重权限/预算/草稿/定时任务）、5 个侧边栏分组的割裂入口、仅 2 板块 6 动作的执行面、platform 账号承载定时任务导致管理员不可见、五套分散审批、移动端无 admin 分支；列出 MCP 权限绕过、跨管理员定时任务、草稿 apply 无审计等 P0 断链；给出「一级工作台 + BFF + admin_work_item/run + `/admin/m` 移动壳」目标形态与分阶段建议
  - [**小白用户真实走查（第二轮，2026-11-04）**](research/2026-11-04-novice-user-journey-test-2.md)：新号 `novice1104` 从 0 注册 → 0 算力问答 → admin 发卡 → 用户兑换 6,000 算力 → Excel 待办生成/预览全链路；NILL 旧号记忆/旧任务/知识库检索走查。发现并修复**新账号把系统隐私提示当「我记得你…」展示**（P1，已加单测）；记录**零算力无自助充值**、**NILL 自我指涉查询卡知识库检索 2m24s 无答案**、会话标题像内部日志、兑换后侧栏余额不刷新、后台仪表盘资源数疑似为 0 等待复核项
  - [**DeepSeek Super-agent 调研与对照评估（2026-11-03）**](research/2026-11-03-deepseek-super-agent-assessment.md)：核实「Super Agent」为 DeepSeek Harness 团队 2026-10-31 开源的研究原型（非官方产品/框架）；拆解 Source/Trigger/Thread/Eval/Mandate/Ticket/Assignment/Effects 组织层并与本系统逐项对照；结论：**局部已对齐（上下文分层、后果授权、三档主动、投递分级）、组织层缺位**；最值得吸收 WorkItem 工单、Mandate-lite 按工作项授权、统一 Outbox 三件事，同时记下 `autonomous → execute` 无通用执行器、长任务无自动续跑、授权无工作项范围三处断链
  - [**小白用户真实走查报告（2026-11-02）**](research/2026-11-02-novice-user-journey-test.md)：以不懂技术的用户视角走查新账号与 NILL 旧数据账号——注册/充值/卡密兑换/文档生成/记忆回归全链路走通；修复 P0 隐私（标题与记忆明文邮箱密码）、P0 记忆污染（测试任务被当成「你在做抄经视频」）、澄清循环、回答截断、不可点击的充值提示、误导意图卡等 11 项；开放项 9 条（子任务卡状态、重复记忆行、通用工具卡文案、超管创建崩溃等）
  - [**工作流编排板块去留评估（2026-10-28）**](research/2026-10-28-workflow-orchestration-assessment.md)：实测工作流引擎/编辑器约 1.3 万行、真实使用仅 1 个演示（0 版本/0 运行/0 节点执行）；结论：独立「工作流应用 + 编辑器 + 运行体系」不建议保留，推荐降为**带输入输出契约的工作流组件层**（轮胎），由垂直 App（底盘）与小钰（司机）调用；30 天无组件采用则整体删除
  - [**Admin 治理面完整盘点与收敛方案（2026-10-24）**](research/2026-10-24-admin-governance-inventory.md)：按代码+数据库实测盘点 admin 10 组/45 项菜单与全部治理表/门禁；确认 4 处“配了不生效”（成本策略页写死表、工具治理审计读死表、工具治理 3 个死字段、Agent 池 enabled/health/cost 字段不参与路由）、5 层工具风险/确认重叠、85 个可授权权限中 80 个无执行体、17 个编排开关中仅 4 个全局生效；给出「治理中心 / 模型与路由 / Agent 与池」三平面收敛方案与「只读审计 → 草稿提案 → 低风险自治」的 Agent 治理路线
  - [**「看起来能用、实际未接线/未被消费」清查（2026-10-24）**](research/2026-10-24-dead-wiring-and-unconsumed-inventory.md)：按代码+数据库实测六类问题——6 个建议删除的后端零调用模块、16 个前端孤儿文件、6 组假面板/假开关（成本策略页空转、工具审计死表、工具治理 3 字段、工作流商店假上架、Agent 池双源、Studio 占位入口）、7 组无产品入口能力、3 组半成品链路（补全型应用/深度思考二阶段/工作流广场）、9 处死表死字段与数据残留（7 张旧知识库空表、`tool_invocation_audit` 0 写、`agent_metadata` 旧键、内置工具重复行、22 个未注册 feature key）；给出删除/接线/保留判据与分阶段计划
  - [**Agent 接入 QQ/微信/社媒平台技术路径调研（2026-10-23）**](research/2026-10-23-social-im-agent-integration-survey.md)：四条获取通道（官方 API / UI 自动化 / Hook 注入 / 协议逆向）的能力-风险光谱与具体限制数字；微信 2025-04-30 专项打击后 hook 生态**集体退潮**（WeChatFerry 归档、Gewechat 停维、wxauto4 停更）而 QQ 侧 NapCat/LLOneBot 仍活跃；社媒「自己点赞评论」实测 45 秒间隔仍 2–3 天封号；Agent 侧六个真问题（三层作用域 / 触发预算 / 流式适配 / 多模态 / 群聊注入 / 人格配置）；**2026-10-24 重大修正：微信个人号 1 对 1 已有官方通道 ClawBot（iLink，扫码绑定、24h 窗口/10 条额度/一号绑一 Bot），QQ 有免审核「龙虾 Bot 快速通道」**；**本仓库现状对照**——公众号被动回复与桌面端带登录态抓取方向正确，缺 QQ/企微消息通道与社媒写操作
  - [**实体消解（EntityResolver）批量数据集评估（2026-10-22）**](research/2026-10-22-entity-resolution-evaluation.md)：81 个活跃实体、441 对名称相似候选——**实体无向量导致融合分上限 0.7（阈值 0.75），当前实现永不合并**；名称相似误报高（Top 10 中仅 3 对真别名）；结论：**当前形态不应接入**，重做需先补实体向量、别名评估集、候选审核与可回滚
  - [**端到端验收与交付报告（2026-10-19）**](research/2026-10-19-delivery-verification-report.md)：以「桌面端在线」为环境重跑全链验收——**14 项用例 PASS 14 / FAIL 0 / SKIP 0（164s）**，并实测用户核心场景「一条消息：学风格 → 建草稿 → 出片 → 自检」；本轮修掉 7 个断点（档位模型仍指过期 key、本机 PATH 缺随包 ffmpeg/ffprobe 致自检中断、成片结果不带时长/分辨率、文件中心产物重名静默消失、打包 stage 卡死、Celery 跑旧码、安装版 worker 过旧），并给出**开始试之前必读的边界**（单会话 / 记忆复用草稿 / 桌面端在线 / 迭代上限）；**验收快照，能力现状以 product-vision 与各模块文档为准**
  - [**「极智 C 盘清理」逆向记录（2026-10-19）**](research/2026-10-19-cpanx-cleaner-reverse-engineering.md)：规则库逐字节位移密码解密（`rubbish.dat`/`scrule.dat` 结构与软件清理规则）、引擎内置路径与真实扫描结果库（32.9 万条）交叉确认的清理范围清单、**软件搬家（robocopy /E /COPYALL + 原路径 junction）与磁盘整理（自研碎片引擎）的实现证据**、本平台**独立实现**的落地边界（pagefile/WinSxS/DriverStore/.NET 映像只报告不删除；不实现自研碎片引擎，改封装官方 defrag）；**调研快照，实现见 08-os-automation**
  - [**文件预览与编辑：实现完整度评估与选型调研（2026-10-19）**](research/2026-10-19-file-preview-and-editing-assessment.md)：按用户场景实测「产物落地 → 会话内右侧边栏预览/修改」全链——**预览组件齐备，但工作台 file/image/image_edit 面板零生产打开入口、文件中心点击是 window.open 新标签、办公三件套与文本无编辑能力**；顺带修复 admin 文档预览根因（**COS 桶无 CORS**——文档预览组件用 fetch 被跨域拦截、媒体用原生标签不受限，故表现为「只有媒体能预览」；已配置并三重验证）；选型实测（Luckysheet 已归档、Univer 导入导出收进 Pro、tui.image-editor 已归档、pdf-lib 停滞、WPS WebOffice 公开定价 750 元/月+并发、ONLYOFFICE 自部署需 4GB 独立服务）与分层建议（预览保留自研补接线 → 文本/PDF 轻改增量 → 完整编辑先官后动）；**调研快照，实现见 [06 §17.15](prd/modules/06-file-storage.md)**
  - [**口播视频（数字人）能力：选型评估与落地（2026-10-20）**](research/2026-10-20-talking-video-api-assessment.md)：回答「口播（而非素材拼接）用哪个 API、GPU 租赁是否划算」——**结论：现阶段 API 直调**（自建 MuseTalk+0.3 FTE 盈亏平衡 ≈4,700 条/月，月产 >5,000 条才划算；云 GPU 贵 4–5 倍）；主链路用**已有百炼凭证**（`bl video ref`：用户视频/照片 + 音频 → 口型驱动；实测 1080×1920/30fps、约 2 分钟/段、水印可关）；备选腾讯云 2D 数字人（≈3.3 元/分钟）/火山 OmniHuman（1 元/秒）；**已落地** `create_talking_video`（分段 TTS→并发口型生成→裁齐→拼接→ASS 字幕→AI 标识→转码→成品库；api 镜像补 ffmpeg），工具级端到端与对话派发实测通过，受百炼免费额度限制（FreeTierOnly）需控制台处理
  - [**视频生产链路外部工具调研（2026-10-15）**](research/2026-10-15-video-production-tooling-survey.md)：GitHub 开源视频生产工具盘点（**两轮**：通用型大项目 + 细分领域深挖，stars/license 逐个复核）；四档结论——**直接接入**（免费素材源 Pexels/Pixabay、**小红书图文创作**、剪映草稿导出）、**设计借鉴**（声音分工 `audio_owner`+先剪后配、交付 QC 量化、切片高光/弹幕热度、消重矩阵）、**零成本试用**（MoneyPrinterTurbo/video-recap-skills 可作 skill 导入）、**明确不建议**（本地生成模型/Remotion/数字人）；**§11 源码级实现蓝图**——逐项目读源码后提炼的"我们自己怎么写"方案（弹幕信号三条防伪算法、hotclip 信号→EDL→执行 与我们 plan 驱动的同构性、图文卡片模板/校验重写清单、剪映草稿中间时间线设计、多平台发布选择器）；**§11.5 剪映生态三层工具矩阵**（①草稿文件生成 ②原生引擎 headless 如 jianying-headless ③API·skill 化）与拓展项定位——**一站式出片为主，操控剪映仅作进阶拓展（收录不排期，含启用四条件）**；**调研结论，未实现**
  - [**Windows-MCP 接入记录与能力评估（2026-10-13）**](research/2026-10-13-windows-mcp-integration.md)：CursorTouch/Windows-MCP 以「宿主机 HTTP server + 平台 DB 级 MCP provider」接入的架构与实操；20 工具能力矩阵（WaitFor/Registry/Process/Clipboard/Notification/DisplayInventory 为自研缺口）、无沙箱全权限风险、桌面端托管的生产化路径；**同批修复 MCP 管理链路 4 处既有断链**（admin 创建/导入缺 account、明文 headers 解密失败、表检查恒 False、sync 不回填 tool_names）
  - [**AI 支付生态接入评估**](research/2026-10-02-ai-payment-ecosystem-access-assessment.md)：微信 AI 支付（SkillHub/SkillPay）与支付宝 Agent Pay 的准入门槛、技术集成路径、合规边界，以及钰我见「供给侧接入」落地建议（调研结论，未实现）
  - [**用户视角全链路测试审计（2026-10-11）**](research/2026-10-11-user-perspective-e2e-findings.md)：以普通用户视角实测全链路（问答/联网搜索/记忆/定时任务/图片上传）+ admin 联动维护；**全部缺陷已修复闭环**（三轮实测驱动）——审批 500（P0）、视觉链路两层断链、当前轮图片未进模型、**checkpoint 历史图片累积导致上游 400**、Agent 定时任务工具、**平台侧文档导出工具**、**图片编辑产物回传/挂载**、env 覆盖 admin 配置、画像库 Cypher 注释致静默失效、admin Agent 授权 500 与工具清单丢字段、结构化输出 400 探测、非法编码 400、审批文案用户化
  - [**能力可用性与用户链路体检（Web 环境）**](research/2026-09-29-capability-and-user-path-audit.md)：**当前最优参考**——Web 环境「真能干什么/不能干什么」、云端与本地客户端依赖矩阵、生产就绪度缺陷清单与修复路径（含真实用户链路实测）
  - [渲染架构与多租户扩容方案评估](research/render-distribution-and-multi-tenant-scaling.md)：渲染算力成本模型、官方分布式方案、桌面端本机渲染可行性（设计稿）
  - [配置治理：admin 统一化审计清单](research/config-inventory.md)：env 读取点分级（已修复/死代码/合理保留/待评估），存储 configs 接入入口；**F 节（2026-10-11）**记录 env 覆盖点清理（视觉/超时/转写优先级反转）、`runtime_limits` 收编、死 env 清理与未迁项待办
- [已完成计划的归档](archive/)：已落地的 roadmap / 执行历史 / 计划与规格（orchestration / knowledge / admin-refactor / memory-system execution / superpowers-plans / superpowers-specs / research-completed）
- [superpowers plans & specs](superpowers/)：**仅保留尚未落地或仍在途**的实现计划与规格
  - [**记忆系统闭环与抗退化设计（2026-11-05）**](superpowers/plans/2026-11-05-memory-closed-loop.md)：**P0 已落地**——召回预算分档（开放式 10s/普通 6s/外部 5s，按启动时刻起算）、query embedding Redis 缓存（实测 p50 秒级→75–160ms）、超预算返回已就绪 Digest、`memory_recall_timeout_total` 与 `/memory/health.recall` 快照；P1 在途：热集合硬上限+强制冷归档、容量快照、按 p95 自适应预算、阶段级 deadline、embedding 故障切换；P2：评估集/索引重建/冷数据 TTL
  - [**冷存储独立桶与管理端记忆图谱（2026-11-05）**](superpowers/plans/2026-11-05-cold-bucket-and-admin-memory-graph.md)：**已落地**——`/admin/storage` 配置独立 COS 冷桶（cold_bucket/region/storage_class/prefix，未配置回退主存储）；旧格式记忆一次性归一（删 25 条不兼容旧摘要、回填 615 条 raw/314 条 Episode/755 行 PG）；`/admin/memory` 按「我的记忆/用户账号/我的 Agent」可视化记忆图谱（memory:read/manage）
  - [**管理员 Agent 自动化工作台实施计划（2026-11-06）**](superpowers/plans/2026-11-06-admin-agent-workspace.md)：**已落地（仅移动端）**——手机远程控制台 `/admin/m`（总览/待办/Agent 权限/对话/任务/我的）+ 独立管理员登录页 + 旧桌面入口重定向；`AdminWorkspaceService` BFF、`admin_agent_run`/`admin_work_item`、draft 增列；P0 安全修复（MCP 过滤/定时任务归属/草稿审计）；只读板块 app/workflow/audit/memory。**未做**：admin WS 实时房间、原生推送、职责分离开关、ops 巡检 Agent
  - [**脑启发记忆架构（2026-11-05）**](superpowers/plans/2026-11-05-brain-inspired-memory-architecture.md)：**已落地**——`EncodingPolicy` 单点编码闸门（非显式高情绪/损失事件也进长期记忆，丢手机实测 milestone）、`RetentionPolicy` 单条连续遗忘曲线（删除 7 天半衰期第二套）、milestone 永久保留+时间线置顶、cold 命中再巩固升热、当前画像时间加权 + `ProfileAsOfService` 历史画像（「三年前的我」）
  - [**记忆遗忘与时间线（2026-11-05）**](superpowers/plans/2026-11-05-memory-forgetting-and-timeline.md)：**已落地**——冷层可深召回（显式回忆/首轮不足时第二段 cold-only，标注「较早记忆」）、遗忘曲线校准为 hot≈7 天 / warm≈7–92 天 / cold≈92 天+、显著性调制衰减（relief 0.5）、日记 raw→daily→weekly→monthly 四层（monthly 永久）、`DiaryTimeline` 按 `day` 时间窗读取（实测「我昨天做了什么」0→昨日摘要）、按 kind 分层清理
  - [**工具获取与治理提案（2026-11-05）**](superpowers/plans/2026-11-05-tool-acquisition-and-governance.md)：**P0–P2 已落地、P3 部分落地**。实测工具真实可用率仅 54%（名义 294 → 严格可用约 160；MCP 候选 23 个、验证可用 0），归因为来源/目录/实例/使用四层断裂而非数量不足；已落地：全来源 `tool_id` 精确注入 + 策略唯一约束、`tool_usage_daily` 日聚合（ToolRanker 55% 权重不再是常量）、`mcp_tool` 成为 MCP 候选唯一事实源、候选可达性门禁（254→213）、治理 CRUD 审计、三层淘汰 `ToolLifecycleService`（目录 stale / 实例连续探测失败 / 使用 30 天告警·90 天下架）、`tool_source_catalog` + 官方 MCP Registry 同步（实测 99 条/2 页，只存元数据）、`capability_gap_event` 双落库、`tool_acquisition_proposal` 四档审批（A/B 自动+观察期、C 人工，**不设配额，关键词+语义防重命中即拒**）；未做：统一 admin 审批收件箱、淘汰阈值接 `global_control_config`、目录多源聚合、前端淘汰面板
  - [**Super-agent 六块短板补齐实施计划（2026-11-03）**](superpowers/plans/2026-11-03-super-agent-gap-closure.md)：按既有架构补齐事件源/判断/授权/工作单元/副作用/注意力——**已落地** WorkItem 三表与四类执行记录接线、Mandate 授权快照与恢复前复核、Effect `deliver/launch` 队列、7 类内部事件 Source 注册表、模型研判 + observe、Attention 字段/排序/审批页工作项页签；迁移到 `w3c4d5e6f7a8`，127 项后端测试 + 25 项缓存测试 + UI type-check 通过；**明确偏差**：Effect 未接 reply/relay、ActionExecutor 不做（autonomous 仍降级 confirm）、task_session 不自动重跑、外部事件源未接
  - [**右上角任务坞与挂起/终止实施计划（2026-11-04）**](superpowers/plans/2026-11-04-task-dock-suspend-resume.md)：复刻 ZCode 右上角任务栏——会话标题卡右上角 `TaskDock` 聚合主任务/子代理/终端后台任务/待审批；`RunningTaskService` 是查询与操作唯一分派点；挂起语义分层（主任务/子代理协作式暂停、终端 psutil 进程树挂起），终止按对象分派（stop_chat / 整轮取消 / exec_kill）；**P1–P3 已落地（2026-11-04）**，真机验证待桌面端 worker 与 Web API 重启
  - [**模型缓存命中率优化实施方案（2026-11-03）**](superpowers/plans/2026-11-03-prompt-cache-hit-optimization.md)：先校正前提（不同 Agent 用不同模型本身不伤命中率，真正归零的是「同一上下文换模型」与「同模型下前缀被改写」），分 L0 度量（修 `input_token_details.cache_read` / 前缀指纹 / 命中率报表）→ L1 稳定前缀（记忆与时间移出 system、工具目录静态化、工具数组固定排序、技能正文不插 SystemMessage）→ L2 历史 append-only（分段边界锚定替代滑动窗口）→ L3 模型亲和（会话钉模、子任务显式绑定优先于 LLM hint、fallback 结果持久化）→ L4 Anthropic `cache_control` 断点 → L5 跨会话共享前缀；含验收指标、回归守卫、风险取舍与单一权威入口表；**P0–L2 与 R1–R6 已落地（2026-11-03）**——含技能正文改拼用户消息、MCP 快照仅异常项、ReACT 真实用量、Anthropic 显式断点、跨会话共享审计；**L3 已按评估落地两项**：子任务显式绑定优先于 LLM hint、跨模型 fallback 后原模型 60s 冷却；**会话钉模不做**（收益≈0 且会让改绑定不生效）
  - [会话上下文治理与嵌套任务会话（设计规格）](superpowers/specs/2026-10-29-session-context-and-nested-sessions-design.md)：把会话上下文从「消息列表裁剪」升级为**有预算/分层/持久化边界/生命周期**的上下文编排器（系统/任务态/长期记忆/分段摘要/近期原文/工具结果六层，压力触发压缩、事实台账、跨段召回、checkpoint 治理、三重熔断）；同时把子代理从「一轮 SSE 里的临时任务」升级为 `task_session` 持久投影，默认 inline、长任务按需 detach 为子会话，并给出列表/记忆/计费/回收站/权限/检索/工作台的 7 条隔离硬约束；**P0–P5 已落地（2026-10-29），真实 1000 轮 soak 延后**
  - [会话上下文治理与嵌套任务会话（实施计划）](superpowers/plans/2026-10-29-session-context-and-nested-sessions.md)：P0 止血（摘要截断方向、token 锚点、checkpoint TTL、microcompact、复合索引、请求级数据保留）→ P1 单一权威 ContextOrchestrator（收编 5 处并行裁剪 + admin 预算配置 + 账本）→ P2 分段摘要与事实台账/跨段召回 → P3 工具结果分档折叠与 artifact 回读 → P4 task_session 投影/只读详情/按需 detach/边界过滤 → P5 压测与收尾；**P0–P5 已落地（2026-10-29），真实 1000 轮 soak 延后**；向量召回、子会话计费 roll-up、detach 后实时改跑子会话为后续项
  - [推理强度取代深度思考模式](superpowers/plans/2026-10-28-reasoning-effort-replacement.md)：删除 `ExecutionMode.DEEP_THINKING` 与 `needs_deep_thinking`/`confirm_deep_thinking`/`enable_deep_thinking` 布尔开关，指挥官与任务分类器输出 `reasoning_effort`（none/low/medium/high/max），计划与子任务均可携带；执行层 max 档启用 DeepThinkingAgent、其余走普通 Agent，LLM 按模型能力注入 `reasoning_effort`；成本策略/模型分配/调试与 A2A 入口统一改走强度字段；**已完成（2026-10-28）**
  - [存量兼容补丁清理](superpowers/plans/2026-10-28-legacy-compat-cleanup.md)：按「离线开发模式禁止旧数据兼容分支」清理业务兼容层——先删死导入/兼容转发/过渡补丁（P0），再按「计费模型池 → 知识库双结构 → 记忆 → 账号令牌 → 应用与工作流导入导出 → 其余分支」逐模块删除旧数据/旧字段/旧客户端兼容并同步改调用方与测试；迁移脚本作为一次性独立迁移保留（迁移图单 head）；不包含前端文案减法与巨型文件拆分；**已完成（2026-10-28）**
  - [全局容量云盘 + 回收站计量与按知识库拆分](superpowers/plans/2026-10-27-global-storage-disk-and-recycle-accounting.md)：把现有**全局** `StorageQuotaService` 从“只有知识库总占用可见”扩展为“云盘式四分类账本”（逻辑统计分类，不是 COS 桶）——新增回收站 `size_bytes` 计量（主文件/帧/整库文档，排除本机文件）、`/space/storage/usage` 新增 `recycle_bytes`、按知识库拆分的“独占 + 共享”双列与卡片 drill-down；**账号级容量管理已定**（回收站上限 = min(总配额×20%, 20GiB)，最旧优先自动清理，可 admin 关闭）；同时修复三处断链（到期记录自动清理、列表不加载完整快照、恢复后重建向量）；**Phase 0–3 已落地（2026-10-28）**——迁移加 `size_bytes`、`recycle_bytes` 分类、按库拆分接口与卡片 drill-down、回收站占用/上限 UI、admin 配置板块、超限自动清理与审计、每小时巡检、80%/90% 预警、自动清理主动动态与超限引导；Phase 4 文档已同步，UI 已重建待视觉验收
  - [Admin 治理面收敛与「内部可信模式」实施计划](superpowers/plans/2026-10-24-admin-governance-consolidation.md)：把 admin 治理入口收敛为「治理中心 / 模型与路由 / Agent 与池」三平面；先移走 4 处“配了不生效”（成本策略空转、工具审计死表、工具治理 3 个死字段、Agent 池路由无关字段），再合并 17 个编排开关（引擎二选一 + App 池治理模式四选一，6 个旧编排回退项按引擎依赖展开），认证/分销归位；`internal_trusted` 预设只隐藏/折叠当前部署用不到的旧编排与 App 池治理门，保留 RBAC/审批/审计/静态红线/预算，可逆且不自动改安全开关值；Agent 自动化按「只读审计 → 草稿提案 → 低风险自治」推进；**已定稿（2026-10-24），待排期实施**
  - [死接线 / 未消费清理与治理收敛实施计划](superpowers/plans/2026-10-24-dead-wiring-and-unconsumed-cleanup.md)：按「先删零调用、再收假面板、后补有价值入口」推进——P0 处理成本策略空转页、工具治理审计死表/3 个死字段、工作流商店假上架、Agent 池双源、Studio 占位入口；P1 删除 6 个零调用后端模块与 16 个前端孤儿文件、3 条 Agent 定时任务兼容别名、补全型应用/深度思考二阶段/工作流广场三条半成品链路；P1 数据迁移（`agent_metadata` 旧键、内置工具重复行、7 张历史空表、22 个未注册 feature key）；P2 接线路由日志留存+脱敏、审批洞察、MCP 探测、OpenAPI 导入、路由策略变更预览/应用/回滚、应用导入导出；P3 新增死接线审计脚本与 allowlist；**已完成（2026-10-24）**
  - [QQ/微信作为小钰收发窗口实施计划](superpowers/plans/2026-10-24-qq-wechat-im-channel.md)：用户扫码绑定**自己的** QQ 龙虾 Bot（官方免审通道，1000 条/天主动额度）与微信 ClawBot（官方 iLink 接口，24h 窗口/10 条额度本地预判）→ IM 里 1 对 1 给小钰发消息安排任务，结果回报到同一会话（后台任务终态 + 主动动态经 `ProactiveDeliveryService` 新通道投递，超窗显式降级站内）；新表 `im_channel_binding`（account 维度、凭证走 `tool_credential_encryptor`）、独立 `im-gateway` 进程（entrypoint MODE 分发）、收信统一走 `assistant_agent_service.chat()`；分期 P1 QQ MVP → P2 ClawBot → P3 主动回报 → P4 审批回流/订阅通知兜底（评估）；**待审核（2026-10-24）**
  - [小钰会话进度与异步执行改造计划](superpowers/plans/2026-10-22-agent-progress-and-async-execution.md)：用户面「在跑什么/跑到哪/跑得怎么样」+ 子代理/终端/沙箱并行与异步串流；**阶段 1–2 已落地（2026-10-22）**——阶段 1：进度契约 v2（`summary/tool_kind/command/cwd/exit_code/output_preview/同批字段`，零迁移）+ 终端/沙箱卡 + 任务总览条 + 子代理步骤摘要；阶段 2：worker `/exec_stream`（NDJSON）→ 桥透传 → `stream_host_worker` → 终端卡「实时输出」（partial 帧 ephemeral 不落库，真机实测 6 条 partial + DB 0 行）；**阶段 3a：后台任务 `/exec_background`/`status`/`kill` + 终端卡后台徽标/停止按钮/实时输出**；**阶段 3b：终态补写消息 + 前端 2s 轮询 + 「继续处理」一键续跑（真机：本轮结束后任务完成仍能落库/刷新可见）**；**阶段 4a：只读检索工具同批并行（ThreadPoolExecutor + app context，barrier 单测证明并发、结果按原序回填）**；自动续跑、阶段 4b（事件信封/子代理子会话/硬取消）**未实现**
  - [列表分页与滚动条统一实施计划](superpowers/plans/2026-10-21-list-pagination-and-scroll-unification.md)：实测 admin 端 24 个视图各写一套 `<a-pagination>`（38 处翻页 handler、14 处页大小 handler）、用户端 4 个列表无分页、73 处 `scrollbar-w-none` 隐藏滚动条；处置为收敛到**单一权威入口**——`usePagination`（状态机 + 本地分页切片）、`AppPagination`（统一分页条）、`AppPageScroll`（统一页面滚动壳 + 可见细滚动条）；接入范围含 admin 全部列表、审批中心（后端 `/tool-confirmations` 补 `current_page`/`page_size`）、我的应用与会话搜索本地分页；**已落地（2026-10-21）**
  - [文件编辑体系（手动 + 小钰改）实施计划](superpowers/plans/2026-10-19-file-editing-dual-channel.md)：在《文件预览与编辑评估》之上补齐编辑体系——**双通道**（编辑器手动改 / 「让小钰改」，同一条当前版本，复用视频草稿 `emit('compose')` 范式）、**双快照版本模型（P1 已拍板）**（任一时刻只留"原始版本 + 最新版本"两份；`file_center_entry` 加 `original_upload_file_id` 回滚锚点；`base_version` 乐观锁防小钰覆盖用户手动改动；小钰只读最新版本）、**配额结论**（文件中心所有写入已复用 `StorageQuotaService`——与知识库同一服务同一权益键，无需新机制；补容量展示）、**执行位置**（平台侧编辑引擎为主路径；沙箱仅备用且永远"每次调用即建即毁、不承载状态"；"未确认可用"是版本状态而非存储位置）；阶段 0 预览接线 / 阶段 1 双快照底座与文本编辑闭环 / 阶段 2 小钰改（`read_document`/`edit_document`）与 xlsx·pptx 扩展 / 阶段 3 完整编辑产品决策；**评审中（2026-10-19）**
  - [模型池/工具池收敛 + 需求澄清先行](superpowers/plans/2026-10-19-model-and-tool-pool-convergence.md)：回答「为什么工具申请 20+ 次、单轮能跑十几分钟」——实测归因（**不是断链**：197s 轮工具仅 12s、804s 轮终端搜盘占 571s）+ 模型池三层表与两条解析路径的**三个已确认问题**（主模型写死 tier=3 覆盖 feature 绑定、模型池「回退模型」字段运行时不消费、解析不缓存）+ 工具池**可见性不足/无申请记忆/多智能体放大**；处置分级：**P0-1 需求澄清先行（已落地）**、P1 主模型绑定与工具可见性、P1-2 回退字段下架或接线（待拍板）、P2 解析缓存；**P1+ 待评审后再动手**
  - [右侧「工作台」面板 + 出片草稿化](superpowers/plans/2026-10-15-right-workbench-and-video-draft.md)：把「右侧工作台」从设计取向落成实现（**通用容器 + 可注册作业面**，第一个作业面=出片草稿），并把一键出片**工具化/碎片化**为「创建草稿 → 查看/路径编辑 → 渲染」链路——**草稿 = 持久化的 plan**（复用 `normalize_plan` 唯一 schema 与既有渲染引擎），编辑用**路径原语**（set/append/remove/move，精确到单条字幕/单段 in-out/BGM 增益），版本化可回滚；Phase 1 含表/服务/工具四件套/HTTP API/前端容器与草稿工作台（时间轴只读 + 参数面板编辑），Phase 2 拖拽编辑/低成本预览/video_finish 收敛；**已落地（2026-10-15）**：真机冒烟通过（create→edit→render→rollback）；前端容器 + 四类作业面（出片草稿完整时间轴/文件预览/图片查看/图片编辑）
  - [手机端遥控与多设备协作设计](superpowers/specs/2026-10-03-mobile-remote-control-multi-device-design.md)：手机端精简遥控面（设备自动发现/显式选设备/任务卡/审批/系统级推送）+ 设备网关（子项目 B）+ 执行位置路由 + 审批挂起-复活模型 + 消息准入三途径；**设计稿，未实现**（推送已定：友盟+个推双通道 admin 热切换）
  - [手机端遥控 P0 实施计划](superpowers/plans/2026-10-03-mobile-p0-device-list-and-binding.md)：设备管理接口、会话级设备绑定与按设备解析 bridge、设备定向推送房间、设备列表页、Capacitor 壳与遥控面骨架；**P0 已落地（2026-10-04）**——系统推送、设备网关（WS 下行）与审批挂起待 P1
  - [设备网关 P1 实施计划](superpowers/plans/2026-10-04-device-gateway-p1.md)：云端→设备常驻下行通道（`/device` 命名空间 + bridge_token 鉴权 + Redis 关联等待 + 设备 HTTP 回传 + `gateway_mode` 路由）；**服务端与桌面端已落地（2026-10-04，默认 off）**——真机冒烟与系统推送/审批挂起待后续
  - [系统推送接入（个推主/友盟辅）骨架计划](superpowers/plans/2026-10-04-push-channel-skeleton.md)：推送配置（单行 JSONB + 凭证加密掩码）、Provider 适配器与主备自动切换、令牌注册接口、调度结果事件接线；**服务端已落地（2026-10-04）**——移动端 SDK 与厂商资质并行推进
  - [审批中心与挂起-复活（阶段 1）计划](superpowers/plans/2026-10-04-approval-center-stage1.md)：创建即通知（WS+系统推送深链）、决议多端收起、到期兜底只取消不继续、`/approvals` 审批中心；**阶段 1 已落地（2026-10-04）**——阶段 2（Agent 真正挂起-复活）契约已预留，未实现
  - [用户侧统一文件中心（虚拟目录树）设计](superpowers/specs/2026-09-30-user-file-center-design.md)：用户可见的文件目录树管理面 + 可被 Agent 使用的 `file_center` 工具集（阶段 1 已落地；阶段 2 服务端已落地、桌面端 UI 与互传未做；阶段 3 外部云盘未实现——见 §10 落地状态）
  - [L2 全模态（说话人切分/OCR 块）实现计划](superpowers/plans/2026-09-24-kb-l2-omni-diarization.md)：未实现
  - [Qwen 多模态插件 + 助手 Omni 计划](superpowers/plans/2026-09-24-qwen-mm-plugins-assistant-omni.md)：未实现
  - [管理端 Agent 治理设计](superpowers/specs/2026-09-15-admin-agent-governance-design.md)：P1–P5 核心已落地；`apply_draft` 前端页、`verify_principal_token` 消费方、`EntityResolver` 接线三处仍未闭合
  - [文件中心 × 知识库：产物可检索化](superpowers/plans/file-center-knowledge-fusion.md)：在既有分工（D2 互见只读）之上补「生成产物自动入『我的资产』知识库 → 可被 Agent 检索」；**方案设计，未实现**（D2 亦未落地）
  - [短信审批通道实施计划](superpowers/plans/2026-10-14-sms-approval-channel.md)：腾讯云短信作为「审批决策通道」（下行模板化审批通知+短码、上行 Y/N 决议与自由文本注入、四重门控与 24h 频控、审批页开关默认开可关）+ 注册强制手机号开关（默认关）；**代码侧已落地（2026-10-14，B1–B3）**——余腾讯云开通/模板报审（交互文案先试审）/回调 URL 与 admin 配置/前端注册表单手机号字段等上线前置；**当前已挂起待评估（未配置即停机：就绪判据=provider+通知模板，未就绪三层全静默）**
  - [搜索供应商联邦接入与智能路由计划](superpowers/plans/2026-10-10-search-provider-federation.md)：搜索供应商纳入模型池（`model_type='web_search'`，配置/价格/优先级）+ KEY 池凭证（额度/熔断/轮换复用）+ 按次计价能力（`price_per_call`，模态模型同受益）+ 用户按次计费（`feature_key='web_search'`）；**两步方案已落地（2026-10-10）**——博查已实战计费、6 家供应商 seed 完毕、凭证迁移完成；仍待做：8 个模态模型按次价格数值定档、百度/火山/腾讯云三家实装

> **归档判定**：计划/规格对应的功能已落地，或已被后续方案取代、或对应模块已下线，即移入 `docs/archive/superpowers-plans/`、`docs/archive/superpowers-specs/`，避免留在外面误导 Agent。当前仍留在 `superpowers/` 的均为未完成/在途项。
> **2026-10-03 归档**：CLI 工具池（source_type=cli）、管理端 CLI 管理页相关 2 计划 + 2 规格，以及 MCP 配置表单化（批次 1）设计，均已落地并归档（见 `archive/superpowers-{plans,specs}/`）。
> **2026-10-04 归档**：用户文件中心前端翻新 + 统一按钮组件（AppButton）与主题贯通修复（已落地；文件中心 spec 本身仍留在 `superpowers/specs/`，因阶段 2 桌面端 UI/互传、阶段 3 云盘未做）。

## 说明

项目已由 OpenAgent 更名为 **钰见我**，全量品牌迁移已完成。旧 `openagent-app` / `openagent-workflow` 导入格式已下线，只接受 `yujianwo-app` / `yujianwo-workflow`。根目录不维护 `CONTEXT.md` / `docs/adr/`；领域事实以本导航下文档 + 代码为准。
