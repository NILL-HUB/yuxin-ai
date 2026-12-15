# 知识库系统全量修复 + 精确检索增强

> 状态：已完成（2026-12-15）｜ 依据 2026-12-15 全量盘点

## 已落地范围

### P0：安全 / 数据正确性 / 核心断链
1. 用户端写入口权限收敛：上传/分片/本机导入/帮传/分区/标签/reparse 统一要求 `user_content`/`user_memory` 且 `owner_account_id == 当前账号`；标签校验文档属于知识库与账号（修 IDOR）；`reparse_document` 修 ImportError + 归属校验。
2. 匿名账号回退：`support._resolve_account()` 对 `/space/`、`/external-data-sources`、`/documents/`、`/tool-confirmations`、`/subtasks/`、`/storage/local/` 无 token 即使带 `account_id` 也返回 401。
3. 解析链路：媒体提取器补 `FailException` 导入、`_consume_subtitle_first(..., local_root=...)`、平台字幕先写 metadata 再解析、`desktop_local` 文本素材经 `read_local_kb_file` 读取。
4. 上传异步索引：普通上传/分片完成/秒传/本机导入/帮传/成品入库统一派发 `build_document_task`（Celery 不可用回退同步）；前端文档列表与素材网格处理中状态每 3s 轮询。
5. 向量失败显式化：`index_segment` 异常上抛，文档落 error 可重解析；重解析前清理旧文本分段与向量（避免重复片段）。
6. 召回测试：默认 hybrid，`score` 阈值转 `RetrievalFilter` 真实生效。
7. 外部数据源同步：按远端文档 key 幂等 upsert/删除；变更先标 processing 再重建段写回 hash；配额按净字节差 consume/release；同步状态显式提交。
8. 回收站知识库：快照/恢复补分区、库标签、文档标签；物理删除清帧 UploadFile/分区/标签；purge 读取 `metadata_` 优先；删除同步文档释放内容配额。
9. 管理端系统知识库：4 个路由改用真实管理员身份；更新透传 `embedding_model_id`。
10. 系统知识库边界：统一排除「系统提示词库」；`_get_system_knowledge_context` 注入上限 16000 字符。

### P1：功能补齐与一致性
11. 分区：date_month/date_day 自动建/取分区；上传/分片/秒传/本机导入接收 `partition_id`；文档可重命名/移动分区；前端分区创建/删除（确认弹窗）/选择 UI。
12. 标签：账号标签列表/创建服务与路由；素材详情打标/删标/创建标签 UI。
13. 素材管理：新增 `POST /space/knowledge-bases/<kb>/documents/<doc>/update`；素材详情支持改名称/移动分区/重解析（error/waiting 状态）。片段更新重算 keywords/token_count。
14. 精确检索增强：
    - `search_knowledge_base` 返回结构化 JSON（文档名/片段/分数/路线/时间/帧/scope）；
    - 新增 `k`/`retrieval_strategy`/`document_id`/`time_start`/`time_end`/`image_url` 入参；
    - `knowledge_base_id` 支持名称/UUID 且允许本人绑定库与系统库；
    - 新增 `list_knowledge_bases` 内置工具（按需挂载）；
    - 图片 query 走 `VisualEmbeddingService.search_by_image`（以图搜图）；
    - `layered_search` 透传全部定位字段；编号 token 路 metadata 统一 canonical key；
    - 混合检索仅执行一次 rerank。
15. 外部数据源候选断链：移除 `tool_inventory_service` 中错误的 external_data 候选；系统库候选策略修正；`create_knowledge_base` YAML 补 `storage_location` 并自动选 embedding。
16. 检索性能：修复全文分支使用启用库 id 集合；去掉混合检索双重 rerank。

### 明确未做 / 后续
- tenant/project 级知识库完整链路（仅枚举/字段预留）。
- 音频说话人分离、视频场景切分、图片 OCR 坐标、多图关联、移动端独立知识库页、文件中心×知识库融合、查询改写/HyDE。
- ~~素材列表按处理状态/媒体类型筛选、管理端部分 UI 权限显隐细化~~（2026-12-15 第二批低风险已补齐：状态/类型筛选参数与前端下拉、管理端按 `system_knowledge`/`prompt_template`/`storage` 各自权限点显隐、库级标签接线、管理端上传校验；自动打标仍为愿景设计、未实现）。
- 素材本身无 `enabled` 字段（启停粒度为片段级，由 `update_segment` 维护）。

## 验证记录（2026-12-15）

- 后端定向 pytest：知识库/检索/回收站/外部同步/路由/迁移图/标签/建库与列库工具等；新增精确检索、分区/标签、回收站、外部同步幂等、重解析清理等单测。
- 前端：i18n parity、知识库相关组件/hooks 测试、`npm run build`（首屏静态闭包 897KB ≤ 1200KB 通过）。
- API 契约：`generate` + `check` 0 硬失败；迁移图单 head 测试通过。
- 真实环境冒烟（重启 API/Celery 后，真实 DB + 本机服务 + Celery 异步解析）：
  - 建库→建分区→上传→异步解析 completed→文档归属分区→标签增删→重命名/移动分区→召回测试命中→模拟失败重解析 completed；
  - 匿名读 401、跨库标签 IDOR 拒绝、系统库写入拒绝；
  - `search_knowledge_base` 结构化命中含 document_id/document_name/segment_id/score/retrieval；document_id 过滤、时间过滤、按库名选库生效；`list_knowledge_bases` 返回可用库；
  - 回收站：删除知识库→回收站列表→恢复→分区/文档/标签均恢复；
  - 冒烟临时账号与知识库数据在结束后定向清理。

## 入口
- 检索工具：`RetrievalService.create_knowledge_retrieval_tool` → `search_knowledge_base`；列库工具 `knowledge_base_tools/list_knowledge_bases`。
- 素材管理：`POST /space/knowledge-bases/<kb>/documents/<doc>/update`、`POST .../reparse`；标签 `GET/POST /space/knowledge-bases/tags` 与 `.../documents/<doc>/tags`。
- 分区：`GET/POST /space/knowledge-bases/<kb>/partitions`、`POST .../partitions/<id>/delete`。
