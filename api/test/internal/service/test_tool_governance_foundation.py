"""工具治理地基的纯逻辑单测（不依赖 DB）。

覆盖：
- 候选工具身份注入（tool_id 单一入口）
- 可达性门禁（SCF 未部署不收集）
- MCP 工具级输入/风险推断
- 能力缺口归一化、关键词提取、字面防重
- 审批档位规则（A/B/C/D）
- 统计健康度判定
"""

from types import SimpleNamespace
from uuid import uuid4

from internal.entity.tool_inventory_entity import DEFAULT_TOOL_METADATA, normalize_tool_metadata
from internal.service.tool_acquisition_service import (
    TIER_AUTO,
    TIER_AUTO_OBSERVE,
    TIER_DENY,
    TIER_MANUAL,
    ToolAcquisitionService,
    extract_keywords,
    normalize_gap_key,
    _bigram_overlap,
)
from internal.service.tool_inventory_service import (
    ToolCandidateCollector,
    _mcp_inputs,
    _mcp_risk_level,
)
from internal.service.tool_usage_service import ToolUsageService


def test_default_metadata_contains_tool_id():
    assert "tool_id" in DEFAULT_TOOL_METADATA
    assert normalize_tool_metadata({})["tool_id"] == ""


def test_attach_tool_identity_writes_candidate_id_into_metadata():
    candidates = [
        {"id": "mcp:p1:search", "metadata": {}},
        {"id": "builtin:gaode:gaode_weather", "metadata": {"risk_level": "low"}},
    ]
    ToolCandidateCollector._attach_tool_identity(candidates)

    assert candidates[0]["metadata"]["tool_id"] == "mcp:p1:search"
    assert candidates[1]["metadata"]["tool_id"] == "builtin:gaode:gaode_weather"
    assert candidates[1]["metadata"]["risk_level"] == "low"


def test_attach_usage_stats_ignores_small_samples():
    collector = ToolCandidateCollector(session=object())
    candidates = [{"id": "builtin:a:b", "metadata": {}}]

    class _Usage:
        def __init__(self, _session):
            pass

        def load_stats(self, ids, days=30):
            return {"builtin:a:b": {"success_count": 1, "failure_count": 0, "success_rate": 1.0, "avg_latency": 120, "health_status": "healthy"}}

    import sys
    module = sys.modules["internal.service.tool_usage_service"]
    original = module.ToolUsageService
    module.ToolUsageService = _Usage
    try:
        collector._attach_usage_stats(candidates)
    finally:
        module.ToolUsageService = original

    metadata = candidates[0]["metadata"]
    # 小样本不覆盖 success_rate / health_status，只回填延迟
    assert "success_rate" not in metadata
    assert metadata["avg_latency"] == 120


def test_skill_runnable_requires_synced_for_scf_only():
    assert ToolCandidateCollector._is_skill_runnable(SimpleNamespace(executor_type="scf", sync_status="not_configured")) is False
    assert ToolCandidateCollector._is_skill_runnable(SimpleNamespace(executor_type="scf", sync_status="synced")) is True
    assert ToolCandidateCollector._is_skill_runnable(SimpleNamespace(executor_type="prompt", sync_status="")) is True


def test_mcp_inputs_and_risk_inference():
    schema = {
        "type": "object",
        "properties": {"query": {"type": "string", "description": "关键词"}},
        "required": ["query"],
    }
    inputs = _mcp_inputs(schema)
    assert inputs == [{"name": "query", "type": "string", "required": True, "description": "关键词"}]

    assert _mcp_risk_level({"destructiveHint": True}) == "high"
    assert _mcp_risk_level({"readOnlyHint": False}) == "medium"
    assert _mcp_risk_level({}) == "low"


def test_normalize_gap_key_collapses_punctuation_and_case():
    assert normalize_gap_key("  企业工商  信息查询！！ ") == "企业工商 信息查询"
    assert normalize_gap_key("") == ""


def test_extract_keywords_keeps_cjk_bigrams():
    keywords = extract_keywords("企业工商信息查询")
    assert "企业工商信息查询" in keywords
    assert "企业" in keywords
    assert all(len(item) > 0 for item in keywords)


def test_bigram_overlap_detects_near_duplicate():
    # Jaccard：几乎相同的描述应高相似，完全不同的主题应接近 0
    assert _bigram_overlap("企业工商信息查询", "企业工商信息查询能力") > 0.7
    assert _bigram_overlap("企业工商信息查询", "天气查询") < 0.2


def _service():
    return ToolAcquisitionService(session=object())


def test_assess_tier_remote_catalog_is_auto():
    tier, risk, _ = _service().assess_tier({
        "source": "catalog",
        "action": "install_mcp",
        "risk_hints": {"requires_credentials": False, "local_execution": False},
    })
    assert tier == TIER_AUTO
    assert risk == "low"


def test_assess_tier_local_execution_requires_observation():
    tier, _, _ = _service().assess_tier({
        "source": "catalog",
        "action": "install_mcp",
        "risk_hints": {"requires_credentials": False, "local_execution": True},
    })
    assert tier == TIER_AUTO_OBSERVE


def test_assess_tier_credentials_goes_manual():
    tier, risk, _ = _service().assess_tier({
        "source": "catalog",
        "action": "install_mcp",
        "risk_hints": {"requires_credentials": True, "local_execution": False},
    })
    assert tier == TIER_MANUAL
    assert risk == "high"


def test_assess_tier_self_build_is_manual():
    tier, _, _ = _service().assess_tier({"source": "self_build", "action": "self_build"})
    assert tier == TIER_MANUAL


def test_assess_tier_blocked_source_is_denied():
    tier, _, _ = _service().assess_tier({
        "source": "catalog",
        "action": "install_mcp",
        "risk_hints": {"blocked_source": True},
    })
    assert tier == TIER_DENY


def test_health_status_thresholds():
    assert ToolUsageService._health_status(4, 4) == "healthy"
    assert ToolUsageService._health_status(10, 9) == "unhealthy"
    assert ToolUsageService._health_status(10, 5) == "degraded"
    assert ToolUsageService._health_status(10, 1) == "healthy"
