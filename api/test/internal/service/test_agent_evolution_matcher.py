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
