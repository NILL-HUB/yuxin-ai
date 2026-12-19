# 记忆系统延迟/精度/注入体积与预测性记忆基准实测（2026-12-19）

> 非权威调研/实测快照；当前实现以 `docs/prd/memory-system/02-storage-and-retrieval.md` 与
> `docs/prd/memory-system/04-accuracy-measurement.md` 为准。脚本位于
> `api/scripts/memory_eval/memory_system_benchmark.py`、
> `api/scripts/memory_eval/eval_user_model_predict_v2.py`、
> `api/scripts/memory_eval/eval_glm_query_understanding.py`（查询理解专项）、
> `api/scripts/memory_eval/rejudge_query_understanding.py`（独立 judge 复评）、
> `api/scripts/memory_eval/memory_recall_cache_benchmark.py`（召回缓存 A/B 与热点并发）与
> `api/scripts/memory_eval/memory_recall_cache_freshness_probe.py`（删记忆新鲜度探测）；
> 原始结果 JSON 保存在 `api/tmp/memory_eval/`（不入库，可随时用同脚本复现）：
> `bench_baseline_v2.json`、`bench_after_v2.json`、`bench_after_deepseek.json`、
> `predict_v2_full.json`、`glm_query_understanding_eval.json`、
> `deepseek_query_understanding_eval.json` 及两份 `*_glm53_judge.json`、
> `recall_cache_benchmark_final.json`、`recall_cache_freshness_probe.json`。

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
   翻译为中文检索查询，并把 `memory_query_rewrite` 首轮绑定 GLM-4-9B（实测 0.3–1.1s，原大模型
   3–5s 会使 2.5s 超时预算整体失效）；因 GLM-4-9B 严格可用率不足已回绑 DeepSeek 并放宽
   超时/预算，见 §4。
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

## 3. GLM-4-9B 查询理解专项实测（2026-12-19 追加；正文为当日首轮绑定结果，已被 DeepSeek 回绑取代，见 §4）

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

## 4. DeepSeek 回绑 + 指代锚点守卫复测（2026-12-19 追加）

### 背景与最终配置

- GLM-4-9B 首轮 100 条/类实测严格可用率 89% / 90% / 73%，不满足「可靠依赖」要求；
  按用户决定由迁移 `c4f2a7d9e1b3_rebind_memory_query_rewrite_deepseek` 把
  `memory_query_rewrite` 回绑到活跃 `deepseek/deepseek-v4.1-flash`（按 provider/model_name
  查找，不硬编码 UUID；模型不存在时安全 no-op，admin 仍可改绑）。
- 超时：先以 10s 阈值复测（实测 3 条改写 10.2–10.4s 略超），终稿
  `QueryRewriteConfig.timeout_seconds=12.0`；配套放宽召回预算：外部 14s / 普通 18s /
  开放式回忆 20s / 深回忆 30s；指挥官复杂度等待预算 simple 14s / moderate·medium 17s /
  complex 22s（实际召回完成即返回，不会固定等满预算）。
- 指代锚点守卫：`MemoryQueryRewriter.resolve` 校验历史消息里引号/书名号括起的实体
  （如 `Project B80`、`车089`）是否出现在消解结果；缺失则返回 None，由
  `MemoryRetriever._coref_queries` 退回确定性的「上一轮提问 + 本轮追问」兜底，不让残缺
  结果替换真实追问查询。

### 直连质量与延迟（100 条/类，同 prompt/`_normalize`）

| 任务 | 模型 | 严格可用（预算内） | 锚点保留 | 语义 judge（原 judge） | 语义 judge（独立 GLM-5.3 复评） | 延迟 p50 / p95 / max |
|---|---|---:|---:|---:|---:|---|
| 跨语言翻译 | GLM-4-9B（2.5s） | 89% | 95.5% | 90% | 96% | 1002 / 2699 / 5503 ms |
| 跨语言翻译 | DeepSeek（10s） | **100%** | 100% | 100% | **100%** | 3525 / 6356 / 9262 ms |
| 指代消解 | GLM-4-9B（2.5s） | 90% | 96.0% | 99% | 97% | 1081 / 2830 / 5429 ms |
| 指代消解 | DeepSeek（10s） | **95%**（5 条丢锚点） | 95.0% | 100% | **99%** | 4477 / 7492 / 8888 ms |
| 查询改写 | GLM-4-9B（2.5s） | 73% | 75.0% | 60% | 68% | 952 / 2032 / 3444 ms |
| 查询改写 | DeepSeek（10s） | **97%**（3 条 10.2–10.4s 略超） | 100% | 92% | **90%** | 5410 / 8268 / 10380 ms |

- DeepSeek 全量原始输出 0 异常/空、规范化有效 100%。**按终稿 12s 超时**重算同一批 100 条：
  查询改写 3 条 10.2–10.4s 均落入预算 → 100% 严格可用（即翻译 100% / 改写 100%；
  指代消解直连模型仍有 5% 丢引号锚点）。
- 独立 judge（`commandcode:z-ai/glm-5.3-flash`，用 `rejudge_query_understanding.py` 对
  GLM 与 DeepSeek 两份原输出同口径复评）显示：DeepSeek 翻译 100%、消解 99%（唯一失败为
  `book_26` 残留「那本」）、改写 90%。改写失败 10 条绝大多数是模型按 prompt「补全省略
  主语用我」加了「我」/「我的」，被 judge 判为视角偏移（如 `team_54`、`goal_42`）；
  锚点保留率 100%、下游召回不受影响。GLM 的独立复评结果与初轮 judge 方向一致。
- 指代消解 5 条锚点丢失均为旅行追问（`那趟出差是去哪里？` + 历史里的 `Project B80` 等
  项目名；模型只保留「下个月出差」）：judge 语义判 100%，但严格锚点校验暴露了召回风险。
  加守卫后，这 5 条在真实检索中 **5/5 命中目标记忆**；下游 followup 60 条复测
  **retrieval_full 96.7% → 100%**（p50 6334ms / p95 10274ms / max 13388ms；
  60 条中 0 漏召）。跨语言下游 60 条为 100%（mean 5827ms / p50 5379ms / p95 8508ms /
  max 9995ms，10s 时代测值）。

### 清洁单请求与召回入口（DeepSeek 12s 配置、1000 条种子账号）

- 单请求串行 `retrieve_for_chat`（24 题、8 题型各 3）：retrieval_full **100%**，
  p50 **1545.7ms** / p95 **6526.9ms** / max 6667.0ms（GLM 阶段为 2154.4 / 3901.1 / 6289.5）。
  分题型 p50：direct 1420、colloquial 1302、conflict 1248、negation 1217、multihop 1201、
  crosslingual 4784、followup 5588、open_long 1333 ms——非跨语言/追问题型仍 ~1.2–1.5s，
  跨语言/追问增加 DeepSeek 单次调用延迟（4.8–6.7s），p95 由 GLM 的 3.9s 升至 6.5s。
- 召回入口（冷 Digest 状态；缓存本来已不存在，delete 计数 0）：个人事实规则 full 组
  **8/8 有文本**（GLM 阶段 6/8），p50 1345ms / p95 2443ms（GLM 2933 / 6002）；
  generic 任务 LLM gate 组 p50 2621ms / p95 3239ms，0/4 注入文本（设计上通用任务不注入
  画像）；寒暄/时间规则 none 组 p50 0.5ms。日间 6s 预算导致的个人事实空结果在预算放宽到
  20s + DeepSeek 后消失。

### 完整 108 题基准复测（1000 条种子、4 并发、终稿 12s 配置）

| 指标 | 首轮优化后（GLM 2.5s） | DeepSeek 12s 终稿复测 | 变化 |
|---|---:|---:|---:|
| retrieval_full | 100.0% | **100.0%** | 持平 |
| answer_correct（非 open_long） | 99.0% | **99.0%** | 持平（唯一失败见下） |
| 平均注入条数 | 18.3 | 18.4 | +0.1 |
| 平均注入字符 / cl100k token | 1261.6 / 1263.5 | 1265.7 / 1269.0 | 持平 |
| p50 延迟 | 2040.2 ms | **1549.4 ms** | -24.1% |
| p95 延迟 | 4608.9 ms | **7350.6 ms** | +59.5% |
| open_long 30 条长偏好答案提及 | 27.67 / 30 | **30.0 / 30** | 全部提及 |

各题型（retrieval_full / answer_correct / p50 / p95，DeepSeek 复测）：
direct 100/100、1622/4226；colloquial 100/93.3、1406/5663；crosslingual
100/100、5049/7351；negation 100/100、1549/8859；conflict 100/100、1438/5134；
followup 100/100、6284/13427；multihop 100/100、1339/2184；open_long 证据覆盖 100%、
p50/p95 1305/1496、30.0/30 提及。唯一 judge 失败：colloquial 题答案「燕麦拿铁，小杯
无糖。」与 gold「燕麦拿铁」语义一致且目标证据已注入（covered=1），属 judge 噪声；
negation 上一轮唯一失败本轮通过。p95 上移来自 crosslingual（4.8–6.6s）与 followup
（5.6–6.7s）的 DeepSeek 真实调用；非跨语言/追问题型维持在 ~1.2–1.6s。

### 并发与背压实测（32 条/组，生产 `_complete` 共享 8 线程池 + 16 在途上限 + 12s 超时）

| 场景 | 跨语言翻译 | 指代消解 | 查询改写 |
|---|---:|---:|---:|
| 8 并发成功/32 | **32（100%）**，p50 4.0s / p95 5.4s | **31（96.9%）**，p50 4.7s / p95 6.4s | **32（100%）**，p50 5.6s / p95 7.9s |
| 20 连续突发成功/32 | 16（50%），p95 8.2s | 15（46.9%），p95 11.2s | 0（0%，全部排队超时） |

- 8 并发下 DeepSeek 版已达到 96.9–100%（GLM 阶段消解仅 68.8%）；20 突发仍受
  **共享 8 线程池 + 16 在途上限 + 12s 排队超时**限制：请求在池外排队耗时超过 12s 时
  `_complete` 返回 None，生产按 fail-open 回退原查询 / `prev+query`（下游检索与
  多通道仍兜住结果，不是报错）。并发突发场景下无法保证每个查询理解都生效，是当前
  明确的容量边界；后续可调高 `_MAX_WORKERS`/`_MAX_INFLIGHT` 或改为每请求独立并发闸，
  但需同步压测上游限流。recall entry 在同轮并发后测得个人事实组 8/8 有文本
  （p50 1361ms / p95 2872ms）、generic gate 2706ms、寒暄 0.4ms，与清洁探测一致。

### 优化空间（DeepSeek 复测后）

1. **查询理解尾延迟与并发**：跨语言/追问因 DeepSeek 单次 3.5–5.6s，使全基准 p95
   从 4.6s 升至 7.35s（p50 反降 2040→1549ms）；可评估查询理解与首轮原查询检索并行、
   跨请求 query/history 缓存、按 query 复杂度分级超时；20 并发突发的共享池排队是容量
   边界，需调参并压测上游限流。
2. **消解提示词直接保留锚点**：已用确定性 `resolve` 锚点守卫兜住 5% 丢 `Project xxx`
   场景（5/5 检索覆盖、followup 60 条 100%），但 guarded 时走的是 `prev+query` 长查询；
   下一步可在 `coreference.yaml` 强化「原样保留引号实体」示例并复测，减少守卫触发率。
3. **改写 judge 语义口径**：独立 judge 90%，失败多为 prompt 要求补「我」主语被判为
   视角偏移；锚点 100%、下游 100%，影响主要在答案语义判定而非检索。若需提高 judge
   分数可调整 `query_rewrite.yaml` 主语指令并重测下游，但可能改变检索质量，需 A/B。
4. **冷 Digest 召回入口已改善**：个人事实 8/8 有文本、p50 1.35s；generic 任务仍走
   LLM gate（约 2.6–3.2s）且 0/4 注入（设计上通用任务不注入画像，可保留），如进一步
   压延迟可加规则缓存/专用门控（需防个人事实误判，参考 GLM 直接当门控的历史缺陷）。
5. **精度边界**：1000/108 合成基准仍为 100%/99%（唯一失败为 judge 噪声），下一步仍是
   真实语料/标准基准（LongMemEval/LOCOMO 同栈）、更大规模与写入巩固质量回归；open_long
   30/30 提及已满分。

## 5. 记忆召回纯函数缓存实测（2026-12-19 追加）

### 设计（只缓存纯函数中间结果，不复用记忆结果）

- 目标：让重复/重试/多入口重放不再从零调用 DeepSeek 查询理解（单次 3.5–5.4s）、
  远程 embedding（均值 0.46s、尾延迟最高 7.7s）与 rerank（约 0.88s）。
- 三层缓存：
  1. **查询理解缓存**（翻译/指代消解/改写，`MemoryQueryRewriter._complete`）：
     Redis key = `memory:recall_cache:v1:qu:{owner}:{sha256(tag|model_signature|prompt|original)}`，
     TTL 7 天；模型身份（provider/model/pool_id）、提示词原文、原句任一变化自动失配；
     owner 作用域独立，`MemoryGovernor._clear_user_cache` 会按主体清理。
  2. **rerank 整批分数缓存**（`MemoryReranker.rerank`）：Redis key =
     `memory:recall_cache:v1:rerank:{owner}:{sha256(model|query[:1000]|canonical_docs)}`，
     一个 query 仅一条记录（float32 打包 base64，300 候选约 1.6KB；避免 300 key/查询膨胀），
     候选文档按文本排序成 canonical 序列（cross-encoder 分数与顺序无关，检索顺序抖动不
     失配）；TTL 7 天；文档文本变化自然失配整批重排。
  3. **查询向量缓存**：复用既有权威入口 `EmbeddingsService.embed_query_cached`
     （key 含 model_id/provider/model/dimension + 文本 sha256，TTL 1h），不新建平行实现；
     `MemoryRetriever._embed_query` 改为优先走该接口，实例级 L1 缓存仍保留。
- 不缓存最终召回文本/记忆条目：避免记忆编辑/删除/合并/机密切换后的陈旧结果；
  每次仍执行真实检索、计划装配与机密切分。Redis 异常全部 fail-open 回落原计算。
- 配置：`memory_settings.RecallCacheConfig`（enabled / query_understanding_ttl_seconds /
  rerank_ttl_seconds / key_prefix），默认开启。

### 真实 A/B（1000 条种子账号、24 题/8 题型各 3、串行新 retriever/题）

| 阶段 | 24 题墙钟 | retrieval_full | p50 | p95 | mean | max |
|---|---:|---:|---:|---:|---:|---:|
| cache_off（绕新缓存 + 既有查询向量缓存，复现改动前） | 79.5s | 100% | 1863.8ms | 7217.6ms | 3311.3ms | 7609.8ms |
| cache_on_cold（清空评测前缀/测试新增 kb 键后首轮） | 90.5s | 100% | 1851.7ms | 11357.2ms | 3772.7ms | 12313.6ms |
| cache_on_warm（同序列第二轮） | **9.1s** | **100%** | **369.7ms** | **484.6ms** | **378.7ms** | **496.5ms** |

- 冷路径 p50 与改动前持平（1851.7 vs 1863.8ms）；本次 cold 的 mean/p95 偏高来自上游
  DeepSeek/embedding 尾延迟波动（阶段均值 `_eager_queries` 1958 vs 1570ms、
  `_embed_query` 575 vs 464ms），不是缓存写开销（rerank 868 vs 884ms）；cache_stats 显示
  cold 轮 qu **0/7 命中**、rerank **0/7200 文档命中**，新建 24 个查询向量键。
- 热路径命中：qu **7/7**（跨语言 3 + 追问 3 + 改写 1）、rerank **7200/7200**（24×300 候选）、
  query embedding 新建键 **0**（全部命中既有缓存）。阶段均值：
  `_eager_queries` 1569.9→**0.3ms**、`_embed_query` 464.4→**0.6ms**、
  `_maybe_rerank` 884.3→**16.6ms**、`_system2_deep_search` 818.6→319.1ms
  （剩余为 Neo4j/PG/graph_spread/episode 补召，未缓存）。
- 逐题加速比：中位 **6.82×**、均值 **8.92×**、最大 20.06×、最小 2.46×。
  分题型 p50（off → warm）：direct 1745→361、colloquial 1864→362、crosslingual
  6672→365、negation 1350→361、conflict 1190→362、followup 5565→371、multihop
  1466→374、open_long 1244→201 ms。

### 热点并发（已预热同一查询，32 次/组、20 并发）

- 跨语言：**32/32 成功（100%）**，p50 2809.7ms / p95 3734.8ms / max 4205.2ms；
  qu 命中 32/32、rerank 命中 9600/9600。
- 追问：**32/32 成功（100%）**，p50 2829.4ms / p95 3806.6ms / max 3871.5ms；
  qu 命中 32/32、rerank 命中 9600/9600。
- 对比 §4 未缓存的不同查询 20 连续突发（约 47–50% fail-open）：缓存把重复热点查询从
  共享 8 线程池/12s 排队超时路径中移出；不同查询的冷突发仍受线程池容量约束（边界不变）。
  20 并发时单次延迟仍高于串行热路径（~2.8s vs 0.37s），是同时打 Neo4j/PG 检索的并发开销。

### 新鲜度真实探测（预热→删除目标记忆→再次查询）

- 对跨语言任务连续召回：预热前目标命中、记录查询理解/重排缓存键；
  `MemoryGovernor.hard_delete_memory` 删除目标后，主体缓存键 **4→0**，再次查询
  `covered=false`、`target_content_leaked=false`（延迟 7702ms，真实重算，不是旧结果）。
- **顺带发现并修复既有失效断链**：`MemoryGovernor._clear_user_cache` 此前只删 Digest/
  技能缓存，**未失效 `LexicalRecallService` 词面倒排索引缓存（TTL 600s）**——删除记忆后
  词面通道仍可能召回已删内容（首轮探测复现 `covered=true`，Redis 词面缓存含已删
  memory_id/plate）。已在 `_clear_user_cache` 单一入口补 `LexicalRecallService.invalidate`
  （并清理查询理解缓存）；修后探测通过。
- 不做最终结果缓存的理由：上述删除/编辑/机密授权路径多，错误缓存会直接召回已删记忆；
  当前热路径已压到 ~0.37s，保留每次真实检索更符合准确性优先。若后续要压到 <100ms，
  可在 owner 记忆 epoch 失效链完备后单独评估结果缓存。

### 已知边界

- 查询理解/rerank 缓存依赖 owner scoped key 与 7d TTL；Redis 故障自动回退原始路径
  （延迟回到 §4 基线，不报错）。
- 仅消除重复计算的模型/向量/重排开销；Neo4j/PG/graph_spread/episode 补召仍每次执行
  （约 0.37s 热路径主体），这是有意保留的新鲜度成本。
- 完整 108 题基准与缓存 A/B 是两套口径：前者 4 并发全题型，后者 24 题串行分层；
  热路径数字说明缓存收益，不代表所有冷查询都变快。
