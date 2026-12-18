# 钰见我 架构设计文档

> **文档信息**
>
> | 项 | 值 |
> |---|---|
> | 文档名称 | 钰见我 生态赋能系统 — 架构设计 |
> | 版本 | v7.0 |
> | 日期 | 2026-09-11 |
> | 定位 | 只描述产品方向、目标架构与模块设计方案，不包含执行计划与任务拆分 |
> | 配套文档 | execution-roadmap.md（分阶段任务与执行路线） |
> | 文档结构 | 本文档为模块化索引，详细内容拆分至子文档 |

> **v7.0 定位变更（2026-09-11）**：产品形态正式确立为**面向「钰字辈」合伙人的线上生态赋能系统**，对应新时代互联网形态「**万物智联**」（设备听你一句话就自己动，App 收敛为单一 AI 入口）。系统品牌名为 **钰见我**，前期以 AI 助理身份 **小钰** 呈现。v5.2 及以下章节描述的是当前实现底座；「通用 Agent 调度平台」为阶段性技术底座表述，不再代表产品定位。

---

本文档定义 钰见我 的目标架构与核心模块设计方案。系统定位为**面向钰字辈合伙人的线上生态赋能系统**：以 AI 助理「小钰」为统一入口，赋能合伙人的设备、工作与流量获取，并通过合伙人分身、分销体系与内容板块形成线上生态闭环。

> **定位演进关系**：早期表述「通用 Agent 调度平台」（管理员配置能力、用户自然语言提需求、系统自动选模型/Agent/工具）是达成上述定位的**技术底座实现路径**，而非产品目标本身。产品目标以本节的生态赋能定位为准。

---

## 1. 产品形态与生态蓝图（v7.0）

> 本节为产品形态的权威表述（源自招商演讲稿），并对照当前代码给出真实落地状态。**任何与本表冲突的旧描述，以本节为准。**

### 1.1 形态定位

- **新时代互联网形态：万物智联**。区别于「万物互联」（设备能联网），万物智联是设备听一句话就自己动；App 收敛为单一 AI 入口，谁握入口谁握流量。
- **系统形态：面向「钰字辈」合伙人的线上生态赋能系统**。前期以 AI 助理「**小钰**」的身份呈现（品牌名「钰见我」，身份认知「小钰」）。
- **核心目的**：我一个人跑断腿帮不了几个人；有了小钰，她能解决所有人电脑上 90% 的问题，并解决工作痛点与流量获取难题。

### 1.2 蓝图板块与落地状态对照

| # | 蓝图板块 | 规划要点 | 当前状态 | 证据 |
|---|---|---|---|---|
| 1 | **设备赋能 / 电脑管家** | 操作本机、修软件故障、改系统设置 | ✅ 已实现（后台控制 cua-driver + pyautogui fallback、OS 自动化） | `api/scripts/computer_control_worker.py`、`08-os-automation.md` |
| 2 | **安全兜底** | 回收站 + 快照，改坏回滚、删错找回，且小钰可自主执行 | ✅ 已实现 | `recycle_bin_handlers.py`、`os_snapshot` |
| 3 | **定时任务** | 清垃圾/日总结/排日程/总结微信群消息 | ✅ 已实现（cron/间隔/单次三种触发；单次任务执行后自动归档回收站。OS 定时任务 + 微信场景待接） | `schedule_task_service.py`、`03-orchestration-infra.md` §13.3.2 |
| 4 | **知识库** | 存所有文件含**视频素材**；做视频时讨论细节→自翻素材→出片预览→改 | ✅ 文本/图片/音视频 RAG 已实现（含视频 ASR 转写、关键帧留存 + 视觉向量、L2 按需解析）；✅ 精确取用增强（按库/分区/类型/标签/图片组/单文件/时间区间/以图搜图 + 结构化命中 + `list_knowledge_bases`，2026-12-15/16，见 `02-knowledge-base.md §11.20 / §11.22`）；✅ 视频轻量剪辑（`video_trim/concat/subtitle/reassemble`）与对话内成片预览已落地；✅ 场景切分、说话人分离、OCR 坐标、多图关联、查询改写/HyDE、移动端知识库页（2026-12-16，见 §11.22）；✅ 文件中心×知识库融合一期/二期/三期补强全部落地（统一资产视图/只读互见/加入知识库/统一引用保护/版本过期重解析/我的资产自动收录与历史回填/统一资产关联门面/跨库解析复用/统一上传策略，2026-12-16/17，见 §11.23） | `retrieval_service.py`、`visual_embedding_service.py`、`video_edit_service.py` |
| 5 | **内容生成** | 做 PPT/文档/表格、改图片、自动做短视频、**小红书图文** | ⚠️ **自动做短视频已打通**（AI 生成经百炼/通义万相 `bailian_video_generate`、脚本渲染成片 `render_video`、素材剪辑 `video_trim/concat/subtitle`，2026-10-06 端到端实测出片入库）；⚠️ PPT/文档/表格**生成**受限（沙箱未开通，仅产出文字）；改图片可用；❌ 小红书图文未实现 | `bailian_video_tools/`、`video_render_tools/`、`video_edit_tools/`；⚠️ `atlascloud_*` 为上游遗留第三方接入，本环境未配置凭证 |
| 6 | **双交互方式** | ① 纯语音入口（像打电话，全自动，成本偏高）② 传统页面交互（半自动） | ✅ 语音与页面交互均已实现；语音为**双链路**：豆包端到端实时语音（全双工、可打断、任务转交 Agent）+ 串联管线（VAD/ASR/TTS 兜底），见 5.8；音色设计待语音控制台资源包 | `realtime_voice_service.py`、`doubao_realtime_client.py`、`doubao_realtime_protocol.py`、`voice_intent_router.py`、`audio_service.py` |
| 7 | **合伙人分身** | 能力打包上架、他人按需调用、**后台上传审核**、**自定使用价**、**版本更新** | ✅ **内部 v1 已落地**：L0 表单 / L1 对话式 / L2 步骤+能力编排 / L3 JSON 高级配置；审核/冷启动/按次计费/创作者分成/创作者记忆与知识库/Skills 继承/版本管理与一键回滚；分身公开到应用商店但只可调用不可 fork；❌ 内容板块、通用工作流画布、用户自建 MCP、对外 A2A | 见 `04-social-creator.md` 状态表；`persona_*` 表 |
| 8 | **分销体系** | 会员才有资格；注册绑上级；**一级分销**（A→B，B→C 与 A 无关）；B 消费 A 拿 20%；满 5 人升 30%（含前 5 人）；佣金可提现或消费 | ✅ 完全实现，且**确认为一级分销**（非缺口） | `distribution_service.py`、`commerce-distribution-api.md` |
| 9 | **手机端** | 逐步推出；电脑不关机即可随时随地干活看结果 | ⚠️ 部分可用（Capacitor/H5 壳 + 会话/设备远程执行 + 审批与主动动态 + 定时任务会话）；原生推送/iOS 出包/设备网关长连接未做 | `mobile/`、`11-mobile-client.md` |
| 10 | **内容板块** | 合伙人发图文、上新品、展示内容（类小红书） | ❌ 未实现 | `04-social-creator.md` |
| 11 | **生活服务接入** | 叫滴滴、点外卖、下单购物（美团/高德接口） | 部分：高德已实现；滴滴/美团未实现 | `providers/gaode/` |
| 12 | **AI + 硬件** | 接入 AI 手表/空调/热水器；硬件供应商成为合伙人进入供应链矩阵 | ❌ 未实现（远期） | — |
| 13 | **生态闭环** | 线下供应链矩阵 + 线上 AI 生态与用户资产；小钰成为全国流量入口 | 战略目标（非功能） | — |
| 14 | **私域直播联动** | 存量业务聚焦私域直播，与小钰联动方案设计中 | 方案中 | — |

### 1.3 关键澄清（避免误读）

- **分销就是一级**：A 邀请 B、B 邀请 C，C 与 A 无关；仅按**直接下级**消费计佣。代码 `relation_of` 仅记录一条直接上级，与设计一致，**不存在「需补二级分销」的缺口**。
- **「合伙人分身」内部 v1 已落地**（2026-11-28）：`/personas` 创作（L0 表单 / L1 对话式 / L2 步骤+能力编排+平台工作流绑定 / L3 JSON）→ 自动/人工审核 → 冷启动 → 按次计费/创作者分成 → 创作者记忆/知识库/Skills 继承 → 版本管理与一键回滚（运行时 + 名称/简介/图标/知识库/开场白）；分身只可调用不可 fork、公共 A2A 直连被拒绝。内容板块、通用工作流画布、用户自建 MCP、创作者等级/邀请码、面向购买者的版本分发仍未实现。
- 本系统不是「又一个通用 Agent 平台」；调度/编排/工具池等能力服务于上述生态赋能定位。
- **主动式 Agent 形态的展开**（对标 Instinct 的能力取舍、目标环境差异变量、独立 App 入口决策、优劣势与警戒线、国内外水土与合规约束）见 [proactive-agent-ecosystem.md](./proactive-agent-ecosystem.md)。该文为 §1 在主动式方向的延伸，冲突时以本节形态定位为准。

---

## 文档导航

本文档采用模块化拆分，各章节内容分布如下：

| 章节 | 内容 | 位置 |
|---|---|---|
| Ch 1-7 | 概述、背景、愿景、能力复盘、目标架构、设计原则、角色边界 | 本文（下文） |
| Ch 8-10 | 动态子集归集、Agent 池设计、工具池设计 | [modules/01-agent-tool-pool.md](./modules/01-agent-tool-pool.md) |
| Ch 11 | 知识库双层设计（系统级知识库 + 用户个人知识库） | [modules/02-knowledge-base.md](./modules/02-knowledge-base.md) |
| Ch 12-15 | 模型路由/Key 池/成本控制、Orchestrator、ResultSynthesizer、可观测性 | [modules/03-orchestration-infra.md](./modules/03-orchestration-infra.md) |
| Ch 16 | 脑启发记忆系统（v5.0 新增） | [memory-system/00-overview.md](./memory-system/00-overview.md) |
| Ch 17 | 文件存储与对象存储架构 | [modules/06-file-storage.md](./modules/06-file-storage.md) |
| Ch 18-19 | 社交社区架构、用户共创分身与创作者经济 | [modules/04-social-creator.md](./modules/04-social-creator.md) |
| Ch 20-23 | 安全要求、关键风险、Feature Flag、成功指标 | [modules/05-security-risk-decisions.md](./modules/05-security-risk-decisions.md) |
| Ch 24 | 公共 AI 资源配置板块 | [modules/07-public-ai-config.md](./modules/07-public-ai-config.md) |
| Ch 25 | 指挥官架构与 Prompt 模板管理（v5.2 新增） | 本文 §25 |
| Ch 26-27 | 已确认决策、总结 | [modules/05-security-risk-decisions.md](./modules/05-security-risk-decisions.md) |
| 设备 Agent（桌面客户端） | Electron 桌面壳、worker exe、凭证/托盘/更新 | [modules/09-desktop-client.md](./modules/09-desktop-client.md) |

### 记忆系统子文档

第 16 章的完整实现细节拆分至 4 个子文档：

| 子文档 | 覆盖模块 |
|---|---|
| [memory-system/00-overview.md](./memory-system/00-overview.md) | 概览：设计原则、脑启发映射、System 1/2 架构、技术栈、路线图、与知识库集成 |
| [memory-system/01-data-models-and-write-path.md](./memory-system/01-data-models-and-write-path.md) | 数据模型 + 写入路径（SalienceScorer、LedgerWriter、实体消解） |
| [memory-system/02-storage-and-retrieval.md](./memory-system/02-storage-and-retrieval.md) | 存储分级 + 读取路径（HebbianDecay、MemoryRetriever、FunnelCompressor、DigestManager） |
| [memory-system/03-consolidation-skill-policy-api.md](./memory-system/03-consolidation-skill-policy-api.md) | 巩固引擎 + 技能池 + Policy + API + 监控 |

---

## 2. 背景与问题定义

钰见我 当前已经具备 Agent 平台的多个基础模块：主入口 Assistant Agent、公共 Agent A2A 路由、MCP Provider、AppConfig 模型配置、AppConfig 工具绑定、配置中心、后台管理、应用分配、SSE 流式事件、深度思考 Agent 等。这些能力说明系统已经不是一个简单聊天应用，而是具备 Agent 平台底座。

但当前系统与目标产品形态仍存在差距。当前系统更接近：

```text
用户 -> 主入口 Assistant Agent -> 公共 Agent / 预配置工具 -> 返回结果
```

目标系统应演进为：

```text
用户
  -> 主入口调度器
  -> 任务理解与拆解
  -> 多 Agent 子池动态归集
  -> 多工具子池动态归集
  -> A2A / 工具调用执行
  -> 主入口汇总
  -> 用户
```

其中管理员负责配置多个 Agent 子池、多个工具子池、模型策略、Key 池、权限策略、成本策略和日志策略；普通用户只在主入口输入需求，系统自动完成任务理解、子池选择、模型选择、Agent 选择、工具选择、结果汇总和最终回显。MCP 属于工具池维度，A2A 属于 Agent 协作和调用维度，两者不能混为一个能力池。

本 PRD 的目标是将前期讨论沉淀为一套可分阶段落地、可测试、可回滚、可持续演进的系统改造方案。



## 3. 产品愿景

### 3.1 一句话愿景

让 AI 助理「小钰」成为面向「钰字辈」合伙人的线上生态入口：解决合伙人电脑上 90% 的问题、工作痛点与流量获取难题，并通过合伙人分身、分销体系与内容板块形成生态闭环，最终指向「万物智联」——设备听一句话就自己动，小钰成为流量入口。

### 3.2 用户侧体验目标

普通用户不需要知道：

- 有哪些 Agent。
- 有哪些 MCP。
- 哪些工具可用。
- 哪个模型便宜或强大。
- 任务应该拆给谁。
- 工具如何配置。

普通用户只需要：

```text
在首页输入需求或问题。
```

系统应该自动完成：

```text
理解需求 -> 判断复杂度 -> 分配 Agent -> 调用工具 -> 汇总结果 -> 返回答案
```

### 3.3 管理员侧体验目标

管理员需要能配置和运营：

- 多个 Agent 子池。
- 多个工具子池。
- MCP Provider。
- **统一资源池**（表 `resource_pool_config`，2026-12-10 由 `model_pool_config` 重命名）：
  模型、生成能力（image/video/tts/asr/ocr/…）与**工具资源**（`web_search` / `api_tool` 等）
  共用一张资源表，靠 `model_type` 区分、`scope` 全为 `platform`；按次/按量/谷峰/缓存价
  与对账由同一个 `PricingEngine` + `billing_usage_event.resource_id` 承担。
  **不拆表**：拆分会让账单/对账/调账/毛利分叉成两套数据源（等价于两套计费）。
  字段名 `model_type`/`model_name` 是资源通用字段的历史命名，语义上不限于模型。
- Key 池。
- 成本策略。
- 用户积分 / token 扣费策略。
- 路由策略。
- 权限策略。
- 审计和路由日志。
- 日志保留周期。

管理员配置一次公共工具，多个 Agent 可按需使用，而不是给每个 Agent 重复绑定同一批工具。

#### 3.3.1 管理端板块职责分离

管理端分为五个板块，各司其职，严禁跨板块操作：

| 板块 | 定位 | 管什么 | 不管什么 |
| --- | --- | --- | --- |
| 资源编排 | 资源实体 CRUD（目录层） | 系统级资源存在不存在、长什么样（创建/编辑/删除 App/Workflow/Dataset/Tool/MCP/Skill） | 用户分身、上架到商店、使用规则、运行时开关 |
| 资源运营 | 用户创作内容审核 + 创作者经济 + 商店运营（可见层） | 分身审核/上下架/质量监控、创作者信用与收益、推荐位与定价、商店可见性 | 系统资源本身定义、使用规则 |
| 池治理 | 使用规则策略（策略层） | 风险等级、路由优先级、可见性、限流、模型档位 | 资源本身、规则是否生效 |
| 编排控制 | 运行时开关（开关层） | 策略启用/灰度/回滚/熔断（feature flag） | 规则定义、事后观测 |
| 观测中心 | 事后观测反馈（反馈层） | 决策记录、质量反馈、管理员操作审计 | 规则定义、开关控制 |

数据流：`资源编排(创建) → 资源运营(上架) → 池治理(设规则) → 编排控制(开关生效) → 观测中心(看效果)`

**数据所有权原则**：同一份数据只能在一个板块编辑，其他板块只读展示。例如 Agent 的 primary_pool/risk_level/routing_priority 只在池治理的 AgentPoolView 编辑，资源编排的 AppsView 只读展示。

**App 与 Agent 的边界**：App 是持久化产品与配置容器，Agent 是单次执行中的运行时角色；判定规则、代码映射与反模式见 [app-agent-boundary.md](./app-agent-boundary.md)。

**系统内置应用保护（2026-10-23）**：`app.is_system` 标记系统锚点应用（当前唯一一条：首页助手「小钰」的身份锚点——会话与定时任务的 `app_id` 归属载体，由 `assistant_agent_resolver` 按名称解析，删除会直接断掉首页助手链路）。保护语义：

- admin 端修改 / 下架 / 批量下架 / 批量删除一律拒绝（`AdminAppService` 服务层拦截，前端 AppsView 显示「系统内置」标签并禁用编辑/删除/勾选）；
- 唯一绕行口：`PUT /admin/apps/<id>/system-protection`，**仅超级管理员 + 必填原因 + 写 audit_log**，刻意不提供界面按钮——解除保护必须是深思熟虑的操作而不是顺手一点；调整完成后应立即恢复保护。

**系统内置工作流保护（2026-10-25，与 App 对齐）**：`workflow.is_system`（迁移 `w7e8f9a0b1c2`）标记平台锚点工作流。`AdminWorkflowService.offline_workflow / batch_offline_workflows / update_workflow` 与 `WorkflowService.delete_workflow_for_admin / rollback_workflow_version_for_admin` 在服务层拦截；唯一绕行口 `PUT /admin/workflows/<id>/system-protection`（同样仅超级管理员 + 必填原因 + 审计）。管理端工作流卡片展示「系统内置」并禁用下架/删除，批量选择排除。同时 `WorkflowStatus` 补齐 `offline`（该字面量早已由下架链路写入 DB，此前属越界枚举）。

**平台级资产的管理端读取（2026-10-25）**：平台级 App（`account_id=NULL`）没有归属账号，`published-config` / `versions` / `app-analysis` / `regenerate-web-app-token` 曾统一报「暂不支持以账号维度执行」。现改为「同一构建实现 + 两条入口」：用户入口经 `get_app` 校验归属，admin 入口经 `AppService.get_app_for_admin` 加载；跨服务复用的公开加载口即 `get_app_for_admin`。



## 4. 当前系统能力复盘

### 4.1 已有能力

| 能力 | 当前实现 | 对目标架构的价值 |
| --- | --- | --- |
| 主入口 Assistant Agent | `/home` + `/assistant-agent/chat` | 可升级为 Orchestrator 入口 |
| 公共 Agent 路由 | `route_public_agents`、`PublicAgentA2AService` | 可演进为 Agent Router |
| 公共 Agent 检索 | `PublicAgentRegistryService` | 可演进为 Agent Pool 检索 |
| A2A 调用 | `send_message(app_id, payload)` | 可作为下游 Agent 执行通道 |
| MCP Provider | `McpProvider`、`McpService` | 可演进为 Tool Pool |
| App 模型配置 | `AppConfig.model_config` | 可演进为 Agent 模型档位配置 |
| App 工具绑定 | `AppConfig.mcp_bindings` | 可作为第一阶段兼容工具装载方式 |
| 深度思考 Agent | `A2ADeepThinkingAgent`、`DeepThinkingAgent` | 可作为复杂任务执行路径 |
| SSE 事件 | `agent_message`、`agent_action`、`deep_step` 等；2026-10-31 起对话走「run + Celery + Redis 事件日志 + SSE 订阅」，断线只取消订阅、任务继续，支持 `after` 回放；停止经 Redis 停止标记跨进程收口（Celery 内的 `CancelToken.external_check`） | 可扩展为调度过程可观测事件 |
| 用户面任务进度 | `agent_progress` 事件（单一权威 `internal/core/agent/user_progress.py`，载荷在 `tool_input.progress`）：口语化步骤清单 + Work Log 行契约（`row_kind`/`row_id`/`turn_id`）+ 历史回放 schema 读取补齐；技术细节（CoT/英文工具名/参数/原始结果）只走管理端 | 用户面与调试面彻底分离；前端以行式工作日志（`ChatWorkLog` + `work-log.ts`）消费，见 [03 模块 §15.7](modules/03-orchestration-infra.md) |
| 执行目标 | `ExecutionTarget`（`internal/entity/execution_target_entity.py`）：`conversation.desktop_device_id NULL=cloud / 非空=device`；经 `AgentConfig.execution_target` + `execution_target_context` 传给工具/解析器。云端只允许浏览器走容器，OS/电脑控制明确 `device_required`；设备离线不回退。工具装配侧同源过滤：`sub_pool_definition(pool_type='tool', name='local_device')` + `tool_sub_pool_member` 标记本机工具，云端装配整池剔除（`internal/service/tool_sub_pool_service.py` 的 `filter_tools_for_execution_target`），设备执行保持全量 | 云端/设备彻底解耦，工具不再隐式挑选默认设备，也不会在云端把本机工具暴露给模型；Web 默认云端、桌面客户端默认本机 |
| 配置中心 | `/space/*` | 管理员配置 Agent、工具、知识库、工作流 |
| 我的 AI | `/my-ai`、`/my/apps` | 普通用户显式使用本人从应用商店添加（fork）的应用；`GET /my/apps` 仅返回 `status=published` 的应用（草稿不上架）。管理员分配应用功能已下线 |
| 后台 RBAC | `AdminRbacService` | 可作为管理员权限基础 |

### 4.2 当前主要缺口

> **阅读提示**：下表是 v5.2 改造起点的缺口盘点（历史分析）。多数条目已由后续模块落地：
> 记忆系统已整体迁移至 `internal/service/memory/`（LedgerWriter/SalienceScorer/ConsolidationEngine/DigestManager/MemoryRetriever/MemoryGovernor/PolicyRouter，旧 `long_term_memory_service.py` 与 memory_candidate 表已删除）；知识库双层检索已落地（`RetrievalService` + `dataset→knowledge_base` 演进）；上下文管理已收口到 `ContextOrchestrator`（分段摘要 + 事实台账 + append-only 历史 + 预算裁剪；`TokenBufferMemory` 仅保留历史读取）；编排已由 Conductor 一体化决策取代（见 §25）。未实现条目以 ⏳ 标注。

| 缺口 | 说明 | 影响 | 现状 |
| --- | --- | --- | --- |
| 缺少 Agent 池元数据 | App 主要依赖名称和描述 | 路由质量不稳定 | ✅ Agent 池治理（agent_pool_service）已落地 |
| 缺少共享工具池动态检索 | 工具主要按 AppConfig 预绑定 | 工具复用差、配置重复、上下文膨胀 | ✅ 工具池 + 治理（extensibility-design）已落地 |
| 缺少成本感知模型路由 | 没有模型档位、价格、预算策略 | 成本不可控 | ✅ 模型池成本路由 + billing 引擎已落地 |
| 缺少显式结果汇总器 | 结果主要由 LLM 工具调用后自然整合 | 多 Agent 结果质量不稳定 | ✅ ResultSynthesizerService 已接入 |
| 缺少调度日志 | agent_thoughts 不是完整调度审计 | 难以调试路由和成本 | ✅ routing_log/quality 可观测已落地 |
| 工具权限粒度不足 | MCP 有 public/private，但缺少风险、权限、审批 | 动态工具池上线风险高 | ✅ ToolPolicy + 高风险确认 + 智能审批已落地 |
| 长期记忆提取能力严重不足 | 旧 MemoryCandidateExtractor 硬编码 | 无法记住用户画像 | ✅ 记忆系统全面落地（System1/2 + Ledger + 技能涌现） |
| 知识库 RAG 检索链路缺失 | knowledge_base_service 仅有 CRUD | 上传文档后 AI 无法检索 | ✅ 双层知识库检索已落地 |
| 上下文管理过于基础 | trim_messages(strategy="last") 直接截断 | 长对话丢失关键信息 | ✅ TokenBufferMemory 三层混合 + LLM 智能压缩 |
| 缺少日常生活类工具 | 20 个内置工具偏查询/生成 | 无法覆盖全场景 | ✅ 已对齐 Hermes：工具池扩展至搜索/网页提取/视频分析/X 搜索/文件搜索与分页读/浏览器补充动作等（邮件/回收站/OS 自动化此前已加），并全量移植 71 个社区 skills 与 8 个主流 MCP server |
| 缺少社交社区能力 | 无会话分享/主页/内容流 | 无法支撑社交形态 | ⏳ 愿景设计（见 modules/04） |



### 4.3 底座能力复用与偏离修正

钰见我 已具备成熟的 Agent 应用平台底座，池治理改造不应推倒重来，而应区分"可复用"与"需重组"两类。

#### 4.3.1 可直接复用的底座能力

| 能力 | 现有实现 | 复用方式 |
| --- | --- | --- |
| Agent 载体 | App 表 + AppConfig | App 表继续作为 Agent 的唯一 DB 载体，AppConfig.preset_prompt 存储提示词 |
| Agent 元数据 | App.agent_metadata(JSONB) | 继续使用 JSONB 存储结构化元数据，池治理层读写此字段 |
| 工具绑定 | AppConfig.tools/mcp_bindings/skills/workflows/agent_bindings/knowledge_base_ids | 继续作为工具绑定的配置入口（知识库绑定列已由 `datasets` 重命名为 `knowledge_base_ids`） |
| 工具执行抽象 | LangChain BaseTool | 所有工具统一转成 BaseTool 被 Agent 调用 |
| Builtin 工具 | builtin_provider_manager + providers.yaml | 直接复用，纳入治理 |
| API 工具 | ApiTool + ApiToolProvider + OpenAPI 解析 | 直接复用，纳入治理 |
| MCP 工具 | McpProvider + McpToolFactory | 直接复用，纳入治理 |
| Workflow 工具 | WorkflowToolAdapter(BaseTool) | 直接复用，纳入治理 |
| Skill 工具 | SkillToolFactory + SkillPackage | 直接复用，纳入治理 |
| Agent 委派 | agent_binding 包装成委派工具 | 直接复用，纳入治理 |
| 候选收集 | AgentCandidateCollector 从 App 表收集 | 复用收集逻辑，增加治理过滤层 |

#### 4.3.2 需要重组的偏离部分

| 偏离点 | 现状问题 | 修正方向 |
| --- | --- | --- |
| AgentPoolConfig 孤岛（已消除） | 历史表 `agent_pool_config` 与运行时读取的 `App.agent_metadata` 各存一份，配置易分叉 | 该表已删除（迁移 `o2b3c4d5e6f7`）；Agent 路由唯一事实源为 `App.agent_metadata`，池名唯一来源为 `sub_pool_definition`，管理端统一入口 `/admin/pool-governance` |
| ToolGovernancePolicy 是孤岛 | 运行时不读治理策略 | 在 RuntimeToolMountService 挂载工具前注入 ToolPolicyFilter 校验 |
| 工具来源类型不完整 | ToolSourceType 仅 4 种，workflow/skill/agent_binding 绕开 | 扩展 ToolSourceType，所有可被调用的资源都纳入 |
| 池治理与运行时两套体系 | 治理表自循环，运行时走 AppConfig 绕开 | 统一入口：AppConfig 绑定的工具经 ToolPolicyFilter 过滤后挂载 |
| Agent 元数据缺 prompt 字段 | 文档 9.1 节未设计 prompt 字段 | 补充 preset_prompt 字段到 Agent 元数据定义 |



## 5. 目标架构

### 5.1 简明总体链路

简明链路用于统一产品和研发心智：

```text
用户
  -> /home 主入口
  -> 指挥官 Conductor（单次 LLM 输出编排计划）
  -> direct_answer 直接回复 / single_agent / multi_agent
  -> 动态 Agent 子集
  -> 动态工具子集
  -> 下游 Agent 执行
  -> 结果汇总
  -> SSE 返回用户
```

该链路表达的是产品目标：普通用户只输入需求，指挥官一次性完成意图识别、复杂度判断、任务拆解和执行模式选择，输出结构化 ConductorPlan，由下游执行器执行。指挥官取代了原 Orchestrator 中 TaskClassifier + TaskPlanner + PoolIntentResolver + ExecutionModeSelector 四个模块的串行调用，用单次 LLM structured_output 实现一体化决策。

### 5.2 详细分层架构

```text
┌────────────────────────────────────────────────────────────┐
│ 1. 用户入口层                                                │
│ /home 输入框、图片/文件输入、SSE 流式展示、普通用户黑盒体验     │
└──────────────────────────────┬─────────────────────────────┘
                               │
                               ▼
┌────────────────────────────────────────────────────────────┐
│ 2. 指挥官决策层 Conductor Runtime                            │
│ ConductorService                                             │
│ - 单次 LLM structured_output 输出完整编排计划                  │
│ - 意图识别 + 复杂度判断 + 任务拆解 + 执行模式选择 一体化        │
│ - direct_answer 模式直接回复（不经 Agent，系统承担成本）        │
│ - single_agent / multi_agent / reject_or_confirm 派发         │
│ - model_tier (1/2/3) + capability 自动升级 (vision→4/long→5)  │
│ - Prompt 从 prompt_template 表加载（admin 后台可编辑）         │
│ - 硬约束校验失败回退 single_agent，保证系统可用性               │
└──────────────────────────────┬─────────────────────────────┘
                               │
                               ▼
┌────────────────────────────────────────────────────────────┐
│ 3. Agent 多子池动态归集层                                    │
│ AgentPoolService                                             │
│ - AgentSubPoolRegistry 管理编程、办公、数据、研究等子池          │
│ - AgentCandidateCollector 从 public/own/forked App 召回候选     │
│ - AgentPolicyFilter 按用户权限、可见性、风险、成本过滤           │
│ - AgentRanker 按能力、质量、延迟、成本、历史成功率排序            │
│ - CrossPoolAgentSubsetBuilder 形成跨子池 Agent 子集             │
└──────────────────────────────┬─────────────────────────────┘
                               │
                               ▼
┌────────────────────────────────────────────────────────────┐
│ 4. 工具多子池动态归集层                                      │
│ ToolPoolService                                              │
│ - ToolSubPoolRegistry 管理 MCP/API/Builtin/KB/Workflow 子池    │
│ - ToolInventory 从相关工具子池读取可治理工具                    │
│ - ToolCandidateCollector 按任务和 Agent 需求召回候选工具         │
│ - ToolPolicyFilter 按权限、风险、健康、成本、作用域过滤           │
│ - ToolRanker 按相关性、成功率、延迟、稳定性排序                  │
│ - CrossPoolToolSubsetBuilder 生成每个 Agent 可见工具子集         │
│ - RuntimeToolMountService 将工具子集转换为运行时 tools          │
└──────────────────────────────┬─────────────────────────────┘
                               │
                               ▼
┌────────────────────────────────────────────────────────────┐
│ 5. 模型池与 Key 池治理层                                     │
│ ModelGateway                                                 │
│ - ModelPool 管理模型供应商、模型档位、能力、价格和限流           │
│ - KeyPool 管理供应商 Key、租户配额、健康状态和熔断               │
│ - ModelAssignmentPolicy 支持管理员为每个 Agent 配置底座模型      │
│ - BillingMetering 将内部明细成本转换为用户侧统一扣费             │
└──────────────────────────────┬─────────────────────────────┘
                               │
                               ▼
┌────────────────────────────────────────────────────────────┐
│ 6. 执行编排层                                                │
│ ExecutionCoordinator                                         │
│ - DirectAnswerExecutor 简单任务快速回答                       │
│ - SingleAgentExecutor 单 Agent 执行                           │
│ - MultiAgentExecutor 多 Agent 并行/串行执行                    │
│ - DeepThinkingExecutor 复杂任务深度执行                        │
│ - A2AClient 调用下游 Agent                                    │
│ - ToolInvoker 工具调用、schema 校验、超时、重试、错误封装         │
└──────────────────────────────┬─────────────────────────────┘
                               │
                               ▼
┌────────────────────────────────────────────────────────────┐
│ 7. 结果汇总与质量控制层                                      │
│ ResultSynthesizer                                            │
│ - AgentResultNormalizer 标准化下游 Agent 输出                  │
│ - EvidenceMerger 合并证据和工具结果                           │
│ - ConflictResolver 处理结果冲突                               │
│ - QualityChecker 检查完整性、置信度、风险提示                   │
│ - FinalAnswerComposer 面向用户生成最终答案                     │
└──────────────────────────────┬─────────────────────────────┘
                               │
                               ▼
┌────────────────────────────────────────────────────────────┐
│ 8. 可观测性与治理层                                          │
│ RoutingObservabilityService                                 │
│ - 路由日志、Agent 选择日志、工具过滤日志、模型成本日志            │
│ - SSE 调度事件、审计日志、失败原因、fallback 原因                │
│ - 管理员运营面板、成本面板、质量评估、日志保留策略                │
└────────────────────────────────────────────────────────────┘
```

### 5.3 核心模块清单

| 模块 | 职责 | 阶段定位 |
| --- | --- | --- |
| ConductorService | 指挥官决策层，单次 LLM 输出完整编排计划（意图+复杂度+拆解+执行模式） | Phase 1 |
| PromptSyncService | Prompt 模板管理，YAML→DB 单向同步，admin 后台可编辑 | Phase 1 |
| AgentSubPoolRegistry | 管理编程、办公、数据、研究、图像等 Agent 子池 | Phase 2 |
| AgentCandidateCollector | 根据任务从 public/own/forked App 召回候选 Agent | Phase 2 |
| AgentPolicyFilter | 根据用户权限、Agent 可见性、风险、成本过滤候选 | Phase 2 |
| AgentRanker | 根据能力匹配、质量、延迟、成本、成功率排序 | Phase 2 |
| CrossPoolAgentSubsetBuilder | 合并多个子池候选，生成本次任务可用 Agent 子集 | Phase 2 |
| ToolSubPoolRegistry | 管理 MCP、API、Builtin、知识库、工作流等工具子池 | Phase 3 |
| SystemKnowledgeService | 管理系统级知识库，服务 Agent 操作规范、工具使用经验和平台规则 | Phase 3 |
| UserMemoryService | 管理用户长期记忆库，服务用户偏好、习惯和长期个性化规则 | Phase 3 |
| UserContentKnowledgeService | 管理用户资料内容库，服务用户上传文档、图片、视频、音频等资料检索 | Phase 3 |
| ToolInventory | 从相关工具子池读取 MCP、API Tool、Builtin Tool、知识库、工作流工具 | Phase 3 |
| ToolCandidateCollector | 根据任务和 Agent 需求从相关工具子池召回候选工具 | Phase 4 |
| ToolPolicyFilter | 根据权限、风险、健康、成本、工具作用域过滤候选 | Phase 4 |
| ToolRanker | 根据相关性、成功率、延迟、稳定性排序 | Phase 4 |
| CrossPoolToolSubsetBuilder | 合并多个工具子池候选，生成本次 Agent 可见工具子集 | Phase 4 |
| RuntimeToolMountService | 将工具子集转换为 LangChain tools 或现有运行时工具 | Phase 4 |
| ModelPool | 管理模型供应商、档位、能力、价格、限流和健康状态 | Phase 5 |
| KeyPool | 管理模型 Key、租户配额、轮询、熔断和故障切换 | Phase 5 |
| BillingMetering | 汇总模型、工具、Agent 的 usage_delta，实时推送用户侧扣费 | Phase 5 |
| ExecutionCoordinator | 协调 direct、single-agent、multi-agent、deep-thinking、fallback | Phase 6 |
| ToolInvoker | 统一工具调用、schema 校验、超时、重试、错误封装 | Phase 4 |
| ResultSynthesizer | 汇总 Agent 和工具结果，统一整理后返回用户 | Phase 6 |
| QualityChecker | 检查结果完整性、冲突、置信度和风险 | Phase 6 |
| RoutingObservabilityService | 记录调度决策、模型成本、Agent/工具选择、失败原因 | Phase 7 |
| AdminAgentService（管理端 Agent 授权内核） | 管理端 Agent 的定义 CRUD、可下放权限白名单与三重交集授权、失权自动回收、身份对象 `AdminAgentPrincipal` | Phase 7（v7.1 新增，P1a） |
| AdminAgentExecutionService + BoardToolExecutor（管理端 Agent 执行链路） | 板块动作注册表（未登记即拒绝）+ 按 `automation_policy` 分流（`supervised` → 变更草稿 / `autonomous` → 直接执行 / `blocked` → 熔断）+ 审计 `actor_type=agent` | Phase 7（v7.2 新增，P1b） |
| AdminAgentBudgetGate（管理端 Agent 预算闸门） | Redis 周期键计数的执行/对话预算闸门（`daily/monthly_executions` + `daily/monthly_tokens`），超限拒绝 + 审计 `BUDGET_REJECTED`，Redis 不可用 fail-open；另有 `per_run_tokens` **单次唤醒** token 硬顶（不走周期键，在 `AdminAgentChatService._run_tool_loop` 内逐轮累计校验，超顶抛 `FailException` 中断），并把剩余额度注入 system prompt | Phase 7（v7.3 新增，P4；`per_run_tokens` 后续补充，见 [定时任务统一设计](../archive/superpowers-specs/2026-09-26-admin-agent-schedule-unification-design.md)） |
| AdminMemoryReadService（管理端记忆只读视图） | 按 `MemoryOwnerKey.for_admin` 主体查询 Neo4j：规模统计 + 最近片段 + 分页 Episode；只读 + fail-open | Phase 7（v7.3 新增，P4） |
| AdminWorkspaceService（工作台 BFF） | 聚合总览/统一待办/运行记录；决议按类型分派回原服务；不复制业务逻辑 | Phase 7（v7.4 新增，2026-11-06） |
| AdminAgentRunService / AdminWorkItemService（运行与待办台账） | `admin_agent_run` 统一记录 chat/invoke/schedule；`admin_work_item` 持久化草稿/失败 run 等待办并维护决议状态 | Phase 7（v7.4 新增，2026-11-06） |

> **v7.1 管理端 Agent 治理（P1a 授权内核）**：管理员可创建「管理端 Agent」并**显式下放**自己权限的子集，实现"管理员监督下的后台自动化"。授权模型为三重交集 `effective = admin.permissions ∩ agent.granted_permissions ∩ ASSIGNABLE_PERMISSIONS`，白名单采用**显式登记制（fail closed）**——新增权限点默认不可下放。机制细节（三层强制、权限回收、身份对象、自动化级别、表与路由）见 [RBAC 权限模型 §9](../rbac.md)。
>
> **v7.2 执行链路（P1b）**：在授权内核之上装配能力层（L2）与执行层（L1）——`AdminAgentPrincipal` 作为显式入参全链路传递；板块工具内部按 `action` 分支，且**每个 action 显式声明所需权限点（未声明即拒绝）**；写操作按 `automation_policy` 分流（`supervised` 产变更草稿、`autonomous` 直接执行、`blocked` 熔断）；审计新增 `actor_type`（`human`/`agent`）与 `agent_id`。已登记只读板块：`builtin_tool`、`schedule_task`、`app`、`workflow`、`audit`、`memory`；写动作仅 `builtin_tool`/`schedule_task`，均按 `supervised` 默认产草稿。HTTP 入口见 [管理端 Agent API](../api/admin-agents-api.md)。对话式入口与会话表已于 **P2** 落地（`POST /admin/agents/<id>/chat` + 独立会话/消息表）。
>
> **v7.3 记忆治理与运行约束（P4）**：四项收口——① **记忆 GDPR 删除入口** `POST /admin/memory/gdpr-delete`（主体分解入参，服务端构造 `MemoryOwnerKey` 后交 `MemoryGovernor.gdpr_delete`，不信任客户端裸 key）；② **预算闸门** `AdminAgentBudgetGate` 三入口施加（`invoke` / `chat` / admin 定时任务执行），`budget_config` 空则恒放行、Redis 不可用 fail-open；③ **定时任务 admin_agent 通道**（`schedule_task.admin_agent_id` + `task_type='admin_agent_execution'` → `schedule_execution_service` admin 分支 → `AdminAgentExecutionService.run`）；④ **管理端前端对话页 + 记忆面板**（`ui/src/admin/views/agents/*`）。交付与验证见 [execution-roadmap.md ADMIN-P4 节](./execution-roadmap.md#admin-p4-记忆治理与对话入口2026-09-20-完成)，API 契约见 [管理端 Agent API §7–§9](../api/admin-agents-api.md)。
>
> **v7.4 管理员 Agent 工作台（2026-11-06）**：把散落在 5 个侧边栏分组的管理端 Agent 能力收敛为**移动端管理员远程控制台** `/admin/m`——总览 / 待办 / Agent 权限 / 对话 / 任务 / 我的；桌面不维护工作台 UI，旧桌面路径统一重定向移动端。后端新增 `AdminWorkspaceService`（BFF）+ `admin_agent_run`（chat/invoke/schedule 统一台账）+ `admin_work_item`（草稿/失败 run 等待办）；草稿 apply 统一走 `AdminAgentExecutionService`（审计/预算/权限），MCP 只装配显式声明「已验证 principal + 所需权限」的 binding；定时任务 list/delete 按 Agent 归属隔离。管理员壳为移动端唯一入口（`ADMIN REMOTE` 顶部控制台条 + 5 项底部导航），与用户壳分离；H5 用户登录页提供「管理员登录」切换，手机访问 `/admin/login` 自动转到 `/admin/m/login`。旧 `/admin/workspace/*`、`/admin/agents`、`/admin/agent-proposals`、`/admin/tool-proposals` 全部重定向到 `/admin/m`；`/admin/schedules`（及 `/admin/schedules/runs/:task_id`）恢复为桌面端管理页（复用共享定时任务列表/运行记录，管理端按归属分「管理员任务 / 用户任务」两个 tab：管理员任务 tab 走 `scope=admin`（平台任务无论启停全显示）；用户任务 tab 走 `scope=user&user_enabled_only=true`（仅启用中，另支持 `user_keyword` 按用户ID/用户名等查询用户任务），单项操作 `owner_type=any`），移动端 `/admin/m/schedules` 保留并同 tab 策略。API 契约见 [管理员 Agent 工作台 API](../api/admin-workspace-api.md)。

> **v5.2 架构变更说明 + 2026-10-29 统一**：原 `OrchestratorService` 内部的 `TaskClassifier` + `TaskPlanner` + `PoolIntentResolver` + `CostPolicyService` + `ExecutionModeSelector` 等串行决策模块已由 `ConductorService` 一体化决策替代；**2026-10-29 起旧规则链路已物理删除**，指挥官是唯一决策引擎。`OrchestratorService` 仅保留为**统一路由入口**（路由日志、工具子集、可观测）与 **Conductor 不可用时的简单安全回退**（direct_answer）；`ENABLE_CONDUCTOR` 及五个旧链路专属开关已随迁移 `a8f3c2d1b7e9` 删除。指挥官用单次 LLM `structured_output` 一体化完成意图识别、复杂度判断、任务拆解和执行模式选择，消除了多模块串行的延迟和上下文丢失问题。`CostPolicyService` 的预算判断职责合并到指挥官 prompt 中（budget_level + balance_credits 作为上下文输入）。

### 5.4 目标数据流

```text
1. 用户在 /home 输入需求。
2. 指挥官 ConductorService 从 prompt_template 表加载系统 prompt（admin 后台可编辑）。
3. 构建 Agent 池摘要 + 模型池摘要 + 用户上下文（query/会话摘要/预算/图片数量）。
4. 单次 LLM structured_output 输出 ConductorPlan：
   - execution_mode: direct_answer / single_agent / multi_agent / reject_or_confirm
   - intent + complexity + reason（决策解释）
   - agents[]：每个子任务的 agent_pool / required_capabilities / model_tier / depends_on
   - direct_answer（直接回复内容，不经 Agent）
5. 硬约束校验（agent 数量 ≤ MAX_AGENTS、model_tier 合法、依赖关系合法），失败回退 single_agent。
6. 如果 direct_answer：经 BillingUsageAggregator 直接返回（系统承担成本，不扣用户额度）。
7. 如果需要 Agent，AgentCandidateCollector 从相关 Agent 子池分别召回候选 Agent。
8. AgentPolicyFilter 过滤未授权、不可见、风险不匹配、成本不允许的 Agent。
9. AgentRanker 在子池内和跨子池排序，CrossPoolAgentSubsetBuilder 裁剪出本次任务 Agent 子集。
10. 对每个被选中 Agent，ToolCandidateCollector 根据任务、Agent 能力、允许工具类别从相关工具子池召回候选工具。
11. ToolPolicyFilter 过滤未授权、高风险、不健康、超作用域工具。
12. ToolRanker 在子池内和跨子池排序，CrossPoolToolSubsetBuilder 裁剪出本次 Agent 可见工具子集。
13. RuntimeToolMountService 将工具子集转换为运行时 tools，只挂载给对应 Agent。（当前实现落点见 §25.1.7）
14. 模型档位对齐：指挥官 model_tier（`1`/`2`/`3` 算力档位）+ capability 自动升级（vision→`4`，long_context→`5`），与 `public_ai_feature_config.fallback_tier`、`resource_pool_config.tier` 共用同一套 `model_tier_policy.tier_code` 档位码体系。
15. ModelGateway 从模型池和 Key 池中选择可用模型和 Key，支持管理员对 Agent 的底座模型配置。
16. ExecutionCoordinator 执行 direct/single/multi/deep 路径，Agent 间通过 A2A 协作，工具通过统一 ToolInvoker 调用。
17. AgentResultNormalizer 将不同 Agent 输出标准化。
18. ResultSynthesizer 合并结果、处理冲突、隐藏内部细节、生成最终答案。
19. RoutingObservabilityService 记录全链路决策、候选、过滤原因、成本、错误。
20. 前端通过 SSE 展示低细节进度和最终答案，管理员可在后台查看高细节日志。
```

### 5.5 Agent 子集与工具子集的核心约束

目标架构中，模型不能直接面对完整 Agent 池或完整工具池。更准确地说，系统也不应该只有一个"大池子"，而应该是多个按领域、能力和工具类型拆分的小池子。

```text
任务 -> 识别相关 Agent 子池 -> 子池内候选召回 -> 策略过滤 -> 排序裁剪 -> 跨池 Agent 子集
任务 + 选中 Agent -> 识别相关工具子池 -> 子池内候选召回 -> 策略过滤 -> 排序裁剪 -> 每个 Agent 的工具子集
```

示例：

```text
用户需求：帮我把这张产品图优化一下，并生成一个前端落地页代码
  -> 图片 / 设计子任务：从办公或图像 Agent 子池召回 P 图、视觉优化 Agent
  -> 编程子任务：从编程 Agent 子池召回 UI、前端 Agent
  -> 工具子集：图像处理 MCP / 设计工具 + 代码生成工具 / 文件工具
  -> A2A 多 Agent 协作执行
  -> 主入口统一汇总结果
```

这两个"跨子池动态子集"是系统可控性的核心：

1. 降低上下文噪声，避免把几十上百个 Agent 或工具塞给模型。
2. 限制权限边界，避免普通用户或低风险 Agent 调用敏感工具。
3. 控制成本，避免简单任务误触发强 Agent 或高成本工具。
4. 提高路由质量，让模型只在高相关候选中做选择。
5. 支持跨领域任务，例如同时涉及图片、代码、文档、数据分析。
6. 保持 MCP 与 A2A 的职责边界：MCP 是工具池能力，A2A 是 Agent 协作通道。

### 5.6 会话上下文与任务会话层（2026-10-29，2026-11-16 强化）

长会话（用户长期不换会话）由四层承托：

1. **上下文编排器（单一权威）**：`internal/core/context/ContextOrchestrator` 统一产出
   `PromptBundle`（近期原文 + 分段摘要 + 事实台账）与 `context_ledger`。assistant /
   direct_answer / app_debug / intent / openapi / wechat / web_app 均经它取上下文，
   禁止调用点自行 `trim_messages` 或摘要。预算来自 admin `context_budget`。
2. **分段摘要 + 事实台账**：`conversation_segment` 持久化「边界 + 章摘要 + 本段事实」；
   轮后异步检查，关段条件为**消息数 / token / 空闲小时任一达标**（admin
   `context_budget` 的 `segment_close_max_messages|tokens|age_hours`，0=关闭该条件；
   默认 60 条 / 8000 token / 24 小时）。摘要提示词上限 1200–1600 字，生成后按
   `summary_max_chars` 截断；**摘要模型失败时用确定性降级摘要（`trigger=degraded`）
   推进边界**，避免下一轮退化为读全量历史。历史段按「扫描最近 40 段
   （`segment_recall_scan`）+ 中文 2-gram/单字/英文词 + 新近度」重排取 3 段注入；召回段在
   summary 预算内预留 35%，且摘要截断统一保留尾部（最新结论），避免「召回内容被
   尾部裁剪丢掉」。
   `conversation.fact_ledger` 存用户明确说过的姓名/偏好/约束/ID/路径/决策，永不参与压缩。
3. **自动轮换 + 交接（2026-11-16）**：`AssistantAgentService._maybe_rotate_conversation`
   在每轮解析助手会话时判定；`rotation_max_turns`（默认 300 轮）或
   `rotation_idle_hours`（默认 0=关闭）达标即新建会话，交接 `fact_ledger` /
   最新段摘要（写入 `handoff_summary`）/ `desktop_device_id`，并用
   `previous_conversation_id` 指回旧会话。旧会话不删除、可在完整面板回看；
   SSE 首帧回传新 `conversation_id`，前端零改动。手动「新对话」不交接，只记录指针。
4. **嵌套任务会话**：`task_session` 是子任务的持久投影（执行态权威仍是
   `SubtaskRegistryService`）。默认 inline（只有卡片，不建会话）；长任务/手动触发时可
   `POST /conversations/<root>/tasks/<id>/detach` 提升为子会话。只读详情
   `GET /conversations/<root>/tasks/<id>` 从 `message_agent_thought` 回看过程。
   子会话默认不进最近会话列表、不写用户日记/长期记忆、父删子删、artifact 随会话清理。

工具结果在进入 Agent state 前分档：<1.5k token 原文、1.5k–12k 结构压缩、>12k 落
`context_artifact` 并只给摘要 + `read_artifact` 分页回读；旧工具结果按组折叠（保留最近 5 组）。
checkpoint 有 TTL（默认 3 天）+ 单线程保留最近 50 个，会话彻底销毁时清理。

**已知边界**：detach 后子任务不会在子会话里实时重跑（当前在完成时写回结果供回看）；
向量召回、子会话计费 roll-up、子会话内容从用户检索中排除仍为后续项；跨段召回当前是
词面级重排（非语义）。**合成 1000 轮 soak（2026-11-16，`api/scripts/session_soak_bench.py`）**
实测上下文 1173 → 1250 字符（+6.6%，有界）、7 段、credits 汇总 p95 47.9ms；真实账号
跨月 soak 仍待做。详见
[实施计划](../superpowers/plans/2026-10-29-session-context-and-nested-sessions.md) 与
[单会话强化计划](../superpowers/plans/2026-11-16-single-session-context-ab.md)。



### 5.7 工作项、授权快照与副作用队列（2026-11-03）

长任务/审批/主动动作不再各自维护一套「需要人处理」的状态，统一到持久化工作项：

| 组件 | 单一权威 | 边界 |
|---|---|---|
| 工作项 | `WorkItemService` + `work_item` / `work_mandate` / `work_item_event` | 持久化生命周期投影；底层 ChatRun / ScheduleTaskRun / TaskSession / ToolConfirmation 仍是执行明细；不新建执行器 |
| 授权快照 | `MandateService` | 审批创建时固化 scope/strength/策略版本/命中规则；恢复前按当前策略复核，策略变更要求重新确认 |
| 副作用队列 | `EffectService` + `effect` 表 + `effect_tasks.dispatch_effects` | 只承载编排类副作用（当前 `deliver` 审批通知、`launch` 定时任务派发）；幂等、保序、退避、重启恢复；Celery 仍是调度器 |
| 事件源 | `ProactiveSourceRegistry` | 7 类内部事件注册为 source；调用方统一 `run_source(kind, **kwargs)`，新增源不改 `ingest` 主链路 |
| 模型研判 | `ProactiveAssessmentService` | 规则 Gate 之后的轻量判断；模糊候选先 shadow，accept 后升级 feed；observe 只记录 `would_accept`；模型失败不投递 |
| 注意力 | `proactive_feed.requires_action` / `attention_rank` | 列表按注意力等级排序；`/proactive-feed/attention-count`；审批页「工作项」页签提供恢复/取消/时间线 |

接线：`GET/POST /work-items*`；`internal.task.work_item_tasks.reconcile_work_items` / `cleanup_work_items`；`internal.task.proactive_assessment_tasks.assess_proactive_feed`。当前生产路径只产生 `queued/running/waiting_person/failed/done/cancelled`；`idle/review/blocked` 为状态机预留，暂无生产者。明确边界：`task_session` 只记录不自动重跑；`autonomous` 的 `execute` 仍降级为 `confirm`（无通用执行器）；Effect 未接 `reply` / `relay`。

### 5.8 实时语音双链路与任务转交（2026-11-20）

语音不再只有「VAD→ASR→Agent→TTS」一条串联管线，新增豆包端到端实时语音（S2S）作为默认交互链路，两条链路共用同一套前端事件契约。

| 层 | 单一权威 | 说明 |
|---|---|---|
| 链路模式 | `GlobalControlConfigService.get_config("realtime_voice")` | `provider=pipeline/doubao_s2s`；API Key 以 Fernet 密文入库（`api_key_encrypted`），admin 只回显 `***`；运行时 `RealtimeVoiceService.load_realtime_voice_config()` 15s 缓存，更新即时失效 |
| 协议编解码 | `doubao_realtime_protocol.py` | 4 字节头 + event/session_id/payload；`StartConnection` 帧与官方示例逐字节一致；错误帧单独解析 |
| 连接与会话 | `doubao_realtime_client.py` | `wss://openspeech.bytedance.com/api/v3/realtime/dialogue`；`X-Api-Key + X-Api-Resource-Id=volc.speech.dialog`（新版语音控制台鉴权，**不带旧版 `X-Api-App-Key`**，带上反而 403）；上行 16k PCM、下行 24k PCM；`input_mod=keep_alive` 抗空闲超时；库层 WS ping 关闭（网关不回 pong） |
| 事件映射 | `RealtimeVoiceService._handle_s2s_frame` | 451→`rt.transcript`、450→`rt.barge-in`、550→`rt.agent(source=s2s)`、352→`rt.pcm`(base64)、359→`rt.turn-complete`；空闲/缺数据错误静默重连（1s 退避），鉴权类错误才提示 |
| 意图分流 | `voice_intent_router.VoiceIntentRouter` | 唯一判定入口：`chat` 交给 S2S 自答，`task` 打断 S2S → Agent 执行 → `ChatTTSText` 交回 S2S 播报；以 `ASREnded(459)` 为「用户说完」的权威信号，不依赖 `is_interim` |
| 任务执行 | `RealtimeVoiceService._collect_agent_answer` | Agent 同步流收集完整答案与 `conversation_id`（跨轮复用），余额不足等错误话术同样播报，避免用户只听到沉默 |
| 前端播放 | `RealtimeVoiceDock.vue` | `rt.pcm` 用 AudioContext 顺序排队无缝播放；`rt.barge-in` 立即清空队列；`pipeline` 的 MP3 `rt.audio` 路径保留 |
| 上下文延续 | `RealtimeVoiceService._load/_save_voice_dialog_id` | 豆包按 `dialog_id` 服务端保留最近 20 轮；建连时从 Redis（2h TTL）带上次 `dialog_id`，实现断线重连/重新打开语音坞后接着聊（实测跨连接记住「我叫林小雨」） |

边界与已知限制：

- 豆包端到端 S2S **不支持原生工具调用**（官方协议无 function-calling 事件），因此任务能力只能经 `VoiceIntentRouter` 转交 Agent；闲聊/情绪表达由 S2S 负责。
- 音色：S2S 默认音色可用 `saturn_*`（SC2.0 角色音色）与 `ICL_*`/`zh_female_*_uranus_bigtts`（实测均可用）；**音色设计**（`/api/v3/tts/voice_design`）需要语音控制台购买「音色设计」资源并分配 `S_` speaker_id，未购买时返回 `resource ID is mismatched`，接入点已在 admin 音色字段预留。
- 语音 API Key 与方舟 API Key（`VolcanoArk` provider）是两套凭证：S2S 用语音控制台 Key；`doubao-seed-voice-design` 等方舟模型用方舟 Key。
- `S2S` 的 `UsageResponse(154)` 已归一写入 `billing_usage_event`（`source_type=voice_s2s`、`quantity`=三类 token 之和、`cost_credits=0` 留痕）；**统一计价尚未接入**（`billing_unit` 无语音单位，需先确定语音单价/换算策略）。

### 5.9 实时状态信号通道（前端轮询事件化，2026-11-22）

**问题**：前端曾有 20+ 处 `setInterval` 各自轮询状态（任务胶囊 5s、任务坞 2s、移动端 run 2s、队列 4s、审批 15/30s、待确认 30s、文档/Agent 通知兜底 5s……）。页面切后台、用户没操作、状态无变化时都在打接口。实测 `GET /assistant-agent/running-tasks` 单次 8–17ms / 118B（空态），单用户可忽略，但它随在线数线性增长，是稳定的后台底噪。

**收敛后的单一机制**（新增状态类需求必须复用，禁止再写高频轮询或新建推送通道）：

| 层 | 单一权威 | 说明 |
|---|---|---|
| 服务端发布 | `api/internal/service/realtime_signal_service.publish_realtime_signal(account_id, signal, payload)` | 唯一发布出口；**一个事件名** `realtime_signal` + payload `{signal, payload}`；**一个房间** `realtime:<account_id>`；走 `RedisManager.emit` → Redis pub/sub → uvicorn 内 AsyncServer 转发，Celery/API 任意进程可用；失败只记 debug，不影响业务主流程 |
| 订阅 | `websocket_handlers.handle_subscribe_realtime` | 前端 `emit("subscribe_realtime", ack)` 加入账号房间；与文档/Agent/成品通知同一鉴权与房间语义 |
| 信号清单 | `SIGNAL_*` 常量 | `running_tasks`（任务出现/开始/会话绑定/结束/取消）、`conversations`（会话列表变化，预留）、`approvals`（审批待办创建/确认/取消/超时，驱动侧栏角标与审批页刷新）、`chat_queue`（入队/出队/认领/重排）、`background_tasks`（预留）；**新增业务域只加常量**，不新建事件名/房间 |
| 发送点 | `ChatRunService.create / mark_running / update_progress(conversation_id 首次回填) / finish / force_finish / request_cancel`；`ChatQueueService.enqueue / pop_next / push_front / claim_next`；`ToolConfirmationService.create_confirmation / notify_confirmation_resolved` | 状态真正变化处推送；`update_progress` 只在会话首绑时推，避免逐帧风暴 |
| 前端连接 | `ui/src/shared/services/realtime-signal.ts` | 全局单例、每窗口一条 Socket.IO 连接；只在 `App.vue` 建立/断开（凭证或 realm 变化时重连）；组件用 `subscribeRealtimeSignal(handler)` 订阅，不各自建连 |
| 前端轮询基座 | `ui/src/shared/hooks/use-adaptive-polling.ts`（`createAdaptivePolling` / `useAdaptivePolling`） | 所有状态类轮询统一用它：页面隐藏自动暂停、`run` 返回 `false` 表示无变化则连续 `idleAfter` 次后从 `activeMs` 退避到 `idleMs`、`wake()` 立即刷新、`setTimeout` 递归防请求堆叠、`inFlight` 期间的 `wake` 记为 `pendingWake` 并在本轮结束后补拉 |
| 前端接入 | WidgetShell / TaskDock / MobileChat / HomeView / web-apps IndexView / MyAppChatPanel / approvals ListView / MobileAdminShell / use-chat-queue / ChatWorkLog / `useApprovalsLive`（桌面侧栏 + 移动端审批角标） / 两个通知轮询兜底 | 收到对应信号调用 `wake()`；未收到时按 30–60s 兜底。状态可见性由推送保证，兜底只为断线/丢失收敛 |

实测（2026-11-22，测试账号，75s 窗口，注入桌面 bridge 的 /widget）：
- 空转 `running-tasks` 请求从 5s/次（≈15 次）降到 1 次（无任务时）；
- 对话开始/结束的信号在 0.1–0.3s 内到达并触发刷新（created / started / conversation_linked / finished 全链路）；
- 任务胶囊的「会话绑定」信号让卡片在 `conversation_id` 回填瞬间可跳转，不必等轮询周期。

禁止事项：新增状态类能力时直接写 `setInterval`；为同一业务域新建第二个 socket 事件/房间；把逐帧进度（token/答案增量）接到信号通道（仍走 SSE/run 事件流）。

**会话级通知并入（2026-11-22 第二批）**：文档索引/渲染结果、Agent 构建完成、成品就绪、小钰主动动态原本各建一条 Socket.IO 连接（每窗口 4 条），现全部改走同一 `realtime_signal`：

- 后端发布点：`NotificationService.create_notification`（渲染/视频编辑/索引结果的**单一入口**）、`app_task`（Agent 构建完成）、`artifact_notification_service`（成品就绪）、`proactive_delivery_service`（主动动态）；`render_tasks` / `video_edit_tasks` 不再单独 emit（避免同一信号发两次）。
- 前端：`createNotificationWebSocket` 改为「按 signal 过滤统一连接」，4 个 hook（document/agent/artifact/proactive）与 `App.vue` 的接口不变；signal 名沿用 `document_index_notification` / `agent_notification` / `artifact_ready` / `proactive_feed_notification`。
- 删除：4 组独立订阅 handler 与注册项、`ws_manager.emit_notification_to_user`、`proactive_feed_room`、以及前端 4 条独立连接实现（旧 hook 测试合并为 `use-notification-websocket.spec.ts`）。
- 结果：每窗口 Socket.IO 连接数 **6 → 2**（统一实时信号 + 实时语音独立连接）；设备定向通知仍保留 `device:<id>` 房间（按设备隔离 + 归属校验，语义不同）。

### 5.10 会员常驻工作区（P0–P2，2026-12-10）

**问题**：一次性沙箱与云端浏览器都无法支撑「24 小时待命 + 跨天保留文件」——
沙箱任务结束即销毁；云端浏览器每次新 context、无共享文件系统（Manus 自己也只
能让用户「temporarily take control of the browser」）。

**三层能力**（细节见 [12-agent-workspace.md](modules/12-agent-workspace.md)）：

| 层 | 单一权威 | 说明 |
|---|---|---|
| 持久登录态（P0） | `BrowserProfileService`（Fernet 加密 `storage_state`）+ worker `save_profile` | 账号级一份，`browser_action` 的 `save_login`/`clear_login` 是唯一入口 |
| 常驻工作区（P1） | `AgentWorkspaceService` → `WorkspaceScheduler` → `AgentHostClient`（**工作机在独立云服务器**） | 调用链唯一，工具/admin/定时任务都走它；daemon 单文件只依赖标准库 |
| 文件互通（P2） | 容器内 `agent_workspace_browser.py`（persistent profile `/work/.browser-profile`） | 经 daemon 的 `exec` 通道访问 127.0.0.1:9222，不新开端口 |

**关键不变量**：

- `agent_workspace.account_id` 唯一（一个会员一个工作区），`host_id` 粘性（卷在那台机器）。
- 容器：只读根 + `cap-drop ALL` + pids/memory 限额 + 只挂 `/work`；生产 `runsc`（gVisor），
  缺失时**告警降级 runc**，不静默。
- 停容器前必须 `close` 容器内浏览器（flush cookie/localStorage），否则休眠后登录态丢——
  单一入口 `WorkspaceScheduler.stop_container`（用户 stop / 空闲回收 / admin 强制休眠）。
- 会员校验走 `membership_resolver`（唯一权威），非会员返回 `membership_required` + 降级提示。
- `host_workspace` 与一次性沙箱（`10-sandbox-runtime.md`）**分工写进工具描述**：沙箱跑一次性代码，
  工作区才持久；不再造第二个常驻执行入口。

## 6. 设计原则

### 6.1 默认简单，必要时复杂

系统不应所有任务都走多 Agent 和强模型。默认策略应为：

```text
简单问题 -> 便宜模型直接回答
中等问题 -> 单 Agent 执行
需要工具 -> 单 Agent + 少量工具
复杂问题 -> 强模型 / 深度思考 / 多 Agent
高风险任务 -> 请求确认或拒绝执行
```

### 6.2 LLM 负责语义，策略负责边界

LLM 可以判断用户意图，但不能决定安全边界。

必须由确定性策略控制：

- 用户权限。
- 工具权限。
- 高风险操作。
- 成本上限。
- 模型档位。
- 是否允许创建、修改、删除。

### 6.3 工具池可检索，不可无约束调用

Agent 不应面对完整工具池。每次执行只允许看到：

```text
任务相关 + 用户授权 + Agent 授权 + 风险可接受 + 成本可接受 + 健康可用
```

的工具子集。

### 6.4 Agent 池必须结构化

Agent 不应只依赖名称和描述被路由。每个可调度 Agent 需要结构化元数据。

### 6.5 调度过程必须可观测

每次主入口调用必须回答：

- 为什么用这个模型？
- 为什么选这个 Agent？
- 为什么调用这些工具？
- 花了多少成本？
- 哪里失败了？
- 是否发生 fallback？

### 6.6 后台线程必须经统一入口归还数据库 session

容器化改造后 `app_context()` 是 **no-op**（`internal/server/http.py` 的
`Http.app_context` 直接 yield，注释即"service 层不再依赖 Flask app context"）。
**进入 app 上下文不再提供任何资源生命周期保障**；而 SQLAlchemy `scoped_session`
按线程绑定，线程内首次 `db.session.query(...)` 即开启事务，必须显式
`db.session.remove()` 才会结束事务并归还连接。

历史上仓库有三道 session 归还网，但**互不相交**，恰好漏掉了「service 层自建线程」：

| 归还机制 | 位置 | 覆盖边界 |
|---|---|---|
| 线程池清理 | `support._to_thread` 的 `finally` | 仅 HTTP 路由经它调用的路径 |
| 请求兜底 | `asgi_app._clear_request_scope`（teardown） | 仅主线程（teardown 不跑在后台线程） |
| 任务兜底 | `celery_app.AppContextTask.after_return` | 仅 Celery 任务生命周期 |

于是任何 `threading.Thread(target=...)`、`ThreadPoolExecutor.submit(...)` 或裸
`asyncio.to_thread(...)` 进入 app_context 跑 DB 后，线程退出时 session 悬空，
连接停在 `idle in transaction`，累积至 `max_connections` 耗尽，并阻塞 DDL
（实测：一条 `ALTER TABLE admin_user` 被其表锁阻塞数分钟；另一次实测同一条
`SELECT account...` 连接卡住 1h08m）。

**强制约定**：新增任何「后台线程 / 线程池 / `asyncio.to_thread` 中访问数据库」
的代码，必须经统一辅助 `internal/lib/runtime_context.py`：

| 场景 | 用法 |
|---|---|
| `threading.Thread(target=...)` / `ThreadPoolExecutor.submit(...)` | `target=run_in_app_context(fn)` |
| `asyncio.to_thread(fn, ...)` | `await to_thread_in_app_context(fn, ...)` |
| 工具闭包 / 短逻辑（含已自行进入 app_context 时） | `with app_session_scope():` / `with session_scope():` |

设计要点：

- **可重入**：只有最外层作用域退出时才 `remove()`。内层提前归还会回滚外层
  未提交的事务，制造比泄漏更难排查的"写丢失"；嵌套深度记录在线程本地
  （`threading.local`，不可用 contextvar——后者会被复制进子线程，导致子线程
  继承父线程深度而**永不归还**）。
- **不夺取所有权**：进入作用域前若调用方已有 session（HTTP 请求线程 / Celery
  任务），退出时不 `remove()`，其生命周期仍由调用方负责。
- **清理静默**：`remove()` 失败或无引擎时不得反噬业务主流程。

防回退守卫（回归即 CI 失败）：

- `test/internal/lib/test_runtime_context.py`：行为级锁定上述三条契约；
- `test/internal/service/test_session_cleanup_guard.py`：AST 静态扫描
  `internal/` 与 `app/`，冻结「裸后台线程 + DB 访问」写法，并含检测器自测
  （防止守卫本身退化为恒真）。

## 7. 角色与使用边界

### 7.1 管理员

管理员负责：

- 配置 Agent。
- 配置 MCP 和工具。
- 配置模型档位。
- 配置工具风险等级。
- 配置 Agent 可使用的工具类别。
- 配置用户可使用的能力。
- 查看路由日志和成本日志。
- 调优 Agent 描述、标签和策略。

### 7.2 普通用户

普通用户负责：

- 在主入口输入需求。
- 查看结果。
- 使用已分配能力。
- 创作分身（通过「我的分身」`/personas` 入口；`/studio` 占位页已删除）。

普通用户不应看到：

- 配置中心。
- Agent 池内部。
- 工具池内部。
- 模型选择细节。
- Prompt 和工具参数。
- 路由候选和过滤细节。

普通用户在创作上下文中可以看到：

- 自己创作的分身列表与草稿。
- 自己分身的调用数据与收益。
- 其他创作者的公开主页与已发布分身。
- 但仍不可看到池治理、路由策略、系统资源配置等管理端内容。

### 7.3 系统

系统负责：

- 自动选择模型。
- 自动选择 Agent。
- 自动选择工具。
- 控制成本。
- 控制权限和风险。
- 汇总结果。
- 记录全链路日志。


---

> **以下章节已拆分至子文档，请点击链接查看完整内容。**

## 8. 动态子集归集与策略过滤设计

> 内容已拆分至子文档，本节为标题索引。

子节索引：
- 8.1 为什么需要动态子集
- 8.2 Agent 多子池归集流程
- 8.3 跨子池 Agent 子集输出
- 8.4 工具多子池归集流程
- 8.5 跨子池工具子集输出
- 8.6 RuntimeToolMountService
- 8.7 执行前约束与执行后校验

## 9. Agent 池设计

> 内容已拆分至子文档，本节为标题索引。

子节索引：
- 9.1 Agent 元数据
- 9.2 Agent 子池设计
- 9.3 Agent 来源
- 9.4 Agent 路由策略

## 10. 工具池设计

> 内容已拆分至子文档，本节为标题索引。

子节索引：
- 10.1 工具池范围与统一抽象
- 10.2 工具元数据与治理映射
- 10.3 工具风险等级
- 10.4 动态工具检索原则
- 10.5 池治理与运行时打通

详见子文档：[modules/01-agent-tool-pool.md](./modules/01-agent-tool-pool.md)


## 11. 知识库双层设计

> 内容已拆分至子文档，本节为标题索引。

子节索引：
- 11.1 系统级知识库
- 11.2 管理员身份与知识库归属边界
- 11.3 用户个人知识库（11.3.1 用户长期记忆库 / 11.3.2 用户资料内容库 / 11.3.3 两类差异对比）
- 11.4 检索优先级与隔离策略
- 11.5 现有知识库能力评估
- 11.6 与工具池的关系
- 11.7 知识库板块与分区体系（P1 已落地）

详见子文档：[modules/02-knowledge-base.md](./modules/02-knowledge-base.md)


## 12. 模型路由、模型池、Key 池与成本控制

> 内容已拆分至子文档，本节为标题索引。

子节索引：
- 12.1 模型档位（含 12.1.1 模型池与 Key 池）
- 12.2 复杂度判断
- 12.3 成本策略（含 12.3.1 实时计费与手动终止）
- 12.4 模型升级策略

## 13. Orchestrator 执行模式

> 内容已拆分至子文档，本节为标题索引。

子节索引：
- 13.1 执行模式
- 13.2 快速路径
- 13.3 复杂路径

## 14. ResultSynthesizer 设计

> 内容已拆分至子文档，本节为标题索引。

子节索引：
- 14.1 输入
- 14.2 输出
- 14.3 职责
- 14.4 与记忆系统的集成

## 15. 可观测性与审计

> 内容已拆分至子文档，本节为标题索引。

子节索引：
- 15.1 必须记录的事件
- 15.2 管理员可见信息
- 15.3 日志保留与脱敏策略

详见子文档：[modules/03-orchestration-infra.md](./modules/03-orchestration-infra.md)


## 16. 脑启发记忆系统（v5.0 新增）

> 内容已拆分至子文档，本节为标题索引。

概览子节索引（[memory-system/00-overview.md](./memory-system/00-overview.md)）：
- 16.1 设计原则
- 16.2 脑启发架构映射
- 16.3 最小闭包抽象：(Ledger, Views, Policy)
- 16.4 System 1 / System 2 双系统架构
- 16.5-16.15 详细内容索引
- 16.11 技术栈适配（PostgreSQL 18 + pgvector + Neo4j）
- 16.14 实现路线图（P0-P5）
- 16.15 与知识库系统的集成关系
- 16.19 Hermes 优秀基因吸纳与演进路线（v5.2 新增）

详细实现见三个专题子文档：
- [memory-system/01-data-models-and-write-path.md](./memory-system/01-data-models-and-write-path.md) — 数据模型与写入路径
- [memory-system/02-storage-and-retrieval.md](./memory-system/02-storage-and-retrieval.md) — 存储层与读取路径
- [memory-system/03-consolidation-skill-policy-api.md](./memory-system/03-consolidation-skill-policy-api.md) — 巩固引擎、技能池、Policy 与 API


## 17. 文件存储与对象存储架构

> 内容已拆分至子文档，本节为标题索引。

子节索引：
- 17.1 设计目标
- 17.2 架构分层（业务层 + 运行时代理 + 三后端）
- 17.3 核心组件（ObjectStoragePort / StorageBackend / RuntimeStorageProxy / StorageConfigService）
- 17.4 存储配额与用量计量（P1 新增）
- 17.5 后端实现（LocalStorageService / CosService / AliyunOSSService）
- 17.6 配置项清单
- 17.7 文件元数据模型
- 17.8 文件上传调用链
- 17.9 切换后端操作指南
- 17.10 与记忆系统冷存储的关系
- 17.11 安全要求
- 17.12 后续演进路线
- 17.13 分片上传（P2B 已落地）

详见子文档：[modules/06-file-storage.md](./modules/06-file-storage.md)


## 18. 社交社区架构设计（v4.0 新增）

> 内容已拆分至子文档，本节为标题索引。

子节索引：
- 18.1 社区架构分层
- 18.2 会话分享与导出
- 18.3 用户主页与内容流
- 18.4 AI 辅助社交
- 18.5 隐私与安全边界

## 19. 用户共创分身与创作者经济

> 内容已拆分至子文档，本节为标题索引。

子节索引：
- 19.1 核心概念定义
- 19.2 分身与现有架构的关系
- 19.3 创作门槛分层设计（L0 模板 / L1 对话 / L2 编排 / L3 代码）
- 19.4 质量门槛与审核成本控制
- 19.5 积分经济模型
- 19.6 用户侧创作入口
- 19.7 管理端资源运营板块的新定位
- 19.8 分身入池与治理
- 19.9 第一阶段范围与后续演进

详见子文档：[modules/04-social-creator.md](./modules/04-social-creator.md)


## 20. 安全要求

> 内容已拆分至子文档，本节为标题索引。

子节索引：
- 20.1 权限边界
- 20.2 Prompt 注入防护
- 20.3 高风险工具策略

## 21. 关键风险与应对

> 内容已拆分至子文档，本节为标题索引。

本章为整体内容，包含 8 项关键风险与应对矩阵（成本失控 / 路由不稳 / 工具误用 / 安全越权 / 响应变慢 / 结果冲突 / 过度设计 / 破坏现有功能），以及资源删除与回收站的统一策略（21.1 见子文档）。

子节索引：
- 21.1 资源删除与回收站统一策略（跨模块，含账号 `recycled` 锁定生命周期与留存期策略）

详见 [modules/05-security-risk-decisions.md](./modules/05-security-risk-decisions.md)。

## 22. Feature Flag 与回滚策略

> 内容已拆分至子文档，本节为标题索引。

本章为整体内容，包含全部编排 Feature Flag（单一事实源 `api/internal/entity/orchestration_feature_flag_entity.py` 的 `ORCHESTRATION_FEATURE_FLAG_CODES`，含 `ENABLE_ORCHESTRATOR` / `ENABLE_MULTI_AGENT_EXECUTION` 等 8 项；旧链路的 `ENABLE_CONDUCTOR` / `ENABLE_AGENT_METADATA_ROUTING` / `ENABLE_COST_MODEL_ROUTING` / `ENABLE_MODEL_ASSIGNMENT_POLICY` / `ENABLE_RESULT_SYNTHESIZER` 已于 2026-10-29 删除，`ENABLE_AUTO_DEEP_THINKING` 由迁移 `ce25023b57e8` 删除）+ 业务开关（`auth_switch_service.AUTH_CODES`，`list_flags` 会附加展示）及回滚原则。详见 [modules/05-security-risk-decisions.md](./modules/05-security-risk-decisions.md)。

## 23. 成功指标

> 内容已拆分至子文档，本节为标题索引。

子节索引：
- 23.1 产品指标
- 23.2 成本指标
- 23.3 路由指标
- 23.4 工程指标

## 24. 公共 AI 资源配置板块（v5.1 新增）

> 内容已拆分至子文档，本节为标题索引。

子节索引：
- 24.1 背景与定位（含 24.1.1 问题定义 / 24.1.2 设计目标 / 24.1.3 设计原则）
- 24.2 数据模型（含 24.2.1 `public_ai_feature_config` 表 / 24.2.2 索引与约束 / 24.2.3 Alembic 迁移）
- 24.3 46 个预置 AI 功能清单（24.3.1 图标 2 个 / 24.3.2 记忆 11 个 / 24.3.3 路由 10 个 / 24.3.4 助手 6 个 / 24.3.5 会话 6 个 / 24.3.6 对话 6 个 / 24.3.8 生成 5 个 / 计费汇总 13 billable + 33 非 billable；24.3.7 为已移出的 4 个工具计费开关，不属于模型绑定目录）
- 24.4 模型取用策略（含 24.4.1 `get_feature_model` 两级回退与绑定失效告警 / 24.4.2 `model_type` 过滤防类型错配 / 24.4.3 40 处调用点改造）
- 24.5 计费集成（含 24.5.1 `CreditService.consume_for_feature` / 24.5.2 billable 调用点集成 / 24.5.3 失败处理）
- 24.6 架构理念与最佳实践（含 24.6.1 记忆系统精准度优先异步执行 / 24.6.2 模型选择原则 / 24.6.3 降级策略层级 / 24.6.4 异步精准架构）
- 24.7 Admin 后台管理（菜单位置 / 列表页 / 编辑页仅 4 字段可编辑 / API 端点 / 权限）
- 24.8 与其他模块的集成（§12 模型路由 / §16 记忆系统 / §13 Orchestrator / 计费系统）
- 24.9 实施验证清单
- 24.10 后续演进

详见子文档：[modules/07-public-ai-config.md](./modules/07-public-ai-config.md)

## 25. 指挥官架构与 Prompt 模板管理（v5.2 新增）

### 25.1 指挥官 ConductorService

指挥官是 v5.2 引入的决策层，取代了原 Orchestrator 中 TaskClassifier + TaskPlanner + PoolIntentResolver + ExecutionModeSelector 四个串行模块。

#### 25.1.1 设计动机

原 Orchestrator 多模块串行存在三个问题：
1. **延迟累积**：每个模块独立调用 LLM，4 次串行调用延迟叠加
2. **上下文丢失**：模块间传递的是结构化字段，原始用户请求的语义在传递中衰减
3. **决策不一致**：分类和拆解分两步做，可能出现分类判定与拆解策略矛盾

指挥官用单次 LLM `with_structured_output(ConductorPlanModel)` 一体化输出完整编排计划，解决上述问题。

#### 25.1.2 输入

| 输入 | 来源 | 说明 |
|---|---|---|
| 用户请求 | /home 输入 | 原始 query |
| 会话摘要 | ConversationService | 上下文压缩摘要 |
| 预算等级 | budget_level | normal/strict/loose |
| 余额 | balance_credits | 用户剩余积分 |
| 图片数量 | image_url_count | 输入模态判断 |
| Agent 池摘要 | _build_agent_pool_summary | 轻量，仅 name+label+description+capabilities+task_keywords |
| 模型池摘要 | _build_model_summary | 直查 `resource_pool_config`（status=active，按 tier 升序，实时数据），仅 model_id+name+capabilities+sub_pool+cost_tier+model_type |
| 系统 Prompt | prompt_template 表 | admin 后台可编辑，YAML→DB 同步 |

#### 25.1.3 输出 ConductorPlan

```json
{
  "execution_mode": "direct_answer | single_agent | multi_agent_parallel | multi_agent_sequential | reject_or_confirm",
  "intent": "任务意图简述",
  "complexity": "simple | moderate | complex",
  "reason": "决策原因",
  "direct_answer": "直接回复内容（仅 direct_answer 模式）",
  "agents": [
    {
      "task_id": "t1",
      "title": "子任务标题",
      "description": "子任务描述",
      "agent_pool": "general | coding | office | data | research",
      "required_capabilities": ["coding", "translation"],
      "model_tier": "1 | 2 | 3",
      "depends_on": [],
      "risk_level": "safe | medium | high",
      "expected_output": "期望输出说明"
    }
  ],
  "aggregation_strategy": "concat | summarize | best_of",
  "risk_level": "safe | medium | high",
  "estimated_cost_tier": "low | medium | high"
}
```

#### 25.1.4 模型档位对齐机制

指挥官输出的 `model_tier` (1/2/3) 是算力档位，与 `public_ai_feature_config.fallback_tier` (1-5) 能力档位体系需要对齐：

| 指挥官 model_tier | 含义 | 对应 fallback_tier |
|---|---|---|
| 1 | 轻量省钱 | 1（经济） |
| 2 | 标准 | 2（标准） |
| 3 | 强模型 | 3（强力） |
| 4（自动升级） | 视觉模型 | 4（视觉），required_capabilities 含 vision 时触发 |
| 5（自动升级） | 长上下文模型 | 5（长上下文），required_capabilities 含 long_context 时触发 |

升级规则：`_resolve_effective_tier(agent)` 取 model_tier 和 capability 升级档位中的较高值。

#### 25.1.5 硬约束校验

校验失败自动回退 `single_agent` 模式，保证系统可用性：
1. execution_mode 必须是枚举值之一
2. direct_answer 模式下 agents 必须为空
3. agent 数量 ≤ MAX_AGENTS_PER_PLAN
4. model_tier 必须是 1/2/3 之一
5. multi_agent_parallel 模式下 depends_on 必须为空

#### 25.1.6 计费隔离

| 执行模式 | 计费方式 |
|---|---|
| direct_answer | 指挥官 LLM 成本由系统承担，经 BillingUsageAggregator 返回，**不扣用户额度** |
| single_agent / multi_agent | 下游 Agent 执行成本由用户承担，正常扣费 |

direct_answer 路径不调用 `CreditService.consume_for_feature`，避免双重计费（系统承担指挥官成本 + 用户承担回答成本）。

#### 25.1.7 工具选择归属

指挥官**不产出工具选择结果**（ConductorPlan 只含 `agents[]` 的 agent_pool / required_capabilities / model_tier），工具选择下沉到执行层：

- **主链路**：`OrchestratorService.build_tool_subset(account_id, query=...)`（`ToolSelectorService`：关键词快通道 + LLM 语义兜底）产出工具子集 → `RuntimeToolMountService` 挂载。
- **multi_agent**：每个子任务按**其自身 `description`** 调用**同一入口** `build_tool_subset`（经 `MultiAgentExecutor.subtask_tool_resolver` 注入，由 `assistant_agent_service._build_subtask_tool_resolver` 构造），逐子任务独立解析并挂载；resolver 缺失或抛错时回退主链路工具集。

`build_tool_subset` 是工具选择的**唯一权威路径**，主链路 routing 与子任务自检索共用，不得引入第二套实现。指挥官决策（`ConductorService.decide`）不再自行构建工具子集，其返回的 `tool_subset` 恒为 `None`，由 `OrchestratorService.decide` 消费该决策时统一填充。

**时效性查询的确定性收口（2026-10-30，2026-12-05 补挂载层）**：`internal/core/agent/freshness_policy.py` 是「是否需要实时信息」的唯一判定入口（纯规则、无 DB/LLM）。`ConductorService.plan()` 在调用 LLM 前先判定：命中新闻/天气/价格/当前时间等时效查询时直接产出 `single_agent` 计划（`required_capabilities=["web_search"]`），不再让 LLM 决定是否直答；`ConductorService._fallback_plan()` 与 `OrchestratorService._simple_fallback_decision()` 同样对时效查询保留带工具的单 Agent，避免 Conductor 异常时退化回「没有联网权限」的直答。用户明确说「不用搜索/凭你的知识回答」时不触发。实时信息提示词集中在系统提示词库 `freshness_policy`，首页助手与直答路径共用。**2026-12-05 补齐工具挂载层的消费**（此前消费链只到路由层就断了：实测「看看今天的热搜」一个检索工具都没挂、天气查询挂的是只能打开已知 URL 的 `web_extract`/`browser_action`）：`ToolSelectorService._finalize_selection()` 消费同一权威，把 `web_search` 确定性前置；`FreshnessDecision.opted_out_search` 把「明确拒绝联网」与「不需要实时信息」区分开，避免关键词通道把「不用搜索」当命中而硬挂搜索工具。同日新增 `recall_gate.is_pure_social()` 与 `is_trivial()` 的分工——前者判「是否需要任何工具」（工具选择用）、后者判「是否需要个人记忆」（记忆召回用），纯外部事实只对后者 skip。

**系统提示词库的双源可见性（2026-11-21）**：`SystemPromptLibraryService` 把 `system_prompts.yaml` 的条目 seed 成「系统提示词库」知识库文档（`metadata.source` = `catalog` / `custom`）。`custom` 文档不被 YAML 覆盖——这是管理员编辑的保护，但曾导致 **YAML 侧的规则改进静默不生效**（实测：`agent_system_prompt_template` 停在 762 字符旧版，前一天新增的「实时信息事实底线」从未进入线上 prompt，且无任何信号）。现行约定：① seed 遇到 `custom` 且 `content_hash` 与 YAML 不一致时记 WARNING（含 key 与「管理端可重置」提示）；② 管理端条目返回 `yaml_outdated=true`，运营据此「重置为默认」；③ **改 `system_prompts.yaml` 后必须验证运行时 `get_prompt_or_default()` 已含新内容**（YAML 改动不触发热重载，custom 会挡住覆盖）。

**工具数量上限**来自 `cost_policy.max_tool_count`（`CostPolicyService.build_policy`：simple 3 / medium 6 / complex 10 / budget=low 4 / 余额不足 0），经 `OrchestratorService.build_tool_subset(..., max_tools=...)` 传入（为 `None`/非正数时回退默认 5）。关键词快通道的命中上限为 `min(max_tools, ToolSelectorService._MAX_KEYWORD_HITS)`（`_MAX_KEYWORD_HITS = 6`），避免「明明有关键词命中却只取 3 个」的漏选。

**执行中追加工具（request_more_tools）**：子代理执行中发现现有工具不足时，可调用运行时注入的元工具 `request_more_tools`（`internal/core/agent/meta_tools/request_more_tools.py`，**不**走 builtin provider 注册体系）。它复用同一入口 `build_tool_subset` 按能力描述选择、再经 `RuntimeToolMountService` 治理加载，由 `AgentTaskExecutor._attach_meta_tools` 写回 `agent.agent_config.tools`（`FunctionCallAgent._llm_node` 每轮重读该列表，故本次执行的后续轮次即生效）；provider 由 `assistant_agent_service._build_extra_tool_provider` 构造，仅经编排层，**不经过指挥官**。工具池无匹配能力时明确告知缺什么（承接原已删除 `handle_escalation` 的「缺能力告知」语义）。

#### 25.1.8 子代理未达成的上报与修复回路

子代理「跑完但没做成」在历史实现中不可检测：`AgentTaskExecutor` 正常结束时恒为 `errors=[]`、`confidence=1.0`，而 `ExecutionCoordinatorService._has_failures` 只看 `errors`，导致 `plan_repairer` 永不触发。现补齐：

- **零成本标记**：子代理系统提示词约定「确实无法完成时独立成行输出 `无法完成：<原因>`」（`system_prompts.yaml` 的 `agent_system_prompt_template` / `agent_system_prompt_template_no_tools`），`AgentTaskExecutor._detect_blocked` 解析出 `blocked` / `blocking_reason`。
- **可疑补自评**：约定标记未命中、回答极短（< 20 字符）且任务描述足够具体（≥ 20 字符）时，经 `LanguageModelService.get_feature_model("subtask_completion_evaluation")` 调一次 LLM 自评（prompt key `subtask_completion_evaluator`）；自评不可用（无模型/异常）时保持原判定，不误报阻塞。
- **判定透传**：`OrchestratedAgentResult` 新增 `blocked` / `blocking_reason` 字段与 `failed` 属性；`_has_failures`、依赖失败传播（`failed_ids`）、重试判定、全局兜底、`failed_count` 统计统一改用 `failed`。
- **修复回路**：`ExecutionCoordinatorService` 把 `failed` 的子任务结果交给 `plan_repairer` → `ConductorService.repair_plan` 把失败原因（含 `blocking_reason`）与「是否需要升档 / 换更强的 Agent 池」写入重规划 query，由指挥官重新拆解并重跑。

### 25.2 Prompt 模板管理

#### 25.2.1 设计目标

将系统级 prompt（如指挥官 prompt）从硬编码迁移到数据库管理，支持 admin 后台编辑，无需修改代码或配置文件。

#### 25.2.2 数据模型 prompt_template 表

| 字段 | 类型 | 说明 |
|---|---|---|
| prompt_key | VARCHAR(64) PK | prompt 标识，如 `conductor` |
| name | VARCHAR(128) | 显示名称 |
| category | VARCHAR(64) | 分类，如 `routing` |
| description | TEXT | 描述说明 |
| content | TEXT | prompt 正文，支持 `{变量名}` 插值 |
| variables | JSONB | 变量声明 |
| source | VARCHAR(32) | `catalog`（YAML 同步）/ `custom`（admin 编辑后标记） |
| source_path | VARCHAR(512) | YAML 源文件路径，reset 时用于重新加载 |
| content_hash | VARCHAR(128) | 内容哈希，用于同步去重 |
| enabled | BOOLEAN | 是否启用 |
| version | INTEGER | 版本号，每次编辑 +1 |

#### 25.2.3 YAML→DB 单向同步

```
api/internal/core/prompts/
├── index.yaml          # prompt 索引，列出所有 prompt_key 和文件路径
└── routing/
    └── conductor.yaml  # 指挥官 prompt 原始内容
```

同步规则（`PromptSyncService.sync_yaml_to_db`）：
1. 应用启动时执行一次
2. `source=catalog` 的记录：content_hash 不匹配时更新内容
3. `source=custom` 的记录：**跳过，不覆盖** admin 的编辑

#### 25.2.4 Admin 后台管理

融合进"系统知识库"板块的 Prompt 模板页签：

| 操作 | API | 说明 |
|---|---|---|
| 列表 | GET /admin/prompt-templates | 支持分类过滤；只返回元数据 + `content_preview`（200 字），不返回全量 content（详情按需拉取，避免首屏 138KB） |
| 详情 | GET /admin/prompt-templates/{prompt_key} | 返回完整 content |
| 编辑 | PATCH /admin/prompt-templates/{prompt_key} | 更新 content/description/enabled，source 标记为 custom |
| 重置 | POST /admin/prompt-templates/{prompt_key}/reset | 从 source_path 指向的 YAML 文件重新加载，source 改回 catalog |

#### 25.2.5 运行时读取

`PromptSyncService.get_prompt(prompt_key, **variables)`：
1. 从 DB 查询 enabled=True 的记录
2. 用 variables 填充 `{变量名}` 插值
3. 返回填充后的 prompt 字符串
4. 查询失败时调用方使用兜底 prompt（如 `_FALLBACK_CONDUCTOR_PROMPT`）


## 25A. 登录会话策略：按客户端类型 + 设备隔离（2026-10-13 建立，2026-12-13 修复）

**问题**：登录签发此前是「一次登录吊销该账号全部会话」——网页端登录会把桌面端顶下线，桌面端随即
`设备注册失败: http_401`，本机能力（文件/终端/浏览器/视频出片）整条不可用，而客户端界面看不出异常。

**现策略**：会话表 `account_session.client_type`（`web` / `desktop` / `mobile`）承担隔离维度——

| 项 | 规则 |
| --- | --- |
| 类型来源（单一权威） | `AccountService._resolve_client_type()`：显式头 `X-Client-Type`（白名单）> UA 兜底，且 UA **只认本产品**：`yujianwo-desktop`→desktop；`yujianwo-mobile` / Capacitor / Android WebView（`; wv`）→mobile；其它一律 `web`。**ZCode/VSCode 等其它 Electron 壳的内嵌浏览器归 web**（2026-12-13 事故：UA 含 electron 一律判 desktop，导致内嵌浏览器登录吊销真实桌面端会话） |
| 登录吊销 | 双层隔离：只吊销**同 `client_type` 且同 `device_id`** 的旧会话（同设备重登换 token）；跨类型/跨设备互不影响。**`device_id` 为空时不再自动吊销任何会话**（旧客户端或头被拦掉时避免一次登录踢掉全部同类设备，2026-12-13 实测修复） |
| 设备标识 | 前端 `request.ts` 在 `buildRequestOptions` 单点给**所有请求**（含登录）带 `X-Device-Id`：桌面用主进程注入的稳定 deviceId，Web 用 localStorage 稳定 UUID；App 另带 `X-Client-Type: mobile` |
| 新设备二次验证 | `AccountService._login_challenge_risk_reason()` 为唯一判定入口：①新设备（该账号历史会话中从未出现此 device_id，且账号有过登录历史）→ `new_device`；②既有异地/新 IP 判定 → `new_ip`。命中后按已绑定且已验证的邮箱/短信发码（`begin_login`）；**两者都没绑定时直接放行**（`challenge_skipped_no_channel` 日志），否则用户会被卡死在登录页 |
| 设备管理页「退出其它设备」 | 不传 `client_type` → 保持吊销**全部**会话的显式语义 |
| 桌面端注入 | Electron 主进程 `webRequest.onBeforeSendHeaders` 单点注入 `X-Client-Type: desktop`；CORS `Access-Control-Allow-Headers` 必须同时放行 `X-Client-Type` 与 **`X-Device-Id`**（缺后者会让预检拦掉设备头，device_id 恒空） |
| 手机端 | App（Capacitor WebView，`; wv`）→ `mobile`；手机浏览器归 `web`（浏览器环境，与桌面浏览器靠 device_id 区分） |

迁移 `b91ffaac5f5a`（新增列 + 复合索引 + 按 UA 回填存量：含 Electron 判为 desktop，其余 web）。

**连带修复**（同批，桌面端 0.1.2）：

- **冷启动清凭证竞态**：界面首批请求可能早于「主进程凭证回填 localStorage」，无 token 收到 401 即触发
  登出 → 把主进程 safeStorage 里**有效**的凭证删除并吊销本机设备。现改为「先回填凭证再挂载界面」，
  且**无 token 的 401 不清凭证**（语义边界：只有确实带了 token 的 401 才代表凭证失效）。
- **worker 孤儿占端口**：宿主被杀后 Windows 复用其 PID，看门狗只认 PID 会永远判「宿主存活」→ worker
  永不自退并占住 8765-8769，后续实例被迫漂移端口。现按「PID + 宿主镜像路径」双重校验。

## 25B. 账号标识：中文用户名与可编辑用户ID（2026-11-29 落地，2026-12-11 扩展）

**问题**：国内用户习惯用中文名字直接注册/登录，旧规则 `^[A-Za-z0-9]{3,32}$` 强制英文；同时
分销开关开启时，前端仍把邀请码展示为「选填」，手机号注册与 OAuth 首次建号两条路径还能绕过邀请码。

**现策略**：

| 项 | 规则 |
| --- | --- |
| 用户名唯一权威 | `api/internal/lib/username_policy.py`：NFKC 归一化；允许中文（CJK 基本区/扩展A/〇）、英文字母、数字、`_ - ·`；2~24 位；首尾必须是中文/字母/数字；禁止纯数字、空白、表情、零宽/控制字符、仿冒官方名称（管理员/官方/客服/admin/root/support/小钰等） |
| 查重 | 英文大小写不敏感（`lower(username)`），存储保留用户输入形态 |
| 用户ID（可变） | `account.user_no`：注册时随机分配 8 位数字，唯一索引（迁移 `7f3a9b2c5d81`）；用户可在设置里改为 6~32 位数字（首位不能为 0），全局不可重复（含历史纯数字用户名），**自然月只能改一次**（北京时间，`AccountService.update_user_no`，时间记录在 `account.user_no_changed_at`，迁移 `u8s9e0r1n2o3`）；所有建号路径（自助/OAuth/手机/管理员代建）仍自动分配，生成时避开历史纯数字用户名 |
| 账号ID（固定） | `account.id`（UUID）：内部唯一身份标识，用户不可见、不可改；用户端个人资料**不展示**，管理端客户列表同时展示用户ID（可变）与账号ID（固定） |
| 登录标识解析 | `AccountService.get_account_by_identifier()`：含 `@` 按邮箱；合法用户ID（6~32 位数字、首位非 0）优先按 `user_no`、未命中再兼容历史纯数字用户名；其余按用户名 |
| 前端 | `shared/utils/auth-validation.ts` 与后端同规则；登录占位「用户名 / 用户ID / 邮箱」；资料页展示用户名与可编辑用户ID（可复制、内联编辑，含本月冷却提示） |
| 分销必填 | `AccountService.distribution_invite_required()` 为唯一判据；直注/邮箱/手机注册共用 `_validate_invite_code`，OAuth 首次建号在分销开启时直接拒绝（已有账号/绑定不受影响） |

**风险边界**：简繁/形近字属于不同码位，仍视为不同用户名（视觉相似无法完全消除）；仿冒官方名称
用黑名单收敛。用户ID 仅本人资料与管理端可见，登录接口沿用既有失败计数与 15 分钟锁定；
「每月改一次」按北京时间自然月判定（次月 1 日 00:00 恢复），改为与当前相同的值不消耗当月额度。

## 26. 已确认决策与后续讨论点

> 内容已拆分至子文档，本节为标题索引。

子节索引：
- 26.1 已确认决策（41 条）
- 26.2 设计决策与未解决问题（6 条已确认设计决策 + Knowledge Convergence Note）

## 27. 总结

> 内容已拆分至子文档，本节为标题索引。

本章为整体内容，包含演进路径总结（主路径 + 社区与创作者经济支线）与后续推荐路径。

详见子文档：[modules/05-security-risk-decisions.md](./modules/05-security-risk-decisions.md)


## 计费链路（2026-11-06，2026-12-03 全量补链）

资源定价在「模型池 → 资源定价」，运行时统一走 `resource_billing_service.charge_resource`（PricingEngine → CreditService → billing_usage_event），展示分两本账：用户端会员中心（个人算力余额/流水）与 admin 计费中心（模型计费 / API 计费两分区）。用户端不可创建工具或资源，所有资源均为平台资源。

### 计费覆盖矩阵（2026-12-03 全量核查后）

计费有**两道闸门**，缺任一即静默免单：① 资源行（`resource_pool_config`，含 `pricing_mode=per_call` 与价格）；② `public_ai_feature_config` 对应行的 `billable=True`（`feature_billable()` **缺行即 False**）。

| 能力 | 资源类型 | 计量方式 | 计费入口 | feature_key |
|---|---|---|---|---|
| 对话/编排（token） | chat/multimodal | input+output token | `charge_for_message` / `BillingUsageAggregator` | `assistant_agent` / `direct_answer` 等 |
| 网页搜索 | web_search | 1 次 | `search_provider_service` → `charge_api_tool` | `api_tool`（`engine=search`） |
| API 工具 | api_tool | 1 次 | `api_provider_manager` → `charge_api_tool` | `api_tool` |
| 图片生成 | image_generation | **张数 × 单张百万像素分档** | `image_generate._charge_generated_images` | `image_generation` |
| 视频生成 | video_generation | **出片成功后的实际秒数**（幂等标记 `ai_video_job.billing_charged`） | `bailian_video_tasks._charge_video_job` | `video_generation` |
| 语音合成 | tts | 实际字符数 | `audio_tools.tts_speak._charge_audio_usage` | `tts` |
| 语音识别 | asr | 识别文本量 | `audio_tools.audio_transcribe` | `asr` |
| 视觉分析 | multimodal | token | `vision_invoke._charge_vision_usage` | `vision_analyze` |
| 重排兜底 / 标签 / 摘要 | chat | token | `charge_for_feature` | `rerank_fallback` / `tag_assignment` / `conversation_summary` |
| 数字人 | digital_human | 秒（预扣+结算） | `talking_video_billing_service` | `digital_human` |
| 分身调用 | persona | 固定算力/次 | `charge_resource(fixed_sell_credits=…)` | `persona_call` |
| 内置工具 / MCP / Skill | builtin/mcp/skill | 1 次（**需管理员在资源定价页为具体工具建行配价**；未配价保持免费） | `tool_billing_wrapper.resolve_tool_resource` → `charge_resource` | `builtin_tool` / `mcp_tool` / `skill_run`（**计费开关，不属于公共 AI 模型绑定**） |

规则：

- **自计费工具不得被包装层重复扣**：按真实用量计费的工具（生成/语音/搜索/数字人）登记在 `tool_billing_wrapper.SELF_BILLED_PROVIDERS`，包装层跳过它们。
- **失败不计费**：图片全部候选失败、视频未出片、转写/分析抛错都不落账；已产出资产后的计费异常**不回滚交付**（只记 warning）。
- **承诺"成本必记"**：即使不扣用户（系统承担/无账号），也写 `billing_usage_event` 供计费中心看真实支出。
- 历史缺陷（2026-12-03 修复）：`tool_billing_wrapper` 查 `model_type in (builtin/mcp/skill)`，但这几类**不在 admin `MODEL_TYPES` 白名单**、线上库零行，且对应 `*_tool` feature 键缺失 → 所有工具调用从未扣费；图片/视频/语音/视觉也无计费调用。现已全部补齐（迁移 `z8a9b0c1d2e3` + feature seed）。

### 计费归因与触发分类（2026-12-18）

公共 AI / 模型 / 资源计费统一按**触发场景**归因，不再用「系统内部 vs 用户外部」拍脑袋划分平台成本：

- **触发分类**（`model_failover_context.trigger_kind`）：`user_turn`（用户消息后的会话/上下文内自然衍生）、`user_action`（用户主动操作）、`user_delegated`（用户委托的定时任务执行、小钰主动研判/主动动态、会话后记忆写入、文档解析）、`platform`（管理端 Agent 调试、质量归因、被动预热等平台治理/基础设施）。
- **用户承担**：非 `platform` 触发且 `billable=true` 且有账号 → 扣用户（`CreditService.consume_for_feature`）并写 `billing_usage_event`；归因键优先 `message_id`，缺失用活动 id（`schedule_run_id` / `proactive_feed_id` / `knowledge_document` 等）写入事件 `task_id` 与流水 `source_id`，计入消息/会话统计。
- **平台承担**：`platform` 触发 / 无账号 / `billable=false` → 不扣用户，但**始终写平台成本事件**（`account_id=NULL`、`actual_credits=0`，尽量按 PricingEngine 填 `estimated_credits/cost_credits`）；同一条链路（`run_in_app_context` / `propagate_context` / Celery 任务入口重建 scope）保证上下文不丢。
- **归属上下文传播**：`AssistantAgentService.chat`、`FunctionCallAgent`、`DirectAnswerExecutor`、`OrchestratorService`、执行协调器线程池、记忆召回/摘要/记忆写入 worker、主动研判任务、定时任务执行、文档索引/L2、WebApp/微信/OpenAPI/A2A 调试入口等均在入口注入或在嵌套层继承 `trigger_kind/activity_kind/activity_id`，中间层不得覆盖为默认值。
- **管理端 Agent**：不再登记为公共 AI 配置项（无独立模型绑定）；`AdminAgentChatService` 复用 `assistant_agent` 主模型解析链，强制 `trigger_kind=platform`，记账仍标 `admin_agent` 以写入平台成本事件。

## 对话排队与打断（2026-11-17）

交互式对话新增「运行中提交」两条支路，队列状态放服务端 Redis，跨设备/跨入口一致：

- **立即发送（打断）**：前端先停止当前 run（`pause_queue=false`），等终态收口（8s 超时后 force-stop）再走原发送链路。
- **排队等待**：写入 `agent:chat-queue:<conversation_id>`（Redis list，FIFO，上限 100），
  当前轮结束后由在线端原子认领（`SET NX` active 锁 + processing zset）并走**各入口既有发送链路**；
  发送成功 ack，失败 release 回队首，认领后 60s 未确认自动回收。
- **停止 = 暂停队列**：`/assistant-agent/chat/runs/<id>/stop` 的 `pause_queue`（默认 true）冻结队列；
  用户点「继续发送」清除暂停并立即认领。
- **服务端派发（2026-11-17）**：run 收口后由 worker 调 `ChatRunDispatchService.dispatch_next_from_queue`
  自动创建并投递下一条（暂停/会话运行中/派发锁三重检查），因此**所有端关闭时队列也会继续执行**；
  派发失败回退队首，连续 3 次自动暂停队列。
- **前端逐字接管**：run 化入口不再客户端认领，改为轮询 `active_run_id` 后订阅
  `GET /runs/<id>/stream?after=0`，运行中创建空占位回放、结束后 reload 历史；多端各自订阅同一 run
  （多端同步展示，不重复派发/扣费）。帧计数 `frame_count` 供增量订阅去重。
- **执行位置**：队列项在入队时固化会话绑定（`conversation.desktop_device_id`），排队后其他端切换位置不影响。
- **外部入口 run 化（2026-11-17）**：我的应用 / Web App / 管理端调试的同步 SSE 提交改为
  「run + `run_external_chat` 任务 + 帧日志」，按 `entry_kind` 分派到既有 service 生成器；
  会话「执行中」标记收敛到 `conversation_running` 单一权威。管理端 run 订阅/停止走 `/admin/chat-runs/*`。
  `ChatRunDispatchService` 的服务端队列派发覆盖这四类入口（`assistant_agent` / `app_debug` / `web_app` / `admin_debug`；
  2026-12-15 补齐外部入口，派发投递统一走 `celery_app.send_task` 并校验 task_id，失败把 run 收口为 failed）。
- **对话入口统一与 Profile 分层（2026-12-15）**：`ConversationProfile` 注册表声明各入口政策——
  仅 `user_assistant` 允许小钰身份认知；应用运行时只用应用 preset，管理端 Agent / 开发者调试面工具化中性、
  不注入用户端人格。`admin_agent` 对话接入 run 帧底座（`/admin/agents/<id>/chat` 创建 `admin_agent` run；2026-12-18 起固定平台计费上下文、复用用户端 assistant_agent 主模型解析、不再有公共 AI 配置项，
  `/admin/chat-runs/*` 状态/重连/停止并按发起管理员校验属主；worker 侧按管理员当前状态与角色实时重算权限，
  支持 `cancel_check` 停止）。应用运行时收敛到 `AppRuntimeService` 公共 runner（`build_agent_state` /
  `accumulate_agent_thought` / `format_agent_event_frame` / `iter_agent_stream` / `apply_governance_tool_subset`），
  WebApp / 微信 / OpenAPI / 分身 / A2A 不再各写一套工具-状态-流帧装配；对话提交 payload 统一
  `ChatRunDispatchService.build_task_payload` + `send_run_task`（HTTP 主入口 / 队列 / 邮件回复 / 后台唤醒 / 工作项恢复共用）。
  **2026-12-18 运行时消费补齐**：`internal/core/agent/prompt_policy.py` 按 `ConversationProfile.prompt_policy` 为
  `assistant_agent` 置顶注入 身份与人格（系统知识库）→ 表达纪律 → 记忆自然表达，再拼操作规则；进度旁白按
  `entry_kind` 仅在用户端共享表达纪律，应用/调试/管理端只保留中性任务说明。
- **断点续传（2026-11-17）**：`GET /runs/<id>/stream?after=N` 按原始帧下标回放，引导 ping 帧标记
  `synthetic: true` 不占游标；前端 `connectRunStream` 统一维护游标、指数退避重连（最多 3 次）。
  手动发送（拿到 run_id 后）与自动派发的外部 run 接管共用该能力；发送请求本身失败不自动重发（防重复扣费）。
- **跨端接管入口矩阵（2026-12-01 全量核对）**：进行中 run 的「换端/换入口接着看」在各端共用
  `useExternalRunStream` 与 `probeConversationActiveRun`，但**每个入口都必须同时具备三要素**，
  缺一即出现「帧收到了界面不更新」或「恒判已完成」：

  | 入口 | 路径 | `probeActiveRun` + `refreshProbe()` | `ensureMessage` 返回响应式对象 | loading 用 `attachedMessageId` |
  |---|---|---|---|---|
  | PC Web 首页 | `/home?conversation_id=` | ✅ 历史加载后 | ✅ `messages.value[0]` | ✅ |
  | 移动 Web / App | `/m/session/:id` | ✅ 历史加载后 | ✅ | ✅ |
  | Web App 分享页 | `/web-apps/:token` | ✅ 会话切换后 | ✅ | ✅ |
  | 管理端调试 | `/admin/app-editor/...` | ✅ | ✅ | ✅ |
  | 桌面组件 | `/widget` | 自有 `resumeActiveRun`（`use-widget-chat`） | reactive 占位 | `item.loading` |
  | 我的应用面板 | `/space/apps` 内嵌 | **不接**（面板无历史分页，无「打开已有会话」场景） | ✅ | ✅ |

  三处历史坑（已修，勿回退）：
  1. `ensureMessage` 必须返回 `messages.value[0]` 而非原始对象——`unshift` 后元素被 Vue 包成 Proxy，
     返回原始对象会让后续 `applyChatStreamEvent` 改到未托管对象上（SSE 200 但界面零变化）。
  2. `:loading` 不能用本端 `message_id` 判定——换端后它是本端发送变量、恒为空，外部 run 永远被判「已完成」；
     必须用 hook 暴露的 `attachedMessageId`。
  3. 组件形态单独实现（组件窗口不走完整面板路由），新建占位时必须用 `getChatRunStatus(runId)`
     回填用户原始提问，否则只显示一条没有提问的助手卡。
- **构建产物三套**：Web `ui/dist`（`npm run build`）、桌面 `ui/dist-desktop`（`build:desktop`，
  hash 路由 + 排除管理端）、App `ui/dist-mobile`（`build:mobile`，Capacitor `webDir`）。
  改前端后三者都要重建：App 用的是 `dist-mobile`，只重建 `dist` 的话手机端仍是旧代码。
- **边界**：公开应用预览（匿名 `service_api`）不接入；管理端调试走 `/admin` 前缀的同一队列服务。

单一权威：后端 `ChatQueueService`，前端 `useChatQueue` + `ChatComposer` 内的队列条/选择弹窗。
