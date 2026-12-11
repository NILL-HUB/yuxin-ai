# 电脑接管模式：状态条 + 幽灵光标轨迹（对标 ZCode Computer Use）

> 状态：**已实现**（2026-12-10，含一次设计纠正）。实现说明见 [docs/prd/modules/09-desktop-client.md](../../prd/modules/09-desktop-client.md) 的「电脑接管」一节。
>
> **设计纠正（用户 2026-12-10）**：第一版做成了「设置里开一个 30 分钟常驻接管开关」。
> 用户指出这是错的——应当是 **cua 后台控制做不到时 Agent 自动降级到前台 GUI**，
> 状态条与光标**只在这次前台操作期间出现，操作完自动消失**，不是常驻状态。
> 现已改为：开关只决定「允不允许自动降级」；覆盖层由前台动作上报驱动，空闲 4s 自动销毁。
> 参照：ZCode `resources/tools/cua-helper`（常驻 broker + 原生 ghost cursor overlay）

## 一、ZCode 的实现方式（已读源码确认）

| 能力 | ZCode 做法 | 证据 |
|---|---|---|
| 后台定向控制 | 常驻 broker 进程 + native addon（UIA/AX），不抢焦点、不动真实鼠标 | `tools/cua-helper/dist/windows-helper.js`（1.3MB）+ `build/Release/ax_native.node`（820KB） |
| **幽灵光标** | **原生绘制**：启动参数 `--ghost-cursor-overlay` → `native.ghostSetEnabled(true)` / `ghostSetMultiCursorEnabled(...)` | `enableGhostCursorOnNative()` |
| 多会话光标 | 支持多个 ghost cursor（`disableMultiCursorOverlay` 可关） | 同上 |
| 常驻控制 | broker 由父进程 PID 托管，随父进程存活/退出（watchdog） | `startLauncherLivenessWatchdog` |

**结论**：ZCode 的幽灵光标是原生（C++ addon）画在系统层。我们不复制它的二进制（闭源预编译），
改用 **Electron 全屏透明置顶窗 + DOM 渲染** 实现同等观感——可维护、可主题化、无原生编译负担。

## 二、我们的现状（已具备的底座）

| 能力 | 现状 |
|---|---|
| 后台 GUI 控制（不抢焦点） | ✅ `cua-driver`（trycua, MIT）已集成：`desktop/cua-driver-host.js` 托管 daemon，worker 经命名管道调用 |
| 前台 GUI 控制（真实鼠标键盘） | ✅ `computer_control_worker.py` 的 `pyautogui` 后端 |
| 失败升级 | ✅ cua 回执带 `escalation` 字段，Agent 可据此决定升前台 |
| 动作集 | ✅ `computer_action` 20+ 动作（capture/click/set_value/type/press/hotkey/scroll/drag/window 管理…） |
| worker → 桌面主进程通道 | ✅ bridge（127.0.0.1:9876，token 鉴权，支持进程内 handler） |

**缺口**（本次补齐）：
1. 没有"接管"授权概念——前台动作随时可能抢焦点，用户没有一次性授权入口
2. 没有任何可视化——用户不知道小钰正在动他的电脑
3. 没有光标轨迹——不知道点了哪里

## 三、方案

### 3.1 前台降级许可（不是常驻会话）

- **默认方案**：cua 后台控制（不抢焦点、不动真实鼠标）
- **自动降级**：只有 cua 做不到的动作才落 pyautogui 前台 GUI —— **由 Agent 自动选择**
- **开关语义**：设置里只有一个「允许前台操作」（默认开），关闭后前台动作返回
  `{"ok": false, "code": "needs_takeover", ...}`，Agent 只能用后台方案或告知用户
- **生命周期**：覆盖层由**前台动作上报**驱动——首个动作创建，空闲 4s 自动销毁；
  状态条上「停止操作」立即结束本次前台操作（不改变策略）
- **作用域**：本机（device 级），不跨设备、不落库、不跨重启

### 3.2 覆盖层（状态条 + 幽灵光标）

新建 `desktop/computer-overlay.html`：
- **全屏透明、置顶（screen-saver 级）、跨所有工作区、不进任务栏**
- **默认点击穿透**（`setIgnoreMouseEvents(true, {forward:true})`）；鼠标移到顶部状态条区域时临时关闭穿透，
  让「停止接管」可点（这是 Electron 官方推荐的区域可点做法）
- **顶部状态条**：`小钰正在操作你的电脑` + 当前动作文案（如「点击「保存」」）+ 步数 + 停止按钮
- **幽灵光标**：SVG 箭头 + `transform` CSS 过渡在两点间移动（280ms cubic-bezier），
  落点画一圈涟漪（点击）或拖尾（移动/滚动）
- 主窗口最小化/隐藏时覆盖层仍在——用户正是靠它知道小钰在做什么

### 3.3 轨迹管道（单一入口）

```
computer_control_worker（Python，本机）
   │ 每个动作执行后 POST /computer-activity
   │ {action, label, x, y, foreground, step, ok}
   ▼
desktop bridge（127.0.0.1:9876，token）
   │ 进程内 handler
   ▼
desktop main（Electron 主进程）
   │ 合并/节流后 webContents.send('computer:activity', ...)
   ▼
overlay 渲染层（幽灵光标动画）
```

**坐标来源**：
- 前台（pyautogui）动作 → 直接用动作自带 `x/y`
- 后台（cua）坐标动作 → 同上
- 元素寻址动作（element_index）→ 无绝对坐标，**只更新状态条文案**，不动光标
  （不伪造坐标——光标乱飞比不显示更糟）

### 3.4 动作文案（给用户看的话术）

worker 侧映射（单一权威，不让前端猜）：

| 动作 | 文案 |
|---|---|
| click | 点击「元素名或坐标」 |
| type / set_value | 输入文字 |
| press / hotkey | 按下 Ctrl+S |
| scroll | 滚动页面 |
| drag | 拖拽 |
| launch_app | 打开「微信」 |
| capture / screenshot | 查看屏幕 |

## 四、改动清单

### 桌面端
1. `desktop/computer-overlay.html`（新建）— 状态条 + 幽灵光标 + 涟漪
2. `desktop/main.js` — 覆盖层窗口生命周期；IPC（start/stop/state/activity）；
   bridge 路由 `POST /computer-activity`、`GET /computer-takeover`；接管状态与 30 分钟 TTL
3. `desktop/preload.js` — 暴露 `computerTakeover` API
4. `desktop/bridge.js` — 注册 `computerActivityHandler` / `computerTakeoverHandler`

### worker
5. `api/scripts/computer_control_worker.py` — 前台动作闸门（`needs_takeover`）+ 动作后上报轨迹
6. `api/scripts/computer_control_worker.py` — 动作 → 中文文案映射

### UI
7. `ui/src/shared/services/desktop-computer.ts`（新建）— 接管状态读写（走 preload）
8. 桌面设置「桌面客户端」tab — 「电脑接管」开关 + 说明 + 当前状态
9. i18n 中英双侧

### 测试
10. `api/test/scripts/test_computer_control_worker.py` — 闸门：未接管拒绝 / 接管放行 / 上报字段
11. `ui/src/shared/services/__tests__/desktop-computer.spec.ts` — 无 native 桥时降级

## 五、边界与取舍

| 边界 | 说明 |
|---|---|
| 覆盖层只在桌面客户端有效 | Web/手机没有系统级覆盖能力；这两端仍用对话内的步骤卡片 |
| 不做多光标 | ZCode 支持多 ghost cursor（多会话并行）；我们单会话单光标，避免屏幕上多个箭头互相干扰 |
| cua 元素寻址不画光标 | 后台控制本就不移动真实鼠标，硬画一个假光标会误导用户以为鼠标在动 |
| 接管 30 分钟 TTL | 防止用户忘记关闭；到期自动停并提示 |
| 高危动作仍需逐次确认 | 接管只解决"前台输入允许"，删除/付款类仍走既有工具确认与审批（不因接管而放宽） |

## 六、验证

1. 单测：前台闸门三态、轨迹上报字段、文案映射
2. 类型检查 + 前端构建
3. 本机真机：开启接管 → 触发一次前台 click → 覆盖层出现状态条与光标动画 → 停止接管后消失
4. 不接管时前台动作被拒且文案可操作（告诉用户去哪开）
