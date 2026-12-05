# 搜索垂类 Agent（2026-12-05）

## 一、需求

工具池结构修复完成后，再做一个**搜索专用的垂类 Agent**：让搜索类请求由专职 Agent 承接，
而不是落到 `general` 兜底池由通才 Agent 处理。

## 二、调研结论（2026-12-05 实测）

### 2.1 垂类 Agent 的载体是 App，不是「池 = Agent」

这是最容易误解的一点：**Agent 池不是「一个池对应一个 Agent」**，而是路由标签。
`AgentPoolService.collect()` 把**已发布的 App** 动态收集为候选，再按
`_match_candidate` 的规则匹配到池：

| 匹配优先级 | 依据 | semantic_score |
|---|---|---|
| 1 | `metadata.primary_pool` ∈ 请求池 | 1.0 |
| 2 | `capabilities` 命中查询 | 0.85 |
| 3 | `task_types` 命中查询 | 0.75 |
| 4 | `secondary_pools` ∈ 请求池 | 0.7 |
| 5 | name/description 文本含池名 | 0.5 |
| 6 | `primary_pool == "general"` | 0.2（backup） |
| 7 | 池名不可识别 | 0.1（`fallback_unknown_pool`） |

`AppConfig` 表字段：`preset_prompt` / `tools` / `skills` / `mcp_bindings` /
`agent_bindings` / `model_config` / `knowledge_base_ids` —— 这就是垂类 Agent 的能力面。

### 2.2 断链：`research` 池在 DB 里不存在

| 层 | 内容 |
|---|---|
| 迁移 `i5d6e7f8a9b2` seed 的池 | `general / coding / office / data / **research** / customer_service / internal_admin` |
| **DB 实际** | `tenant / general / code / translation / knowledge`（2026-07-24 被重写，仅 `tenant` 是 `is_system=True`） |
| `agent_pool_service._BUILTIN_AGENTS` | 有 `builtin:strong_reasoning` 且 `primary_pool="research"` |
| `agent_pool_entity.BUILTIN_AGENT_SUB_POOLS` | 也有 `research`（含 `task_keywords: ["调研","搜索","竞品","行业","报告"]`） |

后果：
1. `_match_candidate` 找不到 `research` 池 → 走 `fallback_unknown_pool` → **降级到 general**
2. `conductor_service._live_info_plan` 的 `pool = "research" if "research" in pools else "general"`
   → **永远回落到 general**（池不存在）
3. 所以搜索请求一直由通才 Agent 承接，没有垂类分工

### 2.3 现有搜索相关工具（供垂类 Agent 挂载）

| 工具 | 可用 | 说明 |
|---|---|---|
| `web_search` | ✅ | 统一搜索（博查后端），按次计费 |
| `web_extract` | ✅ | 读指定 URL 正文 |
| `arxiv_search` | ✅ | 学术论文（免凭证） |
| `wikipedia_search` / `wikipedia_summary` | ✅ | 维基（免凭证） |
| `browser_action` | ✅ | 浏览器交互（需 worker） |
| `youtube_search` / `newsapi_*` / `x_search` / `gaode_poi_search` / `github_*` | ❌ | 凭证缺失，**已被候选收集器过滤** |

## 三、设计

### 3.1 恢复 `research` 池（数据迁移）

新增迁移：`INSERT` 一条 `sub_pool_definition(pool_type='agent', name='research')`，
字段对齐 `agent_pool_entity.BUILTIN_AGENT_SUB_POOLS` 里的定义：

```python
{
    "name": "research",
    "label": "研究",
    "description": "搜索、行业研究、竞品分析、事实核实",
    "default_capabilities": ["research", "search"],
    "task_keywords": ["调研", "搜索", "搜一下", "查一下", "竞品", "行业", "报告",
                      "新闻", "热搜", "资讯", "事实核实", "最新"],
    "visible_to_user": True,
    "enabled": True,
    "is_system": True,
    "sort_order": 4,
}
```

**幂等**：`ON CONFLICT`（按 `pool_type+name` 唯一键）或先查后插。
**down_revision**：指向当前 head（提交前实测确认，避免悬空/多 head）。

### 3.2 创建搜索垂类 App

用 `app_config` 建一个「小钰搜索」App：

| 字段 | 值 | 理由 |
|---|---|---|
| `preset_prompt` | 搜索专用提示词（见 3.3） | 垂类 Agent 的核心差异 |
| `tools` | `["web_search", "web_extract", "browser_action"]` | 只挂检索必需，不挂无关工具 |
| `skills` | `[]` | 搜索不需要作业手册 |
| `model_config` | 继承默认（或指定 research 档） | 先不特化，避免依赖 |
| `retrieval_config` | 关闭（不查用户知识库） | 搜索任务是外部事实，不混入个人资料 |
| `long_term_memory` | 关闭 | 同上 |

**投递方式**：这一步涉及「写生产数据」，属于**需要用户确认的操作**。
计划先用**代码级 seed**（服务启动时 `ensure_*` 幂等创建，与
`PublicAIFeatureService.ensure_builtin_features()` 同模式），而不是直接 INSERT——
这样本地/生产都能自动获得，且不需要手改 DB。

### 3.3 搜索专用提示词（`system_prompts.yaml`）

新增 `search_agent_system_prompt`，与既有的 `freshness_policy` **互补而非重复**：

| 关注点 | 归谁 |
|---|---|
| 「什么时候必须检索」 | `freshness_policy`（既有） |
| 「搜索怎么做得好」 | **新增**：查询改写、多轮检索、来源交叉验证、时效性判断、失败不编造 |

内容要点：
- **先拆问题再搜**：把复合问题拆成 2–4 个独立检索点，分别查（不是一句话搜完）
- **查询改写**：把口语转成检索友好的短查询（「那个 AI 芯片的事」→「AI 芯片 最新进展 2026」）
- **交叉验证**：关键事实至少两个来源；单一来源要标注「单一来源」
- **时效标注**：每条结论标注「发布日期」；无法确定时说「未标注日期」
- **失败不编造**：检索为空/全失败时明确说明，给出可选的下一步（换关键词/换来源）
- **不滥用**：不需要实时的（定义/原理/公式）直接答，不消耗搜索额度

### 3.4 路由：搜索意图 → research 池

**现状**：`conductor_service._live_info_plan()` 已写 `pool = "research" if "research" in pools else "general"`。
**恢复池后自动生效**，无需改代码。但需补一条**契约测试**锁定这个行为。

另外 `_live_info_plan` 的 `complexity` 目前是 `simple`（news 类），
导致 `max_tool_count=3`。对搜索垂类偏低——建议**搜索类提到 `moderate`（6 个工具）**，
理由：搜索常需「搜索 + 读正文 + 浏览器」三件套，3 个名额刚好够但没余量。

### 3.5 垂类 Agent 与工具池的配合

搜索 Agent 的 `tools` 是**预挂载**（在 `app_config.tools` 里），
但仍会叠加 `build_tool_subset` 的动态选择。两者关系：

```
App.tools（预挂载，垂类 Agent 的能力基线）
  + build_tool_subset（按 query 动态补充）
  → RuntimeToolMountService.mount_tools 合并截断
```

需要确保**预挂载的检索工具不被动态选择挤掉**（合并顺序 `selected → prebound`，
预挂载排在后面）。方案：`required_capabilities` 已经由 ③ 的契约保证
`web_search` 钉最前，预挂载项靠 `RuntimeToolMountService` 的
`prebound_tools` 通道保留——需实测确认。

## 四、实施步骤

| # | 任务 | 交付物 |
|---|---|---|
| 1 | 恢复 `research` 池（幂等 seed + 迁移） | `sub_pool_definition` 有 research 行；`resolve_valid_agent_pools()` 含 research |
| 2 | 搜索专用提示词 | `system_prompts.yaml` 的 `search_agent_system_prompt` |
| 3 | 搜索垂类 App 幂等创建 | `SearchAgentSeedService.ensure_builtin_search_agent()` |
| 4 | `_live_info_plan` 的 complexity 提升 + 契约测试 | news 类 → `moderate`（6 工具） |
| 5 | 端到端实测 | 搜索请求命中 research 池、挂载搜索工具、`preset_prompt` 生效 |
| 6 | 文档同步 | `01-agent-tool-pool.md`、`03-orchestration-infra.md`、`docs/README.md` 如新增文档 |

## 五、验收标准（严格实测）

### 5.1 池恢复

| 检查 | 期望 |
|---|---|
| `resolve_valid_agent_pools()` | 含 `research` |
| `AgentSubPoolRegistry().get_pool("research")` | 返回 research 定义（不是 general 回落） |
| `_match_candidate(builtin:strong_reasoning, ["research"], "")` | `match_reason == "primary_pool:research"` |

### 5.2 路由

| 查询 | 期望 |
|---|---|
| 看看今天的热搜 | `ConductorPlan.agents[0].agent_pool == "research"` |
| 今天上海天气怎么样 | 同上 |
| 帮我调研一下竞品 | 同上（`task_keywords` 命中） |
| 帮我写个快速排序 | `agent_pool == "code"`（不受影响） |
| 你好 | 不进入 research 池 |

### 5.3 工具挂载

| 查询 | 期望 selected 含 |
|---|---|
| 看看今天的热搜 | `web_search`（且排第 1） |
| 帮我查一下最新的 iPhone 价格 | `web_search` 第 1，无关技能 ≤ 1 |

### 5.4 回归

全量回归 `test/internal/core/agent/` + `test/internal/service/` 全绿。

## 六、风险

| 风险 | 缓解 |
|---|---|
| 新增池破坏现有 5 个池的路由 | 只**新增**不修改；`normalize_pool_name` 对未知池仍回落 general |
| 垂类 App 抢走 general 的普通请求 | `primary_pool="research"` 只在请求池含 research 时匹配（`_match_candidate` 规则 1）；普通请求池不含 research → 不受影响 |
| App seed 在本地/生产不一致 | 用 `ensure_*` 幂等模式，与 `PublicAIFeatureService.ensure_builtin_features()` 同源 |
| 搜索 Agent 提示词与 `freshness_policy` 冲突 | 分工明确：前者管「怎么搜」，后者管「何时必须搜」；在 prompt 里显式说明 |
| complexity 提升导致成本上升 | 只对 `news`/`search` 类提升到 moderate（6 个工具），`time`/`fresh_domain` 保持 simple |

## 七、不做的事

- **不改现有 5 个池的定义**（`tenant/general/code/translation/knowledge`）
- **不新建第二套 Agent 路由**：复用 `ConductorService.plan` + `AgentPoolService`
- **不为搜索单独写一套工具选择**：复用 `build_tool_subset`（含 ③ 契约）
- **不上线前直接改生产 DB**：走幂等 seed
