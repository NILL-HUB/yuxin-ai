"""主代理对子代理的掌控（派单 / 催办 / 定向等待 / 列状态）。

## 设计来源（2026-11-24，对齐 ZCode 4.0 `packages/session-control`）

- **9 态状态机**：`accepted | queued | running | idle | completed | interrupted | failed | needs_attention`
  settled（可视为完成）= `completed | interrupted | failed | needs_attention`；
  `accepted/queued/running/idle` 不算完成。
- **快照水位**：每次状态变更 `revision + 1`（同 epoch 内严格递增），前端按 revision
  丢弃旧事件，避免乱序闪回。
- **强制 wait 语义**：`mode: any|all`、`timeout_ms` 分档（0 只读快照）、
  self-wait 与重复目标在访问端口前拒绝、超时=`timed_out`、取消=`cancelled`。
- **投递 ≠ 执行**：send 返回 admission（已入队）+ delivery（子代理已读到）。
- **安全边界**：模型只给 subagent_id + 文本；身份/工具/LLM 由宿主上下文注入；
  request_id 由工具层注入（`retry_of ?? tool_call_id`），不由模型提供。

## 存储

Redis（与 SubtaskRegistryService 同客户端），key：
- `subagent:control:{id}`  -> JSON 快照
- `subagent:control:index:{parent_run_id}` -> ZSET（id, created_at）供 list 按时间排序

## 执行

复用 `AgentTaskExecutor.execute(TaskPlanItem)`（与 multi_agent 子任务同一执行语义），
后台线程运行；事件经宿主 `event_emitter` 转到主 run SSE。
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from dataclasses import dataclass, field
from uuid import uuid4

from internal.core.agent.subagent_context import SubagentHostContext

logger = logging.getLogger(__name__)

# 诊断标识（多 worker 环境下不可用于判断存活，只用于定位是哪个进程创建的）
_HOST_PID = os.getpid()
_HOST_EPOCH = uuid4().hex

# ---------------------------------------------------------------------------
# 状态机（对齐 ZCode OperationStatus）
# ---------------------------------------------------------------------------
STATUS_ACCEPTED = "accepted"
STATUS_QUEUED = "queued"
STATUS_RUNNING = "running"
STATUS_IDLE = "idle"
STATUS_COMPLETED = "completed"
STATUS_INTERRUPTED = "interrupted"
STATUS_FAILED = "failed"
STATUS_NEEDS_ATTENTION = "needs_attention"

ALL_STATUSES = (
    STATUS_ACCEPTED,
    STATUS_QUEUED,
    STATUS_RUNNING,
    STATUS_IDLE,
    STATUS_COMPLETED,
    STATUS_INTERRUPTED,
    STATUS_FAILED,
    STATUS_NEEDS_ATTENTION,
)
SETTLED_STATUSES = (STATUS_COMPLETED, STATUS_INTERRUPTED, STATUS_FAILED, STATUS_NEEDS_ATTENTION)

# wait 超时分档（用户敲定：按类型分档，上限 300s）
WAIT_TIMEOUT_LIGHT_MS = 30_000
WAIT_TIMEOUT_MEDIUM_MS = 120_000
WAIT_TIMEOUT_HEAVY_MS = 300_000
WAIT_TIMEOUT_MAX_MS = 300_000

_KEY_PREFIX = "subagent:control:"
_INDEX_PREFIX = "subagent:control:index:"
_CANCEL_PREFIX = "subagent:control:cancel:"
_TTL_SECONDS = 24 * 3600

# 子代理健康判定（只读展示 + 孤儿自愈）：
# - 120s 无任何进展 → stalled（对齐 SubtaskRegistryService 同名阈值，只提示不终止）；
# - 30min 无任何进展 → 判定执行线程已卡死/随进程消失，自动标记 interrupted 并写停止
#   标记，避免 Redis 永远显示「运行中」（2026-11-25 实测 8 个子代理卡在 running 10h+）。
_STALL_WARNING_SECONDS = 120.0
_STALE_RUNNING_SECONDS = 30 * 60.0
_ACTIVE_RAW_STATUSES = (STATUS_ACCEPTED, STATUS_QUEUED, STATUS_RUNNING)


def is_settled(status: str) -> bool:
    return str(status or "") in SETTLED_STATUSES


def wait_satisfied(statuses: list[str], mode: str) -> bool:
    if not statuses:
        return False
    if mode == "all":
        return all(is_settled(s) for s in statuses)
    return any(is_settled(s) for s in statuses)


def normalize_wait_timeout(timeout_ms: int | None, *, heavy: bool = False) -> int:
    """按类型分档：入参优先，缺省轻任务 30s / 重任务 300s；统一 clamp 到 [0, 300000]。"""
    if timeout_ms is None:
        timeout_ms = WAIT_TIMEOUT_HEAVY_MS if heavy else WAIT_TIMEOUT_LIGHT_MS
    try:
        value = int(timeout_ms)
    except (TypeError, ValueError):
        value = WAIT_TIMEOUT_LIGHT_MS
    return max(0, min(WAIT_TIMEOUT_MAX_MS, value))


@dataclass
class SubagentSnapshot:
    id: str
    parent_run_id: str
    name: str
    prompt: str
    status: str = STATUS_ACCEPTED
    summary: str = ""
    error: str = ""
    attention: dict | None = None
    revision: int = 0
    epoch: str = ""
    started_at: float = 0.0
    finished_at: float = 0.0
    last_activity_at: float = 0.0
    # 诊断用：创建该快照的进程标识（多 worker 环境下不能据此判断存活，只用于定位）
    host_pid: int = 0
    host_epoch: str = ""
    inbox: list = field(default_factory=list)  # 待投递的催办消息
    delivered_count: int = 0
    # 子代理使用的已配置 Agent（复活时沿用同一身份）
    agent_id: str = ""
    # 复活所需的最小执行环境上下文（账号/会话/消息/调用来源）
    context: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "parent_run_id": self.parent_run_id,
            "name": self.name,
            "prompt": self.prompt,
            "status": self.status,
            "summary": self.summary,
            "error": self.error,
            "attention": self.attention,
            "revision": self.revision,
            "epoch": self.epoch,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "last_activity_at": self.last_activity_at,
            "host_pid": self.host_pid,
            "host_epoch": self.host_epoch,
            "inbox": self.inbox,
            "delivered_count": self.delivered_count,
            "agent_id": self.agent_id,
            "context": self.context,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "SubagentSnapshot":
        return cls(
            id=str(data.get("id") or ""),
            parent_run_id=str(data.get("parent_run_id") or ""),
            name=str(data.get("name") or ""),
            prompt=str(data.get("prompt") or ""),
            status=str(data.get("status") or STATUS_ACCEPTED),
            summary=str(data.get("summary") or ""),
            error=str(data.get("error") or ""),
            attention=data.get("attention") or None,
            revision=int(data.get("revision") or 0),
            epoch=str(data.get("epoch") or ""),
            started_at=float(data.get("started_at") or 0.0),
            finished_at=float(data.get("finished_at") or 0.0),
            last_activity_at=float(data.get("last_activity_at") or 0.0),
            host_pid=int(data.get("host_pid") or 0),
            host_epoch=str(data.get("host_epoch") or ""),
            inbox=list(data.get("inbox") or []),
            delivered_count=int(data.get("delivered_count") or 0),
            agent_id=str(data.get("agent_id") or ""),
            context=dict(data.get("context") or {}),
        )


class SubagentControlService:
    """子代理掌控服务（Redis 存储 + AgentTaskExecutor 执行）。"""

    def __init__(self, redis_client=None):
        self._redis = redis_client

    # -- redis helpers -----------------------------------------------------
    @property
    def redis(self):
        if self._redis is None:
            try:
                from redis import Redis

                from app.http.module import injector  # 延迟取，避免循环

                self._redis = injector.get(Redis)
            except Exception:  # noqa: BLE001 - 应用未初始化时退回扩展全局实例
                from internal.extension.redis_extension import redis_client

                self._redis = redis_client
        return self._redis

    @staticmethod
    def _key(subagent_id: str) -> str:
        return f"{_KEY_PREFIX}{subagent_id}"

    @staticmethod
    def _index_key(parent_run_id: str) -> str:
        return f"{_INDEX_PREFIX}{parent_run_id}"

    @staticmethod
    def _account_index_key(account_id: str) -> str:
        """账号级索引：收起态任务坞跨会话聚合子代理（主 run 已结束也要可见）。"""
        return f"{_INDEX_PREFIX}account:{account_id}"

    def _save(self, snap: SubagentSnapshot) -> None:
        snap.revision += 1
        self.redis.setex(self._key(snap.id), _TTL_SECONDS, json.dumps(snap.to_dict(), ensure_ascii=False))
        if snap.parent_run_id:
            self.redis.zadd(self._index_key(snap.parent_run_id), {snap.id: time.time()})
            self.redis.expire(self._index_key(snap.parent_run_id), _TTL_SECONDS)
        account_id = str((snap.context or {}).get("account_id") or "")
        if account_id:
            self.redis.zadd(self._account_index_key(account_id), {snap.id: time.time()})
            self.redis.expire(self._account_index_key(account_id), _TTL_SECONDS)
        self._notify(snap)

    @staticmethod
    def _notify(snap: SubagentSnapshot) -> None:
        """状态变化推送实时信号（前端任务坞/子代理卡据此刷新；失败只记日志）。"""
        try:
            from internal.service.realtime_signal_service import (
                SIGNAL_SUBAGENTS,
                publish_realtime_signal,
            )

            publish_realtime_signal(
                str((snap.context or {}).get("account_id") or ""),
                SIGNAL_SUBAGENTS,
                {
                    "conversation_id": snap.parent_run_id,
                    "subagent_id": snap.id,
                    "status": snap.status,
                },
            )
        except Exception:  # noqa: BLE001 - 推送失败不得影响状态写入
            logger.debug("子代理实时信号发布失败 id=%s", snap.id, exc_info=True)

    def get(self, subagent_id: str) -> SubagentSnapshot | None:
        raw = self.redis.get(self._key(subagent_id))
        if not raw:
            return None
        try:
            return SubagentSnapshot.from_dict(json.loads(raw))
        except Exception:  # noqa: BLE001
            logger.warning("子代理快照解析失败 id=%s", subagent_id, exc_info=True)
            return None

    @classmethod
    def _health(cls, snap: SubagentSnapshot) -> dict:
        """快照 + 停滞标记（只读展示，不改状态）。"""
        item = snap.to_dict()
        now = time.time()
        last = snap.last_activity_at or snap.started_at or 0.0
        item["stalled"] = bool(
            snap.status in _ACTIVE_RAW_STATUSES
            and last > 0
            and now - last > _STALL_WARNING_SECONDS
        )
        return item

    def _reconcile_stale(self, snaps: list[SubagentSnapshot]) -> None:
        """无进展超过阈值的活跃子代理 → interrupted（孤儿自愈）。

        判据是「最后进展时间」而不是创建时长：正常子代理每个工具/思考事件都会
        ``_touch``；30 分钟完全没有事件说明执行线程已卡死或随进程消失。
        """
        now = time.time()
        for snap in snaps:
            if snap.status not in _ACTIVE_RAW_STATUSES:
                continue
            last = snap.last_activity_at or snap.started_at or 0.0
            if last <= 0 or now - last <= _STALE_RUNNING_SECONDS:
                continue
            try:
                self.redis.setex(self._cancel_key(snap.id), _TTL_SECONDS, "1")
            except Exception:  # noqa: BLE001
                logger.warning("写入子代理终止标记失败 id=%s", snap.id, exc_info=True)
            logger.warning(
                "子代理长时间无进展，自动标记中断 id=%s status=%s idle=%.0fs",
                snap.id,
                snap.status,
                now - last,
            )
            self._transition(
                snap.id,
                status=STATUS_INTERRUPTED,
                error="长时间无进展，已自动标记中断（可重新派单）",
            )

    def reconcile_all(self) -> dict:
        """后台巡检入口（Celery beat）：扫描全部子代理快照并做无进展自愈。"""
        scanned = 0
        active_before = 0
        snaps: list[SubagentSnapshot] = []
        try:
            keys = list(self.redis.scan_iter(f"{_KEY_PREFIX}*"))
        except Exception:  # noqa: BLE001
            logger.warning("子代理巡检扫描失败", exc_info=True)
            return {"scanned": 0, "active_before": 0, "active_after": 0}
        for raw_key in keys:
            key = raw_key.decode() if isinstance(raw_key, bytes) else str(raw_key)
            if not key.startswith(_KEY_PREFIX):
                continue
            subagent_id = key[len(_KEY_PREFIX):]
            if not subagent_id or subagent_id.startswith("index:") or subagent_id.startswith("cancel:"):
                continue
            snap = self.get(subagent_id)
            if snap is None:
                continue
            scanned += 1
            if snap.status in _ACTIVE_RAW_STATUSES:
                active_before += 1
            snaps.append(snap)
        self._reconcile_stale(snaps)
        active_after = 0
        for snap in snaps:
            current = self.get(snap.id)
            if current is not None and current.status in _ACTIVE_RAW_STATUSES:
                active_after += 1
        return {
            "scanned": scanned,
            "active_before": active_before,
            "active_after": active_after,
        }

    def list_by_parent(self, parent_run_id: str) -> list[SubagentSnapshot]:
        try:
            ids = [i.decode() if isinstance(i, bytes) else str(i) for i in self.redis.zrange(self._index_key(parent_run_id), 0, -1)]
        except Exception:  # noqa: BLE001
            logger.warning("子代理索引读取失败 parent=%s", parent_run_id, exc_info=True)
            return []
        out: list[SubagentSnapshot] = []
        for sid in ids:
            snap = self.get(sid)
            if snap is not None:
                out.append(snap)
        self._reconcile_stale(out)
        # 重新读取，返回自愈后的最新状态
        return [self.get(snap.id) or snap for snap in out]

    def list_for_account(self, account_id: str, *, active_only: bool = True) -> list[dict]:
        """账号下所有子代理（跨会话）；active_only 时只返回仍在跑或等人确认的。"""
        account_id = str(account_id or "").strip()
        if not account_id:
            return []
        try:
            ids = [
                i.decode() if isinstance(i, bytes) else str(i)
                for i in self.redis.zrange(self._account_index_key(account_id), 0, -1)
            ]
        except Exception:  # noqa: BLE001
            logger.debug("子代理账号索引读取失败 account=%s", account_id, exc_info=True)
            return []
        snaps: list[SubagentSnapshot] = []
        for sid in ids:
            snap = self.get(sid)
            if snap is not None:
                snaps.append(snap)
        self._reconcile_stale(snaps)
        snaps = [self.get(snap.id) or snap for snap in snaps]
        out: list[dict] = []
        for snap in snaps:
            if active_only and snap.status not in (
                STATUS_ACCEPTED,
                STATUS_QUEUED,
                STATUS_RUNNING,
                STATUS_IDLE,
                STATUS_NEEDS_ATTENTION,
            ):
                continue
            out.append(self._health(snap))
        return out

    # -- 状态迁移 ----------------------------------------------------------
    def _transition(
        self,
        subagent_id: str,
        *,
        status: str,
        summary: str = "",
        error: str = "",
        attention: dict | None = None,
        clear_attention: bool = False,
        clear_error: bool = False,
        allow_revive: bool = False,
    ) -> SubagentSnapshot | None:
        snap = self.get(subagent_id)
        if snap is None:
            return None
        # 终态保护（单一权威）：已 settled 的子代理不得被晚到事件推回
        # queued/running——终止后执行线程仍会回调、工具仍在收尾，若不拦就会
        # 出现「error=用户终止 但 status=running」的自相矛盾状态。
        # 唯一例外是审批复活（allow_revive=True 显式放行）。
        if (
            not allow_revive
            and snap.status in SETTLED_STATUSES
            and status not in SETTLED_STATUSES
        ):
            return snap
        if status == snap.status and not summary and not attention:
            return snap
        snap.status = status
        if summary:
            snap.summary = summary
        if error:
            snap.error = error
        elif clear_error:
            snap.error = ""
        if attention is not None:
            snap.attention = attention
        elif clear_attention:
            snap.attention = None
        now = time.time()
        snap.last_activity_at = now
        if status in SETTLED_STATUSES:
            snap.finished_at = now
        elif status == STATUS_RUNNING and not snap.started_at:
            snap.started_at = now
        self._save(snap)
        return snap

    # -- spawn -------------------------------------------------------------
    def spawn(
        self,
        host: SubagentHostContext,
        *,
        prompt: str,
        name: str = "",
        agent_id: str = "",
        heavy: bool = False,
    ) -> dict:
        """派单：立即返回 subagent_id，后台线程执行（复用 AgentTaskExecutor）。"""
        if not host.is_usable():
            return {"ok": False, "error": "子代理宿主上下文不可用（仅主对话链路支持派单）"}
        text = str(prompt or "").strip()
        if not text:
            return {"ok": False, "error": "缺少子任务描述（prompt）"}

        subagent_id = str(uuid4())
        snap = SubagentSnapshot(
            id=subagent_id,
            parent_run_id=host.parent_run_id,
            name=str(name or "").strip() or text[:24],
            prompt=text,
            status=STATUS_ACCEPTED,
            epoch=host.parent_run_id or subagent_id,
            host_pid=_HOST_PID,
            host_epoch=_HOST_EPOCH,
            agent_id=str(agent_id or "").strip(),
            context={
                "account_id": host.account_id,
                "conversation_id": host.conversation_id,
                "message_id": host.message_id,
                "invoke_from": host.invoke_from,
                "reasoning_effort": host.reasoning_effort,
                "execution_target": (
                    host.execution_target.to_payload()
                    if getattr(host, "execution_target", None) is not None
                    and hasattr(host.execution_target, "to_payload")
                    else None
                ),
            },
        )
        self._save(snap)

        # run_in_app_context：进入 app 上下文 + 退出归还 scoped_session（本仓库唯一
        # 允许的后台线程 DB 包装，禁止手写 with app_context）。必须在调用方线程内
        # 求值（它在此刻快照 contextvars，子线程才能继承执行目标等请求级上下文）。
        from internal.lib.runtime_context import run_in_app_context

        thread = threading.Thread(
            target=run_in_app_context(self._run_subagent),
            args=(subagent_id, host, text, agent_id),
            name=f"subagent-{subagent_id[:8]}",
            daemon=True,
        )
        thread.start()
        # 用户面：派发名册（前端据 dispatch 预建子代理卡）+ 初始状态
        self._emit_dispatch(host, subagent_id, snap)
        self._emit_progress(host, snap)
        return {"ok": True, "subagent_id": subagent_id, "status": STATUS_ACCEPTED}

    def _run_subagent(self, subagent_id: str, host: SubagentHostContext, prompt: str, agent_id: str) -> None:
        from internal.core.agent.subagent_context import set_subagent_host

        # run_in_app_context 会复制父线程的 contextvars（含 subagent_host_context）；
        # 显式清空以禁止嵌套派单，避免任务树无限套娃、名册串到父 run。
        set_subagent_host(None)
        self._execute_subagent(subagent_id, host, prompt, agent_id)

    def _execute_subagent(self, subagent_id: str, host: SubagentHostContext, prompt: str, agent_id: str) -> None:
        from internal.entity.execution_orchestration_entity import TaskPlanItem
        from internal.service.agent_task_executor import AgentTaskExecutor

        # 派单后立刻被用户终止（或复活前被停）：不能再把状态推回 queued/running
        current = self.get(subagent_id)
        if current is not None and current.status == STATUS_INTERRUPTED:
            return
        self._transition(subagent_id, status=STATUS_QUEUED)
        # 消费催办：派单后、执行前的补充指令并入 prompt（delivery 计数），
        # 否则 send_to_subagent 只是入队、对结果毫无影响（2026-11-25 实测缺口）。
        prompt = self._merge_inbox(subagent_id, prompt)
        snap = self.get(subagent_id)
        snap_name = snap.name if snap is not None else prompt[:24]
        self._emit_progress(host, snap)
        # 先进入 RUNNING 再解析工具：工具自检索可能要几十秒（关键词快通道 + LLM
        # 兜底），期间用户不该一直看到「等待中」（2026-11-25 实测 150s 仍 pending）。
        running = self._transition(subagent_id, status=STATUS_RUNNING)
        self._emit_progress(host, running or snap)
        item = TaskPlanItem(
            task_id=subagent_id,
            title=(snap.name if snap else prompt[:24]),
            description=prompt,
            agent_id=str(agent_id or "").strip(),
            is_subagent=True,
        )

        try:
            tools = []
            if host.tool_resolver is not None:
                tools = list(host.tool_resolver(item) or [])
            llm = host.llm_resolver(item) if host.llm_resolver is not None else None
            identity = None
            if host.identity_resolver is not None and item.agent_id:
                identity = host.identity_resolver(item.agent_id)

            def _emit(thought) -> None:
                # 子代理的「用户面」事件按归属转发（与 multi_agent 同一套盖戳，
                # 单一权威实现 stamp_agent_progress）：
                # - agent_progress：盖 agent_id 后进本轮 SSE → 前端子代理卡明细；
                # - 审批/记忆确认等交互事件：原样放行 → 会话内能直接弹确认卡
                #   （确认后 ApprovalResumeService 按 subagent_id 复活本子代理）。
                # 其余原始事件（token 流 / agent_message）不转发，避免串台成主消息。
                try:
                    from internal.core.agent.user_progress import (
                        is_progress_thought,
                        is_user_interactive_thought,
                        stamp_agent_progress,
                    )

                    emitter = getattr(host, "event_emitter", None)
                    if callable(emitter):
                        if is_progress_thought(thought):
                            emitter(
                                stamp_agent_progress(
                                    thought,
                                    agent_id=subagent_id,
                                    agent_name=snap_name,
                                )
                            )
                        elif is_user_interactive_thought(thought):
                            emitter(thought)
                    current = self.get(subagent_id)
                    if current is not None and current.status != STATUS_RUNNING:
                        updated = self._transition(subagent_id, status=STATUS_RUNNING)
                        self._emit_progress(host, updated or current)
                    else:
                        self._touch(subagent_id)
                except Exception:  # noqa: BLE001
                    pass

            # 停止令牌组合：父 run 取消 或 本子代理被单独终止，任一命中即停。
            # 子代理继承宿主 agent_config（含 conversation_id/message_id），这里只换
            # cancel_token，避免第二套停止机制。
            agent_config = host.agent_config
            try:
                from internal.entity.cancel_token_entity import CancelToken

                parent_token = getattr(host, "cancel_token", None)

                def _cancelled() -> bool:
                    try:
                        if parent_token is not None and parent_token.is_cancelled():
                            return True
                    except Exception:  # noqa: BLE001
                        pass
                    return self.is_cancelled(subagent_id)

                if agent_config is not None and hasattr(agent_config, "model_copy"):
                    agent_config = agent_config.model_copy(
                        update={"cancel_token": CancelToken(external_check=_cancelled)}
                    )
            except Exception:  # noqa: BLE001
                logger.debug("子代理停止令牌组合失败 id=%s", subagent_id, exc_info=True)

            executor = AgentTaskExecutor(
                agent_class=host.agent_class,
                agent_config=agent_config,
                tools=tools,
                llm=llm,
                history=list(host.history or []),
                query=prompt,
                long_term_memory=host.long_term_memory,
                user_memory=host.user_memory,
                user_goals=host.user_goals,
                turn_context_sections=getattr(host, "turn_context_sections", None) or [],
                event_emitter=_emit,
                identity=identity,
                is_subagent=True,
            )
            result = executor.execute(item)
            answer = str((result or {}).get("answer") or "").strip()
            current = self.get(subagent_id)
            if current is not None and current.status == STATUS_INTERRUPTED:
                # 已被用户终止：执行线程晚到的结果不得把终态覆盖回 completed
                return
            pending = self._extract_pending_approval(result)
            if pending:
                # 挂起（等用户确认）是终态之一：不继续、不判完成；审批确认后
                # 由 ApprovalResumeService 经 resume() 复活同一 subagent_id。
                updated = self._transition(
                    subagent_id,
                    status=STATUS_NEEDS_ATTENTION,
                    summary=answer[:2000],
                    attention={"kind": "approval", **pending},
                )
                self._emit_progress(host, updated)
            else:
                updated = self._transition(
                    subagent_id,
                    status=STATUS_COMPLETED,
                    summary=answer[:4000],
                    clear_error=True,
                )
                self._emit_progress(host, updated)
        except Exception as exc:  # noqa: BLE001
            logger.warning("子代理执行失败 id=%s", subagent_id, exc_info=True)
            updated = self._transition(
                subagent_id, status=STATUS_FAILED, error=str(exc)[:1000]
            )
            self._emit_progress(host, updated)

    def _touch(self, subagent_id: str) -> None:
        """只刷新活跃时间（不发信号、不推进 revision）：供停滞检测使用。"""
        snap = self.get(subagent_id)
        if snap is None:
            return
        snap.last_activity_at = time.time()
        try:
            self.redis.setex(
                self._key(snap.id),
                _TTL_SECONDS,
                json.dumps(snap.to_dict(), ensure_ascii=False),
            )
        except Exception:  # noqa: BLE001
            pass

    @staticmethod
    def _emit_dispatch(host: SubagentHostContext, subagent_id: str, snap: SubagentSnapshot) -> None:
        """派发名册（前端 dispatch 事件预建子代理卡；同轮以最后一条为准）。"""
        emitter = getattr(host, "event_emitter", None)
        if not callable(emitter):
            return
        try:
            from uuid import UUID

            from internal.core.agent.user_progress import build_dispatch_progress_thought

            roster = [
                {"id": row.id, "name": row.name, "order": index}
                for index, row in enumerate(SubagentControlService().list_by_parent(snap.parent_run_id))
            ]
            if not any(row["id"] == subagent_id for row in roster):
                roster.append({"id": subagent_id, "name": snap.name, "order": len(roster)})
            emitter(
                build_dispatch_progress_thought(
                    task_id=UUID(str(host.message_id or host.parent_run_id)),
                    agents=roster,
                )
            )
        except Exception:  # noqa: BLE001
            logger.debug("派发名册事件发送失败 id=%s", subagent_id, exc_info=True)

    # 子代理状态 → 用户进度状态（前端 ChatAgentCard 支持的五态）
    _PROGRESS_STATUS_MAP = {
        STATUS_ACCEPTED: "pending",
        STATUS_QUEUED: "pending",
        STATUS_RUNNING: "running",
        STATUS_IDLE: "running",
        STATUS_COMPLETED: "success",
        STATUS_INTERRUPTED: "cancelled",
        STATUS_FAILED: "error",
        STATUS_NEEDS_ATTENTION: "pending",
    }

    @classmethod
    def _emit_progress(cls, host: SubagentHostContext, snap: SubagentSnapshot | None) -> None:
        """把子代理状态作为 agent_progress 事件注入本轮实时流（前端子代理卡）。"""
        if snap is None:
            return
        emitter = getattr(host, "event_emitter", None)
        if not callable(emitter):
            return
        try:
            from uuid import UUID

            from internal.core.agent.user_progress import build_agent_progress_thought

            text = snap.summary or snap.error or ""
            if snap.status == STATUS_NEEDS_ATTENTION:
                tool = str((snap.attention or {}).get("tool") or "").strip()
                text = f"需要你确认「{tool}」后继续" if tool else "等待你确认后继续"
            emitter(
                build_agent_progress_thought(
                    task_id=UUID(str(host.message_id or host.parent_run_id)),
                    agent_id=snap.id,
                    agent_name=snap.name,
                    status=cls._PROGRESS_STATUS_MAP.get(snap.status, "running"),
                    text=str(text)[:200],
                )
            )
        except Exception:  # noqa: BLE001
            logger.debug("子代理进度事件发送失败 id=%s", snap.id, exc_info=True)

    @staticmethod
    def _extract_pending_approval(result: dict | None) -> dict | None:
        """从执行结果里找「等待用户确认」的高风险工具（挂起态）。

        FunctionCallAgent 挂起时会发 TOOL_CONFIRMATION_REQUIRED（confirmation_status=
        pending）并结束本轮；这是子代理唯一的「等人」形态，转 needs_attention，
        并把确认记录 id 暴露给前端卡片与审批中心（两个入口操作同一条记录）。
        """
        thoughts = ((result or {}).get("metadata") or {}).get("agent_thoughts") or []
        for thought in reversed(thoughts):
            if not isinstance(thought, dict):
                continue
            if str(thought.get("event") or "") != "tool_confirmation_required":
                continue
            if str(thought.get("confirmation_status") or "") != "pending":
                continue
            return {
                "confirmation_id": str(thought.get("confirmation_id") or ""),
                "tool": str(thought.get("tool") or ""),
                "tool_input": dict(thought.get("tool_input") or {}),
            }
        return None

    # -- resume（审批确认后复活，与 ZCode 的 settle→resume 同语义）-----------
    def resume(
        self,
        subagent_id: str,
        *,
        pre_authorized_tools: list[str] | None = None,
    ) -> dict:
        """复活子代理：同一 subagent_id 续跑，保留原任务语义（不重开主对话轮）。"""
        snap = self.get(subagent_id)
        if snap is None:
            return {"ok": False, "error": "子代理不存在或已过期"}
        if snap.status != STATUS_NEEDS_ATTENTION:
            return {"ok": False, "error": f"子代理当前状态不可复活（{snap.status}）"}
        host = self._rebuild_host(snap, pre_authorized_tools=pre_authorized_tools)
        if host is None:
            return {"ok": False, "error": "重建子代理执行环境失败"}

        snap.error = ""
        # clear_attention：复活后卡片不能继续挂着「等你确认」的旧载荷
        # allow_revive：needs_attention（终态）→ queued 是审批复活的唯一合法逆向迁移
        self._transition(
            subagent_id,
            status=STATUS_QUEUED,
            clear_attention=True,
            allow_revive=True,
        )

        from internal.lib.runtime_context import run_in_app_context

        thread = threading.Thread(
            target=run_in_app_context(self._resume_subagent),
            args=(subagent_id, host, snap.prompt, snap.agent_id),
            name=f"subagent-resume-{subagent_id[:8]}",
            daemon=True,
        )
        thread.start()
        return {
            "ok": True,
            "subagent_id": subagent_id,
            "status": STATUS_QUEUED,
            "resumed": True,
        }

    def _resume_subagent(self, subagent_id: str, host: SubagentHostContext, prompt: str, agent_id: str) -> None:
        from internal.core.agent.subagent_context import set_subagent_host

        set_subagent_host(None)
        self._execute_subagent(subagent_id, host, prompt, agent_id)

    def _rebuild_host(
        self,
        snap: SubagentSnapshot,
        *,
        pre_authorized_tools: list[str] | None = None,
    ) -> SubagentHostContext | None:
        """按快照里的最小上下文重建执行环境（复用主助手装配，不新开一套）。"""
        ctx = dict(snap.context or {})
        account_id = str(ctx.get("account_id") or "")
        conversation_id = str(ctx.get("conversation_id") or "")
        message_id = str(ctx.get("message_id") or "")
        if not (account_id and conversation_id and message_id):
            return None
        try:
            from app.http.module import injector

            from internal.entity.execution_target_entity import ExecutionTarget
            from internal.model import Account
            from internal.service.assistant_agent_service import AssistantAgentService

            service = injector.get(AssistantAgentService)
            account = service.get(Account, account_id)
            if account is None:
                return None
            target_payload = ctx.get("execution_target") or {}
            execution_target = None
            if isinstance(target_payload, dict) and target_payload.get("scope"):
                execution_target = ExecutionTarget(
                    scope=str(target_payload.get("scope")),
                    device_id=str(target_payload.get("device_id") or ""),
                )
            return service.build_subagent_resume_host(
                account=account,
                conversation_id=conversation_id,
                message_id=message_id,
                invoke_from=str(ctx.get("invoke_from") or ""),
                reasoning_effort=str(ctx.get("reasoning_effort") or ""),
                subagent_id=snap.id,
                pre_authorized_tools=list(pre_authorized_tools or []),
                execution_target=execution_target,
            )
        except Exception:  # noqa: BLE001
            logger.warning("重建子代理执行环境失败 id=%s", snap.id, exc_info=True)
            return None

    @staticmethod
    def _cancel_key(subagent_id: str) -> str:
        return f"{_CANCEL_PREFIX}{subagent_id}"

    def is_cancelled(self, subagent_id: str) -> bool:
        """本子代理是否已被用户终止（Redis 标记，跨进程可见）。"""
        try:
            return bool(self.redis.get(self._cancel_key(subagent_id)))
        except Exception:  # noqa: BLE001
            return False

    def cancel(self, subagent_id: str) -> dict:
        """终止单个子代理（ZCode TaskStop 语义：不影响主 run 与其他子代理）。"""
        snap = self.get(subagent_id)
        if snap is None:
            return {"ok": False, "error": "子代理不存在或已过期"}
        if is_settled(snap.status):
            return {"ok": True, "status": snap.status}
        try:
            self.redis.setex(self._cancel_key(subagent_id), _TTL_SECONDS, "1")
        except Exception:  # noqa: BLE001
            logger.warning("写入子代理终止标记失败 id=%s", subagent_id, exc_info=True)
        self._transition(subagent_id, status=STATUS_INTERRUPTED, error="用户终止")
        return {"ok": True, "status": STATUS_INTERRUPTED}

    def _merge_inbox(self, subagent_id: str, prompt: str) -> str:
        """把 inbox 里的催办/补充指令并入本轮 prompt，并清空 inbox。"""
        snap = self.get(subagent_id)
        if snap is None or not snap.inbox:
            return prompt
        pending = [item for item in snap.inbox if str(item.get("text") or "").strip()]
        if not pending:
            return prompt
        snap.inbox = []
        snap.delivered_count += len(pending)
        self._save(snap)
        notes = "\n".join(str(item.get("text") or "").strip() for item in pending)
        return (
            prompt
            + "\n\n补充要求（在你开始执行前由主代理追加，优先级高于原描述冲突处）：\n"
            + notes
        )

    # -- send（催办，与 ZCode 一致：投递到下一轮/检查点）----------------------
    def send(self, subagent_id: str, message: str) -> dict:
        snap = self.get(subagent_id)
        if snap is None:
            return {"ok": False, "error": "子代理不存在或已过期"}
        text = str(message or "").strip()
        if not text:
            return {"ok": False, "error": "消息不能为空"}
        if is_settled(snap.status):
            return {"ok": False, "error": f"子代理已结束（{snap.status}），无法催办"}
        snap.inbox.append({"text": text, "at": time.time()})
        self._save(snap)
        # admission=已入队；delivery 由子代理在检查点消费后回写（此处先返回未送达）
        return {"ok": True, "accepted": True, "delivered": False, "status": snap.status}

    # -- wait（定向等待，对齐 ZCode 语义）------------------------------------
    def wait(self, subagent_ids: list[str], *, mode: str = "all", timeout_ms: int | None = None) -> dict:
        ids = [str(i or "").strip() for i in subagent_ids if str(i or "").strip()]
        if not ids:
            return {"ok": False, "error": "缺少 subagent_id"}
        if len(set(ids)) != len(ids):
            return {"ok": False, "error": "重复的 subagent_id（请在调用前去重）"}
        wait_mode = "all" if str(mode or "").lower() == "all" else "any"
        timeout = normalize_wait_timeout(timeout_ms)
        deadline = time.monotonic() + timeout / 1000.0
        snapshots: list[SubagentSnapshot] = []
        while True:
            snapshots = [s for s in (self.get(i) for i in ids) if s is not None]
            statuses = [s.status for s in snapshots]
            if wait_satisfied(statuses, wait_mode):
                return {"ok": True, "timed_out": False, "mode": wait_mode, "snapshots": [s.to_dict() for s in snapshots]}
            if timeout == 0 or time.monotonic() >= deadline:
                return {"ok": True, "timed_out": True, "mode": wait_mode, "snapshots": [s.to_dict() for s in snapshots]}
            time.sleep(0.25)

    # -- list --------------------------------------------------------------
    def list(self, parent_run_id: str) -> list[dict]:
        return [self._health(s) for s in self.list_by_parent(parent_run_id)]
