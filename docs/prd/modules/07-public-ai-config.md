# 公共 AI 资源配置板块（v5.1 新增）

> 本文档为主架构文档 Chapter 24 的子模块，定义 钰见我 平台级公共 AI 能力的资源配置、模型路由、成本归属与计费策略。
>
> **主文档**: [../architecture-design.md](../architecture-design.md) §24
> **相关模块**: §12 模型路由 / §16 记忆系统 / §13 Orchestrator

---

## 24.1 背景与定位

### 24.1.1 问题定义

钰见我 平台存在 40+ 个系统级 AI 调用点（`get_feature_model()` 生产调用在 `api/internal/` 下共 40 处、33 个文件，2026-10-27 AST 实测），分散在记忆系统、对话路由、助手引导、内容生成等链路。原设计存在三个核心问题：

1. **模型选择硬编码**：每个调用点独立调用 `get_cheap_chat_model()`，无法按需切换模型，admin 无法介入
2. **成本归属混乱**：用户直接受益的 AI 能力（如直接回答、代码助手）与系统基础设施能力（如记忆检测、路由判断）共用同一成本中心，无法准确计费
3. **类型不匹配风险**：图像生成类能力（如 `icon_image_generation`）可能误匹配文本对话模型，导致运行时失败

### 24.1.2 设计目标

引入统一的 `public_ai_feature_config` 配置层，将"用哪个模型做这个 AI 任务"从代码层下沉到数据库层：

- **集中管理**：admin 通过后台界面统一配置 45 个公共 AI 能力的模型、降级策略、是否计费（工具计费开关不在本目录）
- **类型隔离**：通过 `model_type` 字段强制 chat / image 类型匹配，防止类型错配
- **成本归属**：通过 `billable` 字段与统一触发分类 `trigger_kind`（`user_turn` / `user_action` / `user_delegated` / `platform`）共同决定：用户触发且 `billable=true` 扣用户并归因到消息/活动；`platform` 或无用户上下文只写平台成本事件（`account_id=NULL`），绝不扣用户
- **降级路径**：未配置时按 `fallback_tier`（模型池数字档位 `0`~`5`）从模型池自动选取兜底模型

### 24.1.3 设计原则

| 原则 | 说明 |
|---|---|
| 配置优先 | 所有公共 AI 调用必须经过 `get_feature_model(feature_key)`，禁止直连 `get_cheap_chat_model` |
| 系统预设非编辑 | `feature_key` / `feature_name` / `feature_category` / `feature_description` 由系统预置，admin 不可改 |
| 仅 4 字段可编辑 | `model_config_id`（下拉）/ `fallback_tier`（下拉）/ `enabled`（勾选）/ `billable`（单选）|
| 不支持增删 | 45 个 AI feature_key 由迁移 seed 与启动补齐（`_BUILTIN_FEATURES`）共同预置，admin 不能 create/delete，只能 edit |
| 类型严格匹配 | `model_type` 决定下拉列表过滤范围，图像类只能选图像模型 |

---

## 24.2 数据模型

### 24.2.1 `public_ai_feature_config` 表

| 字段 | 类型 | 说明 |
|---|---|---|
| `feature_key` | VARCHAR(64) PK | 功能标识，如 `memory_explicit_detection` / `direct_answer` |
| `feature_name` | VARCHAR(128) | 功能中文名，系统预设 |
| `feature_category` | VARCHAR(64) | 分类。AI 功能实际使用：`icon` / `memory` / `routing` / `assistant` / `conversation` / `chat` / `generation`（`general` 为历史默认值）；工具计费开关单独使用 `tool`，不计入公共 AI 目录 |
| `feature_description` | VARCHAR(512) | 功能描述，系统预设 |
| `model_type` | VARCHAR(32) | 模型类型：`chat` / `image_generation` / `web_search` / `embedding` / `rerank` / `audio` 等，决定下拉过滤范围 |
| `model_config_id` | UUID FK→`resource_pool_config.id` | 绑定的模型配置（可为空，表示走 fallback）。保存时必须是存在且 `status='active'` 的模型（见 §24.7.4） |
| `fallback_tier` | VARCHAR(64) | 降级档位，**统一为模型池数字档位 `0`~`5`**（`runtime_model_pool_service.TIER_CODES`；`0`免费/极低成本、`1`经济、`2`标准、`3`高性能、`4`视觉、`5`长上下文）。缺省/非法值回落到默认档 `2`（`DEFAULT_TIER`）。历史字符串（`cheap/standard/strong/premium/vision/long_context`）只作为**输入别名**经 `canonical_tier_code` 归一，不再是可选值 |
| `enabled` | BOOLEAN | 是否启用，禁用时直接跳过该 AI 能力 |
| `billable` | BOOLEAN | 是否计费：true=用户触发时扣用户配额（平台触发仍不扣），false=只记平台成本事件；触发分类由 `model_failover_context.trigger_kind` 决定 |
| `deprecated` | BOOLEAN DEFAULT false | 是否已废弃（v5.2 新增）：标记确实无调用点的旧路由 feature_key。当前内置清单无条目使用该语义（`task_decomposition` 已删除）。注意：`task_classification` / `pool_intent_resolution` / `tool_selection` **仍有调用点**，不得再视为「已被指挥官替代」 |
| `last_called_at` | TIMESTAMP NULL | 最后调用时间（60s 频控更新），用于识别未使用配置 |
| `extra_config` | JSONB DEFAULT {} | 扩展配置 |
| `created_at` / `updated_at` | TIMESTAMP | 时间戳 |

> **主键口径**：本表主键是 `feature_key`（非 UUID `id`），feature_key 由代码/迁移预置，admin 只能编辑不能新建删除。

### 24.2.2 索引与约束

- `PRIMARY KEY(feature_key)` — 防重复配置
- `INDEX(feature_category)` — 加速后台分类筛选
- `INDEX(enabled)` — 加速启用状态筛选

### 24.2.3 Alembic 迁移

迁移链：建表迁移为 `a4b5c6d7e8f9_create_public_ai_feature_config`，初始数据由 `b5c6d7e8f9a0_seed_public_ai_feature_defaults` 写入 27 条。此后经 `m8b9c0d1e2f3_cleanup_public_ai_feature_config` 删除 4 条被指挥官替代的旧路由键，`f1a2b3c4d5e6` 与 `f1a2b3c4d5e7` 做字段/档位调整，`ensure_builtin_features()` 启动补齐缺失记录；`h4e5f6a7b8c9_remove_entity_resolution_feature` 删除已下线的 `memory_entity_resolution`；`e5f6a7b8c9d0_normalize_public_ai_fallback_tier` 把库内字符串档位统一改为数字档位（`cheap→1`、`standard→2`、`strong/premium→3`、`vision→4`、`long_context→5`，可回滚）；`d2f3a4b5c6d7_sync_public_ai_billing_standards`（2026-12-18）按新计费口径同步全量种子、删除 `admin_agent` 与 `memory_policy_routing`、清空纯计费开关项的无效模型绑定；`e4c5d6e7f8a9_bind_memory_query_rewrite_fast_model`（2026-12-19）把 `memory_query_rewrite` 按 provider/model_name 查活跃模型绑定到快速小模型（GLM-4-9B，不硬编码环境 UUID），因为它承载召回前的查询改写/跨语言翻译/指代消解，必须在对话预算内完成；`c4f2a7d9e1b3_rebind_memory_query_rewrite_deepseek`（2026-12-19，接在 `b7d8e9f0a1c2` 后）在实测 GLM-4-9B 严格可用率不足后，按用户决定回绑活跃 `deepseek/deepseek-v4.1-flash`（同样按 provider/model_name 查找、模型中不存在时安全 no-op），并配合代码把查询理解超时 2.5s→12s、召回分档预算改为外部 14s / 普通 18s / 开放式 20s / 深回忆 30s、指挥官复杂度等待预算改为 simple 14s / moderate·medium 17s / complex 22s。

**当前代码内置清单共 45 条 AI 功能**（`_BUILTIN_FEATURES` 实测，2026-12-18 移除 `admin_agent` 与 `memory_policy_routing`）+ 4 条工具计费开关（`TOOL_BILLING_SWITCHES`，`feature_category=tool`，只被 `feature_billable` 读取）。`ensure_builtin_features()` 是**只补不删**的幂等补齐，因此全新环境启动后表内应有 49 行（45 AI + 4 计费开关）；存量环境由迁移 `d2f3a4b5c6d7` 对齐种子，但不允许出现清单外的 `fallback_tier` 词表。

迁移幂等性：使用 `INSERT ... ON CONFLICT (feature_key) DO NOTHING` 确保重复执行不重复插入。

---

## 24.3 预置功能清单（代码登记 45 条 AI 功能 + 4 条计费开关）

> **记录来源有两条通道**：① 迁移 seed（`b5c6d7e8f9a0` 写入 27 条，`m8b9c0d1e2f3` 删 4 条 → 23 条，`h4e5f6a7b8c9` 再删 `memory_entity_resolution`）；② 应用启动时 `PublicAIFeatureService.ensure_builtin_features()` 按 `_BUILTIN_FEATURES` 补齐。**代码登记 45 条 AI 功能 + 4 条计费开关**是 `ensure_builtin_features` 的事实源；`assistant_agent` 也已显式登记（早期仅被读取、无补齐写入点的漂移已修正）。
>
> **说明（2026-09-27 回收 4 条路由 feature）**：`task_classification` / `pool_intent_resolution` / `tool_selection` 三条曾被迁移 `m8b9c0d1e2f3` 以「指挥官已完全替代 orchestrator」为由删除，但该理由不成立——`task_classifier_service` / `pool_intent_resolver_service` 仍被 `home_service`（首页）实际调用，`tool_selector_service` 仍由 `OrchestratorService.build_tool_subset` 使用；记录缺失时 `is_feature_enabled` 返回 True、档位回落默认档 `2`，形成**静默降级**（admin 看不到、绑不了模型）。另 `public_agent_router`（`public_agent_a2a_service` 的公共 Agent 二次裁决）此前走了 `load_default_language_model`，从不经过 admin 配置。本次一并显式登记回 `_BUILTIN_FEATURES`，`fallback_tier` 取当时隐式生效的默认档 `2`，**行为零变化**、仅恢复 admin 可配可观测。

### 24.3.1 图标类（2 个，billable=true：应用/工具创建时用户主动触发）

| feature_key | model_type | 说明 |
|---|---|---|
| `icon_image_generation` | image | 通过配置模型生成应用图标（主路径） |
| `icon_prompt` | chat | 生成图像 prompt 文本（辅助图标生成） |

### 24.3.2 记忆系统类（10 个，billable=true，model_type=chat）

| feature_key | 说明 |
|---|---|
| `memory_explicit_detection` | 显式记忆信号检测 |
| `memory_salience_scoring` | 显著性六因子评分决定显式内容写入 FULL 还是 SUMMARY（非显式走日记） |
| `memory_entity_extraction` | 从消息中提取实体、关系、事实 |
| `memory_write_conflict_resolution` | 写入时检测与已有记忆的冲突 |
| `memory_query_rewrite` | 召回前查询理解：口语改写、英文/混合语言翻译、多轮指代消解、跨语言桥接（失败退回原查询） |
| `memory_digest` | Digest LLM 精炼摘要 |
| `memory_compression` | 漏斗压缩 LLM 压缩 |
| `memory_skill_emergence` | 从重复行为涌现可复用技能 |
| `memory_consolidation` | 巩固引擎各阶段（情景→语义 / 冗余合并） |
| `memory_conflict_detection` | 巩固阶段 2 冲突检测 |

> **已下线**：`memory_entity_resolution` 由迁移 `h4e5f6a7b8c9_remove_entity_resolution_feature` 清理；`memory_policy_routing`（PolicyRouter LLM 分类生产从未启用、已删死分支与配置）由迁移 `d2f3a4b5c6d7` 清理。两者不再内置、不可绑定。

> **架构理念**：记忆系统的**后台异步任务**（写入抽取/摘要/巩固/冲突检测等）不影响用户交互响应延迟，追求**精准度而非速度**，应使用**语义理解强大的高推理模型**异步处理——推理模型具备思维链能力，对语义的深度理解远强于非推理 chat 模型，慢几十秒无所谓因为是后台任务。**严禁因超时降级为正则匹配/默认值导致垃圾记忆污染大脑**。详见 §24.6.1。
>
> **例外/现状（召回前查询理解，2026-12-19）**：`memory_query_rewrite` 位于对话召回热路径（改写/跨语言翻译/指代消解），首轮尝试绑 GLM-4-9B 以缩短延迟，但 100 条/类实测**不保证 100% 可用**（见下）；按用户决定已由迁移 `c4f2a7d9e1b3` 回绑活跃 `deepseek/deepseek-v4.1-flash`，并把查询理解超时 2.5s→12s、召回分档预算改为外部 14s / 普通 18s / 开放式回忆 20s / 深回忆 30s、指挥官复杂度等待预算改为 simple 14s / moderate·medium 17s / complex 22s，避免外层等待先于模型超时截断；admin 仍可修改绑定，任何失败/超时仍 fail-open 退回原查询或 `prev+query`。
>
> **GLM-4-9B 首轮实测边界（历史，2026-12-19，100 条/类，见 `docs/research/2026-12-19-memory-latency-precision-benchmark.md §3`）**：原始输出无异常/空输出率 100%，但**不保证 100% 可用**——生产 2.5s 内严格可用率：跨语言翻译 89%、指代消解 90%、查询改写 73%；独立语义 judge 通过率 90% / 99% / 60%；查询改写最弱（会丢编号/引号对象或新增事实）。8 并发时消解可用 68.8%，连续 20 并发下共享线程池/在途上限会大面积跳过（回退原查询/`prev+query`），下游 60+60 条检索仍 100% 靠兜底与多通道托底。**结论：只可作为 fail-open 增强，不能宣称单靠它 100% 完成；按用户决定改绑 DeepSeek 并放宽超时/预算后复测，DeepSeek 结果见下与报告 §4。**
>
> **DeepSeek 复测（100 条/类，终稿 12s 超时 + 指代锚点守卫，1000 条种子账号）**：迁移 `c4f2a7d9e1b3` 回绑 `deepseek/deepseek-v4.1-flash`，查询理解超时 2.5→12s，分档预算外部 14s / 普通 18s / 开放式 20s / 深回忆 30s，复杂度预算 14/17/22s。直连质量：跨语言翻译 100% 严格可用（p50 3.5s / p95 6.4s），指代消解 95%（5 条 `Project xxx` 锚点丢失，经 `resolve` 锚点守卫退回 `prev+query` 后 5/5 检索命中），查询改写 97%（3 条 10.2–10.4s，12s 阈值下 100%；p50 5.4s / p95 8.3s）；独立 GLM-5.3 judge 复评语义通过率 **100% / 99% / 90%**。生产链路：下游跨语言 60 条 100%、followup 60 条 100%；清洁单请求 24 题 100%（p50 1545.7ms / p95 6526.9ms）；完整基准与并发边界见报告 §4。
>
> **当前配置**：`memory_query_rewrite` 绑定 DeepSeek（2026-12-19 回绑，查询理解超时 12s，召回等待预算已同步放宽）；其余 memory_* feature_key 绑定模型池中的高推理模型，fallback_tier 使用模型池数字档位。具体绑定的模型由 admin 在后台「池治理 → 公共 AI 配置」中按需选择，文档不硬编码推荐任何具体模型版本（迁移查找的 provider/model_name 以管理员实际模型池为准）。

### 24.3.2.1 通用类（1 个，billable=true，model_type=chat）

| feature_key | 说明 |
|---|---|
| `knowledge_query_rewrite` | 知识库检索零命中时的查询改写 / HyDE 扩展（用户操作/会话内触发归用户，无上下文时写平台成本；默认随功能开关启用） |

### 24.3.3 路由类（9 个：6 个用户承担 + 3 个平台治理，model_type=chat）

> **`conductor` 计费口径（2026-12-14 用户确认）**：指挥官的成本**计入用户账单**
> （用户发起请求才触发规划）——本地 `public_ai_feature_config.conductor.billable=true`，
> 用量经 LLM 层统一记账进 `billing_usage_event`（`source_type='conductor'`）。
> 是否计费仍由该开关决定，代码不硬编码。

> **v5.2 变更（已被 2026-09-27 修正）**：原判断「4 个路由类 feature_key（pool_intent_resolution / task_classification / task_decomposition / tool_selection）已被指挥官 `ConductorService` 一体化替代，不再作为独立调用点」**部分不成立**：
> - `task_decomposition` 确属死代码（`_stream_multi_agent` 已降级为 single_agent，`TaskDecomposer` 无调用点），保持删除，仍标记 `deprecated`。
> - 但 `task_classification` / `pool_intent_resolution` / `tool_selection` **仍有真实调用点**：`home_service` 使用前两者，`OrchestratorService.build_tool_subset` 使用 `tool_selection`（工具子集仍是唯一权威入口）。记录缺失只会造成静默降级。三条已于 2026-09-27 重新登记回 `_BUILTIN_FEATURES`。
> - **2026-10-29 起 Conductor 是唯一主路由决策引擎**：旧规则链路已物理删除，`ENABLE_CONDUCTOR` 开关已删除；上述三条 feature 保留是因为首页/工具子集仍需独立模型调用，不再代表“两套编排并存”。

| feature_key | 说明 |
|---|---|
| `conductor` | 指挥官决策层模型（输出 ConductorPlan 编排计划） |
| `intent_recognition` | 首页用户意图识别（推荐问题、个性化介绍），与指挥官路由决策无关 |
| `schedule_intent_parser` | 定时任务配置解析（一句话 → cron + 精化 prompt） |
| `pool_intent_resolution` | 按语义把用户意图匹配到 Agent 子池（首页） |
| `tool_selection` | 按查询语义选择最相关的 builtin 工具（`OrchestratorService.build_tool_subset` 唯一入口） |
| `public_agent_router` | 公共 Agent 路由裁决：在召回的公共 Agent 候选中做二次相关性裁决 |
| `subtask_completion_evaluation` | 子任务完成度评估（`agent_task_executor` 判定子代理结果是否达标） |
| `quality_attribution` | 失败任务离线归因（9 类枚举，平台治理，billable=false） |

> **deprecated 字段**：`public_ai_feature_config` 表的 `deprecated` 字段（v5.2 新增）标记被指挥官替代的旧路由 feature_key，运行时不再调用。当前内置清单中**没有**条目使用该语义（`task_decomposition` 已从清单与调用链删除）；`task_classification` / `pool_intent_resolution` / `tool_selection` **仍有调用点**，不得标记为废弃。

> **能力声明一致性（2026-09-29）**：绑定给这些 feature 的模型必须如实声明 `capabilities`。`assistant_agent` / `conductor` / `direct_answer` 等若绑定到未声明 `tool_call` 的模型，`FunctionCallAgent` 会跳过 `bind_tools`——工具装配了却下发给模型为空，模型转而在正文里编造伪工具调用（对齐 [01-agent-tool-pool.md §10.5.3](./01-agent-tool-pool.md)）。后台能力标签**中英文均可**（`工具调用` == `tool_call`，归一化见 `language_model_manager._normalize_capability_to_feature`）。本次修复核查：`assistant_agent` / `conductor` / `task_classification` / `tool_selection` / `pool_intent_resolution` / `public_agent_router` 统一绑定到已声明 `tool_call` 的 chat 模型。

### 24.3.4 助手类（6 个：全部 billable=true，model_type=chat）

| feature_key | billable | 说明 |
|---|---|---|
| `prompt_optimization` | true | 优化用户编写的 Agent Prompt |
| `code_assistant` | true | 代码生成、补全、解释 |
| `schema_assistant` | true | SQL 生成、Schema 解读 |
| `tag_assignment` | true | 标签分配（归因到触发消息/活动；无用户上下文时写平台成本） |
| `vision_analyze` | true | 视觉分析：图片 OCR 与摘要、视频关键帧/逐帧画面描述、视频时间线叙述（多模态模型）。2026-09-20 补登记前一直按「未配置视为启用」回落 tier=2，admin 不可见、不可绑定 |
| `app_auto_creation` | true | 应用自动创建（用户主动发起，归因到创建活动） |

### 24.3.5 会话类（6 个：全部 billable=true，model_type=chat）

> 2026-12-18 口径：会话内自然衍生的 `conversation_summary` / `rerank_fallback` 等归用户并**归因到触发消息**（计入当前消息/会话消耗）；`assistant_agent_intro` 的首页预热线程固定 `trigger_kind=platform`，仅用户显式点击生成才计入用户。

| feature_key | billable | 说明 |
|---|---|---|
| `direct_answer` | true | 简单查询不走 Agent，直接 LLM 回答 |
| `conversation_summary` | true | 会话自动命名 + 关段摘要（归因到触发消息，无上下文写平台成本） |
| `assistant_agent_intro` | true | 首页助手 Agent 介绍文案（预热=平台成本；显式触发=用户） |
| `rerank_fallback` | true | 主检索失败时的重排兜底（会话内衍生归用户） |
| `persona_guide` | true | 分身创作导师（用户主动发起） |
| `persona_call` | true | 合伙人分身调用（用户主动发起） |

### 24.3.6 对话类（6 个：全部 billable=true，model_type=chat）

> 代码 `feature_category="chat"` 的条目与「助手类」分开登记，避免把主对话模型与旁路摘要混为一谈。

| feature_key | billable | 说明 |
|---|---|---|
| `assistant_agent` | true | 助手 Agent 主对话模型（绑定即生效，未绑定按 `model_routing.assistant_fallback_tier` 走档位池）。主对话按消息 token 经 `BillingUsageAggregator` / `consume_for_message` 计费；LLM 层排除清单防重复扣费；管理端 Agent 复用同一模型解析但平台成本 |
| `thought_summary` | true | 异步把本轮已完成的工具动作压成一句第一人称旁白（会话内衍生，归因到当前消息） |
| `action_content_review` | true | 对外发送/发布前独立审查内容风险（会话内衍生，归因到消息） |
| `proactive_assessment` | true | 主动式 Agent 事件研判（`trigger_kind=user_delegated`，归因到 `proactive_feed`） |
| `agent_evolution` | true | 垂直 Agent 自进化（会话内派生归用户；无上下文批处理写平台成本） |
| `digital_human` | true | 数字人口播（按秒计价） |

### 24.3.7 工具计费开关（4 个，**不属于公共 AI 配置**）

> 用户口径（2026-12-14）：「工具相关的、不该出现在公共 AI 配置里面的移走；
> 因为这是两套实现，只用 API 工具管理里面的就可以了」。
>
> 这 4 个 key **不是 AI 功能**：全仓无 `get_feature_model(<key>)` 调用，工具由 Agent
> 自己的 LLM 决定并调用，执行本身不再发起 LLM 调用；它们只被
> `resource_billing_service.feature_billable(feature_key)` 读取，用来决定「谁付钱」。
> 因此它们不在 `_BUILTIN_FEATURES` 模型绑定目录、不出现在本页、不参与一键配置，
> 统一由「工具管理 → 凭证与计费 → 谁来付钱」管理（唯一一套开关实现）。
>
> 存储仍复用 `public_ai_feature_config`（`feature_category='tool'`、`model_type='billing'`），
> 以保证 `feature_billable` 仍是唯一动态闸门；`model_config_id` 恒为空。

| feature_key | 说明 |
|---|---|
| `builtin_tool` | 内置工具计费开关（经 `invoke_tool` → `charge_resource`） |
| `mcp_tool` | MCP 工具计费开关 |
| `skill_run` | 技能 / CLI 计费开关 |
| `api_tool` | API 工具与联网搜索计费开关 |

> `web_search` 已下线并迁入**工具域**（`api_tool` 的 `engine=search` + 按次计价），
> 供应商与 KEY 在「工具 → API 工具」页配置。

### 24.3.8 生成类（5 个，全部 billable=true，按次/按量计价）

| feature_key | 说明 |
|---|---|
| `image_generation` | 图片生成 |
| `video_generation` | 视频生成 |
| `tts` | 语音合成 |
| `asr` | 语音识别 |
| `ocr` | OCR 文字识别 |

### 24.3.9 计费汇总

> 计数按 2026-12-18 `_BUILTIN_FEATURES` 实测：45 条（已移除 `admin_agent` / `memory_policy_routing`；工具计费开关不在本目录）。新增 feature 后必须同步本表，**以代码实测为准**。

| 类别（`feature_category`） | 总数 | billable=true | billable=false |
|---|---|---|---|
| 图标 `icon` | 2 | 2 | 0 |
| 记忆 `memory` | 10 | 10 | 0 |
| 路由 `routing` | 9 | 6 | 3 |
| 助手 `assistant` | 6 | 6 | 0 |
| 会话 `conversation` | 6 | 6 | 0 |
| 对话 `chat` | 6 | 6 | 0 |
| 生成 `generation` | 5 | 5 | 0 |
| 通用 `general` | 1 | 1 | 0 |
| **合计** | **45** | **42** | **3** |

**计费原则（2026-12-18 新口径：按触发场景）**：
- 用户触发（`user_turn` 会话内自然衍生 / `user_action` 用户主动操作 / `user_delegated` 用户委托的定时任务、主动式、会话后记忆写入）且 `billable=true`：用户承担，归因到 `message_id` 或活动 id（`schedule_run_id` / `proactive_feed_id` 等）并计入消息/会话统计；
- 平台治理（`platform`）或无用户上下文：不扣用户，写 `account_id=NULL` 平台成本事件（尽量填 `estimated_credits/cost_credits`）；
- `billable=false` 仅保留 3 个无用户归属的平台治理/被动路由项：`quality_attribution` / `intent_recognition` / `pool_intent_resolution`；
- `admin_agent` 不再是公共 AI 配置项：管理端 Agent 固定 `trigger_kind=platform`，模型解析复用用户端 `assistant_agent` 链路，记账标 `admin_agent` 写平台成本事件；
- 纯计费开关 7 项（`image_generation` / `video_generation` / `tts` / `asr` / `ocr` / `digital_human` / `persona_call`）不消费 `model_config_id`，接口拒绝绑定模型，迁移清空历史无效绑定。

> 工具计费开关（4 个）单独维护，不计入本表；只决定工具调用成本归属，不参与模型绑定。

### 24.3.10 LLM 层记账（2026-12-14，唯一记账入口）

**背景**：feature 级扣费此前散落在各调用点（`ai_service` / `tag_assignment_service` /
`rerank_service` / `conversation_service` / `vision_invoke` …），且多数调用点带
`if account_id is not None` 守卫——调用方不传账号就**永远不记账**（审计实测：
`conductor` / `thought_summary` / `tag_assignment` / `rerank_fallback` 等
「LLM 有调用但账单为 0」）。同时 `charge_for_feature` 只扣算力不写用量事件，
前端「本次/会话消耗」看不到——即「显示 < 扣费」。

**现口径（配置驱动，零硬编码计费名单）**：

| 环节 | 唯一权威 | 说明 |
|---|---|---|
| feature 打标 | `LanguageModelService.get_feature_model()` | 返回的 LLM 代理带 `_feature_key`；`bind_tools` / `with_structured_output` 产生的新代理在 `from_model` / `_with_transform` 继承标签 |
| 记账出口 | `RuntimeFallbackLanguageModelProxy` 的 `invoke` / `stream` / `astream` | 出口统一调 `_record_llm_feature_usage`：`invoke` 从返回消息、`stream`/`astream` 从最后一个带 `usage_metadata` 的 chunk 提取真实用量 |
| 归属 | `model_failover_context`（含 `trigger_kind` / `activity_kind` / `activity_id`；跨线程用 `propagate_context` 或 `run_in_app_context`，跨 Celery 在任务入口重建 scope） | 用户触发按**真实发起人**归属；`message_id` 优先、缺失用活动 id 写入流水 `source_id` 与事件 `task_id`（按消息/会话聚合）；`trigger_kind=platform` 一律清空账号，只写平台成本事件 |
| 计费闸门 | `resource_billing_service.feature_billable(feature_key)` | 读 `public_ai_feature_config.billable`：true 且用户触发/有账号 → 扣费 + 写 `billing_usage_event`；平台触发/无账号/false → 不扣用户但**始终写平台成本事件**（`account_id=NULL`、`actual_credits=0`、`estimated/cost` 尽量由 PricingEngine 计算）。60s 进程缓存 |
| 扣费+账单 | `usage_utils.charge_for_feature` | 唯一扣费入口：扣算力（`consume_for_feature`）并同步写用量事件，保证「扣了多少账单就查到多少」 |

**技术性排除清单**（`_LLM_LAYER_BILLING_EXCLUDED`，不是计费名单）：这些 feature 的用量已由
其他入口结算，LLM 层跳过以防重复扣费——`assistant_agent` / `multi_agent` / `voice_s2s`
（`BillingUsageAggregator` 在 run 级结算）、`direct_answer`（aggregator + 显式 charge）、
`assistant_agent_intro` / `prompt_optimization` / `code_assistant` / `schema_assistant` /
`conversation_summary` / `tag_assignment` / `rerank_fallback` / `vision_analyze`
（调用点已有显式 `charge_for_feature`）。

**换模型决策依据**：指挥官的用量现在与 `single_agent` / `multi_agent` / `direct_answer`
在**同一张 `billing_usage_event`** 上按 `source_type` 可聚合（`conductor` 是否扣费仍由
billable 决定），可直接算「规划/统筹 vs 执行」的 token 占比。

---

## 24.4 模型取用策略

### 24.4.1 `LanguageModelService.get_feature_model(feature_key)` 两级回退

真实实现为 classmethod（[language_model_service.py](../../../api/internal/service/language_model_service.py)）：

```python
@classmethod
def get_feature_model(cls, feature_key: str):
    """两级取模型策略：绑定模型 → fallback_tier 池（失败再走 load_default_language_model）"""
    svc = injector.get(PublicAIFeatureService)
    # Level 0: enabled=false 时直接拒绝调用
    if not svc.is_feature_enabled(feature_key):
        raise FailException(f"公共 AI 功能已关闭: {feature_key}")

    # Level 1: 优先使用功能绑定的模型
    model_config = svc.get_feature_model_config(feature_key)
    if model_config is not None:
        llm = cls._instantiate_model_from_pool_config(model_config)
        if llm is not None:
            svc.touch_last_called(feature_key)
            return llm

    # Level 2: 回退到 fallback_tier（按 model_type 过滤，防止类型不匹配）
    # 档位口径为数字字符串；未配置时由 PublicAIFeatureService 归一化为默认档 "2"
    fallback_tier = svc.get_feature_fallback_tier(feature_key)
    model_type = svc.get_feature_model_type(feature_key)
    llm = cls._get_runtime_chat_model_by_tier(fallback_tier, model_type)
    if llm is not None:
        svc.touch_last_called(feature_key)
    return llm
```

> **档位口径（2026-10-27 统一）**：`public_ai_feature_config.fallback_tier` 与 `resource_pool_config.tier` 统一为**模型池数字档位 `0`~`5`**（`runtime_model_pool_service.TIER_CODES`，`DEFAULT_TIER="2"`）。`PublicAIFeatureService.get_feature_fallback_tier()` 的处理顺序：空值 → 默认档 `2`；历史字符串（`cheap/standard/strong/premium/vision/long_context`）经 `canonical_tier_code` 归一；仍不是合法档位 → **显式 `logger.warning` 并回落默认档 `2`**，绝不把未知值透传给档位解析（否则会静默走默认模型）。映射表的唯一权威是 `runtime_model_pool_service.LEGACY_TIER_ALIASES`，`public_ai_feature_service` 不再维护第二份。
>
> **迁移**：`e5f6a7b8c9d0_normalize_public_ai_fallback_tier` 把库内历史字符串档位改写为数字（`cheap→1`、`standard→2`、`strong/premium→3`、`vision→4`、`long_context→5`，可回滚），使后台下拉与模型池口径一致。
>
> **说明**：档位解析无可用模型时，`_get_runtime_chat_model_by_tier` 内部会继续兜底到 `load_default_language_model()`（按默认档位取池内 active chat 模型，最终回落到任意 active chat 模型），因此文档不将其单列为"Level 3 硬编码链"——代码中不存在 `_fallback_hardcoded_chain` 这类硬编码模型链。

#### 24.4.1.1 绑定失效的两侧语义（2026-10-27）

| 侧 | 行为 |
|---|---|
| **保存时** | `PATCH /admin/public-ai-features/<feature_key>` 校验 `model_config_id`：非法 UUID / 模型不存在 / `status != 'active'` / 与功能 `model_type` 不兼容 / 属于纯计费开关项 → **400 `validate_error`**（字段级 `model_config_id`）；传 `null`/空串 = 解绑（走 fallback_tier），允许 |
| **读取时** | `PublicAIFeatureService.get_feature_model_config()` 不再在 SQL 里按 `status='active'` 过滤，而是取出后判断；模型已失效（不存在或非 active）→ **`logger.warning` 记录 feature_key / model_config_id / status / exists** 并返回 None，调用方按 `fallback_tier` 降级。目的：管理员能发现「配置看起来绑了模型，实际没生效」 |

> 两侧互补：保存时挡住新写入的无效绑定；读取时兜住历史配置与模型被停用后的存量绑定。日志字段不面向终端用户。

### 24.4.2 `model_type` 过滤防类型错配

| 步骤 | 位置 | 过滤逻辑 |
|---|---|---|
| Admin UI 下拉 | `admin_routes_8.py` 的 `GET /admin/public-ai-features/models` 路由对应的模块级 DB helper | 按 `model_type` 过滤（含 image/audio 别名族），仅返回 `status='active'` |
| 后端 fallback | `RuntimeModelPoolService.select_model_with_fallback(tier, model_type)` | 按 `tier` + `model_type` 取 active 模型，再按 `model_tier_policy.allowed_models` 白名单与 `default_model` 校正 |
| 图像生成调用 | `icon_generator_service` 经 `LanguageModelService.get_feature_credentials("icon_image_generation")` 取凭证 | 取绑定模型对应 provider 的 api_key/base_url + 该模型 model_name |

**强制约束**：`icon_image_generation` 的 `model_type` 为 `image_generation`（迁移 `c7d8e9f0a1b2` 设定），其余为 `chat`。任何路径都不允许 chat 模型生成图像或 image 模型做对话。

### 24.4.3 全量调用点改造

所有公共 AI 调用点统一改造：

```python
# 改造前
from internal.service import get_cheap_chat_model
llm = get_cheap_chat_model()

# 改造后（get_feature_model 是 classmethod，见 §24.4.1）
from internal.service import LanguageModelService
llm = LanguageModelService.get_feature_model("memory_explicit_detection")
```

改造规模：`get_feature_model()` 生产调用点分布在全仓（数量随迭代变化，以 AST 实测为准），主要分布在记忆写读链路（explicit_detector / salience_scorer / entity_extractor / write_time_conflict_resolver / consolidation_engine / conflict_detector / funnel_compressor / digest_manager / skill_emergence / community_induction）、对话/路由（direct_answer / conductor / pool_intent_resolver / intent_recognition / tool_selector / rerank / tag_assignment / schedule_intent_parser / public_agent_router / subtask_completion_evaluation / quality_attribution）、助手（assistant_agent / admin_agent_chat_service / ai_service / conversation / app_service / action_content_review / thought_summary）与图像生成（icon_generator）等。

涉及服务：`MemoryWriteService` / `ConsolidationEngine` / `DigestManager` / `PolicyRouter` / `DirectAnswerExecutor` / `RerankService` / `TagAssignmentService` / `AssistantAgentService` / `ConversationService` / `AIService` / `IconGeneratorService` 等。

---

## 24.5 计费集成

### 24.5.1 `CreditService.consume_for_feature`

真实签名（[credit_service.py](../../../api/internal/service/credit_service.py)）：

```python
def consume_for_feature(
    self,
    account_id: UUID,
    feature_key: str,
    *,
    token_count: int,
    idempotency_key: str | None = None,
    model_id: str | None = None,
    input_tokens: int | None = None,
    output_tokens: int | None = None,
    cached_input_tokens: int | None = None,
) -> dict:
    """扣减用户算力值，用于非消息上下文的公共 AI 功能调用。

    - 先查 PublicAIFeatureConfig.billable：false 时直接返回
      {"consumed": False, "reason": "system_borne"}，不扣任何算力。
    - true 时用 idempotency_key 生成 uuid5 合成 message_id，
      复用 consume_for_message 的幂等扣费逻辑。
    - 传入 model_id/input_tokens/output_tokens/cached_input_tokens 时，
      经 PricingEngine 按模型售价精确计价；缺省则回退全局汇率。
    """
```

实际调用方是 `BillingUsageAggregator.final()`（[billing_metering_service.py](../../../api/internal/service/billing_metering_service.py)）与 `usage_utils.charge_for_feature()`，而非各业务服务直接调用——业务侧只负责上报 token 用量，扣费在任务收尾时统一结算（同 model_id 合并 token 后一次 ceil）。

### 24.5.2 billable 调用点的集成（42 个 billable AI feature_key）

| 服务 | feature_key | 调用方式 |
|---|---|---|
| `DirectAnswerExecutor` | `direct_answer` | 回答生成后扣费 |
| `AIService` | `prompt_optimization` / `code_assistant` / `schema_assistant` | 调用 `charge_for_feature` 后扣费 |
| 视觉工具链（`vision_tools` provider） | `vision_analyze` | 多模态调用计费（经任务级 billing 聚合） |
| 生成链路（`generation` providers） | `image_generation` / `video_generation` / `tts` / `asr` / `ocr` | 按次/按量计价 |
| 分身链路 | `persona_call` / `digital_human` | 用户主动发起，按次/按秒计价 |

> **工具计费开关不在本表**：`builtin_tool` / `mcp_tool` / `skill_run` / `api_tool` 只决定
> 「谁付钱」，不是模型绑定项；由「工具管理 → 凭证与计费 → 谁来付钱」维护，
> 按次计价仍经 `charge_resource` / `charge_api_tool`。

> **2026-12-18 口径**：`conversation_summary` / `assistant_agent_intro` / `rerank_fallback` / `tag_assignment` 为 `billable=true`，但用户触发时**必须归因到消息/活动**（`charge_for_feature` 自动从 `model_failover_context` 补齐 `message_id/activity_id`）；首页介绍预热、后台批处理等无用户上下文调用只写平台成本事件。`billable=false` 的 3 个平台治理/被动路由项在 `consume_for_feature` 返回 `{"consumed": False, "reason": "system_borne"}`。

### 24.5.3 失败处理

- LLM 调用失败：**不扣费**，由 try/except 包裹，异常时跳过扣费逻辑
- 扣费失败（配额不足）：返回 402 Payment Required，前端提示用户充值
- 系统付费能力（billable=false）：永远不调用 `consume_for_feature`，直接走 LLM 调用

---

## 24.6 架构理念与最佳实践

### 24.6.1 记忆系统：精准度优先，异步执行，探针式活性检测

**核心原则**：记忆写入/归档/巩固是**后台异步任务**，不影响用户交互响应延迟。这类任务追求**精准度而非速度**，应使用**语义理解强大的高推理模型**——推理模型具备思维链能力，对语义的深度理解远强于非推理 chat 模型。

**反面案例（v5.0 错误设计）**：
- 记忆系统 LLM 调用使用**固定短超时**（2-5s）包装
- 高推理模型还在思考阶段就被超时切断 → 降级为正则匹配/默认值 0.5/空列表
- **降级机制反而制造垃圾记忆污染大脑**（这正是架构最需要避免的情况）
- 错误归因："推理模型延迟太高" → 实际上是"超时阈值切断思考"

**正确做法（v5.1 修正）**：
- 记忆系统使用**高推理模型**（语义理解强，具备思维链）
- **废除固定超时**，改为**探针式活性检测**：每 60s 探测一次，模型仍在产出 token 就继续等待不干扰，模型死机/卡死才终止
- **宁可不写，也不写垃圾**：探针检测到死机时终止写入链路，不写入任何东西，记录日志
- 用户交互走快通道（直接回答、Agent 对话），记忆写入/提炼/归档走 Celery 异步任务

### 24.6.2 模型选择原则

| 任务类型 | 模型类型 | 原因 |
|---|---|---|
| 用户直接交互（直接回答、Agent 路由） | 按任务复杂度选择 | 用户等待，简单问答用轻量模型秒级响应，复杂任务用强模型 |
| 记忆系统任务（检测/评分/抽取/巩固） | **高推理模型** | 后台异步无延迟约束，追求语义理解深度和记忆精准度 |
| 路由判断 | 轻量模型 | 高频低延迟场景，需 < 2s 响应 |
| 图像生成 | image | 类型严格匹配 |
| 代码助手 | 强模型 | 用户付费，需高质量代码 |

**关键约束**：文档不硬编码推荐任何具体模型版本。模型选择由 admin 在后台「池治理 → 公共 AI 配置」中按 feature_key 绑定，根据实际模型池中的可用模型和业务需求决定。

### 24.6.3 模型取用降级策略层级

```
配置模型 (Level 1)
    │ 不可用 / 未配置
    ▼
fallback_tier 池 (Level 2)
    │ 模型池为空
    ▼
硬编码兜底链 (Level 3)
    │ 仍失败
    ▼
降级模式 (Level 4)
    - 记忆系统：终止写入链路，不写入任何东西（严禁写垃圾）
    - 路由：规则匹配（无 LLM 分类）
    - 图像：默认图标库
```

**关键约束**：
- Level 4 降级仅作为最后兜底，**不应该成为常态**
- **记忆系统 Level 4 降级行为与其他模块不同**：其他模块可降级为模板/默认值，记忆系统**宁可不写也不写垃圾**，直接终止写入链路
- 如果某 feature_key 频繁降级到 Level 4，说明模型池配置问题，应及时修正

### 24.6.4 异步精准架构（记忆系统）

**任务分流原则**：主入口 LLM 是调度器，根据用户输入类型决定走哪条路径：

```
用户消息 ──→ 主入口 LLM 任务分流
    │
    ├─── 简单问答（"你好"、"你是谁"、"能帮我做什么"）
    │        └── 直接回答，结束流程（不走 Agent/工具池）
    │
    └─── 复杂任务（"帮我用 Python 做一个飞行棋游戏"）
             ├── 分析需求
             ├── 挑选 Agent 子池 → 派发任务给命中 Agent
             ├── Agent 在工具子池中选工具执行
             └── 汇总结果返回用户
```

**记忆写入走异步通道**（与用户交互路径分离）：

```
用户消息处理
    │
    ├──→ 同步快通道：用户感知响应
    │        ├── 简单问答 → 直接回答
    │        └── 复杂任务 → Agent 子池 + 工具子池执行
    │
    └──→ Celery 后台异步任务（无用户等待）
                ├── 显式记忆检测（高推理模型）
                ├── 显著性评分（高推理模型）
                ├── 实体抽取与冲突消解（高推理模型）
                └── 巩固引擎（凌晨 3 点批量，无延迟约束）
                │
                └── 探针式活性检测（每 60s）
                        ├── 模型仍在产出 token → 继续等待不干扰
                        └── 模型死机/卡死 → 终止写入链路，不写入任何东西
```

**收益**：
1. 用户感知响应：简单问答秒级返回，复杂任务走完整池化链路交付精准结果
2. 记忆质量：高推理模型深度语义理解 + 探针机制保证活性，**宁可不写也不写垃圾**
3. 避免固定超时切断思考导致的降级污染（最关键的架构目标）

---

## 24.7 Admin 后台管理

### 24.7.1 菜单位置

`池治理 → 公共 AI 配置`

### 24.7.2 列表页

- 显示 45 条 AI 功能配置（`ensure_builtin_features()` + 迁移 `d2f3a4b5c6d7` 对齐后；4 条工具计费开关不在本页）
- 列：feature_key / feature_name / feature_category / model_type / 绑定模型名 / fallback_tier / enabled / billable
- 筛选：category、enabled、billable
- 不支持"新建"和"删除"按钮

### 24.7.3 编辑页

仅 4 个字段可编辑：

| 字段 | 控件 | 数据源 |
|---|---|---|
| `model_config_id` | 下拉单选 | `resource_pool_config WHERE model_type=:type AND status='active'`（含 image/audio 别名族）；**保存时后端二次校验存在且 active**，非法/失效绑定返回 400；传 null 表示解绑 |
| `fallback_tier` | 下拉单选 | 模型池**数字档位 `0`~`5`**（数据源 `model_tier_policy.tier_code`，档位名由管理员维护，如 免费/低价/均衡/高价）；历史字符串档位在读取时归一，非法值告警并回落 `2` |
| `enabled` | 复选框 | true / false |
| `billable` | 单选 | true=扣用户额度 / false=系统承担 |

**只读字段**（不可编辑）：`feature_key` / `feature_name` / `feature_category` / `feature_description` / `model_type`

列表页另提供「一键批量绑定」：按 `model_type` 族把启用功能批量绑定到同一模型（先 `batch-bind/preview` 预览再 `batch-bind` 应用）。

### 24.7.4 API 端点

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/admin/public-ai-features` | 列表（带分页，支持 category/enabled/model_type/billable/deprecated 过滤） |
| GET | `/admin/public-ai-features/models` | 可绑定模型列表（按 `model_type` query 过滤） |
| GET | `/admin/public-ai-features/<string:feature_key>` | 详情（路径参数是 **feature_key**，非 UUID id） |
| PATCH | `/admin/public-ai-features/<string:feature_key>` | 编辑（`model_config_id` / `enabled` / `fallback_tier` / `billable` 共 4 字段） |
| POST | `/admin/public-ai-features/batch-bind/preview` | 批量绑定预览 |
| POST | `/admin/public-ai-features/batch-bind` | 批量绑定应用 |

**禁止的接口**：POST（新建单条）/ DELETE（删除）——两个 POST 端点仅用于批量绑定，不用于新建 feature_key。

### 24.7.5 权限

公共 AI 配置管理接口受 `public_ai_feature:read` / `public_ai_feature:update` 权限点保护（`super_admin` 默认全量授权，权限目录见 `api/internal/core/rbac.py` 的 `PERMISSION_CATALOG`）；端点实现位于 `api/app/http/admin_routes_8.py`，依赖注入见 `api/app/http/module.py`。

---

## 24.8 与其他模块的集成

### 24.8.1 与 §12 模型路由的关系

`public_ai_feature_config` 是 §12 模型池的**消费方**：从 `resource_pool_config` 表中按 `model_config_id` 引用具体的模型配置。`fallback_tier` 字段也复用 §12 定义的模型池档位码。

### 24.8.2 与 §16 记忆系统的关系

记忆系统的 LLM 调用点（explicit_detector / salience_scorer / entity_extractor / entity_resolution / write_time_conflict_resolver / consolidation_engine / conflict_detector / funnel_compressor / policy_router / digest_manager / skill_emergence / llm_activity_probe）必须使用 `get_feature_model()` 取模型，禁止直连 `get_cheap_chat_model()`。

**关键设计**：记忆系统所有 LLM 调用必须**异步执行**（Celery 任务或后台线程），不阻塞用户交互路径。详见 §16.18（新增章节）。

### 24.8.3 与 §13 Orchestrator 的关系

主路由的复杂度判断由指挥官 `ConductorPlan.complexity` 承载；`TaskClassifierService` 仅服务首页 `home_service`（`get_feature_model("task_classification")`）。工具选择由 `ToolSelectorService` 经 `OrchestratorService.build_tool_subset` 使用 `get_feature_model("tool_selection")`。这些是**同步路径**（用户等待），推荐配置为较低的模型池档位（如 `1`）保证响应速度。

> **历史注记**：文档早期版本此处列出的 `complexity_judge` / `intent_router` / `app_selection` / `web_search_decision` 四个名称在代码中**不存在**（全仓零命中），已按真实调用点更正。

### 24.8.4 与计费系统的关系

`CreditService.consume_for_feature(account_id, feature_key, ...)` 是公共 AI 功能扣减用户配额的服务层入口（实际由 `BillingUsageAggregator.final()` 在任务收尾时统一调用）。`billable=true` 的 feature_key（当前 42 个）在用户触发且存在账号时扣用户算力；平台触发由 `trigger_kind=platform` 拦截（即使调用方带了账号也清空）；`billable=false` 返回 `{"consumed": False, "reason": "system_borne"}`；未扣用户时仍由 `charge_for_feature` 写平台成本事件。

### 24.8.5 与存储配额的关系（同名 feature_key 消歧）

> **本节不新增任何 AI 配置项，仅作消歧，避免后续误注册。**

系统里存在两个**同名但不同表、不同语义**的 `feature_key`，必须区分：

| 维度 | 本章的 `feature_key` | 存储配额的 `feature_key` |
| --- | --- | --- |
| 所在表 | `public_ai_feature_config`（主键） | `plan_entitlement`（普通列） |
| 语义 | 公共 AI 能力的标识（如 `direct_answer`） | 会员套餐的存储容量权益键 `storage_quota_gb` |
| 配置入口 | 池治理 → 公共 AI 配置（`/admin/public-ai-features`） | 会员套餐板块（为套餐新增 `storage_quota_gb` 权益） |
| 消费方 | `LanguageModelService.get_feature_model()` 取模型 | `StorageQuotaService.resolve_total_quota_bytes()` 算容量 |

因此：

- **存储配额（`storage_quota_gb`）不属于本章范围**，不要把它注册进 `PublicAIFeatureService._BUILTIN_FEATURES`，也不要在 `/admin/public-ai-features` 板块管理。它是套餐权益，由管理员在会员套餐板块按 `PlanEntitlement(feature_key='storage_quota_gb')` 配置，配套的扩展包套餐类型为 `Plan.plan_type='storage_addon'`。
- 存储配额权益的完整说明见 [02-knowledge-base.md §11.7.6](./02-knowledge-base.md#1176-存储配额与容量计量) 与 [06-file-storage.md §17.4](./06-file-storage.md#174-存储配额与用量计量p1-新增)。

---

## 24.9 实施验证清单

- [x] `public_ai_feature_config` 表已通过 Alembic 迁移落库；代码内置清单 45 条 AI 功能 + 4 条工具计费开关，启动 `ensure_builtin_features()` 幂等补齐，迁移 `d2f3a4b5c6d7` 同步新计费口径并清理废弃项（字符串档位已由迁移 `e5f6a7b8c9d0` 统一为数字 0–5）
- [x] `LanguageModelService.get_feature_model()` 方法实现并暴露
- [x] `get_feature_model()` 改造完成：生产调用在 `api/internal/` 下 40 处、33 个文件（2026-10-27 AST 实测），全部使用 `get_feature_model()`
- [x] `IconGeneratorService` 改造为配置优先 + image 类型过滤
- [x] `CreditService.consume_for_feature()` 实现
- [x] 42 个 billable AI feature_key 的计费集成与触发归因完成（平台治理 3 个保持 false；工具计费开关另由工具计费页管理）
- [x] 后台管理页面（「池治理 → 公共 AI 配置」）可用：路由注册在 `api/app/http/admin_routes_8.py`（`/admin/public-ai-features` 系列端点），依赖经 `api/app/http/module.py` DI 注册 `PublicAIFeatureService`；权限点 `public_ai_feature:read` / `public_ai_feature:update` 见 `api/internal/core/rbac.py` 的 `PERMISSION_CATALOG`；保存时校验绑定模型 active，读取时失效绑定显式告警降级
- [x] model_type 过滤在 UI 下拉 + 后端 fallback 两层生效
- [x] 10 个 memory_* feature_key 绑定高推理模型，fallback_tier 使用模型池数字档位（2026-07-22 修正：原设计误用固定短超时切断推理模型思考导致降级，已改为探针式活性检测机制，详见 §24.6.1）

---

## 24.10 后续演进

### 24.10.1 已知问题（待优化）

1. ~~**记忆系统超时机制**：原设计使用固定短超时（2-5s）切断高推理模型思考导致降级污染~~ **已于 2026-07-22 修正为探针式活性检测机制**（详见 §24.6.1）
2. ~~**探针机制代码实现**：§24.6.1 定义的探针式活性检测（每 60s 检测 LLM token 活性 + Celery 任务状态）目前是架构规范，需要在代码层实现 `LLMActivityProbe` 工具类，包装记忆系统的 LLM 调用~~ **已于 2026-07-23 实现完成**：`api/internal/service/memory/llm_activity_probe.py` 已落地 `LLMActivityProbe` 类，11 个记忆系统调用点（explicit_detector / salience_scorer / entity_extractor / write_time_conflict_resolver / consolidation_engine / digest_manager / conflict_detector / funnel_compressor / policy_router / entity_resolution / skill_emergence）全部改造为 `invoke_with_probe` / `invoke_structured_with_probe` 包装，捕获 `LLMActivityTimeoutError` 走降级路径（返回 None / 空列表 / 默认值，不写入垃圾）
3. ~~**Digest Refinement 降级**：`memory_digest` 当前无超时包装，仅依赖底层 `LLM_REQUEST_TIMEOUT=120s` 兜底，需接入探针机制~~ **已于 2026-07-23 接入探针机制**（`digest_manager._render_digest` 使用 `LLMActivityProbe.invoke_with_probe`）
4. **写路径未走 Celery**：当前 explicit_detector / salience_scorer / entity_extractor 等写路径组件是同步内联调用，未走 Celery 异步任务，需要改造为 `delay()` 异步派发
5. **feature_key 命名规范**：当前为蛇形命名，建议在文档中明确"`feature_key` 是开发者可见的内部标识，UI 显示使用 `feature_name`"

### 24.10.2 未来路线

1. **多租户隔离**：当前 `public_ai_feature_config` 为全局配置，未来支持按租户定制模型选择
2. **A/B 测试**：支持同一 feature_key 配置多个模型按比例分流，对比效果
3. **成本分析看板**：按 feature_key 维度统计 LLM 调用量、token 消耗、成本
4. **自动成本优化**：根据历史调用数据自动推荐更经济的模型组合

---

> 文档结束。本子文档对应主架构文档 Chapter 24，与 §12 模型路由、§16 记忆系统、§13 Orchestrator 紧密关联。
