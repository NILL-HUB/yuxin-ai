# 记忆系统闭环与抗退化设计（2026-11-05）

> 状态：**P0 已落地（本文记录实现）**；P1/P2 为在途计划，未实现部分明确标注。

## 1. 问题与证据

用户指出：固定 2.5s 守护预算在记忆变多、召回变慢后会「永远降级为空」。实测（`docs/research/2026-11-05-memory-recall-scale-benchmark.md`）证实：

- 普通查询 p50 2.0–3.6s、外部资讯 p95 3–5.2s，旧 2.5s 预算下大量轮次必然超时；
- 主要成本不是记忆条数，而是每次召回重复调用 embedding API（1–2s）；
- 打开 query embedding 缓存后，141→2,961 条规模下 p50 稳定在 75–160ms；
- 开放式回忆走 Digest 快路径，稳定 10–15ms。

这说明「随时间瘫痪」不是必然，而是**缺少闭环**：写→ consolidate → retrieve → observe → rebalance 没有形成回路。

## 2. 目标 SLO

| 指标 | 目标 | 观测 |
|---|---|---|
| 开放式回忆 p95 | ≤ 500ms | `/memory/health.recall`、`memory_retrieve_latency_seconds` |
| 普通任务召回 p95（热缓存） | ≤ 1.5s | 同上 |
| 超预算率 | ≤ 1% | `memory_recall_timeout_total` + health `recall.timeout_rate` |
| 相关查询空注入率 | ≤ 5% | health `recall.empty_rate` + 抽样 |
| 热集合规模/用户 | ≤ 2,000 active 节点（待实现硬闸） | 容量快照（P1） |
| Digest 新鲜度 | 写入/删除后 5 分钟内失效重建 | `DigestManager.invalidate` + 定时校验 |

## 3. 闭环结构

```
写入/编辑/删除
   │ invalidate digest
   ▼
巩固（每日）── 合并/去重/衰减/冷归档 ──► 热集合
   ▲                                      │
   │                                      ▼
再平衡（容量/预算/索引） ◄── 观测 ◄── 召回（缓存 + 分档预算 + 摘要兜底）
```

### 3.1 召回（已落地）

- **分档预算**：`MemoryRecallPolicy.recall_budget_seconds`（开放式 10s / 普通 6s / 外部 5s），从启动时刻起算，下游耗时抵扣；
- **查询向量缓存**：`EmbeddingsService.cache_backed_embeddings(query_embedding_cache=True)`，`MemoryRetriever._embed_query` 优先使用；
- **摘要兜底**：启动时同步读 Digest，超预算返回已就绪摘要；摘要闸门不通过才为空；
- **可观测**：超预算 warning + `memory_recall_timeout_total`；`/memory/health` 增加进程内召回快照（p50/p95、超时率、空注入率、意图分布）。

### 3.2 巩固与容量（已存在，待补硬闸）

现有：
- `ConsolidationEngine`：每日 03:00 全量巩固（合并/去重/衰减/技能涌现）；
- `archive_owner_cold_nodes`：按权重冷归档，`is_active=false` 保留可逆；
- 日记清理任务。

缺口（P1）：
- **热集合硬上限**：active 节点超过阈值时，按权重强制归档最低分节点，直到回到上限；避免单用户无限增长；
- **容量快照**：`/memory/health` 返回 active/cold 节点数、最大用户占比、冷存储占用；
- **冷数据保留策略**：归档数据的 TTL/清理与恢复演练。

### 3.3 再平衡（P1/P2）

触发条件与动作：

| 触发 | 判定 | 动作 |
|---|---|---|
| 超预算率 > 2%（5 分钟） | health/metrics | 预算升一档（上限 15s）；仍超则退化为 Digest-only 并告警 |
| 热缓存 p95 > 2s | 指标 | 检查 embedding 供应商延迟/缓存命中率；切换备用 embedding 模型 |
| query 缓存命中率 < 30% | Redis 统计 | 检查 key 归一化（大小写/空白）与 TTL；评估本地 embedding |
| active 节点 > 上限 | 容量快照 | 触发定向巩固 + 冷归档，记录审计 |
| 相关查询空注入率 > 5% | 抽样/评估集 | 检查视图过滤、阈值、索引健康；必要时重建 HNSW/BM25 索引 |
| Digest 超过 24h 未更新 | 时间戳 | 强制重建；连续失败告警 |
| Neo4j/PG/Redis 任一不可用 | degradation manager | 现有 fail-open + health degraded；召回退化为摘要/空 |

### 3.4 质量闭环（P2）

- 建立固定评估集（自指、偏好、时间、外部资讯、无关任务），每次改动跑矩阵；
- 召回结果与用户反馈（有用/没用）关联，按意图统计命中率；
- 对「空注入但本应命中」的样本做离线复盘，补主题词/视图映射，而不是加关键词补丁。

## 4. 分阶段任务

### P0（已落地，2026-11-05）

- [x] 预算分档 + 从启动时刻起算
- [x] 查询向量 Redis 缓存（query_embedding_cache）
- [x] 超预算返回已就绪 Digest
- [x] 超预算指标 + `/memory/health.recall` 快照
- [x] 规模基准（141→2,961 条）与文档
- [x] 杏仁核显著性接入召回排序（`salience_score` 落库 + 融合分 +0~15%，不绕过主题过滤）
- [x] Hebbian 层级迁移覆盖 Episode/Diary 源/目标两端，Entity 不降级
- [x] 遗忘闭环：召回刷新 Episode/Diary 出边（用进废退）；孤儿记忆按节点时间衰减；
      节点层级取「最强边 vs 节点时间」较大者，类别豁免一致
- [x] 层级镜像到 `user_memory.metadata.storage_tier`，向量 SQL 与图分支统一按 hot|warm 过滤
- [x] 巩固 PG 写入补 commit、日记清理补 owner 绑定（此前两处均失效）、
      weight-scan 任务改为无参可调度且只跑层级扫描
- [x] 历史 Episode 补 `:MemoryNode` 标签（启动时幂等归一）+ `node_id` 通用索引

### P1（在途）

- [ ] 热集合硬上限 + 强制冷归档（按权重，保留可逆）
- [ ] 容量快照进入 `/memory/health`（active/cold/最大用户）
- [ ] 预算自适应：按最近 p95 动态调整（上限 15s，下限分档值）
- [ ] 阶段级 deadline：embedding/图扩展超时即跳过并返回已得候选
- [ ] embedding 供应商故障切换与显式超时

### P2（规划）

- [ ] 评估集与召回矩阵回归（CI 可选跑）
- [ ] HNSW/BM25 索引重建任务与健康检查
- [ ] 冷数据 TTL/清理与恢复演练
- [ ] 多租户配额与容量告警接入 admin

## 5. 验收

- 基准脚本在 3,000 条规模下：普通/外部 p50 < 300ms（热缓存）、p95 < 1.5s；开放式 p95 < 500ms；
- 连续 7 天 `timeout_rate` < 1%、`empty_rate`（相关查询抽样）< 5%；
- 单用户 active 节点不超过上限，冷归档可恢复；
- 任一依赖故障时 `/memory/health` 变为 degraded，但对话不中断。
