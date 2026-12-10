# 搜索端点迁移到 API 工具域（配置池 / 凭证池 / 计费池）

- 状态：**已实现**（2026-12-10）
  - 任务 1–4（表结构 / 迁移 / 执行层 / 计费）：`0ba5c5ca`
  - 资源池重命名（C）：`5d7bfb50`（表 `model_pool_config` → `resource_pool_config`）
  - 资源域拆分（A）：`e89a22a4`（模型池页只列模型类 + 工具页按次改价）
  - 收编别名与模块改名：随「收尾」提交（`ModelPoolConfig` → `ResourcePoolConfig`，
    `model_pool_entity.py` → `resource_pool_entity.py`，别名已删除）
- 提出背景：新接入 DeepSeek 主力搜索端点后，搜索供应商仍出现在「公共 AI 配置」板块（`public_ai_feature_config.web_search`），
  与「公共 AI 配置 = 给 AI 功能绑定 LLM 模型」的语义冲突；未来每加一个搜索端点都会污染该板块。

## 1. 现状（代码核实，非文档转述）

| 层 | 搜索（现状） | API 工具（现状） | 是否已统一 |
|---|---|---|---|
| 配置承载 | `model_pool_config`（`model_type='web_search'`，含 `priority`/`price_per_call`/`pricing_mode`） | `api_tool_provider`（供应商）+ `api_tool`（端点：url/method/parameters） | **否**（两张表两套语义） |
| 凭证 | `model_key_config`（`provider='bocha'/'deepseek'`，`resource_kind='web_search'`） | `model_key_config`（`provider='api_tool:<tool_id>'`），admin 入口 `ApiToolCredentialPanel.vue` | **是**（同一张 KEY 池表） |
| 计费内核 | `charge_search()` → `charge_resource()` | `charge_api_tool()` → `charge_resource()` | **是**（同一本账 `billing_usage_event`） |
| 计费价格来源 | 资源行 `model_pool_config.price_per_call` | `api_tool.resource_id` → 同一张资源行 | **是** |
| 执行 | `web_search.py::SEARCH_PROVIDER_ADAPTERS`（7 家：bocha/deepseek/ddgs/brave/exa/tavily/serpapi） | `ApiProviderManager` 纯 HTTP（url+method+params） | **否**（搜索需专用适配器归一化响应） |
| admin 入口 | ①「公共 AI 配置」绑 `web_search`（开关/计费）②「模型池」按 `web_search` 类型筛选 | 「API 工具」页 + 凭证面板 | **否** |

已存在的搜索端点点位：`model_pool_config` 里 7 行 `model_type='web_search'`，其中 **`bocha`（tier 1）与
`deepseek/web-search`（tier 0，2026-12 新加的主力端点）为 `active`**，其余 disabled。

## 2. 目标形态

搜索 = API 工具域的一个**引擎子类**，同时保留「响应归一化必须由专用适配器完成」这一事实：

```
api_tool_provider（供应商：bocha / deepseek …）
   └── api_tool（端点行，新增 engine='search' + adapter_key='bocha'）
         ├── 凭证：model_key_config(provider='api_tool:<tool_id>')  ← 复用 ApiToolCredentialPanel
         ├── 价格：resource_id → model_pool_config(price_per_call/pricing_mode='per_call')  ← 复用按次计价
         └── 执行：engine='search' → SEARCH_PROVIDER_ADAPTERS[adapter_key]（现有 7 个适配器原样复用）
计费：charge_api_tool()（统一薄封装，取代 charge_search）
对外工具名：仍为 `web_search`（不改名 → freshness_policy / retrieval_budget / user_progress / failure_policy 零改动）
公共 AI 配置：不再出现 web_search（删除该 feature 行并从 `_BUILTIN_FEATURES` 移除）
```

**不做的事**（明确边界）：
- 不把搜索做成纯通用 HTTP 工具：响应归一化（bocha 的 `webPages.value`、deepseek 的 `results` 等）必须由适配器完成，
  交给模型自己解析各家 JSON 不可接受。
- 不动 `deepseek_web_search`（模型内置 server-side tool）：那是「模型能力标签」路径，与外部搜索端点无关。
- 不写旧数据兼容分支（离线开发模式）：迁移脚本一次性搬完，旧行定向删除/下线。

## 3. 任务拆分（每个可独立提交 + 独立测试）

| # | 任务 | 改动文件（预期） | 验收 |
|---|---|---|---|
| 1 | `api_tool` 增 `engine`（默认 `'http'`）+ `adapter_key`（默认 `''`）+ 迁移 | 迁移脚本、`api_tool_entity.py`、admin schema | 迁移可升降级；既有 2 个示例工具不受影响（engine=http） |
| 2 | 搜索供应商迁移脚本：7 家 → `api_tool_provider` + `api_tool`（`engine='search'`，`adapter_key`=provider 名）；KEY 池行 `provider` 改 `api_tool:<id>`；保留资源行 | 一次性迁移脚本（不进主流程） | 迁移后 `web_search` 工具在旧代码路径下等价可用 |
| 3 | 执行层：`web_search.py` 候选来源从 `search_provider_service.list_candidates()`（读模型池）改为读 `api_tool(engine='search')`；降级链按 `priority` | `web_search.py`、`search_provider_service.py`（改为工具域读取） | 适配器单测沿用；降级链矩阵测试（首选失败→次选成功） |
| 4 | 计费：`charge_search` → `charge_api_tool`；`feature_billable()` 改为「资源行 `price_per_call>0` 即计费」 | `search_provider_service.py`、`web_search.py` | 零结果不计费；幂等键不重复扣；`billable` 开关语义不变 |
| 5 | 下线公共 AI 配置的 `web_search`：删除 `_BUILTIN_FEATURES` 条目 + 迁移删该行 + 前端接口过滤 `deprecated` | `public_ai_feature_service.py`、迁移、`PublicAIFeatureConfigView.vue` | 公共 AI 配置页不再出现搜索；其余 feature 不受影响 |
| 6 | admin UI：API 工具页展示 `engine='search'` 端点（标签 + 适配器名）；凭证面板可选搜索工具 | `ToolsView.vue`、`ApiToolCredentialPanel.vue` | 两个搜索端点可见、可配 key、可按次设价 |
| 7 | 文档与守门：`docs/prd/modules/01-agent-tool-pool.md` 搜索章节改「API 工具域」；`docs/README.md` 如有新文档同步 | 文档 | 文档与代码一致 |

## 4. 迁移与回滚

- **迁移幂等**：按 `(provider name, adapter_key)` upsert `api_tool`；重复执行不产生副本。
- **保留资源行**：`model_pool_config(model_type='web_search')` 不删——它们是计价资源行（`api_tool.resource_id` 指向），
  删除会丢价格与历史对账关联；仅在 admin「模型池」页把 `web_search` 类型从筛选列表移除（入口迁移完成后）。
- **回滚**：任务 2 的迁移提供 `downgrade` 恢复 KEY 池 `provider` 归属；执行层回退只需还原任务 3/4 两处提交。
- **无停机**：执行层任务 3 完成后，旧 `model_pool_config` 读取路径即失效，因此 2→3→4 必须**连续发布**（本地为一次性完成）。

## 5. 风险

| 风险 | 处置 |
|---|---|
| `web_search` 工具名若变 → 多处硬编码失效（freshness/retrieval/进度/失败策略） | **工具名不变**，迁移只改配置来源 |
| 两个搜索端点同时 active 时降级顺序变化 | 迁移时按现 `priority` 写入 `api_tool` 排序字段（沿用 priority 语义） |
| admin「模型池」页仍有 `web_search` 筛选，用户误以为还要在那配 | 任务 7 在模型池页对 `web_search` 类型加「已迁移至 API 工具」提示（或直接隐藏） |
| `public_ai_feature_config.billable` 被其它代码引用 | 任务 4 先全仓搜 `feature_billable('web_search')` 调用点，逐个改为资源行判断 |

## 6. 需要确认的决策

1. **本轮范围**：一次做完任务 1–7（约半天），还是先做 1–4（让搜索彻底走工具域凭证与计费）、5–6 的 UI 收尾下一轮？
2. **DeepSeek 主力端点**：迁移后保留 `bocha` 作为降级备份，还是只留 DeepSeek 单端点？
3. `api_tool.engine` 字段命名是否接受（备选：`executor` / `kind`，与既有 `executor_type` 命名保持一致的话可用 `executor_type`）。
