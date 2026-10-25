# 平台级 Agent 生命周期与自进化（设计规格）

- 日期：2026-10-25
- 状态：P1-A/B/C/D 已落地（2026-10-25）；P2 去重已落地、配额未实施；
  系统内置保护、fork 完整性、平台级读取入口、子代理组合全量放开于 2026-10-25 补齐
- 决策来源：2026-10-25 产品拍板

## 1. 产品决策（已定）

1. **资产归属平台**：Agent 属于平台资产（`App.account_id = NULL`），用户不拥有 Agent，只能使用。
2. **创建与发布是管理员的事**：用户端不提供创建/编辑/发布入口。
3. **首建需审批**：指挥官发现能力缺口 → 写创建提案 → 管理员审批 → 系统**自动创建并发布**，
   随后进入路由池供所有用户使用。
4. **后续进化免审批**：垂类 Agent 的持续更新（prompt/工具/模型/工作流）不再逐次审批，
   由进化流程自动更新并发布，但必须可回滚、受质量门禁约束。

## 2. 归属与权限模型

| 角色 | 能做 | 不能做 |
|---|---|---|
| 终端用户 | 通过指挥官/对话使用平台 Agent | 创建、编辑、删除、发布 Agent |
| 指挥官 | 读 Agent 清单、提案创建/改进 | 直接写库、直接发布 |
| 管理员 | 审批提案、编辑平台 Agent、发布/下架 | 绕过质量门禁自动发布（进化流程除外） |
| 进化流程 | 更新平台 Agent 草稿并自动发布 | 新建 Agent（仍需提案+审批） |

- 平台 Agent 进入路由池的条件：`status=published` + `is_public=true` +
  `agent_metadata.enabled=true` + `primary_pool` 合法（与现有候选过滤一致）。
- 用户对平台 Agent 只有读与执行权限；`agent_pool_service` 的 public 源已满足该隔离。

## 3. 生命周期

```
能力缺口（指挥官路由失败/低分）
  → 提案（去重、频次与配额检查）
  → admin 审批（通过/驳回）
  → 自动创建平台 App（account_id=NULL, is_public=true, status=draft）
  → 自动发布（AppConfig + published + 公共 Agent 注册同步）
  → 进入路由池（所有用户可用）
  → 进化流程持续更新草稿并自动发布（免审批）
  → 质量跌破阈值 → 自动回滚到上一版本 + 告警
```

## 4. 首建提案（P1-C）

新表 `agent_creation_proposal`：

| 列 | 说明 |
|---|---|
| `id` / `status` | `pending / approved / rejected / created / failed` |
| `proposer_agent` | 固定 `conductor`，保留扩展 |
| `account_id` | 触发用户（仅归因，不代表归属） |
| `requirement` | 需求描述（来自任务签名/失败归因） |
| `capability_fingerprint` | 能力指纹（capabilities + task_types + 工具集摘要 + prompt 向量） |
| `similar_agents` | 相似 Agent 列表与相似度（JSONB） |
| `draft_config` | 建议配置（prompt/model/tools/workflow 图） |
| `created_app_id` | 审批后生成的 App |
| `reviewed_by` / `review_comment` / `reviewed_at` | 管理员审批 |
| `created_at` / `updated_at` | |

审批通过后的动作必须在**单个事务**内完成：创建 App → 创建草稿配置 → 发布 → 同步注册表 →
写审计；任一步失败整体回滚，提案置 `failed` 并保留原因。

## 5. 免审批进化（P1-D）

- 允许自动更新的字段：`preset_prompt`、`model_config`、`tools`、`knowledge_base_ids`、
  `workflows`、`agent_metadata` 中与路由相关的能力标签。
- **不允许**自动修改：`is_system`、`is_public`、`status`（发布状态由发布流程控制）、
  归属（始终平台）。
- 每次自动更新都生成新的 `AppConfigVersion`（已有机制），保留一键回滚。
- 质量门禁（发布前）：
  - 最近 N 天该 Agent 的 `resolved` 率不得低于基线 - 5pp；
  - 负反馈率不得高于基线 + 5pp；
  - 不满足则**不发布**，写 `agent_evolution_blocked` 审计并告警。
- 没有足够样本（< 20 条 episode）时不启用门禁，但记录 `low_sample=true`。

## 6. 去重与配额（P2）

- 提案前用能力指纹检索相似 Agent：相似度 ≥0.9 时提案标记「建议改进既有」，
  管理员可驳回或转为「改进提案」。**已落地 2026-10-25**：`build_capability_fingerprint`
  + `capability_similarity`（capabilities 0.6 + task_types 0.4 加权 Jaccard），
  结果写入 `similar_agents` 与 `draft_config.suggest_improve_existing`。
- 配额：每用户每日提案上限（默认 3）、全局每日创建上限（默认 10），
  复用 `AdminAgentBudgetGate` 的 Redis 计数模式。**未实现**：需先在
  `global_control_config` 增加 `agent_creation` section 并接线，避免硬编码业务配置。
- 相似度用现有 pgvector 基础设施（1536 维分表 + `<=>`）。

## 7. 分期

| 阶段 | 内容 | 状态 |
|---|---|---|
| P1-A | 平台级应用发布（`_publish_app_draft` + 管理端发布支持 `account_id=NULL`） | 已落地（2026-10-25） |
| P1-B | 平台级草稿读取/编辑 + `create_platform_app_for_admin` / `create_and_publish_platform_agent` | 已落地（2026-10-25） |
| P1-C | `agent_creation_proposal` 表 + admin 审批 + 自动创建发布（`POST /admin/agent-proposals/<id>/approve`） | 已落地（2026-10-25） |
| P1-D | `task_episode.agent_ids` + `agent_health` 门禁 + `POST /admin/apps/<id>/evolve` 自动发布（版本回滚复用既有发布版本） | 已落地（2026-10-25） |
| P2 | 能力指纹去重（已落地 2026-10-25）；配额、回归集待实施 |

## 8. 风险与护栏

| 风险 | 护栏 |
|---|---|
| 重复创建 | 能力指纹 + 相似度阈值 + 「建议改进既有」标记（已落地） |
| 越权 | 平台资产无归属账号；用户端无创建/编辑路由；管理员 RBAC |
| 自动发布坏配置 | 首建强制 debug/校验；进化发布前质量门禁 + 版本回滚 |
| 成本失控 | 提案/创建配额（**未实施**）+ 公共 AI feature 计费口径 |
| 资产垃圾 | 长期低质量 Agent 进入下架候选（P2，未实施） |
| 审核 | 平台 Agent 默认 `is_public=true` 即全量可见，首建必须人工审批 |
| 锚点资产被误改 | `app.is_system` / `workflow.is_system`：下架/删除/回滚/改配置一律拦截；唯一绕行口 `PUT /admin/{apps,workflows}/<id>/system-protection`（仅 super_admin + 必填原因 + 审计） |

## 9. 落地补充（2026-10-25）

- **系统内置保护**：App 与 Workflow 都具备 `is_system`；管理端列表暴露该字段，
  前端展示「系统内置」并禁用下架/删除/批量勾选。
- **平台级管理端读取**：`published-config` / `versions` / `app-analysis` /
  `regenerate-web-app-token` 改为「同一构建实现 + 两条入口」，`account_id=NULL` 不再报错。
- **应用商店 fork**：复制 `app_type` / `agent_metadata` / `mcp_tool_snapshots` /
  `skills` / `agent_bindings` / `embedding_model_id`；workflow 型应用显式拒绝 fork。
- **子代理组合**：`SubAgentIdentityService` 全量下发自有工具面（含 MCP+快照、技能、子应用），
  子代理同样经治理注入门；Agent 委派新增 `APP_BINDING_MAX_DEPTH=4` 层级上限。
- **评价体系**：1–5 星卡片为唯一入口（任意星级可写评价），`rating` 由分数派生；
  `attach_feedback()` 统一消息分页回显，响应结构显式声明 `feedback`（此前被 dump 丢弃）。
- **验收**：`api/scripts/e2e_evolution.py`（只读默认 / `--write` 写库）已跑通
  E1–E8，含提案审批幂等与驳回状态机。
