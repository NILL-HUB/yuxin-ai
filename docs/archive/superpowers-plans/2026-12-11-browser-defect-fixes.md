# 浏览器三通道缺陷修复（2026-12-11）

## 背景

2026-12-11 对 browse 0.1.0 的调研与全仓核对发现：云端 Playwright worker、会员工作区容器桥、桌面本机 worker 三套执行面之间存在**接线断链**与**契约不一致**。这些问题不是新功能，而是「代码写了但运行时走不到」或「能力声明与实际不符」，需要先修完再谈 handoff / 多标签等演进。

本文只覆盖**已确认的缺陷**；handoff 协议、多标签、readOnly/allowedOrigins、CDP 直连属于后续阶段，不在本次范围。

## 缺陷清单与修复方案

### D1 工作区模式提前返回，跳过统一后处理

- 位置：`api/internal/core/tools/builtin_tools/providers/browser_automation/browser_action.py:672-674`
- 现象：工作区分支直接 `return`，导致不声明 `workbench`、不剥离 `screenshot_b64`、不启动取消看门狗、不做错误分类/预算提醒。
- 修复：抽出 `_finalize_result()`，P0 与工作区结果统一走：
  - 剥离 `image_base64` / `image_data_url` / `screenshot_b64`，只留 `image_available`
  - 验证码检测（工作区分支已在 `_try_workspace_browser` 内做过，统一后再做一次幂等）
  - `classify_exception(source="browser")` 补 `error_code/retryable`
  - 预算 80% 软提醒
  - `workbench={type:"browser_session", id:session_key, ...}` 声明
- 验收：工作区模式动作后前端自动打开浏览器面板；截图 base64 不进模型上下文；取消能打断。

### D2 工作台后端没有工作区分支

- 位置：`api/internal/service/browser_session_service.py:207-226`
- 现象：工作台截图/手动动作/关闭只走 `call_host_worker`，工作区模式下画面与执行面不一致。
- 修复：新增公共模块 `api/internal/service/workspace_browser_client.py`（单一权威）：
  - `resolve_workspace_target(account_id)`：会员 + 开关 + 工作区状态判定
  - `call_workspace_browser(account_id, payload, timeout_seconds, cancel_token)`：经 daemon exec 调容器内 9222
  - `cancel_workspace_browser(account_id, session_key)`
  - 冷却表从 `browser_action` 迁入（工作区不可用 5 分钟回退）
  - `browser_action` 与 `BrowserSessionService` 都只调这一套，禁止复制 exec 命令
- `BrowserSessionService` 在 `read_snapshot/execute_action/close_session` 前解析通道：
  - 工作区可用 → 工作区桥（payload 带 `session_id`）
  - 否则 → `call_host_worker`（P0/桌面）
  - 工作区截图 `screenshot_b64` 统一转 `image_data_url`（PNG）
- 验收：工作区模式下工作台能看画面、能手动操作、能关闭；P0/桌面行为不变。

### D3 工作区浏览器是账号级单页面

- 位置：`api/scripts/agent_workspace_browser.py:95-339`
- 现象：整个容器只有一个 persistent context / page；两个并发会话共享页面、互相踩状态。
- 修复：
  - `BrowserSession` 维护 `pages: dict[session_key, page]`，`_page_for(key)` 懒创建；最多 4 页，超限关最久未用。
  - `act(payload)` 按 `payload.session_id / session_key / "default"` 选页；`close` 只关当前页，不关 context。
  - `console` 日志按页存；`status` 返回页列表。
  - `browser_action` 的 `bridge_payload` 补 `session_id`（当前缺失）。
  - 空闲回收按页；context 空闲 30 分钟关闭（profile 保留）。
- 验收：两个会话各自导航互不影响；关闭一个不影响另一个；重启容器后登录态仍在。

### D4 Playwright 版本漂移

- 位置：`api/docker/agent-workspace.Dockerfile:77-82`（1.49.1） vs `api/requirements-workers.txt:2`（1.55.0）
- 修复：工作区镜像对齐 1.55.0，并加注释「与 requirements-workers.txt 保持一致」。
- 说明：需重建工作区镜像才生效；本次只改文件并在文档注明。

### D5 截图轮询让空闲回收失效

- 位置：`api/scripts/browser_automation_worker.py:339-340`、`:605-620`；工作区桥 `:164-169`
- 现象：工作台每 2s 截图会刷新 `last_used`，reaper 永远等不到 10 分钟空闲。
- 修复：区分 `last_view`（截图）与 `last_action`（真实动作）；reaper 与 MAX_SESSIONS 淘汰只用 `last_action`；工作区桥同理（截图不刷新 last_used）。
- 验收：开着工作台面板、无真实动作 10 分钟后 worker 日志出现回收；有动作则续命。

### D6 验证码文案承诺了做不到的事

- 位置：`browser_action.py:226-228` 让用户「在工作台画面里手动完成验证」，但 `BrowserSessionPanel.vue:122-151` 只有 URL/后退/刷新/全屏/关闭。
- 修复：
  - P0 worker + 工作区桥新增 `click_xy`（x/y，viewport 坐标）、`type_text`（向当前焦点输入）、`press_key`（按键）。
  - `BrowserSessionService.execute_action` 白名单加入三者；`browser_action` 工具 schema **不暴露**（只供用户手动，防 agent 误点）。
  - 前端截图点击 → 按显示尺寸/viewport 比例换算后调 `click_xy`；工具栏加键盘输入框（Enter 发送）与常用按键按钮（Enter/Escape/Tab）。
  - i18n zh/en 同步，跑 parity。
- 验收：验证码页面用户可点击复选框/输入文字；agent 不能调坐标动作。

### D7 云端 upload/download 声明未实现

- 位置：`browser_action.py:56-58` 暴露动作；`browser_automation_worker.py:61-81` 白名单不含。
- 修复：
  - 工具描述明确「仅工作区模式有效」。
  - 非工作区调用返回 `error_code=unsupported_in_channel` + 可读提示，不再让模型猜。
  - 完整云端上传/下载（临时文件区 + COS）另立需求，本次不实现，文档标注「未实现」。
- 验收：云端会话调用 upload_file 得到明确「仅工作区支持」；工作区行为不变。

### D8 MCP 定位确认（调研，不改执行链）

- `playwright-mcp`（`providers.yaml:250-268`）与 `browser_action` 能力重叠，默认未绑定；一旦绑定即第二套浏览器执行面。
- `scrapling`（`:424-443`）定位抓取/反爬，描述已写明「交互式操作仍用 browser_action」。
- 结论写入 `docs/prd/modules/01-agent-tool-pool.md`：MCP 浏览器类目录项默认不启用；`playwright-mcp` 与内置 `browser_action` 二选一（禁止同时启用），`scrapling` 仅作抓取补全。

## 改动文件

| 文件 | 改动 |
|---|---|
| `api/scripts/browser_automation_worker.py` | last_action、click_xy/type_text/press_key、upload/download 明确报错 |
| `api/scripts/agent_workspace_browser.py` | 按会话分 page、新动作、截图不续命 |
| `api/internal/service/workspace_browser_client.py`（新） | 工作区浏览器公共客户端（可用性/调用/取消/冷却） |
| `api/internal/service/browser_session_service.py` | 通道选择 + 工作区截图格式 + 新动作白名单 |
| `api/internal/core/tools/builtin_tools/providers/browser_automation/browser_action.py` | 统一后处理、工作区客户端、upload/download 报错、描述 |
| `api/internal/core/tools/builtin_tools/providers/browser_automation/browser_action.yaml` | 描述同步 |
| `ui/src/shared/components/workbench/panels/BrowserSessionPanel.vue` | 坐标点击/键盘输入 |
| `ui/src/shared/services/browser-session.ts` | 新动作类型 |
| `ui/src/shared/i18n/messages/{zh-CN,en-US}/workbench.ts` | 新文案 |
| `api/docker/agent-workspace.Dockerfile` | Playwright 1.55.0 |
| 测试 | `test_browser_action_tool.py`、`test_browser_automation_worker.py`、`test_workspace_browser_bridge.py`、`test_browser_session_service.py`、`BrowserSessionPanel.spec.ts` |
| 文档 | `docs/prd/modules/01-agent-tool-pool.md`、`08-os-automation.md`、`12-agent-workspace.md` |

## 测试与验收

- Python：`pytest api/test/internal/core/tools/test_browser_action_tool.py api/test/scripts/test_browser_automation_worker.py api/test/internal/core/tools/test_workspace_browser_bridge.py api/test/internal/service/test_browser_session_service.py`
- 前端：`npx vitest run src/shared/components/workbench/panels/__tests__/BrowserSessionPanel.spec.ts` + `src/i18n/__tests__/parity.spec.ts`
- 真机：工作区模式（有会员工作区）导航两个会话、工作台画面、手动点击输入、关闭；云端模式回归。

## 提交拆分

1. `fix(browser): worker 空闲回收按真实动作计时 + 工作台手动坐标/键盘动作`
2. `fix(browser): 工作区桥按会话分页并支持手动交互`
3. `fix(browser): 工作台接入工作区通道（公共客户端）`
4. `fix(browser): 工作区结果走统一后处理 + upload/download 明确报错`
5. `fix(ui): 浏览器面板支持截图点击与键盘输入`
6. `chore(browser): 对齐 Playwright 版本并同步文档（含 MCP 定位）`

## 非范围（明确不做）

- handoff 等待/恢复协议（阶段 1，需要先定「复用 ToolConfirmationService 还是新增工作项」）
- 多标签/标签组、readOnly/allowedOrigins、网络捕获
- 桌面 Playwright → Electron CDP 迁移
- 云端浏览器上传/下载完整实现

## 风险与回退

- 工作区分页：同一账号多会话并发时内存上升（每页约几十 MB）；用最多 4 页 + 空闲回收兜底。
- 工作台手动坐标动作：坐标按 viewport 比例换算，缩放/滚动下可能偏移；先只支持 viewport 内点击，滚动后重新截图再点。
- 工作区通道切换：若工作区桥不可用，工作台回退 P0；可能看到「画面与 agent 执行面不一致」，用响应里的 `channel` 字段让前端提示。
