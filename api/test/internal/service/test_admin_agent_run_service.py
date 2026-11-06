"""管理端 Agent 运行记录服务测试。

运行台账是工作台「运行与审计」的唯一事实源：chat / invoke / schedule 都必须
在入口写 running、在终态写 success/failed/drafted。这里用轻量 session 替身
覆盖状态机与耗时/token 写入，避免触库。
"""
from types import SimpleNamespace
from uuid import uuid4

from internal.service.admin_agent_run_service import (
    RUN_STATUS_DRAFTED,
    RUN_STATUS_FAILED,
    RUN_STATUS_RUNNING,
    RUN_STATUS_SUCCESS,
    AdminAgentRunService,
)


class _AutoCommit:
    def __init__(self, session):
        self._session = session

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self._session.commit()
        return False


class _SessionStub:
    def __init__(self):
        self.added = []
        self.commits = 0

    def add(self, obj):
        if obj not in self.added:
            self.added.append(obj)

    def commit(self):
        self.commits += 1

    def rollback(self):
        pass


def _service():
    session = _SessionStub()
    db = SimpleNamespace(session=session, auto_commit=lambda: _AutoCommit(session))
    return AdminAgentRunService(db=db), session


def test_start_creates_running_record_with_scope():
    service, session = _service()
    admin_user_id = uuid4()
    agent_id = uuid4()
    run = service.start(
        agent_id=agent_id,
        admin_user_id=admin_user_id,
        trigger="invoke",
        summary={"board": "app", "action": "list"},
    )
    assert run.status == RUN_STATUS_RUNNING
    assert run.admin_user_id == admin_user_id
    assert run.agent_id == agent_id
    assert run.trigger == "invoke"
    assert run.summary == {"board": "app", "action": "list"}
    assert run in session.added
    assert session.commits == 1


def test_finish_writes_terminal_state_duration_and_tokens():
    service, _ = _service()
    run = service.start(
        agent_id=uuid4(), admin_user_id=uuid4(), trigger="chat"
    )
    service.finish(
        run,
        status=RUN_STATUS_SUCCESS,
        tokens=1250,
        summary={"tools": 0, "answer_chars": 2},
    )
    assert run.status == RUN_STATUS_SUCCESS
    assert run.tokens == 1250
    assert run.finished_at is not None
    assert run.duration_ms is not None
    assert run.duration_ms >= 0
    assert run.summary == {"tools": 0, "answer_chars": 2}


def test_finish_failed_keeps_error_code_and_message():
    service, _ = _service()
    run = service.start(agent_id=uuid4(), admin_user_id=uuid4(), trigger="schedule")
    service.finish(
        run,
        status=RUN_STATUS_FAILED,
        error_code="PermissionError",
        error_message="Agent 无权限执行 app.list",
    )
    assert run.status == RUN_STATUS_FAILED
    assert run.error_code == "PermissionError"
    assert run.error_message == "Agent 无权限执行 app.list"


def test_finish_accepts_drafted_status():
    """supervised 写动作不是失败：必须保留 drafted 终态供工作台区分。"""
    service, _ = _service()
    run = service.start(agent_id=uuid4(), admin_user_id=uuid4(), trigger="invoke")
    service.finish(run, status=RUN_STATUS_DRAFTED, summary={"draft_id": "d1"})
    assert run.status == RUN_STATUS_DRAFTED


def test_finish_rejects_running_as_terminal_state():
    """终态只能 success/failed/drafted，防止把 running 误写回。"""
    service, _ = _service()
    run = service.start(agent_id=uuid4(), admin_user_id=uuid4(), trigger="chat")
    try:
        service.finish(run, status=RUN_STATUS_RUNNING)
    except ValueError as exc:
        assert "非法运行终态" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("running 不应被接受为终态")
