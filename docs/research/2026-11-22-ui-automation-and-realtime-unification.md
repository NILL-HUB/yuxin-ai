# 状态轮询统一 + UI 自动化验收报告（2026-11-22）

> 非权威区：本文是本轮改造的实测快照，结论以当前代码为准。

## 1. 背景与目标

用户反馈三类体验问题并要求「统一修掉，不要单点打补丁」：

1. 组件状态栏拖动后回弹、右键无菜单、复制无效（前一轮已修）；
2. 发送任务后状态栏有任务，但点卡片回不到会话、会话列表也找不到；
3. 全站多处空转轮询（任务胶囊 5s、任务坞 2s、移动端 run 2s、队列 4s、审批 15/30s…），
   问「能否改成状态监测刷新」。

本轮目标：**把状态类轮询统一收敛为「事件推送 + 低频兜底」**，并用真实 UI 操作（非 API 直调）
验证小钰的对话、记忆、组件、移动端、管理端、主动式与视频创作能力。

## 2. 统一改造（两批，均已提交）

### 2.1 第一批：实时信号通道 + 自适应轮询基座（`5a177cf7`）

| 层 | 单一入口 | 说明 |
|---|---|---|
| 服务端发布 | `realtime_signal_service.publish_realtime_signal(account_id, signal, payload)` | 单事件 `realtime_signal` + 账号房间 `realtime:<id>`；Redis pub/sub，Celery/API 跨进程可用 |
| 服务端订阅 | `websocket_handlers.handle_subscribe_realtime` | 与既有通知同鉴权、同房间语义 |
| 运行态信号 | `ChatRunService.create / mark_running / update_progress(conversation_linked) / finish / force_finish / request_cancel` | 逐帧进度不推，只推状态变化 |
| 队列信号 | `ChatQueueService.enqueue / pop_next / push_front / claim_next` | `chat_queue` |
| 前端轮询基座 | `use-adaptive-polling.ts` | 隐藏暂停、无变化退避、`wake()` 即时刷新、inFlight 期间 `pendingWake` 补拉 |
| 前端连接 | `realtime-signal.ts`（App.vue 唯一连接点） | 每窗口一条连接，组件只订阅 |

迁移状态类轮询：WidgetShell、TaskDock、MobileChat、HomeView、web-apps、MyAppChatPanel、
approvals、移动端角标、use-chat-queue、ChatProgressCards、两个通知轮询兜底。
删除零调用方 `pollPendingConfirmations`。

实测（75s 窗口，注入桌面 bridge 的 `/widget`）：空转 `running-tasks` **15 次 → 1 次**；
`created/started/conversation_linked/finished` 信号 0.1–0.3s 到达并触发刷新。

### 2.2 第二批：会话级通知并入同一通道（`cd6cdb5b`）

文档索引/渲染、Agent 构建完成、成品就绪、小钰主动动态原各建一条连接，现全部走
`realtime_signal`（signal 名沿用旧事件名）。前端 4 个 hook 接口不变；删除 4 组独立订阅
handler、`ws_manager.emit_notification_to_user`、`proactive_feed_room`、无消费者的
`schedule_task_result` 站内推送。**每窗口 Socket.IO 连接 6 → 2**（统一信号 + 实时语音）。

## 3. UI 自动化测试（真实点击，无 API 直调）

| # | 场景 | 结果 |
|---|---|---|
| 1 | 桌面登录 → 首页发「今日科技新闻三句话总结」 | 通过：24s 出答案；发送后 5s 内侧边栏出现新会话 |
| 2 | 桌面「新建会话」→ 发长任务（1200 字周报） | **修复后通过**：URL 保持 conversation_id、任务坞「主任务 运行中」出现、回答落库 |
| 3 | 组件窗口：展开 → 发任务 → 收起 → hover 状态栏 → 点任务行 | **修复后通过**：组件展开并显示「请写一份1000字的季度复盘报告…」+ 正在回答 |
| 4 | 移动端：引导 4 步 → 打字 → 发送 → 选「云端」→ 会话 | 通过：`/m/session/<id>`，27s 回答「记好了：11 月 24 日…提醒你交周报」，并引用文件中心模板 |
| 5 | 管理端：登录 → 用户管理 / 模型池 / 计费中心 / 公共 AI / 记忆图谱 / 移动管理端 | 通过：用户 8 行、模型池 44 行、记忆图谱空态合理 |
| 6 | 主动式：审批中心角标 → 小钰动态 tab | 通过：动态列表有真实内容（AI 算力新闻点评） |
| 7 | 核心能力：视频精剪（知识库抄经素材 → 30 秒竖屏 + 字幕 + BGM） | **部分通过**：见 §5 |

## 4. 本轮修复的真实缺陷

### 4.1 新建会话后发送被清空（P0，`f0b63058`）

浏览器实测：点「新建会话」→ 立刻发消息，异步清理（停旧轮/删空会话）晚于发送，
把刚发出的轮次当作新建请求清掉 → 界面退回欢迎态、任务卡永远「正在思考」。

修复：处理新建请求时**先只摘 new_conversation 标记、保留 conversation_id**；
本页已有流式轮次直接跳过清空；清理流程用 `userSubmitSequence` 守卫（停旧轮前、删会话前各校验一次）。

### 4.2 运行中会话点进去空白（P0，`f0b63058`）

从任务卡/会话列表点进运行中的会话看到「说一句话开始」：`GET /conversations/<id>/messages`
（同步 + async 两套）与最近会话、设备计数都过滤了 `answer != ""`；而消息在任务开始时就已落库
（answer 待补）→ 空列表。

修复：上述四处统一去掉 `answer` 非空过滤（对齐 `/assistant-agent/messages` 既有口径）。
实测 `loadHistory history=1`，用户消息立即可见。

### 4.3 提示词：草稿完成却要求用户确认才渲染（P1，本轮）

视频任务实测：小钰完成素材筛选与 7 段草稿后，以「需要你确认后我再渲染」结束——用户已明确
「完成后把文件发给我」。已在 `system_prompts.yaml` 的交付纪律中补充：
**「草稿已建好」不等于「等你确认」**，用户已说清交付要求时直接渲染到成片并交付；
只有「用户明确要先看方案」或缺关键项时才停。二次验证：小钰不再停确认，直接进入渲染链。

### 4.4 通知工厂门控噪音（P3）

未登录/admin 上下文下订阅通知会刷 `console.warn`；已改为静默（正常门控不打扰控制台）。

## 5. 已知问题与边界（未在本轮修复）

| 项 | 现象 | 结论/建议 |
|---|---|---|
| 视频出片未完成 | 第二次视频任务直接进入渲染链（提示词生效），但本机设备命令卡住，run 心跳停止约 21 分钟，最终人工 `force-stop`；未产出成片 | 设备命令链路缺「单轮整体超时」；看门狗 30 分钟才收口。建议给设备 exec 增加单轮预算并在 stall 时可见提示 |
| 视频素材分析耗时 | 9 段素材分析每段 25–50s，首轮任务 12 分钟仍在执行 | 素材多时串行成本高；可考虑抽帧数自适应/并批 |
| Redis RDB 持久化 | 本机 Redis（Windows Docker 卷）周期性 `MISCONF`（BGSAVE 失败）→ 写命令全拒 → Celery 派发滞留、登录态丢失、任务永远 queued | 运行期已 `CONFIG SET save ""` + `stop-writes-on-bgsave-error no` 止血；生产需保证磁盘可写（AOF 或独立卷），并在 compose 固化 |
| Celery 消费僵死 | Redis 重启后 worker 连接未恢复消费（`inspect total={}`），任务停在 queued | 重启 Celery 恢复；建议部署脚本在 Redis 重启后同步重启 worker |
| Docker 引擎无响应 | 多次 `docker ps`/`exec` 超时 | 本机环境问题；`docker desktop restart` 恢复（10 容器自动拉起） |
| 登录态随 Redis 重启丢失 | session 存 Redis，重启/快照回退即全员踢出 | 开发环境可接受；生产若要求会话跨重启需落 DB |

## 6. 验证方法

- 前端：`npx vite build`、`npx vue-tsc --build --force`（仅剩既有 3 个基线错误）、
  `use-notification-websocket.spec.ts` / `ChatProgressCards.spec.ts` / `home-new-conversation.spec.ts` 全绿；
- 后端：`test_chat_run_service` / `test_chat_queue_service` / `test_chat_queue_routes` 27 passed、
  `test/internal/extension|handler` 44 passed、通知相关 4 个测试文件断言已对齐统一信号；
- 端到端：宿主机 Playwright 真实点击（登录表单 → 首页 composer → 组件 bridge → 移动端引导 →
  管理端登录），另用 Socket.IO 客户端核对信号帧内容。
