"""E1 SkillEmergence 单元测试。"""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from internal.service.memory.skill_emergence import (
    SkillEmergence,
    Skill,
    SkillStatus,
    SkillConfig,
    SKILL_TRANSITIONS,
)


class TestSkillStatus:
    def test_candidate_can_transition_to_emerging(self):
        assert SkillStatus.EMERGING in SKILL_TRANSITIONS[SkillStatus.CANDIDATE]

    def test_emerging_can_transition_to_active(self):
        assert SkillStatus.ACTIVE in SKILL_TRANSITIONS[SkillStatus.EMERGING]

    def test_deprecated_has_no_transitions(self):
        assert SKILL_TRANSITIONS[SkillStatus.DEPRECATED] == []


class TestSkillEmergenceComputeMaturity:
    def test_maturity_in_range(self):
        emergence = SkillEmergence()
        skill = Skill(
            skill_id="s1",
            name="测试技能",
            frequency=5,
            use_count=3,
            last_used_at=datetime.now(UTC),
        )
        m = emergence._compute_maturity(skill)
        assert 0.0 <= m <= 1.0

    def test_high_frequency_high_usage_high_maturity(self):
        emergence = SkillEmergence()
        skill_high = Skill(
            skill_id="s1",
            name="高频技能",
            frequency=100,
            use_count=50,
            last_used_at=datetime.now(UTC),
        )
        skill_low = Skill(
            skill_id="s2",
            name="低频技能",
            frequency=1,
            use_count=0,
            last_used_at=None,
        )
        m_high = emergence._compute_maturity(skill_high)
        m_low = emergence._compute_maturity(skill_low)
        assert m_high >= m_low


class TestSkillEmergenceTransitionStatus:
    def test_candidate_with_template_becomes_emerging(self):
        emergence = SkillEmergence()
        skill = Skill(
            skill_id="s1",
            name="测试",
            template="参数化模板",
            status=SkillStatus.CANDIDATE,
        )
        assert emergence._transition_status(skill) == SkillStatus.EMERGING

    def test_emerging_with_high_maturity_becomes_active(self):
        config = SkillConfig(maturity_active_threshold=0.7)
        emergence = SkillEmergence(config=config)
        skill = Skill(
            skill_id="s1",
            name="测试",
            template="模板",
            status=SkillStatus.EMERGING,
            maturity=0.8,
        )
        assert emergence._transition_status(skill) == SkillStatus.ACTIVE

    def test_active_with_old_last_used_becomes_stale(self):
        config = SkillConfig(stale_days=90)
        emergence = SkillEmergence(config=config)
        skill = Skill(
            skill_id="s1",
            name="测试",
            status=SkillStatus.ACTIVE,
            last_used_at=datetime.now(UTC) - timedelta(days=100),
        )
        assert emergence._transition_status(skill) == SkillStatus.STALE

    def test_stale_with_recent_use_becomes_active(self):
        emergence = SkillEmergence()
        skill = Skill(
            skill_id="s1",
            name="测试",
            status=SkillStatus.STALE,
            last_used_at=datetime.now(UTC) - timedelta(hours=12),
        )
        assert emergence._transition_status(skill) == SkillStatus.ACTIVE


class TestSkillEmergenceScan:
    def test_scan_and_emerge_without_driver(self):
        emergence = SkillEmergence(neo4j_driver=None)
        result = emergence.scan_and_emerge(str(uuid4()))
        assert result == []

    def test_find_existing_skill_without_driver(self):
        emergence = SkillEmergence(neo4j_driver=None)
        assert emergence._find_existing_skill("u1", "pattern") is None


def test_scan_uses_task_episode_memories_and_sets_signature(monkeypatch):
    """技能由 TaskEpisode 重复簇驱动：模板输入是任务片段，签名写回技能。"""
    from internal.service.memory.skill_emergence import Skill, SkillEmergence

    emergence = SkillEmergence()
    pattern = {
        "pattern": "整理运营周报并发送",
        "count": 3,
        "keys": ["m1", "m2", "m3"],
        "memories": [
            {"id": "m1", "content": "整理运营周报"},
            {"id": "m2", "content": "整理运营周报"},
            {"id": "m3", "content": "整理运营周报"},
        ],
    }
    monkeypatch.setattr(
        emergence, "_scan_high_frequency_patterns", lambda _owner: [pattern]
    )
    monkeypatch.setattr(emergence, "_get_seed_hints", lambda _owner: {})
    monkeypatch.setattr(emergence, "_find_existing_skill", lambda *_args: None)
    monkeypatch.setattr(
        emergence,
        "_extract_template",
        lambda _memories: Skill(
            skill_id="skill-weekly", name="运营周报", template="先收集数据再排版"
        ),
    )
    saved = {}
    monkeypatch.setattr(
        emergence, "_persist_skill", lambda skill: saved.update(skill=skill)
    )

    result = emergence.scan_and_emerge(str(uuid4()))

    assert len(result) == 1
    assert result[0].source_signature == "整理运营周报并发送"
    assert saved["skill"].source_signature == "整理运营周报并发送"
    assert saved["skill"].source_memories == ["m1", "m2", "m3"]
    assert saved["skill"].frequency == 3


def test_update_skill_does_not_count_emergence_as_usage(monkeypatch):
    """再次涌现只更新证据，不增加 use_count（真实使用由 bump_use 负责）。"""
    from internal.service.memory.skill_emergence import Skill, SkillEmergence

    emergence = SkillEmergence()
    skill = Skill(
        skill_id="s1",
        name="周报",
        user_id=str(uuid4()),
        use_count=2,
        frequency=1,
        source_memories=["old"],
    )
    monkeypatch.setattr(emergence, "_persist_skill", lambda _skill: None)
    monkeypatch.setattr(emergence, "_llm_update_judgment", lambda *_a, **_k: "keep")

    updated = emergence._update_skill(
        skill,
        {
            "frequency": 5,
            "memory_ids": ["new-1", "new-2"],
            "source_signature": "sig-1",
        },
        new_memories=[{"id": "new-1", "content": "x"}, {"id": "new-2", "content": "y"}],
    )

    assert updated is not None
    assert updated.use_count == 2
    assert updated.frequency == 5
    assert updated.source_signature == "sig-1"
    assert updated.source_memories == ["old", "new-1", "new-2"]


def test_find_active_skill_by_signature_uses_source_signature():
    from internal.entity.memory_owner_entity import MemoryOwnerKey
    from internal.service.memory.skill_emergence import SkillEmergence

    class _Session:
        def __init__(self):
            self.calls = []

        def run(self, cypher, params=None, **kwargs):
            self.calls.append((cypher, params or kwargs))
            return self

        def single(self):
            return {"s": {"id": "s1", "name": "周报", "user_id": str(uuid4()), "status": "active"}}

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

    class _Driver:
        def __init__(self):
            self.session_obj = _Session()

        def session(self):
            return self.session_obj

    driver = _Driver()
    emergence = SkillEmergence(neo4j_driver=driver)
    owner = MemoryOwnerKey.for_user(uuid4()).to_key()

    skill = emergence.find_active_skill_by_signature(owner, "sig-1")

    assert skill is not None
    assert skill.name == "周报"
    cypher, params = driver.session_obj.calls[0]
    assert "s.source_signature = $signature" in cypher
    assert "s.status = 'active'" in cypher
    assert params["signature"] == "sig-1"


def test_curate_skills_scans_emerging_so_it_can_promote():
    """治理必须覆盖 candidate/emerging，否则新技能永远停在 EMERGING。"""
    from internal.service.memory.skill_emergence import SkillEmergence

    class _Session:
        def __init__(self, calls):
            self.calls = calls

        def run(self, cypher, params=None, **kwargs):
            self.calls.append((cypher, params or {}))
            return self

        def __iter__(self):
            return iter([])

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

    class _Driver:
        def __init__(self):
            self.calls = []

        def session(self):
            return _Session(self.calls)

    driver = _Driver()
    emergence = SkillEmergence(neo4j_driver=driver)

    emergence.curate_skills(str(uuid4()))

    cypher, _params = driver.calls[0]
    assert "s.status IN ['candidate', 'emerging', 'active', 'stale']" in cypher


def test_refresh_skill_for_tools_keeps_identity_and_usage(monkeypatch):
    """工具安装后刷新模板：保留技能 id 与使用计数，仅更新流程与所需能力。

    注意**不再断言 status 恒为 ACTIVE**（2026-12-05 调整）：
    成熟度公式修正后，`frequency=3` 这类低频技能刷新后不满足
    `maturity >= active_threshold`，会（正确地）保持/回退到 EMERGING。
    本测试要守的是"刷新不动身份与使用计数"，状态转移由成熟度公式决定，
    不该在这里硬编码。
    """
    from internal.service.memory.skill_emergence import (
        Skill,
        SkillEmergence,
        SkillStatus,
    )

    emergence = SkillEmergence()
    existing = Skill(
        skill_id="s1",
        name="旧周报",
        user_id=str(uuid4()),
        status=SkillStatus.ACTIVE,
        use_count=7,
        frequency=3,
        template="旧流程",
    )
    refreshed = Skill(
        skill_id="s2",
        name="新周报",
        template="使用新工具导出",
        required_tools=["export_document"],
    )
    monkeypatch.setattr(
        emergence,
        "_scan_high_frequency_patterns",
        lambda _owner: [
            {"pattern": "sig", "count": 5, "keys": ["m1"], "memories": [{"id": "m1", "content": "x"}]}
        ],
    )
    monkeypatch.setattr(emergence, "_find_existing_skill", lambda *_a: existing)
    monkeypatch.setattr(emergence, "_extract_template", lambda *_a, **_k: refreshed)
    monkeypatch.setattr(emergence, "_persist_skill", lambda _s: None)

    result = emergence.refresh_skill_for_tools(
        str(uuid4()), "sig", available_tools=["export_document"]
    )

    assert result is not None
    assert result.skill_id == "s1"
    # 使用计数不得被刷新动作改写（"再次涌现 != 实际使用"）
    assert result.use_count == 7
    assert result.name == "新周报"
    assert result.template == "使用新工具导出"
    # 状态由成熟度决定：低频（freq=3）技能刷新后仍是"待验证"
    assert result.status in (SkillStatus.EMERGING, SkillStatus.ACTIVE)
    assert result.required_tools == ["export_document"]


def test_skill_gap_evidence_carries_refs_and_cross_owner_stats(monkeypatch):
    """能力缺口证据应携带技能引用，供工具提案/安装后刷新定位。"""
    from internal.service.memory.skill_emergence import Skill, SkillEmergence

    skill = Skill(
        skill_id="s1",
        name="周报",
        user_id="owner-1",
        source_signature="sig",
        status="active",
    )
    em = SkillEmergence()
    monkeypatch.setattr(em, "list_owner_skills", lambda *_a, **_k: [skill])
    monkeypatch.setattr(
        em,
        "cross_owner_stats",
        lambda _sig: {"owners": 2, "skills": 2, "use_count": 9},
    )

    evidence = em.skill_gap_evidence("owner-1", "sig")

    assert evidence["skill_ids"] == ["s1"]
    assert evidence["skill_refs"][0]["owner_key"] == "owner-1"
    assert evidence["skill_refs"][0]["source_signature"] == "sig"
    assert evidence["skill_source_owners"] == {"s1": 2}
