"""澄清上下文跨轮传递：下一轮 Conductor 必须知道上一轮在问什么。"""

from internal.service.clarification_context_service import ClarificationContextService


class _FakeRedis:
    def __init__(self):
        self.data = {}

    def set(self, key, value, ex=None):
        self.data[key] = value

    def get(self, key):
        return self.data.get(key)

    def delete(self, key):
        self.data.pop(key, None)


def test_remember_then_consume_is_one_shot(monkeypatch):
    redis = _FakeRedis()
    monkeypatch.setattr(ClarificationContextService, "_redis", staticmethod(lambda: redis))

    ClarificationContextService.remember("conv-1", "确认要删除这条记忆吗？", ["确认删除", "取消"])
    pending = ClarificationContextService.consume("conv-1")

    assert pending["question"] == "确认要删除这条记忆吗？"
    assert pending["options"] == ["确认删除", "取消"]
    # 只生效一次
    assert ClarificationContextService.consume("conv-1") is None


def test_build_query_injects_question_and_keeps_original():
    query = ClarificationContextService.build_query(
        "确认删除",
        {"question": "确认要删除这条记忆吗？", "options": ["确认删除", "取消"]},
    )

    assert "确认要删除这条记忆吗？" in query
    assert "用户本轮回答：确认删除" in query
    assert "用户原话：确认删除" in query


def test_build_query_without_pending_is_unchanged():
    assert ClarificationContextService.build_query("你好", None) == "你好"
    assert ClarificationContextService.build_query("你好", {}) == "你好"
