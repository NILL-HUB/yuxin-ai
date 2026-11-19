"""结构化会话标题：首条用户消息即命名（不依赖模型）。

历史缺陷（2026-11-19）：会话创建写 `New Conversation`，标题要等首轮流收尾的
LLM 命名；流中断/模型失败会永久留下哨兵名，列表显示「未命名」且指代路由
无法命中。现在 chat 入口在消息落库前写结构化标题，LLM 命名再覆盖。
"""

from contextlib import contextmanager

from internal.service.conversation_service import (
    CONVERSATION_NAME_SENTINELS,
    ConversationService,
    build_structured_conversation_title,
)


def test_structured_title_strips_noise_and_truncates():
    assert build_structured_conversation_title("  帮我看看  这个\n视频 ") == "帮我看看 这个 视频"
    assert build_structured_conversation_title("```python\nprint(1)\n``` 总结这段代码") == "总结这段代码"
    # HTML 标签去掉、可见文本保留（用户粘贴网页片段时标题仍可读）
    assert build_structured_conversation_title("<div>hi</div> 写个标题") == "hi 写个标题"
    assert build_structured_conversation_title("   ") == ""


def test_structured_title_truncates_with_ellipsis():
    title = build_structured_conversation_title("秋" * 60, limit=48)

    assert title == "秋" * 48 + "…"
    assert len(title) == 49


class _Session:
    def __init__(self):
        self.added = []

    def add(self, instance):
        self.added.append(instance)


class _DB:
    def __init__(self):
        self.session = _Session()

    @contextmanager
    def auto_commit(self):
        yield self.session


class _Conversation:
    def __init__(self, name):
        self.name = name


def _service():
    return ConversationService(db=_DB())


def test_ensure_title_writes_structured_title_for_sentinel_names():
    for sentinel in sorted(CONVERSATION_NAME_SENTINELS):
        conversation = _Conversation(sentinel)
        title = _service().ensure_structured_conversation_title(
            conversation, "春天那篇短文呢"
        )
        assert title == "春天那篇短文呢"
        assert conversation.name == "春天那篇短文呢"


def test_ensure_title_keeps_real_titles_and_skips_empty_query():
    real = _Conversation("整理周报")
    assert _service().ensure_structured_conversation_title(real, "另一句") == "整理周报"
    assert real.name == "整理周报"

    sentinel = _Conversation("New Conversation")
    assert _service().ensure_structured_conversation_title(sentinel, "   ") == "New Conversation"
    assert sentinel.name == "New Conversation"
