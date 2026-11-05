# 脑启发记忆架构：编码闸门 / 里程碑 / 连续遗忘 / 画像漂移

日期：2026-11-05
状态：已落地（2026-11-05）
关联：`docs/prd/memory-system/00-overview.md`、`01-data-models-and-write-path.md`、
`02-storage-and-retrieval.md`、`03-consolidation-skill-policy-api.md`

## 0. 为什么重做（不是再打补丁）

现状是多次「一次写一点」的叠加，已出现明确漂移：

1. `SalienceScorer.route()` 本身支持「非显式高显著 → FULL」，但
   `MemoryWriteService.write_from_event` 在评分之前就把**所有非显式轮次**短路进日记；
   丢手机/中彩票这类事件根本进不了长期记忆。
2. 遗忘有两套曲线：`HebbianDecay`（节点/边，约 92 天到 cold）与
   `MemoryRetriever._time_decay`（7 天半衰期）；同一记忆在「是否被召回」与
   「是否被删除」上按两套时钟走。
3. 日记摘要按天等权提炼，没有显著性输入，也没有里程碑；「垃圾时间」和
   「丢手机」同权。
4. 画像是最新覆盖 + 长期残留：Preference 豁免约 921 天才 cold，Digest 按
   `created_at DESC LIMIT` 读取且不过滤 tier；没有「三年前的我」入口，也没有
   近期加权。

本方案的原则：**每个机制只有一个权威对象**，所有入口消费同一份决策；禁止在
调用点再写 `if query contains ...` 或第二套阈值。

## 1. 目标模型（人脑 → 工程）

| 人脑机制 | 工程对象 | 单一权威 |
|---|---|---|
| 编码闸门（情绪/意外/目标显著性决定是否入库） | `EncodingPolicy` → `EncodingDecision` | `internal/service/memory/encoding_policy.py` |
| 睡眠巩固（细节→要点，重要事件单列） | 摘要显著性加权 + `milestone` | `ConsolidationEngine`（摘要 prompt/写入） |
| 连续遗忘（提取概率随年龄下降） | `RetentionPolicy` → `retention_score` | `internal/service/memory/retention_policy.py` |
| 线索依赖提取（冷记忆需强线索） | cold-only 深召回 + 线索强度 | `MemoryRetriever._append_cold_recall` |
| 再巩固（回忆后强化/升热） | `reconsolidate_cold_nodes()` | `LedgerWriter` |
| 画像漂移（近期权重大、旧自我淡出） | Digest 时间加权 + `ProfileAsOfService` | `DigestManager` / `ProfileAsOfService` |
| 注意力竞争（旧/冲突记忆抑制） | `RetentionPolicy` 分数进入排序 | `MemoryRetriever` |

## 2. 关键设计

### 2.1 EncodingPolicy（编码）

输入：`MemoryEvent` + `ExplicitDetectionResult` + `allow_long_term`。
输出：`EncodingDecision(write_path, salience_score, salience_reasons, importance,
retention, milestone, reason)`。

规则：

1. `allow_long_term=False`（定时任务/后台执行）→ DIARY。
2. 显式陈述：沿用现有快路径/评分：
   - `confidence >= 0.85` → FULL，salience=1.0；
   - 否则 `SalienceScorer.score(explicitness=0.8, explicit=True)` → 现有 route。
3. 非显式：
   - 先跑**零成本规则预筛**（`_event_signal`）：损失/获得/身份/关系/健康/安全/
     目标完成或失败/强情绪/重复强调；
   - 无信号 → DIARY（不调 LLM）；
   - 有信号 → `SalienceScorer.score(explicitness=0.0, explicit=False)`：
     - `route=FULL` → Episode FULL；
     - `route=SUMMARY`（非显式高分）→ Episode SUMMARY；
     - `DIARY/REJECT` → DIARY（日记仍保留原始流水）。
4. **milestone**：`salience >= 0.8` 且（emotion >= 0.7 或 outcome >= 0.7），
   或显式类别为 identity/aversion 且 salience >= 0.7 →
   `importance='milestone'`、`retention='permanent'`。

成本控制：规则预筛把 LLM 评分限制在真正的候选轮次；配置开关
`encoding.event_salience_enabled`（默认 true）与
`encoding.event_salience_max_per_session`（默认 5）。

`MemoryWriteService.write_from_event` 只执行 decision，不再自己判断
is_explicit。

### 2.2 Milestone

- 作为 **Episode** 写入：`memory_type='episode'`、`importance='milestone'`、
  `retention='permanent'`、`salience_score` 高值。
- 不参与 `_apply_node_time_tiers` 降级（已支持 `retention='permanent'`）。
- `DiaryTimeline` 增加 Episode milestone 分支：按 `created_at` 的日期落在窗口内，
  以 `kind='milestone'` 返回；时间线里显示「里程碑」。
- 常规召回仍可命中（Episode 视图），不需要新视图。
- 永久保留：不 purge（Episode 本来不 purge）；cold 深召回 + 再巩固仍适用。

### 2.3 RetentionPolicy（连续遗忘）

`RetentionPolicy.evaluate(...) -> RetentionState(score, tier, lambda_eff, age_days)`：

```
reference = last_accessed or created_at
age_days = max(now - reference, 0)
exemption = category_exemption (preference/identity/aversion=0.1, habit/goal/capability=0.5, else 1.0)
salience = clamp(salience_score, 0, 1)
lambda_eff = base_lambda * exemption * (1 - relief * salience)
score = exp(-lambda_eff * age_days)
tier: score > hot_threshold → hot; > warm_threshold → warm; else cold
retention='permanent' / importance='milestone' → score=1.0, tier='hot'
```

- `HebbianDecay.compute_node_tier` 委托 `RetentionPolicy`（节点时间部分）。
- `MemoryRetriever._time_decay` 改为 `RetentionPolicy.score`：**删除第二套
  7 天半衰期曲线**；`RetrievalConfig.time_decay_half_life_hours` 不再使用并删除。
- 连续 `score` 参与最终排序：`final = hybrid * retention_score * attention`
  （attention 仍为 1+0.1*salience，保留显著性微调）。
- 阈值仍是存储策略，不作为「记得/不记得」的硬开关；cold 深召回保留。

### 2.4 冷归档精确提取 → 再巩固

- 归档时把对象键写回节点：`archive_key = cold-memories/{owner}/{y}/{m}/{node_id}.json.gz`。
- `_append_cold_recall` 命中后调用 `LedgerWriter.reconsolidate_cold_nodes(owner, ids)`：
  - `storage_tier='hot'`（回到热层）、`last_accessed=now`、`access_count+1`、
    `reconsolidated_at=now`；
  - `salience_score = min(1.0, salience + 0.1)`（回忆强化）；
  - 同步 PG `metadata.storage_tier='hot'`；
  - 失败不影响召回。
- 三年前里程碑：永久节点一直在图里；cold 深召回命中即升热。
- 已被 purge 的普通日记只有归档对象、无图节点，不在本方案范围（P1 归档索引表）。

### 2.5 画像漂移

1. **当前画像时间加权**：`DigestManager._query_explicit_episodes` 多取 3 倍候选，
   按 `weight = (0.5 + salience) / (1 + age_days/90)` 排序后截断；旧偏好自然下沉。
2. **历史画像按需计算**：新增 `ProfileAsOfService.summarize(owner, as_of)`：
   取 `created_at <= as_of` 的显式 Episode，按时间倒序 + 显著性加权渲染；
   不落新表，避免快照漂移。
3. **对话入口**：`retrieve_for_chat` 检测「三年前/两年前/去年/以前的我/那时候的我」
   → 调 `ProfileAsOfService`，返回「当时的你」段落；无数据再走普通召回。
4. 冲突检测继续负责“新事实覆盖旧事实”；历史画像保留“当时的版本”。

### 2.6 测试矩阵

- 编码：非显式闲聊→DIARY；非显式高情绪→Episode/milestone；显式快路径不变；
  定时任务→DIARY；规则预筛不触发时不调 LLM。
- 里程碑：tier 扫描跳过；时间线可见；常规召回可见；purge 不删。
- 遗忘：同一节点在 7/40/100 天的 score/tier；retriever 与 tier 使用同一曲线；
  salience/permanent 例外。
- 冷召回：cold 命中→升 hot→PG 镜像；失败不影响主结果。
- 画像：当前画像近 90 天权重高；as_of 三年前只含当时事实；无数据回退普通召回。

## 3. 实施顺序

1. `EncodingPolicy` + `MemoryWriteService` 接线 + milestone 字段透传（graph/PG）。
2. `RetentionPolicy` + `HebbianDecay`/`MemoryRetriever` 统一曲线。
3. `DiaryTimeline` milestone 分支 + 摘要显著性输入。
4. 冷召回再巩固 + archive_key。
5. `DigestManager` 时间加权 + `ProfileAsOfService` + 对话入口。
6. 文档、迁移/字段核对、真实链路验收。

## 4. 实测（2026-11-05）

- 非显式「我手机丢了，里面有所有照片」：规则预筛命中 → 显著性评分
  `emotion=0.75`（novelty LLM 失败）→ 综合 0.47，但 milestone 规则按因子触发：
  实际写入 **Episode + importance=milestone + retention=permanent + hot**。
- 调整前同一事件综合分 0.42 会被判 DIARY；说明「里程碑不能只看综合分，
  非显式 explicitness=0 上限只有 0.8」这一设计点是必要的。
- 冷层再巩固：400 天 cold Episode 被 cold-only 检索命中 → `storage_tier='hot'`、
  `salience_score=1.0`、`reconsolidated_at` 写入。
- 时间线：里程碑与当天 raw/daily 同时展示（里程碑置顶，不挤掉活动记录）。
- 历史画像：「三年前的我」返回 `【当时的你 · 2023-11】` 及当时偏好。
- 记忆套件 554 passed（1 项并行分支的 apply_recall_plan 语义变更，不属本提交）。

## 5. 不做 / P1

- 归档对象索引表（purge 后仍可精确提取）。
- 睡眠式离线重放（随机抽样巩固）。
- 情绪状态感知（当前对话情绪影响召回）。
- 多模态情绪/生理信号。
