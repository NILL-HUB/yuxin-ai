# 存储容量统计与本地文件中心（2026-10-21）

> 状态：实施中。范围以本文件为准；完成后归档到 `docs/archive/superpowers-plans/`。

## 目标

- 文件中心与知识库共用 `StorageQuotaService`：云端占用同一配额，本机不占云端容量。
- Web 端上传只落云端；本机选项只在桌面客户端出现（本机知识库也只能在桌面创建/导入）。
- 本机文件不经服务端中转：桌面端复制到本机受管目录、登记路径，按路径打开；移动/删除后提示。
- 容量卡片抽成可复用组件，拆分云端文件中心 / 云端知识库 / 其他云端 / 本机文件 / 本机知识库。
- 统计以 `account_storage_usage.used_bytes` 为云端权威；分类字节和与 used 的差异显式暴露。

## Phase 0 现状纠偏

- `KnowledgeBaseService.upload_document`：本地库禁止 Web 直传（提示使用桌面端本机导入），不再落云端。
- `local_root` 透传到读取/删除（`knowledge_media_extractor_service`、`recycle_bin_handlers`）。
- `purge_upload_file` / `_purge_upload_file_record`：`desktop_local` 走本机回收站，不释放云端配额。
- 文件中心用户删除：`upload_file` 仅管理员可进回收站的问题修复；云端文件删除可用。
- `create_knowledge_base` 工具本机库传 `local_device_id`。

## Phase 1 统计与卡片

- `GET /space/storage/usage` 读 `X-Device-Id`，新增 `cloud` / `local` 分项；顶层 4 字段保持兼容。
- 云端分桶：文件中心优先于知识库；FC 当前版本 + 原始快照 UNION；KB 文档 + 帧去重。
- 本地分桶：`desktop_local` 且设备匹配的知识库文件；无设备头时 `available=false`。
- 本机文件中心由桌面端列目录汇总，不进服务端统计。
- 前端新增 `StorageUsageCard.vue`、`use-storage-usage.ts`、`format-bytes.ts`；替换 `UsagePanel.vue` 与文件中心顶部文本。
- i18n 新增 `storageUsage` 模块，文案统一“云端存储”。

## Phase 2 桌面端本机文件中心

- 桌面 `/localfile` 新增 `list` / `stat`；IPC/preload 新增 `getPathForFile`、`copyLocalFile`、`listLocalFiles`、`statLocalPath`、`openLocalPath`、`revealLocalPath`、`pickFiles`。
- 文件中心桌面环境增加“本机文件”页签：目录 `文档/钰见我本地素材/文件中心`；上传本机 = 桌面端复制文件，无服务端字节；打开按本地路径；缺失提示“文件已被移动或删除”。
- Web 不显示本机页签。

## Phase 3 本地知识库桌面导入

- 本机库只能桌面创建；桌面端“从本机导入”复制文件到库根 `知识库/<kb_id>/`，再调 `POST /space/knowledge-bases/<id>/local-import` 登记。
- 服务端经 bridge `stat` 校验，创建 `upload_file(desktop_local)` + document，不计配额；解析读取带 `local_root`。
- 本地库禁用分片上传；Web 看不到本机库。

## Phase 4 文档与验收

- 更新文件中心/知识库模块文档与产品总纲；新增本计划；完成后归档。
- 后端、桌面、前端单测 + 真实桌面验收；重建 UI 与桌面端。

## 验收要点

1. Web 云端上传/计费正常，本机选项不可见。
2. 桌面本机上传、目录浏览、按路径打开、移动/删除提示正常；云端配额不变。
3. 桌面本机库导入后可解析/检索，Web 不可见。
4. 容量卡片 Web/桌面两种形态数字正确；云端/本机拆分清晰。
