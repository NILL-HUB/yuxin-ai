# 文件存储与对象存储架构

> 本文档为主架构文档的子模块，包含文件存储与对象存储的完整架构设计：端口抽象、三种后端实现（本地/COS/OSS）、运行时代理分发、存储配置与配额收口、配置项、调用链与安全要求。
>
> **主文档**: [architecture-design.md](../architecture-design.md)
> **相关模块**: [03-orchestration-infra.md](./03-orchestration-infra.md) | [02-knowledge-base.md](./02-knowledge-base.md) | [记忆系统/02-storage-and-retrieval.md](../memory-system/02-storage-and-retrieval.md)

---

## 17. 文件存储与对象存储架构

### 17.1 设计目标

系统需要统一管理用户上传的文件（知识库文档、应用图标、AI 生成图片、沙箱产物等），支持在不同部署环境下灵活切换存储后端：

- **开发/测试环境**：使用本地文件系统存储，无需配置云服务账号
- **腾讯云生产环境**：使用腾讯云 COS 对象存储
- **阿里云生产环境**：使用阿里云 OSS 对象存储

有两条主线：

1. **运行时代理分发**：DI 统一绑定 `RuntimeStorageProxy`，代理在请求时按 `storage_config` 表中激活的后端动态分发。Admin 端切换后端后，**新上传文件立即进入新后端**，无需重启服务；历史文件按记录自身的 `storage_backend` 路由回原后端访问。
2. **配额收口**：所有上传路径经代理统一校验账号存储配额（`StorageQuotaService.check_quota`），成功后累加用量，超限拒绝。

### 17.2 架构分层

```
┌─────────────────────────────────────────────────────────────┐
│  业务层（Handler / Service）                                 │
│  - 上传路由 /upload-files/*   - KnowledgeBaseService        │
│  - ChunkedUploadService      - IconGeneratorService         │
│  - AppRuntimeService         - DeepThinkingAgent             │
└────────────────────────┬────────────────────────────────────┘
                         │ 注入（ObjectStoragePort / CosService）
┌────────────────────────▼────────────────────────────────────┐
│  运行时代理层（RuntimeStorageProxy）                         │
│  - upload_file / upload_bytes / download_file               │
│  - upload_bytes_without_record / get_file_url               │
│  - 配额守卫：check_quota（前）+ add_usage（后）              │
│  - 后端解析：upload 跟随激活后端 / download·url 按记录后端路由 │
└────────────────────────┬────────────────────────────────────┘
                         │ 运行时按 storage_config 激活后端分发
┌────────────────────────▼────────────────────────────────────┐
│  实现层（三种可插拔后端，纯存储职责）                         │
│  ┌──────────────┐  ┌──────────────┐  ┌──────────────┐       │
│  │ LocalStorage │  │  CosService  │  │  OSSService  │       │
│  │   Service    │  │  (腾讯云COS)  │  │  (阿里云OSS)  │       │
│  └──────────────┘  └──────────────┘  └──────────────┘       │
└─────────────────────────────────────────────────────────────┘
```

### 17.3 核心组件

#### 17.3.1 ObjectStoragePort（端口接口）

位置：`api/internal/core/ports/storage_port.py`

定义存储后端的统一协议，所有实现必须遵循：

```python
@runtime_checkable
class ObjectStoragePort(Protocol):
    def upload_file(self, file, only_image=False, account=None) -> UploadFile: ...
    def upload_bytes(self, *, filename, content, account_id, mime_type=None, folder="artifacts") -> UploadFile: ...
    def download_file(self, key, target_file_path) -> None: ...
    @classmethod
    def upload_bytes_without_record(cls, *, filename, content, folder="generated-images") -> str: ...
    def get_file_url(self, key, download_name=None) -> str: ...
```

#### 17.3.2 StorageBackend（后端枚举）

位置：`api/internal/service/storage/backend.py`

```python
class StorageBackend(str, Enum):
    LOCAL = "local"  # 本地文件系统（开发/测试默认）
    COS = "cos"      # 腾讯云 COS
    OSS = "oss"      # 阿里云 OSS
```

#### 17.3.3 RuntimeStorageProxy（运行时存储分发代理）

位置：`api/internal/service/storage/runtime_storage_service.py`

运行时存储分发代理。**取代原先启动时按 `STORAGE_BACKEND` 环境变量固定绑定后端的方案**，改为在请求时根据 `storage_config` 表中激活的后端动态分发，使 Admin 端切换存储后端后新上传文件立即进入新后端。

DI 绑定（`api/app/http/module.py`）：

```python
from internal.service.storage.runtime_storage_service import RuntimeStorageProxy
binder.bind(ObjectStoragePort, to=RuntimeStorageProxy)
binder.bind(CosService, to=RuntimeStorageProxy)   # 兼容现有注入 CosService 的代码
binder.bind(RuntimeStorageProxy, to=RuntimeStorageProxy, scope=singleton)
binder.bind(StorageQuotaService, to=StorageQuotaService, scope=singleton)
```

关键行为：

| 方法 | 后端解析规则 | 配额守卫 |
| --- | --- | --- |
| `upload_file` | 当前激活后端 | 写入前 `check_quota(size + PARSE_RESERVE_BYTES)`，成功后 `add_usage`（`account` 为空则跳过） |
| `upload_bytes` | 当前激活后端 | 写入前 `check_quota(len(content))`，成功后 `add_usage`（`account_id` 为空则跳过）。**不加解析预留**——这是帧/Agent 产物的写入通道，逐次写入加预留会反复卡门槛 |
| `upload_bytes_without_record` | 当前激活后端 | 不创建记录、不计配额 |
| `download_file` / `get_file_url` | 优先按 `upload_file.storage_backend` 路由，未命中回退激活后端 | — |

**解析预留（`PARSE_RESERVE_BYTES` = 8MB）**：素材上传（含分片 `complete` / `instant_upload` 的 `consume_quota`）在配额门槛上额外计入该常量，把「解析将产生的关键帧占用」一并纳入准入校验。它**只是门槛、不计入已用**——`consume_quota(account_id, incoming_bytes, reserve_bytes=...)` 中预留参与 `_assert_within_quota` 但不写入 `used_bytes`；真实占用由帧落库时按实际字节计（详见 `02-knowledge-base.md` §11.10.5）。

说明：

- `_get_service()` 按后端名在运行时惰性构造对应的 `LocalStorageService` / `CosService` / `AliyunOSSService` 实例，三个后端本身不感知配额（纯存储职责）。
- `UploadFile.storage_backend` 记录写入时的后端；历史文件（该字段为空）归属 legacy 后端（`STORAGE_BACKEND` 环境变量），保证切换激活后端后旧文件仍可访问。

> **历史说明**：早期版本通过 `api/internal/service/storage/factory.py::get_storage_service_class()` 在 DI 配置阶段按环境变量选定后端实现类。该工厂函数在当前代码中已无任何调用点，实际绑定改为上述 `RuntimeStorageProxy`；`StorageBackend` 枚举（`backend.py`）目前**无运行时引用点**，`StorageConfigService` 的后端取值校验自建常量 `SUPPORTED_BACKENDS = ("local", "cos", "oss")` 并自行校验，不依赖该枚举。

#### 17.3.4 StorageConfigService（存储配置服务）

位置：`api/internal/service/storage/storage_config_service.py`

管理 `storage_config` 表中的后端配置与激活状态：

- `get_active_backend()`：优先读表中激活记录，未配置时降级到 `STORAGE_BACKEND` 环境变量（默认 `local`）
- `set_active_backend(backend)`：同一时间仅一个后端激活，只影响新上传文件
- `upsert_config(backend, configs)`：仅持久化各后端白名单键（密钥类字段不入库，只保留桶名/区域/域名等可展示信息）
- `ensure_default_config()`：启动时幂等补齐全后端记录与默认激活项，保证 Admin 界面与运行时一致
- `get_storage_stats()`：按 `upload_file.storage_backend` 聚合各后端文件数与体积（全局维度）

### 17.4 存储配额与用量计量（P1 新增）

存储配额在**服务层统一收口**：单次上传路径（用户页面上传、Agent 生成产物、小钰帮传、外部数据源同步）经 `RuntimeStorageProxy` 校验；分片上传链路（`ChunkedUploadService`）直接注入 `StorageQuotaService` 校验。两条路径共用同一配额服务与 `account_storage_usage` 计量，禁止各入口自行判断。

规则：

```text
total_quota = max(基线 5GB, 生效套餐 storage_quota_gb) + sum(已购扩展包 GB)
used_bytes  = account_storage_usage.used_bytes   （上传 add_usage / 物理销毁 release_usage）
```

**校验的两种模式（并发语义不同，别用错）**：

| 方法 | 语义 | 并发安全性 | 适用场景 |
| --- | --- | --- | --- |
| `check_quota(account_id, bytes)` | 只读校验，超配额抛 `ForbiddenException` | ⚠️ 校验与写入之间不持锁，**存在并发超卖窗口** | 廉价预检（如分片 `init` 提前劝退、素材直传 `upload_file`） |
| `consume_quota(account_id, bytes, reserve_bytes=0)` | 对 `account_storage_usage` 行加 `FOR UPDATE` 锁，**在同一把锁内完成校验 + 累加**，返回累加后用量；超配额时抛错且**不写入任何用量**。`reserve_bytes` 是**准入预留**：参与超额校验（`incoming + reserve`），但**不计入已用** | ✅ 原子，关闭超卖窗口 | 真正要占用存储的落点（分片 `complete`、秒传 `instant`；素材上传带 `PARSE_RESERVE_BYTES`） |

> `consume_quota` 是「占用存储」的唯一正确入口：任何"先 check 后 add"的两步写法在并发下都可能让两个请求同时通过校验（如 5GB 配额下两个 4GB 上传各查各的空闲量）。失败路径必须配对调用 `release_usage` 归还预占。

**增减时机（关键语义）**：
- **累加**：上传成功时 `add_usage(account_id, upload_file.size)`（`RuntimeStorageProxy.upload_file` / `upload_bytes`）；分片上传与秒传走 `consume_quota`（合并/复制**之前**预占，失败则 `release_usage` 归还）。
- **释放**：**仅在回收站留存期结束、底层存储对象被物理销毁时** `release_usage(account_id, size)`，落点在 `internal/service/recycle_bin_handlers.py` 的 `purge_knowledge_document` / `purge_knowledge_base`（删除底层对象之后调用 `_release_storage_quota`）。**关键帧文件是独立于文档主文件的 `upload_file` 记录**，上述两个 purge 会一并清理帧文件并释放其配额（快照侧由 `_collect_document_frame_files` 采集）——帧经存储代理计入配额，不释放即配额泄漏。
- **删除进回收站不释放**：删除 = 记录快照 + 物理删原表记录，但底层文件在留存期内仍占用存储，故此时**不**释放配额；删除后立刻恢复语义才成立（恢复不重复累加，因为配额从未被释放）。留存期：人工手动删除默认 7 天、Agent 代删 30 天（详见 `05-security-risk-decisions.md` §21.1）。
- **容错**：配额释放失败只记 warning，不向上抛异常——`purge` 抛异常的语义是"底层对象删除失败需重试"，配额释放失败若抛出会导致重复销毁。快照缺 `account_id` / `size`（老快照）时跳过释放。
- **多目标销毁的顺序（重试安全）**：一次 purge 涉及多个对象（主文件 + 若干帧）时必须**先删完全部对象、再统一释放配额**，整库路径先汇总全部文档目标后一次性处理。若「边删边释放」，删到一半失败时前面的配额已释放，`purge_expired` 保持 pending 重试会把同一份字节再释放一次（配额多还）。释放侧另按对象 key 去重，防御存量重复记录。

| 组件 | 位置 | 职责 |
| --- | --- | --- |
| `StorageQuotaService` | `api/internal/service/storage_quota_service.py` | `resolve_total_quota_bytes`（配额解析）/ `get_used_bytes` / `get_usage_summary` / `check_quota`（只读预检）/ `consume_quota`（原子预占）/ `add_usage` / `release_usage` |
| `AccountStorageUsage` | `api/internal/model/account_storage_usage.py`（`account_storage_usage` 表） | 缓存每账号已用字节（`account_id` 唯一，`used_bytes` 为 `BigInteger`），避免每次上传全表 `sum(upload_file.size)` |
| `PlanEntitlement.feature_key='storage_quota_gb'` | `plan_entitlement` 表 | 承载生效会员套餐的存储容量权益，管理员在套餐板块配置即生效 |
| `Plan.plan_type='storage_addon'` | `plan` 表 | 存储扩展包套餐类型，容量叠加在套餐配额之上，复用 `PurchaseOrder` 扣款链路 |

配额常量（`DEFAULT_STORAGE_QUOTA_GB=5`、`BYTES_PER_GB`、`STORAGE_QUOTA_FEATURE_KEY`、`StorageAddonPlanType`）定义在 `api/internal/entity/storage_quota_entity.py`。

校验失败时抛 `ForbiddenException`（`reason_code='storage_quota_exceeded'`，携带 `total_bytes` / `used_bytes` / `incoming_bytes`），引导用户购买存储扩展包。

### 全局容量分类与回收站计量（2026-10-28）

配额总量仍是**全局单计数器** `used_bytes`，本轮把“账本”摊开，不新建第二套配额机制：

- **用量四分类**（`GET /space/storage/usage` 的 `cloud`）：文件中心 / 知识库 / **回收站** / 其他。
  `recycle_bytes` 从 `other_bytes` 中拆出，仅统计 `status='pending'` 且来源为 `user` / `agent` 的回收站条目；
  admin 回收站与账号删除（`account`）不计入当前账号。分类之和与 `used_bytes` 的差异继续用 `unaccounted_bytes` 显式暴露。
- **按知识库拆分**（`GET /space/storage/knowledge-bases`）：每个库返回 `cloud_bytes`（独占，真正计入配额）与
  `shared_bytes`（也被该库引用、但已计入文件中心/其他库，仅展示）。归属规则：按 `upload_file.key` 去重 →
  文件中心优先 → 跨库按最早创建的库归属；只统计 `user_content` 且属于当前账号的库。详见 `docs/api/storage-api.md`。
- **回收站条目体积**：`recycle_bin.size_bytes`（迁移 `a7c1e9f2b4d6`）在删除时由 `_snapshot_cloud_bytes`
  计算（主文件 + 帧，按 key 去重，排除 `desktop_local`），列表/概览直接返回，不再为统计加载完整快照。
- **账号级回收站上限**：配置在 `global_control_config.configs.recycle_bin`（admin「全局控制配置 → 回收站容量管理」）。
  默认 `auto_purge_enabled=true`、`account_cap_percent=20`、`account_cap_max_bytes=20GiB`、`account_cap_min_bytes=1GiB`；
  `cap = clamp(总配额 × percent, min, max)`。删除新条目时按 `expire_at` 最旧优先彻底销毁旧条目（单次最多 20 条）；
  新条目自身超过上限时仍走「入站 → 立即 purge」，确保底层对象与配额一并释放。自动清理写
  `audit_log`（`recycle_auto_purge` / `recycle_oversize_purge`），销毁失败保持 `pending` 待下次重试。
- **预警与引导**：日巩固任务调用 `ProactiveEventService.check_storage_quota`，80% 软提醒、
  90% 高优先级，摘要带回收站占用；每小时巡检清理后写 `storage_recycle_auto_purge`
  主动动态（同账号每天一条，审批页可直达回收站）。配额不足错误文案引导“先到回收站
  彻底删除，或购买扩展包”；删除接口回执中的 `oversize_purged` / `auto_purged_count`
  由前端提示用户（不可恢复 / 已自动清理几项）。

> **已知限制**：`check_quota` 与实际写入之间未加事务锁，高并发下存在轻微超额窗口；完整原子化留待后续迭代。
> 回收站上限的“最旧优先”清理是软上限：单次请求最多清理 20 条；剩余超出部分由后续删除/
> 每小时维护任务（`enforce_account_caps`，每账号单轮 20 条、单轮最多 50 个账号）继续收敛；
> 账号总配额仍是最终硬约束。

### 容量卡片与板块统计（2026-11-08）

- **管理端**：`GET /admin/storage/usage` 新增 `recycle: { bytes, count }`（全部 `status='pending'` 回收站条目；
  对象已移出 `upload_file`，不计入 `total_bytes`，用于展示「彻底删除后可释放」的占用）。
  `AdminStorageUsageCard` 的空间构成加入「回收站留存」分项，构成条分母 = 对象总量 + 回收站；
  `AdminStorageSectionCard` 放在「回收站」「知识库」板块页顶部，展示当前板块占用与占平台比例——
  管理端不做容量上限/计费。
- **用户端**：`StorageUsageCard` 的 `variant="panel"` 是完整容量卡（已用/配额进度、云端四分类含回收站、
  本机统计、升级入口）；文件中心、回收站、知识库三个板块页顶部统一使用，`show-upgrade` 跳转
  `membership-index`（存储扩展包在会员页购买）。`variant="inline"` 仅保留给需要单行摘要的既有位置。
- **口径差异**：用户端回收站只统计 `deleted_by_type` 为 `user` / `agent` 的条目（账号自身可见，admin 回收站
  与账号删除不计入）；管理端统计全部 `pending` 条目。
- **环境 gate（2026-11-08）**：**用户端**本机磁盘相关内容**只在桌面客户端渲染**——容量卡的本机区块
  （`showLocal`）、文件中心「本机文件」页签、知识库「本机存储」选项与本机目录、文档「导入本机文件」按钮。
  统一判断入口 `isDesktopClient()`（`ui/src/shared/config`，探测 Electron 注入的 `__DESKTOP_CONFIG__`），
  `App.vue` / `router` 的桌面判断也收敛到该函数，禁止页面各自探测 window/bridge；用户端 Web 不展示任何
  本机磁盘统计或入口。
  **管理端例外**：admin 只有 Web 入口，定位是查看与管理，因此 `AdminStorageUsageCard` 保留
  「本机 / 服务器本地」分项（用户本机文件、服务器本地存储）用于掌握各端占用；管理端不做容量上限/计费。

### 17.5 后端实现

#### 17.5.1 LocalStorageService（本地文件存储）

位置：`api/internal/service/storage/local_storage_service.py`

- **存储路径**：`{LOCAL_STORAGE_ROOT}/{year}/{month:02d}/{day:02d}/[folder/]{uuid}.{ext}`
- **默认根目录**：`storage/uploads`（容器内 `/app/api/storage/uploads`）
- **HTTP 访问**：Quart 路由 `GET /storage/local/<path:key>` 提供文件下载
- **URL 格式**：`{LOCAL_STORAGE_BASE_URL}/storage/local/{key}?exp=<unix秒>&sig=<HMAC-SHA256>`（未配置 base_url 时为相对路径 `/storage/local/{key}`）
- **URL 签名（2026-10-27）**：`get_file_url` 生成**短时签名 URL**；签名内容为 `"{规范化 key}\n{exp}"`，密钥取 `LOCAL_STORAGE_URL_SECRET`，未配置时复用 `JWT_SECRET_KEY`，两者都缺失则 **fail-closed 抛错**（不暴露可猜签名）。有效期 `LOCAL_STORAGE_URL_EXPIRE_SECONDS`（默认 3600，最小 60）。路由校验顺序：`sig` 格式（64 位 hex）→ 过期 → `hmac.compare_digest`；裸 URL / 过期 / 篡改一律 **403**（不再匿名可读）。`<img>/<video>` 可直接用该 URL，签名在 query 中。
- **依赖**：无外部 SDK，仅使用标准库 `os`/`shutil`/`hmac`
- **适用场景**：开发/测试环境、单机部署、CI/CD 流水线

安全考虑：
- 路径穿越防护：拒绝包含 `..` 的 key
- 文件存在性校验：不存在返回 404
- 生产环境建议通过 Nginx 直接代理 `/storage/local/` 到本地目录，避免走 API；但**不得**绕过 `exp/sig` 校验（否则等于关闭签名保护）

#### 17.5.2 CosService（腾讯云 COS）

位置：`api/internal/service/cos_service.py`

- **SDK**：`cos_python_sdk_v5==1.9.36`
- **存储路径**：`{year}/{month:02d}/{day:02d}/[folder/]{uuid}.{ext}`
- **URL 格式**：默认返回**短时预签名 URL**（`COS_PRESIGNED_DOWNLOAD_URL_EXPIRE_SECONDS`，默认 3600 秒；显式设为 0 才返回裸 `{COS_DOMAIN}/{key}`）。预签名失败（凭证缺失/非法）时回退匿名 URL，并**只告警一次**（含堆栈）；此时是否仍可匿名读取取决于 bucket ACL，**必须**把 bucket 设为私有读才算真正收口。
- **持久化 URL 必须读取时重签（2026-11-04）**：如果数据库里存过预签名 URL（`app.icon`、历史消息正文/artifacts 中的图片与附件），**不能直接回给前端**——签名 1 小时后必然 403（实测旧图 403、同 key 重签 200）。读路径统一调用 `api/internal/lib/asset_url_resolver.py` 的 `refresh_asset_url()` / `refresh_asset_urls_in_text()`，按 URL path 提取对象 key 后重新签名；新写入也建议存 key 或接受读取时重签。
- **上传校验**：`upload_file` 经 `read_upload_file_content(file)` 统一校验——**空文件拒绝**，超过 `MAX_UPLOAD_FILE_BYTES = 15MB` 拒绝（与 nginx `client_max_body_size 15M` 对齐）。该函数是 Cos/Local 共用的单一入口。
- **特性**：内置重试机制（`COS_UPLOAD_MAX_ATTEMPTS`）、幂等上传、预签名 URL
- **classmethod 分发**：`get_file_url` 和 `upload_bytes_without_record` 按激活后端分发（`_load_active_backend()`，`storage_config` 激活记录优先、env 兜底），兼容现有直接调用 classmethod 的代码

#### 17.5.3 AliyunOSSService（阿里云 OSS）

位置：`api/internal/service/storage/aliyun_oss_service.py`

- **SDK**：`oss2==2.19.1`
- **存储路径**：与 COS 一致
- **URL 格式**：`{OSS_DOMAIN}/{key}`（留空则自动拼接 `https://{bucket}.{endpoint}`）
- **特性**：支持预签名 URL（`OSS_PRESIGNED_DOWNLOAD_URL_EXPIRE_SECONDS`）
- **延迟导入**：`oss2` 在首次调用时导入，未安装时不影响其他后端

### 17.6 配置项清单

| 配置项 | 默认值 | 说明 |
|--------|--------|------|
| `STORAGE_BACKEND` | `local` | 存储后端类型：`local`/`cos`/`oss` |
| `LOCAL_STORAGE_ROOT` | `storage/uploads` | 本地存储根目录 |
| `LOCAL_STORAGE_BASE_URL` | (空) | 本地存储访问基础 URL |
| `LOCAL_STORAGE_URL_SECRET` | (回退 `JWT_SECRET_KEY`) | 本地存储签名 URL 的 HMAC 密钥；两者都缺失时 `get_file_url` fail-closed |
| `LOCAL_STORAGE_URL_EXPIRE_SECONDS` | `3600` | 本地签名 URL 有效期（秒），最小 60 |
| `COS_PRESIGNED_DOWNLOAD_URL_EXPIRE_SECONDS` | `3600` | COS 预签名下载有效期（秒）；`0` 关闭预签名、返回裸 URL |
| `COS_SECRET_ID` | - | 腾讯云 COS SecretId |
| `COS_SECRET_KEY` | - | 腾讯云 COS SecretKey |
| `COS_BUCKET` | - | COS Bucket 名称 |
| `COS_REGION` | - | COS 地域 |
| `COS_DOMAIN` | - | COS 访问域名 |
| `OSS_ACCESS_KEY_ID` | - | 阿里云 AccessKey ID |
| `OSS_ACCESS_KEY_SECRET` | - | 阿里云 AccessKey Secret |
| `OSS_ENDPOINT` | - | OSS 端点 |
| `OSS_BUCKET` | - | OSS Bucket 名称 |
| `OSS_DOMAIN` | - | OSS 自定义域名（可选） |

完整配置见 `api/.env.example` 文件存储后端配置区块。

> **配置归属（与 AGENTS.md「系统配置统一走 admin 管理」一致）**：
> - **非密钥配置**（`root`/`base_url`/`bucket`/`region`/`scheme`/`domain` 等）由 admin `/admin/storage` 保存到 `storage_config` 表，运行时经 `_load_cos_configs()` / `_load_oss_configs()` / `_load_local_configs()` 读取（configs 优先、env 仅首启兜底）。
> - **密钥类**（`COS_SECRET_ID`/`COS_SECRET_KEY`/`OSS_ACCESS_KEY_ID`/`OSS_ACCESS_KEY_SECRET`）不入库，仍走环境变量。

### 17.7 文件元数据模型

所有后端共享 `UploadFile` 表（`api/internal/model/upload_file.py`）存储文件元数据：

| 字段 | 说明 |
|------|------|
| `id` | UUID 主键 |
| `account_id` | 上传者账号 ID |
| `name` | 原始文件名 |
| `key` | 存储后端的对象 key（本地路径/COS key/OSS key） |
| `size` | 文件大小（字节），**`BigInteger`**（P1 由 `Integer` 升级，支撑 GB 级视频素材） |
| `extension` | 扩展名（小写） |
| `mime_type` | MIME 类型 |
| `hash` | SHA3-256 哈希 |
| `storage_backend` | 写入时的后端标识（local/cos/oss）；下载与 URL 生成按此字段路由，为空视为 legacy 后端 |

`key` 字段是后端无关的相对路径，`storage_backend` 记录文件实际所在后端，切换激活后端时历史记录的 `key` 仍可在原后端解析。

### 17.8 文件上传调用链

```
前端 useUploadImage / useUploadFile
  → POST /upload-files/image 或 /upload-files/file
    → account_auth_routes.py：_get_service(CosService).upload_file(...)
      （CosService 在 DI 中绑定到 RuntimeStorageProxy）
  → RuntimeStorageProxy.upload_file(file, only_image, account)
      → account 非空：StorageQuotaService.check_quota(account_id, file_size + PARSE_RESERVE_BYTES)   ← 超限抛 ForbiddenException
      → _get_service()（按 storage_config 激活后端惰性构造）
          → 后端 read_upload_file_content(file)：空文件 / >15MB 拒绝
          → [local] LocalStorageService: 写入 storage/uploads/{key}
          → [cos]   CosService: client.put_object(bucket, content, key)
          → [oss]   AliyunOSSService: bucket.put_object(key, content)
          → upload_file 记录写入 storage_backend=激活后端
      → account 非空：StorageQuotaService.add_usage(account_id, upload_file.size)  ← 成功后累加用量
  → RuntimeStorageProxy.get_file_url(key)
      → 按 upload_file.storage_backend 路由（未命中回退激活后端）
          → [local] /storage/local/{key}?exp=...&sig=...（短时签名）
          → [cos]   {COS_DOMAIN}/{key}?<预签名参数>（默认 3600s；显式关闭才裸 URL）
          → [oss]   {OSS_DOMAIN}/{key}
  → 返回 {"image_url": url} 或 UploadFileResp
```

`upload_bytes`（Agent 生成产物等）走同一代理与同一配额守卫；`upload_bytes_without_record` 不创建记录、不计配额。
文件中心（`/space/files/upload`）在解析 multipart **之前**按 `Content-Length` 预拒绝超过 15MB + 1MB 的请求（直连 API 端口的第一道拦截）；经 nginx 时超过 15M 会先被 nginx 413（HTML）截断，这是代码层无法越过的部署边界。

### 17.9 切换后端操作指南

**推荐方式：Admin 端运行时切换**。管理员在存储配置板块把目标后端置为激活（`StorageConfigService.set_active_backend`），**无需重启服务**，新上传文件立即进入新后端；历史文件仍按各自 `storage_backend` 访问。各后端的桶/区域/域名等配置项通过 `upsert_config` 写入 `storage_config` 表（密钥类字段不入库）。

**降级方式：环境变量**。`storage_config` 表无激活记录时，运行时代理会降级到 `STORAGE_BACKEND` 环境变量（默认 `local`）。启动时 `ensure_default_config()` 会幂等补齐记录，把环境变量指定的后端标记为激活，保证 Admin 界面与运行时一致。

```bash
# .env 文件（仅作无 DB 配置时的降级方案）
STORAGE_BACKEND=cos
COS_SECRET_ID=your-secret-id
COS_SECRET_KEY=your-secret-key
COS_BUCKET=your-bucket
COS_REGION=ap-beijing
COS_DOMAIN=https://your-bucket.cos.ap-beijing.myqcloud.com
```

> **注意**：环境变量仅承载**密钥类**配置（SecretId/Key/AccessKey）与首启兜底；**非密钥配置**（`root`/`base_url`/`bucket`/`region`/`scheme`/`domain` 等）经 `/admin/storage` 保存到 `storage_config` 表，运行时由 `_load_cos_configs()` / `_load_oss_configs()` / `_load_local_configs()` 读取（configs 优先、env 兜底），不再「只存不读」。

### 17.10 与记忆系统冷存储的关系

记忆系统的冷存储（`cold_storage_manager.py`）**支持独立冷桶**：
- `/admin/storage` 的 `cos` configs 可配置 `cold_bucket/cold_region/cold_domain/cold_storage_class/cold_prefix`；
- 配置 `cold_bucket` 后经 `ColdObjectStore` 直传 COS 冷桶（`StorageClass` 默认 `STANDARD_IA`，可设 `ARCHIVE`），
  归档对象键写回节点 `archive_key`；
- 未配置冷桶时**回退原 `ObjectStoragePort`**（当前 `STORAGE_BACKEND`），保持旧行为。
注意 ARCHIVE/DEEP_ARCHIVE 读取有解冻延迟，深回忆要求秒级返回时用 `STANDARD_IA`。

详见 `docs/prd/memory-system/02-storage-and-retrieval.md` §5.3。

### 17.11 安全要求

1. **上传校验**：扩展名白名单（`ALLOWED_IMAGE_EXTENSION` / `ALLOWED_DOCUMENT_EXTENSION` / `ALLOWED_VIDEO_EXTENSION` / `ALLOWED_AUDIO_EXTENSION`，P1 已扩展音视频）；**单次 multipart 上传硬上限 15MB**（`MAX_UPLOAD_FILE_BYTES`，CosService / LocalStorageService 共用 `read_upload_file_content`，空文件与超限均拒绝）；大文件走分片上传（`MAX_SINGLE_REQUEST_BYTES = 64MB` 仅防御滥用，见 [§17.13](#1713-分片上传p2b-已落地)）；图片单次上传仍限 15MB（`UploadImageReq`）
2. **扩展名白名单分层**：存储层（`LocalStorageService` / `CosService` / `AliyunOSSService`）统一用 `allowed_extensions_for_base_type("mixed")` 取**全类型并集**（图片 + 文档 + 视频 + 音频），仅校验"是否为系统允许上传的媒体类型"，**放行 video/audio**，不感知知识库板块语义；板块级细粒度约束由 `KnowledgeBaseService._assert_media_type_allowed` 按 `knowledge_base.base_type` 负责，且**校验前移到落盘之前**，被拒文件不占用配额。详见 [02-knowledge-base.md §11.8.6](./02-knowledge-base.md#1186-存储层白名单的分层设计)
3. **配额校验**：所有上传路径经 `RuntimeStorageProxy` 走 `StorageQuotaService.check_quota`，超限拒绝
4. **路径穿越防护**：本地存储路由拒绝包含 `..` 的 key；文件名额外拒绝 `.` / `..` / 控制字符 / 路径分隔符（文件中心 `_validate_name`），且**先校验名称再落盘**（避免物理上传成功后才报错留下孤儿对象）
5. **访问控制（2026-10-27）**：本地存储 URL 必须带 `exp`+`sig`（HMAC-SHA256），裸 URL/过期/篡改 403；COS 默认短时预签名（`COS_PRESIGNED_DOWNLOAD_URL_EXPIRE_SECONDS` 默认 3600，显式 0 才关闭），预签名失败回退匿名 URL 并告警一次——**生产必须把 bucket 设为私有读**。OSS 仍按 `OSS_PRESIGNED_DOWNLOAD_URL_EXPIRE_SECONDS` 配置
6. **文件哈希**：所有上传文件计算 SHA3-256 哈希，存入 `UploadFile.hash` 字段，可用于去重和完整性校验
7. **未来增强**：magic number 校验（`filetype` 库已安装但未启用）、病毒扫描、内容审核

### 17.12 后续演进路线

1. **短期**：✅ 已完成 local/cos/oss 三后端切换（运行时代理分发）
2. **短期**：✅ 已完成存储配额与按 account 计量（`StorageQuotaService` + `account_storage_usage`）
3. **中期**：✅ 已完成——`icon_generator_service` 图标生成已改走统一存储端口（P1B 覆盖 1-12MB 大模型图片资产上传，历史 P1A 覆盖 12KB-1MB 小图标数据库存储；两者按图片大小自动切换，`CosService` 已由 DI 绑定为 `RuntimeStorageProxy`，调用 `upload_bytes_without_record` 统一校验配额与落库）
4. **中期**：✅ 已完成——`cold_storage_manager` 已纳入 `ObjectStoragePort` 抽象
5. **中期**：✅ 已完成分片上传 + 秒传 + 断点续传，解除单次上传 15MB 上限（P2B，见 [§17.13](#1713-分片上传p2b-已落地)）
6. **中期**：✅ 已完成云后端（cos/oss）落盘支持——分片产物落到运行时激活后端（P2B-2，见 [§17.13](#1713-分片上传p2b-已落地)）
7. **长期**：支持 AWS S3、MinIO、Azure Blob 等更多后端
8. **长期**：前端直传（STS 临时凭证）

### 17.13 分片上传（P2B 已落地）

大文件走「初始化 → 分片 → 合并」链路，绕开单次 multipart 的体积与超时限制，并附带秒传与断点续传能力。

**前端触发点**：`ui/src/shared/services/chunked-upload.ts`。`SINGLE_UPLOAD_THRESHOLD = 5MB` 以下的文件仍走原有单次接口（`documents/ListView.vue` 按此阈值分流）；超过阈值走分片。

| 参数 | 取值 | 位置 |
| --- | --- | --- |
| 分片大小 | 5MB（`CHUNK_SIZE`） | 前端 `ui/src/shared/services/chunked-upload.ts` |
| 前端并发 | 3（`CONCURRENCY`） | 同上 |
| 会话 TTL | 24h（`86400s`） | `chunked_upload_session_service.py` |
| 秒传指纹 TTL | 7 天（`86400 * 7`） | 同上 |
| 分片暂存根目录 | `storage/chunks/{session_id}/`（`CHUNK_UPLOAD_ROOT` 可覆盖） | `local_storage_service.py`（`DEFAULT_CHUNK_UPLOAD_ROOT`） |

**会话状态存 Redis（非进程内存）**：API 以多 uvicorn worker 运行，进程内字典无法跨 worker 共享，故会话元数据与已收分片集合落在 Redis：

| Redis key | 内容 | TTL |
| --- | --- | --- |
| `chunked_upload:session:{session_id}` | 会话元数据 JSON（account_id / filename / total_size / chunk_size / total_chunks / fingerprint） | 24h |
| `chunked_upload:received:{session_id}` | 已收分片下标 Set（`SADD` 原子幂等，避免并发丢更新） | 24h |
| `chunked_upload:sessions` | 活跃会话 id 跟踪 Set（`SADD` 于 `create`、`SREM` 于 `abort`），供残留暂存目录清理任务比对 | 永久（无 TTL，条目由清理任务回收） |
| `chunked_upload:claim:{session_id}` | complete 并发占用标记（`SET NX EX 300`），防止并发双执行导致双倍计量 | 300s |
| `chunked_upload:fingerprint:{account_id}:{fingerprint}` | 秒传指纹 → `UploadFile.id` 映射（**同账号**有效） | 7 天 |

分片实体暂存在存储后端（`LocalStorageService.save_chunk` → `storage/chunks/{session_id}/{index:06d}.part`，同下标覆盖）。

**完整流程**：

| 阶段 | 接口 | 行为 |
| --- | --- | --- |
| 初始化 | `POST /space/chunked-uploads/init` | 校验 `total_size/chunk_size/total_chunks > 0` 且分片数与文件大小匹配；按套餐校验单文件上限；查秒传指纹（命中直接返回 `{instant: true, upload_file_id}`）；`check_quota` 预校验配额；创建 Redis 会话返回 `session_id` |
| 上传分片 | `POST /space/chunked-uploads/chunk` | 校验会话归属（`session.account_id == account.id`，与 complete/status/abort 一致）；分片写入暂存目录；`SADD` 登记下标；返回 `received / total_chunks / missing_chunks` |
| 查询进度 | `GET /space/chunked-uploads/{session_id}/status` | 断点续传：返回 `received_chunks` / `missing_chunks` / `is_complete` |
| 合并完成 | `POST /space/chunked-uploads/complete` | 校验归属与无缺片 → `SET NX` 原子占用会话（并发双执行时拒绝：`该上传正在处理中`）→ **流式合并**分片为最终对象（边读边算增量 **sha3_256**，不整文件入内存）→ 落 `UploadFile` 记录 → **建档**（可选，`knowledge_base_id`）→ 清理暂存 → 销毁会话 → 登记秒传指纹；失败路径释放占用以便重试 |
| 秒传 | `POST /space/chunked-uploads/instant` | 校验源文件归属 → 预校验板块类型 → `check_quota` → **服务端复制**对象 → 落新 `UploadFile` → **建档**（可选）→ 累加配额 → 登记指纹 |
| 放弃 | `POST /space/chunked-uploads/abort` | 清理暂存目录并销毁会话 |

编排服务：`api/internal/service/chunked_upload_service.py`（`init` / `save_chunk` / `complete` / `instant_upload` / `abort` / `status`）；会话与指纹服务：`api/internal/service/chunked_upload_session_service.py`；路由：`api/app/http/chunked_upload_routes.py`。

**秒传（同账号去重 + 服务端复制）**：

- 指纹 = 文件大小 + 抽样分片哈希（浏览器取**首 / 中 / 尾各 256KB** 合并后 SHA-256）。全文件哈希对 GB 级文件在浏览器端过慢，故为抽样指纹；非安全上下文（`crypto.subtle` 不可用）退化为 `大小-文件名`。
- 命中前提是**同一账号**（Redis key 含 `account_id`），不跨账号复用。
- 秒传**不做硬链接或引用复用，而是服务端复制一份对象**（`copy_object`），并生成独立的 `UploadFile` 记录——保证两个文件的删除语义独立（删除其一时另一个不受影响）。
- 秒传同样**建档**（携带 `knowledge_base_id` 时），与 `complete` 行为一致。

**断点续传**：`status` 接口返回 `received_chunks` / `missing_chunks`，前端仅补传缺片；会话与已收分片在 24h 内有效。

**残留暂存回收（定时任务兜底）**：`complete` / `abort` 会清理暂存目录，但客户端中途放弃且不调 `abort` 时目录会残留（不计配额，Redis 会话 24h 过期后无人知晓）。故由 `internal.task.chunked_upload_tasks.cleanup_stale_chunk_sessions` 兜底回收：

- 遍历 `storage/chunks/` 下每个会话目录，用 `ChunkedUploadSessionService.is_alive(session_id)`（即 `chunked_upload:session:{session_id}` 是否存在）判断是否仍活跃；不活跃即 `shutil.rmtree` 删除并 `SREM` 出 `chunked_upload:sessions` 跟踪集合（`LocalStorageService.cleanup_stale_session_dirs` + `ChunkedUploadSessionService.forget_session`）。
- 调度：celery-beat `chunked-upload-stale-cleanup`，`crontab(minute=45)`（每小时 45 分）；注册于 `api/app/http/celery_app.py`（`TASK_MODULES` + `beat_schedule`）。

**单文件上限按套餐分级**：`StorageQuotaService.resolve_max_file_size_bytes(account_id)` 取生效套餐的 `PlanEntitlement.feature_key = 'max_single_file_gb'` 权益，无权益时回退 `DEFAULT_MAX_SINGLE_FILE_BYTES = 15MB`（常量在 `api/internal/entity/storage_quota_entity.py`）。注意该上限约束的是**单文件总字节数**，单个分片不受限。

> ⚠️ **该上限依赖管理员配置权益**：默认值是 15MB，即**未配置 `max_single_file_gb` 的账号仍传不了大文件**（分片链路会在 `init` 第一步按此上限拒绝）。管理员需在 admin 套餐板块（`/admin/plans`，`PlanManageView.vue`）为套餐添加 `storage_quota_gb`（容量）与 `max_single_file_gb`（单文件上限，单位 GB）两条权益；「存储扩容包」需把 `plan_type` 选为 `storage_addon`。未配置时功能不可用，不是代码缺陷。

**两层防御（顺序保证不留残留）**：

1. **合并 / 复制前预校验板块类型**（`KnowledgeBaseService.assert_upload_allowed`）：避免「把视频传进图片库」这类场景白传几百 MB 后才被拒。
2. **合并前原子预占配额**（`consume_quota`）：`init` 的 `check_quota` 只是快速预检（并发下两个会话可同时通过），真正的占用在合并**之前**用行锁完成「校验 + 累加」。放在合并前是为了避免超额时白合并 GB 级文件；失败路径（合并/落库/建档任一失败）释放预占，**保留会话**以便重试。
3. **建档失败回滚**：`create_document_from_upload_file` 抛异常时，回滚已合并/复制的对象与 `UploadFile` 记录；落库失败亦回收已合并对象，避免孤儿文件。
4. 只有全部成功后才执行破坏性收尾：清理暂存 → 销毁会话 → 登记指纹。

**合并失败的半成品回收**：`LocalStorageService.merge_chunks_to_file` 是流式写本地临时文件，中途失败（缺片、磁盘写失败等）会留下半成品。该方法在 `except` 中回收半成品文件，避免孤儿文件占盘；编排层用 `finally` 兜底清理临时文件。

**后端支持范围**：**全部后端均支持**（P2B-2 已落地）。设计要点是**分片暂存与产物落盘解耦**：
- 分片暂存**永远在本地磁盘**（`storage/chunks/{session_id}/`）——分片是逐块到达的临时数据，与最终后端无关；
- 合并先在本地临时文件完成（流式，不整文件入内存），再由 `RuntimeStorageProxy.upload_local_file` **流式落到运行时激活后端**：COS 走 SDK 多分片上传、OSS 走 `put_object_from_file`、local 走原子 `os.replace`；
- `upload_file.storage_backend` 如实记录**落盘时的激活后端**，下载/URL 按该字段路由，切换后端后历史文件仍可访问。

> 关键意义：修复前分片产物写死 `storage_backend="local"`，导致 >5MB 的文件（含视频素材）切到 COS 后**仍留在本地盘**、下载继续占用服务器带宽。单机小带宽场景下这是致命瓶颈。

**API 清单**：

| 方法 | 路径 |
| --- | --- |
| POST | `/space/chunked-uploads/init` |
| POST | `/space/chunked-uploads/chunk` |
| GET | `/space/chunked-uploads/{session_id}/status` |
| POST | `/space/chunked-uploads/complete` |
| POST | `/space/chunked-uploads/instant` |
| POST | `/space/chunked-uploads/abort` |

> 与单次上传的配额口径差异：单次上传经 `RuntimeStorageProxy` 收口校验；分片上传由 `ChunkedUploadService` 直接调用 `StorageQuotaService.check_quota`（init / instant）与 `add_usage`（complete / instant），语义一致（成功后才计量）。

### 17.14 用户文件中心（虚拟目录树）

用户可见的文件管理面：每账号一棵目录树，聚合「用户上传 / Agent 产物 / 渲染成品 / 平台云端存储」四类来源。

> 沙箱产物（深度思考、`execute_code` 生成的报告/表格/图片等）经
> `sandbox_artifact_collector` 统一回收，以 `source="artifact"` 落入「产物」文件夹——
> 链路与边界见 [10-sandbox-runtime.md §10](10-sandbox-runtime.md#10-沙箱产物回收深思考--execute_code-共用同一实现)。
>
> **产物重名 = 版本号**（2026-11-03）：同一任务反复出片/导出时，`FileCenterService._versioned_name`
> 生成 `报告_v2.pdf` 而不是 `报告(1).pdf`，用户能一眼看出哪份更新；用户上传仍用 `(1)`
> 后缀（上传不是版本迭代）。

**定位（组织层，非存储层）**：
- 物理对象仍归 `RuntimeStorageProxy`（local/cos/oss 切换与配额不变）；
- 删除/恢复仍归 `RecycleBinService`（`resource_type="upload_file"`）；
- 配额仍归 `StorageQuotaService`；
- 本中心只维护「文件在目录树中的位置与展示名」。

**数据模型** `file_center_entry`（`api/internal/model/file_center_entry.py`，迁移 `o9f0a1b2c3d4`）：

| 列 | 说明 |
|---|---|
| `id` / `account_id` / `parent_id` | 节点标识与树结构（`parent_id IS NULL` 表示账号根） |
| `name` / `is_folder` | 展示名与节点类型（folder / file） |
| `upload_file_id` | 文件节点 1:1 指向 `UploadFile`；**不加外键**——回收站物理删除 `upload_file` 后节点需保留，恢复时再挂回，外键会阻塞删除 |
| `source` | 来源：`upload` / `artifact` / `render_output` / `platform` |
| `origin` | 来源标记（如 `knowledge_base` 表示只读来源） |

唯一性：`(account_id, name)`（根级）与 `(account_id, parent_id, name)`（子级）两条 **partial unique index**（Postgres 中 NULL 不参与唯一约束，故必须拆两条）。

**服务与路由**：
- 服务：`api/internal/service/file_center_service.py`（`list_children` / `list_all_files` / `entry_view` / `mkdir` / `rename` / `move` / `import_upload_file` / `upload_and_import` / `delete_node` / `save_content` / `restore_original`）；
- 路由：`api/app/http/file_center_routes.py` → `GET /space/files`、`GET /space/files/all`、`POST /space/files/folders`、`PATCH /space/files/<id>`、`DELETE /space/files/<id>`、`POST /space/files/import`、`POST /space/files/upload`、`POST /space/files/<id>/content`（保存编辑）、`POST /space/files/<id>/restore-original`（恢复原始快照）；
- Agent 侧：`file_center` 工具的 `op=recent` 返回最近生成产物（`entry_id` / `upload_file_id` / `url` / `name` / `created_at`，仅 `source=artifact`）。用户说「刚才那张图 / 上一个文件」时，Agent 先用它取回原产物再编辑/引用，不重新生成（2026-11-03）；
- **响应一致性**：上传/导入响应与列表同结构（`entry_view` 透出 `url` / `size`）；历史缺陷是直接 dump ORM entry，`url/size` 恒为 null。
- **归属校验（P0 IDOR 修复）**：`import_upload_file` 先 `_get_owned_upload_file(account_id, upload_file_id)`——不存在或属他人一律 **404**（不区分，避免探测 ID）；读取/编辑/恢复原始版本同样走该入口，禁止把他人 `upload_file` 挂进自己的文件中心拿可读 URL。
- **删除语义**：
  - 文件节点：**当前版本**入回收站（`resource_type="upload_file"`，可恢复）；**隐藏的原始快照**不单独进回收站，直接物理清理对象 + 记录 + 配额（回收站恢复只重建当前版本节点，快照若单独回收会留下无节点引用、仍占配额的孤儿）；
  - 目录节点：**递归删除全部后代目录与后代文件节点**（历史缺陷只删 folder_ids，文件 entry 残留且 `parent_id` 指向已删除目录，出现「幽灵文件」）；BFS 收集带环防护；
  - 与知识库共用的底层文件只移除节点、不回收文件；原始快照仍被知识库引用时跳过清理。
- **名称校验**：先校验名称再落盘；拒绝空名、超长（`_MAX_NAME_LEN`）、`.`/`..`、控制字符、`/`/`\`。

**与知识库的关系**：`KnowledgeDocument.upload_file_id` 对应文件**不复制**，共用底层 `UploadFile` 与同一套 `StorageQuotaService` 配额。**2026-12-16 已落地融合一期/二期**：文件中心「全部文件」聚合知识库来源只读素材（按物理文件去重、来源筛选、引用信息），支持「加入知识库」（复用同一 `UploadFile`、同库幂等、跨库确认）、统一引用保护（当前整理记录/原始快照/知识文档三处检查，见 `UploadFileService.collect_upload_file_references`）、版本过期提示与最新版重新解析；Agent 产物经统一入口自动收录到「我的资产」系统库（可关闭自动收录/检索）。融合语义与边界见 [02-knowledge-base.md §11.23](./02-knowledge-base.md) 与 [file-center-knowledge-fusion.md](../../superpowers/plans/file-center-knowledge-fusion.md)；上传文件名规范化/扩展名白名单/账号单文件上限统一收敛到 `UploadPolicyService`（`cos_service.py` / `local_storage_service.py` / `file_center_service.py` / `knowledge_base_service.py` / `chunked_upload_service.py` 共用）；跨知识库解析复用与「我的资产」历史产物回填亦已落地（2026-12-17），统一资产关联门面 `UploadFileService.collect_asset_profiles` 配合迁移 `f9c8b7a6d5e4` 的引用查询索引，不建冗余索引表。

**前端页面**（`ui/src/user/views/space/files/ListView.vue`，路由 `/files`，侧边栏「文件中心」入口）：
- 双视图：「我的文件」（目录浏览：面包屑 + 网格卡片 + 新建文件夹/刷新）与「全部文件」（`GET /space/files/all` 平铺分页，卡片点击直接打开文件）；
- 卡片：`ui/src/user/views/space/files/components/FileCard.vue`（基于 `ui/src/shared/components/AppCard.vue` 卡片基座组合）——文件夹/文件图标（图片文件显示缩略图，加载失败回退类型图标）、来源标签、hover 显示操作（重命名 / 移动 / 删除，「全部文件」视图不显示操作）；
- 删除与重命名/移动均为自定义弹窗（删除移入回收站、可恢复）；空目录显示引导文案 + 新建主操作；
- UI 元素走统一抽象层：`ui/src/shared/components/` 下的基座组件（`AppButton` 按钮 / `AppCard` 卡片 / `AppEmpty` 空状态 / `AppTag` 语义标签 / `AppModal` 与 `AppConfirmModal` 弹窗），页面与业务组件基于基座组合，颜色与圆角全部取自主题 token；约定见根目录 `AGENTS.md`「前端组件抽象与主题规范」；
- 数据契约：`ui/src/shared/services/file-center.ts` 统一以 `BaseResponse<T>` 标注并解包 `response.data`（历史缺陷：曾直接返回整个响应体，页面读不到 `items` 长期空白，2026-10-04 修复）。

**数据一致性**：账号删除走「回收站 + 留存期到期 `purge_account` 全量清空」，其清理清单已覆盖 `file_center_entry`；测试环境历史遗留的「账号已不存在」孤儿节点（2 条）已由迁移 `e2f3a4b5c6d7` 清理（幂等：按 `account` 行不存在判定，对生产同样安全）。

### 17.15 文件预览（自研统一组件）

**单一入口**：`ui/src/shared/components/FilePreviewPanel.vue`——浏览器侧渲染，**零外部预览服务**（2026-10-14 下线 kkfileview：外部服务有 SSRF 风险、够不到用户本机文件、不可主题化）。

| 类型 | 渲染方式 |
|---|---|
| docx / xlsx / pptx / pdf | `@vue-office/docx`（docx-preview）/ `excel`（SheetJS）/ `pptx` / `pdf`（pdf.js）——**只读渲染，无编辑能力**；三级降级：URL 直连 → 失败时 `fetch` 取 ArrayBuffer 重试 → 仍失败则显示错误原因 + 下载 |
| Markdown（md/markdown） | 与对话**同源**的 `useMarkdownRenderer`（markdown-it + highlight.js + 仅允许 http/https 链接 + 代码复制按钮），不再显示源码标记 |
| CSV / TSV | 解析成表格（支持引号包裹、引号内换行、`""` 转义；上限 200 行 × 30 列，超出提示） |
| JSON | `JSON.parse` 后缩进格式化；解析失败按原文展示 |
| 文本 / 代码 | `<pre>` 直出（截断 200KB，避免超长日志卡页） |
| 图片 / 视频 / 音频 | 原生 `<img>` / `<video controls>` / `<audio controls>` |
| 旧格式 doc/xls/ppt | 明确提示「旧版格式，请另存为 docx/xlsx/pptx 后预览」+ 下载 |
| 其它 | 明确提示「浏览器无法直接渲染」+ 下载 |

**格式适配补齐（2026-10-19）**：此前 Markdown 走 `<pre>` 直出（用户看到的是源码标记，反馈"打开预览全是标识符"）、
CSV 不落表格、Office/PDF 渲染失败时是**空白面板**（无错误提示、无兜底）。本次统一按扩展名分派：
Markdown 走对话同源渲染器；CSV/TSV 解析成表格；JSON 缩进格式化；Office/PDF 补 `rendered`/`error`
状态与「URL → ArrayBuffer → 下载」三级降级；旧版 doc/xls/ppt 给「另存为新格式」指引。

**文档预览依赖的持久化注入（2026-10-19，避免每次部署重新做本地适配）**：
`@vue-office/*` 四个渲染器随前端 bundle 打包，本身无 CDN 依赖；唯一的外部运行时依赖是
pdf.js 的**中文字符映射表（cmaps）与标准字体**——其默认 `staticFileUrl` 指向
`https://unpkg.com/pdfjs-dist@3.1.81/`，离线/国内生产环境拉不到会表现为「PDF 空白或中文缺字」。
现改为**资产入库 + 构建期校验，零外部 CDN、零额外 npm 依赖**：

- 资产随仓库持久化在 `ui/public/pdfjs/`（来源 **pdfjs-dist@3.1.81**，Apache-2.0；`cmaps/` 168 个
  `.bcmap` + LICENSE，`standard_fonts/` 20 个文件；版本与来源见目录内 `SOURCE.txt` / `LICENSE`）；
  `vite build` 会把 `public/` 原样复制进产物，无需构建期下载或复制脚本；
- `ui/scripts/verify-preview-assets.mjs` 在 `prebuild` / `prebuild:desktop` / `prebuild-only` /
  `preserve`（即 `npm run build`、`npm run build:desktop`、`npm run serve` 之前）校验资产数量与
  关键文件（`Adobe-GB1-UCS2.bcmap`、LICENSE），**缺失/数量不符直接失败**——不让构建产出
  "能打开但中文乱码"的镜像；
- **刻意不引入 `pdfjs-dist` npm 依赖**：它带可选 `canvas` 原生模块（Node 24 无预编译包，
  可能触发源码编译），会把部署重新拖回"环境适配"；资产直接入库最稳；
- `FilePreviewPanel` 给 `VueOfficePdf` 传 `staticFileUrl = ${BASE_URL}pdfjs/`，兼容 web（`/`）
  与桌面端构建（`./`）；
- 产物自检：`dist/pdfjs/cmaps/Adobe-GB1-UCS2.bcmap` 存在（169 个 cmaps 条目 + 20 个字体），
  生产镜像内 `GET /pdfjs/cmaps/Adobe-GB1-UCS2.bcmap` 返回 200（非 SPA 兜底）。

因此新环境部署只需 `npm install` + `npm run build`（`ui/Dockerfile` 已自动执行），**不再需要
手工拷贝预览资产或联网拉 CDN**。升级 pdf.js 资产：下载对应版本 pdfjs-dist 覆盖
`ui/public/pdfjs/{cmaps,standard_fonts}`，同步更新 `SOURCE.txt` 与校验脚本里的期望数量。

**当前挂载点（接线现状，2026-10-19）**：
- ✅ **admin 存储页**：`AdminStorageView.vue` 预览弹窗（`GET /admin/storage/migration/files` 的 `url` 字段经 `RuntimeStorageProxy.get_file_url` 生成；COS 后端默认短时预签名 URL，local 后端为带 `exp/sig` 的签名 URL）；
- ✅ **用户侧右侧工作台「文件」作业面**（`FileWorkbenchPanel.vue`，registry `file`）：三个入口——① `export_document` 工具结果声明 `workbench={type:"file", url, entry_id, upload_file_id}`（导出完成自动打开）；② 文件中心列表点击（`openWorkbench`）；③ 对话内产物卡片「预览」。工作台容器已上提全局布局（`ui/src/user/layouts/components/WorkbenchDock.vue`；窄屏为覆盖抽屉）；**容器全局、状态按作用域隔离**（2026-10-21）：对话页按 `conversation_id` 各存一份导航栈，非对话页用全局作用域，切换会话不串内容；
- ✅ **文件中心列表**（`ListView.vue`）：点击文件打开右侧工作台（不再 `window.open` 新标签）；页头展示存储用量（与知识库同一套 `StorageQuotaService`）。

**编辑（双快照，2026-10-19 用户拍板）**：
- 语义：任一时刻只保留**原始版本 + 最新版本**两份；首次编辑自动留存原始快照（`file_center_entry.original_upload_file_id`），中间修改版本静默清理（对象 + 记录 + 配额释放）。
- 支持范围：**文本类**（前端编辑器 + `save_content` 文本白名单）；**docx/xlsx/pptx/pdf**（小钰结构化编辑，见下）；**手动可视化编辑覆盖 docx/xlsx/pptx/pdf**（docx 含段落级富文本；PDF 含页级操作、正文视觉替换与高亮框选）。
- 入口与端点：工作台「文件」面板「编辑」（需 payload 带 `entry_id`）→ 保存 `POST /space/files/<id>/content`（`base_version` = 打开时的 `upload_file_id`，乐观锁防覆盖）→「恢复原始版本」`POST /space/files/<id>/restore-original` →「让小钰改」（指令交回对话输入框，跨页经 compose store 交接）。
- **手动可视化编辑（2026-10-19 自研扩展包）**：**xlsx** → `SpreadsheetEditor.vue`（交互基准 Univer/Excel：多工作表标签 / 单元格选中与编辑 / 追加行，保存 diff 成 `set_cell`/`append_row`）；**pptx** → `SlidesEditor.vue`（交互基准 PPTist：页列表 / 标题 / 正文要点 / 加页 / 删页，diff 成 `set_slide_*`）；**docx** → `DocxEditor.vue`（段落级编辑 + **富文本格式：对齐 / 粗体 / 斜体 / 下划线 / 颜色 / 字号（整段 run）** + 表格单元格 + 追加段落，diff 成 `set_paragraph`/`set_paragraph_format`/`set_table_cell`/`append_paragraph`）；**pdf** → `PdfEditor.vue`（**pdf.js 自绘 canvas**（vendored `public/pdfjs/pdf.min.js`，不新增 npm 依赖）：删除 / 上移下移 / 旋转页 + **正文文字视觉替换**（按文本块坐标覆盖）+ **高亮批注框选**（canvas 拖拽）+ 页眉页脚居中叠加文字 + 元数据，diff 成 `delete_page`/`move_page`/`rotate_page`/`replace_text`/`add_highlight`/`add_text`/`set_metadata`；视觉替换不改原内容流，复制/搜索仍可能命中旧文本；旋转页暂不支持框选）。四者均经 `GET /space/files/<id>/structure` 读取 + `POST /space/files/<id>/ops` 保存，与「让小钰改」**同一引擎、同一版本链**；保存只提交结构化 ops，不在前端生成二进制。

**小钰改（结构化编辑，2026-10-19）**：
- 平台侧 `api/internal/service/document_edit_service.py`（纯字节进出、无 DB）：docx 段落/表格（replace_text / set_paragraph / append_paragraph / set_table_cell / set_paragraph_format）；xlsx 单元格/区域（set_cell / set_range / append_row / add_sheet / rename_sheet）；pptx（set_slide_title / set_slide_bullets / set_shape_text / add_slide / delete_slide）；pdf（delete_page / move_page / rotate_page / replace_text / add_highlight / add_text / set_metadata——页级操作、正文视觉替换（不改原内容流）与高亮）；文本 set_content / replace。读取有截断上限（段落 300 / 表 20 / 行 100 / 幻灯片 60 / PDF 页 100）。
- 工具：`read_document`（entry_id → 结构 + `base_version`）→ `edit_document`（entry_id + base_version + ops → 新版本 + `workbench` 声明自动打开右侧预览）；写回走 `FileCenterService.save_file_bytes`（双快照 + 乐观锁）——**用户手动编辑与 Agent 编辑共用同一版本链与同一份当前版本**。

**用户端验收入口**：`api/scripts/e2e_file_editing.py`（容器内一条命令：登录 → 对话导出四格式 → 结构读取 → 手动 ops 编辑 + 恢复原始 → 小钰改 → 沙箱注入 → 当前版本 URL/CORS；2026-10-19 实测 **PASS 11 / FAIL 0 / SKIP 0**）。注意两处契约：① 用例每次用唯一文件名（小钰会因同名文件主动拒绝重复导出）；② 编辑/恢复会更换当前版本对象，验 URL 必须重新读取文件中心（不要用导出时的快照）。

**COS 桶 CORS 是硬前提（新环境部署必配）**：文档类预览组件内部用 `fetch` 读取文件字节，跨域依赖桶 CORS；未配置时 `OPTIONS` 预检返回 403、响应无 `Access-Control-Allow-Origin` → **表现为「只有媒体类文件能预览、文档类全部打不开」**（媒体用原生标签，不受 CORS 限制）。本环境桶已于 2026-10-19 配置（AllowedOrigin `*` / GET+HEAD / ExposeHeader `ETag, Content-Length, Content-Range, Accept-Ranges`）。排查方法：

```bash
curl -sI -H "Origin: http://127.0.0.1:3000" "<文件COS地址>" | grep -i access-control
# 无输出 = 浏览器跨域 fetch 会被拦截（文档预览不可用）；应有 Access-Control-Allow-Origin
```


### 17.16 云端存储与本机磁盘双口径 + 本机文件中心（2026-10-21）

**统一计费**：文件中心与知识库的所有云端写入都经 `RuntimeStorageProxy` → `StorageQuotaService`，
共用同一个账号配额（基线 5GB / 套餐 `storage_quota_gb` / 已购扩容包）；`desktop_local`
（用户电脑）文件**不经过该代理、不占云端配额**。

**用量接口**：`GET /space/storage/usage`（读 `X-Device-Id`）在原有 4 个字段外新增：

| 字段 | 口径 |
|---|---|
| `cloud.file_center_bytes/count` | 云端文件中心（当前版本 + 原始快照，`upload_file.id` 去重；与知识库双引用时归文件中心） |
| `cloud.knowledge_bytes/count` | 云端知识库文档 + 解析帧（按 `upload_file.id` / frame key 去重） |
| `cloud.other_bytes` | `max(used_bytes - 文件中心 - 知识库, 0)`；含外部数据源文本、回收站留存等无 UploadFile 的占用 |
| `cloud.unaccounted_bytes` | 对象统计高于计费用量的差额，作为数据健康指标 |
| `local.available/device_id` | 仅在请求带 `X-Device-Id` 时为 true；Web 无设备头返回 false，不泄漏其他设备 |
| `local.knowledge_bytes/count` | 当前设备 `desktop_local` 知识库文件 |

云端总量仍以 `account_storage_usage.used_bytes` 为权威，分类只做拆分；本机数字不参与配额。
**当前数据可能存在历史/未计费对象**（`unaccounted_bytes > 0`），卡片会显式提示，不伪造“分类之和等于 used”。

**前端组件**：`ui/src/shared/components/StorageUsageCard.vue`（`panel` / `inline` 两种形态）+
`useStorageUsage` + `formatBytes`，同时供知识库详情（`UsagePanel` 薄包装）与文件中心顶部使用；
文案统一“云端存储”，本机区明确“不占云端容量、仅本设备可见”。

**本机文件中心（桌面端专属）**：
- Web 端文件中心只列云端文件；`X-Device-Id` 存在时桌面客户端显示“本机文件”页签。
- 本机目录：`文档/钰见我本地素材/文件中心`；上传=桌面端 `copyLocalFile` 本地复制（重名加序号），
  **不经服务端上传、不计配额**；打开/在文件夹中显示走本机路径；移动/删除后提示“文件已被移动或删除”。
- 本机文件**不写入 `file_center_entry`**：目录由桌面端 `listLocalFiles` 实时读取，避免设备私有元数据跨设备泄漏；
  统计由桌面端汇总后交给容量卡片的 `localFileCenter`。
- 实现：`desktop/local-file-service.js`（list/stat/copy + 越界校验）、`main.js` IPC、`preload.js`
  暴露 `pickFiles/listLocalFiles/copyLocalFile/statLocalPath/openLocalPath/revealLocalPath/deleteLocalPath`；
  打包清单 `build.files` 已登记 `local-file-service.js`（`check:packaging` 守卫）。

**本机知识库导入**：见 [02-knowledge-base.md §12.2](02-knowledge-base.md#122-本机知识库用户导入2026-10-21)。


**用户主动彻底删除（2026-10-21）**：回收站每行新增「彻底删除」按钮（不可恢复），
接口 `DELETE /space/recycle-bin/<id>` → `RecycleBinService.purge_user_item`：

- 仅 `status=pending` 的条目可操作；`restored/expired` 一律拒绝，避免「删除→恢复→再彻底删除」循环刷配额；
- 物理清尾复用定时 `purge_expired` 的同一 `purge_resource`，成功后标记 `expired`；
- 云端条目立即释放配额；`desktop_local` 移入本机回收站、释放 0（本机文件从未计入云端）；
- 返回 `released_bytes`（快照中非本机对象按 key 去重求和），前端提示释放量；
- 彻底删除后不可恢复，但仍保留 expired 记录供审计，用户可再「清理已销毁记录」。

**真机闭环（2026-10-21）**：10 字节临时文件 → 上传后 `used_bytes +10` → 删除入回收站后不变 → 彻底删除后 `-10`，接口返回 `released_bytes=10`、条目转 `expired`；验证了「删除不释放、彻底删除才释放」的防刷语义。

**admin 回收站同源（2026-10-21）**：`DELETE /admin/recycle-bin/<id>` → `RecycleBinService.purge_admin_item`，不分用户可见类型（可清理 app/workflow/skill/mcp/api_tool/system_prompt 等 admin-only 资源），同样仅 pending、复用 `purge_resource`、立即释放云端容量并标记 expired；管理页操作列与用户端一致提供「彻底删除」+确认弹窗。管理端不展示容量计费文案，但若清理的是用户云端文件，仍会释放该用户的云端配额。

**状态落库修复（2026-10-21）**：`purge_resource` / `restore_resource` 内部可能触发 `BaseService` 的 auto-commit → `db.session.remove()`，使先前查询的 RecycleBin ORM 实例脱管；随后 `item.status = "expired/restored"` 不会落库（现象：显示删除成功但刷新仍 pending，一键清理找不到 expired）。现统一改为 `_persist_status()` 按主键直接 UPDATE；恢复接口 `expire_all()` 后重查返回，避免响应仍是旧状态。

**一键清理语义（2026-10-21）**：`DELETE /space/recycle-bin/expired` 与 `/admin/recycle-bin/expired` 改为 `purge_and_cleanup_expired`：先对**已到期 pending** 执行物理销毁（失败保留 pending 并计入 failed），再移除 expired 记录；用户端按 `user/agent` 范围，管理端按请求来源过滤。返回 `{purged, failed, total, cleaned}`，前端在 failed>0 时明确提示。


**管理端容量统计卡片（2026-10-21）**：`GET /admin/storage/usage` → `StorageConfigService.get_usage_summary`，
平台级**对象统计**（不做容量计费，不含回收站留存对象）：

- 总量/文件数/涉及账号；
- 云端拆分：文件中心 / 知识库 / 其他（文件中心优先、upload_file.id 去重）；
- 本机拆分：用户设备 `desktop_local` / 服务器本地 `local`；
- 后端分布：cos / oss / local / desktop_local；
- 占用最高 5 个账号（名称 + 字节 + 文件数）。

前端 `AdminStorageUsageCard`（`ui/src/admin/components/`）置于 `/admin/storage` 顶部，提供刷新；
文案明确“管理端不做容量计费”。
