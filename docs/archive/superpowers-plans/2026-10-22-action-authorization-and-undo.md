# 行动授权、独立审查与单槽撤销（B-7 实施计划）

- 日期：2026-10-22
- 状态：实施中
- 关联：`docs/prd/proactive-agent-ecosystem.md` §7.3 / §14

## 1. 目标与边界

**目标**：让用户在不了解任何工具名称的前提下，控制「小钰可以替我做什么样的事」，并在动作前增加一道独立审查，动作后提供「下一步操作前一直有效」的撤销。

**非目标**：
- 不向用户暴露工具清单、工具数量、工具分类或后台配置；
- 不新增第二套审批机制：现有 `tool_confirmation` 仍是确认落库与 UI 的唯一载体；
- 资金类动作永远不自动执行（平台硬约束），用户授权也不放开。

## 2. 后果模型（用户唯一可见的授权面）

| 后果 | 含义 | 默认 | 用户可关闭/开启 |
|---|---|---|---|
| `read` | 读取、检索、查看 | 自动允许 | 是 |
| `write_local` | 本机/账号内保存、修改 | 自动允许 | 是 |
| `external_send` | 对外发送消息、发布内容 | 每次确认 | 是（开启后仍需内容审查） |
| `spend_money` | 下单、付费、充值 | 永远确认 | 开关仅作意愿表达，不改变「必须确认」 |
| `delete` | 删除文件/记录 | 每次确认 | 是（仅对可回滚删除生效） |

规则：
- 工具 → 后果的映射由后端维护（显式表 + 名称族回退），用户不可见；
- 不可逆删除（回收站彻底删除、磁盘永久清理）不受 `delete` 授权影响，始终确认；
- 公开平台发布（`platform_publish`）保留现有 `always_confirm` 硬约束，授权不能跳过。

## 3. 规则引擎（第一道筛选，确定性）

输入：`tool_name` + 参数摘要 + 工具策略（高风险/危险/必须确认）+ 管理员免确认策略。

判定顺序：
1. 危险工具 / 平台红线（提权、资金、无快照的永久删除）→ `deny`；
2. 命中 `always_confirm` → `require_confirm`；
3. 后果无法判定（未知工具或未知参数形态）→ `require_confirm`（fail-closed）；
4. 管理员策略不允许自动放行 → `require_confirm`；
5. 用户未授权该后果 → `require_confirm`；
6. 可逆、低风险、已授权 → `auto_allow`；
7. 对外发送且内容非空、规则无法判断内容安全性 → 交给独立模型（`needs_model`）。

输出：`ActionReviewDecision(action, consequence, rule_reason, rule_hits, needs_model)`。

## 4. 独立模型审查（第二道，只升不降）

- 触发条件：规则判定 `needs_model`（对外发送/发布且内容非空）；
- 上下文隔离：只给「用户原话 + 待发内容 + 动作摘要」，不给主 Agent 的推理链；
- 输出严格 JSON：`{risk: low|medium|high, categories: [], reason}`；
- 权限：只能把 `auto_allow` 升为 `require_confirm`，不能降低规则 `deny`；
- 降级：模型未绑定、超时、解析失败 → `require_confirm`；
- 提示词落 `api/internal/core/prompts/action_review/content_review.yaml`，按提示词库规则注册；
- 模型绑定走公共 AI 配置新增 `feature_key=action_content_review`（admin 可配）。

## 5. 单槽撤销

语义：**只保留最近一次可逆动作**；在用户发出下一条指令或小钰执行下一次写操作之前，它一直可撤销；一旦发生下一步，上一条被覆盖（保留审计、不可再撤销）。

状态机：`active → superseded | undone | invalid | irreversible`。

- 作用域：`account_id + conversation_id`；
- 覆盖触发：用户消息落库、新的写动作登记、主动动作执行；
- 撤销执行：校验前置条件 → 执行补偿 → 标记 `undone`；校验失败标记 `invalid` 并说明原因；
- 不可逆动作（已发送消息、已支付）不创建可撤销条目，只记录 `irreversible`；
- 撤销本身一键执行、不再二次确认，但写审计。

## 6. 数据模型

迁移 `j6a7b8c9d0e1_action_authorization_and_undo`（down_revision = `i5f6a7b8c9d0`）：

1. `account_setting` 新增 5 列：`grant_read`、`grant_local_write`、`grant_external_send`、`grant_spend_money`、`grant_delete`（boolean，默认值与上表一致）。
2. `agent_action_review`：id / account_id / conversation_id / tool_name / consequence / outcome / rule_reason / rule_hits(JSONB) / model_verdict(JSONB) / created_at。
3. `agent_undo_entry`：id / account_id / conversation_id / action_type / target_type / target_id / summary / before_snapshot(JSONB) / compensation(JSONB) / reversible / status / created_at / superseded_at / undone_at；索引 (account_id, conversation_id, status)。

## 7. 接线点

| 能力 | 接线位置 | 说明 |
|---|---|---|
| 规则审查 | `function_call_agent` 确认分支 | 替代 `_smart_approval_allows` 的单一判断，返回 allow/confirm/deny |
| 内容审查 | 同上，`needs_model` 时 | 未绑定模型 → confirm |
| 授权读写 | `GET/PUT /account/action-grants` | 前端 5 个开关 |
| 撤销登记 | `ProactiveActionService.execute` 等写动作 | 首个接入：`schedule_reenable` |
| 撤销覆盖 | 用户消息落库处 | 新指令覆盖上一条 |
| 撤销 API | `GET /account/undo-current`、`POST /account/undo` | 前端「撤销上一步」 |

## 8. 验收

- 单测：后果解析、规则四档、授权默认值、模型只升不降、超时 fail-closed、撤销状态机、覆盖触发；
- 真机：关闭「对外发送」授权后发送类工具必须确认；开启且内容安全时自动执行；撤销一次可逆动作成功、下一步操作后按钮消失；
- 前端：`vue-tsc`、i18n parity、审批页开关与撤销入口可操作；
- 回归：`test/internal/service/test_action_*`、`test/internal/service/test_proactive_*`、`test/internal/migration`。
