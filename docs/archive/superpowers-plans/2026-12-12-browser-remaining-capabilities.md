# 浏览器剩余能力全量实现（2026-12-12）

## 背景

2026-12-11 已修完三通道缺陷（工作区统一后处理、工作台接入工作区、会话分页、空闲回收、手动交互、版本对齐）。本计划继续实现上一轮列出的 5 项剩余能力，按用户确认的顺序逐步落地，每阶段独立测试与提交。

## 阶段与验收

### P1 handoff（人工接管后自动继续）

**目标**：验证码/登录/2FA/支付时 agent 暂停等待；用户在工作台操作后点「继续」，agent 在同一会话继续，不再要求用户手动发「继续」。

**设计（复用既有确认框架，不新建第二套等待机制）**
- `browser_action` 命中验证码/登录页时返回 `agent_directive.kind="handoff"` + `handoff={reason,message,session_id,url}`（保留 `error_code=captcha_blocked` 供排障）。
- `FunctionCallAgent` 在 directive 处理处识别 handoff：调用既有 `_create_tool_confirmation`（tool_name=browser_action，reason 说明需要人工完成页面操作）→ `_wait_for_confirmation`（600s）→ confirmed 后把工具结果改写为「用户已完成页面操作，请先 snapshot 再继续，不要重复刚才的动作」；cancelled/timeout 返回明确终态。
- `BrowserSessionService` 增加 `get_handoff` / `continue_handoff`：按 conversation_id + tool_name=browser_action + status=pending 查确认记录；continue 调 `ToolConfirmationService.confirm`。
- 路由：`GET /space/browser-sessions/<id>/handoff`、`POST /space/browser-sessions/<id>/handoff/continue`。
- 前端：工作台面板在截图轮询里同时查 handoff；显示「需要你操作」卡片 + 「继续」按钮；点击继续后刷新。
- 确认卡在对话内仍会出现（复用现有 UI），两处入口幂等。

**验收**
- 模拟验证码结果 → agent 创建 pending 确认并阻塞；工作台出现 handoff 卡片；点继续 → 确认状态 confirmed → agent 收到「先 snapshot」的结果。
- 超时/取消 → 确认记录收口、agent 不继续。
- 测试：`test_browser_action_tool`（handoff directive）、`test_browser_session_service`（查询/继续/归属）、`test_function_call_agent`（helper/directive 分支，mock 确认服务）、前端 `BrowserSessionPanel.spec.ts`。
- 真机：启动 P0 worker，构造一个含「人机验证」文本的页面（本地 HTML 不行，SSRF 禁本机；可用 example.com + 注入结果模拟），至少单测覆盖；agent 层分支用单测。

### P2 云端 upload/download

**目标**：无工作区的 Web 用户也能向网页上传文件、把网页下载保存到本地。

**设计**
- 上传：`browser_action.upload_file` 支持 `file_id`（文件中心）或 `url`；API 侧解析为临时文件（大小上限），转 base64 随 payload 传给 worker；worker 用 `set_input_files` 的 `{name,mimeType,buffer}` 形式。
- 下载：worker `expect_download` 保存到临时目录，读取（上限）返回 base64 + 建议文件名；API 写入文件中心/产物，返回可下载卡片；临时文件立即清理。
- 非工作区不再返回 `unsupported_in_channel`；工作区路径保持 `/work` 共享语义。
- 需要临时文件目录、大小上限、清理任务；不新增表（复用文件中心/产物）。

**验收**
- 单测：payload 大小校验、base64 编码、下载结果落盘/清理。
- 真机：P0 worker 打开一个带 `<input type=file>` 的页面（可用 data URL 页面？SSRF 禁 data；用 example.com 无 input，改为本地 worker 直连测试 `set_input_files` 的 buffer 分支，或用一个公网测试页）。
- 若文件中心接入复杂，先实现「URL → 临时文件 → 上传」与「下载 → base64 → 产物接口」，再做文件中心选择器。

### P3 readOnly / allowedOrigins

**目标**：会话级只读/域名白名单，防误提交、防越界导航。

**设计**
- `browser_action` 入参增加 `read_only: bool`、`allowed_origins: list[str]`；worker 会话首次动作保存策略，后续继承（显式传值可更新）。
- worker 在每个写动作（click/type/press/scroll-to-write/upload/download）、导航、popup 顶层导航前校验；只读拒绝写动作，白名单外导航拒绝。
- 工作台展示当前策略标签；手动操作同样受策略约束（用户手动也不应绕过只读）。
- 测试矩阵：直接导航、popup、iframe、重定向、只读下各写动作。

**验收**
- 单测：策略解析/归一（域名→origin）、只读拒绝、白名单拒绝、合法通过。
- 真机：P0 worker 设置 read_only 后 click 被拒；allowed_origins 外导航被拒。

### P4 多标签

**目标**：同一会话多页面并行/保留状态（比价、批量发布、表单不丢）。

**设计**
- worker `_Session` 改为 `tabs: dict[tab_id, page]`，默认 tab；`browser_action` 增加 `tab` 参数；navigate 无 tab 时新建并返回 tab_id。
- 工作台面板增加 tab 切换（列表来自 worker `tabs`/snapshot 返回）。
- 回收按 tab idle；`close` 可按 tab 或整个会话。
- 工作区桥同样支持（persistent context 多 page 已具备，扩展为 tab 语义）。

**验收**
- 单测：tab 创建/复用/关闭/回收；工具参数透传。
- 真机：两个 tab 各自导航互不影响；关闭一个不影响另一个；工作台切换正确。

### P5 桌面 Playwright → Electron CDP

**目标**：桌面安装包去掉 Playwright/Chromium 依赖，改用 Electron 自带 Chromium + `webContents.debugger`。

**设计**
- 复用 `desktop/main.js` 平台登录已有的 CDP 经验（`DOM.setFileInputFiles` 等）。
- 新建桌面端 browser bridge（Electron 主进程内）实现等价动作：navigate/snapshot/click/type/press/scroll/back/screenshot/upload/download/cancel。
- `worker_spec` 去掉 Playwright 打包；`worker_super` 的 browser 子命令切换到 Electron 内实现（或保留 fallback）。
- 验收必须包含桌面打包（`npm run dist`）与真机安装验证。

**环境风险**：本阶段依赖 Windows 桌面打包与安装包真机，当前环境可做代码与单测，但「严格测试」需要真机；若无法完成真机验收，只交付代码 + 单测 + 打包守卫，并在回复中明确标注「未真机验收」，不冒充完成。

## 提交拆分

1. `feat(browser): handoff 人工接管后自动继续`
2. `feat(browser): 云端上传/下载（临时文件 + 产物落盘）`
3. `feat(browser): 会话级只读/域名白名单`
4. `feat(browser): 多标签会话`
5. `feat(desktop): 桌面浏览器迁移 Electron CDP`（环境允许时）

每阶段：TDD → 实现 → 定向测试 → 契约生成（涉及 API）→ 文档同步 → 独立提交。

## 非目标

- 不引入 browse 依赖/扩展。
- 不改变云端 worker 的多租户隔离模型。
- 不做跨进程恢复运行中任务（沿用现有确认/挂起边界）。

## 风险

- handoff 阻塞 agent 线程最长 600s：沿用现有确认等待的线程模型；需确认不会与 Celery 看门狗/停止令牌冲突（等待内已检查 cancel_token）。
- 上传/下载涉及临时文件：必须有大小上限与 finally 清理，避免磁盘泄漏。
- 只读/白名单必须覆盖 popup/iframe/重定向，否则是假护栏。
- 多标签会放大策略与回收复杂度：按 tab 维护 last_action/策略。
- CDP 迁移是重写驱动层：需保留旧 worker 回退开关，避免一次性切断。

## 执行状态（2026-12-12 02:41）

| 阶段 | 状态 | 提交 / 验证 |
|---|---|---|
| P1 handoff | **已完成** | `e9253f4c`；单测 33 + 前端 13；handoff 编排 4 |
| P2 云端上传/下载 | **已完成** | `75768f56`；单测 53；真机 the-internet 上传/下载通过 |
| P3 只读/域名白名单 | **已完成** | `96e24ed7`；单测 66 + 前端 14；真机只读/白名单拦截通过 |
| P4 多标签 | **已完成** | `8f4f91d0`；单测 83 + 前端 15；真机 tab-a/tab-b 隔离与 close_tab 通过 |
| P5 桌面 CDP | **已废弃（不采用）** | Electron Chromium 只适合当前「受控浏览器」形态；实测安装包减重仅约 35–45 MiB（0.1.56 666 MiB、worker 337 MiB、Playwright 103.6 MiB），却失去真实 Chrome 登录态/扩展、Firefox/WebKit、Playwright trace/video 等能力。**保留 Playwright**；未来减安装包优先拆 `render-runtime`（699 MiB） |

> P5 结论：**收益太低，废弃**。不做 Electron CDP 迁移，桌面端继续 Playwright + Chromium；避免为 5–7% 安装包减重承担驱动重写与未来能力缺口。


