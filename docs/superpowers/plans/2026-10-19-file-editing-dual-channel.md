# 文件编辑体系（手动 + 小钰改）：实施计划

- **状态**：评审中（2026-10-19）。**P1 已拍板**（双快照）；阶段 0 与阶段 1 无架构争议，可先行。
- **触发**：用户审定《文件预览与编辑评估》后的追加要求——原文要点：**「按文档执行，但需要把小钰修改也加进去**（用户可在编辑器手动调整，**也可以让小钰帮他修改**）；这涉及**用户文件落库复用**；文件中心若吃 COS 容量需**和知识库一样给每用户限额，复用相同逻辑**；**生产和修改在什么地方完成**（如果是沙箱，沙箱生命周期何时销毁）；**用户未确认文档可用时，下次修改落到本地还是进沙箱**——这涉及**小钰在哪里工作**（成本与环境不同）」。
- **前置**：`docs/research/2026-10-19-file-preview-and-editing-assessment.md`（现状实测与选型调研）。

---

## 一、先回答你的四个问题（设计决策）

### D1「小钰改」怎么并进编辑体验 → 双通道，共用同一份当前版本

用户对任一产物有两种修改通道，**两者落到同一份"当前版本"**：

| 通道 | 交互 | 执行 |
|---|---|---|
| **手动改** | 右侧工作台编辑器直接改（文本先做；xlsx/pptx 按阶段 2 扩展），保存 = 更新当前版本 | 前端编辑器 |
| **让小钰改** | 编辑器里点「让小钰改」（或直接对话描述）→ 指令填进主输入框 → 小钰用 `edit_document` 工具改 → 右侧自动刷新到新内容 | 平台侧编辑引擎（见 D4） |

「让小钰改」的交互范式**完全复用视频草稿的先例**（`VideoDraftPanel` 的 `emit('compose')` 把指令送入主输入框 + `video_draft` 系列工具改草稿），不发明新机制。

### D2 文件落库复用 → 文件中心是唯一事实源；**双快照版本模型（已拍板）**

- **唯一事实源 = 文件中心**：文件生成后（平台渲染/沙箱/本机）立即入库；**沙箱从来不是存储位置**，它只是执行器（执行完即销毁，产物立即回收，见 D4）。
- **双快照（2026-10-19 用户拍板）**：任一时刻**只保留两份快照**——**原始版本**（生成时的首版，作为回滚锚点）+ **最新版本**（当前内容，手动改与小钰改都更新它）；**中间修改版本不逐版保留**。
  - 数据结构：`file_center_entry.upload_file_id` 继续指向**当前版本**（既有读路径零改动）；新增 `original_upload_file_id`（首次编辑时记入当时的当前版本）。
  - 保存编辑 = 内容**覆盖式写入当前版本对象**（URL 保持稳定）；「恢复到原始版本」= 用原始快照内容覆盖当前。
  - 删除文件时：原始快照与当前版本一并入回收站。
- **落库复用的关键规则**：小钰改之前**只读最新版本即可**（用户拍板原话：「用户改完下次让小钰再改，小钰只读新版本即可」）——读到的必然是含用户手动修改的内容；提交时用 `base_version` 乐观锁，版本对不上就拒绝并提示，**防止小钰覆盖用户的手动修改**。

### D3 配额 → 已复用同一逻辑（无需新机制），需要的是补充两件小事

**实测结论：文件中心与知识库吃的是同一套配额，无需新建机制。**

| 核查项 | 实测结果 |
|---|---|
| 文件中心上传 | `upload_and_import` → `RuntimeStorageProxy.upload_bytes(account_id=...)` → `StorageQuotaService.check_quota + add_usage` ✅ |
| Agent 产物（文本/图片/视频/沙箱回收） | `save_artifact` / `save_generated_asset` 走**同一个** `upload_bytes`（含配额）✅ |
| 限额来源 | `StorageQuotaService`：总配额 = max(基线 5GB, 生效套餐 `storage_quota_gb`) + 已购扩展包——与知识库同一服务、同一权益键 ✅ |
| 删除释放 | 经回收站 `_release_storage_quota` 释放 ✅ |
| 例外 | `generated_asset_persistence` 的 `upload_bytes_without_record` 仅在**无 account 的兜底分支**（有账号必走 `save_generated_asset`）；`cold_storage`/`icon` 属系统级写入，可不计入 |

**要补的两件小事**：① 文件中心页面补容量展示（复用知识库详情页既有的 `UsagePanel` / `/storage-usage` 接口，让用户看得到限额）；② 双快照模型下单文件最多占 **2 份**空间（原始 + 当前），两份均经 `upload_bytes` 计配额——**无需"历史版本清理"机制**（中间版本不落盘）。

### D4 小钰在哪里工作 → 平台侧优先，三级路由；沙箱永远一次性、不承载状态

**核心判断：办公文件的"改"是轻量确定性操作，主路径放在平台侧，不依赖沙箱、不依赖桌面端在线。**

| 修改类型 | 执行位置 | 成本/环境 | 生命周期 |
|---|---|---|---|
| **结构化轻改**（改文字/单元格/幻灯片内容——小钰改的主路径） | **平台侧编辑引擎**（新服务，复用 `document_export_service` 同栈 python-docx / openpyxl / python-pptx） | 秒级、近零边际成本、无沙箱依赖、不受桌面端在线影响 | 无状态：每次「拉最新版本 → 改 → 回写」 |
| 任意脚本/复杂处理（批量转换、复杂计算） | 沙箱（`execute_code`，需补"文件注入"上层，见下） | 沙箱计费与时长；执行完 `_close_backend` 销毁 | **每次调用独立创建、执行完即销毁**（现状语义不变），产物标记扫描后立即回收入文件中心 |
| 依赖本机资源（本机文件、本机软件） | 桌面端（os 工具/桥，已有） | 免费但要求桌面端在线；数据不出本机 | — |

对「未确认可用时下次修改落本地还是进沙箱」的明确回答：**都不落**。文件从生成那刻起就在文件中心；"未确认/已确认"是**版本状态**（可选 `confirmed` 标记）而不是存储位置。下次修改永远**从文件中心取最新版本**——不存在"内容留在沙箱（被销毁）"或"文件散在本地（找不回）"的形态。

**沙箱补强项（阶段 2 可选项，非主路径）**：沙箱后端已具备 `upload_files` 能力（`e2b_protocol_sandbox_backend.py`），但 `execute_code` 工具层未暴露"把文件中心文件送进沙箱"的参数——若要做「小钰写脚本改文件」，需补这一层（与产物回收对称）。

---

## 二、现状核查证据（本轮实测，供评审复核）

1. **预览接线缺口**（评估文档详述）：工作台 `file`/`image`/`image_edit` 零生产入口；文件中心点击 = `window.open`；产物卡片仅下载。组件与打开协议（`consumeWorkbenchDeclaration`）均已就绪。
2. **配额**：见 D3 表（含调用点与例外）。
3. **版本**：`file_center_entry` 无版本字段；图片编辑器保存 = 另存新文件；视频草稿有完整版本模型（`VideoDraftRevision` + version + rollback，可作参照，但办公文件按**双快照**简化）。
4. **沙箱**：`execute_code` 每次调用独立创建、`finally` 销毁，无跨调用状态；产物回收已通；**输入文件注入未接**（backend 有能力、工具层未暴露）。
5. **Agent 工具缺口**：`file_center` 工具只有 `read`（仅 UTF-8 文本）与 `save_artifact`（新建）；**没有"读办公文件结构化内容"与"修改既有文件"的能力**——即小钰现在既看不见自己生成的 docx/xlsx 内容，也改不了。

---

## 三、分期任务

### 阶段 0：预览接线（先修「看得见」；小时级）

| # | 任务 | 落点 |
|---|---|---|
| 0.1 | `export_document` / 产物类工具结果声明 `workbench={type:"file", url, name, extension}` → 生成即自动打开右侧预览（与 video_draft 同模式） | 后端工具（`document_tools` 等） |
| 0.2a | 文件中心列表点击改统一预览弹窗（FilePreviewPanel，与 admin 同款），「下载」独立保留 | `ListView.vue` |
| 0.2b | 工作台容器上提布局层（现只挂 `HomeView`，`/files` 页打开它看不见）+ compose 跨页（非对话页点「让小钰改」→ 跳对话页并预填）——**阶段 1 前置**，服务于「从文件中心进编辑」路径 | `DefaultLayout.vue` / `HomeView.vue` / pending-compose 小 store |
| 0.3 | 对话内产物卡片加「预览」（推工作台），保留「下载附件」 | `AiMessage.vue` |
| 0.4 | 回归：三类入口 + admin 弹窗（CORS 已修），含 i18n zh/en parity | 前端测试 |

**落地状态（2026-10-19）**：0.1 / 0.2a / 0.3 已落地（`5d9852a1`）；**0.2b 已落地**（`29601024`：工作台容器上提 `DefaultLayout` + compose 跨页交接，同时修复 `WorkbenchPanel` 未转发 compose 的既有断链）。文件中心点击现直接打开右侧工作台（0.2a 的页内弹窗已由该入口取代）。

### 阶段 1：编辑底座（双快照 + 保存回写 + 文本闭环；1–3 天）

| # | 任务 | 说明 |
|---|---|---|
| 1.1 | `file_center_entry` 加列 `original_upload_file_id`（nullable；首次编辑时记入当时的当前版本作为原始快照锚点）+ 迁移；当前版本仍为 `upload_file_id`（零改动兼容） | 双快照模型（用户拍板） |
| 1.2 | API：`POST /space/files/<entry_id>/content`（提交编辑：`base_version` 乐观锁 + **覆盖式写入当前版本对象**，URL 稳定）+ `POST .../restore-original`（用原始快照覆盖当前内容）；删除 entry 时原始快照一并入回收站 | 新路由 + service；storage 层补"按 key 覆盖写" |
| 1.3 | 双快照计配额（两份均经既有 `upload_bytes`，天然享有；单文件最多 2 份占用） | 复用现状 |
| 1.4 | 前端：工作台 `file` 面板对文本类开启编辑模式（复用仓库已有 `MarkdownEditor.vue`/代码编辑器 + 保存/恢复原始版本最小 UI） | `FileWorkbenchPanel.vue` |
| 1.5 | 文件中心页补容量展示（复用 `UsagePanel` 接 `/storage-usage`） | `ListView.vue` |

**落地状态（2026-10-19）**：
- 1.1 ✅ `original_upload_file_id` 列 + 迁移 `n3c4d5e6f7a8`（本环境已执行，head 已更新）；
- 1.2 ✅ `POST /space/files/<id>/content`（`base_version` 乐观锁；保存后静默清理中间版本）与 `POST /space/files/<id>/restore-original`；service 5 例单测（快照留存 / 冲突拒绝 / 中间版本清理+配额释放 / 非文本拒绝 / 恢复原始）；
- 1.3 ✅ 两份均经 `upload_bytes` 计配额；中间版本清理时 `release_usage` 释放；
- 1.4 ✅ 工作台 `file` 面板：文本编辑 / 保存 / 恢复原始 / 「让小钰改」（compose 跨页）；`export_document` 的 `workbench` 声明带 `entry_id` + `upload_file_id`；
- 1.5 ✅ 文件中心页头容量展示（`GET /space/storage/usage`）；
- 回归：后端 19 例（file_center + export）、前端 54 文件 338 例、i18n parity 全绿。

### 阶段 2：小钰改 + 按格式扩展（依赖阶段 1 的双快照底座）

| # | 任务 | 说明 |
|---|---|---|
| 2.1 | 平台侧编辑引擎 `DocumentEditService`：**结构化读取**（docx 段落/表格、xlsx 单元格矩阵、pptx 页/文本框）+ **编辑原语**（对齐 video_draft 路径原语思路：xlsx `set_cell/add_row/set_range`；docx `replace_text/set_paragraph/append`；pptx `set_slide_*/add_slide/delete_slide`；文本 `replace`） | 复用 `document_export_service` 依赖栈；纯服务端、秒级 |
| 2.2 | 新 builtin 工具 `read_document` + `edit_document`（四件套 + `assistant_agent_service` 挂载；**只读最新版本**；结果声明 `workbench` 使右侧自动刷新；`base_version` 防覆盖用户改动） | py/yaml/providers 登记 + 挂载点 |
| 2.3 | 前端：「让小钰改」按钮（`emit('compose')` 范式，指令带文件名与版本上下文）+ 编辑器/预览感知版本刷新 | `FileWorkbenchPanel.vue` |
| 2.4 | 手动编辑器按格式扩展：优先 **xlsx**（先验证 Univer 免费版 xlsx 读写边界，不行则自研轻编辑）；pptx 评估 PPTist（AGPL 授权）；pdf 保持只读（后续 pdf.js 标注另立） | 详见评估文档 §4.3 |
| 2.5 | （可选）沙箱「文件注入」上层接通（`upload_files` 暴露到 `execute_code`），支撑"小钰写脚本改文件"的备用路径 | 与产物回收对称 |

**落地状态（2026-10-19）**：
- 2.1 ✅ `DocumentEditService`（docx/xlsx/pptx/文本的结构化读取 + 编辑原语，纯字节进出）；读取有截断上限，PDF 明确拒绝；
- 2.2 ✅ `read_document` / `edit_document` 工具（py/yaml/positions/providers.yaml 登记 + `assistant_agent_service` 挂载；启动同步已入库，`builtin_tool` 表可见）；`edit_document` 带 `workbench` 声明自动打开右侧预览；
- 2.3 ✅ 前端「让小钰改」在阶段 1 已落地（compose 跨页 + 指令带文件名）；
- 回归：后端 37 例（document_edit 8 + 工具 4 + file_center 14 + export 3 + provider 注册 8）；
- 2.4 ✅ **自研可视化编辑器（2026-10-19 用户决策：参考开源实现自写扩展包，不引入 Univer / PPTist 的 AGPL/Pro 依赖）**：`SpreadsheetEditor`（xlsx：多工作表/单元格编辑/追加行）、`SlidesEditor`（pptx：页列表/标题/要点/加页/删页）、`DocxEditor`（docx：段落编辑 + **富文本：对齐/粗体/斜体/下划线/颜色/字号** + 表格单元格 + 追加段落）、`PdfEditor`（pdf：**pdf.js 自绘 canvas**：删除/重排/旋转页 + **正文文字视觉替换** + **高亮批注框选** + 页眉页脚居中文字 + 元数据；视觉替换不改原内容流）；保存均 diff 成结构化 ops；后端 `GET /space/files/<id>/structure` + `POST /space/files/<id>/ops`（与 edit_document 同一引擎）。
- 2.5 ✅ 沙箱文件注入：`execute_code` 新增 `input_files`（文件中心 entry_id ≤10），平台先写入 `/home/user/inputs/` 再执行（在产物标记前，不会被误回收）；后端无 `upload_files` 能力时明确报错。
- 回归（2.4/2.5）：前端 8 文件 37 例（含四个编辑器 12 例）、后端 34 例（含沙箱注入 3 例、PDF 6 例、docx 格式 2 例）。
- **用户端真机验收（2026-10-19，`api/scripts/e2e_file_editing.py`）**：NILL 账号一条命令跑完整链路——**PASS 11 / FAIL 0 / SKIP 0（558s）**：登录+配额 / 对话导出四格式（SSE，workbench 声明）/ 结构读取 / 手动 ops 编辑+恢复原始（四格式）/ PDF 正文视觉替换 / 小钰改（真实对话 read_document→edit_document，B2=600）/ 沙箱注入（execute_code+input_files）/ 当前版本 URL+CORS。**首轮暴露并修复根因**：`storage.upload_bytes`（BaseService.create → auto_commit）提交后 remove scoped session → entry detached → 版本指针更新静默丢失（ops 成功但内容读不回来）；修复为写入前 `db.session.merge(entry)`，并用测试替身补 remove 副作用复现（4 例）。

### 阶段 3：完整编辑（产品决策，不在本计划实现）

WPS WebOffice（SaaS，750 元/月+并发）或 ONLYOFFICE（自部署 4GB 服务，单机 4C4G 放不下）——按评估文档结论先官后动。

---

## 四、待拍板决策点

| # | 决策 | 结论/建议 |
|---|---|---|
| P1 | 版本保留策略 | ✅ **已定（2026-10-19 用户拍板）：双快照——原始版本 + 最新版本各保留一版**；中间修改版本不保留；回滚锚点 = 原始版本 |
| P2 | 小钰改的粒度：结构化原语（可控、可回滚、便宜） vs 允许写任意脚本（灵活、需沙箱、成本高） | **建议：结构化原语为主路径**；脚本仅作备用（阶段 2.5 可选） |
| P3 | 阶段 2.4 手动编辑器的格式范围与选型（xlsx 先行？pptx 是否上 PPTist？） | **建议：xlsx 先行**（验证 Univer）；pptx/pdf 视反馈排期 |

## 五、验收标准

- 阶段 0：产物生成后右侧栏可自动打开预览；文件中心/产物卡片可进预览；admin 弹窗正常（已达成）。
- 阶段 1：文本文件可在右侧编辑保存（**原始快照自动留存一版、当前内容覆盖式更新**）；可一键恢复到原始版本；容量展示可见；删除时原始快照一并入回收站。
- 阶段 2：对话「把 X 改成 Y」→ 小钰 `edit_document` → 当前版本更新 → 右侧自动刷新；用户手动改过的内容不会被小钰旧版覆盖（`base_version` 拒绝可见）；`read_document` 让小钰能准确说出文件内容。

## 六、风险与边界

- **并发编辑冲突**：`base_version` 乐观锁为最低限度方案；同版本并发提交后者被拒（提示重新加载）。
- **格式保真**：平台侧结构化编辑只改目标对象、不重排全文，保真风险低于"重新生成"；复杂样式（图表/公式）不在原语覆盖范围时明确报错不静默。
- **配额与版本叠加**：双快照模型下单文件占用上限 = 2 份（原始 + 当前），规模可控；容量面板展示既有信息。
- **沙箱**：主路径不依赖沙箱；如启用 2.5，沿用"每次调用独立、执行完销毁、产物即回收"的既有语义，不引入常驻状态。
