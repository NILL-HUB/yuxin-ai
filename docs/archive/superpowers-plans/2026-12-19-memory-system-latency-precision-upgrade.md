# 记忆系统延迟、精度、注入体积与预测性记忆升级实施计划（2026-12-19）

## 目标与验收口径

用户要求：对记忆系统做全方位延迟/精度提升与大批量实测；查明平均注入体积过小是系统上限还是测试语料/样本问题并优化；将预测性/个性化记忆成熟化落地；不考虑 token/时间成本，交付精准数据与有效完整实现。

统一以「同模型栈、同语料、同 judge、同检索预算」的前后对比为准，分别报告：
- 检索指标：`retrieval_full`（所需证据是否全部注入，含多跳=2条全覆盖）
- 答案指标：`answer_correct`（LLM judge 对最终答案判对）
- 注入指标：平均注入条数 / 字符数 / 估算 token 数 / 预算利用率
- 延迟指标：端到端 p50/p95、阶段拆分（embedding / channels / supplement / rerank / gate / write）
- 预测指标：top1 / top3 命中（记忆时间切片、真实下一轮需求 judge），并报告样本量与置信区间

## 阶段

### 1. 大规模合成基准与基线（先量后改）
- 新增 `api/scripts/memory_eval/memory_system_benchmark.py`：
  - 生成多主题、多年份、多类型（preference/identity/habit/goal/episode/constraint/health/relationship）、不同长度（短句/长文/多事实）的自造记忆语料；
  - 支持规模档位（如 200 / 500 / 1000 / 2000 条），隔离账号 `@memopt.local`，清理走定向删除/记忆 governor；
  - 冻结问法集，覆盖 direct / colloquial / followup / multihop / conflict / negation / crosslingual / open-ended；
  - 同时测 retrieval-only 与实际对话召回（含 recall gate）延迟，记录注入文本统计与各阶段耗时；
  - 产出 JSON 结果 + 汇总表；对比不同注入预算（6k/12k/20k chars，12/24/32 items，per_item 600/1200）的精度-延迟-上下文曲线。
- 保存基线数据，明确“45 token”是测试口径/语料长度/条数/过滤中的哪一环造成的。

### 2. 注入体积与装配优化
- 修正评测脚本口径（`avg_ctx_chars` 误用 token、答案 prompt 截断 3000 字符）。
- 提升注入预算与条数（配置化、受字符/token 预算约束），在保持无关记忆不泛滥的前提下提高有效证据覆盖：
  - 预算内自适应 packing（按相关性/多样性/类型/时间分配，去重）；
  - 长记忆 `per_item` 提高，保留有效细节；
  - 多跳/冲突场景加入 evidence expansion（基于首轮证据实体/主题的二次检索/邻接补召）与旧值标注；
  - 输出注入 telemetry（条数/字符/token/截断原因）。

### 3. 精度优化
- 针对大规模基准中的失败分桶（pool_miss / rerank_miss / view_filter / plan_threshold / injection_truncated / answer_error）定位根因。
- 落地针对性改动：
  - 多跳二次检索/证据链拼装；
  - 冲突时效：生产注入旧值标注/当前值优先/双时间过滤；
  - 口语/跨语言/否定：查询改写策略升级（必要时 eager 改写/翻译，缓存）；
  - 密集大规模：候选池与 rerank 分组/两段式/自适应 top_n 精度实验；
  - 必要的 memory prompt/锚点/摘要保留硬约束。
- 每项改动以失败分桶数据证明收益，避免只调阈值“刷分”。

### 4. 延迟优化
- 基准拆分各阶段耗时（gate LLM、query embedding cache miss、BM25/vector/lexical/question/community/spread、episode/diary 补召、rerank、assembling）。
- 优化：
  - 召回门：小模型/更快路径/缓存与规则扩展（保持判定准确率，用基准验证）；
  - 并行独立召回通道与补召，减少重复检索；
  - query embedding / rerank 缓存与批并发调优；
  - 写入链路的重复 LLM 调用/超时治理（在不降准确率前提下）。
- 以 p50/p95 与阶段数据证明前后改善，不以单请求偶发值。

### 5. 预测性/个性化记忆成熟化
- 升级 `UserModelPredictor` 输入：画像/近期记忆 + 当前进行中任务/待办/日程/最近对话意图/时间 + 负反馈信号；动作类型覆盖真实主动场景；置信度校准与证据校验。
- 建立可复现的大样本离线评测（多场景脚本化对话 + 记忆时间切片回放 + LLM judge；含反例/空预测惩罚），目标显著超过现有 top1 8.3% / top3 41.7%，达到并证明验收线。
- 生产接线：配置开关→预测→ProactiveEventService/Decision 或动态流分级（默认仅高置信、频控、可关闭），保留 shadow 可观测；加入用户反馈（忽略/删除/采纳）降权与冷却；补端到端 tests 与真实容器冒烟。

### 6. 测试、文档与提交
- 新增/更新单测、集成测试；跑回归；
- 更新 docs/prd/memory-system/02-storage-and-retrieval.md、04-accuracy-measurement.md、相关模块文档与 docs/README（若有新增）；写实测报告；
- 每阶段独立中文 commit（先测试后代码/配置迁移同步）；
- 重启容器加载新代码并做真实链路验证；清理临时测试数据。
