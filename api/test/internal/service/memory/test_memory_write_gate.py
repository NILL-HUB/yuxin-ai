"""记忆写入门槛与实体抽取去噪的回归测试（2026-10-12）。

锁定三处实测缺陷的修复：

1. `WritePath.REJECT` 曾是不可达枚举——`route()` 无论多低都返回 SKETCH，
   阈值系统形同虚设；
2. 因子降级默认值曾为 0.5（> summary 阈值 0.3），LLM 一抖动每个回合都会
   落一条 Episode，与 `_safe_factor_result` 注释"降级时不写入记忆"相反；
3. 实体抽取出口零过滤，`user` / `Assistant` / `用户` 这类对话角色被写进
   知识图谱（实测 785 个实体节点中占 57 个）。
"""
import pytest

from internal.model.memory_models import WritePath
from internal.service.memory.entity_extractor import (
    MemoryEntityExtractor,
    is_meaningful_entity_name,
    normalize_entity_name,
)
from internal.service.memory import salience_scorer as salience_module
from internal.service.memory.salience_scorer import SalienceScorer


class _StubRedis:
    """仅满足构造；route/降级测试不触达 Redis。"""


def _scorer() -> SalienceScorer:
    return SalienceScorer(redis_client=_StubRedis())


class TestWritePathRouting:
    def test_low_score_is_rejected_not_sketched(self):
        """低于最低采纳线必须拒绝写入——REJECT 必须可达。"""
        scorer = _scorer()

        assert scorer.route(0.05) == WritePath.REJECT
        assert scorer.route(0.0) == WritePath.REJECT

    def test_threshold_ladder(self):
        scorer = _scorer()

        assert scorer.route(0.9) == WritePath.FULL
        # 2026-10-19 双维度：>0.3 且**显式**才进长期记忆（SUMMARY），
        # 非显式落到日记（DIARY）——不再把每轮对话当事件记忆。
        assert scorer.route(0.5, explicit=True) == WritePath.SUMMARY
        assert scorer.route(0.5, explicit=False) == WritePath.DIARY
        # 2026-10-19：SKETCH 档已移除——非显式低分直接拒绝，显式低分仍记要点。
        assert scorer.route(0.2, explicit=False) == WritePath.REJECT
        assert scorer.route(0.2, explicit=True) == WritePath.SUMMARY

    def test_missing_sketch_threshold_falls_back_to_default(self, monkeypatch):
        """旧配置只有 full/summary 两档时，按内置默认 0.15 补齐。"""
        monkeypatch.setattr(
            salience_module.settings.salience,
            "thresholds",
            {"full": 0.7, "summary": 0.3},
        )

        assert _scorer().route(0.05) == WritePath.REJECT


class TestDegradedFactorScore:
    def test_default_factor_score_is_zero(self):
        """降级默认值必须是 0.0：算不出来≠中等重要。"""
        assert salience_module._DEFAULT_FACTOR_SCORE == 0.0

    def test_degraded_factors_lead_to_reject(self):
        """四个 LLM 因子全降级时总分应落到 REJECT（不写垃圾）。"""
        scorer = _scorer()
        factors = salience_module.ScoreFactors(
            emotion_intensity=salience_module._DEFAULT_FACTOR_SCORE,
            novelty=salience_module._DEFAULT_FACTOR_SCORE,
            goal_relevance=salience_module._DEFAULT_FACTOR_SCORE,
            outcome_impact=salience_module._DEFAULT_FACTOR_SCORE,
            rehearsal_boost=0.0,
            explicitness=0.0,
        )

        total = scorer._compute_total(factors)

        assert scorer.route(total) == WritePath.REJECT


class TestEntityNameNormalization:
    @pytest.mark.parametrize(
        "raw,expected",
        [
            ("  GPT  ", "GPT"),
            ('"杭州"', "杭州"),
            ("「成品库」", "成品库"),
            ("'Claude'", "Claude"),
        ],
    )
    def test_strip_quotes_and_spaces(self, raw, expected):
        assert normalize_entity_name(raw) == expected

    @pytest.mark.parametrize(
        "name",
        [
            "user",
            "User",
            "ASSISTANT",
            "system",
            "用户",
            "助手",
            "我",
            "你",
            "",
            "---",
            "x" * 41,
            # 括号注解形态：LLM 给角色加括号补充（实测存在此类节点）
            "我（Assistant）",
            "用户(User)",
        ],
    )
    def test_noise_names_are_rejected(self, name):
        assert is_meaningful_entity_name(normalize_entity_name(name)) is False

    @pytest.mark.parametrize("name", ["GPT", "杭州", "示例科技股份有限公司", "PostgreSQL"])
    def test_real_entities_are_kept(self, name):
        assert is_meaningful_entity_name(normalize_entity_name(name)) is True


class TestExtractionNormalization:
    def test_denylisted_and_duplicate_entities_are_dropped(self):
        extractor = MemoryEntityExtractor()
        raw_entities = [
            # 对话角色噪音
            type("E", (), {"name": "User", "type": "unknown", "summary": ""})(),
            type("E", (), {"name": "Assistant", "type": "unknown", "summary": ""})(),
            # 同一实体的两种大小写写法，应合并为一条并保留更完整的信息
            type("E", (), {"name": "GPT", "type": "产品", "summary": ""})(),
            type("E", (), {"name": "gpt", "type": "unknown", "summary": "大型语言模型"})(),
            # 引号包裹需归一
            type("E", (), {"name": '"杭州"', "type": "地点", "summary": "城市"})(),
        ]
        raw_relations = [
            type("R", (), {"subject": "User", "relation": "USES", "object": "GPT"})(),
            type("R", (), {"subject": "GPT", "relation": "LOCATED_IN", "object": "杭州"})(),
        ]

        entities, relations = extractor._normalize_extraction(raw_entities, raw_relations)

        names = sorted(item["name"] for item in entities)
        assert names == ["GPT", "杭州"], "角色噪音应被剔除、同名应合并"
        gpt = next(item for item in entities if item["name"] == "GPT")
        assert gpt["summary"] == "大型语言模型", "合并时应保留带 summary 的一条"
        assert gpt["type"] == "产品", "合并时应保留更具体的 type"
        # 指向被剔除实体的关系必须一并丢弃，否则会写出悬空边
        assert [r["subject"] for r in relations] == ["GPT"]
        assert relations[0]["object"] == "杭州"
