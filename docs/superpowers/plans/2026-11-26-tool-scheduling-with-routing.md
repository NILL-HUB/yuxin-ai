# 工具批内调度：结合 Conductor 路由与工具池的 ZCode 式优化（P1 设计）

> 状态：**P1–P3 已落地（2026-11-26）**——调度判定、批内分轮、跨 Agent 资源锁与诊断指标已接入；
> 路由层/工具池层零改动。落地边界见文末。
> 关联：`2026-11-25-tool-execution-runtime-and-run-finalization.md` 第十节偏差 2；
> `docs/prd/modules/03-orchestration-infra.md`（Conductor/ExecutionCoordinator）、
> `docs/prd/modules/01-agent-tool-pool.md` §10.7.2（ToolRuntime）。

## 一、为什么不直接照搬 ZCode 的调度器

ZCode 是“单进程、单 Agent、工具即全部能力”的结构：工具调度器直接决定并发，
`readOnly/destructive/concurrentSafe` 就是权限与执行的总闸门，串行化不会损失能力。

我们的结构不同，必须先分清三层：

| 层 | 归属 | 决策内容 |
|---|---|---|
| 路由层 | `OrchestratorService → ConductorService` | `direct_answer / single_agent / multi_agent`、子任务波次、每任务 `tool_subset` |
| 工具池层 | `OrchestratorService.build_tool_subset` + Agent 池注册表 | 本次任务**有哪些工具可用**（能力/池/知识库/设备约束） |
| 批内执行层 | `FunctionCallAgent._tools_node` | 模型同一轮返回的多个 `tool_calls` **怎么执行** |

工具池决定“能力边界”，批内执行决定“同批多个调用的并发”。如果把
`concurrentSafe=false` 当成全局硬限制（例如按池串行、按 provider 串行），
会把“同批多个独立写操作”也串起来，直接削弱工具池的并行价值——这正是不能照搬的点。

## 二、当前实现与缺口（实测）

- 批内并行是**全有或全无**：`_is_parallel_safe_tool_call` 要求整批全部命中
  只读白名单（`web_search / search_knowledge_base / recall_dataset` 或 metadata
  `parallel_safe=true`），否则整批走串行主循环。
- `metadata.parallel_safe` 读取存在，但**没有任何工具声明它**（grep 仅命中读取处），
  所以实际只有 3 个硬编码名称能并行。
- 结果是：一个“检索 + 两个不同文档编辑”的批次被整批串行；而三个不同文档的编辑
  本可安全并行。工具池提供了能力，执行层却按最保守假设退化为串行。
- 已有 `max_concurrency`（工具级进程内闸门）只限制上限，不解决“哪些调用可同时跑”。

## 三、设计目标

1. **不设“不可并发的工具=全局串行”硬墙**；只对**同一副作用资源**的写操作串行。
2. 路由层与工具池层**零改动**：调度只消费 `tool_subset` 已选出的工具，不反向影响选池。
3. 审批、状态变更、Agent 上下文类工具保持串行/原位执行，不因调度破坏审批语义。
4. 调度决策可解释、可测试、可观测（进度卡/指标能看出为什么串行）。

## 四、调度契约（单一权威）

新增 `internal/core/agent/tool_scheduling.py`（纯函数 + 中央分类器），对每次调用产出：

```python
@dataclass(frozen=True)
class ScheduleHint:
    read_only: bool          # 不改变外部状态
    concurrent_safe: bool    # 工具自身实现可被并发调用（线程安全）
    scope: str               # 副作用资源域：none/account/device/browser/file/kb/entry/service
    scope_key: str           # 具体资源键（路径/设备 id/entry_id/…）；未知时为空
    reason: str              # 判定依据，写进进度/指标，便于审计
```

判定优先级（禁止在各处再写一套）：

1. 工具自带声明（MCP `readOnlyHint`/`destructiveHint`、工具 `metadata` 的
   `read_only/concurrent_safe/side_effect_scope`）；
2. admin 工具治理覆盖（`tool_governance_policy` 增 `read_only`/`concurrent_safe`/
   `side_effect_scope` 三列，NULL=沿用分类器）；
3. 中央分类器按**工具家族**（不是工具清单硬编码）判定，并解析参数得到 `scope_key`：
   - 文件/文档：`path`、`entry_id`、`document_id` → `file:<path>` / `entry:<id>`；
   - 知识库：`knowledge_base_id` → `kb:<id>`；
   - 设备/终端/浏览器/桌面：`device_id` 或会话执行目标 → `device:<id>` / `browser:<id>`；
   - 账号/记忆/日程/目标：`account:<id>`；
   - 外部网络只读/写：`service:<provider>`；无资源参数的写操作 → `tool:<name>`。
4. 无法判定：`read_only=false, concurrent_safe=true, scope=tool:<name>` ——
   只与**自身**串行，不阻塞其它工具（保守但不做全局墙）。

## 五、批内调度算法（FunctionCallAgent）

把“全有或全无”替换为**冲突感知的分轮执行**，保持消息/进度按原顺序回填：

1. 先分类整批：若存在 `requires_confirmation`/危险工具/状态变更工具（todo、skill、
   subagent 控制、approval、clarify），**直接走现有串行主循环**（审批语义优先）。
2. 其余调用按原顺序装箱：维护本轮“占用中的 scope_key 集合”，可放入当前轮的调用需满足：
   - `read_only` 与任何调用都不冲突；
   - 写操作仅与**相同 `scope_key`** 的写操作冲突；
   - `scope=none` 的写操作不参与资源冲突（由工具自身 `max_concurrency` 兜底）。
3. 每轮用 `ThreadPoolExecutor(min(4, n))` 并发执行；某轮的调用若因 scope 冲突被跳过，
   进入下一轮。轮间仍按调用原顺序回填 ToolMessage/进度。
4. 未声明 `concurrent_safe=false` 的工具默认允许进入并行轮；显式 `false` 只与自身串行。
5. 跨 Agent：`multi_agent` 波次内多个 Agent 可能同时写同一资源。同一 API 进程内用
   进程级 `ResourceLockRegistry`（按 `scope_key`）串行；跨 Celery 进程不做分布式锁
   （不同进程对应不同用户任务，资源天然隔离；共享设备已有设备端串行队列）。

## 六、与路由/工具池的关系（必须保持的边界）

- **路由层不改**：Conductor 仍决定执行模式与子任务波次；调度器不参与选模/选池。
- **工具池不改**：`ToolSelectorService`/`build_tool_subset` 仍按能力选工具；
  调度器只对已选出的调用排序，不会因为“不可并发”把工具从池里剔除或降权。
- **池级并行**：不按 provider/pool 串行；只在 `scope_key` 相同且为写操作时串行。
- **审批优先**：需要确认的调用仍走挂起/恢复链路，绝不在并行轮里“先斩后奏”。

## 七、分阶段实施

**P1 纯函数（无行为变化）**
- `tool_scheduling.py` + `ScheduleHint` + 中央分类器 + 单测矩阵（MCP 注解、治理覆盖、
  未知工具、scope 解析）。
- 不接入执行层，先冻结判定口径。

**P2 批内调度接入**
- `FunctionCallAgent._tools_node` 用调度器替换全有或全无快路径；
- 审批/状态变更调用保持串行；并行轮保持原顺序回填；
- 单测：读+读并行、写不同 scope 并行、写同 scope 串行、读+写并行、审批整批串行、
  未知工具只与自身串行。

**P3 跨 Agent 资源锁 + 可观测**
- `ResourceLockRegistry`（进程内）接入 multi-agent 波次；
- 进度载荷加 `schedule_lane/serial_reason`；`tool_metrics` 增加
  `parallel_batches / serialized_by_scope` 计数；
- 管理端运行时诊断显示调度分布。

**P4 验收**
- 压测：3 个不同文件写并行（墙钟显著低于串行）、同文件写严格串行、
  检索与写混合不互相阻塞；
- 回归：审批挂起、子代理、todo/skill 状态工具行为不变；
- 指标：无死锁（锁按 scope 排序获取）、无重复执行、无进度乱序。

## 八、明确不做

- 不做“所有写工具全局串行”；
- 不按 provider/工具池做并发隔离；
- 不引入 Redis 分布式资源锁（共享设备由设备端队列保证）；
- 不改变审批、计费、工具选择与 Conductor 计划结构。

## 九、最终评审结论（2026-11-26，调研后确定）

调研范围：`FunctionCallAgent._tools_node` 串行主循环（审批/挂起/状态回写）、
`tool_policy.requires_confirmation` 分档、MCP/技能工具 metadata、`ExecutionCoordinatorService`
多 Agent 波次、内置 119 个工具清单。

结论：

1. **不新增治理表字段**（原待确认 1 取消）。调度判定以「工具自身 metadata + MCP
   annotations + 中央分类器」为唯一入口；避免再开一套 admin 配置面与迁移。若日后出现
   分类错误，只改分类器并补测试（集中一处），不散落到工具。
2. **审批/状态类整批回退串行**（原待确认 3 保留）：只要批内任一调用
   `requires_confirmation` / dangerous / 属于状态工具（todo、子代理、审批、澄清、技能加载、
   `os_file_task`/`os_snapshot`/`os_workspace_scope`、终端/后台任务、浏览器/电脑控制、
   视频/图像生成等），整批走现有串行主循环，不并行。
3. **调度只覆盖“可安全并行”的子集**：检索/读取、文档编辑（不同 entry）、知识库上传
   （不同 kb）、账号/日程/平台草稿（按资源键）、MCP/API 工具（读按注解；写按服务/未知域）。
   终端、浏览器、GUI、视频/图像生成、技能、子代理继续串行，保证既有行为不退化。
4. **跨 Agent 资源锁放在 Agent 调用层**（`_invoke_tool_with_retry`）：按 `scope_key` 获取
   进程级锁，取消令牌可打断等待；`workflow/admin` 直接调用 ToolRuntime 不在本层加锁
   （已知边界，写入文档）。
5. **工具池/Conductor 零改动**：调度器只消费已选出的工具，不参与选池、选模、波次规划；
   不按 provider/pool 串行，避免“工具池作用被削弱”。
6. **失败不阻断**：同批某工具失败只影响自身结果，后续轮次继续；取消则不再启动新轮次。


## 十、落地记录（2026-11-26）

| 产物 | 位置 | 说明 |
|---|---|---|
| 调度判定 | `api/internal/core/agent/tool_scheduling.py` | `ScheduleHint` / `resolve_schedule_hint` / `build_rounds` / `batch_fallback_reason`；MCP annotations + 工具 metadata + 家族映射 |
| 批内分轮 | `FunctionCallAgent._plan_scheduled_rounds` / `_run_scheduled_tools` | 读读并行、写不同 scope 并行、同 scope 写串行；轮次内保持 ToolMessage/进度原顺序 |
| 跨 Agent 锁 | `api/internal/core/agent/resource_locks.py` | `resource_scope(scope_key, cancel_token=...)`；refcount 自动回收；等待可被取消打断 |
| 锁接入点 | `FunctionCallAgent._invoke_tool_with_retry` | 写操作按 `scope_key` 加锁（读操作不加）；`workflow/admin` 直调 ToolRuntime 不在本层加锁（已知边界） |
| 调度指标 | `api/internal/core/agent/tool_metrics.py` | 并行批/轮数/同资源冲突/串行回退；诊断接口附带 `active_scope_keys` |
| 管理端 | `/admin/tool-governance` 运行时诊断卡片 | 显示并行批/串行回退/冲突统计 |
| 测试 | `test_tool_scheduling.py` / `test_resource_locks.py` / `test_function_call_and_react_agent.py` | 判定矩阵、跨 entry 并行、同 entry 串行、读+写并行、审批/状态回退、硬停止 |

落地边界：

1. **未知写工具仍然串行**（`serial_reason=unknown_write`）：无法判断副作用边界时不调度；
2. **媒体/终端/浏览器/GUI/技能/子代理不做批内并行**（保持既有行为）；媒体生成**不加跨 Agent 锁**，
   避免误伤「多 Agent 并行出多个视频」；
3. `wait_subagent` 等纯状态工具不加资源锁，避免父子互锁；
4. 硬停止（`hard_stop`）在调度路径同样生效：同轮已启动的无法回滚，后续轮次不再执行，并发布终止答案；
5. 资源锁是**进程内**的；不同 Celery 进程之间不做分布式锁（不同进程对应不同用户任务，共享设备由设备端队列保证）。
