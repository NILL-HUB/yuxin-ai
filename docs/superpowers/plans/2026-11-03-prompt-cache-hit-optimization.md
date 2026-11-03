# 模型缓存命中率优化实施方案

> 状态：**P0–L2 已落地（2026-11-03）**，L3 模型亲和与 L4/L5 待排期
> 目标：在现有「指挥官调度 + 多 Agent 独立配模 + 工具循环」架构下，把 provider 侧的 prompt/context 缓存命中率从「不可观测、不可保证」提升到「可度量、有下界、可回归」。

## 落地记录（2026-11-03）

| 阶段 | 落地内容 | 代码入口 |
|---|---|---|
| P0 度量 | 缓存命中解析统一四种 provider 形状（LangChain `input_token_details.cache_read` / OpenAI `cached_tokens` / DeepSeek `prompt_cache_hit_tokens` / Anthropic `cache_read_input_tokens`）；DirectAnswer 删除重复解析 | `internal/core/agent/usage_utils.py` |
| P0 度量 | 前缀指纹（system + tools 哈希），随 `AgentThought.prefix_fingerprint` 落库 | `internal/core/agent/prefix_fingerprint.py`、`function_call_agent._llm_node` |
| P0 报表 | 毛利看板新增整体/按档位/按模型的缓存命中率 | `billing_reconciliation_service.margin_summary`、`BillingReconciliationView.vue` |
| L1 稳定前缀 | 记忆与当前时间从 system 移到当前 user message；system 只保留每轮不变内容 | `internal/core/agent/turn_context.py`、`function_call_agent._long_term_memory_recall_node`、`direct_answer_executor` |
| L1 稳定前缀 | 工具数组按 `runtime_name` 稳定排序；工具目录去 query 动态块（已挂载标记 / 近失）并按域+名称固定排序 | `runtime_tool_mount_service.mount_tools`、`assistant_agent_service._render_tool_catalog` |
| L2 历史 | 历史从固定 20 条滑动窗口改为 append-only（分段边界后全部取，预算统一裁剪） | `token_buffer_memory.extract_recent*`、`ContextOrchestrator.build_turn` |
| R1 技能注入 | prompt-only 技能正文不再插 SystemMessage，改为拼到当前用户消息（避免整段 history 位移） | `function_call_agent._inject_pending_skill_prompts` |
| R2 MCP 快照 | 只在 `warming/failed/unsupported/empty` 时输出；`ready/stale` 不再写入 system | `app_runtime_service.build_mcp_snapshot_prompt_appendix` |
| R4 ReACT 用量 | ReACT 路径优先读取真实 usage（含缓存命中），提取不到才回退 tiktoken；`AgentThought.cached_token_count` 补齐 | `react_agent._llm_node` |
| R5 L4 断点 | Anthropic 协议自动给 system 加 `cache_control: ephemeral`；OpenAI/DeepSeek 自动缓存不受影响 | `internal/core/agent/prompt_cache.py`、`function_call_agent._long_term_memory_recall_node` |
| R6 L5 审计 | 见 §9.2：同一 Agent/同一用户的前缀稳定；跨用户共享受工具权限差异限制 | 本文档 §9.2 |
| L3 子任务绑定 | 选模顺序改为「硬能力 → Agent 显式绑定 → LLM hint → 档位」；同一 Agent 的子任务稳定走同一模型 | `MultiAgentExecutor._resolve_llm_for_item` |
| L3 fallback 止损 | 跨模型故障转移后，把原模型标记为 60s 进程内冷却；初始选模与候选链跳过冷却模型，避免每轮先撞坏模型 | `language_model_service._mark_model_failure_cooldown` / `_is_model_in_cooldown` |
| 未落地 | **会话级模型钉住：按 §7.0 评估结论不做**（配置不变时解析本就确定，收益≈0，且会引入「管理员改绑定不生效」的困惑）；R3 视频导演规范保持按需追加（低频例外） | 见 §7.0、§9.2 |

**验证**：`test_usage_utils.py`、`test_prefix_fingerprint.py`、`test_prompt_cache.py`、`test_turn_context.py`、`test_function_call_and_react_agent.py`、`test_direct_answer_executor.py`、`test_runtime_tool_mount_service.py`、`test_tool_awareness_and_on_demand.py`、`test_token_buffer_memory.py`、`test_billing_reconciliation_service.py`、`test_app_runtime_service.py` 全绿；前端 `BillingReconciliationView.spec.ts` 与 i18n parity 全绿。

---

---

## 0. 先校正一个前提（避免做错方向）

「不同 Agent 使用不同模型」**本身不会降低缓存命中率**。provider 的缓存按 `模型 × 前缀` 命中：

- Agent A 用模型 X、Agent B 用模型 Y：A 的前缀在 X 上稳定、B 的前缀在 Y 上稳定，两者都能命中；
- 真正让缓存归零的只有两件事：
  1. **同一个上下文被发给了不同模型**（会话中途换模、工具循环里 fallback 换模）；
  2. **同一个模型下，前缀被改写**（动态内容插入前中段、工具数组重排、历史滑动窗口）。

因此本方案的重心不是「强行让所有 Agent 共用一个模型」（那是拿质量换缓存，收益也有限），而是：

1. **让前缀稳定**（收益最大、与调度策略解耦）；
2. **让「谁会改变模型」变成确定性规则**（消除高频漂移源，而非禁止管理端重绑定）；
3. **先建立度量**（否则无法证明优化有效，也无法回归）。

---

## 1. 现状实测（代码事实，非推测）

### 1.1 模型解析：高频漂移源

| 位置 | 现状 | 影响 |
|---|---|---|
| `assistant_agent_service.py:3073-3096` | 每轮 `chat()` 都重新解析主模型 | 跨轮可能换模 |
| `multi_agent_executor.py:669-714` | 子任务选模顺序：`model_id_hint` → `required_model_capabilities` → `identity.model_id` → `model_tier` → `host.llm` | 指挥官 LLM 的 `hint` 优先于人工绑定，同一 Agent 每次规划可能落到不同模型 |
| `runtime_model_pool_service.py:226-270` | 档位内按 `priority → 成本 → 创建时间` 选模 | 管理员调优先级/价格后，下一次解析即换模 |
| `language_model_service.py:768-781` | fallback 成功后的 `_promote_model` 只存在于代理实例生命周期 | 跨请求丢失，下一轮回到原模型 → 反复抖动，每次抖动都让缓存归零 |
| `conductor_service.py:286-315` | 资源清单按 `updated_at desc` 排序、模型池摘要取 top 12 | 清单文本每次可能变化，破坏 conductor 自身前缀 |

**结论**：会换模型的分支几乎都是「每轮重新计算」或「LLM 概率性输出」，而不是「管理员显式改绑定」。

### 1.2 Prompt 前缀：哪些块在破坏缓存

主链路组装顺序（`function_call_agent.py:229-260`）：

```
SystemMessage =
  [身份模板规则 1-7]                      ← 静态，跨用户一致
  <预设提示>{preset_prompt}</预设提示>      ← 中段，首页助手内含「按 query 生成的全量工具目录」
  <长期记忆>{long_term_memory}</长期记忆>    ← 按 query 召回旧段摘要，每轮可能不同
  <用户长期记忆>{user_memory}</用户长期记忆>  ← 每 query 召回，每轮不同
  [黑盒约束]                               ← 静态
  [当前时间]                               ← 每次调用都变
+ history（最近 N 条，滑动窗口）             ← 达到上限后每轮从头部丢消息
+ 当前用户消息
```

具体破坏点（按影响排序）：

| 破坏点 | 位置 | 为什么致命 |
|---|---|---|
| 工具目录按 query 生成 | `assistant_agent_service.py:1503-1505, 1598-1810` | 位于 system 中段，一旦变化，其后所有内容（记忆、时间、history）全部无法命中 |
| 用户记忆 / 长期记忆每轮变 | `function_call_agent.py:215-243` | 位于 system 中后段，使 history 整段落在变化前缀之后 |
| 当前时间在 system 末尾 | `function_call_agent.py:240-242` | 时间每轮变 → system 与 history 之间出现断点，history 全部无法命中 |
| 工具数组按 query 选并重排 | `runtime_tool_mount_service.py:20-26` | `selected_tools` 在前、`prebound_tools` 在后、截断 20，顺序与内容随 query 变 |
| history 滑动窗口 | `token_buffer_memory.py:44-69` | 达到上限后每轮从头部丢 2 条，前缀逐轮后移，**每一轮都 miss** |
| prompt-only 技能作为额外 SystemMessage 插入 | `function_call_agent.py:3684-3735` | 插入在 system 之后、history 之前，整段 history 位移；下一轮又消失 |
| 系统知识库全量注入 | `assistant_agent_service.py:1500-1502` | 半静态，位于工具目录之前，管理员编辑后从该点起全部失效 |
| MCP 快照状态写入 system | `app_runtime_service.py:204-245` | 含 status/last_error，可能每请求变化 |

### 1.3 度量：目前基本没有

- 请求侧**没有任何显式缓存能力**：全仓无 `cache_control`（Anthropic 类必须显式断点，否则 0 命中）。
- 响应侧只解析 `prompt_tokens_details.cached_tokens` 与 DeepSeek 顶层 `prompt_cache_hit_tokens`（`usage_utils.py:228-241`）。
- **流式主链路大概率恒为 0**：LangChain 标准形状是 `usage_metadata.input_token_details.cache_read`，当前不认；单测用的是非标准 shape，所以测试是绿的（`test_usage_utils.py:137-149`）。
- 已有落库字段 `AgentThought.cached_token_count` / `billing.cached_input_tokens`，**不需要加表**，缺的是分母与报表。
- provider 返回的 `prompt_cache_miss_tokens`、Anthropic `cache_creation_input_tokens` 全仓未使用。

---

## 2. 缓存经济学：先优化哪一段

命中率对不同场景的价值差异极大：

| 场景 | 单任务 LLM 调用次数 | input 中前缀占比 | 优化价值 |
|---|---|---|---|
| 单次问答（无工具） | 1-2 | 中 | 低（调用次数少） |
| 长会话多轮追问 | 每轮 1-2 | 高（历史累积） | **高** |
| 单任务工具循环 | 5-30 | **极高**（system + 历史 + 工具结果反复重发） | **最高** |
| 多 Agent 并行子任务 | 每子任务 3-20 | 高（但各子任务前缀不同） | 中高（按子任务内稳定即可） |

**结论**：优先保证「同一次执行内的工具循环」与「同一会话的连续轮次」的前缀稳定。这两类场景占 input token 的大头，且天然满足「同一模型、只追加」的条件。

价格侧以模型池的 `cache_pricing_enabled` / `input_cached_price_per_1k_tokens` 为准；DeepSeek/OpenAI 的缓存输入通常显著低于未命中输入，命中率提升会直接体现在毛利，不需要新增计价逻辑（计价链路已支持）。

---

## 3. 方案总览

```
L0 可观测性        ← 先让命中率可度量、可回归（1-2 天）
L1 稳定前缀布局    ← 把动态块全部后移，system 只保留稳定内容（收益最大）
L2 历史 append-only ← 从「滑动窗口」改为「分段边界锚定 + 只追加」
L3 模型亲和        ← 会话级钉模 + 子任务绑定优先 + fallback 持久化
L4 显式缓存断点    ← Anthropic 类 provider 的 cache_control 注入
L5 跨会话共享前缀  ← 同一 Agent 的 P0-P2 在所有用户间逐字节一致
```

L1/L2 与调度体系无关，是纯 prompt/上下文层改造；L3 才是「调度体系」的改造；L4/L5 是增量红利。

---

## 4. L0：可观测性（先做，否则无法验收）

### 4.1 修复缓存命中量解析（单一权威入口）

改 `api/internal/core/agent/usage_utils.py` 的 `_extract_cached`，按以下顺序解析并统一返回：

1. `usage_metadata.input_token_details.cache_read`（LangChain 标准，Anthropic/OpenAI 流式）
2. `prompt_tokens_details.cached_tokens`（OpenAI 兼容）
3. `prompt_cache_hit_tokens`（DeepSeek）
4. `cache_read_input_tokens`（Anthropic 对象/dict）

同时让 `direct_answer_executor._extract_token_usage_from_dict` 复用同一函数（删除其私有重复实现），避免两套口径。

### 4.2 增加前缀指纹（回归守卫）

在 `_long_term_memory_recall_node` 组装完成后，对 `[system 文本] + [tools schema 的规范化 JSON]` 计算 `sha256` 前 16 位：

- 写入 `AgentThought.prefix_fingerprint`（新增列，允许为空）或先只写结构化日志；
- 同一会话相邻轮次指纹不变 = 前缀稳定；变化时记录 `changed_parts`（工具目录/记忆/时间/历史窗口）。

这是防止未来迭代再次破坏前缀的**唯一低成本守卫**：CI 或线上报表可以直接看到「前缀变化率」。

### 4.3 命中率报表

在 admin 的毛利/用量板块新增：

- 按 `provider + model` 的命中率：`sum(cached_input_tokens) / sum(prompt_tokens)`；
- 按 `conversation_id` 的逐轮命中率曲线；
- 按 `feature_key`（conductor / assistant_agent / 子任务 / 记忆）的命中率；
- 前缀指纹变化率（4.2）。

**验收**：能看到真实命中率，且不再出现「cached 恒为 0」的流式假象。

---

## 5. L1：稳定前缀布局（收益最大）

### 5.1 目标布局

按「变化频率从低到高」排列，动态内容一律后移：

```
P0 静态规则        身份模板规则、黑盒约束、Markdown/实时信息/澄清规范   ← 跨用户逐字节一致
P1 配置级内容      preset_prompt、App 技能/MCP 说明、系统知识库         ← 按 Agent/管理员配置变化
P2 工具目录        会话内固定（不按 query 变）                          ← 会话级稳定
P3 会话摘要        long_term_memory（分段边界才变）                     ← 低频
P4 用户记忆/目标   ← 移到「当前 user message」内，不再进 system
P5 当前时间        ← 移到「当前 user message」内，不再进 system
history            ← 只追加（见 L2）
current user message
```

### 5.2 关键改动 1：把用户记忆与当前时间移出 system

**这是投入产出比最高的一处**。现在 `{user_memory}` 与「当前时间」都位于 system 中后段，等于每轮都在 system 与 history 之间插入变化内容，history 永远无法命中。

改法：

- `agent_system_prompt_template` 保留 `{preset_prompt}` / `{long_term_memory}`，删除 `{user_memory}` 占位符（或保留占位但由组装层填空字符串，兼容管理员已编辑的模板）；
- 在 `function_call_agent._long_term_memory_recall_node` 里，把 `<用户长期记忆>...</用户长期记忆>` 与当前时间上下文拼到**当前 HumanMessage 的内容之前**（同一轮 user 内容，不新增消息）；
- DirectAnswer 路径做同样处理（`direct_answer_executor.py:105-134`）。

语义等价（模型仍能读到），但 system 前缀从「每轮变」变成「仅分段/配置变化时变」，直接解锁 system + 全部 history 的缓存命中。

> 注意：如果管理员已在系统提示词库里自定义过模板，`{user_memory}` 占位符可能仍存在。组装层必须对「占位符存在但值为空」与「占位符不存在」两种情况都正确工作，不做数据兼容，只做模板渲染兼容（属于渲染层容错，不是旧数据兼容分支）。

### 5.3 关键改动 2：工具目录会话内固定

现状：`_build_tool_awareness_section(routing_decision)` 按本轮 query 生成「工具获取指引」，内容与顺序都随 query 变。

改法（二选一，推荐 A）：

- **A. 会话级快照**：会话首轮生成一次工具目录并缓存到 `conversation`（或 `task_session`）级状态，后续轮次复用；只有挂载工具集合变化（新技能/新 MCP 上线）时才刷新。
- B. 全量静态目录 + 固定排序：不按 query 裁剪，token 成本更高，但最简单。

无论哪种，排序必须固定（按 `tool_id` 字典序或固定优先级），不能按本轮命中顺序。

### 5.4 关键改动 3：工具数组稳定化

`runtime_tool_mount_service.mount_tools` 当前是 `selected_tools + prebound_tools` 去重后截断 20。

改法：

- 合并后按 `runtime_name` 字典序排序（或按固定 `tool_id` 顺序），再截断；
- 截断规则稳定：优先保留 `prebound_tools`，其余按固定顺序补齐，而不是按 query 命中顺序；
- 同一会话内工具集合不变时，`tools` 参数逐字节一致。

`function_call_agent._llm_node` 的 `bind_tools` 不需要改，只要传入列表顺序稳定即可。

### 5.5 关键改动 4：技能正文不要插成第二条 SystemMessage

现状：`function_call_agent.py:3684-3735` 在 system 之后插入技能正文，导致 history 整体位移。

改法：把技能正文合并进**当前 user message**（作为本轮指令的一部分），或作为工具结果追加到消息尾部；不要改动 system 之后的消息序列。

### 5.6 关键改动 5：系统知识库降频

系统知识库当前全量注入 system（`assistant_agent_service.py:1500-1502`）。它变化频率低，可以保留在 P1，但建议：

- 只在内容变化时才改变注入文本（按内容哈希缓存拼接结果）；
- 若体积过大，改为「首轮摘要 + `search_knowledge_base` 工具按需检索」，把全量内容移出前缀。

---

## 6. L2：历史 append-only（长会话的核心）

### 6.1 现状问题

`token_buffer_memory.extract_recent` 固定取最近 `RECENT_MESSAGE_LIMIT`（20 条）消息。达到上限后，每轮从头部丢 2 条：

```
第 N 轮:   [m1 m2 m3 ... m20] + userN
第 N+1 轮: [m3 m4 ... m22] + userN+1   ← 前缀从 m3 开始就不同
```

结果：**长会话每一轮都 cache miss**，而长会话恰恰是 input token 最大的场景。

### 6.2 改法：以分段边界为锚，只追加

- 复用已有的 `ContextOrchestrator.build_turn` / `extract_recent_after`：以「上一个 segment 的结束消息」为起点，取该点之后的全部消息（而非最近 20 条）；
- 只有两种情况重建前缀：
  1. 分段摘要关闭（`ContextSegmentService.maybe_close_after_turn`，默认 60 条）——一次性变化，之后重新稳定；
  2. 上下文预算超限（`ContextBudget`）——在**批量边界**触发压缩，而不是每轮触发。
- 压缩触发点从「每轮检查」改为「预算水位超过阈值时，在工具批次结束后执行一次」；
- `microcompact` 同理：只在上下文超阈值时清理，且清理后不再回退。

### 6.3 代价与约束

- append-only 会增加单轮 input token（不再丢历史），需要用 `ContextBudget` 控制上限；
- 收益是长会话从「0 命中」变成「大多数轮命中」，通常在 10 轮后开始显著；
- 「分段摘要」本身已经是低频事件，不需要改摘要逻辑。

---

## 7. L3：模型亲和（调度体系改造）

### 7.0 收益评估（2026-11-03，基于代码事实）

先给结论：**L3 对缓存命中率的直接收益小，真正价值在成本可预测性与故障期稳定性。** 不建议把它排在 L4/L5 之前，也不建议为了缓存去做「会话钉模」。

| 子项 | 缓存收益 | 真实价值 | 建议 |
|---|---|---|---|
| 会话级模型钉住 | **≈0**：`get_assistant_agent_model_with_source` 在配置不变时是确定性的（feature 绑定或 priority 最高的默认模型），同一会话本来就不会换模；换模只发生在管理员改配置、模型下线、图片能力升级、fallback 这些低频事件 | 省掉每轮 DB 查询与 LLM 实例化（新建 HTTP client）的开销 | **不建议为缓存做**；若做，必须提供「管理员改绑定后如何立即生效」的明确入口，否则会制造「绑定不生效」的困惑 |
| 子任务显式绑定优先 | **低-中**：不同子任务的 system prompt 不同，跨子任务缓存共享空间有限；同一子任务内的工具循环已经复用同一 LLM 实例 | 消除 `model_id_hint`（LLM 概率性输出）导致的成本不可控与行为不一致 | **建议做**，定位为「调度可预测性」而非缓存优化 |
| fallback 结果持久化 | **故障期收益明显**：现在 `_promote_model` 只在一次执行的内存里生效，跨请求丢失；故障持续时每轮都先撞坏模型再切换（多付一次延迟 + 缓存冷启动） | 直接止损，改动小 | **建议优先做**（L3 里性价比最高） |

**结论**：L3 应作为「调度确定性」独立推进，不与缓存优化捆绑；缓存侧先把 L4/L5 做完。

### 7.1 会话级模型钉住（Model Pinning）

- 在会话首次解析模型后，把结果写入 `conversation.pinned_model_id`（新增列）或复用 `conversation` 的元数据 JSONB；
- 后续轮次优先使用 pinned 模型，不再重新走「feature 绑定 → 档位池 → priority 排序」；
- 失效条件（白名单，命中任一条才重新解析）：
  1. 模型被下线 / 无可用 Key / 实例化失败；
  2. 本轮能力不满足（带图片需要视觉、超长上下文、必须 tool_call）；
  3. 用户或管理员显式切换模型；
  4. 管理员显式修改了该 feature 的绑定（需要能在 admin 端看到「本次变更会影响哪些会话」）；
- 切换发生时，**重置该会话的前缀指纹记录并标注「缓存归零」**，让报表能解释命中率下降。

### 7.2 子任务选模：人工绑定优先于 LLM 提示

现状顺序（`multi_agent_executor.py:669-714`）是 `hint` → `capabilities` → `identity.model_id` → `tier`，等于 LLM 的随机输出覆盖了 Agent 的设计模型。

建议改为：

1. `identity.model_id`（Agent 显式绑定）——有则用；
2. `required_model_capabilities`（能力约束，可能被迫换模）；
3. `model_id_hint`（仅在没有显式绑定时生效，且 hint 必须落在该 Agent 的候选模型集内）；
4. `model_tier`；
5. `host.llm`。

理由：

- 「Agent 绑定模型」的语义就应该是「这个 Agent 用它」，否则绑定形同虚设；
- 同一 Agent 每次子任务落到同一模型，是缓存命中率的下界保证；
- `hint` 仍有价值：用于未绑定模型的新 Agent、或按任务难度临时选强模型；限制在候选集内可避免 LLM 在全池里随机漂移。

### 7.3 fallback 结果持久化

`_promote_model` 目前只改内存，跨请求丢失。改进：

- 运行时故障转移成功切换模型后，把新模型写回 `conversation.pinned_model_id`（标注 `switch_reason=fallback`）；
- 避免「每轮先撞失败模型 → 再 fallback」的抖动；每次抖动都会让缓存归零，且多付一次失败请求的延迟。

### 7.4 Conductor 自身的前缀稳定

- 资源清单（Agent 池、已发布 Agent、对话模型、其他模态模型）从 `updated_at desc` 改为**固定键排序**（`tier asc, priority desc, id asc`）；
- 模型池摘要的 top 12 改为「固定集合 + 固定顺序」，不随 `updated_at` 变化；
- 预算/余额/图片数属于每轮动态，放在请求段末尾（当前已经在用户段，符合要求）。

### 7.5 缓存感知的 fallback 排序（小改）

现有排序已优先「同 provider」，继续保留，并补充：

- 第一跳：同模型其他 Key；
- 第二跳：同 provider 同 `model_name` 的其他配置（若存在）；
- 第三跳：同 provider 同价位；
- 第四跳：其他 active chat。

跨 provider 必然换缓存命名空间，应放在最后。

---

## 8. L4：显式缓存断点（Anthropic 类）

- 在 `model_pool_config.capabilities` 或 `compatible_api` 基础上增加判定：`supports_prompt_cache`；
- 组装层把 system 从纯字符串改为 content blocks，在 P0/P1/P2/P3 边界打 `cache_control: {"type": "ephemeral"}`（Anthropic 最多 4 个断点）；
- 需要确认当前 `langchain-anthropic` 版本对 content block + cache_control 的透传方式（改前先做一次最小验证用例）；
- 该层只对 Anthropic 协议生效；OpenAI/DeepSeek 自动缓存不需要请求侧参数。

**注意**：显式断点必须建立在 L1 的稳定布局之上，否则断点打在一个每轮都变的位置毫无意义。

---

## 9. L5：跨会话共享前缀（红利项）

当 P0-P2 对同一个 Agent 在所有用户间**逐字节一致**时，provider 的前缀缓存可以跨用户、跨会话命中：

- 同一 Agent 的所有请求共享前 N 千 token 的缓存；
- 收益与「该 Agent 的调用量」成正比，与「用户数」成正比。

前提与硬约束：

- P0-P2 **禁止**包含用户 ID、用户名、时间、记忆、画像、设备信息、任何 per-request 数据；
- 工具目录若按用户权限变化（不同用户可用工具不同），会破坏跨用户共享——这是可接受的取舍：优先保证「同一用户/同一会话」稳定，跨用户共享作为额外红利，不做强制。

验收方式：报表中按 `model + agent_id` 维度看命中率，如果接近该 Agent 的调用量占比，说明跨会话共享生效。

### 9.2 审计结论（2026-11-03）

逐项核对 P0-P2 的组装来源：

| 段 | 来源 | 是否含用户动态 | 结论 |
|---|---|---|---|
| P0 身份模板规则 | `system_prompts.yaml` / 系统提示词库 | 否（管理员可编辑，属全局配置） | 可跨用户共享 |
| P0 黑盒约束 | `backend_privacy.build_blackbox_guidance` | 否 | 可跨用户共享 |
| P1 preset（首页助手） | Markdown 规范、freshness、系统知识库、工具目录、澄清规范 | 否（系统知识库是全局内容） | 可跨用户共享 |
| P1 preset（App） | App 配置、skills、agent/MCP 绑定说明、MCP 工具说明 | 否（App 配置是全局的） | 可跨用户共享 |
| P2 工具目录 | `routing_decision.tool_subset.tool_catalog` | **可能按用户可用工具权限过滤** | 同一用户稳定；跨用户是否共享取决于权限是否相同 |
| tools schema | 本轮挂载工具 | 同上 | 同上 |

**结论**：同一用户、同一 Agent 的前缀已经稳定（这是主要收益）；跨用户共享在「工具权限不同」时会自然分裂，不强制统一（强行把目录改成全平台工具会牺牲权限隔离）。`prefix_fingerprint` 可按 `model + agent` 聚合验证实际共享程度。

**仍存在的低频例外**：首页助手的「短视频导演规范」仍按本轮是否涉及视频工具追加（`assistant_agent_service._build_director_section`）。它是低频路径，移到 user message 需要给执行器加 `turn_hint` 传递链，收益不抵改动面，暂保持现状；视频轮次会在该轮产生一次前缀变化。

---

## 10. 优先级、工期与依赖

| 阶段 | 内容 | 依赖 | 预估 |
|---|---|---|---|
| P0 | L0 度量修复 + 前缀指纹 + 命中率报表 | 无 | 1-2 天 |
| P1 | L1 记忆/时间移出 system + 工具数组固定排序 | P0 | 2-3 天 |
| P2 | L1 工具目录会话级固定 + 技能正文不插 SystemMessage | P1 | 2-3 天 |
| P3 | L2 历史 append-only + 压缩触发点调整 | P1 | 3-5 天 |
| P4 | L3 会话钉模 + 子任务绑定优先 + fallback 持久化 | P0（需报表验证） | 3-4 天 |
| P5 | L4 显式 cache_control（Anthropic） | P1 | 3-5 天 |
| P6 | L5 跨会话共享审计 + conductor 前缀稳定 | P2、P4 | 2-3 天 |

**建议先做 P0-P3**：这四步不碰调度策略，风险低、收益最大；P4 会改变「Agent 选模」的行为，需要产品/运营确认后再动。

---

## 11. 验收指标

### 11.1 核心指标

- `cache_hit_rate = sum(cached_input_tokens) / sum(prompt_tokens)`，按以下维度：
  - 单任务工具循环（同一 chat 内 ≥5 次 LLM 调用）：目标 ≥ 70%；
  - 长会话（≥10 轮）：目标逐轮上升，稳定后 ≥ 50%；
  - 跨会话同 Agent：目标 ≥ 30%（红利项，不设硬指标）。
- `prefix_stability = 同一会话相邻轮次 prefix_fingerprint 不变的比例`：目标 ≥ 80%（分段/配置变更除外）。

### 11.2 回归守卫

- 单测：给定同一会话连续 3 轮的输入，断言 system 前缀逐字节一致（除预期变化块）；
- 单测：工具集合不变时，`tools` schema 的 JSON 序列化结果一致；
- 单测：`_extract_cached` 覆盖 4 种 provider 的 usage 形状（含 LangChain 流式标准形状）；
- 报表告警：某模型命中率连续 3 天低于基线 50% 时提示（可能是前缀被新功能破坏）。

---

## 12. 风险与取舍

| 风险 | 说明 | 处置 |
|---|---|---|
| 把记忆移到 user message 后，模型对记忆的遵循度变化 | 位置变化可能影响注意力权重 | 先做 A/B：对照组用旧模板，比较回答质量与命中率；保留开关 |
| append-only 增加 token 成本 | 不再丢历史 | 用 `ContextBudget` 硬上限；超限时在批次边界压缩 |
| 会话钉模导致「绑定后不生效」 | 管理员改绑定后旧会话仍用旧模型 | admin 端明确提示影响范围；提供「下一个会话生效」与「立即重新解析」两个选项 |
| 子任务绑定优先削弱指挥官调度灵活性 | 强模型/弱模型不再由 LLM 每次决定 | 只对「已显式绑定」的 Agent 生效；未绑定 Agent 仍按 hint/capabilities 选 |
| 跨 provider fallback 无法命中缓存 | 故障场景必然换模型 | 接受；报表中单独统计「故障轮次」，不纳入正常命中率基线 |
| 工具目录会话级固定后，新上线工具当前会话不可见 | 可接受 | 工具变更时主动失效会话级快照；或提供「刷新工具」入口 |

---

## 13. 明确不做的事

- ❌ 不强制所有 Agent 使用同一个模型——不同 Agent 各自稳定，缓存同样命中；强行统一是质量换缓存。
- ❌ 不为命中率删减上下文（记忆、历史、工具结果）——那是拿答案质量换成本，且会掩盖真正的结构问题。
- ❌ 不在业务调用点各自判断「该不该复用模型」——模型解析必须收敛到 `LanguageModelService` + 新的亲和策略对象，避免第二套平行机制。
- ❌ 不把前缀优化散落在各入口——system 布局只能由 `FunctionCallAgent` 的组装层与 `AgentConfig.preset_prompt` 的构建层统一决定。
- ❌ 不新增「缓存兼容层」——前缀指纹变化时直接记录原因，不做多版本前缀兜底。

---

## 14. 单一权威入口（实施时必须遵守）

| 关注点 | 权威入口 | 其他位置禁止 |
|---|---|---|
| 缓存命中量解析 | `usage_utils._extract_cached` | 禁止各处再写 usage 解析分支 |
| 系统消息布局 | `function_call_agent._long_term_memory_recall_node` | 禁止在 executor / service 层再拼 system |
| 工具列表顺序 | `runtime_tool_mount_service.mount_tools` | 禁止调用点自行排序/截断 |
| 历史窗口 | `ContextOrchestrator.build_turn` | 禁止各入口自行 `extract_recent` |
| 模型选取 | `LanguageModelService` + 新增「模型亲和策略」 | 禁止 executor 里再判断 tier/hint |
| 前缀指纹 | 新增 `prefix_fingerprint` 计算函数 | 禁止各处自行哈希 |
