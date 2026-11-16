# 单会话长期使用：强化分段召回（A）+ 自动轮换交接（B）

- 日期：2026-11-16
- 状态：已落地（2026-11-16）
- 关联：极简面板（对话/语音即一切）要求用户可能长期只用一个会话；本计划解决其上下文承载力。

## 1. 目标

| 编号 | 目标 | 验收口径 |
|---|---|---|
| A | 长期单会话也能召回早期关键信息 | 摘要上限 300→1600 字；跨段召回从「最近 5 段 + 2 段字符重合」升级为「扫描 40 段 + 相关度重排取 3 段」；分段触发从「60 条回答」升级为「条数 / token / 时间」三选一；摘要失败不再卡住边界（确定性降级摘要） |
| B | 用久了自动换一条会话，用户无感知 | `message_seq≥300` 或空闲≥N 小时时自动新建会话；交接 fact_ledger / 最新段摘要 / 设备绑定 / 上一会话指针；SSE 首帧回传新 conversation_id，前端零改动 |
| 性能 | 单会话不为 O(N) 查询拖慢 | `is_new` 走计数器；会话算力汇总改 JOIN/GROUP BY；补 `(created_by, created_at DESC)` 索引 |

## 2. 现状证据（代码级）

- 分段触发只有 `len(messages) >= 60`（`context_segment_service.py:299-311`）；`ContextOrchestrator.should_compact()` 无生产调用点。
- 摘要 prompt 限 300 中文字（`system_prompts.yaml:476`）；`context_text()` 只读 `recall_limit+2=5` 段，旧段按单字重合打分（`context_segment_service.py:88-107`）。
- 摘要失败返回空且不推进边界（`context_segment_service.py:320-326`），下一轮 `extract_recent_after(limit=None)` 会读全量历史。
- `Conversation.is_new` 每轮 `COUNT(*)`（`model/conversation.py:90-98`）；`summarize_conversation_credits` 把全量 message id 装进 `IN`（`conversation_service.py:760-786`）。
- 无自动开新会话/归档/空闲超时；`_get_or_create_assistant_agent_conversation()` 只在 `force_new` 时新建（`assistant_agent_service.py:546-601`）。
- 事实台账 40 条 / 3000 字符（`context_segment_service.py:31-33`），只在关段时更新。
- 长期记忆按账号，与会话解耦（`user_memory_recall.py`），单会话不污染记忆。

## 3. 设计

### 3.1 新增配置（admin `global_control_config.context_budget`）

| key | 默认 | 语义 |
|---|---|---|
| `segment_close_max_messages` | 60 | 边界后「有回答」的消息数达到即关段（0=关闭该条件） |
| `segment_close_max_tokens` | 8000 | 边界后消息估算 token 达到即关段（0=关闭） |
| `segment_close_max_age_hours` | 24 | 距上一段结束超过 N 小时且有待摘要消息即关段（0=关闭） |
| `segment_recall_scan` | 40 | 跨段召回扫描的最近段数（含最新段） |
| `summary_max_chars` | 1600 | 单段摘要生成后的硬截断（字符） |
| `rotation_enabled` | true | 是否启用自动轮换 |
| `rotation_max_turns` | 300 | `message_seq` 达到即轮换（0=关闭） |
| `rotation_idle_hours` | 0 | 最后消息距今超过 N 小时即轮换（0=关闭） |

落点：`GlobalControlConfigService.DEFAULT_CONFIGS` + `_SECTION_FIELD_TYPES` + admin 表单（`GlobalControlConfigView.vue`）+ zh/en i18n。运行时统一 `GlobalControlConfigService.get_context_budget()`（30s 缓存）读取，不新增 env。

### 3.2 迁移（单 head → 新 head）

- `conversation.previous_conversation_id`（UUID, nullable）+ 索引 `conversation_previous_conversation_idx`
- `conversation.handoff_summary`（Text, not null, default ''）
- `message` 复合索引 `message_created_by_created_at_idx`（created_by, created_at DESC）
- revision `z1a2b3c4d5e6`，`down_revision = 'y2d3e4f5a6b7'`；downgrade 对称删除。

### 3.3 A：分段与召回

**触发**（`maybe_close_after_turn`）：
```
force → 关段
否则：满足任一 → 关段
  · count >= segment_close_max_messages
  · est_tokens >= segment_close_max_tokens
  · age_hours >= segment_close_max_age_hours 且 count >= 2
```
token 估算复用 `internal/core/memory/token_estimate.estimate_text_tokens(query+answer)`；时间基准 = 上一段 `end_message.created_at`（无段则最早待摘要消息）。

**摘要**：prompt 上限改 1200-1600 字；生成后按 `summary_max_chars` 截断。

**降级**：摘要为空时用 `_fallback_summary(messages)`（最近 ≤12 条，`用户/助手` 各截 120 字，硬截 `summary_max_chars`）→ `close_segment(trigger="degraded")`，边界必然推进。

**召回**（`context_text`）：
1. 取最近 `segment_recall_scan` 段（默认 40），最新段 = 上一段摘要，其余为候选；
2. 候选打分：`2*大词重叠 + 1*单字重叠 + 事实 key 命中 + 0.5*新近度`（纯函数，无 LLM/向量）；
3. 取前 `3` 段，渲染顺序：更早摘要 → 上一段摘要 → `handoff_summary`（若有）→ 事实台账；
4. 仍按 `max_tokens` 从头部裁剪（保留尾部最新内容）。

**is_new**：`message_seq > 1` → False；`message_seq` 为 0（历史未回填）时回退 COUNT（保持旧行为），避免误判。

### 3.4 B：自动轮换 + 交接

**判定**（纯函数 `_should_rotate(conversation, last_message_at, cfg, now)`）：
- `rotation_enabled` 且（`rotation_max_turns>0 && message_seq>=阈值` 或 `rotation_idle_hours>0 && 空闲达标`）。
- 只在「解析助手会话」时判定一次（每轮入口），不在流式过程中反复判定。

**交接**（`_rotate_conversation`，账号行锁内重建）：
1. 新建 Conversation（同 app_id / created_by / invoke_from=`assistant_agent`）；
2. 复制 `fact_ledger`、`desktop_device_id`；
3. `handoff_summary` = 旧会话 `latest_summary()`（截断 `summary_max_chars`）；
4. `previous_conversation_id = 旧会话 id`；
5. 更新 `account.assistant_agent_conversation_id`；
6. 旧会话不动（不删除、不归档，可在完整面板「最近对话」回看）。

**手动 force_new**：保持现状（不交接），仅记录 `previous_conversation_id`，尊重用户「重新开始」预期。

**前端**：不改。SSE 首帧已带新 conversation_id，HomeView 已同步路由。

### 3.5 性能修复

- `Conversation.is_new`：计数器优先，0 时回退 COUNT。
- `summarize_conversation_credits`：`CreditTransaction JOIN Message ON source_id=Message.id`，按 conversation_id 过滤后 GROUP BY，去掉全量 IN。
- 新索引：`message(created_by, created_at DESC)`。

## 4. 任务分解（TDD：先写失败测试再实现）

| # | 任务 | 文件 | 测试 |
|---|---|---|---|
| T1 | 迁移 + 模型字段 | `internal/migration/versions/z1a2b3c4d5e6_*.py`、`internal/model/conversation.py` | `test_migration_graph_integrity`（自动）、字段存在断言 |
| T2 | 配置项（服务+类型） | `global_control_config_service.py` | `test_global_control_config*` 新增默认值/校验用例 |
| T3 | admin 配置表单 + i18n | `GlobalControlConfigView.vue`、`zh-CN/en-US/admin/globalControlConfig.ts` | i18n parity、组件冒烟（现有） |
| T4 | A 纯函数：选段打分 / 触发判定 / 降级摘要 | `context_segment_service.py` | `test_context_segment_service.py` 新增 6+ 用例 |
| T5 | A 接线：触发 + 召回 + 降级 + 摘要上限 | `context_segment_service.py`、`system_prompts.yaml` | 同上 + 配置读取用例 |
| T6 | is_new + credits 性能修复 | `model/conversation.py`、`conversation_service.py` | `test_conversation_service.py` credits 用例改造 |
| T7 | B 纯函数 + 轮换交接 | `assistant_agent_service.py` | 新增 `test_conversation_rotation.py`（替身，不连库） |
| T8 | 索引迁移验证 | 迁移 | `verify_migration_upgrade`（已有守卫） |
| T9 | 文档同步 | `docs/prd/*`、`docs/README.md`、本计划状态 | — |
| T10 | soak 脚本 | `api/scripts/session_soak_bench.py` | 本地脚本（需 DB；输出 p50/p95） |

## 5. 回滚

- 迁移 downgrade 删除 3 个对象；配置项回默认（关闭 rotation、触发阈值回 60）。
- 代码回滚后：`handoff_summary` / `previous_conversation_id` 不被读取，无副作用。
- 分段召回降级为旧逻辑只需把 `segment_recall_scan` 调回 5（保留代码路径）。

## 6. 验收

1. 单测：新增用例全绿 + 既有 context/budget/conversation 测试不回归。
2. 迁移：`graph_guard` 单 head；容器内 `alembic upgrade head` 成功。
3. 端到端（本地）：
   - 造 70 轮会话 → 自动关段；`context_text` 能召回早期关键词。
   - 把摘要 LLM 置空 → 仍能关段（trigger=degraded），下一轮上下文不读全量。
   - 把 `rotation_max_turns` 调到 5 → 第 6 轮自动换会话，fact_ledger/设备绑定/handoff 摘要出现在新会话。
4. soak（1000 轮合成）：prompt token 不随轮数增长、摘要调用次数 ≈ 轮数/60、credits 与消息分页 p95 不随轮数线性增长。

## 7. 风险

- 摘要 prompt 加长会增加单次成本与延迟（异步线程执行，不阻塞 SSE）；失败已有降级兜底。
- 轮换会让「最近对话」出现多条；极简面板不暴露切换，靠「上次聊到哪」和完整面板回看。
- 召回打分仍是词面级，不是语义级；本计划只保证「早期内容可被取到」，语义召回留待后续（避免引入向量成本）。
- `handoff_summary` 与 fact_ledger 都注入，注意 summary 预算上限（从尾部裁剪，手写顺序保证最新优先）。

## 8. 落地结果（2026-11-16）

| 项 | 结果 |
|---|---|
| 迁移 `z1a2b3c4d5e6` | 容器内 `alembic upgrade head` 成功；`conversation.previous_conversation_id` / `handoff_summary` 与两个索引已验证存在；迁移图单 head |
| A 关段触发 | `decide_segment_close` 三条件 + 配置化；`maybe_close_after_turn` 接线，`active_ratio` 死参数已删 |
| A 摘要 | `conversation_summarizer_template` 上限改 1200–1600 字；生成后按 `summary_max_chars` 截断 |
| A 降级 | 摘要模型失败 → `build_fallback_summary` + `trigger=degraded`，边界必然推进 |
| A 召回 | `context_text` 扫描 `segment_recall_scan`（默认 40）段，`select_recalled_summaries` 词面 + 新近度重排取 3；召回段在 summary 预算内**预留 35%**（避免最新摘要把召回挤成 0）；`handoff_summary` 一并注入；摘要截断统一尾部保留最新 |
| B 轮换 | `_maybe_rotate_conversation` / `_rotate_conversation` 接线；交接 fact_ledger / 最新摘要 / 设备绑定 / 上一会话指针；并发双检复用已轮换结果 |
| 性能 | `is_new` 走 `message_seq`（0 回退 COUNT）；算力汇总改 JOIN/GROUP BY；新索引 `message(created_by, created_at DESC)` |
| admin | `context_budget` 新增 8 字段（默认值 + 类型校验 + 允许 0 的白名单）；前端表单与 zh/en i18n 同步，parity 测试通过 |
| 测试 | 分段服务 17 项、轮换 7 项、会话/上下文/OpenAPI/WebApp 93 项、助手服务 74 项全部通过 |
| soak | `api/scripts/session_soak_bench.py --turns 1000`：上下文 1173→1250 字符（+6.6%）、7 段、credits p95 47.9ms、合成数据自动清理 |

## 9. 未完成 / 后续

- 真实账号跨月 soak（合成语料不等于真实分布）。
- 轮换端到端（真实账号指针切换）未在开发库执行，避免噪声污染用户账号；单测已覆盖交接字段与指针更新。
- 跨段召回仍是词面级；语义重排（embedding / rerank）留待独立演进。
- `conversation_segment` 在会话彻底删除时仍残留（既有缺口，soak 脚本已手动清理）；建议单独迁移补清理。
