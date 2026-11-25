"""子代理掌控服务单测（状态机 / 派单 / 催办 / 定向等待 / 名册）。

不依赖真实 Redis 与真实 Agent：FakeRedis 存快照，_SyncThread 让派单同步执行，
AgentTaskExecutor 用替身返回固定答案。
"""

import threading
import time

import pytest

from internal.core.agent.subagent_context import SubagentHostContext
from internal.service import subagent_control_service as scs
from internal.service.subagent_control_service import (
    STATUS_COMPLETED,
    STATUS_INTERRUPTED,
    STATUS_RUNNING,
    SubagentControlService,
    SubagentSnapshot,
    is_settled,
    normalize_wait_timeout,
    wait_satisfied,
)


# ---------------------------------------------------------------------------
# 替身
# ---------------------------------------------------------------------------
class _FakeRedis:
    def __init__(self):
        self.data: dict[str, str] = {}
        self.zsets: dict[str, dict[str, float]] = {}

    def setex(self, key, ttl, value):
        self.data[key] = value

    def get(self, key):
        return self.data.get(key)

    def zadd(self, key, mapping):
        self.zsets.setdefault(key, {}).update(mapping)

    def zrange(self, key, start, end):
        items = sorted(self.zsets.get(key, {}).items(), key=lambda kv: kv[1])
        values = [k for k, _ in items]
        if end == -1:
            return values[start:]
        return values[start : end + 1]

    def expire(self, key, ttl):
        return True

    def scan_iter(self, pattern):
        prefix = str(pattern or "").rstrip("*")
        for key in list(self.data):
            if key.startswith(prefix):
                yield key


class _SyncThread:
    """把后台线程改为同步执行，便于断言终态。"""

    def __init__(self, target=None, args=(), kwargs=None, **extra):
        self._target = target
        self._args = tuple(args or ())
        self._kwargs = dict(kwargs or {})

    def start(self):
        self._target(*self._args, **self._kwargs)


class _FakeExecutor:
    # 非 None 时模拟「高风险工具挂起等确认」的执行结果
    pending_thoughts: list | None = None

    def __init__(self, **kwargs):
        self.kwargs = kwargs

    def execute(self, item):
        if self.pending_thoughts is not None:
            return {
                "answer": "该操作需要你的确认，我已暂停本轮执行。",
                "metadata": {"agent_thoughts": list(self.pending_thoughts)},
            }
        return {"answer": "子任务完成：42"}


def _host(**overrides) -> SubagentHostContext:
    params = dict(
        account_id="acc-1",
        conversation_id="conv-1",
        message_id="msg-1",
        parent_run_id="run-1",
        agent_class=object,
        llm_resolver=lambda _item: None,
        tool_resolver=lambda _item: [],
    )
    params.update(overrides)
    return SubagentHostContext(**params)


@pytest.fixture()
def service(monkeypatch):
    fake_redis = _FakeRedis()
    svc = SubagentControlService(redis_client=fake_redis)

    import internal.lib.runtime_context as runtime_context
    import internal.service.agent_task_executor as executor_module

    monkeypatch.setattr(runtime_context, "run_in_app_context", lambda fn: fn)
    monkeypatch.setattr(executor_module, "AgentTaskExecutor", _FakeExecutor)
    monkeypatch.setattr(threading, "Thread", _SyncThread)
    return svc


# ---------------------------------------------------------------------------
# 纯函数
# ---------------------------------------------------------------------------
def test_is_settled_only_terminal_statuses():
    for status in ("completed", "interrupted", "failed", "needs_attention"):
        assert is_settled(status) is True
    for status in ("accepted", "queued", "running", "idle", "", None):
        assert is_settled(status) is False


def test_wait_satisfied_modes():
    assert wait_satisfied(["completed", "running"], "all") is False
    assert wait_satisfied(["completed", "running"], "any") is True
    assert wait_satisfied(["completed", "failed"], "all") is True
    assert wait_satisfied([], "any") is False


def test_normalize_wait_timeout_tiers_and_clamp():
    assert normalize_wait_timeout(None) == scs.WAIT_TIMEOUT_LIGHT_MS
    assert normalize_wait_timeout(None, heavy=True) == scs.WAIT_TIMEOUT_HEAVY_MS
    assert normalize_wait_timeout(120_000) == 120_000
    assert normalize_wait_timeout(999_999) == scs.WAIT_TIMEOUT_MAX_MS
    assert normalize_wait_timeout(-1) == 0
    assert normalize_wait_timeout("bad") == scs.WAIT_TIMEOUT_LIGHT_MS


# ---------------------------------------------------------------------------
# spawn
# ---------------------------------------------------------------------------
def test_spawn_rejects_empty_prompt(service):
    result = service.spawn(_host(), prompt="   ")
    assert result["ok"] is False
    assert "prompt" in result["error"]


def test_spawn_rejects_unusable_host(service):
    result = service.spawn(_host(agent_class=None), prompt="做点事")
    assert result["ok"] is False


def test_spawn_runs_to_completed_and_lists_by_parent(service):
    created = service.spawn(_host(), prompt="把三份材料各自总结一句话", name="摘要")
    assert created["ok"] is True
    subagent_id = created["subagent_id"]

    snap = service.get(subagent_id)
    assert snap is not None
    assert snap.status == STATUS_COMPLETED
    assert snap.summary.startswith("子任务完成")
    assert snap.name == "摘要"
    assert snap.parent_run_id == "run-1"
    # 修订号随状态迁移单调递增（accepted → queued → running → completed）
    assert snap.revision >= 3

    other = service.spawn(_host(parent_run_id="run-2"), prompt="另一个任务")
    assert other["ok"] is True
    listed = service.list("run-1")
    assert [row["id"] for row in listed] == [subagent_id]
    assert len(service.list("run-2")) == 1


def _seed_running_snapshot(service, *, idle_seconds: float) -> SubagentSnapshot:
    now = time.time()
    snap = SubagentSnapshot(
        id="stale-1",
        parent_run_id="run-9",
        name="卡住的子代理",
        prompt="调研任务",
        status=STATUS_RUNNING,
        epoch="run-9",
        started_at=now - idle_seconds - 10,
        last_activity_at=now - idle_seconds,
        context={"account_id": "acc-1"},
    )
    service._save(snap)
    return snap


def test_list_marks_long_stalled_subagent_interrupted(service):
    """无进展超过自愈阈值 → interrupted，不再永远显示运行中。"""
    _seed_running_snapshot(service, idle_seconds=scs._STALE_RUNNING_SECONDS + 60)

    listed = service.list("run-9")

    assert listed[0]["status"] == STATUS_INTERRUPTED
    assert "无进展" in listed[0]["error"]
    assert service.get("stale-1").status == STATUS_INTERRUPTED


def test_reconcile_all_scans_and_interrupts_stale(service):
    _seed_running_snapshot(service, idle_seconds=scs._STALE_RUNNING_SECONDS + 60)

    result = service.reconcile_all()

    assert result["scanned"] == 1
    assert result["active_before"] == 1
    assert result["active_after"] == 0
    assert service.get("stale-1").status == STATUS_INTERRUPTED


def test_list_exposes_stalled_without_killing_short_idle(service):
    """短暂无进展只标 stalled（提示），不提前终止。"""
    _seed_running_snapshot(service, idle_seconds=scs._STALL_WARNING_SECONDS + 30)

    listed = service.list("run-9")

    assert listed[0]["status"] == STATUS_RUNNING
    assert listed[0]["stalled"] is True


def test_spawn_uses_custom_agent_identity_resolver(service):
    seen: list[str] = []

    def _identity(agent_id):
        seen.append(agent_id)
        return {"name": f"agent-{agent_id}"}

    host = _host(identity_resolver=_identity)
    created = service.spawn(host, prompt="用专业 Agent 做", agent_id="app-9")
    assert created["ok"] is True
    assert seen == ["app-9"]


# ---------------------------------------------------------------------------
# send
# ---------------------------------------------------------------------------
def test_send_enqueues_while_running_and_rejects_after_settle(service):
    created = service.spawn(_host(), prompt="长任务")
    subagent_id = created["subagent_id"]

    # 终态后无法催办
    rejected = service.send(subagent_id, "快点")
    assert rejected["ok"] is False
    assert STATUS_COMPLETED in rejected["error"]

    # 运行中可入队（admission=True / delivery=False）
    snap = service.get(subagent_id)
    snap.status = STATUS_RUNNING
    service._save(snap)
    accepted = service.send(subagent_id, "补充：只看 2026 年数据")
    assert accepted == {
        "ok": True,
        "accepted": True,
        "delivered": False,
        "status": STATUS_RUNNING,
    }
    assert service.get(subagent_id).inbox[-1]["text"].startswith("补充")


def test_merge_inbox_drains_and_counts_delivery(service):
    """催办消息必须被执行侧消费（并入 prompt 并清空 inbox）。"""
    sub_id = _seed(service, "queued", sub_id="sub-inbox")
    snap = service.get(sub_id)
    snap.inbox = [
        {"text": "请标注信息来源日期", "at": 0},
        {"text": "  ", "at": 0},
        {"text": "用中文输出", "at": 0},
    ]
    service._save(snap)

    merged = service._merge_inbox(sub_id, "原始任务描述")
    assert merged.startswith("原始任务描述")
    assert "请标注信息来源日期" in merged and "用中文输出" in merged
    after = service.get(sub_id)
    assert after.inbox == []
    assert after.delivered_count == 2
    # 已清空后再次合并不改写 prompt
    assert service._merge_inbox(sub_id, "原样") == "原样"


def test_send_rejects_missing_or_expired(service):
    assert service.send("nope", "hi")["ok"] is False
    created = service.spawn(_host(), prompt="x")
    snap = service.get(created["subagent_id"])
    snap.status = STATUS_RUNNING
    service._save(snap)
    assert service.send(created["subagent_id"], "  ")["ok"] is False


# ---------------------------------------------------------------------------
# wait
# ---------------------------------------------------------------------------
def _seed(service, status: str, *, parent: str = "run-w", sub_id: str | None = None) -> str:
    sid = sub_id or f"sub-{status}-{len(service.list(parent))}"
    service._save(
        SubagentSnapshot(
            id=sid,
            parent_run_id=parent,
            name=sid,
            prompt="p",
            status=status,
            epoch=parent,
        )
    )
    return sid


def test_wait_readonly_snapshot_when_timeout_zero(service):
    done = _seed(service, "completed")
    running = _seed(service, "running")

    result = service.wait([done, running], mode="all", timeout_ms=0)
    assert result["ok"] is True
    assert result["timed_out"] is True
    assert len(result["snapshots"]) == 2
    assert {s["id"] for s in result["snapshots"]} == {done, running}


def test_wait_any_returns_immediately_with_settled(service):
    done = _seed(service, "completed")
    running = _seed(service, "running")
    result = service.wait([running, done], mode="any", timeout_ms=0)
    assert result["timed_out"] is False


def test_wait_rejects_empty_and_duplicate_ids(service):
    assert service.wait([], timeout_ms=0)["ok"] is False
    dup = _seed(service, "running")
    assert service.wait([dup, dup], timeout_ms=0)["ok"] is False


def test_wait_reports_unknown_ids_as_missing_snapshots(service):
    result = service.wait(["ghost"], mode="any", timeout_ms=0)
    assert result["ok"] is True
    assert result["timed_out"] is True
    assert result["snapshots"] == []


# ---------------------------------------------------------------------------
# 挂起 → needs_attention → 复活
# ---------------------------------------------------------------------------
def test_extract_pending_approval_picks_latest_pending_confirmation():
    result = {
        "metadata": {
            "agent_thoughts": [
                {"event": "tool_confirmation_required", "confirmation_status": "confirmed"},
                {
                    "event": "tool_confirmation_required",
                    "confirmation_status": "pending",
                    "confirmation_id": "cf-1",
                    "tool": "os_terminal",
                    "tool_input": {"cmd": "dir"},
                },
            ]
        }
    }
    assert SubagentControlService._extract_pending_approval(result) == {
        "confirmation_id": "cf-1",
        "tool": "os_terminal",
        "tool_input": {"cmd": "dir"},
    }
    assert SubagentControlService._extract_pending_approval({"metadata": {}}) is None
    assert SubagentControlService._extract_pending_approval(None) is None


def test_spawn_suspended_tool_becomes_needs_attention(service, monkeypatch):
    monkeypatch.setattr(
        _FakeExecutor,
        "pending_thoughts",
        [
            {
                "event": "tool_confirmation_required",
                "confirmation_status": "pending",
                "confirmation_id": "cf-9",
                "tool": "os_terminal",
                "tool_input": {"cmd": "dir"},
            }
        ],
    )
    created = service.spawn(_host(), prompt="需要跑一条命令")
    snap = service.get(created["subagent_id"])
    assert snap.status == "needs_attention"
    assert snap.attention["kind"] == "approval"
    assert snap.attention["confirmation_id"] == "cf-9"
    # 挂起视为终态：wait 立刻返回，不误判完成
    waited = service.wait([snap.id], mode="all", timeout_ms=0)
    assert waited["timed_out"] is False


def test_resume_rejects_non_attention_status(service):
    created = service.spawn(_host(), prompt="正常完成")
    assert service.resume(created["subagent_id"])["ok"] is False
    assert service.resume("ghost")["ok"] is False


def test_spawn_emits_dispatch_and_agent_progress(service):
    """子代理进度必须变成 agent_progress 事件（前端子代理卡据此实时渲染）。"""
    thoughts: list = []
    host = _host(
        event_emitter=thoughts.append,
        message_id="ac482cca-0c61-4145-be39-ced6d31fc68b",
        parent_run_id="conv-1",
    )
    created = service.spawn(host, prompt="并行整理材料", name="并行A")
    assert created["ok"] is True

    progresses = [
        (thought.tool_input or {}).get("progress") or {}
        for thought in thoughts
        if str(getattr(thought, "event", "")) in ("agent_progress", "QueueEvent.AGENT_PROGRESS")
        or getattr(getattr(thought, "event", None), "value", "") == "agent_progress"
    ]
    stages = [str(item.get("stage") or "") for item in progresses]
    assert "dispatch" in stages, stages
    assert "agent" in stages, stages
    # 子代理卡状态最终为 success（完成）
    assert "success" in [str(item.get("status") or "") for item in progresses]
    # 事件都带 agent_id（否则前端会当成主智能体步骤串台）
    assert all(
        str(item.get("agent_id") or "") == created["subagent_id"]
        for item in progresses
        if str(item.get("stage") or "") == "agent"
    )


def test_account_index_returns_only_active_and_isolates_accounts(service):
    host = _host(message_id="ac482cca-0c61-4145-be39-ced6d31fc68b")
    first = service.spawn(host, prompt="并行A")
    assert first["ok"] is True
    # 已完成（fake 执行器立即返回）→ 账号级活跃列表为空
    assert service.list_for_account("acc-1") == []

    snap = service.get(first["subagent_id"])
    snap.status = "running"
    service._save(snap)
    rows = service.list_for_account("acc-1")
    assert [row["id"] for row in rows] == [first["subagent_id"]]
    assert rows[0]["context"]["conversation_id"] == "conv-1"
    # 其他账号隔离
    assert service.list_for_account("acc-2") == []
    # 空账号直接返回空（不得把所有账号的子代理都倒出来）
    assert service.list_for_account("") == []


def test_cancel_marks_interrupted(service):
    sub_id = _seed(service, "running", sub_id="sub-cancel")
    result = service.cancel(sub_id)
    assert result == {"ok": True, "status": "interrupted"}
    assert service.get(sub_id).status == "interrupted"
    assert service.is_cancelled(sub_id) is True
    # 已终止不可复活；不存在返回错误
    assert service.resume(sub_id)["ok"] is False
    assert service.cancel("ghost")["ok"] is False


def test_cancelled_subagent_is_not_reactivated_by_late_execution(service, monkeypatch):
    """派单后立刻终止：后台执行线程晚到也不得把状态推回 queued/running/completed。"""
    import internal.service.subagent_control_service as scs

    executed: list[str] = []

    class _TrackingExecutor:
        def __init__(self, **kwargs):
            pass

        def execute(self, item):
            executed.append(str(item.task_id))
            return {"answer": "不该被执行"}

    monkeypatch.setattr(
        "internal.service.agent_task_executor.AgentTaskExecutor", _TrackingExecutor
    )
    sub_id = _seed(service, "interrupted", sub_id="sub-cancel-race")
    host = _host(message_id="ac482cca-0c61-4145-be39-ced6d31fc68b")
    service._execute_subagent(sub_id, host, "任务", "")
    snap = service.get(sub_id)
    assert snap.status == "interrupted"
    assert executed == []


def test_settled_status_cannot_be_pushed_back(service):
    """终态保护：cancel 之后执行线程晚到的 running/queued 事件不得改状态。"""
    sub_id = _seed(service, "interrupted", sub_id="sub-settled")
    snap = service.get(sub_id)
    snap.error = "用户终止"
    service._save(snap)

    # 晚到事件（模拟 _emit 的工具回调）
    kept = service._transition(sub_id, status="running")
    assert kept.status == "interrupted"
    assert kept.error == "用户终止"
    # 显式复活放行
    revived = service._transition(sub_id, status="queued", allow_revive=True)
    assert revived.status == "queued"


def test_cancel_on_settled_is_idempotent(service):
    done = _seed(service, "completed", sub_id="sub-done")
    result = service.cancel(done)
    assert result == {"ok": True, "status": "completed"}


def test_resume_rebuilds_host_and_completes(service, monkeypatch):
    sub_id = _seed(service, "needs_attention", sub_id="sub-attn")
    snap = service.get(sub_id)
    snap.context = {
        "account_id": "acc-1",
        "conversation_id": "conv-1",
        "message_id": "msg-1",
        "invoke_from": "assistant_agent",
    }
    # 带 attention 的挂起态：复活后必须清空，卡片不能继续挂着「等你确认」
    snap.attention = {"kind": "approval", "confirmation_id": "cf-x", "tool": "os_terminal"}
    service._save(snap)

    seen: dict = {}

    def _fake_rebuild(self, snap, *, pre_authorized_tools=None):
        seen["pre_authorized_tools"] = list(pre_authorized_tools or [])
        return _host()

    monkeypatch.setattr(SubagentControlService, "_rebuild_host", _fake_rebuild)

    result = service.resume(sub_id, pre_authorized_tools=["os_terminal"])
    assert result == {
        "ok": True,
        "subagent_id": sub_id,
        "status": "queued",
        "resumed": True,
    }
    assert seen["pre_authorized_tools"] == ["os_terminal"]
    revived = service.get(sub_id)
    assert revived.status == STATUS_COMPLETED
    assert revived.attention is None
