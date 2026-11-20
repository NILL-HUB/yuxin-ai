# 会话上下文治理与嵌套任务会话（设计规格）

- 日期：2026-10-29
- 状态：**设计定稿，已按计划落地 P0–P5（2026-10-29）**；真实 1000 轮 soak 延后，实现边界见[实施计划](../plans/2026-10-29-session-context-and-nested-sessions.md)
- 决策来源：2026-10-29 会话系统重构讨论（单会话长期使用、ZCode 开源实现对照、嵌套任务会话）
- 相关文档：[实施计划](../plans/2026-10-29-session-context-and-nested-sessions.md)、[架构设计](../../prd/architecture-design.md)、[编排基础设施](../../prd/modules/03-orchestration-infra.md)、[记忆系统概览](../../prd/memory-system/00-overview.md)

## 0. 一句话

把「会话上下文」从一个**消息列表的裁剪函数**升级为**有预算、有分层、有持久化边界、有生命周期的上下文编排器**；把「子代理」从**只存在于一轮 SSE 里的临时任务**升级为**可回看、可隔离、可按需提升为子会话的任务记录**。用户始终只看到一个主会话入口。

## 1. 问题

### 1.1 用户场景

- 非技术用户不会主动新建会话，一个会话可能连续使用几十到上千轮；
- 一个轮次内可能派发多个子代理、执行几十次工具；
- 现有的「最近 20 条消息 + 每轮重写摘要」在长会话下会同时出现**失忆、重复压缩、成本上升、上下文爆掉、整体变慢**。

### 1.2 实测现状（2026-10-29 核对）

| 位置 | 现状 | 问题 |
|---|---|---|
| `api/internal/core/memory/token_buffer_memory.py:70` `build_context` | 取最近 20 条 Message（40 条 LangChain 消息），按 `context_window × 0.3` 裁剪 | 跨轮 prompt 有界，但预算过低、中段原文只能靠摘要 |
| `token_buffer_memory.py:91` + `:345` | `distant_summary = distant_summaries（旧→新） + summary（最新）`，再 `_truncate_text_to_tokens(…, 1000)` **保留前 1000 token** | **截断方向反了**：超长时保留最旧摘要、丢掉最新 summary |
| `token_buffer_memory.py:248` `_smart_compress` | 超预算时把最早 1/3 消息交 LLM 摘要，结果只拼进当轮 prompt，不落库 | 每轮重复压缩、重复调 LLM；失败回退直接丢弃 |
| `api/internal/service/conversation_service.py:664` `_generate_summary_and_update` | 每轮结束后用 LLM 重写 `conversation.summary`；仅当 `long_term_memory.enable` 为真才执行 | 1000 轮 = 1000 次摘要 LLM；开关关闭则 20 轮后早期上下文完全丢失 |
| `conversation_service.py:151-152` | `SUMMARY_SINGLE_THRESHOLD=30`、`SUMMARY_SEGMENT_SIZE=20`；`distant_summaries` 数组无限追加 | 读的是 O(N)、用的只有 1000 token；`conversation` 行随轮次变胖 |
| `api/internal/core/agent/agents/function_call_agent.py:231-252` | 每轮开场 `REMOVE_ALL_MESSAGES` 清空 checkpoint | 跨轮不堆叠（已修），但**本轮内**工具消息全量累积 |
| `function_call_agent.py:254-301` `_bound_prompt_messages` | 单次 prompt 200k **字符**安全阀，事后从头部裁 | 中文 200k 字符 ≈ 100k+ tokens，对 32k/64k/128k 模型不安全；裁剪丢本轮早期工具结果，诱发重复调用 |
| `function_call_agent.py:1309/2195`、`direct_answer_executor.py:626` | `context_compression` 单条工具输出压缩 | 只有单条压缩，没有全轮累计预算；默认开关状态不稳定（README 写默认关闭，`.env.example` 为 1） |
| `api/internal/core/agent/checkpointer.py:66-72` | `LoopAwareAsyncRedisSaver` 未传 `ttl`，全仓无 `a_delete_thread` 调用方 | 会话级 checkpoint 开启后，单会话 Redis 快照无上限累积（`AsyncRedisSaver` 本身支持 `ttl` 参数） |
| `api/internal/model/conversation.py:94` | `message` 只有 `conversation_id` 单列索引 | `WHERE conversation_id=? ORDER BY created_at DESC LIMIT 20` 需对该会话全部消息排序 |
| 5 处并行裁剪 | `app_debug_service.py:638`、`assistant_agent_service.py:3609`、`intent_recognition_service.py:72`、`direct_answer_executor.py:626`、`function_call_agent.py:1309/2195` | 没有单一权威入口，同一语义各写一套阈值 |

### 1.3 三类「累计」的真实边界

| 类型 | 是否有界 | 说明 |
|---|---|---|
| 跨轮 prompt | **有界**（20 条消息 + 1000 token 摘要） | 但以「中段失忆」换来的；且摘要链有方向 bug |
| 单轮工具循环 | **无界** | `state.messages` 累积本轮全部工具调用与结果，只有字符安全阀兜底 |
| 持久化 | **无界** | Redis checkpoint 无 TTL；`distant_summaries` 无限追加；`message_agent_thought` 等请求级数据无保留策略 |

### 1.4 根因

不是「压缩算法不够强」，而是**缺少上下文生命周期的单一权威**：

- 截断（`trim_messages` / 字符安全阀）、摘要（每轮重写）、单条工具压缩（可选开关）三套机制互不相识；
- 没有共享预算、没有账本、没有「什么绝对不能丢」的语义；
- 压缩结果不持久化 → 每轮重复支付；
- 子代理的过程只存在于一轮 SSE 与 thoughts 表，没有持久身份与独立上下文。

## 2. 目标与非目标

### 2.1 目标

1. **每轮成本与会话总轮数无关**：1000 轮会话的上下文构建 p95 延迟、prompt token 与第 10 轮无显著差异。
2. **长会话不失忆**：早期事实、决策、约束可被稳定召回，不依赖一条不断被重写的摘要。
3. **单轮工具循环有界**：工具结果按预算分档折叠，永不让「最后一次裁剪」决定模型能看到什么。
4. **持久化有界**：checkpoint、分段摘要、请求级快照都有明确保留上限与清理路径。
5. **故障自愈**：压缩失败、provider 溢出、超大工具结果回填都不会把会话拖死。
6. **子任务可回看、可隔离、可续跑**，但用户只看到一个主会话入口。
7. **单一权威**：所有入口（assistant / direct_answer / app_debug / intent_recognition）走同一个上下文编排器；子任务执行态只有一个权威（`SubtaskRegistry`）。

### 2.2 非目标

- 不做多租户分布式上下文服务；不做跨设备会话迁移。
- 不重写 LangGraph 执行图；不替换 `ExecutionCoordinatorService`。
- 不把「压缩」做成用户需要理解的产品概念（用户只感知「我还能继续聊」）。
- 不在本次引入向量数据库之外的新检索基础设施；跨段召回优先复用现有能力，缺失时回退关键词 + 时间衰减。

## 3. 设计原则

1. **单一权威**：上下文构建只有一个入口；子任务执行态只有一个权威；状态单向流动，投影不反写。
2. **UI 视图 ≠ 模型视图**：用户可以继续看到完整历史，模型只看到「边界 + 摘要 + 保留段 + 恢复上下文」。
3. **先无损、后有损**：先清旧工具结果（microcompact），再折叠，最后才摘要。
4. **按压力触发，不按轮数定时**：接近窗口才压缩，原文保留更久、摘要更少、保真更高。
5. **失败不丢信息**：摘要失败不覆盖旧摘要、不推进边界；宁可保留原文。
6. **默认 inline，按需提升**：嵌套会话是例外而非默认，避免会话表、记忆、计费、检索被污染。
7. **离线开发模式**：不为旧字段写兼容分支；迁移一次性完成，运行时只读新结构。

## 4. 目标架构

### 4.1 总览

```
                        ┌──────────────────────────────┐
                        │      ContextOrchestrator     │
                        │  （上下文构建唯一权威）        │
                        └──────────────┬───────────────┘
                                       │ PromptBundle + Ledger
        ┌──────────────┬───────────────┼──────────────┬──────────────┐
        ▼              ▼               ▼              ▼              ▼
   AssistantAgent  DirectAnswer    AppDebug     IntentRecog     SubAgent
        │
        ▼
  ┌─────────────────────────────────────────────────────────────────┐
  │ 分层上下文：系统 / 任务态 / 长期记忆 / 分段摘要 / 近期原文 / 工具 │
  └─────────────────────────────────────────────────────────────────┘
        │
        ▼
  conversation_segment（持久化边界） + fact_ledger（会话级事实）
```

### 4.2 上下文编排器（单一权威）

建议位置：`api/internal/core/context/`（由现有 `core/memory/` 升级而来，`TokenBufferMemory` 被替换而非并存）。

```python
@dataclass
class ContextBudget:
    system: int
    task_state: int
    persona: int
    summary: int
    recent: int
    tools: int
    headroom: int

@dataclass
class PromptBundle:
    messages: list[AnyMessage]      # 最终发给模型的完整消息
    ledger: dict                    # 各层实际 token / 裁剪次数 / 折叠次数 / artifact 数
    compacted: bool                 # 本轮是否发生了分段压缩

class ContextOrchestrator:
    def build_turn(self, conversation, model, query, *, task_state=None, tools=None) -> PromptBundle: ...
    def observe_usage(self, conversation, provider_usage) -> None: ...
    def should_compact(self, conversation, model, provider_usage=None) -> CompactDecision: ...
    def compact(self, conversation, model, *, trigger, custom_instructions=None) -> CompactResult: ...
```

约束：

- **禁止**在编排器之外再做消息裁剪、摘要或工具结果截断；
- 所有入口只消费 `PromptBundle`；
- `compact()` 内部生成摘要时以 `query_source=compact` 运行，**禁止递归触发压缩**。

### 4.3 分层预算

预算从模型 `context_window` 派生：

```
effective = context_window - min(model.max_output_tokens, 21_000)
```

默认比例（占 `effective`）：

| 层 | 比例 | 说明 | 压缩策略 |
|---|---:|---|---|
| 系统层（含工具 schema） | 10% | 系统提示、工具清单、时间 | 不压；工具 schema 单独计量 |
| 任务态 | 6% | 目标/约束/已完成/待办/关键发现 | 不压，只增量更新 |
| 长期记忆/画像 | 8% | 记忆系统召回 | 召回，不重写 |
| 分段摘要 | 14% | 最近段摘要 + 召回段摘要 | 增量合并 |
| 近期原文 | 42% | 当前段最近 N 轮 | 超预算提升到摘要 |
| 工具结果 | 12% | 本轮工具结果 | 分档折叠 |
| 余量 | 8% | 输出预留之外的缓冲 | — |

**降级顺序**（永不因为预算不足让整轮失败）：

1. 折叠上一批已完成工具结果为「摘要 + artifact 句柄」；
2. 近期原文 20 → 10 条；
3. 召回段数 3 → 1；
4. 分段摘要压到 600 token（**事实台账不压**）；
5. 仍超限才丢弃最旧原文，并记 warning 到账本。

### 4.4 分段与增量摘要

新增 `conversation_segment` 替代 `conversation.summary` / `distant_summaries` / `last_summarized_message_index`：

| 字段 | 说明 |
|---|---|
| `id` | 段 id |
| `conversation_id` / `seq` | 会话内顺序，唯一 |
| `start_message_id` / `end_message_id` | 覆盖的消息边界 |
| `summary` | 段关闭时生成一次的结构化章摘要 |
| `facts` | 本段抽取的事实（合并进会话级台账） |
| `token_count` | 摘要 token，用于预算 |
| `trigger` | pressure / manual / topic_switch / model_downshift |

触发（在**用户轮边界**判断，绝不在 streaming 中途）：

```
should_compact = estimated_tokens >= effective - 13_000
              or 段内消息数 >= 60
              or 指挥官判定话题切换
              or 路由到更小窗口模型（model_downshift）
              or 用户手动 /compact
```

压缩语义：

- 保留最近 **3 个 assistant 起始轮**（可配 1–6），保证不拆开 `tool_use`/`tool_result` 配对；
- 系统前缀永远保留；
- 只把「保留段之前」的消息交给摘要模型，摘要输入 = 上一段摘要 + 新增消息批次；
- 摘要与段行在**同一事务**写入，失败则什么都不写；
- 摘要生成失败不覆盖旧段、不推进边界，保留原文；
- 摘要请求自身 prompt-too-long 时按最旧轮次丢弃重试，最多 3 次。

### 4.5 工具结果生命周期

工具结果在**进入 state 之前**分档，而不是事后裁剪：

| 大小 | 处理 |
|---|---|
| < 1.5k tokens | 原文 |
| 1.5k–12k | 结构化压缩：保留 schema、首尾样本、错误项、统计摘要（复用并增强 `core/context_compression`） |
| > 12k 或累计超工具预算 | **artifact 化**：全文落现有文件存储（`file_center_entry` + `StorageService`），`ToolMessage` 只放「摘要 + artifact_id + 回读说明」 |

- 新增 `read_artifact(artifact_id, offset, limit)` 内置工具（`.py` + `.yaml` + `providers.yaml` 登记 + `assistant_agent_service` 挂载点），供模型按需分页回读；
- 每轮工具循环进入下一次模型请求前，`fold_stale_tool_results()` 把「已完成且超过 K 步」的旧结果替换为折叠占位（保留 `tool_call_id`、工具名、一行摘要、artifact 句柄），**保持 tool pair 合法**；
- 保留最近 **5 组**工具结果不折叠；
- microcompact 阈值：`min(compact_threshold × 0.9, compact_threshold - 2000)`，最小节省 256 token 才生效；
- 字符安全阀降级为最后兜底，阈值改为 `effective × 0.6` 的 token 预算，按 token 而非字符计算。

### 4.6 长会话稳定性

用户永远不换会话时，性能靠三件事保证：

1. **每轮 O(1)**：用 `conversation.message_seq` 计数器替代 `COUNT(*)`；只读当前段最近 K 条 + 最近段摘要 + 台账 + top-M 召回，不读全部历史摘要。
2. **段滚动**：段关闭时生成摘要、合并事实台账、重置近期窗口；checkpoint 生命周期 = 段生命周期（见 4.7）。
3. **事实台账**：会话级 `fact_ledger`（JSONB，去重、带覆盖语义，硬上限约 800 token），记录用户明确说过的姓名、偏好、约束、ID、路径、决策；每轮完整注入，**不参与任何压缩**。

跨段召回：

- 优先用现有向量能力对段摘要建索引，按当前 query 召回 top-3；
- 向量不可用时回退关键词 + 时间衰减；
- 召回结果只注入摘要，不注入原文。

### 4.7 Checkpoint 治理

- `AsyncRedisSaver` 构造传入 `ttl`（默认 3 天，按活跃续期）；
- 每会话保留最近 N 个 checkpoint；段关闭、会话删除、回收站彻底删除时调用 `a_delete_thread`；
- **线程隔离**：主会话 `conv:<conversation_id>`；子任务 `conv:<root>:task:<task_id>`；detached 子会话 `conv:<child_id>`。禁止不同 Agent 类型、不同子任务共用同一 thread；
- state 只存折叠后的消息（artifact 化后自然瘦身）；
- 增加 Redis 单会话占用指标，超过阈值告警。

### 4.8 故障与自愈

| 场景 | 处理 |
|---|---|
| 连续自动压缩失败 ≥ 3 次 | 熔断，后续轮次跳过自动压缩；一次成功归零 |
| 压缩请求自身 prompt-too-long | 按最旧轮次丢弃重试，最多 3 次；仍失败返回 `model_context_exceeded`，不被外层放大 |
| provider 返回上下文溢出 | 触发 reactive compact，成功后**重试当前 model step**，不要求用户重发 |
| 压缩后 < 3 个工具轮又满（rapid refill） | 连续 3 次后停止自动压缩，避免「压缩—回填—再压缩」烧钱循环 |
| 压缩失败 | 当前轮继续使用原 messages；不为失败轮写入半截边界 |
| 摘要模型不可用 | 保留原文，跳过本轮摘要；不覆盖旧摘要 |

### 4.9 嵌套任务会话

#### 4.9.1 三层与状态权威

```
执行层（已有）：TaskPlan + ExecutionCoordinatorService + SubtaskRegistryService（Redis）
记录层（新增）：task_session（DB，持久投影）
内容层（按需）：detached 子会话的 conversation + message
```

- **执行态唯一权威是 `SubtaskRegistry`**；`task_session` 只在状态变更时写入，不参与调度；
- 状态单向流动：registry → task_session → UI；
- 禁止 UI 或 `task_session` 反向驱动执行。

#### 4.9.2 inline 与 detached

| 模式 | 何时 | 存储 | 流 | 上下文 |
|---|---|---|---|---|
| inline（默认） | 秒级/分钟级子任务 | 只写 `task_session`，不建 conversation | 复用主会话 SSE | 与主会话同一次构建 |
| detached | 长任务/用户打开/需多轮交互/需后台续跑 | 建 child conversation（`session_kind=sub_agent`） | 子会话自己的 stream | 独立构建、独立压缩、独立 checkpoint |

**默认不给每个子任务建会话**：90% 的子任务保持 inline，避免会话列表、记忆、计费、检索被污染。

#### 4.9.3 提升（promotion）条件

满足任一即可 detach：

- 运行超过 60s，或计划预估为长任务；
- 用户点击「打开任务」；
- 子任务需要澄清/审批/追加指令；
- 产出大量 artifact、需要独立工作台；
- 父流断开后仍需继续；
- 子任务上下文预计超过阈值。

约束：嵌套深度上限 2（root → sub，不再嵌套）；每轮最多 N 个 detached 任务（默认 3）。

#### 4.9.4 回报契约

- 子任务结束只向父会话写**一条结构化回报**：`task_session.result_payload`（状态、摘要、artifact 引用、耗时、tokens/cost）+ 父消息最终聚合回答；
- **禁止**把子会话全文回灌父会话上下文；
- 子会话内用户追加指令属于「任务内追加」，结果以「追加回报」写回父卡片，不新增父会话 user message；
- 审批/高风险确认事件**一律路由到 root 会话**，子会话只显示「等待主会话确认」。

#### 4.9.5 UI

- 主会话 = 任务树：计划卡 → 子任务卡（`ChatAgentCard`），运行中默认展开实时明细；
- 有持久轨迹的任务增加「展开」：右侧 drawer 展示完整过程（读取已落库的 `message_agent_thought`，按 `agent_id` 过滤），**此步不需要子会话**；
- detached 任务显示「独立运行中 / 打开任务」，drawer 内为子会话对话；面包屑「主会话 / 任务名」，底部「返回主会话」；
- 产品语言用「任务详情」，不用「会话」，避免用户产生「要管理多个聊天」的认知；
- 桌面 drawer 复用右侧工作台可拖拽宽度（320–760）；移动端用二级页面。

#### 4.9.6 与现有模块的冲突矩阵

| 模块 | 风险 | 对策（硬约束） |
|---|---|---|
| 会话列表 `get_recent_conversations` | 子会话消息混入最近会话 | 默认 `parent_conversation_id IS NULL`；新增 `invoke_from=sub_agent` 并显式排除 |
| 记忆/日记/画像 | 子代理中间过程被写成用户记忆 | 记忆写入只认 root；子会话消息 `memory_eligible=false`；只有最终结果进入主会话 |
| 计费 | 子会话产生第二次扣费 | 子会话 usage roll-up 到 root message；`task_session.tokens/cost` 只做明细 |
| 回收站 | 子会话成孤儿或提前清理 | 父删子删；子会话不进回收站列表，保留期跟随父 |
| 权限/分享 | 子会话被当成可分享对象 | 不开放分享/导出入口，权限继承 root，API 校验 root 归属 |
| 工作台 artifact | 父子作用域互不可见 | artifact 增 `root_conversation_id`；父卡片通过 `task_session` 显式引用；跨 scope 读取校验 link |
| Checkpoint | 子任务无稳定 thread / 与主会话串状态 | 独立 thread（见 4.7）；detach 后启用稳定 checkpoint |
| SSE | 子会话需要独立流 | detached 复用现有 stream 端点（key=child id）；主会话流只收进度与结果摘要 |
| 审批 | 审批卡发到子会话 | 审批事件路由到 root，子会话显示等待 |
| 停止/取消 | 父停止不级联 | root token + per-task token；父停级联，子停只停子 |
| 检索/主动式 | 过程性内容进入用户检索 | 子会话 `visibility=internal`，默认不参与召回与主动建议 |
| 前端路由 | 子会话打断主上下文 | drawer / `?task=`，不换主路由 |

### 4.10 可观测

每轮构建输出 `context_ledger`：

```json
{
  "model": "...",
  "context_window": 128000,
  "budget": {"system": 12800, "task_state": 7680, "persona": 10240, "summary": 17920,
             "recent": 53760, "tools": 15360, "headroom": 10240},
  "actual": {"system": 9100, "task_state": 1200, "persona": 800, "summary": 5600,
             "recent": 31000, "tools": 4200},
  "actions": {"folded_tool_results": 3, "compacted": true, "segments_recalled": 2},
  "token_source": "provider_usage|estimate"
}
```

- 落结构化日志 + `message.context_ledger`（JSONB，可空），便于事后定位「哪一轮、哪一层爆的」；
- 超 80% 记 warning，超 95% 强制降级并记录原因；
- 指标：prompt 构建耗时、prompt token、压缩次数、摘要耗时、checkpoint 体积/会话。

## 5. 数据模型与契约

### 5.1 表

**`conversation` 新增**

| 列 | 说明 |
|---|---|
| `parent_conversation_id` | 父会话（root 为 NULL） |
| `root_conversation_id` | 根会话（root 为 NULL，子会话指回 root） |
| `session_kind` | `chat` / `sub_agent` / `background` |
| `depth` | 嵌套深度，上限 2 |
| `message_seq` | 消息计数（替代每轮 `COUNT(*)`） |
| `fact_ledger` | 会话级事实台账（JSONB，去重、覆盖、硬上限） |

**删除**：`summary`、`distant_summaries`、`last_summarized_message_index`（迁移一次性回填后删除）。

**`conversation_segment`（新增）**

```sql
id UUID PK,
conversation_id UUID NOT NULL,
seq INT NOT NULL,
start_message_id UUID NULL,
end_message_id UUID NOT NULL,
summary TEXT NOT NULL,
facts JSONB NOT NULL DEFAULT '{}',
token_count INT NOT NULL DEFAULT 0,
trigger VARCHAR(32) NOT NULL,
created_at TIMESTAMP NOT NULL,
UNIQUE (conversation_id, seq)
```

**`task_session`（新增）**

```sql
id UUID PK,
root_conversation_id UUID NOT NULL,
parent_message_id UUID NOT NULL,
task_id VARCHAR(64) NOT NULL,
agent_id VARCHAR(64) NULL,
agent_name VARCHAR(128) NULL,
status VARCHAR(16) NOT NULL,          -- pending/running/completed/failed/cancelled
summary TEXT NOT NULL DEFAULT '',
result_payload JSONB NOT NULL DEFAULT '{}',
child_conversation_id UUID NULL,
depth INT NOT NULL DEFAULT 1,
tokens INT NOT NULL DEFAULT 0,
cost NUMERIC(12,7) NOT NULL DEFAULT 0,
created_at TIMESTAMP NOT NULL,
ended_at TIMESTAMP NULL,
UNIQUE (root_conversation_id, parent_message_id, task_id)
```

**`message` 新增**：`context_ledger JSONB NULL`；索引 `(conversation_id, created_at DESC) WHERE is_deleted = false`。

### 5.2 API

| 方法 | 路径 | 用途 |
|---|---|---|
| GET | `/conversations/<root_id>/tasks` | 任务树（状态/摘要/是否 detached） |
| GET | `/conversations/<root_id>/tasks/<task_session_id>` | 任务详情（inline 读 thoughts；detached 读子会话消息） |
| POST | `/conversations/<root_id>/tasks/<task_session_id>/detach` | 幂等提升为子会话 |
| GET | `/conversations/<child_id>/messages?page=&page_size=` | 子会话历史（复用现有分页） |
| POST | `/conversations/<child_id>/messages` | 子会话内追加指令（复用现有对话入口） |

所有路由必须在 `register_routes` 注册，并补调用方与测试。

### 5.3 事件

- SSE progress 事件新增可选字段：`task_session_id`、`sub_session_id`；
- 审批/交互事件始终携带 root `conversation_id` 与 `task_session_id`；
- 不新增独立事件日志；`task_session` 行状态即持久记录。

### 5.4 迁移（离线开发模式）

一次性迁移脚本：

1. 建 `conversation_segment`、`task_session`，给 `conversation` 加列；
2. 把现存 `conversation.summary` 回填为一条 `seq=1` 的段（`end_message_id` 取该会话最新消息）；
3. 回填 `message_seq = COUNT(message)`；
4. 删除 `summary` / `distant_summaries` / `last_summarized_message_index`；
5. 运行时只读新结构，**不写兼容分支**；
6. `down_revision` 指向已跟踪迁移，`revision` 全局唯一，单 head（`graph_guard` 校验）。

## 6. 与 ZCode 开源的对照

参考仓库：`zai-org/ZCode`（public）——`apps/zcode-cli/docs/design/v2/compact/*`、`packages/core/src/compact/*`、`runtime/methods/compact.ts`、`context/*`、`session-event-store-retention.md`。

| ZCode 机制 | 我们采纳 | 我们的调整 |
|---|---|---|
| `CompactBoundary` + summary + preserved segment | 采纳为 `conversation_segment` | 段表持久化，checkpoint 页随段滚动 |
| 压力触发（`effective - 13k`） | 采纳 | 阈值进 admin 配置，不写 env |
| provider usage 作为 token 基线 | 采纳 | 复用现有 `message` / `AgentThought` 的 token 统计 |
| microcompact（90%、保留 5 组、60min idle） | 采纳 | 复用并增强 `context_compression` |
| assistant 起始轮分组 | 采纳 | 我们 `Message` 一行一轮，按行分组 |
| post-compact 现场恢复（最近文件/todo/skills/工具声明） | 采纳 | 复用工作台 artifact、`todo_steps`、工具清单、文件读取缓存 |
| 三重熔断（失败/PTL/rapid refill） | 采纳 | 计数器落在 task/message 维度 |
| 事件存储保留（请求快照瘦身） | 采纳 | 覆盖 `message_agent_thought`、checkpoint、routing log |
| 线性摘要链 | **不采纳** | 增加事实台账 + 段摘要召回，适配跨话题的永久会话 |
| UI 显示历史 ≠ 模型看到历史 | 采纳为产品契约 | 前端不做「隐藏旧消息」，只做任务树折叠 |
| 换会话/分段会话 | **不采纳** | 我们按「任务会话」按需提升，默认单会话 |

## 7. 风险与取舍

| 风险 | 影响 | 取舍 |
|---|---|---|
| 分段摘要引入新表与迁移 | 中 | 离线开发模式一次性迁移，不留兼容层 |
| 工具结果 artifact 化 | 模型可能不读 artifact 就作答 | 摘要必须包含「关键结论 + 何时需要回读」；`read_artifact` 工具描述要明确 |
| 嵌套会话语义污染 | 列表/记忆/计费/检索 | 6 条硬约束（见 4.9.6）先落地再开 UI |
| 自动 detach 过度 | 会话表膨胀 | 默认手动触发；自动仅限长任务，且每轮上限 3 |
| 账本增加写放大 | DB 行变宽 | 只存汇总 JSON，不存逐层明细；可按保留策略清理 |
| 段摘要质量 | 长会话失忆 | 事实台账兜底；摘要失败不覆盖；召回兜底 |

## 8. 验收标准

| 指标 | 目标 |
|---|---|
| 1000 轮合成会话，prompt 构建 p95 | ≤ 50ms，且与第 10 轮无显著差异 |
| 每轮 prompt token | ≤ 模型窗口 40%，波动 ≤ ±20% |
| 摘要 LLM 调用 | 平均 ≤ 1 次 / 10 轮 |
| Redis 单会话 checkpoint | ≤ 20MB，且不随轮数增长 |
| provider 上下文溢出 | 1000 轮 soak 中 0 次未恢复失败 |
| 长程召回 | 第 500 轮问第 20 轮的事实/偏好/文件名，答对率 ≥ 90% |
| 子任务 | inline 任务不产生 conversation；detached 仅按条件产生；父上下文每任务增长 ≤ 300 token |
| 记忆污染 | 子会话消息 0 条进入日记/长期记忆 |
| 会话列表 | 子会话 0 条出现在最近会话 |

## 9. 不在本次范围

- 多设备并发会话合并；
- 跨会话的全局事实图谱重构；
- 子会话的独立分享/协作；
- 自研 tokenizer（继续用 provider usage + 本地估算回退）；
- 前端整体视觉改版（只增加任务树与 drawer）。
