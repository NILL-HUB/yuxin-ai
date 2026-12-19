"""记忆系统统一配置模块。

基于 pydantic v2 与 pydantic-settings，集中封装用户长期记忆（User Memory）
子系统各组件的可调参数，包括：显著性打分、向量存储、图存储、LLM 调用、
写入与实体消歧、衰减与遗忘、检索、摘要、巩固、技能抽取、激活扩散、
漏斗筛选、冷存储以及异步任务队列。

所有配置项均支持通过环境变量覆盖：
- 主配置使用前缀 ``MEMORY_``，嵌套字段以 ``__`` 分隔
  （例如 ``MEMORY_RETRIEVAL__W_COSINE`` 覆盖 ``retrieval.w_cosine``）。
- 部分字段需绑定裸环境变量（如 ``NEO4J_URI``、``CELERY_BROKER_URL``），
  这些字段通过 ``validation_alias`` 显式声明。

模块级单例 ``settings`` 可在应用各处直接导入使用。
"""

import os
from typing import Any

from pydantic import BaseModel, Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class SalienceConfig(BaseModel):
    """显著性（Salience）打分配置。

    六因子权重，总和应为 1.0。explicitness 为显式陈述检测因子，
    由 ExplicitStatementDetector 前置层传入。
    """

    # 各维度权重，总和应为 1.0
    weights: dict[str, float] = {
        "emotion": 0.20,
        "novelty": 0.16,
        "goal_relevance": 0.20,
        "outcome_impact": 0.16,
        "rehearsal": 0.08,
        "explicitness": 0.20,
    }
    # 记忆写入路由阈值：高于 full 走完整路径，高于 summary 走摘要路径，
    # 非显式内容降级为日记；`sketch` 是显式陈述的**最低采纳线**（历史键名，
    # 保留以兼容已有的 MEMORY_SALIENCE__THRESHOLDS 覆盖），低于它直接拒绝。
    thresholds: dict[str, float] = {"full": 0.7, "summary": 0.3, "sketch": 0.15}


class ExplicitDetectionConfig(BaseModel):
    """显式陈述检测配置。

    控制 ExplicitStatementDetector 的行为，包括正则预筛、LLM 确认、
    快路径阈值、降级策略和衰减豁免系数。
    """

    # 总开关
    enabled: bool = True
    # 快路径置信度阈值（≥此值直接 FULL 写入，跳过 SalienceScorer）
    fast_path_threshold: float = 0.85
    # 因子拉高阈值（≥此值走 6 因子评分但 explicitness=0.8）
    boost_threshold: float = 0.5
    # explicitness 因子权重（从原 5 因子权重中分摊，已含在 SalienceConfig.weights 中）
    explicitness_weight: float = 0.20
    # 向量兜底相似度阈值（写时冲突检测的向量兜底）
    vector_fallback_threshold: float = 0.85
    # 衰减豁免系数：preference/identity/aversion 类记忆衰减速率乘以此值
    decay_exemption_strong: float = 0.1
    # 衰减豁免系数：habit/goal/capability 类记忆衰减速率乘以此值
    decay_exemption_medium: float = 0.5
    # ===== 三层漏斗（2026-12-01 架构调整）=====
    # 第 1 层：排除式预筛（只排除寒暄/外部查询/极短句，其余全部放行给 LLM）。
    # 关掉则所有消息都进 LLM 判定（更准但成本高）。
    prescreen_enabled: bool = True
    # 第 2 层：LLM 独立判定（**正则不命中时也调用**）。
    # 这是「新表达无需改代码」的关键；关掉则退回旧行为（正则不命中即判非陈述）。
    llm_judgement_enabled: bool = True
    # LLM 降级策略
    llm_fallback_enabled: bool = True
    # LLM 调用超时（秒）—— DeepSeek-V4-Flash 实际响应 5-15s，原 2s 过短导致频繁降级
    llm_timeout_seconds: float = 20.0


class PgvectorConfig(BaseModel):
    """pgvector 向量存储配置。"""

    table_name: str = "user_memory"
    embedding_column: str = "embedding"
    embedding_dim: int = 1536
    index_type: str = "hnsw"
    # HNSW 索引参数
    m: int = 16
    ef_construction: int = 64
    distance_metric: str = "cosine"


class Neo4jConfig(BaseModel):
    """Neo4j 图存储连接配置。

    裸环境变量（NEO4J_URI / NEO4J_USER / NEO4J_PASSWORD）由 ``Settings``
    的 ``_load_bare_env_vars`` 校验器注入，pydantic-settings v2 的
    ``validation_alias`` 在嵌套 BaseModel 上不生效。
    """

    uri: str = "bolt://localhost:7687"
    user: str = "neo4j"
    password: str = "yujianwo"


class LLMConfig(BaseModel):
    """记忆子系统默认 LLM 调用配置。"""

    model: str = "gpt-4o-mini"
    temperature: float = 0.0
    request_timeout_s: int = 30


class WriteConfig(BaseModel):
    """记忆写入路径配置，内嵌实体消歧子模型。"""

    # ── 基因4: Agent-Curated Memory（§2.5）──
    # 键名沿用历史的 per_session，但**语义是账号级 24 小时窗口**：
    # `agent_memory_tool._check_quota` 的 Redis 键只有 account_id、不含会话维度，
    # 同一账号跨会话共用计数器（换会话不重置）。
    memory_add_max_per_session: int = 5
    # ── 基因5: 周期性 Nudge（§2.6）──
    nudge_enabled: bool = True
    nudge_min_tool_calls: int = 5
    nudge_min_conversation_turns: int = 10
    # 与 memory_add 不同：nudge 的 Redis 键含 conversation_id，是真正的会话级
    nudge_max_per_session: int = 3
    nudge_model: str = "gpt-4o-mini"


class EncodingConfig(BaseModel):
    """记忆编码闸门配置（2026-11-05）。

    非显式轮次先规则预筛，仅候选调用显著性评分；会话限流防止刷屏开销。
    """

    # 非显式事件显著性评分总开关
    event_salience_enabled: bool = True
    # 同一会话最多评分次数（Redis 计数，TTL 1 天）
    event_salience_max_per_session: int = 5
    # 里程碑：至少一个因子达到阈值 + 综合分最低线。
    # 不能用 0.8 综合分：非显式 explicitness=0，权重上限只有 0.8，
    # 高情绪事件（丢手机 emotion=0.75）综合分可能只有 0.42。
    milestone_salience_threshold: float = 0.3
    milestone_factor_threshold: float = 0.7
    # 显式 identity/aversion 进入里程碑的分数下限
    explicit_milestone_threshold: float = 0.7


class DecayConfig(BaseModel):
    """记忆衰减与遗忘配置。"""

    # 基础时间衰减系数
    lambda_decay: float = 0.05
    # 共现增强系数
    alpha_cooccurrence: float = 0.2
    # 干扰抑制系数
    beta_interference: float = 0.15
    # 共现统计时间窗（小时），默认一周
    cooccurrence_window_hours: int = 168
    # 热度分级阈值
    # λ=0.05 时：hot≈7 天、warm≈7–92 天、cold≈92 天+（与设计文档 L2 7–90 天对齐）。
    # 历史值 warm_threshold=0.3 会让 24 天就进 cold，与文档的 90 天严重不符。
    hot_threshold: float = 0.7
    warm_threshold: float = 0.01
    # 显著性调节：λ_eff = λ * (1 - relief * salience)。
    # 高显著（情绪强/目标相关）记忆衰减更慢，避免重要事件和闲聊同速遗忘。
    salience_decay_relief: float = 0.5


class RetrievalConfig(BaseModel):
    """混合检索配置。"""

    # 向量、BM25、图三路融合权重，总和应为 1.0
    w_cosine: float = 0.4
    w_bm25: float = 0.3
    w_graph: float = 0.3
    # 时间衰减半衰期（小时），默认一周
    # 早停参数：命中 top_k 后若分数差距不足 gap 则提前停止
    early_stop_top_k: int = 10
    early_stop_score_gap: float = 0.15
    # 单次注入的最大记忆条数：
    # 2026-11-09 实测由 5 提到 12（冲突/多跳证据常排第 6 条之后）；
    # 2026-12-19 1000 条基准再提到 20：同语料平均注入 10.8→18.3 条 / 733→1264 token，
    # retrieval_full 59.3→100%（多跳第二跳需 ≥13 条窗口）；仍受 max_chars（6000）约束。
    # 枚举/汇总型查询由 MemoryRecallPolicy.enumeration_recall 另放宽到 32 条。
    assemble_max_items: int = 20
    # 单条注入记忆内容的字符上限（默认 600；长证据可按 A/B 调大，不改条数）。
    assemble_per_item: int = 600
    # 模糊提问澄清（2026-11-11 实测）：rerank top1 低于该值时，召回的「最相关那条」
    # 也基本是错的——正常召回 top1 在 0.02–0.9，而模糊指代（「这样搭配着行吗」
    # 0.0011、「最近最要紧的事顺吗」0.0064）只有千分位。此时不猜，改为反问。
    clarify_top1_max: float = 0.01
    # 澄清候选数（两个：A/B，第三个入口是用户自定义输入）
    clarify_options: int = 2


class DigestConfig(BaseModel):
    """记忆摘要（Digest）渲染与缓存配置。

    TTL 作为兜底上限（默认 1 天）：内容变更由 DigestManager.invalidate
    主动失效缓存驱动重建，未变更时缓存长期复用，避免重复消耗 token。
    """

    cache_ttl_seconds: int = 86400
    cache_key_prefix: str = "memory:digest:"
    max_tokens: int = 2000
    # 是否强制 token 预算截断（False=用户体验优先，不截断显式陈述）
    enforce_token_limit: bool = False
    # 各分项最大条目数
    profile_max_items: int = 5
    skills_max_items: int = 10
    tasks_max_items: int = 5
    # 显式陈述分组渲染最大条目数（高默认值，实际不限量）
    explicit_max_items: int = 50
    # 摘要渲染所用 LLM
    render_model: str = "gpt-4o-mini"
    render_temperature: float = 0.0
    # ── 基因2: Progressive Disclosure 分层加载（§8.6）──
    skill_tier0_max_tokens: int = 3000
    skill_tier0_max_items: int = 50
    skill_tier1_max_concurrent: int = 3
    skill_tier2_enabled: bool = True


class ConsolidationConfig(BaseModel):
    """记忆巩固（Consolidation）配置。"""

    # 情节记忆转化为语义记忆的最小年龄（天）
    episode_age_days: int = 7
    # 日记留存（2026-11-05 分层）：raw 流水短期保留；daily/weekly 摘要逐级加长；
    # monthly 永久层 `retention='permanent'` 不参与自动清理与层级降级。
    diary_retention_days: int = 30
    diary_daily_retention_days: int = 90
    diary_weekly_retention_days: int = 365
    # 日记反哺（2026-10-21）：近 N 天的日记流水聚合提炼为一条长期 Episode。
    # 只提炼用户侧的事实/偏好/目标，不把助手解释当记忆；单次最多处理条数用于限流。
    diary_digest_days: int = 7
    diary_digest_max_entries: int = 40
    # 行为反哺（2026-10-21）：从工具调用/审批决议/任务运行统计中归纳稳定偏好。
    # 信号来自既有业务表投影，不新增存储；总量不足时不触发 LLM。
    behavior_digest_days: int = 30
    behavior_digest_min_signals: int = 10
    behavior_digest_max_items: int = 3
    # 主动式个性化的按周衰减半衰期（天）：越近的活跃/反馈权重越高
    personalization_half_life_days: int = 7
    # 语义提炼簇门槛：3 → 2（2026-11-07 实测：全库只有 5 条 ≥7 天的 active
    # Episode，3 条相似的簇永远凑不满 → SemanticMemory 0 产出、巩固空转）。
    # 2 条 + 共享实体 ≥1 让少量老 Episode 也能提炼；LLM 仍会判断是否真有共性。
    semantic_min_examples: int = 2
    semantic_similarity_threshold: float = 0.8
    # ── 主题聚合（2026-11-13）：同主题流水 → 一条「阶段性事实」 ──
    # 为什么：同主题流水堆积会让召回密度爆炸。针毡实测同一批针、同一份代码，
    # 语料密度 219（500 条）→ 针召回 74%；密度 6.4（74 条）→ 98%。
    # 既有 EXTRACT 阈值 0.8 只并近重复，且原条目仍 active → 密度不降。
    # 这一层把 cos 0.70–0.85 的同主题簇压成阶段事实，并把原条目置为 aggregated
    # （常规召回排除、作为证据保留）。
    topic_aggregate_enabled: bool = True
    topic_similarity_threshold: float = 0.70
    # 簇规模下限：少于 5 条不算「阶段性」
    topic_min_cluster: int = 5
    # 归档门槛：与簇内 ≥N 个成员相似才归档（k-core）。整簇归档会把「独特事实」
    # 一起压掉——实测 50 根针里 47 根被误归档，等于删掉用户能问的具体事实。
    topic_min_neighbors: int = 3
    # 时间跨度下限（天）：同一天连说五句不是阶段性事实
    topic_min_span_days: int = 7
    # 单簇成员上限：单链接聚类在同质语料里会链成一个巨簇（实测 476 条 → 1 簇），
    # 压成一条事实等于毁掉细节。封顶后相似项开新簇，多簇各压一条。
    topic_max_cluster_size: int = 20
    # 单次巩固最多聚合多少个簇（限流，避免一次性打满 LLM 配额）
    topic_max_clusters: int = 8
    # 主题摘要的 LLM 并发数（只并发 LLM，持久化仍串行；上限受供应商限流约束）
    topic_summary_workers: int = 3
    # 主题摘要缓存 TTL：同一簇（成员集合+起止时间）重复巩固时直接复用
    topic_summary_cache_ttl_seconds: int = 7 * 24 * 3600
    # 冲突检测参数
    conflict_check_batch_size: int = 50
    conflict_similarity_threshold: float = 0.85
    # 冷记忆阈值
    cold_threshold: float = 0.3
    # 合并相似度阈值
    merge_similarity_threshold: float = 0.9
    # 巩固所用 LLM
    llm_model: str = "gpt-4o-mini"
    llm_temperature: float = 0.0
    # ── Community 归纳（P5 新皮层层）──
    # 语义记忆转化为 Community 主题的最小年龄（天）
    community_age_days: int = 14
    # 归纳为一个 Community 主题所需的最少语义/实体证据数
    community_min_evidence: int = 2
    # 语义记忆间主题相似度阈值（pgvector/BM25 粗筛用）
    community_similarity_threshold: float = 0.62
    # 主题演化合并的相似度阈值（已存在的 Community 与候选主题）
    community_merge_threshold: float = 0.78
    # 主题级召回注入深度搜索的最大条数
    community_recall_top_k: int = 4
    # 治理开关：衰减 + 生命周期转移
    community_governance_enabled: bool = True
    # ── Profile 画像落库（User/Trait/Preference）──
    profile_enabled: bool = True
    # 某条画像证据被引用（Episode 边）达到该数量后提升为持久 Trait/Preference
    profile_promote_min_episodes: int = 2


class SkillConfig(BaseModel):
    """技能（Skill）抽取与成熟度配置。"""

    min_pattern_frequency: int = 3
    pattern_window_days: int = 30
    # 成熟度分级阈值
    maturity_active_threshold: float = 0.7
    maturity_stale_threshold: float = 0.2
    stale_days: int = 90
    # 技能抽取所用 LLM
    extraction_model: str = "gpt-4o-mini"
    extraction_temperature: float = 0.2
    # ── 基因1: Skill 即时触发（§8.5）──
    instant_emergence_enabled: bool = True
    instant_emergence_min_tool_calls: int = 5
    instant_emergence_async: bool = True
    # ── 基因3: Curator + bump_use（§8.7）──
    curator_enabled: bool = True
    curator_interval_days: int = 7
    curator_merge_similarity_threshold: float = 0.85
    curator_stale_to_deprecated_days: int = 30
    bump_use_redis_enabled: bool = True
    bump_use_neo4j_flush_interval: int = 3600
    # 统计 hash 兜底 TTL（防未命中技能统计永久滞留，见 P3c-3 缺口十二）
    skill_stats_ttl_seconds: int = 90 * 86400


class SpreadConfig(BaseModel):
    """图上激活扩散（Spreading Activation）配置。"""

    max_hops: int = 3
    activation_decay: float = 0.5
    min_activation: float = 0.01
    top_k: int = 20


class FunnelConfig(BaseModel):
    """漏斗筛选（Funnel）配置。"""

    dedup_similarity_threshold: float = 0.85
    evidence_max_items: int = 30
    # 早停参数：置信度足够高且条目数达标时提前结束
    early_stop_confidence: float = 0.9
    early_stop_min_items: int = 3
    # 漏斗判定所用 LLM
    llm_model: str = "gpt-4o-mini"
    llm_temperature: float = 0.0
    llm_max_tokens: int = 2000


class ColdStorageConfig(BaseModel):
    """冷存储（Cold Storage）配置。"""

    s3_bucket: str = "yujianwo-cold-memory"
    s3_prefix: str = "cold-memories/"
    aws_region: str = "us-east-1"
    # 转入冷存储的权重阈值
    threshold_weight: float = 0.5
    # 最小支持度，低于该值的记忆可归档
    min_support: int = 3


class RerankConfig(BaseModel):
    """记忆召回重排配置（模型与凭证来自模型池，不在代码里硬编码）。"""

    # 总开关；任何失败自动降级为原顺序，不影响召回
    enabled: bool = True
    # 单次 rerank 超时（秒），需小于对话召回预算（2026-12-19 当前普通档 15s）。
    # 2026-11-07 实测：Qwen3-Reranker-8B 处理 20 条候选要 6–35s（3s 超时下约 30%
    # 查询静默 fail-open，rerank 形同关闭）；换成 bge-reranker-v2-m3 后 20 条约
    # 0.4s，5s 超时留足余量，仍在当前召回预算内。
    timeout_seconds: float = 5.0
    # 最多重排多少条候选（其余保持混合分原顺序追加末尾；有 rerank 分时
    # apply_recall_plan 只保留已打分的候选，因此候选选择必须覆盖关键分组）。
    #
    # 2026-12-19 修复：主检索 300 + episode 补召 300 合并为 600 条时，旧实现按 source
    # 顺序填满 300 名额 → episode 补召永远在 tail 未打分、被门槛当 0 分过滤。
    # `MemoryReranker._select_candidates` 现按 recall_segment（主检索/episode/diary/bridge）
    # 轮转配额，保证补召与主检索的头部候选都进交叉编码器；p50 300 条约 0.9s。
    # 注意：候选池大小 = max(top_k*8, top_n)：当前 top_k=20 → max(160,300)=300。
    top_n: int = 300
    # 单批候选数；>0 时按批并发调用（200 条单次 2.1–2.8s → 4×50 并发约 0.6–0.8s）
    batch_size: int = 50
    # 相关性相对下限（占最高 rerank 分的比例）：低于它的候选视为无关。
    # 不能沿用混合分的 min_score/score_ratio——两者量纲不同（混合分 0.36–0.56
    # 窄带，rerank 分 1e-5~0.9），混用会把 rerank 排第 1 的候选滤掉。
    #
    # 2026-11-10 修正：**同一 query 内的 rerank 分是可比的**（cross-encoder 输出
    # 就是「该 query × 该文档」的相关概率），此前「相对门槛会滤掉 0.005 级相关项」
    # 的结论来自**多查询并集**（不同 query 的分混在一起）——现在并集后统一用同一
    # 条有效 query 重排（见 retriever 的 effective_query），该场景已不存在。
    # 实测（114 条真实链路问法）：口语类 top1 仅 0.0031、次相关 0.0006，绝对门槛
    # 0.001 会把 rerank 排第 3–5 的目标全部砍掉（12 条失败里 9 条如此）。
    floor_ratio: float = 0.02
    # 绝对下限（rerank 概率）：只做「整批都无关」的兜底。bge-reranker 对真正无关
    # 的文档给 **1e-5 量级**，对中文口语的相关项实测 6e-4~4e-3，两者之间有明显空隙；
    # 取 1e-4（= 相关项下沿的 1/6、无关项上沿的 10 倍）。不能取 1e-5——那正好和
    # 无关项同量级，噪声会被放进来（`test_unrelated_science_query_does_not_inject_profile`
    # 与 `test_extra_query_noise_is_filtered_by_rerank_floor` 守的就是这条）。
    floor_absolute: float = 0.0001
    # 多查询级联的升级阈值：原查询最高 rerank 分低于它才用改写查询补候选
    # （只有「按门槛一条都留不下、本来就要空注入」时才升级）。
    #
    # 2026-11-11 复测：把阈值放宽到 0.01（让模糊提问也触发级联 + 画像展开）后，
    # 全量 114 条仍是 96.5%（一条没救回、也没打坏），但模糊查询会多两次 LLM 调用。
    # 净收益为 0，保持原值。
    escalate_below: float = 0.0001


class AnchorConfig(BaseModel):
    """记忆检索锚点（触发词 + 记忆点）配置。"""

    # 总开关；关闭后写入不再生成锚点（召回退回纯语义/词面）
    enabled: bool = True
    # **无 token 活性上限（秒）**：锚点生成为流式调用，超过该时长没有任何新
    # token 即判定模型死机并放弃本次锚点（失败静默，不影响写入主流程）。
    # 语义是「卡死保护」而不是「总耗时上限」——实测正常调用要 45s（max 96s），
    # 设成总超时会误杀。2026-11-12 之前该字段从未被读取（死配置），现接
    # LLMActivityProbe 的 probe_interval。
    timeout_seconds: float = 60.0


class LexicalConfig(BaseModel):
    """词面/实体召回通道（jieba + IDF，按主体建倒排，Redis 缓存）。"""

    # 总开关；关闭后与 2026-11-09 之前行为一致
    enabled: bool = True
    # 该通道进入候选池的条数上限（与向量/BM25 同一合并池）；80 用于 dense 场景下
    # 「同模板、同主题」多条证据都能进候选（实测 1000 条语料 30 条装修偏好：
    # top_k=20 只补齐 20 条，80 补齐 30/30），词面计算本身极轻量。
    top_k: int = 80
    # 倒排索引缓存 TTL（秒）：写入新记忆后最多这么久才可见
    index_ttl_seconds: int = 600


class QueryRewriteConfig(BaseModel):
    """记忆检索的多查询改写配置（改写模型来自公共 AI 配置 ``memory_query_rewrite``）。"""

    # 总开关；关闭后只走原查询（与 2026-11-07 行为一致）
    enabled: bool = True
    # 查询理解调用超时（秒）。改写/翻译/指代消解与首轮检索串行，本值直接计入召回预算。
    # 2026-12-19：GLM-4-9B 实测严格可用率不足（翻译 89%/消解 90%/改写 73%、judge
    # 90%/99%/60%），按用户决定改绑 deepseek-v4.1-flash；实测 100 条/类单次 p95
    # 7.5–8.3s、max 10.4s（原 2.5s 超时会吞掉全部调用），先取 10s 实测仍有 3/100
    # 改写 10.2–10.4s 略超；故设定为 12s 留 1.5s+ 余量，并同步提高 recall_policy 与
    # assistant_agent 复杂度的等待预算（fail-open 回退行为保持不变）。
    timeout_seconds: float = 12.0
    # 查询文本截断长度（超长输入会拖慢查询理解并降低改写质量）
    max_query_chars: int = 120


class RecallCacheConfig(BaseModel):
    """记忆召回纯函数中间结果缓存（2026-12-19 延迟优化）。

    只缓存「输入确定则输出确定」的纯计算结果，不缓存最终记忆文本：
    - 查询理解（翻译/指代消解/改写）：键含提示词原文 + 模型身份 + 原句，Redis 跨请求复用；
    - rerank 逐文档分数：键含 rerank 模型 + 截断 query + 文档表示文本；
      候选文档变化自动失配。
    查询向量复用既有权威入口 ``EmbeddingsService.embed_query_cached``（模型作用域 +
    Redis 缓存），不在本模块再建第二套向量缓存。
    记忆写入/删除/权限变化不需要失效本缓存（每次仍执行真实检索/过滤，不会返回陈旧记忆），
    TTL 仅作为跨模型/跨提示词旧键的兜底清理。Redis 不可用时 fail-open 回落原始计算。
    """

    enabled: bool = True
    query_understanding_ttl_seconds: int = 604800  # 7 天
    rerank_ttl_seconds: int = 604800  # 7 天
    key_prefix: str = "memory:recall_cache:"


class CeleryConfig(BaseModel):
    """Celery 异步任务队列配置。

    裸环境变量（CELERY_BROKER_URL / CELERY_RESULT_BACKEND）由 ``Settings``
    的 ``_load_bare_env_vars`` 校验器注入。
    """

    broker_url: str = "redis://localhost:6379/1"
    result_backend: str = "redis://localhost:6379/2"


class Settings(BaseSettings):
    """记忆系统总配置。

    通过环境变量覆盖任意子配置项，命名规则为 ``MEMORY_<子配置>__<字段>``，
    例如 ``MEMORY_NEO4J__URI`` 覆盖 ``neo4j.uri``。
    """

    model_config = SettingsConfigDict(
        env_prefix="MEMORY_",
        env_nested_delimiter="__",
        extra="ignore",
    )

    # 记忆引擎总开关：False 时跳过所有自动写入（降级用）
    memory_engine_enabled: bool = True

    salience: SalienceConfig = Field(default_factory=SalienceConfig)
    encoding: EncodingConfig = Field(default_factory=EncodingConfig)
    explicit_detection: ExplicitDetectionConfig = Field(default_factory=ExplicitDetectionConfig)
    pgvector: PgvectorConfig = Field(default_factory=PgvectorConfig)
    neo4j: Neo4jConfig = Field(default_factory=Neo4jConfig)
    llm: LLMConfig = Field(default_factory=LLMConfig)
    write: WriteConfig = Field(default_factory=WriteConfig)
    decay: DecayConfig = Field(default_factory=DecayConfig)
    retrieval: RetrievalConfig = Field(default_factory=RetrievalConfig)
    digest: DigestConfig = Field(default_factory=DigestConfig)
    consolidation: ConsolidationConfig = Field(default_factory=ConsolidationConfig)
    skill: SkillConfig = Field(default_factory=SkillConfig)
    spread: SpreadConfig = Field(default_factory=SpreadConfig)
    funnel: FunnelConfig = Field(default_factory=FunnelConfig)
    cold_storage: ColdStorageConfig = Field(default_factory=ColdStorageConfig)
    celery: CeleryConfig = Field(default_factory=CeleryConfig)
    rerank: "RerankConfig" = Field(default_factory=lambda: RerankConfig())
    query_rewrite: "QueryRewriteConfig" = Field(
        default_factory=lambda: QueryRewriteConfig()
    )
    recall_cache: "RecallCacheConfig" = Field(
        default_factory=lambda: RecallCacheConfig()
    )
    lexical: "LexicalConfig" = Field(default_factory=lambda: LexicalConfig())
    anchor: "AnchorConfig" = Field(default_factory=lambda: AnchorConfig())

    @model_validator(mode="before")
    @classmethod
    def _load_bare_env_vars(cls, data: Any) -> Any:
        """读取裸环境变量并注入嵌套配置。

        pydantic-settings v2 的 validation_alias 在嵌套 BaseModel 上不生效，
        需手动读取 NEO4J_URI / CELERY_BROKER_URL 等裸环境变量注入对应嵌套配置。
        覆盖默认值，但低于 MEMORY_ 前缀显式覆盖（显式覆盖已在 data 中）。
        """
        if not isinstance(data, dict):
            return data
        bare_env_map = {
            "neo4j": {"uri": "NEO4J_URI", "user": "NEO4J_USER", "password": "NEO4J_PASSWORD"},
            "celery": {"broker_url": "CELERY_BROKER_URL", "result_backend": "CELERY_RESULT_BACKEND"},
        }
        for section, field_map in bare_env_map.items():
            section_data = dict(data.get(section) or {})
            for field_name, env_key in field_map.items():
                env_val = os.getenv(env_key)
                if env_val is not None and field_name not in section_data:
                    section_data[field_name] = env_val
            data[section] = section_data
        return data


settings = Settings()

# ============================================================
# 记忆主体键（设计 §8，P3a 落常量）
# ============================================================
# 跨层主体键的形态由 MemoryOwnerKey.to_key() 唯一决定：用户态键为裸 UUID，
# admin 态由 to_key() 拼 `admin:` 前缀。以下常量供存储层（Redis scan / 冷存储路径）
# 按前缀拼键/扫描时复用，避免各处硬编码 'admin' / ':' 漂移。
OWNER_KEY_ADMIN_PREFIX = "admin"
OWNER_KEY_SEPARATOR = ":"
