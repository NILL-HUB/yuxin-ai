"""工具获取：魔搭按需检索（MCP + Skills）与装配定档单测。"""

from __future__ import annotations

from internal.service import external_tool_search_service as ext_mod
from internal.service import tool_catalog_service as cat_mod
from internal.service.tool_acquisition_service import (
    TIER_MANUAL,
    ToolAcquisitionService,
)


class _FakeQuery:
    def filter(self, *args, **kwargs):
        return self

    def one_or_none(self):
        return None


class _FakeSession:
    def add(self, obj):
        pass

    def commit(self):
        pass

    def query(self, *args, **kwargs):
        return _FakeQuery()


def _service() -> ToolAcquisitionService:
    return ToolAcquisitionService(session=_FakeSession())


def test_catalog_candidate_skill_should_use_install_skill():
    candidate = ToolAcquisitionService._catalog_candidate(
        {
            "id": "c1",
            "kind": "skill",
            "external_id": "modelscope:skill:iic/fun-denoise",
            "title": "音频降噪",
            "description": "智能音频降噪",
            "transport_kind": "skill",
            "transport_spec": {"git_url": "https://example.git"},
            "repository_url": "",
            "risk_hints": {},
        }
    )

    assert candidate["action"] == "install_skill"
    assert candidate["kind"] == "skill"
    assert candidate["catalog_id"] == "c1"


def test_catalog_candidate_mcp_should_keep_install_mcp():
    candidate = ToolAcquisitionService._catalog_candidate(
        {
            "id": "c2",
            "kind": "mcp",
            "external_id": "modelscope:mcp:1",
            "title": "Fetch",
            "transport_kind": "remote",
            "transport_spec": {"remotes": [{"type": "streamable_http", "url": "https://x"}]},
            "risk_hints": {},
        }
    )

    assert candidate["action"] == "install_mcp"
    assert candidate["risk_hints"]["local_execution"] is False


def test_assess_tier_skill_should_require_manual():
    tier, _risk, reason = _service().assess_tier(
        {
            "kind": "skill",
            "action": "install_skill",
            "source": "catalog",
            "transport_kind": "skill",
            "risk_hints": {},
        }
    )

    assert tier == TIER_MANUAL
    assert "Skill" in reason


def test_search_modelscope_should_import_mcp_and_skill(monkeypatch):
    calls: list[tuple[str, str]] = []

    def _fake_search(self, *, kind, query, page=1, page_size=10):
        calls.append((kind, query))
        return [
            {
                "source": "modelscope",
                "kind": kind,
                "external_id": f"modelscope:{kind}:x",
                "name": "x",
                "title": f"{kind}-title",
                "description": "d",
                "transport_kind": "remote" if kind == "mcp" else "skill",
                "transport_spec": (
                    {"remotes": [{"type": "streamable_http", "url": "https://x"}]}
                    if kind == "mcp"
                    else {"git_url": "https://example.git"}
                ),
                "risk_hints": {},
            }
        ]

    def _fake_import(self, entries, status="discovered"):
        return [
            {
                "id": f"cat-{entry['kind']}",
                "kind": entry["kind"],
                "external_id": entry["external_id"],
                "title": entry["title"],
                "description": entry["description"],
                "transport_kind": entry["transport_kind"],
                "transport_spec": entry["transport_spec"],
                "repository_url": "",
                "risk_hints": entry["risk_hints"],
            }
            for entry in entries
        ]

    monkeypatch.setattr(ext_mod.ExternalToolSearchService, "search", _fake_search)
    monkeypatch.setattr(cat_mod.ToolCatalogService, "import_entries", _fake_import)

    candidates = _service()._search_modelscope(["音频", "降噪"])

    assert [item["action"] for item in candidates] == ["install_mcp", "install_skill"]
    assert calls == [("mcp", "音频 降噪"), ("skill", "音频 降噪")]
    assert candidates[1]["kind"] == "skill"
    assert candidates[1]["catalog_id"] == "cat-skill"


def test_prioritize_catalog_should_put_preferred_first():
    candidates = [
        {"source": "open_source", "action": "install_local_package", "title": "pkg"},
        {
            "source": "catalog",
            "action": "install_mcp",
            "catalog_id": "c-1",
            "title": "dir",
        },
    ]

    result = _service()._prioritize_catalog(candidates, "c-1")

    assert result[0]["catalog_id"] == "c-1"
    assert len(result) == 2


def test_prioritize_catalog_unknown_id_should_keep_order():
    candidates = [{"source": "open_source", "title": "pkg"}]

    result = _service()._prioritize_catalog(candidates, "missing")

    assert result == candidates
