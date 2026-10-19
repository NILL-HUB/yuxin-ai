# 文件预览与编辑：实现完整度评估与选型调研（2026-10-19）

> **定位**：内部调研快照（**非权威**区域，见 [docs/README.md](../README.md) 对 `research/` 的说明）。
> **触发需求（用户原话）**：「用户给出需求 → 小钰完成任务后把产物落地到文件中心 → 用户可在会话内通过右侧边栏打开**预览和修改**文件内容；调研评估当前实现的完整度，以及应该自研还是使用 GitHub 上成熟的类似 WPS 的框架/工具」。
> **数据口径**：现状条目为本机代码/配置实测（2026-10-19）；选型条目的 star 数、版本号、价格为当日实测采集（GitHub API / npm registry / 官网定价页），未能取证的项已标「不确定」。

---

## 一、结论速览

1. **产物落地与「预览」的骨架已具备，但「会话内右侧边栏」这条链没有接线**：文件中心、统一预览组件（自研 `FilePreviewPanel`）、工作台容器与 5 个作业面都已写好并在仓库里——但 `file` / `image` / `image_edit` 三个面板**零生产打开入口**（打开协议只被视频草稿工具使用）；文件中心列表点击是 `window.open` 新标签，不是统一预览。
2. **「修改」仅覆盖图片与视频**：图片有自研 Canvas 编辑器（裁剪/旋转/画笔/马赛克/文字）、视频有草稿工作台（时间轴/调色/转场）；**docx / xlsx / pptx / pdf / 文本全部只读**。
3. **admin 端文档预览本轮已修复**：根因不是组件，而是 **COS 桶未配置 CORS**（浏览器侧文档预览组件用 `fetch` 取文件，被跨域拦截；媒体用原生标签不受限，所以表现为「只有媒体能预览」）。已配置并验证（预检从 403 → 200）。
4. **选型结论（针对"AI 产物轻改 + 回写"）**：**不建议自研完整编辑器，也不建议推翻现有预览自研**。正确姿势是分三层：
   - **预览层**：保留现有自研（是"轮胎"，只差接线）——补入口即可用；
   - **轻改层**（浏览器侧，延续 2026-10-14 既定取向）：文本/Markdown 复用仓库已有编辑器组件；图片升级 Fabric.js/Konva（现自研版可保留）；PDF 升级 pdf.js 标注能力；xlsx/pptx 的浏览器侧编辑需评估（Univer 的导入导出在 Pro 商业包、PPTist 为 AGPL）；
   - **完整编辑层**（"像 WPS 一样在线改 Word/Excel/PPT"）：只有三个成熟选项——**WPS WebOffice**（SaaS，中文保真最优、定价公开 750 元/月+并发计费、需企业认证、数据经 WPS 云）或 **ONLYOFFICE Docs**（自部署、OOXML 保真高，但需 ≥4GB 独立服务 + AGPL 合规评估——注意本环境单机 4C4G 的紧张内存预算放不下它）或 **Collabora Online**（MPL 最宽松但集成重、保真一般）。这是**产品决策**，建议在轻改层上线后再定。

---

## 二、现状实测（2026-10-19）

### 2.1 产物落地（小钰 → 文件中心）：✅ 已通

| 产物类型 | 落地链路 | 状态 |
|---|---|---|
| 办公文件（docx/xlsx/pptx/pdf） | `export_document` 工具 → `DocumentExportService` 平台侧渲染（python-docx/openpyxl/python-pptx/reportlab）→ `FileCenterService.save_generated_asset` 入「产物/」；工具结果带 `artifacts`，对话内出下载卡片 | ✅ 已通（2026-10-11 晚落地） |
| 沙箱产物（execute_code / 深度思考生成的文件） | `sandbox_artifact_collector` 统一回收（执行前打标记 → 扫描本次新增文件 → 逐文件下载），≤20 个/50MB | ✅ 已通（A9 验收实测；2026-10-19 重名静默消失已修） |
| 视频成片 | 草稿渲染 → Celery 异步 → 成品库（`KnowledgeBase.created_from=render_output`），载荷带 `rendered_url` 直链 | ✅ 全闭环 |
| 生成图片 | `image_persistence.persist_remote_image`（已建 `UploadFile` 记录，计配额） | ✅ |
| 文本产物 | `file_center.save_artifact` 落「产物/」 | ✅ |

### 2.2 预览：三个展示面，两个缺口

统一预览组件：`ui/src/components/FilePreviewPanel.vue`（自研，浏览器侧渲染，零外部预览服务）——docx/xlsx/pptx/pdf 走 `@vue-office/*`（底层 docx-preview / SheetJS / pptx 解析 / pdf.js，**只读渲染**），图片/音视频原生标签，文本 `<pre>` 直出（截断 200KB）。

| 挂载点 | 状态 | 说明 |
|---|---|---|
| admin 存储页预览弹窗（`AdminStorageView.vue`） | ✅ 可用（本轮修复 CORS 后） | 文件 URL 经 `RuntimeStorageProxy.get_file_url` 生成（COS 为匿名裸 URL） |
| 会话内右侧工作台「文件」作业面（`FileWorkbenchPanel.vue`，registry `file`） | ⚠️ **组件就绪、零打开入口** | 打开协议 = 工具结果声明 `workbench={type,...}` → `consumeWorkbenchDeclaration` 自动打开；目前**只有视频草稿工具**声明（`video_draft`）。`file` / `image` / `image_edit` 三面板无任何生产调用方（`openWorkbench`/`pushWorkbench` 全仓核查） |
| 文件中心列表（`/files`，`ListView.vue`） | ⚠️ 新标签打开（非统一预览） | 卡片点击 = `window.open(url)`：图片/PDF 浏览器内联，docx/pptx 直接下载 |
| 对话内产物卡片（`AiMessage.vue`） | ⚠️ 仅下载链接 | `<a href download>`「下载附件」，无"预览"动作 |

### 2.3 修改：图片/视频已有，办公三件套为零

| 类型 | 修改能力 | 本质 |
|---|---|---|
| 图片 | ✅ `ImageEditPanel.vue`（自研 Canvas：裁剪/旋转/翻转/画笔/马赛克/文字，op 栈支持撤销重做） | 保存 = 导出 PNG **另存为**新文件到文件中心（不覆盖原文件） |
| 视频 | ✅ `VideoDraftPanel.vue`（时间轴/监视器/变速曲线/光流补帧/17 转场/8 调色；"让小钰改"可把指令填回输入框） | 草稿 = 持久化 plan，版本化可回滚；改后重渲染 |
| docx / xlsx / pptx / pdf | ❌ 无 | 只读渲染，组件层无编辑/保存回路 |
| 文本 / Markdown / 代码 | ❌ 只读（`<pre>`） | 仓库有 `MarkdownEditor.vue` / `FullscreenCodeEditor.vue` 组件，但仅用于 admin 提示词/workflow 代码节点，未接入文件链路 |
| Agent 侧改写 | 🟡 `file_center` 工具仅 `read`（文本）与 `save_artifact`（**新增**文件） | 无"改写既有文件内容"的 op；无覆盖/版本语义 |

### 2.4 本轮顺带修复：admin 文档预览不可用（COS 桶无 CORS）

- **现象**（用户报告）：kkfileview 下线后，admin 端只有媒体类文件能通过 COS 链接打开预览，文档类全部不行。
- **根因实测**：COS 桶 `NoSuchCORSConfiguration`。文档预览组件用 `fetch` 读取文件字节，跨域被浏览器拦截（`OPTIONS` 预检 403、响应无 `Access-Control-Allow-Origin`）；图片/视频用原生标签加载**不受 CORS 限制**——精确解释「只有媒体能预览」。
- **修复**：为本环境桶配置 CORS（AllowedOrigin `*` / GET+HEAD / ExposeHeader `ETag, Content-Length, Content-Range, Accept-Ranges` / MaxAge 600s）——桶本身公有读，`*` 不扩大读取面。复测：预检 403→200，带 Origin 的 GET 返回 `Access-Control-Allow-Origin: *`，Range 请求 206（pdf.js 需要）。
- **已同步文档**：`06-file-storage.md` §17.15（新环境部署必配，含 curl 排查法）、`deployment-single-node.md`、文件中心 spec（见提交 `8c00251f`）。

---

## 三、缺口与最小修复清单（与选型无关，可立即做）

| # | 缺口 | 修复动作 | 成本 |
|---|---|---|---|
| G1 | 工作台 `file` 面板无入口 | ① `export_document` 工具结果补 `workbench={type:"file", url, name, extension}` 声明（产物一生成即打开右侧预览，与 video_draft 同模式）；② 或文件中心/产物卡片加"预览"按钮走 `pushWorkbench` | 小时级 |
| G2 | 文件中心点击 = 新标签下载 | `ListView.vue` 的 `openFile` 从 `window.open` 改为 `pushWorkbench({type:'file', ...})`（保留"下载"为独立动作） | 小时级 |
| G3 | 对话内产物卡片无预览动作 | `AiMessage.vue` 产物卡片加"预览"（推工作台）+ 保留"下载" | 小时级 |
| G4 | 文本文件不可编辑 | 前端接现有 `MarkdownEditor`/代码编辑器；后端补"更新文件内容"端点（`file_center` 目前只有 read / save_artifact，需新增写回语义 + 覆盖/另存策略） | 1–3 天 |

> G1–G3 完成后，「用户可在会话内通过右侧边栏打开预览」即**首次真正成立**（对已生成的全部产物类型）。

---

## 四、选型调研 A：办公三件套（docx / xlsx / pptx）

### 4.1 生态现状（2026-10-19 实测，含关键变化）

- **Luckysheet 已归档**（2025-08-19 停更，官方指向 Univer）——不要再选。
- **FortuneSheet 停滞**（最后提交 2025-11，约一年）；**SheetJS npm 渠道停在 2022 年 0.18.5 且带两个高危 CVE 不修复**（CVE-2023-30533 / CVE-2024-22363；官方分发已迁 `cdn.sheetjs.com`，实测可达——我们用到的 SheetJS 即来自 `@vue-office/excel`，需注意版本来源）。
- **Univer（Luckysheet 后继，22.6k star / Apache-2.0 核心）商业模式已分层**：协同、**XLSX/DOCX/PPTX 导入导出**、图表、透视表收进 `@univerjs-pro/*` 商业包（定价不公开）——「免费版能否直接打开/保存 xlsx」需先验证再定路线。
- **docx 前端无完整编辑器**：docx-preview（只读渲染）/ mammoth（语义化、样式不保真）/ dolanmiu-docx（生成与有限改写）。
- **PPTist 是唯一活跃的纯前端 pptx 编辑器**（9.4k star，Vue3，AGPL-3.0，作者可谈商业授权）。

### 4.2 完整编辑（在线改 Word/Excel/PPT 并保真回写）

| 方案 | 许可 | 能力 | 部署/资源 | 集成 | 成本 |
|---|---|---|---|---|---|
| **ONLYOFFICE Docs** | 社区版 AGPL-3.0（企业版商业） | 三格式完整编辑+协同，OOXML 原生保真 | **独立 Docker 服务，官方要求 4GB RAM 起** | iframe + DocsAPI，save 回调回写成熟 | 社区免费（官方推荐 ≤20 并发）；企业版按并发询价 |
| **WPS WebOffice** | 商业 SaaS | 三格式+PDF 预览/编辑/协同，中文/公文保真最优 | 无需自建（私有化需另谈） | JSSDK 挂 iframe，回调回写 | **公开：750 元/月基础费 + 并发 2.5~2 元/并发/日阶梯；需企业认证**；数据经 WPS 云（合规评估） |
| **Collabora Online** | MPL-2.0（闭源最友好） | 三格式完整编辑+协同（LibreOffice 内核） | 独立 Docker + **需自建 WOPI 宿主** | WOPI + iframe，集成最重 | 企业版不公开 |

> **本环境特有约束（重要）**：`deployment-single-node.md` 实测单机 4C4G 的常驻内存约 2.95G（不含渲染）——**放不下 ONLYOFFICE 的 4GB 独立服务**（需拆机或升配）；WPS 为 SaaS 无资源开销但有数据出境到 WPS 云与企业认证门槛。

### 4.3 浏览器侧轻量路线（延续 2026-10-14 取向）

| 目标格式 | 可行方案 | 风险/注意 |
|---|---|---|
| xlsx（表格轻改） | Univer Sheets（Apache-2.0 核心） | **导入导出在 Pro**（价格不透明）——先验证免费版能力边界；不行则评估自研（SheetJS 数据层 + 自建表格 UI，注意 CVE 与分发来源） |
| pptx（幻灯片轻改） | PPTist（Vue3） | AGPL-3.0——闭源商用需与作者谈授权 |
| docx（文档轻改） | 无成熟前端编辑器 | 现实路径：「AI 改」——对话让 Agent 基于原文重生成（现有 `export_document` 已支持）；或服务端 `dolanmiu/docx` 做有限改写 |
| 全部格式（只读→轻改之间的替代） | 「让 AI 改」范式 | 对"改几个字/换一张图/调一页"类需求，对话改写 + 重新导出即可覆盖，零新依赖——建议作为**默认轻改路径**，图形化编辑为增量 |

---

## 五、选型调研 B：PDF 与图片

### 5.1 PDF

- **pdf.js（Mozilla，Apache-2.0，54k star，v6.4.299）是唯一现实的预览+标注底座**：内置 freetext/highlight/ink/stamp/signature 等编辑器，`saveDocument` 可把标注层写回 PDF；**不能修改 PDF 原有正文文字**（源码级确认）。这正是我们 `@vue-office/pdf` 的底层——升级到标注编辑是**增量**而非换栈。
- **「改原文文字」只有三条路**：商用 SDK（Nutrient 原 PSPDFKit，支持 Vue，询价；PDF.js Express $595/月）、Stirling PDF（**核心 MIT 但 editor 已成订阅专有许可**，Team $99/月）、服务端 PyMuPDF（**AGPL 或商业授权**）。
- pdf-lib 已停滞（最后 release 2021-11，MIT）——可做覆盖式回写（合并/水印/叠加/表单），不宜作长期主线。
- 服务端零风险组合：**pypdf（BSD-3）+ reportlab（BSD）** 做页级操作与叠加文字（中文需自备字体，可复用现有 PDF 导出同款 CJK 方案）。

### 5.2 图片

- **tui.image-editor 已归档**（2023-11 停更、npm deprecated、官方 Vue 封装仅 Vue2）——**不要引入**；我们现有自研 Canvas 编辑器恰好避开了这个坑。
- 升级候选：**Fabric.js（MIT，31.5k，活跃）** 或 **Konva（MIT + 官方 vue-konva）**——裁剪/旋转/滤镜/文字/对象图层齐备，包体 <0.3MB；国内有 `vue-fabric-editor`（MIT，8k star）可参考/复用。
- 开箱 UI：Filerobot（MIT，仍 beta）或 fork miniPaint（MIT，完整应用、无 npm 包）。
- 商用专业级：Pintura（€169/年个人起）——暂不需要。

---

## 六、建议（分层结论 + 分阶段）

**总体判断：这是「轮胎 + 接线缺口」，不是「补丁堆」。** 预览层（`FilePreviewPanel` + 工作台容器 + 存储/配额/回收站底座）都是被多处复用的成型结构，缺的是**调用方接线**与**按格式的编辑增量**；全盘自研"类 WPS"完整编辑器不可取（金山级内核，成本不可承受），推翻现有预览自研也没有理由。

### 阶段 0：补齐接线（立即，小时级 ×N）
- G1 工作台 `file` 面板入口（`export_document` 声明 `workbench`，推荐做法——生成即自动打开右侧预览）；
- G2 文件中心点击改走工作台预览（下载保留为独立动作）；
- G3 对话内产物卡片加"预览"。
- **完成标准**：「小钰生成产物 → 右侧栏自动/一键打开预览」对全部类型成立。

### 阶段 1：文本类编辑闭环（1–3 天）
- 前端复用现有编辑器组件；后端补文件内容写回端点（含覆盖/另存策略与回收站/配额语义）；这一档最容易做透，先把"改文件"这个产品动作在最低成本格式上跑通。

### 阶段 2：按格式补轻量编辑（按优先级）
- **PDF**：升级 pdf.js 标注编辑 + `saveDocument` 回写（增量，风险低）；
- **xlsx**：先做 Univer 免费版能力验证（能否直接读写 xlsx），不行再评估 Pro 报价或"AI 改"兜底；
- **pptx**：PPTist 集成评估（AGPL 授权成本）或走"AI 改"；
- **图片**：自研版增强或迁 Fabric.js（自研版可保留为主路径，Fabric 仅在需要图层/滤镜时引入）；
- **docx**：短期「AI 改 + 重新导出」，不硬上编辑器。

### 阶段 3：完整编辑（产品决策，先官后动）
- **只在这三种情况下启动**：① 用户明确要"像 WPS 一样在线编辑并保真"；② 轻改层验证需求高频；③ 资源与合规就绪。
- 二选一：**WPS WebOffice**（接入最快、中文最好、750 元/月+并发、需企业认证与数据合规评估）或 **ONLYOFFICE 自部署**（私有化、AGPL 评估、**需先解决 4C4G 放不下 4GB 服务的问题**）。

---

## 七、方法说明（证据与不确定项）

- 现状条目：本机代码与配置实测（`git grep` 全仓 + `grep` 挂载点核查 + `docker exec` 查询 COS CORS + `curl` 三重复测）；「零打开入口」结论基于 `openWorkbench` / `pushWorkbench` / `workbenchState.open` 全仓写入点穷尽核查。
- 选型条目：两个独立调研任务实测采集（GitHub API / npm registry / jsdelivr / 官网定价页，2026-10-19）；star/版本/价格为当日快照，会随迭代变化。
- **不确定项（引用需复核）**：Univer Pro 定价与其免费版 xlsx 导入导出边界（需实测）；Collabora / ONLYOFFICE 企业版价格（需询价）；WPS WebOffice 支持格式清单与计费的官方明文（官网 SPA 未能抓取，本文引用的是公开抓取口径，以商务报价为准）；飞书嵌入编辑能力（未找到公开方案）；各方案大文件中文本地化表现（未实测）。
