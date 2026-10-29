"""进化签名匹配：字面近似与阈值守卫。"""
from internal.service.agent_evolution_matcher import (
    AgentEvolutionMatcher,
    bigram_overlap,
)


def test_bigram_overlap_identical_and_unrelated():
    assert bigram_overlap("帮我写咖啡文案", "帮我写咖啡文案") == 1.0
    assert bigram_overlap("帮我写咖啡文案", "今天天气怎么样") < 0.1


def test_fuzzy_match_accepts_minor_rewrite(monkeypatch):
    state = type(
        "State",
        (),
        {
            "source_signature": "帮我对比三款500元以内的手冲滤杯给出购买建议和适用人群",
            "app_id": "app-1",
        },
    )()

    class _Query:
        def filter(self, *_args, **_kwargs):
            return self

        def limit(self, *_args, **_kwargs):
            return self

        def first(self):
            return None

        def all(self):
            return [state]

    class _Session:
        def query(self, _model):
            return _Query()

    monkeypatch.setattr(
        "internal.service.agent_evolution_matcher.db",
        type("DB", (), {"session": _Session()})(),
    )

    monkeypatch.setattr(
        AgentEvolutionMatcher,
        "_llm_match",
        classmethod(lambda _cls, _signature, _candidates: state),
    )

    matched = AgentEvolutionMatcher.match(
        "请比较三款 500 元以下的手冲滤杯，推荐买哪款，适合什么人"
    )

    assert matched is state


def test_fuzzy_match_rejects_unrelated(monkeypatch):
    state = type(
        "State", (), {"source_signature": "帮我对比三款手冲滤杯", "app_id": "app-1"}
    )()

    class _Query:
        def filter(self, *_args, **_kwargs):
            return self

        def limit(self, *_args, **_kwargs):
            return self

        def first(self):
            return None

        def all(self):
            return [state]

    class _Session:
        def query(self, _model):
            return _Query()

    monkeypatch.setattr(
        "internal.service.agent_evolution_matcher.db",
        type("DB", (), {"session": _Session()})(),
    )

    assert AgentEvolutionMatcher.match("今天天气怎么样") is None


def _state(signature: str = "帮我对比三款500元以内的手冲滤杯给出购买建议和适用人群"):
    return type("State", (), {"source_signature": signature, "app_id": "app-1"})()


def _patch_states(monkeypatch, state):
    class _Query:
        def filter(self, *_args, **_kwargs):
            return self

        def limit(self, *_args, **_kwargs):
            return self

        def first(self):
            return None

        def all(self):
            return [state]

    class _Session:
        def query(self, _model):
            return _Query()

    monkeypatch.setattr(
        "internal.service.agent_evolution_matcher.db",
        type("DB", (), {"session": _Session()})(),
    )


def test_gray_zone_synonym_uses_llm_match(monkeypatch):
    state = _state()
    _patch_states(monkeypatch, state)
    called = {}

    def _fake_llm(cls, signature, candidates):
        called["signature"] = signature
        return state

    monkeypatch.setattr(
        AgentEvolutionMatcher, "_llm_match", classmethod(_fake_llm)
    )

    matched = AgentEvolutionMatcher.match(
        "请比较三款 500 元以下的咖啡滤器，推荐买哪款，适合什么人"
    )

    assert matched is state
    assert "咖啡滤器" in called["signature"]


def test_unrelated_query_never_calls_llm(monkeypatch):
    _patch_states(monkeypatch, _state())
    called = {"count": 0}

    def _fake_llm(_cls, _signature, _candidates):
        called["count"] += 1
        return None

    monkeypatch.setattr(
        AgentEvolutionMatcher, "_llm_match", classmethod(_fake_llm)
    )

    assert AgentEvolutionMatcher.match("今天天气怎么样") is None
    assert called["count"] == 0


def test_parse_match_id():
    assert AgentEvolutionMatcher._parse_match_id("match_id: 123e4567-e89b-12d3-a456-426614174000") == (
        "123e4567-e89b-12d3-a456-426614174000"
    )
    assert AgentEvolutionMatcher._parse_match_id("match_id: none") == "none"
    assert AgentEvolutionMatcher._parse_match_id("no match") is None


def test_multi_task_query_is_not_routed_to_single_app():
    assert AgentEvolutionMatcher._is_multi_task("帮我对比三款滤杯并写一条促销文案") is True
    assert AgentEvolutionMatcher._is_multi_task("帮我比较三款滤杯推荐一只") is False
