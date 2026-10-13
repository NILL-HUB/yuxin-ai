# 桌面系统能力内化(自研)实施计划

> 状态:**已实施（2026-10-13，P0–P4 全部落地并归档）**——落地记录与差异见文末 §11。
> 把 Windows-MCP 能力矩阵中的增量抽入自研工具链,
> 不引入第三方运行时依赖;重叠能力不重复实现,"有优点的重叠项"按 §1.3 补足。
> 调研依据:docs/research/2026-10-13-windows-mcp-integration.md + 本轮两路只读调研(见 §10)。

## 0. 背景与决策

- 2026-10-13 已把 CursorTouch/Windows-MCP 以"宿主机 MCP provider"形态接入并打通(见 research 文档)。
- **本计划的目的**:把其中**自研缺口**的能力抽进平台自己的 `host_os` / `computer_action` 体系,
  使这些能力在**用户的桌面客户端**(而非平台宿主机)上可用,并复用既有安全模型(工作区授权、
  写前快照、删除守卫、确认卡、审计)。
- **明确不引入 windows-mcp 依赖**(Python ≥3.14 + 92 个包 + 无沙箱全权限),避免在用户机器上分发
  第三方全权限服务;接入记录中的该 provider 保留为开发机自测用途,不属于生产形态。

## 1. 范围

### 1.1 做(缺口能力,8 项)

| Windows-MCP | 自研落点 | 说明 |
|---|---|---|
| `Process`(list/kill) | 新工具 `os_system_inspect`(list)+ `os_system_control`(kill) | 依赖 psutil |
| `Registry`(get/set/delete/list) | 同上(读归 inspect,写删归 control) | `winreg` 标准库,零新依赖 |
| `DisplayInventory` | `os_system_inspect` op=display_info | ctypes 枚举显示器 + DPI |
| `Clipboard`(get/set) | 新工具 `os_clipboard` | 复用 pyperclip(已随 worker 打包) |
| `Notification` | 新工具 `os_notify`(独立工具,避免被 control 的确认卡连坐) | PowerShell WinRT toast,无新依赖 |
| `WaitFor`(轮询 UI 条件) | `computer_action` 新动作 `wait_for` | worker 内轮询,复用 capture 原语 |
| `MultiSelect` | `computer_action` 新动作 `multi_select` | 循环 + 逐项聚合回执(现 actions 列表首败全停,不满足) |
| `MultiEdit` | `computer_action` 新动作 `multi_edit` | 同上 |

### 1.2 不做(重叠,保持自研现状)

`Click/Type/Scroll/Move/Shortcut/Screenshot/Snapshot(截图部分)/FileSystem/PowerShell/Scrape/Wait` —— 与
`computer_action`/`os_terminal`/`os_file_task`/`browser_action` 重叠,自研版本有护栏且已生产可用。

### 1.3 重叠但"有优点"的补足(明确清单)

| 优点点 | 现状(调研证据) | 补足动作 |
|---|---|---|
| `Type` 的 `clear`(清空后输入)/`press_enter`(输入即回车) | 自研 type 仅 `text`(worker.py:168-174) | P2 加两个可选参数(worker 内组合:全选+输入 / 输入+回车) |
| `App` 的 `switch`(窗口置前)/`resize` | 自研只有 `list_windows`/`launch_app`,无 focus/resize(worker.py:49-54) | **P4 可选**:先探测 cua-driver 是否暴露对应工具;无则用 pywin32 实现(需评估新依赖) |
| `Snapshot` 的"元素可读名称" | 自研 capture 有 `element_index`/`element_token`/`tree_markdown`(元素名在树里,但无按名定位动作) | P2 可选动作 `locate_element`(按 name/role 文本匹配 → 返回 element_index) |
| (既有 bug)`drag` 的 `from_element` 校验接受但被丢弃 | worker.py:149-151 校验、118 行复制清单与 252-255 映射都不含 → 传了不生效 | P2 修复(补进复制清单与 cua 映射),或删除该参数避免"假支持" |

## 2. 工具设计(4 个新工具,均挂 `host_os` provider)

统一遵循 `os_recycle_bin` 的四件套结构(`.py` + `.yaml` + `positions.yaml` + `__init__.py` 导出)。

### 2.1 `os_system_inspect`(只读 · 风险 medium · 免确认)

| op | 参数 | 返回 |
|---|---|---|
| `process_list` | `sort_by=memory/cpu/name`、`limit≤50`、`name_filter` | 进程列表(PID/名称/CPU%/内存 MB) |
| `display_info` | 无 | 每块屏:索引/设备名/主屏/分辨率/边界/DPI/缩放 |
| `registry_get` | `hive`(HKCU/HKLM)、`path`、`name` | 值(类型 + 内容) |
| `registry_list` | `hive`、`path` | 子键与值列表 |

### 2.2 `os_system_control`(写 · 风险 high · **需确认**)

| op | 参数 | 守卫 |
|---|---|---|
| `process_kill` | `pid` 或 `name`、`force` | worker 侧**关键进程黑名单**(PID 0/4、csrss/wininit/services/lsass/smss/winlogon/explorer?、worker 自身),命中返回 `blocked`(仿 `_find_blocked_delete` 的 fail-closed 结构) |
| `registry_set` | `hive`、`path`、`name`、`value`、`type` | 敏感路径黑名单(SAM/SECURITY/策略键等只读区域);仅允许 HKCU 与 HKLM\Software 子集(白名单化) |
| `registry_delete` | `hive`、`path`、`name`(可空=删键) | 同上 |

### 2.3 `os_clipboard`(读/写 · 风险 medium · 免确认)

- `mode=get`(读当前剪贴板文本)/ `mode=set`(写入文本,`text≤10000`)。
- 说明:读到的内容会进入对话上下文(产品行为,用户可见);文档与工具描述中如实声明。

### 2.4 `os_notify`(系统通知 · 风险 safe · 免确认)

- 参数:`title`(≤64)/ `message`(≤256)。
- 实现:worker 内用 PowerShell 调 WinRT `ToastNotificationManager`(无新依赖;失败返回明确错误)。

## 3. worker 实现设计

### 3.1 归属:`os_automation_worker.py`(8765)新增 `/system` 端点

- 系统类操作不依赖 cua-driver(与 computer worker 的 daemon 链解耦),放 os worker 更稳、与 bridge 集成成本最低。
- worker `do_POST` 增 `/system` 分派 → `_system_operation(payload)` 内按 op 分发(与 `_file_operation` 同构);
  业务体遵循 `{"ok": bool, ...}` 约定,守卫失败返回 `{ok:false, blocked:true, reason}`。
- **新增依赖仅 `psutil`**(requirements-workers.txt + worker.spec collect_all);注册表用 `winreg`、
  剪贴板用 `pyperclip`(已在打包列表)、显示器用 `ctypes`、通知用 PowerShell,均零新增。

### 3.2 桌面桥与设备网关(桌面端改动,需随桌面端发版)

- `desktop/bridge.js` targets 增 `'/system'`(端口 8765,复用 OS_AUTOMATION_TOKEN)。
- `desktop/device-gateway.js` 的 `ALLOWED_DISPATCH_PURPOSES` 增 `/system`。
- 兼容性:旧桌面端收到 `/system` 会回 `not_found`/`不支持的指令类型`;工具侧把它翻译为
  **"桌面客户端需更新"** 的引导文案(见 §5.3),不做静默失败。

### 3.3 computer_action 扩展(P2)

- 新增动作 `wait_for`:参数 `condition`(text_exists/element_exists/window_exists)+ `text`/`name` +
  `timeout≤60`/`interval`(默认 0.5s);worker 内循环调 cua `get_window_state` 直到命中或超时,
  返回 `{matched, waited_ms, matched_element}`。注意 cua 单次调用 60s 超时,循环需带上限(总时长 ≤ 超时)。
- 新增动作 `multi_select`:参数 `targets`(坐标数组或 element_index/label 数组)+ `press_ctrl`;
  逐项执行并返回**逐项回执**(`items: [{target, ok, error}]`),单项失败不中断。
- 新增动作 `multi_edit`:参数 `targets`(`[[x,y,text], ...]` 或 `[[element_index,text], ...]`);
  同 multi_select 的聚合回执结构。
- 现有结构改动点(8 处,见 §10 证据):动作集合、`_validate_actions`、通用字段复制清单、
  `_run_cua_action` 映射、pyautogui 分支(可仅报错兜底)、回执白名单(300-306 行,新字段必须登记否则被丢)、
  工具 schema 描述、测试与提示词契约。

## 4. 接线清单(新产物逐项点名入口)

| 产物 | 必须同时具备 | 落点 |
|---|---|---|
| 4 个新工具 | `.py` + `.yaml` + `positions.yaml` + `__init__.py` 导出 | `host_os/` 目录;providers.yaml 无需改 |
| 工具→worker 调用 | `call_host_worker(purpose="/system")` | 与 os_recycle_bin 同构 |
| worker 端点 | `do_POST` 分派 + `_system_operation` | `os_automation_worker.py` |
| 桌面桥路由 | `bridge.js` target + 网关白名单 | 桌面端(需发版) |
| 按需发现 | `_ON_DEMAND_BUILTIN_TOOLS` 登记 + `task_keywords`(进程/任务管理器/剪贴板/通知/注册表/显示器/多屏/DPI) | `assistant_agent_service.py` + yaml |
| 确认 | `ToolPolicy` 硬编码名单加 `os_system_control`(high+always_confirm) | `internal/core/agent/entities/tool_policy_entity.py` |
| 打包 | requirements-workers + worker.spec(psutil) | `api/scripts/pyinstaller/worker.spec` |
| 文档 | 08-os-automation 补工具节;research 文档更新状态;01-agent-tool-pool 按需表 | docs/ |

## 5. 安全与确认

1. **fail-closed 守卫**(worker 侧,先于执行):关键进程黑名单、注册表敏感路径白名单;
   守卫命中返回 `blocked` 且不执行(仿 `_find_blocked_delete` 的实现位置与返回结构)。
2. **工具级确认**:`os_system_control` 进 `ToolPolicy` high+always_confirm(执行前弹确认卡,
   卡片展示具体 op 与参数,如"终止进程 chrome.exe (PID 1234)")。
3. **审计**:所有写 op(process_kill/registry_set/registry_delete/clipboard_set)在 worker 侧记录
   操作日志(沿用 worker 现有日志格式),平台侧工具调用已入对话审计。
4. **不做不可逆破坏**:registry_delete 仅删值或空键(不递归删子键);进程 kill 先 SIGTERM 等价(terminate),`force=true` 才 kill。

## 6. 分阶段任务与验收(每阶段独立提交)

| 阶段 | 内容 | 验收(真机) |
|---|---|---|
| **P0** | os worker `/system` 端点 + `os_system_inspect` + `os_clipboard` + `os_notify`(只读与低风险先落地)+ bridge/网关路由 + 测试 | 桌面端调用:进程列表/显示器信息/读注册表/剪贴板读写/通知弹窗 5 项真机通过;单测绿 |
| **P1** | `os_system_control`(杀进程/注册表写删)+ 守卫 + 确认名单 + 测试 | 关键进程 kill 被 blocked;写注册表成功回读一致;确认卡弹出且拒绝后不执行 |
| **P2** | computer_action:`wait_for` / `multi_select` / `multi_edit` / `type` 补参数 / `drag` bug 修复(+可选 `locate_element`) | 真机:等登录框出现后自动填写;批量勾选 5 项逐项回执;type 带 clear 生效 |
| **P3** | 打包(worker.spec + requirements-workers)+ 桌面端发版说明 + 文档同步 + 全量回归 | 新安装包在干净机器可用;旧安装包调用新工具得到"需更新桌面端"引导文案 |
| **P4(可选)** | 窗口 focus/resize(需先探测 cua-driver 能力);`locate_element` 若 P2 未做 | 真机窗口切换/缩放 |

## 7. 测试计划

- worker:`test_os_system_worker.py`(直调 `_system_operation`,含守卫正反例:系统进程 kill 被拒、
  普通进程 kill 成功、注册表敏感路径被拒)+ 显示器/剪贴板/通知的字段断言(mock subprocess)。
- 工具:`test_os_system_inspect_tool.py` / `test_os_system_control_tool.py` / `test_os_clipboard_tool.py` /
  `test_os_notify_tool.py`(照抄 `test_os_recycle_bin_tool.py`:env 缺失文案、payload 捕获、工厂绑定)。
- computer_action:`test_computer_action_tool.py` 契约 token 列表 + description 断言同步;
  `test_computer_control_worker.py` 新动作校验/路由用例。
- 打包:`test_worker_spec.py` 断言 psutil 进 collect 列表。

## 8. 风险与开放问题(请审核确认)

1. **工具切分**:4 个新工具(inspect/control/clipboard/notify)是否认可?可合并为 2 个
   (inspect+control),但 notify/clipboard_set 会被 control 的确认卡连坐——不推荐。
2. **确认策略**:`os_system_control` 整体 high+always_confirm(每次调用弹卡),是否够/是否过度?
3. **桌面端发版依赖**:新能力必须在**新版桌面客户端**上才可用(worker + bridge + 网关三处改动);
   旧版设备的引导文案是否可接受?是否需要"设备能力探测"先行(当前无版本协商,列为后续改进)?
4. **P4 窗口 focus/resize**:cua-driver 是否暴露对应工具需先探测(仓库内无法证实);
   若需 pywin32 自实现,是否接受新增依赖?
5. **剪贴板读的隐私边界**:`clipboard_get` 内容会进对话上下文;是否需要默认开启还是首次使用提示?

## 9. 与第三方形态的关系

- 本计划落地后,平台对"桌面系统能力"的**生产形态**完全自研;Windows-MCP provider 仅保留为
  开发机自测通道(或按需下架),不参与用户侧交付。
- research 文档 §6 登记的"首页助手动态池丢 headers"断链与本计划无关(那是第三方形态的路径),
  仍按原记录跟进。

## 10. 调研证据索引(本轮)

- computer_control 域:`computer_action.py:29-52`(schema 无枚举)、`computer_control_worker.py:49-54`
  (动作集合)、`98-198`(校验)、`118`(字段复制清单)、`212-273`(cua 映射)、`300-306`(回执白名单)、
  `api/requirements-workers.txt:1-4`(依赖)、`api/scripts/pyinstaller/worker.spec:22-53`(collect/hiddenimports);
  `drag from_element` 丢弃:`worker.py:149-151` vs `118/252-255`。
- host_os 与治理:四件套(`host_os/os_recycle_bin.{py,yaml}`、`positions.yaml`、`__init__.py`)、
  worker 端点(`os_automation_worker.py:2891-2928`)、守卫样例(`:1924-1937/2229-2360`)、
  确认名单(`internal/core/agent/entities/tool_policy_entity.py:19-36`)、治理表
  (`internal/model/tool_governance_entity.py:35-47`)、预挂载元组(`assistant_agent_service.py:1313-1339`)、
  按需表(`:105-138`)、候选收集(`tool_inventory_service.py:289-334`)、桌面桥(`desktop/bridge.js:5-46`)、
  网关白名单(`desktop/device-gateway.js:20-30`)。

## 11. 落地记录（2026-10-13）

- **P0**：os worker `/system` 端点（op 分派）+ `os_system_inspect` / `os_clipboard` /
  `os_notify`（四件套 + 按需挂载）+ 桌面桥/设备网关 `/system` 路由；真机 5 项通过
  （进程排行/显示器 2560x1440@1.25/注册表读取/剪贴板中文往返/系统通知）。
- **P1**：`os_system_control`（process_kill / registry_set / registry_delete）+
  fail-closed 守卫（进程名单、注册表路径段匹配）+ ToolPolicy high + always_confirm；
  真机通过（守卫三正例 / HKCU 写读删闭环无残留 / 杀测试进程 / 自我保护）。
- **P2**：`computer_action` 新增 `wait_for` / `multi_select` / `multi_edit` /
  `focus_window` / `resize_window`（15→20 动作）；`type` 补 `clear`/`press_enter`；
  `drag` 的 from_element 假支持改为显式拒绝；清理死代码 `_cua_targeted`；
  真机 wait_for 命中（attempts=1）与超时路径。
- **P4（提前完成）**：探测 cua-driver 0.26.1 后确认底层具备——`focus_window` 包装
  `bring_to_front`、`resize_window` 包装 `set_window_frame`（缺省字段自动取
  `list_windows` 的 `bounds` 当前值合并；真机核对 bounds 结构为 {x,y,width,height}）。
- **P3**：`worker.spec` collect_all 与 `requirements-workers.txt` 增加 psutil；
  08-os-automation 文档同步；全量相关回归通过。
- **与计划的差异**：① `press_ctrl`（Ctrl 组合多选）在 cua 后端不可实现（其 press_key
  无按住语义），仅 pyautogui 后端支持，cua 后端显式拒绝并给出引导；② P4 由"待探测"
  变为"已实现"（成本极低，直接随 P2 交付）。
- **已知边界（如实记录）**：新工具与动作依赖**新版桌面客户端**（worker 端点 + 桥 +
  网关三处），旧版客户端调用返回 not_found；桌面端包体积将随 psutil 增加（极小）。
