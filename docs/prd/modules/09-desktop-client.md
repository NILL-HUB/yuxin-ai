# Windows 桌面客户端（设备 Agent 宿主壳）

> 更新日期：2026-09-19
> 定位：桌面客户端（子项目 A）已实现首版并完成 NSIS 打包验证；设备注册（登录即设备）已实现，"服务端 → 宿主机"链路已打通。
> 更新（2026-10-04）：手机端遥控 **P0 已落地**——设备管理（重命名/设默认/解绑）、会话级设备绑定（`conversation.desktop_device_id`）、设备定向推送房间、Web/手机设备列表页；设计见 [spec](../../superpowers/specs/2026-10-03-mobile-remote-control-multi-device-design.md)、计划见 [plan](../../superpowers/plans/2026-10-03-mobile-p0-device-list-and-binding.md)。
> 主文档：[architecture-design.md](../architecture-design.md)
> 相关模块：[08-os-automation.md](./08-os-automation.md)（宿主机 OS worker 服务端）｜ 设计规格：[2026-09-08-desktop-client-a-design.md](../../archive/superpowers-specs/2026-09-08-desktop-client-a-design.md)（已归档）｜ 执行计划：[2026-09-08-desktop-client-a-plan.md](../../archive/superpowers-plans/2026-09-08-desktop-client-a-plan.md)（已归档）

## 目标

面向普通用户的完整 Windows 桌面客户端：单 NSIS 安装包交付，Electron 主程序为唯一入口，内嵌完整 Web UI（免装 Python、免配环境），自动托管本机 Python worker（OS 文件/回收站/快照、浏览器自动化、计算机控制、本机渲染出片、唤醒词），带桌面原生体验（托盘/通知/开机自启/自动更新）与 safeStorage 凭证持久化。

不在本模块范围：手机→电脑下发任务的远程中枢长连接（WS 通道）仍为子项目 B（设备注册的**本地落地**已实现，见 §1c）。

## 架构

```text
Electron 主进程（desktop/main.js，唯一入口）
├─ server-config（server-config.js）
│     内置入口域名（可用 DESKTOP_ENTRY_ORIGIN 覆盖）→ GET <entry>/api/desktop-config
│     → { api_origin, api_prefix, app_name }（api_origin 优先取 admin 配置的桌面连接地址，未配置回退同源）
│     → 缓存 userData/server-config.json；失败用缓存/入口兜底
│     → preload 同步注入 window.__DESKTOP_CONFIG__（apiBase/socketUrl/...）
├─ worker-host（main.js 内）
│     spawn 单一 worker exe（PyInstaller: yujianwo-worker.exe，super 入口）
│     按子命令起 os(8765)/browser(8766)/computer(8767)/render(8768)；wake 按需启动
│     端口动态化：启动前探测可用端口，被占用（如与 Docker 容器映射冲突）自动顺延并互斥分配；
│     开发模式（无 exe）回退 python scripts/<worker>.py；退出通知 + 崩溃不自动拉起
├─ cua-driver-host（cua-driver-host.js）
│     解析 cua-driver 二进制 → spawn serve（后台计算机控制 daemon）→ 就绪探测；退出停 daemon
├─ device-registry（device-registry.js）
│     持久化稳定 device_id（userData/device-id）；登录后 POST /desktop/devices/register
│     上报 bridge_origin（默认 http://host.docker.internal:9876）+ 随机 bridge token
├─ 本地能力桥（bridge.js，127.0.0.1:9876）
│     /file /recycle /snapshot /exec → os worker；/browser → browser；/control → computer；
│     /render /artifact → render worker（本机出片与产物取回）
├─ 原生体验
│     单实例锁（requestSingleInstanceLock；再次启动唤回托盘窗口，不抢 worker 端口）
│     托盘 tray.js + assets/tray-icon.png（品牌印；关闭驻留/显示/真退出停 worker）
│     系统通知（worker 异常/更新可用）
│     开机自启 IPC（app.setLoginItemSettings）
│     自动更新 updater.js（electron-updater，publish.provider=generic，
│       url=https://openllm.cloud/desktop-updates）
├─ 凭证 credential-store.js
│     safeStorage（Windows DPAPI）加密存取 access_token（userData/credential.bin）
│     与 Web UI localStorage 双向同步
└─ BrowserWindow（loadFile resources/ui-dist/index.html；dev 模式连 Vite）
      renderer = 完整 Web UI（extraResources 携带的桌面版产物 ui-dist）
      API base = window.__DESKTOP_CONFIG__.apiBase（非 file:// origin）
      CORS：file:// 页面（Origin: null）请求远程 API 由主进程
            session.webRequest.onHeadersReceived 对配置的 apiOrigin 放宽 CORS 头
            （回显请求 Origin；不可用 ACAO:'*'，renderer 固定 credentials:'include'，
             通配符+凭据组合会被 Chromium 拦截）
```

## 关键实现

### 1. 单一 worker exe（worker_super）

- `api/scripts/worker_super.py`：argparse 子命令 `os|browser|computer|render|wake`（`parse_args` 的 `choices` 与 `_module_and_entry` 两处白名单），按白名单转发 `--host/--port` 到各 worker 模块 `main()`（替换 `sys.argv` 后调用，避免 worker 内 argparse 吃到自身不认识的参数）；`SystemExit` 包装保留退出码。
- PyInstaller spec `api/scripts/pyinstaller/worker.spec` 产出 `api/scripts/pyinstaller/dist/yujianwo-worker.exe`（hiddenimports 显式声明 5 个 worker 模块：os/browser/computer/render/wake）。
- computer worker 的 `pyautogui`/`Pillow` 依赖族经 spec 内 `collect_all` 显式打进 exe（worker 内为延迟 import，静态分析扫不到），使桌面端安装包开箱即可真正操作鼠标/键盘/截屏，无需用户额外装 Python 依赖。
- **UI 快速路径（2026-12-17）**：computer worker 新增 Windows 本机 UIA 快速路径 `ui_*`（`scripts.ui_fast_path`，见 [08-os-automation.md](./08-os-automation.md)「电脑控制：UIA 快速路径」）；`worker.spec` 以 `collect_all('uiautomation')` / `collect_all('comtypes')` 收集 UIA（含 `bin/UIAutomationClient*.dll`）与 pywin32 系列隐式导入，`api/requirements-workers.txt` 登记 `uiautomation==2.0.29; platform_system == "Windows"`。构建环境未安装时跳过、不阻断打包，运行时 `ui_*` 动作返回 `code=uia_unavailable`（不静默降级）。需重打 worker exe / 桌面端安装包后真机生效。
- worker 间 token 由主进程 `crypto.randomBytes` 生成注入 env；全部仅回环监听。
- 打包依赖：浏览器/唤醒词运行时二进制（Chromium/模型）不在 PyInstaller 内——浏览器 worker 依赖 `playwright` + `playwright install chromium`；唤醒词 worker 默认 `sherpa_kws`（模型随包 `resources/wake-models/`，见下方「唤醒引擎」），`vosk`/`openwakeword` 仅回退；缺失时设置页经 `wake:probe`（worker `WAKE_WORD_PROBE=1` 输出 JSON）显示「未就绪」原因，而不是开关打开后静默无反应。render worker 的运行时（Chromium/ffmpeg/ffprobe/Node 依赖）不走 PyInstaller，改由 `extraResources` 随包分发，见 §1a。
- **桌面浏览器驱动（2026-12-12 评估，不采用 CDP 迁移）**：继续使用 Playwright + 独立 Chromium；Electron 自带 Chromium + `webContents.debugger` 的 P5 迁移**废弃**。实测 0.1.56 安装包 666 MiB、`yujianwo-worker.exe` 337 MiB，其中 Playwright 103.6 MiB（占 worker 源 12.8%，`driver/node.exe` 88.3 MiB）；迁移安装包仅减约 35–45 MiB（5–7%），却会失去真实 Chrome 登录态/扩展、Firefox/WebKit、Playwright trace/video 等能力。未来若需减安装包，优先拆 `render-runtime`（699 MiB：chrome-headless-shell + ffmpeg/ffprobe + node_modules），而不是换浏览器驱动。
- **唤醒链路（2026-12-10 打通）**：worker 检测到唤醒词 → `POST http://127.0.0.1:<bridgePort>/wake`（bridge token 鉴权）→ 主进程把当前模式窗口拉到前台并广播 `desktop:wake` → 组件模式展开到对话并启动实时语音（`startLiveVoice`）；完整面板直接把 `voiceMode` 置 true。
- **唤醒引擎（2026-12-10 换 sherpa-onnx KWS）**：默认 `sherpa_kws`（中文离线关键词检测，模型随包 `resources/wake-models/kws/`：tokens + int8 encoder/decoder/joiner + 预生成 keywords.txt，约 5MB）；`vosk`（全量 ASR 子串匹配）与 `openwakeword`（仅英文）保留为回退。默认词「小钰小钰」；随包 keywords 含 小钰小钰 / 你好小钰 / 小钰 / 钰钰 四个候选，worker 只认设置里选中的那个。
- **声纹（2026-12-10）**：
  - 模型：sherpa-onnx speaker embedding（3D-Speaker CAM++ 中文，`resources/wake-models/speaker-campplus-zh-cn-16k.onnx`，约 27MB，192 维）。
  - 默认**关闭**：只有本机缓存了云端下发的向量时才校验；未录入时任何人说唤醒词都会唤醒。
  - 录入（仅桌面端）：设置页录 4s → 本机 worker 提取向量（`POST /enroll`）→ 前端 `PUT /account/voiceprint` 上传（服务端 Fernet 加密落 `account_voiceprint`）→ 回写本机缓存。
  - 多端同步：登录后 `GET /account/voiceprint/vector` 取向量 → `POST /cache` 写入本机（`userData/voiceprint.json`，0600）；模型/维度不一致时会提示重新录入。
  - 唤醒校验：命中后用最近 2.5s 音频本机提取向量，与缓存余弦相似度 ≥ 0.62（`WAKE_VOICEPRINT_THRESHOLD`）才回调；**音频不出设备**，云端只存向量。
  - 仅录入/同步时 worker 以 `WAKE_LISTEN=0` 启动（不占麦克风），空闲 60s 自动退出。
  - **内存（2026-12-10 实测）**：声纹模型惰性加载——未录入声纹的唤醒常驻 **约 53MB**（Python 进程口径）/ **71MB**（打包进程树）；录入后首次使用才加载 onnxruntime + 模型（**+63MB，合计约 116MB**），删除声纹即释放。有缓存时后台预加载，避免首次唤醒多等 1-2s。
>
> **历史注记**：早期版本此处提到 `PLAYWRIGHT_BROWSERS_PATH` / `WAKE_WORD_MODEL_DIR` 两个环境变量，但代码中并未读取它们；worker 各自解析的是 `BROWSER_AUTOMATION_*` 与 `WAKE_WORD_*`（keyword/endpoint/token/engine）系列变量。

### 1a. render worker（本机出片）

- **子命令**：`yujianwo-worker.exe render --port 8768`（默认端口 `render_worker.DEFAULT_PORT = 8768`；主进程如其余 worker 一样先探测可用端口，被占用自动顺延）。
- **职责**：在本机执行 HyperFrames 渲染（Node + Chromium + ffmpeg），把重负载算力从平台服务器转移到用户设备；平台服务器只处理轻量内容，成本可控。
- **桥路由**：`/render`（出片）、`/artifact`（取回产物字节）。
- **硬依赖**：`HYPERFRAMES_BROWSER_PATH` / `HYPERFRAMES_FFMPEG_PATH` / `HYPERFRAMES_FFPROBE_PATH`，缺一即返回可读错误（`RenderEnvironmentError`）。**浏览器必须是能响应 `--version` 的构建（chrome-headless-shell）**，Electron 自带 `chrome.exe` 不可替代。
- **Node 来源**：不要求用户安装 Node——`render-runtime.js` 的 `ensureCliShim` 在 `userData/render-runtime-bin/` 生成 `hyperframes.cmd`，用 `ELECTRON_RUN_AS_NODE=1` 把 Electron 内置 Node 包装为 CLI 入口（`HYPERFRAMES_CLI_BIN` 指向该 shim）。CLI 只接受单个可执行文件路径，故必须经 shim 两段式调用。
- **运行时分发**：Chromium / ffmpeg / ffprobe / `node_modules`（含裁剪到 win32 的 `onnxruntime-node`）由 `desktop/scripts/stage-render-runtime.js` 暂存到 `vendor/render-runtime/`，electron-builder `extraResources` 落到安装包 `resources/render-runtime/`。**源缺失时的三种去向（2026-10-19 定稿）**：① 目标目录**已有完整部件** → 直接**复用**（沿用上一轮 `MANIFEST.json` 的来源记录），不再要求每次都提供源——此前「必须每次提供源」导致 `npm run dist` 在 stage 步骤直接失败，而目标里明明躺着一份可用运行时；② 无源且目标残缺 → **报错终止**（避免静默产出"点了渲染就失败"的残废包，2026-10-16 治本）；③ 显式 `ALLOW_MISSING_RENDER_RUNTIME=1` 才允许跳过。半残的残留目录不算"可复用"（判据与 `_assertStagedRuntime` 一致：成对部件缺一即不算）。
- **回传**：产物写在用户设备临时目录（`hf-local-render-` 前缀），服务端经 bridge `/artifact` 取回后复用 `KnowledgeBaseService.store_render_output` 入库；取回即清理该临时目录，不留残渣。
- **安全**：仅接受 `Bearer RENDER_WORKER_TOKEN`（常量时间比对），未配置 token 直接拒绝启动；`/artifact` 只允许读取系统临时目录内 `hf-local-render-` 前缀路径，避免被当作任意文件读取端点。

### 1b. cua-driver 后台计算机控制托管

- `desktop/cua-driver-host.js`：`resolveCuaDriverExe` 依次探测 `CUA_DRIVER_EXE` → 安装包 `resources/cua-driver/` → `~/.cua-driver/packages/current` → `%LOCALAPPDATA%`；`startCuaDriver` 复用已运行 daemon 或 `spawn(exe, ['serve'])` 并轮询 `status` 至就绪；退出时 `stopCuaDriver`。未安装则静默跳过，worker 自动回退前台 pyautogui。
- 二进制随包分发：`desktop/scripts/stage-cua-driver.js` 把本机安装的 `cua-driver.exe` / `cua-driver-uia.exe` / `cua-cursor-theme.exe` 复制到 `desktop/vendor/cua-driver/`，electron-builder `extraResources` 落到 `resources/cua-driver/`；`npm run pack/dist` 前自动 stage（CI `desktop-build.yml` 先装 cua-driver 再打包）。
- worker 侧经 `COMPUTER_CONTROL_BACKEND=auto` 探测 daemon（`cua_driver_client.daemon_reachable()`）后选 cua 后端——后台定向控制，不抢焦点、不移动真实光标（回执 `delivery.mode=background`）。
- `cua_driver_client.py` 已加入 worker.spec `hiddenimports`，随单一 worker exe 分发。

### 1c. 登录即设备注册（打通服务端 → 宿主机链路）

- 背景：桌面端 worker/bridge token 由主进程随机生成，服务端静态 `DESKTOP_BRIDGE_*` 永远对不上；桌面端需主动上报。
- `desktop/device-registry.js`：
  - `loadOrCreateDeviceId({filePath})`：`userData/device-id` 持久化稳定设备标识（首启生成 UUID）。
  - `resolveBridgePublicOrigin`：桥的对外地址；默认 `http://host.docker.internal:9876`（Bridge 仅监听 `127.0.0.1`，容器经 `host.docker.internal` 可达宿主回环，已实测），可用 `DESKTOP_BRIDGE_PUBLIC_ORIGIN` 覆盖。
  - `registerDevice(...)`：`POST {apiBase}/desktop/devices/register`，Bearer = 登录 access_token，body `{device_id, bridge_origin, bridge_token, name, platform, os_name, os_version, arch, client_version}`。
  - `resolveSystemInfo({appVersion})`：主进程上报系统明细。`process.platform` 只是 `win32/darwin/linux`，**不是**位数或系统版本；Windows 看构建号（≥22000 为 11），并按发布版本映射成用户认得的 **22H2/23H2/24H2/25H2**（不展示内核构建号），输出 `os_name/os_version/arch/client_version`。注册入参与 HTTP 载荷统一使用 camelCase，由 `registerDevice` 在请求边界转 snake_case（两处混用命名曾导致 `arch` 落库、其余三项静默为空，2026-11-24 实测修复）。
- `main.js`：`app.whenReady` 内记录 `bridgeAccessInfo` 并尝试注册；`desktop:set-credential`（登录同步）与新增 `desktop:register-device` IPC 均触发注册（凭证落盘后再注册，避免竞态）。
- **设备心跳（2026-09-30，2026-11-22 补自愈）**：`main.js` 启动 `setInterval`，每 60s（`DEVICE_HEARTBEAT_INTERVAL_MS`）复用 `registerDevice` 上报一次以刷新服务端 `last_seen_at`；登出（`desktop:clear-credential`）与退出（`before-quit`）时停止。心跳是「设备在线」的唯一凭据——没有心跳，服务端无法区分设备是在线还是已关机。
  **首次注册失败也启动心跳（2026-11-22 实测缺口）**：原实现只在注册**成功**后启动定时器，若客户端恰好在服务端重启窗口内启动（首次注册 5xx/超时/桥未绑定/server-config 未就绪），之后**再无任何重试**——设备 `last_seen_at` 永久停在旧值，本机能力持续不可用，只能靠用户手动重启客户端恢复。现在除「无登录凭证 / 凭证失效（需用户重新登录）」外，所有失败路径都启动心跳由 60s 定时器接手重试。
- UI：`desktop-credential-sync.ts` 在 `setCredential` 成功后调用 `registerDevice()`（可选桥方法）。
- 服务端：`desktop_device` 表 + `DesktopDeviceService`（幂等 UPSERT / 按账号解析默认在线设备 / list / revoke）+ `resolve_desktop_bridge(account_id, purpose)`；工具层（os_* / computer_action / 渲染 / 浏览器自动化）统一经该解析器取 bridge，静态配置回退。详见 [08-os-automation.md](./08-os-automation.md) 与 [product-vision.md §4.1](../product-vision.md)。
- **设备/登录明细（2026-11-24）**：`desktop_device` 增加 `os_name/os_version/arch/client_version`（迁移 `06497bce2b9b`，注册与心跳合并写入，空值保留旧值）；展示层 `desktopDeviceSummary()` 组合为「Windows 11 25H2 · x64 · v0.1.50」，`last_seen_at` 按 naive UTC 解析后本地化展示。账号会话/登录历史由 `internal/service/user_agent_parser.py` 单权威解析 UA（浏览器 Edge/Chrome/Safari/Firefox、系统 Windows/macOS/Android/iOS、Android 机型），`AccountService` 注入 `client_kind/browser/os/device_model`，两个响应 schema 显式声明这四个字段（marshmallow 是白名单，漏声明即静默丢字段）。Windows UA 只有 `NT 10.0`，浏览器会话不臆测 10/11 与发布版本，精确信息仅由桌面端主进程上报。
- **物理机器身份 `machine_key`（2026-12-03，迁移 `z6a7b8c9d0e1`）**：`device_id` 存在客户端 userData（生产版与 Dev 版、重装后都不同），同一台机器会注册成多条「设备」。新增 `desktop_device.machine_key`（归一化的主机名+平台+架构）作为**物理机器身份**，与 `device_id` 分离：
  - **注册收敛**：新 `device_id` 注册时，同账号同 `machine_key` 的旧行标记 `revoked` 并取消默认（不删行——历史会话/定时任务仍按 `device_id` 归属）；避免「同名两台、版本一旧一新」。
  - **解析回退**：`resolve_bridge_for` / `resolve_active_device` / `device_bindable` 在旧 `device_id` 已解绑但同机身份在线时回退到在线行（**只允许同机**，`machine_key` 为空的历史行不回退）。
  - **设备列表默认隐藏已解绑行**：`GET /desktop/devices` 默认 `status != revoked`，`?include_revoked=1` 仅供排障；解绑是删除动作，列表里再留一条「已解绑 + 解绑按钮」即「解绑了还在」。
  - **会话在线态单一权威**：`GET /conversations/placements` 每条位置新增 `online`（按 `machine_key` 归并计算）与 `machine_key`；组件会话分组、移动端会话提示、移动端聊天设备徽标**只读该字段**，禁止再用设备列表按 `device_id` 自行比对（否则旧 `device_id` 的整组会话会被误标「离线 · 历史可看」，2026-12-03 实测 80 条会话）。
- **设备租约（2026-09-30）**：`resolve_bridge` 在 `status = online` 之外，还要求 `last_seen_at` 落在 `DEVICE_ONLINE_TTL_SECONDS`（**300s**）内；`list_devices` 返回的 `status` 为**读时计算**（`_effective_status`，心跳超期显示 `offline`，不写库）。修复「`status` 由注册直接置位、无心跳维持」导致设备关机后仍被判在线、任务被派给死设备的主链路缺陷。约束：TTL 必须显著大于客户端心跳间隔（心跳 60s，当前取 5 倍），改动需两端同步核对。

- **兼容性**：旧版客户端（无心跳）在服务端升级后，注册满 TTL 即被判离线，本机操作将回退静态配置或返回明确错误；服务端与客户端需同批升级。
- `browser_action` 已接入 `resolve_desktop_bridge`（按账号动态解析在线设备）并已在
  `assistant_agent_service` 挂载（`requester=account_id`），不再依赖静态 env 才能可用；
  未注册设备时回退 `BROWSER_AUTOMATION_URL/TOKEN` 并返回明确错误（默认关闭）。
  （2026-09-25 修复：`local_render_runner.py` 曾把「`browser_action` 仅读静态 env」记为已知断链，现已消除。）

### 1d. 设备管理与会话级设备绑定（P0，2026-10-04 落地）

- **设备管理接口**：`PATCH /desktop/devices/<device_id>`（重命名 / 设为默认；缺字段拒绝；设默认同账号互斥、已解绑设备禁止设默认）→ `DesktopDeviceService.update_device`。
- **会话级设备绑定**：`conversation.desktop_device_id`（迁移 `b7c8d9e0f1a2`）记录该会话的执行设备；`POST /assistant-agent/chat` 的 `device_id` 语义：**缺省/None=不改动、空串=解绑、非空=绑定**（绑定校验归属；离线可绑、已解绑拒绝）。绑定值在 `assistant_agent_service._build_assistant_runtime_tools` 的**唯一注入点**透传给走设备 bridge 的工具（os_file_task / os_snapshot / os_terminal / os_recycle_bin / computer_action / browser_action）。
- **按设备解析 bridge**：`resolve_desktop_bridge(account_id, device_id=...)` 指定设备时只解析该设备（归属 + 心跳租约，与 `resolve_bridge` 同口径），**不命中不回退静态配置**（避免静默换机执行），并以 `resolve_unavailable_message` 返回「指定的设备不可用」统一文案。
- **设备定向推送**：Socket.IO 房间 `device:<device_id>`（`subscribe_device_notification`，订阅前校验归属）；设备注册「非在线→在线」跃迁与吊销广播 `device_status_changed`（心跳不广播，避免 60s 噪音）。
- **前端**：设备管理已收纳到「设置中心 → 我的设备」（`DeviceListPanel`，在线态/重命名/设默认/解绑/使用此设备）；侧边栏不再单独占「我的设备」入口，旧 `/devices` 路由兼容跳转到 `?settings=account&tab=myDevices`。「使用此设备」→ `/home?device_id=…` → 发送时随 `/assistant-agent/chat` 透传。
- **手机壳构建链**：`mobile/` 补齐 `typescript` 依赖（`capacitor.config.ts` 需要），`cap sync` 可通过；APK/模拟器验证走 CI（`.github/workflows/mobile-build.yml`）。

### 1e. 设备网关：云端 → 设备常驻下行通道（P1，2026-10-04 落地）

解决 bridge 在 NAT 后面、公网不可达的问题（此前直连依赖 `host.docker.internal`，仅同机 Docker 可用）。

- **桌面端**（`desktop/device-gateway.js`）：注册成功后建立到云端 Socket.IO `/device` 命名空间的常驻连接，鉴权 `device_id + bridge_token`（复用注册凭证，吊销即失效）；自管指数退避重连（1s→60s）、30s `device_ping` 续期；收到 `device_dispatch` 后按白名单调本地 bridge（`127.0.0.1:<port><purpose>`），再经 HTTP `POST /desktop/gateway/result` 回传（上行无 NAT 问题）。
- **服务端**：`device_gateway_handlers.py`（connect/断开/ping，Redis 键 `device-link:<id>` 标记可下发性，TTL 180s）、`DeviceGatewayService`（`is_online` / `call_device` 经 RedisManager 广播下发 + 按 `request_id` 订阅等待，多 worker 下靠 Redis pub/sub 关联回发起进程 / `publish_result`）、`POST /desktop/gateway/result`（设备 Bearer 鉴权）。
- **路由模式**：`desktop_client_config.gateway_mode`（admin 配置，env `DESKTOP_GATEWAY_MODE` 兜底，**默认 off 零行为变化**）：`prefer`=网关优先（公网部署推荐；一旦下发即最终结果，绝不回退直连防重复执行）；`fallback`=直连仅网络类失败（OSError）且链路在线时经网关重试一次。
- **边界**：网关路由仅对**已绑定设备**的调用生效（网关按 device_id 路由）；未绑定设备的自动解析调用仍走直连。2026-11-01 起聊天/应用/定时任务统一注入 `ExecutionTarget`，云端会话不再触发未绑定设备的自动解析（见 §1e.1）。
- 测试：服务端 19 例（服务/处理器/路由/配置）+ 工具路由 7 例 + 桌面端 9 例；真机冒烟清单（启动桌面端 → Redis 出现 `device-link:*` → 服务端 `call_device` 收到回传）待执行。
- **系统推送（个推为主、友盟为辅）服务端骨架已落地（2026-10-04）**：`push_config`（凭证 Fernet 加密/掩码）+ Provider 适配器与主备自动切换（个推 auth SHA256 签名、token 缓存与 10001 被动刷新；友盟 MD5 签名 unicast）+ 令牌注册接口（`POST /push/devices/register|unregister`）+ 调度结果事件接线（`schedule_execution_service._push_notification`）；admin 入口 `GET/PUT /admin/push-config` 与 `/test` 联调。移动端双 SDK 集成与厂商资质（企业认证/App 备案/软著）并行推进；admin 前端配置页 `/admin/push-config` 已落地（含联调测试）。新表需重启 `llmops-api`（或 `alembic upgrade head`）后生效。

### 1e.1 执行目标（ExecutionTarget，2026-11-01 落地）

**产品语义**：Web/手机未选设备 = 云端；显式选设备或桌面客户端 = 设备。云端只执行云端能力（浏览器走容器 worker），本机文件/终端/GUI 必须显式选设备，系统**不再猜默认设备**。

- **唯一事实源**：`conversation.desktop_device_id`（NULL=cloud，非空=device）→ `ExecutionTarget`（`internal/entity/execution_target_entity.py`）。
- **注入点**：`AssistantAgentService.chat()` 从会话派生目标并写入 `AgentConfig.execution_target`；`FunctionCallAgent._tools_node` 在每次工具调用期间写入 `execution_target_context`，工具及其调用的服务统一读取（含 `run_in_app_context` 线程复制）。
- **解析策略**：`resolve_desktop_bridge` 在 cloud 目标且未显式指定资源设备时直接返回 None；device 目标只解析该设备，离线不回退。`resolve_direct_worker` 在 cloud 目标下仅允许 `/browser`（容器 `BROWSER_AUTOMATION_URL/TOKEN`）；`/exec`、`/control`、`/file` 等返回 `device_required` + `hard_stop`，由 Agent 循环立即停止。
- **应用执行**：App Runtime / OpenAPI / 微信入站没有会话级设备选择，统一按 cloud 执行；桌面客户端仍由前端自动携带本机 device_id。
- **工具装配过滤**：云端会话在装配阶段就整池剔除「本地工具集」（`sub_pool_definition(pool_type='tool', name='local_device')` + `tool_sub_pool_member`，14 个 `os_*` / `video_deconstruct` / `computer_action`），模型看不到本机工具，不会误选后报 `device_required` 停摆；设备执行保持全量。入口是 `internal/service/tool_sub_pool_service.py` 的 `filter_tools_for_execution_target`（App 装配与助手主链路/按需挂载共用，详见[01 模块 §8.4.6](01-agent-tool-pool.md)）。
- **会话位置切换**：`GET/PATCH /conversations/<id>/execution-target`（cloud / device，PATCH 校验设备归属，离线可先绑定）；Web 首页输入区上方提供执行位置 chip + 选择器（`ExecutionLocationChip.vue`），默认云端，桌面客户端默认本机。
- **定时任务**：`schedule_task.desktop_device_id`（迁移 `f7e8d9c0b1a2`，NULL=cloud）；创建/更新向导可选云端或设备，执行时写入独立会话的 `desktop_device_id`，与聊天共用同一 ExecutionTarget 解析；未选择设备时本机类工具明确报 `device_required`。
- **异步设备任务**：`video_subtitle` / `video_render_draft` 等派发时携带当前 device_id，Celery 任务内用 `run_with_device_context` 恢复目标，避免后台线程丢失选择；云端会话在派发前即被 `device_target_or_error` 拦截。
- **非 Agent 后台调用**（纯渲染/发布/本地库独立链路）未注入目标时保留 legacy「默认设备」行为，避免误伤；从 Agent 工具触发的同步调用已随 contextvar 收口。


### 1f. 审批中心（阶段 1/2a/2b 已落地：可看可决可通知 + 挂起-复活）

- **背景**：审批后端链路本就可用（`GET /tool-confirmations?status=pending&current_page=1&page_size=20`、`POST /tool-confirmations/<id>/confirm|cancel`），
  Agent 的 `_wait_for_confirmation` 轮询该表 status；缺的是通知、来源上下文、兜底扫描与独立入口。
  列表接口**已分页**（`current_page` / `page_size`，`page_size` 上限 50，返回 `{items,total}`）——审批历史持续累积，不再一次性返回全量。
- **落地点**：`ToolConfirmation` 增 `conversation_id/message_id/expires_at`（迁移 `f5a6b7c8d9e0`）；
  创建即通知（WS `tool_confirmation_required` + 系统推送，深链 `/approvals?confirmation_id=…`）；
  决议通知（WS `tool_confirmation_resolved`，多端收起）；兜底扫描 `scan_stale_confirmations`
  （beat 每小时 20 分，到期未决**只取消、绝不自动继续**）；前端 `/approvals` 审批中心页（确认/取消/深链高亮）。
- **阶段 2a 已落地（默认惰性，`eda1daf9`）**：复活轨道全量接线——`resume_context {suspended, thread_id, user_query}` 落库（迁移 `0f1e2d3c4b5a`）、预授权续跑（`ApprovalResumeService` 重入 `chat()` + `pre_authorized_tools`）、双保险开关 `approval_suspend_resume`（admin 配置优先、env 兜底、默认关）。
- **阶段 2b 已落地（2026-10-10，开关开启时生效）**：等待窗口收窄为 30s 短宽限；宽限内未决 → `mark_confirmation_suspended` 登记 `resume_context.suspended=True`（登记前重读状态收口竞态：用户已确认则就地执行，绝不「已确认又被挂起」）→ **结束本轮**（`_tools_after_condition` 条件边直达 END；当前与本批剩余未决 `tool_calls` 以 ToolMessage 闭合，避免悬空 tool_calls；进度行 `pending/reason=suspended`，用户可见暂停说明 + AGENT_END）。用户确认后由 2a 复活轨道以预授权续跑（`merge_authorized_tools` 按 `@{task_id}` 轮次作用域登记，不跨轮残留、不再重复弹卡）。开关关闭时逐字节保持原行为（600s 阻塞 + 超时安全默认取消并继续）。
- **启用清单（原子推进）**：**无需 DB 迁移**（审批线迁移已应用到 head，开关存 `global_control_config` 单行 JSONB，加键即用）→ 在 admin `/admin/global-control-config` 的「审批挂起-复活」卡片打开（已注册进配置白名单，保存即时生效、无需重启；建议同时开「会话 Checkpoint」获得"不重放已完成工具"续跑）；真机全链路（挂起→推送→手机确认→复活）验证待做。见 [计划](../../superpowers/plans/2026-10-04-approval-center-stage1.md)「阶段 2b 落地记录」。

### 2. 服务器地址注入（server-config + /api/desktop-config）

- 后端 `GET /desktop-config`（公开、无鉴权）：返回 `{ app_name, api_origin, api_prefix }`。
  `api_origin` 优先取 admin 配置的"桌面客户端连接地址"（`desktop_client_config` 表单行 JSONB，
  见 `api/internal/service/desktop_client_config_service.py`），未配置时回退请求同源
  `{scheme}://{host}`；DB 异常时同样回退同源（引导入口不得 500）。
- admin 端维护该配置：`GET/PUT /admin/desktop-client-config`（`system_config:manage` 权限，
  UI 入口并入「全局控制配置」页面（`/admin/global-control-config`，`GlobalControlConfigView.vue` 的「桌面客户端连接」分组，
  数据/接口仍走 `admin-desktop-client-config` service）。开发环境配本地地址、生产环境换域名，桌面端启动自动跟随。
- `desktop/server-config.js` `loadServerConfig`：fetch 入口 → 校验 data.api_origin → 写 userData 缓存；失败读缓存；无缓存用入口兜底。
  入口域名由 `resolveDefaultEntryOrigin`（`desktop/server-config.js`）按优先级解析：
  显式 `DESKTOP_ENTRY_ORIGIN` > **开发版安装包**（应用名含 `Dev` 标识，如 `yujianwo-desktop-dev`，
  连 `http://127.0.0.1`）> 生产 `https://yjwai.cn`。开发版判定让「开发版连本地、生产版连生产」
  无需任何环境变量，两版同机共存时各连各的后端。
- 注入链路：preload `ipcRenderer.sendSync('desktop:get-config-sync')` → `window.__DESKTOP_CONFIG__`；运行中刷新经 `desktop:config-changed` 事件 + `onDesktopConfigChanged` 订阅。
- UI 侧 `resolveEndpointResolution`：desktop override（`window.__DESKTOP_CONFIG__`）优先级最高 > `VITE_API_PREFIX` > `location.origin`。
- 桌面环境（有 `window.__DESKTOP_CONFIG__`）路由用 hash history（`createWebHashHistory`），file 协议刷新/深链不依赖服务器 rewrite。

### 3. 凭证持久化（safeStorage）

- `desktop/credential-store.js` `createCredentialStore`：`encryptString` 写 `userData/credential.bin`；`save/load/clear` 返回布尔/null。
- IPC：`desktop:get/set/clear-credential`。UI `credential` store（`ui/src/shared/stores/credential.ts`）在 update/clear 时经 `desktop-credential-sync.ts` 双向同步；应用启动、首次路由守卫 `restoreCredentialFromDesktop()` 在 localStorage 无凭证但主进程有 token 时回填（回填视为长有效期）。
- 安全：safeStorage 不可用（Windows 罕见）时降级为不持久化。

### 4. UI 侧（Vue 复用）

- `window.__DESKTOP_CONFIG__` 仅在 preload 存在时注入，Web 部署完全无感。
- 桌面版产物用相对路径（`base: './'` + `dist-desktop/`，`vite build --mode desktop`）——`loadFile` 的 `file://` 协议下 `/assets/*` 绝对路径会解析到磁盘根而白屏；Web 构建（`vite build`，`dist/`）保持绝对路径不变。
- **桌面客户端设置页**（`ui/src/user/components/DesktopClientPanel.vue`，设置弹窗「桌面客户端」页签，仅 Electron 壳内可见）：
  - 通用：开机自启、检查更新（含更新流程状态文案）
  - 语音唤醒：开关 + 唤醒词（默认「小钰小钰」）+ 就绪状态（引擎/模型缺失时给出原因）
  - 平台账号：**只读登录态 + 退出登录**；登录入口只在对话中按需出现（`platform_login` 工具 → `user_action` → 对话内动作卡片弹出扫码窗口），设置页不再提供「打开登录」
  - 诊断（默认折叠）：worker 进程/版本/pid
  - 历史：2026-12-10 前这些内容以「本地设备」调试卡片内嵌在首页输入框上方（含 worker pid 与「打开登录」按钮），按生产标准迁入设置页。
- **产物下载（2026-12-10）**：对话产物/附件的「下载」统一走
  `ui/src/shared/utils/download-artifact.ts`——桌面端经 `desktop:save-file` 弹系统
  「另存为」（默认「下载」目录 + 从产物名/URL 推导的可读文件名），主进程流式写盘
  （先 `.part` 再改名，失败不留半截文件，进度经 `desktop:save-progress` 回传）；
  Web 端优先用 **File System Access API**（Chromium）：`showSaveFilePicker` 让用户
  选择保存位置，再把响应流写入（大文件不进内存）；不支持的浏览器回退为
  「先 fetch blob → `<a download=文件名>`」（跨域直链的 download 属性会被浏览器忽略，
  直接点会得到一串哈希文件名），>256MB 回退浏览器原生下载。产物卡片不再用
  `target=_blank` 直链打开。
- `desktopApi` 桥经 contextBridge 暴露；`platformSessions / wakeStatus / wakeEnable / wakeDisable / wakeConfigure / wakeProbe / onWake` 见 `desktop/preload.js`。

### 4.1 平台扫码登录窗口（判据与收敛）

`platform:login` IPC → `main.js::openPlatformLoginWindow`，在 `persist:platform-<key>` 分区里打开平台登录页，
轮询「是否还在登录页」并在通过**实证校验**后把 cookie + localStorage 上传为 `platform_session.storage_state`。
判据以 `platform-works.js` 的纯函数为单一权威，`desktop/test/platform-login.test.js` 锁语义：

| 函数 | 语义 | 关键约束 |
|---|---|---|
| `isLoginUrl(url)` | URL 是否在登录页（`/login` `/signin` `/passport`） | **不用 cookie 判定**（平台未登录也下发访客 cookie） |
| `isRiskControlUrl(url)` | 平台风控/验证码页（`captcha` / `website-login` / `verify`） | 小红书反复访问 `user/profile/me` 会 302 到 `website-login/captcha`；它不含 `/login`，**必须判为未完成**，否则误判成功上传无效 cookie |
| `isLoginStateResolved(state)` | 登录页之外且无二维码/登录表单 = 可进入实证校验 | 风控页返回 false，继续等用户过验证码 |

`main.js` 侧的三个收敛点（2026-12-10 修复，此前全部缺失）：

- **判定方向**：实证校验写 `if (isLoginStateResolved(state)) return true`。历史 bug 写成取反，
  作品页正常（已登录）时被判失败 → 遍历完候选 `return false` → 登录窗口永不结束（实测 3 分钟转圈）。
- **单页超时**：校验 probe 的 `loadURL` 限时 10s（风控页/长连接不触发 `did-finish-load`，会永久挂住）；
  登录页自身 `loadURL` 限时 15s。
- **总超时 + 冷却**：轮询用 `DEFAULT_LOGIN_TIMEOUT_MS`（5 分钟）收敛为 `reason=timeout` 并关窗，
  超时文案提示「页面要求安全验证时在窗口中完成」；实证校验失败后 15s 内不再 probe
  （2s 一轮反复开窗访问作品页正是触发平台风控的原因）。

## 环境变量与配置

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `DESKTOP_ENTRY_ORIGIN` | 未设时按应用名解析：开发版 `http://127.0.0.1`，生产版 `https://yjwai.cn` | 入口域名，用于首次拉取 desktop-config；显式设置时优先级最高 |
| `DESKTOP_PYTHON` | `python` | 开发模式 worker 解释器 |
| `OS_AUTOMATION_PORT` / `BROWSER_AUTOMATION_PORT` / `COMPUTER_CONTROL_PORT` / `RENDER_WORKER_PORT` | 8765 / 8766 / 8767 / 8768 | worker 监听端口（dev 覆盖用）；被占用时自动顺延到空闲端口，bridge 同步使用实际端口 |
| `DESKTOP_BRIDGE_PORT` | 9876 | 本地能力桥端口 |
| `WAKE_WORD_ENGINE` | `sherpa_kws` | 唤醒引擎（`sherpa_kws` / `vosk` / `openwakeword`） |
| `WAKE_WORD_KEYWORD` | `小钰小钰` | 唤醒词（须在随包 keywords 候选内） |
| `WAKE_KWS_DIR` / `WAKE_KWS_KEYWORDS_FILE` | 自动指向 `resources/wake-models/kws` | KWS 模型与关键词文件 |
| `WAKE_VOICEPRINT_MODEL` | 自动指向 `resources/wake-models/speaker-campplus-zh-cn-16k.onnx` | 声纹模型 |
| `WAKE_VOICEPRINT_CACHE` | `userData/voiceprint.json` | 本机声纹缓存（云端下发） |
| `WAKE_VOICEPRINT_THRESHOLD` | 0.62 | 声纹通过阈值（余弦） |
| `WAKE_HTTP_PORT` / `WAKE_HTTP_TOKEN` | 8791（占用自动顺延）/ 随机 | worker 内声纹接口（仅本机，token 鉴权） |
| `WAKE_LISTEN` | 1 | 0=只提供声纹接口、不打开麦克风 |
| `DESKTOP_BRIDGE_PUBLIC_ORIGIN` | `http://host.docker.internal:<bridgePort>` | 上报服务端的桥对外地址；裸机（非容器）服务端可设为 `http://127.0.0.1:<bridgePort>` |
| `DESKTOP_DEVICE_NAME` | 主机名 | 设备展示名（注册时上报） |
| `CUA_DRIVER_EXE` | 自动探测 | cua-driver 可执行文件路径（未设则探测安装包/用户目录/PATH） |
| `COMPUTER_CONTROL_BACKEND` | `auto` | computer worker 后端：auto（daemon 可达则 cua，否则 pyautogui）/ cua / pyautogui |
| `VITE_DEV_SERVER_URL` | — | dev 模式连 Vite dev server（标准端口 3000，对应 `docker/ui-dev`；`desktop/package.json` 的 `dev` script 已对齐） |

## 构建与分发

- UI 桌面版构建：`cd ui && npm run build:desktop`（`vite build --mode desktop`，`base:'./'`，产物 `ui/dist-desktop/`）；Web 部署仍用 `npm run build`（绝对路径 `dist/`），两者互不覆盖。
- **桌面产物不含管理端页面**：`vite.config.ts` 在 desktop 模式下用 alias 正则把 `@/admin/**` 指向占位模块，安装包不携带 `/admin` 页面、表单与配置界面（实测 Admin 页面 chunk 25 → 0，产物 31 MB → 29 MB；仅保留 < 1 KB 的 admin-auth 与共享商店只读接口）；运行时路由守卫把 `/admin*` 重定向到 `/home`，`desktop/scripts/check-packaging.js` 校验产物不得出现 ≥2 KB 的 admin chunk。管理后台走浏览器 Web 入口。需要临时保留时设 `VITE_DESKTOP_KEEP_ADMIN=1` 再构建。详见 [前端源码三端分区规范](../frontend-source-layout.md) 阶段 3。
- Worker exe（已装 PyInstaller 时）：`cd api/scripts/pyinstaller && pyinstaller --clean --noconfirm worker.spec`（版本资源读取 `desktop/package.json`，FileDescription=「小钰 · 本机能力服务」）。
- 图标资源：矢量母版 `desktop/assets/brand/logo-seal.svg` + 生成物；改品牌图形后执行 `cd desktop && npm run gen:icons`（依赖 `vendor/render-runtime/chrome-headless-shell`，先 `npm run stage:render`），产物提交入库。
- NSIS 安装包：`cd desktop && npm run dist`（自动先跑 `build:ui`、`check:packaging`、`stage:cua` 把 cua-driver 二进制 stage 到 `desktop/vendor/cua-driver/`、`stage:render` 把渲染运行时（`scripts/stage-render-runtime.js`，源目录 `RENDER_RUNTIME_SOURCE_DIR` 提供时按其重暂存、未提供时复用目标目录里已有的完整部件）stage 到 `desktop/vendor/render-runtime/`；electron-builder 输出固定 `desktop/dist-nsis/`；`extraResources` 携带 `ui-dist`、`yujianwo-worker.exe`、`cua-driver/` 与 `render-runtime/`）。
- 打包环境变量（NSIS 资源下载失败时）：`ELECTRON_BUILDER_BINARIES_MIRROR=https://npmmirror.com/mirrors/electron-builder-binaries/`。
- **开发版安装包（与生产版共存）**：`cd desktop && npm run dist:dev` 产出「钰见我 Dev Setup <version>.exe」，
  通过 `--config.productName="钰见我 Dev"` / `--config.appId=ai.yujianwo.desktop.dev` /
  `--config.extraMetadata.name=yujianwo-desktop-dev` 三者与生产版隔离——安装目录
  （`%LOCALAPPDATA%\Programs\yujianwo-desktop-dev`）、userData（`%APPDATA%\yujianwo-desktop-dev`）、
  单实例锁互不影响，可同时运行；本机 worker 端口自动顺延（实测两版各占 4 个连续端口）。
  `dist:dev` 与 `dist` 一样先跑 `build:ui`（2026-12-10 补齐：此前跳过 UI 构建，是「为了带上新 UI 而误用
  `npm run dist`」的诱因）。
- **包标识决定连哪个后端（铁律，2026-12-10 实测事故）**：`server-config.js::resolveDefaultEntryOrigin`
  按**应用名**判定——`yujianwo-desktop`（生产「钰见我」）→ 内置入口 `https://yjwai.cn`；`yujianwo-desktop-dev`
  （「钰见我 Dev」）→ `http://127.0.0.1`；随后各自读自己 userData 下的 `server-config.json` 缓存
  （生产目录缓存 `https://yjwai.cn`、开发目录缓存 `http://127.0.0.1`）。因此：

  | 包标识（asar 内 package.json `name`） | userData | 默认连接 |
  |---|---|---|
  | `yujianwo-desktop` | `%APPDATA%\yujianwo-desktop` | 云服务器 `https://yjwai.cn` |
  | `yujianwo-desktop-dev` | `%APPDATA%\yujianwo-desktop-dev` | 本机 `http://127.0.0.1` |

  **禁止**把 `npm run dist`（生产标识）的 `app.asar` / `ui-dist` 拷进 dev 安装目录：UA 与 userData 会退回
  生产标识 → 读生产 `server-config.json` → 连 `yjwai.cn` → 本机测试账号在云端不存在 → 组件内登录报
  「账号不存在」，且因为请求根本没有打到本机后端，nginx 日志里也查不到。手工换包时先校验 asar 内
  `package.json` 的 `name` 是否与目标安装目录匹配（`npx asar extract-file app.asar package.json`）。
- 签名：`signExecutable: false`（**只跳过签名**，仍由 rcedit 写入图标与版本信息；不要用 `signAndEditExecutable: false`，那会连 exe 元数据一起跳过，进程名退回 Electron），正式发布需代码签名证书；`publish` 已指向 `https://yjwai.cn/desktop-updates`（generic provider；运行时实际更新源以 admin
  `/admin/global-control-config` 的桌面客户端配置为准），更新服务器目录需自行托管安装包与 `latest.yml`。

### 自动更新与发布

**检查时机（2026-09-30 补全）**：启动后延迟 30s 检查一次 + 每 24h 巡检（`desktop/updater.js` 的 `schedulePeriodicChecks`，由 `main.js` 在 `setupUpdater` 之后调用）。另有两条手动入口：托盘「检查更新」菜单项（`tray.js` → `onCheckUpdates`）与 IPC `desktop:check-for-updates`。手动触发传 `manual: true`，**仅此时**才提示「已是最新版本」——自动巡检每天都会 `not-available`，无差别提示会变成噪音。补全前 `checkForUpdates()` 只有 IPC 一个调用点、且托盘无入口，用户不主动点就永远不会检查更新（新版本无法到达用户）。

**下载与安装**：`autoDownload = true`、`autoInstallOnAppQuit = true`（`updater.js`）。发现新版本即后台下载，完成后托盘通知，退出应用时安装——**全程无需用户操作**。

**更新弹窗与更新历程（2026-09-30 补全；2026-11-20 调整为主动提示）**：发现新版本时渲染进程弹出 `ui/src/shared/components/DesktopUpdateModal.vue`（挂载于 `App.vue`，仅桌面环境），展示目标版本号与更新内容；**下载完成后再次弹出**并明确提示「新版本已就绪，重启客户端即可完成更新」，提供「立即重启并安装」；用户不动它也会在下次启动时自动安装。

**覆盖安装守卫（2026-11-20）**：`desktop/build/installer.nsh` 的 `customInit` 在安装前用 `taskkill /T` 结束 `钰见我.exe` / `yujianwo-worker.exe` / `cua-driver*.exe` 进程树并等待文件释放。历史事故：旧客户端运行中安装，NSIS 返回成功却没替换文件，留下旧 exe + 半更新资源，双击无反应、启动崩溃（`0x80000003`）。数据链路为**单向透传**：

1. 发布端 `build.releaseInfo.releaseNotesFile = release-notes.md`（`desktop/package.json`）→ `electron-builder` 把 `desktop/release-notes.md` 内容写入 `latest.yml` 的 `releaseNotes` 字段；
2. 客户端 `updater.js` 的 `pickUpdateInfo` / `normalizeReleaseNotes` 把 `UpdateInfo` 归一为 `{ version, releaseNotes }`（`releaseNotes` 兼容 string / `Array<{version,note}>` / null），并**只保留第一个版本小节（`## x.y.z`）之后的内容**——0.1.56 曾把 `release-notes.md` 头部的维护说明原样展示给用户，现显示侧兜底丢弃版本小节之前的模板文字；
3. `main.js` 的 `setupUpdater.onStatus` 向全部窗口 `webContents.send('desktop:update-status', { status, version, releaseNotes, manual })`；
4. `preload.js` 暴露 `onUpdateStatus(callback)` 订阅与 `quitAndInstall()`；**两个消费方订阅同一事件**——更新弹窗（`DesktopUpdateModal.vue`：仅 `available` 时弹出，`downloaded` 只更新弹窗内状态）与设置页「桌面客户端 → 检查更新」按钮（`DesktopClientPanel.vue`：把 `checking` / `available` / `not-available` / `downloaded` / `error` 映射为即时文案，修复此前成功后永久停在「正在检查」的缺陷；`not-available` 仅在 `manual:true` 时提示「已是最新」，自动巡检不打扰）。主进程在检查失败（`error` 事件）时同样广播 `status='error'`，否则按钮无从知晓失败。

**推送门控与 admin 检查（2026-09-30 新增）**：更新是否下发由 **admin 决定**，而非「上传即生效」。

- 配置落库 `desktop_client_config`（复用既有单行 JSONB，**未新建平行表**）：`update_feed_url`（更新包目录地址）、`update_enabled`（推送开关）；admin 入口为「全局控制配置 → 桌面客户端」卡片（`GlobalControlConfigView.vue`）。
- **客户端运行时读取点**：公开接口 `GET /desktop/update-manifest`（`desktop_routes.py`）返回 `{ enabled, feed_url }`；`updater.js` 的 `checkForUpdates` 在检查前先拉取该清单——`feed_url` 非空时 `autoUpdater.setFeedURL({ provider: 'generic', url })` 覆盖打包内置 feed（便于随时切换托管位置）。接口不可达时按既有行为降级（用打包内置 feedUrl），不倒退。**`enabled=false` 的处理（2026-10-13 修复）**：自动巡检静默跳过（无 UI 消费方、每天触发，回推只会变噪音）；**手动检查必须回推 `disabled` 终态**——此前两种场景都静默返回，手动点「检查更新」后前端等不到 `desktop:update-status` 事件，按钮**永久停在「正在检查更新」**（用户实测缺陷）。同时补了手动检查看门狗（20s 无终态按失败回推）与前端兜底超时（25s），保证 UI 在任何异常路径都能收敛。
- **admin 检查更新**：`POST /admin/desktop-update/check`（权限 `system_config:manage`）由服务端拉取 `${update_feed_url}/latest.yml` 并解析（版本号 / 更新内容 / 发布时间），供管理员在开启推送前核对上游是否已有版本——读的是客户端将要读的同一份 `latest.yml`。
- **兼容性**：门控只对**已升级到本版**的客户端生效；旧版客户端仍直连打包内置 feed（`package.json` 的 `publish.url`），不受开关约束，需覆盖升级后纳入管控。

**发布步骤**：

1. 递增 `desktop/package.json` 的 `version`（**必须递增**，`electron-updater` 依据 `latest.yml` 中的版本比对），并更新 `desktop/release-notes.md` 写明本次更新历程（该文件内容即客户端弹窗展示的文案，**只写用户可见的白话说明**，禁止写 `electron-builder` / `npm run dist` / 「每次发版前更新」等维护步骤；`check:packaging` 会拦住这类内部标记，并校验首个版本小节与 `package.json` 的 `version` 一致）；
2. `cd desktop && npm run dist` → 产物在 `dist-nsis/`，含 `钰见我 Setup <版本>.exe`、`latest.yml`、`*.blockmap`；
3. 将 **`*.exe` + `latest.yml` + `*.blockmap` 三者同批**上传到更新包目录（默认 `https://openllm.cloud/desktop-updates/`）；
4. 在 admin「全局控制配置 → 桌面客户端」填入该更新包地址并**打开「向客户端推送更新」开关**——开关关闭时客户端静默跳过检查，新版本不会下发。

**三个易踩的坑**：① `latest.yml` 必须与新 exe 同批上传，只换 exe 会让客户端判定无更新；② 旧的 exe 不要删除——`.blockmap` 差分更新依赖它们，删除后客户端退化为全量下载；③ 版本号只能单调递增，回滚需发布更高版本号的新包，不能降号。

**未签名的影响**：`signExecutable: false` 时安装会触发 SmartScreen「未知发布者」警告。内部合伙人规模下手动分发可以接受，但要实现静默自动更新，代码签名基本是前提。

**部署前提（代码之外）**：更新包目录需由运维托管（nginx location 或对象存储）并可从公网读取，目录中须含 `latest.yml` 与安装包。目录地址不再写死在代码里——改用 admin 的 `update_feed_url` 指向任意可达位置即可；但**目录本身**仍需部署。

### Web 端客户端下载入口（2026-11-29 落地）

- **目的**：Web 端（用户端/管理端/登录页/手机 H5/Widget）提供桌面客户端与 Android App 的显式下载入口，用户不必去更新弹窗或询问客服。
- **配置**：继续复用 `desktop_client_config` 单行 JSONB（不新建平行表/页面），新增 `download_enabled`（总开关）、`desktop_download_url` / `desktop_version`、`android_download_url` / `android_version`；admin 入口仍是「全局控制配置 → 桌面客户端」卡片。
- **公开接口**：`GET /client-downloads`（无鉴权）返回 `{ enabled, desktop, android }`。桌面直链为空且配置了 `update_feed_url` 时，服务端读取 `<feed>/latest.yml`（5 分钟缓存）解析版本/文件名/大小并拼出下载地址；上游失败或未配置时该平台 `available=false`，前端隐藏；总开关关闭整体隐藏。接口不可用按「无可用平台」降级，不返回 500。
- **前端**：`ui/src/shared/components/ClientDownloadButton.vue`（入口，自取数据+无可用平台不渲染）与 `ClientDownloadDialog.vue`（平台卡片、版本/大小、下载与复制链接）。接入用户端 `DefaultLayout`、管理端 `AdminLayout` 与 `AdminLoginView`、用户登录页、Widget 登录页。
- **Android 包**：仓库不内置 APK；发版后将 APK 上传到可公网读取的位置，在 admin 填直链与版本即可，无需改代码发版。

**⚠️ SPA fallback 假 200 坑（2026-10-13 实测）**：`https://openllm.cloud` 是平台自己的前端站点，所有未匹配路径会**回落成 SPA 的 index.html 并返回 HTTP 200**——因此 `curl -w "%{http_code}" https://openllm.cloud/desktop-updates/latest.yml` 会看到 200，但响应体是 HTML 而非 YAML（实测确认）。`electron-updater` 拉到这种"latest.yml"会因解析失败报错（表现为「检查更新失败」）。部署该目录时必须：① 在 nginx 中为 `/desktop-updates/` 配置**独立静态 location（含 `autoindex off` 亦可）并置于 SPA fallback 之前**，或在对象存储另开一个无 fallback 的桶/目录；② 用 `curl -s <feed>/latest.yml | head` **验证响应体是 YAML**（以 `version:` 开头），不要只看 HTTP 状态码；③ 也可用 admin 的 `POST /admin/desktop-update/check` 复验（它按同一路径解析 YAML，解析失败即是目录没配好）。

仓库内 `desktop/dist-nsis/` 保留历史产物（0.1.0 起，按版本号递增、旧 exe 不删除以支持 blockmap 差分）；当前 `desktop/package.json` 版本为 **0.1.51**（2026-11-26 构建，含组件窗口置顶铆钉），发版时按「发布步骤」重新 `npm run dist` 并按上述第 ② 条自检上传。**结论：整条更新链路（构建产物、门控接口、admin 配置与检查、客户端检查/下载/安装）均已在代码内就绪，唯一代码之外的环节是"在已有站点/对象存储上把 3 个文件放到一个无 SPA fallback 的可公网读取目录"。**

## 桌面常驻组件（2026-11-18 已落地：完整面板 ↔ 组件）

定位：桌面客户端内的常驻轻交互入口——把「极简模式」搬到桌面，**不替代完整面板**。功能对齐移动端核心：语音/文字对话（默认新建，说「上次那个…」自动续接）、会话记录（按执行位置分组）、待确认审批（只在有待办时亮）、会员/我的轻入口。

两版候选（原型 HTML，仅评审、不参与构建）：

| 方案 | 原型 | 形态 | 交互要点 |
|---|---|---|---|
| A · 悬浮球 + 气泡卡 | `ui/prototypes/desktop-widget-v1.html` | 右下 58px 悬浮球；点开 420×600 气泡卡 | 球可拖动/双击回位；录音态卡内三落点（上滑碰 ✕ 取消、左实时、右锁定）；卡内切换会话记录/待确认视图 |
| B · 顶部胶囊 + 下拉面板 | `ui/prototypes/desktop-widget-v2.html` | 顶部居中 380×46 胶囊（动态岛式）；`⌘⇧空格` 唤起 520 下拉面板 | Command 式输入 + 最近会话 + 快捷入口；录音时胶囊变录音条（波形/计时/取消/完成），面板内显示三落点 |

**落地状态（2026-11-18）**：按方案 B（顶部胶囊）实现，**仅 PC 客户端**提供，Web 端不变（手机 → `/m/*`，桌面浏览器 → 完整面板，无切换入口/路由）。

| 层 | 实现 |
|---|---|
| 模式与持久化 | `app-mode.json`（`mode: widget\|full`、`chosen`、`tutorialDone`、`widgetPinned`、`widgetPosition`、`widgetSize`）；默认 `widget`；`desktop/app-mode.js` 纯逻辑（位置越界回落主屏顶部居中；`widgetPinned` 缺省为 `true`） |
| 互斥切换 | `main.js` 的 `switchAppMode(mode)` 是**唯一实现**：切组件隐藏主窗、切完整隐藏组件；切回组件默认收起为胶囊（教程未完成时保持展开）；`showActiveWindow()` 供托盘点击/二次启动 |
| 组件窗口 | `widgetWindow`：`frame:false`、透明、默认 `alwaysOnTop('floating')`（**右下角铆钉可切换**：默认选中 = 始终显示在最上层；取消后 `setAlwaysOnTop(false)` 允许被其他窗口覆盖；状态写 `widgetPinned` 持久化，`widget:set-pinned` IPC 唯一入口）、`skipTaskbar`；收起 470×54，展开 560×780（可拖动边缘调宽/高 560–900 × 540–920 并记忆）；`move`/`resize` 防抖写 `widgetPosition`/`widgetSize`；加载 `index.html#/widget`（仅 Electron 可达） |
| 托盘 | 右键菜单：显示钰见我（当前形态）/ 显示完整面板 / 显示组件（radio 勾选）/ 重新播放新手教程；右键前重建菜单保证勾选最新 |
| 组件头部（2026-11-20） | 展开态：「小钰」与状态文案**相对整个头部绝对居中**（`.wv-who` 绝对定位，操作区用 `margin-left: auto` 固定最右，不受居中占位影响）；状态行前有状态点——**空闲 = 绿点 +「空闲中」，忙碌 = 红点脉冲 +「忙碌 · 正在工作中」**（忙碌 = 有运行中任务或实时语音；账号级任务轮询在展开态也运行，供状态点使用）。收起态状态栏复用同一套点色（空闲绿 / 工作红 / 实时语音红）。 |
| 置顶铆钉（2026-11-26） | 展开态固定在窗口**右下角**（`.wv-pin`，绝对定位、不随页签移动，`aria-pressed` 表达选中态）；收起态 54px 胶囊没有独立角落，同一功能并入头部操作区（`.wv-pin-mini`，与铃铛/折叠并排）。默认选中 = 始终显示在其他窗口上方；取消后窗口回到普通层级、可被其他窗口覆盖。状态经 `widget:set-pinned` 落 `app-mode.json` 的 `widgetPinned`，并由 `app:mode-changed` 广播回渲染层（主进程唯一权威）。 |
| 组件页（完全体，2026-11-18） | `ui/src/widget/WidgetShell.vue` + `views/` 四视图：**对话**（流式/工具卡/停止/语音/图片附件/回车发送，首轮自动建会话续接，默认本机执行）、**会话**（按位置分组/搜索/行内重命名/删除/离线标注）、**审批**（待处理确认取消 + 动态正文 Markdown 渲染 + 「知道了」）、**我的**（会员/算力、色系+明暗、设备管理子视图、教程、退出）。**组件内闭环，不再跳完整面板**；跳完整面板仅剩三处**明确标注**的入口：「在完整面板管理会话」「在完整面板打开（知识库/应用/工作流）」「在完整面板登录/注册」。**组件内登录 + 注册（2026-11-27）**：`WidgetLoginView.vue` 提供「登录 / 注册」切换——登录沿用账号密码 + 新环境邮箱验证码；注册走 `/auth/register/direct`（用户名 + 密码 + 可选邀请码，规则复用 `password-policy` / `auth-validation`），注册成功即登录并留在组件态（与登录共用 `finalize`：凭证落库 → 拉账号 → `emit('loggedIn')`）。若服务端开启「注册强制手机号」，组件内会显示后端提示，用户可点「在完整面板登录/注册」走手机号注册流程。收起态胶囊另含任务状态栏/语音模式选择/通知角标（见下方「收起态胶囊」） |
| 完整面板会话列表（2026-11-20） | 侧边栏 / 最近对话弹窗 / 会话搜索页三处统一：**日期分组**走 `ui/src/shared/utils/conversation-date-groups.ts`（今天 / 昨天 / 最近 7 天 / 更早，按 `latest_message_at` 倒序，与移动端时间分区同口径）；**定时任务聚合卡**走 `ScheduleGroupList`（分组可折叠、默认最多 5 张、展开更多，`ScheduleGroupCard` 负责单任务）；**批量删除**走 `POST /conversations/batch-delete`（软删进回收站，返回 `deleted_count` / `failed_ids`，无权/不存在/已删的 id 跳过不中断整批）。侧栏多选与搜索页共用同一选择与分组逻辑，避免三处各写一套阈值。 |
| 首次引导 | 二选一卡片（组件推荐/完整面板）+ 4 步教程（入口/拖动/开口含指代续接/完整面板切回）；教程时胶囊高亮；托盘可重播 |
| 开发模式 UI | 修复 `resolveUiIndex`：优先 `ui/dist-desktop`（base `./`）；`ui/dist` 是 Web 构建（base `/`），在 `file://` 下资源全部 404 白屏 |

**完全体与主题化（2026-11-18 晚间）**：

- **灵动岛跟随主题**：收起胶囊与展开面板共用同一块头部底色 `color-mix(accent 10%, surface)`，收起/展开零跳变；四套皮肤（粉/蓝 × 浅/深）自动适配。
- **组件内闭环**：对话（真实流式，首轮建会话后自动续接）/ 会话（切换、行内重命名、删除）/ 审批（确认/取消/知道了）/ 我的（主题、会员、设备管理、教程、退出）全部在组件内完成；**不再因点会话、头像或设备管理跳完整面板**。设备管理（`view/WidgetDevicesView.vue`）为「我的 → 设备管理」子视图：列表/在线态/重命名/设为默认/解绑（二次确认），返回键回「我的」根视图。
- **正文格式**：小钰动态正文统一走 `MarkdownContent`（与移动端审批同一渲染器），标题/列表/代码块按组件宽度收字号；不再出现裸 `**`、`-`、`###` 符号。
- **默认执行位置 = 本机**：组件新会话用 `getDesktopDeviceId()`（`__DESKTOP_CONFIG__.deviceId`）作为 `device_id`，由 `use-assistant-agent` 的单一权威回退逻辑兜底；**已有会话不传 device_id**（保持服务端 `conversation.desktop_device_id` 绑定，避免续聊云端会话被静默改绑）；Web 构建无该配置 → 默认云端。composer 下方标签随位置显示「我的电脑 / 云端」。
- **附件上传**：组件输入区复用 `useChatImageUpload` + `uploadImage`（最多 5 张，成功后缩略图预览、可移除），支持「纯图片无文字」发送；上传按钮不再禁用。
- **收起态胶囊（2026-11-19）**：54px 胶囊内就地完成「任务进度 / 语音 / 通知」，不展开也能用：
  - **任务状态栏**（替代输入框）：**跨会话**显示账号级进行中任务（`GET /assistant-agent/running-tasks`，与任务坞同一数据源：活动 run + 活跃子任务，按会话聚合）：
    - 单会话 → `<任务> · <状态>`；多会话 → `<N> 个会话正在执行中`；空闲 → 「空闲 · 随时可以安排」；点击状态栏展开面板；会话名统一走 `conversation-display.ts`（真实标题 > 首条消息摘要 > 「新对话」，与移动端/侧栏同一套）；
    - **悬停展开列表**：每行「会话名 — 当前任务 — 状态」，点击某行展开并切到该会话。收起态窗口只有 54px，列表由主进程 `setWidgetStatusPeek` **临时加高**（上限 280px、收起后回到悬停前位置；不写入展开尺寸记忆）；加高量由渲染层**按浮层实际布局测量**（`.wv-peek/.wv-voice-pop/.wv-profile` 的最大 bottom，不再用常量，避免资料卡/长列表被裁切）；
    - 仅收起态每 5s 轮询、展开即停、失败保留上次结果；
  - **容器与浮层分离（2026-11-19 修）**：收起态 `.wv-root` 固定 54px、透明、不画投影，胶囊由 `.wv-head` 单独绘制（自带玻璃底 + 柔和投影）；浮层 absolute 溢出容器显示在窗口下方的透明区域。胶囊尺寸/阴影永不随浮层变化（历史问题：整窗玻璃 + 浮层叠加重阴影，加高后看起来「状态栏被拉大 + 大黑边」）。
  - 麦克风按钮 → **状态栏不变化**，向下方左右弹出两个胶囊（外观**跟随主题**：accent 10% + surface，不用纯白）：**语音转写**（点一下开始、再点一下结束，状态栏显示「正在听…」、转写完成自动发送）与 **实时对话**（不强制展开：收起态继续采集，状态栏显示「实时对话中 · 点一下展开」，点状态栏展开到 `RealtimeVoiceDock` 面板，面板「结束」销毁连接；语音弹层/任务列表/资料卡共用 `setWidgetStatusPeek` 按实测高度加高窗口）。语音弹层**挂在 `.wv-head` 下**（不在 `.wv-capsule` 内）：胶囊只有 34px 高且垂直居中，若相对它定位 `top:100%` 会算到 44px、弹层上移覆盖状态栏；挂 head 后 `top: calc(100% + 10px)` 稳定在胶囊下沿 10px。**语音菜单是 click 交互**：打开后不跟随 hover 生命周期——只在选中、点击胶囊外区域（`pointerdown` 捕获）或 Esc 时关闭（历史问题：靠 `mouseleave` 关闭时，鼠标移向卡片途中被间隙/窗口加高抖动打断，菜单刚弹出就消失、无法选中；`.wv-capsule::after` 仍保留给任务列表的 hover 桥接）；
  - 实时语音链路：`RealtimeVoiceDock` → Socket.IO `/rt-voice`。桌面端页面是 `file://`，握手 Origin 为 `null` / `file://`，服务端 `resolve_socketio_origins()`（`api/internal/extension/socketio_extension.py`）**只对 Socket.IO** 放行这两个本地 Origin；HTTP CORS 白名单不变，连接仍需 JWT 认证。此前未放行 → 实时语音一打开就断开（2026-11-19 实测并修复）。
  - 通知铃铛在两种形态都常显并带未读角标，点击展开直达审批页；
  - 拖动手柄保留在品牌图标与头部留白上，输入区与按钮为 `no-drag`，不影响拖动记忆位置。
- **尺寸**：展开默认 560×780，可拖动边缘调宽/拉高（560–900 × 540–920），`resize` 防抖记忆；收起锁定胶囊。
- 真机验证（CDP）：组件内发「只回复两个字：收到」→ 流式返回「收到」，零跳转；会话 35 条按云端/设备（离线标注）分组；主题切换即时生效。

**修复记录（2026-11-18 用户实测反馈）**：

- **切组件偶发显示一条登录页**：`/widget` 原先在 requiresAuth 下被全局白名单守卫重定向到 `/auth/login`，整页登录被塞进 470×54 窗口。现 `/widget` 加入 `PUBLIC_ROUTE_NAMES`（仍保留 Electron 可达守卫），组件页自行判断登录态：未登录显示「先登录才能用小钰 / 去登录」，点击切完整面板 `/auth/login`；头像、发送、最近会话/待办在未登录时统一走登录引导。
- **点组件头像弹出未登录完整面板**：同因（原直接打开 `/home?settings=account`）。现未登录时头像 = 去登录；已登录才打开账号设置。
- **完整面板上栏无法拖动**：`DesktopTitleBar` 误把 `windowControlsOverlay.getTitlebarAreaRect().width` 当系统按钮区宽度（Windows 下该 rect 是「可用标题栏区」= 窗口宽 - 按钮区），占位元素占满整条标题栏，`flex-1` 拖拽区只剩品牌文字约 138px。现按「是否大于窗口一半」判别语义取真正按钮区宽度（实测拖拽区 137.6px → 1081.4px）。
- **打包稳定性**：electron-builder 在 packaging 阶段偶发重新下载 Electron（GitHub release 超时导致 `npm run dist` 失败）；`build.electronDist` 指向本地 `node_modules/electron/dist` 复用已安装运行时。

**修复记录（2026-11-19 用户实测反馈）**：

- **小钰动态正文显示裸 Markdown**：`WidgetApprovalsView` 用纯文本插值渲染 `summary/content`，`**加粗**`、列表、标题符号原样露出。改为复用 `MarkdownContent`（`variant="compact"`），并按组件宽度收紧标题/列表/代码块字号。
- **设备管理直弹完整面板**：`openDevices()` 原先 `openInFullPanel('/home?settings=account&tab=myDevices')`，点一下就切走组件。改为组件内子视图 `WidgetDevicesView`（列表/刷新/重命名/设为默认/解绑二次确认/返回），零跳转；切 tab 时自动回「我的」根视图。
- **组件对话默认跑云端**：`use-widget-chat.send` 显式传 `deviceId ?? ''`，用空串覆盖了 `use-assistant-agent` 的「新会话桌面默认本机」回退。改为新会话传 `getDesktopDeviceId()`、已有会话不传；composer 位置标签同步显示「我的电脑 / 云端」。
- **附件按钮点不动**：`WidgetChatView` 把 `upload-disabled=true` 写死且没有 `@upload/@file-change` 处理。接入 `useChatImageUpload`（≤5 张、缩略图预览、可移除），并放开「纯图片消息」发送。

**验证（2026-11-18 真机）**：首次启动显示选择卡 → 选组件走完 4 步教程 → 自动收起为胶囊（470×54）→ 展开面板正常 → 点「展开完整面板」后**窗口枚举仅剩完整面板 1376×1025**（组件已隐藏）→ 反向切回组件**仅剩 470×640**；`app-mode.json` 记录 mode/位置；桌面测试 150 项（含 app-mode 单测 6 + 接线守卫 6）通过。

## 验证

- 桌面单元测试：`cd desktop && node --test test/*.test.js`（server-config 缓存回退、credential-store 加解密、bridge）。
- UI 测试：`cd ui && npx vitest run`（含 desktop-credential-sync、DesktopClientPanel、DesktopUpdateModal、config desktop override）。
- 冒烟：开发模式 `cd desktop && npm start`；桌面版产物（相对路径）需经 Electron 加载验证——`file://` 下资源/API 正常（CORS 头经主进程注入）；NSIS 安装后启动 → 托盘 → 登录/登出/重启保持登录态。

## 首版范围与后续

- 已交付（2026-09-08）：单 exe worker 托管、服务器地址注入、托盘/通知/自启/更新框架、safeStorage 凭证同步、设备面板完善、NSIS 打包验证（`desktop/package.json` 当时未设 `productName`，安装包名取自 `name=yujianwo-desktop`；仓库内 `desktop/dist-nsis/` 现存产物为更名前构建的 `钰心AI Setup 0.1.0.exe`。**现状（2026-09-30 核对）**：`build.productName` 已设为 `钰见我`，产物名为 `钰见我 Setup <版本>.exe`）。
- 已交付（2026-09-09，窗口原生化，对标 Hermes）：移除默认应用菜单栏（`Menu.setApplicationMenu(null)`）；主窗口 `frame:false` 无边框 + 自绘标题栏组件 `DesktopTitleBar.vue`（透明拖拽层 + 双击最大化 + 右上角胶囊窗口按钮，min/max/close 经 `windowControls` preload IPC）；2026-12-11 起**不再使用** Windows `titleBarOverlay`——透明配色在部分 Windows 版本不生效，会残留一套裸原生按钮叠在自绘胶囊按钮右侧；窗口位置/尺寸/最大化状态持久化（`window-state.js`）；布局以 CSS 变量 `--desktop-titlebar-h` 适配（Web 为 0，零影响）；worker 宿主存活看门狗修复（`GetExitCodeProcess` 探活替代 Windows 下不可用的 `os.kill(pid,0)`，宿主退出即自杀，含 PyInstaller onefile 双层进程）。
- 已交付（2026-09-09，连接配置与 CORS 修复）：admin 端新增"桌面客户端连接地址"配置（`desktop_client_config` 表单行 JSONB + `GET/PUT /admin/desktop-client-config`），`/desktop-config` 优先返回配置地址、未配置/DB 异常回退同源；`DESKTOP_ENTRY_ORIGIN` 支持环境变量覆盖；修复 `onHeadersReceived` CORS 通配符 + 凭据非法组合（改为回显请求 Origin）。2026-09-23 起该配置的 UI 入口并入「全局控制配置」页面「桌面客户端连接」卡片（`GlobalControlConfigView.vue`），数据/接口不变。
- 已交付（2026-09-11，电脑控制开箱可用）：worker exe 打包 `pyautogui`/`Pillow` 依赖族，桌面端无需额外装 Python 依赖即可真实操作鼠标/键盘/截屏（实测移动鼠标与截图通过）；重新产出 NSIS 安装包。
- 已交付（2026-09-11，设备链路打通 + cua-driver 集成）：
  - 登录即设备注册（`device-registry.js` + `desktop_device` 表 + `DesktopDeviceService` + `resolve_desktop_bridge`），服务端按账号动态解析 bridge，替代静态 `DESKTOP_BRIDGE_*`；端到端实测通过。
  - cua-driver 后台控制闭环：`cua-driver-host.js` 托管 daemon、`stage-cua-driver.js` 随包分发二进制、worker.spec 打包客户端；实测背景点击 `delivery.mode=background`，不抢焦点、不移动真实光标。
- 已交付（2026-09-19，本机渲染出片）：桌面端托管第 4 个本机 worker `render`（`yujianwo-worker.exe render`，默认 8768），Electron 内置 Node 经 `render-runtime.js` 生成的 `hyperframes.cmd` shim 充当 HyperFrames CLI，Chromium/ffmpeg/ffprobe/node_modules 随安装包分发到 `resources/render-runtime/`；bridge 新增 `/render`（出片）与 `/artifact`（取回产物字节）两条路由。服务端渲染工具改为**三级路由**：本机 bridge 优先 → 云端 Celery `render` 队列回退（受 `RENDER_CLOUD_FALLBACK_ENABLED` 控制）→ 明确报错；本机产物经 `/artifact` 取回后复用 `store_render_output` 入库。云端渲染代码与限流参数完整保留（`docker compose --profile cloud-render up -d llmops-render-worker` 一键接通），默认不启动。详见 [deployment-single-node.md](../../deployment-single-node.md) 的「渲染执行位置」。
- 后续增强（不在首版）：更新服务器就绪后的正式自动更新验证、子项目 B 远程中枢长连接（WS 通道 / 手机下发任务 / 产物回传）。


### 1g. 本机文件中心（2026-10-21）

- `/localfile` 新增 `list` / `stat`（原有 `root/read/delete` 保留）；路径必须落在本地根内，
  越界返回 `path_outside_local_kb_root`。
- 新增 IPC/preload：`pickFiles`、`listLocalFiles`、`copyLocalFile`、`copyLocalKbFile`、
  `openLocalPath`、`revealLocalPath`、`deleteLocalPath`。
- 本机文件中心目录：`文档/钰见我本地素材/文件中心`；上传由桌面端把选中文件复制到该目录，
  **服务端不接收字节**；打开按本机路径，移动/删除后提示并刷新目录；删除移入本机回收站。
- 本机知识库导入：复制到 `local_root/知识库/<kb_id>/` 后调用服务端 `local-import` 登记。
- 打包：`local-file-service.js` 已登记进 `build.files`；`npm run check:packaging` 会校验，
  漏登记会阻止打包（历史坑：安装版启动直接缺少模块）。
- 旧版桌面没有这些 IPC：前端只在 `listLocalFiles/copyLocalKbFile` 存在时显示本机页签/导入按钮，
  旧客户端不受影响。


### 1i. 媒体权限：麦克风/摄像头（2026-11-04）

- 主窗口 renderer 以 `file://` 加载（Origin: null），Electron 没有可交互的授权气泡；`main.js` 在 `app.whenReady()` 内对 `session.defaultSession` 显式配置：
  - `setPermissionRequestHandler`：仅放行 `media`（`getUserMedia` 的麦克风/摄像头），其余权限一律拒绝；
  - `setPermissionCheckHandler`：同样仅 `media` 返回 true，避免 `navigator.permissions` 预检把语音能力判死。
- **系统级闸门仍存在**：Windows「隐私和安全性 → 麦克风 → 允许桌面应用访问你的麦克风」必须开启，应用无法绕过；被系统禁用时 `getUserMedia` 报 `NotAllowedError`，首页语音面板显示「麦克风不可用」，点「恢复聆听」重试。
- 生效方式：`npm run dev`（electron.exe）即时生效；打包版需重新打包（`npm run dist`）后随安装包生效。
- 语音入口：首页输入框语音图标 → 「互动式对话」（输入区替换为内嵌实时语音面板）或「语音转文字」（录音转写填入输入框），见 `03-orchestration-infra.md` 的对话 UI 章节。

### 1h. 单实例、托盘图标与进程命名（2026-10-21）

- **单实例（防多开抢端口）**：`main.js` 在 `app.whenReady()` 之前调用
  `app.requestSingleInstanceLock()`。第二个实例直接 `app.quit()`，并通过
  `second-instance` 调用 `showMainWindow()` 把第一个实例的窗口从托盘唤回
  （`restore()` + `show()` + `focus()`）。`whenReady` 内还有一道
  `if (!hasSingleInstanceLock) return`，避免 quit/ready 竞态时仍去 spawn worker 或绑 9876。
  - 为什么必须做：关闭窗口只是 `hide()` 到托盘，用户会以为已退出而再次双击；
    第二个实例会重新探测 8765–8768 并在 9876 上撞车，导致 worker 端口顺延、
    旧实例 token 对不上（本机能力 401）甚至服务端凭据被污染。
  - 实测（2026-10-21）：托盘隐藏后（`MainWindowHandle=0`）再启动一次，第二个进程
    1 秒内退出，原窗口 handle 恢复且仍只有一个主进程。
- **托盘图标**：`tray.js` 经 `tray-icon.js` 解析 `assets/tray-icon.png`；空图标会
  `console.error` 告警（此前文件从未入库，`nativeImage` 返回空图也不报错，托盘只剩
  看不见的占位）。
  - 资源：`desktop/assets/{tray-icon.png(32), tray-icon@2x.png(64), app-icon.png(256), icon.ico(16–256)}`；
    展示母版 `desktop/assets/brand/logo-seal.svg`（篆体「钰」朱文印，候选方案见
    `deliverables/logo-yujianwo/`），图标母版 `desktop/assets/brand/logo-seal-bold.svg`
    （同款加强边框/笔画，保证 16px 托盘在浅色任务栏上仍可辨认）。
  - 生成：`cd desktop && npm run gen:icons` → `scripts/generate-icons.py` 用
    `chrome-headless-shell`（`vendor/render-runtime/`，先 `npm run stage:render`）栅格化
    `logo-seal-bold.svg`，再按尺寸降采样并打包 ICO。图标必须从 SVG 母版生成，
    禁止在脚本里重画第二套几何。
  - 打包：`build.files` 包含 `assets/**`；`scripts/check-packaging.js` 校验图标存在、
    是有效 PNG、已登记，缺失直接阻断打包。
  - 网页端同步（2026-10-21）：`ui/src/assets/images/yujianwo-seal.svg`（标准朱文，侧边栏/
    用户登录页/管理后台登录页共用 `IconYujianwo`）、`ui/public/favicon.ico` +
    `apple-touch-icon.png`（加粗版，保证浏览器标签页可辨认）；旧 `xiaoyu.png`、
    `favicon.webp`、`atlas-cloud-logo.png` 已移除。守卫
    `ui/src/shared/components/icons/__tests__/brand-assets.spec.ts` 防止旧资产回潮。
- **进程命名**（任务管理器可见名）：
  - 主程序：`build.win.icon` + `signExecutable:false`（**不能**用
    `signAndEditExecutable:false`，那会跳过 rcedit，exe 的 FileDescription 仍是 Electron）
    → `钰见我.exe` 的 FileDescription/ProductName/CompanyName 均为「钰见我」。
    Chromium 的 GPU/renderer/utility 子进程共用同一 exe，因此也显示「钰见我」。
  - 本机能力服务：PyInstaller `worker.spec` 写入版本资源，FileDescription =
    「小钰 · 本机能力服务」、ProductName = 「钰见我」，版本号从
    `desktop/package.json` 读取（单一来源）。os/browser/computer/render/wake 均由
    同一个 `yujianwo-worker.exe <service>` 启动，父子进程都显示「小钰」。
  - `app.setAppUserModelId('ai.yujianwo.desktop')` 与 electron-builder `appId` 对齐，
    保证通知与任务栏分组归属正确。
  - 平台限制：Windows 无法给同一个 exe 的不同实例分别命名，因此 Electron 的
    GPU/renderer 子进程只能是统一的「钰见我」；具体角色看命令行参数。开发模式
    （`npm start`）运行的是 `electron.exe`，其名称不随品牌变化。第三方
    `cua-driver.exe` 保留原名（不修改第三方二进制，避免破坏其完整性）。
- **守卫**：`desktop/test/desktop-shell.test.js` 对单实例接线、图标存在性/打包登记、
  win 段元数据与 worker 版本资源做源码断言；`npm run check:packaging` 在 `pack/dist` 前置拦截。

## 稳定发布路径与 App 更新渠道（2026-11-29）

### 稳定下载路径

安装包不再用「年/月/日/uuid.apk」这类一次性 key（每次发布会换地址，下载页与 App
更新渠道无法长期指向）。新增 `CosService.publish_release_asset(key, content)`：
**固定 key 覆盖式发布**，对象置 `public-read`，返回无签名直链。

| 产物 | 固定 key |
|---|---|
| Android APK | `app/releases/android/yujianwo-latest.apk` |
| App 更新清单 | `app/releases/android/latest.json` |

`latest.json` 字段：`version / path / size / sha256 / notes / mandatory /
min_supported_version`。`path` 允许写相对文件名；若写成含 feed 目录前缀的完整
key，后端会去掉前缀再拼接（2026-11-29 实测过该重复路径 bug）。

### App 更新渠道（与桌面独立）

桌面走 electron-builder 的 `latest.yml`；Android 没有 electron 更新器，走
`latest.json`。两者在 admin **互相独立开关**：

| 配置项 | 作用 |
|---|---|
| `update_enabled` / `update_feed_url` | 桌面推送（既有） |
| `app_update_enabled` / `app_update_feed_url` | App 推送（新增） |
| `release_notes` | 发布说明，展示在 App 更新提示 |
| `app_icon_url` / `desktop_icon_url` | **各端可单独配置图标**（空则用内置） |

运行时读取点：
- `GET /app-update-manifest`（公开）：返回 `enabled/version/url/size/sha256/notes/mandatory`；
  读不到 `latest.json` 时返回「无更新」而不是报错（上游未发布是常态）。
- `GET /client-downloads` 的每个平台新增 `icon_url`，下载弹窗据此渲染可配置图标。
- App 端 `MobileShell` 启动 2.5s 后调用 `checkAppUpdate()`：管理员关停则静默跳过；
  有更新弹出确认（`mandatory` 时不可取消），确认后用系统浏览器打开下载地址。

### 图标

APK launcher 图标与启动图已用桌面同款资产（`desktop/assets/app-icon.png`）生成
各密度资源重新出包；后台可再单独配置下载入口/App 内展示的图标地址，**换图标不必
重新出包**（launcher 图标仍在包内）。

## 更新能力对齐与一键发布（2026-11-29）

### 桌面 vs App 更新能力对照

| 能力 | 桌面（electron-updater） | App（Capacitor） |
|---|---|---|
| 门控（admin 可关） | `update_enabled` → `/desktop/update-manifest` | `app_update_enabled` → `/app-update-manifest` |
| 托管地址可切换 | `update_feed_url` 覆盖打包内置 feed | `app_update_feed_url` |
| 启动自动检查 | 启动 30s 后 + 每日巡检 | 启动 2.5s 后（避开首屏请求） |
| 手动检查 | 设置页「检查更新」+ 终态回推 | 「我的 → 检查更新」+ 失败/已最新提示 |
| 看门狗 | 手动检查 20s 超时回推 error | 清单请求 8s AbortController |
| 发布说明 | `latest.yml` 的 releaseNotes | `latest.json` 的 notes + `release_notes` 兜底 |
| 包大小展示 | 更新对话框 | 更新对话框（`formatBytes`） |
| 强制更新 | — | `mandatory`（不可取消） |
| 校验 | electron-updater 自动校验 sha512 | 清单含 `sha256`，供用户核对第三方渠道包 |
| 安装方式 | App 内静默下载 + 退出时安装 | 系统浏览器下载（Android 需用户确认未知来源） |

**刻意不对齐的部分**：App 不做静默下载安装。Android 需要 `REQUEST_INSTALL_PACKAGES`
与用户逐次确认，商店外分发还要引导「未知来源」开关；用系统浏览器下载是合规且
稳定的路径，代价是用户多两次点击。

### 一键发布脚本

`mobile/scripts/release.sh`（`npm run release -- <version>`）：

1. `cap sync android` 把**当前 `ui/dist`** 同步进 Android 工程（避免发旧 UI）；
2. `assembleRelease` 出签名包；
3. 计算 `size`/`sha256`，写 `latest.json`（`path` 用相对文件名）；
4. 以**固定 key 覆盖发布** APK 与 `latest.json`，并写回 admin 配置
   （`android_download_url` / `android_version` / `app_update_enabled` /
   `app_update_feed_url`）；
5. 同步 `mobile/package.json` 的 `version`（`cap sync` 会写进 Android versionName）。

`--skip-build` 可只重发已有产物（不改代码只补发时用）。脚本内断言容器内 APK
的 sha256/大小与本地一致，防止「本地产物与发布包不一致」。

实测：`bash mobile/scripts/release.sh 0.1.0 --skip-build` 一次跑通，
发布的 `latest.json`、`/app-update-manifest` 与 APK 三者 sha256 一致
（`c07540fa…`，26,113,927 字节）。

## 电脑接管（按需降级 + 幽灵光标，2026-12-10）

对标 ZCode Computer Use。**不是常驻开关**：

- **默认方案**：cua-driver 后台定向控制（不抢焦点、不移动真实鼠标）；
- **自动降级**：只有后台做不到的程序（自绘控件、游戏、部分 Java/Electron 应用）才落前台
  pyautogui（真实鼠标键盘）——由 Agent 自行选择，不需要用户事前开"接管模式"；
- **可视化随操作出现**：首个前台动作时创建覆盖层，最后一个动作结束后空闲
  `COMPUTER_GUI_IDLE_MS`（4 秒）自动销毁——**操作完就消失**；
- **设置项只剩许可**：「允许前台操作」（默认开）。关闭后前台动作返回
  `code=needs_takeover`，Agent 必须改用后台方案或告知用户，不得绕过；
- 状态条上的「停止操作」立即结束**本次**前台操作（不改策略、不影响后续任务）。

**覆盖层**（`desktop/computer-overlay.html`）：
- 顶部状态条：`小钰正在操作你的电脑 · <当前动作> · 第 N 步` + 「停止操作」
- 幽灵光标：按动作坐标平滑移动（280ms），点击/拖拽落点画涟漪，输入动作显示「正在输入…」
- 元素寻址动作（element_index）**不画光标**——没有绝对坐标，伪造会让用户误以为鼠标在动
- 默认全屏点击穿透；仅指针进入状态条区域时临时接收鼠标，让停止按钮可点

**轨迹管道（单一入口）**：`computer_control_worker`（**仅前台动作**上报）
→ bridge `POST /computer-activity` → Electron 主进程（创建/续期 GUI 会话）
→ 覆盖层 IPC。worker 另经 `GET /computer-foreground` 查询是否允许降级（fail-closed）。

**为什么后台动作不上报**：cua 不移动真实鼠标，画一个假光标会让用户误判"鼠标在动"。
