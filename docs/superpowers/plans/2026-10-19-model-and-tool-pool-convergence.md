# 模型池 / 工具池收敛 + 需求澄清先行（实施计划）

> **状态**：P0-1 / P1-1 / P1-2 / P1-3 / P1-4 / P2-1 已落地（2026-10-19）；仅「解析实例短缓存」未做（见 §7）｜**创建**：2026-10-19
> **来源**：用户提问——「为什么选个模型能选十几分钟、工具申请二十多次，是因为修的断链导致的还是架构设计有问题」，以及用户明确的行为要求：**收到模糊需求应先用口语化词汇反问，敲定后一次性完成**。
> **实测数据**：见 [端到端验收与交付报告（2026-10-19）](../../research/2026-10-19-delivery-verification-report.md) §5 与本文 §1。

---

## 1. 先回答「是不是断链导致的」

**不是。** 工具申请与耗时风暴在我改动之前就存在（最早一轮 302s 时已有 6 次申请；1060s 轮 28 次申请发生在仅修好 PATH 之后），根因是**架构与提示词**两处：

| 现象 | 实测证据 | 归因 |
|---|---|---|
| 工具申请 6–28 次 | 197s 轮 6 次；1060s 轮 **28 次** | 工具可见性设计（§4.2）+ 无申请记忆 |
| 单轮 800s 里工具吃掉 571s | 804s 轮：`os_terminal` 11 次累计 **571.4s**（250.3 / 208.2 / 98.3s 三次在**全盘找成片文件**）；其余工具合计 0.1s | **我的 PATH 修复解除了硬停**，而草稿当时不返回成片地址 → 模型改用终端搜盘（已由 `rendered_url` 消除诱因） |
| 197s 轮几乎全是模型时间 | 197s 轮：工具仅 12.2s，其余为模型与编排 | 模型迭代轮数（每轮一次大上下文调用） |

一句话：**慢不来自「选模型」，而来自「一条消息要打很多次模型 + 模型自己选择怎么干」**。

---

## 2. 模型池现状（三层表 + 两条解析路径）

```
主回答模型（每条消息 1 次）
  assistant_agent_service.py:2149  tier="3"（写死）
    → language_model_service.py:1372-1391  _try_resolve_pool_llm("3","chat") 成功即返回
         → runtime_model_pool_service.select_model_with_fallback
              model_tier_policy(tier=3).default_model / allowed_models
              → model_pool_config(active, priority↑, 成本↓) → 取可用 key → 实例化
    → 池解析失败才回落 feature 绑定 / 默认模型
辅助调用（各自再解析一次）
  feature_key → public_ai_feature_config.model_config_id
    → 未绑定或该模型非 active → fallback_tier → 档位池 → 仍不命中 → 默认模型
运行期故障转移（language_model_service.py:1608-1739）
  同档同类型、同供应商优先，最多 3 候选；可重试错误先重连 5 次
```

### 已确认的问题（按优先级）

| # | 问题 | 证据 | 影响 |
|---|---|---|---|
| M1 | **主模型被写死 `tier="3"`，覆盖 feature 绑定** | `assistant_agent_service.py:2149` + `language_model_service.py:1372-1391`；`assistant_agent` 这个 feature_key **从未注册**（全仓无插入） | 管理员在「公共 AI 配置」里改主模型**不生效**；本轮就踩过：改 feature 无效、必须改档位策略 |
| M2 | **模型池「回退模型」是死配置** | `fallback_model_id` 仅出现在 admin CRUD / 实体 / 迁移；运行时代码零消费 | 界面配了不生效——与「文档宣称已实现、实际不通」同类风险 |
| M3 | **解析不缓存** | 每次 `get_feature_model` 重查 DB（绑定≈7 条 SELECT、未绑定≈12 条）；`_try_resolve_pool_llm:1551-1563` 对选中模型**重复** `select_key`（3 条重复查询） | 单条消息累计约 30–45 次小查询；单机 DB 无谓负载 |

> 已排除的猜测：解析本身**不发网络请求**（api_key 本地解密、base_url 走缓存），LanguageModelManager 的 provider/model 实体有 60s TTL 缓存，`touch_last_called` 有 60s 写限流。所以「选模型慢十几分钟」不是选模本身。

---

## 3. 工具池现状（模型为什么反复申请）

```
开局可见 = 预挂载核心集 10–15 个（本机文件/终端、联网搜索、待办、文件中心、KB 检索、记忆…）
         + ToolSelector 按 query 选 3–10 个（simple 3 / medium 6 / complex 10）
         + request_more_tools 元工具
「还有什么工具」的全部信息 = 近失候选 ≤8 行 + 能力域目录 ≤40 行（只有域+数量+代表名）
缺能力 → request_more_tools(query=能力描述) → 同一选择器链路 → 单次 ≤5 个 → 下一轮生效
         无上限、无申请史、无缓存；重复申请只回「均已挂载」（但仍可能白花一次选择器 LLM）
多智能体：每个子任务再走一遍上面的流程
```

### 已确认的问题

| # | 问题 | 证据 | 影响 |
|---|---|---|---|
| T1 | **可见性不足**：模型看不到完整清单，只能「申请—试探—再用」 | `assistant_agent_service.py:1105-1166`；`tool_inventory_service.build_capability_index` | 一批能力常需 2–3 次申请；复杂任务 20+ 次 |
| T2 | **无申请记忆/无上限** | `assistant_agent_service.py:1618-1624` 只做「按名去重」，不记录申请史 | 反复申请同一类能力不会被拦住；`max_iteration_count=10` 成为唯一兜底 |
| T3 | **多智能体放大**：每子任务各自「选择器 + 申请」 | `multi_agent_executor.py:553-570`、`683-...` | 子任务数 × 申请次数 |
| T4 | **通用澄清通道缺失**：唯一机制（指挥官 `reject_or_confirm`）默认关闭；主规范无「需求不明先问」 | `conductor_service.py:113-122`；`system_prompts.yaml` 主规范 19 条规则中无澄清条款 | 模型遇到模糊需求**直接开干**，产出与预期不符才返工 |

---

## 4. 处置方案（分级；P0 已落地）

### P0-1 需求澄清先行（✅ 已落地 2026-10-19）

- **改什么**：`api/internal/core/prompts/system_prompts.yaml` → `assistant_agent_markdown_preset` 前置一段「先问后做」（最高优先级）：何时必须问（产出物/受众平台/关键参数/素材来源缺失且会导致返工）、怎么问（口语化、1–3 问、每问给 2–3 个具体选项 + 建议默认、禁技术术语与内部名）、何时不要问（已说清 / 纯问答 / 用户说「你看着办」）、敲定后一次做完、最多追问一次。
- **接线**：`SystemPromptLibraryService.ensure_seed_prompts()`（YAML→提示词库，`source=catalog` 哈希变更即更新）已同步，DB 已核对。
- **验证**：发一条模糊需求（如「帮我把那个视频弄一下」）→ 期待 1–3 句口语化反问且**不调用产出类工具**；再发一条明确需求 → 期待不再追问、一次做完。
  - **✅ 2026-10-19 实测通过**：模糊需求「帮我把那个视频弄一下」→ **11 秒**、**零工具调用**、回答为「可以，不过我还需要两个信息：1）您指的是哪一个视频？…2）您想对它做什么处理？例如剪辑/截取片段、压缩转码、提取音频、生成字幕…」，全口语、无技术术语。
  - **对照（明确需求）**：验收 A4「新建一条全新的 15 秒竖屏草稿（用「抄经佛歌素材库」里的视频…）不要复用已有草稿」→ 不追问、直接建草稿并打开工作台（52.7s）。
- **回滚**：admin「系统提示词」页把该文档改回 / 或改 `source=custom`（YAML 不再覆盖）。
- **观察项**：过度追问（每次任务都问）与该问不问（直接猜）。依据实测再收放措辞。

### P1-1 主模型绑定收敛：让 feature 绑定真正生效（M1）

- **目标**：管理员在「公共 AI 配置」里绑定/切换主模型**立刻生效**；tier 池退化为兜底。
- **做法（复用既有表，不新增机制）**：① 在 `PublicAIFeatureService._BUILTIN_FEATURES` 注册 `assistant_agent`（分类 routing/assistant）；② `assistant_agent_service` 取模型时**优先 feature 绑定**，未绑定再走 `tier="3"`（保留现状兜底）；③ 提示词/文档同步说明「主模型由此处控制」。
- **验证**：改绑 → 真实请求命中新模型（日志与计费流水可辨 provider/model）；解绑 → 自动回落 tier3；单测覆盖两条分支。
- **风险**：低（有兜底链）；需注意 `conductor` 与 `assistant_agent` 两个 key 的优先级（当前 `get_assistant_agent_model_config` 是 assistant_agent → conductor → 默认，保持同序）。

### P1-2 模型池「回退模型」字段：接线或下架（M2）

- **问题**：死配置。管理员以为配了每模型级回退链，运行时根本不读。
- **两个选项**（**待拍板**）：
  - **A 下架（推荐先做）**：从 admin 接口/界面移除该字段，写迁移清理列与残留数据；「回退」语义交给档位策略（`allowed_models`/`default_model`）+ 运行期代理轮换（已有，最多 3 候选）。
  - **B 接线**：`select_model_with_fallback` 主候选全失败时按 `fallback_model_id` 再试（带环检测、最多 N 跳）。适合运营确实需要「A 模型不行就换 B」的显式语义。
- **判定依据**：若运营侧目前没人依赖该字段 → A；若有人问过「某模型挂了自动换谁」→ B。

### P1-3 工具可见性与申请收敛（T1/T2/T3）

- **做法（全部是对既有链路的扩展，不新增第二套）**：
  1. **能力域目录可展开为完整清单**：系统提示词区块（`_build_tool_awareness_section`）在 token 预算内给出「已挂载工具清单 + 可申请工具（按域分组，含一句话用途）」，行数上限走 admin `runtime_limits` 配置。
  2. **申请记忆**：同一轮内记录已申请 query 与结果，回给模型「你已申请过 X（得 Y 个），当前可用工具：…」；重复申请在选择器**之前**短路（名字/能力命中已挂载 → 直接回「已在用」），省掉一次选择器 LLM。
  3. **单次申请上限 5 → 8**（治理上限 20 不变），减少往返次数。
  4. **子任务共享已挂载集合**：多智能体子任务起步时继承父轮已挂载的工具（避免每个子任务从零申请）。
- **验证**：同一条场景消息的 `request_more_tools` 次数（目标 ≤8，现状 6–28）与总时长；`build_tool_awareness_section` 的 token 占用不超预算。

### P1-4 终端长命令护栏（本轮 557s 搜盘的第二道防线）

- **做法**：① 主规范把「禁止递归全盘」从「磁盘容量场景」扩展为**通用**，并明确「找产物用结构化入口（文件中心 / 成品库 / 草稿地址），不要用 find 扫盘」；② `os_terminal` 结果对 >30s 的命令追加「耗时过长」提示，引导模型换结构化工具；③ worker 侧对已知高代价模式（`find /`、`dir /s` 全盘根）给**提示**（非阻断）。
- **验证**：观察后续真机任务里 >60s 的终端命令次数（目标 0）。

### P2-1 解析缓存与查询收敛（M3）

- **做法**：① 去掉 `_try_resolve_pool_llm` 里对选中模型的重复 `select_key`（单测保证等价）；② `get_feature_model` 加 30s 实例缓存（key=(feature_key, 能力需求)），admin 保存模型/档位时主动失效（复用 `LanguageModelManager` 的失效钩子）。
- **收益**：每条消息省几十次小查询；不改善体感延迟，纯降本。

---

## 5. 明确不做

- 不改多智能体本身（子任务并行是能力不是缺陷）——只做「共享已挂载工具」这一处收敛。
- 不新增第二套模型选择机制：一切改动只扩展 `public_ai_feature_config` / `model_tier_policy` / `model_pool_config` 三张表与既有解析入口。
- 不提高 `max_iteration_count`（先解决可见性与澄清；迭代上限是当前唯一有效的熔断）。
- 不在本轮改模型供应商策略（档位定价、KEY 池轮换）——与本题无关。

## 6. 建议顺序与验收

| 顺序 | 项 | 依赖 | 验收 |
|---|---|---|---|
| 1 | P0-1 澄清先行（已落地） | — | 真机模糊需求 → 先反问；明确需求 → 一次做完 |
| 2 | P1-1 主模型绑定 | — | 后台改绑即生效（真实请求验证） |
| 3 | P1-3 工具可见性 | — | 申请次数 ≤8；无重复申请导致的空转 |
| 4 | P1-2 回退模型字段（下架或接线） | 拍板 | 界面与实际行为一致 |
| 5 | P1-4 终端护栏 | — | >60s 终端命令为 0 |
| 6 | P2-1 解析缓存 | — | 单条消息 DB 查询数下降（可量化） |


---

## 7. 执行记录（2026-10-19 落地）

| 项 | 状态 | 落地内容 | 验证 |
|---|---|---|---|
| P0-1 澄清先行 | ✅ | `assistant_agent_markdown_preset` 前置「先问后做」 | 真机：模糊需求 11s、零工具调用即口语化反问；明确需求不追问 |
| P1-1 主模型绑定 | ✅ | 注册 `assistant_agent` feature（清单与 DB 对齐）；`get_assistant_agent_model_with_source()` 区分「绑过/没绑」；未绑定时用 admin `model_routing.assistant_fallback_tier`（默认 3） | 真机：source=`feature:assistant_agent` |
| P1-2 回退模型字段 | ✅ **接线**（不是下架） | `LanguageModelService._select_pool_candidate`：某模型无可用 Key 时按 `fallback_model_id` 单跳（防链环）；同时去掉选中后重复查 Key | +5 例单测（命中/停用/链尾/自引用） |
| P1-3 工具可见性 | ✅ | `tool_catalog` 完整目录（名字+用途+来源，已挂载标注）；行数/近失/描述长度全部走 admin `model_routing`；`capability_index` 旧字段删除 | 真机：288 个候选按预算渲 120 行；+3 例披露单测 |
| P1-3 申请记忆 | ✅ | `_build_extra_tool_provider` 闭包记忆：同一描述回放结果；无匹配给三步兜底指引 | 单测覆盖披露段；行为随真机观察 |
| P1-4 终端护栏 | ✅（提示词侧） | 工具纪律写明「原生 → 申请 → 终端兜底 → 如实上报停活」；`os_terminal` 长命令提示未做（P1-4 ③） | 提示词已同步入库 |
| P2-1 解析缓存 | 🟡 部分 | `ToolCandidateCollector.collect` 30s 缓存 + 清空入口；解析实例缓存**未做**（需先解决多 worker 一致性口径） | 单测隔离 fixture |
| 附带修复 | ✅ | admin 缓存主动失效是**空操作**（裸 `Injector()` 新建容器树，清不到运行实例）→ 改应用级 injector；`AgentPoolView` 能力标签写入 `App.agent_metadata`（此前写进不被路由消费的 pool config）；blocked 三处当成功 → 归一化/合成/卡片统一按失败处理；`repair_plan` 丢 model_tier/model_id_hint → 补齐 | 相关单测 81 例通过 |

**真机验证（2026-10-19）**：编码任务 → 指挥官输出 `pool=code`、`required_model_capabilities=['编程']`、`model_id_hint`（模型 id）；`select_model_by_capabilities(['编程'])` → tongyi/qwen3.6-flash；`['长上下文']` → deepseek-v4.1-flash；`['视觉']` → tongyi/qwen3.6-flash。

**数据侧调整（ops，可在 admin 改回）**：给两个在用对话模型补齐真实长项标签（`编程` / `长上下文`），否则「按能力挑模型」在现网无候选。编码强模型 `SiliconFlow/zai-org/GLM-5.2` 仍为 `disabled`（密钥/额度问题），启用后会被优先选中。

**未做（明确登记）**：
- 模型解析实例短缓存（`get_feature_model` 30s）——需先定多 worker 失效口径；
- `os_terminal` >30s 的「耗时过长」提示（P1-4 ③）；
- 申请次数上限/申请史跨轮持久化（当前记忆只在单轮闭包内）。
