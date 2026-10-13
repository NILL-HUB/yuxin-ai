# Windows-MCP 接入记录与能力评估（2026-10-13）

> **非权威文档**：本文件是外部项目调研 + 一次接入操作的操作记录与评估快照，结论反映 2026-10-13 的实测；
> 系统当前形态以 `docs/README.md` 导航内文档为准（宿主机 OS 自动化现状见
> [08-os-automation.md](../prd/modules/08-os-automation.md)）。

## 1. 结论摘要

- 已将 **CursorTouch/Windows-MCP** 作为平台 MCP 体系内的一个可选 provider 接入，`is_public=true`，
  admin `/admin/mcp` 可见可管（同步/探测/发布/下架），首页助手经工具池可按任务关键词动态发现。
- 形态为**开发机/受控环境**：MCP server 跑在平台宿主机（Windows），平台容器经
  `host.docker.internal` 访问；**不是**生产形态（生产化路径见 §7）。
- 实测打通：`DisplayInventory`（宿主机真实显示器 2560x1440@1.25）、`PowerShell`（真实命令执行）、
  `Process`（宿主机真实进程列表）均经平台 `McpToolFactory` 链路成功调用。
- 接入过程中修掉平台 MCP 管理链路的 **4 处既有断链**（§5）——这些缺陷此前被单测替身掩盖，
  任何"新建/导入 MCP"操作在管理端都实际不可用。

## 2. 项目调研

| 项目 | Stars | 说明 | 结论 |
|---|---|---|---|
| **CursorTouch/Windows-MCP** | 8.9k | Python，Windows 原生，MCP server，MIT | **本次接入对象** |
| wonderwhy-er/DesktopCommanderMCP | 10k | 终端+文件系统，**无鼠标键盘 GUI 控制** | 不适用（能力不覆盖） |
| wonderwhy-er/wcgw | 678 | shell+编辑，**Windows 仅 WSL** | 不适用 |
| Cheffromspace/MCPControl | 330 | TypeScript，近一年未更新 | 不采用 |
| AB498/computer-control-mcp | 170 | 跨平台 PyAutoGUI+OCR | 备选（未采用） |
| CursorTouch/Windows-Use | 461 | 同作者的 **GUI Agent（非 MCP server）** | 与本次目标不符 |

Windows-MCP 关键事实：PyPI 包 `windows-mcp`；需 Python ≥3.14（uvx 自动准备）；启动即
`uvx windows-mcp serve`；依赖 pywin32 / UIAutomation / dxcam；可选 `--tools` / `--exclude-tools`
白名单；HTTP 模式支持 `--auth-key`、`--ip-allowlist`、TLS、`--stateless-http`。

## 3. 接入架构与关键适配点

```
平台容器(api/celery) ──HTTP──> host.docker.internal:8790/mcp ──> 宿主机 windows-mcp(streamable-http)
     │  headers: Authorization: Bearer <key>（密文入库）
     └─ headers: Host: 127.0.0.1:8790（放行 FastMCP TrustedHost 校验）
```

- **必须 `--stateless-http`**：平台 HTTP 传输是「无 initialize 握手、无 Mcp-Session-Id 的单发 POST」
  （`McpToolFactory._jsonrpc_request`）；有状态 streamable-http 会拒答，stateless 模式实测兼容。
- **Host 头覆盖**：windows-mcp 对 loopback 绑定自动启用 FastMCP `TrustedHostMiddleware`
  （白名单 `localhost/127.0.0.1/[::1]`，按去端口主机名匹配）。容器访问时 Host 为
  `host.docker.internal` 会被拒（`Invalid host header`），provider headers 中显式携带
  `Host: 127.0.0.1:8790` 即可放行；该方式不扩大暴露面（服务仍只绑 loopback）。
- **鉴权**：`windows-mcp auth` 生成 Bearer key 并持久化到 `~/.windows-mcp/config.toml`（**不入仓库**）；
  平台侧以加密 headers 落库（`tool_credential_encryptor`）。
- **宿主机 server 配置**（`~/.windows-mcp/config.toml`，实测定稿）：

  ```toml
  [server]
  transport = "streamable-http"
  host = "127.0.0.1"
  port = 8790
  auth_key = "<由 windows-mcp auth 生成>"
  stateless_http = true
  ```

  常驻启动：`uvx windows-mcp serve`（启动方式：`start`/`Start-Process` detached；
  开机自启可选 `windows-mcp install` 注册登录计划任务——本次未注册）。
- **端口**：8790（避开桌面 worker 的 8765-8768 与 browser-worker 8766）。

## 4. 能力矩阵（实测 20 工具 vs 平台自研）

| Windows-MCP | 平台现有对应 | 判定 |
|---|---|---|
| Click / Type / Scroll / Move / Shortcut | `computer_action`（move/click/type/press/hotkey/drag/scroll） | 重叠；自研走 cua 后台不抢焦点，更优 |
| Snapshot / Screenshot | `computer_action.capture/screenshot`（元素树 + 落存储） | 重叠；windows-mcp 的 UIA label 交互与 annotation 可借鉴 |
| App（launch/switch/resize） | `computer_action.list_apps/launch_app` | 部分重叠（switch/resize 更全） |
| FileSystem | `host_os` os_file_task（安全根/快照/回收站/敏感黑名单） | 重叠但**无护栏**，不建议替代 |
| PowerShell | `host_os` os_terminal（删除硬阻断 + 写前快照 + 工作区授权） | 重叠但**无护栏** |
| Scrape | browser_action + fetch MCP | 重叠（自带 SSRF 防护） |
| **WaitFor**（轮询 UI 条件） | 无 | **增量** |
| **Registry**（注册表读写删列） | 无 | **增量（高风险）** |
| **Process**（列表/终止） | 无 | **增量** |
| **Clipboard**（读/写） | 无 | **增量（隐私敏感）** |
| **Notification**（系统 toast） | 无 | **增量** |
| **DisplayInventory**（多屏/DPI） | 无 | **增量** |
| **MultiSelect / MultiEdit**（批量点选/批量填表） | 无 | **增量** |
| Wait | 无（模型侧 sleep） | 小增量 |

## 5. 接入中修复的平台缺陷（同批提交）

MCP 管理链路此前**无一端到端可用**；四处断链被替身测试掩盖（Fake 服务用旧签名、全局 admin mock 无 `account_id`）：

| # | 症状 | 根因 | 修复 |
|---|---|---|---|
| 1 | `POST /admin/mcp` 500 | 路由调 `create_mcp_provider(req)`，服务签名已加必填 `account` | 新增 `support._resolve_admin_account()`（取 `admin_user.account_id`）；4 个写路由（创建 + 3 种导入）全部传递账号；管理员未绑定账号 → 403 |
| 2 | `/admin/mcp/import-url` 报「account_id 不能为空」；`import-json` TypeError 500 | 同上（路由未传 account） | 同上 |
| 3 | 带明文 headers 的 URL 预览/导入报「凭证解密失败」 | `preview_tools_from_url` 把明文 headers 直接交给工厂，而工厂对 binding.headers 一律 `decrypt_headers` | preview 前做**幂等加密**（明文→密文、密文→跳过），与运行时同构 |
| 4 | 创建被拒「MCP 数据表尚未初始化」；admin 列表只显示目录条目、不显示 DB provider；导入去重失效 | `_has_mcp_provider_table()` 用 `inspect(db.engine)` 检查 `AsyncEngine`（必抛 `NoInspectionAvailable`），被 `except` 吞成恒 `False` | 改用 `inspect(db.sync_engine)`（psycopg2 同步引擎）（`mcp_service` + `mcp_import_service` 两处） |
| 5 | 工具池（首页助手）对 MCP provider 永远 0 工具 | `sync_mcp_tools` 只写 `mcp_tool` 表，不回填 `provider.tool_names`，而工具池收集读 `tool_names` | sync 成功后**空值时回填**发现的工具清单（已有值视为人工维护，不覆盖） |

测试：`test/internal/service/test_mcp_service.py`、`test_mcp_import_service.py`（新）、
`test/app/http/test_admin_routes_4.py`（Fake 签名对齐真契约 + 账号传递断言 + 403 用例）。

## 6. 风险与限制

- **无沙箱、全权限**：PowerShell / Registry / Process kill 等价宿主机 shell；官方建议 VM/专用机。
  必须按需 `--tools` / `--exclude-tools` 收敛白名单（如排除 `PowerShell,Registry`）。
- **前台抢焦点**：鼠标键盘为真实前台操作（自研 cua-driver 的后台模式不可比）；官方"用户接管"为 best-effort。
- **隐私**：`Clipboard` 可读剪贴板、`Screenshot/Snapshot` 可截屏——接入时应按治理需要限制。
- **遥测**：posthog 匿名遥测默认开启（`ANONYMIZED_TELEMETRY=false` 关闭）。
- **App 工具**官方标注要求 Windows 默认语言为英语，中文系统建议禁用该工具。
- **平台侧注意**：首页助手工具池的动态挂载路径（`_load_mcp_tools_by_provider_ids`）拼 binding 时
  **未带 headers**——对需要 Host 覆盖/鉴权头的 MCP（含本接入）该路径调用会失败；App 绑定路径不受影响。
  修复建议：与 `_provider_to_binding` 对齐带上（本记录未改，登记待办）。

## 7. 生产化建议（愿景，未实现）

> **2026-10-13 更新**：后续已选择并落地「**能力内化自研**」路线（见
> [08-os-automation.md](../prd/modules/08-os-automation.md)「系统能力内化」节 与
> [归档计划](../archive/superpowers-plans/2026-10-13-internalize-desktop-system-tools.md)）：
> 缺口能力已做成自研 `host_os` 4 工具 + `computer_action` 5 动作，在用户桌面客户端体系内运行；
> 本仓库的 Windows-MCP provider 仅保留为**开发机自测通道**，不参与用户侧交付。
> 下列建议保留，作为「若未来仍需接入第三方形态」时的参考；其中第 2 条（白名单收敛与
> 高风险审批）在内化路线中已由 `os_system_control` 的确认卡 + worker 侧守卫实现。

1. 由**用户电脑上的桌面客户端**托管 windows-mcp（或等价能力），经设备网关/bridge 按账号路由，
   避免"Agent 操作服务器宿主机"；需评估 Python 运行时随包分发。
2. 工具白名单默认收敛（排除 PowerShell/Registry/Process kill），高风险工具走平台审批链。
3. auth key 轮换与 `--ip-allowlist`（宿主机侧纵深防御）。
4. 平台侧修复 §6 未带 headers 的动态挂载路径，并让 MCP 工具风险等级继承 `annotations`
   （`destructiveHint`/`readOnlyHint` 已在工具定义中可用）。

## 8. 复现步骤（运维）

宿主机（Windows）：

```powershell
pip install uv                    # 已有则跳过
uvx windows-mcp auth              # 生成 Bearer key → ~/.windows-mcp/config.toml
# 按 §3 编辑 config.toml（streamable-http + 127.0.0.1:8790 + stateless）
Start-Process -FilePath "$env:APPDATA\Python\Python313\Scripts\uvx.exe" `
  -ArgumentList 'windows-mcp','serve' -WindowStyle Hidden -RedirectStandardOutput "$env:USERPROFILE\.windows-mcp\server.out.log" `
  -RedirectStandardError "$env:USERPROFILE\.windows-mcp\server.err.log"
# 自检：curl -H "Authorization: Bearer <key>" http://127.0.0.1:8790/mcp → 401/200 行为正确
```

平台侧（admin `/admin/mcp` → 新建/URL 导入）：

```
transport: streamable_http
url:       http://host.docker.internal:8790/mcp
headers:   Authorization: Bearer <key>    ← 明文输入即可（服务端自动加密入库）
           Host: 127.0.0.1:8790           ← 放行 TrustedHost 校验（见 §3）
```

创建后：同步（自动）→ 探测连通 → 发布（`is_public=true`，工具池可见）。
