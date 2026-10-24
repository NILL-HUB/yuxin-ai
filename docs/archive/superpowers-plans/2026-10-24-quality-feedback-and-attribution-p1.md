# 用户反馈入口与 LLM 失败归因（P1）实施计划

- 日期：2026-10-24
- 状态：已完成（2026-10-24）
- 前置：质量信号事实层 P0（`message.outcome` / `task_episode` / 纠正与重问检测）已落地。

## 1. 目标

P0 解决了「自动测得准」，P1 补两类信号：

1. **显式反馈入口**：用户一键点赞/点踩（原因可选），作为最高优先级的验证信号——
   点踩不直接改配置，而是把对应 episode 优先标为 `unresolved` 并进入后续归因。
2. **LLM 失败归因**：对仍无归因的失败样本，离线分类到固定枚举，替代自由文本。

## 2. 范围

### 本期

- 新表 `message_feedback`（按 `account_id + message_id` 唯一，重复提交覆盖）。
- 用户端 `POST /conversations/<conversation_id>/messages/<message_id>/feedback`。
- 回填 `task_episode`：负反馈 → `unresolved + result_unacceptable`（仅 pending/resolved）；
  正反馈 → `resolved`（仅 pending）。
- 前端消息操作区加赞/踩；点踩后展示原因 chips（可选，不选也可提交）。
- 巩固链新增 `attribution` 阶段：对 `failed/unresolved` 且 `attribution=''` 的样本，
  用 LLM 分类到 `capability_gap / tool_failure / tool_misuse / context_gap /
  intent_misread / execution_instability / result_unacceptable / user_misuse / new_requirement`。

### 非目标

- 进化提案队列、回归集、影子运行、灰度发布（P2）。
- 管理端质量看板 UI（先由 episode 表 + 既有 admin 观测中心承载）。
- 非助手链路的反馈入口。

## 3. 设计

### 3.1 message_feedback

| 列 | 类型 | 说明 |
|---|---|---|
| `id` | UUID PK | |
| `account_id` | UUID, idx | 反馈人 |
| `app_id` | UUID | |
| `conversation_id` | UUID, idx | |
| `message_id` | UUID | 唯一约束 `(account_id, message_id)` |
| `rating` | String(16) | `positive` / `negative` |
| `reason` | String(64) | `incorrect / incomplete / misunderstood / slow / other`，可空 |
| `comment` | Text | 可选补充 |
| `source` | String(32) | 固定 `message_actions`，便于未来扩展入口 |
| `metadata` | JSONB | 预留 |
| `created_at` / `updated_at` | DateTime | |

### 3.2 回填规则

- `negative`：episode `pending/resolved` → `unresolved`，`attribution=result_unacceptable`；
  `user_reaction.feedback='negative'`、`feedback_reason`、`feedback_at`。
- `positive`：episode `pending` → `resolved`（不覆盖 failed/abandoned）。
- 改评（赞→踩）按最后一次覆盖，`user_reaction` 保留 `feedback_history` 最近 5 条。

### 3.3 LLM 归因

- 输入：`task_signature`（query 摘要）、`answer` 前 500 字、`end_reason`、
  工具失败计数与失败 decision 分布、是否被用户纠正/重问、是否有点踩及原因。
- 输出：固定枚举之一 + 一句理由；解析失败不写（不产生垃圾）。
- prompt key：`task_failure_attribution`（`system_prompts.yaml`，可被 admin 覆盖）。
- 成本：每账号每轮最多 `attribution_max_items`（默认 5）；只处理归因为空的失败样本。

## 4. 实施步骤

| # | 内容 | 验收 |
|---|---|---|
| 1 | 迁移 `message_feedback` + 模型 | 单 head（接 q1a2b3c4d5e6） |
| 2 | `MessageFeedbackService` + 回填 episode | 单测：正/负反馈、改评、归属校验失败 |
| 3 | 用户端路由 + 注册 + 权限 | 单测：非本人消息拒绝；重复提交覆盖 |
| 4 | 前端 `AiMessage.vue` 赞/踩 + 原因 chips + service + i18n | 类型检查通过；i18n parity 通过 |
| 5 | 巩固链 `attribution` 阶段 + prompt | 单测：枚举解析、失败降级、条数上限 |
| 6 | 文档同步 + 提交 | 03 模块文档、memory 文档、计划归档 |

## 5. 验收

- 用户点踩后，`message_feedback` 有记录，对应 `task_episode.outcome=unresolved`。
- 用户点赞后，`pending` 的 episode 变 `resolved`；已失败的保持不变。
- 同一用户对同一消息改评，只有一行记录（唯一约束 + upsert）。
- 离线归因把无归因的失败样本补齐为固定枚举；LLM 不可用时静默跳过。
- 迁移图单 head；前端 i18n parity 测试通过。

## 6. 落地结果（2026-10-24）

| 提交 | 内容 | 关键入口 |
|---|---|---|
| `f62c8821` | 反馈表 + 用户 API + episode 回填 | `POST /conversations/<cid>/messages/<mid>/feedback`；`MessageFeedbackService.submit` |
| `39145989` | 前端赞/踩 + 原因 chips | `AiMessage.vue` 操作区（有 `message_id` + `conversation_id` 且非流式中显示） |
| `b9de1eca` | LLM 失败归因 | `ConsolidationEngine._phase_failure_attribution` → `TaskEpisodeService.attribute_failures` |

测试：反馈服务 6 条、归因 4 条；记忆子系统 483 条回归通过；前端 `vue-tsc` 与
i18n parity 通过。

已知限制：
- 刷新后不回显已选反馈（消息列表未 join `message_feedback`），只保证改评幂等。
- 归因输入不含回答正文（`task_episode` 只存query 摘要），`intent_misread` 依赖
  纠正词与用户反应推断。
- 反馈入口只覆盖助手主页对话；移动端 / 我的应用面板未透传 `conversation_id`。
