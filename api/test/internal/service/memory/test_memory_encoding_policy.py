"""编码闸门与连续保留曲线（2026-11-05）。"""
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

from internal.model.memory_models import (
    ExplicitCategory,
    MemoryEvent,
    SalienceResult,
    ScoreFactors,
    StorageTier,
    WritePath,
)
from internal.service.memory.encoding_policy import EncodingPolicy
from internal.service.memory.retention_policy import RetentionPolicy


class _FakeScorer:
    redis_client = None

    def __init__(self, result: SalienceResult):
        self.result = result
        self.calls = 0

    def score(self, event, explicitness=0.0, *, explicit=False):
        self.calls += 1
        return self.result


def _event(query: str) -> MemoryEvent:
    return MemoryEvent(
        content=f"User: {query}\nAssistant: ...",
        metadata={"query": query},
        user_id=str(uuid4()),
        session_id="s1",
    )


def _detection(*, explicit=False, confidence=0.0, category=None):
    return SimpleNamespace(
        is_explicit=explicit,
        confidence=confidence,
        category=category,
        polarity=SimpleNamespace(value="neutral"),
        fallback_used=False,
    )


def _result(score, path, *, emotion=0.0, outcome=0.0):
    return SalienceResult(
        total_score=score,
        write_path=path,
        factors=ScoreFactors(emotion_intensity=emotion, outcome_impact=outcome),
        reasoning="test",
    )


def test_implicit_without_signal_goes_to_diary_without_llm():
    scorer = _FakeScorer(_result(0.9, WritePath.FULL))
    policy = EncodingPolicy(scorer)

    decision = policy.assess(
        _event("今天天气不错，随便聊聊"), _detection(explicit=False)
    )

    assert decision.write_path == WritePath.DIARY
    assert decision.reason == "no_signal"
    assert scorer.calls == 0


def test_implicit_loss_event_becomes_milestone_episode():
    """丢手机这类事件：非显式，但情绪/结果显著性高 → 长期记忆 + 里程碑。"""
    scorer = _FakeScorer(_result(0.88, WritePath.FULL, emotion=0.9, outcome=0.8))
    policy = EncodingPolicy(scorer)

    decision = policy.assess(_event("我手机丢了，里面有所有照片"), _detection(explicit=False))

    assert decision.write_path == WritePath.FULL
    assert decision.is_milestone is True
    assert decision.retention == "permanent"
    assert decision.importance == "milestone"
    assert scorer.calls == 1


def test_implicit_high_emotion_low_total_still_becomes_milestone():
    """丢手机实测：综合分 0.42（novelty 失败），但 emotion 0.75 → 必须长期保留。"""
    scorer = _FakeScorer(
        _result(0.42, WritePath.DIARY, emotion=0.75, outcome=0.35)
    )
    policy = EncodingPolicy(scorer)

    decision = policy.assess(_event("我手机丢了，里面有所有照片"), _detection(explicit=False))

    assert decision.write_path == WritePath.FULL
    assert decision.is_milestone is True
    assert decision.retention == "permanent"


def test_implicit_moderate_event_stays_diary_but_keeps_salience():
    scorer = _FakeScorer(_result(0.5, WritePath.DIARY, emotion=0.5))
    policy = EncodingPolicy(scorer)

    decision = policy.assess(_event("今天终于去了趟超市"), _detection(explicit=False))

    assert decision.write_path == WritePath.DIARY
    assert decision.salience_score == 0.5
    assert decision.is_milestone is False


def test_explicit_fast_path_keeps_full_and_milestone_for_identity():
    scorer = _FakeScorer(_result(0.0, WritePath.REJECT))
    policy = EncodingPolicy(scorer)
    detection = _detection(
        explicit=True,
        confidence=0.95,
        category=ExplicitCategory.IDENTITY,
    )

    decision = policy.assess(_event("记住，我是两个孩子的父亲"), detection)

    assert decision.write_path == WritePath.FULL
    assert decision.salience_score == 1.0
    assert decision.is_milestone is True
    assert scorer.calls == 0


def test_background_event_only_diary():
    scorer = _FakeScorer(_result(0.99, WritePath.FULL))
    policy = EncodingPolicy(scorer)

    decision = policy.assess(
        _event("我手机丢了"),
        _detection(explicit=False),
        allow_long_term=False,
    )

    assert decision.write_path == WritePath.DIARY
    assert decision.reason == "background_event_only_diary"
    assert scorer.calls == 0


def test_retention_curve_matches_design():
    policy = RetentionPolicy()
    now = datetime.now(UTC)

    assert policy.score(last_accessed=now - timedelta(days=1), now=now) > 0.9
    assert 0.05 < policy.score(last_accessed=now - timedelta(days=40), now=now) < 0.3
    assert policy.score(last_accessed=now - timedelta(days=100), now=now) < 0.01
    assert policy.tier_for_score(0.8) == StorageTier.HOT
    assert policy.tier_for_score(0.2) == StorageTier.WARM
    assert policy.tier_for_score(0.001) == StorageTier.COLD


def test_retention_permanent_and_salience_relief():
    policy = RetentionPolicy()
    now = datetime.now(UTC)
    old = now - timedelta(days=100)

    permanent = policy.evaluate(retention="permanent", last_accessed=old, now=now)
    assert permanent.score == 1.0 and permanent.tier == StorageTier.HOT

    milestone = policy.evaluate(
        importance="milestone", last_accessed=old, now=now
    )
    assert milestone.permanent is True and milestone.tier == StorageTier.HOT

    plain = policy.score(last_accessed=old, now=now)
    salient = policy.score(last_accessed=old, salience_score=1.0, now=now)
    assert salient > plain


def test_execution_instruction_with_internal_id_goes_to_diary_without_llm():
    """带 entry_id/UUID 的执行指令不是画像：只写日记，且不花 LLM 评分。"""
    scorer = _FakeScorer(_result(0.9, WritePath.FULL))
    policy = EncodingPolicy(scorer)

    decision = policy.assess(
        _event(
            "请用文件中心的视频素材（entry_id: 34139ab1-b919-4942-8204-3d343bbe4421）"
            "生成口播视频。文稿：大家好。通道用 workai，直接生成。"
        ),
        _detection(explicit=False),
    )

    assert decision.write_path == WritePath.DIARY
    assert decision.reason == "execution_instruction_only_diary"
    assert scorer.calls == 0


def test_explicit_statement_with_internal_id_still_goes_to_diary():
    """即使是显式陈述句式，带内部标识也只写日记（避免任务参数进入画像）。"""
    scorer = _FakeScorer(_result(0.9, WritePath.FULL))
    policy = EncodingPolicy(scorer)

    decision = policy.assess(
        _event("把知识库 knowledge_base_id 4cae8f 里的文件导出成 PDF"),
        _detection(explicit=True, confidence=1.0),
    )

    assert decision.write_path == WritePath.DIARY
    assert decision.reason == "execution_instruction_only_diary"


# ============================================================
# 画像类显式陈述必须落 FULL（2026-12-01 生产实测缺陷）
# ============================================================


class TestProfileExplicitForcesFull:
    """显式画像陈述不许被显著性打分降级为日记。

    ## 真实缺陷（生产 DB 实测）

    | memory_type | 条数 | 占比 |
    |---|---|---|
    | `diary` | 525 | **96%** |
    | `identity` | 7 | 1.3% |
    | `preference` | 4 | 0.7% |
    | `habit` / `goal` | 各 1 | 0.2% |

    ## 缺陷链

    ```
    「我很爱吃辣」→ LLM 判定 explicit=True 但 confidence=0.9（< 0.85 快路径? 否）
      → 走 SalienceScorer：情感中性、结果无关 → 低分 → DIARY
      → _upgrade_to_profile_type 只在 FULL 路径调用 → 从未执行
      → memory_type 永停 diary → profile 视图空 → 图扩散无原料
    ```

    注：上述 0.9 已过 0.85 阈值；**真正漏掉的是 confidence 0.5~0.85 区间**——
    正则兜底的 0.6、LLM 判定的中等置信度全落这一档，全部被降级。
    """

    def test_low_confidence_preference_still_goes_full(self):
        """中等置信度（正则兜底 0.6）的偏好陈述也必须 FULL。"""
        scorer = _FakeScorer(_result(0.1, WritePath.DIARY))
        policy = EncodingPolicy(scorer)

        decision = policy.assess(
            _event("我很爱吃辣"),
            _detection(explicit=True, confidence=0.6, category=ExplicitCategory.PREFERENCE),
        )

        assert decision.write_path == WritePath.FULL, (
            "画像类显式陈述不能因显著性低而降级为日记——否则 memory_type 永为 diary"
        )
        assert "profile_explicit_force_full" in decision.salience_reasons

    def test_low_confidence_habit_still_goes_full(self):
        scorer = _FakeScorer(_result(0.2, WritePath.DIARY))
        policy = EncodingPolicy(scorer)

        decision = policy.assess(
            _event("我每天早上六点半起床"),
            _detection(explicit=True, confidence=0.7, category=ExplicitCategory.HABIT),
        )

        assert decision.write_path == WritePath.FULL

    def test_non_profile_explicit_category_can_still_be_diary(self):
        """非画像类（如纯事件型陈述）仍按显著性判定，不被强制 FULL。"""
        scorer = _FakeScorer(_result(0.1, WritePath.DIARY))
        policy = EncodingPolicy(scorer)

        decision = policy.assess(
            _event("今天去了趟工地"),
            _detection(
                explicit=True,
                confidence=0.6,
                category=SimpleNamespace(value="unknown_category"),
            ),
        )

        assert decision.write_path == WritePath.DIARY, "非画像类不该被强制 FULL"

    def test_non_explicit_event_unaffected(self):
        """非显式事件完全不受影响（仍由显著性决定）。"""
        scorer = _FakeScorer(_result(0.1, WritePath.DIARY))
        policy = EncodingPolicy(scorer)

        decision = policy.assess(
            _event("今天有点累"),
            _detection(explicit=False),
        )

        assert decision.write_path == WritePath.DIARY

    def test_profile_categories_matches_write_service(self):
        """两处常量必须同源：策略侧决定「值不值得 FULL」，服务侧决定「升不升级」。

        分裂会导致「升级了但没数据」（策略不给 FULL）或「有数据但没升级」
        （服务侧不含该类型）。
        """
        from internal.service.memory.encoding_policy import _PROFILE_EXPLICIT_CATEGORIES
        from internal.service.memory.memory_write_service import MemoryWriteService

        assert set(_PROFILE_EXPLICIT_CATEGORIES) == set(
            MemoryWriteService._PROFILE_TYPES
        ), (
            "encoding_policy._PROFILE_EXPLICIT_CATEGORIES 与 "
            "MemoryWriteService._PROFILE_TYPES 必须完全一致"
        )
