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

    def group_by(self, *_args, **_kwargs):
        return self

    def having(self, *_args, **_kwargs):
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

    def query(self, *_args):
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
    service = _service([_QueryStub(first=None), _QueryStub(rows=[])])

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


# ── 能力指纹与去重 ───────────────────────────────────────────────


def test_fingerprint_normalizes_capabilities_and_task_types():
    from internal.service.agent_creation_proposal_service import build_capability_fingerprint

    fp = build_capability_fingerprint(
        {
            "agent_metadata": {
                "capabilities": ["Data_Analysis", "report", "report"],
                "task_types": ["Export", "export"],
            },
            "tools": [{"tool": {"name": "search"}}, {"name": "web_fetch"}],
            "preset_prompt": "你是报表专家",
        }
    )

    assert fp["capabilities"] == ["data_analysis", "report"]
    assert fp["task_types"] == ["export"]
    assert fp["tools"] == ["search", "web_fetch"]
    assert len(fp["prompt_hash"]) == 16


def test_similarity_uses_weighted_jaccard():
    from internal.service.agent_creation_proposal_service import capability_similarity

    left = {"capabilities": ["data"], "task_types": ["export"]}
    right = {"capabilities": ["data"], "task_types": ["export"]}
    assert capability_similarity(left, right) == 1.0
    assert capability_similarity(left, {"capabilities": [], "task_types": []}) == 0.0
    partial = capability_similarity(
        {"capabilities": ["data", "report"], "task_types": ["export"]},
        {"capabilities": ["data"], "task_types": ["export"]},
    )
    assert 0 < partial < 1


def test_create_proposal_marks_duplicate_when_similarity_high():
    app = SimpleNamespace(
        id=uuid4(),
        name="既有报表助手",
        normalized_agent_metadata={"capabilities": ["data_analysis"], "task_types": ["export"]},
    )
    service = _service([_QueryStub(first=None), _QueryStub(rows=[app])])

    proposal = service.create_proposal(
        requirement="需要一个报表导出 Agent",
        draft_config={
            "preset_prompt": "x",
            "agent_metadata": {"capabilities": ["data_analysis"], "task_types": ["export"]},
        },
    )

    assert proposal.similar_agents[0]["app_id"] == str(app.id)
    assert proposal.draft_config["suggest_improve_existing"]["name"] == "既有报表助手"


def test_create_proposal_keeps_new_when_no_similar_agent():
    service = _service([_QueryStub(first=None), _QueryStub(rows=[])])

    proposal = service.create_proposal(requirement="全新能力", draft_config={"name": "X"})

    assert proposal.similar_agents == []
    assert "suggest_improve_existing" not in proposal.draft_config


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


# ── 指挥官提案工具 ───────────────────────────────────────────────


def test_propose_agent_creation_tool_submits_proposal(monkeypatch):
    from internal.service.agent_creation_proposal_service import (
        AgentCreationProposalService,
    )
    from internal.service.assistant_agent_service import AssistantAgentService

    captured = {}

    def _create(_self, **kwargs):
        captured.update(kwargs)
        return SimpleNamespace(id="proposal-1")

    monkeypatch.setattr(AgentCreationProposalService, "create_proposal", _create)

    service = AssistantAgentService.__new__(AssistantAgentService)
    service.db = object()
    tool = service.convert_propose_agent_creation_to_tool(uuid4())
    result = tool.invoke(
        {
            "requirement": "把销售数据导出为 xlsx",
            "agent_name": "报表助手",
            "capabilities": "data_analysis, report",
        }
    )

    assert "proposal-1" in result
    assert captured["draft_config"]["agent_metadata"]["capabilities"] == [
        "data_analysis",
        "report",
    ]
    assert captured["draft_config"]["name"] == "报表助手"


# ── 失败聚类自动提案 ─────────────────────────────────────────────


def test_propose_from_failure_clusters_creates_proposal():
    row = SimpleNamespace(task_signature="导出销售报表", cnt=4, category="data")
    service = _service([
        _QueryStub(rows=[row]),   # 聚类查询
        _QueryStub(first=None),   # 同需求 pending 检查
        _QueryStub(first=None),   # create_proposal 去重
        _QueryStub(rows=[]),      # 相似 Agent 检索
    ])

    result = service.propose_from_failure_clusters(account_id=str(uuid4()))

    assert result == {"clusters": 1, "proposals": 1}
    created = [item for item in service.db.session.added if isinstance(item, AgentCreationProposal)]
    assert len(created) == 1
    assert "导出销售报表" in created[0].requirement
    assert created[0].draft_config["agent_metadata"]["capabilities"] == ["data"]


def test_propose_from_failure_clusters_skips_existing_pending():
    row = SimpleNamespace(task_signature="导出销售报表", cnt=4, category="data")
    service = _service([
        _QueryStub(rows=[row]),
        _QueryStub(first=object()),  # 已有 pending 提案
    ])

    result = service.propose_from_failure_clusters(account_id=str(uuid4()))

    assert result == {"clusters": 1, "proposals": 0}
    assert service.db.session.added == []


def test_propose_from_failure_clusters_returns_zero_without_rows():
    service = _service([_QueryStub(rows=[])])

    assert service.propose_from_failure_clusters(account_id=str(uuid4())) == {
        "clusters": 0,
        "proposals": 0,
    }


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
