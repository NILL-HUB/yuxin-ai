# 2026-11-23 夜间修复：剪辑循环、多端同步、停止联动、进度可读性

> 触发：用户实测「组件模式跑一次完整视频剪辑，2 小时没出片、知识库塞了 12 条近似成片；
> 多端不同步；终止后子代理仍在跑；任务卡与子代理混淆；组件无计费；汇报刷屏」。
> 方式：Playwright 连桌面客户端 CDP（`--remote-debugging-port=9222`）做真实 GUI 点击，
> 不看接口 200。所有结论附运行时证据。

## 1. 剪辑流程失控（2 小时 / 9 次出片）—— 方案级缺陷

**证据**（会话 `5aa4cd6d` 的工具调用统计）：

| 工具 | 次数 |
| --- | --- |
| `list_knowledge_base_documents` | **30** |
| `video_finish`（出成片） | **9** |
| `video_analyze` | 9 |
| `video_concat` | 7 |
| `video_trim` | 4 |

调用序列呈 `查素材 → 分析 → 出片 → 再查素材 → 再分析 → 再出片` 的循环。根因不是模型能力，
而是**工具语义没有约束剪辑流程**：`video_finish` 被当成「试剪」手段，每轮都重新剪一条、
导出一条新成片，而不是在一条草稿上反复调整。

**修复（三层）**：

1. **出片守卫**（`video_finish.py`）：同一会话第 2 次及以后调用默认拦截，返回
   `blocked_by=finish_guard` + 引导「改草稿」；确需另一条不同成片时传 `force=true`。
2. **提示词纪律 4b 重写**（`assistant_agent_service.py`）：强制
   「素材只查一次 → `video_create_draft` 建草稿 → `video_edit_draft` 反复改 → 用户确认 →
   才 `video_finish`/`video_render_draft` 出片」；同一条目标视频只出一次成片。
3. **工具描述**（`video_finish.yaml` 与 description）补「剪辑流程纪律」段。

**GUI 实测验证**：组件发起「剪一条 15 秒竖屏短视频，先出草稿给我看，不要直接导出成片」→
2 分 46 秒完成，结尾是「调快一点，或者把字幕文案换成你想要的方向？确认完告诉我一声，
我再渲染出片」——**走的是草稿 → 等确认 → 再渲染**，未再反复出片。

## 2. 多端不同步（组件会话在完整面板只有用户消息 + 空白回复）

分三层，逐层证据：

| 层 | 症状 | 根因 | 修复 |
| --- | --- | --- | --- |
| 落库 | 主会话一轮 34 帧（含 2 组工具进度），落库只剩 `memory`+`reasoning` 两条；刷新/换端后步骤整段消失 | 落库列表只来自 executor 内部 emitter，SSE 帧里的进度事件没进落库集合 | `_stream_single_agent` 循环里从 SSE 帧收集思考事件，finally 与 emitter 收集按 id 去重合并后落库 |
| 组件实时 | 组件收到 36 个 SSE 事件、`agent_thoughts` 有 4 条 `agent_progress`（含 `stage=tool`），但页面无任何进度卡 | 待定：主面板同一 `AiMessage`+`ChatProgressCards` 正常，组件内该链路不产出 DOM | 组件视图**直接渲染** `ChatProgressCards`（按 event 过滤），绕开异常链路；另保留 `ensureProgressThought` 兜底写入 |
| 子会话 | 子代理跑在独立子会话，主会话看不到其工作 | 子会话的进度只写自己的 run | 子会话 run 启动时解析父 run，把 `agent_progress` 帧深拷贝后写入父 run 事件流（带 `agent_id`/`agent_name`）；前端无 dispatch roster 时按 `agent_id` 动态建子代理卡 |

**GUI 验证**：组件发消息 → 完整面板打开同一会话 → `progressCards=1`、`toolCards=1`，
工具卡文本为「查看知识库素材 ×2」；组件内进度卡同样出现（`cards=1, progress=1`）。

## 3. 终止不联动（主会话停、子代理/工具继续跑）

| 症状 | 根因 | 修复 |
| --- | --- | --- |
| **组件「停止生成」点了没反应，run 仍 running、`cancel_requested=False`** | 组件走旧 message 级停止接口，只设停止标记；run 任务按 **run 级** `cancel_requested` 收口，两者不通 | ① `stop_chat` 里按 message_id 找活跃 run 并 `request_cancel`（新增 `get_active_run_for_message`）；② 组件 stop() 改为**run 级优先**（探测会话活跃 run → `/runs/<id>/stop`），message 级兜底。GUI 复测：停止后任务坞显示「当前没有任务」 |
| 主会话已停，子代理仍在跑 | 子会话有独立 conversation 与 run，`stop_chat` 只停主 run | `stop_chat` 级联处理父消息下所有非终态 `task_session`：子会话活跃 run `request_cancel`+`force_finish`、注册表 `request_task_cancel`、投影标 `cancelled` |
| 终止后视频分析仍在跑 | 长工具不响应取消令牌 | `video_analyze` / `video_finish` 增加 `cancel_token` 属性与检出点（入口检查、抽帧后跳过 VLM、渲染前检查） |
| 停止后任务卡仍显示「等待中」 | 停止路径只停执行、不发收口快照 | 新增 `build_plan_stopped_snapshot` / `cancel_todo_items`：未完成条目→`cancelled`（不再误标 completed）；在 `_llm_node` 两处、`_tools_node` 一处取消出口发布 |
| 卡片状态机无「已取消」 | `normalize_plan_steps` 直接丢弃 cancelled 项 | cancelled 改为独立可见状态（后端映射 + 前端 `ChatTodoCard` 圆点/文案 + 中英文案） |

## 4. 汇报可读性（刷屏）与组件计费

- **同类步骤归并**：`mergeConsecutiveSteps` 只合并**紧邻**同工具步骤，以最后一条状态/摘要为准
  并记录次数；卡片标题显示「查看知识库素材 ×30」。不跨工具合并，保留执行顺序。
- **组件计费**：`use-widget-chat` 加载历史后回填 `/conversations/<id>/credits`，本轮结束刷新；
  组件内实测显示「本次消耗 N 算力值」。

## 5. 任务坞改 ZCode 双胶囊 + 移除挂起/终止

- 新增 `TaskDockChips`：输入框上方「任务 N / 终端 N」两个胶囊，运行中呼吸点、
  等待/停滞换色、终态回看（显示 `运行中/总数`，终态不闪烁）；点击展开面板，
  面板优先向上弹出（避免盖住输入区）。
- TaskDock 从标题栏移到输入框上方；按用户要求**移除挂起/终止按钮**（与执行脱钩、
  增加理解成本），保留只读状态、查看子会话、继续任务。

## 6. 已知问题（诚实清单）

| 项 | 状态 | 说明 |
| --- | --- | --- |
| 组件 `AiMessage` 内部进度卡不渲染（根因） | **已绕开，未定位** | 组件内直渲 `ChatProgressCards` 已解决用户可见性；底层为什么主面板正常、组件不正常仍未查明（数据、事件名、props 均已排除） |
| 胶囊在有任务时的显示 | **已验证** | 组件长任务期间 chips 显示「任务 1」；主面板同款（输入框上方） |
| 停止后前端「忙碌」角标残留 | 未修 | 后端 run 已取消（任务坞不再列出），但组件头部状态指示在 9s 内仍显示忙碌；需接入 running-tasks 失活后即时复位 |
| 历史僵尸 run（测试遗留） | 未处理 | 本轮测试产生的 running run 超过 30 分钟会被 `cleanup_stale_chat_runs` 收口 |
| 34 个后端单测失败 | **既有环境问题** | 抽查为缺可选依赖（`ModuleNotFoundError: py_vapid`）等，与本次改动无关 |
| 子任务结果未汇总进主回答 | 未改 | 主回答仍可能很短（如 15 字），工作过程靠步骤卡与子代理卡呈现；是否需要把子任务摘要并入主回答待定 |

## 7. 交付物

- 版本：桌面客户端 **0.1.46**（含本轮全部前端修复；`resources/ui-dist` 与 docker `llmops-ui` 同步）
- 后端：`llmops-api` / `llmops-celery` 已重启加载新代码
- 验证方式：Playwright `connectOverCDP('http://127.0.0.1:9222')` 真实点击组件窗口与主面板
