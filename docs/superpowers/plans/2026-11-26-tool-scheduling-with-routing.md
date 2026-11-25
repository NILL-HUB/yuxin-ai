# 工具批内调度：结合 Conductor 路由与工具池的 ZCode 式优化（P1 设计）

> 状态：**设计待评审（2026-11-26）**，尚未改代码。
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

## 九、待确认（评审点）

1. 治理表新增 3 列（`read_only/concurrent_safe/side_effect_scope`）是否接受；
2. `scope_key` 的解析字段以哪套参数为准（文档/知识库/设备各自命名不同）——
   建议以本设计的“家族映射”为唯一入口，后续新工具只补映射；
3. 审批整批串行是否满足预期（建议保留，避免并行轮绕过确认）。
