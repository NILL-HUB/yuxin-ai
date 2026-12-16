# UI 快速路径（UIA 缓存 + 快速执行 + 变化门控）实施计划

> 状态：已落地（2026-12-17）。来源：`docs/research/2026-12-16-ui-text-stream-mvp.md` §6.10–§6.15 的 MVP 实测。
> 原则：只落地已实测可行项；多租户硬阻塞项（每用户本地模型、持续云端视频/音频流）明确不实现。

## 1. MVP 实测结论（决定实现范围）

| 候选 | 实测 | 结论 |
|---|---|---|
| 变化门控截屏 + ROI | 窗口截屏 27.5–32.1 ms；静态帧 diff=None；点击后首帧检出，变化 bbox 占窗口 42.5% / 全屏 3.25% | 实现 |
| UIA 执行默认等待 | `Invoke()` 默认 waitTime=0.5s 实测 517.4ms；`waitTime=0.02` 为 23.3ms（~22×）；`SetValue` 同 | 实现 |
| 稳定结构指纹 | 显示值变化时严格文本指纹变、结构指纹不变（交互元素 36=36），按 role+name 可解析 | 实现 |
| 行级 NDJSON 流式计划 | 6 动作首行 1.98s、末行 2.60s；可提前 ~0.62s 执行首动作 | 实现解析+本地顺序执行入口 |
| 安全护栏（dry-run、身份校验、循环熔断） | 纯本地规则，无硬阻塞 | 本轮实现这三项；双 Esc/物理接管/覆盖层排除需桌面原生钩子，留待桌面端阶段 |
| 每用户本地 LLM/VLM、持续云端音视频流 | 多租户成本/部署硬阻塞 | 不实现 |

## 2. 实现清单

### 2.1 `api/scripts/ui_fast_path.py`（新模块）
- 纯逻辑（可单测）：标签清洗（零宽字符/空白）、interactive/click/value 角色集、`strict_fingerprint`、`structural_fingerprint(elements)`、按 role+name 解析目标、NDJSON 解析、`LoopGuard`（连续相同变更动作上限 2）、`diff_roi`（PIL 变化框）。
- `UiStateCache`：本机内存、`max_windows=8` / `max_layers=2` / `ttl=600s`；层含 stream_text/lines/version/双指纹/时间戳/耗时；LRU 淘汰。
- UIA 宿主机适配（延迟 import uiautomation/win32gui/PIL，不可用返回结构化错误）：
  - `observe_window(hwnd)`：抓 UIA 树 → 清洗/过滤（离屏/零尺寸/窗口外）→ 文本流 + lines + 双指纹；
  - `execute_ui_action(hwnd, action, layer)`：按 id/path 解析控件，执行前校验 live role/name/bbox 与缓存一致（不一致重观测一次），`Invoke(waitTime=0.02)` / `SetValue(text, waitTime=0.02)`；支持 dry-run；
  - `capture_change_roi(hwnd, threshold)`：窗口截屏 + 与上一次比对返回 changed/bbox/占比（本机，无云调用）；
  - 目标窗口解析：显式 `hwnd`/`pid`/`window_id`，否则当前前台窗口。

### 2.2 `api/scripts/computer_control_worker.py` 接入
- 新动作：`ui_observe`、`ui_click`、`ui_set_value`、`ui_execute_plan`（steps 或 ndjson）、`ui_screenshot_change`。
- 新动作全部走本机 UIA 快速路径，不依赖 cua-driver/PyAutoGUI；`/control` 路由与 bridge 不变。
- 校验：白名单、name/role/text 必填、dry_run/refresh/include_stream 等 bool 字段；禁止与旧动作混排（返回清晰错误）。
- 进程级 `UiStateCache`、`LoopGuard`；dry-run 不执行、仍返回将执行的目标。
- `_will_use_foreground` 对 ui_* 动作返回 False（后台 UIA，不抢焦点）。
- `worker.spec` 补 hiddenimports：`scripts.ui_fast_path`、`uiautomation`（可用时）；打包缺失不阻断启动，动作返回明确错误。

### 2.3 `computer_action.py` 工具描述
- 在 `ComputerActionInput` / `ComputerActionTool.description` 声明 ui_* 快速路径动作与参数（模型可见入口）；不放宽既有风险/审批。

### 2.4 测试
- `api/test/scripts/test_ui_fast_path.py`：纯逻辑单测（清洗、结构指纹容忍/失效、role+name、NDJSON、LoopGuard、diff_roi、cache 上限/TTL、dry-run、身份校验失败回退）。
- `api/test/scripts/test_computer_control_worker.py` 增补：ui_* 校验、路由不走 cua、dry_run、循环熔断、缓存命中与重观测。
- `api/test/internal/core/tools/test_computer_action_tool.py`：描述/契约覆盖 ui_*。
- 宿主机真实冒烟（Windows）：Calculator/Edge 真机一次 `ui_observe` + `ui_click/ui_set_value` 验证与耗时。
- 全量相关 pytest + 前端构建不涉及；文档同步 `docs/prd/modules/08-os-automation.md`、必要时 `09-desktop-client.md`。

## 3. 验收指标
- 单测/worker 测试全绿；真实 Windows `ui_observe → ui_click` 成功、Invoke 耗时从 ~520ms 降到 ~25ms 级；`ui_screenshot_change` 静态不变/变化命中；缓存层有界（max_layers/TTL）。
- 无断链：每个新动作在工具 schema、worker 校验、执行分发、单测、文档六处都有入口。

## 4. 落地记录（2026-12-17）

- 实现文件：`api/scripts/ui_fast_path.py`、`api/scripts/computer_control_worker.py`（ui_* 动作校验/分发/缓存/循环熔断/重观测重试/错误语义）、`computer_action.py` + `computer_action.yaml`（工具 schema/描述）、`worker.spec`（uiautomation/comtypes + pywin32 hiddenimports）、`api/requirements-workers.txt`（uiautomation 登记）。
- 测试文件：`api/test/scripts/test_ui_fast_path.py`、`api/test/scripts/test_computer_control_worker_ui_fast.py`、`api/test/internal/core/tools/test_computer_action_ui_fast.py`；与既有 `test_computer_control_worker.py`、`test_computer_action_tool.py` 合计 139 passed（`--noconftest`；含 `test_worker_spec.py` / `test_worker_super.py` / `test_gui_drivers.py` 扩展回归 180 passed）。
- 真实冒烟（`api/tmp/ui_stream_mvp/ui_fast_path_smoke.py`，真实 `/control` HTTP）：Calculator 5 步计划 210–252ms（单步 Invoke 29.8–33.7ms；默认 waitTime=0.5s 对照 517ms）；`Display is 15` 正确；`strict` 变 / `structural` 不变；dry-run/错误/混排 400/循环熔断全部实测；Edge observe 159 元素 718.9ms，`ui_click dry_run` 绑定成功；可见 Tk 窗口变化门控静态 `changed=false`、标签 0→77 命中 bbox/ROI（1.5%）。
- 与初版计划的差异（实测驱动）：
  - 变化门控增加遮挡检测（`WindowFromPoint` 3×3 采样）+ `PrintWindow` 兜底，三态输出 `capture_method`/`occluded`/`reliable`/`warning`；实测发现被遮挡的 Windows 11 计算器（UWP）即使 PrintWindow 也可能返回滞后帧，因此强制 `reliable=false` 而不是静默当可靠帧；可见 GDI 窗口走 `screen_grab` 为可靠路径。由此取消了原计划「遮挡下也保证变化命中」的不实假设。
  - `resolve_window_hwnd` 显式选择器解析失败直接报错，不静默回退前台（防误操作）；`window_id` 校验为整型句柄。
  - 循环熔断签名加入 `hwnd`，避免不同窗口同名按钮互相误熔断。
  - 仍保留未实现：桌面端双 Esc/物理接管/覆盖层排除（需桌面原生钩子，愿景设计、未实现）；每用户本地 LLM/VLM 与持续云端音视频流（多租户硬阻塞，不实现）。
