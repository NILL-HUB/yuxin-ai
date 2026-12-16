# 文件中心 × 知识库融合实施记录（2026-12-16，一期/二期已落地）

> 状态：一期（统一资产视图 / 加入知识库 / 统一引用保护）、二期（版本过期提示与最新版重新解析 /「我的资产」自动收录与开关）与三期补强（统一资产门面 / 跨库解析复用 / 统一上传策略 / 历史产物回填，见文末 2026-12-17 补记）均已落地并经真实环境冒烟验证。
> 业务口径：文件中心做统一资产视图与整理入口，知识库做可被小钰理解使用的内容层；底层以 `UploadFile` 为唯一物理主干，不合并表、不迁移历史数据。

## 已落地内容

### 1. 统一物理文件引用检查

- 新增 `api/internal/service/upload_file_service.py::collect_upload_file_references` / `referenced_upload_file_ids`：统一检查 `FileCenterEntry.upload_file_id`（当前整理记录）、`FileCenterEntry.original_upload_file_id`（原始快照）、`KnowledgeDocument.upload_file_id`（知识档案）。
- 文件中心删除节点、清理隐藏原始版本、中间版本清理、`purge_unreferenced_upload_file` 均改用统一检查；编辑新版本前给关联知识文档写 `metadata.file_center_entry_id`，供过期检测。
- 知识库删除文档引用检查改用统一 helper（覆盖原始快照）。
- 回收站 `_referenced_upload_file_ids` 改用 helper；`purge_knowledge_document` / `purge_knowledge_base` 销毁前复查引用，仍被引用则跳过主文件物理销毁；`purge_upload_file` 只把知识文档视为保护引用，文件中心残留节点仍由销毁清理。
- 迁移 `f9c8b7a6d5e4_kb_fusion_indexes`：`knowledge_base_my_assets_uniq` 部分唯一索引、`file_center_entry(original_upload_file_id)` 与 `knowledge_document(upload_file_id)` 查询索引。

### 2. 文件中心统一资产视图与「加入知识库」

- `GET /space/files/all` 新增 `source` 筛选（all/upload/knowledge/artifact/render）：
  - 聚合文件中心整理记录 + 未入树的知识库文档（按物理文件去重、服务端分页/搜索）；
  - 返回 `organized` / `read_only` / `knowledge_references` / `in_my_assets` / `entry_id` / `document_id` / `knowledge_base_id`。
- 目录节点/单节点响应补 `original_upload_file_id`、`knowledge_references`、`in_my_assets`。
- 新增路由：
  - `GET /space/files/<entry_id>/knowledge-options`：返回可供加入的个人知识库（排除成品库/我的资产等系统托管库）及 `has_file`/`document_id`。
  - `POST /space/files/<entry_id>/add-to-knowledge-base`：复用 `KnowledgeBaseService.create_document_from_upload_file`（source_type=`file_center`、同库幂等、跨库需 `confirm_duplicate=true`、不复制文件不重复扣配额）。
- 前端文件中心：
  - 「全部文件」来源筛选、知识来源只读卡片（点击跳转知识库详情）、`加入知识库` 弹窗（同库置灰、跨库二次确认、提示不复制不占空间）、知识库引用标签/小钰可检索标签；
  - 删除确认区分普通删除与“仍被知识库引用，只移除整理记录”；
  - 支持从知识库详情带 `view=all&keyword=` 跳转定位。

### 3. 版本过期提示与最新版重新解析

- 知识库文档列表/详情新增 `upload_file_id`、`source_type`、`source_entry_id`、`source_outdated`、`source_latest_upload_file_id`；
  `KnowledgeBaseService._enrich_document_source_state` 通过 `metadata.file_center_entry_id` 与 current/original 匹配判断是否过期。
- `reparse_document`：已完成文档仅在 `source_outdated=true` 时允许重新解析；切换到最新 `upload_file_id` 后复用现有索引链路；旧的中间版本无引用时调用 `purge_unreferenced_upload_file` 清理，原始快照被引用时保留。
- 素材详情抽屉显示来源标签、「在文件中心查看」、过期警示条与「用最新版重新解析」；素材网格/表格显示「源文件已更新」标签。

### 4.「我的资产」自动收录

- 新增枚举：`KnowledgeCreatedFrom.FILE_CENTER`、`AGENT_ARTIFACT`、`MY_ASSETS`。
- `KnowledgeBaseService.get_or_create_my_assets_base`（系统托管、每账号唯一、mixed、默认 `auto_collect_artifacts=true`）与 `store_generated_artifact`（复用同一 `UploadFile`，不复制不扣原文件配额，自动索引）。
- `_assert_not_render_output_base` 语义扩展为屏蔽所有系统托管库（render_output / my_assets）；「我的资产」禁止删除；`update_user_content_base` 支持 `enabled`（是否参与小钰检索）与 `auto_collect_artifacts` 开关。
- 文件中心 `save_generated_asset` / `save_artifact` 落库后调用 `_auto_ingest_artifact`（失败只 warning 不影响产物返回）。
- 知识库列表/详情返回 `created_from`、`enabled`、`system_managed`、`auto_collect_artifacts`；前端知识库卡片显示系统托管标识与两个开关，隐藏系统库删除入口。

## 验证记录

- 新增集成测试 `api/test/internal/service/test_fusion_file_center_kb.py`（5 passed）：聚合/来源筛选、原始快照保护、加入知识库幂等与跨库确认、产物自动收录与开关、过期检测与最新版重新解析。
- 新增/更新路由测试 `test_file_center_routes.py`（9 passed）。
- 真实容器 HTTP 冒烟（临时账号定向清理）：建库 → 文件中心上传 → options → 加入知识库 → 同库重复幂等 → 文档详情来源 → 全部文件聚合 → 文件中心编辑新版本 → 过期标记 → 重新解析切最新版 → 删除文件中心保留知识库 → 产物自动收录到「我的资产」→ 列表/开关持久化，全部 PASS。
- 前端相关测试 7 文件 48 passed；`vue-tsc --noEmit` 通过；主端/移动端构建首屏守门通过（900KB ≤ 1200KB）。
- API 契约：重新生成并 `check` OK（839 routes / 377 schemas）。

## 未做（后续三期）

- 统一资产关联门面/索引层（仅当跨层查询复杂化后再评估；不合并主表、不迁移历史数据）。
- 跨知识库重复引用时的解析结果复用/统一上传上限口径等增强。
- 管理端系统知识库不进入用户文件中心（安全边界保持）。


## 2026-12-17 补记：剩余项全部收尾

- 统一资产关联门面：`UploadFileService.collect_asset_profiles` 一次返回物理文件的整理记录/知识引用/我的资产状态，文件中心与知识库来源过期检测共用（配合迁移 `f9c8b7a6d5e4` 的两条引用查询索引）；不新增冗余物化索引表，避免同步不一致。
- 跨知识库解析复用：`KnowledgeIndexingService._reuse_text_segments` / `_reuse_media_segments` 在同一 `upload_file_id` 已有 completed 文档时复用解析产物；共享帧在重新解析与回收站删除/销毁链路受 `_frame_shared_elsewhere` / `_frame_key_referenced_elsewhere` 保护。
- 统一上传策略：`UploadPolicyService`（文件名规范化、统一扩展名白名单、按账号套餐解析单文件上限；文件中心/知识库/分片入口 + Cos/Local 存储层共用）；直传额外受 `MAX_DIRECT_UPLOAD_BYTES` 硬顶约束。
- 历史产物回填：`KnowledgeBaseService.backfill_my_assets`、`POST /space/knowledge-bases/<uuid>/backfill-artifacts`、知识库卡片「回填历史产物」按钮（幂等、忽略自动收录开关）。
- 补测试：`test_upload_policy_service.py`、`test_fusion_file_center_kb.py` 追加回填与跨库复用用例；真实容器 HTTP 冒烟（上传文件名规范化、跨库复用内容、我的资产回填）全部 PASS。
