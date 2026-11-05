# API 工具凭证并入模型池 KEY 池实施计划

> 状态：**R1–R3 与按次计费已落地（2026-11-05）**；R4 工具页凭证入口改造待做
> 背景：管理员反馈「API 工具管理的凭证配置栏位」设计不合理——绕过计费、系统存在两套 key 池与配置表，应并入模型池管理。

## 落地记录（2026-11-05）

| 项 | 状态 |
|---|---|
| 迁移 `b8c9d0e1f2a4` | 已执行：`model_pool_config.scope/account_id/resource_config`、`model_key_config.credential_schema/credentials_encrypted`、`api_tool_provider.resource_id` |
| 资源类型 | `ModelType.API_TOOL` + `MODEL_TYPES` + 前端类型/i18n 已加 `api_tool` |
| 凭证同步 | `ApiToolResourceService.sync_provider_resource` 在创建/编辑时写资源池行 + KEY 行；掩码/空值沿用原密文 |
| 运行时 | `resolve_header_map` 优先 KEY 池、旧 `headers` 双读兜底；三个构造点（助手/App/工作流）已切换 |
| 计费 | `ApiToolBillingService.charge_api_tool`：成功调用后按次扣费 + `billing_usage_event(source_type='api_tool')`；无账号/无定价行/不可计费时跳过 |
| 回归 | 196 个后端用例通过（API 工具/搜索/模型池/类型一致性/迁移图/助手/Agent） |
| R4 已落地 | 模型池按资源类型分页签：模型配置只列模型类资源、新增「API 工具」Tab（工具名/认证头/凭证状态）、Key 管理只保留「模型池 / API 工具」两个页签（搜索归模型池）、统计卡片按类型拆分；api_tool 行不再混排进模型列表 |
| 供应商页结论 | **API 工具不需要填写模型供应商**：`model_provider_config` 是模型/搜索的协议与 base_url 维度，API 工具的「供应商」就是工具自身的 OpenAPI server；因此供应商页不加入 API 工具，避免再造一个不填的必填项 |
| 仍未做 | 工具页凭证栏位彻底替换为「选择已有资源 / 新建 KEY」的选择器（当前是提示 + 自动同步） |

## 1. 结论先行

**方向成立，但不能把 `api_tool_provider` 整表或整个凭证 UI 搬进模型池。** 正确做法是：

- 保留 `api_tool_provider` 作为「工具定义 + 非敏感请求头」的归属；
- 只把「需要轮换/熔断/额度的 secret」存进 `model_key_config`（模型池唯一 KEY 池）；
- API 工具通过 `credential_key_id` 绑定 key 池的一行，运行时统一走 KEY 池 resolver；
- 计费按 `model_pool_config` 的按次定价行 + `billing_usage_event(source_type='api_tool')` 接线。

## 2. 现状（代码实测）

| 事实 | 证据 |
|---|---|
| API 工具凭证存在 `api_tool_provider.headers`（JSONB，多键值，加密存储） | `internal/model/api_tool.py:39` |
| 运行时直接解密 headers 并 `requests.request`，不经模型池 | `api_tools/providers/api_provider_manager.py:32-55` |
| API 工具调用**不写** `billing_usage_event`，只写审计与 `tool_usage_daily` | 全仓负向搜索；`tool_invocation_audit_service.py` |
| 全仓只有 1 处解密使用该 headers | `api_provider_manager.py:32-35` |
| 3 处把 headers 塞进 ToolEntity | `tool_node.py:92`、`app_config_service.py:721`、`assistant_agent_service.py:2672` |
| 模型池 KEY 池有额度/熔断/过期/轮换，但 `select_key` 必须先有 `model_pool_config` 行 | `runtime_model_pool_service.py:375-400` |
| 2026-10-10 已决策「业务表保留凭证列，不建中心 vault」 | `docs/superpowers/plans/2026-10-10-search-provider-federation.md:265-287` |

**额外缺陷（P0）**：编辑 API 工具时，详情接口返回的是掩码值（如 `sk-a****wxyz`），表单原样回填并在保存时再次加密 → **编辑一次就覆盖真实密文**。证据：`api_tool_service.py:505-506`（脱敏）→ `ToolsView.vue:358-361`（回填）→ `api_tool_service.py:543`（加密保存）；`encrypt_headers` 只跳过 `gAAAAA` 前缀，不识别掩码。

## 3. 为什么不整表合并

| 约束 | 说明 |
|---|---|
| 表职责不同 | `api_tool_provider` 还承载 OpenAPI schema、图标、描述、工具定义；模型池表无法表达 |
| 命名空间不同 | API 工具名按 account 局部唯一；模型池 `provider` 是全局字符串，直接合并会串号 |
| 凭证形态不同 | headers 可能是多字段互补（app_id + secret_key）、OAuth、query key、HMAC；KEY 池一行一个 secret |
| 非敏感头 | `Content-Type`/`Accept`/`X-Org-Id` 不属于密钥，搬进 KEY 池会污染 |
| base_url 语义不同 | OpenAPI `servers` + 每操作 URL ≠ provider 级 `default_base_url` |
| 历史决策 | 中心 vault 反模式已被明确否决；本次只合并 **secret 层**，并登记原因 |

## 4. 方案

### 4.0 方向升级（2026-11-05 追加）：模型池扩展为「可调度资源池」

管理员进一步提出：与其维护两套体系，不如**扩展模型池 + KEY 池，让它承载后续所有可调度资源的管理**。评估结论：**可行，且已有先例**——`model_type='web_search'` 的搜索供应商就是同构实现：

| 层 | 搜索供应商（现成） | API 工具（目标） |
|---|---|---|
| 资源定义 | `model_pool_config(model_type='web_search')` | `model_pool_config(model_type='api_tool')` |
| 密钥 | `model_key_config` | 同一 KEY 池 |
| 执行 | `web_search.SEARCH_PROVIDER_ADAPTERS` | `api_provider_manager` + `resource_config` |
| 计费 | `PricingEngine.plan_usage(quantity=1)` | 同一引擎 |
| 开关 | `public_ai_feature_config(feature_key='web_search')` | `feature_key='api_tool'` |

要真正承载「后续管理调度」，模型池还需补三个缺口：

1. **作用域**：`model_pool_config` 目前是全局资源，没有 `account_id`/`scope`；API 工具有账号级私有工具。需要加 `scope`（`platform`/`account`）+ `account_id`，调度时按作用域过滤。
2. **多字段凭证**：`model_key_config` 是「一行一个 secret」；API 工具可能需要 `app_id + secret_key`、`base_url + token`。需要加 `credential_schema`（字段名/顺序/是否敏感）与 `credentials_encrypted`（JSONB，逐字段加密），旧 `key_value_encrypted` 保留为单字段快捷路径。
3. **资源定义**：`model_provider_config` 只有 `default_base_url`/`extra_headers`；API 工具需要 OpenAPI schema、每个操作的 URL/method、非敏感 header。需要加 `resource_config`（JSONB），或保留 `api_tool_provider` 作为 `resource_config` 的存储、模型池只做 `resource_id` 关联。

补齐后，`RuntimeModelPoolService` 泛化为 `RuntimeResourcePoolService`：`select_key` / `record_key_failure` / `record_key_success` 对所有资源类型一致（额度/熔断/过期/轮换），计费统一 `PricingEngine` + `billing_usage_event`；新增资源类型只需加 `resource_kind` 枚举 + 执行适配器，不再新建凭证表。

**分期（替代原 P1/P2）**：

- **R1**：`model_pool_config` 加 `scope`/`account_id`/`resource_config`；`model_key_config` 加 `credential_schema`/`credentials_encrypted`；`MODEL_TYPES` 增 `api_tool`；迁移与兼容旧单 secret。
- **R2**：`RuntimeResourcePoolService` 统一调度 + 计费内核（`charge_api_tool`）。
- **R3**：`api_tool_provider` 迁移为资源池行（工具定义进 `resource_config`，凭证进 KEY 池），旧 headers 退役；三个工具构造点改走资源池 resolver。
- **R4**：前端模型池按 `resource_kind` 分 Tab（模型 / 搜索 / API 工具 / 内置工具…），工具页只保留「选择资源」入口。
- **R5（可选）**：内置工具、MCP、CLI 按同一模型接入；`builtin_tool_provider.credentials` / `mcp_provider.headers` / `cli_provider.env` 逐步收敛。

**风险**：`model_key_config` 的「单 secret」假设遍布 LLM/搜索/embedding/rerank 路径，多字段扩展必须保持旧字段兼容；模型池全局 vs 账号作用域要在所有查询点加过滤；模型池页面要分 Tab，避免非模型资源污染现有模型下拉。

---

### P0 先修掩码缺陷（独立于合并）

- 详情接口返回 `headers` 时标记「已配置」而不是可回填的值；前端编辑时**不把掩码值放进表单提交**；
- 服务端更新时对「掩码形态的值」拒绝加密写入（防御性校验），只接受 `value_changed=true` 的键。

### P1 凭证并入 KEY 池

数据模型：

- `api_tool_provider` 新增：
  - `credential_key_id`（UUID nullable，FK `model_key_config.id`）
  - `auth_header_name`（默认 `Authorization`）
  - `auth_value_prefix`（如 `Bearer `）
  - `credential_mode`（`none`/`key_pool`/`inline`，inline 仅用于迁移期旧数据）
- `model_key_config` 不新增列；API 工具 key 用 `provider='api_tool:<provider_uuid>'`、`model_id=NULL`，`key_alias` 存工具名便于识别。
- 迁移：把 `api_tool_provider.headers` 中的认证头迁到 key 池并回填 `credential_key_id`；非敏感头保留；旧 headers 列保留只读，不再作为主路径。

运行时：

- 新增 `ApiToolCredentialResolver`（唯一入口）：给定 provider，返回 `header_map`：
  - 有 `credential_key_id` → 从 KEY 池解密该 key，拼 `auth_header_name` + prefix；
  - 否则回退旧 `headers`（迁移期）；
- `ApiProviderManager` 改为接收已解析 header map；失败按 401/403/429/5xx 调 `record_key_failure`，成功 `record_key_success`；
- 三个构造点改为只传 `provider_id`（不传明文 headers）。

前端：

- API 工具创建/编辑弹窗：移除自由 headers 表，改为「认证头名 + 凭证（选择已有 key / 新建）」+「非敏感请求头」两个区块；
- 模型池管理页新增「API 工具凭证」区（按 `api_tool:` provider 过滤），复用现有 KEY 池列表/额度/熔断状态；
- 编辑时凭证只显示「已配置 + 替换/清除」，绝不回填掩码。

### P2 计费接线

- 每个 API 工具 provider 建 `model_pool_config` 定价行（`model_type='api_tool'`、`pricing_mode='per_call'`、`price_per_call`/`cost_per_call`）；
- 工具构造时注入 `account_id`/`task_id`；
- 新增 `charge_api_tool`：`PricingEngine.plan_usage(model_id, quantity=1)` → `CreditService.consume_units` → 写 `billing_usage_event(source_type='api_tool')`；
- 幂等键 `uuid5(task_id:api_tool:provider:tool:params_hash)`；失败不计费但记 key 失败。

## 5. 分期与验收

| 阶段 | 内容 | 验收 |
|---|---|---|
| P0 | 掩码缺陷修复 | 编辑保存后原凭证仍可用；不再出现「掩码密文」 |
| P1 | 数据模型 + resolver + 三个构造点 | 新建 API 工具凭证存 KEY 池；运行时取到正确 header；模型池页可见 |
| P2 | 计费接线 | API 工具调用产生 `billing_usage_event`，额度扣减与搜索一致 |
| P3 | 文档、i18n、测试、迁移守卫 | 文档登记「只合并 secret 层」的原因；回滚脚本可用 |

## 5.1 孤儿清理事故记录（2026-11-05）

- 清理前未导出 `model_pool_config(model_type='api_tool')` + `model_key_config` 的名单，只记录了数量（20 条），导致事后无法完整还原「被清理的孤儿对应哪些工具名」。
- 核查结论：这些孤儿对应的 `api_tool_provider` 在清理前已是 0 条（工具本身已不存在、无法运行）；`audit_log` 在 2026-10-07~11-05 的 2242 次工具调用中没有任何 API 工具，`routing_log.tool_candidates` 也没有 `api_tool` 候选，因此**没有正在使用的 API 工具被误删**。
- 规范：此后清理资源必须先把待删行的 `id/provider/model_name/key_alias` 导出为快照（写入 `docs/research/` 或日志），再执行删除。

## 6. 风险

1. **迁移期双读**：旧 headers 与新 key 池并存，必须 dual-read 且上线后观察一个版本再删旧路径。
2. **回收站快照**：`recycle_bin_handlers` 会序列化 `api_tool_provider` 全列（含 headers）；迁移后恢复可能写回旧 headers，需要同步处理。
3. **多字段凭证**：P1 只支持「单 secret + 前缀」；app_id+secret 类工具保留 inline 模式，不强行合并。
4. **命名空间**：必须用 `api_tool:<uuid>`，不能用工具名（按账号局部唯一会串号）。
5. **删除级联**：删除 provider 时绑定 key 需标记 disabled 或一并回收，避免孤儿 key。
