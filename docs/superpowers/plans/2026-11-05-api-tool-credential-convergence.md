# API 工具凭证并入模型池 KEY 池实施计划

> 状态：**实施中**（2026-11-05）
> 背景：管理员反馈「API 工具管理的凭证配置栏位」设计不合理——绕过计费、系统存在两套 key 池与配置表，应并入模型池管理。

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

## 6. 风险

1. **迁移期双读**：旧 headers 与新 key 池并存，必须 dual-read 且上线后观察一个版本再删旧路径。
2. **回收站快照**：`recycle_bin_handlers` 会序列化 `api_tool_provider` 全列（含 headers）；迁移后恢复可能写回旧 headers，需要同步处理。
3. **多字段凭证**：P1 只支持「单 secret + 前缀」；app_id+secret 类工具保留 inline 模式，不强行合并。
4. **命名空间**：必须用 `api_tool:<uuid>`，不能用工具名（按账号局部唯一会串号）。
5. **删除级联**：删除 provider 时绑定 key 需标记 disabled 或一并回收，避免孤儿 key。
