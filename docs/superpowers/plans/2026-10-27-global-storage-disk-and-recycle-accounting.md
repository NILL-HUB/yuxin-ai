# 全局容量云盘 + 回收站计量与按知识库拆分（2026-10-27）

> 状态：**待评审**；Phase 0（三处断链）已于 2026-10-27 落地并提交。Phase 1+ 需用户确认口径后开工。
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
| R3 | 按知识库拆分：**每个文件只归属一个桶**（文件中心优先；知识库内共享文件按最早引用库归属；其余记“共享/其他”） | 保证 `Σ各库 + 文件中心 + 回收站 + 其他 ≈ used_bytes`，差异仍用 `unaccounted_bytes` 显式暴露 |
| R4 | 可扩容：复用会员套餐与存储扩展包，不新增计费项 | 维持现状 |
| R5 | 超限行为：素材上传严格拒绝、成品入库宽让（仅剩余 ≤ 0 拒绝），均维持现状 | 维持现状 |
| R6 | 是否引入“账号级回收站容量上限 + 最旧优先自动彻底销毁” | **建议 Phase 3 再定**：先上可见性 + 一键释放，观察真实使用后再决定是否自动驱逐（自动销毁用户内容风险高） |
| R7 | 账号删除（`account` 资源）不套用回收站配额口径 | 固定 30 天、不计入用户可见回收站占用 |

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
      "cloud_bytes": 123, "cloud_file_count": 4,
      "local_bytes": 0, "local_file_count": 0 }
  ],
  "total": 12, "page": 1, "page_size": 20, "total_pages": 1
}
```

聚合规则（单一 SQL，按 `upload_file.id` 去重后再归属）：

1. 文档主文件：`knowledge_document.upload_file_id`；
2. 帧文件：`knowledge_segment.metadata->>'frame_url'` 关联 `upload_file.key`；
3. 排除 `desktop_local`（单独计入 `local_*`，仅展示不计云端）；
4. 与文件中心共用的文件**只计入文件中心**（`file_center_entry.upload_file_id / original_upload_file_id`）；
5. 跨库共享文件按 `ROW_NUMBER() OVER (PARTITION BY file_id ORDER BY kb.created_at, kb.id)` 取最早库归属，其余库不再计；
6. 仅统计 `knowledge_scope='user_content' AND owner_account_id = 当前账号`。

### 3.4 前端

- `StorageUsageCard`（`ui/src/user/components/StorageUsageCard.vue`）：
  - 分桶行新增「回收站」：显示字节 + 「去清理」链接；点击知识库行打开 `KnowledgeStorageBreakdownModal`（新组件，放 `user/components/storage/`）。
  - 卡片保持只吃 props；弹窗内部用新 service 拉数据，避免每个入口各写一份。
- 回收站页（`ui/src/user/views/space/recycle-bin/ListView.vue`）：
  - 每条显示 `size_bytes`；顶部显示「回收站共占用 X GB」与「彻底删除可释放」提示。
- 全局入口：文件中心顶部卡片升级为完整云盘视图（总容量/已用/剩余/四桶/本机/扩容），知识库详情页卡片保留；暂不新增独立路由，避免与文件中心重复。
- i18n：`storageUsage`、`userRecycleBin` 两个模块 zh-CN/en-US 同步新增键，跑 `npx vitest run src/i18n/__tests__/parity.spec.ts`。

### 3.5 预警（可选 Phase 3）

- 80% / 90% 阈值触发主动动态（复用 `ProactiveEventService` + 投递分级 L0–L3），文案带“回收站占 X GB，可一键释放”。
- 不在本阶段新建通知通道。

## 四、分期与验收

### Phase 0：三处断链（已落地 2026-10-27）

- 到期任务串 `purge_and_cleanup_expired`，单轮上限 200 条。
- 列表 `defer(snapshot)`，`device_info` 走 JSONB 路径。
- 恢复后 `reindex_document_vectors` + 异步任务重建文本/视觉向量。
- 验收：`api/test/internal/service/test_recycle_bin_*.py`、`api/test/internal/task/test_recycle_bin_expiration_task.py` 全绿（实测 120 passed）。

### Phase 1：计量底座

- 迁移：`recycle_bin.size_bytes` + 索引 + 存量回填。
- `delete_resource` 写入体积；列表/概览返回体积。
- `get_usage_summary` 新增 `recycle_bytes`；`other_bytes` 口径调整。
- 新接口 `GET /space/storage/knowledge-bases`（分页 + 搜索）。
- 测试：
  - 删除知识库/文档/上传文件后 `size_bytes` 正确（含帧、去重、桌面本地排除）；
  - `recycle_bytes` 与 pending 行求和一致；
  - 按库聚合：共享文件唯一归属、文件中心优先、Σ 与 `knowledge_bytes` 的差异可解释；
  - 存量回填脚本幂等。

### Phase 2：前端可见性

- `StorageUsageCard` 四桶 + 回收站行 + 知识库 drill-down 弹窗。
- 回收站页显示单条体积与总占用。
- 测试：组件单测（props → 行渲染、点击 → 弹窗、`released_bytes` 提示）+ i18n parity。

### Phase 3：治理增强（待定）

- 账号级回收站上限（默认关闭）+ 最旧优先驱逐 + 通知。
- 80/90% 容量预警。
- 超限时的用户引导（去回收站清理 / 扩容）。

### Phase 4：文档与验收

- 更新 `docs/prd/modules/06-file-storage.md`（全局云盘口径、回收站桶、按库拆分）、`docs/prd/product-vision.md` 第 27 条。
- 新增 API 文档到 `docs/api/` 并在 `docs/README.md` 登记。
- 真机验收：删除大知识库 → 卡片显示回收站占用 → 逐库清理 → 容量释放；桌面/Web 双端。

## 五、风险与回滚

| 风险 | 处置 |
|---|---|
| 存量 `size_bytes` 回填不准 | 回填只处理 pending；运行期以 `_snapshot_cloud_bytes` 为准；差异用 `unaccounted_bytes` 暴露，不伪造相等 |
| 按库拆分与总占用对不上 | 明确 R3 唯一归属规则；接口返回 `attribution_rule` 说明字段；监控差异 |
| 回收站字节与 `used_bytes` 漂移 | 增加只读对账任务（`SUM(upload_file.size) + SUM(recycle.pending.size)` vs `used_bytes`），只告警不自动改数 |
| 前端卡片改动影响知识库详情/文件中心 | 卡片 props 向后兼容，新增字段可选；两条入口单测覆盖 |
| 迁移锁表 | 仅加列 + 索引；回填分批（按 id 区间），可重入 |

## 六、待确认

1. R3 共享文件归属规则是否接受“唯一归属（文件中心优先、知识库按最早引用）”？若更想看“每库含共享”的直觉数字，可改为双列（独立 + 共享）。
2. 是否现在就做 R6（账号级回收站上限 + 自动驱逐），还是先只做可见性 + 一键释放？
3. 全局入口放文件中心顶部（推荐，复用现有路由与卡片）还是新增独立“存储空间”页？
