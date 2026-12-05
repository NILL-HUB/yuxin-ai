# 工具池结构缺陷根治（2026-12-05）

## 一、问题陈述

用户质疑：「为什么 226 个工具会全部进指挥官派发后的 Agent 工具池列表？子池分类没生效，
进列表之前的语义筛选也没生效，不然就算按 80 个排名名额进 Agent 工具列表，
在不到 20 个的搜索工具面前，也不可能被挤出去导致不可用。」

实测确认：**这不是单点 bug，是四个结构性缺口叠加**。

## 二、实测数据（2026-12-05）

### 2.1 候选池构成

```
261 个候选 = skill 135 + builtin 80 + mcp 45 + knowledge 1
```

全部由 `ToolCandidateCollector.collect(account_id)` 一次性收集，**不做池过滤**。

### 2.2 `web_search` 的向量排名

| 查询 | 相似度 | 全局排名 | top80 门槛 | 差距 |
|---|---|---|---|---|
| 看看今天的热搜 | 0.4715 | 91 / 261 | 0.4755 | **0.0040** |
| 今天上海天气怎么样 | 0.4339 | 115 / 261 | 0.4483 | 0.0144 |

### 2.3 全局 top80 的来源分布（关键证据）

| 查询 | mcp | skill | builtin | knowledge |
|---|---|---|---|---|
| 看看今天的热搜 | **36** | 28 | **16** | 0 |
| 今天上海天气怎么样 | 28 | 29 | **23** | 0 |

**第三方工具（mcp + skill）占掉 60% 以上名额，builtin 只剩 16~23 个位子。**

### 2.4 builtin 内部排名

| 查询 | web_search 在 builtin 内排名 | builtin 总数 |
|---|---|---|
| 看看今天的热搜 | **19** | 80 |
| 今天上海天气怎么样 | **42** | 80 |

**关键洞察**：如果在 builtin 内部取前 20，第一个查询能进；第二个仍不行。
所以配额不是万灵药，还需要能力域收敛。

### 2.5 死载荷证据

| 机制 | 代码位置 | 状态 |
|---|---|---|
| `tool_pool` / `agent_pool` 过滤参数 | `CrossPoolToolSubsetBuilder.build()` | 唯一生产调用点 `orchestrator_service.py:563` **两个参数都没传** |
| `allowed_agent_pools` 元数据 | 261/261 候选 | **全部为 `[]`**（空 = 不限制） |
| `required_capabilities` | Conductor 写入 `['web_search']` | `build_tool_subset(account_id, query, max_tools)` **签名不接收**；`build_ranked_subset` 三处调用均未传 |

### 2.6 凭证缺失工具：**已实现，无需修复**

> 初版计划把这一项列为缺口，是审计口径错误：审计脚本查的是 DB 原始状态
> （`builtin_tool.enabled`），没有查**收集器过滤后**的结果。

`_collect_builtin_tools()` 已有过滤（`tool_inventory_service.py:406-413`）：

```python
if (
    provider.get("has_credential_requirements")
    and str(provider.get("credential_status") or "ready") == "not_configured"
):
    continue
```

**实测确认（2026-12-05）**：10 个凭证缺失的工具**全部不在候选池**（含
`youtube_search` / `newsapi_*` / `x_search` / `gaode_poi_search` / `github_*`），
4 个有凭证的（`web_search` / `web_extract` / `arxiv_search` / `wikipedia_search`）正常保留。

所以**④ 不做**，此项已闭环。

## 三、根因判定

**「补丁组成的轮胎」**：工具池治理的骨架（参数、元数据字段、过滤器）全都建了，
但**没有任何一条调用链真正把它们接起来**。判定依据：

| 测量项 | 结果 |
|---|---|
| 是否已有核心能力层 | `ToolPolicyFilter` 存在且有 7 条规则，但 `agent_pool` 参数永远为 None |
| 补丁密度 | 3 处独立缺口（池过滤/契约/配额），每处都是「实现了但没接线」 |
| 入口是否统一 | 候选收集只有 1 个入口（好），但**没有任何收窄环节** |
| 是否有平行机制 | 有：`_ensure_retrieval_tool` 是绕开池机制的旁路兜底 |

**处置**：不是推倒重建，而是**把已有骨架接通**（补洞口）。骨架本身设计合理，
缺的是接线。但需新增一层「来源配额」，这是骨架里原本缺失的环节。

## 四、修复方案（三项，按依赖顺序）

### ③ 接上 `required_capabilities` 契约

**位置**：`OrchestratorService.build_tool_subset()` 签名 + `ToolSelectorService`。

**实现**：
1. `build_tool_subset(account_id, query, max_tools, required_capabilities=None)`。
2. 调用点从 `decision.agent_subset["selected_agents"][0]["required_capabilities"]` 取值。
3. 传入 `select_tools_with_ranking(..., required_capabilities=[...])`。
4. `_narrow_candidates_by_vector()` 增加 `required_capabilities` 参数：
   **命中必备能力的候选免于缩窄**，直接进 narrowed 列表。
5. `_ensure_retrieval_tool()` 改为优先按 `required_capabilities` 判定
   （`required_capabilities` 为空时才回退到 `classify_freshness`）。

**为什么这能修根因**：指挥官说「必须有 web_search」时，`web_search` 不再参与
261 个候选的余弦竞争，直接保送进 LLM 可见集。这比"从 261 里硬取"更符合契约。

**测试**：`test_tool_pool_structural_fix.py::TestRequiredCapabilitiesContract`

### ① 让 `agent_pool` 真正传入 `build_tool_subset`

**位置**：`OrchestratorService.build_tool_subset()` + 调用点。

**实现**：
1. `build_tool_subset(..., agent_pool: str | None = None)`。
2. 调用点从 `decision.agent_subset["selected_agents"][0]["agent_pool"]` 取值。
3. 传给 `tool_subset_builder.build(account_id, agent_pool=agent_pool)`。
4. `ToolPolicyFilter` 的既有规则 `agent_pool_not_allowed` 因此真正生效。

**注意**：现有 5 个 Agent 池是 `tenant/general/code/translation/knowledge`，
**没有 `research`**。但 `conductor_service._live_info_plan` 里写的是
`pool = "research" if "research" in pools else "general"`，会正确回退到 `general`。

**风险**：如果某个工具的 `allowed_agent_pools` 已填写但填错，会突然被过滤掉。
实测当前 261 个候选**全部为空数组**，所以此改动**当前不改变任何行为**——
它是为 ② 铺路。这点必须在文档中写明，避免误以为它能立刻减少候选数。

**测试**：`test_tool_pool_structural_fix.py::TestAgentPoolPlumbing`

### ② 能力域配额（替代「填写 allowed_agent_pools」）

**为什么改设计**：调研发现 `allowed_agent_pools` 不适合作为解法：
- Agent 池只有 5 个（tenant/general/code/translation/knowledge），**没有搜索/研究池**
- `capabilities` 字段有 **126 种取值**、135 个技能**全为空**，无法作为能力域
- 如果硬填 `allowed_agent_pools`，等于要重新设计一套池分类，改动面过大

**改用「来源配额」**：向量缩窄时**按 source_type 分配名额**，而不是全局取前 80。

**实现**（`_narrow_candidates_by_vector`）：
```python
# 全局 top_k 改为按来源配额分配：保证每种来源都有发言权，
# 避免第三方工具（mcp/skill）占满名额把 builtin 挤出去。
_SOURCE_QUOTA_RATIO = {
    "builtin": 0.40,      # 80 个候选 → 32 个名额
    "skill": 0.30,        # 135 个 → 24 个
    "mcp": 0.30,          # 45 个 → 24 个
}
```
配额内按相似度取，未用满的名额回流给其他来源（避免小来源浪费）。

**实测预期**（基于 2.4 数据）：
- 「看看今天的热搜」：builtin 内 `web_search` 排 19 → **进入 32 个名额内** ✅
- 「今天上海天气怎么样」：builtin 内排 42 → **32 个名额仍进不去** ❌

**所以 ② 必须与 ③ 配合**：③ 让「必备能力」免于缩窄，② 让「非必备但相关的工具」
有公平竞争机会。单独做 ② 不够。

**测试**：`test_tool_pool_structural_fix.py::TestSourceQuotaAllocation`

## 五、验收标准（严格实测）

### 5.1 单元测试

| 测试文件 | 覆盖 |
|---|---|
| `test_tool_pool_structural_fix.py` | 四项各自的单元行为 |
| `test_tool_selector_service.py` | 既有 92 条必须全绿（不得回归） |
| 全量回归 | `test/internal/core/agent/` + `test/internal/service/` |

### 5.2 端到端实测（真实 261 候选，非 mock）

| 场景 | 修复前 | 验收标准 |
|---|---|---|
| 看看今天的热搜 | web_search 排第 91，靠兜底进 | **必须有 web_search，且不依赖兜底**（reason 为 `keyword_hit` / `llm` / `required_capability`，不是 `freshness_forced`） |
| 今天上海天气怎么样 | 排第 115 | 同上 |
| 帮我查一下最新的 iPhone 价格 | 6 个名额里 5 个垃圾 | **无关技能占比 ≤ 1/3** |
| 帮我写个快速排序 | 无 web_search（正确） | **仍无 web_search**（不得过度召回） |
| 你好 / 谢谢 | 跳过工具选择 | **仍跳过** |
| 凭证缺失工具 | 进池 | **不进候选池** |

### 5.3 数据指标

| 指标 | 修复前 | 目标 |
|---|---|---|
| 候选池总数 | 261 | **减少 7 个**（凭证缺失）→ 254 |
| top80 中 builtin 占比 | 16~23 | **≥ 30**（配额生效） |
| 搜索场景无关工具占比 | 5/6 | **≤ 2/6** |
| `required_capabilities` 消费点 | 0 | **≥ 1** |

## 六、实施顺序与提交

| # | 任务 | 提交信息 |
|---|---|---|
| 1 | ③ required_capabilities 契约 | `fix(tools): 接上 required_capabilities 契约，必备工具免于向量缩窄` |
| 2 | ① agent_pool 接线 | `fix(tools): agent_pool 真正传入 build_tool_subset（为池过滤铺路）` |
| 3 | ② 来源配额 | `feat(tools): 向量缩窄按来源配额分配名额，修复 builtin 被第三方工具挤占` |
| 4 | 端到端实测 + 文档 | `docs(tools): 工具池结构修复的实测数据与架构同步` |

## 七、风险与回滚

| 风险 | 缓解 |
|---|---|
| ① 传入 `agent_pool` 后某工具突然不可见 | 实测当前 261 个候选 `allowed_agent_pools` 全为空 → **当前行为不变**；② 不依赖它 |
| ② 配额导致某来源工具被系统性排除 | 配额按 `top_k × ratio` 计算但**未用满的名额回流**；且 `required_capabilities`（③）保送必备工具 |
| ④ 凭证探测失败误杀工具 | `dependency_status` 既有 fail-open 语义（失败→`ready`），且按 provider 缓存 |
| 兜底 `_ensure_retrieval_tool` 与 ③ 功能重叠 | ③ 生效后兜底降级为「③ 未给出必备能力时的安全网」，保留但不作为主路径；在文档中标注 |

## 八、不做的事

- **不新建第二套工具池分类体系**：复用既有 `tool_pool` / `agent_pool` / `source_type`
- **不重写 `ToolRanker`**：它做的是「同一批候选里排序」，配额在它之前
- **不改 Agent 池定义**：5 个池够用，问题是工具没填 `allowed_agent_pools`，而 ② 改用来源配额绕开这个缺口
- **不删除 `_ensure_retrieval_tool`**：保留为安全网（详见风险表最后一行）
