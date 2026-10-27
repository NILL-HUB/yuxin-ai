# 存储容量 API（用户端）

> 权威实现：`api/internal/service/storage_quota_service.py`、`api/app/http/knowledge_mcp_routes.py`、
> `api/app/http/user_recycle_bin_routes.py`。配额总量仍以 `account_storage_usage.used_bytes` 为权威。

## GET /space/storage/usage

返回当前账号的云端配额与分类占用（本机文件不计云端配额）。

```jsonc
{
  "total_bytes": 5368709120,
  "used_bytes": 1073741824,
  "remaining_bytes": 4294967296,
  "usage_percent": 20.0,
  "cloud": {
    "file_center_bytes": 104857600,
    "file_center_count": 3,
    "knowledge_bytes": 209715200,
    "knowledge_count": 8,
    "recycle_bytes": 52428800,      // 回收站留存中仍占配额的字节
    "other_bytes": 0,               // 其他云端（不再包含回收站）
    "unaccounted_bytes": 0
  },
  "local": {
    "device_id": "",
    "available": false,
    "knowledge_bytes": 0,
    "knowledge_count": 0,
    "other_bytes": 0
  }
}
```

分类口径：

- 云端总量以 `used_bytes` 为权威；`file_center + knowledge + recycle + other` 与之的差异用
  `unaccounted_bytes` 显式暴露，不伪造相等。
- `recycle_bytes` 仅统计 `status='pending'` 且来源为 `user` / `agent` 的回收站条目；
  admin 回收站与账号删除（`account`）不计入当前账号。
- 本机（`desktop_local`）文件不占云端配额，只在 `local.*` 展示。

## GET /space/storage/knowledge-bases

按知识库拆分存储占用，供用量卡片 drill-down。分页参数：`page`、`page_size`（≤100）、`search_word`。
本机知识库按 `X-Device-Id` 过滤（无设备头时 `local_*` 为 0）。

```jsonc
{
  "items": [
    {
      "id": "uuid",
      "name": "A 库",
      "storage_location": "cloud",
      // 独占：真正计入该库配额的字节（文件中心优先；跨库按最早创建的库归属）
      "cloud_bytes": 104857600,
      "cloud_file_count": 3,
      // 共享：也被该库引用、但已计入文件中心/其他库的字节（仅展示，不重复计总量）
      "shared_bytes": 20971520,
      "shared_file_count": 1,
      "local_bytes": 0,
      "local_file_count": 0
    }
  ],
  "total": 14,
  "page": 1,
  "page_size": 20,
  "total_pages": 1,
  "total_record": 14,
  "attribution_rule": "file_center_first_earliest_kb"
}
```

聚合规则（单一 SQL，按 `upload_file.key` 去重）：

1. 文档主文件：`knowledge_document.upload_file_id`；
2. 帧文件：`knowledge_segment.metadata->>'frame_url'` 关联 `upload_file.key`；
3. 文件中心优先：同时被文件中心引用的文件只计入文件中心；
4. 跨库共享按最早创建的库归属，其余库计入 `shared_bytes`；
5. 仅统计 `knowledge_scope='user_content'` 且属于当前账号的知识库。

## 回收站返回字段（2026-10-28 新增）

- `GET /space/recycle-bin`、`GET /admin/recycle-bin` 的每条记录新增 `size_bytes`
  （留存期内占用的云端字节；本机文件/会话/记忆为 0）。
- `GET /space/recycle-bin/overview` 新增：
  - `pending_bytes`：回收站待销毁条目占用的云端字节；
  - `cap_bytes`：账号回收站上限（0 = 未启用）；
  - `cap_percent`：上限占总配额百分比；
  - `auto_purge_enabled`：是否启用超限自动清理。
- 删除类接口（知识库/文档/文件中心）响应新增：
  - `oversize_purged`：该条目超过回收站上限，已直接彻底销毁（不可恢复）；
  - `size_bytes`：本次入回收站的字节；
  - `auto_purged_count` / `auto_purged_bytes`：为腾空间自动清理的旧条目数与字节。

## 账号级回收站上限

- 配置：admin「全局控制配置 → 回收站容量管理」，持久化在 `global_control_config.configs.recycle_bin`。
- 默认：`auto_purge_enabled=true`、`account_cap_percent=20`、`account_cap_max_bytes=20GiB`、
  `account_cap_min_bytes=1GiB`；`cap = clamp(总配额 × percent, min_bytes, max_bytes)`。
- 行为：删除新条目时若超限，按 `expire_at` 最旧优先彻底销毁旧条目（单次最多 20 条）；
  新条目自身超过上限时仍走「入站 → 立即 purge」，保证底层对象与配额一并释放。
  每小时维护任务 `run_recycle_bin_expiration` 会追加 `enforce_account_caps` 巡检，
  按占用降序继续清理超限账号（每账号单轮最多 20 条、单轮最多 50 个账号）。
  每次自动清理写 `audit_log`（`action=recycle_auto_purge` / `recycle_oversize_purge`）。
