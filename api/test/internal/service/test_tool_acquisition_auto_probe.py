"""工具自动进化 × 开源探测的**自动化**测试。

用户决策（2026-11-23）：探测不能靠人工点按钮，必须跟着自进化流程自动执行：
- 缺口候选收集时自动探测开源包（L1.5），本地候选优先于远端目录候选；
- 用户当场「申请补充工具」时立即探测并起草提案（不等每日聚合）；
- 探到的本地包走自动定档（B 档：自动通过 + 观察期），不需要人工配置目录项。
"""
from __future__ import annotations

from types import SimpleNamespace

from internal.service import tool_acquisition_service as module
from internal.service.tool_acquisition_service import (
    TIER_AUTO_OBSERVE,
    ToolAcquisitionService,
)


class _FakeSession:
    def __init__(self):
        self.added = []
        self.committed = 0

    def add(self, obj):
        self.added.append(obj)

    def commit(self):
        self.committed += 1


def _service() -> ToolAcquisitionService:
    service = ToolAcquisitionService(session=_FakeSession())
    # 隔离 DB：候选收集只保留开源探测这一路
    service._search_local_disabled = lambda _keywords: []
    service._search_catalog = lambda _keywords: []
    return service


def _package_decision(
    identifier="@modelcontextprotocol/server-ocr",
    kind="npm",
    repository="https://github.com/modelcontextprotocol/servers",
):
    return {
        "policy": "local",
        "transport": "stdio",
        "command": "npx",
        "args": ["-y", identifier],
        "url": "",
        "package": {
            "identifier": identifier,
            "kind": kind,
            "version": "1.0.0",
            "runtime": "npx" if kind == "npm" else "uvx",
        },
        "source_url": repository,
        "reason": "npm 包可用 → 本地收录",
        "candidates": [
            {
                "identifier": identifier,
                "kind": kind,
                "version": "1.0.0",
                "repository": repository,
                "description": "MCP server for OCR",
                "exists": True,
            }
        ],
    }


def test_search_candidates_should_auto_probe_open_source(monkeypatch):
    """候选收集自动探测：无需人工触发，带英文关键词就查 npm/PyPI。"""
    calls = []

    def _fake_resolve(self, payload):
        calls.append(payload)
        return _package_decision()

    monkeypatch.setattr(module, "McpSourceResolver", None, raising=False)
    monkeypatch.setattr(
        "internal.service.mcp_source_resolver.McpSourceResolver.resolve",
        _fake_resolve,
    )

    service = _service()
    candidates = service._search_candidates("需要 OCR 识别图片文字能力")

    assert calls, "应自动探测开源包"
    local = [c for c in candidates if c.get("action") == "install_local_package"]
    assert local, f"未产出本地收录候选: {candidates}"
    candidate = local[0]
    assert candidate["source"] == "open_source"
    assert candidate["package"]["identifier"] == "@modelcontextprotocol/server-ocr"
    assert candidate["risk_hints"]["local_execution"] is True
    assert candidate["preferred_policy"] == "local"


def test_open_source_candidate_should_be_auto_tier_b(monkeypatch):
    """本地包 → B 档（自动通过 + 观察期），不需要人工审批。"""
    monkeypatch.setattr(
        "internal.service.mcp_source_resolver.McpSourceResolver.resolve",
        lambda self, payload: _package_decision(),
    )
    service = _service()
    candidate = service._search_candidates("需要 OCR 识别能力")[0]

    tier, risk, reason = service.assess_tier(candidate)

    assert tier == TIER_AUTO_OBSERVE
    assert risk == "medium"
    assert "观察期" in reason


def test_candidate_requiring_credentials_should_not_auto_install(monkeypatch):
    """描述里要 API Key 的包不能自动装（转人工确认凭据）。"""
    decision = _package_decision()
    decision["candidates"][0]["description"] = "MCP server for OCR (requires api key)"
    monkeypatch.setattr(
        "internal.service.mcp_source_resolver.McpSourceResolver.resolve",
        lambda self, payload: decision,
    )
    service = _service()
    candidate = service._search_candidates("需要 OCR 识别能力")[0]

    tier, _risk, reason = service.assess_tier(candidate)

    assert candidate["risk_hints"]["requires_credentials"] is True
    assert tier != TIER_AUTO_OBSERVE
    assert "凭证" in reason


def test_record_gap_with_auto_probe_should_draft_proposal_immediately():
    """用户当场申请补充工具：记录缺口后立即起草提案（自动探测），不等每日任务。"""
    service = ToolAcquisitionService(session=_FakeSession())
    drafts = []

    def _fake_create(**kwargs):
        drafts.append(kwargs)
        return {"status": "auto_approved"}

    service.create_proposal = _fake_create

    service.record_gap(
        capability_descriptor="需要 OCR 识别图片文字",
        source="request_more_tools_miss",
        auto_probe=True,
    )

    assert drafts, "auto_probe=True 应立即起草提案"
    assert drafts[0]["auto_decide"] is True
    assert "OCR" in drafts[0]["gap_descriptor"]


def test_record_gap_without_auto_probe_should_only_record():
    service = ToolAcquisitionService(session=_FakeSession())
    drafts = []
    service.create_proposal = lambda **kwargs: drafts.append(kwargs)

    service.record_gap(capability_descriptor="需要 OCR 识别图片文字", source="episode")

    assert drafts == []


def test_apply_should_route_install_local_package(monkeypatch):
    """apply 分发：开源包候选走本地安装分支（不是目录安装、也不是自建）。"""
    service = ToolAcquisitionService(session=_FakeSession())
    called = []
    service._install_local_package = lambda proposal, candidate: called.append(candidate)
    proposal = SimpleNamespace(
        status="approved",
        selected_candidate={"action": "install_local_package"},
        recommended_action="install_local_package",
        approval_tier="B",
        review_comment="",
        installed_source_type="",
        installed_provider_id="",
        installed_tool_id="",
        observation_until=None,
        applied_at=None,
    )
    service._get_or_raise = lambda _pid: proposal
    service._serialize = lambda _p: {"status": proposal.status}
    service._audit = lambda *args, **kwargs: None

    service.apply("any-id")

    assert called and called[0]["action"] == "install_local_package"


def test_open_source_candidates_should_prefer_official_scope(monkeypatch):
    """同名社区包很多：官方 @modelcontextprotocol/ 必须排在前面（自动装错实现风险）。"""
    community = {
        "identifier": "community-thinking-mcp",
        "kind": "npm",
        "version": "9.9.9",
        "repository": "https://github.com/community/thinking-mcp",
        "description": "MCP thinking tool",
        "exists": True,
    }
    official = {
        "identifier": "@modelcontextprotocol/server-sequential-thinking",
        "kind": "npm",
        "version": "2.2.0",
        "repository": "https://github.com/modelcontextprotocol/servers",
        "description": "MCP server for sequential thinking",
        "exists": True,
    }
    decision = _package_decision()
    decision["candidates"] = [community, official]  # 社区包排在前面
    monkeypatch.setattr(
        "internal.service.mcp_source_resolver.McpSourceResolver.resolve",
        lambda self, payload: decision,
    )

    candidate = _service()._search_candidates("需要 sequential thinking 能力")[0]

    assert candidate["package"]["identifier"].startswith("@modelcontextprotocol/")


def test_unverified_package_without_repository_should_require_manual(monkeypatch):
    """无仓库的开源包来源不可核验：转人工，不自动安装。"""
    decision = _package_decision()
    decision["candidates"][0]["repository"] = ""
    monkeypatch.setattr(
        "internal.service.mcp_source_resolver.McpSourceResolver.resolve",
        lambda self, payload: decision,
    )
    service = _service()
    candidate = service._search_candidates("需要 OCR 识别能力")[0]

    tier, _risk, reason = service.assess_tier(candidate)

    assert candidate["risk_hints"]["unverified_source"] is True
    assert tier != TIER_AUTO_OBSERVE
    assert "核验" in reason


def test_community_package_with_repository_should_require_manual(monkeypatch):
    """社区包即使有仓库也不自动装：自动只留给官方 scope / 官方仓库。"""
    decision = _package_decision(
        identifier="community-ocr-mcp",
        repository="https://github.com/community/ocr-mcp",
    )
    monkeypatch.setattr(
        "internal.service.mcp_source_resolver.McpSourceResolver.resolve",
        lambda self, payload: decision,
    )
    service = _service()
    candidate = service._search_candidates("需要 OCR 识别能力")[0]

    tier, _risk, reason = service.assess_tier(candidate)

    assert candidate["risk_hints"]["trusted_source"] is False
    assert tier != TIER_AUTO_OBSERVE
    assert "人工确认" in reason
