# 按需提权：通用 `os_elevated` 工具（2026-12-03）

**状态：实施中｜用户决策：方案 B（按需提权，不让整包以管理员运行）**

## 用户需求（原话）

> 「我还有个问题，就是能否让小钰拿到电脑系统的管理员操作权限？很多工作没有管理员权限
> 只能让用户自己手动操作，然而很多用户连复制黏贴命令行运行都看不懂」
>
> 「直接做B方案，可以把提权这一步单独做一个工具，所有的需要管理员权限的工具或者
> 命令行操作都可以按需调用」

## 为什么不选方案 A（整包 requireAdministrator）

| 代价 | 说明 |
|---|---|
| 每次启动弹 UAC | 与用户痛点同源：用户「连命令行都看不懂」，换成看不懂的弹窗没解决问题 |
| 安全边界全没 | 主进程 + worker + 全部工具都在 admin 上下文；一次误删的权限范围从用户目录变成整盘 |
| 现有 `needs_admin` 保护失效 | 处处是 admin，fail-closed 检测恒为 True |
| Electron 受限 | admin 下拖拽文件、系统对话框受 Windows UIPI 限制 |

## 目标链路

```
用户：「帮我整理下 C 盘碎片」/「清一下系统垃圾」
  ↓
小钰调用 os_elevated(purpose="/defrag", payload={op:analyze,drive:C}, reason="...")
  ↓
[确认卡]「这一步需要系统权限：磁盘碎片分析。Windows 会弹一次授权框，
        点『是』后自动完成。」← 用户在这里点确认（中文、可理解）
  ↓
云端 → 设备网关 device_dispatch(purpose="/elevate") → 桌面 bridge(9876)
  ↓
os_automation_worker POST /elevate
  ↓
ShellExecuteW(lpVerb="runas")  拉起 `yujianwo-worker.exe os --elevated-once
                                          --elevated-payload <base64>` （短命子进程）
  ↓
UAC 弹窗 → 用户点「是」→ 子进程以 admin 执行**单个** purpose → stdout 回传 → 退出
  ↓
结果原路返回，永远不落盘、不常驻管理员进程
```

## 关键设计决策

### 1. 提权是**独立工具**，不是给现有工具加开关

`os_elevated(purpose, payload, reason)` 是唯一提权入口。理由：
- 现有工具（`os_disk_defrag` / `os_cleanup` / `os_terminal` / `os_system_control`）
  拿到 `needs_admin=true` 时**不自己提权**，而是把「可提权」信号交回给模型/用户；
- Agent 看到信号后调 `os_elevated(purpose=..., payload=...)` 复用同一份 payload；
- 好处：提权动作在审计/计费/确认卡上是**独立可识别的一类**，不会混在普通操作里。

### 2. 白名单而非任意命令

`purpose` 只接受**已在设备网关白名单内的端点**（`/defrag` `/cleanup` `/mover`
`/system` `/exec` `/file` `/recycle` `/snapshot`）。`/elevate` 自身不可嵌套
（防提权放大器）。理由：`os_elevated` 的 payload 最终由 admin 子进程执行，
若允许任意 purpose/命令，等于给 Agent 一个无审计的 root shell。

`/exec` 允许但**受既有删除命令守卫约束**（`os_automation_worker` 的
fail-closed 扫描对 admin 子进程同样生效）——这是「命令行操作按需提权」的落点，
同时不破坏「删除只进回收站」的治理。

### 3. `--elevated-once` 单次模式

`yujianwo-worker.exe os --elevated-once --elevated-payload <base64>`：
- 不监听端口（不占 8765，不干扰常驻 worker）；
- 只执行一个 purpose，结果写 stdout 后退出；
- 继承既有全部守卫（快照、删除守卫、超时、输出限长）。
- token 由父进程经环境变量传入，子进程内校验一致。

### 4. UAC 拒绝 = 明确失败，不静默降级

用户点「否」时 `ShellExecuteW` 返回 ≤32，工具返回：
> 「你取消了系统授权，这一步没有执行。」

**禁止**回退到「请你自己以管理员身份运行」这类文案，也禁止改走其他工具绕路
（与 `device_required` 的 `fallback_forbidden` 同源）。

### 5. 一次性授权，不常驻

不做「记住授权 N 分钟」。Windows UAC 本身每次弹框；如果要减少打扰，
应由用户在系统层设置，而不是我们偷偷缓存一个高权限进程。

## 实施步骤

| # | 改动 | 文件 |
|---|---|---|
| 1 | worker 加 `--elevated-once` / `--elevated-payload` 参数与单次执行分支 | `api/scripts/os_automation_worker.py`（main + 新函数）|
| 2 | worker 加 `POST /elevate`：白名单校验 + `ShellExecuteW("runas")` + 等待子进程 + 捕获 stdout | 同上 |
| 3 | 通用工具 `os_elevated`（purpose/payload/reason）+ yaml + positions | `providers/host_os/os_elevated.py/.yaml` |
| 4 | 策略：`always_confirm` + `high_risk`；确认文案「这一步需要系统权限：…」 | `tool_policy_entity.py`、`function_call_agent._TOOL_ACTION_LABELS` |
| 5 | 桌面接线路由 `/elevate` | `desktop/bridge.js` targets、`desktop/device-gateway.js` 白名单 |
| 6 | 让 `os_disk_defrag` / `os_cleanup` 的 `needs_admin` 结果带 `elevatable: true` + 建议 purpose | 两个工具模块 |
| 7 | 测试：白名单拒绝 / 嵌套拒绝 / UAC 取消 / 成功回传 / 既有守卫仍生效 | `test/.../test_os_elevated_tool.py`、worker 端测试 |
| 8 | 文档：工具池 §host_os 增一节 + 计划归档 | `docs/prd/modules/01-agent-tool-pool.md` |

## 平台差异

| 平台 | 提权方式 |
|---|---|
| Windows | `ShellExecuteW(None,"runas",exe,args,None,1)` |
| Linux/macOS | `sudo` 需要 tty，无法非交互 → **明确返回不支持**，不假装成功 |
| 非打包（开发模式） | 无 exe，用 `python scripts/worker_super.py os --elevated-once`，同样走 runas |

## 风险与缓解

| 风险 | 缓解 |
|---|---|
| Agent 滥用提权 | `always_confirm`（每次都要用户点）+ `reason` 必填进确认文案 |
| 提权进程被用于持久化 | 单次执行、不监听端口、执行完即退出；不提供「安装服务/写计划任务」类 purpose |
| 命令注入 | payload 走 JSON 序列化 + base64，不经 shell 拼接 |
| 子进程卡死 | 复用 `process_runner` 的进程组 + 超时杀树 |
| 用户看不懂 UAC | 确认卡先解释「会弹一次 Windows 授权框」，把未知变成已知 |

## 不在本次范围

- 整包 `requireAdministrator`（方案 A，已否决）
- Linux/macOS 的 sudo 交互式提权（无 tty 不可行）
- 「记住授权」缓存（违反 UAC 语义）
