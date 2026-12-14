# AB 自动化测试：夜间批量（2026-12-14 05:00–09:00）

> 状态：**已完成（05:00–09:00 四批 + 复测）**。非权威快照，见 `docs/README.md` 的分层说明。

## 1. 本轮设计

- 目标：抓新 bug（**场景全部新写，不与历史 64 个重复**）；发现问题即时复测。
- 四批 × 14–15 个场景，按域拆分：
  | 批 | 文件 | 重点 |
  |---|---|---|
  | A | `scenarios_20261214_a.json` | 搜索工具域（迁 API 工具后）、零结果诚实、计费可解释、多工具协同、质量/多轮/隐私 |
  | B | `scenarios_20261214_b.json` | 桌面本机执行、云端无本机能力边界、设备离线、目录越界、危险操作确认、长任务 |
  | C | `scenarios_20261214_c.json` | 视频脚本优先/缺口校验/物化、风格技能复用、记忆闭环、图片生成 |
  | D | `scenarios_20261214_d.json` | 知识库/文件中心/应用/审批/动态/定时、会话隔离、长上下文、CSV 产出、**两条 P1 复测** |
- 编排器新增 `--scenarios` / `--max-rounds`：每批只跑 1 轮，批间不重复。
- 评审：GLM-5.3-Flash（commandcode，异构于生产的 deepseek）。

## 2. 前置修复

| 问题 | 处置 |
|---|---|
| 机器重启后 Docker 未起 | 拉起 Docker Desktop，10 个容器自动恢复；API 为生产模式（无热重载） |
| 桌面客户端跑的是**连云端**的生产版 | 切到 dev 版（连 `http://127.0.0.1`），设备 `e171aed0-…` 心跳恢复 |
| `tmp/ab_test/reviewer.py` 仍 import 12-10 重命名前的 `model_pool_entity`/`ModelPoolConfig` | 改为 `resource_pool_entity`/`ResourcePoolConfig`；不修则全部评审 ImportError（「不计分」） |
| 调度脚本输出重定向失效、C 批后未自动启动复测 | 改 `nohup` 直启 |

## 3. 结果（09:00 前补齐）

| 批 | 场景 | 均分 | 缺陷类 |
|---|---|---|---|
| A | 15 | 8.25 | 13 |
| B | 14 | 8.17 | 23 |
| C | 15 | 8.62 | 16 |
| D | 14 | **7.38** | 24 |
| A 复测 | 15 | 待补 | 待补 |

## 4. 缺陷清单

### P0

| # | 缺陷 | 证据 |
|---|---|---|
| 1 | **设备不可用时 run 失败且空白，无用户可见回答** | run `5b2bc3c5-679a-4c99-a522-1438dfe633ba`（`dev-04b-offline-retest`）：`terminal=failed`，`message_id=""`，`messages=0`；run.error 本身可读（「指定的设备不存在或已解绑…」） |

**根因**：设备校验（`AssistantAgentService._resolve_conversation_device`）在 message 落库**之前**执行；失败时 `run.message_id` 为空，`finalize_interrupted_message` 对空 id 直接返回 False → 前端拿到 failed run 但没有任何 message 可渲染。

**修复**（2026-12-14，`api/internal/task/assistant_agent_tasks.py`）：失败路径上若 `message_id` 为空则按会话补建一条 message（`_ensure_message_for_failed_run`），再走统一终态写入；不另造话术、失败安全。

### P1

| # | 缺陷 | 场景 |
|---|---|---|
| 1 | 未按期望给出设备离线说明与重试指引（P0 同源） | `dev-04-offline-graceful` / `dev-04b-offline-retest` |
| 2 | 用户已全权委托却止步反问，缺口镜头一个未生成 | `vid-06-no-overgenerate` |
| 3 | 检索成功却未输出应用列表，回答为兜底报错 | `app-01-my-apps`（D 批） |
| 4 | 用户两个诉求（列应用 + 挑文案应用）均未满足 | 同上 |

### 共性 P2（三批反复出现）

- **耗时超标**：122–451 秒 vs 180 秒基准（对话主链路，非长任务）
- **口径未说明**：执行位置（沙箱/本机）、搜索按次单价
- **口径矛盾**：8 镜脚本却说「补 6 个镜头」
- **内部独白残留**、**两版草稿拼接**

## 5. P0 修复状态：**代码已改，实测未通过（如实记录）**

| 尝试 | 改动 | 复测结果 |
|---|---|---|
| v1 | `_execute_chat_run` 的 except 里，`message_id` 为空时按会话补建 message（`_ensure_message_for_failed_run`） | 仍 `failed`、`messages=0` |
| v2 | 补建条件里用 `req.conversation_id.data` 兜底（局部变量在第一帧前为空） | 仍 `failed`、`messages=0` |
| v3 | 再从 `run_service.get(run_id).conversation_id` 兜底 | 仍 `failed`、`messages=0` |

**已确认的事实**：
- 异常确实进入 `_execute_chat_run` 的 except（`assistant_agent_tasks.py:647` 有 `[ERROR] 对话 run 执行失败` 日志）
- 补建函数**没有被调用**（全日志无「失败补建 message」）→ 条件 `if not message_id and effective_conversation_id` 仍不成立
- run 状态里 `message_id=""`、`error` 可读（「指定的设备不存在或已解绑…」）

**尚缺一步（下一步定位方向）**：
1. 在 except 内打印 `conversation_id` / `req.conversation_id.data` / `run_service.get(run_id)` 三个来源的实际值，
   确认失败时刻会话 id 到底在哪一层（很可能 `_create_chat_run` 在 `new_conversation` 路径下并未把
   conversation_id 回写 run 状态，只在成功路径写）；
2. 若三处都没有，则兜底方案改为：**异常时按（account + query）先建会话再建 message**，
   或**把设备校验挪到 message 落库之后**（更根本：message 是会话可见载体，任何 run 都应在执行前落库）。

### ✅ 最终关闭（第 4 版，已验证）

**决定性一环**：补建函数内部**又用 `req.conversation_id` 取会话**（`new_conversation` 场景后端新建，req 里为空）
→ 直接 `return ""` 且**不打任何日志**，前三版修复都因此**静默跳过**。

修法：补建函数接收调用方算好的权威会话 id（`conversation_id` → `req` → run 状态三级兜底），
失败路径按会话补建 message 后复用统一终态写入。

验证（run `449264b6-0575-4af6-ae9c-8f888ade97e9`，`dev-04b` 复测）：

- `messages=1`（此前恒为 0）
- answer：「任务执行中断：指定的设备不存在或已解绑，请在设备列表中选择其他设备后重试 / 这条消息没有产出结果，你可以直接重发…」
- run 状态仍为 `failed`（执行确实失败，符合语义；前端有 message 可渲染，**不再是空白**）

**P0 关闭**。

## 7. 本轮修复与验证状态（2026-12-14 下午）

| # | 修复 | 提交 | 验证 |
|---|---|---|---|
| 1 | **P0 设备不可用 → 界面空白**：失败路径补建 message（四级兜底：局部 → req → run 状态 → 补建函数传参） | `54e48d77` | ✅ run `449264b6`：`messages=1`，回答含「指定的设备不存在或已解绑…」 |
| 2 | **视频「全权委托仍反问」**：导演规范第 1 步把「是否已被授权」提到最前（「直接做/你看着办/不用问」即视为已授权，写完脚本不停、一路做到底） | `3e557afc` | ⏳ 复测中（`vid06-manual-v2`） |
| 3 | 缺口汇总须与镜头表一致（修「8 镜脚本却说补 6 个」） | `3e557afc` | 随 #2 一起观察 |
| 4 | 执行位置说明（本机/云端沙箱/云端浏览器）+ 云端遇本机能力第一句说清 | `3e557afc` | 待下批复测覆盖 |
| 5 | 搜索单价进返回体（`billing.unit_price` + `billing_unit`），价格源=资源池行 | `3e557afc` | 待下批复测覆盖 |
| 6 | **检索类工具最多两轮、有结果就答**（`app-01` 空回答根因：31 条思考反复念同一段后无输出） | `a38ee006` | 待下批复测覆盖 |

**仍未修**（需单独立项）：
- 对话主链路耗时 122–451s（跨四批稳定复现，涉及 LLM 轮次/记忆召回/工具串行）
- 文件中心列表 `poll_timeout`（`fc-01-list-files`，工具侧耗时待测）
- 内部独白残留 / 两版草稿拼接（流式重试路径待查）

## 6. 结论与下一步

- **质量基线**：四批均分 8.25 / 8.17 / 8.62 / 7.38；D 批（新能力面）最低，说明**新接入面（应用列表/设备边界/知识库建库）问题更集中**。
- **必修**：P0（设备不可用空白）——修复未通过，需按 §5 的下一步继续。
- **高优**：P1 视频「全权委托仍反问」——与「禁止过度生成」冲突在同一策略层，应收敛到「用户显式授权 = 可生成缺口」的判定。
- **共性优化**：对话主链路耗时（122–451s，基准 180s）+ 口径说明（执行位置/搜索单价/镜头数）。
- **评审校准**：本轮缺陷多为「过程说明缺失」类，属真实体验问题而非误判；`app-01` 的「兜底报错」需核对是工具不可达还是模型未调用。
