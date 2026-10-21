# 右侧「工作台」面板 + 出片草稿化（实施计划）

> 状态：**已落地（2026-10-15）**——表 / 服务 / 工具四件套 / HTTP API / 前端容器与四类作业面全部完成：
> 真机冒烟 create v1 → edit v2（人话摘要「clips[0].out_sec：8 → 4」）→ render 正确报「桌面端不在线」（预期）→ rollback v3；
> 前端 `vue-tsc` / i18n parity / workbench store 单测（7 例）通过；`video_finish` 渲染编排已收敛 `render_finish_plan`（两入口共用）。
>
> 原始要求（2026-10-15 用户指令：「功能要做就一次性做好做全，
> 不要做个半成品丢哪里，然后搞的到处断链后面又得修修补补」——时间轴按**完整实现**（含
> 拖拽编辑）并测试；文档/表格/PPT/PDF/图片/图片编辑的作业面**一并适配交付**）。
> 本计划把「右侧工作台面板」从设计取向落成实现，并将一键出片**工具化、碎片化**为
> 「创建草稿 → 查看/编辑 → 渲染」的链路。
>
> **依据（用户需求原文，2026-10-15）**：「右侧边栏是一个通用型的多功能侧边栏，未来所有大型
> 可视化工作都应该在上面显示。小钰一键成片之后右边预览的不应该是成片，而是草稿，用户可以
> 手动调整，或者让小钰精调微调。所以需要把一键出片这个功能给工具化和碎片化，让每一个步骤
> 都有迹可循，让小钰可以精准调节每一帧的参数。」
>
> **前置（同源设计）**：`docs/superpowers/plans/2026-10-14-xhs-chain-and-local-kb.md` §界面取向——
> 「瞬时动作放对话内，长时/大面积作业面留给右侧『工作台』面板」。

---

## 1. 现状（勘察结论，决定方案形态）

| 事实 | 位置 | 对方案的影响 |
| --- | --- | --- |
| **出片计划已是结构化数据**：`clips[] / transitions / audio(loudness+bgm) / subtitles.cues[] / overlays[] / output` 的完整 schema，含逐段 `in_sec/out_sec/speed/grade/stabilize`、字幕逐条 `start/end/text/role`、贴纸 `document_id/start/end/width/anchor/opacity` | `api/internal/core/video/ffmpeg_finish.py::normalize_plan` | **这份 schema 就是草稿**——不需要发明新格式，草稿 = 持久化 + 版本化 + 可编辑化的 plan |
| 一次性执行：模型写 plan → `VideoEditService.build_finish_payload`（只编排）→ 桌面 bridge `/render` → worker 出片 → 取回落库 | `video_edit_service.py`、`desktop/scripts/render_worker.py` | 「渲染草稿」直接复用这条链，无需新引擎 |
| 计划**不落库**：执行完即丢，用户要改只能重新生成 | 同上 | 新增草稿表 + 版本表，plan 成为持久对象 |
| 渲染重活在用户电脑（既有分工） | modules/01 §11D.0 | 预览=渲染（本机快），不做服务端低清预览骗眼睛 |
| 已有草稿类先例：`platform_draft`（发布草稿，引用产物文档，不复制文件） | `api/internal/model/platform_draft.py` | `video_draft` 同风格：引用素材文档（document_id），不复制文件 |
| 前端首页为单列布局（`max-w-[760px]` 居中），右侧仅有人类消息导航圆点 | `ui/src/views/pages/HomeView.vue` | 工作台需要接入布局：宽屏三列 / 窄屏抽屉 |
| 前端已有复用件与预留：`FilePreviewPanel.vue`（预览，注释注明供工作台复用）、`ChatToolCallCard.vue` 的 `user_action` 机制（工具声明 → 对话内卡片） | `ui/src/components/{FilePreviewPanel.vue,chat/ChatToolCallCard.vue}` | 工作台打开机制沿用 `user_action` 同思路：**工具声明 `workbench={type,id}` → 前端打开对应作业面** |
| 工具结果经 agent thoughts → SSE 推送到前端 | `home-stream-round.ts`、`agent_queue_manager` | 草稿变更的实时同步走同一通道（事件 + 前端拉取） |

---

## 2. 三个核心设计决策

### D1. 草稿 = 持久化的 plan（复用唯一 schema，不发明第二套）

`video_draft.plan` 直接存 `normalize_plan` 的产物形状；**每次编辑后必须再过一次
`normalize_plan`**（唯一校验权威，非法编辑给可读错误）。这样：

- 渲染链路零改动（`build_finish_payload` 直接吃草稿的 plan）；
- 模型/用户/前端三种编辑入口共享同一校验；
- 未来 plan 演进（如加旁白轨）草稿自动受益。

### D2. 编辑原语 = 按路径改参数（`edits[]`），不是整份替换

```json
[{"path": "clips[0].out_sec", "value": 8.2},
 {"path": "subtitles.cues[2].text", "value": "新文案"},
 {"path": "audio.bgm.gain_db", "value": -15},
 {"path": "clips", "op": "append", "value": {"document_id": "...", "in_sec": 0, "out_sec": 5}},
 {"path": "clips[1]", "op": "remove"},
 {"path": "clips", "op": "move", "from": 0, "to": 2}]
```

- `path` 为 JSON 路径子集（`a[0].b`）；`op ∈ set(默认)/append/remove/move`；
- 服务端逐条应用 → `normalize_plan` 校验 → 存新版本；
- **为什么不做整份替换**：小钰「把第二段剪短一点」只需一条 edit，整份替换会让模型重写整个
  plan（易丢字段——历史上 `role` 丢失就是这样发生的）；路径编辑也让前端参数面板与工具走
  同一原语（单一权威，禁止两套编辑逻辑）。

### D3. 工作台 = 通用容器 + 可注册作业面（本次只交付第一个作业面）

- 容器（`WorkbenchPanel`）只管：打开/关闭、宽度、标题、**作业面切换**；
- 作业面按 `type` 注册（`video_draft` 本次交付；未来 `image_card`/`publish_live`/`file_compare` 增量接入，**不改容器**）；
- 打开协议：工具结果带 `workbench: {type, id, title}`（与 `user_action` 同机制、同一提升路径），前端据此打开；另有手动入口（右侧浮标）。

---

## 3. Phase 1 详细设计（本次可交付、可独立验收）

### 3.1 数据模型（迁移）

```
video_draft
  id UUID PK
  owner_account_id UUID FK(account.id)
  title VARCHAR(255)
  plan JSONB              -- normalize_plan 产物（唯一 schema）
  version INT DEFAULT 1   -- 每次编辑 +1
  status VARCHAR(32)      -- draft | rendering | rendered | failed
  rendered_document_id UUID FK(knowledge_document.id) NULL  -- 渲染产物（成品库）
  last_error TEXT
  source_conversation_id UUID NULL   -- 「有迹可循」：从哪次对话产生
  source_message_id UUID NULL
  created_at / updated_at

video_draft_revision
  id UUID PK
  draft_id UUID FK(video_draft.id, ondelete=CASCADE)
  version INT             -- 与 draft.version 对齐
  plan JSONB              -- 该版本快照
  change_summary VARCHAR(500)  -- 人话摘要（「第 2 段缩短 3 秒」）
  edited_by VARCHAR(16)   -- agent | user | system
  created_at
  UNIQUE(draft_id, version)
```

索引：`video_draft(owner_account_id, status)`、`video_draft_revision(draft_id, version DESC)`。

> 注：不预建「渲染历史表」——渲染产物落成品库（document）已有版本与审计，草稿只记最近一次
> `rendered_document_id`；需要多次渲染对比时走成品库列表。

### 3.2 服务层：`VideoDraftService`（单一权威）

| 方法 | 职责 |
| --- | --- |
| `create(account, title, plan, *, source_conversation_id, source_message_id)` | 建草稿（plan 过 `normalize_plan`）+ 写 version=1 revision |
| `get(account, draft_id)` | 草稿 + 最近 N 版 revision 摘要（所有权校验） |
| `apply_edits(account, draft_id, edits, *, edited_by)` | 逐条应用路径编辑 → `normalize_plan` → version+1 + revision（附自动生成的 `change_summary`） |
| `rollback(account, draft_id, version)` | 回滚到某版本（生成新版本，**不删历史**） |
| `start_render(account, draft_id)` | 置 rendering；组装 `build_finish_payload` → 本机 bridge `/render` → 完成后 `store_local_artifact`/`store_render_output` 落库、回填 `rendered_document_id`；失败置 failed + `last_error` |
| `summarize_plan(plan)` | 生成人话摘要（供小钰回复与工作台展示：「3 段共 21 秒：开场大标题 + 2 处画中画 + BGM -18dB」） |

- 渲染复用 `VideoEditService`（不新写渲染实现）；`rendering` 状态的并发保护（同一草稿同时只允许一个渲染）。
- 每一步编辑/渲染都写 message 的 thought（`video_draft_*` 事件）→ **对话内"有迹可循"**（小钰说
  「我把第 2 段从 8.2 秒剪到 5 秒」附变更摘要）。

> **编排单一权威（本次先行的重构）**：`video_finish` 工具 `_run` 里的「build payload → 本机渲染 →
> 落库（本地库登记本机路径 / 云端取回）」编排，将收敛为
> `VideoEditService.render_finish_plan(account, knowledge_base_id, plan, name) -> dict`；
> `video_finish` 工具与 `VideoDraftService.start_render` 共用它——避免两处各写一套渲染编排
> （仓库「禁止平行机制」）。

### 3.3 工具（builtin 四件套 + 登记 + 助手挂载）

| 工具 | 参数 | 说明 |
| --- | --- | --- |
| `video_create_draft` | `title`, `clips?`（缺省用素材自动初稿）, `knowledge_base_id?` | 创建草稿；返回 `draft_id + 摘要 + workbench 载荷` |
| `video_get_draft` | `draft_id`, `include_revisions?` | 读草稿（给小钰「看」与工作台回填） |
| `video_edit_draft` | `draft_id`, `edits[]`, `change_summary?` | **精准调节**入口（D2 原语） |
| `video_render_draft` | `draft_id`, `confirmed?` | 渲染成片（落到成品库；本地库时文件在用户电脑） |

- 风险等级：`video_render_draft` 按需确认（渲染耗时且占本机资源，但无外部副作用——**medium**，
  不弹审批；与 `video_finish` 现状一致）。
- **`video_finish` 暂保留**（Phase 2 收敛为 `create→render` 快捷组合，保证两路径同引擎）；本计划
  Phase 1 内 `video_finish` 与草稿链**共用** `build_finish_payload`，不存在双引擎。

### 3.4 HTTP API（工作台用；与小钰工具同走 service，单一权威）

| 路由 | 用途 |
| --- | --- |
| `GET /video-drafts/<id>` | 草稿 + revisions |
| `PATCH /video-drafts/<id>` | `{edits, change_summary?}` → 应用编辑 |
| `POST /video-drafts/<id>/render` | 触发渲染 |
| `POST /video-drafts/<id>/rollback` | `{version}` 回滚 |
| `GET /video-drafts?status=` | 草稿列表（「我的草稿」入口，兼作恢复入口） |

权限：仅 `owner_account_id` 本人（与 platform_draft 同口径）。

### 3.5 前端

**（a）通用容器** `ui/src/components/workbench/WorkbenchPanel.vue`

- 布局接入 `HomeView`：宽屏（≥1280px）对话列 + 右栏（默认 420px，可拖宽 360–720）；窄屏为
  右侧抽屉（覆盖式，Esc 关闭）；
- 顶栏：作业面标题 + 类型标签 + 关闭；多作业面时 tab 切换；
- 作业面注册：`workbench/registry.ts`（`type → 组件` 映射 + 默认标题），新增作业面只加一项；
- 打开协议：消费工具结果里的 `workbench` 载荷（与 `user_action` 同一提升路径）+ 手动浮标入口；
- 状态持久化：当前打开的作业面记在会话内（切换对话保留/收起按实现成本取简单方案）。

**（b）作业面 1：出片草稿** `workbench/panels/VideoDraftPanel.vue`（**时间轴完整实现**）

- 顶部：标题、版本号（v3）、状态徽章（草稿/渲染中/已渲染/失败）、「渲染成片」按钮、「保存」按钮（有未提交改动时高亮）；
- **时间轴（拖拽编辑完整版）**：
  - 轨道：片段轨（视频缩略块）、字幕轨（逐条 cue，`role=title` 独立配色）、贴纸/画中画轨、BGM 轨；
  - **拖拽**：拖动片段块改**顺序**（move）；拖片段左右边界改 `in_sec/out_sec`；拖字幕条整体平移、拖两端改 `start/end`；拖贴纸块改 `start/end` 与横向位置；拖 BGM 块改 `in_sec`；
  - 交互细节：拖动时显示时间刻度与吸附（0.1s 网格 + 相邻边界吸附）、越界时以边界为限实时夹紧（与 `normalize_plan` 同规则，不产生非法中间态）、`Esc` 取消本次拖拽、`Ctrl+Z` 撤销本次会话未保存的编辑（前端栈，最多 50 步）；
  - 缩放：时间轴横向缩放（1x–8x，滑块 + `Ctrl+滚轮`）；指针位置播放头（预览定位用，不触发射）；
  - 选中：点击块选中 → 参数面板同步；多选不做（避免半成品交互）。
- 参数面板（选中项可编辑，与拖拽同一份 edits 缓冲）：片段（in/out/speed/grade/稳定/降噪）、字幕（文案/起止/role）、贴纸（起止/宽/锚点/透明度/边距）、BGM（gain/duck/fade/in）、输出（尺寸/fps/响度）；
- **保存语义**：所有改动先进前端缓冲（草稿脏标记），「保存」一次性 `PATCH`（合并 edits → 一次版本 +1）；离开未保存时提示；保存后刷新版本号与历史；
- 「让小钰改」：面板底部输入框（指令作为对话消息发出 → 小钰用 `video_edit_draft` 改同一草稿）；小钰改完工作台实时刷新（未保存的手动改动会被提示冲突，用户选择保留/放弃——不静默覆盖）；
- 历史区：「版本历史」抽屉（v 列表 + 变更摘要 + 谁改的 + 回滚按钮）；
- 实时同步：监听对话 SSE 的 `video_draft_*` 事件 → 刷新草稿。

**（c）作业面 2：文件预览（文档/表格/PPT/PDF/文本）** `workbench/panels/FileWorkbenchPanel.vue`

- 复用 `FilePreviewPanel.vue`（docx/xlsx/pptx/pdf 走 `@vue-office/*`，图片/音视频原生标签，文本内联）；
- **工作台适配优化**（本次交付）：
  - 顶部工具条：文件名、类型徽标、页数/工作表信息（组件已解析出的元数据透出）、「下载原文件」「在文件中心打开」；
  - 工作台大屏布局：预览区撑满右栏高度（`FilePreviewPanel` 增加 `fill` 模式：`h-full` + 内部滚动，不改 admin 现有用法）；
  - 表格：工作表切换页签（@vue-office/excel 原生支持多 sheet，当前 admin 用法未暴露——补上）；
  - PDF：翻页/缩放由组件原生控制，加键盘翻页（←/→）；
  - 加载/失败态：统一骨架屏与可读失败提示（含「浏览器无法直接渲染」的旧格式分支）。
- 打开方式：文件中心/对话产物点击 → 工作台（替代跳页）；小钰产物 `workbench={type:"file", document_id}`。

**（d）作业面 3：图片查看** `workbench/panels/ImageViewPanel.vue`

- 大图查看：适应窗口/1:1/放大缩小（滚轮）、拖拽平移、旋转查看（90° 步进，仅显示）、上一张/下一张（同消息/同目录多图）、下载；
- 图片元信息条：尺寸/大小/格式；
- 打开方式：图片产物点击 → 工作台；`workbench={type:"image", document_id}`。

**（e）作业面 4：图片编辑** `workbench/panels/ImageEditPanel.vue`（自研 canvas 编辑器）

- 能力（基础但完整，不做"半成品"）：**裁剪**（自由/常用比例）、**旋转/翻转**、**画笔**（粗细/颜色、可撤销）、**马赛克**（像素化笔刷）、**文字**（内容/字号/颜色/位置）、**贴纸/图片叠加**（从素材选图，缩放拖动）、撤销/重做（栈式）；
- 保存：导出 PNG/JPG → 走 `store_uploaded_bytes`（用户上传语义）落文件中心，可再入知识库/用于图文卡片；
- 打开方式：图片查看器「编辑」按钮 → 编辑器；也支持 `workbench={type:"image_edit", document_id}`；
- 技术：自研（Canvas 2D 单层位图 + 操作栈模型），不引第三方编辑器——与「看源码学思路自己写」的取向一致、体积可控、样式可随主题；
- **编辑与 AI 互补**：手动粗修（裁剪/遮挡/文字）交给本编辑器，生成式改图（去水印/扩图/改风格）仍走 `qwen_image_edit` 等 AI 工具；两条路径的产物都落文件中心（同一存储权威）。

**（f）作业面注册表**：`workbench/registry.ts` 本次登记 `video_draft` / `file` / `image` / `image_edit` 四类；
未来（图文卡片 `image_card`、发布实时画面 `publish_live`、多文件对照 `file_compare`）**只加注册项与现代组件，不改容器**。

**（g）i18n**：zh/en 双份（`workbench.ts` 板块），parity 测试通过；组件走 `AppButton/AppCard/AppTag` 基座，不硬编码色值。

### 3.6 测试与验收

- 单测：service（编辑原语 set/append/remove/move + 非法路径 + 校验失败 + 版本/回滚 + 所有权）、
  工具四件套（参数校验/返回契约/账号注入）、API（PATCH 契约）；
- 前端：`WorkbenchPanel`（打开/关闭/切换）+ `VideoDraftPanel`（选中/编辑/渲染按钮态）vitest；
- **真机验收**：对话「把知识库里的素材剪成 20 秒短视频」→ 小钰建草稿 → 工作台自动打开显示
  时间轴 → 用户手动把第 2 段 out 从 8.2 改 5.0（工作台 v2）→ 对小钰说「第二段再剪短一点、
  BGM 调小」→ 工作台 v3 实时更新 → 点「渲染成片」→ 成片落成品库/本地库 → 发布链可取用。

---

## 4. 本期不做（明确边界，避免误解为遗漏）

1. **低成本预览**：渲染前低清快速预览——渲染即真出片（本机快），需要更强算力优化时再补；
2. **图文卡片 / 发布实时画面 / 多文件对照作业面**：容器与注册机制本次做**全**，这三类是后续
   按注册表增量的业务面（调研 §11.2/§11.5 有蓝图）；
3. **旁白/声音分工**（联动调研 §4.1）：plan 增加 `audio_owner` 与旁白轨，为解说品类铺路（下一批）；
4. **`video_finish` 与草稿链的入口合并**：本次已将渲染编排收敛为
   `VideoEditService.render_finish_plan`（单一权威、两入口共用），入口合并留待使用数据后决定。

## 5. 工作台后续作业面（愿景，容器已支持）

- 图文卡片作业面（复用本机 Chromium 渲染，调研 §11.2）；
- 发布实时画面流作业面（调研 §11 的工作台设想）；
- 多文件对照作业面（`FilePreviewPanel` 已备）。

---

## 6. 风险与约束

1. **渲染占本机**：预览=真渲染（重编码）。Phase 1 明确「渲染按钮是一次本机重活」，不做假预览；
   并发保护：同一草稿同时只允许一个渲染（状态机 fail-loud）。
2. **plan 演进兼容**：老草稿的 plan 在未来 schema 变更时用 `normalize_plan` 新版本读取（归一
   层保证向后兼容；不写数据迁移）。
3. **不引入第二套编辑器**：本计划不做可视化编辑器工程（不嵌 Remotion/OpenCut），时间轴是
   **我们 plan 的第一方视图**；【不重复调研 §11.5 的结论】。
4. **工作台不做成"另一个产品"**：作业面只在对话产生的上下文里有意义，保持「对话为主、工作台为辅」。
   —— **2026-10-21 落地修正**：工作台按作用域隔离（对话页 `conversation_id`、非对话页 `__global__`），首页 `workbench_home` 为中性空态；`video_draft_list` 改为**本会话草稿**（服务端按 `source_conversation_id` 过滤），浮标不再默认打开草稿列表。

---

## 7. 落地顺序（Phase 1 内部）

| 步 | 内容 | 提交粒度 |
| --- | --- | --- |
| 1 | 迁移：`video_draft` + `video_draft_revision` | `feat(video): 出片草稿表与版本表` |
| 2 | `render_finish_plan` 编排抽到 `VideoEditService`（video_finish 改薄封装）+ 回归 | `refactor(video): 渲染编排收敛单一权威` |
| 3 | `VideoDraftService`（编辑原语/版本/回滚/渲染编排）+ 单测 | `feat(video): 草稿服务（路径编辑原语+版本化+渲染编排）` |
| 4 | 工具四件套 + yaml/providers 登记 + 助手挂载 + 测试 | `feat(video): 出片草稿工具链（create/get/edit/render）` |
| 5 | HTTP API + 所有权校验 + 测试 | `feat(video): 草稿 HTTP API` |
| 6 | 前端：WorkbenchPanel 容器 + registry + HomeView 接入 + 打开协议 | `feat(ui): 通用工作台面板容器` |
| 7 | 前端：VideoDraftPanel 完整时间轴（拖拽/缩放/撤销/参数/历史/渲染）+ vitest | `feat(ui): 出片草稿工作台（完整时间轴）` |
| 8 | 前端：FileWorkbenchPanel（文档/表格/PPT/PDF）+ ImageViewPanel + ImageEditPanel + vitest | `feat(ui): 文件预览/图片/图片编辑作业面` |
| 9 | i18n zh/en + parity + 全量测试 | 并入各步提交 |
| 10 | 真机验收 + 文档同步（modules/01、docs/README 导航如需） | `docs: 同步工作台与出片草稿状态` |
