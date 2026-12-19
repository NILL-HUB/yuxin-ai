# 脑启发记忆系统概览

> 本文档为记忆系统子文档的概览入口，包含设计原则、脑启发架构映射、最小闭包抽象、System 1/2 双系统架构、技术栈适配、实现路线图和与知识库系统的集成关系。
>
> **主文档**: [architecture-design.md](../architecture-design.md)
> **详细实现**: [01-data-models-and-write-path.md](./01-data-models-and-write-path.md) | [02-storage-and-retrieval.md](./02-storage-and-retrieval.md) | [03-consolidation-skill-policy-api.md](./03-consolidation-skill-policy-api.md)

---

## 16. 脑启发记忆系统（v5.0 新增）

> **定位**：本章定义 钰见我 的长期记忆系统。记忆系统与知识库系统（第 11 章）是两个独立系统：知识库系统解决"知识资产管理"问题（文档上传、RAG 检索、外部数据源同步），记忆系统解决"Agent 认知记忆"问题——如何让 Agent 像人脑一样写入、巩固、召回和遗忘记忆。
>
> **与旧记忆系统的关系**：本章**完全替代**旧记忆系统（MemoryCandidateExtractor + MemoryConfidenceTracker + UserMemoryConfirmationService 的"候选→确认→保存"流程）。旧系统的逐条确认流程被**自动写入 + 图可视化事后管理**替代：SalienceScorer 评分后自动写入，用户通过图数据库可视化界面随时 CRUD 自己的记忆。系统处于二开阶段，无生产数据，不做向后兼容，旧代码直接删除。
>
> **完整实现**见子文档：
> - [01-data-models-and-write-path.md](./01-data-models-and-write-path.md) — 数据模型与写入路径
> - [02-storage-and-retrieval.md](./02-storage-and-retrieval.md) — 存储层与读取路径
> - [03-consolidation-skill-policy-api.md](./03-consolidation-skill-policy-api.md) — 巩固引擎、技能池、Policy 与 API

### 16.1 设计原则

| 原则 | 说明 |
|---|---|
| Ledger 只增不改 | 所有原始记忆写入权威账本后不可修改，更新以追加新事实完成，保留完整历史可追溯 |
| Views 可重建 | 派生视图（Digest、Skill Pool）全部从 Ledger 计算，任何时刻可丢弃重建 |
| 写入时过滤，读取时召回 | 写入阶段通过显著性评分前置过滤低价值信息（节省 ~70% 存储），读取阶段多路召回+漏斗压缩精准注入 |
| 自动写入 + 事后图管理 | SalienceScorer 评分后自动写入，无需用户逐条确认；用户通过图可视化界面随时 CRUD 自己的记忆 |
| 双系统推理 | 大多数请求通过预计算视图在单次 LLM 调用完成（System 1，<200ms），仅深层查询启动 agentic 检索循环（System 2） |
| 分级存储与可恢复遗忘 | 四级存储（Hot/Warm/Cold/Frozen）动态管理生命周期，"遗忘"仅降低索引权重，原始数据始终保留 |
| 依赖降级 | 每个新依赖（Neo4j/Celery/Redis）挂掉时功能降级但不崩溃，极端情况下对话功能正常（仅无记忆注入） |

### 16.2 脑启发架构映射

| 脑区 | AI 组件 | 职责 |
|---|---|---|
| 杏仁核 | SalienceScorer | 写入时注入情感/显著性标签，标记越强越容易被后续检索命中 |
| 海马体 CA3 | TKG Episode Subgraph | 快速编码原始经历，提供高分辨率情景索引 |
| 海马体 CA1 | TKG Semantic Subgraph | 提取实体/关系/事实，支持模式补全 |
| 内嗅皮层 | Vector Store | 提供语义嵌入空间的内容寻址能力 |
| 新皮层 | TKG Community Subgraph | 慢速整合跨 episode 共性模式，形成高层概念 |
| 前额叶 | Policy Layer | 执行控制与决策路由，不直接操作存储 |
| 睡眠 SWRs | Consolidation Engine | 非交互时段离线整理：冲突消解、权重衰减、冗余合并、语义→Community 主题归纳（阶段 1b） |

> **2026-11-05 漂移修复**：杏仁核显著性此前只用于选择写入路径（FULL/SUMMARY/DIARY），
> 写入后即丢失；现已把 `salience_score` 写入 Episode 节点与 `user_memory.metadata`，
> 召回时作为注意力权重（同等相关性下 +0~15%）参与排序，不绕过主题相关性过滤。
> Hebbian 层级迁移同步覆盖 Episode/Diary 的**源/目标两端**；Entity 节点跨记忆共享，
> 不因单条边衰减而整体降级。
>
> **2026-11-05 遗忘闭环补齐**：海马「用进废退」此前缺了输入端——召回只回写节点、
> 不刷新边，边权重与使用无关地单调衰减；无关联记忆则永不衰减。现在召回同时刷新
> Episode/Diary 出边，节点层级取「最强边层级 vs 节点自身时间衰减」的较大者
> （类别豁免一致），并把层级镜像到 `user_memory.metadata.storage_tier`，供向量召回与
> 图分支统一按 `hot|warm` 过滤。冷记忆不是永久删除：显式回忆时由第二段
> cold-only 检索召回，并标注「（较早记忆）」；命中后按访问时间自然升温。
>
> **2026-11-05 时间线**：日记改为 raw → daily → weekly → monthly 四层（monthly 永久），
> temporal/reflection 查询改走 `DiaryTimeline` 按 `day` 读取，不再依赖 BM25 短语
> （实测「我昨天做了什么」此前恒 0 条）。

> **2026-11-05 脑启发架构**：
> - **编码**：`EncodingPolicy` 是唯一闸门。非显式轮次先规则预筛，命中高情绪/损失/
>   获得/身份等信号才评分；高显著事件（丢手机/中彩票）写入 Episode 并可标记
>   `importance='milestone'`、`retention='permanent'`，不再只活 30 天。
> - **遗忘**：`RetentionPolicy` 是唯一曲线（λ / 类别豁免 / 显著性调节 / 永久层），
>   `HebbianDecay` 与 `MemoryRetriever` 共用；删除第二套 7 天半衰期。
> - **再巩固**：冷层命中后 `reconsolidate_cold_nodes` 升回 hot、刷新访问、提升显著性。
> - **画像漂移**：当前画像按「近期 + 显著性」加权；「三年前的我」由
>   `ProfileAsOfService` 按时间点重算，不覆盖当前画像。
>
> **2026-11-05 管理端与冷桶**：`MemoryGraphService` 统一按主体读图，管理端
> `/admin/memory` 支持查看「我的记忆 / 用户账号 / 我的 Agent」图谱（`memory:read`，
> 降权需 `memory:manage`）；冷层可配置独立 COS 冷桶（`cold_bucket` 等），未配置
> 回退统一存储后端。旧格式记忆由 `scripts/memory_normalize_legacy.py` 一次性归一。

### 16.3 最小闭包抽象：(Ledger, Views, Policy)

整个记忆系统的功能归约为三个不可再分的原语：

| 层 | 职责 | 约束 | 存储介质 |
|---|---|---|---|
| **Ledger（权威账本）** | 所有原始记忆的不可变存储 | Append-Only | Neo4j (TKG) + PostgreSQL pgvector (Vector) + Redis (Profile) |
| **Views（派生视图）** | 从 Ledger 计算的压缩/结构化摘要 | 可随时丢弃重建 | Memory Digest, Skill Pool, 查询自适应视图 |
| **Policy（控制层）** | 决定何时读、写什么、读什么、注入哪些 Views | 不直接操作 Ledger | SalienceScorer, PolicyRouter, EarlyStop |

### 16.4 System 1 / System 2 双系统架构

```
用户请求
    │
    ▼
┌──────────────────────────┐
│  System 1（快速路径）      │  ← 单次 LLM 调用，< 200ms
│  1. Policy: 查询意图解析   │
│  2. Views: 注入 Digest    │
│  3. LLM: 直接推理输出     │
└──────────┬───────────────┘
           │ 需要深层记忆检索？
           ▼
┌──────────────────────────┐
│  System 2（慢速路径）      │  ← Agentic 循环
│  1. TKG 粗召回 (Neo4j)   │
│  2. 向量精召回 (pgvector) │
│  3. 证据累积 & Early Stop │
│  4. LLM 压缩 & 结构化     │
│  5. 注入 System 1 上下文  │
└──────────────────────────┘
```

System 1 依赖预计算的 Views（Digest + Skills），确保大多数请求在单次 LLM 调用中完成。System 2 仅在需要深层记忆检索时启动。

**与现有 Orchestrator 的集成**：System 1 对应第 13.2 节"快速路径"，System 2 对应第 13.3 节"复杂路径"。Orchestrator 的复杂度判断结果直接路由到对应的记忆检索路径。

### 16.5-16.15 详细内容

以下内容详见记忆系统子文档：

| 小节 | 内容 | 子文档 |
|---|---|---|
| 16.5 写入路径 | ExplicitStatementDetector 显式检测、SalienceScorer 六因子评分、LedgerWriter 三通道（FULL/SUMMARY/DIARY）写入、TKG 实体消解 | [01-data-models-and-write-path.md](./01-data-models-and-write-path.md) |
| 16.6 存储层 | 四级存储分层、HebbianDecay 赫布权重衰减、冷存储与 Key 重建 | [02-storage-and-retrieval.md](./02-storage-and-retrieval.md) |
| 16.7 读取路径 | 混合检索评分、SpreadActivation 图扩展激活、FunnelCompressor 五层漏斗压缩、DigestManager Memory Digest | [02-storage-and-retrieval.md](./02-storage-and-retrieval.md) |
| 16.8 巩固引擎 | 五阶段巩固流程、冲突检测与事实失效、表征排斥 | [03-consolidation-skill-policy-api.md](./03-consolidation-skill-policy-api.md) |
| 16.9 技能池涌现 | 从行为数据涌现可复用模式、技能成熟度计算 | [03-consolidation-skill-policy-api.md](./03-consolidation-skill-policy-api.md) |
| 16.10 Policy 层 | PolicyRouter 策略路由器、MemoryGovernor 记忆治理 | [03-consolidation-skill-policy-api.md](./03-consolidation-skill-policy-api.md) |
| 16.11 技术栈适配 | Neo4j/Celery 与 PostgreSQL 18+pgvector/Redis 关系 | 本文下文 |
| 16.12 API 接口 | 13 个端点定义（替代旧 API） | [03-consolidation-skill-policy-api.md](./03-consolidation-skill-policy-api.md) |
| 16.13 监控与度量 | 任务有效性/记忆质量/效率/治理四维指标 | [03-consolidation-skill-policy-api.md](./03-consolidation-skill-policy-api.md) |
| 16.14 实现路线图 | P0-P5 七阶段交付 | 本文下文 |
| 16.15 与知识库系统的集成关系 | 两个独立系统的集成架构图 + 集成要点 | 本文下文 |
| 16.16 用户记忆图可视化 | 三层交互设计 + 节点操作策略 + 性能保障 | [02-storage-and-retrieval.md](./02-storage-and-retrieval.md) |
| 16.17 降级策略 | 四依赖降级矩阵 + 极端情况处理 | [02-storage-and-retrieval.md](./02-storage-and-retrieval.md) |
| 16.18 公共 AI 资源配置与异步精准架构 | memory_* feature_key 模型选择 / 高推理模型 + 探针机制 / 任务分流 / 前后端 memory_type 对齐 | [../modules/07-public-ai-config.md](../modules/07-public-ai-config.md) + 本文下文 |

### 16.11 技术栈适配

> **v5.1 技术栈变更（2026-07-09）**：原规划使用 Qdrant（记忆向量）+ Weaviate（知识库向量）双向量库方案。经评估 PostgreSQL 18 + pgvector 扩展的 HNSW 索引性能（10 万 768 维索引 ~40s，KNN 延迟 <5ms）已满足项目千万级向量需求，且可消除关系数据与向量数据的双写一致性问题，故决定：
> - 移除 Qdrant 容器（代码层从未实现，零迁移成本）
> - 移除 Weaviate 容器（向量迁移到 PostgreSQL pgvector）
> - 向量检索统一到 PostgreSQL 18 + pgvector，利用 SQL JOIN 实现 knowledge_scope 权限过滤
> - 保留 Neo4j 用于 TKG 时序知识图谱
> - Redis 8 Vector Set 作为后续语义缓存的可选项
>
> **对象存储变更（2026-09-17）**：原规划使用 MinIO（S3 兼容）承载记忆系统 Frozen 层归档。经核查，`ColdStorageManager` 实际已改为经统一存储端口 `ObjectStoragePort`（由 `STORAGE_BACKEND` 分发到 local/cos/oss）落盘，**代码层从未接入 MinIO**：全仓无任何读取 `MINIO_ENDPOINT` 的调用，依赖清单亦无 minio/boto3 客户端。故移除 MinIO 容器、`MINIO_*` 环境变量与数据卷（零迁移成本）。冷存储归档统一走系统级存储后端，生产环境建议配置云对象存储（COS/OSS）以解除单机带宽瓶颈。

脑启发记忆系统引入 Neo4j（时序知识图谱）作为核心图存储。知识库系统和记忆系统的向量检索统一使用 PostgreSQL 18 + pgvector 扩展：

| 组件 | 知识库系统 | 记忆系统 | 说明 |
|---|---|---|---|
| 关系数据 | PostgreSQL 18 | PostgreSQL 18（共享） | 用户管理、App 配置共用；知识库元数据和记忆元数据各用各的表 |
| 向量检索 | PostgreSQL 18 + pgvector | PostgreSQL 18 + pgvector（共享） | 知识库向量存于 `segment.embedding` / `knowledge_segment.embedding`；记忆向量存于 `user_memory.embedding`。HNSW 索引，SQL JOIN 过滤 knowledge_scope |
| 图存储 | 无 | Neo4j 2026 | Neo4j 仅用于记忆系统 TKG，知识库系统不需要图存储 |
| 缓存 | Redis 8 | Redis 8（共享） | 知识库系统用 Redis 做通用缓存；记忆系统额外用 Redis 做 Digest/Profile/Skill 缓存 |
| 对象存储 | 无 | 复用系统级存储后端（local/cos/oss） | 记忆系统不引入独立对象存储；Frozen 层归档经 `ObjectStoragePort` 落到系统配置的后端 |
| 任务调度 | 无 | Celery + Redis Broker | Celery 仅用于记忆系统巩固引擎定时任务 |
| LLM | OpenAI 兼容 | 同左（共享） | 复用现有 LLM 调用基础设施 |
| 嵌入模型 | 现有 embedding | text-embedding-3-large (1024d) | 记忆向量使用独立 embedding 模型，与知识库向量隔离 |

**部署增量**：在现有 docker-compose 中新增 neo4j 服务。

### 16.14 实现路线图

| 阶段 | 交付物 | 验收标准 |
|---|---|---|
| P0: 基础设施 | docker-compose 新增 Neo4j + Celery；PostgreSQL 18 启用 pgvector 扩展 | 所有服务可连接、健康检查通过；pgvector 扩展可用 |
| P1: 写入路径 | SalienceScorer + LedgerWriter + API | 可接收事件并正确写入 TKG + Vector |
| P2: 读取路径 | Retriever + Digest + Funnel | 可准确召回，System 1 可用 |
| P2.5: 技能池 | SkillEmergence + Digest 集成 | 技能自动涌现 + 增量更新 |
| P3: 巩固引擎 | ConsolidationEngine + Celery | 非交互时段自动整理记忆 |
| P4: Policy 完善 | Router + Governor + 监控 | 完整策略控制 + 四层度量 |
| P5: 社区子图（已实现） | ConsolidationEngine 阶段 1b Community 归纳 + Digest/Retriever 集成 | Community 主题节点与 TOPIC_OF/MEMBER_OF 边落库，Digest 长期主题、System 2 主题级召回可用 |
| P5: Profile 画像落库（已实现） | ProfileGraphService（User/Trait/Preference）+ Digest 集成 | 显式陈述 Episode 提升为持久画像节点，PolicyRouter profile 视图数据源就绪 |
| P5 余项: 进阶优化 | Key 重建 + Latent Injection | 生产级性能和可靠性（后续迭代） |

### 16.15 与知识库系统的集成关系

记忆系统和知识库系统是两个独立系统，各自有独立的写入路径、存储介质和检索路径。它们在 ResultSynthesizer 处汇合，统一合成最终回答。

```
┌─────────────────────────────────────────────────────────────────────┐
│ 知识库系统（知识资产管理） — 详见 modules/02-knowledge-base.md          │
│                                                                     │
│  ┌──────────────┐  ┌──────────────┐                                │
│  │ 系统级知识库  │  │ 用户资料内容库 │                                │
│  │ (system)     │  │ (user_content)│                                │
│  └──────┬───────┘  └──────┬───────┘                                │
│         │                 │                                         │
│         │   RAG 管线       │                                         │
│         │   parse→split   │                                         │
│         │   →index        │                                         │
│         ▼                 ▼                                         │
│  ┌──────────────────────────────┐                                   │
│  │ PostgreSQL pgvector           │                                   │
│  │ (知识库向量, knowledge_scope   │                                   │
│  │  隔离, HNSW 索引)             │                                   │
│  └──────────────┬───────────────┘                                   │
│                 │                                                    │
│  ┌──────────────────────────────┐                                   │
│  │ layered_search 分层检索       │                                   │
│  └──────────────┬───────────────┘                                   │
└─────────────────┼────────────────────────────────────────────────────┘
                  │
                  ▼
┌─────────────────────────────────────────────────────────────────────┐
│ 记忆系统（Agent 认知记忆） — 详见 memory-system/                       │
│                                                                     │
│  对话事件                                                            │
│      │                                                              │
│      ▼                                                              │
│  ExplicitStatementDetector 显式检测                                  │
│      │                                                              │
│      ├── 非显式 → DIARY（日记，不参与常规召回）                        │
│      └── 显式 → SalienceScorer 六因子评分                             │
│              ├── score > 0.7 → FULL（要点 + 原文留档）                 │
│              └── score ≤ 0.7 → SUMMARY（要点）                        │
│      │                                                              │
│      ▼                                                              │
│  LedgerWriter（三通道）→ Neo4j TKG + PostgreSQL pgvector              │
│      │                                                              │
│      ├── 四级存储 + HebbianDecay 衰减                                 │
│      ├── ConsolidationEngine 定期整理（冲突检测/冗余合并/权重扫描）      │
│      └── DigestManager 预计算 Memory Digest（Redis 缓存）              │
│      │                                                              │
│      ▼                                                              │
│  ┌──────────────────────────────┐  ┌──────────────────────────────┐ │
│  │ MemoryRetriever 检索          │  │ 图可视化界面（用户事后管理）    │ │
│  │ System 1: Digest 快速路径     │  │ 三层交互：聚类→子图→详情      │ │
│  │ System 2: TKG+pgvector 深层  │  │ CRUD：软删除/彻底删除/编辑    │ │
│  └──────────────┬───────────────┘  └──────────────────────────────┘ │
└─────────────────┼────────────────────────────────────────────────────┘
                  │
                  ▼
┌─────────────────────────────────────────────────────────────────────┐
│              检索结果合并 + 上下文注入                                 │
│  知识库片段（带 knowledge_scope）+ 记忆片段（带 tier/scope）           │
└──────────────────────────┬──────────────────────────────────────────┘
                           │
                           ▼
┌─────────────────────────────────────────────────────────────────────┐
│  ResultSynthesizer — 详见 modules/03-orchestration-infra.md           │
│  SystemRulePriorityResolver 区分系统规则 vs 用户偏好                   │
│  + Memory Digest 注入用户画像和活跃技能                               │
└─────────────────────────────────────────────────────────────────────┘
```

**集成要点**：

1. **两个独立系统**：知识库系统管"文档资产"（RAG 管线 + PostgreSQL pgvector），记忆系统管"认知记忆"（TKG + pgvector）。各自有独立的写入路径、存储介质和检索路径。
2. **写入路径分离**：知识库文档通过 RAG 管线写入 `segment.embedding` / `knowledge_segment.embedding`（带 knowledge_scope）；记忆事件通过 SalienceScorer 评分后自动写入 Neo4j TKG + `user_memory.embedding`。两个写入路径完全独立。
3. **检索融合**：layered_search 分层检索知识库片段；MemoryRetriever 检索记忆片段。两类结果在 ResultSynthesizer 合成时统一处理，知识库片段按 knowledge_scope 分类，记忆片段按 tier/scope 分类。
4. **上下文注入**：System 1 路径下，Memory Digest 作为默认上下文注入（用户画像+活跃技能+近期事件+任务状态），仅在 Digest 不足以回答时触发 System 2 深层检索。Memory Digest 只替代 token_buffer_memory 的 relevant_facts 部分，recent_messages 和 distant_summary 仍由对话管理负责。
5. **巩固触发**：记忆自动写入后，巩固引擎在非交互时段自动整理（冲突检测、冗余合并、权重扫描）。不需要用户确认触发。
6. **用户事后管理**：用户通过图可视化界面查看自己的记忆图谱，可以软删除、彻底删除、编辑、降低权重。这是用户对记忆的控制权——不是事前逐条确认，而是事后全局管理。
7. **降级策略**：每个新依赖（Neo4j/Celery/Redis）挂掉时功能降级但不崩溃。极端情况下（全部不可用）对话功能正常，仅无记忆注入。详见 [02-storage-and-retrieval.md](./02-storage-and-retrieval.md) §降级策略。
8. **技能反哺**：巩固引擎涌现的技能通过 Digest 注入 Agent 上下文，成熟度高的技能可被管理员提升为预配置 Agent 模板。

### 16.18 公共 AI 资源配置与异步精准架构（v5.1 新增）

> **设计变更（2026-07-22）**：记忆系统的所有 LLM 调用必须通过 `LanguageModelService.get_feature_model(feature_key)` 取模型，禁止直连 `get_cheap_chat_model()`。完整的公共 AI 配置架构详见 [../modules/07-public-ai-config.md](../modules/07-public-ai-config.md)。

#### 16.18.1 异步精准架构原则

**核心原则**：整套链路（模型路由池 → Agent 子池 → 工具子池）给用户交付的是**精准正确的结果**，不是秒级智障回复。速度重要但分任务。

**任务分流**：主入口 LLM 是调度器，根据用户输入类型决定走哪条路径：

| 用户输入类型 | 主入口 LLM 决策 | 后续流程 |
|---|---|---|
| 寒暄/简单问答（"你好"、"你是谁"、"能帮我做什么"） | 直接回答 | **结束流程**，不走 Agent/工具池 |
| 复杂任务（"帮我用 Python 做一个飞行棋游戏"） | 分析需求 | 挑选 Agent 子池 → 派发任务 → Agent 在工具子池选工具执行 → 汇总结果 |

**记忆系统异步执行**：记忆系统的所有 AI 调用（写入、提炼、归档、巩固）都是**后台异步任务**，不影响用户交互响应延迟。这类任务追求**精准度而非速度**，应使用**语义理解强大的高推理模型**——推理模型具备思维链能力，对语义的深度理解远强于非推理 chat 模型，慢几十秒无所谓因为是后台任务。

```
用户消息处理
    │
    ├──→ 同步快通道：用户感知响应
    │        ├── 简单问答 → 直接回答，结束流程
    │        └── 复杂任务 → Agent 子池 + 工具子池执行 → 汇总返回
    │
    └──→ Celery 后台异步任务（无用户等待）
                ├── 显式记忆检测（高推理模型）
                ├── 显著性评分（高推理模型）
                ├── 实体抽取与冲突消解（高推理模型）
                └── 巩固引擎（凌晨 3 点批量，无延迟约束）
                │
                └── 探针式活性检测（每 60s）
                        ├── 模型仍在产出 token → 继续等待不干扰
                        └── 模型死机/卡死 → 终止写入链路，不写入任何东西
```

#### 16.18.2 模型选择：高推理模型 + 探针机制

**反面案例**（v5.0 错误）：记忆系统 LLM 调用使用**固定短超时**（2-5s）包装：
- 高推理模型还在思考阶段就被超时切断 → 降级为正则匹配/默认值 0.5/空列表
- **降级机制反而制造垃圾记忆污染大脑**
- 错误归因："推理模型延迟太高" → 实际上是"超时阈值切断思考"

**正确做法**（v5.1 修正）：
- 记忆系统使用**高推理模型**（语义理解强，具备思维链）
- **废除固定超时**，改为**探针式活性检测**：每 60s 探测一次，模型仍在产出 token 就继续等待不干扰，模型死机/卡死才终止
- **宁可不写，也不写垃圾**：探针检测到死机时终止写入链路，不写入任何东西，记录日志
- 文档不硬编码推荐任何具体模型版本，由 admin 在后台按 feature_key 绑定

#### 16.18.3 10 个 memory_* feature_key 清单

DB 实际预置（10 个，billable=true，model_type=chat；计费按触发场景归因：会话/记忆写入派生归用户，无用户上下文的夜间批处理只写平台成本事件）：

| feature_key | 功能 |
|---|---|
| `memory_explicit_detection` | 显式记忆信号检测 |
| `memory_salience_scoring` | 显著性六因子评分（仅显式内容；非显式直接进日记） |
| `memory_entity_extraction` | 实体、关系、事实抽取 |
| `memory_write_conflict_resolution` | 写入时冲突消解 |
| `memory_digest` | Digest LLM 精炼 |
| `memory_compression` | 漏斗压缩 LLM 压缩 |
| `memory_skill_emergence` | 技能模板抽取与更新 |
| `memory_consolidation` | 巩固引擎各阶段 |
| `memory_conflict_detection` | 巩固阶段 2 冲突检测 |

#### 16.18.4 探针式活性检测机制

**废除固定超时**，改为**双信号探针**（LLM 流式 token 活性 + Celery 任务状态）：

| 探测信号 | 检测方式 | 判定 |
|---|---|---|
| LLM token 活性 | 检测 LLM 流式响应是否仍在产出 token | 有新 token 产出 → 模型正常思考中 |
| Celery 任务状态 | 检测 Celery 任务是否仍在 RUNNING 状态 | RUNNING → 任务正常执行中 |

**探针流程**（每 60s 执行一次）：

```
记忆写入任务启动
    ↓
探针每 60s 检测一次
    ├── LLM 仍在产出 token + Celery 任务 RUNNING
    │   → 模型正常思考中，不干扰，继续等待
    │
    └── LLM 无 token 产出 / Celery 任务非 RUNNING
        → 判定为死机/卡死
        → 终止写入链路
        → 不写入任何东西
        → 记录日志（feature_key / 耗时 / 探针检测结果）
```

**核心原则**：**宁可不写，也不写垃圾**。探针检测的是模型活性，不是限制思考时长。高推理模型思考几十秒甚至几分钟是正常的，只要还在产出 token 就让它继续。

**已实现组件**：`LLMActivityProbe` 工具类（`api/internal/service/memory/llm_activity_probe.py`），已于 2026-07-23 落地。复用 `DegradationManager`（`degradation_manager.py`）的后台线程模式 + `_probe_embedding_dimension`（`admin_model_pool_service.py`）的探针模式。10 个记忆系统调用点全部接入：

| 调用点 | feature_key | 调用方式 |
|---|---|---|
| `explicit_detector._call_llm_structured` | `memory_explicit_detection` | `invoke_structured_with_probe` |
| `salience_scorer._call_llm_structured` | `memory_salience_scoring` | `invoke_structured_with_probe` |
| `entity_extractor._call_llm_structured_with_timeout` | `memory_entity_extraction` | `invoke_structured_with_probe` |
| `write_time_conflict_resolver._llm_judge` | `memory_write_conflict_resolution` | `invoke_structured_with_probe` |
| `consolidation_engine._extract_semantic` | `memory_consolidation` | `invoke_with_probe` |
| `digest_manager._render_digest` | `memory_digest` | `invoke_with_probe` |
| `conflict_detector._detect_pair` | `memory_conflict_detection` | `invoke_structured_with_probe` |
| `funnel_compressor._llm_compress` | `memory_compression` | `invoke_with_probe` |
| `entity_resolution._compute_llm_scores` | `memory_entity_resolution` | `invoke_structured_with_probe` |
| `skill_emergence._extract_template` / `_llm_update_judgment` | `memory_skill_emergence` | `invoke_with_probe` |

所有调用点捕获 `LLMActivityTimeoutError` 走降级路径（返回 None / 空列表 / 默认值，不写入垃圾）。

#### 16.18.5 前后端 memory_type 对齐（v5.1 修复）

**问题**：前端 `MemoryClusterView.vue` 硬编码 6 种 memory_type（profile / preference / relationship / event / project / secret），后端原查询用 `labels(n)[0]` 返回 Neo4j 标签（Episode / Entity / SemanticMemory），导致前端 6 个聚类卡片始终显示 0 节点。

**修复**（`memory_handler.py`）：
- `get_memory_graph`：改为 `MATCH (n:MemoryNode)` + `coalesce(n.memory_type, labels(n)[0])`
- `get_cluster_subgraph`：增加 `n.memory_type = $cluster_type` 属性匹配，兼容前端传值
- 边数据结构：从 `dict(r)` 改为显式构造 `{source, target, type, weight, edge_id}`

**节点写入约定**：所有 MemoryNode 必须设置 `memory_type` 属性（与前端 6 种类型对齐），Neo4j 标签作为辅助分类保留。

#### 16.18.6 billable 计费集成

记忆系统的 11 个 `memory_*` feature_key 全部 `billable=false`（系统基础设施，不扣用户配额）。`CreditService.consume_for_feature` 对这些 feature_key 直接返回 None，平台承担 LLM 调用成本。

用户付费能力（`billable=true`）8 个：`direct_answer` / `conversation_summary` / `assistant_agent_intro` / `rerank_fallback` / `prompt_optimization` / `code_assistant` / `schema_assistant` / `tag_assignment`。详见 [../modules/07-public-ai-config.md](../modules/07-public-ai-config.md) §24.3.6。

### 16.19 Hermes 优秀基因吸纳与演进路线（v5.2 新增）

> **背景**：调研 [Hermes Agent](https://github.com/NousResearch/hermes-agent)（Nous Research 出品，MIT 协议）后，选择性吸收其 5 个优秀设计基因。钰见我 记忆系统在检索能力（System 1/2 双路 + BM25+向量+图扩展）、冲突处理（SUPERSEDE/COMPLEMENT + 四时间戳双时间模型）、遗忘机制（赫布权重衰减 + 衰减豁免）、上下文压缩（FunnelCompressor 五层漏斗）上明显优于 Hermes；但 Hermes 在 Agent 自主性（Agent-Curated Memory + 周期性 Nudge）和 Skill 生命周期治理（即时触发 + Curator 剪枝 + bump_use 实时统计）上更成熟。本节记录吸纳的 5 个基因和 3 个已修复的断裂点。
>
> **详细设计**：[03-consolidation-skill-policy-api.md](./03-consolidation-skill-policy-api.md) §8.5-§8.7、[01-data-models-and-write-path.md](./01-data-models-and-write-path.md) §16.5.4-§16.5.5

#### 16.19.1 断裂点修复（已完成，P0）

v5.2 修复了 3 个设计与实现之间的断裂点：

| 断裂点 | 修复前状态 | 修复方式 | 验证 |
|---|---|---|---|
| ⚠️-1 SkillEmergence 未被调用 | `ConsolidationEngine` 五阶段均未调用 `scan_and_emerge`，仅测试中调用 | 新增 `ConsolidationPhase.SKILL` 枚举值，巩固引擎改为六阶段，Phase 5 委托 `SkillEmergence.scan_and_emerge` | ✅ 单元测试通过 |
| ⚠️-2 skills_emerged 取错字段 | `report.skills_emerged` 取的是 `semantics_created`（语义记忆数）而非技能涌现数 | 从 Phase 5（SKILL）返回值 `skills_emerged` 字段获取真实技能涌现数 | ✅ e2e 测试 `assert hasattr(report, "skills_emerged")` 通过 |
| ⚠️-3 无 Curator 周期剪枝触发器 | `SKILL_TRANSITIONS` 状态机有设计无触发，STALE→DEPRECATED 永不执行 | 新增 `SkillEmergence.curate_skills()` 方法 + Celery 任务 `run_skill_curation`（每周日凌晨 4:00） | ✅ 语法检查通过 |

**修改文件**：
- [api/internal/model/memory_models.py](../../../api/internal/model/memory_models.py) — `ConsolidationPhase` 新增 `SKILL` 枚举值
- [api/internal/service/memory/consolidation_engine.py](../../../api/internal/service/memory/consolidation_engine.py) — 五阶段→六阶段，新增 `_phase5_skill_emergence` + `_get_redis`
- [api/internal/service/memory/skill_emergence.py](../../../api/internal/service/memory/skill_emergence.py) — 新增 `curate_skills` + `_read_skill_stats` + `_clear_skill_stats`
- [api/internal/task/consolidation_tasks.py](../../../api/internal/task/consolidation_tasks.py) — 新增 `run_skill_curation` Celery 任务 + beat_schedule 注册

#### 16.19.2 待吸纳的 5 个 Hermes 基因

以下 5 个基因已设计完成，按优先级分批落地。详细设计见子文档。

| 基因 | 优先级 | 灵感来源 | 目标文档 | 状态 |
|---|---|---|---|---|
| 1. Skill 即时触发机制 | P0 | Hermes: "Autonomous skill creation after complex tasks" | [03-consolidation-skill-policy-api.md](./03-consolidation-skill-policy-api.md) §8.5 | 设计完成，待实施 |
| 2. Progressive Disclosure 分层加载 | P1 | 分层加载设计思想（⚠️ 来源未直接证实，标注为设计思想参考） | [03-consolidation-skill-policy-api.md](./03-consolidation-skill-policy-api.md) §8.6 | 设计完成，待实施 |
| 3. Curator 周期剪枝 + bump_use 实时统计 | P1 | Hermes: "Skills self-improve during use" | [03-consolidation-skill-policy-api.md](./03-consolidation-skill-policy-api.md) §8.7 | Curator 部分已实施（断裂点 ⚠️-3），bump_use 待实施 |
| 4. Agent-Curated Memory（Agent 自主记忆） | P2 | Hermes: "Agent-curated memory with periodic nudges" | [01-data-models-and-write-path.md](./01-data-models-and-write-path.md) §16.5.4 | 设计完成，待实施 |
| 5. 周期性 Nudge 机制 | P2 | Hermes: "Agent-curated memory with periodic nudges" | [01-data-models-and-write-path.md](./01-data-models-and-write-path.md) §16.5.5 | 设计完成，待实施 |

#### 16.19.3 基因吸纳的架构原则

1. **不替换，只增强**：钰见我 记忆系统的核心架构（三层抽象 + System 1/2 + 四级存储 + 赫布衰减）保持不变，Hermes 基因作为增强层叠加
2. **复用现有代码**：基因 1 复用 `SkillEmergence._extract_template()` / `_find_existing_skill()` / `_persist_skill()`；基因 3 复用 `_compute_maturity()` / `_transition_status()` / `SKILL_TRANSITIONS` 状态机
3. **双通道并存**：基因 4 的 Agent-Curated 写入与现有系统自动记录写入并存（系统自动记录作为兜底快路径，Agent-Curated 作为精准路径）
4. **渐进式落地**：按 P0→P1→P2 优先级分批实施，每个基因可独立落地，无强依赖

#### 16.19.4 依赖关系

```
断裂点修复（已完成）──→ 基因1（即时触发）──→ 基因3（Curator + bump_use）
                                              │
                                         基因2（分层加载，独立）

基因4（Agent-Curated）──→ 基因5（Nudge 触发）
```

#### 16.19.5 与 Hermes 的能力边界

钰见我 记忆系统**不吸纳**的 Hermes 特性：
- **SQLite + FTS5 存储后端**：钰见我 已有更强的 Neo4j TKG + pgvector 双存储
- **MEMORY.md / USER.md 文件格式**：钰见我 已有结构化的 Pydantic 数据模型
- **Honcho 辩证用户建模**：v5.1 已将其降级为可插拔后端之一，非默认路径
- **agentskills.io 开放标准**：与 钰见我 的多租户平台架构不匹配，暂不兼容

### 16.20 记忆读回闭环（对话时注入，v5.3 已接通）

> **状态**：已实现并接入首页助手对话链路（2026-09-05）；已扩展到应用对话链路
> （「我的应用」+ 应用调试，2026-09-12）；已补齐执行模式与外部入口的漏传
> （2026-09-13）。

此前 Digest / MemoryRetriever 仅通过 REST（`/memory/retrieve`、`/memory/digest`）触达，
未进入对话链路，导致记忆"只写不读"。v5.3 打通读回闭环：

- **接入点（首页助手）**：`AssistantAgentService.chat` 在构建三层上下文（recent_messages +
  distant_summary）后，调用 `recall_user_memory_for_chat` 检索用户长期记忆，
  结果作为 `user_memory_text` 注入 **全部四条执行路径**的 `<用户长期记忆>` 提示词区段：
  `single_agent` / `multi_agent`（含 parallel、sequential）/ `deep_thinking` /
  `direct_answer`。
- **执行模式覆盖（2026-09-13 补齐）**：此前 `direct_answer` 与 `multi_agent` 两个分支
  在调用执行器时**漏传** `user_memory_text`——召回结果虽已算出，却未进入提示词，
  表现为"同一用户在不同执行模式下记忆时有时无"。现已修复：
  - `_stream_direct_answer` 新增 `user_memory_text` 形参并透传给 `DirectAnswerExecutor`；
  - `_stream_multi_agent` 调用点补传 `user_memory_text`；
  - `DirectAnswerExecutor` 的两个入口（`stream` / coordinator 协议 `execute`）统一走
    `_system_prompt_with_memory()`，保证简单问答路径不再失忆。
- **接入点（应用对话，2026-09-12 扩展）**：`AppDebugService.debug_chat` 在取出短期
  history 后同样调用 `recall_user_memory_for_chat`，把 `user_memory` 与应用自身的
  工具插件 / MCP / 技能 / 工作流 / 知识库（即"应用上下文"）**并列**注入；两条执行
  路径（Orchestrator 执行器与 `stream_agent_events` 回退）均已生效。这样「我的应用」
  里的 agent = 用户长期记忆 + 该应用的工具与上下文。
- **接入点（应用调试·提示词对比）**：`AppDebugService.prompt_compare_chat` 同步接入，
  避免对比调试结果与真实对话因"是否带记忆"而产生系统性偏差。
- **接入点（WebApp，2026-09-13 扩展）**：`WebAppService.web_app_chat` 对**当前登录用户**
  注入其长期记忆，与首页助手/我的应用口径一致。
- **显式边界（不注入，非缺陷）**：OpenAPI 与微信入口的调用方是 `EndUser`（终端用户），
  与 app owner 的 `Account` 是两套主体。若注入 owner 的记忆将造成**跨主体隐私泄露**，
  因此这两条链路刻意不注入——属于设计边界，不是漏接。
- **共享实现**：召回策略集中在 `internal/service/memory/user_memory_recall.py`
  的 `recall_user_memory_for_chat`（`AssistantAgentService._retrieve_user_memory_for_chat`
  为其薄委托），所有对话入口复用同一套 System 1 / System 2 策略与 fail-open 语义。
- **检索路径**：System 1 优先读 Redis 缓存的 Memory Digest（快路径）；未命中或
  不足时走 System 2（MemoryRetriever：Neo4j BM25 + pgvector + 图扩展），命中内容
  拼接注入。
- **降级策略**：记忆引擎关闭（`memory_engine_enabled=false`）、Neo4j/pgvector/
  Redis 不可用均静默返回空结果——记忆读回是增强项，绝不阻塞或拖慢主回复流。
  召回预算按查询对记忆的依赖分档（2026-12-19 当前：开放式回忆 20s / 普通 18s / 外部资讯 14s / 深回忆 30s），
  **从召回启动时刻计算**，下游指挥官/工具装配耗时自动抵扣；超出预算时返回已就绪的
  Digest 画像（前提是摘要闸门判定与查询相关），不再整轮降级为空；
  超预算次数记录 `memory_recall_timeout_total`，供「记忆变多后是否长期降级」观测。
- **纯函数召回缓存（2026-12-19）**：查询理解（`recall_cache`，owner 作用域 7d TTL）、
  rerank 整批分数（owner+canonical 文档序列单 key，7d TTL）与既有
  `EmbeddingsService.embed_query_cached` 查询向量缓存（1h TTL）共同消除重复模型/向量/
  重排调用；同一批 24 题热路径 p50 1864→370ms、中位加速 6.82×。只缓存纯函数中间结果，
  不缓存最终记忆文本；Redis 异常 fail-open，删除/编辑仍真实检索（`_clear_user_cache`
  同时失效 Digest/词面索引/查询理解缓存）。
- **模板占位**：`agent_system_prompt_template` / `react_agent_system_prompt_template`
  原有 `<用户长期记忆>` 占位；`deep_thinking_system_prompt` 已补充该占位，
  `DeepThinkingAgent` 同步从 state 读取 `user_memory` 注入。

### 16.21 双库一致性：键值互补收敛（v5.3 落地）

> **状态**：已实现（2026-09-06）。Neo4j（TKG 键/结构权威）与 PostgreSQL pgvector
> （向量/内容投影）是**互补**关系而非冗余双写：每条可召回记忆 = 一个 Neo4j 节点
> + 一条 PG `user_memory` 投影行（`embedding_node_id == node_id`），同生同灭。

**收敛前的不一致根因（历史欠账，已清理）**：

| 缺陷 | 后果 | 处置 |
| --- | --- | --- |
| FULL/SUMMARY 路径 Neo4j 不可用时仍用随机 uuid 写 PG 投影 | A 类悬空投影（`embedding_node_id` 指向不存在图节点） | `--apply` 清理 9 条孤儿 |
| agent_curated 注释称"向量由后台任务异步补充"，但全库无此任务 | C 类纯 DB 孤儿行（有行无图节点无向量） | 同步落向量，注释已修正 |
| `_delete_pgvector_row` 只按 `UserMemory.id` 删，系统路径 id≠node_id | 图节点删除后 PG 行残留 | 改按 `embedding_node_id` 优先匹配 |
| WriteTimeConflictResolver 只标记图节点失效、不碰 PG | 被取代/废弃记忆仍被向量召回 | 失效时联动投影行置非 active |

**收敛后写入契约（第 1~3 步，代码与测试已落地）**：

1. **先图后 PG**：Episode/MemoryNode 图节点创建成功后才写 PG 投影行；
   图不可用/失败时不落投影（`vector_id=None` + `write_compensated=true`），
   绝不用随机 id 兜底。
2. **投影行幂等 upsert**：`LedgerWriter._upsert_vector` 先按
   `embedding_node_id` 查已有投影行——命中则复用其 id 并更新内容，
   未命中则新建（agent_curated 传 `forced_memory_id` 保证
   `user_memory.id == 图节点 node_id`）。
3. **同一投影行至多一条向量**：写当前维度分表前清理其它维度残留。
4. **agent_curated 同步落向量**：先建图节点（`:Episode:MemoryNode`）→
   生成 embedding → 走统一 `_upsert_vector` 单次提交。
5. **失效/删除联动**：MemoryGovernor 软删/硬删/编辑按
   `embedding_node_id` 优先匹配删除投影行（向量分表 CASCADE）；
   WriteTimeConflictResolver 的 supersede/deprecated 同步把投影行
   置为 `status='deprecated'`，向量召回（`WHERE um.status='active'`）
   不再命中已失效记忆。

**对账守护（第 4 步 + 自愈式重建）**：两个脚本配合，覆盖 A/B/C 三类不一致：

- `api/internal/migration/memory_reconcile.py`（dry-run 默认，`--apply` 清理）：
  识别 A 类（投影悬空）/ C 类（纯 DB 孤儿）孤儿并删除。
- `api/internal/migration/memory_self_heal.py`（dry-run 默认，`--repair` 重建，
  `--purge-ghosts` 清幽灵）：B 类**自愈**——扫描「active + 有 content +
  user_id 存在」的 Episode 节点，凡 PG 无投影行的，从图属性重建投影行 +
  用系统默认 embedding 模型重算向量。**幽灵用户**（图节点归属的 account 已从
  PG 删除）既无法建投影（外键）也无恢复意义，`--purge-ghosts` 直接
  `DETACH DELETE` 其记忆类图节点（Episode/Entity/SemanticMemory，均带
  `:MemoryNode`；`:Skill` 按全局 id MERGE 可能被共享，不做自动删除），
  并把清理统计写入 `audit_log`（action=`ghost_memory_cleanup`,
  resource_type=`memory`，admin_user_id=NULL 系统任务）——Admin 后台
  `audit_log:read` 可直接观测，不留人工处理项。

**自愈式对账的意义**：对账不再需要人工甄别"删还是补"——A/C 类自动清理，
B 类自动从图重建（图是键权威，投影行是派生物化视图，可随时推倒重建），
用户已消亡的记忆类节点自动清理并在审计留痕。

首次实测：清理 9 条 A/C 孤儿后，自愈重建 22 个 B 类节点（9 个 user_message
episode + 13 个 agent_curated），随后 `--purge-ghosts` 清理 6 个幽灵账号的
8 个图节点并写审计。收敛后 PG user_memory 198 行全部有 embedding_node_id
与向量，A/B/C 三类归零、幽灵归零。此后脚本可挂每日定时任务持续守护不变式。
