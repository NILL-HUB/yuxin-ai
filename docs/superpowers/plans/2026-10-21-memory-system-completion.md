# 记忆系统补全（实施计划）

> 状态：**第一批已落地并完成真实链路验证（2026-10-21，账号 NILL）**
>
> - 代码：T1–T6 全部完成（画像持续同步 / 晋升阈值双态 / curated 进画像 /
>   检索访问反馈 / 日记反哺 / `UserProfile` 清理）。
> - 单测：`api/test/internal/service/memory` 471 项通过。
> - 真机验证：对话写入 curated（`explicit_category=preference`）→ Neo4j 生成
>   `candidate` 画像（`is_active=true`）→ Digest 渲染出新偏好 → 检索命中后
>   `access_count` 0→1 → 日记提炼扫描 40 条、产出 1 条 Episode（无
>   `explicit_category`）并标记 40 条 `processed`。
> - 真机暴露并修复：① 内容级 key 导致单条陈述永远达不到阈值 → 改为
>   candidate/promoted 双态（两态均渲染）；② `COALESCE(is_active, true)` 导致
>   失效画像无法恢复 → upsert 时置 `is_active = true`。
>
> 第二批进展（2026-10-21）：**行为层最小闭环已落地**——`BehaviorSignalCollector`
> 从 `audit_log` / `tool_confirmation` / `schedule_task_run` 聚合信号，巩固阶段
> `behavior_digest` 归纳为 curated 记忆并进入画像 candidate；真机验证采集 791 个
> 信号、产出 3 条行为偏好（偏好/厌恶/习惯）并渲染进 Digest。
> 应用内写入仍未开始；消息编辑、追问次数、主动建议反应（信任账本）等信号未接入。
> 依据：[proactive-agent-ecosystem.md](../../prd/proactive-agent-ecosystem.md) §七 7.2、§九；[memory-system/00-overview.md](../../prd/memory-system/00-overview.md)
> 目标：把「半可用」的记忆层补成可闭环——**新偏好能持续进入画像、日记能反哺长期记忆、检索能校准记忆价值**。

---

## 1. 勘察结论（代码验证，2026-10-21）

| # | 断链 | 位置 | 影响 |
|---|---|---|---|
| 1 | 画像冻结 | `digest_manager._fetch_profile`：`stored` 非空即 return，永不同步新 Episode | 新说的偏好不进画像，连显式记忆段也不渲染 |
| 2 | 阈值无消费者 | `profile_promote_min_episodes` 只被写入/文档引用，`sync_from_explicit_episodes` 不判断 | 单条陈述即成永久画像 |
| 3 | curated 不进画像 | `write_agent_curated` 的 Cypher 不写 `explicit_category`，而画像只查非空该字段 | Agent 主动记下的重要事实进不了画像 |
| 4 | 访问反馈不闭环 | `MemoryRetriever.retrieve` 不更新命中节点的 `access_count` / `last_accessed` | 记忆价值无法校准，显著性失准 |
| 5 | 日记不反哺 | Diary 由 `write_diary_path` 写入，仅被 `purge_expired_diary` 删除；巩固 Phase 1 只查 Episode | 30 天流水白写，长期记忆无增量 |
| 6 | 死模型 | `memory_models.UserProfile` 零生产引用 | 认知负担 |

---

## 2. 设计决策

**D1 画像同步前置到 Digest 重建**
`_fetch_profile` 在读取 `get_profile_text` 之前无条件执行 `sync_from_explicit_episodes`。Digest 有 Redis 缓存、且写入/巩固后会失效，重建频率可控；同步本身只扫 `explicit_category IS NOT NULL` 的 Episode，且幂等。

**D2 日记按天聚合提炼成 Episode，不设 `explicit_category`**
Diary 是「用户问 + 助手答」的流水，直接逐条提炼噪声大。改为：巩固第一阶段取近 7 天未处理的 Diary，**一次 LLM 调用**提炼 0–5 条长期要点，写成一条 `memory_type='daily_digest'` 的 Episode，并标记源 Diary `processed=true`。
**不写 `explicit_category`**——日记汇总是系统推断，不是用户明确陈述，不得进入画像（警戒线 18：记忆污染）。

**D3 访问反馈只在最终返回集上 best-effort 回写**
`retrieve()` 在早停截断后、返回前，对最终 `results` 的 `memory_id` 批量 `touch_access`。System 1 摘要命中的是 Digest 文本，不涉及具体节点，不回写。失败只记日志，绝不影响召回。

**D4 阈值不达标的 bucket 不晋升，但单条陈述仍可见**
`episode_count < profile_promote_min_episodes` 的 bucket 跳过 upsert；单条显式陈述仍由 `_fetch_explicit_memories` 渲染进画像段，用户不会「说了却没记住」，只是不会变成稳定画像节点。

**D5 curated 的 `memory_type` 映射为 `explicit_category`**
`preference/habit/identity/goal/capability` 直接映射；`episode` 不设（不作为画像依据）。`metadata.explicit_category` 可显式覆盖。

---

## 3. 任务清单（TDD，逐项提交）

| # | 任务 | 测试文件 | 验收 |
|---|---|---|---|
| T1 | 画像持续同步 | `test_memory_system_completion.py` | 有存量画像 + 新显式 Episode 时，`update_digest` 会调用 `sync_from_explicit_episodes` |
| T2 | 阈值消费 | 同上 | 1 条陈述不晋升；达到阈值才 upsert |
| T3 | curated 进画像 | 同上 | curated 写入带 `explicit_category`；episode 类型不带 |
| T4 | 访问反馈 | 同上 | `retrieve` 命中后调用 `touch_access`；异常不影响返回 |
| T5 | 日记反哺 | 同上 | 近 7 天 Diary 被聚合提炼为 1 条 Episode 并标记 processed；无内容不写 |
| T6 | 死模型清理 | — | `UserProfile` 删除后全仓无引用、测试通过 |

---

## 4. 验收标准

- `pytest api/test/internal/service/memory -q` 全绿。
- 新偏好写入后，下一次 Digest 重建即可在画像中看到（无需等巩固任务）。
- 检索命中会改变节点的 `access_count`。
- 巩固运行后，日记能生产出 `daily_digest` Episode；日报不进入画像。
- 无新增死代码；`UserProfile` 清理完成。

---

## 5. 不在本批（第二批）

| 项 | 原因 |
|---|---|
| 行为层记忆（工具调用 / 审批决议 / 编辑 / 取消 → 归纳） | 需新增采集表与归纳任务，涉及隐私边界与产品口径，单独一批 |
| 应用内（WebApp / 应用调试 / 外部 async chat）写入 | 涉及 owner 语义与是否留痕的产品决策，单独一批 |
| 画像「行为推翻陈述」的冲突记录 | 依赖行为层先落地 |

---

## 6. 后续节点：N1 动态流 + 信任账本（已落地，2026-10-21）

| 产物 | 位置 |
|---|---|
| 表 + 迁移 | `proactive_feed`；`migration/versions/bf3e4f5a6b7c_add_proactive_feed.py`（down_revision=`ac2d3e4f5a6b`） |
| 服务 | `internal/service/proactive_feed_service.py`（发布幂等 / 列表 / 已读 / 反馈） |
| 路由 | `GET /proactive-feed`、`POST /proactive-feed/<id>/read`、`POST /proactive-feed/<id>/feedback`（`home_misc_routes.py`） |
| 接线 | `ScheduleExecutionService._finish_run` → `_publish_feed`（定时任务成功/失败） |
| 前端 | `ui/src/views/space/approvals/ListView.vue`（新增「小钰动态」页签）+ `services/proactive-feed.ts` + `approvals` i18n |
| 信任账本 | 反馈写入 curated 记忆（`origin=proactive_feedback`），进画像 candidate |

真机验证：发布 1 条 → 列表可见（带 reason）→ `useful` 反馈 → `status=acted`、记忆表出现
`preference` 记录。i18n parity 7 项通过；N1 单测 6 项 + 迁移图守卫 7 项通过。

---

## 7. N2 主动性档位 + 决策内核（已落地，2026-10-21）

| 产物 | 位置 |
|---|---|
| 档位字段 + 迁移 | `account_setting.proactivity_level`；`c9f5a6b7c8d9_add_proactivity_level.py`（down_revision=`bf3e4f5a6b7c`） |
| 决策内核 | `internal/service/proactive_decision_service.py`：silent / feed / confirm / execute；每日预算（默认 5）；高风险一律 confirm |
| 路由 | `GET/PUT /proactive-feed/settings` |
| 接线 | `ScheduleExecutionService._publish_feed` 先过 `decide()`，silent 不写动态 |
| 前端 | 审批页「小钰动态」页签顶部三档选择（`results_only` / `opportunities` / `autonomous`） |

真机验证：默认 `results_only` → PUT `opportunities` → GET 回读一致。
单测 8 项 + N1/N2/迁移守卫共 21 项通过；i18n parity 7 项、vue-tsc 无错误。

---

## 8. N3 首个内部事件 + 影子模式（已落地，2026-10-21）

| 产物 | 位置 |
|---|---|
| 连续失败事件 | `ScheduleExecutionService._maybe_disable_after_consecutive_failures`：连续第 3 次失败 → `_publish_failure_streak` → 决策内核 → 动态流（幂等 source=`failure-streak:{task_id}:3`） |
| 影子模式 | 决策 `silent` 时写 `status='shadow'` 行；列表默认过滤，`GET /proactive-feed/decision-stats?days=7` 统计决策分布 |
| 预算接线 | `_publish_feed` 先过 `decide()`；silent 落影子行，不进入用户列表 |

真机验证：shadow 条目写入后用户列表仍为 1 条（不含影子）；统计接口返回
`{"total":2,"by_decision":{"silent":1,"unknown":1}}`。调度/主动式相关 143 项测试通过。

### N3 补充：静默时段（2026-10-21）

`ProactiveDecisionService.decide` 新增 `quiet_start=22` / `quiet_end=8`：
静默时段内 autonomous 的 `execute` 降级为 `feed`（写入动态流，不自动执行）；
跨午夜边界（22:00 含、08:00 不含）由 `_in_quiet_hours` 判定，单测 3 项覆盖。

### N3 补充：静默时段可调（2026-10-21）

`account_setting` 新增 `proactivity_quiet_start` / `proactivity_quiet_end`（迁移
`d1a6b7c8d9e0`）。`GET /proactive-feed/settings` 返回 `quiet_hours`，
`PUT` 可只改档位或只改静默时段；审批页「小钰动态」页签提供 0–23 时选择，
夜间工作者可把静默窗口整体平移（如 02:00–10:00），start == end 表示不启用。

真机验证：默认 22–8 → PUT 02–10 → 回读一致。单测 18 项、i18n parity 7 项、
vue-tsc 通过。

### N3 补充：智能调节（2026-10-21）

- `account_setting.proactivity_auto_adjust`（迁移 `e1b7c8d9e0f1`，默认 true）。
- `ProactivePersonalizationService`：
  - `profile_active_hours`：近 30 天 `audit_log` 按小时分布 → 最长连续非活跃窗口（限 4–14h）；样本 <20 或全时段活跃则不调整。
  - `adjust_level`：近 30 天信任账本，连续 2 次 not_useful 降一档；3 次 useful 且零 not_useful 升一档，6 次才升到 autonomous。
  - `auto_adjust`：开关开启时每日巩固调用；关闭时零写入。
- 真机：NILL 推断静默 `02:00–06:00`，档位保持 `opportunities`（反馈样本不足）。
- 前端：审批页「小钰动态」顶部加「智能调节」开关（默认开），开启时档位与静默下拉置灰；三档各带一行功能描述；动态 kind 走 i18n（定时任务完成/任务失败/发现/系统）。

---

## 9. P0 体验闭环（2026-10-22 凌晨）

| 项 | 实现 |
|---|---|
| 动态条目跳转 | 标题可点击；`payload.task_id` 存在时跳 `/schedules/runs/<task_id>?name=...`；payload 已补 `task_name` |
| 已处理历史 | `GET /proactive-feed?scope=pending|processed|all`；页面右上角「未处理 / 已处理」切换 |
| 列表默认过滤 | 默认只返回 `unread`/`read`；`acted`/`dismissed`/`shadow` 不回到待看列表 |
| 开启即计算 | `set_auto_adjust(true)` 立即执行一次 `auto_adjust`，不必等次日巩固 |

**用户视角真机验证（Playwright + Chromium）**：
登录 → 审批中心 → 小钰动态 → 未处理可见 → 点「没用」→ 成功提示 + 条目消失 →
切「已处理」可见 → 点标题跳转 `/schedules/runs/<真实 task_id>` 成功。
另验证三档描述、智能调节开关、静默时段 02:00–06:00（自动推断值）。

---

## 10. P1–P3 全量落地（2026-10-22 凌晨）

| 项 | 实现 |
|---|---|
| P1-5 配额将尽 | `ProactiveEventService.check_quota_low`（日级幂等，余额 ≤100 触发，默认档也进待处理） |
| P1-6 设备离线 | 任务失败且错误含「离线/不在线」时 `report_device_offline`（不扫描全部设备，避免噪音） |
| P1-7 目标对象 | `user_goal` 表 + `UserGoalService` + `goal_tool`（create/list/update_progress）+ 巩固停滞检测 |
| P1-8 外部事件 | **明确不做**：依赖邮件/日历/IM 官方接口与合规评估，仅保留事件源抽象 |
| P2-9 活跃时段 | 工具/审批活动 + 用户消息两路合并统计 |
| P2-10 可解释 | `GET settings.active_profile` + 前端「依据：近 N 天在 X–Y 点活跃」 |
| P2-11 时区 | `account_setting.timezone`（默认 Asia/Shanghai），静默按用户时区解释；前端自动上报浏览器时区 |
| P2-12 档位通知 | 自动升降档时写一条 system 动态（日级幂等） |
| P3-13 admin 视图 | `GET /admin/proactive-stats` + 全局控制配置页统计卡片（决策分布/影子/活跃用户） |
| P3-14 投递分级 | `DELIVERY_LEVELS`（0 静默 / 1 动态 / 2 需动作 / 3 强触达）写入 payload；实际推送待载体就绪 |
| P3-15 信任账本 | `GET /proactive-feed/trust-stats` + 设置区「近 30 天：有用 X · 没用 Y」 |

真机验证：Agent 对话调用 `create_goal` 成功落库；目标停滞进入「待处理」；
统计接口返回决策分布与信任计数。主动式相关单测 44 项通过。

### 智能调节改为按周加权（2026-10-22）

- 新增 `proactive_weighting.decay_weight`：指数衰减，半衰期 7 天（一周前 0.5、两周前 0.25）。
- 活跃时段：数据窗口仍为 30 天，但按天加权后再推断静默窗口；`active_profile` 返回 `weighting=weekly_decay`、`weighted_samples`、`half_life_days`。
- 档位：信任账本按反馈时间加权，近期约 2 次「没用」降档、约 2 次「有用」升档、约 5 次升到 autonomous；30 天前的旧反馈不再压过最近一周。
- 信任账本统计同样加权；前端文案改为「按周加权反馈 / 按周加权依据」。
- 配置：`personalization_half_life_days=7`（可调）。
- 真机：活跃样本 1113 → 加权 556.6；信任 有用 0.9 / 没用 1.8。单测 125 项通过，UI 文案验证通过。

---

## 11. 2026-10-22 续作：应用内写入、目标可见、预执行

| 项 | 实现 |
|---|---|
| WebApp 写入记忆 | worker 收尾后调用 `MemoryWriteService.write_from_conversation`；真机验证写入 Episode（session_id 对应会话） |
| 目标上下文 | `UserGoalService.build_context` 注入对话 `user_memory`，Agent 可直接说出用户目标 |
| 目标可见 | `GET /goals` + 审批中心「小钰动态」目标卡片（进行中数量、标题、最后进展） |
| 预执行首个动作 | 连续失败被停用的任务 → `ProactiveActionService.prepare_schedule_reenable` 创建待确认 → 确认后启用任务（可再次停用回滚） |
| 迁移补齐 | `ac2d3e4f5a6b`、`c9f5a6b7c8d9` 此前漏跟踪，导致悬空与多 head，已补提交 |

真机：WebApp 对话写入 Episode；Agent 回答包含「小红书 1 万粉」目标；预执行
停用→准备→确认→恢复 HTTP 200；UI 全链路（待处理/动态/已处理、目标卡、按周加权、
信任统计、预执行建议）全部通过。主动式测试 129 项 + 迁移守卫 7 项通过。
