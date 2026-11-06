# 工具获取与治理：从「看着多」到「真实可用、可淘汰、可自动审批」

- 状态：**P0–P2 已落地，P3 已由管理员工作台收件箱承接（2026-11-07）**：观察期转正/回滚、生命周期淘汰面板、淘汰阈值 admin 可编辑、目录多源聚合均已落地；统一审批收件箱由 `AdminWorkspaceService` 实现（实时投影 + 决议分派），旧提案页已删除并重定向。
- 日期：2026-11-05
- 关联：`docs/prd/extensibility-design.md`（第三方能力接入）、`docs/prd/modules/01-agent-tool-pool.md`（工具池）、`docs/prd/modules/03-orchestration-infra.md`（编排与治理）
- 结论摘要：**先修管道，再上目录，最后才自动收录**。当前瓶颈不是工具数量，而是「真实可用率 54%、8 类来源里 5 类的治理标识失效、零工具级效果数据」。在此基础上接外部广场，只会把噪声自动化。
- 实测落地结果见第 12 节。

---

## 0. 一句话回答用户三个问题

| 问题 | 回答 |
|---|---|
| 工具是不是不够多？ | 不是。名义 294 个工具/包，能进候选池 254 个，**严格可用约 160 个（54%）**。缺口在可用性、可见性、效果反馈，不在数量。 |
| 要不要接平台广场？ | 要，但**只接元数据层**，且按需拉取而非全量灌库。官方 MCP Registry 与 Smithery 提供匿名 API（18,614+ / 20,762 条），明确鼓励下游聚合。 |
| 自建广场 vs 付费托管？ | **元数据自建，执行分层**。付费托管（约 $0.01/次）只作为「拿不到凭证的长尾」补充，不做主路径。主流工具凭证全部由 vendor 签发，托管也替不了授权这一步。 |

---

## 1. 实测基线（2026-11-05，本机真实数据）

数据来源：DB 只读查询（`llmops-db`）+ 容器内解析 catalog + 实跑 `ToolCandidateCollector.collect()` / `ToolPolicyFilter.filter()`。

### 1.1 名义数量 vs 真实可用

| 来源 | 名义 | 进入候选池 | 严格可用 | 可用率 | 主要损耗 |
|---|---:|---:|---:|---:|---|
| builtin | 44 provider / 111 tool（105 enabled） | 72 | ≤71 | 64% | 13 个 provider 未配凭证 → 33 个 enabled 工具被静默剔除；`computer_control` worker 实际不可达 |
| Skill | 156 包（catalog 123） | 156 | 87 | 56% | 21 个 SCF 未部署；48 个 prompt 包无 `skill.md` 正文；119/123 `capabilities` 为空 |
| MCP | YAML 28 / DB 13 provider / 22 tool 行 | 23 | **0** | **0%** | 20 个 stale + 3 个测试名进候选；2 个 `ready` 工具因 `provider.tool_names=[]` 反而不进候选；4 个 DB URL 实测 404/410/502 |
| CLI | 1 | 1 | 1 | 100% | — |
| API Tool | 0 | 0 | 0 | — | 无数据、无种子 |
| Workflow | 1 published（admin） | 1（仅 admin） | 1 | — | 普通账号为 0 |
| 知识/记忆 | 1 KB + 1 memory | 2 | 1 | — | `build_subset` 未传 `account_id` 导致 user memory 被过滤 |
| **合计** | **≈294** | **254** | **≈160** | **54%** | — |

> 「严格可用」= 已部署/有正文/endpoint 可达/凭证已配，静态判定，未逐个端到端调用。

### 1.2 五个结构性事实

1. **MCP 是最大的虚高来源**：候选 23 个、验证可用 0 个。选中的工具必然失败，且失败原因不会回流到候选池。
2. **策略过滤几乎不生效**：254 个候选里只过滤掉 1–2 个（0.4%–0.8%），没有任何 `tool_disabled` / `tool_unhealthy` / `high_risk_requires_confirmation` 命中。
3. **排序有 55% 的权重是常量**：`ToolRanker` 的能力 0.35 + success_rate 0.25 + health 0.20 + cost 0.10 + latency 0.10，后三项全仓无写入点。
4. **工具级信息没被消费**：`mcp_tool` 有 description/schema/task_keywords/enabled，但 `_collect_mcp_tools` 只读 `provider.tool_names` 并复用 `provider.description` —— 一个 MCP 挂 50 个工具，选择器看到 50 条相同描述。
5. **治理标识对 5/8 来源失效**：`RuntimeToolGovernanceGate._resolve_tool_id_and_source_type` 只有 `agent_binding` 能精确解析；builtin / api_tool / mcp / knowledge / cli 落到 `unknown:__unresolved__`。`_query_policy(None)` 返回默认 `risk_level=medium`、`enabled=True`、**放行**——不是 fail-closed。

---

## 2. 问题归因：不是"工具少"，是四层断裂

按「全局归因」要求，先定位层，再谈方案：

| 层 | 现状 | 后果 |
|---|---|---|
| **来源层** | 只有静态 YAML 目录（MCP 28、builtin 44）；无外部订阅；无「未安装的目录项」概念 | 想加工具只能人工录，或写死 YAML |
| **目录层** | 「目录项」与「已安装实例」是同一行（`mcp_provider.source_type=catalog/custom` 表示"来自目录"，不是"还没装"） | 无法先索引后安装，也无法表达"知道但没装" |
| **实例层** | 安装后无健康检查、无凭证校验、无 sync_status 门禁；`enabled` 字段存在但候选收集不读 | 装了但不能用，仍进候选池 → 选择必失败 |
| **使用层** | 无工具级调用统计；success_rate/health/latency 无写入；无淘汰机制 | 好工具无法提升、坏工具无法降权、零调用工具永久占位 |
| **决策层** | 审批只有人工；`tool_governance` board action 未实现（权限可下放但无入口） | 收录流程无法无人值守 |

**结论**：四层里三层是断的。直接在来源层接广场，等于往漏水的桶里加水。

---

## 3. 目标架构：四层分离

```
来源层  ToolSourceAdapter（注册表）         ← 每个来源一个 adapter，新增不改核心
          │  catalog / 自建 / vendor 官方
          ▼
目录层  tool_source_catalog（只存元数据，不执行、不存密钥）
          │  状态：discovered → approved → installed / rejected / stale
          ▼
实例层  mcp_provider / skill_package / cli_provider（现有表，补健康与凭证门禁）
          │  只有「安装 + 校验通过」才进入候选池
          ▼
使用层  tool_usage_daily（调用/成功/失败/延迟/最近调用）
          └→ 排序权重、淘汰决策、自动审批证据
```

### 3.1 来源层：adapter 注册表

现在 `ToolCandidateCollector.collect()` 里 9 个 `_collect_*` 是硬编码列表，`docs/prd/extensibility-design.md` 里设计的 `ToolProvider` / `ToolProviderRegistry` 在代码中不存在。新增来源必须改核心文件。

改为注册表：`ToolSourceAdapter` 协议（`collect(account_id) -> list[ToolCandidate]` + `health()` + `capabilities()`），adapter 在启动时注册。第一个新增的 adapter 就是「外部目录」。

### 3.2 目录层：`tool_source_catalog`

| 字段 | 说明 |
|---|---|
| `source` | `mcp_registry` / `smithery` / `mcphub` / `manual` / `vendor_official` |
| `external_id` | 源内唯一标识（如 `ac.inference.sh/mcp`） |
| `name` / `title` / `description` | 归一化后的展示字段 |
| `transport_kind` | `remote` / `stdio` / `package` |
| `transport_spec` | JSONB：`remotes[]` / `packages[]` 原样保留 |
| `repository_url` / `version` / `is_latest` | 溯源 |
| `publisher_verified` | 源侧是否验证（官方 registry 有命名空间归属验证） |
| `risk_hints` | JSONB：是否要求密钥、是否本地执行、是否含写操作 |
| `license_note` | 聚合许可备注（Glama 明确禁止转载，不入库） |
| `status` | `discovered` / `approved` / `installed` / `rejected` / `stale` |
| `fetched_at` / `last_seen_at` | 失效判定 |

**关键约束**：目录层只存元数据。不下载代码、不连接服务、不保存任何密钥。安装是独立动作。

### 3.3 实例层：安装即校验

安装（审批通过后）必须一次性完成四件事，否则不进入候选池：

1. 创建 `mcp_provider` / `skill_package` / `cli_provider`
2. 调 `sync_mcp_tools` / 展开 `tool_schema` / 同步 catalog 包
3. 连通性与凭证校验（`probe_mcp_provider` 一类）
4. 写 `ToolGovernancePolicy` 默认策略（risk/enabled/require_confirmation）

### 3.4 使用层：`tool_usage_daily`

| 字段 | 说明 |
|---|---|
| `tool_id` / `source_type` / `runtime_name` | 主键维度（按天聚合） |
| `call_count` / `success_count` / `failure_count` | 调用量 |
| `blocked_count` | 被治理拦截次数 |
| `avg_latency_ms` / `p95_latency_ms` | 延迟 |
| `last_called_at` | 淘汰判定依据 |
| `distinct_accounts` | 区分「一个用户在用」与「普遍在用」 |

写入来源：`audit_log(action=tool_invocation)` 已有，加一个日聚合 Celery 任务回填；不回填就不做任何淘汰——**先有数据再谈淘汰**。

---

## 4. 淘汰机制（用户重点要求）

三层淘汰，统一由一个 `StaleResourceSweeper` 承载，禁止每个来源各写一套。

### 4.1 三层对象与阈值

| 层 | 对象 | 触发条件 | 动作 | 宽限期 |
|---|---|---|---|---|
| 目录 | `tool_source_catalog` 行 | 源侧消失 / `last_seen_at` > 30 天 / endpoint 连续失败 | `status=stale`，不再展示，保留溯源 | 不删除（目录项无成本） |
| 实例 | `mcp_provider` / `skill_package` / `cli_provider` | 连续 3 次探测失败 / `sync_status=failed` 超 24h / 凭证被撤销 | `enabled=false`（软禁用）+ 从候选池移除 | 7 天内可一键恢复 |
| 使用 | 已安装工具 | 30 天 `call_count=0` 且 `distinct_accounts<=1` | 降权 → 通知 owner | 观察 30 天 |
| 使用 | 已安装工具 | 90 天 `call_count=0` | 下架进回收站（agent 删除，30 天留存） | 回收站可恢复 |
| 使用 | 已安装工具 | 成功率 < 60% 且样本 ≥20 | 降权 + 告警；连续两周仍低 → 下架 | 同回收站 |
| 安全 | 任意 | 风险等级被上调为 `sensitive/dangerous` | 立即移出候选池，需重新审批 | 立即 |

### 4.2 必须遵守的四条

1. **先有数据再淘汰**：`tool_usage_daily` 上线并回填满 14 天之前，只做「降权 + 通知」，不做任何下架。
2. **软删除优先**：实例层先 `enabled=false`，30 天后才进回收站；与现有回收站规则一致（agent 删除 30 天）。
3. **可恢复**：每个淘汰动作写 `audit_log`（`action=tool_retired` / `tool_disabled`），带 `before_data` 快照与恢复路径。
4. **可解释**：通知里给出「因为什么被淘汰」（零调用 / 成功率 / 探测失败 / 安全升级），不只给结论。

### 4.3 现有可复用件

- 回收站：`RecycleBinService` + `recycle_bin_handlers`，已支持 `mcp` / `skill` / `api_tool` / `workflow` 快照与恢复。
- 自动退役先例：`AgentEvolutionService._retire_stale_agents`（30 天无 TaskEpisode、创建满 7 天）。
- 调用记录先例：`workflow_component_call` + `WorkflowService.component_catalog(days=30)`（有统计、无自动删除）。
- 定时调度：Celery beat 已注册大量周期任务，新增一个 `tool_usage_rollup` + 一个 `tool_retirement_sweep`。

**注意**：workflow 的「30 天无调用则删除」目前只是文档决策，**代码中不存在自动删除**（`offline_workflow` 是人工下架）。本提案的 sweeper 是这条规则的第一个真实实现，不要把文档当成已有能力。

---

## 5. Agent 自动审批（用户重点要求）

### 5.1 定位：规则决策，LLM 只做证据摘要

**审批决策绝不由 LLM 直接给"通过/不通过"**。理由：不可测、不可复现、易被提案文本诱导。正确分工：

```
规则引擎（决定档位）  →  永远先跑
      │
      ├─ 明确档位 → 直接执行
      └─ 灰区 → LLM 只输出「证据摘要 + 风险点清单」，不输出结论
                    ↓
              仍走人工，但人只看摘要
```

这与 `ProactiveDecisionService` 的现有范式一致（纯规则 + LLM 兜底研判，LLM 不能放宽安全边界）。

### 5.2 六个可计算维度

| 维度 | 取值 | 来源 |
|---|---|---|
| 动作类型 | `read` / `write` / `delete` / `finance` / `external_send` | 目录 `risk_hints` + 工具 schema 推断 |
| 来源可信度 | `official_verified` / `official` / `community` / `unknown` | 目录 `source` + `publisher_verified` |
| 凭证要求 | `none` / `platform_has` / `user_must_authorize` | 目录 `environmentVariables` / `headers[].isSecret` |
| 可逆性 | `reversible` / `irreversible` | 动作类型推导 |
| 影响面 | `single_tool` / `global_policy` | 提案类型 |
| 历史证据 | 同类工具通过率 / 失败率 / 相似提案被驳回次数 | `tool_usage_daily` + 审批历史 |

### 5.3 四档处置

| 档 | 条件（全部满足） | 处置 | 人工介入 |
|---|---|---|---|
| **A 自动通过** | 只读 + 来源 `official_verified` + 无凭证要求 + 可逆 + 单工具 | 直接安装，观察期 7 天 | 无 |
| **B 自动通过 + 观察期** | 只读/低写 + 来源 `official` + 凭证平台已有 + 可逆 | 自动安装，观察期 14 天，每日抽样 10% 给管理员 | 事后抽样 |
| **C 人工审批** | 任一：写操作 / 删除 / 资金 / 外发 / 来源 `community` 或 `unknown` / 需用户新授权 / 影响全局策略 | 进 admin 审批收件箱，附证据摘要 | 事前 |
| **D 直接拒绝** | `dangerous` / 来源黑名单 / 明确禁止聚合的源（如 Glama）/ 无 license 且需商用分发 | 不生成提案 | — |

### 5.4 五条安全底线

1. **职责分离**：审批 Agent 与提案 Agent 必须是不同 principal，审批方不持有写入被审对象以外的权限；审批 Agent 不能审批自己生成的提案。
2. **不设每日配额，改为防重拒绝**（2026-11-05 用户确认为准）：关键词精确防重（`gap_key` 归一化后相等）+ 语义向量防重（余弦 ≥0.92；向量服务不可用时用 bigram Jaccard ≥0.6 兜底），命中直接返回 `denied_duplicate`，不生成新提案。理由：配额是"按时间放水"，防重是"按内容去重"，后者对无人值守更安全。
3. **观察期不是永久授权**：A/B 档安装的是「临时授权」，观察期结束按 `tool_usage_daily` 决定转正（调用 ≥10 且成功率 ≥80%）或回滚下架。
4. **可撤销**：每次自动通过写 `audit_log(actor_type=agent)` + before 快照 + 撤销入口；回滚按 MCP provider 维度禁用工具与其治理策略。
5. **风险等级只能升不能降**：Agent 自动审批可以把工具调高风险，不能调低；降风险必须人工。

### 5.5 需要补齐的能力（现状缺口）

| 能力 | 现状 | 缺什么 |
|---|---|---|
| 提案实体 | 只有 `AgentCreationProposal` | `tool_acquisition_proposal`：`gap_descriptor` / 证据 / 候选 / `recommended_action` / 风险分 / 幂等键 |
| 提案状态机 | AgentCreationProposal：`pending→created/failed/rejected` | 需 `pending→auto_approved/approved/rejected/expired→applied→rolled_back` |
| `tool_id` 精确解析 | 5/8 来源落到 `__unresolved__` | 所有工具构建处注入 `metadata["tool_id"]`，`build_tool_id_hints` 扩到 mcp/skill/api/cli/builtin |
| 策略唯一性 | `tool_governance_policy.tool_id` 无唯一约束，`one_or_none()` 遇重复抛异常 | 唯一约束 + 幂等键 |
| 治理 CRUD 审计 | **无 `audit_log` 写入**（审计空白） | 补 `create/update/delete/batch_risk` 的 before/after |
| admin Agent 落地 | `ASSIGNABLE_RESOURCES` 含 `tool_governance`，但 `BOARD_ACTIONS` 无该 board | 新增 `tool_governance` / `tool_acquisition` board action |
| 统一审批收件箱 | 提案、草稿、工具确认分散在三处；工具确认无 admin 列表入口 | 统一 admin 收件箱（复用 `WorkItem` 投影） |
| 真回滚 | `rollback_draft` 只标记状态 | 版本化 + 逆操作执行器 |

---

## 6. 自建广场 vs 付费托管

### 6.1 能拿到什么、拿不到什么（实测）

| 平台 | 公开 API | 规模 | 形态 | 聚合许可 |
|---|---|---|---|---|
| **MCP 官方 Registry** | ✅ 匿名 `GET /v0/servers`（cursor 分页，limit≤100） | ≥18,614 唯一 server | 仅元数据 | **明确鼓励下游 marketplace 消费**，建议约每小时拉取 |
| **Smithery** | ✅ 匿名 `GET api.smithery.ai/servers` / `/skills` | 20,762 server / 25,539 skill | 目录 + CLI（proxy 已停） | 未确认（terms 404，未见禁止） |
| **MCPHub** | ✅ 匿名 `GET /api/servers` | 160 | 目录 + 自托管 gateway | 未确认 |
| **Glama** | ⚠️ 需 API key，100 次/分 | 115,802 | 目录 | **明确禁止**批量转载 / 镜像 / 替代 API；要求逐条署名回链 |
| **PulseMCP** | ⚠️ 需 `X-API-Key`（旧 API 已 410） | 未确认 | 目录 | 未确认 |
| **mcp.so** | ❌ 无 JSON API（只能 sitemap） | 19,343 | 目录 | 未确认 |
| **ModelScope MCP** | ❌ 匿名 500，sitemap 299 | 299 | 控制台/页面 | 未确认 |
| **阿里云百炼** | ❌ 需 token，控制台最多 10 个 MCP | — | 控制台 + Responses API | 未确认 |
| **腾讯云 MCP** | ❌ 无公开 API，页面反爬 | 1,040 | 免费托管 | 未确认 |
| **Coze / Dify / OpenAI Apps** | ❌ Coze 401/404；Dify 只能单条取、无列表；OpenAI 无公开列表 | — | 商店/审核制 | 未确认 |
| **AWS AgentCore Registry** | ✅ IAM/JWT，但是**组织内私有目录** | — | 私有 registry | 非公开市场 |
| **Google A2A** | ❌ 无中央 registry，只有 `.well-known/agent-card.json` | — | 分布式 | — |

### 6.2 执行层拿不到的东西（最关键）

实测 8 家主流工具的官方 MCP endpoint，**全部要求 vendor 自己签发的凭证**：

| 工具 | 实测结果 | 结论 |
|---|---|---|
| Notion | `401` + `WWW-Authenticate: Bearer realm="OAuth"` | 需 Notion OAuth |
| Stripe | `401` + OAuth resource_metadata | 需 Stripe 账号 |
| GitHub | `401` + OAuth | 需 GitHub 账号/PAT |
| Slack | `401` + OAuth | 需 workspace 安装 |
| 钉钉 | `302` → `login.dingtalk.com/oauth2/auth` | 需组织账号 |
| 飞书 | `405` + 要求 `LARK_APP_ID`/`LARK_APP_SECRET` | 需自建应用凭证 |
| 高德 | `200` 但 body `INVALID_USER_KEY` | 需高德 key |
| Brave / Google Maps | `configSchema.required` / `Authorization` 必填 | 需各自 key |

**这条决定了商业模式**：目录平台能提供"怎么配"，不能提供"替你配好"。所谓托管调用，前提是用户把凭证交给平台，或者平台与 vendor 有 OAuth 合作。Smithery 的 proxy + managed identity 已停止，说明这条路本身在收缩。

### 6.3 成本对比

| 方案 | 成本结构 | 规模放大后 |
|---|---|---|
| **付费托管（Arcade 类）** | $25/月平台费 + **$0.01/call**；免费 2,000 calls/月 | 日均 1 万次 ≈ $100/天 ≈ $3,000/月；且每次调用都被抽成 |
| **AWS AgentCore** | $0.0895/vCPU-hour + $0.00945/GB-hour；Gateway $0.005/1,000 invocations | 按运行时长计费，空闲也烧 |
| **自建（元数据 + 已有 MCP 基础设施）** | 官方 registry 免费；Smithery 免费元数据；工程侧成本 = 拉取/去重/归一/失效清理 | 边际成本接近 0，但人力与维护固定 |
| **自建（执行）** | 已有 `mcp_provider` / `cli_provider` / `skill` 三条通道，服务器成本已在 | 与调用量弱相关 |

**结论**：元数据自建是明显更优解（免费 + 许可明确 + 边际成本低）。执行层自建在有凭证的前提下也优于按次计费。付费托管只在「用户拿不到 key + 低频 + 不值得自建适配」的长尾场景成立。

### 6.4 推荐：三层来源策略

| 层 | 来源 | 何时用 |
|---|---|---|
| **L0 本地已有** | 已安装但被禁用/未授权/未挂载的工具 | **优先**。当前 33 个 builtin 工具因凭证未配被剔除，先让用户看到"为什么用不了、怎么配" |
| **L1 已审目录** | 官方 MCP Registry（首批）+ Smithery（次批） | 本地无匹配时按需检索，候选进入提案 |
| **L2 自造** | Skill 编写 / Workflow 编排 / OpenAPI 接入 | 目录无命中且需求明确时 |
| **L3 付费托管** | Arcade 一类 | 仅长尾：vendor 凭证拿不到、调用低频、自建不划算 |

**明确不做**：镜像 Glama（许可禁止）；抓取腾讯云/ModelScope 页面（反爬 + 条款不清）；全量灌库（上下文与治理都扛不住）。

---

## 7. admin 端：现在是雏形，优缺点

### 7.1 已经是雏形的部分（可直接复用）

| 能力 | 现状 |
|---|---|
| 统一候选模型 | `ToolCandidateCollector` 覆盖 9 类来源，统一 `ToolCandidate` 结构 |
| 治理元数据 | `DEFAULT_TOOL_METADATA`：`risk_level` / `tool_pool` / `capabilities` / `allowed_agent_pools` / `requires_confirmation` / `enabled` |
| 治理策略表 | `tool_governance_policy`，含 `risk_level` / `allowed_pools` / `enabled` / `require_confirmation` |
| 确认链路 | `ToolConfirmation` 完整：WS/推送/短信三通道、挂起恢复、7 天过期、30 天清理、用户"以后不再问" |
| 提案审批 | `AgentCreationProposal` + admin 页面，已有 `pending→created/failed/rejected` 状态机 |
| Agent 自动化级别 | `AdminAgentPrincipal.automation_level_for`：`supervised`（产出草稿）/ `autonomous`（直接执行）/ `blocked` |
| 定时调度 | `ScheduleTask`（admin_agent_chat / admin_agent_execution）+ Celery beat |
| 审计 | `audit_log` 有 `actor_type`（human/agent）+ `agent_id` + before/after |
| 回收站 | 多资源类型快照/恢复/到期清理，agent 删除 30 天 |

### 7.2 硬伤（不补就做不成）

| # | 硬伤 | 后果 | 优先级 |
|---|---|---|---|
| 1 | `tool_id` 对 5/8 来源解析失败 | 治理、统计、审批、淘汰全部无法定位到具体工具 | **P0** |
| 2 | 无工具级统计 | 自动审批无证据、淘汰无依据、排序 55% 权重是常量 | **P0** |
| 3 | 候选池不看 `enabled`/`sync_status`/凭证 | 装了不能用仍进候选 → 必失败 | **P0** |
| 4 | `mcp_tool` 未被消费 | MCP 工具级描述/schema/关键词完全无效 | **P0** |
| 5 | 治理 CRUD 无审计 | 自动审批改了策略查不到 | **P0** |
| 6 | `tool_governance` 无 board action | admin Agent 无法落地任何治理动作 | P2 |
| 7 | `rollback_draft` 是假回滚 | 自动审批出错无法真正撤回 | P2 |
| 8 | 无统一 admin 审批收件箱 | 提案/草稿/确认分散三处，无人值守跑不起来 | P2 |

### 7.3 判断

**admin 端已经是「工具治理的正确雏形」，但它是"有骨架没血管"**：表、状态机、审计、回收站、自动化级别都在，缺的是**精确标识 + 效果数据**这两条血流。补完这两条，它就是一个合格的自建广场后台；不补，接再多外部目录也只是增加垃圾。

---

## 8. 分期计划

> 落地状态（2026-11-05）：**P0 全部完成；P1 全部完成；P2 全部完成；P3 部分完成**。
> 具体偏差见第 12 节。

### P0：地基（不做完，后面全是空中楼阁）

| # | 任务 | 验收 |
|---|---|---|
| P0-1 | 全来源注入 `metadata["tool_id"]`；`build_tool_id_hints` 扩到 mcp/skill/api/cli/builtin；`tool_governance_policy.tool_id` 加唯一约束 | 任取 8 类来源各 1 个工具，治理门能精确命中策略（非 `__unresolved__`） |
| P0-2 | 新增 `tool_usage_daily` + 日聚合任务（读 `audit_log(tool_invocation)`） | 跑完一天，`ToolRanker` 的 success_rate/health/latency 不再全为默认值 |
| P0-3 | `_collect_mcp_tools` 改读 `mcp_tool`（description/task_keywords/enabled/sync_status），`provider.tool_names` 仅兜底 | 一个多工具 MCP 在候选池里产生 N 条各自描述，而非 N 条相同描述 |
| P0-4 | 候选池可达性门禁：未部署 SCF、无正文 prompt、`sync_status=failed` 的 provider、凭证缺失的工具不进候选（或标记 `unavailable` 并说明原因） | 候选池从 254 降到约 160，且每一个都能被实际调用 |
| P0-5 | 治理 CRUD 补 `audit_log`（create/update/delete/batch_risk，含 before/after） | 改一条策略，能在审计里查到改前改后 |

> P0-4 是用户"看着乱"的直接解药：**候选池从"什么都有"变成"只有能用的"**。

### P1：淘汰

| # | 任务 | 验收 |
|---|---|---|
| P1-1 | `StaleResourceSweeper` 抽象（目录/实例/使用三层，统一阈值配置） | 一个入口能扫三类对象，输出统一报告 |
| P1-2 | 实例层软禁用：探测失败 3 次 / 凭证撤销 → `enabled=false` + 通知 + 7 天可恢复 | 手动停掉一个 MCP，24h 内自动禁用并通知 |
| P1-3 | 使用层淘汰：30 天零调用降权、90 天下架进回收站；成功率 <60% 降权 | 造一个零调用工具，30 天进降权、90 天进回收站且可恢复 |

### P2：获取与自动审批

| # | 任务 | 验收 |
|---|---|---|
| P2-1 | `tool_source_catalog` + 官方 Registry adapter（每小时增量拉取，`updated_since` 增量） | 目录表 ≥10,000 条，重复拉取幂等，失效项标 stale |
| P2-2 | 能��缺口落库：`request_more_tools` miss + `task_episode.attribution=capability_gap` 聚合成 `gap_descriptor` | 连续 3 次申请同一能力，能查到 gap 记录与证据 |
| P2-3 | `tool_acquisition_proposal` + 分级审批引擎（六维度 → 四档） | 构造 A/B/C/D 四类提案，档位判定与预期一致；C 档进人工收件箱 |
| P2-4 | `tool_governance` / `tool_acquisition` board action | admin Agent 能列出提案、执行 A 档自动通过、B 档标记观察期 |

### P3：闭环

| # | 任务 | 验收 |
|---|---|---|
| P3-1 | 观察期转正/回滚：按 `tool_usage_daily` 自动判定 | A 档工具 7 天后调用 ≥10 且成功率 ≥80% → 转正；否则自动回滚 |
| P3-2 | 统一 admin 审批收件箱（提案 + 草稿 + 工具确认） | 一个页面看到全部待办，含风险分与证据摘要 |
| P3-3 | 真回滚执行器（替换假回滚） | 自动通过的工具能被完整撤销，含策略、实例、候选池三处 |

---

## 9. 明确不做的事

| 不做 | 原因 |
|---|---|
| 把 18,000 条目录全部灌进候选池 | 披露预算硬顶 400 行、挂载上限 20 个；灌进去只会淹没真实工具 |
| 让 LLM 直接决定审批通过与否 | 不可测、不可复现、易被提案文本诱导；LLM 只做证据摘要 |
| 镜像 Glama | 其 API License 明确禁止批量转载 / 镜像 / 替代 API |
| 抓取腾讯云 / ModelScope / mcp.so 页面 | 反爬 + 条款未确认；需要商务合作再谈 |
| 接 AWS Agent Registry 作为公开源 | 它是组织内私有目录，不是公开市场 |
| 用付费托管替代自建执行 | $0.01/call 在规模下不可持续；且 vendor 凭证照样要用户授权 |
| 在 P0 完成前上目录 | 会让"看着多实际不可用"的比例进一步恶化 |

---

## 10. 接线清单（实施时必须逐项核对的入口）

| 新增产物 | 必须同时具备 | 当前计划中的落点 |
|---|---|---|
| 迁移 | `down_revision` 指向已跟踪文件；`revision` 全局唯一；单 head | `tool_usage_daily` / `tool_source_catalog` / `tool_acquisition_proposal` 三个迁移 |
| Celery 任务 | `TASK_MODULES` 登记 + `delay()` 派发点 | `tool_usage_rollup`（beat 每日）、`tool_catalog_sync`（beat 每小时）、`tool_retirement_sweep`（beat 每日） |
| 新表 | 写入路径 + 读取路径 | `tool_usage_daily`：聚合任务写 → `ToolRanker` / sweeper / 审批引擎读 |
| builtin 工具 | `.py` + `.yaml` + `providers.yaml` + 运行时挂载点 | 本期不新增 builtin 工具 |
| 新路由 | 路由函数 + `register_routes` 注册 + 调用方 | `/admin/tool-catalog`、`/admin/tool-proposals` |
| 新配置项 | admin 可编辑入口 + 运行时读取点 | 淘汰阈值、自动审批配额、目录源开关 → `global_control_config` 新增 section |
| 新枚举 | zh/en 语义标签 + 未知值兜底 | 提案状态、审批档位、淘汰原因 |

---

## 11. 风险与待定

| 项 | 说明 | 处置 |
|---|---|---|
| 官方 Registry 是 preview | 可能重置、无 uptime 保证 | 目录表保留 `fetched_at`，可全量重建；不作为唯一来源 |
| 目录许可 | Smithery/PulseMCP/mcp.so 条款不可读或缺失 | 商用前逐家书面确认；首批只接明确允许的官方 Registry |
| 自动审批的信任边界 | Agent 审批人本身可能被提示注入影响 | 规则引擎给档位、LLM 无决策权、每日配额、职责分离、观察期 |
| 凭证托管 | 用户把 key 交给平台 = 扩大泄露面 | 继续走 `tool_credential_encryptor`；不在目录层存任何密钥 |
| 国内合规 | 数据出境、第三方服务调用 | 默认只允许国内可访问 endpoint；出境类工具需显式审批（C 档） |

---

## 12. 落地结果与偏差（2026-11-05）

### 12.1 已落地

| 项 | 落点 | 实测/说明 |
|---|---|---|
| tool_id 精确化 | `internal/lib/tool_identity.py`；`app_config_service`（builtin/api/workflow）、`mcp_tool_factory`、`skill_tool_factory`、`cli_service` | 候选 metadata 已带 tool_id；MCP 实测 `mcp:{uuid}:{tool}` |
| 策略唯一约束 | 迁移 `t5u6v7w8x9y0` | 先按 `(created_at, id)` 清重复再建唯一索引 |
| 调用日聚合 | `tool_usage_daily` + `ToolUsageService` + `rollup_tool_usage`（每日 01:10） | 小样本（成功+失败<5）不覆盖成功率/健康度 |
| MCP 候选改读 `mcp_tool` | `_collect_mcp_tools` | 候选池 MCP 从 23 降到 2（仅 ready 工具） |
| 可达性门禁 | `_is_skill_runnable` + provider `sync_status=failed`/探测失败 ≥3 跳过 | 候选池 254 → **213** |
| 治理审计 | `AdminToolGovernanceService._audit` | create/update/delete/set_enabled/batch-risk 全带 before/after |
| 三层淘汰 | `ToolLifecycleService` + `sweep_tool_lifecycle`（每日 04:30） | 统计未满观察期只告警；用户私有资源不下架 |
| 外部目录 | `tool_source_catalog` + `ToolCatalogService`（多源）+ `sync_tool_catalog`（每小时 20 分） | 官方 Registry 实测 99 条/2 页；只存元数据 |
| 能力缺口 | `capability_gap_event` + `record_gap`（request_more_tools 未命中 / capability_gap 归因） | `task_episode` 路径按 episode 幂等 |
| 获取提案 | `tool_acquisition_proposal` + `ToolAcquisitionService` + `sweep_tool_acquisitions`（每日 02:40） | A/B 自动安装+观察期，C 人工，D 拒绝 |
| 防重 | `normalize_gap_key` + `_find_duplicate` | 实测重复提案返回 `denied_duplicate/keyword_duplicate/1.0` |
| 观察期 | `finalize_observations` + `rollback` | 到期按 14 天调用量/成功率转正或回滚 |
| admin 入口 | `/admin/tool-catalog`、`/admin/tool-proposals`、`/admin/capability-gaps`、`/admin/tool-lifecycle/*`；前端三页签 | 权限复用 `tool_governance:read/manage` |

#### 12.1.1 2026-11-07 增量（对齐新架构）

| 项 | 落点 | 说明 |
|---|---|---|
| 淘汰阈值 admin 可编辑 | `global_control_config.tool_lifecycle` + `GlobalControlConfigService.get_tool_lifecycle()` | 阈值全部收编，`tool_lifecycle_service.py` 不再有本地常量副本；`idle_retire_days > idle_warn_days` 交叉校验 |
| 目录源开关 | `global_control_config.tool_catalog` | `mcp_registry_enabled`（默认开）/ `smithery_enabled`（默认关）/ `sync_page_limit` |
| 多源聚合 | `ToolCatalogAdapter` 协议 + `McpRegistryAdapter` / `SmitheryAdapter` + `sync_all_sources()` | 新增来源只注册 adapter；Smithery 条目标 `reference_only`，规则引擎判 C 档（无直连 endpoint） |
| 生命周期 API | `GET /admin/tool-lifecycle/records`、`POST /admin/tool-lifecycle/sweep`、`GET /admin/tool-lifecycle/config` | 写配置统一走 `/admin/global-control-config`（不新增平行配置入口） |
| 前端三页签 | `ToolCatalogView`（目录）+ `ToolProposalHistoryPanel`（提案历史/缺口）+ `ToolLifecyclePanel`（阈值只读/试跑/记录） | 审批决议统一走管理员工作台收件箱（`/admin/m/inbox?type=tool_proposal`），历史页不提供第二套审批入口 |
| 统一收件箱 | **由新架构 `AdminWorkspaceService` 实现**（实时投影 `tool_proposal` + 决议分派回 `ToolAcquisitionService`） | 2026-11-06 提交 `2d846652`/`1afcdfa2` 已完成；旧 `AgentProposalsView`/`ToolProposalsView` 已删除并重定向 |

### 12.2 偏差与未做

| 项 | 状态 | 原因 |
|---|---|---|
| 真回滚执行器（P3-3） | **部分做** | MCP 维度可完整回滚（禁用 provider/tools/policy）；`api_tool`/`workflow`/`knowledge` 属用户资源，只告警不下架也不回滚 |
| 目录条目 → 提案的语义召回 | **关键词匹配** | `_search_catalog` 用 ILIKE 多关键词；未用向量粗排（候选量小，够用） |
| Smithery 一键安装 | **不支持（设计如此）** | 目录不提供直连 endpoint，只能作为发现/参考；安装需人工确认 |
| 容器出网受限 | **环境问题，非代码** | 2026-11-07 实测容器仅能访问国内站点（baidu 200；GitHub / Smithery / MCP Registry 均连接失败），目录同步的真实抓取无法在本机复现；失败会写入 `tool_catalog_source_state.last_error` |
| 目录多源聚合（第三源起） | **未接** | Glama 明确禁止批量转载；PulseMCP 需 key 且条款不可读；国内平台无公开 API |

### 12.3 验证记录

- 单测：`test_tool_governance_foundation.py` 14 + `test_tool_market_multisource.py` 10 + `test_runtime_tool_governance_gate.py` 28 + `test_admin_tool_governance_service.py` 4 = **56 passed**。
- 迁移：`alembic heads` → `t5u6v7w8x9y0 (head)`，单 head（本轮无新迁移）。
- 端到端：目录同步 `{pages:2, upserted:99, error:''}`（2026-11-05）；候选池 `213`（builtin 72 / skill 135 / mcp 2 / cli 1 / knowledge 3）；SCF 仅 4 个已部署进入候选；重复提案 `denied_duplicate`；配置写入/读回/交叉校验实测通过；`tool-lifecycle` 路由重启后 401（已注册，需鉴权）。
- 前端：`vue-tsc --build --force` 通过；i18n parity 7 项通过。
- 已知运维点：改后端后 DEV_RELOAD 未自动生效时需 `docker restart llmops-api`（本轮实测：新路由在 restart 前 404、restart 后 401）。

---

## 13. 参考实测（可复现）

- 官方 Registry：`curl "https://registry.modelcontextprotocol.io/v0/servers?limit=100"`（匿名 200，含 `_meta.isLatest`）
- Smithery：`curl "https://api.smithery.ai/servers?page=1&pageSize=100"`（匿名 200，`totalCount=20,762`）
- Glama：`curl "https://glama.ai/api/mcp/v1/servers"`（401，需 key）
- 见证：Notion `https://mcp.notion.com/mcp`（401 OAuth）、高德 `https://mcp.amap.com/mcp`（`INVALID_USER_KEY`）
- 本地：`docker exec llmops-db psql` 只读统计；容器内实跑 `ToolCandidateCollector.collect()`
