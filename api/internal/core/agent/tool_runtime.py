"""工具执行 Runtime（单一入口，对齐 ZCode ToolExecutor 的执行语义）。

背景
----
历史实现里 ``tool.invoke(...)`` 散落在多个 agent/executor 入口，超时、取消、重试
各写一套；一个同步工具阻塞（DNS/慢速响应/子进程）就能把整批工具和 run 永久卡住。

本模块提供最小但唯一的执行层：

- 每个工具解析一份 ``ToolPolicy``（超时/执行模式/取消语义），默认覆盖全部工具；
- ``inline``：保持原线程执行（DB/上下文/元工具），只在前后检查取消；
- ``worker``：独立 daemon 线程 + 复制 contextvars + app session scope；超过 deadline
  立即向调用方返回 ``ToolTimeoutError``，慢线程后台收尾并标记为 unknown；
- ``CancelBus``：用户停止时立即唤醒运行中的工具（工具可读 contextvar 事件），
  不再等“下一次工具调用之间”才检查。

精度说明：Python 线程无法安全强杀；worker 超时后调用方立刻返回，但底层线程可能继续
到下一次 I/O 检查。因此超时结果一律标记 ``uncertain``，禁止上层把它当成功或自动重试
写操作。真正的强杀留给已知子进程工具（进程组）与后续 ProcessAdapter 白名单。
"""
from __future__ import annotations

import contextvars
import logging
import threading
import time
from dataclasses import dataclass
from typing import Any, Literal

logger = logging.getLogger(__name__)

ExecutionMode = Literal["inline", "worker"]
TimeoutKind = Literal["timed", "none"]


class ToolTimeoutError(TimeoutError):
    """工具超过声明预算；结果未知（底层可能仍在跑）。"""

    def __init__(self, tool_name: str, timeout_ms: int, message: str = ""):
        self.tool_name = str(tool_name or "")
        self.timeout_ms = int(timeout_ms)
        self.uncertain = True
        super().__init__(
            message
            or (
                f"工具 {self.tool_name} 执行超过 {self.timeout_ms}ms，结果未知；"
                "不要假设失败后直接重试写操作。"
            )
        )


class ToolCancelledError(RuntimeError):
    """工具在开始前/执行中被取消。"""

    def __init__(self, tool_name: str, message: str = ""):
        self.tool_name = str(tool_name or "")
        self.uncertain = False
        super().__init__(message or f"工具 {self.tool_name} 已取消")


class ToolConcurrencyError(RuntimeError):
    """同一工具并发已达上限：本次未执行（非结果未知，可稍后重试）。"""

    def __init__(self, tool_name: str, limit: int):
        self.tool_name = str(tool_name or "")
        self.limit = int(limit)
        self.uncertain = False
        super().__init__(
            f"工具 {self.tool_name} 并发已达上限（{limit}），本次未执行；请稍后重试。"
        )


@dataclass(frozen=True)
class ToolPolicy:
    name: str
    timeout_kind: TimeoutKind = "timed"
    timeout_ms: int = 120_000
    execution_mode: ExecutionMode = "inline"
    cancellation_supported: bool = True
    cancel_message: str = "工具执行已取消"
    # 超时/取消后结果是否必须视为 unknown（写/外部副作用）
    uncertain_on_timeout: bool = True
    # 同一工具并发上限（None/0 = 不限制）；由 admin 工具治理配置
    max_concurrency: int | None = None


# 工具内部已有自己的预算/后台任务模型：不要套前台硬顶（否则误杀）
_NO_TIMEOUT_NAMES = frozenset(
    {
        "wait_subagent",
        "render_video",
        "bailian_video_generate",
        "create_talking_video",
        "video_render_draft",
        "video_finish",
        "video_style_learn",
        "video_deconstruct",
        "os_disk_cleanup",
        "os_disk_defrag",
        "os_app_mover",
        "os_file_task",
        # 按需提权（2026-12-03）：耗时由**用户点 UAC** 决定，不是代码决定。
        # 用户可能离开几分钟才点，套 120s 前台硬顶会把人逼成「点了也没用」。
        # 内部预算由工具自身 timeout=1900s 与 worker 的 _DEFAULT_ELEVATE_TIMEOUT 约束。
        "os_elevated",
        "host_background_job",
    }
)

# 元工具/状态工具必须留在当前线程（依赖 contextvars / agent 状态 / 子代理 host）
_INLINE_NAMES = frozenset(
    {
        "spawn_subagent",
        "send_to_subagent",
        "wait_subagent",
        "list_subagents",
        "request_more_tools",
        "request_clarification",
        "write_todos",
        "todo_write",
    }
)

# 工具类模块 → 网络/远程阻塞；执行放到 worker 线程，到点调用方先返回
_WORKER_MODULE_HINTS = (
    "providers.web_tools",
    "providers.github",
    "providers.gaode",
    "providers.newsapi",
    "providers.arxiv",
    "providers.wikipedia",
    "providers.x_search",
    "providers.tavily",
    "providers.serpapi",
    "providers.duckduckgo",
    "providers.google",
    "providers.openweathermap",
    "providers.exchangerate",
    "providers.ipinfo",
    "providers.urlshortener",
    "providers.baidu",
    "providers.vision_tools",
    # 通用生成工具（image_generate 同步出图，网络往返 10~60s）：走 worker 线程，
    # 到点由调用方先返回，不阻塞当前线程。video_generate 只做秒级派发，
    # 但因为共用同一模块前缀，一并走 worker 无副作用。
    "providers.generation",
    "providers.media_fetch_tools",
    "providers.audio_tools",
    "providers.qrcode",
    "providers.wolframalpha",
    "providers.code_execution_tool",
    "providers.browser_automation",
    "providers.computer_control",
    # 会员常驻工作区（P1，2026-12-10）：exec 最长 600s，同步等内网 HTTP；
    # 走 worker 线程池，不阻塞事件循环，也不会被 120s 前台硬顶误杀。
    "providers.host_workspace",
)

_INLINE_MODULE_HINTS = (
    "providers.subagent_tools",
    "providers.todo_tool",
    "providers.knowledge_base_tools",
    "providers.document_tools",
    "providers.account_tools",
    "providers.schedule_tool",
    "providers.goal_tool",
    "providers.ledger_tool",
    "providers.approval_tools",
    "providers.host_os",
    "providers.video_edit_tools",
)

_DEFAULT_WORKER_TIMEOUT_MS = 60_000
_DEFAULT_INLINE_TIMEOUT_MS = 120_000
_MAX_ACTIVE_WORKERS = 64
_worker_slots = threading.BoundedSemaphore(_MAX_ACTIVE_WORKERS)
_active_workers: dict[int, dict[str, Any]] = {}
_active_lock = threading.Lock()
# 每工具并发闸门（admin 执行契约 max_concurrency；进程内生效）
_tool_slots: dict[str, threading.BoundedSemaphore] = {}
_tool_slots_lock = threading.Lock()

# 当前工具调用可读取的取消事件（worker 线程内有效；工具可主动检查）
_tool_cancel_event: contextvars.ContextVar[CancelSignal | None] = contextvars.ContextVar(
    "tool_runtime_cancel_event", default=None
)
_tool_name_var: contextvars.ContextVar[str] = contextvars.ContextVar(
    "tool_runtime_tool_name", default=""
)


def current_tool_cancel_event() -> CancelSignal | None:
    return _tool_cancel_event.get()


def current_tool_name() -> str:
    return _tool_name_var.get()


def is_tool_cancelled() -> bool:
    event = current_tool_cancel_event()
    return bool(event is not None and event.is_set())


def register_tool_cancel_handler(handler: Any) -> None:
    """在执行中的工具里注册“停止时立即关闭句柄”的回调。"""
    signal = current_tool_cancel_event()
    if signal is not None:
        signal.add_abort_handler(handler)


def unregister_tool_cancel_handler(handler: Any) -> None:
    """注销停止回调（句柄已正常关闭时调用，避免误杀复用 pid/连接）。"""
    signal = current_tool_cancel_event()
    if signal is not None:
        signal.remove_abort_handler(handler)


# ---------------------------------------------------------------------------
# CancelBus：按 message_id 管理运行中的工具
# ---------------------------------------------------------------------------
class CancelSignal:
    """可注册 abort 回调的取消信号（兼容 threading.Event 的 is_set/wait/set）。

    工具可以在真正阻塞的句柄上注册回调（HTTP response.close / 子进程 kill），
    用户停止时由 CancelBus 直接执行，而不是等工具下一次检查点。
    """

    def __init__(self) -> None:
        self._event = threading.Event()
        self._handlers: list[Any] = []
        self._lock = threading.Lock()

    def is_set(self) -> bool:
        return self._event.is_set()

    def wait(self, timeout: float | None = None) -> bool:
        return self._event.wait(timeout)

    def add_abort_handler(self, handler: Any) -> None:
        if not callable(handler):
            return
        with self._lock:
            if not self._event.is_set():
                self._handlers.append(handler)
                return
        # 已取消：句柄注册晚了也必须立刻关闭，避免工具卡在阻塞读上
        try:
            handler()
        except Exception:  # noqa: BLE001 - 关闭句柄失败不阻断停止链路
            logger.debug("工具取消回调执行失败", exc_info=True)

    def remove_abort_handler(self, handler: Any) -> None:
        """注销回调：子进程/流正常结束后必须移除，避免停止时误杀已复用的句柄。"""
        with self._lock:
            try:
                self._handlers.remove(handler)
            except ValueError:
                pass

    def set(self) -> None:
        self._event.set()
        with self._lock:
            handlers = list(self._handlers)
            self._handlers.clear()
        for handler in handlers:
            try:
                handler()
            except Exception:  # noqa: BLE001 - 关闭句柄失败不阻断停止链路
                logger.debug("工具取消回调执行失败", exc_info=True)


_cancel_events: dict[str, set[CancelSignal]] = {}
_cancel_lock = threading.Lock()


def register_cancel_event(key: str, event: CancelSignal) -> None:
    key = str(key or "").strip()
    if not key:
        return
    with _cancel_lock:
        _cancel_events.setdefault(key, set()).add(event)


def unregister_cancel_event(key: str, event: CancelSignal) -> None:
    key = str(key or "").strip()
    if not key:
        return
    with _cancel_lock:
        events = _cancel_events.get(key)
        if events is None:
            return
        events.discard(event)
        if not events:
            _cancel_events.pop(key, None)


def abort_tools_for_message(key: str) -> int:
    """用户停止/强制收口：唤醒该消息名下所有运行中工具。返回触发数量。"""
    key = str(key or "").strip()
    if not key:
        return 0
    with _cancel_lock:
        events = list(_cancel_events.get(key) or ())
    for event in events:
        event.set()
    return len(events)


# ---------------------------------------------------------------------------
# 策略解析
# ---------------------------------------------------------------------------
def _tool_module(tool: Any) -> str:
    try:
        return str(tool.__class__.__module__ or "")
    except Exception:
        return ""


def policy_for(tool_name: str, module_path: str = "") -> ToolPolicy:
    """按名称/模块解析策略（脚本盘点与 runtime 共用同一权威）。"""
    name = str(tool_name or "")
    module = str(module_path or "")

    if name in _NO_TIMEOUT_NAMES:
        return ToolPolicy(
            name=name,
            timeout_kind="none",
            execution_mode="inline",
            uncertain_on_timeout=False,
        )

    if name in _INLINE_NAMES or any(hint in module for hint in _INLINE_MODULE_HINTS):
        return ToolPolicy(
            name=name,
            timeout_kind="timed",
            timeout_ms=_DEFAULT_INLINE_TIMEOUT_MS,
            execution_mode="inline",
        )

    if any(hint in module for hint in _WORKER_MODULE_HINTS):
        return ToolPolicy(
            name=name,
            timeout_kind="timed",
            timeout_ms=_DEFAULT_WORKER_TIMEOUT_MS,
            execution_mode="worker",
        )

    return ToolPolicy(
        name=name,
        timeout_kind="timed",
        timeout_ms=_DEFAULT_INLINE_TIMEOUT_MS,
        execution_mode="inline",
    )


def resolve_tool_policy(tool: Any, tool_name: str | None = None) -> ToolPolicy:
    """解析工具实例策略：admin 契约 > 显式 timeout_seconds > 名称/模块推断。"""
    name = str(tool_name or getattr(tool, "name", "") or "")
    module = _tool_module(tool)
    explicit_timeout = getattr(tool, "timeout_seconds", None)
    if isinstance(explicit_timeout, (int, float)) and explicit_timeout > 0:
        policy = ToolPolicy(
            name=name,
            timeout_kind="timed",
            timeout_ms=int(explicit_timeout * 1000),
            execution_mode=(
                "inline"
                if any(hint in module for hint in _INLINE_MODULE_HINTS)
                else "worker"
            ),
        )
    else:
        policy = policy_for(name, module)
    return _apply_policy_overrides(policy)


_MIN_OVERRIDE_TIMEOUT_MS = 100
_MAX_OVERRIDE_TIMEOUT_MS = 4 * 60 * 60 * 1000
_MAX_OVERRIDE_CONCURRENCY = 64


def _apply_policy_overrides(policy: ToolPolicy) -> ToolPolicy:
    """叠加 admin 工具治理里保存的执行契约（NULL 字段沿用默认策略）。"""
    from dataclasses import replace

    from internal.core.agent.tool_policy_overrides import get_tool_policy_overrides

    try:
        overrides = get_tool_policy_overrides(policy.name)
    except Exception:  # noqa: BLE001 - 契约读取失败绝不能阻断工具执行
        logger.debug("读取工具执行契约失败 tool=%s", policy.name, exc_info=True)
        return policy
    if not overrides:
        return policy

    mode = overrides.get("execution_mode")
    if mode not in (None, "inline", "worker"):
        mode = None
    timeout_kind = overrides.get("timeout_kind")
    if timeout_kind not in (None, "timed", "none"):
        timeout_kind = None
    timeout_ms = overrides.get("timeout_ms")
    if timeout_ms is not None:
        timeout_ms = max(_MIN_OVERRIDE_TIMEOUT_MS, min(int(timeout_ms), _MAX_OVERRIDE_TIMEOUT_MS))
    cancellation = overrides.get("cancellation_supported")
    max_concurrency = overrides.get("max_concurrency")
    if max_concurrency is not None:
        max_concurrency = max(1, min(int(max_concurrency), _MAX_OVERRIDE_CONCURRENCY))

    return replace(
        policy,
        execution_mode=mode or policy.execution_mode,
        timeout_kind=timeout_kind or policy.timeout_kind,
        timeout_ms=timeout_ms if timeout_ms is not None else policy.timeout_ms,
        cancellation_supported=(
            policy.cancellation_supported if cancellation is None else bool(cancellation)
        ),
        max_concurrency=max_concurrency,
    )


# ---------------------------------------------------------------------------
# 执行
# ---------------------------------------------------------------------------
def _run_worker(
    tool: Any,
    args: Any,
    *,
    policy: ToolPolicy,
    cancel_event: CancelSignal,
    message_key: str,
    tool_call_id: str,
) -> Any:
    """在 daemon 线程执行；到点向调用方抛 ToolTimeoutError，慢线程后台收尾。"""
    if not _worker_slots.acquire(blocking=False):
        raise ToolTimeoutError(
            policy.name,
            policy.timeout_ms,
            message=f"工具 {policy.name} 并发已满（{_MAX_ACTIVE_WORKERS}），本次未执行；请稍后重试。",
        )

    box: dict[str, Any] = {}
    done = threading.Event()

    # 关键：contextvars 不会自动继承到新线程。必须在**调用线程**先写入取消事件/
    # 工具名，再创建 run_in_app_context 包装器（它在创建时复制整套上下文——
    # emitter/registrar/execution_target/subagent_host 都在内），worker 只执行这个
    # 已捕获上下文的包装器。否则 worker 里的工具会丢进度/执行目标/子代理宿主。
    from internal.lib.runtime_context import run_in_app_context

    cancel_token_ctx = _tool_cancel_event.set(cancel_event)
    name_token_ctx = _tool_name_var.set(policy.name)
    try:
        wrapper = run_in_app_context(lambda: tool.invoke(args))
    finally:
        _tool_cancel_event.reset(cancel_token_ctx)
        _tool_name_var.reset(name_token_ctx)

    def _target() -> None:
        try:
            box["result"] = wrapper()
        except BaseException as exc:  # noqa: BLE001 - 原样回传调用线程
            box["error"] = exc
        finally:
            with _active_lock:
                _active_workers.pop(worker_key, None)
            done.set()
            _worker_slots.release()

    thread = threading.Thread(
        target=_target,
        name=f"tool-worker-{policy.name[:24]}-{tool_call_id[:8]}",
        daemon=True,
    )
    worker_key = id(thread)
    with _active_lock:
        _active_workers[worker_key] = {
            "tool": policy.name,
            "message_key": message_key,
            "started_at": time.time(),
        }
    started = time.monotonic()
    deadline = started + policy.timeout_ms / 1000.0
    thread.start()
    while not done.is_set():
        if cancel_event.is_set():
            # 用户停止：调用方立即返回；worker 线程在下一个检查点自行退出
            logger.info(
                "工具收到停止事件 tool=%s message_key=%s thread=%s",
                policy.name,
                message_key,
                thread.name,
            )
            raise ToolCancelledError(policy.name, policy.cancel_message)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        done.wait(min(0.05, remaining))
    if not done.is_set():
        # 让工具在下一个可检查点停；调用方立即返回 unknown
        cancel_event.set()
        logger.warning(
            "工具执行超时 tool=%s timeout_ms=%s message_key=%s thread=%s；"
            "调用方已返回 unknown，worker 线程后台收尾",
            policy.name,
            policy.timeout_ms,
            message_key,
            thread.name,
        )
        timeout_error = ToolTimeoutError(policy.name, policy.timeout_ms)
        timeout_error.thread_stack = _format_thread_stack(thread)
        raise timeout_error
    if cancel_event.is_set():
        # 取消已置位：即使 worker 恰好同时返回，也按“已停止”收口——
        # 关闭句柄会让阻塞中的工具立刻返回，结果可能是被截断的半成品。
        raise ToolCancelledError(policy.name, policy.cancel_message)
    elapsed_ms = int((time.monotonic() - started) * 1000)
    if elapsed_ms > policy.timeout_ms:
        logger.warning(
            "工具超过预算但已返回 tool=%s elapsed_ms=%s timeout_ms=%s",
            policy.name,
            elapsed_ms,
            policy.timeout_ms,
        )
    if "error" in box:
        raise box["error"]
    return box.get("result")


def invoke_tool(
    tool: Any,
    args: Any,
    *,
    tool_name: str | None = None,
    message_id: str | None = None,
    tool_call_id: str = "",
    cancel_token: Any = None,
    timeout_ms: int | None = None,
) -> Any:
    """唯一工具执行入口（function_call_agent / direct / admin 共用）。

    - 开始前取消 → ToolCancelledError；
    - worker 模式超时 → ToolTimeoutError（uncertain=True）；
    - inline 模式保持原线程语义（DB/上下文/元工具），只做前后取消检查。
    """
    policy = resolve_tool_policy(tool, tool_name)
    name = policy.name or str(tool_name or "")
    if cancel_token is not None:
        try:
            if cancel_token.is_cancelled():
                raise ToolCancelledError(name, policy.cancel_message)
        except ToolCancelledError:
            raise
        except Exception:
            pass
    if not policy.cancellation_supported:
        cancel_token = None

    key = str(message_id or "").strip()
    cancel_event = CancelSignal()
    if policy.cancellation_supported and key:
        register_cancel_event(key, cancel_event)
    from internal.core.agent.tool_metrics import record_tool_execution

    started_at = time.monotonic()
    outcome = "error"
    problem_message = ""
    problem_stack = ""
    slot: threading.BoundedSemaphore | None = None
    try:
        slot = _acquire_tool_slot(policy)
        if policy.execution_mode == "worker" and policy.timeout_kind == "timed":
            effective_ms = int(timeout_ms or policy.timeout_ms)
            if effective_ms <= 0:
                effective_ms = policy.timeout_ms
            worker_policy = ToolPolicy(
                name=policy.name,
                timeout_kind="timed",
                timeout_ms=effective_ms,
                execution_mode=policy.execution_mode,
                cancellation_supported=policy.cancellation_supported,
                cancel_message=policy.cancel_message,
                uncertain_on_timeout=policy.uncertain_on_timeout,
                max_concurrency=policy.max_concurrency,
            )
            result = _run_worker(
                tool,
                args,
                policy=worker_policy,
                cancel_event=cancel_event,
                message_key=key,
                tool_call_id=str(tool_call_id or ""),
            )
            outcome = "success"
            return result

        # inline：不换线程，保持 DB/上下文语义；deadline 只能置位取消事件，
        # 工具若在 I/O 检查点读取 is_tool_cancelled() 才能提前退出。
        if cancel_event.is_set():
            raise ToolCancelledError(name, policy.cancel_message)
        deadline_fired = threading.Event()
        timer: threading.Timer | None = None
        if policy.timeout_kind == "timed":
            effective_ms = int(timeout_ms or policy.timeout_ms)

            def _expire() -> None:
                deadline_fired.set()
                cancel_event.set()

            timer = threading.Timer(max(0.001, effective_ms / 1000.0), _expire)
            timer.daemon = True
            timer.start()
        cancel_token = _tool_cancel_event.set(cancel_event)
        name_token = _tool_name_var.set(name)
        try:
            result = tool.invoke(args)
        finally:
            if timer is not None:
                timer.cancel()
            # 必须用 token 复位：无参 reset() 会抛 TypeError 并被吞掉，导致
            # 取消事件残留在当前上下文，同线程后续工具被误判为“已停止”。
            _tool_cancel_event.reset(cancel_token)
            _tool_name_var.reset(name_token)
        if deadline_fired.is_set():
            raise ToolTimeoutError(name, int(timeout_ms or policy.timeout_ms))
        if cancel_event.is_set():
            raise ToolCancelledError(name, policy.cancel_message)
        outcome = "success"
        return result
    except ToolTimeoutError as exc:
        outcome = "timeout"
        problem_message = str(exc)
        problem_stack = str(getattr(exc, "thread_stack", "") or "")
        raise
    except ToolCancelledError as exc:
        outcome = "cancelled"
        problem_message = str(exc)
        raise
    except ToolConcurrencyError as exc:
        outcome = "concurrency_rejected"
        problem_message = str(exc)
        raise
    except Exception as exc:
        outcome = "error"
        problem_message = str(exc)
        raise
    finally:
        record_tool_execution(
            name,
            outcome=outcome,
            duration_ms=int((time.monotonic() - started_at) * 1000),
            message=problem_message,
            stack=problem_stack,
        )
        if slot is not None:
            slot.release()
        if policy.cancellation_supported and key:
            unregister_cancel_event(key, cancel_event)


def _format_thread_stack(thread: threading.Thread) -> str:
    """抓取 worker 线程当前调用栈（超时诊断：工具卡在哪个库/哪一行）。"""
    try:
        import sys
        import traceback

        frame = sys._current_frames().get(thread.ident)
        if frame is None:
            return ""
        return "".join(traceback.format_stack(frame, limit=30))
    except Exception:  # noqa: BLE001 - 诊断信息不能影响主流程
        return ""


def _acquire_tool_slot(policy: ToolPolicy) -> threading.BoundedSemaphore | None:
    """按工具的 max_concurrency 获取执行槽（非阻塞；满则本次不执行）。"""
    limit = policy.max_concurrency
    if not limit or int(limit) <= 0:
        return None
    limit = int(limit)
    with _tool_slots_lock:
        semaphore = _tool_slots.get(policy.name)
        if semaphore is None or getattr(semaphore, "_aicss_limit", None) != limit:
            semaphore = threading.BoundedSemaphore(limit)
            semaphore._aicss_limit = limit  # type: ignore[attr-defined]
            _tool_slots[policy.name] = semaphore
    if not semaphore.acquire(blocking=False):
        raise ToolConcurrencyError(policy.name, limit)
    return semaphore


def active_worker_snapshot() -> list[dict[str, Any]]:
    """运行中 worker 线程快照（诊断/告警用）。"""
    with _active_lock:
        return [dict(value) for value in _active_workers.values()]
