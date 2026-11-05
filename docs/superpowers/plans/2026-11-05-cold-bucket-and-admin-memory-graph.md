# 冷存储独立桶、旧记忆归一与管理端记忆图谱

日期：2026-11-05
状态：已落地
关联：`docs/prd/modules/06-file-storage.md`、`docs/prd/memory-system/00-overview.md`

## 1. 冷存储独立桶

> **当前阶段（2026-11-06）**：已有每月 100G 标准 COS 资源包，先用**标准主存储**；
> `cold_bucket` 保持为空，归档走原统一存储端口（标准存储）。独立冷桶入口已保留，
> 正式上线后填 `cold_bucket` 即生效（仅影响新归档对象；历史归档仍留在主桶）。

冷层数据只用于显式深回忆/审计恢复，访问频率极低，适合独立 COS 低频/归档桶。

- 配置位置：`/admin/storage` 的 `cos` configs（仍走既有 admin 存储板块，无新表）：
  - `cold_bucket`（为空则回退主存储）
  - `cold_region`（默认 region）
  - `cold_domain`（可选）
  - `cold_storage_class`（默认 `STANDARD_IA`，可选 `ARCHIVE` / `DEEP_ARCHIVE`）
  - `cold_prefix`（默认 `cold-memories/`）
- 实现：`ColdObjectStore`（COS 直传，密钥仍读 `COS_SECRET_ID/KEY` env）；
  `ColdStorageManager.archive/read_archive` 优先冷桶，未配置时保持原统一存储端口路径。
- 归档对象键写回节点 `archive_key`，为后续恢复/彻底删除提供稳定定位。
- 注意：ARCHIVE/DEEP_ARCHIVE 读取有解冻延迟，深回忆要秒级返回时建议
  `STANDARD_IA` 或 `INTELLIGENT_TIERING`。

## 2. 旧记忆一次性归一（不整库重置）

脚本：`api/scripts/memory_normalize_legacy.py`（默认 dry-run，`--apply` 才写入）。

规则：
1. 删除不兼容旧摘要：Diary 无 `digest_kind` 且 `source=system_observation` 或
   content 以 `- ` 开头（旧版多天流水压成一条，无法映射到新四层）。
2. 其余旧 Diary 回填 `digest_kind=raw`、`period_start/end=day`、`retention=normal`。
3. Episode 回填 `importance=normal`、`retention=normal`。
4. PG 投影从图节点回填 `digest_kind/period/importance/retention/storage_tier/
   salience_score`，并删除旧摘要对应的投影行。
5. 输出每步计数；无整库 DROP/重建。

实测（2026-11-05 本地库）：
```
旧摘要 25 条（删除）
raw 日记回填 615 条
Episode 字段回填 314 条
PG 投影删除 24 行 / 回填 755 行
归一后：Diary 无 digest_kind=0，Episode 无 importance=0，PG 无 storage_tier=0
```

## 3. 管理端记忆图谱

- 后端 `MemoryGraphService`：按 `MemoryOwnerKey` 读取 clusters / subgraph / detail；
  用户端与 admin 端共用，不再各写一套 Cypher。
- admin 路由（`admin_routes_7.py`）：
  - `GET /admin/memory/graph?owner_type=self|user|agent`
  - `GET /admin/memory/graph/cluster/<type>?...`
  - `GET /admin/memory/nodes/<id>?...`
  - `POST /admin/memory/nodes/<id>/decay?...`
  - `user` 需 `account_id`；`agent` 需 `agent_id` 且校验 Agent 属于当前管理员；
    默认 `self` 为当前管理员主体。
- 权限：`memory:read`（查看）、`memory:manage`（降权）；operator 默认拥有两项，
  super_admin 全量。
- 前端 `/admin/memory`：选择「我的记忆 / 用户账号 / 我的 Agent」→ 聚类 → 子图 →
  节点详情；复用用户端 `MemoryGraphView` / `MemoryNodeDetail`，详情隐藏编辑/删除
  （管理端当前只提供降权），机密内容只显示打码预览。

## 4. 测试

- `test_memory_cold_bucket_and_admin_graph.py`：冷桶 put/get/storage class、
  归档走冷桶、图谱服务每条 Cypher 带 owner 谓词。
- 前端 i18n parity 通过；`vue-tsc` 仅剩既有 `ModelsView.vue` 报错（并行分支，不属本次）。

## 5. 不做 / P1

- 冷桶对象在“彻底删除”时同步删除（需把 archive_key 接入删除链）。
- 冷桶列举/恢复索引（当前按 node_id + archive_key 精确读取）。
- 管理端记忆编辑/删除（当前只读 + 降权）。
