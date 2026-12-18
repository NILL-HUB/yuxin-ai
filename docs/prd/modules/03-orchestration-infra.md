# 模型路由、编排执行、结果汇总与可观测性

> 本文档为主架构文档的子模块，包含模型路由/模型池与提供商体系/成本控制、编排执行（Conductor + ExecutionCoordinatorService）、ResultSynthesizer 设计和可观测性与审计的完整内容。
>
> **主文档**: [architecture-design.md](../architecture-design.md)
> **相关模块**: [01-agent-tool-pool.md](./01-agent-tool-pool.md) | [02-knowledge-base.md](./02-knowledge-base.md)
>
> **定位与现状**：编排主导权已由旧 Orchestrator 串行决策移交至 **Conductor（指挥官）+ ExecutionCoordinatorService（执行编排）**。**2026-10-29 起旧规则链路已物理删除**：`OrchestratorService` 仅保留为统一路由入口（路由日志、工具子集、可观测）与 Conductor 不可用时的简单安全回退（direct_answer）；`ENABLE_CONDUCTOR` 及旧链路专属开关已删除（迁移 `a8f3c2d1b7e9`）。早期叙事中的 DAGEngine（`dag_entity` / `dag_engine_service` / `agent_instance_pool` / `test_dag_engine`）已删除，统一为 `TaskPlan + ExecutionCoordinatorService`。模型 Key 管理已并入**模型池/提供商体系**（`RuntimeModelPoolService` 管理模型池与 Key 池），独立 `ModelPoolService`/`KeyPoolService` 空壳已物理删除。

---

## 12. 模型路由、模型池、提供商体系与成本控制

### 12.1 模型档位

档位码为 `model_tier_policy.tier_code`（内置 seed 与线上实例档位名可不同，见 07 文档 §24.2.1）。代码词表为 `runtime_model_pool_service.TIER_CODES = ("0","1","2","3","4","5")`，默认档 `DEFAULT_TIER = "2"`；历史字符串档位只作为输入别名（`canonical_tier_code` 归一，禁止各调用方自建映射）：

| 档位码 | 适用任务 | 示例策略 |
| --- | --- | --- |
| `0`（免费 / 极低成本） | 轻量、可牺牲质量的兜底调用 | 可用时优先兜底 |
| `1`（经济型 / 低价） | 简单问答、改写、摘要、分类 | 默认优先使用 |
| `2`（标准型 / 均衡） | 中等复杂任务、普通工具调用 | 常规执行模型（缺省档） |
| `3`（强力型 / 高价） | 复杂推理、规划、多 Agent 汇总、代码/研究 | 按需升级 |
| `4`（视觉型） | 图片理解 | 有图片输入或视觉任务时使用 |
| `5`（长上下文型） | 长文档任务 | 长上下文场景使用 |

**档位可执行性（2026-10-27）**：`RuntimeModelPoolService.resolve_dispatch_tier(tier, model_type)` 是「请求档位 → 实际可执行档位」的唯一入口。请求档位有 active 模型时原样返回；缺模型时取距离最近的可用数字档位（距离相同优先更便宜的低档）并返回 `degraded=True` + `reason`；模型池完全没有该类型模型时 `effective_tier=""`，由调用方显式降级/报错。`select_model_with_fallback` 已同源改造，不再静默返回 None。

**指挥官档位对齐**：`ConductorService._resolve_effective_tier` 返回 `(effective_tier, degradation)`，推荐的 `model_tier` 取各子任务**实际可执行**档位的最大值，降级证据写入 `routing_decision.tier_resolution = {degraded, items[]}`。历史实现把 `vision/long_context` 升级成 tier 4/5，但模型池无对应档位模型，routing 日志显示 tier4、实际跑别的模型；现视觉/长上下文统一走 `required_model_capabilities` 按能力选模，档位只表达算力/成本且必须存在。

### 12.1.1 模型池与提供商体系

后台需要统一模型池与提供商体系，否则多个 Agent 难以稳定流转。

> **现状说明**：模型 Key 管理已并入模型池/提供商体系。独立空壳 `ModelPoolService` / `KeyPoolService` 已删除；真实实体为 `ResourcePoolConfig`（原 `ModelPoolConfig`，2026-12-10 重命名）/ `ModelKeyConfig` / `ModelTierPolicy`（`internal/model/resource_pool_entity.py`）+ `ModelProviderConfig`（`model_provider_entity.py`），运行服务为 `RuntimeModelPoolService`（`internal/service/runtime_model_pool_service.py`），提供按档位/类型选择模型、按模型轮询 Key、Key 失败熔断计数等能力。Admin 侧由 `admin_model_pool_service.py` / `admin_model_provider_service.py` 管理。

模型池管理：

- 供应商（provider）。
- 模型名称。
- 模型档位（tier）。
- 模型类型（model_type，含上下文无关/长上下文等分类）。
- 支持模态。
- 上下文长度。
- 输入 / 输出价格（token 形态）。
- 按次价格（单次形态）：`price_per_call` / `cost_per_call`（元/次）。
- 计价形态（`pricing_mode`）：`token`（常规，按 token）/ `per_call`（单次，按次）二选一；显式字段，不再按 `model_type` 或价格推断。切换后另一形态的价格列保留但不参与计费，管理端只展示当前形态。
- 谷峰计价：`peak_valley_enabled` + `peak_windows` **对两种形态都生效**。token 形态用 `peak_/valley_{input,output,cached}_{price,cost}_per_1k_tokens`；单次形态用 `peak_/valley_{price,cost}_per_call`，未配置档位价时回退常规 `price_per_call` / `cost_per_call`。
- 速率限制。
- 健康状态。
- 优先级与默认 fallback。

> **模型类型（`model_type`）白名单**：以 `ModelType` 枚举（`internal/core/language_model/entities/model_entity.py`）为唯一事实源，当前为 `chat` / `embedding` / `multimodal` / `image_generation` / `video_generation` / `ocr` / `tts` / `asr` / `rerank` / `visual_embedding`。该枚举在后端有两份白名单副本（`admin_model_pool_schema.MODEL_TYPES`、`admin_model_provider_schema.MODEL_TYPES`），必须与枚举保持一致；`test_model_type_parity.py` 断言三者相等以防新增类型时漏改。`visual_embedding`（视觉编码，用于知识库关键帧以图搜图）与 `embedding` 同属「嵌入类」：创建/更新时都会触发 `_auto_probe_dimension` 维度探测（`_EMBEDDING_MODEL_DIMENSIONS` 兜底）；它同时属于 `CONTEXT_LESS_MODEL_TYPES`（无上下文窗口，token 上限强制 0）。该类型刻意**不注册进** langchain `model_class_registry`，其 REST 入参与 `OpenAIEmbeddings` 不兼容。

Key 池管理（并入模型池体系，`ModelKeyConfig`）：

- 供应商 Key。
- Key 归属模型或供应商（`model_id` 为空时归属 provider）。
- 可用额度。
- 并发限制。
- 失败次数。
- 熔断状态。
- 轮询和权重（按优先级/权重轮询选取，`select_key`）。
- 到期时间。

运行时模型选择链路：`ModelGatewayService`（`internal/service/model_gateway_service.py`）依据编排决策（`RoutingDecision`）与上下文解析模型档位；`RuntimeModelPoolService.select_model_with_fallback` 在模型池内按 tier + 成本参考 + 优先级选取并支持 fallback；`RuntimeModelPoolService.select_key` 为选定模型选取可用 Key 并维护失败计数。管理员可为每个 Agent 配置底座模型，也可以选择"跟随系统策略"。系统策略负责在 Key 不可用、限流、余额不足或模型故障时自动切换。

#### 12.1.1.1 运行时模型故障转移（实例层，断点续传-模型层）

> **现状说明（2026-10-22 根因修复后）**：实例层故障转移统一由 `RuntimeFallbackLanguageModelProxy`（`internal/service/language_model_service.py`）承载，是运行时换模型的**唯一权威入口**。所有入口的 LLM（单 Agent、多 Agent 子任务、direct_answer、编排决策/直答、工作流 LLM 节点、首页助手定时任务、按能力/按 model_id 选中的模型）均由 `resolve_runtime_language_model` / `load_language_model` / `get_feature_model` / `_get_runtime_chat_model_by_tier` 解析并套代理。`DirectAnswerExecutor` 的原生 OpenAI 流式路径（为保留 `reasoning_content`）也已改走代理的 `stream_openai_chunks`，不再从代理上取内层 `client` 绕过故障转移。

故障转移顺序（生产级语义）：

1. **当前模型/Key 重连或快速失败**：可重试错误（5xx / 429 / 超时 / 连接错误）在当前模型 + Key 上重连 `runtime_fallback.retry_attempts` 次（admin 全局控制配置优先，env `RUNTIME_FALLBACK_RETRY_ATTEMPTS` 兜底，默认 **5**）。**401/403/404、`AuthenticationError`、`invalid_api_key`、`api_key_expired`、`model_not_found`、明确的配额/额度耗尽**属于「当前模型/Key 不可用」，**立即失败**（不再空转 5 次），直接进入下一跳。
2. **同模型其他 Key（Key 池轮换）**：从 `model_key_config` 取该模型的其他 active Key（排除刚失败的 Key），逐个实例化尝试；Key 池终于真正参与运行时故障转移，而不是只做列表展示。
3. **同档位 → 同价位 → 其他 active chat 候选模型**：候选加载器按「同 tier（同 provider 优先）→ 售价参考值 0.5×~2× 区间（同价位，跨 tier）→ 其他 active chat 模型（可用性兜底）」排序，最多 **5** 个，要求候选至少有一个可用 Key，并排除当前 provider+model。候选自身只保留 Key 轮换，不再挂候选链（避免 A→B→A 环）。
4. **默认模型兜底**：候选耗尽后回退 `load_default_language_model`。

**粘性切换**：任一跳成功后立即提升为主模型（`_promote_model`），同一轮后续 LLM 调用（工具循环、多轮请求）直接走可用模型，不再反复撞坏模型；`bind_tools` / `with_structured_output` 产生的新代理继承提升后的模型与 Key。

**同 provider 优先（缓存保持）**：同档候选内按「是否与当前模型同 provider」分组排序，组内保留 priority + 成本相对序。故障转移先换同一提供商的其他型号，尽量继续命中 provider 侧前缀缓存；同 provider 全部失败后才轮到跨 provider 候选。

**失败观测（admin 可查）**：发生任何切换时，代理把一次调用聚合为一条 `routing_log`：
- 成功转移：`status=fallback`，`fallback_reason=model_unavailable:<错误类型>:<状态码>`；
- 全部失败：`status=failed`；
- `model_selection.requested / effective / attempts` 记录请求模型、实际生效模型，以及每一跳的 provider/model/key/错误/重试次数；
- `key_usage.failed_key_ids / effective_key_id` 记录 Key 池结果。
观测入口为既有「管理后台 → 观测中心 → 路由日志」（`GET /admin/routing-logs`），无需新表。鉴权/Key 失效类错误会通过 `RuntimeModelPoolService.record_key_failure(immediate=True)` **立即熔断**该 Key（冷却后会复活），避免 `select_key` 因坏 Key 的 `used_credits` 最低而永远选中它。

关键语义与保护：

- **流式中断保护**：流式调用一旦已产出 chunk 后失败（用户已看到部分输出），**不再切换模型重发**（避免重复计费与重复推送），直接中断并抛出错误；仅在完全未产出任何 chunk 时切换模型。
- **图片输入保护**：含图片输入时 `_contains_image_input` 判定后不切换（避免把多模态请求打到不支持视觉的候选）；图片能力兜底仍由 `image_request_policy` 独立处理。
- **纯请求错误不转移**：400/422 中只有正文明确指向 Key/模型/额度问题才转移；工具 schema 写错、上下文超限等请求本身的问题换模型也无济于事，保持不可重试。
- **可配置开关**：候选轮换默认开启，admin 全局控制配置 `runtime_fallback.enabled` 优先，env `RUNTIME_FALLBACK_ENABLE_POOL_CANDIDATES=0` 可关闭；重连次数用 `runtime_fallback.retry_attempts`（默认 5）调整。

**缓存命中与计费（v3，2026-11-03）**：同模型重试/续跑时，LLM 输入前缀不变（重试原样透传 args、不重放），provider 自动缓存可命中。Agent 主链路 token 统计读取 LLM 返回的真实 usage：`usage_utils._extract_cached` 是**唯一解析入口**，按「第一个非零候选」兼容四种 provider 形状——LangChain 标准 `input_token_details.cache_read`（流式主链路）、OpenAI `prompt_tokens_details.cached_tokens`、DeepSeek `prompt_cache_hit_tokens`、Anthropic `cache_read_input_tokens`；`AgentThought.cached_token_count` → `AgentTaskExecutor.metadata.token_usage.cached_input_tokens` → executor billing delta → `billing_aggregator.model_tokens` 透传，最终由 `PricingEngine.plan_usage` 在模型池行级 `cache_pricing_enabled=True` 时按 `input_cached_price_per_1k_tokens` 缓存价计费——缓存命中真实省钱。

**前缀稳定性（缓存命中率的结构前提）**：命中率 = 同一模型 × 同一前缀。为此 prompt 组装遵守「变化频率从低到高」：
- `FunctionCallAgent._long_term_memory_recall_node` 的 system **只保留每轮不变**的内容（身份模板 + preset + 黑盒约束）；长期记忆、用户记忆、用户长期目标、未完成事项、临近日程、后台任务、小钰动态、工作台进展与当前时间统一由 `internal/core/agent/turn_context.py` 的 `TurnContext.build()` 按 `ConversationProfile.memory_scope` 过滤后组成 section，拼到**当前用户消息**里（`prepend_turn_context`，兼容多模态 content），system + history 因此构成稳定前缀。`ReACTAgent` 与 `DeepThinkingAgent` 与主链路一致：system 模板只留空占位后 `strip_empty_memory_blocks`，动态内容不放 system；`TurnContext.trace()` / `ledger()` 输出不含正文的 kind/tag/source/chars 与 dropped 原因，供 debug 日志并合并持久化到 `Message.context_ledger["turn_context"]`。新来源（2026-12-18 方案 B）由 `internal/service/turn_context_source_service.py` 只读装配（`WorkItemService` / `ScheduleTaskService` / `TaskSession` / `ProactiveFeedService` / `VideoDraftService`），仅在 `USER_ACCOUNT` 入口开放，受 admin `global_control_config.turn_context` 的独立开关/字符上限、总字符预算、时间窗与相关性门槛约束，单源失败 fail-open；当前会话自己刚创建的 `chat_run` 运行中工作项不进入 `work_items`（避免把本轮提问复述成待办）；`DigestManager._fetch_tasks` 不再直查 `work_item`（单一路径，避免绕过开关，见 2026-12-18 真实模型 A/B 实测）。
- 工具数组在 `RuntimeToolMountService.mount_tools` 中按 `runtime_name` 稳定排序；首页助手的工具目录只渲染与 query 无关的全量清单（域按名称、域内按工具名排序），不再标注「已挂载」或注入「近失工具」。
- 历史改为 append-only：`ContextOrchestrator.build_turn` 有分段边界时取边界之后的**全部**消息、无边界时取会话全部消息（`extract_recent*` 的 `limit=None`），不再用固定条数滑动窗口；预算仍由 `ContextBudget` 统一裁剪。
- prompt-only 技能正文不再作为额外 SystemMessage 插入（那会让其后整段 history 位移），改为 `_inject_pending_skill_prompts` 拼到**当前用户消息**；技能租约回收后不影响 system 前缀。
- App 的 MCP 快照状态只在 `warming/failed/unsupported/empty` 时写进 system（`build_mcp_snapshot_prompt_appendix` 返回「仅异常项」）；`ready/stale` 是正常状态，不再逐条输出。
- Anthropic 协议由 `internal/core/agent/prompt_cache.py` 自动给 system 末尾加 `cache_control: {"type": "ephemeral"}`（`supports_explicit_prompt_cache` 按 `_llm_type` 判定）；OpenAI/DeepSeek 按前缀自动缓存，不加任何请求侧标记。
- `_llm_node` 计算 `prefix_fingerprint`（`internal/core/agent/prefix_fingerprint.py`，system + tools schema 的 sha256 前 16 位）并随 `AgentThought.prefix_fingerprint` 落库，用于报表判断「同一会话相邻轮次前缀是否稳定」。
- 命中率报表：`admin /admin/billing-reconciliations/margin` 返回整体/按档位/按模型的 `cache_hit_rate`（分母 = `input_tokens` 未命中 + `cached_input_tokens`）；口径以 `BillingUsageEvent` 落库语义为准（`input_tokens` 存的是未命中部分）。
- 仍存在的低频例外：首页助手「短视频导演规范」按本轮是否涉及视频工具追加（`_build_director_section`），视频轮次会产生一次前缀变化；ReACT 路径仅在模型不支持原生 tool_call 时使用，但已同样优先读取真实 usage。

**调度确定性（L3，2026-11-03）**：子任务选模顺序改为「`required_model_capabilities` → Agent 显式绑定 `model_id` → `model_id_hint` → `model_tier` → host」——硬能力要求优先（视觉/长上下文不能被绑定模型牺牲），其次 Agent 显式绑定优先于指挥官的模型提示（同一 Agent 稳定走同一模型，hint 只在没有绑定时生效）。运行时故障转移跨模型切换后，原模型进入 **60s 进程内冷却**（`_mark_model_failure_cooldown`），初始选模与候选链都会跳过它，避免「每轮先撞坏模型再切换」的抖动；同模型 Key 轮换不标记。会话级模型钉住**不做**：配置不变时模型解析本就是确定性的，钉模收益接近零，反而会让管理员改绑定后旧会话不生效。

**任务坞（Task Dock，2026-11-04）**：会话标题卡右上角的运行任务面板，聚合四类任务——主任务（`ChatRunService` 活动 run）、子代理（`task_session` 持久投影）、终端后台任务（`MessageAgentThought` 的 `agent_progress` 载荷按 task_id 取最新一条 + worker `/exec_status` 刷新）、待审批（`tool_confirmation` pending）。查询入口 `GET /assistant-agent/conversations/<id>/running-tasks`，操作入口 `POST .../running-tasks/<kind>/<id>/suspend|resume|cancel`（服务 `RunningTaskService` 是唯一分派点）。

挂起/终止语义：
- **主任务**：挂起 = 写 `assistant:task:pause:<message_id>`，`FunctionCallAgent._llm_node` 在节点边界等待恢复（协作式，不丢上下文、不重放步骤）；终止 = `request_cancel + stop_chat`。
- **子代理**：挂起 = 写 `<request_id>:<task_session_id>`，`ExecutionCoordinatorService._safe_execute_item` 在子任务开始前等待（当前子任务跑完即停）；终止 = **只取消该子任务**（`SubtaskRegistryService.request_task_cancel` 写 Redis 标记，执行器事件回调 1s 节流读取后抛 `SubtaskCancelledError` → 该任务落 `cancelled`，同轮其它子任务与主 turn 继续）。任务坞保留最近一轮主消息的全部子任务（`completed / failed / cancelled / lost`），可展开结果摘要、打开子会话；`stalled` 只是「长时间无进展」的展示提醒（来自 registry 的 `last_activity_at`），**不改变任务状态、不自动终止**。（注：`SubagentControlService` 派发的子代理另有无进展自愈：120s 标 `stalled`、30min 自动 `interrupted`，见 01 模块「停滞与孤儿自愈」。）
- **终端**：挂起 = worker `/exec_pause`（psutil 进程树 `suspend()`，Windows NtSuspendProcess / POSIX SIGSTOP），恢复 = `/exec_resume`；终止 = `/exec_kill` 杀进程树。设备离线或不支持时返回明确错误，前端不伪装成功。
- **待审批**：只展示与跳转，不在任务坞内决策（审批必须走确认卡/审批中心）。

真机验证（2026-11-04，1600×900 + 默认 520px 工作台）：任务坞按钮显示、面板可打开、点击外部/Escape 可关闭；**轮次记录点在工作台打开后仍显示**（`TURN_NAV_MIN_CONTAINER_WIDTH` 由 1580 降到 560，导航宽度 24px 落在正文左 padding 内；旧阈值会让工作台一打开整条导航消失）。

交互补充（2026-11-04）：
- **自动展开**：组件常驻轮询（面板打开 2s / 收起 5s），检测到运行中任务时自动展开面板；用户手动收起后记录该批任务签名，同一批不再重复弹，出现新任务会重新展开。
- **收起态条目**：收起后按钮不再只是图标，而是「状态点 + 当前任务标题 + 额外任务数（+N）」，不展开也能看到正在跑什么。
- **层级**：浮层用 `Teleport` 到 body + `fixed` 定位（按触发按钮视口坐标计算，resize/scroll 跟随）；标题卡的 `backdrop-blur` 会创建层叠上下文，早期 `absolute + z-index` 会被消息区盖住。
- **轮询稳定性**：请求串行（`inflight` 保护，接口慢于 2s 时不并发重入、避免响应乱序覆盖）；数据签名（ID + 状态 + 标题）不变时不替换 `items` 引用，列表不重渲染；轮询走 silent 模式不切换 `loading`；运行时长由独立 `clockTick` 驱动，只更新文本节点。实测 7 秒轮询内列表 DOM 重建 0 次。
- **轮次记录点常驻**：移除按容器宽度显隐的 ResizeObserver 逻辑（原阈值 560px，工作台拉大仍会整条消失）；只要会话有 ≥2 轮就常驻显示，导航条位于正文左 padding 内（`ChatTurnNavigator` 宽 24px、贴左 4px），不遮挡消息。
- **工作台浮标可拖动**：右下角「打开工作台」由文字按钮改为 44px 图标浮标，可拖到任意位置并持久化到 `localStorage('workbench:fab:pos:v1')`；拖动超过 4px 视为移动、否则视为点击打开工作台，窗口缩放时自动收进视口。

> **说明**：这是「单次调用内自动恢复 + 上下文续跑」的模型层断点续传。上游 LLM API 端点故障时，用户侧无感知，Agent 编排不会因单次模型 5xx 中断。

#### 12.1.1.2 进程级 checkpoint（LangGraph Redis 断点续传）

> **现状说明（同步于可靠性改造）**：进程级 checkpoint 由 LangGraph `checkpointer` + Redis 承载，把 Agent 图的**节点边界状态**持久化到 Redis。worker/进程崩溃后，以同一 `thread_id` 重新执行即可从最后稳定 checkpoint 继续（pending 节点续跑），已执行完的工具轮/LLM 轮不重放。

关键组件：

- **LoopAwareAsyncRedisSaver（checkpointer 工厂）**：`internal/core/agent/checkpointer.py` 提供 `get_async_checkpointer()` / `get_sync_checkpointer()`（等价，统一走 AsyncRedisSaver）。`LoopAwareAsyncRedisSaver` **继承** `langgraph.checkpoint.redis.aio.AsyncRedisSaver`（天然是 BaseCheckpointSaver，可通过 `graph.compile` 类型校验），并在每次 checkpoint 读写前检测当前事件循环：若与上次绑定的 loop 不同（base_agent 同步链路每请求在子线程内 `asyncio.run` 新建事件循环），先断开旧连接池再 `asetup()` 重建——解决 AsyncRedisSaver 跨事件循环复用的 "Event loop is closed" 问题（已用真实 Redis 8 验证崩溃后续跑）。同步 `get_tuple`（供 `has_pending_checkpoint`）内部用独立 `asyncio.run` 查询。Redis 不可用 / 缺 RediSearch 模块时返回 None，编译退化为无 checkpoint（Agent 照常执行）。
- **编译挂载**：`FunctionCallAgent` / `DeepThinkingAgent` 的 `_build_agent` 在 `enable_checkpoint=True` 时 `graph.compile(checkpointer=get_async_checkpointer())`。
- **稳定 thread_id**：`AgentConfig` 新增 `checkpoint_thread_id` 字段。`base_agent._resolve_checkpoint_config` 优先级：调用方显式 config > `agent_config.checkpoint_thread_id` > 随机。稳定 thread_id（如会话维度 `conv:{conversation_id}`）是崩溃后定位 checkpoint 线程的关键。
- **续跑检测与入口**：`BaseAgent.has_pending_checkpoint()` 检查该 thread 的 checkpoint 是否存在 `pending_writes`（崩溃/异常中断的标记）；`BaseAgent.resume()` 以 `ainvoke(None)` 驱动 LangGraph 继续执行 pending 节点——不追加新输入，不重放已提交节点，事件流与 `stream` 一致。
- **会话链路透传**：`AssistantAgentService.chat(..., checkpoint_thread_id="")` 支持显式启用；环境变量 `AGENT_CHECKPOINT_BY_CONVERSATION=1` 开启时默认以会话维度（`conv:{conversation_id}`）启用。**Docker 生产已默认开启**（compose environment 固化）；本地/其他部署默认关闭（不产生额外 Redis checkpoint 写入）。

恢复语义与边界：

- checkpoint 在图节点**完成后**保存。进程在单步执行中途（如 LLM 流式中）崩溃，最后一步未写入，只能从上一个稳定 checkpoint 恢复——意味着崩溃点所在步骤会重放一次（该步若含不可幂等工具副作用，存在重复风险，需配合工具确认机制与编排层"无副作用才自动重放"策略）。
- 多智能体路径（每个子任务独立 agent）暂不启用（thread_id 冲突），checkpoint 能力限定 single_agent 主链路。

> **部署前提与启用状态**：进程级 checkpoint 依赖 Redis 的 **RediSearch（FT.\* 命令）与 RedisJSON（JSON.SET/GET，langgraph-checkpoint-redis 主写入路径）**。仓库 Docker 部署用 `redis:8-alpine`（容器内实测 Redis 8.8.0）。**注意**：Redis 8 的镜像自带 `rejson.so` / `redisearch.so` 等模块文件（`/usr/local/lib/redis/modules/`），但默认精简 `redis.conf` **不会加载**——必须在启动命令显式 `--loadmodule`，否则 langgraph checkpoint 初始化报 `unknown command 'JSON.SET'`（RediSearch/ReJSON 缺失）。`docker/docker-compose.yaml` 的 `llmops-redis` 已把 `rejson.so` + `redisearch.so` 两个 `--loadmodule` 固化进启动 command（2026-09 生产实测：加载后 `asetup` 建索引、checkpoint 写入/读取均通过）。启用方式：`docker/docker-compose.yaml` 的 `llmops-api` / `llmops-celery` 已在 `environment` 固化 `AGENT_CHECKPOINT_BY_CONVERSATION: '1'`（environment 优先于 env_file，即使 `api/.env` 丢失或未配置该键也能稳定生效）。未部署模块或显式关闭时功能自动降级，不影响既有执行。

#### 12.1.1.3 工具执行登记表（崩溃恢复不重复副作用）

> **现状说明（同步于可靠性改造）**：工具执行登记表（`internal/core/agent/tool_execution_registry.py`）解决 checkpoint 恢复时「tools_node 重放导致已执行工具被再次调用」的副作用重复问题。LangGraph checkpoint 在节点**完成后**保存，进程在 `tools_node` 内部执行工具时崩溃（副作用已发生但节点未完成），恢复后 tools_node 会被重放——若不做防护，已执行的工具会再次被调用。

登记语义（命名空间 = 稳定 thread_id，跨崩溃稳定）：

| 登记状态 | 含义 | 恢复时 tools_node 行为 |
| --- | --- | --- |
| `done`（含结果） | 工具崩溃前已执行完 | **不重放执行**，直接重放登记的结果（ToolMessage 用登记结果构造） |
| `running` | 工具已发起但结果未知（崩溃残留） | **不盲目执行**；把状态标记 `unknown`，构造「结果未知，请先核实再决策」的 ToolMessage，由 LLM 用只读/核实工具确认实际结果后决定：已生效则继续、未生效再重试 |
| 无记录 | 未执行过 | 正常执行：先登记 `running`，执行成功登记 `done + 结果` |

实现要点：

- `tools_node`（`function_call_agent.py`）在每个 tool_call 处理开头查询登记表（`_lookup_registered_tool_result` / `_is_crash_interrupted_tool`），命中后跳过授权/确认/执行全流程直接产出 ToolMessage 并 `continue`。
- 工具真正 `invoke` 前 `mark_running`，成功后 `mark_done`（best-effort，Redis 异常不阻断执行）。
- 仅在启用进程级 checkpoint（`enable_checkpoint` + `checkpoint_thread_id`）时生效；登记表 key 带 24h TTL 自动过期，崩溃场景保留供恢复、正常场景自动清理。

> **协作链路**：登记表让「崩溃点重放的 tools_node」变为**安全幂等**——已完成的工具不重跑、结果保留；结果未知的工具交还给 LLM 核实决策（而不是假设失败盲目重试，也不是静默跳过），在安全与交互体验间取得平衡。

### 12.2 复杂度判断

> **v5.2 变更 + 2026-10-29 统一**：主路由复杂度判断由指挥官 `ConductorService` 单次 LLM `structured_output` 输出的 `ConductorPlan.complexity` 字段承载。`TaskClassifierService` 仍保留，但**不再参与主路由决策**——它只服务 `home_service`（首页意图摘要）与 `routing_quality_metrics_service`（合法意图集合）；其 LLM 分支使用 `get_feature_model("task_classification")`。下表规则同样作为指挥官 prompt 的参考规则。

`simple / medium / complex` 初始规则不是给用户看的产品概念，而是给指挥官使用的调度规则。它决定：

- 用哪个模型档位。
- 是否进入 Agent 子池。
- 是否需要工具子集。
- 是否允许多 Agent。
- 是否开启深度思考。
- 单次最多挂载多少工具。
- 最终如何计费和记录成本。

推荐初始规则（已融入指挥官 prompt）：

| 复杂度 | 判断信号 | 默认执行 |
| --- | --- | --- |
| simple | 单轮问答、常识解释、轻量改写、无需外部工具、无需多步骤推理 | 经济档模型 direct_answer |
| medium | 明确垂直任务、需要一个 Agent、需要少量工具、需要读取资料或生成结构化内容 | 标准档（`2`）模型 single_agent 或 single_agent_with_tools |
| complex | 多目标、多领域、多文件、长上下文、需要规划、需要多个 Agent、需要质量校验 | 强力档（`3`）模型 deep_thinking 或 multi_agent |

补充判断规则（已融入指挥官 prompt）：

| 信号 | 复杂度影响 |
| --- | --- |
| 用户上传图片 | 至少需要 vision 能力，不必然 complex |
| 用户上传长文档 | 可能升级到 long_context 或 medium/complex |
| 任务涉及两个以上领域 | 倾向 multi_agent，复杂度至少 medium |
| 需要写代码并解释方案 | 倾向 complex |
| 需要外部工具查询 | 至少 medium |
| 需要修改生产数据或外部发送 | 风险升级，不等同于复杂度升级 |
| 用户显式要求深度思考 | 可开启 deep_thinking，并按实际 token 计费 |

指挥官输出（取代原 TaskClassifier 输出）：

```json
{
  "execution_mode": "single_agent",
  "intent": "analysis",
  "complexity": "medium",
  "reason": "用户需要数据分析，单个 Agent 即可完成",
  "agents": [
    {
      "task_id": "t1",
      "title": "数据分析",
      "description": "...",
      "agent_pool": "data",
      "required_capabilities": ["data_analysis"],
      "model_tier": "2",
      "depends_on": [],
      "risk_level": "safe"
    }
  ]
}
```

### 12.3 成本策略

CostPolicyService 负责：

- 根据用户会员、token 余额或积分余额判断是否可执行。
- 控制强模型使用条件。
- 控制多 Agent 最大数量。
- 控制工具最大调用次数。
- 失败时决定是否升级模型。
- 预算不足时降级或提示用户。
- 将内部成本明细聚合成用户侧统一扣费。

现阶段允许普通用户开启 deep thinking，不设置系统侧固定预算上限，因为用户通过会员和 token / 积分承担成本。后续可以按套餐、会员等级、企业策略或后台权限再增加不同上限。

成本展示需要分两层：

| 层级 | 展示方式 |
| --- | --- |
| 管理员后台 | 按用户、Agent、工具、模型、Key、供应商、时间拆分统计 |
| 普通用户 | 聚合成一次请求消耗的积分 / token，不暴露内部 Agent 和工具成本细节 |

### 12.3.1 实时计费与手动终止

长任务、deep thinking、多 Agent 和多工具调用必须支持执行中实时计费。用户不应等任务完全结束后才知道成本，而应在执行过程中持续看到当前已经发生的消耗，并可以手动终止止损。第一阶段只展示已发生消耗，不展示预估最终成本，避免预估不准造成误导。

实时计费目标：

1. 用户能看到当前任务已消耗的积分 / token。
2. 用户能看到大致成本来源，例如模型推理、工具调用、deep thinking、多 Agent 执行。
3. 用户可以在前端点击“停止任务”终止后续执行。
4. 系统只扣除已实际发生的成本，不扣未执行部分。
5. 终止后仍返回已完成的部分结果、执行摘要和已扣费明细。

推荐执行链路：

```text
ExecutionCoordinator
  -> ModelGateway / ToolInvoker / A2AClient 持续上报 usage_delta
  -> BillingMetering 汇总增量成本
  -> SSE 推送 billing_delta / billing_summary
  -> 用户可触发 cancel_request
  -> ExecutionCoordinator 停止未开始子任务并尝试中断可中断任务
  -> ResultSynthesizer 汇总已完成结果
```

会话流首帧（停止句柄）：

| 事件 | 触发时机 | 载荷 | 用途 |
| --- | --- | --- | --- |
| run 引导帧（`event: ping`） | run 创建后、worker 消费前 | `run_id` / `status` / **仅在已解析时**才出现的 `conversation_id`、`message_id` | 前端记录 run_id；断线后查询状态或 `stream?after=N` 重连。用 ping 承载是为了让旧客户端静默忽略。**空值不落字段**：客户端若以「首个带 id 的帧」为准，空串会把会话 id 锁死为空、导致每轮新建会话（2026-11-21 QA 9 轮落在 9 个独立会话的根因），真值由 `agent_start` 帧下发 |
| agent_start | 会话消息创建后、路由与模型调用前 | `message_id` / `task_id`（= message.id） / `conversation_id` | 前端在生成中途即可拿到停止句柄；该事件静默，不创建 thought/业务卡 |

停止链路：`POST /assistant-agent/chat/<task_id>/stop` 取消 `CancelToken`；直答、单智能体、多智能体三条流均以 0.2–0.25s 粒度检查取消并中断上游 LLM 流；终态写 `status=stop` / `end_reason=user_stop`，仍补发 `billing_summary → billing_final → agent_end`，前端按已生成片段保留。

**任务化后的跨进程停止（2026-10-31 补修）**：停止请求落在 API 进程，Agent 在 Celery 进程执行，内存 `Event` 取消不到。`CancelToken` 支持 `external_check`（节流 0.5s 读 Redis 停止标记 `generate_task_stopped:<message_id>`），LLM 流、工具循环、执行器循环与工具看门狗统一走该检查；`stop_chat` 在消息归属校验后以 `force=True` 写停止标记（任务首帧前也能停），旧停止接口无需前端改造即可生效。

**任务化执行（2026-10-31）**：用户对话不再由 HTTP SSE 生成器直接执行，改为「run + Celery + Redis 事件日志 + SSE 订阅」：

- `POST /assistant-agent/chat` 创建 run 并投递 `internal.task.assistant_agent_tasks.run_assistant_agent_chat`；SSE 返回的首帧为 **run 引导 ping 帧**（`data.run_id` / 状态 / 已有 ids），随后是 worker 写入的事件；
- Celery worker 消费 `AssistantAgentService.chat` 到终态，逐帧 `RPUSH` 到 `assistant:chat:run:<run_id>:events`，状态写 `...:status`；answer / thoughts / billing / memory 仍由 `chat` 自身收尾完成；
- 客户端断开只关闭订阅生成器，worker 继续；只有 `POST /assistant-agent/chat/runs/<run_id>/stop`（或旧 `<message_id>/stop`）才取消；
- **执行环境一致**：Celery 是真实执行进程，`BROWSER_AUTOMATION_*` / `COMPUTER_CONTROL_*` 必须与 `llmops-api` 同配（compose 三个服务同源，`test_docker_compose_env.py` 守卫）；缺失时桌面端工具会误报「未配置」；
- **执行目标（ExecutionTarget）**：会话 `desktop_device_id NULL=cloud / 非空=device` 是唯一事实源；`AgentConfig.execution_target` → 工具调用期间的 `execution_target_context` → `resolve_desktop_bridge` / `resolve_direct_worker`。云端除 `/browser` 外不允许设备类工具隐式选默认设备，直接 `device_required + hard_stop`；设备目标离线不回退容器。定时任务用 `schedule_task.desktop_device_id`（NULL=cloud）在创建时选择，执行时写入独立会话。
- **hard_stop 循环级收口**：工具结果 `hard_stop=true`（如桌面端离线）时，`FunctionCallAgent._tools_node` 不执行本批剩余工具，发布用户可读结论 + `agent_end` 并置 `state.hard_stop`，条件边直接结束本轮，不再回 LLM 绕路；
- **停止后的落库/展示**：worker `finally` 落库已生成 answer 与 thoughts；仅完全无正文的显式停止才补「用户打断」标记；桌面端在首个 ping 帧立即记录 `run_id`，停止后等 run 终态 + 本轮流收尾再主动重拉一次历史（避免 `handleSubmit` finally 抢在落库前刷新成空白）；移动端保留 run 轮询到终态再重拉；
- 断线重连：`GET /assistant-agent/chat/runs/<run_id>/stream?after=<已消费帧数>`；状态查询：`GET /assistant-agent/chat/runs/<run_id>`；后台提交：`POST /assistant-agent/chat/background`；
- 僵尸 run：`cleanup_stale_chat_runs` 每 10 分钟扫描活动 zset，按 `updated_at` 超过 30 分钟标记 failed；worker 每 30s `touch` 运行态，长任务不会被误杀；
- 运行标记 `agent:conv-running:<id>` 由 worker 在拿到 conversation_id 后写入、finally 清除，不再由 SSE 生命周期控制；
- **单轮最大执行步数**：`runtime_limits.agent_max_iterations`（实际步数，默认 60）+ `runtime_limits.agent_max_iterations_limit`（管理员可调上限，默认 500）；所有 AgentConfig 构造统一经 `resolve_agent_max_iterations()` 读取，实际步数按管理员上限钳制，不再使用写死的 10 步。
- **单轮最长墙钟（2026-11-02）**：`runtime_limits.agent_max_runtime_seconds`（默认 1800 秒，钳制 60–86400），经 `resolve_agent_max_runtime_seconds()` 读取。`AssistantAgentService.chat()` 把它换算成 `chat_deadline` 挂到 `CancelToken.external_check`，LLM 流/工具循环/执行器循环在每轮检查时超时即中断；仅靠步数上限挡不住「每步都卡在浏览器/网络」的任务（实测一次登录任务跑了约 4 小时、541 条 thought、244 万 token）。**软预算**：到 80% 时向工具结果追加「优先收尾」提示（`AgentConfig.soft_deadline`），不打断执行；硬截止才由看门狗收口。
- **运行看门狗与强制收口**：Celery `_execute_chat_run` 启动 daemon 线程，等待满 `agent_max_runtime_seconds` 后若 run 仍未终态，则写停止标记 → 追加 `error` 帧 → `force_finish(run_id, "failed", failure_kind="timeout")`。run 记 `failed + failure_kind=timeout`，message 终态写 `TIMEOUT`（`message_status_for_failure` 统一映射），前端/历史列表可区分「超时」与「报错」。`force_finish` 同时置 `force_closed=True`，worker 后续迟到的 `finish` 会被守卫忽略，不会把终态改回 `completed`。外部入口（我的应用 / Web App / 调试）的 run 失败同样补写 message 终态，避免会话永久停在「思考中」。
- **用户强制停止兜底**：`POST /assistant-agent/chat/runs/<run_id>/force-stop`（`request_cancel` + `stop_chat` + `force_finish("cancelled")`）；前端点停止先走普通 stop 并最多等 4 秒，再等 run 终态最多 8 秒，仍未收口才调用 force-stop，按钮期间显示「正在停止…」且不可重复提交。

### 韧性层：错误分类与分层恢复（2026-11-02）

Agent 的失败处理此前是「任何异常 → 本轮失败 + 通用文案」，再加上几条硬限制兜底，导致两类问题：
瞬时网络抖动直接判死、验证码/重复动作误伤整个任务。现按层收敛（参照 ZCode 运行时语义）：

| 层 | 单一权威 | 行为 |
| --- | --- | --- |
| 模型网关 | `RuntimeFallbackLanguageModelProxy` | 只重试可重试错误；每次重试前指数退避 + jitter（0.4s 起，单次上限 1.5s；服务端 `Retry-After` 优先，最多 30s）；异步链路用 `asyncio.sleep`，用户停止可立即打断；401/403/404/400/422/配额耗尽立即换 Key/模型或失败；重试前经 `retry_notifier` 推一行「连接波动，正在自动重试（第 N/M 次）」，恢复后原地收口为「已恢复」 |
| 任务语义 | `internal/core/agent/failure_policy.py` | 统一失败分类（transient/timeout/rate_limit/overloaded/auth/invalid/context_exceeded/capability/blocked/cancelled）；输出 `retryable`、用户提示与动作签名 |
| 工具调用 | `FunctionCallAgent._invoke_tool_with_retry` | 仅「瞬时错误 + 幂等调用」自动重试（默认 2 次）；幂等判定=内置白名单 + MCP `annotations`（`destructiveHint` 优先否决，`readOnlyHint/idempotentHint/parallel_safe` 允许）；非幂等调用把结构化错误回灌模型，由模型决定重试/换方案 |
| 循环控制 | `FunctionCallAgent._evaluate_action_guard` | 同一动作签名重复（非幂等 3 次 / 幂等 6 次）不再执行并回灌「无新进展」；`os_terminal` 带 `task_id` 的轮询豁免；工具可用 `agent_directive.stop_tool` 做作用域停止，不结束任务 |
| 检索预算 | `internal/core/agent/retrieval_budget.py` | 每个任务（`task_id`）搜索最多 3 次、网页提取最多 4 次、合计最多 6 次；用尽后不再发网络请求，回灌「基于已有结果作答」并停用该检索工具。防「3 条新闻触发 4 次搜索 + 多次抓取、55 秒无答案」的无限换词重查（2026-11-02 实测） |
| 工具结果重放 | `tool_execution_registry` | 崩溃续跑时：`done` 的工具跳过执行、直接重放结果；`running`（已发起但结果未知）不盲跑，回灌模型判断。仅在真图续跑（checkpoint `next` 非空）时可达，节点内异常不触发 |
| 外部 MCP 不可达 | `McpToolFactory._list_remote_tools_cached` | 自动发现失败后 60s 冷却，不在每轮对话重复连死服务；连接类失败只记一行警告（不刷完整堆栈），管理员手动刷新不走冷却 |
| 失败展示 | `failure_utils.build_failure_observation` | 按失败类别给出可操作文案（网络波动/限流/鉴权/上下文超长/能力缺失），不再全部显示「请稍后重试」；失败/超时事件附带 `error_code / failure_kind / retryable`，前端据此显示提示条 |
| 上下文超窗 | `FunctionCallAgent._stream_llm_with_context_recovery` | 模型报 context_length_exceeded 时压缩工具结果 + 按半预算裁剪后**重试一次**；无法再压缩才交回上层，不把超窗直接判成任务失败 |
| 继续执行 | `RunFailureBanner.vue` + `POST /assistant-agent/chat/runs/<id>/resume` | 失败/超时后提示条给出「继续执行」：有真断点（`pending_writes` 非空**且 `next` 非空**）时走 LangGraph `agent.resume()`，不重放已完成步骤；否则退回「以会话上下文继续」，提示词携带**原始任务**（裸「继续」会被指挥官判为需澄清）。用户主动停止不提示 |

`hard_stop` 的语义已收窄：只用于「依赖能力不可用」（桌面端离线、云端未配置浏览器）与绝对安全上限；
验证码、瞬时失败、重复动作均不得用 hard_stop 结束整个任务。

统一计费事件：

| 事件 | 触发时机 | 用途 |
| --- | --- | --- |
| billing_started | 任务开始执行时 | 初始化前端计费状态 |
| billing_delta | 每次模型、工具、Agent、A2A 产生增量消耗时 | 增量更新当前已发生消耗 |
| billing_summary | 阶段完成或关键节点完成时 | 展示当前阶段累计消耗 |
| billing_cancelled | 用户手动终止时 | 告知任务停止和最终已发生成本 |
| billing_final | 任务正常结束时 | 展示最终已发生成本 |

`billing_delta` 建议结构：

```json
{
  "event": "billing_delta",
  "request_id": "req_xxx",
  "conversation_id": "conv_xxx",
  "source_type": "model",
  "source_id": "agent-frontend",
  "stage": "frontend_implementation",
  "delta_tokens": 320,
  "delta_credits": 12,
  "total_tokens": 1840,
  "total_credits": 68,
  "display_text": "当前已消耗 68 积分",
  "created_at": 1710000000
}
```

用户侧统一计费 UI：

| UI 元素 | 说明 |
| --- | --- |
| 当前已消耗 | 固定展示当前已发生积分 / token |
| 当前执行阶段 | 正在思考、正在调用工具、正在等待 Agent、正在汇总 |
| 成本来源简述 | 模型推理、工具调用、Agent 协作、deep thinking |
| 停止按钮 | 用户可随时终止后续执行 |
| 终止后摘要 | 展示已完成内容、已发生成本和未执行阶段 |
| 不展示内容 | 第一阶段不展示预估最终成本 |

UI 展示原则：

1. 只展示当前已发生消耗，不预测最终成本。
2. 所有消耗增量必须来自统一 `billing_delta`，前端不自行估算。
3. 停止按钮在任务运行期间常驻可见。
4. 用户停止后，UI 切换为“已停止”，并展示最终已发生消耗。
5. 高风险工具确认 UI 中也应嵌入当前已消耗，保持成本认知一致。

终止策略：

| 状态 | 处理方式 |
| --- | --- |
| 未开始的 Agent 子任务 | 直接取消，不计费 |
| 正在流式推理的模型 | 尽量中断，按已生成 token 或供应商账单计费 |
| 正在执行的工具 | 如果工具支持取消则取消；不支持则等待返回并标记为用户终止期间完成 |
| 已完成的工具 / Agent | 保留结果并计费 |
| 已进入外部系统写操作 | 不强制中断，必须记录审计并提示用户可能已生效 |

### 12.4 模型升级策略

推荐顺序：

```text
1 -> 2 -> 3
```

升级条件：

- 分类不确定。
- 用户明确要求高质量。
- 任务高复杂度。
- 低档位（`1`/`2`）执行失败。
- 结果校验未通过。



## 13. 编排执行：Conductor + ExecutionCoordinatorService

> **现状说明（2026-10-29 统一）**：原 Orchestrator 多模块串行（TaskClassifier → TaskPlanner → PoolIntentResolver → ExecutionModeSelector）已被 ConductorService 替代，**旧规则链路已物理删除**。现状链路为：
> - 编排决策（**唯一权威入口**）：助手等所有渠道统一经 `OrchestratorService.decide()`；其内部**无条件**委托 **ConductorService.decide()**（= `plan()` + 补齐 `tool_subset` / `cost_policy` + 深度思考增强 + 路由日志）。Conductor 内部异常/校验失败返回 direct_answer fallback；Orchestrator 在 Conductor 未注入/抛错时使用简单安全回退（direct_answer），**不再回退 TaskClassifier/TaskPlanner 旧链路**。**2026-09-29 起 `assistant_agent_service.py` 不再直连 `conductor.plan()`**——旧实现会丢失 `tool_subset`（动态工具不挂载）/ 深度思考增强 / 路由日志，构成与 Orchestrator 的平行实现，已删除并收敛到唯一入口。
> - 执行编排：`ConductorPlan` 经 `to_task_plan()` 转为 `TaskPlan`，由 **ExecutionCoordinatorService** 按并行/波次/串行分派执行；执行失败经 `repair_plan()` 修复（`_build_plan_repairer`，见 `assistant_agent_service.py`，**与主路由同一门控：`ENABLE_ORCHESTRATOR` 开启时启用**）。
> - **计划校验与 Agent 池同源（2026-10-06 根修）**：`ConductorPlanValidator` 的 `agent_pool` 白名单由硬编码常量改为**以 Agent 池注册表为唯一权威来源**（`conductor_entity.resolve_valid_agent_pools()` → `AgentSubPoolRegistry`，DB 优先、内置兜底；`BUILTIN_VALID_AGENT_POOLS` 仅作注册表不可用时的兜底）。修复前：校验白名单（general/coding/office/…）与 DB 实际池（tenant/general/code/translation/knowledge）**脱节**，模型按提示词资源区合法输出 `knowledge` 等池却被判非法，导致计划校验失败、整链回退 fallback；同时提示词 `conductor.yaml` 的池列表改为动态引用「可用资源」区块（消除第三处硬编码）。
> - **计划校验失败回喂重试（2026-10-06）**：`ConductorService.plan()` 对硬约束校验失败会**把失败原因附回提示词重试一次**，仅在重试后仍失败时才回退 fallback 计划（防御未来其他类型的校验失败；池同源修复后主因已消除）。回归用例：`test_conductor_service.py::test_resolve_valid_agent_pools_matches_registry` / `test_validator_accepts_pool_name_from_registry` / `test_conductor_plan_retries_once_with_validation_feedback`。
> - **`research` 池漂移与搜索垂类（2026-12-05）**：迁移 `i5d6e7f8a9b2` seed 的 `research` 池在 2026-07-24 被重写掉（DB 实际为 `tenant/general/code/translation/knowledge`），而代码里三处仍引用它（内置常量、`builtin:strong_reasoning` 的 `primary_pool`、`_live_info_plan` 的搜索池）。`AgentSubPoolRegistry._load_pools_from_db()` 一旦查到行就**完全替代**内置常量，所以搜索请求永久回落 `general`。现由 `sub_pool_seed_service.ensure_required_agent_pools()` 启动幂等补齐（只补不删），并由 `search_agent_seed_service.ensure_search_agent()` 创建「小钰搜索」平台 Agent（`primary_pool=research`、`routing_priority=100`、预挂载 web_search/web_extract/browser_action、关闭长期记忆与知识库检索）。**Agent 池是路由标签，不是「一池一 Agent」**——执行者是已发布 App，按 `metadata.primary_pool`（score=1.0）匹配。详见 [§13.6.5](#1365-搜索垂类-agentresearch-池2026-12-05)。
> - 执行器真实现分部：`internal/service/executors/` 下为 `single_agent_executor.py` / `multi_agent_executor.py` / `direct_answer_executor.py`；`AgentTaskExecutor`（`agent_task_executor.py`）位于 `internal/service/` 根目录（不在 `executors/`），负责具体子任务执行，并在 `_resolve_query` 中把上游子任务结果（`upstream_results`）拼进 query。
> - DAGEngine 时代遗留（`dag_entity` / `dag_engine_service` / `agent_instance_pool` / `test_dag_engine`）已于 2026-08-26 删除，统一为 `TaskPlan + ExecutionCoordinatorService`。

### 13.0 指挥官的资源视野与子任务配模（2026-10-19）

**指挥官拆解与派发时能看到什么**（`conductor_service.py::_build_resource_section`）：

- **Agent 池摘要**（原有）：池名 / label / 描述 / 默认能力标签 / 关键词；
- **已发布 Agent 清单**（新增 `_build_agent_summary`）：每个公开已发布 App 的 `name` / `description` / **`capabilities`** / `task_types` / `primary_pool`。数据源就是 `App.agent_metadata`，与 admin「池治理中心 → Agent 路由」页编辑的是**同一份**——`agent_pool_config` 台账已删除，管理端不再有第二份能力标签/路由副本；
- **可用对话模型清单**（`_build_model_summary`）：`model_id` / `model_name` / **`capabilities`** / `sub_pool` / `cost_tier` / `model_type`，并按「对话模型 / 其他模态模型」**分块**——只有对话模型能给子任务配模（图像/视频/语音/向量模型只作展示）。

**子任务配模的意图优先级**（`ConductorAgentTaskModel` → `TaskPlanItem` → `MultiAgentExecutor._resolve_llm_for_item`，2026-11-03 调整）：

1. `required_model_capabilities`：指挥官写「这个子任务需要模型擅长什么」（如 `["编程"]`），这是**硬能力要求**，优先于稳定绑定——视觉/长上下文等能力不能被绑定模型牺牲。运行时经 `RuntimeModelPoolService.select_model_by_capabilities()` 按**能力标签**从池里挑——标签全部读 admin `/admin/models`，**代码里没有模型白名单**；
   - 匹配前双方都过 `canonical_capability()`（**能力词汇单一权威**，在 `language_model_manager.py`：「编程能力超强」「Vibe Coding」「coding」统一归一到 `coding`；「视觉」「vision」→ `image_input`；「深度推理」「推理模型」→ `reasoning`），否则运营手填的自由文本永远匹配不上需求侧的中/英写法；
   - **一位都不命中时返回空并给出可操作原因**（提示去 `/admin/models` 补标签），绝不静默降级成「随便给一个模型」；
2. **Agent 显式绑定 `model_id`**：子代理身份的 `App.agent_metadata.model_id`。**显式绑定优先于指挥官的 `model_id_hint`**——同一 Agent 的子任务稳定走同一模型（缓存友好、成本可预期），否则「绑定」形同虚设；只在池内 `active` + 有可用 Key 时生效；
3. `model_id_hint`：指挥官直接点名模型，**仅在 Agent 没有显式绑定时生效**；只认池内 `active` + 有可用 Key，不满足则降级（不静默替换成别的模型）；
4. `model_tier`：只有预算档位时按档位取。**`tier` 有值就真的取该档位模型**——旧实现把 `"1"` 当作「复用宿主主模型」，而宿主跑的是 admin 配的主模型（可能是强模型），等于轻量档不省钱；
5. 以上都不成立/解析失败 → 宿主主模型（`host.llm`）。

**故障模型冷却（2026-11-03）**：运行时故障转移**跨模型切换**成功后，原模型进入 60s 进程内冷却（`language_model_service._mark_model_failure_cooldown`），初始选模与候选链都会跳过它，避免「每轮先撞坏模型再切换」；同模型 Key 轮换不标记。会话级模型钉住**不做**——配置不变时解析本就确定，钉模收益接近零，反而会让管理员改绑定后旧会话不生效。

**修复路径同样带模型意图**：`ConductorService.to_task_plan()`（`repair_plan` 使用）此前只搬 `required_capabilities`，丢掉 `model_tier`/`model_id_hint`，导致「失败后换个更强模型再试」的复盘指令**形同虚设**；现已补齐三字段。

**主模型（小钰本体）的绑定优先级**：`public_ai_feature_config['assistant_agent']`（admin「公共 AI 配置」）**绑定即生效**；未绑定时才按 admin `global_control_config.model_routing.assistant_fallback_tier`（默认 `3`）走档位池。此前主模型由代码写死 `tier="3"`，档位池解析成功会**覆盖**管理员绑定（2026-10-19 修，`get_assistant_agent_model_with_source()` 负责区分「绑过」与「没绑」）。

**同档位内的选择顺序（运营核对口径）**：`档位 → allowed_models 白名单 → default_model
→ priority 降序 → 成本参考升序 → 创建时间`。成本参考 = `input_cost×3 + output_cost`
（元/1k，**成本口径**，不是售价）；**成本只在同 priority 内比较**，且成本未配置（0/0）时
按 `inf` 排在最后。每次选择会打一条 info（选中模型 + priority + 成本参考 + 候选数），
若某档位**所有候选都未配置成本**则打 warning「成本排序未生效」——2026-10-19 实测现网
在用对话模型的成本列全为 0，因此实际按 priority/创建时间选择；要让价格参与决策，
需在 `/admin/models` 补齐成本列。

**模型池「回退模型」已接线**：`resource_pool_config.fallback_model_id` 从此真正被运行时消费——某模型无可用 Key 时先按它跳一跳（**单跳、防链环**）再走档位候选链；同时去掉选中模型后重复查询 Key 的一次冗余读（`LanguageModelService._select_pool_candidate`）。

### 13.0.1 上下文装配与会话级检查点（2026-10-19 成本事故修复）

**每轮发给模型的上下文由谁决定**（2026-11-03 更新）：
1. `ContextOrchestrator.build_turn` 是主链路的上下文入口：有分段边界时取边界之后的**全部**消息、
   无边界时取会话全部消息（append-only），再由 `TokenBufferMemory._trim_recent_messages`
   按模型输入窗口预算统一裁剪（预算保护，不是常规滑动窗口）。
   `TokenBufferMemory.extract_recent` / `extract_recent_after` 仍保留 `limit` 参数供轻量入口使用，
   但主链路传 `limit=None`，避免固定 20 条窗口每轮从头部丢消息、前缀逐轮后移。
2. `_long_term_memory_recall_node` 只把**每轮不变**的内容写进 system（身份/规则/preset + 黑盒约束）；
   长期记忆、用户长期记忆、用户长期目标、未完成事项、临近日程、后台任务、小钰动态、工作台进展与当前时间统一由 `TurnContext.build()`（`turn_context.py`）
   按入口 `ConversationProfile.memory_scope` 过滤（记忆 section 允许 USER_ACCOUNT / APP_OWNER_OR_CALLER /
   DEBUG_RECALL，用户长期目标与方案 B 私有来源仅 USER_ACCOUNT；时间始终保留），拼到当前用户消息里，
   使 system + history 形成稳定前缀（provider 缓存命中前提）。`FunctionCallAgent` / `ReACTAgent` /
   `DeepThinkingAgent` / `DirectAnswerExecutor` 同一契约；目标文本由 `assistant_agent_service`
   拆到独立 `user_goals_text` 透传（不再混入 `user_memory_text` 与记忆进度载荷）；方案 B 的 extra
   section 经 `AgentState.turn_context_sections` → 各执行器/子代理透传，来源服务 `TurnContextSourceService`
   在每轮 `_chat_impl` 仅加载一次（澄清分支不加载），配置项在 admin「全局控制配置 → 动态上下文来源」
   （`global_control_config.turn_context`：五来源开关/字符上限、`max_items`、`window_hours`、
   `relevance_min_overlap`、`total_max_chars`；30s 缓存、更新即失效）；`TurnContext.ledger()` 经
   `ContextOrchestrator.merge_message_ledger_section` 合并写入 `Message.context_ledger["turn_context"]`
   （只含字符数与丢弃原因，不含原文）。
3. `_llm_node` 发送 `state["messages"]`，并做两道裁剪：历史图片按预算裁剪、
   **单次 prompt 字符安全阀**（`model_routing.context_prompt_max_chars`，默认 200k 字符；
   超限保留系统提示与最近消息，丢弃开头的孤立工具结果——不切断工具调用组）。
4. **决策层与执行层消费同一份会话事实（2026-11-14）**：`ContextOrchestrator.format_history_text`
   把 `build_turn` 的近期原文压成「用户：…／助手：…」文本（默认最近 6 轮、2400 字），
   由 `chat()` 在**指挥官决策之前**构建并作为 `conversation_summary` 传入
   `OrchestratorService.decide → ConductorService.decide → plan()`，拼进指挥官 prompt 的
   「## 会话上下文摘要」。未显式传入时 `OrchestratorService._resolve_conversation_summary`
   按 `conversation_id` 用 `build_history(10 条 / 2000 tokens)` 自动补齐——OpenAPI / 微信 /
   WebApp / 调试入口共用这一条，不再各自读历史。

   根因案例（实测）：指挥官看不到上一轮内容时，把「上一轮你列出的第一个文件是什么」
   判成 `reject_or_confirm`（reason：我当前无法获取那段上下文，需要用户补充或确认），
   该轮 `routing_log.execution_mode=reject_or_confirm`；修复后同一问题判 `direct_answer`
   （reason：纯上下文回忆且信息已在会话历史中，直接回答即可），回答正确。

**事故与修复（会话上下文串联）**：启用会话级 checkpoint（`thread_id=conv:<id>`）后，
recall 节点**只删除当前 human 消息、再把 preset 追加进 state**，而 state 跨轮持久化 →
每轮都往同一 state 再塞一份「系统提示 + 历史」，下一轮 LLM 调用把**之前所有轮**
（含每次工具调用与工具结果）一并发送。实测：

| | 单次 prompt | 消息条数 | 一条天气问答累计 |
|---|---|---|---|
| 修复前 | ≈638,128 tokens | 805 条 | 2,587,858 tokens / 2588 算力 |
| 修复后 | ≈56,346 tokens | 42 条 | **57,206 tokens / 12 算力** |

修复：recall 节点改为 `RemoveMessage(id=REMOVE_ALL_MESSAGES)` **清空上一轮**再写本轮 preset；
同一轮内的工具循环与审批挂起-复活不受影响（复活是 `ainvoke(None)` 从断点继续）。

**隔离边界（排查结论）**：
- **会话之间**：`thread_id = conv:<conversation_id>:<agent_name>`——会话 id 隔离，且**按
  Agent 类型再隔离**（FunctionCallAgent 与 DeepThinkingAgent 图结构不同，此前共用
  `conv:<id>` 会互相恢复对方状态）；传入的 `conversation_id` 校验 `created_by == account`
  与 `invoke_from` 白名单，不存在跨账号读取。
- **子任务之间**：multi_agent 的 `AgentConfig` 不启用 checkpoint，子任务不共享状态。
- **长期记忆**：按账号（owner）召回，**天生跨会话**——这是设计（记住用户偏好/经历），
  但它会把其他会话沉淀的事实带回当前会话；若发现"答非当前会话内容"，先查记忆而非检查点。
- 旧格式（无 `:<agent_name>` 后缀）的 checkpoint 键不再被读取，属历史残留（Redis 中
  可后续清理）。

### 13.0.2 子代理执行身份与组合能力（2026-10-25 全量放开）

指挥官 `TaskPlanItem.agent_id` 指向的已发布 App，由 `SubAgentIdentityService.resolve()`
解析为「角色 + 模型 + 工具面」；它是子代理身份解析的**唯一权威**（`published` +
`is_public=true` + `agent_metadata.enabled!=false`，失败返回 None 由调用方回退宿主）。

- **工具面与主应用同源**：`_build_runtime_tools()` 调用
  `AppRuntimeService.build_runtime_tools_for_config`，配置**不再截断**——
  `tools`（builtin/api）、`knowledge_base_ids`、`workflows`、`mcp_bindings` +
  `mcp_tool_snapshots`、`skills`、`agent_bindings` 全量随身份下发。
- **依赖来源**：`app_config_service` / `retrieval_service` 由调用方注入；
  `skill_service` 与 agent 委派所需的运行时服务按需从全局 injector 取
  （`_resolve_composition_services()`，取不到即降级为「无技能/无委派工具」，不阻断子任务）。
- **治理不被绕道**：子代理工具构建同样传入 `runtime_tool_governance_gate`，
  避免「走子代理」成为跳过工具治理的旁路。
- **委派安全边界**（`AppRuntimeService.invoke_agent_binding_target`）：
  调用栈出现重复 id 即判循环并停止；新增 **`APP_BINDING_MAX_DEPTH = 4`** 层级上限——
  仅靠"重复即停"约束不了 A→B→C→D… 的长链，而每层都是一次完整 Agent 调用。
- 执行侧缓存：`AssistantAgentService._build_subagent_identity_resolver()` 按 agent_id
  在同轮内只解析一次（工具构建涉及知识库/工作流/MCP 查询）。
- 身份解析无写库副作用（`get_app_config(persist_changes=False)`）；构建异常静默降级。

### 13.0.3 任务会话（task_session，2026-10-29）

子任务除了实时卡片，还落一条 `task_session` 持久投影：

- **执行态权威不变**：谁在跑、进度、取消仍由 `SubtaskRegistryService`（Redis）负责；
  `task_session` 只在 `register_plan` / `mark_running` / `mark_completed` / `mark_failed`
  时写入，不参与调度，禁止反向驱动执行。
- **默认 inline**：绝大多数子任务只写投影 + 主会话卡片，不创建 conversation；
  避免会话列表、记忆、计费、检索被任务过程污染。
- **只读详情**：`GET /conversations/<root>/tasks/<id>`；inline 从
  `message_agent_thought`（按父消息）回看，detached 额外返回子会话消息。
  前端子任务行的「查看任务详情」打开右侧抽屉（`ChatWorkLog` + `ChatWorkLogRow`，`ChatTaskDetail`）。
- **按需提升**：`POST /conversations/<root>/tasks/<id>/detach` 创建 `session_kind=sub_agent`
  的子会话（depth ≤ 2，幂等）；长任务（>60s）完成后自动提升并把结果写入子会话供回看。
  当前子任务不会在 detach 后实时改跑子会话，实时执行仍发生在主会话链路。
- **边界**：子会话不进最近会话列表；`session_kind != chat` 的消息不写用户日记/长期记忆；
  父会话回收站彻底销毁时级联删除子会话与 artifact。
- **生命周期归属（2026-11-15，对齐 ZCode）**：主 run 是子任务 owner。主 run 结束
  （正常/异常/停止/超时）时级联收尾：用户停止 → `cancelled`；正常/异常 → 未收尾的
  子任务 `lost`（执行已中断，结果与子会话仍可回查，不判失败）。
- **无硬超时，只收敛无主任务**：`TaskSessionService.sweep_orphans(active_message_ids)`
  只收敛「主 run 已不在活跃集合」的 `pending/running`（`ChatRunService.list_active_message_ids()`
  是唯一判据，每 15 分钟由 `cleanup_stale_chat_runs` 执行）。**不设任务时长上限**——
  长程任务（构建/仿真/批量抓取）可以合法运行数小时；长时间无进展只由 `stalled`
  提醒（registry `last_activity_at`，阈值 120s），由用户或主代理决定是否终止。
- **后续（P1，未实现）**：子代理后台托管（父 run 结束后继续执行）+ idle wake
  （完成后自动发起一轮父会话续跑）、运行中向子代理注入消息、从 child session 恢复。

### 13.0.5 长任务生命周期与后台结果回报（2026-11-15，对齐 ZCode）

**主 run 不设硬顶**：`runtime_limits.agent_hard_runtime_seconds` 默认 **0 = 不设上限**
（长程任务可以合法跑很久；硬顶会误杀构建/仿真/批量任务），只有管理员显式配 >0
才启用绝对硬截止。`agent_stall_warning_seconds`（默认 900s）只做**无进展提醒**：
`_execute_chat_run` 的 stall watchdog 以「收到执行帧」为进展（watchdog 自己写状态
不算），超过阈值写 `ChatRunService` 的 `stalled=True`，任务坞显示「疑似停滞」，
**不终止、不改变 run 状态**。

**后台子任务结果回报（idle wake）**：`BackgroundTaskWakeService` 在协调器线程
结束与 run `finally` 两处幂等调用（Redis 锁 `agent:bgwake:parent:<message_id>`）：
- 父回复尚未生成（异常/超时/中断）→ 把未通知的终态子任务结果作为
  `[后台任务完成]` 输入发起新一轮 run，交回主代理继续处理；
- 父回复已生成（正常完成，结果已由协调器聚合）→ 只标记 `notified`，**不重复注入**。

**继续与运行中消息**：
- `POST /conversations/<id>/tasks/<task_session_id>/resume`：在子会话（必要时先
  detach 提升）继续执行，可带 `instruction`；
- `POST /conversations/<id>/tasks/<task_session_id>/messages`：把补充消息排队到
  `task_session.result_payload.pending_messages`（最多 10 条），下一轮 resume 消费；
- `mark_running` 会清理上一轮 `notified/wake_run_id` 但保留 pending 消息；
  `mark_completed` 合并而非覆盖 `result_payload`，避免排队消息被任务结束冲掉。

**边界**：后台子任务仍是 Celery 进程内线程（ZCode P0 同样不跨进程恢复运行中的
background subagent）；进程重启后未收尾任务由 `sweep_orphans` 收敛为 `lost`，
结果与子会话仍可回查。

**进程重启后的自动恢复（可配置，默认关闭）**：`runtime_limits.auto_resume_lost_subtasks`
开启后，`cleanup_stale_chat_runs`（每 15 分钟）对最近最多 3 条无主任务先收敛为
`lost`，再从子会话 `resume` 一轮（**重跑**而非内存恢复，可能重复工具副作用，故
默认关闭）；关闭时任务坞可手动「继续」。等待用户审批不算无进展（stall 不会误报）。

### 13.0.6 对话入口统一与安全分层（2026-12-15）

同一套运行底座服务多种对话入口，但「谁能看到什么、用什么提示词、走哪个安全域」由入口 Profile 明确分层：

- **Profile 注册表单一权威**：`internal/core/agent/conversation_profiles.py` 的 `ConversationProfile` 按
  `entry_kind` 声明 `surface / prompt_policy / memory_scope / tool_domain / event_vocabulary /
  allows_user_persona`。仅 `user_assistant`（`assistant_agent`）允许小钰身份认知；`app_runtime` 用应用
  `preset_prompt`；`developer_debug`（应用调试 / 管理端调试 / 提示词对比）用草稿 preset + `technical` 展示；
  `admin_agent` 用 `admin_agent/*.yaml` 工具化中性提示词（权限 / 板块 / 自动化策略）。守卫测试锁定：
  非用户入口源码不得引用人格注入入口、`admin_agent` YAML 不含小钰/身份认知内容。
- **PromptPolicy 运行时消费（2026-12-18）**：`internal/core/agent/prompt_policy.py` 是 `ConversationProfile.prompt_policy`
  的唯一运行时消费方：
  - `PromptPolicy.USER_PERSONA`（仅 `assistant_agent`）：`_build_assistant_system_prompt` 将人格层置于所有操作规则之前——
    身份与人格（系统知识库「身份认知」原文）→ 小钰表达纪律（`user_persona_expression_guidance`）→ 记忆的自然表达
    （`memory_expression_guidance`）→ Markdown 规范 / 实时信息 / 工具指引；
  - 进度旁白：`FunctionCallAgent._schedule_turn_narration` 用 `entry_kind_for_invoke_from`（已覆盖
    assistant_agent / schedule / sms / debugger / web_app / service_api）传 `entry_kind`，`thought_summary_system_prompt`
    改为中性任务说明；用户端在其前注入同一表达纪律，应用/调试/管理端只保留中性旁白；
  - 首页开场介绍：`assistant_agent_introduction` 不再写死「你是小钰」，`_build_introduction_prompt_messages`
    通过 `persona_system_prompt("assistant_agent", include_memory_guidance=False)` 复用同一表达层；模板只保留
    Markdown/字数格式契约，且明确格式要求优先于通用表达纪律的格式偏好；其他入口仍返回中性任务 prompt；
  - 其它 policy（`APP_PRESET` / `APP_DRAFT_PRESET` / `PROMPT_COMPARE` / `ADMIN_TOOL_PROMPT`）：`persona_prompt_layers`
    与 `narrator_system_prompt` 不注入人格层；记忆自然表达指导同样只对用户端注入。提示词正文仍走
    `SystemPromptLibraryService`（DB 可管理 > YAML 兜底），管理端可编辑覆盖。
- **run 底座覆盖全部会话入口**：`ChatRunDispatchService` 队列派发支持
  `assistant_agent / app_debug / web_app / admin_debug / admin_agent`；管理端 Agent 对话改用 run 帧
  （`/admin/chat-runs/*` 状态 / 重连 / 停止；`admin_agent` run 的 `account_id=admin:<id>` 仅发起管理员可访问；
  worker 按管理员当前状态与角色重算权限，`cancel_check` 支持停止）。`/admin/chat-runs` 权限映射为
  `admin:access`（属主/资源级校验在路由内），避免全局 fail-closed 门禁误杀。
- **应用运行时单一 runner**：`AppRuntimeService` 提供 `build_agent_state`、`accumulate_agent_thought`、
  `build_agent_thought_payload`、`format_agent_event_frame`、`iter_agent_stream`、`apply_governance_tool_subset`；
  WebApp / 微信 / OpenAPI / 分身 / 公开 A2A / 应用调试统一复用（WebApp 的队列线程/落库/记忆写入和入口 ACL
  仍由各入口薄包装保留），历史复制实现已删除。
- **提交元数据单一构造**：`ChatRunDispatchService.build_task_payload` 统一 `file_urls` / `checkpoint_thread_id` /
  `new_conversation` / `resume` / 入口附加字段；`send_run_task` 统一 `celery_app.send_task` + task_id 校验。
  HTTP 主入口、队列派发、邮件回复（`dispatch_source=proactive_email`）、后台唤醒（`background_wake`）、
  工作项恢复（`work_item_resume`）共用；邮件/唤醒/工作项不再手工 `run_service.create + .delay()`。
- **事件词表按 Profile 保留**：用户/应用入口沿用 `QueueEvent`（进度卡体系）；管理端 Agent 沿用
  `AdminAgentChatEvent`（run 帧日志原样承载，移动端契约不变）。统一的是传输/生命周期，不是强行改名。

### 13.0.4 进化 App 的确定性复用（2026-10-29）

Conductor 成为唯一决策引擎后，补上了「已沉淀能力」的闭环：`ConductorService.plan()`
在调用 LLM 前先按 `normalize_task_signature(query)` 查 `agent_evolution_state`；
精确签名未命中时，`AgentEvolutionMatcher` 再做一层**保守字面近似**（序列相似度
≥0.50 + 中文 bigram Jaccard ≥0.12 + 领先第二名 ≥0.03）；字面接近但不够确定
（灰区）时，交 `agent_evolution_signature_match` 提示词做一次**严格任务类型判定**
（3 秒硬超时、Redis 缓存 1 小时）；多任务混合请求（如「对比三款并写文案」）直接
不匹配。命中不了就返回 None，交回 LLM 正常决策（不做 embedding 语义匹配：当前
短中文 embedding 区分度不足，相关/无关句 cosine 仅差约 0.03，会大量误命中）。
命中 `published + is_public + evolution_managed` 的平台 App 时，直接产出
`multi_agent_parallel` 单任务计划（`agent_id=该 App`），复用既有子代理身份解析
与工具面。失败/带图/无命中都不阻断主链路。

这样「重复任务 → 提案 → 建 App → 以后同一任务直接走 App → 继续进化」形成闭环；
审批通过时即回填 `agent_evolution_state.app_id`，无需等下一次每日巩固；
任务片段 `agent_ids` 会记录实际执行的 App id，可用于质量门禁与使用情况核对。

### 13.1 执行模式

编排决策层输出 `execution_mode`（Conductor 侧为 `ConductorPlan.execution_mode`；统一入口消费为 `RoutingDecision.execution_mode`）：

| 模式 | 说明 | 适用场景 | 计费方式 |
| --- | --- | --- | --- |
| direct_answer | 直接回答 | 简单问答 | 系统承担，不扣用户额度 |
| single_agent | 单 Agent 执行 | 明确垂直任务 | 用户承担 |
| single_agent_with_tools | 单 Agent + 工具 | 需要查询/操作 | 用户承担 |
| multi_agent_parallel | 多 Agent 并行 | 多角度分析 | 用户承担 |
| multi_agent_sequential | 多 Agent 串行 | 前后依赖任务 | 用户承担 |
| reject_or_confirm | 拒绝或请求确认 | 高风险任务 | 不计费 |

> **推理强度取代深度思考模式（2026-10-28）**：不再有「深度思考」布尔开关或独立执行模式，统一为模型原生的推理强度。
> - 指挥官与任务分类器输出 `reasoning_effort`（`none | low | medium | high | max`），计划级与子任务级均可携带（子任务未指定则继承计划）。
> - 执行层：`max` 档启用 `DeepThinkingAgent`（保留结构化长文/规划/沙箱能力），其余档按模型能力选择 `FunctionCallAgent` / `ReACTAgent`；`ExecutionMode.DEEP_THINKING` 已删除。
> - LLM 参数：由 `language_model_service.apply_reasoning_effort`（唯一权威入口）按模型 `features` 是否标注 `agent_thought` 注入，按供应商语义分三套映射（2026-10-28 实测 + 官方文档核对）：**DeepSeek 官方** `reasoning_effort` 取 `none|low|high|max`（`none` 关闭思考；`medium` 官方映射为 `high`），同时通过 `extra_body` 设置 `thinking.type=enabled|disabled`；**命令网关**（commandcode / opencode）支持 `off|low|medium|high|xhigh|max`，`none→off`（实测 reasoning_tokens=0）、`max→max`；**通用 OpenAI 兼容** 取 `low|medium|high`（`none` 移除参数、`max→high`）。**模型池必须给推理模型标注「深度推理/reasoning」能力，否则不会注入**（主链路模型已补标注）。
> - 旧字段 `needs_deep_thinking` / `confirm_deep_thinking` / `enable_deep_thinking` 全部删除；成本策略输出 `reasoning_effort`，模型分配在 `high/max` 时提升到强档。
> - `ENABLE_AUTO_DEEP_THINKING` 已删除（迁移 `ce25023b57e8`）：推理强度由 `reasoning_effort` 统一决策，不再保留“决策后再压回 low”的第二层开关。
> - 前端仅保留对执行器 `deep_thinking` 过程事件的展示（后端 `QueueEvent.DEEP_THINKING`），不再有开/关 UI。

> **路由决策置信度门控（2026-09-27 新增）**：旧规则链路的 LLM 兜底（`TaskClassifierService.classify` 第③步）与首页意图识别（`IntentRecognitionService.recognize`）此前只把 `confidence` 写进 `reason` / 随结果返回，**从不参与任何判断**。现接入统一门控：LLM 结果置信度低于阈值时**不采信其路由升级**，回退保守路径——任务分类回退关键词判定（该分支即 `general_qa`）、意图识别回退 `DEFAULT_INTENT`，与既有的「解析失败 / 调用失败」降级路径保持一致。阈值来自 admin「全局控制配置」section `routing_confidence`（字段 `task_classification_min_confidence` / `intent_recognition_min_confidence`，取值 `[0,1]`），**默认 0.0 = 不门控**（行为与改造前完全一致），由管理员按所绑模型的实际置信度分布调高后生效。Conductor 走 `structured_output` 的 `ConductorPlan` 且其置信度语义不同，不在本次门控范围内。

> **SSE 长任务活性保障（2026-09 修复）**：`support.py` 的 `_sse_response` 心跳帧（`: keep-alive`）现在同步刷新 `last_activity`——历史缺陷：Agent 图单节点（如 deep_agent 内部长 LLM 调用）单帧耗时超过原 `SSE_ACTIVITY_TIMEOUT`（60s）会被误判"生成器失活"掐断整条 SSE 流，导致深度思考最终长文丢失。现改为单帧上限 `SSE_MAX_FRAME_SECONDS`（默认 1800s，仅兜底线程死锁）。同时 `conversation_service.save_agent_thoughts` 修复两个落库缺陷：(a) message 已被删除/查询为 None 时安全早退（不再 AttributeError 拖垮整条持久化链）；(b) 分块流式/空 answer 的 token 统计 AGENT_MESSAGE 事件不再逐条覆盖 `message.answer`——仅当 answer 尚未写入时用事件内容兜底，保证外层聚合的完整长文正确落库。

> **SSE 响应级 60s 超时截断（2026-10-05 修复，实机定位）**：除上面的"应用层失活误判"外，还有一层**框架层**截断此前未被发现——Quart 的 `RESPONSE_TIMEOUT` 默认 **60s**，超过该时长的流式响应会在写出 chunked 终止符**之前**被掐断：客户端读到截断流（`http.client` 抛 `IncompleteRead`），服务端报 "ASGI callable returned without completing response"。隔离复现（uvicorn + 同款 Quart，25s 单帧 ×3）：默认超时 60.0s 掐断（`IncompleteRead(56 bytes)`）vs `timeout = None` 跑满 75.0s 且心跳齐全、干净 EOF。此前代码把该现象误归因为显式 `Connection: keep-alive` 头（实测两种 Connection 模式都在 60.0s 截断），注释已更正。
>
> 修复方式：**全部 SSE 出口收敛到单一构造入口** `support._sse_stream_response(iterator)`（`support._sse_response` 与 `a2a_routes` / `chat_routes` 三处共用），统一 `response.timeout = None` + `Cache-Control: no-cache` + `X-Accel-Buffering: no`，且不写死 `Connection`（HTTP/1.1 默认持久连接，显式写死会与声明 `close` 的客户端冲突）。回归测试：`api/test/app/http/test_support_sse_response.py`（断言 `timeout is None` / 头 / 心跳帧）。

### 13.2 快速路径（direct_answer）

指挥官判定为简单问题时，`execution_mode=direct_answer` 不进入 Agent 池和工具池，
由 `DirectAnswerExecutor.stream()` 直接流式调用 LLM（指挥官预生成的
`ConductorPlan.direct_answer` 文本不再直接分块下发，统一走执行器以获得推理过程
流式显示，避免「丢个答案」现象）：

```text
用户请求 -> 指挥官 LLM（路由决策）-> DirectAnswerExecutor（system + 会话历史 + 当前消息）-> BillingUsageAggregator -> SSE
```

**直答必须消费会话历史（2026-11-14）**：执行器接收 `ContextOrchestrator` 的
`history`（近期原文）与 `distant_summary`（远期摘要），与 single_agent 路径同源；
历史缺陷是 `_stream_direct_answer` 硬编码 `history=None`，导致「上一轮你列出的
第一个文件是什么」被判成 direct_answer 后，模型只看当前问题、回答「我这边没有
拿到上一轮的文件清单」（实测第四轮）；`DirectAnswerExecutor.execute()`
（coordinator 协议）与 `stream()` 消费同一份历史，两条路径不再各自失忆。

指挥官 LLM 成本由系统承担，不扣用户额度，避免双重计费。

### 13.3 复杂路径

指挥官判定需要 Agent 时，输出 `agents[]` 子任务列表，`to_task_plan()` 转为 `TaskPlan` 后进入：

```text
ConductorService.plan
  -> ConductorPlanValidator.validate（失败回退 single_agent）
  -> ExecutionCoordinatorService.execute(plan)
      -> 按 TaskPlan 执行模式分派
          -> AgentCandidateCollector（Agent 池候选收集，见 01 模块 8.2）
          -> ToolCandidateCollector / RuntimeToolMountService（工具候选与挂载，见 01 模块 8.4/10.5）
          -> AgentTaskExecutor（子任务执行，上游结果拼接进 query）
          -> 失败子任务 -> ConductorService.repair_plan 修复（可选，经 plan_repairer 注入）
  -> ResultSynthesizer 汇总
```

**执行失败与修复**：`ExecutionCoordinatorService.execute()` 支持：
- `resume=True` 时读取子任务快照（`subtask_registry.snapshot(request_id)`，由 `SubtaskRegistryService` 注册计划），跳过已完成子任务、标记 `resumed:completed` / `resumed:failed`。
- 注入的 `plan_repairer`（`Callable[[str, list[dict]], TaskPlan | None]`）在存在失败子任务时基于失败信息调用 `ConductorService.repair_plan`（把失败反馈拼入 query 重新 `plan()`），再以 `_run_plan` 重跑修复后的计划；修复器返回空则保留原结果。
- 升级/降级策略由 `cost_policy_service.EscalationPolicyService` 承担（读取 `billing_config` 的 `escalation_enabled`，经 `resolve_escalation_policy_service()` 注入）。

**子任务上下文**：`ExecutionCoordinatorService._build_upstream_context` 为每个子任务构建上游结果上下文；`AgentTaskExecutor._resolve_query` 在存在 `upstream_results` 时，将上游子任务输出拼接到 `item.description`（或原始 query）之后，实现串行链路的信息传递。

**本轮图片输入贯通（2026-10-11 修复）**：带图请求的 `image_urls` 此前**只到消息落库为止**——
`AgentTaskExecutor._run_once` 构造首条 `HumanMessage` 时把图片列表硬编码为 `[]`，且
`SingleAgentExecutor` / `MultiAgentExecutor` / `DirectAnswerExecutor` 均无 `image_urls` 字段，
导致「首轮发图必然丢图、只有下一轮从历史消息（`TokenBufferMemory.extract_recent` 读 `message.image_urls`）
读回时才可能被模型看到」。现已按「service → executor → AgentTaskExecutor → 首条 HumanMessage」
逐层透传：`image_urls` 由 `assistant_agent_service` 随请求注入三个执行器，`AgentTaskExecutor`
转交 `llm.convert_to_human_message(query, image_urls)`（该函数内建 `ModelFeature.IMAGE_INPUT`
判定，模型不支持视觉时自然回落为纯文本）；`DirectAnswerExecutor` 经 `_build_user_content`
把多模态分块同时用于原生 client 与 langchain 两条调用路径。多智能体场景下同一批图片随每个
子任务的 HumanMessage 一并下发（图片与文字同属任务输入）。回归测试：
`api/test/internal/service/test_agent_task_executor.py`（本轮图片进入消息 / 无图保持空列表）。

**能力描述回传入口**：`_build_capabilities` 产出的能力字典新增 `entrypoint` 字段（该能力报告所属
调用入口），便于前端与排障定位「哪个入口的模型能力与图片策略」；图片策略本身已收敛为 admin 单点配置。

#### 13.3.1 定时任务执行可靠性（长任务治理）

> **现状说明（同步于可靠性改造）**：首页助手/应用的定时任务（ScheduleTask）由 Celery 驱动：`internal.task.schedule_tasks.run_scheduled_tasks`（celery-beat 每分钟扫描）与 `schedule_task_execute`（真正执行，独立任务）解耦；`ScheduleExecutionService.execute_task`（`internal/service/schedule_execution_service.py`）以任务归属用户身份走完整编排链。

可靠性机制（全部已落地）：

| 机制 | 实现 | 说明 |
| --- | --- | --- |
| 扫描/执行解耦 | `run_scheduled_tasks` 只扫描+`advance_next_run`+`.delay()` 投递，立即返回 | 长任务（数小时/跨天）不阻塞每分钟扫描 tick |
| 无硬超时 | `_run_assistant_chat` 直接同步迭代 chat 生成器直至自然完成 | 移除旧 90s daemon 线程超时（该机制会误杀长任务且线程空转） |
| 每用户并发上限 | `_account_under_concurrency_limit` 统计该账号 running 且 6h 窗口内的 run 数，上限 `_MAX_CONCURRENT_RUNS_PER_ACCOUNT=10` | 非 Celery 全局计数（后者会误伤其他用户长任务）；僵尸 running 不计额度 |
| Redis 执行锁（token 化） | `SET NX EX` 带随机 token，TTL 8h | 防同一任务重入；释放用 Lua 脚本按 token 比对（防误删他人锁） |
| 锁续租 watchdog | `execute_task` 内 daemon 线程每 60s `expire` 重置 TTL | 真实长任务超 8h 锁不过期，不会被下个 tick 重入 |
| 僵尸清理周期任务 | `cleanup_stale_runs`（celery-beat 每 15 分钟）把超过 8h（`SCHEDULE_STALE_RUN_HOURS` 可配）仍 running 的 run 标记 failed | 回收 worker 崩溃/重启留下的僵尸记录，避免永久占用并发额度 |
| acks_late + reject_on_worker_lost | `schedule_task_execute` 装饰器开启 | worker 执行中途崩溃时 broker 重新投递；`execute_task` 幂等（Redis 锁），不会并行。配套 `broker_transport_options.visibility_timeout=86400`（`CELERY_BROKER_VISIBILITY_TIMEOUT`），防止正常长任务超 1h 被 broker 误重投 |
| 连续失败自动停用 | `_maybe_disable_after_consecutive_failures`：最近连续 5 次 run 全 failed → `enabled=False, status=paused` | 避免任务永久失败烧资源 |
| 进程级 checkpoint（可选） | LangGraph 同步 RedisSaver + `checkpoint_thread_id`（`AGENT_CHECKPOINT_BY_CONVERSATION=1` / 显式传入开启） | 进程崩溃后同会话重发从节点边界续跑；需 Redis 带 RediSearch 模块，默认关闭 |

#### 13.3.2 单次任务（trigger_type=once）

> **现状说明**：定时任务支持三种触发类型 `trigger_type`：`cron`（6 段秒级表达式）、`interval`（间隔对齐）、`once`（单次执行）。`once` 面向「用户在对话中提出的临时诉求」——例如「下午三点帮我把 XX 文档整理一遍」——Agent 在意图解析阶段识别为一次性诉求后自动创建，到点执行一次即完成交付。

**语义与实现**：

| 环节 | 实现 | 说明 |
| --- | --- | --- |
| 字段 | `schedule_task.run_at`（`DateTime`，UTC naive），迁移 `o9d0e1f2a3b4` | 单次任务的绝对执行时刻；`cron`/`interval` 任务该列为 NULL |
| 意图识别 | `ScheduleIntentParser` 输出 `trigger_type` + `run_at`（ISO8601 或秒级时间戳） | 提示词 `schedule_intent_parser_prompt`（`system_prompts.yaml`）判定一次性 vs 重复诉求；裸时间按业务时区（Asia/Shanghai）解释后转 UTC。运行时把**当前业务时区时间**（含星期）注入系统消息，模型自行换算「今天/明天/下周一」，不得反问用户「今天是几号」（2026-11-02 走查） |
| 创建校验 | `ScheduleTaskService.validate_once_run_at` / `describe_once` | 未提供或非法时刻报「单次任务需要指定合法的执行时间」；早于当前时间（60s 容差）报「执行时间不能早于当前时间」；`cron_expression` 置空，`next_run_at = run_at` |
| 扫描后不重跑 | `advance_next_run`：单次任务清空 `next_run_at`（保持 `enabled=True`） | `scan_due_tasks` 要求 `next_run_at` 非空，清空即阻止下个 tick 重复扫描；保持 enabled 是为了让 `schedule_task_execute` 不命中「已停用」分支而跳过本次执行 |
| 执行后自动归档 | `ScheduleExecutionService._archive_once_task`（`_finish_run` 末尾调用） | 无论成功或失败，执行结束即经 `RecycleBinService.delete_resource` 入回收站；快照含任务与全部运行记录；留存期跟随系统默认（30 天），期间用户/admin 可在回收站恢复 |
| 归档失败降级 | `_archive_once_task` 捕获全部异常仅记日志 | 归档失败不影响主流程，任务保留在主列表供用户手动删除 |
| 恢复后不重复执行 | 归档时 `next_run_at` 已清空并写入快照，恢复后该列为 NULL | 恢复的语义是「找回记录/结果」而非「重跑」；如需重跑，用户可显式点「立即执行」 |

> **周期任务推进基准（2026-11-03 修复）**：`advance_next_run` 以**当前扫描时刻**为
> 基准计算下一次，而不是上一次 `last_run_at`。否则每分钟任务在 06:18:05 结束后
> 会算出 06:18 这一已过期分钟，`next_run_at` 长期滞后、UI 显示的下次执行时间永远
> 是过去时（实测每分钟任务连续 5 次运行后仍停在已过期分钟）。

> **结果动态去噪（2026-11-03）**：`ScheduleExecutionService._publish_feed` 写「小钰动态」前经
> `_clean_feed_result` 剔除系统失败/交接段落（「未选择设备 / 任务已停止」）。若整条结果
> 只剩这些段落，本次按「执行失败」入流，不再以「已完成」展示（走查实测：云端本机操作
> 的定时任务曾被标成已完成）。

**触发类型对照**：

| trigger_type | 时间字段 | 执行次数 | 执行后 |
| --- | --- | --- | --- |
| `cron` | `cron_expression` | 按表达式周期 | 保留，`next_run_at` 推进 |
| `interval` | `interval_config` | 按间隔周期 | 保留，`next_run_at` 推进 |
| `once` | `run_at` | 仅 1 次 | 自动进入回收站 |

**接口**：用户端 `POST /schedule-tasks`、`POST /schedule-tasks/confirm`、`PUT /schedule-tasks/<id>` 与 admin 端 `/admin/schedule-tasks*` 均已支持 `trigger_type=once` + `run_at`；`GET /schedule-tasks*` 响应新增 `run_at` 字段。前端用户端与 admin 端共用同一套向导组件（`CreateScheduleWizard.vue`）与建议卡片（`ScheduleSuggestionCard.vue`），均提供「单次任务」触发类型与日期时间选择器。

**中断场景行为**：

- Agent 执行抛业务异常（LLM/工具失败冒泡）→ run 落 `failed` + error_message，ws 通知用户；连续失败 5 次自动停用；失败重跑靠下个 cron tick（next_run 已推进）。
- worker 崩溃/被 kill → acks_late 让 broker 重投；Redis 锁 8h TTL 独立兜底防重入；僵尸 run 由 15 分钟周期任务标记 failed。
- LLM API 端点故障/5xx/429/超时 → 实例层 `RuntimeFallbackLanguageModelProxy` 重连（默认 5 次）→ 同模型其他 Key → 同档/同价/其他 active chat 候选 → 默认模型兜底（见 §12.1.1.1）；401/403/404/Key 失效则跳过重连直接转移，并在 `routing_log` 留故障记录。对定时任务同样生效，任务不中断。
- **编排层安全续跑（AgentTaskExecutor）**：Agent 执行中出现 ERROR/TIMEOUT/STOP 终态失败事件（metadata.terminal_failure）且**未调用任何工具**（tool_calls 为空，无副作用）时，`AgentTaskExecutor.execute` 用同一份完整上下文（history + query + 记忆，`state["messages"]` 累积含全部历史）自动续跑一次——覆盖「LLM 调用在模型池全部故障后短暂恢复」等 proxy 耗尽候选的极端场景。一旦执行中已调用过工具（存在副作用）则不续跑，避免副作用重复执行。
- **进程崩溃（worker 被杀/滚动更新）**：若启用进程级 checkpoint（见 §12.1.1.2），Redis 中的节点边界状态保留；恢复进程以同一 thread_id（会话维度）执行时，`has_pending_checkpoint()` 判定存在 pending 节点，`resume()` 从断点续跑（不重放已提交工具/LLM 轮）。未启用时，同会话重发请求会作为全新执行处理（消息追加、从头规划）。

#### 13.3.2 定时任务会话的归属、聚合与续聊（2026-10-12）

> **现状说明**：每次定时任务执行都会新建一条 `invoke_from='schedule'` 的独立会话（承载编排链的消息落库与计费；2026-11-24 起 `reuse_task`/`bound` 模式可复用或指定会话，见 §13.3.3）。此前**会话与任务之间没有任何关联**——`schedule_task_run.message_id` 列存在却从未写入、也没有 `conversation_id`，`conversation` 也无任务字段，于是这些会话只能逐条堆在会话列表里、无法归属到任务，且前端对 `invoke_from='schedule'` **无条件拦截打开**（提示"不可打开"），实测单账号可达数十条。

**数据关联**（迁移 `c9d0e1f2a3b5`）：`conversation` 增两列 —— `schedule_task_id`（任务归属，聚合与"点进任务"的主键）与 `schedule_trigger_type`（**触发类型快照**）。快照为何必须冗余：`once` 任务执行后任务与运行记录会被**物理删除**（进回收站 7 天），届时 JOIN 不到任务、无法再判断来源类型，而"单次任务不进列表"恰恰依赖该判断。索引 `conversation_schedule_task_idx(created_by, invoke_from, schedule_task_id)`。**不加** `schedule_task_run.conversation_id`：会话侧已自包含，双写会造出两份可漂移的关联。

**聚合与展示**：

| 能力 | 实现 | 要点 |
| --- | --- | --- |
| 按任务聚合 | `GET /conversations/schedule-groups`（`ConversationService.list_schedule_groups`） | 过滤三条件：有 `schedule_task_id`、`trigger_type <> 'once'`（**单次任务不进列表**）、未删除；返回任务名/频率/是否仍启用/执行次数/最近执行 + **按业务时区分组**的日期列表（每天 count + 当天最近会话 id）。`run_count` / `last_run_at` **以 `schedule_task_run` 为准**（一条聚合 SQL 计数），不按会话数——共享会话模式下多次执行共用一个会话，按会话数会少算（见 §13.3.3） |
| 某天执行明细 | `GET /conversations/schedule-groups/<task_id>/runs?date=` | 含 `conversation_id`（前端据此进入上下文续聊）+ 问/答摘要；消息批量取，无 N+1 |
| 日期切分时区 | 复用 `schedule_task_service._app_timezone()` | 与调度同源；用 UTC 切分会把晚间执行划到前一天 |
| 历史孤儿 | 迁移**不回溯** | 改造前 270 条会话两列为 NULL → 不进聚合列表；`/conversations/recent` 与搜索亦不再返回逐条 schedule 会话（改由任务卡承载）。数据保留、不删除 |
| 前端展示 | `components/chat/ScheduleGroupCard.vue` | 任务卡 → 展开日期 → 展开当天执行（惰性加载）→ 点某次进会话。**三处入口共用同一组件**（侧边栏 / 最近对话弹窗 / 会话搜索页），避免"一处改了另两处没改"的不一致 |

**续聊准入**（`assistant_agent_service`）：`_resolve_assistant_agent_conversation` 的 `allowed_invoke_from` 由**全等**改为**允许集合**（默认 `{assistant_agent}`），读消息与 `chat()` 显式放开到 `{assistant_agent, schedule}`。两条不变量：

- **消息来源以会话自身为准**（`conversation.invoke_from or 入参`）：续聊定时任务会话时新消息仍标记 `schedule`，否则同一会话混两种来源，会让"定时任务"标签、检索过滤与列表归属判断互相矛盾；
- **`sync_active` 仅对助手主会话生效**：定时任务会话是执行现场，不得改写账号的当前助手会话指针（否则用户续聊一次、回首页就落进定时会话）。

**改进任务**：新增 builtin 工具 `update_scheduled_task`（`schedule_tool`，服务层 `ScheduleTaskService.update_task` 早已齐备，此前只缺工具入口）——支持改 `name` / `prompt` / `cron_expression` / `enabled`；**只传显式给出的字段**（未提到的字段不得被清空）；cron 复用创建工具的归一入口；返回 `before/after` 供 Agent 复述"改前 → 改后"。工具描述内置纪律：改前先 `list_scheduled_tasks` 确认目标。

#### 13.3.3 定时任务执行上下文三模式（2026-11-24）

> **现状说明**：此前每次执行都由 `_create_schedule_conversation` 新建独立会话，上下文完全不延续（巡检类任务每天从零开始），也无法把结果汇报到用户指定会话。迁移 `9e2a4f6b8c1d` 给 `schedule_task` 增两列：`context_mode varchar(16) NOT NULL DEFAULT 'isolated'`、`target_conversation_id uuid NULL`（FK `conversation.id` ON DELETE SET NULL）。模式**由模型按用户意图在创建任务时选择**（定时任务均为模型辅助创建），工具参数描述里写清三种场景。

| 模式 | 语义 | 执行分支（`ScheduleExecutionService._resolve_context_conversation`） |
| --- | --- | --- |
| `isolated`（默认） | 每次执行新建独立会话（日报/按次汇报） | 每次 `_create_schedule_conversation` |
| `reuse_task` | 复用同一固定会话，上下文延续（巡检/持续跟进） | `target_conversation_id` 有效且会话未删除 → 复用；否则新建并**写回任务**（下次复用）。复用会话的执行位置随 `schedule_task.desktop_device_id` 同步 |
| `bound` | 汇报到指定会话（「就在这个会话里继续」） | 用 `target_conversation_id`；会话不存在/已删除 → **降级为 isolated 执行**并写进 `schedule_task_run.result_data`（`context_degraded` + `context_note`），不整轮失败 |

**校验（`ScheduleTaskService._validate_context_binding`，create/update 共用）**：模式必须 ∈ 三值（非法直接报错，工具侧对非法值回退 isolated 并提示）；`bound` 必须有目标会话；目标会话必须存在、未删除、归属当前账号，且 `invoke_from ∈ {assistant_agent, schedule}`（其他来源会话在续写入参会话侧会被拒）；`isolated` 清空目标会话；平台级（`owner_type=admin`）任务只允许 isolated。

**入口**：`create_scheduled_task` / `update_scheduled_task` 新增 `context_mode` 与 `target_conversation_id` 参数；工具实例由装配上下文注入当前 `conversation_id`，`bound` 未显式给目标时默认落到当前对话会话（模型看不到会话 UUID）。

**并发与消息交错**（共享会话 `reuse_task`/`bound`）：

- 会话级 Redis 锁 `schedule_conversation_lock:<conversation_id>`（8h TTL）串行化**定时任务之间**对同一会话的写入；拿不到锁本次降级独立会话并留痕；
- 写入前检查 `ChatRunService.get_active_for_conversation`：用户正在该会话里对话时本次让路（降级独立会话并留痕），不阻塞 worker；
- 答案读取按**本轮执行 query 精确匹配** Message（`Message.query == build_schedule_execution_query(...)`），共享会话里不会误取用户/其他任务的消息；找不到才回退「执行开始后最新一条」；
- 执行后恢复账号助手会话指针时**条件还原**（仅当指针仍指向本次使用会话），避免踩掉用户执行期间切换的新会话指针；
- 残留风险：用户消息与定时执行仍可能在同一秒内交错（用户对话路径不持有该锁），调度侧只保证自身串行与答案归属正确。

**聚合兼容**：`reuse_task` 会话的 `schedule_task_id` 保持不变；`bound` 到普通助手会话时该会话不是 schedule 来源，不会出现在 `/conversations/schedule-groups` 任务卡里（任务仍在「定时任务」页可见，结果直接落在绑定会话本身）。

### 13.4 硬约束校验与回退

指挥官输出后经 `ConductorPlanValidator.validate()` 校验，失败时回退 `single_agent` 模式：

| 约束 | 校验内容 |
| --- | --- |
| execution_mode 合法 | 必须是枚举值之一 |
| direct_answer 一致性 | direct_answer 模式下 agents 必须为空 |
| agent 数量限制 | ≤ MAX_AGENTS_PER_PLAN |
| model_tier 合法 | 必须是 1/2/3 之一 |
| 并行依赖约束 | multi_agent_parallel 模式下 depends_on 必须为空 |

### 13.5 Feature Flag 与编排切换

编排链路受 `orchestration_feature_flag_service` 控制（开关定义见 [architecture-design.md §22](../architecture-design.md#22-feature-flag-与回滚策略)）。与本节直接相关的开关：

| 开关 | 作用 |
| --- | --- |
| ENABLE_ORCHESTRATOR | 编排总开关（默认开，关闭时所有对话直接回退 `direct_answer`） |
| ENABLE_MULTI_AGENT_EXECUTION | 是否允许指挥官规划多 Agent（作为 Conductor 规划输入，关闭时只规划单 Agent） |

> 注：Feature Flag 的真实实体见 [orchestration_feature_flag_entity.py](../../../api/internal/entity/orchestration_feature_flag_entity.py)，共 8 个编排开关 + `list_flags` 附加的 3 个 `AUTH_*` 认证开关（`auth_switch_service.AUTH_CODES`），详见 [architecture-design.md §22](../architecture-design.md#22-feature-flag-与回滚策略)。

### 13.6 Orchestrator 统一入口的保留形态

`OrchestratorService` 不再包含规则决策链路，只保留三件事：① 路由日志创建/最终化；② 调 `ConductorService.decide()`（把 `ENABLE_MULTI_AGENT_EXECUTION` 作为规划输入传入，不再事后改写计划）；③ 用 `build_tool_subset` 唯一填充工具子集。Conductor 不可用时返回 direct_answer 简单安全回退，不跑第二套决策引擎。`PoolIntentResolver`（`pool_intent_resolver_service.py`）与 `TaskClassifierService` 不再位于主入口调度主链路，仅被 `home_service.py`（`/home` 意图摘要路径）等轻量场景引用；`ToolSelectorService` 仍由 `build_tool_subset` 使用。

#### 13.6.1 `/home` 意图摘要的推荐产出（2026-09-13 修复）

首页意图摘要（`GET /home/intent`）此前只做真实 LLM 意图识别，但 **推荐字段为写死占位**：
`recommended_agents=[]`、`matched_tool_pools=["general"]`、`recommended_tools=[]`，且 `GetIntentResp`
schema 未声明这四个字段，导致即便后端产出也会被 marshmallow `dump()` **静默丢弃**。

现由 `HomeService._build_intent_recommendations(user, query, matched_agent_pools)` 复用编排主链路
已在用的候选收集器真实产出：

| 产物 | 来源 | 上限 |
|---|---|---|
| `recommended_agents` | `AgentCandidateCollector(session).collect_by_pools(account_id, matched_agent_pools, query)` 按子池 + query 语义打分排序 | `RECOMMENDED_AGENTS_LIMIT = 3` |
| `recommended_tools` | `ToolCandidateCollector(session).collect(account_id)` → `ToolSelectorService(language_model_service).select_tools(query, candidates, max_tools)`（关键词快通道 + LLM 兜底） | `RECOMMENDED_TOOLS_LIMIT = 5` |
| `matched_tool_pools` | 由被选中工具的 `metadata.tool_pool` 去重汇总；无产出时兜底 `["general"]` | — |

- `HomeService` 因此新增注入 `language_model_service: LanguageModelService`（工具选择器的 LLM 兜底需要）。
- 全流程 **fail-open**：Agent/工具任一收集环节异常都 `logging.warning` 后降级为空列表，首页摘要不因推荐失败而报错。
- 契约层：`GetIntentResp` 补全 `matched_agent_pools` / `matched_tool_pools` / `recommended_agents` / `recommended_tools` 四个字段（新增 `RecommendedAgentSchema` / `RecommendedToolSchema`）。
- 前端：首页渲染「推荐 Agent」「推荐工具」两个区块，点击推荐 Agent 直接以该 Agent 名发起对话。
- **意图模型解析回归（2026-10-30）**：P1 上下文重构曾把 `IntentRecognitionService.recognize()` 里的
  `LanguageModelService.get_feature_model("intent_recognition")` 一并删除，导致该方法每次抛 `NameError`；
  `HomeService` 捕获后静默返回 `DEFAULT_INTENT`，首页个性化与推荐 Agent/工具全部失效。现已恢复模型解析，
  回归用例 `test_intent_recognition_service.py::test_recognize_uses_intent_recognition_feature_model`。

#### 13.6.2 时效性查询的确定性路由（2026-10-30）

`internal/core/agent/freshness_policy.py` 是「是否需要实时信息」的**唯一判定入口**（纯规则、无 DB/LLM）：

| 入口 | 行为 |
|---|---|
| `ConductorService.plan()` | 调 LLM 前先判定；命中新闻/天气/价格/当前时间等时效查询时直接产出 `single_agent` 计划（`required_capabilities=["web_search"]`），不再让 LLM 决定是否直答 |
| `ConductorService._fallback_plan()` | 校验/调用失败时，普通问题仍回退 `direct_answer`；时效查询回退带工具的 `single_agent` |
| `OrchestratorService._simple_fallback_decision()` | Conductor 未注入/抛错时，时效查询同样保留单 Agent + 工具，避免退化成“没有联网权限”的直答 |
| 用户明确拒绝 | 命中“不用搜索/凭你的知识回答”时不触发，尊重用户指令 |

提示词侧：`system_prompts.yaml` 新增 `freshness_policy`（首页助手与直答共用）与 `current_time_context`
注入指挥官上下文；`routing/conductor.yaml` 明确“时效查询禁止 direct_answer”。
回归用例：`test_freshness_policy.py`（矩阵）、`test_conductor_service.py`、`test_orchestrator_service.py`。

#### 13.6.3 两处语义误用（2026-12-05 修）

`classify_freshness()` 的消费链此前只到**路由层**就断了，工具挂载层与记忆层各自把
「是否需要实时信息」当成了别的东西。两处修正：

| 误用 | 现象（实测） | 修正 |
|---|---|---|
| 工具选择复用 `recall_gate.rule_need().skip` | 「搜一下最新 AI 新闻」被判 `need=none, reason='纯外部事实，无需个人记忆'` → **整轮工具选择被跳过** → TOP3 全是 current_time/ledger/read_document，`web_search` 没进候选 | 新增 `recall_gate.is_pure_social()` 作为「是否需要**任何工具**」的唯一权威（剥掉问候/确认外壳后是否还剩内容）；orchestrator 改用它，**不再靠 reason 字符串判断**（reason 文案一改就失效） |
| 工具挂载层不消费 `classify_freshness()` | 见 [01-agent-tool-pool.md §9A.8](01-agent-tool-pool.md)：时效查询不挂检索工具 | `ToolSelectorService` 在唯一收口 `_finalize_selection()` 里消费该权威，确定性前置 `web_search` |

`is_trivial` / `is_pure_social` 的分工（同为规则快路径，语义不同，**不可互换**）：

| 函数 | 回答的问题 | 纯外部事实（新闻/天气） | 使用方 |
|---|---|---|---|
| `rule_need()` / `is_trivial()` | 需不需要**个人记忆** | `none`（skip） | 记忆召回门 |
| `is_pure_social()` | 需不需要**任何工具** | **不 skip**（需要 web_search） | 工具选择（`OrchestratorService.build_tool_subset`） |

`FreshnessDecision` 同日新增 `opted_out_search` 字段：把「用户**明确拒绝联网**」与
「只是不需要实时信息」区分开——此前关键词通道会把「不用**搜索**」里的「搜索」当命中，
硬挂 `web_search`，与用户指令正好相反；现在工具选择层会主动摘除。

回归：`test_recall_gate.py`（`is_pure_social` 12 条）、`test_orchestrator_service.py`
（外部事实必须继续走工具选择 4 条）、`test_tool_selector_service.py::TestFreshnessQueryMountsRetrievalTool`
（10 条）、`test_freshness_policy.py`（`opted_out_search` 8 条）。

#### 13.6.4 `required_capabilities` 契约贯通（2026-12-05）

`ConductorService._live_info_plan()` 为时效查询硬编码
`required_capabilities=["web_search"]`，该值进入
`RoutingDecision.agent_subset["selected_agents"][i]`，但
`OrchestratorService.build_tool_subset(account_id, query, max_tools)` **签名不接收**
——契约在路由层与工具装配层之间断了，工具层只能靠关键词/向量碰运气。

现贯通链路：

```
ConductorPlan.agents[i].required_capabilities
  → RoutingDecision.agent_subset["selected_agents"][i]
  → OrchestratorService._resolve_required_capabilities(decision)   （并集）
  → build_tool_subset(..., required_capabilities=[...])
  → ToolSelectorService.select_tools_with_ranking(..., required_capabilities=[...])
  ├→ _narrow_candidates_by_vector：命中必备能力的候选**免于缩窄**
  └→ _finalize_selection → _pin_required_capabilities：无条件钉最前
```

`match_type` 区分来源，便于观测「正常通道 vs 安全网」占比：

| match_type | 含义 |
|---|---|
| `keyword` / `llm` | 关键词/语义通道正常命中 |
| `required_capability` | 指挥官声明的必备能力，契约钉位 |
| `freshness` | `classify_freshness` 兜底（契约未给出时的安全网） |

**优先序**：用户明确拒绝联网（`opted_out_search`）> 必备能力契约 > 时效兜底。

同时 `agent_pool` 也接了线（`_resolve_primary_agent_pool` →
`build_tool_subset(..., agent_pool=...)` → `CrossPoolToolSubsetBuilder.build(...)`），
使 `ToolPolicyFilter.agent_pool_not_allowed` 从死代码变成活代码。

详见 [01-agent-tool-pool.md §9A.9](01-agent-tool-pool.md)。

#### 13.6.5 搜索垂类 Agent（research 池，2026-12-05）

**先分清一件事：Agent 池是路由标签，不是「一个池对应一个 Agent」。**
`AgentCandidateCollector.collect()` 把**已发布的 App** 收集为候选，
`_match_candidate` 按以下优先级匹配到池：

| 优先级 | 依据 | semantic_score |
|---|---|---|
| 1 | `metadata.primary_pool` ∈ 请求池 | 1.0 |
| 2 | `capabilities` 命中查询 | 0.85 |
| 3 | `task_types` 命中查询 | 0.75 |
| 4 | `secondary_pools` ∈ 请求池 | 0.7 |
| 5 | name/description 含池名 | 0.5 |
| 6 | `primary_pool == "general"` | 0.2（backup） |
| 7 | 池名不可识别 | 0.1（`fallback_unknown_pool`） |

所以**垂类 Agent 的载体是 App**（`preset_prompt` + `tools` + `skills` +
`model_config` + `retrieval_config`），不是池定义本身。

##### 断链与修复

| 层 | 内容 |
|---|---|
| 迁移 `i5d6e7f8a9b2` seed | 含 `research`（`task_keywords: 调研/搜索/竞品/行业/报告`） |
| **DB 实际（2026-07-24 被重写）** | `tenant/general/code/translation/knowledge` |
| `agent_pool_service._BUILTIN_AGENTS` | `builtin:strong_reasoning` 的 `primary_pool="research"` |
| `conductor_service._live_info_plan` | `pool = "research" if "research" in pools else "general"` |

`AgentSubPoolRegistry._load_pools_from_db()` 查到行就**完全替代**内置常量
（`pools = db_pools if db_pools is not None else BUILTIN_AGENT_SUB_POOLS`），
DB 缺 research → 内置定义彻底失效 → 搜索请求永久回落 `general`。

修复两件：

1. **`sub_pool_seed_service.ensure_required_agent_pools()`**（启动幂等）
   补齐缺失的池，**只补不删**（不覆盖管理员改过的 label/keywords/enabled）。
   与 `PublicAIFeatureService.ensure_builtin_features()` 同模式：避免迁移只跑一次
   导致各环境漂移，也避免迁移链多 head。
   只补 `research`——`coding`/`office`/`data` 在代码里没有引用，补它们等于凭空造池。
2. **`search_agent_seed_service.ensure_search_agent()`**（启动幂等）创建「小钰搜索」：

| 字段 | 值 | 理由 |
|---|---|---|
| `primary_pool` | `research` | 路由第一优先级（score=1.0） |
| `routing_priority` | 100 | 高于 strong_reasoning(20) 与对标拆解(88)，池内排第一 |
| `capabilities` | search / research / web_search / fact_check | 也参与 capabilities 匹配 |
| `tools` | web_search / web_extract / browser_action | 只挂检索必需（检索三件套） |
| `long_term_memory` | `enabled=False` | 搜索只面向外部事实，不混入个人历史 |
| `retrieval_config` | `retrieval_strategy="off"` | 不查用户知识库 |

模型**运行时从模型池取**（tier 升序第一个 active 的 chat/multimodal），
不硬编码——否则模型下线后 seed 永久失败。

##### 检索方法论提示词（`search_agent_system_prompt`）

与 `freshness_policy` **分工明确，不重复**：

| 关注点 | 归属 |
|---|---|
| 哪些问题**必须**检索 | `freshness_policy`（既有） |
| 检索**怎么做得好** | `search_agent_system_prompt`（新增） |

七条：先拆再搜（2–4 个独立检索点）、查询改写成检索友好形式、
交叉验证（关键事实至少两源，单一来源要标注）、时效落地到具体日期、
**失败不编造**（最高优先级）、不浪费检索额度、交付便于核对（来源清单）。

##### 路由两处修正

**a) complexity 词表不匹配（既有缺陷）**

`ConductorPlan.complexity` 取值域是 `simple | moderate | complex`
（`conductor_entity.py` 与 `ConductorPlanModel` 的 Field 描述），但
`CostPolicyService.build_policy` 只判断 `"complex"` 与 **`"medium"`**：

```python
if task_complexity == "complex":  ... max_tool_count=10
if task_complexity == "medium":   ... max_tool_count=6
return {... max_tool_count=3}     # 所有非上面两个值
```

**`moderate` 落进兜底分支** → 拿到 `simple` 的 3 个工具名额。
任何判为 moderate 的计划实际都按 simple 执行，成本策略形同虚设。
修复：`{"moderate", "medium"}` 同档。

**b) 搜索类提档 + 时间查询不派 search 垂类**

| 类别 | complexity | 池 | 理由 |
|---|---|---|---|
| `news` / `search` / `fresh_domain` / `english_fresh` / `current_event` / `search_domain` | `moderate`（6 工具） | `research` | 搜索常需「搜索+读正文+浏览器」三件套；simple 的 3 个名额没有余量容纳 `current_time`（回答"今天"必须有它） |
| `time` | `simple`（3 工具） | **`general`** | 实测「现在几点」也派 research → 执行者是专职检索员，它会去检索而不是用 `current_time`，既慢又浪费额度 |

##### 实测（重启后）

```
resolve_valid_agent_pools: [code, general, knowledge, research, tenant, translation]

看看今天的热搜    pool=research  complexity=moderate  caps=['web_search']
今天上海天气怎么样  pool=research  complexity=moderate  caps=['web_search']
帮我调研一下竞品    pool=research  complexity=moderate  caps=['web_search']
现在几点         pool=general   complexity=simple    caps=['web_search']

research 池候选排序: 小钰搜索(100) > 对标账号拆解助手(88) > 强推理 Agent(20)
```

回归：`test_search_vertical_agent.py`（31 条：池存在性、路由派发、工具预算、
complexity 词表对齐、seed 契约、排序、时间查询不误派）。

## 14. ResultSynthesizer 设计

### 14.1 输入

```json
{
  "original_query": "...",
  "task_plan": [],
  "agent_results": [
    {
      "agent_id": "...",
      "answer": "...",
      "confidence": 0.8,
      "tool_calls": [],
      "warnings": [],
      "cost": {}
    }
  ],
  "errors": [],
  "cost_summary": {}
}
```

### 14.2 输出

```json
{
  "final_answer": "...",
  "summary": "...",
  "confidence": 0.82,
  "visible_sources": [],
  "user_warnings": [],
  "internal_notes": []
}
```

### 14.3 职责

- 合并多个 Agent 结果。
- 去重。
- 消除冲突。
- 标注不确定性。
- 统一格式。
- 面向用户重写。
- 隐藏内部配置细节。

即使不同 Agent 职责不同，仍可能出现冲突或重复，因此需要 ResultSynthesizer。

典型例子：

| 场景 | 可能问题 | 汇总策略 |
| --- | --- | --- |
| UI Agent 和前端 Agent 同时处理页面方案 | UI 建议动画很复杂，前端判断实现成本过高 | 标注取舍，生成可落地版本 |
| 数据 Agent 和研究 Agent 同时分析市场 | 一个用内部数据，一个用外部资料，结论不一致 | 标注数据来源和置信度 |
| 后端 Agent 和安全 Agent 评审接口 | 后端建议开放接口，安全 Agent 判断权限不足 | 以安全约束为硬边界 |
| 文档 Agent 和代码 Agent 生成交付物 | 文档描述的功能与代码实现细节不一致 | 统一术语和最终交付说明 |
| 多个工具返回相似资料 | 内容重复或来源冲突 | 去重、引用更可信来源 |

因此用户侧默认只展示主入口汇总后的最终结果，管理员后台可查看各 Agent 原始输出和合并过程。

### 14.4 与记忆系统的集成

ResultSynthesizer 在合成最终回答时，需要融合两类记忆上下文：

1. **Memory Digest 注入（System 1 路径）**：当 Orchestrator 判定为简单查询时，ResultSynthesizer 直接从 [第 16 章](#16-脑启发记忆系统v50-新增) 定义的 Memory Digest 获取用户画像、活跃技能和近期事件摘要，作为上下文注入 LLM prompt，无需触发完整检索。

2. **记忆检索结果融合（System 2 路径）**：当 Orchestrator 判定为复杂查询时，System 2 的 MemoryRetriever 返回记忆片段（带 tier/scope 标签），与 layered_search 返回的知识库片段（带 knowledge_scope 标签）在 ResultSynthesizer 中统一处理：
   - 知识库片段按 knowledge_scope 分类（system → 系统规则区，user_content → 用户资料区）
   - 记忆片段按 tier 和 memory_type 分类（preference → 用户偏好区，secret/event/project → 用户事实区）
   - SystemRulePriorityResolver 确保系统规则优先级高于用户偏好

3. **巩固引擎反馈**：ResultSynthesizer 合成的最终回答可作为巩固引擎的输入信号——回答中引用了哪些记忆片段，这些片段的访问次数+1，影响 HebbianDecay 的权重计算（复述强化因子）。



## 15. 可观测性与审计

### 15.1 必须记录的事件

| 事件 | 内容 |
| --- | --- |
| routing_started | 用户、query、conversation_id |
| task_classified | intent、complexity、needs_tools、model_tier |
| model_selected | 模型档位、模型名称、选择原因 |
| agent_candidates_found | 候选 Agent、评分、过滤原因 |
| agent_selected | 选中 Agent、原因 |
| tool_candidates_found | 候选工具、评分、过滤原因 |
| tool_selected | 选中工具、权限、风险等级 |
| tool_invoked | 输入摘要、耗时、状态 |
| agent_completed | 输出摘要、耗时、token、成本 |
| synthesis_started | 汇总开始 |
| synthesis_completed | 最终答案、置信度 |
| fallback_triggered | fallback 原因 |
| routing_failed | 错误类型和原因 |

### 15.1.1 任务终态与质量信号事实层（2026-10-24）

技术轨迹只能回答「模型/工具被调用了什么」，无法回答「这次任务到底解决了吗、卡在哪、为什么失败」。
2026-10-24 新增质量信号事实层，是 Agent/应用/工作流自进化的数据前置条件：

- `message.outcome` / `message.end_reason`：与 `status`（流式状态）分离的任务终态，取值
  `pending/resolved/unresolved/failed/abandoned`。**正常结束只写 `pending`**，由用户纠正、
  重复提问、回访等后续信号回填，不因「没报错」虚报成功。
- `task_episode`（一行对应一条 message）：任务指纹、Agent 版本锚点（`app_config_id`）、
  工具/子任务统计、规则归因（`capability_gap/tool_failure/execution_instability/result_unacceptable`）、
  用户反应。写入收口为 `AssistantAgentService._persist_assistant_thoughts`（5 条执行分支共用）。
- 工具审计真实状态：`_persist_tool_invocation_audits` 以同 `event_id` 的 `agent_progress`
  帧为权威状态源，写 `success/failed/timeout/interrupted/blocked/cancelled/unknown`；
  `blocked/cancelled` 是「未执行」、`unknown` 是「无证据」，均不计入工具失败。
- 客户端断开经 `GeneratorExit` 识别为 `abandoned/client_disconnect`，与用户主动 stop 区分。
- 纠正信号：`PostExecutionHook` 命中「不对/错了/重新」等词时，把上一条回答的 episode
  回填为 `unresolved + result_unacceptable`（已判定的失败保留原归因，不被后续纠正抹掉）。
- 重问检测：巩固链 `repeat_detection` 阶段（`ConsolidationPhase.REPEAT`）用 embedding
  余弦相似度（≥0.9、间隔 ≤24h）识别换说法重问，替代字符集合重叠。
- 读取路径：`BehaviorSignalCollector._collect_episodes` 聚合 outcome/attribution 进入行为摘要；
  消息列表接口返回 `outcome/end_reason`。

迁移：`p4e5f6a7b8c9_quality_signal_task_episode`。P0 只做事实层；LLM 归因、点赞/点踩入口、
进化提案队列与灰度发布属于后续阶段（计划见归档 `quality-signal-layer-p0`）。

**P1 增补（2026-10-24）**：

- **用户反馈入口**：`message_feedback` 按 `(account_id, message_id)` 唯一，支持点赞/点踩
  与可选原因（incorrect/incomplete/misunderstood/slow/other）。用户端
  `POST /conversations/<cid>/messages/<mid>/feedback`。负反馈把 pending/resolved
  标为 `unresolved + result_unacceptable`（已判定失败保留原归因）；正反馈把 pending
  提升为 `resolved`。反馈是「待验证假设」，不直接修改 Agent/工具配置。
- **离线归因**：巩固链 `failure_attribution` 阶段（重问检测之后）对无归因的
  failed/unresolved 片段做 LLM 分类，枚举 9 类（`capability_gap / tool_failure /
  tool_misuse / context_gap / intent_misread / execution_instability /
  result_unacceptable / user_misuse / new_requirement`）。每账号每轮 ≤5 条，
  非法枚举/解析失败/超时一律跳过；feature key `quality_attribution`（不计费），
  prompt `task_failure_attribution`。
- **星级评价卡片（2026-10-25，替代赞/踩按钮）**：`message_feedback.score`（1–5 星）为
  主输入，`rating` 由 `rating_from_score()` 派生（1–2 星 negative / 3 星 neutral /
  4–5 星 positive），旧赞/踩入口保留兼容。任意星级都可直接写评论提交；同一
  `(account_id, message_id)` 改评覆盖同一行（`extra.history` 保留最近 5 条）。
  3 星只记录、不改变任务终态；1–2 星标 `unresolved + result_unacceptable`，4–5 星标
  `resolved`。
- **评价回显必须有出口**（2026-10-25 修复）：service 层给消息挂的 `feedback` 曾因
  `GetConversationMessagesWithPageResp` **未声明该字段**被 marshmallow dump 静默丢弃，
  前端评价卡片永远显示未评价。现由 `message_feedback_service.attach_feedback()` /
  `feedback_payload()` 作为唯一回显实现，同步分页、async 分页（`/conversations/<id>/messages`）
  与助手消息分页三处共用，响应结构显式声明 `feedback`。
- **入口覆盖**：首页、移动端 `MobileChat`、我的应用对话面板（`ChatMessageTimeline`
  透传 `conversation_id`）三处只对**最新一条**助手消息渲染卡片；已评价时展示「已评价 N 星」。
- **端到端验收**：`api/scripts/e2e_evolution.py`（只读默认；`--write` 才写库）覆盖
  迁移单 head、质量看板聚合、Agent 健康度、评价闭环与改评覆盖、系统内置保护、
  子代理身份与工具面、工作流 offline 状态、提案审批链路（幂等）、管理端看板 HTTP。

### 15.2 管理员可见信息

管理员可以查看：

- 路由链路。
- 模型选择原因。
- Agent 子池命中情况。
- Agent 候选和选中原因。
- 工具子池命中情况。
- 工具候选和过滤原因。
- 成本明细。
- 用户侧扣费记录。
- 失败原因。
- fallback 记录。

普通用户只能看到简化进度和聚合后的扣费结果。

### 15.3 日志保留与脱敏策略

路由日志只暴露给管理员。**2026-10-24 起**留存与脱敏均为后台真实生效配置（`global_control_config.routing_log`）：

- `retention_days`：写入时计算 `routing_log.retention_expires_at`；Celery 日任务 `internal.task.routing_log_tasks.cleanup_expired_routing_logs`（每日 04:30）按该列清理，历史 NULL 行按 `created_at` + 当前留存天数兜底。
- `redaction_enabled`：开启后 `RoutingLogService` 在写入/收尾时对 `user_query` 与 `DEFAULT_SENSITIVE_FIELDS`（prompt/raw_prompt/api_key/secret/token/headers/arguments）执行脱敏，`routing_log.redaction_enabled` 记录当时是否脱敏；仅影响新写入，不改写历史行。
- 管理端入口：路由日志页「留存与脱敏」设置抽屉（`GET/POST /admin/routing-logs/retention`）。
- **`user_query` 展示归一**：DB 保留当轮真实入参（含定时任务执行前缀、注入记忆、澄清续答/审批续跑包装）；`RoutingLogService._serialize` 读取时统一经 `internal/lib/task_query_display.py::display_task_query()` 还原用户原话，`ApprovalResumeService.build_directive` 也用同一函数清洗后再写入续跑指令——展示归一只有这一个入口，禁止在页面或各 service 各写一套正则。

### 15.4 观测中心聚合接口（2026-09 新增）

管理后台「观测中心」板块（路由日志 / 路由质量 / 审计日志 / 回收站 + 首页仪表盘）已翻新为「KPI 概览 + 时间序列 + 维度分布 + 高密度明细」结构。为此在既有分页列表接口之外，新增了 SQL 级全量聚合接口（均支持 `start_at/end_at` 秒级时间戳窗口，naive UTC）：

| 接口 | Service 方法 | 返回要点 |
| --- | --- | --- |
| `GET /admin/routing-logs/stats` | `RoutingLogService.stats_overview` | 窗口内全量 `total_count/success_count/fallback_count/success_rate/fallback_rate/total_credits/avg_latency_ms/agent_pool_hit_rate/tool_pool_hit_rate` + `by_status` 分布；可选 `status/invoke_from` 过滤 |
| `GET /admin/routing-logs/trend` | `RoutingLogService.trend` | `date_trunc(day\|hour)` 时间序列：`request_count/success_count/fallback_count/total_credits/avg_latency_ms` |
| `GET /admin/routing-logs/distribution` | `RoutingLogService.distribution` | 维度分布，**支持维度以 `SUPPORTED_DIMENSIONS` 为准**：`status / invoke_from / execution_mode / intent / model_tier / complexity / model / agent_pool / tool_pool / source`；JSONB 取值、空值归一 `unknown`，含 `count/credits/avg_latency_ms/percentage`；**非法维度返回 400 `validate_error`，不再静默回退 account_id** |
| `GET /admin/routing-quality/metrics` | `RoutingQualityMetricsService.build_metrics` | HTTP 层已接线 `start_at/end_at`（此前仅 service 层支持），整表内存聚合不变 |
| `GET /admin/audit-logs/overview` | `AuditLogService.overview` | `total` + `by_action/by_resource_type/trend(按日)/top_admins` 聚合 |
| `GET /admin/recycle-bin/overview` | `RecycleBinService.overview` | `total/pending_total` + `by_status/by_resource_type/by_deleted_by_type` 聚合 |
| `GET /space/recycle-bin/overview` | `RecycleBinService.user_overview` | 用户端回收站概览：过滤条件与 `list_user_items` 一致（按账号归属 + user/agent 来源 + 用户可见资源类型），同样返回 `total/pending_total` + 三组分布 |

关键语义：

- 与 `routing-logs` 列表接口的 `summary`（仅基于当前页 Python 聚合，`total_count` 除外）不同，`stats_overview` 是**SQL 全量聚合**，修复了首页仪表盘此前「最近 6 条窗口统计冒充全量指标」的误导问题。
- 成本键读取顺序为 `estimated_credits → actual_credits → total_credits → credits`（`RoutingLogService._build_summary` 与 `cost_stats_service` 同源）；列表 `summary` 也按该顺序取第一个非空值。
- 时间戳统一为秒级；`_normalize_window` 同时接受秒级时间戳/字符串/`datetime` 输入并归一为 naive UTC。
- 审计与回收站 overview 沿用各表既有索引（`created_at`/`status`/`resource_type`），分布均为 Top N 截断（15/8 等），保证大表下查询可控。
- **首页仪表盘按权限渲染，不共用「全零占位」**（2026-11-03）：仪表盘数据本身是全局公共数据（各管理员看到同一份），但各域请求与区块显示按当前角色权限门控——无 `routing_log:read` 不显示「路由与成本」，无 `storage:read` 不显示「内容存储」，无 `recycle_bin:read` / `cost_stats:read` 不显示运营卡。财务角色额外展示「套餐 / 卡密」两张卡（`plan:read` / `redeem_code:read`）。历史缺陷是无权限区块仍渲染 0 值，finance 管理员登录后误以为「后台数据不共通或坏了」。**加载期同样不渲染 0**：首屏快照未返回前（`loadedAt=0` 或请求中）所有指标统一显示 `—`，避免用户把「正在加载」误读为「系统无数据」（2026-11-13 修复）。

#### 15.4.1 调优建议持久化与可操作闭环（2026-09 修复）

此前 `GET /admin/routing-quality/suggestions` 不带 `status` 时每次**实时生成、不落库、无 `id`**，而 `accept/dismiss/preview/apply` 全部要求 `suggestion_id` 并查库，导致管理端无法对建议做任何操作（数据库 `routing_optimization_suggestion` 恒为空）。本轮修复：

- `RoutingOptimizationSuggestionService` 新增 `sync_open_suggestions(metrics)`：按当前指标实时生成建议后**落库**（open 状态按 `suggestion_type+target_type+target_id` 指纹去重：已存在则刷新 reason/evidence，不存在则插入），返回带 `id` 的可操作建议。
- 无 `status` 的 `GET /suggestions` 改走 `sync_open_suggestions`；带 `status` 仍走 `list_suggestions` 查库。至此管理端「路由质量」板块与独立「调优建议管理」页（`/admin/routing-quality/suggestions`，已入观测中心侧边菜单）均可完整执行 采纳→预览→驳回→应用 闭环。
- 语义约束：`collect_more_feedback` 类建议无对应策略配置，前端不提供采纳/应用，仅可驳回；`review_model_cost/review_tool_health/review_fallback_rate` 提供完整操作。

#### 15.4.2 路由日志成本回填修复：`cost_summary.estimated_credits` 全 0（2026-09 修复）

管理端「路由日志」KPI / 列表的算力值此前恒为 0，根因在**写侧回填键错位**：`AssistantAgentService._update_routing_log_execution` 原先把 `message.total_token_count`（该字段在多数执行路径恒为 0）直接当作 `cost_summary.estimated_credits` 写入。真实扣费（按 message 结算）落在 `billing_reconciliation`（`task_id=message.id`，售价口径，由 billing aggregator `final()` 结算，幂等）。

本轮修复：

- **写侧**：`_update_routing_log_execution` 回填前先按 `BillingReconciliation.task_id == message.id` 查询真实结算 `estimated_credits`；无对账行时退化为 `total_token_count / 1000` 估算；同时写入 `actual_credits` 同值，不再把 token 数当作算力值。
- **读侧**（保持）：`routing_log_service._credits_sql_expr` 已按 `estimated_credits` → 旧键 `total_credits` 顺序读取，`stats_overview / trend / distribution / page.summary` 统一走该表达式，无需改动。
- **前端**：RoutingLogsView 明细/列表展示新增 `displayCost()` 兼容 `estimated_credits / actual_credits / total_credits / credits` 多键读取。
- **存量数据**：一次性 SQL 回填（`UPDATE routing_log SET cost_summary = jsonb_set(...) FROM billing_reconciliation`）把已有行中 `estimated_credits` 为 0 但存在对账行的记录修正为真实结算值。
- 文案统一：管理端全部「积分 / 总 credits」中文展示改为「算力值 / 总算力值」（i18n 字典 `ui/src/shared/i18n/messages/<locale>/*.ts`，按板块模块化）。

#### 15.4.3 计费重复进位修复：同任务同模型调用合并后再 ceil（2026-09 修复）

**问题**：底层计费以「单次模型调用」为最小单元独立向上取整——`pricing_engine.plan_usage` 对每次调用 `math.ceil(金额×credits_per_yuan)`，`billing_aggregator.final()` 又对每条 usage event **逐条** `consume_for_feature`。一次任务内含多次模型调用（Agent 多轮/工具循环）时，每笔不足 1 算力的小调用都进位收 1，多次重复进位造成系统性多收。

**实测量化（NILL 账号，1,765 笔消费流水）**：按 desc token 逐笔 `ceil(token/1000)` 合计 **2,094**，按任务合并 token 后 `ceil` 合计 **1,373**——逐笔进位虚增约 **721 算力（约 34%）**。典型案例：「查北京天气」441,028 token 合并应收 442 算力、实际逐笔收 692（多 250）；每日 AI 头条 324,921 token 合并应收 325、实收 515（多 190）。

**修复**：
- `BillingUsageAggregator.final()`（`billing_metering_service.py`）：同任务扣费前先按 `model_id` 合并 usage_event 的 input/output/cached token，每组一次 `consume_for_feature`（一次 ceil）；幂等键改为 `{task_id}:{model_id}:merged`。
- `BillingReconciliationService.settle()`：结算重算同样先按 `model_id` 合并 token 再 `plan_usage`（一次 ceil）。**`diff`（合并后实际 − 逐条预扣）仅作对账观测值**：写入 `BillingReconciliation.diff_credits` 与告警判定，**不调用 `adjust_credits`、不影响用户余额**——扣费唯一入口 `BillingUsageAggregator.final()` 按**实际用量**一次扣清，从未按 estimated 预扣，「多退少补」的前提不存在。历史实现曾按 diff 退款，实测 2026-08-31 至 2026-12-12 生产累计 365 笔退款、净白送 1332 算力；现已删除该逻辑并对历史退款做反向冲正（`source='reconciliation_rollback'`）。若将来引入真正的预扣，必须在预扣入口与本处同时落地，禁止单边恢复 adjust。
- 不变量：单任务内**不同模型**仍分开计价（各自合并）；`save_agent_thoughts` 的 `consume_for_message`（按整条消息汇总 token 单次扣费）本已是任务级合并，不受影响。

**回归测试**：`test_final_should_pass_feature_key_and_token_count_to_consume`（同任务两笔 750+750 token 合并为一次 1500 扣费）、`test_settle_merges_same_model_events_before_ceil`（两笔 400 token 合并 800 → ceil 1，diff 仅记录不退款）、`test_settle_never_adjusts_balance_for_any_diff_sign`（正负 diff 均不调用 `adjust_credits`）。

#### 15.4.4 路由日志：列表裁剪、分页上限与详情接口（2026-10-27）

- **列表裁剪**：`RoutingLogService.page` 的 `_serialize(detail=False)` 把 `routing_decision` 压成摘要（保留 `_DECISION_SUMMARY_KEYS` 决策字段；`tool_subset` 只留 `selection_reason/matched_count/selected_tool_count/selected_tool_names(≤10)/backup_tool_count/tool_catalog_count/capability_index_count/near_miss_tool_count`；`agent_subset` 只留 `source/aggregation_strategy/agent_count/agents(≤5)`），`agent_candidates` / `tool_candidates` 各只保留白名单字段与**前 5 条**。原因：单条 `routing_decision` 可达 ~100KB（`tool_subset.backup_tools` / `tool_catalog` 占绝大部分），列表按页拉取会形成 MB 级响应。
- **分页上限**：`PAGE_SIZE_DEFAULT=20`、`PAGE_SIZE_MAX=50`；`page<1` 归一为 1，`page_size` 夹紧到 1~50（非法值回落默认，不返回 500）。列表新增 `invoke_from` 过滤（长度上限 32）。
- **详情接口**：`GET /admin/routing-logs/<uuid:log_id>` → `RoutingLogService.detail(log_id)`，返回单条**全量**字段（`_serialize(detail=True)`），不存在返回 404 `not_found`。入口文件：`api/app/http/admin_routes_8.py`。
  - **接线状态（如实）**：后端接口已提供；前端 `RoutingLogsView.vue` 的详情抽屉当前仍直接复用列表行数据，尚未改为按需调本接口（列表裁剪后抽屉里的 `tool_subset` 明细可能不完整）。

#### 15.4.5 路由日志分布：维度白名单与 400 语义（2026-10-27）

`RoutingLogService.distribution` 的 `SUPPORTED_DIMENSIONS` 与取值表达式：

| 维度 | 取值来源 |
| --- | --- |
| `status` | `routing_log.status`，空归 `unknown` |
| `invoke_from` | 归一表达式（历史 `InvokeFrom.XXX` 脏值折回 `xxx`），空归 `unknown` |
| `execution_mode` | `routing_decision.execution_mode` → `task_classification.execution_mode` |
| `intent` | `routing_decision.intent` → `task_classification.intent` |
| `model_tier` | `routing_decision.recommended_model_tier` → `model_selection.model_tier` |
| `complexity` | `task_classification.complexity` → `routing_decision.complexity` |
| `model` | `model_selection.model_display_name` → `execution_model` → `model_id` → `model_tier` |
| `agent_pool` | `agent_pool_hits[0].agent_pool` → `agent_pool_hits[0].metadata.primary_pool` |
| `tool_pool` | `tool_pool_hits[0].metadata.tool_pool` → `source_type` → `pool` |
| `source` | `routing_decision.agent_subset.source`（如 `conductor`），**不是** `invoke_from` |

- 非法维度：`_dimension_expression` 抛 `ValueError`，路由层转 **400 `validate_error`**（历史行为是静默回退 `account_id`，图表出现 UUID 假分布）。
- `limit` 夹紧到 1~100（`DISTRIBUTION_LIMIT_DEFAULT=20` / `MAX=100`）。
- `agent_pool` / `tool_pool` 的**过滤**按「任一命中项匹配」计数，**分布**取首个命中项，两者口径不同属预期。

#### 15.4.6 路由质量指标：task_type 归一化与脱敏状态（2026-10-27）

`RoutingQualityMetricsService.build_metrics`：

- **`task_type` 归一化**：只接受既有分类器的合法意图（`TaskClassifierService._VALID_INTENTS`，延迟导入）；不合法时回落到 `execution_mode`（须匹配 `^[a-z][a-z0-9_]{0,31}$`），仍不合法则归 `unknown`。历史实现直接使用 `routing_decision.intent`，而该字段经常是**完整用户句子**（实测 300+ key），既无法聚合也会泄露用户输入。
- **池维度补全**：`agent_pool` 依次取 `agent_subset.matched_agent_pools` → `selected_agents[].agent_pool` → `agent_pool_hits[].agent_pool/pool/metadata.primary_pool/source_type`；`tool_pool` 同理（metadata.tool_pool → pool → source_type）。
- **脱敏真实状态**：响应新增 `redaction_enabled`（策略开关，取 `GlobalControlConfigService.get_routing_log()["redaction_enabled"]`，读取异常按 false）与 `redacted_log_count`（当前窗口内 `routing_log.redaction_enabled=true` 的实际条数）。二者分别给出，避免「开关已开」被误读为「历史日志已脱敏」。

#### 15.4.7 成本看板：token 真实聚合与维度语义（2026-10-27）

`CostStatsService`（接口 `GET /admin/cost-stats/overview|by-dimension|timeseries`）：

- **token**：`overview` 不再恒返回 0；`total_input_tokens = Σ cost_summary.message_token_count`、`total_output_tokens = Σ cost_summary.answer_token_count`。取值用 `_token_col()` 的 SQL 正则守卫（`^[0-9]+(\.[0-9]+)?$`），非法/缺失按 0，不抛 SQL 错误。
- **维度白名单** `SUPPORTED_DIMENSIONS = user / model / model_tier / status / agent_pool / source / channel / provider`；非法维度 → `ValueError` → 路由 400 `validate_error`。`source` 与 `channel` 同义（均为 `invoke_from`），保留两个名字兼容不同调用方。
- **维度取值**：`model` 依次取 `model_display_name → model_id → execution_model`（**不再回退 model_tier**，避免模型名混入档位数字）；`model_tier` 取 `routing_decision.recommended_model_tier → model_selection.model_tier`（0-5 档位）；`agent_pool` 取首个 `agent_pool_hits[*].agent_pool`（否则 `metadata.primary_pool`），返回 `general/coding/...` 等池名；`provider` 不在 routing_log 中，按模型名回查 `resource_pool_config`（`model_type='chat'`，子查询 limit 1），查不到归 `unknown`。前端「模型档位」对应 `model_tier`，「Agent 池」对应 `agent_pool`，两者不得混用（2026-11-13 修复）。
- **枚举语义**：`source/channel` 的名称经 `invoke_from_label` 输出中文语义（`assistant_agent→助手`、`web_app→Web 应用`、`debugger→调试`、`schedule→定时任务`、`service_api→开放 API`、`sms→短信`；未登记代码原样，空/unknown→`未知`），不把 Python repr 直接给前端。
- **粒度**：`timeseries` 仅接受 `day` / `hour`（`SUPPORTED_GRANULARITIES`），其余 → 400；`by_dimension` 的 `limit` 夹紧到 1~200。
- **时区分桶**（2026-11-26）：`timeseries` 新增 `tz_offset_minutes`（分钟，UTC 东为正，夹紧 −720..840，默认 0 保持 UTC）。`routing_log.created_at` 是 naive UTC，直接 `date_trunc` 会把东八区自然日拆到两个 UTC 日桶（00:00–08:00 落到前一日）。实现为先 `created_at + make_interval(secs => offset)` 再截断，返回的 `timestamp` 减回偏移，语义是「本地桶起点对应的 UTC epoch」；前端按本地时区格式化即用户看到的日期/小时。`overview` / `by_dimension` 的时间过滤不受影响（前端按本地日边界换算 Unix 秒）。
- **并入「计费与成本」页（2026-11-30）**：成本面板不再是独立菜单，改为
  `/admin/billing-cost` 的「调用成本」Tab（`CostDashboardView` 以 `embedded` 属性嵌入，
  隐藏重复标题、保留区间筛选条）。同页另一个 Tab「计费明细」展示 `billing_usage_event`
  的财务视角（应扣/实扣/成本/毛利）。旧路径 `/admin/cost-stats` 保留为 redirect 别名。
  两者数据源不同、不可替代：本模块是 `routing_log`（路由调优视角），
  计费侧是 `billing_usage_event`（财务对账视角）。
- **管理端面板**（2026-11-26）：`CostDashboardView.vue` 重做为「日期范围 + 快捷区间（今天/近 7 天/近 30 天/本月）→ 4 张指标卡（消耗算力 / 请求次数 / Token 用量 / 消耗最高）→ 双轴趋势图（柱=算力、线=请求次数）→ 维度排行（6 个口径、占比条、分页）」。颜色全部走 `--aicss-*` 主题 token（明暗主题自适应）；纯展示逻辑收敛在 `ui/src/admin/utils/cost-stats-format.ts`（单测 `cost-stats-format.spec.ts`）。

#### 15.4.8 发布检查 routing_metrics 真实聚合（2026-10-27）

`GET /admin/orchestration-release-check` → `OrchestrationReleaseCheckService._collect_routing_metrics`。历史实现查询 `RoutingLog.execution_mode`（该列**不存在**，只有 `routing_decision` JSONB），`AttributeError` 被异常吞掉，发布检查里的路由指标恒为 0/空。现全部从 JSONB / 既有列聚合：

| 字段 | 口径 |
| --- | --- |
| `total_routes` | `count(RoutingLog.id)` |
| `by_execution_mode` | `COALESCE(NULLIF(routing_decision->>'execution_mode',''),'unknown')` 分组计数 |
| `fallback_count` | `status='fallback'` **或** `coalesce(fallback_reason,'') != ''` 的条数 |
| `avg_latency_ms` | `round(avg(latency_ms), 2)` |

#### 15.4.9 `invoke_from` 写入统一 `.value` 与历史脏值归一（2026-10-27）

- **写入侧**：所有写入点统一使用 `InvokeFrom.XXX.value`（如 `function_call_agent` 的 `self.agent_config.invoke_from.value`、`web_app_service`、`public_agent_a2a_service`、`openapi_service`、`model/platform` 的默认值）。历史缺陷：把枚举对象直接 `str()` 落库，DB 出现 `InvokeFrom.ASSISTANT_AGENT`。
- **读取侧单一权威**（`routing_log_service.py`）：
  - `normalize_invoke_from(value)`：`InvokeFrom.XXX` → `xxx`（小写）；
  - `invoke_from_expr()`：SQL 归一表达式（`CASE WHEN ... LIKE 'InvokeFrom.%' THEN lower(substr(...,12)) ...`），供过滤/分布/成本看板复用；
  - `invoke_from_label(value)`：中文语义标签（见 §15.4.7）。
- **数据修正迁移**：`d4e5f6a7b8c1_normalize_invoke_from_values` 对 `conversation` / `message` / `message_agent_thought` / `routing_log` / `task_episode` 五张表的 `invoke_from` 做 `lower(substr(...,12))`；`downgrade` 为 no-op（脏值是错误表示，不可还原）。
- 枚举定义：`internal/entity/conversation_entity.py::InvokeFrom` = `service_api / web_app / debugger / assistant_agent / schedule / sms`。


### 15.4.1 聊天卡片的算力展示口径（2026-10-08 修复）

**问题**：用户聊天卡片「本次消耗」与「会话累计消耗」恒显示 0（DB 实际已扣费）；刷新页面后两项直接消失。

**根因（两处）**：
1. `BillingUsageAggregator.final()` 的 `billing_final` 事件 `delta_credits` **写死 0**——真实扣费在 `final()` 内调用 `CreditService` 完成，但扣减额没有回传事件，而前端只读 `billing_final`；
2. 扣费流水 `credit_transaction.source_id` 是 `consume_for_feature` 派生的**合成 UUID**（`uuid5(idempotency_key)`，与 `message.id` 无关），导致「按 message 聚合回显历史消耗」不可能。

**修复**：
- `final()` 回传**实际扣减额**（`_charged_credits`：优先 `actual_compute_units`，幂等命中路径退化为 `|amount|`），并以其覆盖估算累计；未扣费（无 credit_service / 系统承担）时 `delta_credits=0` 不谎报。
- `consume_for_feature(message_id=...)` 新增参数：传入时流水以**真实消息 id** 作为 `source_id`（`source='message'`），幂等键随之为消息级；助手链路三处聚合器构造均带 `message_id=message.id`。
- 新增 `GET /conversations/<conversation_id>/credits`（`ConversationService.summarize_conversation_credits`）：按 `message_id` 聚合消费额，返回 `{total_credits, message_credits}`；前端 `HomeView` 在会话加载/每轮结束后回填（`messageCreditsById` + 会话累计基数），实时流仍负责流式期间的即时反馈。

**展示口径**：
- 「本次消耗」= 该条消息自身模型调用（含 Agent 多轮/工具循环，按任务合并计价）的实扣额；
- 「会话累计消耗」= 该会话各消息实扣额之和（服务端聚合，刷新/切换会话后仍可见）；
- **不计入**上述两项：会话级辅助调用（生成会话标题、长历史摘要等）按次计费，不挂在具体消息上——余额会相应减少，但不会出现在这两个数字里。

**耗时展示（2026-10-08 产品要求）**：聊天卡片与推理步骤的耗时统一走 `ui/src/shared/utils/duration.ts`：不足 60 秒显示两位小数 + 「秒」，≥60 秒进位为整「分钟」，再往上为「小时」「天」（向下取整）；单位文案在 `common.duration.*`（zh/en 同步）。历史实现直接 `toFixed(2)+"s"`，英文单位用户看不懂。

**回归测试**：`test_final_reports_actually_charged_credits`、`test_final_falls_back_to_idempotent_amount_when_units_missing`、`test_final_keeps_estimate_when_charging_skipped`、`test_consume_for_feature_records_message_id_as_source_id`、`test_conversation_service.py::TestConversationCreditsSummary`、`ui/src/shared/utils/__tests__/duration.spec.ts`。

### 15.5 Agent 本机文件回收站（os_recycle_bin）修复记录（2026-09）

「Agent 删除本机文件 → 用户回收站恢复」链路在端到端测试中发现并修复两个缺陷：

1. **URL 拼接缺陷（`os_recycle_bin` 工具）**：`OsRecycleBinTool._call_worker` 在 `OS_AUTOMATION_URL` 分支未拼接 `/recycle` 路径，请求落到 worker 根路径返回 404 `not_found`，导致 Agent 删除本机文件失败（DESKTOP_BRIDGE_URL 分支因显式拼接 `/recycle` 正常）。修复为两分支统一在末尾拼接 `/recycle`（桥接分支 URL 已含则不再重复）。回归测试：`test_os_recycle_bin_appends_recycle_path_for_os_automation_url` / `test_os_recycle_bin_tolerates_trailing_slash_in_os_automation_url`。
2. **resource_name 跨平台缺陷（`RecycleBinService.record_os_file_deletion`）**：取文件名用 `os.sep` 分割，宿主机为 Windows 路径（`\`）而服务运行在 Linux 容器（`/`）时返回完整路径。修复为同时按 `\` 与 `/` 分割取末段。回归测试：`test_record_os_file_deletion_uses_basename_across_path_separators`。

端到端验证（NILL 账号，agent 来源 os_file）：删除 3 个测试文件 → 平台回收站记录（agent 来源、7 天留存、归属 NILL）→ 用户端列表可见 → 全部恢复成功、文件回到原位置、状态变 `restored`、overview 聚合正确。

### 15.6 审计日志资源名称展示（2026-09 新增）

管理端「观测中心 → 审计日志」此前只展示 `resource_id`（UUID / 内部标识），管理员看到「删除了个用户」却无从得知删的是谁，等价于没有信息。为让审计明细可读，`AuditLogService` 与 `AuditLogResp` 新增 `resource_name` 字段：

- **schema**：`AuditLogResp.resource_name`（`admin_audit_log_schema.py`），`AuditLog` 前端类型同步新增 `resource_name?: string`。
- **优先取快照**：`AuditLogService._extract_resource_name(before_data, after_data)` 按固定优先级扫描名称字段——`resource_name → name → username → display_name → title → tool_name → code → order_no → user_name → email → key`；先 `after_data` 再回退 `before_data`（删除类操作的名称只存在于变更前快照）。覆盖 `create/update/delete` 等把名称写入快照的操作（如 `customer_user` 删除 → 用户名 `t67545`）。
- **回源表兜底**：`disable/enable/set_status/revoke_sessions` 等**状态变更类操作**快照里只有状态字段，没有名称。此时 `AuditLogService._build_resource_name_map(audit_logs)` 按 `resource_type` 分组（`_RESOURCE_NAME_LOOKUPS` 登记了 30 个资源类型 → 模型/匹配列/名称列的映射），对缺失名称的记录批量各发一次 `IN` 查询回源表补全，避免 N+1；快照有名称时优先用快照，不触发回源。
- **健壮性**：未登记的资源类型、非 UUID 的 `resource_id`、导入失败或查询异常均静默降级为空字符串，不影响列表返回。
- **前端**：`AuditLogsView.vue` 列表「资源」列主显名称（超长截断、`a-tooltip` 显示全名），有 `resource_id` 时其次显截断 ID；详情弹窗新增「资源名称」行。i18n 新增 `admin.auditLogs.resource` / `admin.auditLogs.resourceNameLabel`。
- **无迁移**：名称是读时解析（`before_data/after_data` 中历史数据已存在名称字段），因此对存量记录同样生效。

回归测试：后端 `test_list_audit_logs_should_fallback_to_source_table_name`（状态变更回源补全）、`test_list_audit_logs_should_prefer_snapshot_name_over_source_table`（快照优先）、`test_list_audit_logs_should_tolerate_unknown_resource_type`（未登记类型降级），以及 `_extract_resource_name` 的 4 个单测；前端 `AuditLogsView.spec.ts` 覆盖名称展示、名称缺失时回退截断 ID、详情弹窗名称行。

接口契约（路径 / 入参 / 返回字段 / 枚举取值）见 [审计日志 API](../../api/audit-log-api.md)。


### 15.7 用户面任务进度叙述层（agent_progress，2026-10-09 新增）

**目标**：用户面只展示「任务执行步骤」——口语化中文、实时进度、多智能体卡片明细；思维链（CoT）、英文工具名、工具参数与原始返回结果只服务管理端/调试面。为此新增**用户面进度的单一权威事件** `agent_progress`（`QueueEvent.AGENT_PROGRESS`）。

**单一权威入口**：`api/internal/core/agent/user_progress.py`

- `resolve_tool_label(tool_name, tool=None)`：工具名 → 用户可读中文名，优先级为 工具对象 `metadata`（`display_label` / `tool_title` / `binding_label`，覆盖 skill/MCP）→ `BuiltinProviderManager` 内置工具注册表 `label` 反查（`todo` → 任务清单）→ 系统内部工具映射表（`search_knowledge_base`→知识库检索、`execute`→执行代码、deepagents 库内置 `task`/`write_file` 等）→ 名称本身含中文则原样 → 兜底「工具」。**绝不回退英文原名**（英文名不得进入用户面文案）。
- **用户面黑盒（2026-11-03）**：最终展示名经 `internal/core/backend_privacy.py::neutralize_tool_label` 去供应商化——`千问文生图` / `Kolors文生图` / `GPT Image 2 编辑` → 「图片生成 / 图片编辑」，`DuckDuckGo搜索` / `SerpAPI搜索` / `Tavily` → 「网页搜索」，`高德天气` → 「天气查询」，`Hailuo/Kling/Seedance/Vidu` → 「视频生成」。内容来源（GitHub / YouTube / 维基百科 / 头条）不算后端供应商，保留原名。历史 `agent_thought` 载荷在读取时经 `sanitize_progress_payload` 同样归一，协议里的 `tool` 名经 `neutralize_tool_name` 归一（`qwen_image_text_to_image` → `text_to_image`）；生成产物的文件名前缀经 `neutral_asset_source` 归一（`qwen-image_xxx.png` → `generated-image_xxx.png`）；所有 Agent 的系统提示追加 `build_blackbox_guidance()`，禁止在回答里写模型/供应商/API/内部工具名。图片/视频产物信封不再回传 `model` 字段（只进日志）。
- `build_progress_thought()` 及各 stage 便捷构造（plan/dispatch/tool/subagent/agent/memory）+ `stamp_agent_progress()`（子代理事件打归属）+ `build_deep_step_progress_thought()`（deep 步骤镜像）+ `build_plan_progress_from_todo_result()` / `build_plan_final_snapshot()`（任务拆解卡的唯一生产者，见下）。

**「任务拆解」卡单一权威（2026-10-12 修复）**：`stage=plan` 的载荷只由 **`todo` 工具的执行结果**驱动，不允许再有第二个生产者。

- 为什么：历史实现有两条供给链且都不产生完成态——① `SingleAgentExecutor` 把指挥官计划（`task_plan_summary.agents[].title`）发成静态 plan 快照，步骤没有状态字段、只发一次，永远停在「待执行」；② deepagents 库内置 `write_todos` 的镜像链路按工具名 `write_todos` 匹配，而本仓库实际注册的待办工具是 `todo`（DB 实测 `todo` 34 次 / `write_todos` 0 次），镜像永不触发。两者叠加的结果是「目标已完成、卡片仍显示 0/N」（2026-10-12 用户报告）。静态快照与 todo 镜像还会各自生成一张卡（两张卡并行）。
- 收敛动作：删除静态 plan 快照发射点（`SingleAgentExecutor` 不再发 plan）；库内置 `TodoListMiddleware` 经官方 `HarnessProfile.excluded_middleware` 排除（`deep_thinking_agent._exclude_deepagents_todo_middleware`），待办工具唯一权威 = 仓库 `todo`（深度模式对未挂载它的应用链补齐，见 `_build_todo_tool_if_missing`）；`system_prompts.yaml` 与前端 `DeepAgentTimeline` 的 `write_todos` 文案同步改为 `todo`。
- 身份与更新：`resolve_plan_event_id(task_id)` 给出**同一任务内稳定**的 `event_id`——todo 结果镜像与收尾快照共享它，前端按 `event_id` 原地合并为**一张卡**；空步骤（解析失败 / 全为取消项 / 深度路由决策步骤 / todo 的 start 步骤）返回 `None`，**绝不发布空载荷**（空载荷会清空同 id 的已有卡片）。
- 数据源：按**工具结果**（`{"ok":true,"todos":[{id,content,status}]}`，`parse_todo_tool_result` 解析）而不是调用参数——merge 语义下参数只含增量项，按参数渲染会丢清单里的其它项。
- 收尾语义（两条路径共用 `finalize_todo_items`）：LLM 给出最终回答（`FunctionCallAgent._llm_node`）或深度执行 `publish_complete`（`DeepTimelineMiddleware._publish_final_todo_snapshot`）时，把待办统一标记为已完成（`error` / `cancelled` 保留）；`cancelled` 项不进卡片。
- 跨轮残留（2026-10-23）：`AgentState.todo_steps` 会随会话级 checkpoint 跨轮；记忆节点每轮开始清空 `todo_steps` 并置 `todo_steps_updated=False`，只有本轮 `todo` 结果才置 True；`_llm_node` 收尾快照仅在本轮更新过时发布——否则新问题会把上一轮的计划重新发一遍（用户看到无关的「计划」卡）。
- 状态别名归一（`normalize_todo_status`）是单一权威：`normalize_plan_steps`、深度中间件、收尾快照三处共用，不再各自维护别名表。

**载荷契约**（承载在既有 JSONB `tool_input.progress`，不改模型、不写迁移）：

| 字段 | 取值 | 说明 |
| --- | --- | --- |
| `stage` | `thought` / `plan` / `dispatch` / `tool` / `subagent` / `agent` / `memory` | 进度阶段 |
| `status` | `pending` / `running` / `success` / `error` | 同一 `event_id` 原地更新（running → 终态） |
| `event_id` | UUID 字符串 | 稳定分组键；载荷内自带，落库刷新后前端仍能合并同一事件的多行 |
| `row_id` | UUID 字符串 | Work Log 行稳定 id（与 `event_id` 一致；2026-12-17 起由 `work_log.py` 写入/补齐） |
| `turn_id` | 字符串 | 所属轮次 id（实时流=agent task_id；历史回放读取 schema 时=目标消息 id） |
| `row_kind` | `thought` / `memory` / `plan` / `tool` / `ask` / `dispatch` / `agent` / `subagent` 等 | 行类型（`internal/core/agent/work_log.py::resolve_progress_row_kind` 单一权威） |
| `tool_label` | 中文名 | 由 `resolve_tool_label` 解析 |
| `agent_id` / `agent_name` | 子任务 id / 标题 | 多智能体卡片归属 |
| `steps` | `[{text, status}]` | 任务拆解清单 |
| `agents` | `[{id, name, order}]` | 派发 roster（卡片列表初始化） |
| `reason` | `blocked` / `cancelled` / `timeout` / `redirected` / `interrupted` / `replayed` / `error` | 终态原因，前端映射为口语化说明 |
| `text` / `duration_ms` | 字符串 / 整数 | 子任务结果摘要、单步耗时 |
| `narration` | 结构化对象 | 叙述事实：`{kind, status, tool_label, summary, steps, memory_items, agent_name, agent_count, agent_names, text, source, revision}`；工作日志行直接展示工具摘要 / 模型或异步摘要文本，不展示 JSON/参数 |

**行式工作日志（2026-12-17，取代旧 `ChatNarration` 过程流与卡片栈）**：

- **行契约**：`user_progress.build_progress_thought` 写入 `row_id` / `turn_id` / `row_kind`；历史回放由消息 schema 读取时调用 `internal/core/agent/work_log.py::enrich_work_log_tool_input` 补齐（`assistant_agent_schema` / `conversation_schema` / `app_schema` 三出口），前端消费 `row_kind` 而不凭 `stage` 猜卡片类型。
- **思考**：`_llm_node` 每轮先发 `thought/running`（`partial=True`，只走 SSE），流结束发 `thought/success`；文本优先取模型对用户说的前言，其次取含中文的 `reasoning_content`，并剔除代码块/JSON。工作日志思考行直接展示模型/异步摘要文本；**无文本的 thought 事件不渲染空行**（旧模板「我已经想清楚了 / 接下来用 X」已退场）。
- **记忆**：`build_memory_progress_thought(memory_text=..., long_term_memory=...)` 从 `user_memory`/会话摘要抽取 1~2 条**已脱敏、截断**的 `memory_items`（保持注入顺序，跳过摘要标题/占位行与 `## 用户长期目标` 段）；无条目不发帧。外部资讯查询只召回与主题匹配的画像偏好；直答路径由 `DirectAnswerExecutor._memory_progress_sse` 在流首补发同一事件。行界面只显示「回忆 N 条」事实，不展示模板句与条目原文。
- **计划 / 分工 / 帮手**：plan/dispatch/agent 事件产出 `plan` 行与带嵌套子行的 `subagent` 行；plan 只在本轮 `todo` 真的更新时收尾（`todo_steps_updated`），记忆节点每轮开始清空 checkpoint 带回的 `todo_steps`；子代理明细不再物化成父级多张卡片。
- **执行 / 汇报 / 调整**：工具 `running/success/error/cancelled` 行按时间交错；连续同名工具合并为 `×N` 行，状态按批内任一步失败/运行聚合。`summary` 为空时行只显示工具名/状态（不再套「已经处理好了」模板）；命令、输出预览、技术 detail 仅在展开行时显示。
- **确认 / 提问**：`tool_confirmation_required` / `memory_confirmation_required` 到达时，`chat-stream.ts` 追加 `kind=ask` 的合成事件；工具/记忆确认仍走既有确认卡。`request_clarification` 元工具与指挥官 `reject_or_confirm` 的 `user_action` 保留在 `ChatToolCallCard` 中渲染问题与可点选项（点击走 `send` 链路）；`ClarificationContextService` 跨轮上下文不变。
- **异步思考摘要（非阻塞）**：`turn_narration_summarizer.py` 在每批工具全部执行完后触发，快照取整轮 `narration_actions` 台账，交 `thought_summary` 公共 AI 功能（默认 tier 1、不计费）在独立线程池生成 1 句中文旁白；用稳定 thought event_id + 单调 `revision` 更新，旧摘要不覆盖新摘要；不参与主回答、不阻塞 LLM 回流、失败静默降级。
- **旧默认视图已退场**：旧版「优先保留思考/记忆/计划/分工/帮手 + 工具最近 3 条 + ChatTaskOverview 总览」随卡片栈组件删除；新行式日志展示全部有事实内容的行。

**发射点接线**（逐个点名入口）：

| 发射点 | 覆盖进度 |
| --- | --- |
| `FunctionCallAgent._tools_node` | 每次工具调用先发 `tool/running`，再按分支更新终态：成功/失败、危险工具拦截（`blocked`）、确认机制不可用（`blocked`）、用户取消（`cancelled`）、授权超时（`timeout`）、执行中纠正（`redirected`）、崩溃重放（`replayed`）、进程中断（`interrupted`）；**`todo` 成功执行后追加 `plan` 卡镜像**（结果全量 + 稳定 `event_id`），并把待办写回 `AgentState.todo_steps` 供收尾 |
| `FunctionCallAgent._llm_node` | 每轮 `thought` running → success（模型前言/推理摘要，稳定 `event_id` 原地更新）；最终回答分支在本轮 `todo_steps_updated=True` 时发 `plan` 收尾快照（否则跳过，避免重发 checkpoint 里的旧计划） |
| `FunctionCallAgent` / `ReACTAgent` 的 `_long_term_memory_recall_node` | `memory` 阶段 + 从 `user_memory`/会话摘要抽取的 `memory_items`；每轮开始清空 `todo_steps`/`todo_steps_updated`。**子代理（`AgentConfig.is_subagent=True`）不发布该进度行**：记忆只用于子任务推理，主代理已有「我记得你…」，重复展示会让用户以为系统重复记忆 |
| `DeepTimelineMiddleware.publish_step` | deep 步骤镜像为 `plan`/`tool`/`subagent` 进度（`state_backend`、`reflection`（非 todo 快照）、`artifact` 等内部步骤返回 `None` 不发布）；`todo` 成功步骤的载荷携带**结果全量清单**（merge 语义下参数只是增量，不能作卡片数据源），`start` 步骤不产出 plan |
| `DeepTimelineMiddleware.publish_complete` | `plan` 收尾快照（`_publish_final_todo_snapshot`，与 FunctionCallAgent 共用 `finalize_todo_items`） |
| `MultiAgentExecutor.execute` | 派发 roster → `dispatch`（多智能体路径的「任务拆解」即这份清单，不再单独发 plan） |
| `MultiAgentExecutor._SubtaskTaskExecutor` | 每个智能体卡片生命周期（`agent` running → success/error/cancelled，含结果摘要）+ 子代理进度打归属后转发；协调器收尾时 `finalize_missing_cards` 给「依赖失败被跳过 / 取消后未调度」的子任务补终态（否则卡片永远停在「等待中」） |
| `DirectAnswerExecutor._execute_tool_calls` | 直接回答路径的工具 `running` → `success`/`error` |
| `DirectAnswerExecutor.stream` | 直答路径的 `memory` 叙述（`_memory_progress_sse`，有召回才发） |

**SSE 与落库**：

- `SingleAgentExecutor._thought_to_realtime_sse` 显式放行 `AGENT_PROGRESS`（该事件的 `thought`/`observation`/`tool` 可能全为空，若走「空事件过滤」会被静默丢弃）；App/OpenAPI/WebApp 三条链路的 `model_dump(include=...)` 白名单已含 `tool_input`，自动透传。
- 落库白名单两处新增 `AGENT_PROGRESS`：`ConversationService.save_agent_thoughts`、`PublicAgentA2AService._save_public_agent_thoughts`（不落库则刷新后用户面进度整段丢失）。
- 多智能体路径：子代理原始事件（含 `agent_message` 正文）**不再进入主流**（避免把子任务草稿混进主答案气泡，主答案只由合成结果产出），但**全量进 `collected_thoughts` 落库**供管理端查看。

**前端**（2026-12-17 起为行式工作日志，见 §15.10）：

- 数据装配 `ui/src/shared/views/chat-progress.ts`：`collectProgressEntries` 按 `event_id` 合并同一事件多行 + `buildRunActivity` / `formatRunDuration` 提供头部状态/用时/步数。
- 唯一行投影 `ui/src/shared/views/work-log.ts`：`buildWorkLogRows` 按位置排序并赋 `seq`；连续同名工具合并为 `×N` 行并聚合状态；子代理聚合为 `subagent` 行 + 嵌套子行；无文本 thought 跳过；`turn_id` 优先取载荷、缺省取消息 id。
- 渲染：`ChatWorkLog.vue`（顶部一行状态/用时/步数 + 展开收起、行列表、任务详情抽屉、后台任务轮询）+ `ChatWorkLogRow.vue`（单行摘要/状态点/耗时/chevron，点击展开详情；终端/输出/后台停止继续/澄清登录/磁盘面板保留）。
- 旧卡片栈与模板旁白已删除：`ChatProgressCards.vue`、`ChatNarration.vue`、`ChatReasoningBlock.vue`、`ChatRunActivityCapsule.vue`、`ChatTaskOverview.vue`、`ChatTodoCard.vue`、`ChatAgentCard.vue`、`ChatStepCard.vue`、`ChatTerminalCard.vue`，以及 `chat.narration.*` / `chat.progress.overview.*` 等模板键；回归测试 `work-log.spec.ts` + `ChatWorkLog.spec.ts`。
- `AiMessage.show_technical_details` 默认 **false**（用户面不渲染 CoT/深度轨迹），管理端调试面（`PreviewDebugChat` 的 `adminMode`）显式传 true 保留技术细节。
- 事件名归一：`chat-stream.ts` 的 `resolveThoughtEvent` 在 payload 无 `event` 字段时回填 SSE 事件行的事件名——单/多智能体执行器的 payload 不含 `event`，此前实时流期间按事件类型过滤的渲染（深度轨迹/产物/进度）认不出类型（仅刷新后正常）。
- 旧页面级子任务看板 `SubtaskProgressPanel.vue` 及其状态（`StreamState.subtasks` / `taskPlan`）已删除；`subtask_started/running/completed` 事件仅保留在协议面（`GET /subtasks/<request_id>` 实时状态查询），前端显式识别并忽略，不再落进 `agent_thoughts`。

**去人机感与真实摘要（2026-11-15，浏览器实测驱动）**：

- **工具摘要是"看见发生了什么"的唯一来源**：`_parse_payload` 现在支持 MCP 的 SSE 包装
  （`event: message` + 一条或多条 `data: {...}`）与 jsonrpc 信封（摊平 `result.content[].text`）。
  此前只认以 `{` 开头的字符串 → 整类远程工具的 payload 恒空、`display.summary` 恒为「」。
- **screen 工具类**（`mcp__*__Screenshot/Snapshot`，按末段判定）：摘要直接对**原始结果文本**
  匹配屏幕尺寸（`Screenshot Original Size` / `Visible Displays`），输出
  「截了一张 2560×1440 的屏幕」；拿不到尺寸时「看了一眼屏幕」。尺寸不依赖 JSON 解析成功
  —— 落库/截断后的包装串解析会失败，但尺寸文本仍在。
- **无摘要的工具行直接显示工具名**：行标题取中文 `tool_label`，不再刷出多个「完成」播报（旧 `toolSuccessNoSummary` 模板键已删除）。
- **远端 MCP 工具名中文化**：`resolve_tool_label` 按 `mcp__<server>__<Tool>` 的**末段小写**查
  `_INTERNAL_TOOL_LABELS`（screenshot→截屏、snapshot→屏幕快照、powershell→本机终端）；
  末段查不到时仍用元数据标签，不把可读名字降级成「工具」。
- **追问不复述**：clarify 问题全文只在 `ChatClarifyCard` / `ChatToolCallCard` 展示一次，工作日志行仅标「待你确认」。
- **过程总览退场**：`ChatTaskOverview` 及其模板总览（「做完了 / 有 N 步没成，我在换办法」）已删除；最新状态由工作日志顶部「状态 · 用时 · 步数」事实行承担。

### 15.8 流末尾持久化 N× 缺陷修复（2026-10-09，前端「卡在回答中」）

**症状**（用户实测）：回答内容已完整显示，但消息底部光标一直闪、输入区仍显示"回答中"、无法发起新提问；切换会话后光标消失但仍卡在回答中（全局 loading 未复位）。等价于 **SSE 流迟迟不关闭**——前端 `handleStream` 只在响应体结束时 resolve，`loading` 也就一直为 true。

**复现与取证**：容器内以真实账号发起带工具的请求，`curl --max-time 300` 到点仍未收到流关闭（退出码 28）；同时 DB 里该消息已落库（`status=normal`、`latency≈40s`）——说明业务流已跑完，卡的是**流末尾的持久化**。

**根因**：`ConversationService.save_agent_thoughts` 的 thought 循环内存在 4 处「按流式 chunk 逐条执行」的 N× 开销。流式回答的每个 token chunk 都是一条 `AGENT_MESSAGE`（长回答数百条），于是：

| # | 缺陷 | 代价（实测） |
| --- | --- | --- |
| 1 | 每条 chunk 触发一次「会话摘要」LLM 调用（`_generate_summary_and_update` 在循环内） | 163 条 chunk ≈ 5 分钟；581 条更长 |
| 2 | 「会话命名」同样在循环内（`conversation.name` 未变时逐条重试，命名失败即 N× 重试） | 同量级 |
| 3 | 每条 chunk 一次 `update(message, ...)`（叠加 `expire_on_commit` 后的重新 SELECT） | 数百次 DB 往返 |
| 4 | 每条 chunk 一次 INSERT，且每条携带**完整 messages JSONB** | 438 条 ≈ 39s |

**修复**：

1. **摘要/命名移出循环**，每轮各执行一次；且仅在**本轮确有回答**（存在 `AGENT_MESSAGE`）时执行——无回答的轮次（纯错误/中断）本就没有可摘要内容，不再白调 LLM。
2. **message 统计统一更新一次**：循环内只记录最后一条 `AGENT_MESSAGE`，循环外一次 `update`（取末条统计字段 + 整轮 `usage_summary`），保留「answer 首写胜出」的兜底回填语义。
3. **落库合并**：新增 `_merge_streaming_message_thoughts`，把同一 `id` 的流式 `AGENT_MESSAGE` 分块合并为一条（answer/thought 拼接、messages JSONB 取末条、统计取末条），非 `AGENT_MESSAGE` 事件与无 id 事件原样保留、顺序不变。与前端实时流 `upsertThought`（按 `id + event` 合并）语义一致，历史回放因此与实时一致：**每轮 LLM 输出 = 一条「回复」步骤**。
4. **计费/耗时口径不变**：`summarize_agent_thoughts` 与 `message.latency` 仍用**原始事件列表**计算，落库合并不影响计费。

**实测结果**（同一账号、同类带工具请求，容器内计时）：

| 指标 | 修复前 | 修复后 |
| --- | --- | --- |
| `agent_end` → 流关闭（持久化尾巴） | 39.6s（更早版本 300s 仍未关闭） | **0.24s** |

**回归测试**：`test_conversation_service_state_machine.py` 的参考模型按新契约重写（摘要/命名各 0~1 次、message 统计一次），事件池补入 `AGENT_PROGRESS`；新增合并单测 `test_should_merge_streaming_message_chunks_into_single_row`（同 id 三块 → 1 行、answer 拼接、统计取末条、其他事件不动）；新增落库用例 `test_should_persist_agent_progress_thoughts`。

### 15.9 切换/新建会话不再被上一轮阻塞（前端轮次隔离，2026-10-09）

**症状**：上一轮未结束时，用户点「新建会话」再提问，仍被提示「上一次提问还未结束，请稍等」；切换会话后旧轮次的 SSE 事件还会继续写入新会话的界面。

**根因（前端两处）**：

1. `assistantAgentChatLoading` 是**全局单值**——只要有一轮在跑，全站 `handleSubmit` 都被拦（与"哪个会话"无关）。
2. 流式回调只取 `messages.value[0]`（当前会话的首条消息）写入，**没有轮次/会话归属判定**；用户切走会话后，旧轮次的事件会污染新会话的消息。

**修复**：

- 新增**轮次标识**：每次发起（文本或语音）分配 `activeStreamRequestId`，并记录该轮所属会话 `activeStreamConversationId`；回调与收尾都据此判定「本轮是否仍属于当前展示的会话」，被放弃展示的轮次不再写 UI（后端仍照常执行并落库，切回旧会话时从历史恢复）。首轮由服务端创建会话后同步会话归属，保证**同一会话内仍禁止并发**。
- 判定收敛为单一权威纯函数 `shouldBlockSubmit`（`ui/src/user/views/pages/home-stream-round.ts`）：`isChatLoading && activeRequestId !== 0 && activeConversationId === selectedConversationId`。`handleSubmit` 与「允许读取记忆后自动重发上一问」共用它。
- 切换会话：`abandonActiveStream()`（放弃展示，**不停止**后端任务）；新建/清空会话：既有 `handleStop()` + 放弃展示 + 提示 `home.messages.previousRoundStoppedForNewConversation`（中英同步）。
- `useAssistantAgentChat` 的 `loading` 由布尔改为**并发计数**（`activeRequestCount > 0`），避免旧轮次结束把新轮次的 loading 提前清掉。
- 语音轮次同样纳入该机制（`voiceStreamRequestId`），语音进行中切换会话不再污染界面。

**回归测试**：`ui/src/user/views/pages/__tests__/home-stream-round.spec.ts` 覆盖 5 个场景（无轮次 / 同会话拦截 / 切到别的会话放行 / 新建会话放行 / 已放弃轮次放行）。

### 15.9.1 显式新建会话（2026-11-04）

**症状**：点「新建会话」后 UI 已清空，但发送的新消息仍写入上一个会话（后端 `_get_or_create_assistant_agent_conversation` 在 `conversation_id` 为空时会复用 `account.assistant_agent_conversation_id`）。

**契约**：`POST /assistant-agent/chat`（及 background / task payload）支持 `new_conversation: true`。后端 `AssistantAgentService.chat` 收到后调用 `_resolve_assistant_agent_conversation(..., force_new=True)`，忽略账号当前指针并创建新会话、更新指针；`resume=true` 时强制关闭该标志，保证断点续跑仍用原会话。前端 `HomeView` 在 URL 无 `conversation_id` 或带 `new_conversation` 查询参数时发送该标志；移动端 `!conversationId` 时同样发送。

**回归**：`test_assistant_agent_service.py::test_get_or_create_assistant_agent_conversation_force_new_ignores_pointer`。

### 15.9.2 工作流调试入口（2026-12-04 已随编辑器下线）

调试曾有两个入口（用户端 `POST /workflows/<id>/debug` 校验归属、管理端
`POST /admin/workflows/<id>/debug` 不校验归属）。2026-12-04 工作流收缩为
**组件层**后，图编辑器与调试台整体下线，两条路由均已删除；图的正确性现在由
**发布时的 `WorkflowConfig` 全量校验**（唯一 start/end、可达、无环、引用前置）
把关，不再依赖「先调试」标记（`workflow.is_debug_passed` 列已清理），
也不再写入调试结果表（`workflow_result` 已 drop）。

### 15.9.3 管理端工作流板块合并（2026-11-27）

原来「工作流编排」与「工作流组件」是管理端两个独立菜单/页面，同一个工作流对象在两处分别管理，读起来割裂。现合并为**单一入口 `/admin/workflows`（菜单「工作流编排」）**，页内用两个视图切换：

| 视图 | 内容 | 深链 |
| --- | --- | --- |
| 组件目录（默认） | 工作流组件的创建/导入/批量上下架/导出/删除；卡片内部（`AdminWorkflowCard` 的 `#meta` 插槽）展示组件指标：近 30 天调用次数、成功率、最近一次调用时间、待审批版本数。**图编辑器已下线**（2026-12-04），不再有编辑/预览入口 | `/admin/workflows` |
| 调用与审批 | `AdminWorkflowComponentsPanel`：组件契约（输入/输出/错误码）+ 质量信息（近 30 天每日趋势、版本使用分布、失败构成、版本历史、待审版本契约 diff）+ 待审批版本的通过/驳回 | `/admin/workflows?view=components` |

- 旧路径 `/admin/workflow-components` 保留为**路由重定向**（→ `/admin/workflows?view=components`），原 `WorkflowComponentsView.vue` 与 `admin-workflow-components` 路由名已删除，管理端菜单只剩一项。
- 组件库视图数据来自 `GET /admin/workflows/components`，编排卡片的组件指标复用同一份 catalog（按 `workflow.id` 关联），不新增后端接口。响应字段 `last_called_at` 取**全历史**最近一次调用（naive UTC ISO，不受 `days` 窗口限制；从未调用为 `null`），前端以相对时间展示（`common.relativeTime.*`），悬停显示绝对时间。
- **组件库独占信息**（编排页不展示，回答「对外是否稳定、新版本能不能放行」）：
  - `daily_calls / daily_success` + 顶层 `trend_dates`：近 N 天每日调用/成功数，空日补 0；前端渲染为迷你柱状图，有失败的日期高亮，悬停显示当日失败数。
  - `version_stats`：近 N 天按版本的调用量与成功率（版本号升序）。
  - `error_stats`：近 N 天失败构成（`error_code × count`，降序前 5）。
  - `versions`：版本历史（全历史最近 8 个，含 `review_status` 与 `is_current_published`），卡片以 vN 胶囊展示「当前 / 待审 / 已驳回」。
  - `pending_versions[].contract_diff`：待审版本相对**当前线上 graph** 的契约字段增删（`added_inputs / removed_inputs / added_outputs / removed_outputs`，由 `diff_component_contract` 派生）。
- **未实现（愿景设计）**：调用方分布（App / 小钰 / 子流程）暂不可得——`workflow_component_call` 的 `app_id` 列没有写入点，也没有调用来源标记；要做准确分布需在工具装配链路注入调用方并在写入点落库，另行排期。
- 审批动作走既有版本审批接口（`POST /admin/workflows/<id>/versions/<version_id>/approve|reject`），审批后同时刷新组件库与编排列表；通过审批会切换线上图并把工作流置为 `published`，驳回则线上图不变。

**2026-12-04 收缩为组件层**：`workflow_run` 0 条、`wf_` 工具调用 0 次、`workflow_component_call` 仅 5 次且集中在 7 分钟内打同一条演示工作流，而引擎 + 编辑器前后端约 8.4k 行。据此下线了「工作流应用」（`app.app_type='workflow'`）、用户端 `/workflows*` 全部 API、图编辑器（`AdminWorkflowDetailView` + `shared/workflow-editor`）与执行回放（`WorkflowRunService`、`workflow_run`/`workflow_node_execution` 表）。**保留**：`Workflow`/`WorkflowVersion`/`WorkflowComponentCall` 三表、`WorkflowService` 的管理端创建/导入导出/发布/版本审批/回滚/图校验、`app_config_service.get_langchain_tools_by_workflow_ids` 的 `wf_*` 工具装配、`core/workflow/templates/{video_studio,reference_study}` 模板播种与 `scripts/create_video_workflows.py`。迁移 `f1a2b3c4d5e8`。若 30 天后 `wf_*` 仍为零调用，再评估连引擎一并删除。


### 15.10 对话 UI 对齐 ZCode：统一交互与组件抽象（2026-10-09）

**目标**：把 ZCode 的对话交互逻辑与视觉层次复刻进**所有**对话入口（`HomeView` / `PreviewDebugChat` / `MyAppChatPanel` / `PublicPreviewDebugChat` / `IndexView` / `AdminAppPromptCompareView`），并抽象为统一可复用组件——入口零改动，改造共用组件即全站统一。

**组件层**（`ui/src/shared/components/chat/`）：

| 组件 | 职责 |
| --- | --- |
| `ChatCollapsibleCard.vue` | 折叠卡基座：保留给交互型卡（工具动作卡/磁盘作业卡等）；普通进度行不再用卡片 |
| `ChatToolCallCard.vue` | 工具交互卡：澄清 / 平台登录 / 确认等 `user_action` 特例；`technical`（管理端）时展开区显示参数/原始结果 |
| `ChatDiskToolCard.vue` | 磁盘作业面板卡（清理 / 搬迁 / 整理交互特例） |
| `ChatWorkLog.vue` | 用户面工作日志装配器：顶部事实行（状态/用时/步数）+ 展开收起 + 行列表 + 任务详情抽屉 + 后台任务轮询 |
| `ChatWorkLogRow.vue` | 单行日志渲染器：思考 / 回忆 / 步骤 / 工具 / 子任务单行摘要 + 详情展开；子代理嵌套子行；终端输出与后台停止/继续 |
| `ChatTurnNavigator.vue` | 轮次导航（ZCode turn navigator 同款）：左侧竖排短横线，悬停按距离逐级展开、右侧浮出该轮问答预览，点击跳到对应轮次；宽度 <880px 由宿主隐藏 |

**交互与视觉对齐点**：

- 助手回复**无气泡**直出 markdown（`AiMessage` 去玻璃拟态）；用户消息为中性 token 气泡（`HumanMessage` 去硬编码粉色 rgba/渐变/blur）。
- 工作过程为**行式工作日志**（2026-12-17 起）：默认一行状态 + 按时间交错的单行条目（思考/回忆/步骤/工具/子任务），点击某行展开详情；运行中细节默认展开、终态默认收起；交互型特例（澄清/登录/磁盘面板）保留折叠卡。
- 输入区改为 ZCode 布局（`ChatComposer`）：容器内自上而下 = 附件预览 → 文本域 → 工具行（左：上传/语音/清空；右：发送）；**流式中发送按钮变停止**（`streaming` prop + `@stop` 事件），各入口的页面级「停止响应」按钮块随之移除。
- **「我的应用」面板补齐停止能力（2026-10-09）**：此前 `/my/apps` 只有 chat 没有 stop，面板流式中只能禁用发送。
  - **实测结论**：应用调试侧的 `/apps/<app_id>/conversations/tasks/<task_id>/stop` 对普通用户返回 **403「该接口仅管理员可用」**（`app/http/support.py` 的 `_is_user_api_blocked` 把 `/apps/*` 用户端路径判为管理员专用），因此「我的应用」必须有自己的停止入口，不能复用调试侧路由。
  - **新增** `POST /my/apps/<app_id>/chat/<task_id>/stop`：路由层 `MyAppService.get_user_app` 使用权校验（与 chat 同一道）+ `AppDebugService.stop_debug_chat(skip_owner_check=True)`（与 `debug_chat` 的同名参数对称，停止标志按 `InvokeFrom.DEBUGGER` + 当前用户 id 落 Redis）。
  - 面板同时补齐：建议追问（并修复 `ChatMessageTimeline` 未向上转发 `selectSuggestedQuestion` 导致点击无反应——中间层丢事件）、图片输入、语音输入。
  - 实测：容器内以真实账号 JWT 调用新接口 → `200 {"code":"success"}`；旧接口 → `403`。
- 助手消息底部元信息（耗时/算力）常显（小字 muted），不再随技术细节开关隐藏。
- 颜色/圆角/动效一律走 `--aicss-*` token（历史硬编码玻璃样式在 `HomeView` / `PreviewDebugChat` 的覆盖块一并清除）。
- **语音入口收敛（2026-11-04）**：`ChatComposer` 的语音图标改为二选一菜单（`voiceModes=['interactive','transcribe']`）——「互动式对话」把输入区整体替换为内嵌的实时语音对话面板（`RealtimeVoiceDock`：状态/暂停、用户识别文字气泡、助手流式正文、波形），不再渲染右侧独立语音卡片；「语音转文字」保持原有录音转写填入输入框。未传 `voiceModes` 的对话入口保持单按钮行为（默认仅转写）。
- **人味优化（2026-11-03）**：叙述层不再输出空文本模板句（「我先理一下…」「我先用 X 处理一下」「我已经想清楚了」全部删除）；异步摘要以「进展」行直接呈现（不加「我想了一下：」前缀）；工具卡标题只显示工具名，状态交给卡片状态点，不再每张卡重复「已完成 / 我正在用…」；任务总览去掉「正在用 N 个工具 / N 个帮手」计数，只保留「还在弄，稍等 / 进度 x/y」「做完了 / 有 N 步没成，我在换办法」。正文格式规范 `assistant_agent_markdown_preset` 松绑：默认口语化自然段，信息确实多时才用列表/表格，简单结果、闲聊、确认类回复不再上标题/表格/emoji。小钰人格（女性、调皮、幽默、正能量；说话方式与边界）在 admin 系统知识库「身份认知 → 系统身份认知准则」维护（`api/scripts/seed_identity_persona.py` 可幂等初始化），经 `_get_system_knowledge_context` 注入首页助手 system prompt。
- **会话轮次导航（2026-11-03）**：首页历史会话原来的右侧圆点记录点，改为左侧 `ChatTurnNavigator`（ZCode turn navigator 同款）——静默态为等长短横线（当前轮次更亮），悬停/聚焦时以指针项为中心按距离逐级展开（2.6 / 1.7 / 1.25 / 1 倍宽，透明度 1 / 0.86 / 0.72 / 0.58），150ms ease-out；右侧浮层展示该轮用户问题（2 行）与助手回答（3 行）。显隐由 `HomeView` 用 ResizeObserver 观察对话区宽度控制（<1580px 隐藏，工作台开合即时响应），不使用 `container-type`，避免 layout containment 改变 fixed 按钮的包含块。导航贴**主内容卡片左缘**（列表内距 36px），不跟随居中内容列偏移。
- **布局比例对齐 ZCode 截图（2026-11-03）**：1920 宽屏下参考比例 ≈ 左栏 244 / 中间卡片 916 / 右栏 760。工作台默认宽度按视口 40% 取 480–760px（1920 → 760px，替代旧的固定 520px；未手动拖拽时随窗口缩放，双击重置并清持久化）；中间对话内容列上限为 `max-w-[1530px]`（在 760 基础上加宽约一倍）——工作台展开时被中间卡片自适应压缩，关闭时居中留白；输入区（`ChatComposer` / 语音面板）与内容列同宽（1530px），窄屏统一 `w-full` 收缩。导航需要内容卡片预留约 79px（内距 36 + 展开后条宽约 55，落在内容列 padding 内不压正文），因此卡片 <1580px 时隐藏。

**被取代的实现（已删除）**：`TaskProgressTimeline.vue`（旧渲染）、旧卡片栈组件（`ChatProgressCards` / `ChatNarration` / `ChatReasoningBlock` / `ChatRunActivityCapsule` / `ChatTaskOverview` / `ChatTodoCard` / `ChatAgentCard` / `ChatStepCard` / `ChatTerminalCard`，2026-12-17 改行式日志时删除）、`AiMessage` 的 `.glass-message-bubble` / `.aicss-message-bubble` 气泡实现、各入口的 `.glass-message-bubble` 样式覆盖块、未使用的 `stop*ChatLoading` 变量。

**回归测试**：`chat-progress.spec.ts`（合并/停止终态）、`chat-progress-activity.spec.ts`（运行活动汇总/时长）、`work-log.spec.ts`（行投影/连续工具合并/失败聚合/子代理嵌套/停止/空思考跳过）、`ChatWorkLog.spec.ts`（行式日志渲染/展开/后台轮询/无旧卡片栈）、`ChatComposer.spec.ts`（停止按钮 2 例）、`ChatTurnNavigator.spec.ts`（显隐/点击跳转/磁吸展开/离开复位/预览内容 6 例）、`AiMessage` / `HumanMessage` spec 按新契约更新。

### 15.11 沙箱/高风险工具审批链路复通（2026-10-09 实测修复）

**用户现象**：让小钰做多智能体任务时，沙箱（`execute_code`）无法回显；Agent 提示"沙箱被安全策略拦截"，**审批卡片也没有弹出**，机制形同不可用。

**端到端实测（容器内真实账号 + 自动确认）暴露三层根因，均已修复**：

| # | 根因 | 证据 | 修复 |
| --- | --- | --- | --- |
| 1 | **迁移未落库**：迁移图 62 节点环（见 §15.8 与迁移守卫）→ `tool_confirmation` 缺 `conversation_id/message_id/expires_at` → `_create_tool_confirmation` 插入报 `UndefinedColumn` → 走「确认机制不可用，已阻止执行」兜底 | 容器日志 `psycopg2.errors.UndefinedColumn ... does not exist` @ `function_call_agent._create_tool_confirmation` | 迁移改唯一 id 并落库（`e1f2a3b4c5d6 -> b7e3f1a9c4d2`，§15.8 已记录） |
| 2 | **多智能体路径丢弃审批事件**：为去技术噪音只放行 `agent_progress`，子代理的 `tool_confirmation_required` 被静默过滤 → 即使审批创建成功也不弹卡 | 代码路径 `_SubtaskTaskExecutor._event_emitter_with_activity` | 新增 `is_user_interactive_thought`（`user_progress.py`，单一权威）：审批/记忆确认事件在多智能体路径**必须外发**（回归测试 `test_confirmation_required_from_subtask_is_forwarded`） |
| 3 | **确认接口 500**：`confirm()` 走 `BaseService.auto_commit`，退出时归还 scoped session；在 `to_thread` 里查询、回到事件循环再 `dump()` → ORM 对象 detached → 属性访问抛错（**业务已写入 confirmed 但响应 500**） | 实测 `POST /tool-confirmations/<id>/confirm` → 500 + traceback（`attributes.py __get__`） | 新增 `_dump_confirmation_in_thread`（`knowledge_mcp_routes.py`）：**查询与序列化留在同一线程**，5 个审批路由（list/get/create/confirm/cancel）统一改用它 |

**顺带修复的体验缺陷**（同一轮实测发现）：

- **拒绝后不再重复等 600s**：模型被拒会重试同一工具，每次重新创建审批并等待授权——实测把一轮拖到 **1256s（21 分钟）**。现 `AgentState.denied_tools` 记录本轮已取消/超时的工具，重试时直接跳过并回灌「本轮已被取消，请换方案或告知用户」（回归测试 `test_function_call_agent_should_not_reask_denied_tool`）。
- **审批记录补齐来源上下文**：`_create_tool_confirmation` 现在写入 `conversation_id`（走 `_resolve_tool_session_context`）与 `message_id`（`task_id`）——此前两列恒空，审批中心/深链无法关联会话与消息。
- **轮询退避 + 归还 session**：审批等待的轮询前 30s 保持 1s（用户通常立刻点确认），之后退避到最多 5s（600s 窗口的 DB 查询从 600 次降到约 150 次）；并用 `app_session_scope()` 保证线程退出归还 session（仓库既有约定：不归还会让连接停在 idle in transaction 直至池耗尽）。
- **ASGI 线程池显式放大**：`asgi_app` 启动钩子把默认 executor 设为 24（默认 `min(32, cpu+4)` 在本机 8 核仅 12）；SSE 长任务单帧会长时间占用一个 `to_thread` 线程（审批等待/深链路/沙箱），放大后普通请求不再被长任务饿死；24 < DB 连接池 30，避免「线程数超过连接数」的必然等待。

**实测结果（修复后，容器内真实链路）**：审批事件到达前端 → 自动确认 **HTTP 200 / 1.1s**（修复前 500 或 30s+）→ 工具执行 → 流 **25.5s 正常结束**；审批记录 `conversation_id/message_id` 均非空。

**同批前端修复**：助手消息底部的耗时与算力**只在任务完成后回显一次**（流式期间不显示）——此前耗时随每个事件更新，观感像"从任务开始就跳秒"，用户在长任务里无法判断还要等多久（见 §15.10）。

### 15.12 短信审批通道（腾讯云，2026-10-14 新增）

> **当前状态（2026-10-14）：已就绪、未启用（挂起待评估）**——「**未配置即停机**」：`SmsService.is_notification_ready`（provider + 通知模板配置）为**唯一启用判据**，未就绪时下行通知静默跳过、上行回调 403/不处理、审批页开关不显示（端到端实测三层静默）；配置好通道并报备模板后**自动启用，零代码改动**。启用前置见文末「上线前置」。

**定位 = 决策与反馈通道**（不是"又一条推送"，也不是短信聊天）：审批创建时除 WS 与系统推送外，向已绑定手机号发送**模板化短信**（含短码），用户可直接回复 **`Y{短码}` / `N{短码}`** 决议，或回复自由文本作为「意见/指示」注入助手会话——对未安装 App 的用户，这是唯一低门槛的触达与输入面。

**下行（出站）**：

- 接入点：`notify_confirmation_required`（WS / 系统推送之外的第三通道）；`SmsNotifyService.notify_confirmation` 四重门控——通道配置（`sms_config.provider` + `notification_template_code`）× 用户开关（`account.sms_notify_enabled`，**默认开**）× 手机号已验证 × 24 小时频控（`tool_confirmation.sms_notified_at` 计数，上限 5 条）——任一不满足即跳过（best-effort，失败只记录，发送成功才写频控锚点）；
- **双模板策略（与频控现实对齐，2026-10-14 修订）**：**恰 1 条待决 → 单条模板**（含「回复 Y 同意 / N 拒绝」引导，回复零歧义、可快捷决议）；**≥2 条待决 → 聚合模板**（「你有 {1} 项操作待确认，请打开 App 处理」，**不引导快捷回复**——多条并存时回复语义不明）；聚合模板未配置时不降级用单条模板（变量错配），直接跳过；
- 模板需向运营商报备；「回复 Y/N」交互引导文案属审核灰区，**须先试审**（被拒退化为纯提醒，上行能力不受影响）。

**上行（入站）**：`POST /sms/tx-callback/<callback_secret>`（腾讯云「回复回调配置」，每腾讯云账号仅 1 个 URL；路径密钥由 admin 短信配置自动生成、常数时间比较）→ `SmsReplyService.handle_inbound`：

1. **零歧义决议（防呆在系统侧，用户不需要输短码）**：`Y/N/同意/拒绝/好/1/2`… 单独出现 → 按手机号反查账号 → **恰好一条 pending → 执行；多条或零条 → 不处理**（保持 pending，等待用户在 App 处理）——短信侧**绝不猜「批哪条」**，聚合提醒也不引导回复，手快回错/回复不明**没有任何副作用**；命中后复用 `ToolConfirmationService.confirm/cancel`（幂等）；
2. **意见注入（半双工）**：像用户意见/指示的文本（含中文 ≥3 字 / 多词 ≥6 字符 / ≥12 字符）→ 作为「来自短信的意见/指示」注入助手会话（`InvokeFrom.SMS`，后台守护线程，仿 `ApprovalResumeService._dispatch`；会话来源按 chat 的归一策略标记）；
3. **防呆忽略**：既非决议词、也不像意见的内容（单字符/短乱码，如 "B"）→ **静默忽略、不注入会话**，等待用户正确回复。

**配置与安全**：`sms_config`（admin 短信配置页扩展）新增 `notification_template_code` 与 `callback_secret`；`access_key/access_secret` 对齐 push_config——**落库 Fernet、admin 读取固定哨兵掩码（回传不覆盖）、历史明文兼容读取**；腾讯云必填 `SmsSdkAppId`（此前构建器恒空、模板参数写死单 `{code}`，均已修复为多变量）。推送通道同时收敛为 `_PUSH_PROVIDERS` 注册表（单一权威，哨兵测试防漂移）。

**注册强制手机号**：功能开关 `AUTH_REQUIRE_PHONE_AT_REGISTER`（admin 功能开关页；**默认关**——保持开发测试通道现状，生产开启）。开启时 `direct` / 邮箱码两条注册通道经**单一入口** `AccountService.ensure_registration_phone_requirement` 强制「有效手机号 + 注册验证码（`PHONE_REGISTER_SCENE`）+ 未被占用」，建号即写 `phone_verified_at`；组合校验要求先启用 `AUTH_PHONE_ENABLED`。

**用户开关**：审批中心页头「短信通知」开关（**默认开启、可关闭**；手机 APP 审批页将来复用同一接口 `POST /account/sms-notify`）。

**上线前置（代码之外）**：① 腾讯云短信开通（企业实名）+ 签名/通知模板报备（**先提交"回复 Y/N"文案试审**；被拒则退化为"请到 App 处理"模板，上行能力不受影响）；② 控制台配置回复回调 URL（`https://<域名>/api/sms/tx-callback/<secret>`，须公网可达）；③ admin 填凭证与模板 ID 并打开开关；④ 存量手机号覆盖率低（当前 92 账号仅 1 个绑定手机号），需配合绑定引导；⑤ 前端注册表单补手机号+验证码字段（后端已就绪）。

**频控真实口径（2026-10-14 深度核实：官方文档 + 错误码锁定）**：「同一手机号 + 自然日」是**总量上限，不区分内容/模板/业务线**（默认 2 条；2024-05-22 前创建的应用默认 10 条；`PhoneNumberDailyLimit` 与「同内容」是两个独立错误码，英文原文 “Per-number daily SMS cap exceeded”）——**"2 条/天"不是"同内容"限定，验证码也不豁免**（频控是应用级统一配置，应用无“服务类型”分档）。运营商侧「非营销 10 条/天」（腾讯云文档明示；“同一发送方”限定未证实）。**可用手段**：① 企业认证后**控制台自助调高阈值**（唯一官方明示路径；个人封顶 10 条/天，企业上限未公开，需控制台实测/咨询）；② **频控白名单 ≤300 个号码**完全豁免平台侧（不解除运营商侧）；③ 聚合降频（本设计已内置）；④ **APP 推送承担“逐条不漏”**（无频控，短信只做兜底提醒）。对照：阿里云按「签名 + 模板 Code + 号码」分桶（通知 50 条/天/桶），多业务线天然隔离——若未来跨业务线高频通知可评估。**验证码通道不得发业务通知**（违规 = 账号冻结 + 保证金扣罚）。**74 号令全文未取得**（仅确认名称/令号/2026-05-01 施行），2015 版「商业性短信息需同意 + 退订」沿用；事务性通知是否需退订**未证实**，勿据此过度设计。**阿里云国内短信无上行 API**（选型腾讯云的决定性理由；腾讯云回复回调每账号限 1 个 URL）。自由文本下行在模板报备制下无合规落点（半双工：用户可自由说，系统只能模板化说）。
