# 外置大脑 Phase 1：主题聚合 / 编译层 / 预测接口

> 状态：**代码全部落地（2026-11-14），一项验收待补**
> - ② 主题聚合：已交付（`5b1517cc` + 事实锚点 `e1d45270`）；端到端「聚合后针召回」待补（供应商吞吐限制，见 04 文档 §3.5）
> - ① 编译层：已交付并通过验收（`0c936d06`）
> - ③ 用户模型预测：已交付只读能力（`e1d45270`）；**未接入决策链**、严谨离线回放缺数据基础
> 决策：按用户 2026-11-13 指示「砍掉 Adapter，其余三项都可以实现」
> 关联：`docs/prd/memory-system/04-accuracy-measurement.md`（度量口径与基线）

## 0. 为什么做这三项

2026-11-13 定向实验证明：**架构在真实密度下 98%，但记忆量增长会让精度退化**——

| 语料密度（cos>0.75 近邻数） | 规模 | 针召回 |
|---|---|---|
| 6.4（接近真实用户 1.1） | 74 条 | **98.0%** |
| 219（LLM 批量生成） | 500 条 | 74.0% |

即「记忆越多越笨」。三项改造分别解决三个层次的问题：

| # | 改造 | 解决什么 | 用户可感知收益 |
|---|---|---|---|
| ② | **主题聚合**（蒸馏） | 同主题流水堆积 → 密度爆炸 → 检索退化 | 记忆量大也不变笨 |
| ① | **编译层**（预热） | 每次现场召回 → 2.5s 延迟 + 排序抖动 | 高频问题秒回且稳定 |
| ③ | **预测接口**（先验） | 只能「回忆过去」，不能「预判下一步」 | 主动式 Agent 有概率化依据 |

## 1. ② 主题聚合（最高优先）

### 1.1 现状与缺口

`consolidation_engine._phase4_redundancy_merge` 阈值 0.9，只合并**近重复**。
同主题（cos 0.70–0.85）不合并 → 「每天记饮食」累积出 200+ 条的团。

### 1.2 设计

```
_phase4b_topic_aggregate(owner_key):
  1. 取该主体全部 active 的 Episode/Diary（排除已聚合的聚合体）
  2. 用 embedding 做阈值聚类（cos >= topic_similarity_threshold，默认 0.70）
  3. 每个簇满足：size >= topic_min_cluster（默认 5）且时间跨度 >= 7 天
  4. LLM 把簇压成一条「阶段性事实」：
     - 保留主题、关键实体、时间范围（起止日期）
     - 不引入簇内不存在的新事实
     - 输出格式同普通记忆（content + aliases + questions 由锚点服务生成）
  5. 新记忆：memory_type = "semantic"，source = "topic_aggregate"
     metadata 记录 {aggregated_from: [ids], time_range: [start, end], cluster_size}
  6. 原条目：**不删除**，`status = "aggregated"`（新增状态）——
     常规召回排除，但作为证据链可在「展开细节」时取回
  7. 图：新节点 `(agg)-[:AGGREGATED_FROM]->(原节点)`（可追溯）
```

### 1.3 关键约束（防止「聚合后答不出具体某天」）

- **原条目永不删除**，只从常规召回中排除；`story`/`timeline` 视图仍可见；
- 聚合体必须带 `time_range`，问「最近/上个月」时能定位；
- 聚合只对**流水型**（episode/diary，且无 explicit_category）生效，
  显式陈述（preference/identity/goal 等）不聚合（那是画像，不是流水）。

### 1.4 验收

| 指标 | 目标 |
|---|---|
| 500 条密度 219 语料聚合后密度 | ≤ 10 |
| 同语料针召回 | 74% → **≥ 95%** |
| 具体某天的事仍可查 | `story` 视图命中率不下降（用现有 timeline 测试） |
| 全量测试 | 0 failed |

## 2. ① 编译层（记忆预热）

### 2.1 现状与缺口

每条 query 现场跑 6 通道 + rerank（2.5s）。但**画像/当前项目/长期偏好变化极慢**，
每次都重算既慢又不稳（同 query 两次结果可能不同）。

### 2.2 设计

```
MemoryContextCompiler:
  compile(owner_key) -> CompiledContext:
     - profile_block: 画像视图（Trait/Preference/Goal）压成一段 ≤800 字文本
     - active_projects: 当前进行中的 work_item / app（≤5 条）
     - recent_focus: 近 7 天高频主题（≤3 个）
  - 存储：Redis key = mem:compiled:{owner_key}，value = JSON + version
  - 失效：写入事件 bump 版本（version += 1）；TTL 兜底 15 分钟
  - 注入：assistant_agent_service 的 system context 优先用 compiled_context，
    只对「factual/个人相关」查询注入；外部资讯查询不注入（避免污染）
```

### 2.3 验收

| 指标 | 目标 |
|---|---|
| 高频查询（画像类）延迟 | 2.5s → **≤ 500ms** |
| 同一 query 连跑 3 次结果一致性 | 3/3 相同（消除抖动） |
| 版本失效正确性 | 写入后 1 次查询内可见新内容（单测覆盖） |
| 全量测试 | 0 failed |

## 3. ③ 预测接口（用户模型先验）

### 3.1 设计（先做粗粒度，避免过度承诺）

```python
UserModelPredictor.predict(owner_key, context) -> list[Candidate]
# Candidate = {action_type, label, confidence, evidence: [memory_ids]}
# action_type 先只支持 5 类：
#   remind / suggest_schedule / suggest_purchase / suggest_content / check_status
```

- 输入信号：画像视图 + 近 7 天记忆主题 + 时间/星期 + 最近对话意图
- 输出：≤3 个候选 + 置信度 + **证据记忆 id**（可解释，必须能说「因为你说过 X」）
- 接入：主动式 Agent 的 decision kernel 作为**一路信号**（不替代现有规则），
  置信度 < 0.6 不投递
- 不做：不直接生成文案（由原有 conductor 生成），不做跨用户学习

### 3.2 验收

| 指标 | 目标 |
|---|---|
| 离线回放（历史对话预测下一轮意图） | top-1 ≥ 40%、top-3 ≥ 65%（先立基线，不苛求） |
| 证据可解释 | 100% 的候选带 evidence memory_ids |
| 误报控制 | 置信度门控后，主动投递的「用户负反馈率」不高于现有规则 |

## 4. 实施顺序与提交划分

1. `feat(memory): 主题聚合（consolidation phase 4b）` —— 单独提交，含单测 + 针毡验证
2. `feat(memory): 记忆编译层（画像预热 + 版本失效）` —— 单独提交
3. `feat(proactive): 用户模型预测接口（粗粒度 + 证据链）` —— 单独提交

每步完成后：跑全量测试 + 对应验收脚本；文档同步到
`docs/prd/memory-system/04-accuracy-measurement.md` 与模块文档。

## 5. 风险与回滚

| 风险 | 缓解 |
|---|---|
| 聚合丢细节，用户问「具体哪天」答不出 | 原条目保留 + `story` 视图可见；聚合体带 time_range |
| 聚合误并不同主题 | 阈值 0.70 + 最小簇 5 条 + 时间跨度 ≥7 天；先 dry-run 报告簇内容 |
| 编译层注入陈旧画像 | 写入 bump 版本 + TTL 15 分钟兜底 |
| 预测误报打扰用户 | 置信度 ≥0.6 + 单槽撤销（已有补偿器）+ 负反馈自动降权 |

回滚：三项都是**增量能力**，用开关控制（`memory_settings.topic_aggregate.enabled`
/ `compile.enabled` / `predict.enabled`），关闭后退回当前行为。
