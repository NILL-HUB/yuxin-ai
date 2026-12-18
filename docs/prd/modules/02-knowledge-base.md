# 知识库双层设计

> 本文档为主架构文档的子模块，包含系统级知识库、用户资料内容库、检索优先级与隔离策略、现有能力评估和工具池关系的完整内容。
>
> **注意**：用户长期记忆库（原 11.3.1）已由第 16 章[脑启发记忆系统](../architecture-design.md#16-脑启发记忆系统v50-新增)完全接管，不在知识库系统范围内。本文档仅保留 11.3.1 的入口说明和与资料内容库的差异对比。
>
> **主文档**: [architecture-design.md](../architecture-design.md)
> **相关模块**: [01-agent-tool-pool.md](./01-agent-tool-pool.md) | [记忆系统子文档](../memory-system/01-data-models-and-write-path.md)

---

## 11. 知识库双层设计

知识库需要区分系统级知识库和用户个人知识库。两者都可以进入检索工具体系，但定位、权限、数据来源和使用方式不同。

### 11.1 系统级知识库

管理员端的知识库应改名和定位为系统级知识库。它存放的是底层知识、系统性知识、通用操作经验和 Agent 执行规范，用于优化 Agent 的操作体验和执行质量。

系统级知识库内容包括：

- 平台使用说明。
- Agent 操作规范。
- 工具调用说明。
- 通用行业知识。
- 通用办公模板。
- 通用代码规范。
- 常见错误处理经验。
- 系统推荐工作流。
- 管理员沉淀的最佳实践。

系统级知识库的特点：

| 维度 | 策略 |
| --- | --- |
| 维护者 | 管理员 |
| 作用对象 | Agent、Orchestrator、工具选择、结果汇总 |
| 可见性 | 普通用户不直接管理，必要时可引用公开内容 |
| 用途 | 提升系统基础能力，让 Agent 更会用工具、更懂平台规则 |
| 权限 | 平台级或租户级权限控制 |

系统级知识库不应记录某个用户的私人偏好，也不应混入用户个人资料。

### 11.2 管理员身份与知识库归属边界

**管理员与用户端账号已彻底解耦（迁移 `e0a1b2c3d4e5` 起）**：`admin_user.account_id` 恒为 `NULL`，管理员账号**不绑定**普通 `Account`，管理员登录后只有管理员身份，**没有用户端身份**；管理员 JWT（`realm=admin`）访问用户端接口一律 403（见 `docs/rbac.md` §8）。因此**不存在**「管理员既是管理员又是某个用户」的双身份情形。

归属判定只取决于**操作上下文 + 知识库作用域**，且两者一一对应：

```text
用户端上下文（Account 身份）  -> owner_account_id=<用户 id>，owner_admin_user_id=NULL -> user_memory / user_content
管理端上下文（AdminUser 身份） -> owner_account_id=NULL，owner_admin_user_id=<管理员 id> -> system / tenant / project
```

`KnowledgeBase` 的归属字段是**互斥**的：`create_user_base` / `create_user_memory_base` 强制 `owner_account_id=account.id` + `owner_admin_user_id=None`；`create_system_base` 强制 `owner_account_id=None` + `owner_admin_user_id=admin_user.id`，且非管理员调用直接 `ForbiddenException("普通用户不能创建系统级知识库")`。

判定矩阵：

| 操作人 | 操作入口 | 操作上下文 | knowledge_scope | 归属 |
| --- | --- | --- | --- | --- |
| 普通用户 | /home 或用户知识库页面 | user | user_memory | 用户长期记忆库 |
| 普通用户 | /home 或用户知识库页面 | user | user_content | 用户资料内容库 |
| 管理员 | 配置中心 / 系统知识库管理 | admin | system | 系统级知识库 |
| 管理员 | 配置中心 / 租户知识库管理 | admin | tenant | 租户级知识库 |
| 管理员 | 配置中心 / 项目知识库管理 | admin | project | 项目级知识库 |

因此需要在知识库数据模型中增加或明确以下字段：

| 字段 | 说明 |
| --- | --- |
| owner_account_id | 资源实际归属的用户账号（管理员创建的管理级知识库为 NULL） |
| owner_admin_user_id | 由管理员在管理上下文创建时记录管理员身份（用户个人知识库为 NULL） |
| operation_context | user / admin / system_job，表示创建或修改时的操作上下文 |
| knowledge_scope | system / tenant / project / user_memory / user_content |
| visibility_scope | private / team / tenant / public / internal |
| target_tenant_id | 租户级知识库归属 |
| target_project_id | 项目级知识库归属 |
| created_from | manual_upload / conversation_memory / admin_config / workflow_import / external_sync |

边界规则：

1. 管理员要拥有自己的用户长期记忆库 / 用户资料内容库，必须**走用户端注册一个用户账号**（管理员账号本身没有个人知识库）。
2. 管理员在配置中心创建知识库时，只有显式选择 `system`、`tenant` 或 `project` 作用域时，才进入对应管理级知识库。
3. 系统级知识库必须要求管理员权限，并记录 `owner_admin_user_id`、操作日志和发布状态。
4. 系统级知识库的内容可以被普通用户任务检索引用，但普通用户不能直接写入或管理。
5. 用户个人知识库只服务该用户本人——管理员身份不会让任何用户知识库自动变成系统知识（两个 realm 不互通）。

### 11.3 用户个人知识库

用户应该拥有自己的个人知识库，但需要进一步拆成两类：

1. **用户长期记忆库**：基于用户提问、回答反馈、反复表达的偏好和习惯形成的长期记忆。
2. **用户资料内容库**：用户主动上传的文档、图片、视频、音频等资料内容，用于任务检索和上下文增强。

这两类都属于用户个人知识体系，但数据来源、存储结构、确认方式和调用方式不同。

#### 11.3.1 用户长期记忆库

长期记忆库用于沉淀用户偏好、习惯、常用表达、工作方式和个性化规则，让系统越用越懂用户。

长期记忆来源包括：

- 用户反复表达的回答风格偏好。
- 用户明确纠正过的术语、格式和口径。
- 用户经常使用的项目背景和业务上下文。
- 用户在对话中明确说"以后都这样""记住这个偏好"的内容。
- Agent 从用户提问和反馈中识别出的稳定习惯。

> **记忆系统独立运行**：长期记忆库由第 16 章[脑启发记忆系统](../architecture-design.md#16-脑启发记忆系统v50-新增)完全接管。记忆的写入、存储、检索、巩固和用户管理全部由记忆系统负责，不在知识库系统范围内。知识库系统只负责"用户资料内容库"（11.3.2）。
>
> **设计变更**：旧设计的"候选→置信度累计→用户逐条确认→保存"流程已被**自动写入 + 图可视化事后管理**替代。SalienceScorer 评分后自动写入 Neo4j TKG + PostgreSQL pgvector，用户通过图可视化界面随时 CRUD 自己的记忆。系统处于二开阶段，旧代码已删除，不做向后兼容。
>
> 记忆系统的完整设计详见：
> - [memory-system/01-data-models-and-write-path.md](../memory-system/01-data-models-and-write-path.md) — 写入路径（SalienceScorer 评分 + 自动写入）
> - [memory-system/02-storage-and-retrieval.md](../memory-system/02-storage-and-retrieval.md) — 存储检索 + 图可视化 + 降级策略
> - [memory-system/03-consolidation-skill-policy-api.md](../memory-system/03-consolidation-skill-policy-api.md) — 巩固引擎 + API + Policy

长期记忆支持用户通过图可视化界面管理：

- 查看记忆图谱（聚类视图 → 子图视图 → 节点详情）。
- 编辑记忆内容（创建新节点 + 旧节点失效）。
- 软删除记忆（is_active=false，可恢复）。
- 彻底删除记忆（不可恢复）。
- 降低记忆权重（手动触发 HebbianDecay）。
- 按类型、时间范围、关键词筛选。

#### 11.3.2 用户资料内容库

用户资料内容库用于存储用户主动上传、授权接入或从外部数据源同步的资料内容。它更接近现有 Dataset / Document / Segment 知识库能力。

资料内容包括：

- 文档：md、doc、docx、txt、pdf、csv、xlsx、xls、html 等。
- 外部数据源：飞书、Notion、本地文件夹、GitHub 等（同步导入的资料）。
- 其他结构化或半结构化业务资料。
- 图片：jpg、jpeg、png、webp、gif、svg 等，L1 视觉理解与 OCR 坐标（RapidOCR bbox）已落地，源图片可直接入视觉向量做以图搜图。
- 视频：产品演示、会议录像、课程视频等，L1（音轨 ASR + 批次化时间线叙述 + 段落代表帧留存 + 场景切分 + 说话人分离）与 L2（区间窗口密抽 + 逐帧视觉详述）均已落地。
- 音频：会议录音、访谈、播客、语音备忘等，L1 ASR 转写 + 本地声学说话人分离已落地；章节切分等更强增强未实现。

资料内容库需要支持：

| 能力 | 说明 |
| --- | --- |
| 上传 | 用户主动上传文件 |
| 外部数据源连接 | 用户授权连接飞书、Notion、本地文件夹、GitHub 等外部数据源 |
| 同步 | 支持手动同步与 Celery 定时自动同步（每 6 小时扫描已授权数据源） |
| 解析 | 文本与结构化资料走 parsing→splitting→indexing；图片/音频/视频走 L1 多模态解析直达入库（见 §11.8），视频可再按需触发 L2 区间窗口密抽（见 §11.11） |
| 分段 | 将长内容切分为可检索片段 |
| 索引 | 建立向量、全文和关键词索引 |
| 检索 | 按任务动态召回相关资料 |
| 权限 | 用户级、项目级、团队级隔离 |
| 管理 | 用户可删除、禁用、重命名、重新索引 |

#### 11.3.3 两类个人知识库的差异

| 维度 | 用户长期记忆库 | 用户资料内容库 |
| --- | --- | --- |
| 管理系统 | 记忆系统（第 16 章） | 知识库系统（本章） |
| 来源 | 对话中自动提取 | 用户上传或连接的数据源 |
| 内容 | 偏好、习惯、口径、长期规则 | 文档、图片、视频、音频、业务资料 |
| 写入方式 | SalienceScorer 评分后自动写入 | 用户主动上传或授权同步 |
| 存储介质 | Neo4j TKG + PostgreSQL pgvector | PostgreSQL pgvector |
| 检索方式 | MemoryRetriever（图遍历 + 向量混合） | layered_search（分层作用域检索） |
| 调用方式 | 优先影响回答风格、默认偏好和任务策略 | 作为任务资料被检索引用 |
| 风险 | 错误记忆、过度个性化、隐私偏好泄露 | 私有文件泄露、跨用户检索、解析失败 |
| 管理方式 | 图可视化界面 CRUD（软删除/彻底删除/编辑/降权） | 知识库管理页面 CRUD（文件/文档/片段/索引） |
| 生命周期 | HebbianDecay 自动衰减 + ConsolidationEngine 定期整理 | 手动删除 / 禁用 |

用户个人知识库的整体特点：

| 维度 | 策略 |
| --- | --- |
| 维护者 | 用户本人，管理员可按合规策略管理存储和配额 |
| 作用对象 | 主入口回答、个性化 Agent、用户任务上下文 |
| 可见性 | 默认仅用户本人和授权范围可见 |
| 用途 | 个性化、长期偏好、私有业务上下文、资料检索 |
| 权限 | 用户级、团队级、项目级权限控制 |

### 11.4 检索优先级与隔离策略

执行任务时，知识检索应按作用域分层：

```text
任务上下文
  -> 用户个人知识库
  -> 用户团队 / 项目知识库
  -> 租户级知识库
  -> 系统级知识库
  -> 公共知识源
```

检索策略：

1. 用户个性化问题优先检索用户个人知识库。
2. 工具使用、Agent 操作、平台规则优先检索系统级知识库。
3. 两类知识库可以同时参与，但必须在结果中保留来源作用域。
4. 用户个人知识库不得污染系统级知识库。
5. 系统级知识库不得泄露管理员内部敏感信息给普通用户。
6. ResultSynthesizer 需要区分“系统规则”和“用户偏好”，冲突时系统规则优先，表达风格可尊重用户偏好。

> **与脑启发记忆系统的融合**：第 16 章定义的 System 1/System 2 双系统架构为分层检索提供了上层路由能力。System 1（快速路径）通过 Memory Digest 直接注入用户画像和活跃技能，无需触发完整分层检索；System 2（慢速路径）在分层检索基础上增加 TKG 图扩展激活（SpreadActivation）和五层漏斗压缩（FunnelCompressor），提升深层记忆召回精度。当前 layered_search 按 knowledge_scope 分 5 层独立检索的架构保持不变，System 2 的图检索和漏斗压缩作为每层内部的检索算法增强。

### 11.5 现有知识库能力评估

当前系统已经有一套 Dataset / Document / Segment 体系，适合演进为“用户资料内容库”的基础，但还不能完整满足“用户长期记忆库”和多媒体资料库需求。

已具备能力：

| 能力 | 现有实现 |
| --- | --- |
| 知识库管理 | `KnowledgeBase` 模型、创建、更新、删除、分页、搜索（原 `Dataset` 命名已弃用，迁移 `x1a2b3c4d5e6`） |
| 文档管理 | `KnowledgeDocument` 模型、上传后创建文档、启用 / 禁用、删除、重命名 |
| 片段管理 | `KnowledgeSegment` 模型、片段增删改查、启用 / 禁用、命中次数 |
| 文件上传 | 通过 `UploadFile` 关联文档 |
| 文档处理 | 支持 automatic / custom 处理规则、分段规则、chunk_size、chunk_overlap |
| 索引状态 | waiting、parsing、splitting、indexing、completed、error |
| 检索策略 | semantic、full_text、hybrid |
| 检索工具 | 运行时名为 `search_knowledge_base`（`KNOWLEDGE_RETRIEVAL_TOOL_NAME`），可被 Agent / Workflow 调用；支持 `knowledge_base_id`（UUID 或名称）/ `partition_id` / `media_types` / `tags` / `score_threshold` / `document_id` / `time_start` / `time_end` / `image_url` / `k` / `retrieval_strategy` 可选过滤入参，返回结构化 JSON 命中（KB-P3 + 2026-12-15 精确检索增强，见 §11.9.3 / §11.20）；配套 `list_knowledge_bases` 列出可用库与分区；`dataset_retrieval` / `recall_dataset` 作为历史别名保留在别名映射中 |
| 召回测试 | `/space/knowledge-bases/<uuid>/hit` 支持召回测试；admin 侧 `/admin/system-knowledge/<uuid>/hit-test` |
| App 绑定 | `AppConfig.knowledge_base_ids`（JSONB）支持应用绑定知识库 |
| Workflow 绑定 | `dataset_retrieval` workflow node 支持工作流检索知识库 |

**代码审计修正（v5.0，2026-09）**：

RAG 检索管线**已完整落地**，不再只是基础 CRUD：

- 索引链路：`KnowledgeIndexingService`（`api/internal/service/knowledge_indexing_service.py`）实现 `_parsing` → `_splitting` → `_indexing` → `_completed` 全流程，逐阶段更新 `Document`/`Segment` 状态。
- 向量检索：`knowledge_vector_service.py` 负责向量化与相似度召回。
- Rerank：`retrieval_service.py` 在召回后执行重排，provider rerank 不可用时走 LLM 兜底（`rerank_fallback`）。
- App 绑定：早期文档提到的 `AppDatasetJoin` 关联表**不存在**，App 与知识库的绑定已改为 `AppConfig.knowledge_base_ids` 列。
- **绑定授权规则（读写同源，2026-10-12 修复）**：`AppConfigService.knowledge_base_binding_denial` 是唯一判定——`system` 库 `enabled=True` 即可绑；`user_content` / `user_memory` 库要求 `owner_account_id == 应用归属账号`；`tenant` / `project` 库未开放给 App，一律拒绝。历史缺陷：**写路径只校验存在性与 enabled、读路径按归属剔除并回写草稿**，跨账号绑定「保存成功」后被读时静默抹掉（POST 成功、GET 空列表、无任何提示）；现写路径用同一判定显式报错（`以下知识库无法绑定：<名称>（该知识库属于其他账号，不能跨账号引用）`）。

现有 TokenBufferMemory 仅是会话短期上下文裁剪（trim_messages strategy="last" max_tokens=2000），不是跨会话长期记忆。长期记忆已由第 16 章脑启发记忆系统完全接管，旧记忆系统代码（long_term_memory_service.py 的 MemoryCandidateExtractor / MemoryConfidenceTracker / UserMemoryConfirmationService）已删除。

当前支持较好的资料类型：

| 类型 | 当前情况 |
| --- | --- |
| 文档 | 已支持 md、doc、docx、txt、pdf、csv、xlsx、xls、html 等 |
| 图片 | 上传层允许 jpg、jpeg、png、webp、gif、svg；L1 视觉理解 + OCR 入库已落地（KB-P2A）；OCR 区块坐标（bbox/归一化框/多边形，RapidOCR 本地引擎）已落地并透出到片段与详情（2026-12-16）；源图片直接入视觉向量支持以图搜图 |
| 视频 | L1 音轨 ASR 转写 + 批次化时间线叙述（锚点段落视觉描述）、段落代表帧留存为 UploadFile（KB-P2A + KB-P3 + KB-P4.5）；关键帧视觉向量索引与 L2 区间窗口密抽（逐帧视觉详述）已落地（KB-P3，见 §11.10 / §11.11）；ffmpeg 场景切点检测 + 场景镜头规划已落地（2026-12-16，见 §11.22） |
| 音频 | L1 ASR 全文转写入库已落地（KB-P2A）；本地声学特征余弦聚类说话人分离已落地（`speaker` / `speaker_index`，2026-12-16）；章节切分等更强增强未实现 |

明确缺口（KB-P1 数据基座落地后已消解项标注 ✅）：

1. 现有 `KnowledgeBase` 已演进为"用户资料内容库 + 板块"的载体，分层作用域、板块类型与分区体系均已落地（多模态 L1 解析入库见 §11.8，检索取料过滤能力见 §11.9）。
2. 现有 `TokenBufferMemory` 只是会话短期上下文裁剪，不是跨会话长期记忆。长期记忆由第 16 章记忆系统负责。
3. ✅ 已消解：`KnowledgeBase.knowledge_scope` 已落地，可区分系统级知识库、用户资料内容库、团队/租户/项目知识库。
4. ✅ 已消解：归属判断已引入 `owner_account_id` + `owner_admin_user_id`，可区分"管理员自己的个人知识库"和"管理员维护的系统级知识库"。
5. ✅ 已消解：`operation_context`、`owner_admin_user_id`、`visibility_scope` 字段已落地，可表达管理上下文和发布范围。
6. 长期记忆管理已由第 16 章记忆系统接管（图可视化 CRUD），知识库系统不再负责记忆管理。
7. 资料库的**多媒体 L1 基础解析（图片视觉摘要 + OCR、音频 ASR、视频音轨 ASR + 批次化时间线叙述 + 段落代表帧留存）已接入索引链路**（KB-P2A + KB-P3 + KB-P4.5，见 §11.8）；**关键帧视觉向量索引与 L2 按需解析（视频区间窗口密抽 + 逐帧视觉详述）已在 KB-P3 落地**（见 §11.10 / §11.11）；图片 OCR 坐标、视频场景切分、音频说话人分离与源图片视觉向量均已落地（2026-12-16，见 §11.22）。
8. 外部数据源连接与同步**已实现**：`ExternalDataSource` 模型 + lark/notion/github 连接器（真实 API）+ 本地文件夹连接器；凭证经 Fernet 加密存储、API 返回脱敏；支持手动同步与 Celery 定时自动同步；删除数据源时级联清理同步产物（文档/分段/向量/上传文件）；**同步产物已纳入存储配额校验（KB-P5-C，见 §11.17）**。
9. ✅ 已消解：分层检索（`layered_search` 按 `knowledge_scope` 分层）已落地，不再只按 account_id 做基础隔离。
10. 现有 App 绑定知识库是预绑定模式，后续需要接入动态知识检索工具子池（KB-P3 范围）。

由于当前系统没有必须保留的旧数据，数据库模型可以按目标架构直接重构，不需要为了兼容历史数据做复杂迁移策略。实施时可以优先保证新模型清晰，而不是维持旧字段语义。

建议演进方式：

```text
KnowledgeBase / KnowledgeDocument / KnowledgeSegment（原 Dataset / Document / Segment 命名）
  -> 已重构为带 knowledge_scope、owner_scope、visibility_scope 的知识库模型
  -> 已落地 operation_context 与 owner_admin_user_id
  -> 承载系统级知识库 + 用户资料内容库
  -> 新增系统级知识库管理入口和发布状态
  -> 再统一接入 knowledge tool pool
  -> 外部数据源连接/同步已落地（凭证加密 + 定时自动同步 + 级联清理）
  -> 注：长期记忆已由第 16 章记忆系统接管，不在知识库系统改造范围内
```

数据模型策略：

| 模型方向 | 策略 |
| --- | --- |
| KnowledgeBase（原 Dataset） | ✅ 已完成——直接重命名为 `KnowledgeBase`，未保留旧数据兼容逻辑 |
| KnowledgeDocument / KnowledgeSegment | 已按资料内容库重新设计字段，第一阶段优先文本和结构化资料，多媒体解析字段预留但能力后置 |
| UserMemory | 新增独立模型，不复用知识库模型承载长期习惯 |
| ExternalDataSource | 新增外部数据源连接模型，记录来源类型、授权状态、同步状态和作用域 |
| KnowledgeScope | 作为核心枚举字段设计，不作为后补字段 |
| Owner / Visibility | 初始模型就纳入 owner_account_id、owner_admin_user_id、visibility_scope |
| 迁移脚本 | 只需要建新表或重建表，不需要历史数据迁移和兼容转换 |

### 11.6 与工具池的关系

知识库不是单纯的文档页面，而应作为知识检索工具子池进入 ToolPool：

```text
knowledge tool pool
  -> system_knowledge_retriever
  -> user_memory_retriever
  -> user_content_retriever
  -> tenant_knowledge_retriever
  -> project_knowledge_retriever
```

Agent 不直接访问全部知识库，而是通过 ToolPolicyFilter 获取本次任务允许访问的知识检索工具子集。

### 11.7 知识库板块与分区体系（KB-P1 已落地）

KB-KB-KB-P1 数据基座已落地，知识库从"扁平文本库"升级为**全媒体素材中心**的组织结构：板块类型（`base_type`）决定板块可容纳的媒体、分区（`KnowledgePartition`）提供两级归类、标签（复用 `Tag`）提供多重属性，容量由存储配额统一管控。设计源头见 [knowledge-base-product-form-design.md](../knowledge-base-product-form-design.md) §二。

#### 11.7.1 板块类型 base_type（硬约束）

`knowledge_base.base_type` 决定该板块允许上传的媒体类型，**由服务端强制校验**（类型不符直接拒绝，不依赖前端提示）。枚举定义在 `internal/entity/knowledge_entity.py::KnowledgeBaseType`：

| base_type | 允许的媒体类型 | 拒绝行为 | 默认 |
| --- | --- | --- | --- |
| `document` | 文档类（md/doc/docx/ppt/pptx/pdf/txt/csv/xls/xlsx/html 等） | 图片/音视频 → 服务端拒绝 | |
| `image` | 图片类（jpg/jpeg/png/webp/gif/svg） | 文档/音视频 → 服务端拒绝 | |
| `video` | 视频类（mp4/mov/avi/mkv/webm） | 文档/图片/音频 → 服务端拒绝 | |
| `audio` | 音频类（mp3/wav/m4a/aac/flac） | 文档/图片/视频 → 服务端拒绝 | |
| `mixed` | 不限 | 兼容存量库 | ✅ |

类型到扩展名的映射与两个工具函数 `allowed_extensions_for_base_type()` / `media_type_for_extension()` 位于 `internal/entity/upload_file_entity.py`。`KnowledgeBaseService.create_user_content_base()` 对 `base_type` / `partition_mode` 做取值校验，非法值抛 `ValidateErrorException`。存量 `KnowledgeBase` 默认迁移为 `mixed`（见 §11.7.7 迁移）。

> **2026-10-06 修复记录（解析链路）**：
> - **PPT/PPTX 补入白名单**：解析器（`file_extractor.py` 的 `UnstructuredPowerPointLoader`）本就支持，但上传白名单漏列 `ppt/pptx`，导致 PPT 一律被服务端拒绝——已补齐。
> - **PDF 改走轻量 pypdf 抽取**（`PyPDFLoader`，`file_extractor.py`）。原 `UnstructuredPDFLoader` 方案的硬伤：unstructured 0.17.2 的 `partition/pdf.py` **模块级**强依赖 `unstructured-inference`（torch/onnx/CUDA 全家桶，实测 site-packages 膨胀至 7.4GB 且仍缺 libGL 系统库），单机 4C4G 部署不可接受；知识库检索所需的正文抽取用 pypdf 即可满足（实测解析 completed）。
> - **召回测试 API**（`POST /space/knowledge-bases/<id>/hit`）参数契约修复：路由层此前构造 `top_k`，而 `hit_test` 读 `k` / `retrieval_strategy`，调用必然 500——已对齐 `HitReq` 契约（`query` / `retrieval_strategy` / `k`）。

**用户端创建入口**：`POST /space/knowledge-bases` 接受可选 `base_type` / `partition_mode`（未传分别默认 `mixed` / `none`）。用户端知识库列表页（`ui/src/user/views/space/datasets/ListView.vue`）的新建弹窗提供两个选择器，用户可显式选择板块类型与分区模式；编辑已有库时板块类型选择器置灰（后端语义上不允许中途变更板块类型，避免改变该库允许上传的扩展名），且更新接口不提交这两个字段。

#### 11.7.2 分区模式 partition_mode

`knowledge_base.partition_mode` 定义分区的产生方式，枚举 `PartitionMode`：

| 模式 | 行为 |
| --- | --- |
| `none` | 不分分区，素材平铺（默认） |
| `date_month` | 上传自动归入 `2026-09`，系统按需自动建分区 |
| `date_day` | 上传自动归入 `2026-09-12` |
| `custom` | 用户/小钰手动建命名分区（如「春季新品」） |

#### 11.7.3 KnowledgePartition 两级树

新增 `knowledge_partition` 表承载分区，`parent_id` 自引用形成两级树（父级 `parent_id` 为空表示顶层分区）：

| 字段 | 说明 |
| --- | --- |
| `knowledge_base_id` | 所属板块，级联删除（`ondelete=CASCADE`） |
| `name` | 分区显示名 |
| `partition_key` | 分区业务键，日期模式为 `2026-09`/`2026-09-12`，自定义模式为 slug；同库唯一（`uq_knowledge_partition_base_key`） |
| `parent_id` | 父分区，为空即顶层 |
| `sort_order` | 同级排序 |
| `enabled` | 是否启用 |
| `visibility_scope` | 权限字段预留，默认继承板块可见性（首版分区级权限不做） |

**层级由服务层强制**：`KnowledgePartitionService.create_partition()` 校验父分区存在（否则抛 `FailException`）且父分区自身必须是顶层，第三级创建直接抛 `ValidateErrorException`（`MAX_PARTITION_DEPTH = 1`），避免深树带来的 UI 混乱与 Agent 导航复杂化。`parent_id` 结构天然支持未来放开更深层级，不需改表。

**用户端分区入口**（`api/app/http/knowledge_mcp_routes.py`）：

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/space/knowledge-bases/<uuid>/partitions` | 列出该板块全部分区（按 `sort_order`、`created_at` 排序），前端据此渲染两级树 |
| POST | `/space/knowledge-bases/<uuid>/partitions` | 创建分区；`name` 必填，`partition_key` 未传时由 `name` 派生，`parent_id` 可选（非空即建为二级） |
| POST | `/space/knowledge-bases/<uuid>/partitions/<uuid>/delete` | 删除分区；**仅空分区可删**——有子分区或仍挂着素材时抛错，避免孤儿分区与素材失去归属 |

三条路由均先调用 `KnowledgeBaseService.get_accessible_base` 校验板块归属，避免越权读取/改动他人分区结构。

`KnowledgePartitionService.delete_partition(knowledge_base_id, partition_id)` 的校验顺序：先查子分区 → 再查该分区下是否仍有 `KnowledgeDocument` → 最后按 `(id, knowledge_base_id)` 定位并删除。

分区权限首版不做——分区是组织手段而非权限边界，权限仍在板块层。

#### 11.7.3.1 对话内建库工具 `create_knowledge_base`

小钰可在对话里直接为用户建板块，工具位于 `api/internal/core/tools/builtin_tools/providers/knowledge_base_tools/`（provider 登记在 `providers.yaml`，`category=tool`）：

- 参数：`name`（必填）、`base_type`、`partition_mode`、`description`。
- 工具内部对 `base_type` / `partition_mode` 做白名单校验（非法值返回可读错误而非抛异常），再调用 `KnowledgeBaseService.create_user_content_base(operation_context="user", ...)`。
- **account 传递**：builtin 工具无全局 `g.account`，沿用 `computer_control` / `host_os` 的范式——运行时挂载点（`assistant_agent_service.py` 的 `_build_assistant_runtime_tools`）用 `kb_tool_factory(account_id=str(account_id))` 注入；工具内再用 `AccountService.get_account()` 换成真实 `Account` 实例（服务层依赖 `account.id`）。
- 只能为**当前登录用户**创建其私有板块，不能代他人建库。

#### 11.7.4 标签关联（复用既有 Tag）

复用 `Tag` 模型，对齐既有 `AppTag` / `WorkflowTag` 模式新增两张关联表。手动打标已接通（账号自定义标签 + 板块级/素材级打标）；**自动打标已落地为「建议→确认」模式**（2026-12-16）：`POST /space/knowledge-bases/<kb>/documents/<doc>/tags/suggest` 复用 `tag_assignment` 公共 AI feature 与 `knowledge_auto_tag_prompt`，从账号已有标签中给出最多 3 个建议，`apply=true` 时一键写入，不在后台静默自动打标。

| 模型 | 表 | 关联 | 唯一约束 | 用途 |
| --- | --- | --- | --- | --- |
| `KnowledgeBaseTag` | `knowledge_base_tag` | 板块 ↔ `Tag` | `(knowledge_base_id, tag_id)` | 跨板块索引导航 |
| `KnowledgeDocumentTag` | `knowledge_document_tag` | 素材 ↔ `Tag` | `(knowledge_document_id, tag_id)` | 素材属性过滤 |

两表均含 `account_id`，标签或板块/素材删除时关联级联清理。

**分区与标签的分工**：分区是互斥层级归类（一个素材只能在一个分区），标签是可交叉叠加的属性（一个素材可有多个标签）。

**服务层 `KnowledgeTagService`**（`internal/service/knowledge_tag_service.py`）：

| 方法 | 职责 |
| --- | --- |
| `get_owned_active_tag(account_id, tag_id)` | 取当前账号名下的启用标签；不存在或不属于该账号返回 `None`（路由打标前校验，防跨账号挂标签） |
| `list_account_tags(account_id)` / `create_account_tag(account_id, name)` | 列出 / 创建当前账号自定义标签（同名幂等、名称非空且 ≤50 字符） |
| `attach_base_tag(account_id, knowledge_base_id, tag_id)` | 为板块打标签（幂等：已存在关联直接返回原记录） |
| `detach_base_tag(knowledge_base_id, tag_id)` / `list_base_tags(knowledge_base_id)` | 移除 / 列出板块标签 |
| `attach_document_tag(account_id, knowledge_document_id, tag_id, verify_document=False)` | 为素材打标签（幂等）；`verify_document=True` 时先校验素材存在，不存在抛 `FailException` |
| `detach_document_tag(knowledge_document_id, tag_id)` | 移除素材标签，返回是否确有移除（不存在返回 `False` 而非抛错） |
| `list_document_tags(knowledge_document_id)` | 列出素材全部标签（返回 `Tag` 列表） |
| `resolve_tag_ids_by_names(names)` | 标签名 → 标签 id（供检索工具按名过滤）；名称解析不到时忽略该名称 |
| `document_ids_for_tags(tag_ids, match_all=False)` | 按标签查素材 id；`match_all=True` 取交集（用分组计数实现：`count(tag_id) >= len(set(tag_ids))`），`False` 取并集 |

**用户端标签入口**（`api/app/http/knowledge_mcp_routes.py`，服务 `KnowledgeTagService`）：

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET / POST | `/space/knowledge-bases/tags` | 列出 / 创建当前账号自定义标签（创建 body `{"name"}`，同名幂等） |
| GET | `/space/knowledge-bases/<uuid>/tags` | 列出板块级标签，返回 `[{"id", "name"}]` |
| POST | `/space/knowledge-bases/<uuid>/tags` | 为板块打标签；body `{"tag_id"}`；校验标签归属当前账号 |
| POST | `/space/knowledge-bases/<uuid>/tags/<uuid>/delete` | 移除板块标签，返回「移除标签成功」 |
| GET | `/space/knowledge-bases/<uuid>/documents/<uuid>/tags` | 列出该素材已打标签，返回 `[{"id", "name"}]` |
| POST | `/space/knowledge-bases/<uuid>/documents/<uuid>/tags` | 为素材打标签；body `{"tag_id"}`，缺失或非合法 UUID 返回 400 `validate_error`（不 500）；服务侧 `verify_document=True` 校验素材存在并校验标签归属 |
| POST | `/space/knowledge-bases/<uuid>/documents/<uuid>/tags/<uuid>/delete` | 移除素材标签，返回「移除标签成功」 |

所有板块级/素材级标签路由均先调用 `KnowledgeBaseService.get_accessible_base`（单库）或 `ensure_document_in_base`（素材）校验归属，避免越权读改他人标签；打标签的 `account_id` 取当前登录账号。知识库列表/详情响应返回 `tags`；`list_knowledge_bases` 工具同步输出板块标签；前端知识库卡片展示板块标签，编辑弹窗支持添加/新建/移除标签（复用账号标签）。

#### 11.7.5 素材多模态字段

`knowledge_document` 新增三个字段，为多模态素材与分级解析预留数据落点：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `partition_id` | UUID FK→`knowledge_partition.id` | 所属分区，可为空表示未归分区；分区删除时 `ondelete=SET NULL`（置空而非级联删素材） |
| `media_type` | VARCHAR(32) | 单个素材的媒体类型：document / image / video / audio，默认 document（枚举 `DocumentMediaType`） |
| `parse_profile` | JSONB | 解析档位与产物索引，默认 `{}`，形如 `{"tier1": {...}, "tier2": {...}, "frames": [...]}` |

同时 `upload_file.size` 由 `Integer` 升级为 `BigInteger`，支撑 GB 级视频素材（原 `Integer` 上限约 2.1GB，必然溢出）。

#### 11.7.6 存储配额与容量计量

知识库容量纳入统一存储配额管控，规则为：

```text
total_quota = max(基线 5GB, 生效套餐 storage_quota_gb) + sum(已购扩展包 GB)
used_bytes  = account_storage_usage.used_bytes   （上传/删除事件同步增减）
```

| 用户类型 | 存储配额 | 配置方式 |
| --- | --- | --- |
| 注册用户 | 5 GB | 系统默认基线（`DEFAULT_STORAGE_QUOTA_GB`） |
| 普通会员 | 100 GB | 套餐权益 `PlanEntitlement.feature_key='storage_quota_gb'` |
| 高级会员 | 500 GB | 同上 |
| 扩展包 | 累加 | `Plan.plan_type='storage_addon'` 套餐，叠加在套餐配额之上 |

- **配额承载**：走 `PlanEntitlement` 的 `feature_key='storage_quota_gb'` 自由键值（非给 `Plan` 加列），管理员在会员套餐板块新增该权益即生效，不改表结构、不改代码。常量与枚举定义在 `internal/entity/storage_quota_entity.py`。该 `feature_key` 属**套餐权益域**，与公共 AI 配置表的同名 `feature_key` 不是同一概念（详见 §24.8.5）。
- **扩展包**：`Plan.plan_type='storage_addon'`，复用既有 `PurchaseOrder` 与 `BalanceAccount` 扣款链路；已放行 `admin_billing_plan_schema` 与 `order_service` 的 plan_type 白名单，`_fulfill_rights` 对其不发放会员/算力权益（容量由已支付订单直接参与配额计算）。
- **扩容包商品化（2026-12-19）**：迁移 `c230ae20d681` 种子默认套餐 `storage_addon_10gb`（「存储容量扩容包 10GB」¥10，`storage_quota_gb=10`，管理员可在 `/admin/plans` 改价/改容量；`storage_addon` 编辑页提供专属「扩容容量（GB）」字段，保存时写回 `storage_quota_gb` 权益）；用户端 `/plans` 返回 `storage_quota_gb`，网页会员中心（`MembershipView`）与移动端会员中心（`MobileMembership`）新增「存储容量扩容包」专区，可按余额或在线支付购买；退款走 `RefundService` 原路规则，退款前校验已用容量必须 ≤ 退款后剩余配额（否则拒绝并要求先清理知识库/文件中心/回收站），订单置 `refunded` 后 `StorageQuotaService._resolve_purchased_addon_gb` 自动不再计入该扩容包容量。
- **计量**：新增 `account_storage_usage` 表（`account_id` 唯一，`used_bytes` 为 `BigInteger`）缓存已用字节，避免每次上传都全表 `sum(upload_file.size)`。
- **服务与收口**：`StorageQuotaService`（`internal/service/storage_quota_service.py`）提供 `resolve_total_quota_bytes` / `get_used_bytes` / `get_usage_summary` / `check_quota` / `add_usage` / `release_usage`；配额校验统一收口到 `RuntimeStorageProxy`——`upload_file` 与 `upload_bytes` 均在写入前 `check_quota`、成功后 `add_usage`，一处覆盖全部后端与全部调用方。超配额抛 `ForbiddenException`（`reason_code=storage_quota_exceeded`），引导购买扩展包。详细存储侧说明见 [06-file-storage.md §17.4](./06-file-storage.md#174-存储配额与用量计量p1-新增)。

#### 11.7.7 数据迁移

KB-KB-KB-P1 全部 DDL 由单个迁移 `p1a2b3c4d5e6_add_knowledge_product_form_base.py`（位于 `api/internal/migration/versions/`）承载，已在真实 DB 落库、迁移链保持单 head、`downgrade` 可逆：

- `knowledge_base` 增加 `base_type` / `partition_mode`（+ `base_type` 索引）
- `knowledge_document` 增加 `partition_id` / `media_type` / `parse_profile`（+ 两个索引）
- `upload_file.size` 由 integer 升级为 bigint
- 新建 `knowledge_partition` / `knowledge_base_tag` / `knowledge_document_tag` / `account_storage_usage`

### 11.8 多模态素材解析（KB-P2A 已落地）

KB-P2A 把 KB-P1 预留的 `media_type` / `parse_profile` 数据落点接上索引链路：图片、音频、视频素材上传后自动解析为可被语义检索命中的文本片段，实现"上传视频 → 能被语义检索命中"。实施计划见 [2026-09-14-knowledge-base-p2a-multimodal-ingest.md](../../archive/superpowers-plans/2026-09-14-knowledge-base-p2a-multimodal-ingest.md)（已归档）。

#### 11.8.1 KnowledgeMediaExtractorService（三分支）

`KnowledgeMediaExtractorService`（`internal/service/knowledge_media_extractor_service.py`）负责把非文档素材转为文本片段，`extract(document, upload_file, account_id=None, document_id=None)` 按 `document.media_type` 分派：

| 分支 | media_type | 处理链路 | 产物 |
| --- | --- | --- | --- |
| 图片 | `image` | 从对象存储下载 → 本地 RapidOCR 提取 OCR 布局坐标（失败/未安装降级为空）→ `path_to_data_uri`（按扩展名推断 MIME，编码前上限 8MB）→ 视觉模型（画面描述 + OCR） | 1 个片段（视觉摘要与 OCR 合并）；`metadata` 写入 `ocr_blocks` / `ocr_text` / `image_width` / `image_height` / `ocr_coordinate_system`；源图以 `frame_url` + `frame_is_source=True` 入视觉向量 |
| 音频 | `audio` | 下载 → 包装为 `FileStorage` → `AudioService.audio_to_text` ASR 全文转写 | 1 个片段；转写为空返回 `[]` |
| 视频 | `video` | 下载 → `probe_duration_sec` 探测时长 → `extract_video_frames_with_offsets`（L1 帧数随时长动态、全片均匀取帧，优先系统 ffmpeg，降级 imageio-ffmpeg）→ ffmpeg 场景切点检测 `detect_scene_cuts` → 同目录内 `extract_video_audio` 抽音轨 → ASR 转写（带 cues 时做本地说话人分离 `assign_speakers_to_cues`）→ **批次化时间线叙述**（有 ASR cues 走场景 B 台词句锚点；无 cues 且检测到有效切点走场景 A 镜头锚点 `scene_shot`，否则回退时间片锚点 `time_slot`；每批 ≈10 锚点一次多图批喂视觉模型，时间码一律由服务端投影） | 转写片段（1 个，非空时）+ 每锚点 1 个时间线段落（metadata 带 `scene_index` / `boundary_source` / `speaker`）；批喂失败重试 1 次 → 仍失败降级为该批内逐帧独立调用 |

`account_id` / `document_id` 仅供视频分支的关键帧留存使用（帧的归属账号与来源文档），缺省时视频照常解析但不留存帧（`frame_url` 为空字符串），保证既有调用方向后兼容。

文档类型（`document`）返回空列表，由既有文本链路（parsing → splitting → indexing）处理。

**音轨 ASR 属可降级能力**：视频可能无音轨、ASR 可能不可用，`_transcribe_video_track` 捕获全部异常后只记 warning 并返回空串，帧描述仍作为有效产物产出；音轨临时文件在 `finally` 中删除。

#### 11.8.2 视觉能力共享模块

视觉模型调用与视频抽帧从内置工具中抽取为共享包 `internal/core/vision/vision_invoke.py`，供「内置工具」与「知识库多模态解析」复用，避免两处重复维护：

| 函数 | 职责 |
| --- | --- |
| `path_to_data_uri(path)` | 本地图片 → data URI（按扩展名推断 MIME，8MB 上限） |
| `invoke_vision_model(data_uri, prompt)` | 经 `LanguageModelService.get_feature_model("vision_analyze")` 调用视觉模型（单图，签名与行为不变） |
| `invoke_vision_model_multi(image_data_uris, prompt)` | 多图批喂：文本 + 多张 `image_url` 同消息一次调用（时间线批喂入口，唯一调用方 `_invoke_vision_batch`） |
| `detect_scene_cuts(video_path, threshold=0.25, timeout=0.0)` | ffmpeg 场景切换点检测（复用 `internal/core/video/ffmpeg_style.py` 的探测命令与解析），经 `process_runner` 执行；返回切点秒列表，超时/异常返回 `[]` 由调用方回退时间片规划 |
| `extract_video_frames(video_path, frame_count=3)` | 抽关键帧，返回 data URI 列表；产物随临时目录销毁；ffmpeg 不可用时降级 imageio-ffmpeg，均不可用抛错 |
| `extract_video_audio(video_path, target_path)` | 抽音轨为单声道 16k WAV（`-vn` / `-ac 1` / `-ar 16000`），返回 `target_path`；无可用 ffmpeg 或未产出文件抛 `RuntimeError` |
| `extract_video_frames_to_dir(video_path, out_dir, frame_count=3)` | 抽帧到指定目录，返回帧文件路径列表；不删目录、不转 data URI，生命周期由调用方负责。**注意：关键帧留存链路已改用 `extract_video_frames_with_offsets`（需时间偏移），本函数当前仅剩测试覆盖，无生产调用方** |
| `probe_duration_sec(video_path)` | 用同一 ffmpeg 可执行文件解析 `Duration:` 行返回秒数（不额外依赖 ffprobe）；无法探测返回 `0.0`，由调用方退回兜底策略 |
| `extract_video_frames_with_offsets(video_path, out_dir, frame_count=None)` | 按视频时长**全片**均匀抽帧，返回 `list[ExtractedFrame]`（`path` + `time_offset` 秒）。L1 关键帧链路的抽帧入口；时长为 0 时退回首帧兜底，仍保证有产物 |
| `extract_video_frames_in_range(video_path, out_dir, start_sec, duration_sec, frame_count=None)` | 只在 `[start_sec, start_sec+duration_sec)` 内密抽（L2 区间入口）：ffmpeg `-ss`/`-t` 限定解码范围 + `-vf fps=1/L2_INTERVAL_SEC`（0.5s/帧）控制密度 + `-frames:v` 封顶。偏移是**视频时间轴绝对位置**，与 L1 帧同一坐标系 |
| `plan_frame_offsets(duration_sec)` / `resolve_l1_frame_count(duration_sec)` | L1 抽帧策略纯函数（`internal/core/vision/frame_sampling.py`）：帧数 `clamp(round(8·log2(sec) − 35), 6, 60)`，**1 小时触顶 60 帧**，全片均匀取偏移 |
| `plan_l2_windows(hit_offsets, duration_sec, explicit_range=None)` / `merge_time_windows(windows)` / `resolve_l2_window_frame_count(duration_sec)` | L2 窗口推导纯函数（同模块）：命中帧 `time_offset` 各向两侧扩 `L2_WINDOW_PADDING_SEC`（10s）并合并重叠/相接窗口；显式区间优先；帧数 = 窗口秒数 × 2，上限 `L2_MAX_FRAMES_PER_WINDOW`（600 帧） |
| `_resolve_ffmpeg_exe()` | 解析可用 ffmpeg 可执行文件：优先系统 `ffmpeg`，其次 `imageio-ffmpeg` 自带静态二进制，均无则抛错 |

`providers/vision_tools/vision_analyze.py` / `video_analyze.py` 已改为复用该模块，对外行为不变（仍使用返回 data URI 的 `extract_video_frames`）。

L1 视频时间线规划为纯函数模块 `internal/core/vision/timeline_planning.py`（无 IO）：`build_timeline_plan(cues, frames, scene_cuts=None, duration_sec=0.0)` 路由场景（有 ASR cues → 场景 B 台词句锚点 `speech_sentence`；无 cues 且有有效场景切点 → 场景 A 镜头锚点 `scene_shot`（`plan_scene_a_shots`，切点过滤 / 短镜头 `SCENE_MIN_SHOT_SEC=1.0s` 合并 / 超 `SCENE_MAX_SHOTS=60` 合并）；否则回退场景 A 时间片锚点 `time_slot`，块 10 帧、块间重叠 1）、`chunk_anchors` 按批 ≈10 连续切分、`anchor_representative_frame` 取锚点内时间居中帧为段落代表帧、`parse_timeline_descriptions` 解析模型返回的 JSON 数组（非法 JSON 抛 `TimelineParseError`、越界/空描述跳过）。**时间码一律由服务端投影**（ASR cues / 抽帧偏移），视觉模型只输出 `[{anchor_index, description}]`。`TimelineAnchor` 新增 `speaker` / `speaker_index` 由 cue 填充并透传到片段 metadata。

#### 11.8.3 MediaSegment 产物结构

解析产物 `MediaSegment`（dataclass）直接映射 `KnowledgeSegment` 的 `content` 与 `metadata_`：

```python
@dataclass
class MediaSegment:
    content: str
    metadata: dict[str, Any]
```

| media_type | content | metadata 字段 |
| --- | --- | --- |
| `image` | 视觉摘要（含 OCR 文本） | `media_type`、`vision_summary`、`ocr_blocks`（`[{text,score,box,box_norm,polygon}]`）、`ocr_text`、`image_width`、`image_height`、`ocr_coordinate_system="pixel_xyxy"`、`frame_url`、`frame_is_source=True`、`scene_index=1` |
| `audio` | ASR 转写全文 | `media_type`、`transcript_segments`（ASR 时间轴，含 `speaker` / `speaker_index` 时透传）、`speaker_count` |
| `video`（音轨转写） | 视频音轨 ASR 转写全文 | `media_type`、`source="audio_transcript"`、`transcript_segments`（非空时，含 speaker 信息） |
| `video`（时间线叙述） | 锚点段落视觉描述（场景 B/镜头锚点模型未给描述时退化为 `speech_text` 或空） | `media_type`、`source="vision_timeline"`、`anchor_type`（`speech_sentence`/`scene_shot`/`time_slot`）、`anchor_text`（台词文本）、`start_sec`/`end_sec`（**服务端投影**的时间窗口，L2 定位与「改细节」的依据）、`speech_text`（ASR 台词，场景 B 非空）、`frame_url`（段落代表帧的对象 key，未留存/留存失败为空字符串）、`scene_index`、`boundary_source`（`ffmpeg_scene`/`speech_sentence`/`time_slot`）、`speaker`/`speaker_index`（有说话人时） |
| `video`（降级逐帧） | 单帧视觉描述（仅批喂连续失败降级时产出） | `media_type`、`scene_index`（帧序号，从 1 起）、`frame_url`、`time_offset`（该帧在视频中的时间偏移秒数） |

转写片段排在时间线段落之前（「讲什么」的检索价值高于「画面是什么」）。

时间线叙述段不落逐帧 `time_offset`；`_segment_frame`（`knowledge_indexing_service.py`）读取 `start_sec`/`end_sec` 回退 `(start_sec+end_sec)/2` 作为 L2 扩窗 / 「改细节」的定位坐标（`parse_profile.frames` 与 L2 窗口来源见 §11.11）。

#### 11.8.3.1 关键帧留存为 UploadFile

视频关键帧解析后立即留存，避免后续视觉向量能力上线时重跑整个视频解析：

| 环节 | 行为 |
| --- | --- |
| `_persist_frame(frame_path, *, account_id, document_id)` | 读帧字节 → `cos_service.upload_bytes(filename, content, account_id, mime_type="image/jpeg")`，**直接返回该调用产出的记录**（记录与 `extension="jpg"` / `hash=sha3_256` 等字段均由存储后端在 `upload_bytes` 内建好）。**不得**再调 `create_upload_file`——那会对同一对象 key 建出第二条记录（详见 §11.10.5「记录唯一性」） |
| 留存范围 | 主路径只留存**段落代表帧**（每锚点 1 帧，`anchor_representative_frame` 取锚点内时间居中帧）；批喂连续失败降级逐帧时对该批内帧逐帧留存 |
| 降级策略 | `_persist_frame` 抛异常只记 warning 并把 `frame_url` 置空，时间线叙述段照常产出——留存是增强能力，不得让整个视频解析失败 |
| 依赖 | 服务保留 dataclass 字段 `upload_file_service: UploadFileService`（具体类型标注，injector 按类型解析）；帧记录实际由存储后端创建 |

> 帧留存本身不写视觉向量；视觉向量的编码与索引由索引链路在写完文本片段向量后单独执行（`_index_visual_vectors`，KB-P3 已落地，见 §11.10.3）。

#### 11.8.4 索引链路按 media_type 分支

`KnowledgeIndexingService.build_document()` 在置 `parsing` 后按 `media_type` 走两条路径：

```text
build_document(document_id)
  ├─ media_type == document（默认）
  │    parsing → splitting → indexing → completed
  │    （文本抽取 → 递归切分 → 向量化 → 收尾）
  └─ media_type in {image, audio, video}
       _build_media_document：解析产物即片段，跳过文本切分
         → 清理该文档旧片段（含向量，保证重解析幂等）
         → 逐条建 KnowledgeSegment（keywords/character_count/token_count，status=indexing, enabled=false）
         → knowledge_vector_service.index_segment 向量化
         → _index_visual_vectors：为带 frame_url 的视频帧建视觉向量（先清空旧向量）
         → _finalize_segments：片段置 completed + enabled，文档置 completed
           parse_profile={"tier1": {...}, "frames": [...]}
```

公共能力经抽取复用：`_get_upload_file`（取关联上传文件，缺失抛 `NotFoundException`）、`_finalize_segments`（统一收尾，`document` 路径不写 `parse_profile`）。多媒体路径解析无产出时抛错，由 `build_document` 统一置 `error`。

#### 11.8.5 上传媒体类型识别与板块类型硬约束

`KnowledgeBaseService.upload_document` 增加两步：

| 步骤 | 行为 |
| --- | --- |
| 媒体类型识别 | `media_type_for_extension(upload_file.extension)` 反查，写入 `knowledge_document.media_type`（未知扩展名归入 `document`） |
| 板块类型校验 | `_assert_media_type_allowed(knowledge_base, incoming_extension)`：按 `base_type` 取 `allowed_extensions_for_base_type(base_type)` 校验，不符抛 `ValidateErrorException`，错误信息含该板块允许的扩展名列表 |

**校验先于落盘**：`_assert_media_type_allowed` 在 `cos_service.upload_file` **之前**调用，被拒绝的文件不写入存储、不占用用户配额。板块 `base_type` 为空时视为 `mixed`（兼容存量库），扩展名为空时不拦截。

#### 11.8.6 存储层白名单的分层设计

存储层只校验"是否允许的媒体类型"，板块级细粒度约束由知识库服务负责：

| 层级 | 校验者 | 白名单来源 | 约束范围 |
| --- | --- | --- | --- |
| 存储层 | `LocalStorageService` / `CosService` / `AliyunOSSService` | `allowed_extensions_for_base_type("mixed")`（图片 + 文档 + 视频 + 音频全类型并集） | 是否为系统允许上传的媒体类型（放行 video/audio） |
| 板块层 | `KnowledgeBaseService._assert_media_type_allowed` | `allowed_extensions_for_base_type(knowledge_base.base_type)` | 该板块允许的具体媒体类型 |

存储层不感知知识库板块语义；`only_image=True` 的调用仍额外要求命中 `ALLOWED_IMAGE_EXTENSION`。分层说明详见 [06-file-storage.md §17.11](./06-file-storage.md#1711-安全要求)。

#### 11.8.7 解析档位与 L2 状态

多媒体路径收尾写入 `parse_profile.tier1`（L1 基础解析状态）：

```json
{"tier1": {"status": "completed", "media_type": "video", "segment_count": 3, "video_frame_count": 3}, "frames": [{"segment_id": "...", "frame_url": "...", "scene_index": 1}]}
```

（`video_frame_count` 与 `frames` 为 KB-P3 新增：由 `_count_frames` / `_collect_frames` 汇总，供「改细节」定位与视觉向量后补。每个 frame 条目含 `segment_id` / `frame_url` / `scene_index` / `time_offset`（`_segment_frame` 输出，时间偏移是该帧在视频中的坐标——缺它则帧清单只能排序、无法换算时间轴位置，L2 区间密抽与「改细节」都无从定位。KB-P4.5 起：时间线叙述段不落 `time_offset`，`_segment_frame` 对其回退 `(start_sec+end_sec)/2`，见 §11.8.3）。）

| 档位 | 状态 | 内容 |
| --- | --- | --- |
| L1 基础解析 | ✅ 已落地（KB-P2A 建链路；视频音轨 ASR 与关键帧留存为 KB-P3 补强；批次化时间线叙述为 KB-P4.5；OCR 坐标/场景切分/说话人分离/图片视觉向量为 2026-12-16 补强，见 §11.8 / §11.22） | 图片视觉摘要 + OCR 坐标、音频 ASR + 说话人分离、视频「音轨 ASR + 说话人分离 + 场景切分 + 批次化时间线叙述」，段落代表帧与源图片留存为 UploadFile → 片段 + 文本向量 + 视觉向量 |
| L2 深度解析 | ✅ 已落地（KB-P3，见 §11.11） | 视频**区间窗口密抽**：由 L1 命中帧的 `time_offset` 扩窗（±10s，可给显式区间），窗口内按 0.5s/帧密抽并新建 Segment 逐帧详述；图片 OCR 坐标 / 音频说话人已下沉到 L1 覆盖，不再作为 L2 缺口 |

L2 为**按需触发**（Celery 任务 `internal.task.knowledge_l2_tasks.build_document_l2_task`，**不加 beat 条目**），状态写入 `parse_profile.tier2`。检索取料的过滤能力（分区 / 媒体类型 / 标签 / 相似度阈值）与关键帧视觉向量索引均已在 KB-P3 落地，见 §11.9 / §11.10。

---

### 11.9 检索过滤参数（KB-P3 已落地）

KB-P3 为检索链路补上四类结构化过滤，使「自翻素材」可按分区、媒体类型、标签与相似度下限收窄范围。

#### 11.9.1 向量检索的 SQL 下推

`KnowledgeVectorService.search()`（`internal/service/knowledge_vector_service.py`）新增 4 个过滤参数，**全部在 SQL 侧过滤**（而非取回后在 Python 里再筛——否则 `LIMIT` 会先把不匹配的行取走，导致召回数量不足）：

| 参数 | SQL 条件 |
| --- | --- |
| `partition_id` | `AND kd.partition_id = :partition_id` |
| `media_types` | `AND kd.media_type = ANY(:media_types)` |
| `document_ids` | `AND kd.id = ANY(:document_ids)` |
| `score_threshold` | `AND 1 - (v.embedding <=> CAST(:embedding AS vector)) >= :score_threshold` |

- 分区 / 媒体类型通过 `JOIN knowledge_document`（别名 `kd`）在向量 SQL 内命中 **HNSW 索引**，**不额外回查素材表**。
- 用 `= ANY(:media_types)` 而非 `IN :list`：`text()` 的 `IN` 绑定需 `bindparam(expanding=True)` 才可靠展开，`ANY` + 数组更稳且 PostgreSQL 原生支持。

#### 11.9.2 RetrievalFilter 与 fail closed 语义

`retrieval_service.py` 新增 dataclass `RetrievalFilter`（`partition_id` / `media_types` / `tag_ids` / `match_all_tags` / `score_threshold` / `document_id` / `time_start` / `time_end`；后三项为 2026-12-15 精确检索增强），`search_in_knowledge_base()` 增加 `retrieval_filter` 参数。三个解析方法：

| 方法 | 职责 |
| --- | --- |
| `_resolve_tag_document_ids(retrieval_filter)` | 标签 → 素材 id；`None` 表示未使用标签过滤，`[]` 表示无命中 |
| `_resolve_structural_document_ids(retrieval_filter)` | 分区 / 媒体类型 / 单素材（`document_id`）→ 素材 id（供全文分支使用） |
| `_restricted_document_ids_for_full_text(retrieval_filter, tag_document_ids)` | 全文分支的「标签 ∩ 结构化」受限素材范围 |

`document_id` 同时下推进向量检索的 `document_ids`、全文分支与视觉补充召回；`time_start` / `time_end` 在有时间过滤时扩大候选（`fetch_k = max(k*3, 24)`），检索结果先经 `_enrich_document_metadata()` 从 `knowledge_segment.metadata_` 补齐 `start_sec/end_sec/frame_url/scene_index/media_type/speech_text` 等定位字段，再由 `_apply_time_range()` 按片段起止秒与查询窗口相交过滤（无时间字段的片段在显式时间过滤下排除）。

> **关键语义：标签无命中必须 fail closed（返回空结果），绝不能退化成"不过滤"**。用户以为已按标签收窄范围，实际却召回全库，是最危险的静默失效模式。实现上必须用 `is None` 而非真假值判断 `tag_ids`——空列表 `[]` 表示「有标签过滤但一个都没匹配上」，属 fail closed 情形；写成 `if not tag_ids` 会让空列表退化成"无标签过滤"。同理，`tag_document_ids == []` 与 `restricted_document_ids == []` 时 `search_in_knowledge_base` 直接 `return []`。

**两个分支的过滤方式不同**：

| 分支 | 过滤方式 |
| --- | --- |
| 向量 / 混合检索的向量部分 | 分区与媒体类型**直接下推 SQL**（命中 HNSW 索引，不额外查素材表）；标签解析出的素材 id 也一并下推 `document_ids` |
| 全文检索（作用于 `knowledge_segment`） | 必须**先把分区 / 媒体类型解析为素材 id** 再限定范围，且与标签取**交集**（`_restricted_document_ids_for_full_text`） |

`score_threshold` 在向量分支由 SQL 侧过滤；`_apply_score_threshold` 作为全文 / 混合分支的兜底（全文分支无分数语义，不施加阈值，避免把结果全滤掉）。

#### 11.9.3 检索工具的可选入参

`create_knowledge_retrieval_tool` 构造的 `search_knowledge_base` 工具入参（`_build_retrieval_filter` 负责组装过滤条件）：

| 入参 | 类型 | 说明 |
| --- | --- | --- |
| `query` | `str`（默认 `""`） | 检索问题；与 `image_url` 至少提供一个（2026-12-15 起 `query` 可省略，用于纯以图搜图） |
| `knowledge_base_id` | `str \| None` | 限定在某个知识库内检索，支持**知识库 UUID 或名称**；可用于对话内新建库，也允许本人已绑定库与启用中的系统库；非法 UUID 返回「知识库 ID 不合法」，查不到/无权限返回「未找到你名下的该知识库」 |
| `partition_id` | `str \| None` | 限定在某分区内检索，传分区 ID；非法 UUID **直接返回参数错误**，不再静默忽略（忽略会退化成全库检索） |
| `media_types` | `list[str] \| None` | 限定素材类型，取值 `image` / `video` / `audio` / `document` |
| `tags` | `list[str] \| None` | 按标签名过滤，多个标签取**并集**（经 `resolve_tag_ids_by_names` 解析为 tag_id） |
| `score_threshold` | `float \| None` | 相似度下限（0~1），低于该值不返回；未传时沿用工具构造参数 `default_score_threshold`（App retrieval_config / workflow score） |
| `document_id` | `str \| None` | 限定单个素材（UUID）；非法返回「素材 ID 不合法」 |
| `time_start` / `time_end` | `float \| None` | 只返回与该时间范围（秒）相交的音视频片段 |
| `image_url` | `str \| None` | 图片 URL 或 data URI；走 `VisualEmbeddingService.search_by_image` 以图搜图（向量筛选 + 标签/素材/分区/媒体类型过滤），命中标记 `retrieval="visual_image"` |
| `k` | `int \| None` | 返回条数 1~20；未传沿用工具默认 `k` |
| `retrieval_strategy` | `str \| None` | `semantic` / `full_text` / `hybrid`；非法取值返回参数错误 |

过滤入参全为空时 `_build_retrieval_filter` 返回 `None`（不过滤）；有标签名但解析不到任何标签时返回空 `tag_ids` 的 filter，由检索层 fail closed 处理。

**返回结构（2026-12-15 起）**：工具返回 JSON `{"ok": true, "count": n, "hits": [...]}`，无结果时带 `message: "知识库内没有检索到对应内容"`；每条命中含 `content`、`score`、`knowledge_base_id`、`knowledge_base_name`、`knowledge_scope`、`document_id`、`document_name`、`segment_id`、`retrieval`（semantic / full_text / code_token / hybrid / visual_image）、`start_sec`、`end_sec`、`frame_url`、`scene_index`、`media_type`、`source` 等定位字段。`layered_search` 的 `SearchResult.metadata` 同步透传时间/帧/分数/路线字段；混合检索的 rerank 统一在合并全文/编号路后执行一次（`apply_rerank=False` 跳过向量服务内部重排，避免双重 rerank）。

配套 `list_knowledge_bases` 工具（provider `knowledge_base_tools`，按需挂载）：入参 `include_system`（默认 true），返回当前账号的启用 `user_content` 库与系统库（排除「系统提示词库」）的 `id/name/description/base_type/partition_mode/storage_location/partitions`，供小钰检索前先确定目标库。

---

### 11.10 关键帧视觉向量（KB-P3 已落地）

#### 11.10.1 数据表 `video_visual_embedding`

新增模型 `VideoVisualEmbedding`（`internal/model/video_visual_embedding.py`）：

| 列 | 说明 |
| --- | --- |
| `account_id` | 归属账号 |
| `knowledge_base_id` / `knowledge_document_id` / `segment_id` | 三个外键均 `ondelete=CASCADE`（板块 / 素材 / 片段删除时向量自动清理）；`segment_id` 上有唯一约束 `uq_video_visual_embedding_segment` |
| `frame_url` | 帧文件在对象存储中的 key（对应 `UploadFile.key`），供「改细节」定位画面 |
| `scene_index` | 帧在该视频中的序号（从 1 起），与 `Segment.metadata.scene_index` 对齐 |
| `model_id` | 生成该向量的模型 id（便于换模型后重建） |
| `embedding` | `Vector(1536)` |

三个普通索引（`knowledge_base_id` / `knowledge_document_id` / `account_id`）+ HNSW 余弦索引（`vector_cosine_ops`）。

**为什么维度是 1536**：选型模型 `Qwen/Qwen3-VL-Embedding-8B` 原生 4096 维，**超出 pgvector `vector` 类型上限 2000**，需经 MRL 降维到 1536（常量 `VISUAL_EMBEDDING_DIMENSION = 1536`）。

#### 11.10.2 VisualEmbeddingService

`VisualEmbeddingService`（`internal/service/visual_embedding_service.py`）独立于 `EmbeddingsService`：

| 方法 | 入参格式 | 说明 |
| --- | --- | --- |
| `embed_text(content)` | 裸字符串 | 文本编码（与图片共享语义空间，可直接跨模态比对） |
| `embed_image(data_uri)` | `{"image": ...}` | 图片编码 |
| `embed_mixed(text_content, data_uri)` | `[{"text": ...}, {"image": ...}]` | 图文混合编码（融合为一个向量） |
| `has_vectors(knowledge_base_ids)` | — | **预检这些库内是否有帧向量**，供检索链路决定是否值得发起编码调用（视觉编码按次计费） |
| `search_by_image(*, image_uri, knowledge_base_id, limit, document_ids, partition_id, media_types)` | — | 以图搜图；结构化过滤在 SQL 侧下推 |
| `search_by_text(*, query, knowledge_base_id, limit, document_ids, partition_id, media_types)` | — | 跨模态文本召图；与文本检索共用同一套过滤语义 |
| `index_frame(*, knowledge_base_id, knowledge_document_id, segment_id, account_id, frame_url, scene_index, embedding, model_id)` | — | 写入 / 覆盖一条帧向量（以 `segment_id` 为冲突键 upsert） |
| `delete_by_document(knowledge_document_id)` | — | 清空某素材的全部视觉向量 |

**为什么不注册进 `model_class_registry`**：Qwen3-VL-Embedding 的 REST 入参与 `OpenAIEmbeddings` **不兼容**（后者只能表达纯文本），若注册进 langchain 的 `model_class_registry`，会**静默只编码文本**——「以图搜图」拿到的其实是文本向量。因此改为独立 HTTP 调用。

**同一语义空间，可直接文本召图（无需融合排序）**：Qwen3-VL-Embedding 把文本、图片、视频映射到同一语义空间，文本 query 可直接与库内图片向量比对余弦相似度，`search_by_text` / `search_by_image` 共用同一套排序逻辑（`_rank`）。这是对设计稿最初「两个独立空间 + 融合排序」假设的实测修正：视觉向量是**并行的补充召回通道**，与文本向量召回结果由上层合并。

**编码失败一律返回空列表**（维度不符 / 请求失败），不写入错误向量破坏索引一致性；调用方据此跳过该帧。

#### 11.10.3 索引链路的视觉向量写入

`KnowledgeIndexingService._index_visual_vectors(document, segments)` 在写完文本片段向量后，为带 `frame_url` 的视频帧片段建立视觉向量：

- **幂等语义**：先 `delete_by_document(document.id)` 清空该素材旧视觉向量再重建——素材是「每次完整重新生成」的产物，与文本片段保持同一幂等语义。
- 逐帧下载帧文件 → `path_to_data_uri` → `service.embed_image(data_uri)` → `service.index_frame(...)`；单帧失败只记 warning 并跳过。
- 相关辅助：`_segment_frame(segment)`（取出片段帧信息，非视频帧片段返回 `None`）、`_collect_frames(segments)`（帧清单）、`_count_frames(segments)`。
- `_build_media_document` 现在把 `account_id` / `document_id` 传给媒体提取器——**不传则帧不留存、`frame_url` 恒空，视觉链路静默失效**；并把 `parse_profile.frames` 与 `tier1.video_frame_count` 写入档案。

**模型池登记**：模型池新增模型类型 `visual_embedding`（`ModelType.VISUAL_EMBEDDING`），共 9 处登记点同步（枚举、两份后端 `MODEL_TYPES` 副本、`CONTEXT_LESS_MODEL_TYPES`、维度探测分支、前端 `ModelsView.vue` / `ModelProvidersView.vue`、i18n 双端）。新增防漂移测试 `api/test/internal/schema/test_model_type_parity.py`（此前这两份后端副本 + 两份前端副本 + `CONTEXT_LESS_MODEL_TYPES` 两份均无一致性测试）。

**迁移**：
- `c9d0e1f2a3b4_add_video_visual_embedding.py`（`down_revision = q2b3c4d5e6f7`）：建表 + 三个外键 + 三个索引 + HNSW 余弦索引。
- `dae1f2a3b4c5_seed_siliconflow_vl_embedding.py`：幂等 seed `SiliconFlow` provider 与 `Qwen/Qwen3-VL-Embedding-8B` 模型（`model_type='visual_embedding'`、`embedding_dimension=1536`）；**不写密钥**，密钥由管理员在 admin 端配置。

**回收站恢复后的向量重建（2026-10-27）**：删除入回收站时向量已从维度分表移除，恢复只回填分段记录与原始文件；`KnowledgeIndexingService.reindex_document_vectors()` 按**已恢复的分段内容**重新 embedding（不重新解析/切分，避免重复分段与帧配额抖动），带 `frame_url` 的分段同时调用 `_index_visual_vectors` 重建视觉向量。由 `internal.task.knowledge_indexing_tasks.reindex_restored_document_vectors_task` 异步执行，派发点在 `RecycleBinService.restore_item` / `restore_user_item`（恢复成功后 best-effort 派发，失败不影响恢复）。任务执行前，恢复内容仍可经全文分支命中，语义召回通道待重建完成。

#### 11.10.4 视觉向量读取侧接入（自动补充召回）

`RetrievalService._visual_recall_knowledge_base` 把 `VideoVisualEmbedding` 的**读取侧**接进检索主链路——此前只写不读（表有数据、服务有方法，但检索零调用点），导致「以图搜图 / 文本跨模态召回画面」在运行时不可达。

| 项 | 语义 |
| --- | --- |
| 触发时机 | 仅 `semantic` / `hybrid` 策略；`full_text` 是关键词路径，不引入编码调用 |
| 召回方式 | 文本 query 直接与库内帧向量比对余弦相似度（同一语义空间），作为**并行的补充召回通道** |
| 合并去重 | `_merge_visual_documents` 按 `segment_id` 去重，已有文本命中优先保留（帧片段的视觉描述文本可能已被文本分支命中）；合并后总数仍受 `k` 约束 |
| 阈值语义 | `score_threshold` 在**合并之后**统一施加——视觉命中同样是带真实分数的语义结果，若只滤文本分支，低分帧会绕过用户设定的下限 |
| 过滤同源 | 标签收敛出的 `document_ids`、分区、媒体类型**全部下推**到视觉 SQL；视觉召回不得绕过任一过滤 |
| fail closed | `media_types` 明确不含 `video` 时不召回（帧向量必不在范围内）；标签无命中时同样不召回 |
| 成本护栏 | `has_vectors()` 预检：库内没有帧向量则**不发编码调用**（视觉编码按次计费，白跑纯浪费） |
| 降级 | 视觉是补充通道：未注入服务或任何异常都只记日志并返回空，**不影响**主检索结果 |
| 元数据透传 | `layered_search` 额外透传 `frame_url` / `scene_index`，供上游展示缩略图与定位画面（设计稿 §4.1「带缩略图 / 时间戳」）；只透传 `retrieval`/`source` 会让视觉结果退化成无图文本 |

测试：`api/test/internal/service/test_visual_recall_retrieval.py`（含方法级护栏测试——公开路径的「标签无命中 → 空」由上游早返回兜住，若不单独锁护栏，把它误写成 `if not document_ids` 也不会有测试失败，那正是最危险的 fail-open）。

#### 11.10.5 帧留存计入用户存储配额

关键帧是**持久化产物**（落对象存储 + 落 `upload_file` 记录），按「堆积即计费」判据**计入** §11.7.6 的存储配额。

- **计费发生在存储代理层，不在帧代码里**：`_persist_frame` 调 `cos_service.upload_bytes(...)`，而 `ObjectStoragePort` 在 DI 中被绑定到 `RuntimeStorageProxy`（`api/app/http/module.py`），该代理的 `upload_bytes` 内部已执行 `check_quota` + `add_usage`。这是一条**跨模块隐式契约**，由 `api/test/internal/service/test_frame_quota_charge.py` 显式锁定，避免被静默移除后帧变成免费存储。
- **释放**：`purge_knowledge_document`（单文档）与 `purge_knowledge_base`（整库）除主文件外**一并清理帧文件并 `release_usage`**。其快照分别由 `snapshot_knowledge_document`（`frames`）与 `snapshot_knowledge_base`（文档级 `_frames`）采集（按 segment 的 `frame_url` 反查 `UploadFile` 记录）。二者必须成对——只计费不释放会让用户删除素材后帧仍占额（配额泄漏）。
- **准入预留**：素材上传（分片 `complete` / `instant_upload` / `upload_file` 直传）的校验量为「素材大小 + `PARSE_RESERVE_BYTES`（8MB）」，把解析将产生的帧占用一并纳入门槛；该预留**只是门槛、不计入已用**（`consume_quota(reserve_bytes=...)`）。**产物写入路径 `upload_bytes` 不加预留**（帧/Agent 产物逐次写入，加预留会反复卡门槛）。
- **记录唯一性**：帧的 `UploadFile` 记录由 `upload_bytes` 内部创建，`_persist_frame` **直接复用其返回值**，不得再调 `create_upload_file`——同一对象 key 出现两条记录会让 purge 对同一份字节 `release_usage` 两次（配额多还）。purge 侧的 `_purge_storage_targets` 另按 key 去重，作为存量数据与未来回归的防御。
- **purge 顺序（重试安全）**：多目标销毁必须**先删完全部对象、再统一释放配额**，且整库路径先汇总全部文档的目标后一次性处理。若「边删边释放」，删到一半失败时前面的配额已释放，`purge_expired` 保持 pending 重试会把同一份字节再释放一次（配额多还）。
- **记录生命周期**：`physical_delete_knowledge_document` / `physical_delete_knowledge_base` 在物理删除时**一并删除帧 `UploadFile` 记录**（否则帧记录无任何入口再引用，成为永久孤儿）；恢复侧 `restore_*` 必须**成对重建**帧记录，否则恢复后再删除会采不到帧记录（欠释放）。
- **共享物理文件保护（2026-11-03）**：删除知识库文档前检查 `FileCenterEntry` / 其他 `KnowledgeDocument` 是否引用同一 `UploadFile`；被引用时只删文档记录，保留物理文件与存储对象。**两条删除路径都要检查**：`KnowledgeBaseService._delete_document_data`（直接删文档）与 `recycle_bin_handlers.physical_delete_knowledge_base/document`（回收站物理销毁）。历史缺陷：把文件中心里的 docx 上传到知识库后再删知识库，会连物理文件一起删掉，文件中心留下指向不存在文件的孤儿节点。
- **重解析清理**：`_release_stale_frames` 在 `_build_media_document` 清理旧片段**之前**删除上一轮的帧对象、`UploadFile` 记录并 `release_usage`。可达入口为「编辑文档重建索引」（`update_text_document_for_admin` 复用同一 document id）与 Celery `build_document_task`（`max_retries=2`）；不清理则每轮都留下永不释放的孤儿帧（持续配额泄漏）。清理失败只记 warning 不中断本轮解析。

---

### 11.11 L2 按需解析（KB-P3 已落地）

L2 让素材「能被精细修改」，与 L1「能被找到」互补。

#### 11.11.1 任务与触发方式

| 项 | 值 |
| --- | --- |
| 任务名 | `internal.task.knowledge_l2_tasks.build_document_l2_task` |
| 任务配置 | `bind=True`、`max_retries=2`、`default_retry_delay=60` |
| 注册 | 已登记在 `api/app/http/celery_app.py` 的 `TASK_MODULES` 并加显式 import |
| beat 条目 | **不加**——L2 是**按需触发**（检索命中 / 用户显式要求），不做定时轮询（长视频视觉详述最贵） |
| 服务调用 | 任务内经 `injector` 取服务调用 `KnowledgeIndexingService.build_document_l2` |
| **触发入口** | 路由 `POST /space/knowledge-bases/<kb_id>/documents/<document_id>/l2` → `KnowledgeBaseService.trigger_document_l2`（先校验知识库与文档归属，再 `_dispatch_document_l2`：Celery 优先、失败回退同步，避免请求静默丢失）。请求体可选 `start_sec` / `end_sec`，均给出时按显式区间密抽，否则由 L1 命中帧自动推导窗口 |

#### 11.11.2 区间窗口密抽（规格 §5.4）

`KnowledgeIndexingService.build_document_l2(document_id, start_sec=None, end_sec=None)`：

- **窗口推导**：`plan_l2_windows(hit_offsets, duration_sec, explicit_range)`（纯函数，`frame_sampling.py`）。命中帧的 `time_offset` 各向两侧扩 `L2_WINDOW_PADDING_SEC`（10s），重叠/相接窗口合并；`start_sec` + `end_sec` 均给出时按其显式区间。窗口裁剪到 `[0, duration]`。窗口**只由 L1 片段推导**——L2 自己产生的窗口帧若参与推导，会形成「上一轮窗口 → 下一轮更大窗口」的自我放大。
- **窗口内密抽**：`extract_video_frames_in_range`（`vision_invoke.py`）用 ffmpeg `-ss`/`-t` 限定解码范围 + `-vf fps=1/0.5` 控制密度 + `-frames:v` 封顶。帧数 = `resolve_l2_window_frame_count(duration)` = 窗口秒数 × 2（`L2_INTERVAL_SEC = 0.5`），上限 `L2_MAX_FRAMES_PER_WINDOW`（600 帧 = 5 分钟）。帧的 `time_offset` 是**视频时间轴绝对位置**，与 L1 帧同一坐标系。
- **回写语义**：窗口内帧**新建 Segment**（`metadata.tier2_window=True` + `tier2_window_start` / `tier2_window_duration` / `time_offset`），与 L1 全片粗抽帧区分；不再改写 L1 片段 `content`。新建 Segment 同时写入文本向量（`index_segment`）与视觉向量（`_index_visual_vectors`），否则密抽产物不可检索。
- **重复触发先清旧**：`_clear_previous_l2_windows` 清掉上一轮的窗口片段与帧，避免累积重复片段。
- **状态机与僵尸收敛**：`parse_profile.tier2` 写 `running`（带 `started_at`）→ `completed` / `error`（带 `finished_at`）。入口先看旧状态：`running` 未超 `_L2_RUNNING_STALE_MINUTES`（30 分钟）时重复触发返回 **409 冲突**（防两个任务并发抽帧互相清理产物）；超时或缺 `started_at` 视为僵尸（Celery worker 重启/任务丢失）→ 打 WARNING 后自愈重跑。单测见 `test_l2_state_machine.py`。
- **无命中即不抽**：没有 L1 命中帧且未给显式区间时，窗口列表为空 → 不抽任何帧（L2 是「放大镜」不是「重扫全片」）。
- **成本**：1 小时视频改 20 秒片段，视觉调用从 7,200 次降到约 40 次。
- **配额**：窗口帧是新的持久化产物，经存储代理计入配额（同 L1 帧口径）；重解析会由 `_release_stale_frames` 清理上一轮帧。
- 状态写入 `parse_profile.tier2`（`running` → `completed` / `error`），返回 `{"document_id": ..., "tier2": {...}}`；**失败只标记 error，不回滚 L1 产物**——L1 的「能被找到」能力必须保留。
- `_invoke_l2_vision(data_uri)` 为可替换方法（独立出来便于测试替换），内部调用 `invoke_vision_model` 与 L2 提示词 `_L2_FRAME_PROMPT`。
- L2 区间密抽仍只处理**视频**（`media_type == video`），按命中时间窗口固定 0.5s/帧密抽；图片 OCR 坐标与音频说话人分离已在 L1 解析阶段落地（§11.22），视频 L1 时间线规划已支持 ffmpeg 场景切点（`scene_shot`），但 L2 密抽尚未改为按场景切点选帧。

---

### 11.12 迁移链守卫测试（KB-P3 已落地）

`api/test/internal/migration/test_migration_graph_integrity.py` 以 **git 跟踪的文件**（而非磁盘上的全部文件）重建迁移图，断言：

1. 无悬空 `down_revision`（每个 `down_revision` 都能在 git 跟踪的迁移文件中找到定义方）；
2. 迁移图只有一个 head。

背景：历史上曾出现 `down_revision` 指向**未被 git 跟踪**的迁移（`o9d0e1f2a3b4`），开发机因该文件恰好存在而不报错，但全新 clone / CI 上 `alembic upgrade head` 会因 "Revision ... is not present" 直接崩溃。

---

### 11.13 系统预置成品库（KB-P3.7 已落地）

渲染成品需要一个**确定的、唯一的、系统托管的**归集处，故不新增 `base_type`，
而是每用户预置一个成品库（设计 §4.1）。

| 项 | 值 |
| --- | --- |
| 标识 | `knowledge_base.created_from = 'render_output'`（`KnowledgeCreatedFrom.RENDER_OUTPUT`） |
| 名称 | `成品库`（常量 `RENDER_OUTPUT_BASE_NAME`） |
| 归属 | 用户私有（`knowledge_scope=user_content`、`owner_account_id=账号`），每账号**至多一个** |
| 唯一性 | PostgreSQL **部分唯一索引** `knowledge_base_render_output_uniq`（`WHERE created_from='render_output'`）；不能用全表唯一约束——`manual_upload` 等同账号下允许多个 |
| 创建时机 | 首次写成品时 `get_or_create_render_output_base` 幂等创建（不给从未出片的用户平白建库）；并发冲突靠唯一索引兜底后重查 |
| 禁止手动上传 | `upload_document` / `create_document_from_upload_file` / `assert_upload_allowed` 三处均经 `_assert_not_render_output_base` 拒绝 |
| 系统写入 | `KnowledgeBaseService.store_render_output()` —— 落 COS → 建成品库 `KnowledgeDocument`（`source_type='render_output'`、`media_type=video`）→ 触发索引。**该路径不经「禁止上传」校验**（那条只拦用户上传） |

成品库走**同一套 KB-P3 检索**（分区/媒体类型/标签/相似度阈值），因此「可复用」天然成立——
用户可让小钰从成品库翻旧片翻新。

### 11.14 HyperFrames 渲染宿主（KB-P3.7 已落地）

三层编/渲/库流水线，全部由对话内工具触发：

| 层 | 文件 | 职责 |
| --- | --- | --- |
| 编 | `internal/core/video/composition_builder.py`（`build_composition_html`） | 纯函数：结构化 spec → HyperFrames HTML；文本一律 HTML 转义，输出满足 `data-composition-id` / `class="clip"` / `window.__timelines` 契约 |
| 渲 | `internal/core/video/hyperframes_renderer.py`（`render_composition` / `verify_artifact` / `build_render_env` / `build_render_command`） | 写工程目录 → subprocess 调 `npx hyperframes@<钉死版本> render` → ffprobe 校验产物。判定为「退出码 0 **且** 产物非空 **且** ffprobe 读出正时长」三者同时满足 |
| 库 | `KnowledgeBaseService.get_or_create_render_output_base` + `store_render_output` | MP4 落 COS → 成品库建档 → 索引 |

编排与触发：

| 项 | 位置 |
| --- | --- |
| 编排服务 | `internal/service/render_service.py`（`RenderService.render_composition` / `render_to_render_output_base`） |
| Celery 队列与任务 | `config/config.py`（`Queue("render")` + `internal.task.render_tasks.*` 路由）+ `internal/task/render_tasks.py`（`render_composition_task`，`bind=True` / `max_retries=2` / `default_retry_delay=60`） |
| 会话内入口 | builtin provider `video_render_tools`（`render_video`）+ 运行时挂载点 [assistant_agent_service.py](../../../api/internal/service/assistant_agent_service.py) 的 `_build_assistant_runtime_tools`；工具 `_dispatch_render` 做**三级路由**（见下） |
| 配额宽让 | `StorageQuotaService.check_quota_allow_overflow` + `RuntimeStorageProxy.upload_bytes(allow_overflow=True)`：成品由系统写入，剩余 > 0 即放行（允许溢出），恰好为 0 才拒绝（设计 §6.3）；**素材上传仍严格** |
| 渲染运行时配置 | `HYPERFRAMES_BROWSER_PATH` / `HYPERFRAMES_FFMPEG_PATH` / `HYPERFRAMES_FFPROBE_PATH` / `HYPERFRAMES_CLI_VERSION`（默认 `0.8.42`）/ `HYPERFRAMES_CLI_BIN` / `RENDER_TIMEOUT_SEC` |
| 执行位置开关 | `RENDER_LOCAL_ENABLED`（默认 `true`）/ `RENDER_CLOUD_FALLBACK_ENABLED`（默认 `true`）；读取点 `render_video._local_enabled` / `_cloud_fallback_enabled`（容器 config 是普通 dict，须 `.get()`） |

**渲染执行位置 = 三级路由**（`render_video._dispatch_render`）：

| 优先级 | 位置 | 触发/回退条件 |
| --- | --- | --- |
| 1 | **用户本机**（桌面端 render worker） | `RENDER_LOCAL_ENABLED=true` 时优先；经 `resolve_desktop_bridge(account_id, purpose="/render")` 下发，产物经 bridge `/artifact` 取回后复用 `store_render_output` 入库 |
| 2 | **云端 Celery `render` 队列** | 仅当本机**通道不可用**（无在线设备 / 连不上 bridge / HTTP 401·502·503·504）且 `RENDER_CLOUD_FALLBACK_ENABLED=true` |
| 3 | 明确报错 | 两者均不可用 |

> **「通道不可用」与「渲染业务失败」语义必须区分**：前者才回退云端；后者（环境缺二进制、脚本非法等）
> 直接抛 `RenderExecutionError` 报错，**不静默回退**。
>
> 渲染硬依赖三个外部二进制（浏览器 / ffmpeg / ffprobe），缺任一渲染在启动阶段即失败。
> 浏览器须是能响应 `--version` 的 Chrome 构建（chrome-headless-shell 实测正常）；
> ffprobe 必须是**真 ffprobe**（用 ffmpeg 冒充会因 `-print_format` 不支持而失败）。
>
> **云端渲染编排已落地、默认关闭**：`api/Dockerfile.render` + compose 的 `llmops-render-worker`
> 已加 `profiles: ["cloud-render"]`，默认不启动；需云端回退时
> `docker compose --profile cloud-render up -d llmops-render-worker` 一键接通。
> **派发前消费者检测（2026-11-20）**：`_cloud_fallback_enabled()` 的兜底默认值已与
> `config.RENDER_CLOUD_FALLBACK_ENABLED`（默认 false）对齐；即使显式开启云端回退，
> `_render_worker_online()` 也会先确认 `render` 队列有活跃 worker（inspect，30s 缓存），
> 确认无消费者时直接返回可读错误「云端渲染服务未部署」，不再把任务丢进无人消费的队列
> 永久 pending。详见 [deployment-single-node.md](../../deployment-single-node.md) 的「渲染执行位置」与
> [09-desktop-client.md](09-desktop-client.md) 的 render worker 小节。

### 11.15 视频轻量剪辑（KB-P4 已落地）

「改细节」链路的剪辑三件套：裁剪 / 拼接 / 加字幕，产物存入成品库（与出片共用 `store_render_output`）。

| 能力 | 工具 | 实现 | 说明 |
| --- | --- | --- | --- |
| 裁剪 | `video_trim` | ffmpeg `-ss/-t -c copy` | 默认流拷贝（无损、秒级）；`reencode=True` 可重编码换取帧精度；**支持按时间线段落选段**——传可选 `segment_index`（1-based，读素材 `source=vision_timeline` 段落、按 `start_sec` 排序取第 N 段作为裁剪区间），可直接消费 KB-P4.5 时间线段落产物（见 §11.8），传了则忽略手填起止秒数 |
| 拼接 | `video_concat` | ffmpeg `concat demuxer -c copy` | 按传入顺序拼接，要求各段编码参数一致 |
| 加字幕 | `video_subtitle` | ffmpeg `subtitles` 滤镜（libass）+ 重编码 | **字幕时间轴默认自动生成**（`cues` 可选，见下） |

**执行环境**：api 容器内**无系统 ffmpeg**，依赖 `imageio_ffmpeg` 静态二进制（实测 v7.0.2，具备 libx264 / concat demuxer / subtitles 滤镜；**无 drawtext**，故字幕走 subtitles 烧录）。
剪辑经 Celery 任务（`internal.task.video_edit_tasks.*`，走默认 `celery` 队列）异步执行，避免阻塞对话请求线程。

**字幕时间轴：三级解析（先便宜后昂贵）**：此处**曾错误记载**「现有 ASR 只返回纯文本、零时间戳，
故无法自动生成 SRT」。**该结论已被实测推翻**：SiliconFlow ASR 在请求体带 `response_format=verbose_json`
时返回 `segments: [{start, end, text}]`（OpenAI Whisper 兼容），本项目此前只是**从未请求该字段**。

| 层级 | 来源 | 实现 |
| --- | --- | --- |
| 1 | 调用方显式 `cues` | 工具入参仍可传，原样使用（人工修订 / 精确对齐） |
| 2 | **复用 L1 已留存时间轴** | L1 解析时 [audio_service.py](../../../api/internal/service/audio_service.py) 的 `audio_to_text_with_segments()` 产出时间轴，经 [knowledge_media_extractor_service.py](../../../api/internal/service/knowledge_media_extractor_service.py) 写入 `KnowledgeSegment.metadata.transcript_segments`；`VideoEditService._load_stored_cues()` 读回复用（**零额外 ASR 成本**） |
| 3 | 兜底重跑 ASR | `VideoEditService._transcribe_source()`：抽音轨 → 带时间轴 ASR（老素材未留存时间轴时） |

三层皆空才抛可读错误。纯文本接口 `audio_to_text()` 请求契约**未被改动**（不发送 `response_format`），
其既有调用方（IM 语音、实时语音、语音笔记等）行为不变。

**⚠️ 字幕烧录的字体前置条件（实测缺陷，已修复）**：api 镜像（python slim）**原本既无 fontconfig 配置也无任何字体**，
而 libass 找不到字体时**不报错、静默跳过字幕渲染**——实测产物与源帧**逐像素 md5 完全相同**、退出码仍为 0。
即「退出码 0」在此场景下不代表字幕已烧入。修复分两处：
① [api/Dockerfile](../../../api/Dockerfile) 显式安装 `fontconfig fonts-dejavu-core` 并 `fc-cache -f`；
② [video_edit_service.py](../../../api/internal/service/video_edit_service.py) 的 `VideoEditService._assert_fonts_available()`
在烧录前用 `fc-list` 校验，缺失即抛可读错误，杜绝「假成功」。

**分层与实现**：

| 层 | 文件 | 职责 |
| --- | --- | --- |
| 命令构造 | [ffmpeg_edit.py](../../../api/internal/core/video/ffmpeg_edit.py)（`build_trim_command` / `build_concat_command` / `build_subtitle_command` / `render_srt` / `format_srt_timestamp`） | 纯函数：只构造命令与 SRT 文本，不碰 subprocess / 文件系统 |
| 执行与校验 | [video_edit_service.py](../../../api/internal/service/video_edit_service.py)（`trim` / `concat` / `burn_subtitles` + `trim_document` / `concat_documents` / `subtitle_document`） | 下载素材 → 执行 ffmpeg → 校验产物 → 存成品库；归属校验复用 `get_document_detail` |
| 异步任务 | [video_edit_tasks.py](../../../api/internal/task/video_edit_tasks.py) | 薄委托（与 `knowledge_l2_tasks` 同范式）；`VideoEditError` 为业务失败**不重试**，IO/存储抖动才重试（`max_retries=2`） |
| 对话内工具 | `video_edit_tools`（`video_trim` / `video_concat` / `video_subtitle`，各含 `.py` + `.yaml` + `positions.yaml`，provider 已在 `providers.yaml` 登记） | 参数校验 → 派发 Celery → 立即返回任务号；`video_trim` 的 `segment_index` 经 `video_trim_task`（`internal.task.video_edit_tasks`）以 **kwarg** 透传到 `VideoEditService.trim_document(segment_index=...)`，task 内 `<=0` 归一化为 `None`（走秒数路径），`>0` 时由 service `_resolve_trim_range` 读时间线段落定位（越界抛 `VideoEditError`） |

**工具挂载点**：`assistant_agent_service._build_assistant_runtime_tools`（与 `render_video` 同处，注入 `account_id` 用于素材归属校验与成品库归属，并注入 `message_id` / `conversation_id` 供成片回填，见 §11.16）。

**引用归一（2026-10-12 修复，四个工具共用）**：知识库与素材引用**同时接受 UUID 与名称**，全部经 `KnowledgeBaseService` 解析后才是 UUID——模型天然按名称说话，名称当 UUID 传会在 SQL 层触发 `invalid input syntax for type uuid` 并中止事务，任务以不可读方式失败。归一入口：`resolve_knowledge_base_ref`（**仅**知识库）与 `resolve_kb_and_document_refs`（知识库 + 单个素材），工具侧对应 `_refs.resolve_kb_ref` / `_refs.resolve_refs`。历史缺陷两处：①`video_concat` 用「同时解析素材」的入口传空素材解析知识库，第一步恒失败（工具完全不可用）；②`video_reassemble` 只归一知识库与主素材，**`clips[].document_id` 原样下发**，以名称编排必崩（`DataError`）。现拼接用 `resolve_kb_ref` 单独解析知识库、素材逐个解析；重组的每个片段也逐个归一，解析失败给可读错误且不派发任务。

**产物默认存入成品库**（`store_render_output`），并在对话内直接成片预览——见 §11.16。

### 11.16 对话内成片预览（已落地）

**动机**：渲染/剪辑的产物此前只存进成品库，对话里**看不到成片**——用户得到一句
「已存入成品库」，必须自己去知识库翻。本能力把成片**直接播在消息里**。

**难点：产物有同步与异步两种就绪时机**，必须分别处理，缺一不可：

| 路径 | 就绪时机 | 回填方式 |
| --- | --- | --- |
| 本机渲染（`render_video` 的 local 分支） | **同步**——工具返回时成片已入库 | 工具返回值直接带 `artifact`，经 `agent_action.observation` 落到消息 |
| 裁剪 / 拼接 / 加字幕 / 云端渲染 | **异步**——工具只返回 `task_id`，消息早已发出 | Celery 完成后回填（见下），双通道：落库 + 实时推送 |

**产物载荷（artifact）**：由 [knowledge_base_service.py](../../../api/internal/service/knowledge_base_service.py) 的
`build_output_artifact(document)` 生成，含 `url` / `name` / `mime_type` / `extension` / `size`。
生成 URL **不传 `download_name`**——传了会带 `content-disposition: attachment`，浏览器只下载不内联播放。

**异步回填（双通道，缺一不可）**：经 [artifact_notification_service.py](../../../api/internal/service/artifact_notification_service.py)
的 `notify_artifact_ready()`：

1. **持久化**：往原消息追加一条 `agent_action` 推理记录，artifact 放进 `tool_input.artifact`。
   消息的 artifacts 本就由 `answer` + `agent_thoughts` 反推（`internal.lib.helper.build_output_payload`），
   故**落库即恢复**——刷新/重开对话后依然能看到播放器。
2. **实时推送**：经 Socket.IO 推 `artifact_ready` 事件（room = `artifact:<account_id>`），
   让**当前开着该对话**的用户免刷新即见。

只推不存 → 刷新即丢；只存不推 → 必须手动刷新。**故两者都做**。

**会话上下文透传链路**（异步回填的唯一依据，任一环漏传即静默失效）：

```
assistant_agent_service._build_assistant_runtime_tools(message_id, conversation_id)
  → 工具工厂 render_video/video_trim/...(...)  ← 工厂必须转传到工具实例
  → tool._run() 派发 Celery 时带 message_id/conversation_id
  → Celery 任务完成后 notify_artifact_ready(...) 回填
```

**前端渲染**：
- `ChatOutputPart` 新增 `video` 类型（[chat-output.ts](../../../ui/src/shared/views/chat-output.ts)），
  视频产物**不再落 artifact 分支**（那只会渲染「下载附件」链接）；`isVideoArtifact()` 按
  mime/扩展名判定，URL 后缀兜底。
- [ChatVideoGallery.vue](../../../ui/src/shared/components/ChatVideoGallery.vue)：原生 `<video controls playsinline>`，
  播放失败降级为「新窗口打开」直链（容器/浏览器不支持编码时不至于变成死块）。
- 回填接收（[App.vue](../../../ui/src/App.vue) + [artifact-backfill.ts](../../../ui/src/shared/stores/artifact-backfill.ts)）：
  推送到达时按 `message_id` 寄存到 Pinia store，由渲染该消息的 `AiMessage` 取用——
  **一处接收、各入口生效**（HomeView / 我的应用等多个入口都渲染消息）。
- `extractArtifactFromToolObservation()`（[chat-output.ts](../../../ui/src/shared/views/chat-output.ts)）：
  从 `agent_action.observation` 抽同步就绪的 artifact，本机渲染**无需等回填**即可播放。

**⚠️ 易漏点（历史缺陷类型）**：工具**工厂函数**只转发 `account_id` 而漏掉
`message_id` / `conversation_id` 时，任务照跑、成品照入库，只是**永远回填不到那条消息**——
无任何报错。故单测显式锁定每个工厂的上下文透传
（`test_edit_tool_factories_pass_chat_context` / `test_factory_passes_chat_context_onto_tool`）。

**已落地（KB-P5 收尾·成片编辑器）**：时间线编排——对成片/素材的时间线段落拖拽重排、删除段落、用其他素材的段落替换某段（素材详情抽屉「重新编排」入口，`TimelineEditorModal`）；提交走 `POST /space/knowledge-bases/<kb_id>/documents/<document_id>/reassemble` 派发 `video_reassemble_task`，产物入成品库；对话内由 `video_reassemble` builtin 工具覆盖同一链路（`clips` 传 JSON 字符串，`segment_index` 1-based），完成后回填对话内成片预览。对话消息卡片内的直编入口未落地（artifact 载荷不含 document_id）。

### 11.17 知识库前台与运维（KB-P5 已落地）

用户端「我的知识库」从「板块列表 + 文档表格」升级为完整的板块管理闭环：

| 能力 | 前端入口 | 数据源 |
| --- | --- | --- |
| 板块详情页 | `ui/src/user/views/space/datasets/detail/IndexView.vue`（路由 `space-datasets-detail`，`my-knowledge/:dataset_id`；板块列表卡片点击进入） | `GET /space/knowledge-bases/<id>` **（既有）** |
| 分区树导航 | `PartitionTreeNav.vue`（「全部素材」根 + 分区列表，选中即过滤） | `GET /space/knowledge-bases/<id>/partitions` **（既有）** |
| 素材网格 / 表格 | `MaterialGrid.vue`（媒体类型图标 + 状态角标 + 网格⇄表格切换 + 搜索） | `GET .../documents?partition_id=<uuid>` **（本阶段新增 `partition_id` 过滤）**；文档/详情 schema 本阶段透出 `media_type` / `content_type` / `parse_profile` |
| 素材详情抽屉 | `MaterialDetailDrawer.vue`（基本信息 + 分段列表 + L2 触发 + 删除） | `GET .../documents/<id>`、`GET .../documents/<id>/segments`、`POST .../documents/<id>/l2` **（均既有）** |
| 存储用量面板 | `UsagePanel.vue`（进度条 + 用量数值 + 扩容按钮 → `/membership`） | `GET /space/storage/usage` **（本阶段新增）** → `StorageQuotaService.get_usage_summary` |

前端 i18n 键归 `space.datasets.detail.*`（zh-CN/en-US 双侧同步，parity spec 把关）。

**小钰帮传（KB-P5-B 已落地）**：对话内新增 builtin 工具 `upload_to_knowledge_base`
（provider `knowledge_base_tools`，挂载点 `assistant_agent_service._build_assistant_runtime_tools`，
注入 `account_id`）。入参 `knowledge_base_id` / `file_id` / `partition_id?`：

- **只接受平台 `file_id`**（对话附件或先前上传形成的 `UploadFile`），**不接受任意本地路径**——
  api 容器读不到用户本机文件，盲目读取会引入任意文件读取洞；
- 校验 `upload_file.account_id` 归属当前账号（防越权引用他人文件）；
- 复用 `KnowledgeBaseService.create_document_from_upload_file`（板块媒体类型硬约束 + 触发索引），
  与用户自传（`POST .../documents/upload`）**同一建档链路、同一份数据**——即产品口径的
  「用户自传 / 小钰帮传是同一件事的两条路径」。

**外部数据源同步纳入配额（KB-P5-C 已落地）**：`ExternalDataSourceService.manual_sync` 在写库前按
本次内容 utf-8 字节调 `StorageQuotaService.consume_quota`（原子「校验+累加」），超限即标记
`sync_status=failed` 并返回可读错误；写库/索引异常释放预占（`release_usage`）。定时自动同步经
`auto_sync_all` → `manual_sync` 复用同一校验，无需另接。

> **接线注意（实测踩坑）**：`storage_quota_service` 构造参数**必须带类型注解**——injector 只按注解
> 解析依赖，无注解时该属性恒为 `None`，配额校验被 `if ... is not None` 静默短路（代码「看起来对」但
> 运行时永不生效）。`test_service_should_receive_storage_quota_service_via_injector` 用真实 injector
> 解析依赖树锁定此接线。

**兼容**：原有 `documents/ListView.vue`（a-table）与 `segments/ListView.vue` 保留，深度链接（`space-datasets-documents-list` / `space-datasets-documents-segments-list`）不下线。

**已落地（KB-P5 收尾）**：网格缩略图直出——文档列表/详情 API 透出 `frame_url`（视频首个带帧分段的代表帧，COS 签名后直出）与 `playback_url`（视频成品播放直链）；分段 API 透出时间线元数据（`frame_url` / `start_sec` / `end_sec` / `source` / `speech_text`）。详情抽屉对视频成品直接内联播放，分段行展示帧缩略图与时间标签。

**已落地（KB-P5 收尾·成片编辑器）**：时间线编排编辑器（拖拽重排 / 删除段落 / 逐段替换）见 §11.16。

### 11.18 外部素材获取（KB-P6 已落地）

**入口**：对话内置 builtin 工具 `fetch_media`（provider `media_fetch_tools`，挂载点
[assistant_agent_service.py](../../../api/internal/service/assistant_agent_service.py)
`_build_assistant_runtime_tools`）。用户给一个公开媒体网页链接，小钰下载→上传→建档→自动触发
L1 解析，形成「链接直达素材入库」的旁路。

**门控**：工具 `FetchMediaTool` 的实例字段 `enabled` 决定可用性，其单一事实源是
admin 全局控制配置的「外部素材获取」开关（系统配置 → `/admin/global-control-config`）：挂载点在
`_build_assistant_runtime_tools` 经 `GlobalControlConfigService.get_config("media_fetch")` 的
`enabled` 字段读取，把结果注入构造（`fetch_media(enabled=...)`）。**默认关闭**（`global_control_config`
表 section `media_fetch` 的 `enabled` 默认 false，启动 `ensure_default_config()` 落库后需管理员显式开启）。
关闭时挂载点不注入该工具，工具自守卫返回「外部素材获取能力未开启，请在管理后台-全局
控制配置中开启」可读错误。

**Async 执行**：工具经 `media_fetch_task.delay(...)` 派发到 Celery
（任务 name=`internal.task.media_fetch_tasks.media_fetch_task`，见
[media_fetch_tasks.py](../../../api/internal/task/media_fetch_tasks.py)），返回后立即回任务号；
下载完成自动入库并触发解析。任务为薄委托：只取 service/kb + 委托 +
重试（`MediaFetchError` 业务失败不重试，其余 `max_retries=2`）。格式按板块
`base_type` 推断：`audio` → `ba`，其他（video/mixed）→ `bv*+ba/b`。

**核心服务**：[media_fetch_service.py](../../../api/internal/service/media_fetch_service.py)
`MediaFetchService.import_document` 流程：

- `validate_url` 前置校验：仅 http/https；
- `_download` 直接 `import yt_dlp` 以库形态 `yt_dlp.YoutubeDL(opts).extract_info(url, download=True)`
  调用（**禁止拼接 CLI**），`prefer_subtitle=True` 时顺带拉取平台字幕
  （`writesubtitles`，langs=en/zh-Hans/zh-CN/zh，格式 vtt/srt）；
- **提取器白名单** `ALLOWED_EXTRACTORS = {"youtube","bilibili","vimeo","dailymotion","twitch"}`
  ——排除 generic 兜底（SSRF 防护），未命中实名提取器直接拒绝入库；
- `_respect_size_cap` 体积上限：分辨率/体积超标提前拒绝，`filesize` 缺失时回退
  `MEDIA_FETCH_MAX_BYTES_FALLBACK`（默认 512MB）；
- 主媒体经 `cos_service.upload_local_file` **流式上传保 key**（GB 级不进内存），分块算真实
  `sha3_256`（供去重），再手工建 `UploadFile` 记录；
- 经 `KnowledgeBaseService.create_document_from_upload_file` 建档（板块类型硬约束 + 配额校验 +
  **自动触发 L1 解析**），返回的 document 即素材记录；
- 平台字幕经 `upload_bytes` 建 `UploadFile` 记录，id 写入 `document.metadata_["subtitle_upload_file_id"]`。

**字幕优先（提取器增强）**：[knowledge_media_extractor_service.py](../../../api/internal/service/knowledge_media_extractor_service.py)
`_extract_video` 经 `_consume_subtitle_first` 优先消费平台字幕——读
`document.metadata_["subtitle_upload_file_id"]` 下载字幕文件，解析 vtt/srt 为与 ASR 同构的
cues，transcript Segment 的来源 `source=platform_subtitle`（省 ASR 转写成本）；无字幕或解析失败
则回退音轨 ASR（`source=audio_transcript`）。

**数据承载**：**无新增表 / 无新增配置表 / 无迁移**。主媒体与字幕均为 `UploadFile` 记录，关联信息
（`subtitle_upload_file_id`）承载于 `KnowledgeDocument.metadata_`（JSONB）。

**依赖**：`api/requirements.txt` 追加 `yt-dlp==2026.8.19`（版本钉版）。仅支持平台可**匿名抓取**
的内容，不做登录态 / Cookies 凭证托管。

> **接线审查**：入口 = 对话 `fetch_media` 工具 → `media_fetch_task.delay()` → `MediaFetchService.import_document`
> → `create_document_from_upload_file`（L1 触发）→ 字幕 id 落 `metadata_` 供 `_consume_subtitle_first` 消费。
> 任务在 `celery_app.py` `TASK_MODULES` + 显式 import 双重注册；工具在 `providers.yaml` 登记 + 挂载点受 admin 公共 AI 配置 `media_fetch` 开关门控。
> **封面未接入**：`cover_upload_file_id` / `writethumbnail` 在当前代码中均无实现（见
> [knowledge-base-product-form-design.md §5.3](../knowledge-base-product-form-design.md#53-素材获取外部媒体平台下载yt-dlp已落地kb-p6)）。

### 11.19 输入校验与命中分口径（2026-10-27）

#### 11.19.1 知识库名称：1..255 统一入口

`KnowledgeBaseService.normalize_base_name(raw)` 是名称的**单一校验入口**，创建与更新共用：

| 规则 | 行为 |
| --- | --- |
| trim 后为空 / 纯空白 | `ValidateErrorException`，字段错误 `name` |
| 含控制字符（`unicodedata.category == "Cc"`，如换行/制表符） | 拒绝 |
| 长度 > 255（`api/internal/model/knowledge.py::KNOWLEDGE_BASE_NAME_MAX_LENGTH`，对齐 `knowledge_base.name varchar(255)`） | 拒绝 |
| 返回值 | **归一化后的名称**，调用方必须用返回值落库（避免「校验 trim 后、落库写原文」口径分裂） |

- 所有建库路径（用户库/记忆库/系统库）都经过 `_create_base`，该校验在 `_create_base` 内统一执行；
- 更新走 `update_user_content_base`：先归一化，再用归一化名做同名去重（排除自身），最后把归一化名写入；
- schema 层 `CreateKnowledgeBaseReq` / `UpdateKnowledgeBaseReq` 的 `Length(max=...)` 同步引用同一常量（原为 100，已放宽到 255）。

#### 11.19.2 片段更新契约：`enabled` / `content`

`POST /space/knowledge-bases/<kb_id>/documents/<doc_id>/segments/<segment_id>`（实现见
`knowledge_mcp_routes.py`）请求体为**可选字段**，服务层 `KnowledgeBaseService.update_segment` 按以下契约处理：

| 字段 | 类型与校验 | 未提供时 |
| --- | --- | --- |
| `enabled` | 必须是布尔值（路由层额外接受字符串 `"true"/"false"/"1"/"0"` 并归一）；非布尔 → 400 `validate_error` | 不改动 |
| `content` | 必须是字符串；`strip()` 后不得为空；长度 ≤ 10000 字符；非字符串/空串/超长 → 400 | 不改动（**不会**被补成 `""` 清空） |

- 更新 `content` 时同步写 `character_count = len(content)`；
- 两个字段都未提供时直接返回原片段（幂等，不产生 UPDATE）；
- 历史缺陷：路由层构造 `is_enabled` 而服务读 `enabled` → `AttributeError`（必 500）；且 `content` 缺省被补成 `""`，只切启停会把内容清空。现已统一为 `enabled` / `content`，未提供字段传 `None`（`_req_optional` 保留 `False` 等假值，不用 `or` 合并）。

#### 11.19.3 空文件上传拒绝

0 字节素材会在落库前被拒绝，避免留下 `completed / 0 字符` 的「成功但永远为空」文档：

| 路径 | 校验点 |
| --- | --- |
| `POST .../documents/upload` | `_upload_stream_size(file)`：优先 `content_length`，否则 seek 到流末尾；**取不到大小按「未知」放行**，不误判为空 |
| 本机导入 `import_local_documents` | bridge `stat().size <= 0` → 拒绝（与本机导入同口径） |
| `create_document_from_upload_file`（分片/工具/媒体抓取共用建档） | `upload_file.size <= 0` → 拒绝 |

#### 11.19.4 召回测试命中分

召回测试响应（`_build_hit_result`）的 `score` 由 `KnowledgeBaseService.resolve_hit_score` 统一归一：

- 语义/混合命中：用向量相似度（有 rerank 时即 rerank 分）；
- **全文检索命中**：关键词精确命中但无向量距离，`retrieval_service` 该分支 metadata `score` 恒为 0；此时返回固定基础分 **`FULL_TEXT_HIT_BASE_SCORE = 0.5`**，避免「命中却 0 分」被误读为不相关；
- 缺失/非法分数按 0，不抛异常（响应组装不得因脏 metadata 中断）。



### 11.20 2026-12-15 全量修复与精确取用增强（已落地）

本节记录 2026-12-15 知识库系统全量盘点后的修复与精确检索增强，均以代码与真实环境冒烟验证为准。

**权限与边界（P0）**

- 用户端写/管理入口统一走 `KnowledgeBaseService.get_accessible_base()`：只允许本人 `user_content` / `user_memory` 库（system/tenant/project 一律 404），覆盖上传、分片、本机导入、分区、标签、`update_document`、`reparse_document`；标签与素材子资源先用 `ensure_document_in_base()` 校验文档属于该库（防跨库 IDOR）。
- `support._resolve_account()` 的无 token 回退仅允许公开只读路径：`/space/`、`/external-data-sources`、`/documents/`、`/tool-confirmations`、`/subtasks/`、`/storage/local/` 无 token 即使携带 `account_id` 也返回 401。
- 系统提示词库（`SYSTEM_PROMPT_LIBRARY_BASE_NAME`）从用户可读系统库列表、工具检索候选、`list_knowledge_bases` 排除；`_get_system_knowledge_context()` 注入上限 16000 字符（超限截断并记 warning）。
- 管理端系统知识库 4 个路由改用真实管理员身份（移除全零 UUID 假身份）；更新路由透传 `embedding_model_id`；建库工具创建后自动选择一个 embedding 模型（与用户端创建路由一致）。

**解析、上传与索引（P0）**

- 普通上传 / 分片完成 / 秒传 / 本机导入 / 成品入库统一经 `_dispatch_document_indexing()` 异步派发 `build_document_task`（无 Celery/无 app context 时同步回退），上传立即返回，前端文档列表与素材网格在 `waiting/pending/parsing/splitting/indexing` 状态时每 3s 轮询。
- 解析链修复：`KnowledgeMediaExtractorService` 导入 `FailException`、`_consume_subtitle_first(..., local_root=...)` 透传本机根；`MediaFetchService` 先落字幕 metadata 再建档解析；`KnowledgeIndexingService._parsing` 对 `storage_backend=desktop_local` 走 `read_local_kb_file`（读不到时给可读 FailException）。
- 向量写入失败显式化：`KnowledgeIndexingService` 异常/`KnowledgeVectorService.index_segment` 失败不再静默吞掉，文档落 `error` 可重试；`reparse_document` 修复错误导入并清理旧文本片段与向量后重建（避免重复片段/重复命中）。
- 召回测试默认 `hybrid`，请求 `score` 阈值真实转为 `RetrievalFilter(score_threshold)`；工具与工作流的 `default_score_threshold` 分别来自 App `retrieval_config.score` 与 workflow `retrieval_config_payload.score`。

**分区、标签与素材管理（P1）**

- 分区：`_resolve_document_partition` 支持显式 `partition_id` 归属校验与 `date_month`/`date_day` 自动建/取当前分区；上传、分片、秒传、本机导入接收 `partition_id`；新增 `POST /space/knowledge-bases/<kb>/documents/<doc>/update`（重命名 / 移动分区）；前端分区导航支持新建/删除分区（确认弹窗），文档列表上传区选择目标分区。
- 标签：`KnowledgeTagService.list_account_tags` / `create_account_tag`（同名幂等、名称校验），新增 `GET/POST /space/knowledge-bases/tags`；素材详情抽屉支持展示/添加/创建/移除标签；标签路由统一先校库与文档归属。
- 素材详情抽屉新增重命名、移动分区、重解析（仅 `error`/`waiting` 状态显示，与后端 `reparse_document` 契约一致），操作后 emit `updated` 刷新网格。
- 片段更新（`update_segment`）改 content 时重算 `keywords` 与 `token_count`；重建向量失败上抛可读错误。

**精确取用链路（2026-12-15 增强）**

小钰检索范围确认与精确定位链路：

1. `list_knowledge_bases` 确认可用库、类型、分区；`list_knowledge_base_documents`（按需）拿到素材清单。
2. `search_knowledge_base`：先用 `knowledge_base_id`（名称/UUID）锁定库，按需组合 `partition_id` / `media_types` / `tags` / `score_threshold` / `document_id` / `time_start` / `time_end` / `k` / `retrieval_strategy`；图片可用 `image_url` 以图搜图。
3. 命中返回结构化 JSON（文档名、片段 ID、分数、路线、起止秒、帧地址、场景序号、来源 scope），上层可按 `document_id` + 时间区间回查 `get_document_detail` / `segments` 精确取段。
4. 过滤一致性：向量/全文/编号/视觉四条路径共用同一 `RetrievalFilter`；编号 token（`REQ-011` 等）LIKE 路返回 canonical metadata（`knowledge_document_id` / `retrieval=code_token` / `source`），不再出现 `document_id` 丢失；全文分支用实际启用库 id 集合检索；混合检索只重排一次。

**外部同步与回收站（P0）**

- `ExternalDataSourceService.manual_sync` 按远端文档 key 幂等 upsert/删除：内容 hash 未变仅刷新 metadata；变化则先标 `processing`、删除旧段与向量、重建段、完成后写回 `sync_hash/sync_bytes` 与 `completed`（中途失败可自愈）；按净字节差 `consume_quota` / `release_usage`；同步状态显式提交。
- `recycle_bin_handlers` 知识库快照纳入 `KnowledgePartition`、`KnowledgeBaseTag`、每文档 `KnowledgeDocumentTag`；恢复重建分区/标签/文档；物理删除清理帧 `UploadFile`、分区与标签关联；purge 读取 `metadata_` 优先；删除外部同步文档按 owner 释放内容配额。

**已知边界 / 后续路线**

- tenant/project 知识库仍只有枚举与字段预留，未开放完整创建/管理链路。
- 文件中心×知识库融合尚未实现（架构评估见 §11.23）；查询改写/HyDE、图片 OCR 坐标、音频说话人分离、视频场景切分、多图关联、移动端独立知识库页已落地（§11.22）。
- 素材列表按处理状态/媒体类型筛选、管理端 UI 权限显隐细化、库级标签接线与管理端系统知识库上传校验已在第二批低风险补齐中落地（见 §11.21）。
- 知识库自动打标已落地为「建议→确认」模式（§11.22.8），非后台全自动写入。

### 11.21 2026-12-15 第二批低风险补齐（已落地）

- **素材列表筛选**：`GET /space/knowledge-bases/<uuid>/documents` 与 `GET /admin/system-knowledge/<uuid>/documents` 新增 `status` / `media_type` 查询参数（非法值返回 400 `validate_error`），服务层按 `KnowledgeDocument.status` / `media_type` 精确过滤。前端 `MaterialGrid`（素材网格/表格）和知识库文档列表页同步提供状态下拉与媒体类型下拉（URL query 驱动，翻页/搜索兼容）。
- **管理端权限显隐**：`AdminSystemKnowledgeView.vue` 按各自 RBAC 权限点分别控制——知识库写操作（建库/启停/编辑/删除/素材新建/上传/编辑/删除）用 `system_knowledge:write`；提示词页签可见性用 `prompt_template:read`，编辑/重置/启停用 `prompt_template:update`，删除用 `prompt_template:delete`；存储用量卡片与请求用 `storage:read`。`GET /admin/prompt-templates` 条目新增 `deletable` 字段（系统提示词库 YAML 来源为 true，`prompt_template` 表来源为 false），前端仅对可删条目显示删除按钮，避免固定 400 的死按钮。
- **管理端系统知识库上传校验**：`SystemKnowledgeService.upload_document_for_admin` 与用户端上传同口径——拒绝空文件、按板块类型校验扩展名（`_assert_media_type_allowed`），对象存储读流统一校验大小上限；文本新建/编辑在服务层校验名称与内容非空。系统知识库为平台资产（`account_id=None`），不计入用户账号配额，文件记录与体积统一计入管理端平台存储用量（`/admin/storage/usage` 的 cloud_knowledge）。
- **库级标签接线**：见 §11.7.4（板块级标签路由、列表/详情返回与卡片展示、编辑弹窗维护、`list_knowledge_bases` 输出）；素材打标与板块打标均校验标签归属当前账号（防跨账号标签挂载）。自动打标建议已于 2026-12-16 接入知识库（§11.22.8）。

### 11.22 2026-12-16 第二轮能力补齐（1–9 项全部落地）

本轮在 2026-12-15 全量修复基础上，交付评估清单中的 1–9 项；第 10 项 tenant/project 完整链路按用户要求暂不做；第 11 项文件中心×知识库融合仅做架构评估（见 §11.23）。全部能力均在真实容器环境（API + Celery + PostgreSQL/pgvector + 真实模型）冒烟通过。

#### 11.22.1 以图搜图 / 视觉向量真实可用性

- **修复三处真实断点**：① `VisualEmbeddingService._rank` 补回 `knowledge_document_id` / `content`，避免命中结果 doc_id 为空、score 恒 0；② pgvector 原生 SQL 返回的 embedding 是字符串，`list(row.embedding)` 会拆成字符导致余弦恒 0——新增 `_parse_pgvector` 解析字符串 / ndarray / list；③ 图片源文件纳入视觉向量索引：`KnowledgeMediaExtractorService._extract_image` 写入 `frame_url=upload_file.key`、`frame_is_source=True`、`scene_index=1`，`KnowledgeIndexingService._segment_visual_frame` 同时支持 video 帧与 image 源图，`_release_stale_frames` 跳过 `frame_is_source` 的源文件。
- **入口**：图片上传解析完成后由索引链路自动写入 `video_visual_embedding`；检索入口 `search_knowledge_base(image_url=...)` / `RetrievalService.search_in_knowledge_base` 视觉补充召回。
- **真实冒烟**：上传含 OCR 文本的 PNG，视觉向量数量 = 1；以图搜图命中同一文档 `retrieval=visual_image`、相似度 ≈ 1.0。

#### 11.22.2 embedding 批量编码与查询缓存

- `EmbeddingsService.embed_query_cached(query, model_id=None)`：Redis 缓存 key `kb_embed_query:v1:{model_scope}:{dimension}:{sha256}`，TTL 3600s；Redis 异常 fail-open 回退实时编码，不阻断检索。
- `EmbeddingsService.embed_documents_with_model(texts, model_id=None)`：批量 `embed_documents`，无批量能力时回退逐条。
- `KnowledgeVectorService.index_segments(segments, knowledge_base)`：批量编码 + `executemany` 写向量 + 单事务提交，异常 rollback 上抛；索引构建改走批量写入（逐段回退保留）。`KnowledgeVectorService.search` 优先使用 `embed_query_cached`。
- 真实冒烟确认查询缓存 key 写入（Redis 计数 2）。

#### 11.22.3 视频场景切分

- `internal/core/vision/vision_invoke.py::detect_scene_cuts(video_path, threshold=0.25, timeout=0.0)`：复用 `internal/core/video/ffmpeg_style.py` 的场景探测命令与解析，经 `process_runner` 执行（进程组超时杀树）；超时/异常返回 `[]`，由调用方回退时间片规划。
- `internal/core/vision/timeline_planning.py`：新增 `SCENE_MIN_SHOT_SEC=1.0`、`SCENE_MAX_SHOTS=60` 与 `plan_scene_a_shots(frames, cut_times, ...)`（切点过滤、短镜头合并、超上限合并、空镜头并入前一镜头）；`build_timeline_plan(cues, frames, scene_cuts=None, duration_sec=0.0)` 在无 ASR cues 且存在有效切点时优先产出 `scene_shot` 锚点，否则回退 `time_slot`。
- 片段 metadata 新增 `scene_index`、`boundary_source`（`ffmpeg_scene`/`speech_sentence`/`time_slot`）；L2 区间密抽仍按命中时间窗口 0.5s/帧，未改为按场景切点选帧。
- 真实冒烟：合成两段纯色拼接视频识别出切点 `[2.0]`。

#### 11.22.4 移动端独立知识库页

- 新增 `ui/src/mobile/MobileKnowledge.vue`（知识库列表、搜索、分页、新建弹窗）与 `MobileKnowledgeDetail.vue`（详情、搜索、媒体类型/状态/分区筛选、分页、上传、文档详情、切换库、预览/删除/重解析、处理中轮询）。
- 路由（`ui/src/router/index.ts`）：`/m/knowledge`（`mobile-knowledge`）、`/m/knowledge/:dataset_id`（`mobile-knowledge-detail`）；`MobileMine.vue` 服务分组新增「知识库」入口；i18n 中英文同步新增 `mobile.mine.knowledge` 与 `mobile.knowledge.*`。
- 复用既有后端 API（`getKnowledgeBasesWithPage` / `createKnowledgeBase` / 文档列表/上传/分片/删除/重解析/分区），不新建移动端专用接口。

#### 11.22.5 查询改写 / HyDE

- 新增公共 AI 功能 `knowledge_query_rewrite`（`PublicAIFeatureService._BUILTIN_FEATURES`，category `general`，model_type `chat`，fallback_tier `1`，billable `false`）：默认随功能开关启用，未显式绑定时按 fallback_tier 回退；管理员可在 admin 关闭或绑定专用模型。
- 提示词：`api/internal/core/prompts/general/knowledge_query_rewrite.yaml`（`knowledge_query_rewrite`）与 `knowledge_hyde.yaml`（`knowledge_hyde`），已在 `prompts/index.yaml` 登记。
- `internal/service/knowledge_query_rewriter.py`：`available()` / `rewrite()` / `hyde()`；单次超时 8s、线程池背压（inflight 上限 4），异常/超时/空结果 fail-open 返回 `None`。
- `RetrievalService.search_in_knowledge_base(..., _allow_query_expansion=True)`：仅在原始检索**零命中**时触发；跳过条件为查询长度 < 2、`full_text` 策略、含代码编号 token、带 `document_id`/`time_start`/`time_end` 过滤；先 rewrite，仍无命中再 hyde；命中结果 metadata 标记 `query_expansion` / `expanded_query`，`layered_search` 透传；递归调用关闭扩展避免循环。
- 真实冒烟：真实模型可返回 rewrite / hyde 结果；慢模型单次可能触及 8s 超时并 fail-open 跳过。

#### 11.22.6 音频说话人分离

- 新增 `internal/core/audio/diarization.py::assign_speakers_to_cues(source_path, cues, threshold=0.84, max_speakers=8)`：ffmpeg 抽 16k 单声道 WAV → numpy 声学特征（25ms 帧/10ms hop、24 个对数频带 + 谱质心、L2 归一化）→ 余弦在线聚类 → 写 `speaker_index`（1 起）与 `speaker="speaker_N"`；已有 speaker 的 cues 不覆盖；任一步失败返回原 cues（fail-open）。属**本地声学启发式聚类**，非云端说话人分离模型。
- `AudioService._normalize_segments` 保留供应商 `speaker`/`speaker_id`/`speaker_index`；解析产物音频/视频转写 metadata 增加 `speaker_count`，时间线锚点与片段 metadata 透传 `speaker`/`speaker_index`。
- 检索链路：`_enrich_document_metadata`、`layered_search`、工具 `raw_hits`、片段列表响应均透传 `speaker`/`speaker_index`；`MaterialDetailDrawer.vue` 分段显示说话人标签。
- 真实冒烟：合成双音调 WAV 正确分为 `speaker_1` / `speaker_2`。

#### 11.22.7 图片 OCR 坐标（bbox / layout）

- 新增 `internal/core/ocr/ocr_engine.py::extract_ocr_layout(image_path)`：基于本地 `rapidocr-onnxruntime`（RapidOCR，惰性单例 + 锁），输出 `{width, height, coordinate_system: "pixel_xyxy", blocks: [{text, score, box, box_norm, polygon}], text}`；单图最多保留 80 块，失败返回 `None`。依赖写入 `api/requirements.txt`（`pillow==11.1.0`、`rapidocr-onnxruntime==1.4.4`），部署镜像需按 requirements 安装。
- `KnowledgeMediaExtractorService._extract_image` 将视觉摘要与 OCR 文本合并入片段内容，并写入 `ocr_blocks` / `ocr_text` / `image_width` / `image_height` / `ocr_coordinate_system`；检索 metadata、工具命中、片段响应与 `_enrich_segment_previews` 均透传；`MaterialDetailDrawer.vue` 图片片段按 `box_norm` 百分比渲染 OCR 命中框。
- 真实冒烟：上传含 “SPRING SALE” 的 PNG 解析出 1 个 OCR block、宽度 560，文本检索命中该片段。

#### 11.22.8 知识库自动打标（建议→确认）

- 提示词 `api/internal/core/prompts/general/knowledge_auto_tag.yaml`（`knowledge_auto_tag_prompt`）；`KnowledgeTagService.suggest_document_tags(document_id, account_id, max_tags=3)` 复用 `tag_assignment` 公共 AI feature，读文档前 3 段内容摘要，从账号已有标签中匹配给出建议；模型/prompt 不可用时返回可读 `FailException`（“自动打标暂不可用/提示词未就绪”）。
- 路由 `POST /space/knowledge-bases/<kb>/documents/<doc>/tags/suggest`（body `{apply: bool}`）：先校验库与文档归属，`apply=true` 时逐个写 `knowledge_document_tag`，返回 `{suggestions, applied}`。
- 前端素材详情抽屉新增「自动打标」按钮、推荐标签区与「全部添加」；无建议时提示。**当前为用户手动触发的建议确认，不是后台自动写入**。
- 真实冒烟：真实模型建议标签「海报」，apply=true 成功写入。

#### 11.22.9 多图关联（图片组）

- 新增表 `knowledge_image_group` / `knowledge_image_group_item`（模型 `KnowledgeImageGroup` / `KnowledgeImageGroupItem`，迁移 `a6b7c8d9e0f1_add_knowledge_image_group.py`，`down_revision=b4c5d6e7f8a9`，已应用）。
- 服务 `KnowledgeImageGroupService`：组 CRUD、组内条目增删（仅允许同账号同库图片文档、加入幂等、自动排序、移除时清封面）、文档所属组查询；路由均挂 `/space/knowledge-bases/<kb>/image-groups...`（创建/更新/删除/条目列表/加图/移除/按文档查组）。
- 文档列表 `GET /space/knowledge-bases/<kb>/documents` 新增 `image_group_id` 筛选（非法 UUID 返回 400 `validate_error`）。
- 检索：`RetrievalFilter.image_group_id` → `search_in_knowledge_base` 解析图片组文档集合并与标签/文档过滤求交（fail closed），同时约束视觉召回范围；工具 `search_knowledge_base` 新增 `image_group_id` 入参；命中结果 enriched `image_groups: [{id, name}]`；`list_knowledge_bases` 输出 `image_groups`。
- 前端：`MaterialDetailDrawer.vue` 图片素材支持查看/移除所属图片组、加入已有组或新建组并加入；`MaterialGrid.vue` 支持按图片组筛选；i18n 中英文同步。
- 真实冒烟：创建图片组、加入两张图片、列表/文档筛选/工具按图片组检索（命中结果带组信息）/`list_knowledge_bases` 返回组、删除组全链路通过。

#### 11.22.10 验证与边界

- **后端测试**：知识库相关 501 项测试通过（含新增 audio/ocr/scene/query_rewriter/image_group/tag/routes 测试）。
- **前端测试**：相关 11 个测试文件 78 项通过（i18n parity / public AI feature keys / prompt categories / route names / mobile shell / MobileKnowledge / MobileKnowledgeDetail / MaterialGrid / MaterialDetailDrawer 等）。
- **真实冒烟**（临时账号定向清理）：场景切点、说话人分离、查询改写可用性、图片上传与 OCR 坐标、源图视觉向量、以图搜图、文本检索 OCR 内容、embedding 缓存、图片组 CRUD/筛选/工具检索/列表输出、自动打标建议与 apply、删除图片组——**全部 PASS**。
- **API 契约**：重新生成并 `check` 通过（837 routes / 377 schemas）。
- **边界**：查询改写依赖公共 AI 功能开关与可用模型，慢模型会 8s 超时 fail-open；说话人分离为本地声学聚类，效果受音质与话轮重叠影响，不等同云端 diarization；OCR 依赖本地 RapidOCR/ONNX Runtime（需按 `requirements.txt` 安装）；自动打标需用户点击并确认；多图关联仅追加组关系，不改变文档解析/检索主语义。

### 11.23 文件中心 × 知识库融合：一期/二期/三期补强已落地（2026-12-17）

**结论：不合并三张表，以 `UploadFile` 为唯一物理主干，文件中心与知识库各自保留为一个语义层。**

| 层 | 承担职责 | 核心对象 |
| --- | --- | --- |
| 物理主干（唯一权威） | 对象 key、实际字节、存储后端、大小/哈希、配额计数、回收站物理清理 | `upload_file` |
| 组织/版本/产物层 | 账号目录树、展示名、来源、组织关系、编辑后的双快照版本（`original_upload_file_id`）与本机文件中心 | `file_center_entry` + `FileCenterService` |
| 知识化/检索层 | 解析档位、片段/向量、分区、标签、媒体类型、视觉向量、检索过滤 | `knowledge_base` / `knowledge_document` / `knowledge_segment` + 知识库服务 |

**本轮落地（一期 + 二期，均已真实环境冒烟）**

- **统一引用保护**：`api/internal/service/upload_file_service.py::collect_upload_file_references` 统查 `FileCenterEntry.upload_file_id` / `original_upload_file_id` / `KnowledgeDocument.upload_file_id`；文件中心删除、隐藏原始版本清理、中间版本清理、知识库删除引用判断与回收站物理删除复查全部走该入口（回收站销毁前仍被引用则跳过物理销毁）。
- **统一资产视图**：`GET /space/files/all` 支持 `source` 筛选（all/upload/knowledge/artifact/render），聚合整理记录与未入树的知识库素材（按 `upload_file_id` 去重、服务端分页/搜索）；返回 `organized` / `read_only` / `knowledge_references` / `in_my_assets`；目录节点同样返回引用列表与原始版本 ID。前端「全部文件」显示来源筛选、知识来源只读卡片（点击跳转知识库详情）、知识库引用标签与小钰可检索标签。
- **加入知识库**：`GET /space/files/<entry_id>/knowledge-options` 列出可加入的个人知识库（排除系统托管库），`POST /space/files/<entry_id>/add-to-knowledge-base` 复用 `KnowledgeBaseService.create_document_from_upload_file`（`source_type=file_center`、同库幂等、跨库需 `confirm_duplicate=true`、不复制文件、不重复扣配额）；前端弹窗选库、同库置灰、跨库二次确认。
- **版本过期与最新版重新解析**：知识库文档列表/详情返回 `upload_file_id` / `source_type` / `source_entry_id` / `source_outdated` / `source_latest_upload_file_id`；`reparse_document` 对过期完成文档允许切到最新 `upload_file_id` 后重跑索引，旧中间版本无引用时清理，原始快照被引用时保留；素材详情提供来源标签、「在文件中心查看」、过期警示与「用最新版重新解析」按钮，网格/表格显示「源文件已更新」。
- **「我的资产」**：新增系统托管库（`created_from=my_assets`，每账号唯一，`knowledge_base_my_assets_uniq` 部分唯一索引通过迁移 `f9c8b7a6d5e4` 落地；同时补 `file_center_entry.original_upload_file_id` 与 `knowledge_document.upload_file_id` 索引）；`FileCenterService.save_generated_asset` / `save_artifact` 通过 `_auto_ingest_artifact` 调用 `KnowledgeBaseService.store_generated_artifact` 复用同一 `UploadFile` 自动建知识档案并索引；知识库列表/详情返回 `created_from` / `enabled` / `system_managed` / `auto_collect_artifacts`，前端卡片内置「自动收录小钰产物」「参与小钰检索」开关并隐藏系统库删除入口。
- **删除规则**：文件中心删除节点若仍被知识库引用只移除组织层，源文件与知识文档保留（弹窗说明「仅移除整理记录」）；知识库删除文档时仍被文件中心/其他文档引用则保留源文件；最后一个引用移除时源文件进回收站；来源只读条目不能直接改删。

**验证**：`test_fusion_file_center_kb.py` 5 项集成测试、`test_file_center_routes.py` 9 项路由测试通过；真实容器 HTTP 冒烟全链 PASS；API 契约 839 routes / 377 schemas check OK；前端 `vue-tsc` 通过、7 文件 48 tests 通过、主端/移动端构建守门通过。实施记录归档于 `docs/archive/superpowers-plans/2026-12-16-file-center-knowledge-fusion-implementation.md`。

**剩余补齐（2026-12-17 已落地）**：① 统一资产关联门面 `UploadFileService.collect_asset_profiles` 一次聚合「物理文件 → 整理记录/原始快照/知识引用/我的资产」状态，文件中心与知识库来源过期检测共用同一份关联结果（配套迁移 `f9c8b7a6d5e4` 的 `file_center_entry(original_upload_file_id)` / `knowledge_document(upload_file_id)` 查询索引）；② 跨知识库解析复用：`KnowledgeIndexingService._reuse_text_segments` / `_reuse_media_segments` 在同一 `upload_file_id` 已有 completed 知识文档时直接复用其解析产物（文本片段/多模态片段），新知识文档仅重新建段与向量索引；共享帧在重新解析与回收站删除/销毁时受引用检查保护；③ 统一上传策略 `UploadPolicyService`：文件名统一规范（去路径/控制字符/保留扩展名截断）、扩展名白名单统一（去重 Cos/Local 的重复实现）、单文件大小上限按账号套餐权益解析（直传额外受 `MAX_DIRECT_UPLOAD_BYTES` 硬顶约束；文件中心/知识库/分片三条入口共用同一策略并在解析 multipart 前校验）；④ 「我的资产」历史产物回填：`KnowledgeBaseService.backfill_my_assets` + `POST /space/knowledge-bases/<uuid>/backfill-artifacts`（幂等，用户手动触发且不受自动收录开关影响），知识库卡片增加「回填历史产物」入口。

**仍保持的安全/产品边界（不是待办）**：不合并 `upload_file` / `file_center_entry` / `knowledge_document` 三表、不复制物理文件、不重复扣配额；文件中心不改写来源为知识库的只读条目；管理端系统知识库不进入用户文件中心；上传文件名规范化已统一，但文件中心展示名与知识库文档名仍分层独立（改名互不静默联动）。

---

## 12. 存储位置（云端 / 本机）标识与切换（2026-10-17 补全用户端）

`knowledge_base.storage_location`（`cloud` / `local`，迁移 `e585dc8a32c1`）标记该库内容
落在何处：**local = 用户自己的电脑**（内容存本机、需桌面客户端在线访问与处理；
素材下载/渲染/产物落盘等链路依赖桌面端，见 §11 的本机执行约定）。

| 环节 | 状态 |
| --- | --- |
| 数据与写路径 | ✓ 表字段 + 创建（`create_user_content_base(storage_location=…)`）/ 更新（**建后可变**） |
| 读路径 | ✓ `GetKnowledgeBaseResp` / `GetKnowledgeBasesWithPageResp` 返回该字段 |
| 用户端 UI | ✓ 知识库列表卡片「本机 / 云端」徽标（本机=warning 色 + tooltip「内容存在你自己的电脑上（需桌面客户端在线访问）」）；创建/编辑弹窗「存储位置」单选 + 语义说明文案 |
| 切换语义 | **只影响后续新内容落点，不搬动已有文件**（切到本机后旧云端文件仍在云端；切回云端后本地文件需用户自行处理）——service 注释同口径 |

**断链修复记录（2026-10-17）**：service 层早已支持 `storage_location`，但
**创建/更新路由的 `SimpleNamespace` 漏透传该字段** → 建「本机」库静默落成 `cloud`
（与「任务完成前的接线审查」的"中间层丢字段"同型失效）；同时两个 Resp schema 未声明
该字段、前端模型与界面零实现（用户端完全看不到、也不能选）。本次一并补齐：
路由透传 + Resp 返回 + 前端模型（含请求类型）/列表徽标/创建与编辑弹窗/切换说明，
并以真实链路验收（创建 local → 列表 local → 切换 cloud → 详情 cloud；弹窗回填
local + 说明文案渲染）。
### 12.1 设备归属与可见性（2026-10-17 用户设计，同一批落地）

**语义**（用户原话归纳）：本地知识库 = **设备私有**——「换了设备之后就应该看不到了」；
云端库全设备可见；**但**「在其他设备上控制当前设备工作时，Agent 是可以正常看见这些东西的」
（手机端对本机下指令，小钰能找到本机内容）。

| 维度 | 规则 | 实现 |
| --- | --- | --- |
| 数据 | `knowledge_base.local_device_id`（归属设备，空=遗留/云端）+ `local_root`（自定义目录）+ 索引 `local_device_id` | 迁移 `b7d1e2f3a4c5` |
| 设备身份 | 桌面壳把 `deviceId` 注入 `window.__DESKTOP_CONFIG__`（`toDesktopConfig`）；前端所有请求带 **`X-Device-Id`** 头（`utils/request.ts` 三处 header 构造；取值收敛 `config.getDesktopDeviceId()` 单一权威） | web/手机无本机身份 ⇒ 无此头 |
| UI 可见性 | **列表**：`storage_location != local OR local_device_id == 请求设备`（**空设备不放行任何本地库**——含归属为空的遗留库，防 `== ''` 误匹配）；**单库任意路径**：`before_request` 中间件按 `/space/knowledge-bases/<uuid>` 匹配 → 本地库设备不匹配即 404（不泄漏存在性） | `list_user_content_bases(requester_device_id=…)`；`_guard_kb_local_visibility` |
| 创建 | 本机库**必须**带本机身份（`X-Device-Id` 为空 → 400「需在桌面客户端创建」）；归属设备=创建方设备；`local_root` 可选（桌面目录对话框，空=默认根） | 创建路由 + `local_device_id/local_root` 透传（service `_create_base` 落库） |
| **Agent 视角** | **不经 HTTP**（工具/检索直查 service）——**跨设备可访问**：手机端会话绑定目标设备后，小钰能列出/检索/处理该设备的本地库与文件（bridge 按会话设备解析，`resolve_desktop_bridge(device_id=…)` 不回退） | 这正是「UI 过滤 vs Agent 可达」的分层——**刻意不做服务层全局限** |
| 遗留数据 | 上线前的本地库（无归属）一次性回填为该账号**最近在线设备**；账号无设备记录则保持空（此后一律不可见，安全默认） | 迁移 `c8e2f3a4b5d6` |
| 库级目录 | 落盘/读写以 `local_root` 为根：`resolve_local_kb_root(explicit_root=…)` 优先返回自定义根；bridge 的 read/delete 以 `payload.root`（缺省默认根）做**越界校验**——本地库文件永不越出其根 | `local_kb_storage_service`；调用方（渲染 persist_dir、资产清理）传 `base.local_root` |

**端到端验收矩阵（真实 API，2026-10-17）**：web（无头）建本机库 → 拒绝；桌面设备建（带自定义目录）→ 成功且落库；桌面列表可见 2 个本机库 / web 列表可见 **0**；web 详情 **404** / 桌面详情 200；回填后老库对桌面可见、对 web 不可见。


### 12.2 本机知识库用户导入（2026-10-21）

**边界**：Web 端上传只支持云端库（本地库在 Web 不可见）；本机库的用户文件只能在桌面客户端导入，
且**不经过服务端字节中转**。

| 环节 | 实现 |
| --- | --- |
| 桌面端 | `pickFiles` 选择文件 → `copyLocalKbFile` 复制到 `local_root/知识库/<kb_id>/`（缺省用默认根）→ 拿到最终路径 |
| 服务端 | `POST /space/knowledge-bases/<id>/documents/local-import`（`paths[]` + `X-Device-Id`）→ `KnowledgeBaseService.import_local_documents`：bridge `stat` 校验存在/大小 → 建 `UploadFile(storage_backend='desktop_local', device_id, key=路径)` + `KnowledgeDocument`（metadata 含 `local_root/device_id/local_path`）→ 触发索引 |
| 配额 | **不调用 `StorageQuotaService`**；本机文件不占云端容量 |
| 读取/解析 | `KnowledgeMediaExtractorService._download_to` 对 `desktop_local` 经 bridge 读取，并透传 `local_root`（修复自定义目录必然越界的问题） |
| 直传拦截 | `upload_document` 与分片上传的 `assert_upload_allowed` 对 `storage_location=local` 明确拒绝，避免“本机库上传却落云端并扣配额” |
| 详情字段 | `GetKnowledgeBaseResp` / 列表返回 `local_root`，桌面端据此决定复制目标 |
| 设备归属 | 本机库必须有 `local_device_id`；导入时设备不匹配直接拒绝 |

**前端**：知识库文档页对 `storage_location=local` 显示“从本机导入”（桌面环境可用），云端库保持“添加文件”
普通上传；导入成功后刷新文档列表与知识库详情。
