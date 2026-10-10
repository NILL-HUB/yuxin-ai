# 搜索供应商联邦接入与智能路由（方案设计，待评审）

> 状态：**两步方案已全部落地（2026-10-10 第二轮）**。
> **第一步「按次计价能力」（含模态模型同受益）已落地**：`model_pool_config` 新增
> `price_per_call`/`cost_per_call`（迁移 `7c1d9e4f2a3b`）、`billing_usage_event` 新增
> `quantity`/`unit`；`PricingEngine` 按次分支（`billing_basis='per_call'`，Decimal 计算防浮点进位）；
> `CreditService.consume_units`（抽公共扣费内核 `_consume_units_core`，消息扣费与按次扣费共用）。
> **第二步「搜索纳入模型池」已落地**：6 家搜索供应商行 seed（`model_type='web_search'`，
> 统一售价 0.02 元/次、成本差异化）；凭证迁入 KEY 池（`model_key_config`，额度/熔断/轮换复用）；
> `web_search` 重构为「模型池候选 + KEY 池取 key + 附执行适配器」；`web_search` feature 注册
> （billable=True，用户承担）；既有 BOCHA key 已由 `scripts/migrate_search_credentials.py` 迁移；
> 工具凭证页签的搜索键路径已清理（`web_tools` 无凭证需求）。
> **仍待做**：8 个模态模型的按次价格**数值**待运营定档（能力已就绪，配价即计费）；
> 前端模型表单已加按次价格输入；百度/火山/腾讯云三家实装（端点/鉴权已调研，见 §1.2）。
>
> **首轮落地（保留）**：① 凭证统一收敛（加解密原语公开化、5 个 service 迁移、占位符凭证不再外发）；
> ② 博查接入并端到端实测通过；③ 搜索 provider 注册表 + 质量等级降级链；④ 凭证键硬编码收敛。
> ⚠️ **第二轮重新评估（2026-10-10，用户纠正后）**：原「独立 `search_provider_config` 表 +
> `ProviderQuotaGuard`」方案**作废**（§4/§6/§7 已加指针），改为「按次计价作为模型池一等能力 +
> 搜索纳入模型池」；实测发现 8 个模态模型（图片/视频/TTS/ASR/OCR）此前**完全不计费**
> （无按次价格字段、价格列全为 0、调用链无计费）——本轮已补齐能力（价格待定档）。
> 触发：用户要求「接入博查、百度、方舟、腾讯云，全部重构为 admin 端管理控制，清理硬编码配置项，
> 做好智能轮换路由：优先消耗所有可用供应商的免费额度，再进入主力付费供应商，前提是保证搜索质量」；
> 以及「搜索费用应由用户承担」「按次计费是模型池本来就该有的能力（视频/图片生成模型都是按次）」。

## 一、核查结论（2026-10-10 实测）

### 1.1 腾讯云产品已核实存在

**联网搜索 API（Web Search API, wsa）**，别名「元宝搜索」：

- 请求域名：`wsa.tencentcloudapi.com`，Action `SearchPro`，Version `2025-05-08`，Region 不传；
- 鉴权：腾讯云标准 TC3-HMAC-SHA256（云 API 密钥），**无独立 API Key**；
- 参数：`Query`（必填）、`Mode`（0 自然/1 VR 卡/2 混合）、`Site`、`Cnt`（10~50）、`Industry`（gov/news/acad/finance）、`Freshness`（dN/mN/yN/日期区间）；
- 返回：`Pages` JSON 数组，含 `title/date/url/passage/content/site/score/authority_level/pics/favicon/deeplinks`；`Version` 标识 lite/standard/flagship；
- 定价：**极速版 14 元/千次、标准版 20 元/千次、旗舰版 26 元/千次**（旗舰版仅企业）；按量后付费 + 资源包；免费额度未公示，需控制台确认；
- 能力：300ms 返回、分钟级更新、腾讯内容生态（元宝同源）、大模型友好（自动去噪、省 token）。

**实测（用用户提供的密钥）**：签名与调用方式验证通过，返回业务错误
`ResourceNotFound: 服务未开通，请联系主账号开通服务。` —— **产品存在、密钥有效、但账号未开通该服务**。
调用方式已验证可用：`CommonClient("wsa", "2025-05-08", cred, "", profile=cp).call("SearchPro", {...})`
（SDK `tencentcloud-sdk-python-scf` 已含 `common` 模块，无需新增依赖）。

### 1.2 四家供应商接入规范

| 供应商 | 端点 | 鉴权 | 关键参数 | 返回字段 | 价格 | 免费额度 |
|---|---|---|---|---|---|---|
| **博查 Bocha** | `POST https://api.bochaai.com/v1/web-search` | `Bearer <API_KEY>` | `query` / `count`(≤50,默认10) / `freshness` / `summary` | `data.webPages.value[]`：title/url/snippet/summary/siteName/dateLastCrawled | 0.0036 元/次 ⚠️二手来源 | 新用户 1000 次；DeepResearch 扶持计划最高 100 万次 |
| **百度千帆** | `POST https://qianfan.baidubce.com/v2/ai_search/web_search` | `Bearer <API_KEY>` | `messages`（单轮，**content ≤72 字符，汉字按 2 计**）/ `resource_type_filter` / `edition`(standard/turbo) / `search_recency_filter` | `references[]`：title/url/snippet/content/date/website/type/web_extensions | 0.036 元/次 | **每月 1500 次，按天发放（每日 100）** |
| **火山豆包搜索** | 方舟 OpenAPI（**端点待实施时在控制台/API Explorer 确认**） | 火山签名（AK/SK）或方舟 API Key | 站内过滤/时间范围/内容类型/是否取正文 | 标题/来源站点/原始URL/发布+更新时间/摘要/正文/Markdown/权威等级/图片/结构化卡片 | 按量 ≈0.02 元/次；套餐折算最低 ≈0.005 元/次 | **每月 500 次**（Custom/Global 共享；Custom 支持月卡） |
| **腾讯云 wsa** | `POST wsa.tencentcloudapi.com` | TC3-HMAC-SHA256 | `Query` / `Mode` / `Site` / `Cnt` / `Industry` / `Freshness`（极速版不支持 Mode/Cnt/Industry） | `Pages[]`：title/date/url/passage/content/site/score/authority_level | 极速 14 / 标准 20 / 旗舰 26 元/千次 | 未公示（需开通后确认） |

**备选（不接入，仅登记）**：智谱 Web Search（std 0.01/次，无免费额度，实测质量一般）；火山方舟「联网内容插件」
（4 元/千次、月免 2 万次，但形态绑定 bot/Responses API，**不返回独立 URL 列表给程序**，不适合本工具）。

### 1.3 质量基线（第三方 2026 实测 + 官方数据）

- 中文时效排序：**博查 > 百度智能搜索 > Tavily > Exa**；
- 国内直连连通性：博查稳定；Tavily 偶波动；**DuckDuckGo / Google CSE / Jina 全部超时**（当前兜底通道在国内生产不可用）；
- 各家质量等级见 §5.2 默认表。

## 二、前置条件（需用户操作，无法由代码替代）

1. **腾讯云**：控制台开通「联网搜索 API」（wsa）服务；确认开通版本（极速/标准）与免费额度；
   **建议在开通后轮换本次对话中暴露的 SecretId/SecretKey**。
2. **博查**：注册 open.bochaai.com 获取 API Key；可申请 DeepResearch 扶持计划（100 万次）。
3. **百度千帆**：在千帆控制台创建应用获取 API Key（需「百度搜索」组件权限）。
4. **火山方舟**：确认使用「豆包搜索」独立服务（非联网内容插件），获取 AK/SK 或 API Key；
   实施时同步确认 OpenAPI 端点与 Action。
5. 以上密钥由用户在 admin 凭证页签录入（加密入库），**不写入代码、不写入 .env、不提交 git**。

## 三、目标架构

```
web_search 工具（api/internal/core/tools/builtin_tools/providers/web_tools/web_search.py）
      │  调用（query, count）
      ▼
SearchRouter（新增 api/internal/core/tools/builtin_tools/providers/web_tools/search_router.py）
      │  ① 候选集 = adapter 注册表 ∩ admin 启用 ∩ 凭证齐备 ∩ 质量≥底线
      │  ② 分层排序：免费额度未耗尽层 → 付费层（详见 §6）
      │  ③ 逐个尝试（沿用现有 None=不可用 的降级语义），成功即返回
      │  ④ 成功调用后记账（额度 +1，跨周期自动重置）
      ▼
Adapter 注册表（代码，能力层，单一权威）
      bocha / baidu_qianfan / volc_doubao / tencent_wsa        ← 本次新增
      tavily / exa / serpapi / brave / ddgs                     ← 既有 5 家改造为 adapter
```

**分层原则（呼应「轮胎 vs 补丁」）**：

- **能力留在代码**：每家的请求构造、鉴权（Bearer / TC3 签名）、字段归一化 → adapter（代码无法配置化，属必要能力）；
- **策略全进 admin**：启用开关、质量等级、优先级、免费额度（上限+周期）、付费单价 → `search_provider_config` 表；
- **凭证复用既有体系**：仍走 `builtin_tool_provider.credentials`（加密入口 `tool_credential_encryptor` 不变），
  新键名见下表，admin 凭证页签自动出现（`PROVIDER_CREDENTIAL_KEYS` 由 adapter 元数据派生，删除硬编码 dict）。

新增凭证键：

| provider | 凭证键 |
|---|---|
| bocha | `BOCHA_API_KEY` |
| baidu_qianfan | `QIANFAN_API_KEY` |
| volc_doubao | `VOLC_SEARCH_ACCESS_KEY` + `VOLC_SEARCH_SECRET_KEY`（若确认为 API Key 形态则改用 `VOLC_SEARCH_API_KEY`） |
| tencent_wsa | `TENCENT_WSA_SECRET_ID` + `TENCENT_WSA_SECRET_KEY` |

## 四、数据模型

> ⚠️ **本节方案已被 §11.1 重新评估修正（2026-10-10 第二轮）**：独立表 `search_provider_config`
> **作废**，改为「搜索纳入模型池（`model_type='web_search'`）+ 按次计价字段」，额度/熔断复用
> `model_key_config`（KEY 池）。本节 DDL 保留作历史决策记录，不再实施；以 §11.3 为准。

### 4.1 新表 `search_provider_config`

```sql
CREATE TABLE search_provider_config (
    id                 UUID        NOT NULL DEFAULT uuid_generate_v4(),
    provider           VARCHAR(64) NOT NULL,                                   -- 与 adapter name 对齐
    enabled            BOOLEAN     NOT NULL DEFAULT TRUE,
    quality_tier       NUMERIC(3,1) NOT NULL DEFAULT 3.0,                      -- 质量等级 0~5，路由硬约束
    priority           INTEGER     NOT NULL DEFAULT 0,                          -- 同层同级时的次序（越大越先）
    quota_limit        INTEGER     NOT NULL DEFAULT 0,                          -- 免费额度上限（0=无免费额度）
    quota_period       VARCHAR(16) NOT NULL DEFAULT 'monthly',                  -- daily / monthly / total
    quota_used         INTEGER     NOT NULL DEFAULT 0,
    quota_window_key   VARCHAR(32) NOT NULL DEFAULT '',                         -- 如 '2026-10' / '2026-10-10' / 'total'
    paid_price_per_call NUMERIC(12,6) NOT NULL DEFAULT 0,                       -- 元/次，用于付费层排序与成本展示
    created_at         TIMESTAMP   NOT NULL DEFAULT CURRENT_TIMESTAMP(0),
    updated_at         TIMESTAMP   NOT NULL DEFAULT CURRENT_TIMESTAMP(0),
    CONSTRAINT pk_search_provider_config_id PRIMARY KEY (id)
);
CREATE UNIQUE INDEX uq_search_provider_config_provider_idx ON search_provider_config (provider);
```

- 迁移：`down_revision = '0f1e2d3c4b5a'`（当前单 head，已确认 git 跟踪）；
  新 `revision` id 全局唯一（实施前用 `api/internal/migration/graph_guard.py` 校验四项检测）；
- 启动 seed：`SearchProviderPolicyService.ensure_defaults()`（对齐 `StorageConfigService.ensure_default_config()` 范式）；
- **只增不删的处理**：seed 只补行不删行；adapter 下线时写迁移清理对应行（呼应 AGENTS.md 规则）。

### 4.2 写入与读取路径（防断链自检）

| 路径 | 实现点 |
|---|---|
| 写入：admin 改策略 | `PUT /admin/search-providers/<provider>` → `SearchProviderPolicyService.update` |
| 写入：运行时记账 | `SearchRouter` 成功调用后 → `SearchProviderPolicyService.record_usage`（原子 UPDATE） |
| 读取：路由 | `SearchRouter` 每次搜索读一次策略快照（进程内短 TTL 缓存，避免每查一次库） |
| 读取：admin 展示 | `GET /admin/search-providers`（含 adapter 元数据 + 策略 + 已用/剩余额度） |

## 五、Adapter 抽象（Phase 1 详设）

`web_search.py` 重构为「注册表 + 适配器」，每家的 shape 统一：

```python
@dataclass(frozen=True)
class SearchProviderSpec:
    name: str                       # 'bocha'
    label: str                      # '博查'
    credential_keys: tuple[str, ...]
    default_quality_tier: Decimal   # 5.0
    default_quota_limit: int        # 1000
    default_quota_period: str       # 'total' | 'daily' | 'monthly'
    default_paid_price: Decimal     # 0.0036
    search: Callable[[str, int], list[dict] | None]   # 返回归一化 [{title,url,snippet}]；None=不可用/失败
```

- 既有 `_SEARCH_PROVIDERS` 列表删除，改为 `SEARCH_PROVIDER_REGISTRY: dict[str, SearchProviderSpec]`；
- `_normalize_*` 函数保留并补齐 new 4 家（返回统一三字段，可选 `date` 供后续过滤）；
- **百度 72 字符约束**：adapter 内按「汉字=2 字符」计算，超限截断并记录 debug 日志（截断优于跳过，保证可用）；
- **腾讯云签名**：复用 `tencentcloud-sdk-python-scf` 的 `CommonClient`（已验证可用），不手写 TC3 签名；
- 占位符修复（独立前置提交）：`tool_credential_resolver._read_first_non_empty` 增加
  `is_placeholder_secret` 过滤 —— 占位符视为未配置，消除每次搜索白打两次 401 的现状。

## 六、智能路由算法（Phase 3 详设）

> ⚠️ **本节方案已被 §11.1 重新评估修正**：`ProviderQuotaGuard` 与 `search_provider_config`
> 作废；路由与额度/熔断改由「模型路由按次特化 + `model_key_config` KEY 池」承担，以 §11.3 为准。

```
输入：query, count
1. 快照 = policy_service.snapshot()            # 策略 + 凭证齐备性 + 额度剩余（缓存 ≤30s）
2. 候选 = [p for p in 快照 if p.enabled and p.credential_ready and p.quality_tier >= min_quality_tier]
3. 免费层 = [p for p in 候选 if p.quota_limit > 0 and p.quota_used < p.quota_limit]
   付费层 = [p for p in 候选 if p not in 免费层]
4. 免费层排序键 = (period_expiry_rank, -quality_tier, -priority, quota_used/quota_limit)
      period_expiry_rank：daily=0 < monthly=1 < total=2   # 会过期的额度先用，减少浪费
5. 付费层排序键 = (paid_price_per_call, -quality_tier, -priority)
6. 顺序尝试 free + paid，任一返回非 None 即停；全部 None → 返回全不可用错误
7. 成功且 results 非空 → record_usage(provider)；零结果不算消耗（不扣免费额度）
```

**质量保障机制（用户硬要求）**：

- `min_quality_tier` 全局配置（默认 3.0，admin 可调）；DDG（2.0）默认被排除 —— 避免"为省免费额度而掉质量"；
- 免费层内**先质量后成本**：博查（质量 5.0、有免费额度）天然排在火山（4.0）之前；
- 付费层内**先成本后质量**：博查（0.0036）优先于腾讯云（0.014）优先于百度（0.036）；
- 全部候选失败时保留现有 `{"ok": false, "error": "所有搜索提供商均不可用或失败"}` 语义。

### 6.1 默认 seed（admin 可改）

| provider | 质量 | 免费额度 | 周期 | 单价 | 备注 |
|---|---|---|---|---|---|
| bocha | 5.0 | 1000 | total | 0.0036 | 扶持计划获批后 admin 改成 1000000 |
| tencent_wsa | 4.5 | 0 | — | 0.014 | 开通后按控制台实际免费额度回填 |
| baidu_qianfan | 4.5 | 100 | daily | 0.036 | 按天发放 |
| volc_doubao | 4.0 | 500 | monthly | 0.02 | 套餐价可改 0.005 |
| tavily | 3.5 | 1000 | monthly | 0.0105 | 海外，限额/价格以官网为准 |
| serpapi | 3.5 | 100 | monthly | 0.036 | — |
| exa | 3.0 | 1000 | monthly | 0.02 | — |
| brave | 3.0 | 0 | — | 0.005 | — |
| ddgs | 2.0 | 0 | — | 0 | 免 key；国内直连不通，默认被质量底线排除 |

## 七、分阶段任务（TDD，每阶段独立提交）

> ⚠️ **阶段 3（策略表）与阶段 4（智能路由）的方案已被 §11.1 修正**：不再新建 `search_provider_config`
> 与 `ProviderQuotaGuard`，改为「按次计价能力（§11.3 第一步）→ 搜索纳入模型池（第二步）」两步实施。

| # | 提交 | 内容 | 验收 |
|---|---|---|---|
| 0 | `fix(tools): 占位符凭证不再作为有效值参与工具调用` | `_read_first_non_empty` 过滤占位符 + 单测 | 现有 `test_tool_credential_*` 扩展；手动验证不再出现 401 白打 |
| 1 | `refactor(tools): 搜索 provider 抽象为 adapter 注册表` | 5 家既有 provider 改 adapter；删除 `_SEARCH_PROVIDERS`；`PROVIDER_CREDENTIAL_KEYS` 由 adapter 派生 | 既有 web_search 单测全绿；行为逐字节等价（默认顺序不变） |
| 2a | `feat(tools): 接入博查搜索 adapter` | bocha adapter + 单测（mock HTTP） | 单测覆盖：正常/零结果/超时/字段缺失 |
| 2b | `feat(tools): 接入腾讯云联网搜索 adapter` | tencent_wsa adapter（CommonClient 签名）+ 凭据键 `TENCENT_WSA_*` | 单测 mock；真实调用需用户先开通服务 |
| 2c | `feat(tools): 接入百度千帆搜索 adapter` | baidu adapter（含 72 字符截断）+ 单测 | 截断逻辑单测 |
| 2d | `feat(tools): 接入火山豆包搜索 adapter` | volc adapter（端点以控制台确认为准）+ 单测 | 同上 |
| 3 | `feat(tools): 搜索供应商策略与额度表 + 共享配额熔断组件` | 迁移 + `SearchProviderPolicyService`（ensure_defaults / snapshot / record_usage）+ **新增共享 `ProviderQuotaGuard`（配额计数 / 跨周期重置 / 失败熔断 / 冷却恢复状态机；搜索首用，模型池登记后续迁移）** + 单测 | 跨周期重置、原子递增、并发递增、熔断与冷却恢复测试 |
| 4 | `feat(tools): 搜索智能路由（免费额度优先 + 质量底线）` | `SearchRouter` + web_search 接入 + 单测 | 场景测试：额度耗尽切换/质量过滤/降级/全失败/零结果不扣额度 |
| 5 | `feat(admin): 搜索供应商管理接口` | `GET/PUT /admin/search-providers`、`POST .../<p>/test`（真实试搜）+ 权限点 + 单测 | 路由已注册、权限点登记（RBAC 目录同步） |
| 6 | `feat(ui): admin 搜索供应商管理页` | `/admin/tools` 新增「搜索供应商」页签：开关/质量/额度进度/单价/凭证/试搜按钮；i18n zh/en | parity 测试通过；无硬编码文案/颜色 |
| 7 | `docs: 同步搜索供应商架构与路由文档` | `docs/prd/modules/01-*.md`（工具池）补章节；`docs/research/config-inventory.md` 登记收编的散落 env；`python -m graphify update .` | 文档与代码一致 |

## 八、验收标准

1. 国内生产环境（无代理）下，搜索链路可用且**默认命中博查**（质量最高 + 有免费额度）；
2. 博查免费额度耗尽后按 §6 顺序自动切换（人工在测试环境把 quota_limit 调小验证）；
3. 质量底线生效：把某家调至 2.0 后不再参与路由；
4. 所有策略可在 admin 修改并**立即生效**（无重启）：启用、质量、额度、优先级、凭证；
5. 代码中不再存在「搜索供应商顺序」硬编码；`PROVIDER_CREDENTIAL_KEYS` 中的 web_tools 项由 adapter 派生；
6. 每次搜索可观测：返回体 `provider` 字段 + admin 用量看板（已用/上限/周期）；
7. `api/test/**` 全绿 + 迁移 graph_guard 四项检测通过 + 前端 parity 测试通过。

## 九、风险与取舍

| 风险 | 处置 |
|---|---|
| 博查单价为二手来源（0.0036） | 开通后在控制台核实，admin 直接改；**路由不依赖价格正确性**（免费层靠额度、付费层靠单价排序，价格错了只影响排序不影响可用） |
| 火山豆包搜索端点未确认 | Phase 2d 实施前在火山控制台/API Explorer 确认；若形态不符（需绑定 bot），则改用方舟「联网内容插件」的适配或暂缓该家 |
| 腾讯云极速版参数受限（不支持 Mode/Cnt/Industry） | adapter 按开通版本传参；`Cnt` 缺失时前端按默认条数处理 |
| 百度每日 100 次"按天发放"的真实重置时刻 | 实施时实测确认（以北京时间自然日处理，与 `peak_valley_timezone` 同口径） |
| 免费额度记账与实际平台扣减可能有偏差 | 记账仅用于路由决策；admin 保留手工校正入口；平台侧账单为准 |
| 并发搜索下的额度竞态 | `record_usage` 用单条原子 SQL（`UPDATE ... SET quota_used = quota_used + 1`），不做读改写 |

## 十、评审补充：凭证收敛 / 路由边界 / admin 落点（2026-10-10 答复）

### 10.1 与模型池动态路由的关系（不合并，但共用范式）

实测对照（`api/internal/service/runtime_model_pool_service.py` + `model_key_config` + `ModelTierPolicy`）：

| 能力 | 模型池路由（既有） | 搜索路由（本方案） | 判定 |
|---|---|---|---|
| 候选过滤 | `status=active` + tier + `allowed_models` 白名单 | enabled + 凭证齐备 + 质量门槛 | 同构 |
| 排序键 | `priority desc` → 成本参考（3:1 加权）升序 | 免费额度 → 质量 → 优先级 → 单价 | 同构（键不同） |
| 降级 | `(选中, 剩余候选)` 供上层逐个试 | 逐个试 | 同构 |
| 配额 | `used_credits < tenant_quota`，超限自动 `disabled` | `quota_used < quota_limit`，跨周期重置 | 半同构（**重置语义是搜索独有**） |
| 熔断/冷却 | ✅ `failure_count ≥ threshold → circuit_open` + 冷却恢复 | ❌ 原设计缺失（仅靠返回 None 降级） | **本方案必须补齐** |
| 计量单位 | credits（按 token 计费） | 次数（每次调用） | 不同 |
| 观测 | `/admin/routing-logs` + routing-quality（编排层通用枚举，已含 `tool_candidates_found` / `tool_selected` / `fallback_triggered`） | 复用同一观测体系 | 复用，不新开面板 |

**结论**：两者概念同构（约 60% 能力重叠）、实体不同，**不应合并存储**，但**必须避免成为第二套平行实现**。
处置（对齐「拒绝意大利面补丁」的「收敛而非叠加」）：

1. 抽出共享 `ProviderQuotaGuard`（新增，纯新代码）：配额计数 + 跨周期重置 + 失败熔断 + 冷却恢复状态机；
   搜索路由**用它**（而非自己写一套），满足「不新建平行机制」；
2. `RuntimeModelPoolService` 的既有熔断/配额逻辑**本次不动**（避免回归风险），登记为后续收编项：
   `PATCH(model-pool-routing): 待迁移至 ProviderQuotaGuard，收编去向 docs/superpowers/plans/2026-10-10-search-provider-federation.md §10.1`；
3. 不合并存储的理由：模型 KEY 绑定模型实体（生命周期随模型）、搜索供应商是全局实体；计量单位不同（credits vs 次数）；
   重置语义不同（`tenant_quota` 为总量不重置，搜索免费额度为日/月周期）——强行合并会把两种语义挤进一张表。

### 10.2 凭证管理的边界（本次不新造第二套，收敛另立任务）

实测凭证散落面（2026-10-10）：**存储 10+ 处**（`builtin_tool_provider.credentials` / `sandbox_config.credentials` /
`model_key_config.key_value_encrypted` / `mcp_provider.env` / `cli_provider.env` / `api_tool_provider.headers` /
`payment_provider_config.configs` / `push_config.configs` / `storage_config.configs`（密钥不入库走 env）/
`external_data_source_credentials`）；**加密原语统一但调用各自为政**（`tool_credential_encryptor` 被 10 个模块
import，9 个 service 各自调 `encrypt_env` / `_decrypt_value`）；**读取协议 2 套**（`tool_credential_resolver`
与 `LanguageModelService.get_provider_credentials`）；admin 入口散在 4+ 处。

判定：**「轮胎（加密原语）+ 多处补丁（存取壳）」**。收敛方案（不迁数据，收敛协议与入口）：

1. **统一存取协议**：抽 `CredentialStore` 单一入口（get/set/mask/probe/占位符判定），各业务 service 改经它读写；
   **各业务表保留凭证列**——凭证语义与业务实体强绑定，合并成 `credential_vault` 中心表会把业务耦合进中心，属反模式；
2. **统一 admin 凭证中心页**：聚合展示所有 provider 的凭证状态（跨表读取 + 掩码），写入路由到各自 service；
3. **时序**：本方案（搜索接入）**按既有协议实现、不另造**；凭证收敛作为**独立任务**另行立项，避免搜索接入被大重构拖住。

### 10.3 admin 落点

- **搜索供应商管理：`/admin/tools` 新增「搜索供应商」页签**（与既有 api / builtin / credentials 三页签并列）。
  理由：搜索工具本身就是 builtin tool（provider=`web_tools`），凭证已在 `/admin/tools` 凭证页签，
  符合「优先扩展既有板块」；未来统一凭证中心落地时，本页签的凭证区可平滑交由凭证中心聚合，策略区（质量/额度/路由）留下。
- **不选**：`/admin/models` 与 `/admin/model-providers`（模型域）、`/admin/global-control-config`（全局运行时开关，语义不符）、
  新建顶层板块（过度拆分，搜索属工具类能力）。
- **观测**：用量/命中分布/降级记录写入既有编排观测体系（`/admin/routing-logs`，枚举已含工具级事件），
  页签内只做轻量展示（已用/上限/周期 + 最近降级），不新建监控面板。

## 十一、用户侧计费与「按次计价」能力（2026-10-10 追加评估，含重新评估修正）

> 需求：搜索 API 有成本（博查 0.0036 元/次起、百度 0.036 元/次、腾讯云 0.014 元/次），费用应由用户承担。
> **当前状态：搜索与模态模型均不计费（平台全额承担）。**

### 11.1 结论（修正版）：搜索纳入模型池；「按次计价」是模型池的既有一等能力缺口

**首次评估（已作废）**：曾以"模型按 token 计价、搜索按次计价"为由判定不应复用模型表。
**修正依据（2026-10-10 实测）**：模型池**本来就是多模态能力池**，不是 LLM token 池——

| 事实 | 实测证据 |
| --- | --- |
| 池内含 8 个非 chat 模态模型 | image_generation ×2、video_generation ×2、tts ×2、asr、ocr |
| 它们的计费模式本就是「按次」 | 一次生成一张图 / 一段视频 / 一次转写——与搜索「一次调用一个价」同构 |
| 但按次价格无处可配 | `model_pool_config` 无任何按次价格字段（`per_call`/`unit` 列不存在，实测 0 行） |
| 且调用链完全不计费 | 上述 8 个模型价格列全为 0；图片生成工具无任何 billing/charge 调用（实测 grep 零命中） |
| **后果** | **用户免费使用图片/视频/TTS/ASR，平台承担 100% 成本——比搜索更严重的既有成本漏洞** |

**修正后结论**：按次计价是模型池缺失的**一等能力**，搜索只是又一个需要它的场景；搜索纳入模型池比新建独立体系更省：

| 维度 | 原方案（独立 `search_provider_config`） | 修正方案（纳入模型池） |
| --- | --- | --- |
| 供应商配置与价格 | 新建表 | 复用 `model_pool_config`（新增按次价格列，8 个模态模型同受益） |
| 额度 / 熔断 / 有效期 | 新建 `ProviderQuotaGuard` + 状态列 | **复用 `model_key_config`**：`tenant_quota`（额度）、`used_credits`（计量）、`failure_count`/`circuit_open`（熔断）、`effective_at`/`expires_at`（有效期）、`status`（轮换）全部现成 |
| admin 管理 | 新页签 | 复用 `/admin/models` |
| 用户侧计费 | 需接新链路 | 天然在模型计费链路内 |
| **净新增** | **2 张/套新东西** | **1 组价格字段 + 1 个计价分支** |

一句话：**不是"搜索借用模型池"，而是模型池本就该有"按次计价"这个能力，搜索和模态模型一起受益。**

### 11.2 现有链路与真实缺口（四处）

现有链路（模型侧）：
`BillingUsageAggregator.model_tokens(model_id, tokens) → PricingEngine.plan_usage() → sell_credits`
`→ final() → CreditService.consume_for_feature(account_id, feature_key, token_count=...) → CreditTransaction`

四处缺口（前两处是**模态模型与搜索共同**的既有缺口）：

1. **计价引擎只支持 token**：`PricingEngine.plan_usage()` 只有 input/output/cached/峰谷分支，
   按次（`price_per_call × 1`）无表达力。需补按次计价分支（模态模型与搜索共用）。
2. **扣费链路只支持 token**：`consume_for_feature → consume_for_message → _compute_units(token_count)`；
   需扩展"按算力直接扣"的入口（`consume_units(account_id, compute_units, ...)` 或 units 分支）。
   **禁止**把"每次调用"折算成伪 token_count——套娃式兼容。
3. **`billing_usage_event` 无"次数"计量**：现有列为 token 导向。需新增通用计量列
   （`quantity` + `unit`，如 1/call、1/image），使模态与搜索事件可对账。
4. **工具层无 account_id**：`web_search` 当前无状态。需按既有注入模式（参考 `browser_tool_factory(requester=account_id)`）
   注入 `requester`，`_run` 内完成计费。

### 11.3 建议方案（待确认后实施）

**第一步：补齐「按次计价」能力（服务 8 个模态模型 + 搜索）**

- `model_pool_config` 新增 `price_per_call`（售价，元/次）+ `cost_per_call`（成本，元/次）：
  迁移 + admin 表单项；模型类型为按次形态（image/video/tts/asr/ocr/web_search）时生效。
- `PricingEngine` 补按次分支：`sell_credits = ceil(price_per_call × credits_per_yuan)`，`billing_basis='per_call'`。
- `CreditService` 增加按算力直接扣入口（或 `consume_for_feature` 的 units 分支），**不折算伪 token**。
- `billing_usage_event` 增加 `quantity` + `unit` 列。

**第二步：搜索纳入模型池（作为 `model_type='web_search'` 的能力行）**

- 每个供应商建一行（provider=bocha/baidu_qianfan/...）；适配器（HTTP 请求与字段归一化）仍在
  `web_search.py` 的 `SEARCH_PROVIDER_REGISTRY`（**代码能力层**），模型池承载**配置 + 价格 + KEY**（配置层）
  ——两层互补，不重复。
- 凭证迁入 `model_key_config`（KEY 池）：免费额度用 `tenant_quota`、熔断用 `failure_count`/`circuit_open`、
  轮换用 `used_credits` ——**原方案的 `search_provider_config` 与 `ProviderQuotaGuard` 取消**。
- 搜索路由 = 模型路由的按次特化：质量等级映射 `tier`/`priority`；失败降级复用
  `select_model_with_fallback` 的候选列表语义；「免费额度优先」= KEY 池优先选 `used_credits` 未达
  `tenant_quota` 的 key。
- 计费：`feature_key='web_search'`（`PublicAIFeatureConfig` 承载 `billable` 开关）；
  返回非空结果才计费（零结果/失败不扣）；幂等键 `task_id + 调用序号`。

**第三处（可选，后续）**：`model_key_config.tenant_quota` 为总量不重置；供应商免费额度存在日/月重置
（百度每日 100 次、火山每月 500 次），需要时给 KEY 池加周期窗口（`quota_period` + `quota_window_key`）。

### 11.4 待用户确认的产品决策

| # | 决策点 | 建议 | 理由 |
| --- | --- | --- | --- |
| 1 | **模态模型（图片/视频/TTS/ASR）是否开始计费** | **建议计费**（先按成本价保本，或按市场价定档） | 当前这 8 个模型用户免费使用、平台全额承担，是比搜索更严重的成本漏洞；补齐按次计价后即可配置 |
| 2 | 搜索售价策略：统一价 vs 按供应商差异化 | **统一价** | 用户不应感知后端用了哪家搜索；成本差异留在平台毛利分析 |
| 3 | 供应商免费额度期间是否让利用户 | **不让利（照常计费）** | 售价与成本解耦是既有架构（model 侧同样如此）；免费额度会过期 |
| 4 | 零结果 / 失败是否计费 | **不计** | 用户未获得价值；避免"搜不到还扣钱"的投诉 |
| 5 | 搜索每次售价（数字） | 待定，参考：博查成本 0.0036 元/次，售价 0.01 元/次（毛利 ~64%） | 需用户定档；admin 可随时调整 |
| 6 | `billable` 默认值 | **True（用户承担）** | 符合"费用让用户承担"的要求 |

## 十二、待确认事项（评审时答复）

1. 腾讯云开通**极速版还是标准版**（影响参数能力与单价）？是否确认走"元宝搜索"这条产品线？
2. 火山是走「豆包搜索」独立服务（月免 500）还是「方舟联网内容插件」（月免 2 万但形态受限）？
3. 质量底线 `min_quality_tier` 默认 3.0（排除 DDG）是否认可？海外 provider（tavily/exa/serpapi/brave）是否保留？
4. 博查 100 万次扶持计划是否申请（需以初创团队身份）？
