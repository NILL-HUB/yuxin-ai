# 渲染异步化 + 渲染运行时依赖根治 + 云端渲染容器清理（2026-10-16）

**背景**：2026-10-16 桌面端完整链路联调暴露三处问题（详见 `docs/prd/modules/01-agent-tool-pool.md` §11H.4）：

1. **渲染同步阻塞**：`POST /video-drafts/<id>/render` 与 `video_render_draft` 工具都同步等待桌面端跑完
   （本次 62s），前端统一超时 100s——重素材/长片会先撞超时；并发渲染占 API 线程。
2. **渲染运行时依赖缺口**：`npm run dist` 的 `stage-render-runtime.js` 在源缺失时**静默跳过**
   composition-runtime（不阻断打包）→ 安装包只含 ffmpeg/ffprobe；dev 模式 `process.resourcesPath`
   又指向 Electron 自带目录 → 双缺口叠加，本次靠手动补 `node_modules/electron/dist/resources/`
   才跑通（治标、升级即丢）。
3. **云端渲染备用容器常驻**：`llmops-render-worker`（compose `profiles: ["cloud-render"]`，默认关）
   曾被 profile 启动过，靠 `restart: always` 随 Docker 自启至今——易误认为渲染在服务器执行。

## 方案

### A. 渲染异步化（提交即返回 + 状态轮询）

沿用 `video_edit_tasks.py` 既有范式（video_subtitle 已是「Celery 编排 → 桌面 bridge → 落库」）：

- `VideoDraftService` 拆分：`start_render`（校验 + 置 `rendering` + **派发 Celery** + 立即返回）
  / `execute_render`（原同步实现抽出，Celery 任务调用：`render_finish_plan` + 状态机落库 + 写后重查）。
- 新任务 `render_video_draft_task`（`internal/task/video_edit_tasks.py`，**默认 celery 队列**，与
  video_subtitle 同域同队列；`acks_late=True` + `reject_on_worker_lost=True`；`soft_time_limit=1800s`
  覆盖长片；**不重试**——渲染失败多为确定性（plan/素材/设备离线），失败即置 `failed` + 可读
  `last_error`，并经既有 `notify_video_edit_failed` 回告用户）。
- 路由：`POST .../render` 返回 `{draft: {status: "rendering", ...}, queued: true}`（HTTP 200）。
- 工具 `video_render_draft`：语义改为「已开始渲染（后台进行）→ 用 video_get_draft 查询进度」；
  保留 workbench 声明（打开工作台看进度）。
- 前端 `VideoDraftPanel.render()`：提交后**轮询** `GET /video-drafts/<id>`（4s 间隔，30 分钟上限，
  卸载清理）；`rendered` 停 + 成功提示，`failed` 停 + 错误提示。

### B. 渲染运行时依赖根治

- `desktop/render-runtime.js`：`resolveRuntimePaths` 支持 **`HYPERFRAMES_RUNTIME_DIR`** 覆盖
  runtimeDir（cliJsPath 随之）；`desktop/package.json` 的 `dev` 脚本内置
  `HYPERFRAMES_RUNTIME_DIR=./vendor/render-runtime`（cross-env，跨平台）。
- `desktop/vendor/render-runtime/` 成为**单一权威运行时目录**（打包 extraResources 与 dev 共用）：
  用本机已装好的 hyperframes@0.8.42 + win32 原生包 + ms-playwright Chromium 跑一次
  `npm run stage:render` 落地（来源步骤写进脚本头部注释）。
- `stage-render-runtime.js`：目标平台 win32 而 composition-runtime 源缺失 → **报错退出**
  （显式 `ALLOW_MISSING_RENDER_RUNTIME=1` 才允许产出降级包）——消灭"静默产出不可用安装包"。
- `scripts/check-packaging.js`：加 render-runtime 完整性断言（cli.js + browser + ffmpeg/ffprobe 四件）。
- 清理治标副本：删 `desktop/node_modules/electron/dist/resources/render-runtime/`（dev 改走 vendor）。
- main.js：prepareRenderWorker 后校验 cliJsPath 存在，缺失打显眼告警（带修复指引）。

### C. 云端渲染容器清理

`docker update --restart=no llmops-render-worker && docker stop llmops-render-worker`
（保留容器与镜像，一键可恢复：`docker start` 或 `--profile cloud-render up`）；compose 注释补
"曾用 profile 启动过的容器需先 `docker update --restart=no` 防随 Docker 自启"。

## 验收

- 后端：新任务注册 + 派发点单测；`start_render` 立即返回、任务置 `rendered`（mock bridge）。
- 前端：`vitest`（store/轮询逻辑可测部分）+ type-check。
- 桌面端：`node --test`（runtime override 用例 + stage 缺源报错用例）。
- 真机：起桌面端（`npm run dev`，运行时走 vendor）→ UI 点渲染 → **立即**转「渲染中」→ 轮询到
  「已渲染」+ 成片落成品库；打包侧 `npm run stage:render` 产出完整 vendor 运行时。
