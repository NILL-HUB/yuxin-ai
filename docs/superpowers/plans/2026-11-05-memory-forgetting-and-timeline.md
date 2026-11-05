# 记忆遗忘与时间线（cold 深回忆 / 日记分层 / 曲线校准）

日期：2026-11-05
状态：已落地（2026-11-05）
关联：`docs/prd/memory-system/00-overview.md`、`02-storage-and-retrieval.md`、`03-consolidation-skill-policy-api.md`

## 1. 问题（已实测）

1. **cold 层不可读**：设计为 L3（90 天+）且「按需拉回热层」，实现却在 24 天进入 cold，且
   没有任何召回/恢复入口；归档对象存储后 `is_active=false`，全端不可见。
2. **日记对话不可读**：`我昨天做了什么` 在 qatest / NILL 均返回 0 条（NILL 近 7 天有 16 条
   日记）。原因：temporal 视图只有 Diary + BM25 短语查询，Diary 无向量/无边。
   唯一读取入口是 admin 列表。
3. **日记摘要也会被 30 天清理**：摘要写回 Diary 层，`purge_expired_diary` 不区分类型；
   `digest_kind` / `source_diary_ids` 未落库，无法区分与单独保留。
4. **遗忘曲线与设计不一致**：设计 L1 7 天 / L2 7–90 天 / L3 90+；实现 λ=0.05、
   warm_threshold=0.3 → 24 天即 cold。
5. **显著性不参与巩固**：`salience_score` 只加召回排序 0~15%，不改变衰减速率；赫布
   `cooccurrence` 项从未写入（恒 0），边权重实际只有时间衰减。

## 2. 产品决策（2026-11-05 已确认）

- **cold：可深召回**。默认不注入；显式回忆（「很久以前/曾经/还记得」）或首轮结果不足时
  第二段检索 cold，结果标注「较早记忆」，命中后由下一轮巩固按访问时间自然升温。
- **日记：周 / 月 / 永久三层摘要**。原始流水短期保留；摘要按日、周聚合，只记值得记的；
  永久层可低价值下沉 cold（仍可深召回）。
- **遗忘曲线：90 天 + 显著性调节**。普通记忆 7 天 hot、7–90 天 warm、90 天+ cold；
  高显著性记忆衰减更慢。

## 3. 设计

### 3.1 冷层深召回（检索层）

- `RetrievalOptions.tier_mode: "hot_warm" | "all" | "cold"`（默认 `hot_warm`）。
- `MemoryRetriever._recallable_clause(alias, tier_mode)` 单点生成图分支层级谓词；
  向量 SQL 同步参数化；`_get_node_data` / `_tkg_recall` / `_community_recall` /
  `_graph_spread` 全部接受 `tier_mode`，禁止分支绕过。
- `MemoryRecallPlan.allow_cold`（规则）：
  - `intent in (reflection, meta)` 或 `self_reference`；
  - 查询含「很久以前/以前/曾经/还记得/去年/小时候/过去/从前」→ `cold_priority=True`。
- `retrieve()`：
  1. 正常检索 hot+warm；
  2. 若 `allow_cold` 且（`cold_priority` 或结果数 < `cold_min_results=2`）→ 第二段
     `tier_mode="cold"`，`top_k=3`；
  3. cold 结果只做主题相关性过滤（跳过 `min_score`，因时间衰减必然低分），去重后追加，
     `metadata.memory_tier="cold"` / `is_old_memory=True`；
  4. 注入文本对 cold 条目加「（较早记忆）」前缀。
- 访问反馈：cold 命中同样触发 `touch_memory_access`，下一轮 tier 扫描按新访问时间升温。

### 3.2 遗忘曲线校准

- `DecayConfig.warm_threshold: 0.3 → 0.01`：λ=0.05 时 hot≈7 天、warm≈7–92 天、cold≈92 天+。
- 新增 `DecayConfig.salience_decay_relief = 0.5`：
  `λ_eff = λ * (1 - relief * clamp(salience, 0, 1))`；仅作用于
  `compute_node_tier`（节点保留层），边权重仍按原 λ 计算，最终取较强层。
- `_apply_node_time_tiers` 读取 `n.salience_score`；`retention='permanent'` 的节点不参与
  自动降级。
- 文档修正 `02` 中「阈值 0.3 / 90 天」的自相矛盾说明。

### 3.3 日记分层与时间线

节点属性（Diary）：`digest_kind: raw|daily|weekly|monthly`、`period_start`、`period_end`、
`source_ids`、`retention: normal|permanent`；`day` 保留（兼容现有查询）。

- **raw**：原始「用户问 + 助手答」截断，保留 30 天（沿用现值，避免上线即大删）。
- **daily**：按日聚合 raw → 0–5 条「值得记」的要点；保留 90 天。
- **weekly**：按 ISO 周聚合 daily；保留 365 天。
- **monthly**：按月聚合该月**全部** weekly（含已滚动），`retention=permanent`；
  同一个月只生成一次（已存在则跳过），不参与自动降级；可被容量治理下沉 cold。
- 生成：巩固阶段 0 改为「raw → daily」，新增 rollup 阶段「daily → weekly / weekly → monthly」；
  提炼 prompt 明确「只记值得记的，寒暄/失败/重复忽略」。
- 时间线读取：新增 `DiaryTimeline` 服务，按 `day >= start AND day <= end` 查
  `Diary`（raw/daily/weekly/monthly），同一天优先 raw，其次 daily；不依赖 BM25。
- 对话接入：`retrieve_for_chat` 在 `temporal` / `reflection` 意图且有时间窗时，先查时间线
  并注入「最近活动」段落；时间线为空再走语义检索。时间词补充「上个月=31 天」「去年=365 天」。
- 清理：`purge_expired_diary` 按 kind 分别截止；monthly 不删；PG 条件用
  `coalesce(metadata->>'digest_kind','raw')`；彻底删除时同步删除归档对象（列入 P1 接线）。

## 4. 实测结果（2026-11-05）

- 时间线：`我昨天做了什么` 从 **0 条** 变为返回昨日 daily 摘要（历史日期优先摘要，
  今天优先 raw）；`今天` 只返回当天。
- 冷层深召回：真实 cold Episode 被第二段召回，结果标记「（较早记忆）」。
- 曲线：qatest 一次扫描 `cold 7 → 0`、`warm 4`、`hot 25`（90 天曲线生效）。
- 日记：1 条 raw → 1 条 daily（`digest_kind/period/retention` 落库）；7 条 daily →
  1 条 weekly；weekly → monthly（`retention=permanent`）。
- 清理：raw(40d)/daily(100d)/weekly(400d) 删除，monthly(500d) 保留；PG 按 kind 删除。
- 归档语义修正：`archive_owner_cold_nodes` 只写 `archived_at` + 对象存储备份，
  **不再 `is_active=false`**——否则每日归档会把刚实现的可深召回 cold 节点重新变成不可读。
- 时间线窗口：摘要按周期**重叠**命中（`period_end >= start AND period_start <= end`），
  跨周的「上周」查询不会漏掉覆盖该周的周摘要。

## 5. 实施顺序

1. 检索层：`RetrievalOptions.tier_mode` + `allow_cold` + 二段召回 + 标注（含测试）。
2. 曲线：阈值 + 显著性调制 + 节点查询（含测试）。
3. 日记：`write_diary_path` 落 `digest_kind` 等属性；daily/weekly/monthly 生成；时间线服务；
   `retrieve_for_chat` 接入；按 kind 清理（含测试）。
4. 真实链路验证：qatest `我昨天做了什么`、cold 深回忆、tier 曲线、purge 分层。
5. 文档同步 + 提交。

## 6. 不做 / P1

- 管理端 cold 归档列表/恢复按钮（深召回已覆盖 Agent；管理端后续补）。
- 容量治理（hot 上限、月摘要下沉策略）。
- 日记删除同步删除对象存储归档（需先落 `archive_key`）。
- 历史已归档 Episode 的一次性复苏迁移（按新曲线重算后决定）。
- monthly 晚到的 weekly：同月已有 monthly 时当前直接跳过（幂等优先），
  需要「合并晚到周」时再改成更新已有 monthly 内容。
