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


def test_approve_forwards_full_extra_config(monkeypatch):
    proposal = _proposal(
        draft_config={
            "name": "报表助手",
            "preset_prompt": "你是报表专家",
            "tools": [],
            "skills": [{"id": "skill-1"}],
            "retrieval_config": {"k": 6},
            "long_term_memory": {"enable": True},
        }
    )
    service = _service([_QueryStub(first=proposal)])
    created = {}

    class _AppService:
        def create_and_publish_platform_agent(self, **kwargs):
            created.update(kwargs)
            return SimpleNamespace(id=uuid4())

    monkeypatch.setattr(service, "_app_service", lambda: _AppService())
    _restore_audit(monkeypatch)

    service.approve(proposal.id, admin_user_id=uuid4(), comment="ok")

    extra = created.get("extra_config") or {}
    assert extra["skills"] == [{"id": "skill-1"}]
    assert extra["retrieval_config"] == {"k": 6}
    assert extra["long_term_memory"] == {"enable": True}
    assert "preset_prompt" not in extra
    assert "tools" not in extra


def test_approve_derives_name_from_requirement_when_draft_has_no_name(monkeypatch):
    """draft_config 无 name 时用 requirement 派生，而不是落「未命名 Agent」。

    真实故障（2026-11-30 生产实测，超管 E 报告）：提案 ee216d14 的 draft_config
    只有 prompt/tools/model_config/description，没有 name → 兜底成「未命名 Agent」
    → 该 App 已 published 进路由池，但管理端列表里一排「未命名 Agent」无法分辨。

    模型生成的 draft 常常不带 name，占位符对管理员毫无信息量；用「用户原始诉求」
    截断派生虽然不完美，但至少能看出这是什么 App。
    """
    proposal = _proposal(
        draft_config={"preset_prompt": "你是报表专家"},  # 故意不带 name
        requirement="每周帮我把客户名单整理成可发给财务的报表并导出 Excel",
    )
    service = _service([_QueryStub(first=proposal)])
    created = {}

    class _AppService:
        def create_and_publish_platform_agent(self, **kwargs):
            created.update(kwargs)
            return SimpleNamespace(id=uuid4())

    monkeypatch.setattr(service, "_app_service", lambda: _AppService())
    _restore_audit(monkeypatch)

    service.approve(proposal.id, admin_user_id=uuid4(), comment="ok")

    assert created["name"] != "未命名 Agent", "不得落占位符名"
    assert created["name"].startswith("每周帮我把客户名单整理成"), (
        f"应从 requirement 派生，实际：{created['name']}"
    )
    assert len(created["name"]) <= 255


def test_approve_keeps_explicit_draft_name(monkeypatch):
    """draft 里有 name 时原样使用（不覆盖模型的命名）。"""
    proposal = _proposal(draft_config={"name": "客户报表助手", "preset_prompt": "x"})
    service = _service([_QueryStub(first=proposal)])
    created = {}

    class _AppService:
        def create_and_publish_platform_agent(self, **kwargs):
            created.update(kwargs)
            return SimpleNamespace(id=uuid4())

    monkeypatch.setattr(service, "_app_service", lambda: _AppService())
    _restore_audit(monkeypatch)

    service.approve(proposal.id, admin_user_id=uuid4(), comment="ok")

    assert created["name"] == "客户报表助手"
