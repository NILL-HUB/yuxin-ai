# 全局容量云盘 + 回收站计量与按知识库拆分（2026-10-27）

> 状态：**Phase 0–3 已落地（2026-10-28）**；Phase 4 文档已同步，UI 已重建待视觉验收。
> Phase 0（三处断链）2026-10-27 落地；Phase 1（`size_bytes` 迁移、回收站分类、按库拆分、账号级上限）、Phase 2（卡片/回收站/管理端 UI）与 Phase 3（80%/90% 预警、自动清理通知、超限引导）2026-10-28 落地并完成真实接口冒烟。
> 前置计划：[存储容量统计与本地文件中心（2026-10-21）](2026-10-21-storage-usage-and-local-file-center.md)（仍在途；本计划在其之上扩展，不另起配额机制）。

## 一、结论先行：底座已存在，缺的是“可见性与归因”

用户提出的“全局可扩容容量云盘”**不需要新建配额引擎**——现有实现已是全局口径：

| 事实 | 代码位置 |
|---|---|
| 账号已用容量是**全局单计数器**（文件中心、知识库、外部数据源、Agent 产物都走同一入口累加） | `account_storage_usage.used_bytes`；`StorageQuotaService.consume_quota/add_usage` |
| 总配额 = `max(基线 5GB, 生效套餐 storage_quota_gb) + 已购存储扩展包` | `storage_quota_service.resolve_total_quota_bytes` |
| 上传前置校验对所有路径生效（素材严格、成品宽让） | `check_quota` / `check_quota_allow_overflow`；`RuntimeStorageProxy.upload_file/upload_bytes`、`chunked_upload_service`、`external_data_source_service` |
| 扩容入口已存在（会员中心 + `storage_addon` 订单） | `resolveUpgradeUrl()` → `/membership`；`order_service` 的 `storage_addon` |
| 已用容量含**回收站留存中的字节**（删除不释放，purge 才释放） | `recycle_bin_handlers._release_storage_quota` 注释与实现 |

缺的是三件事：

1. **回收站占用不可见**：`get_usage_summary` 只有 `file_center / knowledge / other` 三桶，回收站被混进 `other_bytes`，用户看到“空间不足”却不知道 50GB 在回收站。
2. **知识库不能按库拆分**：只能看到“知识库总占用”，看不到 A 库、B 库各多少，无法定向清理。
3. **全局入口缺失**：`StorageUsageCard` 目前只在知识库详情页与文件中心列表顶部出现，用户感知为“知识库容量”而非“我的云盘”。

因此本计划的定位是：**扩展 `StorageQuotaService` 的账本粒度 + 前端可视化 + 回收站计量**，不新建第二套配额/计费机制。

## 二、产品规则（需确认，附建议默认值）

| # | 规则 | 建议默认 |
|---|---|---|
| R1 | 云端配额口径 = 所有非 `desktop_local` 的 `upload_file.size` + 回收站 `pending` 条目字节；本机文件不计云端配额，单独展示 | 维持现状，仅把回收站从 `other` 拆出 |
| R2 | 回收站条目计量 = 主文件 + 帧文件 + 整库文档主文件（复用 `_snapshot_cloud_bytes`，按 key 去重、排除 `desktop_local`） | 新增 `recycle_bin.size_bytes`，仅统计 `pending` |
| R3 | 按知识库拆分：每个文件**只计一次配额**；库内行同时展示「独占」与「共享（已计入其他分类）」两列 | 独占 = 该库是文件最早引用方且未进文件中心；共享 = 还被其他库/文件中心引用。这样 `Σ独占 + 文件中心 + 回收站 + 其他 ≈ used_bytes`，用户也能看到“含共享”的直觉数字 |
| R4 | 可扩容：复用会员套餐与存储扩展包，不新增计费项 | 维持现状 |
| R5 | 超限行为：素材上传严格拒绝、成品入库宽让（仅剩余 ≤ 0 拒绝），均维持现状 | 维持现状 |
| R6 | **账号级回收站容量上限 + 最旧优先自动彻底销毁** | **已采纳（2026-10-27 用户决定：当前无真实用户数据，直接做账号级容量管理）**。默认：上限 = `min(总配额 × 20%, 20GiB)`、下限 1GiB；删除新条目时若超限，按 `expire_at` 最旧优先清理旧条目（同一事务），新条目自身超上限则「入站 → 立即 purge」（不留在回收站，底层对象与配额一并释放）并提示；每小时维护任务兜底套餐降级/上限调低（每账号单轮最多 20 条、单轮最多 50 个账号）；自动清理写 `audit_log`（站内通知归 Phase 3）。开关 `auto_purge_enabled` 默认 true |
| R7 | 账号删除（`account` 资源）不套用回收站配额口径 | 固定 30 天、不计入用户可见回收站占用 |

### 2.1 术语澄清：“桶”是逻辑统计分类，不是 COS 存储桶

本文与接口里的“分桶 / bucket”指**用量账本的逻辑分类**（`_USAGE_BUCKET_SQL` 的 `GROUP BY bucket`）：
`cloud_file_center` / `cloud_knowledge` / `cloud_recycle`（新增）/ `cloud_other`，以及 `local_*`。
它只影响“这笔字节算在谁的账上、前端怎么展示”，**不改变文件实际存在哪里**。

COS 存储桶（`storage_config.configs.bucket`）是**物理容器**：所有账号的文件都在同一个物理桶里，
按对象 key 前缀区分；系统里没有“每个知识库一个 COS 桶”，也不需要为计量新建物理桶。
前端文案统一用“容量分类 / 占用明细”，避免与 COS 桶混淆。

### 2.2 共享文件：定义与例子

**定义**：同一份物理字节（同一个 `upload_file.id`）被两个及以上归属方同时引用。
容量只能计一次，否则分类之和会超过 `used_bytes`。

**例 1：文件中心“加入知识库”**
- 用户在文件中心上传 `产品手册.pdf`（100MB）→ 创建 1 个 `upload_file`（UF1）+ 1 个文件中心节点；`used_bytes += 100MB`。
- 点“加入知识库 A” → 在 A 里创建 `knowledge_document`，`upload_file_id = UF1`；**没有再次上传**，物理仍只有 100MB。
- 此时 UF1 同时被文件中心与 A 库引用。若两边都计 100MB，明细会显示 200MB，但实际只占 100MB。
- 现行 `_USAGE_BUCKET_SQL` 的规则是“文件中心优先”，所以 UF1 只算在文件中心；A 库那一行显示“共享 100MB（已计入文件中心）”。
- 若用户随后删掉文件中心节点，`FileCenterService._is_upload_file_shared_with_knowledge` 会发现 A 库仍引用 UF1，只删节点不删对象；UF1 变成 A 库独占，账本随之迁移。

**例 2：同一个文件加入两个知识库**
- 文件中心上传 1 次（UF1，100MB），分别“加入知识库 A / B”。
- A、B 各有一条 `knowledge_document` 指向 UF1；物理仍 100MB。
- 推荐规则：按 `ROW_NUMBER() OVER (PARTITION BY file_id ORDER BY kb.created_at, kb.id)` 归给最早引用的 A 库（独占 100MB），B 库显示“共享 100MB（已计入 A 库）”。
- 若产品上更希望 B 也显示 100MB，则用 R3 的“共享”列展示，不重复计入总账。

**例 3：视频帧文件**
- 一个视频素材抽取 100 张关键帧，每帧是独立 `upload_file`（例如 50KB/张），通过
  `knowledge_segment.metadata->>'frame_url'` 关联 `upload_file.key`。
- 它们属于该视频所在知识库；若历史数据里两个 segment 指向同一帧，按 `key` 去重只计一次
  （`_snapshot_cloud_bytes` 与 `_USAGE_BUCKET_SQL` 都已按 key 去重）。
- 帧不会被“加入文件中心”，所以通常不构成跨分类共享；但整库删除时帧与主文件一起进回收站计量。

**例 4：文件编辑的双快照**
- 文件中心编辑后保留“原始版本 + 当前版本”两条 `upload_file` 记录（`original_upload_file_id` 指向原版）。
- 这不是“共享”，而是两份真实字节，配额两份都计；删除节点时原版会被物理清理并释放配额。
- 它说明按 `upload_file.id` 计量、不能按“文件中心节点数”计量的原因。

## 三、技术设计

### 3.1 数据模型（单一权威：回收站条目自带体积）

- 迁移：`recycle_bin` 新增 `size_bytes BIGINT NOT NULL DEFAULT 0`；新增索引 `(deleted_by, status)`（用户回收站按账号汇总）。
- 写入：`RecycleBinService.delete_resource()` 在快照生成后调用 `_snapshot_cloud_bytes(snapshot)` 得到体积并落库；`record_os_file_deletion()` 的 `os_file` 体积记 0（本机字节不占云端配额）。
- 回填：迁移内用 JSONB 表达式按 `resource_type` 回填存量 `pending` 行（`upload_file` / `knowledge_document` / `knowledge_base`，含 `frames`），排除 `storage_backend='desktop_local'`。
- 读取：
  - 回收站列表/概览直接返回 `size_bytes`（列表已 `defer(snapshot)`，不读快照）。
  - 用量汇总新增 `cloud.recycle_bytes`；`other_bytes = used - file_center - knowledge - recycle`（下限 0）。

### 3.2 用量接口扩展

`GET /space/storage/usage`（`knowledge_mcp_routes.py`）响应新增：

```jsonc
{
  "cloud": {
    "file_center_bytes": 0, "knowledge_bytes": 0,
    "recycle_bytes": 0,            // 新增：回收站 pending 占用
    "other_bytes": 0,              // 口径调整：不再含回收站
    "unaccounted_bytes": 0
  }
}
```

其余字段保持兼容（顶层 4 字段、`local` 不变）。

### 3.3 按知识库拆分接口

新增 `GET /space/storage/knowledge-bases`：

```jsonc
{
  "items": [
    { "id": "...", "name": "A 库", "storage_location": "cloud",
      // 独占：真正计入该库配额的字节（文件中心优先、跨库按最早引用归属）
      "cloud_bytes": 123, "cloud_file_count": 4,
      // 共享：仍被该库引用、但已计入文件中心/其他库的字节（仅展示，不进总账）
      "shared_bytes": 100, "shared_file_count": 1,
      "local_bytes": 0, "local_file_count": 0 }
  ],
  "total": 12, "page": 1, "page_size": 20, "total_pages": 1,
  "attribution_rule": "file_center_first_earliest_kb"
}
```

聚合规则（单一 SQL，按 `upload_file.id` 去重后再归属）：

1. 文档主文件：`knowledge_document.upload_file_id`；
2. 帧文件：`knowledge_segment.metadata->>'frame_url'` 关联 `upload_file.key`；
3. 排除 `desktop_local`（单独计入 `local_*`，仅展示不计云端）；
4. 与文件中心共用的文件**只计入文件中心**（`file_center_entry.upload_file_id / original_upload_file_id`）；
5. 跨库共享文件按 `ROW_NUMBER() OVER (PARTITION BY file_id ORDER BY kb.created_at, kb.id)` 取最早库归属，其余库不再计；
6. 仅统计 `knowledge_scope='user_content' AND owner_account_id = 当前账号`；
7. `cloud_bytes` 只含“本库是唯一归属方”的文件；`shared_bytes` 含“本库也引用、但归属在别处”的文件；
   两列都按 `upload_file.id`（帧按 `key`）去重，故 `Σcloud_bytes` 与 `knowledge_bytes` 的差异只来自
   `unaccounted`（无 UploadFile 的占用），不再有重复计数。

### 3.4 前端

- `StorageUsageCard`（`ui/src/user/components/StorageUsageCard.vue`）：
  - 分桶行新增「回收站」：显示字节 + 「去清理」链接；点击知识库行打开 `KnowledgeStorageBreakdownModal`（新组件，放 `user/components/storage/`）。
  - 卡片保持只吃 props；弹窗内部用新 service 拉数据，避免每个入口各写一份。
- 回收站页（`ui/src/user/views/space/recycle-bin/ListView.vue`）：
  - 每条显示 `size_bytes`；顶部显示「回收站共占用 X GB」与「彻底删除可释放」提示。
- 全局入口：文件中心顶部卡片升级为完整云盘视图（总容量/已用/剩余/四桶/本机/扩容），知识库详情页卡片保留；暂不新增独立路由，避免与文件中心重复。
- i18n：`storageUsage`、`userRecycleBin` 两个模块 zh-CN/en-US 同步新增键，跑 `npx vitest run src/i18n/__tests__/parity.spec.ts`。

### 3.5 账号级容量管理（已定，Phase 1 一并落地）

- **回收站上限**：`cap = min(total_quota × account_cap_percent, account_cap_max_bytes)`，下限 `account_cap_min_bytes`；
  默认 20%、20GiB、1GiB，全部走 `global_control_config.recycle_bin`（admin 可调）。
- **删除时准入**：`delete_resource` 在同一事务内按 `expire_at` 最旧优先彻底销毁旧条目，直到新条目能容纳；
  新条目自身超过 cap 时**入站后立即 purge**（不留在回收站，保证底层对象与配额一并释放），
  删除接口响应返回 `oversize_purged: true`，前端明确提示。
- **每小时维护任务巡检**：`run_recycle_bin_expiration` 在到期销毁后调用
  `enforce_account_caps`，按占用降序挑账号，每账号单轮最多清 20 条、单轮最多 50 个账号；
  套餐降级/上限调低导致的超限在小时级收敛，写 `audit_log`（站内通知归 Phase 3）。
- **开关**：`auto_purge_enabled` 默认 true；关闭后只做超额告警，不自动删除。
- **账号删除（`account`）**：不参与回收站上限（R7），避免“用户注销后资产被回收站上限提前清空”。

### 3.6 预警（Phase 3）

- 80% / 90% 阈值触发主动动态（复用 `ProactiveEventService` + 投递分级 L0–L3），文案带“回收站占 X GB，可一键释放”。
- 不在本阶段新建通知通道。

## 四、分期与验收

### Phase 0：三处断链（已落地 2026-10-27）

- 到期任务串 `purge_and_cleanup_expired`，单轮上限 200 条。
- 列表 `defer(snapshot)`，`device_info` 走 JSONB 路径。
- 恢复后 `reindex_document_vectors` + 异步任务重建文本/视觉向量。
- 验收：`api/test/internal/service/test_recycle_bin_*.py`、`api/test/internal/task/test_recycle_bin_expiration_task.py` 全绿（实测 120 passed）。

### Phase 1：计量底座 + 账号级容量管理（✅ 2026-10-28 落地）

- 迁移：`recycle_bin.size_bytes` + 索引 + 存量回填；`global_control_config` 新增 `recycle_bin` section
  （`auto_purge_enabled` / `account_cap_percent` / `account_cap_max_bytes` / `account_cap_min_bytes`）。
- `delete_resource` 写入体积；超上限时同事务最旧优先清理；新条目自身超限则「入站 → 立即 purge」并返回 `oversize_purged`。
- 每小时维护任务巡检：`enforce_account_caps` 收敛套餐降级/上限调低后的超限（每账号单轮 20 条、单轮 50 个账号）+ 审计。
- `get_usage_summary` 新增 `recycle_bytes`；`other_bytes` 口径调整。
- 新接口 `GET /space/storage/knowledge-bases`（分页 + 搜索，返回 `cloud_bytes` / `shared_bytes`）。
- 测试：
  - 删除知识库/文档/上传文件后 `size_bytes` 正确（含帧、去重、桌面本地排除）；
  - `recycle_bytes` 与 pending 行求和一致；
  - 账号上限：超限时最旧先清、新条目自身超限入站后立即 purge、开关关闭只告警；
  - 按库聚合：共享文件唯一归属、文件中心优先、`cloud_bytes + shared_bytes` 语义正确；
  - 存量回填脚本幂等。

### Phase 2：前端可见性（✅ 2026-10-28 落地）

- `StorageUsageCard` 四分类 + 回收站行 + 知识库 drill-down 弹窗（独占/共享两列）。
- 回收站页显示单条体积、总占用、上限与「彻底删除可释放」。
- `list_recycle_bin_items` 工具同步返回每条 `size_bytes` 与账号回收站 `usage`（总占用/上限），
  小钰可直接回答“回收站占了多少、清哪些能释放”。
- 删除确认弹窗：内容超过回收站上限时明确提示“将直接彻底删除、不可恢复”。
- 测试：组件单测（props → 行渲染、点击 → 弹窗、`released_bytes` 提示）+ i18n parity。

### Phase 3：预警与引导（✅ 2026-10-28 落地）

- 80% 软提醒 / 90% 高优先级预警：日巩固任务调用 `check_storage_quota`，摘要带
  “其中回收站占 X GB，可到回收站彻底删除释放”；两级 source_id 分开幂等。
- 每小时巡检自动清理后写主动动态 `storage_recycle_auto_purge`（同账号每天一条），
  审批页“去处理”直达 `/recycle-bin`。
- 配额不足错误文案改为“可先到回收站彻底删除不再需要的内容，或购买存储扩展包”。
- 删除成功回执：`oversize_purged` 提示“已直接永久删除、不可恢复”；
  `auto_purged_count` 提示自动清理了几项旧内容。

### Phase 4：文档与验收

- 更新 `docs/prd/modules/06-file-storage.md`（全局云盘口径、容量分类、按库拆分）、`docs/prd/product-vision.md` 第 27 条。
- 新增 API 文档到 `docs/api/` 并在 `docs/README.md` 登记。
- 真机验收：删除大知识库 → 卡片显示回收站占用 → 逐库清理 → 容量释放；账号回收站超上限时自动清理可见；
  桌面/Web 双端。

## 五、风险与回滚

| 风险 | 处置 |
|---|---|
| 存量 `size_bytes` 回填不准 | 回填只处理 pending；运行期以 `_snapshot_cloud_bytes` 为准；差异用 `unaccounted_bytes` 暴露，不伪造相等 |
| 按库拆分与总占用对不上 | 明确 R3 唯一归属规则；接口返回 `attribution_rule` 说明字段；监控差异 |
| 回收站字节与 `used_bytes` 漂移 | 增加只读对账任务（`SUM(upload_file.size) + SUM(recycle.pending.size)` vs `used_bytes`），只告警不自动改数 |
| 前端卡片改动影响知识库详情/文件中心 | 卡片 props 向后兼容，新增字段可选；两条入口单测覆盖 |
| 迁移锁表 | 仅加列 + 索引；回填分批（按 id 区间），可重入 |

## 六、已定与待定

**已定（2026-10-27）**
1. 账号级容量管理直接落地：全局配额（现有）+ 回收站上限 + 最旧优先自动清理（R6）。
2. 按库拆分采用“独占 + 共享”双列，配额只计独占（R3）。
3. 全局入口放文件中心顶部，复用现有卡片与路由；知识库详情页卡片保留。

**待定（不阻塞 Phase 1 后端）**
1. 回收站上限默认 20% / 20GiB 是否符合运营预期；可先用默认值上线，admin 随时调。
2. 前端弹窗的具体信息层级（先按“总量 → 四分类 → 按库明细”实现，视觉验收时再调）。
