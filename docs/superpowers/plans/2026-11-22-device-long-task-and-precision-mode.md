# 设备长任务执行模型重构 + 视频拆解精准模式（设计与实施）

> 触发：2026-11-22 实测「52.9 秒视频开 VLM 拆解」被设备端 300 秒上限杀掉。
> 用户判断：「放硬上限会让很多事都干不了」——要求重新设计限制，而不是继续加降级。

## 1. 问题本质

当前把**单次 HTTP 请求的生命周期**当成了**任务的执行窗口**：

```
工具调用 ──> call_host_worker(purpose="/exec") ──> 同步等命令跑完 ──> 返回
                     │
                     └── worker 侧 min(timeout, 300s) 裁剪
```

三个后果：

| 后果 | 表现 |
|---|---|
| 任务时长被请求时长封顶 | 视频拆解、批量渲染、大文件处理、长 OCR、模型慢时全部 300s 必死 |
| 后台端点同受同一裁剪 | `/exec_background` 也走 `_exec_operation` → 同一 300s，等于「后台」只是异步等待，不是「长任务」 |
| 工具层各自复制上限 | `os_terminal` 工具层又写了一遍 `min(timeout, 300)`；新增长任务工具还得再写一遍 |

这不是「某个工具的参数没调好」，而是**执行模型缺失一层**：没有「设备任务（job）」这个概念，只有「请求（request）」。

## 2. 全局扫描（同类洞，不止视频）

| 位置 | 现状 | 性质 |
|---|---|---|
| `os_automation_worker.py: _exec_operation` | `min(timeout, TERMINAL_MAX_TIMEOUT_SECONDS=300)` 对前台/后台一视同仁 | **根因层** |
| `os_terminal.py:139` | 工具层再 `min(timeout_seconds, 300)` | 第二处硬编码（重复权威） |
| `function_call_agent._build_tool_background_registrar` | `if tool_name != "os_terminal": return None`；`max_watch_seconds = 900` | 后台任务只有 `os_terminal` 有进度/终态回投 |
| `force_finish` / 停止 | 不 kill 设备上的后台任务 | 用户停止后设备仍在跑（不可中断） |
| `video_deconstruct` | 内层 `timeout 280` + 前台同步 | 视频专属补丁，应落在通用模型上 |

## 3. 设计：请求时长与任务时长解耦

### 3.1 三级预算（单一权威在 worker）

| 层级 | 默认 | 可配 | 语义 | 越界行为 |
|---|---|---|---|---|
| 请求超时 | 30–60s | — | 启动/查询/停止这一个 HTTP 往返 | 报错并可重试（三个操作都幂等） |
| 任务软预算 | 30min | `OS_AUTOMATION_BACKGROUND_SOFT_BUDGET_SECONDS` | 正常任务预期时长 | **不杀**，状态里标 `over_budget=true`，前端提示「已超预期，可停止」 |
| 任务硬天花板 | 4h | `OS_AUTOMATION_BACKGROUND_MAX_TIMEOUT_SECONDS` | 防永久挂死、占满资源 | kill 整棵进程树 + 终态 `error=timeout` |

前台 `/exec` 保持 300s（同步语义、防挂死），因为前台请求**不该**用来跑长任务；长任务一律走后台。

### 3.2 设备任务（DeviceJob）抽象

```
start   POST /exec_background  → {ok, task_id, status:"running"}      （秒级返回）
status  POST /exec_status      → {status, duration_ms, output_preview,
                                  output_lines, over_budget?, result?} （秒级返回）
kill    POST /exec_kill        → {ok}                                 （秒级返回）
```

- 任务结束结果保留 TTL 30 分钟（现状），供「本轮结束后再查」。
- `status` 新增 `over_budget`；`last_output_at` 用于前端判「卡住」而非「在跑」。
- 工具侧统一 helper：`host_background_job.py`（start/query/kill/register_watcher），**禁止各工具再写一套**。`os_terminal` 改为复用。

### 3.3 谁有资格长跑：能力判定，不是工具名白名单

`_build_tool_background_registrar` 由「`tool_name == os_terminal`」改为**通用注册器**：

- 每轮为每个工具都注入 registrar（纯回调，不触发 IO，开销可忽略）；
- 只有工具真的启动了后台任务才调用它（`register(task_id, payload)`）；
- `max_watch_seconds` 从工具返回/注册参数读（默认按硬天花板推导），不再写死 900。

这样新增任何长任务工具（视频拆解、批量渲染、模型推理）**不需要再改 agent 代码**。

### 3.4 可中断

- 用户停止本轮：watcher 轮询时若发现本轮已取消 → 调 `/exec_kill`（task_id 已在手），并推「已停止」终态。
- 未注册 watcher（本轮已结束）：任务保留 30 分钟，可用 `os_terminal(task_id=...)` 查询/停止。
- worker 侧 kill = 杀整棵进程树（现状），保证 ffmpeg / rea-video 子进程不会残留。

### 3.5 可恢复

- 终态由 watcher 落库（`_persist_background_completion`，现状），刷新会话仍能看到结果；
- 任务结果在 worker 保留 30 分钟，便于「本轮结束后再取」；
- 超过 TTL 的终态任务被回收，查询返回可读错误（现状）。

## 4. 视频拆解「精准模式」（用户明确要求：要精准不要快）

| 参数 | 原默认 | 新默认 | 理由 |
|---|---|---|---|
| `use_vlm` | false | **true** | 无 VLM 实测把实拍判成 AI（置信度 0.4–0.6）；既然长任务能跑，精度优先 |
| `max_vlm_shots` | 4 | **12** | 52.9s/7 镜头全部交给 VLM 判定 |
| `packaging` | false | **true** | 字幕时间轴/花字是拆解结论的一部分（OCR +100s 可接受） |
| `moments` | false | false | 只在用户明确要「揭秘/反转」时开（额外 3–5 次 VLM） |
| 执行模式 | 前台 /exec | **后台任务**（默认） | 只有后台能容纳 VLM 的分钟级单次调用 |

模型仍取 `vision_analyze`（当前 qwen 系列）；内层 `timeout` 不再写死 280，改为按任务预算（由 worker 裁剪）。

返回语义：`{ok, background: true, task_id, status:"running", hint}`；完成后 watcher 把终态 stdout（VIDEO.md 摘要）回投到工具卡。

## 5. 实施清单

| # | 改动 | 文件 |
|---|---|---|
| 1 | 三级预算常量 + `_exec_operation(max_timeout=)` + 后台 `over_budget` | `api/scripts/os_automation_worker.py` |
| 2 | 统一 helper（start/query/kill/register） | `providers/host_background_job.py`（新） |
| 3 | `os_terminal` 改走 helper（去掉工具层 300 硬编码） | `providers/host_os/os_terminal.py` |
| 4 | registrar 通用化 + `max_watch_seconds` 可配 + 取消时 kill | `core/agent/agents/function_call_agent.py` |
| 5 | `video_deconstruct` 精准模式 + 默认后台 | `providers/host_os/video_deconstruct.py` |
| 6 | 单测：预算裁剪、helper、后台返回语义、取消 kill | `test/...` |
| 7 | 重编 worker exe（PyInstaller）+ 桌面端 0.1.38 + 安装 | — |
| 8 | 端到端实测：52.9s / 7 镜头 + VLM 12 镜 + 包装层 | — |
| 9 | 文档：08-os-automation（执行时限分层）、01-agent-tool-pool（精准模式）、09（worker 重编） | `docs/prd/modules/...` |

## 6. 验收矩阵

| 场景 | 期望 |
|---|---|
| 短命令（echo） | 前台秒级返回，行为不变 |
| 长命令 ≤ 硬天花板 | 后台跑完，watcher 回投终态与 stdout |
| 超过软预算 | 状态 `over_budget=true`，任务继续，不误杀 |
| 超过硬天花板 | kill 进程树，终态 `error=timeout`，可读 |
| 用户停止本轮 | 设备任务被 kill，工具卡显示「已停止」 |
| 本轮结束才完成 | 终态落库；可用 task_id 查询（TTL 内） |
| 视频拆解精准模式 | VLM 逐镜判定 + 字幕时间轴，完成时间 > 300s 仍成功 |
| 无 VLM 配置 | 自动降级为纯像素统计，不中断（保持现有行为） |

## 7. 明确不做

- 不做「任务断点续跑」：rea-video / ffmpeg 无中性检查点，断点语义只能靠重跑；任务级重跑由 Agent 决定。
- 不改前端任务坞协议：后台任务沿用现有 agent thought 通道（`background/task_id` 字段已存在）。
