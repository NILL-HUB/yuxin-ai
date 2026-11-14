# 通用 GUI 控制底座：桌面控制 + 手机 GUI 自动化

- 状态：**P0 实施中（2026-11-14）**
- 关联：`docs/prd/extensibility-design.md`（第三方能力接入）、`docs/prd/modules/09-desktop-client.md`（桌面端）、`docs/prd/modules/11-mobile-client.md`（移动端）
- 目标：把 `computer_action` 从「Windows 桌面专用」升级为**平台无关的 GUI 控制底座**；桌面作为通用兜底，手机作为下一个被控端。

---

## 1. 现状（代码实测）

```
computer_action（工具，薄层，只透传 actions）
  → worker_client.call_host_worker(purpose="/control")
  → 设备解析：ExecutionTarget.device_id → desktop_bridge → 设备网关 / 直连
  → 桌面端 computer_control_worker.py
      → cua-driver（Windows UIA：元素树 + 后台点击）
      → pyautogui（前台坐标：click/type/screenshot）
```

已具备、可直接复用：
- **传输抽象**：`worker_client` 统一 bridge / gateway / 静态 env 解析；
- **设备表**：`desktop_device`（device_id/platform/bridge_origin/token/心跳/租约/吊销）；
- **网关**：Socket.IO `/device` + `device_dispatch` + `/desktop/gateway/result`（purpose/payload 任意）；
- **执行目标**：`conversation.desktop_device_id` → `ExecutionTarget`（cloud/device，不隐式回退）；
- **审批**：`ToolPolicy`（观察动作免确认）+ `ActionReviewService`（后果授权）。

缺口（本次要补）：
1. **没有 Driver 抽象**：worker 里 `if cua / else pyautogui` 硬编码，加手机必须改主干；
2. **视觉闭环缺失**：截图只作为文本 URL（`![screenshot](url)`）进 ToolMessage，主模型看不到图；
3. **没有元素标注**：模型只有文字元素树，对自绘界面只能"猜坐标"；
4. **手机动作词汇/审批分级**：没有 tap/swipe/keyevent 等，也没有拨号/短信/安装的风险分级；
5. **设备类型/传输**：`desktop_device` 无 `device_type`/`capabilities`/`transport`（手机注册与路由的阻塞点）。

---

## 2. 移动端形态结论：Capacitor 壳 + 原生插件，不需要重写原生 UI

| 需求 | 纯 Web | Capacitor 壳 + 原生插件 | 说明 |
|---|---|---|---|
| 无障碍读屏/点击 | ❌ | ✅ | 自研 Kotlin 插件封装 AccessibilityService；WebView 通过插件桥调用 |
| 截图 | ❌ | ✅ | **Android 11+ 用 `AccessibilityService.takeScreenshot()`，只依赖无障碍权限**（一次开启长期有效）；MediaProjection 仅在需要高帧率/全屏录屏时可选 |
| 后台保活/长连接 | ❌ | ✅（受限） | 前台服务 + 电池优化白名单；厂商 ROM 需引导 |
| 元素树/动作 | ❌ | ✅ | 插件方法：dumpHierarchy / tap / swipe / inputText / keyevent / startApp |
| 打包形态 | 不需要 | **刚需** | 浏览器沙箱无法访问无障碍/录屏 |

**结论**：保留现有 Vue 移动端 UI + Capacitor 壳，新增原生插件层；不重写原生 UI。授权摩擦比预想小：**开一次无障碍即可同时获得「读元素树 + 截图 + 点击/滑动/输入」**，不需要每次会话确认录屏。

**权限模型（P1 必须实现的引导，不能承诺零授权）**

| 能力 | 依赖 | 授权方式 | 持久性 |
|---|---|---|---|
| 元素树 / 截图 / 点击滑动输入 | AccessibilityService | 用户手动在「设置 → 无障碍」开启 | 长期（重启后自动恢复，可能被系统回收） |
| 高帧率/全屏录屏（可选） | MediaProjection | 系统弹窗，每次会话 | 一次性（Android 14+ 更严） |
| 「正在被控制」悬浮提示 | SYSTEM_ALERT_WINDOW | 系统弹窗 | 长期 |
| 后台保活 | 前台服务 + 电池优化白名单 | 设置页 + 通知 | 用户可撤销 |

合规：无障碍权限在国内应用商店审核严格，必须在应用内明确用途说明、提供关闭入口与隐私政策入口，否则可能被拒。

---

## 3. 目标架构

### 3.1 分层

```
工具层  computer_action(target="desktop" | "android" | "android:<serial>")
          │  统一动作词汇（见 3.2），平台差异不暴露给模型
          ▼
传输层  worker_client（bridge / gateway / 静态 env）——不变
          ▼
driver 层  GuiDriver 协议 + 注册表（本次新增）
          ├─ CuaDriver        （Windows UIA：元素树 + 后台点击）
          ├─ PyAutoGuiDriver  （前台坐标：click/type/screenshot）
          └─ AdbDriver        （Android：tap/swipe/input/keyevent/screencap/dump）
          ▼
设备层  桌面端 worker（现有）/ 手机原生 agent（P1，复用同一 driver 协议）
```

### 3.2 统一动作词汇（平台映射由 driver 负责）

| 统一动作 | 桌面（cua/pyautogui） | Android（adb） |
|---|---|---|
| `capture` | `get_window_state`（元素树+可选截图） | `uiautomator dump` + `screencap` |
| `screenshot` | `get_desktop_state` / pyautogui | `exec-out screencap -p` |
| `click` / `tap` | click(x,y) 或 element_index | tap(x,y) 或 element_index |
| `type` / `set_value` | type_text / set_value | `input text`（ASCII）/ 元素 setText |
| `swipe` | drag | `input swipe` |
| `scroll` | scroll_{direction} | swipe（按方向换算） |
| `press` | press_key | `input keyevent`（back/home/recents/enter） |
| `hotkey` | hotkey | 无（返回不支持） |
| `list_apps` / `launch_app` | cua | `pm list packages` / `monkey -p` |
| `current_app` | （可由 list_windows 推导） | `dumpsys window` 解析 |
| `wait_for` | 轮询元素树 | 轮询 dump |

### 3.3 视觉闭环（本次核心）

```
screenshot / capture(annotate=true)
  → worker 在截图上叠加 element_index 标注（Set-of-Mark）
  → 工具结果返回 screenshot_url
  → function_call_agent 构造 ToolMessage 时：
      文本块（元素树/动作回执）+ 图片块（image_url，最多 2 张）
  → 模型"看图选号"：click(element_index=12)
```

约束：
- 图片只进最近一条工具结果，历史图片由 `prune_message_images` 裁剪；
- 模型不支持 `IMAGE_INPUT` 时自动退化为纯文本（元素树 + 标注说明）；
- 单轮工具图片上限 2 张（避免 token 爆炸）。

### 3.4 终端形态决策（2026-11-14）

| 端 | 形态 | 原因 |
|---|---|---|
| 遥控端（发任务/看进度/审批/产物/设备列表） | **H5 / PWA** | 现有移动 Web 已覆盖；iOS 也能用，免装、免审核 |
| Android 被控端（GUI 自动化） | **Capacitor 壳 + 自研原生插件** | 无障碍/截图/前台服务必须原生；UI 复用同一套 Vue |
| iOS 被控端 | **不做** | iOS 无第三方跨 App 读屏/点击 API（XCUITest 仅限开发测试）；侧载需 App Store 审核或欧盟受控市场（门槛极高），投入产出不成立 |

结论：**只做一个 Android 被控端 App + 一个 H5 遥控端**；不为 iOS 单独出包。

### 3.5 审批分级

| 类别 | 动作 | 分级 |
|---|---|---|
| 观察 | `capture` / `screenshot` / `dump` / `list_apps` / `current_app` / `wait_for` | 免确认（只读） |
| 常规写入 | `click` / `tap` / `type` / `swipe` / `scroll` / `press` / `launch_app` | medium（后果授权 `write_local`，默认放行） |
| 敏感 | `dial`（拨号）/ `sms` / `install` / `uninstall` / `settings` / `clear_data` | high + always_confirm（必须人工） |

---

## 4. 分期

| 期 | 内容 | 可验证性 |
|---|---|---|
| **P0（本次）** | GuiDriver 抽象 + registry；AdbDriver；`computer_action.target`；元素标注；视觉闭环；手机敏感动作审批；提示词；单测 + 模拟器端到端 | 本机 adb + AVD `Medium_Phone_API_36` |
| P1 | 手机原生 agent（Capacitor 插件：无障碍/录屏/前台服务/网关客户端）；手机自注册为设备；gateway-only 解析；`device_type/capabilities/transport` 字段 | 需 Android 真机/模拟器 + 打包 |
| P2 | 通用设备屏 viewer（截图轮询 + 触控映射 + 返回/Home/启动应用）；人工接管 | UI + API |
| P3 | **iOS 被控端不可行**：iOS 没有 Android 无障碍的等价能力（第三方 App 无法读取其他 App 的 UI 树、无法模拟点击其他 App；XCUITest/WDA 仅限开发测试环境）。iOS 只定位「遥控端 + 审批端 + 云端会话端」，或依赖目标 App 提供 App Intents/Shortcuts 做有限自动化 | 需产品决策 |

---

## 5. 风险与边界

| 风险 | 处置 |
|---|---|
| 手机中文输入：`adb shell input text` 不支持非 ASCII | P0 明确返回可读错误（建议元素 `set_value` 或安装 ADBKeyboard）；不静默失败 |
| 模拟器/真机性能差异 | 端到端只在模拟器验证动作协议；性能与保活归 P1 |
| 截图进模型导致 token 膨胀 | 单轮最多 2 张 + `prune_message_images` + 只对含 `screenshot_url` 的结果启用 |
| 手机误被选为桌面任务执行端 | P1 引入 `device_type`/`capabilities` 后按 purpose 过滤；P0 用 `target=android` 显式指定 |
| ADB 需要 USB 调试（普通用户不可用） | ADB 仅作为开发/测试通道；产品形态走 P1 原生 agent |
| 无障碍/录屏权限 | 平台限制，P1 做引导页；不承诺"零授权" |

---

## 6. 接线清单

| 新增产物 | 入口 |
|---|---|
| `api/scripts/gui_drivers/`（base/registry/cua/pyautogui/adb） | `computer_control_worker._run_actions` 查 registry |
| `computer_action.target` | 模型入参；`/control` payload 带 `target` |
| `annotate` 参数 | `capture`/`screenshot` 动作；worker 用 PIL 叠加编号 |
| 工具图片进模型 | `function_call_agent` 的 ToolMessage 构造 |
| 手机敏感动作分级 | `tool_policy_entity._DEFAULT_*` + `action_consequence` |
| 提示词 | `system_prompts.yaml` 规则 17/18 扩展 |
