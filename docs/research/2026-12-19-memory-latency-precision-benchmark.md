# 记忆系统延迟/精度/注入体积与预测性记忆基准实测（2026-12-19）

> 非权威调研/实测快照；当前实现以 `docs/prd/memory-system/02-storage-and-retrieval.md` 与
> `docs/prd/memory-system/04-accuracy-measurement.md` 为准。脚本位于
> `api/scripts/memory_eval/memory_system_benchmark.py`、
> `api/scripts/memory_eval/eval_user_model_predict_v2.py`；原始结果 JSON 保存在
> `api/tmp/memory_eval/bench_baseline_v2.json`、`bench_after_v2.json`、
> `predict_v2_full.json`（不入库，可随时用同脚本复现）。

## 1. 记忆召回基准（1000 条语料 / 108 题）

### 设置

- 隔离账号 `memopt_bench@memopt.local`；1000 条确定性合成记忆经
  `LedgerWriter.write_agent_curated` 真实写入 Neo4j + PG 向量分表（预计算批量 embedding
  仅为加速，写入投影/去重/加密逻辑全部走生产入口）。
- 记忆类型覆盖 preference/identity/habit/goal/relationship/health/episode，含 200–320 字
  长证据、40 组多跳配对、60 条更新型冲突、30 条装修偏好长记忆、130 条噪声。
- 108 题：direct / colloquial / crosslingual / negation / conflict / followup / multihop
  各 15 题 + open_long 3 题（30 条偏好全覆盖）。
- 任务与题集冻结；答案/判分 LLM 均为 `memory_entity_extraction` 绑定的同一模型栈；答案 prompt
  给完整注入文本 + 对话历史（修掉旧 `qa_eval` 的 3000 字符截断），并分别统计字符/cl100k token。
- 延迟为 4 并发部署下 `retrieve_for_chat` 端到端（不含外层 gate/answer），用于同条件对比。

### 前后对比

| 指标 | 优化前 | 优化后 | 变化 |
|---|---:|---:|---:|
| retrieval_full | 59.3% | **100.0%** | +40.7pp |
| answer_correct（非 open_long） | 61.0% | **99.0%** | +38.0pp |
| 平均注入条数 | 10.8 | **18.3** | +69.4% |
| 平均注入字符 | 718.6 | **1261.6** | +75.6% |
| 平均注入 token（cl100k_base） | 733.8 | **1263.5** | +72.2% |
| p50 延迟 | 2713.6 ms | **2040.2 ms** | -24.8% |
| p95 延迟 | 10019.2 ms | **4608.9 ms** | -54.0% |

各题型（retrieval_full / answer_correct，优化前→优化后）：

| 题型 | retrieval_full | answer_correct |
|---|---|---|
| direct | 73.3 → 100% | 73.3 → 100% |
| colloquial | 66.7 → 100% | 66.7 → 100% |
| crosslingual | 53.3 → 100% | 53.3 → 100% |
| followup | 53.3 → 100% | 53.3 → 100% |
| multihop（A+B 全覆盖） | 0 → 100% | 0 → 100% |
| negation | 80.0 → 100% | 80.0 → 93.3% |
| conflict | 100 → 100% | 100 → 100% |
| open_long（30 条长偏好） | 覆盖 33.3（10/30） | 覆盖 100（30/30），答案提及 10 → 27.7 项 |

- negation 唯一失败样本：答案「不对，29号店最喜欢点白桃乌龙。」与 gold「不对」语义一致，
  但 judge 判否（1/15，属于 judge 噪声，检索证据 100% 覆盖）。
- 注入体积结论：旧口径「平均约 45 token」来自 `qa_eval.py` 把 `len(ctx)//2` 误写入
  `avg_ctx_chars`、答案 prompt 截 3000 字符，加上旧语料每条 15–60 字；同 1000 条混合语料
  基线实际 718.6 字符/733.8 token。优化后平均 1263.5 token（约旧报告的 28 倍），open_long
  30 条/4392.7 字符，未触碰 6000 字符预算上限；限制注入的是条数上限与词面候选宽度，不是预算容量。

### 失败分桶与对应修复

1. `direct/colloquial/negation` 的 pool miss 与 plan 后丢失：语义先入池导致词面通道 top1
   被 `if mem_id in all_candidates: continue` 丢弃、keyword 权重失效；`canonicalize` 也丢弃
   双 ID 的重复候选证据。修复为 `_accumulate_channel_candidate` 融合 `metadata.channel_scores`
   并在 canonicalize 时合并各通道最大值。
2. `episode_supplement` 永远未被 rerank：600 候选只给前 300 打分，主检索先占满 300；
   改为按 `recall_segment` 轮转配额。
3. 多跳第二跳 B 只含负责人姓名：新增 `rare_tokens` + `_append_bridge_recall` 词面桥接，
   仅在桥接有命中时把稀有实体加进 rerank 查询增强；5/15 → 15/15。
4. 跨语言：新增 `memory_crosslingual` prompt + `translate_to_chinese`，将英文/混合语言查询
   翻译为中文检索查询，并把 `memory_query_rewrite` 绑定 GLM-4-9B（实测 0.3–1.1s，原大模型
   3–5s 会使 2.5s 超时预算整体失效）。
5. 延迟：查询向量实例缓存（3 次 embedding → 1 次）、重复 eager 检索去重、重排使用有效
   查询/桥接增强、召回门个人事实规则快路径（毫秒级 full）、SQL UUID 索引 cast。

## 2. 预测性/个性化记忆基准（70 场景）

### 设置

- 脚本 `eval_user_model_predict_v2.py`：隔离账号 `predict_bench_*@predict.local`，固定
  `2026-12-19 02:00 UTC`（Asia/Shanghai 10:00），7 类场景各 10 个账号（60 个可行动 +
  10 个泛化负例），真实 DB 行（user_memory / work_item / schedule_task / user_goal /
  message）+ 真实 LLM 预测与 LLM judge；跑完定向清理所有测试行。
- 每个账号同时跑「完整信号」与「仅长期记忆（消融）」。预测器输入新增：进行中
  work_item、未来 7 天 schedule、活跃 user_goal（含停滞天数）、最近 3 天对话、用户本地
  时区时间、proactive_feed 历史反馈（mute_kind / not_useful / dismissed 抑制）。
- 动作类型 6 类：remind / suggest_schedule / suggest_purchase / suggest_content /
  check_status / follow_up（新增）。

### 结果

| 口径 | 完整信号 top1 / top3 | 仅长期记忆 top1 / top3 |
|---|---:|---:|
| 可行动场景（n=60） | **95.0% / 96.7%** | 75.0% / 75.0% |
| 全部场景（n=70） | 81.4% / 82.9% | 64.3% / 64.3% |
| 泛化负例误报率（n=10） | **0.0%**（全部返回空预测） | — |

- 分类别（完整信号 top1/top3）：follow_up 90/90、recent_continue 90/100、schedule_remind
  100/100、goal_check 100/100、preference_purchase 100/100、content_suggest 90/90、
  generic_negative 0/0（负例）。
- 真实历史账号 `xiaobai@novice.local`（过滤 cron 后 179 轮取最近 12 轮，`as_of` 时间切片）
  复测：**top1=58.3% / top3=75.0%**（旧版 8.3% / 41.7%）；失败样本为任务切换/泛化追问
  （「短视频创作」「知识问答」等单字/短问），说明上下文延续预测已起效、开放式切换仍是边界。
- 生产接线 E2E（独立评测容器，真实 service/DB/Redis，跑完定向清理）：默认档位账号
  A（opportunities）预测 follow_up 0.90 → `ProactiveEventService.ingest` 决策 feed →
  `proactive_feed` 落 `unread`（`user_model_suggestion`，delivery_level=1 in_app），
  payload 带 `evidence=[work:<id>, <memory_id>]` 与 reason；`results_only` 账号 B 同链路
  落 `shadow`（decision=silent，delivery_level=0）；A 点 `not_useful` 后下一次预测不再
  出现同 `action_type`；C 点 `mute_kind` 后 `predict` 返回 `[]`；3 个临时账号相关表已清理。
- 已知边界：每日任务预测延迟均值约 8–12s/账号（非对话热路径）；预测仍为粗粒度候选，
  `label` 需表达层组织；LLM judge 对同义改写的容忍度有限（1 例 recent_continue 的 top1
  被误判但 top3 命中）；负例仅 10 个，误报率为方向性数据（0/10）；场景基准为固定模板
  自造数据，可能与真实用户分布的开放度不同（真实回放 n=12 亦为中小样本）。

## 3. GLM-4-9B 查询理解专项实测（2026-12-19 追加）

### 绑定范围

当前只有公共 AI feature `memory_query_rewrite`（迁移 `e4c5d6e7f8a9`）绑定
`THUDM/GLM-4-9B-0414`；代码中承担三件事：`MemoryQueryRewriter.translate_to_chinese`
（跨语言翻译）、`resolve`（多轮指代消解，含 6 条 few-shot）、`rewrite`（弱命中升级的
查询改写，无 few-shot）。召回门未绑定 GLM（个人事实走规则快路径，其余走记忆主模型）；
预测记忆走 `memory_consolidation`，不在此范围。

脚本：`api/scripts/memory_eval/eval_glm_query_understanding.py`。每类 100 条真实语料
（跨语言/追问/口语改写），直接调用与生产相同的 prompt/model/`_normalize`；独立
deepseek judge 判语义；之后用生产 `MemoryRetriever.retrieve_for_chat` 跑下游 60 条/
类，另测并发（8/20）与单请求/召回入口延迟。

### 直连模型结果（100 条/类）

| 任务 | 原始异常/空输出 | 规范化有效 | 生产 2.5s 内严格可用 | 锚点保留 | 独立 judge 语义通过 | 延迟 p50 / p95 / max |
|---|---:|---:|---:|---:|---:|---|
| 跨语言翻译 | 0 / 0 | 100% | **89%**（超时 7、丢锚点 4） | 95.5% | **90%** | 1002 / 2699 / 5503 ms |
| 指代消解 | 0 / 0 | 100% | **90%**（超时 6、丢锚点 4） | 96.0% | **99%** | 1081 / 2830 / 5429 ms |
| 查询改写 | 0 / 0 | 100% | **73%**（丢锚点 25、超时 2） | 75.0% | **60%** | 952 / 2032 / 3444 ms |

- 结论：**GLM-4-9B 不保证 100% 完成任务**。它不会报错/空输出（格式产出率 100%），
  但严格可用率：翻译 89%、指代消解 90%、查询改写 73%；独立 judge 语义通过率
  90% / 99% / 60%。改写最弱：会丢掉编号/引号内对象（如「存钱目标43号」→无编号、
  「车089」丢失）或新增事实（「我参加」「这本书」「我负责」）。
- 典型失败：翻译把书名英文原名译成中文导致锚点丢失；「最喜欢」译成「最常」；
  指代消解偶尔把历史对象简化成「下个月出差」而丢失 `Project V74`；改写新增/改写事实。
- 下游真实检索（60 条/类，4 并发）：跨语言／追问 `retrieval_full` 均 **100%**——失败由
  原查询回退、追问确定性 `prev + query` 兜底、稠密语料其他召回通道托底；但这是
  「结果没掉」，不是模型每次都对。该轮下游 p95 15.7s/18.2s 紧接在 400 次 GLM/300 次
  judge 压测之后，含供应商限流/遗留超时调用干扰，不能当稳态延迟。
- 并发（32 条/组，生产 `_complete` 共享 8 线程池 + 16 在途上限 + 2.5s 超时）：
  - 8 并发：翻译 31/32（96.9%），指代消解 **22/32（68.8%）**，改写 32/32（100%）；
  - 连续突发 20 并发（前序超时任务仍占共享池）：翻译 14/32（43.8%）、消解 15/32
    （46.9%）、改写 0/32（全部排队超时）。生产上对应「高并发时查询理解被跳过」，
    属 fail-open 降级，不是返回错误，但会降低对话召回增强效果、抬高尾延迟。

### 清洁单请求与召回入口延迟（GLM 压测后冷却；种子账号 1000 条）

- 单请求串行 `retrieve_for_chat`（24 题，8 题型各 3；含跨语言/追问的 GLM 调用）：
  retrieval_full **100%**，p50 **2154.4ms**、p95 **3901.1ms**、max 6289.5ms。
  分题型 p50：direct 1424、colloquial 1390、conflict 1384、negation 1260、
  multihop 1506、crosslingual 2114、followup 2154、open_long 2103 ms。
- **发现并修复 `digest_partial_outcome` 同步重建 bug**：冷启动 Digest 缓存 miss 时
  原调用 `get_digest(owner_key)` 默认 `allow_rebuild=True`，会在启动召回线程之前同步
  重建 Digest，实测首个「我的车牌号是多少？」**38.1s**（远超 6s 召回预算），与函数文档
  「只做一次 Redis 读取」直接冲突。已改为 `allow_rebuild=False`；同一 query 冷缓存实测
  **1503ms**。该问题已补单测并提交。
- 召回入口（`recall_user_memory_for_chat`，冷 Digest 状态）：个人事实规则 full 组
  p50 2933ms / p95 6002ms，6/8 有文本，2 条在 6s 预算耗尽时返回空（冷 Digest 无兜底
  文本 + 深度检索遇供应商尾延迟）；generic 任务 LLM gate 组 p50 3444ms / p95 6002ms；
  寒暄/时间规则 none 组 0.5ms。稳态 4 并发基准的召回 p50/p95 仍为 2040/4609ms。

### 优化空间（按证据分级）

1. **GLM 任务不是 100%**：优先改 `query_rewrite.yaml` / `crosslingual_rewrite.yaml` 增加
   few-shot（消解 prompt 有 6 条示例、judge 99%；另两个无示例明显更弱）；加确定性锚点/
   编号校验，丢锚点或新增编号时拒绝输出并走现有回退（`prev + query` 或原查询）；改写
   只在弱命中升级使用，若仍不稳应改绑更强模型或直接禁用该支路。翻译/消解可按需加大
   `timeout_seconds`/`_MAX_WORKERS`，但需同步验证对召回预算和尾延迟的影响。
2. **latency 固定大头**：rerank 300 候选约 0.87s（p50 的约 42%）、graph_spread 0.24s×2
   （主检索+episode 补召各一次）；可评估自适应 rerank top_n/两阶段、补召复用主图扩散；
   查询向量跨请求 Redis 缓存与 embedding 尾延迟治理（p95 2.77s/max 4.23s）；跨语言/
   追问可把 GLM 调用与首轮原查询召回并行，或做按 query/history 缓存。
3. **召回入口与冷启动**：`digest_partial_outcome` 已修；仍存在冷 Digest + 深度检索超
   6s 导致返回空（本次实测 2/8），可考虑 miss 时异步触发刷新与更早返回部分证据；
   generic 任务仍走慢 gate（3–6s，且并发/冷启动可能超预算），可加更安全的规则/缓存或
   专用快速门控并校验（注意 GLM-4-9B 直接当 gate 曾在个人事实题误判，不能裸替）。
4. **精度边界**：1000/108 合成基准已到 100%/99%（1 例 judge 噪声），继续调合成参数收益
   有限；下一步应上更大规模/真实语料/标准基准（如 LongMemEval/LOCOMO 同模型栈）与
   2k–5k 稠密、多跳>2 跳、写入/巩固质量回归；open_long 答案提及 27.67/30 还可通过
   答案组织/输出上限优化，但 30/30 证据已全部注入。
