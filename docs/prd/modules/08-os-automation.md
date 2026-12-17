# 宿主机 OS 自动化

> 更新日期：2026-12-17（新增 `computer_action` 的 Windows 本机 UIA 快速路径 `ui_*`，见下文「电脑控制：UIA 快速路径」；上一版 2026-10-03 新增 `/exec` 终端通道与删除命令守卫、`os_terminal` 工具挂载）
>
> ✅ **实现状态（2026-09-11）**：本文描述的"用户端自然语言提出本机任务 → 平台 Agent 调用宿主机 worker"这条**服务端 → 宿主机方向**的链路**已打通**。桌面端登录后把本机 bridge 地址与随机 token 上报服务端（`desktop_device` 表，按账号存储），服务端经 `resolve_desktop_bridge(account_id, purpose=...)` 动态解析出该账号默认在线设备的 bridge，替代静态 `DESKTOP_BRIDGE_URL/TOKEN`；静态配置仍作回退。容器内 `host.docker.internal` 可达宿主机回环（已实测）。实现细节见 [product-vision.md §4.1](../product-vision.md)。
>
> **宿主壳关联**：本文描述的 `os_automation_worker.py`（及 browser/computer/render/wake worker）由桌面客户端托管与分发——Windows 桌面端以单一 `yujianwo-worker.exe`（PyInstaller + worker_super 子命令入口）随安装包携带，Electron 主进程 spawn 启动（开发模式回退 python 脚本）。桌面壳架构见 [09-desktop-client.md](./09-desktop-client.md)。

## 目标

让用户在钰见我 用户端自然语言提出本机文件操作任务（例如“读一下 C 盘的项目代码”“改一下配置并重启后回滚”），
由平台 Agent 调用宿主机自研 worker，在真实操作系统安全目录内执行读取、搜索、V4A 补丁修改、
回收站删除/恢复与写前快照回滚——纯 Python，不依赖外部 CLI。

## 架构

```text
用户端 / 首页助手 / 平台回收站
  → AssistantAgentService 挂载 os_file_task / os_recycle_bin / os_snapshot / os_terminal（内置工具）
     （构建期注入 requester=account_id；computer_action 同）
  → resolve_desktop_bridge(account_id, purpose="/file")
     ├─ 动态：desktop_device 表（该账号默认在线设备的 bridge_origin + 解密 token）
     └─ 回退：DESKTOP_BRIDGE_URL/TOKEN 或 OS_AUTOMATION_URL/TOKEN（静态）
  → 桌面端本地能力桥 desktop/bridge.js（127.0.0.1:9876）
  → 宿主机 os_automation_worker.py（api/scripts/os_automation_worker.py，HTTP 8765）
     ├─ /file      → read / list / search / V4A patch（preview 只读 dry-run；apply 写前快照）
     ├─ /recycle   → delete（移入回收站）/ list / restore / purge
     ├─ /snapshot  → rollback_file / rollback_turn / list_snapshots
     └─ /exec      → 终端命令（Windows: cmd / gitbash；执行前删除命令守卫 fail-closed）
```

> 所有对用户主机 worker 的 HTTP 调用由 `providers/worker_client.py` 单点承载
> （`call_host_worker(purpose=..., static_url_env=..., unavailable_error=...)`）：
> 动态 bridge 优先、静态凭证回退、统一鉴权与错误文案；消费方为 `host_os` 四工具
> （`/file` `/recycle` `/snapshot` `/exec`）、`browser_automation`（`/browser`）、
> `computer_control`（`/control`），各工具模块只保留同名薄包装 `_call_worker`
> （既有单测的注入点）。**2026-10-04 完成收编**：此前六份近似副本（差异仅在 purpose、
> 静态回退 env 名、不可用文案与超时推导）已全部收敛到该单入口，禁止再新增同构副本。

本地能力桥（`desktop/bridge.js`，`127.0.0.1:9876`）的路由表——服务端工具不直接连 worker，
统一经 bridge 转发到对应 worker：

| 桥路由 | 目标 worker | 端口 |
| --- | --- | --- |
| `POST /file` | os worker | 8765 |
| `POST /recycle` | os worker | 8765 |
| `POST /snapshot` | os worker | 8765 |
| `POST /exec` | os worker | 8765 |
| `POST /browser` | browser worker | 8766 |
| `POST /control` | computer worker | 8767 |
| `POST /render` | render worker | 8768 |
| `POST /artifact` | render worker | 8768 |

> ⚠️ **服务端工具必须经 `resolve_desktop_bridge(account_id, purpose=...)` 解析 bridge，勿只读静态 env**
> （如 `DESKTOP_BRIDGE_URL/TOKEN`、`OS_AUTOMATION_URL/TOKEN`）：桌面端 bridge token 由主进程每次启动
> 随机生成，只有注册到 `desktop_device` 才能解析到（见上文「历史缺陷」）。`purpose` 传入目标路由
> （如 `/render`、`/artifact`、`/file`），解析结果即该账号默认在线设备的 bridge 地址与 token。

### 浏览器自动化（`/browser`，2026-10-30 修复）

`browser_action` 是**同一会话内多步操作**（打开 → 读取 → 点击 → 填写 → 再读取），
worker 必须持有持久页面：

- **会话键 = conversation_id**：工具工厂从 `_build_tool_context` 取 `session_id`，随每次
  动作传给 worker；worker 按会话持有 Playwright `context/page`，空闲 10 分钟或
  `close`/`cancel` 时销毁。历史实现每次请求 `launch → new_page → close`，`navigate`
  返回时页面已销毁，后续 `type` 在空白页等 30s 超时——这就是 `Page.fill: Timeout
  30000ms exceeded` 的根因。工作区模式（P2）同样按 `session_id` 分 page：
  `agent_workspace_browser.py` 共享一个 persistent context、每个会话一个 page
  （最多 4 页），登录态共享但页面状态互不影响。
- **空闲回收只看真实动作**：`last_view`（工作台截图轮询）与 `last_action`（导航/点击/
  输入等）分开，reaper 与 `MAX_SESSIONS` 淘汰只用 `last_action`。否则工作台每 2s
  截图会让 Chromium 永不回收（2026-12-11 修复）。
- **页面事实优先**：`navigate`/`snapshot` 返回 `text` 与 `elements`（可见输入框/按钮/
  链接的 tag/type/name/placeholder/aria/text + 建议 selector）。模型应按 snapshot
  事实选择 selector，失败时 worker 回传新的 `elements`，不重复同一选择器。支持
  CSS / `text=` / `role=` / `placeholder=` / `label=` / `testid=`，并在主页与 iframe
  中查找。
- **取消链路**：用户点停止 → 前端中止 SSE → 后端生成器 `finally` 取消本轮 CancelToken
  → `function_call_agent` 在工具执行前后检查令牌，并为未执行工具补 ToolMessage 闭合；
  `browser_action` 的看门狗线程检测到令牌后向 worker 发 `cancel`（关闭页面），正在
  await 的 Playwright 动作立即以 `Target closed` 结束。工作区模式下看门狗经
  `workspace_browser_client.cancel()` 发独立 exec 请求调容器内桥的 `cancel`，不受
  正在阻塞的动作请求影响。审批等待中也检查令牌，避免用户停止后仍留下 600s pending 确认。
- **风险分档**：`browser_action` 不再整条登记为 high；navigate/snapshot/scroll/back/
  get_images/console/screenshot/wait 只读免确认；click/type/press 归入 **medium + 本机写入
  后果**，用户默认已授权本机写入时由 ActionReviewService 直接放行，**不再每次弹卡**。
  用户关闭「本机写入」自动授权、或管理员在工具治理中设 `require_confirmation=true` 时，
  才按 medium/high 确认；真实的发布/支付/删除仍走各自工具的红线。
- **通道解析单一入口**：`browser_action` 与工作台都经
  `internal/service/workspace_browser_client.py` 判定「工作区可用 → 容器内桥，否则
  P0/桌面 bridge」；工作区不可用冷却 5 分钟后静默回退 P0。工作台结果带
  `channel: "workspace" | "host"`，前端据此提示执行面。
- **右侧工作台**：工具结果携带 `workbench={"type":"browser_session","id":<conversation_id>,
  "device_id":...,"channel":"workspace"|"host"}`，前端打开 `BrowserSessionPanel`，经
  `GET /space/browser-sessions/<conversation_id>` 轮询截图（工作区桥的 `screenshot_b64`
  统一转成 `image_data_url`）；没有会话时返回 `no_session`，不会因轮询而新建 Chromium。
  面板支持**手动后退 / 刷新 / 输入网址打开 / 截图点击 / 键盘输入 / 常用按键（Enter/Escape/Tab）
  / 适应宽度 / 全屏**，经 `POST /space/browser-sessions/<conversation_id>/action` 复用同一个
  worker 会话（`navigate` / `back` / `click` / `type` / `press` / `scroll` / `wait` /
  `click_xy` / `type_text` / `press_key`；`reload` 由快照 URL 转 `navigate`）。坐标动作只
  在工作台手动路径开放，不进 `browser_action` 的模型 schema——避免 Agent 按坐标误点。
  按会话归属校验，不新建第二套执行链，也不经过 Agent 审批（用户本人操作自己的浏览器）。
  工作台宽度可拖拽（默认按视口 40% 取 480–760px，1920 宽屏为 760px；上限 1200px 且不超过 70vw 与中间列最小宽度）。
- **工作区结果统一后处理**：工作区分支与 P0 共用 `_finalize_result`（workbench 声明、
  `screenshot_b64` 剥离、取消/错误分类、预算提醒）。此前工作区分支直接 `return`，
  导致「工作区模式下面板不打开、截图进模型上下文、停止无效」（2026-12-11 修复）。
- **handoff 人工接管（2026-12-12）**：验证码/登录命中时 `browser_action` 返回
  `agent_directive.kind=handoff`（保留 `error_code=captcha_blocked` 排障）；
  `FunctionCallAgent._handle_browser_handoff` **复用 tool_confirmation 等待框架**创建
  确认并阻塞（`allow_suspend=False`，避免 30s 挂起宽限把本轮提前收口），用户在工作台
  完成验证/登录后点「继续」→ `POST /space/browser-sessions/<id>/handoff/continue`
  → `ToolConfirmationService.confirm` → agent 收到「先 snapshot 再继续」的结果，
  同一轮继续。工作台经 `GET /space/browser-sessions/<id>/handoff` 轮询 pending 状态；
  不新建第二套等待/恢复状态机。超时/取消时确认记录收口，agent 返回可读终态。
- **多标签（2026-12-12）**：`browser_action` 支持 `tab`（navigate 无 tab 用 `default`，
  传新 id 新建标签）、`tabs`（列出标签与当前 tab）、`close_tab`（关闭指定标签，
  `default` 不可关）。同一会话最多 4 个标签；动作/截图结果带 `tab`，工作台显示
  标签条并按 tab 查询截图。工作区桥以「一个会话一个页面」呈现为单标签，
  暂不支持同会话多 tab。
- **会话策略（2026-12-12）**：`browser_action` 支持 `read_only`（拒绝点击/输入/按键/
  滚动/上传/下载，仍允许导航/读取/截图）与 `allowed_origins`（按 origin 精确匹配，
  拒绝越界导航与非白名单页面上的动作）。策略随会话保存：首次动作设置、后续继承，
  显式传值可更新。P0 worker 与工作区桥共用 `scripts/browser_policy.py` 单一实现；
  工作台快照返回 `policy`，面板显示「只读 / 仅限指定站点」标签。popup/iframe 的
  顶层导航仍受主页面策略校验，按 tab 的细粒度策略留到多标签阶段。
- **文件互传（2026-12-12）**：
  - 工作区模式：`upload_file` / `download_file` 用 `/work` 路径（shell 与浏览器共享目录）。
  - 云端/桌面模式：`upload_file` 支持 `file_url`（http/https，API 先做 SSRF 与 20MB
    校验后下载，再以 base64 传给 worker 的 `set_input_files` buffer）；`download_file`
    由 worker 以 base64 返回，API 落文件中心产物
    （`FileCenterService.save_generated_asset`），结果只返回 `artifact`，base64
    不进模型上下文；worker 临时文件在 `finally` 删除。`path`（/work）在非工作区
    返回 `missing_file_source`，提示改用 `file_url`。

**解析路径只有一条（工具与平台回收站同源）**：Agent 工具（`os_file_task` /
`os_recycle_bin` / `os_snapshot` / `os_terminal` / `computer_action`）与平台回收站的
`restore` / `purge` 本机文件，**都经 `resolve_desktop_bridge`** 解析 bridge，
不存在两套逻辑。`recycle_bin_handlers._worker_recycle_endpoint(account_id)` 与工具侧
同源；归属账号取自回收站条目的 `_owner_account_context()`（`deleted_by_type` 为
`user`/`agent` 时用 `deleted_by`，`admin` 条目不含账号语义故返回 `None` 退回静态配置）。

> **历史缺陷（已修复）**：`_worker_recycle_endpoint` 曾只读静态 env，不调
> `resolve_desktop_bridge`。桌面端 token 是每次启动随机生成的
> （`desktop/main.js` 的 `randomBytes(24)`），只有注册到 `desktop_device` 才能解析到；
> 因此在**未配静态 env 的纯动态注册场景**下，「agent 删了本机文件 → 用户在平台回收站
> 里恢复/销毁」必然失败（统一报 `desktop_bridge_resolver.DESKTOP_UNAVAILABLE_MESSAGE`：
> 「没找到可用的本机连接……」），见 `api/internal/service/desktop_bridge_resolver.py`），
> 而同一账号的 Agent 工具却能正常工作。回归测试见
> `api/test/internal/service/test_recycle_bin_handlers.py::TestWorkerRecycleEndpointResolution`。

**设备相关用户面文案（2026-11-15 精简）**：三条统一文案从「技术公报」改为
「在哪执行 + 下一步点哪」，并且**不再向用户暴露内部 env 名**
（`OS_AUTOMATION_URL` / `DESKTOP_BRIDGE_URL` 只留给管理员/文档）：

| 常量 | 场景 | 文案 |
|---|---|---|
| `CLOUD_DEVICE_REQUIRED_MESSAGE` | 云端会话调本机工具、未选设备 | 这一步需要在你的电脑上执行：请先在设备列表里选一台设备，或打开桌面客户端。 |
| `DESKTOP_UNAVAILABLE_MESSAGE` | 账号没有在线设备 | 没找到可用的本机连接：这个账号还没有在线的桌面设备。请打开桌面客户端并保持登录，或先在设备列表里选一台设备。 |
| `DESKTOP_DEVICE_OFFLINE_MESSAGE` | 绑定的设备离线/解绑 | 指定的设备当前不可用（离线或已解绑）。请确认它在设备列表里在线，或换一台设备重试。 |

`failure_policy.SYSTEM_FAILURE_MARKERS` 是识别「系统失败/交接文本」的单一权威，
**改上述任一文案必须同步它**，否则日记/首页意图会把交接句当成用户经历
（2026-11-02 历史 bug）。

工具 `hard_stop` 的收尾交接句同步精简（`function_call_agent._extract_hard_stop_answer`）：
原文「任务已停止：不会再用终端、沙箱或静态抓取替代执行。请先在桌面端启动并登录后重试，
或告诉我改用其他方案。」→「这一轮我先停在这里，不会绕开它硬做。你准备好后告诉我继续。」
——「不会再用终端/沙箱替代」是内部策略，与前面的 reason 重复说同一件事。

平台容器运行在 Docker 内，默认不直接接触宿主机磁盘。宿主机侧常驻轻量 HTTP worker，
以 `Bearer <OS_AUTOMATION_TOKEN>` 鉴权，所有文件操作限制在安全根目录内
（`OS_AUTOMATION_SAFE_ROOT`，缺省当前用户主目录）。

### 电脑控制：UIA 快速路径（`ui_*`，2026-12-17）

`computer_action` 在既有 cua-driver / pyautogui 之外新增 **Windows 本机 UIA 快速路径**（复用同一 `/control` 路由，bridge 不新增路由、不新增服务）。设计来源与完整实测见 [docs/research/2026-12-16-ui-text-stream-mvp.md](../../research/2026-12-16-ui-text-stream-mvp.md) §6.10–§6.15。

**单一权威模块** `api/scripts/ui_fast_path.py`（仅被 `computer_control_worker.py` 引用；宿主机依赖全部延迟导入 `uiautomation` / `win32gui` / `win32ui` / `PIL`，缺依赖返回结构化错误）：

- 纯逻辑（可单测）：
  - `clean_label` / `name_key` / `normalize_role`（去零宽字符、压缩空白、casefold、`xxxControl` 去后缀）；
  - 双指纹：`strict_fingerprint`（整段文本流 sha1，显示值变化即变）与 `structural_fingerprint`（只取可见交互元素 role+name+bbox 排序哈希，忽略显示值/非交互文本）；
  - `resolve_target(elements, name, action, role)`：按 name 精确解析，`click` 限 `CLICK_ROLES`、`set_value` 限 `VALUE_ROLES`，可选 role 消歧；重名返回 `ambiguous_target`、角色不允许返回 `role_not_allowed`；
  - `build_stream_from_nodes`：UIA 节点 → 过滤离屏/零尺寸/窗外节点 → `stream_text`（`WINDOW "标题" rect=[...]` + 每行 `[id] Role "name" @x,y,wxh interactive/disabled/val=...`）+ `elements`/`lines`/`stats`；
  - `parse_ndjson_actions`（逐行一个 JSON 动作，忽略空行与 ``` 围栏；坏行抛带行号的 `ValueError`）；
  - `LoopGuard(max_repeat=2)`（连续相同变更动作第 3 次拒绝）；`diff_roi(prev, cur, threshold)`（PIL 像素差 > threshold 的包围盒；同尺寸无变化返回 None）；`normalize_ui_action`（`ui_click`/`ui_set_value` → `click`/`set_value`，校验 name/text/长度）。
- 进程内缓存与基线：
  - `UiStateCache(max_windows=8, max_layers=2, ttl_seconds=600)`：每窗口保留最近 2 层文本流层（stream_text/elements/lines/双指纹/时间/耗时/version），LRU + TTL 淘汰，`stats()` 可观测；内存结构，不落盘。
  - `RoiGateStore(max_entries=8, ttl_seconds=300)`：每窗口只保留上一帧 PIL 图做变化基线。
- 宿主机适配：
  - `resolve_window_hwnd(hwnd/pid/window_id/title)`：显式句柄（`hwnd` 或整型 `window_id`，按序命中有效 IsWindow 即用）> `pid`（最大可见窗口）> `title`（子串，最大面积）；**显式选择器已给出但解析失败时直接报错，绝不静默回退当前前台窗口**；只有未给任何选择器时才用当前前台窗口。
  - `observe_window(hwnd=...)`：UIA 树采集 → `build_stream_from_nodes` → `layer`（含 `key=str(hwnd)`、`title`、`window_rect`、`stream_text`、`elements`、`lines`、`fingerprint`、`structural_fingerprint`、`capture_ms`/`serialize_ms`/`truncated`）。
  - `execute_ui_action(hwnd, action, layer, dry_run=False, wait_time=0.02)`：按缓存层 `path` 重新定位 live 控件 → 校验 live role/name 与包围盒（容差 8px；不一致 = `stale_cache`，不执行）→ `click` 依次尝试 `Invoke(waitTime=0.02)` / `Select` / `Toggle` / `DoDefaultAction`（`TypeError` 时退回无参调用），`set_value` 走 `ValuePattern.SetValue(text, waitTime=0.02)`；`dry_run` 只解析目标并返回 `matched`，不触碰 UIA；错误 code：`invalid_action` / `element_not_found` / `role_not_allowed` / `ambiguous_target` / `stale_cache` / `uia_unavailable` / `execute_failed`。
  - `window_screenshot(hwnd)`：窗口最小化/尺寸无效直接报错；在窗口 rect 内取 3×3 内缩采样点用 `WindowFromPoint` 所属根窗口判断是否遮挡：
    - 未遮挡：PIL `ImageGrab.grab(bbox=窗口 rect)` → `capture_method=screen_grab, occluded=false, reliable=true`；
    - 被遮挡：`PrintWindow(hwnd, hdc, PW_RENDERFULLCONTENT=2)` 抓窗口自身内容 → `capture_method=printwindow, occluded=true, reliable=false, warning=...`（不采遮挡窗口；但部分 UWP/硬件加速窗口可能返回滞后帧）；
    - PrintWindow 失败：退回屏幕抓取并标 `reliable=false` + `warning`。
  - `screenshot_change(hwnd, store, threshold=12)`：截屏 + 与 `RoiGateStore` 上一帧 diff → `ok/changed/first_frame/bbox/roi_fraction/capture_method/occluded/reliable/warning/capture_ms/diff_ms`。

**Worker 接入**（`api/scripts/computer_control_worker.py`，经 `/control` 路由）：

| 动作 | 参数 | 行为 |
|---|---|---|
| `ui_observe` | 窗口选择器（`hwnd`/`pid`/整型 `window_id`/`title`）；`include_stream`（默认 true）、`refresh`（默认 true） | 采集 UIA 文本流并写入 `_UI_CACHE`；返回 `stream_text`、双指纹、`stats`、`capture_ms/serialize_ms/total_ms`、`cache` 统计；`refresh=false` 命中缓存返回 `cache_hit=true`（约 0.1ms）；`include_stream=false` 省去 stream_text |
| `ui_click` | 窗口选择器 + `name` 必填、`role` 可选、`dry_run`（默认 false） | 优先用缓存层（无则自动先 observe 一次）；解析目标 + live 身份校验 + 快速 Invoke；`dry_run=true` 只返回 `matched` |
| `ui_set_value` | 窗口选择器 + `name` 必填、`text` 必填（≤4000）、`role` 可选、`dry_run` | `ValuePattern.SetValue(text, waitTime=0.02)` |
| `ui_execute_plan` | 窗口选择器 + `steps=[{action:"ui_click"|"ui_set_value", name, role?, text?, dry_run?}]` 或 `plan`（NDJSON 字符串）；`dry_run`（默认 false）、`stop_on_error`（默认 true）、`refresh_after`（默认 true）、`include_stream`（默认 true） | 顺序执行计划；整份计划共用同一个缓存层（避免每步重抓）；每个成功且非 dry 的步骤才继续（默认遇错停）；执行后 `refresh_after=true` 重观测并返回 `post_observe` 最新文本流；仅在**执行前**阶段错误 `stale_cache`/`element_not_found`/`ambiguous_target` 时重观测并重试该步一次（`reobserved=true`）；`execute_failed` 可能已生效，不自动重试；超过上限的循环被熔断（`loop_detected`）；`dry_run` 不触发循环熔断、不更新 `post_observe` |
| `ui_screenshot_change` | 窗口选择器 + `threshold`（0–255，默认 12） | 调用 `screenshot_change(..., _UI_ROI_GATE)`，仅回传变化 ROI/元信息，不返回图像字节 |

- 进程级状态：`_UI_CACHE`、`_UI_LOOP_GUARD`（`max_repeat=2`，签名含 `hwnd + action + name + role`，`set_value` 再含 `text`；同一窗口连续相同变更动作第 3 次拒绝，不同动作/窗口重置计数）、`_UI_ROI_GATE`；`_reset_ui_fast_state()` 清空（测试/排障）。
- 校验与路由：`ui_*` 动作**必须整批都是 `ui_*`**，与 cua/pyautogui 动作混排校验失败（HTTP 400，`ui_* 快速路径动作不能与其它动作混排`）；不支持 `target=android`；`hwnd`/`pid`/`window_id` 必须为正整数（拒绝 cua 的 UUID 字符串，避免误解后回退前台）；bool 字段做严格解析（`true/false/1/0/yes/no`）。
- 后台执行语义：`_will_use_foreground` 对 `ui_*` 返回 `False`（UIA 后台，不抢焦点/不移动真实鼠标），不走前台接管闸门、不触发 `computer_action` 轨迹上报；`/control` 与桌面 bridge 路由不变。
- 错误语义：业务错误 HTTP 200 + `{ok:false, code, error, results}`；校验失败为 HTTP 400；Worker 顶层的 `ok` 取首个失败动作的 `code/error`，`results` 保留逐动作回执。缺依赖（非 Windows/未安装 `uiautomation`/`pywin32`）返回 `code=uia_unavailable`，**不静默降级**到 cua/pyautogui。
- 工具入口：`computer_action` 的 `ComputerActionInput.actions` 描述、工具 `description`（`computer_action.py`）与 `computer_action.yaml` 均声明 `ui_observe/ui_click/ui_set_value/ui_execute_plan/ui_screenshot_change`、参数与 `dry_run/loop_detected/post_observe/roi_fraction` 等回执；不新增也不放宽审批档位（沿用 medium + 后果授权）。
- 打包与依赖：`api/scripts/pyinstaller/worker.spec` 通过 `collect_all('uiautomation')`、`collect_all('comtypes')` 收集 UIA（含 `bin/UIAutomationClient*.dll`）并显式收集 `win32gui/win32process/win32api/win32con/win32com/pythoncom/pywintypes`（构建环境缺包时跳过）；`api/requirements-workers.txt` 登记 `uiautomation==2.0.29; platform_system == "Windows"`。**需重打 `yujianwo-worker.exe` 与桌面端安装包后真机生效；只重启服务端不会更新设备侧 worker。**

**实测记录（2026-12-17，Windows 宿主机真实窗口 + 真实 `/control` HTTP）**：

| 场景 | 实测结果 |
|---|---|
| Calculator（76 元素 / ~3.1KB 文本流）`ui_observe` | capture 38–120ms、HTTP wall 66–200ms（缓存命中 0.1–0.2ms / HTTP 1.4ms） |
| Calculator 5 步真实计划（Clear → Seven → Plus → Eight → Equals → 显示 15） | 计划总 210–252ms（HTTP 211–263ms），单步 Invoke 29.8–33.7ms（默认 `waitTime=0.5s` 对照 517ms），`post_observe` capture 53–87ms；`strict_fingerprint` 变化、`structural_fingerprint` 不变；`Display is 15` 正确 |
| Calculator dry-run / 错误 / 熔断 | dry-run 0.1–0.5ms 不改界面；未知控件 `element_not_found`；第 3 次相同 `Zero` 点击 `steps_ok=2` 且第 3 步 `loop_detected`；混排 HTTP 400 |
| 变化门控（可见窗口：计算器可见态 + Tk 测试窗） | `screen_grab` 30–59ms + diff 0.6–2.2ms；静态帧 `changed=false`；Tk 标签 0→77 变化 bbox `[166,134,213,167]`、`roi_fraction=0.015368`、`reliable=true` |
| 变化门控（遮挡窗口：Calculator 在 ZCode 后面） | `printwindow` 13.5–75.6ms、`occluded=true/reliable=false`；稳定帧 `changed=false`（不再把遮挡窗口的终端光标误报为窗口变化）；Calculator 等 UWP 窗口遮挡时 PrintWindow 可能返回滞后帧（已在 warning 标注） |
| Edge 真实窗口 | `ui_observe` 159 元素 / 8094 字符 / capture 718.9ms（HTTP 721.8ms）；从文本流取可交互 Button 做 `ui_click dry_run` 绑定成功（matched Button id=2，0.3ms，未执行任何点击）；页面内容不落日志 |
| Frozen worker exe（按 `worker.spec` 本地重建，约 339MB） | `yujianwo-worker.exe computer --port 8798` 真实 `/control`：`ui_observe` 81 元素/3355 字符、HTTP 211ms（capture 139.5ms）；`ui_click dry-run` 0.7ms；`ui_execute_plan` Clear 187.2ms（Invoke 70.5ms、post_observe capture 114.7ms）——确认 `scripts.ui_fast_path` / `uiautomation` / `pywin32` 已随包收集。正式桌面安装包仍需按发版流程重打包分发 |
| **真实应用环境完整链路**（2026-12-17 17:xx，已安装钰见我 Dev 0.1.57 替换为重建 worker exe + 重启 API/Celery 容器加载 `DEV_RELOAD=0` 新代码；备份旧 worker 在 `api/tmp/ui_stream_mvp/installed-worker-old-0.1.57.exe`） | ① API 容器内 `ComputerActionTool(requester=NILL)` → `call_host_worker` → `resolve_desktop_bridge`（DB 动态解析 `http://host.docker.internal:9876`）→ Electron bridge → 已安装 desktop 托管的新 worker → Calculator：`ui_observe` 81 元素/3355 字符（wall 81.4ms / total 75.5ms / capture 74ms）；缓存命中 0.7ms；dry-run click 0.8ms / 5 步 plan 1.7ms；真实 5 步 `ui_execute_plan`（NDJSON 输入）260.5ms / wall 266.8ms，单步 35.8–40.4ms、method=invoke、`cache_hit=true`、`post_observe` capture 69.3ms、显示 15、strict 变/structural 不变；未知控件 `element_not_found`；3 次相同 Zero `loop_detected`（steps_ok=2）；`ui_screenshot_change` screen_grab `reliable=true` capture 49.8/28.6ms，静态 `changed=false`；结束后恢复显示 0。② Edge 真实窗口：`ui_observe` 159 元素/8094 字符/capture 1090.6ms/wall 1149.3ms，`ui_click dry_run` 1.2ms 绑定 Button id=2。③ 旧动作回归：`list_windows`/`screenshot` 走 cua 后端仍成功（5.6s/6.3s）。④ 真实 Agent/HTTP 对话链路：临时 web 会话（测后定向删除）→ `POST /assistant-agent/chat/background`（HTTP 202，`device_id` 绑定 NILL 设备 + `new_conversation=true`）→ Celery run 49 帧 completed；模型实际调用 `computer_action`：`ui_observe`（工具耗时 168ms）→ `ui_execute_plan`（5 个 `ui_click` 步骤，耗时 312ms，`cache_hit=true`、`steps_ok=5`、单步 invoke 39.1–40.4ms）→ 最终回复 7+8=15、`Display is 15`；未触发审批阻塞/未走旧 capture 动作；测试会话 `6d8ed6d8-1aeb-4d21-944e-03fc000771e4` |

**测试**：`api/test/scripts/test_ui_fast_path.py`（纯逻辑 + 假控件 live 身份/执行器 + 截屏元信息 + 窗口选择器防误回退）、`api/test/scripts/test_computer_control_worker_ui_fast.py`（校验/路由/缓存/重观测重试/循环熔断/计划执行）、`api/test/internal/core/tools/test_computer_action_ui_fast.py`（schema/工具描述/透传）+ 既有 `test_computer_control_worker.py` / `test_computer_action_tool.py` 共 139 passed（`python -m pytest ... --noconftest`；另加 `test_worker_spec.py` 共 142 passed，含 `test_worker_super.py`/`test_gui_drivers.py` 的扩展回归 180 passed）；真实冒烟脚本见临时目录 `api/tmp/ui_stream_mvp/ui_fast_path_smoke.py`（gitignored，可重跑）。

**边界与未实现（明确口径）**：

- 仅 Windows + `uiautomation` 可用时生效；非 Windows/缺依赖返回 `uia_unavailable`。
- 桌面端级「双 Esc 紧急停止、物理接管检测、操作覆盖层排除自身」属于桌面原生钩子，**本轮未实现（愿景设计、未实现）**；本轮实现的护栏是 dry-run、live role/name/bbox 身份校验、循环熔断、遮挡/可靠性标注。
- 不实现每用户本地 LLM/VLM 与持续云端视频/音频流（多租户成本/部署硬阻塞，见 research §6.15）。
- UWP/硬件加速窗口（如 Windows 11 计算器）在被遮挡/部分后台场景的截屏像素可能滞后于 UIA 状态，此时返回 `reliable=false` + warning，调用方不得当作可靠帧；可见 GDI 窗口（Win32/Tk 等）截屏正常。
- Edge 等大窗口 UIA 采集约 0.7s（159 元素）：仍不是「实时流式」，但通过本地缓存层 + `ui_execute_plan` 顺序执行把单步动作压到 30ms 级；模型规划延迟仍占整任务大头（见 research §6.15）。

## 安全模型

1. worker 仅接受 `Authorization: Bearer <OS_AUTOMATION_TOKEN>` 的请求，缺省监听回环地址。
2. `/file` 的 V4A 补丁：
   - `mode=preview`：只读 dry-run——在临时副本上模拟补丁，校验路径/格式/可应用性，
     不修改真实文件、不删除文件、不移入回收站。响应仍携带 `approval_token` 仅为兼容旧客户端结构。
   - `mode=apply`：直接执行（**无需逐次人工确认**）。每次真实写文件前自动捕获写前快照
     （fail-closed：快照失败拒绝本次写）；删除类操作移入本机回收站（可恢复）。
3. **回滚兜底取代人工确认**：
   - 改错 → `os_snapshot` `rollback_file`（单文件）或 `rollback_turn`（按用户消息轮批量恢复）。
   - 误删 → `os_recycle_bin` `list` + `restore`。
   - 快照全存宿主机本机隐藏目录（`<safe_root>/.yujianwo_snapshots`），默认留存 7 天后 GC 清理。
4. `os_file_task` 已移出 `ToolPolicy._DEFAULT_HIGH_RISK_TOOL_NAMES`：Agent 修改本机文件不再弹
   高风险确认窗口（由快照+回收站自愈闭环兜底）。其余工具（send_email/execute_code/
   computer_action 等）仍进入审查链路，但**用户已授权对应后果时不再弹卡**；**browser_action
   自 2026-10-30 起降为 medium，2026-10-31 起 click/type 按「本机写入」后果授权自动放行**
   （用户关闭本机写入授权或管理员强制确认时仍会确认，见下方「浏览器自动化」）。
5. **动作审计不放开**：os_file_task/os_recycle_bin/os_snapshot 的每次调用仍以
   AgentThought（AGENT_ACTION 事件，含谁/哪台设备/工具入参/结果）全程记录，
   与高风险名单解耦（名单只决定是否弹确认，不决定是否审计）。
6. 越界防护：任何路径先经 `_is_path_within`/`_resolve_safe_root` resolve 判定，dry-run 与
   apply 口径一致，含 `..` 段的越界路径一律拒绝。
7. **敏感读取黑名单**：写/删免确认放开后，读取面由 worker 读黑名单兜底——
   `/file` read/search 命中敏感路径（`~/.ssh` 私钥、`.env*` 密钥文件（`.env.example`
   除外）、`id_rsa`/`*.pem`/`*.pfx` 私钥类文件、浏览器凭据目录
   `User Data`/`Login Data`/`logins.json`/`key4.db`、`.aws`/`.kube`/`.gnupg`/`.npm`
   等凭据目录、`.yujianwo_recycle`/`.yujianwo_snapshots` 自管目录）直接拒绝且不读取内容；
   search 还会以 rg 排除 glob 跳过敏感目录与文件，敏感路径不进搜索结果。
8. **终端（`/exec`）删除守卫（fail-closed）**：终端是任意命令通道，若放行物理删除命令即可
   绕过「删除只进回收站」治理，因此 worker 在执行**前**扫描命令文本，命中删除语义即拒绝执行
   并引导改用 `os_recycle_bin`（统一文案含删除工具名）。覆盖形态：
   - 删除命令名：`rm`/`del`/`erase`/`rd`/`rmdir`/`unlink`/`Remove-Item`/`ri`/`shred`/`sdelete`/
     `trash`/`format`/`diskpart`（含去路径前缀、去 `.exe` 等后缀、大小写、引号拼接 `r''m`）；
   - 命令包装器：`sudo`/`doas`/`env`/`nohup`/`timeout`/`wsl` 等前缀后接删除命令同样命中；
   - 组合形态：`xargs rm`、`find -delete` / `find -exec rm`、`git rm` / `git clean`、
     `robocopy /MIR`、`rsync --delete`；
   - 嵌套解释器内联代码：`cmd /c`、`bash -c`、`sh -c`、`powershell -Command`、`python -c`、
     `node -e`、`perl -e`、`forfiles /c`（递归 ≤3 层，超限同样拒绝而非放行）；
   - 编码载荷：PowerShell `-EncodedCommand` 与内联代码中的 `b64decode(...)`/`atob(...)`
     解码后再扫描；
   - 脚本文本件：`bash script.sh` / `python script.py` 读取脚本内容递归扫描（二进制跳过）；
   - 管道到解释器：`curl ... | bash`（内容不可审计，直接拒绝）；
   - 删除 API 模式：`shutil.rmtree`、`os.remove/unlink/rmdir`、`.unlink()`、
     Node `fs.rm/rmSync/unlinkSync`、`.NET [IO.File]::Delete` 等。
   执行面同时收窄：工作目录必须落安全根内（越界回退安全根）、子进程环境剥离 worker 自身
   凭证 token（防 `echo %OS_AUTOMATION_TOKEN%` 反调 worker）、超时（默认 60s／上限 300s）
   杀进程树、stdin 关闭、输出上限 200K 字符。
   **已知绕过面（守卫是护栏而非形式化沙箱，不承诺穷尽）**：shell alias 内联定义后调用、
   把删除逻辑藏进被 import 的第三方模块、运行时动态拼出的删除命令——属「代码即数据」的
   不可判定问题，由提示词约束 + 平台侧调用审计兜底。命中与误伤取舍按 fail-closed：
   字符串中出现删除命令名（如 `node -e "x=['rm','-f']"`）会被拒绝，Agent 应改用
   `os_file_task` / `os_recycle_bin` 完成任务。
9. **终端写前快照（改坏可回滚，范围跟随写入面）**：终端命令会改哪些文件无法预知，不能像
   V4A 补丁那样按目标文件精确快照，因此 `/exec` 在启动进程前做增量快照（内容寻址，与补丁
   共用 `.yujianwo_snapshots` manifest 与 `os_snapshot` 回滚链路；条目标记
   `source=os_terminal`、`taken_before=terminal`，并按注入的 `conversation_turn` 分组）。
   **快照范围 = 工作目录 + 命令文本中引用的、安全根内真实存在的目录**（Windows 盘符路径与
   GitBash 的 `/d/...` 形式都会提取）——覆盖「一条命令顺手改了 cwd 之外文件」的场景，
   治理范围跟随 Agent 的实际写入面而不是只盯 cwd；manifest 统一落安全根（多根不分裂），
   各扫描根独立维护增量基线：
   - **增量**：以 (size, mtime_ns) 指纹判断，只有自上次快照后变化的文件才重新计算哈希/落盘；
     首次进入某工作目录为全量。Worker 重启后缓存清空、自动回到全量，语义不变；
   - **排除**：node_modules / .git / dist / build / venv / \_\_pycache\_\_ / target /
     .yujianwo_recycle / .yujianwo_snapshots 等可再生或自管目录不进快照（这些目录内的
     改动不提供回滚，重装/重建即可恢复）；
   - **上限降级**：单次扫描超过 20000 文件或 500MB 时降级为"不快照"，结果携带
     `snapshot.status="skipped_too_large"` 与引导文案（建议 `working_dir` 指向具体项目
     目录），命令仍执行——不因大目录阻断终端可用性；
   - **fail-closed**：快照写入失败（磁盘满/权限异常）时**拒绝执行**命令，保证
     「执行过的命令都可回滚」这一不变式；
   - **改动清单**：执行后重新对比指纹，结果附 `changes`（modified/created/removed，
     相对工作目录、cwd 外显示绝对路径，各截断 50 条）——Agent 与用户都能看到本次命令
     实际动了哪些文件；
   - **自愈信号**：命令失败/超时且已有文件被改动时，结果附 `recovery_hint`——引导 Agent
     按 changes 自查、确认改坏后**立即自行调用 os_snapshot 回滚**（回滚是 Agent 的
     自主义务，不等用户提出；成功命令的改动不触发提示，避免误报）；
   - **回滚入口（复用，不新增）**：`os_snapshot` 的 `rollback_file`（单文件）与
     `rollback_turn`（按轮批量，覆盖该轮终端与补丁的全部改动）。
   **cmd 引号处理**：Windows 侧用字符串命令行 `cmd.exe /d /s /c "<命令>"` 而非 list 传参
   ——Python 的 `list2cmdline` 转义（`\"`）与 cmd.exe 解析规则不兼容，会把命令里的引号
   路径（如 `> "C:\a b\x.txt"`）弄坏；`/s` 剥掉外层引号、命令原文逐字传递（回归测试
   `test_exec_cmd_handles_quoted_path_with_spaces`）。

### 治理模型矩阵（能力 × 治理手段 × 边界）

治理边界必须与 Agent 的真实能力边界对齐——Agent 经电脑控制天然可达整机，若治理只覆盖
工作区，快照/回收站就会被 GUI 路径整体绕过。当前模型按**可逆性**分档：可逆操作自动化
（快照/回收站兜底），不可逆操作人审（逐次确认）并以禁令把文件操作引导回治理通道：

| 能力 | 治理手段 | 边界 | 残余风险（诚实标注） |
| --- | --- | --- | --- |
| `os_file_task`（读/搜/补丁） | 逐文件精确快照 + 删除进回收站；敏感读黑名单 | 安全根（默认用户主目录） | 超过单文件上限（50MB）的内容不做快照 |
| `os_recycle_bin`（删除） | 移入本机回收站 + 平台回收站同步（按 deleted_by_type 区分留存期） | 安全根 | — |
| `os_terminal`（命令） | 删除命令硬阻断 + 写前快照（cwd + 命令引用目录）+ `changes` 清单 + `recovery_hint` 自愈信号 | 安全根内、跟随命令实际写入面 | 排除目录（node_modules 等）不回滚；目录超限降级并明示 |
| `os_workspace_scope`（范围扩展） | 用户逐次确认（`always_confirm_tool_names`，不受轮内放行/智能审批影响）+ TTL 12h + 上限 8 个/会话 + 可撤销 | 扩展至任意目录，但每次扩展都是**用户显式批准** | 授权目录应由用户判断是否可信（确认弹窗显示目录与原因） |
| `computer_action`（GUI） | **medium + 后果授权**：纯观察动作（screenshot/capture/list_apps/list_windows）免确认；会改 GUI 状态的动作进入 ActionReviewService，用户已授权「本机写入」时自动放行（关闭授权/管理员强制确认时才弹 medium 卡）；文件操作禁令（工具描述与系统提示词双层） | 整机（GUI 天然全机可达） | 模型违反禁令经 GUI 改文件时无快照兜底——由本机写入授权与确认弹窗两层把关 |
| `os_elevated`（按需提权，2026-12-03） | 逐次确认（`always_confirm`，**不缓存授权**）+ `purpose` 白名单 + `reason` 必填进确认文案；子进程为短命单次执行 | 仅白名单端点；白名单外一律 fail-closed | UAC 是 Windows 的系统级信任边界，用户点「是」即代表整机权限；本系统只能在**动作粒度**上收窄，不能替用户判断是否该授权 |

### 按需提权（`os_elevated`，2026-12-03）

**问题**：部分操作（磁盘碎片整理、系统级清理、系统目录搬移）必须有管理员权限，而
历史实现只会回一句「请以管理员身份运行桌面客户端后重试」——**用户连命令行都不会敲，
更不会理解 UAC**。

**否决的方案**：整包 `requireAdministrator`。每次启动弹 UAC 比看不懂命令行更劝退；
且主进程 + worker + 全部工具都在 admin 上下文，一次误删的权限范围从用户目录变成整机，
现有 `needs_admin` fail-closed 检测也会恒为 True 而失效。

**采用的链路**（动作粒度提权）：

```
Agent: os_elevated(purpose="/defrag", payload={op:analyze, drive:C}, reason="…")
  → 确认卡（文案：「以管理员权限执行这一步（Windows 会弹出一次授权窗口，点「是」即可）」）
  → 桌面 bridge /elevate → 普通权限 worker
  → ShellExecuteW("runas") 拉起 yujianwo-worker.exe os --elevated-once
  → 子进程执行**一个** purpose，结果写父进程指定的文件 → 退出
```

**白名单**（`ELEVATABLE_PURPOSES`，工具侧与 worker 侧两份必须一致，有单测锁）：

| 端点 | 用途 |
|---|---|
| `/defrag` | 磁盘碎片分析/整理 |
| `/cleanup` | 系统级垃圾清理 |
| `/mover` | 系统目录应用搬移 |
| `/exec` `/exec_stream` | **以系统权限运行命令**（用户明确要求） |
| `/system` | 系统设置（进程/注册表） |
| `/file` `/recycle` `/snapshot` | 文件/回收站/快照 |

**不收 `/elevate` 自身**——否则等于提供提权放大器（子进程再提权）。
**不收 `/exec_background`**——后台任务会脱离父进程等待窗口，管理员身份无人回收。

**既有守卫不因提权而松动**：admin 子进程复用的是同一批 `_*_operation` 函数，
因此 `/exec` 仍走删除命令硬阻断（`rm`/`del`/`Remove-Item` 等 fail-closed），
`/cleanup` 仍走白名单根目录 + 时间阈值 + 保护扩展名，`/file` 仍走写前快照。

**UAC 语义**：用户点「否」→ 工具如实返回「你取消了系统授权，这一步没有执行」，
**不静默降级**到终端/沙箱绕路，也不做「记住授权 N 分钟」的缓存。

**平台差异**：Linux/macOS 的 `sudo` 需要 tty，非交互不可行 → `_elevation_supported()`
明确返回不支持，**不假装成功**。

**`needs_admin` 结果带提权指引**：`os_disk_defrag` 等工具返回
`elevatable: true` + `elevate_purpose` + `elevate_payload`，模型据此直接调
`os_elevated`，无需用户自己动手。

**边界成立性论证**：
1. 文件三件套的一切写/删都在安全根内且可回滚——自动化区域的治理是完备的；
2. 安全根之外：文件工具**硬拒绝**（`_resolve_safe_root` 越界回退），能触达整机的是
   电脑控制，而它被锁在「逐次人工确认」档——**可逆的自动、不可逆的人审**，两种治理
   模式分别匹配两类操作的风险性质；
3. 终端删除命令被 worker 端硬阻断（与工具/提示词无关的最终闸门），GUI 路径被禁令
   引导回三件套，电脑控制的确认弹窗构成最后的人审闸门。

**会话级工作区授权（已落地 2026-10-04）**：三件套与 GUI 的覆盖缺口 = 安全根之外的目录，
已实现会话绑定授权根：工具越界返回 `needs_scope_grant` → Agent 调用 `os_workspace_scope`
（高风险、**每次必确认**）→ 用户批准 → 落 `session_workspace_scope` 表（TTL 12h、
上限 8 个/会话）→ 后续调用经 `worker_client` 单点注入 `session_scopes` → worker 按
「安全根 ∪ 会话授权根」校验，scope 内享受同构治理（写前快照/回收站/删除守卫）。
未授权越界**拒绝执行**（不再静默回退，避免在错误目录执行命令）；不存在的目录仍宽容回退。
GUI 体验侧：纯观察动作免确认、轮内一次放行、管理员智能审批策略可进一步放行。
设计与落地记录见 [archive/superpowers-specs/2026-10-04-session-workspace-scope-design.md](../../archive/superpowers-specs/2026-10-04-session-workspace-scope-design.md)。

## 环境变量

在 `api/.env` 配置：

```dotenv
OS_AUTOMATION_URL=http://host.docker.internal:8765
OS_AUTOMATION_TOKEN=replace-with-strong-token
OS_AUTOMATION_SAFE_ROOT=C:\Users\Administrator
OS_AUTOMATION_SNAPSHOT_RETENTION_DAYS=7
OS_AUTOMATION_SNAPSHOT_MAX_BYTES=52428800
```

宿主机 worker 启动：

```powershell
$env:OS_AUTOMATION_TOKEN="replace-with-strong-token"
python api/scripts/os_automation_worker.py --host 127.0.0.1 --port 8765
```

健康检查：

```powershell
curl.exe -H "Authorization: Bearer <token>" http://127.0.0.1:8765/health
```

## 平台工具

内置 `host_os` provider（展示名"本机文件操作"）下工具分两档挂载：**预挂载**（`os_file_task` /
`os_recycle_bin` / `os_snapshot` / `os_terminal` / `os_workspace_scope`，模型直接可见）与
**按需挂载**（`os_system_inspect` / `os_system_control` / `os_clipboard` / `os_notify` /
`os_disk_cleanup` / `os_app_mover` / `os_disk_defrag`，关键词命中或 `request_more_tools` 申请）。

> **命名说明**：该 provider 原名 `codex_os`，现目录与 provider name 均已更正为 `host_os`（`api/internal/core/tools/builtin_tools/providers/host_os/`，DB 侧由迁移 `q3d4e5f6a7b8` 迁移）。原 Codex CLI 链路（`run_os_task` 工具 + worker `/run` 端点 + `delete_guard`）已于 2026-09-08 **整体移除**，原因是 Codex 强依赖 OpenAI（ChatGPT 登录/API key + 地区限制），ToC 不可行且 Windows 沙箱为 experimental；DB 残留由迁移 `0a1b2c3d4e6f` 清理。现存三件套为**纯 Python 自研**（`os_automation_worker.py` 中已无任何 Codex 依赖），`providers.yaml` 描述即"纯 Python 实现，不依赖外部 CLI"。**不要把 `host_os` 理解为依赖 Codex。**

- `os_file_task`：op=`read`（支持分页）/ `list`（枚举目录直接子项，目录在前，敏感项自动跳过）/ `search`（ripgrep）/ `patch`（V4A）。
  `patch` 默认 `mode=apply` 直接修改（写前自动快照）；`mode=preview` 只读 dry-run 预检查。
  `approval_token` 为历史兼容字段，apply 已不校验。`requester`/`session_id`/`conversation_turn`
  由平台注入，`conversation_turn` 随写前快照写入 manifest，供 `rollback_turn` 按消息轮回滚。
- `os_recycle_bin`：op=`delete`（移入回收站，不物理删除）/ `list` / `restore` / `purge`。
  删除天然免确认（可恢复）。
- `os_snapshot`：op=`rollback_file` / `rollback_turn` / `list_snapshots`，管理写前快照并回滚。
- `os_workspace_scope`（2026-10-04 新增）：申请把某个目录加入当前会话的工作区授权
  （用户确认弹窗显示目录与原因；高风险、每次必确认）。批准后该目录在会话内获得与
  安全根一致的治理能力；触发时机为本机工具返回 `needs_scope_grant`。授权记录落
  `session_workspace_scope` 表，worker 侧只接受真实存在的目录（自动过滤幽灵条目）。
- `os_terminal`（2026-10-03 新增，2026-10-04 重定位）：**本机任务的主力执行手段**
  （不是可选补充）——查看目录与文件、Git 操作、安装依赖、构建编译、运行测试与脚本、
  查看系统与进程信息、批量处理等，由 Agent 自主判断并主动用真实命令完成，而非逐个手工操作。
  `shell=gitbash`（默认，Unix 语法；需本机安装 Git for Windows，`GIT_BASH_PATH` 可显式指定）
  或 `shell=cmd`（Windows 原生命令）；`/health` 的 `terminal_shells` 报告两者可用性；
  非 Windows 平台两者统一映射到 `sh -c`。`working_dir` 限安全根内、`timeout_seconds`
  默认 60／上限 300。**执行前自动对工作目录做增量写前快照**（见安全模型第 9 条），
  返回结果含 `snapshot`（快照报告）与 `changes`（本次改动文件清单）；命令改坏文件时
  用 `os_snapshot` 的 `rollback_file` / `rollback_turn` 回滚。  **工具分工（写进工具描述与系统提示词规则 10/11/12）**：执行命令 → `os_terminal`；
  改写文件内容 → `os_file_task`（写前快照、可回滚，避免终端改写丢失快照兜底）；
  删除 → `os_recycle_bin`。删除类命令被硬阻断（见安全模型第 8 条），返回结构化
  `{ok:false, blocked:true, reason}` 引导改用删除工具。
  **自主可用性链路**：主链路的工具经 `assistant_agent_service` 预挂载（模型直接可见可调用）；
  multi_agent 子任务自检索走 `ToolSelectorService` 关键词快通道——`os_terminal.yaml` 的
  `description`/`task_keywords` 已覆盖「本地开发 / 项目 / 构建 / 测试 / 依赖安装 / git /
  脚本 / 系统信息 / 批量处理」等高频作业词，确保快通道按任务描述命中该工具。
  与其余 host_os 工具一致：默认 medium 风险、免确认，管理员可在 `/admin` 工具治理中
  上调风险等级或开启确认。
  **部署提示**：终端能力在 worker 侧（`os_automation_worker.py`），桌面端需更新到
  包含该版本的安装包（`yujianwo-worker.exe` 重新打包）后才可用；未更新时工具调用
  返回 404 `not_found`，`/health` 不含 `terminal_shells`。
  **随包工具链已挂 PATH（2026-10-19）**：桌面端启动 os worker 时把**渲染运行时目录**
  （`desktop/render-runtime.js` 的 `resolveRuntimePaths().runtimeDir`——打包为
  `resources/render-runtime/`、dev 为 `vendor/render-runtime/`，单一权威来源）经
  `withRuntimeOnPath` 前置进 `PATH`。于是本机命令可直接调用随包分发的 `ffmpeg` /
  `ffprobe` / 其它随包 CLI，无需写死绝对路径。**为什么必须**：此前 Agent 出片后想用
  `ffprobe` 自检成片，`where` / `which ffprobe` 连续失败（PATH 里没有），反复重试直至
  撞上工具迭代上限中断，自检未完成——成片质量无法自我确认。子进程环境由
  `_build_child_env()` 构造（只剥离平台 token、保留 PATH），故 gitbash 与 cmd 两种
  shell 均可见。

- **执行时限分层：请求时长 ≠ 任务时长（2026-11-22 重构）**。历史缺陷：`/exec` 与
  `/exec_background` 共用 `min(timeout, 300s)`，把「单次 HTTP 请求的生命周期」当成了
  「任务的执行窗口」——视频拆解、批量渲染、大批量文件处理只要超过 5 分钟必死，
  且 `os_terminal` 工具层还各自复制了一遍 300s 上限（两处权威）。

  现在按三级预算管理，**唯一权威在 worker**（`os_automation_worker.py` 常量 +
  `postgres` 无关的 env 覆盖）：

  | 层级 | 默认 | env | 语义与越界行为 |
  | --- | --- | --- | --- |
  | 前台请求 | 300s | — | `/exec`、`/exec_stream` 的同步上限；越界杀进程树并返回超时 |
  | 任务软预算 | 30min | `OS_AUTOMATION_BACKGROUND_SOFT_BUDGET_SECONDS` | `/exec_status` 返回 `over_budget=true`，**只提示不杀**（前端显示「已超预期，可停止」） |
  | 任务硬天花板 | 4h | `OS_AUTOMATION_BACKGROUND_MAX_TIMEOUT_SECONDS` | 后台任务总上限；越界 kill 进程树 + 终态 `error=timeout` |

  配套能力：

  - **统一入口** `api/internal/core/tools/builtin_tools/providers/host_background_job.py`
    （`start_background_job` / `query_background_job` / `kill_background_job` /
    `clamp_foreground_timeout` / `clamp_job_timeout`）。工具不得再自拼
    `/exec_background|status|kill` 的 payload，也不得各自复制「启动后注册 watcher」。
  - **watcher 通用化**：`FunctionCallAgent._build_tool_background_registrar` 不再按
    工具名白名单（原先只认 `os_terminal`），任何工具启动后台任务并调用
    `registrar(task_id, payload)` 都会获得进度/终态回投；轮询按已运行时长指数退避
    （1.5s→15s），长任务不会把设备与服务端打成轮询热点。
  - **可中断**：用户停止本轮时 watcher 调 `/exec_kill`（杀整棵进程树）并推「已停止」
    终态；本轮已结束的任务保留 30 分钟，可用 `os_terminal(task_id=...)` 查询/停止。
  - **状态可观测**：`/exec_status` 返回 `duration_ms`、`output_preview/lines`、
    `last_output_at`（区分「在跑」与「卡住无输出」）、`over_budget`。
  - **预检先行**：长任务工具在启动后台任务前做秒级环境预检（如 rea-video/ffmpeg
    是否可用），环境不满足直接给可读指引，不在后台空跑十几分钟才报错。
  - **部署提示**：worker 是预构建 exe，上述改动需 `python -m PyInstaller --clean
    --noconfirm worker.spec` 重编并重打桌面端安装包；只重启容器不会更新设备侧 worker。

- **设备操作时限矩阵（哪些上限管什么，2026-11-22）**。`4h` 是**单次设备操作**的硬天花板，
  不是 Agent 的持续工作上限——两者不要混为一谈：

  | 通道 | 默认上限 | admin 配置（runtime_limits） | env 兜底（最后防线） |
  | --- | --- | --- | --- |
  | `/exec`、`/exec_stream`（前台同步命令） | 300s | — | — |
  | `/exec_background`（通用后台任务） | 4h | `device_background_max_timeout_seconds` | `OS_AUTOMATION_BACKGROUND_MAX_TIMEOUT_SECONDS`（默认 24h） |
  | 后台软预算（只提示不杀） | 30min | `device_background_soft_budget_seconds` | `OS_AUTOMATION_BACKGROUND_SOFT_BUDGET_SECONDS` |
  | `/defrag`（磁盘整理，独立端点） | 4h | `device_defrag_max_timeout_seconds` | `OS_DEFRAG_MAX_TIMEOUT_SECONDS`（默认 12h） |
  | `/mover`（应用/目录搬移，robocopy） | 2h | `device_mover_timeout_seconds` | `OS_MOVER_TIMEOUT_SECONDS`（默认 2h，绝对上限 4h） |

  **配置权威与生效链**：管理员在 `/admin/global-control-config` 的「运行时限制」区调整 →
  `global_control_config.runtime_limits` → 服务端 `host_background_job.resolve_device_timeouts()`
  读取并随工具请求下发（`job_timeout_seconds` / `timeout_seconds`）→ worker 侧只做
  **绝对上限夹取**（env 兜底），admin 配错也拖不垮设备进程。**改完立即生效，不必重启
  客户端、不必重打包安装包**。env 仅在没有 admin 配置（或服务端不可达）时作为首启兜底。

  **与主动式 Agent 持续工作的关系（明确边界）**：
  - Agent 单轮执行**默认无绝对硬顶**（`runtime_limits.agent_hard_runtime_seconds=0`，
    仅 15 分钟无进展提醒）；Celery 任务无 time limit；子代理按 `stalled/lost` 判定，
    不按总时长杀。
  - 主动式 Agent 的「持续工作」来自**调度 + 多轮**（定时任务每周期一个新 run、消息排队、
    子任务续跑），不依赖任何单个超长命令。
  - 因此 4h 只影响「**单个不可分割的设备操作**」；这类操作（defrag / 搬移 / 批量渲染）
    都是可重跑的幂等操作，超时后 Agent 重试或切片即可，不会让主动性停摆。
  - 若将来出现「>4h 且不可重跑」的操作，才需要引入任务分段与断点续跑（当前**未实现**，
    也不建议提前做——现有场景没有这个需求）。

- 2026-09-24 契约扩展（observe-act 回路）：`computer_action` 动作集声明扩至 15
  （前台 7 + cua 8：`capture/list_apps/list_windows/launch_app/double_click/right_click/drag/set_value`），
  支持 `pid/window_id/element_index/element_token` 元素寻址与 `capture` 元素树观察；
  `assistant_agent_markdown_preset` 新增规则 15/16（capture 先行 → 元素寻址 → 读
  `verified/effect/escalation` 回执 → 仅结构化拒绝才升级前台；视觉分析 `vision_analyze`
  仅作辅助）。截图仅 `screenshot` 动作 + `return_base64=true` 时经 FileCenterService 落存储
  并以 `![screenshot](url)` 内联（`image_result_tool_names` 已含 `computer_action`，
  base64 不进工具结果）。

- 2026-10-13 系统能力内化（Windows-MCP 能力矩阵抽入自研，P0–P4 已落地）：
  - `host_os` 新增 4 个工具（按需挂载，关键词命中）：
    - `os_system_inspect`（只读 · medium）：`process_list`（psutil，按内存/CPU/名称排序）、
      `display_info`（ctypes 枚举多屏 + DPI/缩放）、`registry_get` / `registry_list`（winreg）；
    - `os_system_control`（写 · high + **每次调用确认**）：`process_kill`、
      `registry_set` / `registry_delete`；worker 侧 fail-closed 守卫——关键系统进程
      （PID 0/4、worker 自身与父进程、csrss/winlogon/lsass 等）拒绝终止；注册表按
      **路径段**精确匹配拒绝敏感区域（SAM/SECURITY/Lsa/Winlogon/IFEO/Policies），
      HKLM 仅允许 Software 子树，删键不递归；
    - `os_clipboard`（剪贴板读/写 · medium）；`os_notify`（系统 toast · safe，独立成工具
      避免被 control 的确认卡连坐）。
    - 通道：os worker 新增 `/system` 端点（op 分派）；桌面桥与设备网关白名单已加
      `/system` 路由——**需随桌面端发版生效**（旧版客户端返回 not_found）。
  - `computer_action` 动作集 15 → 20：
    - `wait_for`（等界面条件：text_exists/element_exists/window_exists，worker 轮询
      `get_window_state` 的 query 投影与 `list_windows`，命中回执 matched_state）；
    - `multi_select` / `multi_edit`（批量点选/填表，≤20 项，逐项回执 items/partial，
      单项失败不中断；`press_ctrl` 仅 pyautogui 后端支持）；
    - `focus_window` / `resize_window`（包装 cua `bring_to_front` 与 `set_window_frame`；
      resize 缺省字段自动取 `list_windows` 的 bounds 当前值）；
    - `type` 补 `clear` / `press_enter`；修复 `drag` 的 from_element 假支持（此前被校验
      "接受"但静默丢弃，现显式拒绝"仅支持坐标"）。
  - 真机验证（2026-10-13，宿主机；cua daemon 0.26.1）：`/system` 全 op 通过
    （进程排行/显示器/注册表读写删闭环/剪贴板往返/通知），`wait_for` 命中（attempts=1）
    与超时路径正确。

- 2026-10-19 C 盘清理内化（逆向「极智 C 盘清理」→ 自研独立实现，不复制其规则数据）：
  - 逆向方法与证据见 `docs/research/2026-10-19-cpanx-cleaner-reverse-engineering.md`：
    规则库 `data/rubbish.dat` 为逐字节位移密码（按 `code % 8` 加固定偏移），已解密出
    「软件安装信息（注册表 InstallLocation）+ 各软件缓存路径」的规则结构；系统垃圾分类由
    引擎内置路径（`CleanerCore.dll`）、`scrule.dat` 过滤规则与真实扫描结果库
    `%APPDATA%\LifeTech\Common\1\cleaner.db`（32.9 万条命中记录）交叉确认。
  - `host_os` 新增 `os_disk_cleanup`（写 · high；`list` / `scan` 为只读观察动作**免确认**，
    `clean` 为**永久删除**、逐次确认）：分类 = 用户临时文件 / 浏览器缓存 / 软件缓存与日志 /
    着色器缓存 / 崩溃转储 / 系统日志 / Windows 更新缓存 / 缩略图缓存 / 最近使用痕迹 /
    系统回收站；pagefile、WinSxS、DriverStore、Windows.old、.NET NativeImages 为
    **report_only**（只统计体积，不提供删除入口）。
  - 引擎 `api/scripts/os_cleanup.py`（纯标准库、独立实现）：白名单根目录 + 时间阈值
    （临时 24h / 日志 168h，可按调用覆盖）+ 用户产物扩展名保护名单（.doc/.zip/.db/.mp4 等）+
    symlink / junction 跳过 + 占用中文件跳过不强制解锁；体积按**磁盘实际占用**统计
    （Windows `GetCompressedFileSizeW`），避免稀疏/超大缓存文件虚报可释放空间。
  - 通道：os worker 新增 `/cleanup` 端点（op=list/scan/clean，`clean` 必须 `confirm=true`）；
    桌面桥（`desktop/bridge.js`）与设备网关白名单已加 `/cleanup`；`worker.spec` 显式打包
    `scripts.os_cleanup`——**需随桌面端发版生效**（旧版客户端返回 not_found）。
  - 真机只读验证（2026-10-19，宿主机）：全部分类返回；用户临时文件 / 浏览器缓存 /
    着色器缓存 / 崩溃转储 / 缩略图缓存 / 最近使用痕迹命中，report_only 项正确只报告。

- 2026-10-19 软件搬家与磁盘整理内化（同一逆向批次，自研独立实现）：
  - **`os_app_mover`（软件搬家 · medium + always confirm；`list_drives`/`scan`/`list_moves`
    只读免确认，`move`/`rollback` 每次确认）**：把装在系统盘的程序搬到其他盘释放 C 盘空间。
    实现 = `robocopy /E /COPYALL` 复制 → 删除原目录 → 原路径建 **junction**（程序绝对路径
    不变，注册表/服务/快捷方式无需改写）→ 记录 manifest 可一键 `rollback` 搬回。
    fail-closed 守卫：系统区域（Windows / WindowsApps / ProgramData\\Package Cache /
    Common Files）、盘根与系统根目录、系统组件与运行库（VC++/.NET/SDK/Office）、
    驱动与安全软件、反作弊（AntiCheat/EasyAntiCheat/BattlEye）、**被 Windows 服务
    （ImagePath）引用的程序**、**正在运行的程序**、**悬空 junction**（目标已丢失）
    一律拒绝；目标盘空间需 ≥ 体积 × 1.1，单次上限 500 GB；链接创建失败自动搬回原处。
    真机扫描（本机）：51 个候选、82 个被拒；已搬过的程序正确识别为 `junction_ok`
    （剪映/Photoshop/QQ/Trae 等），被服务引用（Docker/元宝/罗技）与反作弊/驱动项正确拒绝。
  - **`os_disk_defrag`（磁盘整理 · medium；`list_volumes`/`analyze`/`status` 只读免确认，
    `optimize` 进入审查，用户已授权本机写入时自动放行）**：走 **Windows 官方 `defrag.exe`**（受支持、随系统更新、自带
    介质感知）：`analyze` = `defrag /A /V` 只读解析碎片率与介质类型（SSD/HDD）并给建议；
    `optimize` = `/O`（按介质自动：SSD 重修剪、HDD 整理）或显式 `/D` `/X` `/K` `/L`。
    仅允许固定本地盘；需要管理员权限（非管理员返回可操作提示而非静默失败）；
    每次执行记录 manifest（前后碎片率/耗时）供 `status` 查询。
  - 通道：os worker 新增 `/mover` 与 `/defrag` 端点；桌面桥与设备网关白名单同步登记；
    `worker.spec` 打包 `scripts.os_app_mover` / `scripts.os_disk_defrag`——**需随桌面端发版生效**。
  - **对话内磁盘作业卡（2026-10-19，三工具共用）**：三个工具的结果都带 `disk_card` 声明
    （判别字段 `kind` = cleanup / mover / defrag），经「工具声明 → `agent_progress` 进度载荷 →
    前端渲染」链路（与 `user_action` / `workbench` 同一条机制）渲染成对话内卡片
    （`ui/src/shared/components/chat/ChatDiskToolCard.vue`）：清理卡显示分类体积/文件数/风险标签与
    「只报告」区，可勾选后点「清理选中项」；搬家卡显示候选程序（体积/已搬家/运行中）、
    目标盘与剩余空间、被拒原因，可勾选后点「搬到 D:」，历史记录可「搬回」；整理卡显示
    碎片率/介质类型/建议与上次整理记录，可点「开始优化」。按钮**只把用户选择变成一条对话
    指令发回给小钰**（含精确参数：分类 ID、安装目录、目标盘、模式），破坏性动作仍走既有
    审批卡——卡片不直接调用 worker。

### 第三方桌面自动化 MCP（Windows-MCP，可选形态 · 实验/开发机）

2026-10-13 接入 [CursorTouch/Windows-MCP](https://github.com/CursorTouch/Windows-MCP)（MIT）作为
**平台 MCP 体系内的可选 provider**（DB 级 `mcp_provider`，`is_public=true`），与自研 worker 体系并行、互不替代：

- **形态**：宿主机（Windows）以 `uvx windows-mcp serve` 运行 streamable-http 服务，
  配置固化于 `~/.windows-mcp/config.toml`（`transport=streamable-http` / `host=127.0.0.1` /
  `port=8790` / `stateless_http=true` / Bearer `auth_key`）；平台侧 provider 记录
  `url=http://host.docker.internal:8790/mcp`，headers 含 `Authorization: Bearer <key>`（加密入库）
  与 `Host: 127.0.0.1:8790`（通过服务端 DNS-rebinding 白名单，FastMCP 的 TrustedHost 校验按去端口主机名匹配）。
- **工具集（实测 20 个）**：`Snapshot` / `Screenshot` / `Click` / `Type` / `Scroll` / `Move` /
  `Shortcut` / `Wait` / `WaitFor` / `App` / `PowerShell` / `FileSystem` / `Registry` / `Process` /
  `Clipboard` / `Notification` / `DisplayInventory` / `Scrape` / `MultiSelect` / `MultiEdit`。
- **入口**：admin `/admin/mcp` 可见可管（同步/探测/下架）；首页助手经工具池按
  `task_keywords`（桌面/鼠标/键盘/截图/注册表/进程/剪贴板等）动态发现；App 侧可经 MCP 绑定能力挂载。
- **与自研 host_os / computer_action 的边界**（治理矩阵见上节）：
  - 自研是**生产形态**：安全根 + 会话工作区授权 + 写前快照/回滚 + 删除进回收站 + 删除命令硬阻断 +
    cua-driver 后台不抢焦点；
  - Windows-MCP 是**无护栏的通用桌面自动化**：PowerShell/Registry/Process kill 等价宿主机全权限，
    鼠标键盘为前台真实操作；仅建议在开发机/受控环境启用，并按需用 `--tools`/`--exclude-tools`
    收敛工具白名单（如排除 `PowerShell,Registry`）。
  - 增量能力（自研当前无对应工具）：`WaitFor`（轮询 UI 条件）、`Registry`、`Process`、`Clipboard`、
    `Notification`、`DisplayInventory`（多屏/DPI 元数据）、`MultiSelect`/`MultiEdit`（批量表单）。
- **生产化路径（愿景，未实现）**：由用户电脑上的桌面客户端托管该 MCP（而非服务器宿主机），
  经设备网关/bridge 按账号路由；届时需评估 Python 运行时随包分发与工具白名单策略。
- 接入操作记录、能力对照与风险评估见 [docs/research/2026-10-13-windows-mcp-integration.md](../../research/2026-10-13-windows-mcp-integration.md)。

## 验证

单元测试：

```bash
python -m pytest test/scripts/test_os_automation_worker.py \
  test/scripts/test_os_terminal_worker.py \
  test/internal/core/tools/test_os_file_task_tool.py \
  test/internal/core/tools/test_os_snapshot_tool.py \
  test/internal/core/tools/test_os_recycle_bin_tool.py \
  test/internal/core/tools/test_os_terminal_tool.py \
  test/internal/core/agent/test_tool_confirmation_integration.py \
  test/internal/core/agent/test_function_call_and_react_agent.py -q --no-cov
```

覆盖：preview 只读不落盘、apply 直接执行且写前自动快照、路径越界拒绝、回收站删除可恢复、
单文件/按轮批量回滚、GC 清理、os_file_task 免确认（不再弹确认卡）；终端侧覆盖
cmd/gitbash 真实执行、删除命令正例（cmd/PowerShell/GitBash/嵌套内联/脚本/管道/base64）
命中与反例（`echo "rm -rf"`、`grep -r 'rm -rf'`、`python -c "print('rm -rf')"`）不误伤、
工作目录越界回退、超时杀进程树、子进程 env 剥离、输出截断；写前快照侧覆盖
改坏→`rollback_file`/`rollback_turn` 恢复、增量去重、排除可再生目录、超限降级、
快照失败 fail-closed 拒绝执行、被阻断命令不产生快照、cmd/gitbash 含空格引号路径。

真机验证（Windows，worker 直连）：

```powershell
$env:OS_AUTOMATION_TOKEN="<token>"; $env:OS_AUTOMATION_SAFE_ROOT="D:\scratch"
python api/scripts/os_automation_worker.py --port 18999
# /health → terminal_shells={"cmd":true,"gitbash":true}
# POST /exec {"command":"echo hi","shell":"cmd"}            → ok, stdout="hi"
# POST /exec {"command":"rm -f x","shell":"gitbash"}        → blocked=true，x 未被删除
```
