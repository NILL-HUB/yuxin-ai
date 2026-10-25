"""Agent 创建提案：去重 / 审批自动创建 / 驳回 / 失败回滚 / 权限映射。"""
from contextlib import contextmanager
from types import SimpleNamespace
from uuid import uuid4

import pytest

from internal.exception import ValidateErrorException
from internal.model import AgentCreationProposal
from internal.service.agent_creation_proposal_service import (
    AgentCreationProposalService,
)


class _QueryStub:
    def __init__(self, *, first=None, rows=None, count=0):
        self._first = first
        self._rows = rows or []
        self._count = count

    def filter(self, *_args, **_kwargs):
        return self

    def order_by(self, *_args, **_kwargs):
        return self

    def offset(self, *_args, **_kwargs):
        return self

    def limit(self, *_args, **_kwargs):
        return self

    def first(self):
        return self._first

    def get(self, _pk):
        return self._first

    def all(self):
        return self._rows

    def count(self):
        return self._count


class _SessionStub:
    def __init__(self, results):
        self._results = list(results)
        self.added = []

    def query(self, _model):
        return self._results.pop(0)

    def add(self, instance):
        self.added.append(instance)


@contextmanager
def _auto_commit():
    yield


def _service(results):
    db = SimpleNamespace(session=_SessionStub(results), auto_commit=lambda: _auto_commit())
    return AgentCreationProposalService(db)


def _proposal(**kwargs):
    proposal = AgentCreationProposal()
    proposal.id = uuid4()
    proposal.status = "pending"
    proposal.proposer_agent = "conductor"
    proposal.account_id = None
    proposal.requirement = "需要一个报表导出 Agent"
    proposal.capability_fingerprint = {}
    proposal.similar_agents = []
    proposal.draft_config = {"name": "报表助手", "preset_prompt": "你是报表专家"}
    proposal.created_app_id = None
    proposal.reviewed_by = None
    proposal.review_comment = ""
    proposal.reviewed_at = None
    proposal.failure_reason = ""
    proposal.created_at = None
    for key, value in kwargs.items():
        setattr(proposal, key, value)
    return proposal


def _restore_audit(monkeypatch):
    monkeypatch.setattr(
        "internal.service.audit_log_service.AuditLogService.record",
        lambda _self, **_kwargs: None,
    )


# ── 创建提案 ─────────────────────────────────────────────────────


def test_create_proposal_reuses_pending_with_same_requirement():
    existing = _proposal()
    service = _service([_QueryStub(first=existing)])

    result = service.create_proposal(requirement="需要一个报表导出 Agent")

    assert result is existing


def test_create_proposal_inserts_new_pending():
    service = _service([_QueryStub(first=None)])

    result = service.create_proposal(
        requirement="需要一个翻译 Agent", draft_config={"name": "翻译助手"}
    )

    assert result.status == "pending"
    assert result.proposer_agent == "conductor"
    assert result.draft_config == {"name": "翻译助手"}


def test_create_proposal_rejects_empty_requirement():
    service = _service([])

    with pytest.raises(ValidateErrorException):
        service.create_proposal(requirement="   ")


# ── 审批 ────────────────────────────────────────────────────────


def test_approve_creates_and_publishes_platform_agent(monkeypatch):
    proposal = _proposal()
    service = _service([_QueryStub(first=proposal)])
    created = {}

    class _AppService:
        def create_and_publish_platform_agent(self, **kwargs):
            created.update(kwargs)
            return SimpleNamespace(id=uuid4())

    monkeypatch.setattr(service, "_app_service", lambda: _AppService())
    _restore_audit(monkeypatch)

    result = service.approve(proposal.id, admin_user_id=uuid4(), comment="ok")

    assert result["status"] == "created"
    assert proposal.status == "created"
    assert proposal.created_app_id is not None
    assert created["name"] == "报表助手"
    assert created["preset_prompt"] == "你是报表专家"


def test_approve_rejects_non_pending_proposal():
    proposal = _proposal(status="rejected")
    service = _service([_QueryStub(first=proposal)])

    with pytest.raises(ValidateErrorException):
        service.approve(proposal.id)


def test_approve_marks_failed_when_creation_raises(monkeypatch):
    proposal = _proposal()
    service = _service([_QueryStub(first=proposal)])

    class _AppService:
        def create_and_publish_platform_agent(self, **_kwargs):
            raise RuntimeError("publish boom")

    monkeypatch.setattr(service, "_app_service", lambda: _AppService())
    _restore_audit(monkeypatch)

    with pytest.raises(RuntimeError):
        service.approve(proposal.id)

    assert proposal.status == "failed"
    assert "publish boom" in proposal.failure_reason


def test_approve_is_idempotent_when_already_created(monkeypatch):
    app_id = uuid4()
    proposal = _proposal(status="created", created_app_id=app_id)
    service = _service([_QueryStub(first=proposal)])

    result = service.approve(proposal.id)

    assert result == {"proposal_id": str(proposal.id), "status": "created", "app_id": str(app_id)}


def test_reject_sets_status_and_comment(monkeypatch):
    proposal = _proposal()
    service = _service([_QueryStub(first=proposal)])
    _restore_audit(monkeypatch)

    result = service.reject(proposal.id, admin_user_id=uuid4(), comment="重复能力")

    assert result["status"] == "rejected"
    assert proposal.status == "rejected"
    assert proposal.review_comment == "重复能力"


# ── 权限映射 ─────────────────────────────────────────────────────


def test_agent_proposal_permission_mapping():
    from app.http.support import _admin_route_permission

    assert _admin_route_permission("GET", "/admin/agent-proposals") == "app:read"
    assert _admin_route_permission("POST", "/admin/agent-proposals") == "app:create"
    assert (
        _admin_route_permission("POST", "/admin/agent-proposals/x/approve")
        == "app:update"
    )
    assert (
        _admin_route_permission("POST", "/admin/agent-proposals/x/reject")
        == "app:update"
    )
