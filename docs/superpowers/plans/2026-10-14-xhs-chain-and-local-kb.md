# 小红书全套链路 + 知识库本地/云端 + 草稿与审批发布（实施计划）

> 状态：**在途**（2026-10-14 起）。分三段推进：A 小红书链路（先做）→ B 知识库本地/云端标识 →
> C 草稿本机存储与审批发布。每段可独立验收；抖音按用户要求**暂不做**。
>
> **进度（2026-10-14 17:0x）**：
> - ✅ A1 登录态（服务端加密存储 + 脱敏接口 + 桌面扫码窗口 + `platform_login` 工具 + 面板入口），
>   提交 `86d21b45` / `c29709bb` / `05eadd68` / `9410079d`
> - ✅ A2 第一步：抓「我的作品」链路（bridge `/platform` 进程内 handler + 设备端带登录态浏览 +
>   服务端解析 + `platform_my_works` 工具 + `video_style_learn(links=...)` 多链接），提交 `ace02059`
> - ⏭ **用户侧待办**：在桌面客户端「平台登录」里扫码一次（扫码必须真机，无法自动化验证）；
>   扫码后 `platform_my_works(platform="xhs")` 即可返回真实作品链接 → `video_style_learn(links=...)` 出画像
> - ✅ 对话内动作卡（`user_action` 通用机制）+ 登录二维码镜像（提交 `c4d34355` / `ee7f44ba`）：
>   未登录时对话里直接出现「打开登录」卡片，点开即把桌面端登录窗口的二维码镜像进卡片，
>   用户扫卡片上的码 → 登录成功卡片收起、小钰继续
> - ✅ **B 本地/云端知识库**（提交 `1c55198f` / `76c21f9f` / `d853b49e` / `e6f58783`）：
>   `knowledge_base.storage_location`（cloud|local）+ 产物落本机（不传云端、只记稳定路径）+
>   解析按需拉字节 + 删除移本机回收站 + 配额排除 + 可建后切换；
>   **真机验证**：把成品库切 local → 真实出片 → 8.2MB 成片落在
>   `Documents\钰见我本地素材\`，DB 记 `desktop_local` + 设备 id，无云端上传
> - ✅ **A4/A5 草稿与发布**（提交 `7de7f736`）：`platform_draft` 表 + 三个工具
>   （save/list/publish）；`platform_publish` 高风险 + 每次必确认；桌面端发布流程默认**半自动**
>   （上传本机成片 + 填标题/正文/话题，停在发布按钮前）；真机验证到「未登录 → 给扫码指引 +
>   user_action」这一步
> - ⏭ **待用户扫码后验证**：`platform_my_works` 真实作品数据；发布页选择器按真实页面调优
>   （选择器集中在 `desktop/platform-works.js::PUBLISH_CONFIGS`，改动不必重打包）
> - ⏭ **右侧「工作台」面板未实现**（2026-10-15 核实）：见下方「界面取向」的现状说明；
>   原"随 A5 一起上"未兑现（A5 提交 `ui/` 零改动）

## 界面取向（2026-10-14 与用户确认）

- **瞬时动作放对话内**（登录扫码 / 授权 / 确认）：注意力就在这条消息上，不必去别处找入口。
  实现为通用机制：工具结果声明 `user_action={type, platform...}` → Agent 层提升到进度载荷 →
  `ChatToolCallCard` 渲染可点击卡片。以后所有"需要用户点一下"的工具共用这一套。
- **长时/大面积作业面留给右侧「工作台」面板**：实时浏览器画面（看小钰操作发布页）、成片时间轴预览、多文件对照。
  **状态（2026-10-15 更新）：已实现**——通用工作台容器 + 可注册作业面已落地（首个作业面=**出片草稿完整时间轴**，
  另有文件预览 / 图片查看 / 图片编辑；见 [2026-10-15-right-workbench-and-video-draft.md](./2026-10-15-right-workbench-and-video-draft.md)
  与 modules/01 §11H）。预留复用件 `FilePreviewPanel` 已以 `fill` 模式接入文件作业面。
  其中「发布执行期实时画面流」仍为后续项（本次未做，属该计划 11H 之后的增量）。
>
> 依据：用户 2026-10-14 需求「先只把小红书全套链路跑通」「知识库区分本地/云端（不占云端容量）」
> 「未发布成品默认存用户本机草稿、可预览改进、审批后发布」。

## 0. 现状事实（勘察结论，决定方案形态）

| 事实 | 位置 | 对方案的影响 |
| --- | --- | --- |
| 分享链接解析：小红书**公开内容免登录可解析**（SSR 里的 `masterUrl`，已修转义还原） | `video_edit_tools/video_style_learn.py::resolve_video_urls` | 学**公开**内容不需要登录；登录只为「自己账号作品/收藏」与「发布」 |
| 视频号**必须真机微信**（分享页在非微信环境不请求视频流，UA 伪装无效） | 实测 | 视频号不进本计划；只能手机保存后上传 |
| 审批链路齐备：`tool_confirmation` 表 + `/tool-confirmations*` 路由 + `ToolConfirmationCard.vue` + 到期扫描任务 | `internal/model/tool_confirmation.py`、`knowledge_mcp_routes.py`、`ui/src/components/ToolConfirmationCard.vue` | 「审批弹窗发布」= 新增 `high_risk`/`always_confirm` 工具，**复用**既有确认流，不新建机制 |
| 文件引用 = `upload_file{key, storage_backend, size}`；解析取字节收敛在 `KnowledgeMediaExtractorService._download_to()`（`cos_service.download_file(key, path)`），下载分发另有 `RuntimeStorageProxy.get_file_url/download_file(backend=...)` | `internal/service/knowledge_media_extractor_service.py:163`、`storage/runtime_storage_service.py:187` | 本地库要在这**两个入口**加「desktop_local」分支，而不是在各调用点散改 |
| 桌面 bridge 已有本机文件能力：os worker `/file`（读写/patch + 写前快照）、`/snapshot`、`/exec`、`/system` | `api/scripts/os_automation_worker.py`、`desktop/bridge.js` | 「草稿存本机」不需要新造通道，走既有 `/file` 写；可回滚 |
| 桌面端 Electron 具备 `session.fromPartition('persist:xxx')`（登录态天然持久化） | `desktop/main.js` | 扫码登录窗口用**持久分区**实现，token 复用不需要自己造 cookie jar |
| 桌面端 worker 每次起新浏览器、无登录态复用 | `api/scripts/browser_automation_worker.py:112`（`chromium.launch(headless=True)` + `new_page()`） | 要新增「带登录态」的执行形态（见 A2/A5） |
| 知识库已有 `base_type`（板块媒体类型硬约束）、`settings` JSONB | `internal/model/knowledge.py` | 本地/云端是**另一个维度**（存储位置），单独加列，不复用 `base_type` |
| 容量统计与配额入口 | `knowledge_base_service` 配额校验 + `cos_service` 上传 | 本地库文件不计云端容量：配额统计按 `storage_backend` 过滤 |

## A. 小红书全套链路（先做）

### A1 登录态采集：桌面端扫码窗口 + 服务端加密存储

**交互**：用户在对话里说「学我小红书账号的风格 / 帮我发小红书」→ 小钰（或 UI）提示需要登录 →
点「打开登录」→ **桌面端弹出浏览器窗口**打开小红书登录页 → 用户手机扫码 → 检测到登录 cookie →
窗口自动关闭 → cookie 加密上报服务端 → 小钰继续。

| 项 | 设计 |
| --- | --- |
| 桌面端 | 新 IPC `platform:login`：`BrowserWindow({ webPreferences: { partition: 'persist:platform-xhs' } })`，`loadURL(login_url)`；轮询 `session.cookies.get({domain})` 检测 `web_session` 等关键 cookie；成功 → 读全部 cookie + localStorage → `POST /platform-sessions`（带账号 token）→ 关窗 |
| 分区命名 | `persist:platform-<key>`（key ∈ xhs/douyin/...），Electron 自动持久化在 userData → **同一台机器后续任务直接复用** |
| 服务端表 | `platform_session`：`id / owner_account_id / platform / cookies_encrypted / storage_state_encrypted / status(active|expired) / last_verified_at / expires_hint / created_at / updated_at`，唯一键 `(owner_account_id, platform)` |
| 加密 | 复用 `tool_credential_encryptor`（单一权威），**禁止明文入库**；列表接口只回脱敏信息（是否有登录、最后校验时间） |
| 失效检测 | 使用前先做一次轻量校验（拉一次「我的主页」或登录态接口）；失败 → 置 `expired` 并提示重新扫码（**不得静默降级为匿名抓取**） |
| 路由 | `GET /platform-sessions`（状态列表，脱敏）、`POST /platform-sessions`（桌面端上报，仅本账号）、`DELETE /platform-sessions/<platform>`（退出登录） |
| 小钰可见 | 工具 `platform_login`：返回「哪些平台已登录 / 需要登录时怎么操作」；未登录时给出**可执行指引**而非报错死路 |

### A2 用登录态抓「我的作品」

| 项 | 设计 |
| --- | --- |
| 执行位置 | **桌面端**（本机真实 IP + 真实 Chromium + 本机已有的 `persist:` 分区），经 bridge 新增 job：`platform_fetch`（worker 侧用 Playwright 带 `storage_state` 或复用分区） |
| 目标数据 | 作品列表（标题/发布时间/互动数/笔记 id）→ 详情（文案话题 + 视频直链 + 封面） |
| 与解析复用 | 详情页直链解析**复用** `resolve_video_urls`（小红书 SSR 已支持） |
| 入库 | 抓到的参考视频走既有 `store_uploaded_bytes`（用户上传语义 → 触发 L1/L2）→ 交给 `video_style_learn` 出画像 |
| 新工具 | `learn_my_platform_style(platform, limit)`：抓自己账号最近 N 条 → 入库 → 调 `video_style_learn` → 返回画像 id 与样本 |
| 失败语义 | 未登录 → 引导登录；登录失效 → 明确「需要重新扫码」；页面结构变化 → 如实报错并记录选择器（选择器走 admin 配置，不硬编码） |

### A3 学风格（既有能力，只需接线）

`video_style_learn` 已可用（本次真机验证：节奏 4.12s/镜头、9:16、-13.4 LUFS）。A2 产出的
`document_ids` 直接喂给它即可，**不新增风格学习实现**。

### A4 草稿：未发布成品默认落用户本机

| 项 | 设计 |
| --- | --- |
| 落库 | 新增 `platform_draft`：`id / owner_account_id / platform / title / caption / topics / cover_ref / local_path(本机) / device_id / artifact_ref(可选云端预览副本) / status(draft|approved|published|failed) / created_at` |
| 文件位置 | 成片默认**写用户本机**（`os_automation_worker /file` 写入用户指定目录，默认 `%USERPROFILE%/Documents/钰见我草稿/<日期>-<标题>.mp4`），服务端只存路径与元数据 |
| 预览 | 对话内预览走既有 `artifact`（本机成品回传时已带 artifact）；**不额外上传云端副本**（除非用户显式要求） |
| 改进 | 用户说「标题改一下 / 剪短点」→ 小钰改草稿记录并重出片（本机执行）→ 覆盖或新版本 |
| 离线语义 | 桌面离线时草稿不可预览/发布（如实提示「草稿在你电脑上，请打开桌面端」） |

### A5 发布：审批弹窗 → 带登录态执行

| 项 | 设计 |
| --- | --- |
| 工具 | `platform_publish(draft_id, platform, schedule_at?)`：`risk_level=high` 且**每次必确认**（对齐 `always_confirm_tool_names` 的语义：同意发 A 不等于同意发 B） |
| 审批 | 走既有 `ToolConfirmation`：弹窗展示「将要发布什么（标题/话题/封面/时长）+ 发到哪个账号」→ 用户确认 → 执行 |
| 执行 | 桌面端带 `persist:` 分区的发布页自动化：上传视频 → 填标题/正文/话题 → **停在「发布」按钮前**（默认半自动）；用户可在设置里开「确认后自动点发布」 |
| 结果 | 发布成功后回填草稿状态 + 平台链接（能拿到就回填）；失败如实报错（选择器/风控/需人工） |
| 风控与合规 | 明确告知：平台对自动化发布有限制，账号风险由用户决定（开关 + 文案说明）；限频（同一账号每日发布上限，默认 3） |

## B. 知识库本地 / 云端标识

### B1 数据模型

- `knowledge_base.storage_location`：`cloud`（默认）| `local`；迁移 + 索引。
- `upload_file.storage_backend` 复用既有列，新增取值 `desktop_local`；`key` 存**本机绝对路径**（不含盘符映射），
  另存 `device_id`（哪台设备）——**同一账号多设备时必须能判断文件在哪台机器上**（写入 `upload_file` 需扩展列或落 `settings`，倾向新增 `upload_file.device_id`，与 `desktop_device.device_id` 对齐）。
- 本地库**不写 COS**：上传路径改为「桌面端写入本机 → 上报路径/大小/hash → 服务端建 upload_file + document」。

### B2 路由（唯一入口，禁止散改）

| 入口 | 云端库 | 本地库 |
| --- | --- | --- |
| 上传（用户/小钰） | 既有 COS 链路 | bridge `/file` 写本机（走 `desktop_local` 后端） |
| 取字节（解析用） | `cos_service.download_file` | **按需从本机拉取**（bridge `/file` 读 → 临时文件），仅解析期存在服务端 |
| 取 URL（预览/播放） | 既有签名 URL | 本机 artifact 通道（对话内预览已支持）；跨设备不可用 → 如实提示 |
| 容量统计 | 计入云端配额 | **不计入**（本地库容量展示为「本机占用」） |
| 删除 | 删 COS 对象 | 删本机文件（走本机回收站，可恢复） |

### B3 小钰侧可见性（用户要求「小钰干活时也能读这个标识」）

- `list_knowledge_base_documents` / `search_knowledge_base` 的返回体加 `storage_location`；
- 剪辑/出片工具在取料时按位置选择通道（本地库 → 本机路径直接喂给本机 worker，**省一次上传下载**）；
- 检索（向量/关键词）不受影响：索引在服务端，素材字节位置对检索透明。

### B4 约束与风险（写进文档与提示词）

- 本地库 = **绑定设备**：桌面离线/换机器时不可用（提示语必须说清「在你的电脑上」）；
- 解析需要字节 → 解析期间会把文件临时拉到服务端（用户需知情；可在设置里关闭「本地库自动解析」）；
- 本地库不参与云端备份/跨端同步（这是用户选它的**目的**，不能偷偷上云）。

## C. 落地顺序与验收

| 阶段 | 内容 | 验收 |
| --- | --- | --- |
| A1 | 登录态：表 + 服务 + 路由 + 桌面扫码窗口 + `platform_login` 工具 | 桌面弹出登录窗 → 手机扫码 → 服务端状态变「已登录」；重启桌面端后仍可复用（分区持久化） |
| A2 | 抓自己作品 → 入库 → 出画像 | 真实账号跑一次 `learn_my_platform_style`，产出画像文档与样本 document_id |
| A5 | 草稿 + 审批发布（小红书） | 出片 → 本机草稿 → 对话预览 → 改标题 → 审批弹窗 → 发布成功（或停在发布前由用户点） |
| B1–B3 | 本地/云端知识库 | 建本地库 → 上传/出片落本机 → 小钰能读能引用 → 云端容量不增长 |
| 全量 | 回归 + 文档（`docs/prd/modules/01`、`02`、`docs/rbac.md` 如需） | 单测 + 真机端到端 |

**明确不做（本轮）**：抖音适配；视频号（无可用 web 登录态）；全自动无人值守发布（默认半自动）。

## 实测发现（写进文档避免重复踩）

1. **分享链接转义**：小红书把 URL 里的斜杠转义成 `/` 嵌进 SSR；正则要求字面 `http://`
   会一条都匹配不到（已修，见提交 `39efa97a`）。抖音/小红书类分享页都有此形态。
2. **Electron safeStorage 绑定应用身份**：用别的应用身份（默认 `Electron`）写出的 `credential.bin`，
   桌面端读不出来（表现为「已登录」却 `load()` 返回 null → 设备注册被跳过）。调试脚本必须
   `app.setName('yujianwo-desktop')` 再读写。
3. **前端会清桌面凭证**：`ui/src/utils/desktop-credential-sync.ts` 在 Web 侧 token 为空时调用
   `clearCredential()` → 删除桌面端 `credential.bin`。排查「桌面端突然不注册了」先看这条链路
   （这是设计行为：两端同属一个登录态）。
4. **端口占用会让新实例拒绝注册**（fail-loud，正确行为）：本机残留旧实例占 9876 时，
   新实例打印「本机能力桥启动失败：端口已被另一个桌面端实例占用，本次不注册设备凭据」。
   调试前先确认只有一个实例（`Get-NetTCPConnection -LocalPort 9876`）。

## 预览与编辑：外部服务下线 + 开源组件选型（2026-10-14）

**已做**：下线 kkfileview（用户侧零依赖，只有 admin 存储页的 iframe 在用），换成自研
`FilePreviewPanel.vue`（图片/音视频原生标签；docx/xlsx/pptx/pdf 走 `@vue-office/*`；
文本内联；旧格式给下载）。顺带消除一个**未鉴权 SSRF**（实测可用内部地址让它抓内网）。

**候选开源组件（GitHub 实测数据，2026-10-14）**——按「嵌入我们的 UI」还是「当工具后端」分：

| 场景 | 候选 | 星标 / 许可 | 接入方式 |
| --- | --- | --- | --- |
| 文档预览（只读） | `501351981/vue-office` | 5.7k / MIT | **已接入**（Vue 3 组件） |
| 文档/表格**编辑** | `dream-num/univer` | 22.6k / Apache-2.0 | 可嵌入 UI；另有 MCP server，可作为 Agent 工具 |
| PDF | `mozilla/pdf.js` | 54k / Apache-2.0 | 已由 vue-office 间接使用 |
| 图片编辑（PS 类） | `nhn/tui.image-editor`（7.7k / MIT）、`viliusle/miniPaint`（3.5k）、`fabricjs/fabric.js`（31.5k / MIT） | — | 浏览器侧交互修图（去水印/贴纸/裁剪的手动微调） |
| 视频编辑（剪映类） | `OpenCut-app/OpenCut`（94k / MIT）、`remotion-dev/remotion`（64k / 自定义许可，商用需注意） | — | OpenCut 可作可视化编辑器；Remotion 与「计划式出片」同构，可作模板化渲染后端 |
| 桌面视频剪辑 | `kdenlive`（5.8k / GPL）、`shotcut`（15.4k / GPL） | — | **GPL 不宜嵌进商业前端**，只能作为用户本机外部工具调用 |

**取向**：预览/编辑一律走**浏览器侧开源组件**（可主题化、可编程、能读本机文件）；
需要"整产品"的能力（如完整 Office 协同）才考虑服务端方案，且逐个核对许可与体积。
视频出片仍以既有 `video_finish`（ffmpeg 计划式）为主，Remotion/OpenCut 作为后续
"可视化编辑"与"模板化渲染"的候选，不替换现有单一权威链路。

## 风险

1. **平台风控**：自动化读取/发布可能触发验证码或封号 → 走桌面端真实环境、限频、失败如实报错；开关交用户。
2. **选择器/接口漂移**：发布页 DOM 变动频繁 → 选择器与接口路径走 admin 配置，失败信息可读，便于维护。
3. **登录态安全**：cookie 等价于账号 → 必须加密入库、脱敏展示、支持一键退出（`DELETE`）。
4. **本地库解析拉取**：大文件临时拉到服务端有成本 → 默认只对「用户显式要求解析」的素材拉取。
