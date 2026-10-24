# 指挥官自建 Agent / 应用 / 工作流：可行性调研

- 日期：2026-10-24
- 性质：调研快照（非权威），结论以当时代码为准；实现状态以 `docs/prd/` 与代码为准
- 问题：能否让指挥官在"没有合适子代理"时自己创建 Agent / 应用 / 工作流，并持续优化？

## 0. 结论（先看这个）

**现在不能直接开。** 不是模型能力问题，是三条链路各有硬断点：

1. **建了发布不了。** `create_app` 工具产出的是 `status=draft` 的应用，而 `/apps*` 对
   **用户 JWT 与管理员 JWT 都封禁**，管理端**没有应用发布接口**——草稿永远停在草稿。
   而指挥官候选只收 `status=published` 的 own/public App，所以草稿连"被执行"都做不到。
2. **工作流生成后无法保证可执行。** 草稿保存几乎不校验（唯一 start/end、可达、无环、
   变量引用都不查）；`publish_workflow` **不检查 `is_debug_passed`**；`tool_call_name`
   没有自动生成/校验，跨账号同名会撞 `wf_*` 工具名。
3. **没有去重、配额和可观测。** 全仓没有 Agent 能力指纹或 App 间相似度；创建无数量上限、
   无扣费、无每日预算；`create_app` 是 fire-and-forget，失败只留在 Celery 日志。

建议路径：**先修发布与校验地基 → 再做"提案制创建（只写草稿 + 审批）" → 最后才谈自动发布**。

## 1. 现状盘点

### 1.1 应用 / Agent 链路

| 环节 | 现状 | 位置 |
|---|---|---|
| 用户侧创建 | `create_app` 工具 → Celery `auto_create_app` → `AppService.auto_create_app`：建 `account_id=用户`、`status=draft`、`is_public=false`、`agent_metadata={}` 的 App，preset_prompt 由 LLM 生成、默认挂 3 个内置工具 | `assistant_agent_service.py:3883`、`app_task.py:33`、`app_service.py:227` |
| 发布 | **无可用入口**：`/apps/<id>/publish` 对用户封禁，管理端无 `/admin/apps/<id>/publish` | `support.py:840-856`、`admin_routes_1.py` |
| 管理端"伪发布" | `PATCH /admin/apps/<id>` 可直接把 `status` 改成 `published`，但不创建 `AppConfig`、不写 `app_config_id`；`share-to-square` 只校验 status，可把无配置应用挂广场 | `admin_app_service.py:66-76`、`public_app_service.py:246` |
| 平台级应用 | `account_id=NULL` 的应用在管理端读草稿配置时 `_get_owner_account(None)` 抛错，编辑/版本/token 全断 | `app_service.py:407-412` |
| 我的应用 | `/my/apps` 只列 `original_app_id != NULL` 的已发布 fork；自建应用即使发布也不出现 | `my_app_service.py:19-43` |
| fork | 不复制 `agent_metadata/app_type/workflow_id/skills/agent_bindings/mcp_tool_snapshots/embedding_model_id`，workflow/Agent 应用 fork 后退化为 chatbot | `public_app_service.py:443-475` |
| 进入指挥官候选 | public 源要求 `is_public=True AND published`；own 源要求 `published`；只有 forked 允许 draft。自动创建的 draft 永远不进候选 | `agent_pool_service.py:69-100`、`:308-330` |
| 配额/扣费 | 无数量上限、无 `CreditService` 调用、无每日预算；`app_auto_creation` 不计费 | `app_service.py:227-369` |
| 失败可见性 | Celery 任务失败只记日志；工具已提前返回"成功"文案 | `app_task.py:33-72`、`assistant_agent_service.py:3900-3905` |

### 1.2 工作流链路

| 环节 | 现状 | 位置 |
|---|---|---|
| 创建 | `create_workflow` 只建空图（`DEFAULT_WORKFLOW_CONFIG`），无模板 | `workflow_service.py:56-75` |
| 草稿校验 | `_validate_graph` 不校验唯一 start/end、可达、无环、变量引用；缺 iteration/sub_workflow/intent_classifier 映射；边去重忽略 handle | `workflow_service.py:969-1123` |
| 完整校验 | 只有 debug/publish 构建 `WorkflowConfig` 时才生效（start/end 唯一、可达、Kahn 无环、引用前置） | `workflow_config.py:36-226` |
| 发布门禁 | `publish_workflow` **不检查 `is_debug_passed`**，发布后反而把它重置为 False | `workflow_service.py:566-600` |
| LLM 生成 | **全仓无此能力**（所有分支确认）；唯一"生成"是图标 | — |
| 工具名 | `tool_call_name` 直接取请求值，无自动生成；DB 唯一性只在同账号内，跨账号同名会生成同名 `wf_*` | `workflow_service.py:60-74` |
| 工具加载 | `get_langchain_tools_by_workflow_ids` 只按 id + published 过滤，**无 account_id 过滤** | `app_config_service.py:662-685` |
| 系统保护 | `Workflow` 无 `is_system` 列，管理端删除/下架/回滚无保护 | `workflow.py:25-67` |
| 版本 | 版本写入异常被吞；回滚不回校验 | `workflow_service.py:614-624`、`:190-238` |
| 状态越界 | `offline_workflow` 写入 `status="offline"`，不在 `WorkflowStatus` 枚举内 | `admin_workflow_service.py:55-60` |

### 1.3 可复用的既有机制

| 机制 | 可复用点 | 缺口 |
|---|---|---|
| `tool_confirmation` | 审批中心、超时、通知、挂起-续跑，完整 | 面向单次工具调用，不是"创建资产"审批单 |
| `AdminChangeDraftService` | 通用草稿台账（before/after/diff/impact） | `apply`/`rollback` 只改状态，没有执行器与补偿 |
| `PolicyChangeDraft` | 状态机 `pending/applied/rolled_back` | 同病：rollback 不回滚已生效配置 |
| `AgentUndoService` | 单槽撤销 + 补偿器白名单 | 用于即时动作，不覆盖"创建资产" |
| `AdminAgentBudgetGate` | 日/月限额（Redis，`budget:{agent_id}:{metric}:{period}:{date}`） | 维度是 admin agent，需改造成 account 维度 |
| `audit_log.actor_type/agent_id` | Agent 代操作留痕范式 | 用户侧 Agent 动作目前不进 audit_log |
| pgvector | 1536 维分表 + `<=>` 余弦，基础设施齐全 | 没有 Agent 能力指纹/相似度 |
| `TaskDedupService` | 指纹 + Redis TTL 的幂等思路 | 相似度是字符集合，不能用于能力去重 |

## 2. 断链清单（按严重度）

### P0：不修则"造"没有意义

1. **应用发布入口缺失**：用户端被封禁、管理端没有接口 → 创建物无法成为可执行 Agent。
2. **管理端伪发布**：`PATCH status=published` 绕过 `AppConfig` 创建，广场可出现"无配置应用"。
3. **平台级应用编辑链断**：`account_id=NULL` 时 `_get_owner_account(None)` 抛错。
4. **工作流草稿校验形同虚设 + 发布不检查 debug**：LLM 生成的图可以"保存成功、发布成功、运行失败"。
5. **`tool_call_name` 无生成/唯一性**：跨账号同名 → 子代理工具名冲突。
6. **无去重、无配额、无扣费、失败不可见**：重复创建、成本失控、用户不知道失败。

### P1：影响正确性与安全

7. fork 复制不完整（Agent/工作流属性丢失）。
8. `is_system` 保护缺口：App 的 DELETE / draft-config / share-unshare 未校验；Workflow 无 `is_system`。
9. `get_langchain_tools_by_workflow_ids` 无 `account_id` 过滤。
10. 工作流 `offline` 状态越界。
11. 用户侧 Agent 代操作没有审计身份（`audit_log` 只有 account_id）。

## 3. 风险清单

| 风险 | 触发条件 | 后果 |
|---|---|---|
| 重复创建 | 无能力指纹，模型倾向"新建更省事" | Agent 碎片化，每个 query 一个 Agent |
| 越权 | 工作流/工具跨账号加载 | 用户 A 的子代理可调用用户 B 的工作流 |
| 自动发布 | publish 不校验 debug | 坏图上线，子任务批量失败 |
| 成本失控 | 无配额/扣费 | 批量创建 + 批量执行烧模型额度 |
| 资产垃圾 | draft 无回收、无过期 | 数据库与"我的应用"污染 |
| 审核风险 | 公开广场无人工门禁 | 不合规内容公开可见 |
| 归因困难 | 创建由 Agent 代做，审计无 agent 身份 | 出问题无法定位是哪个 Agent 建的 |

## 4. 分阶段方案（建议）

### 阶段 0：地基（纯修复，风险低，必须先做）

1. 补应用发布入口：管理端 `POST /admin/apps/<id>/publish`，内部走
   `publish_draft_app_config`（补 `for_admin` 变体），或把用户端 `POST /apps/<id>/publish`
   加入鉴权白名单并校验归属。
2. 禁止伪发布：`PATCH /admin/apps/<id>` 不允许直接把 `status` 改为 `published`，必须走 publish。
3. 修平台级应用 `_get_owner_account(None)`：用管理员上下文或平台服务账号。
4. 统一工作流图校验：`_validate_graph` 复用 `WorkflowConfig`（唯一 start/end、可达、无环、
   引用前置、节点类型映射、handle 校验）；`publish_workflow` 要求 `is_debug_passed=True`。
5. `tool_call_name` 自动生成（`wf_` 名去重）+ 校验（正则/长度/账号内唯一/跨账号冲突加后缀）。
6. `get_langchain_tools_by_workflow_ids` 增加 `account_id` 过滤。
7. `create_app` 改为可观测：任务状态落库（或复用 `schedule_task_run` 形态），工具返回
   "已提交 + 任务 id"，失败可查。

### 阶段 1：提案制创建（推荐的首发形态）

- 指挥官**不直接创建**，只写"创建提案"：需求描述、能力指纹、相似 Agent 列表、
  建议配置（prompt/tools/model/workflow 图）。
- 管理员在 admin 审批 → 系统创建**私有草稿**（不自动发布）。
- 草稿进入"试用期"：只有提案人可用；达到质量阈值（首轮成功率/反馈）才允许发布。
- 能力指纹建议：`capabilities + task_types + 工具集摘要 + preset_prompt 向量`，
  复用 pgvector；相似度超阈值时**只允许改进既有 Agent**。

### 阶段 2：工作流生成

- 新增 `workflow_draft_generator`：LLM 输出 JSON Schema → 解析/修复 → 写 `draft_graph`。
- 强制 debug 通过才能发布；节点/工具引用白名单与归属校验；自动布局 position。
- 生成接口挂 `workflow:create/update` 权限、审计与限流。

### 阶段 3：自动发布 / 进化

- 回归集 + 影子运行 + 灰度 → 自动发布。
- 仅对"垂类已稳定"的 Agent 开放（质量阈值 + 频次阈值 + 场景一致性）。

## 5. 需要拍板的决策点

1. **资产归属**：用户账号 vs 平台服务账号？
   （建议服务账号 + `created_by_agent` 标记，避免用户删号/权限变化导致资产悬空）
2. **谁能创建**：只允许管理员审批后创建，还是允许用户创建私有 Agent？
3. **发布门禁**：是否强制 debug + 质量阈值？谁有权发布？
4. **配额**：每用户/每天创建数上限？创建工作本身是否计费？
5. **去重阈值**：相似度多少算重复？命中后是合并、拒绝，还是允许"改进既有"？
6. **工作流生成范围**：只生成 draft 供人工改，还是允许自动发布？
7. **公开审核**：进广场是否强制人工审核？

## 6. 建议的最小第一步

只做**阶段 0 的 1 / 2 / 4 / 5**（发布入口、禁止伪发布、工作流校验与 debug 门禁、
工具名生成与去重）。这四项是纯修复，不引入新的创建权限，风险最低，且是后续一切的前提。

在它们完成前，不建议给指挥官任何"创建并发布"的能力——否则会同时踩中
"建了用不了"、"坏图上线"、"重复资产"和"越权加载"四个坑。
