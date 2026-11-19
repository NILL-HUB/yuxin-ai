from types import SimpleNamespace
from uuid import uuid4

from langchain_core.messages import AIMessage, HumanMessage

from internal.core.memory.token_buffer_memory import TokenBufferMemory
import internal.core.memory.token_buffer_memory as memory_module


class _FakeMessageQuery:
    def __init__(self, messages):
        self.messages = messages
        self.limit_count = None

    def filter(self, *_args, **_kwargs):
        return self

    def order_by(self, *_args, **_kwargs):
        return self

    def limit(self, count):
        self.limit_count = count
        return self

    def all(self):
        return self.messages


class _FakeSession:
    def __init__(self, messages):
        self.query_obj = _FakeMessageQuery(messages)

    def query(self, _model):
        return self.query_obj


class _FakeModelInstance:
    def __init__(self):
        self.calls = []

    def convert_to_human_message(self, query, image_urls):
        self.calls.append((query, image_urls))
        return HumanMessage(content=f"human:{query}")


def test_get_history_prompt_messages_should_return_empty_when_conversation_missing():
    memory = TokenBufferMemory(
        db=SimpleNamespace(session=_FakeSession(messages=[])),
        conversation=None,
        model_instance=_FakeModelInstance(),
    )

    assert memory.get_history_prompt_messages() == []


def test_get_history_prompt_messages_should_build_prompt_and_trim(monkeypatch):
    model_instance = _FakeModelInstance()
    raw_messages = [
        SimpleNamespace(query="q2", image_urls=["u2"], answer="a2"),
        SimpleNamespace(query="q1", image_urls=["u1"], answer="a1"),
    ]
    session = _FakeSession(messages=raw_messages)
    memory = TokenBufferMemory(
        db=SimpleNamespace(session=session),
        conversation=SimpleNamespace(id=1),
        model_instance=model_instance,
    )
    captured = {}

    def _fake_trim_messages(messages, max_tokens, token_counter, strategy, start_on, end_on):
        captured["messages"] = messages
        captured["max_tokens"] = max_tokens
        captured["token_counter"] = token_counter
        captured["strategy"] = strategy
        captured["start_on"] = start_on
        captured["end_on"] = end_on
        return ["trimmed"]

    monkeypatch.setattr(memory_module, "trim_messages", _fake_trim_messages)

    result = memory.get_history_prompt_messages(max_token_limit=321, message_limit=2)

    assert result == ["trimmed"]
    assert session.query_obj.limit_count == 2
    assert model_instance.calls == [("q1", ["u1"]), ("q2", ["u2"])]
    assert isinstance(captured["messages"][0], HumanMessage)
    assert isinstance(captured["messages"][1], AIMessage)
    assert captured["max_tokens"] == 321
    assert captured["token_counter"] is model_instance
    assert captured["strategy"] == "last"
    assert captured["start_on"] == "human"
    assert captured["end_on"] == "ai"


def test_extract_recent_should_query_recent_messages_and_convert():
    raw_messages = [
        SimpleNamespace(query="q2", image_urls=["u2"], answer="a2"),
        SimpleNamespace(query="q1", image_urls=["u1"], answer="a1"),
    ]
    session = _FakeSession(messages=raw_messages)
    model_instance = _FakeModelInstance()
    memory = TokenBufferMemory(
        db=SimpleNamespace(session=session),
        conversation=None,
        model_instance=model_instance,
    )

    result = memory.extract_recent(conversation_id=1)

    assert session.query_obj.limit_count == TokenBufferMemory.RECENT_MESSAGE_LIMIT
    assert len(result) == 4
    assert isinstance(result[0], HumanMessage)
    assert isinstance(result[1], AIMessage)
    assert model_instance.calls == [("q1", ["u1"]), ("q2", ["u2"])]


def test_extract_recent_with_limit_none_should_not_apply_window():
    """append-only：limit=None 时不加固定条数窗口（预算交给编排器裁剪）。"""
    raw_messages = [
        SimpleNamespace(query="q1", image_urls=[], answer="a1"),
    ]
    session = _FakeSession(messages=raw_messages)
    memory = TokenBufferMemory(
        db=SimpleNamespace(session=session),
        conversation=None,
        model_instance=_FakeModelInstance(),
    )

    memory.extract_recent(conversation_id=1, limit=None)

    assert session.query_obj.limit_count is None


def test_extract_recent_after_with_limit_none_should_not_apply_window():
    raw_messages = [
        SimpleNamespace(query="q1", image_urls=[], answer="a1"),
    ]
    session = _FakeSession(messages=raw_messages)
    memory = TokenBufferMemory(
        db=SimpleNamespace(session=session),
        conversation=None,
        model_instance=_FakeModelInstance(),
    )

    memory.extract_recent_after("conv-1", limit=None)

    assert session.query_obj.limit_count is None


def test_protected_user_suffix_collects_n_human_messages():
    messages = []
    for i in range(5):
        messages.append(HumanMessage(content=f"q{i}"))
        messages.append(AIMessage(content=f"a{i}"))

    suffix = TokenBufferMemory._protected_user_suffix(messages, 3)

    assert suffix[0].content == "q2"
    assert suffix[-1].content == "a4"
    assert sum(1 for m in suffix if isinstance(m, HumanMessage)) == 3


def test_trim_recent_messages_should_keep_guaranteed_user_tail(monkeypatch):
    messages = []
    for i in range(5):
        messages.append(HumanMessage(content=f"q{i}"))
        messages.append(AIMessage(content=f"a{i}"))

    def _aggressive_trim(messages, max_tokens, token_counter, strategy, start_on, end_on):
        # 模拟上游裁剪器极端丢弃：只保留最后一对 human+ai
        return messages[-2:]

    monkeypatch.setattr(memory_module, "trim_messages", _aggressive_trim)
    memory = TokenBufferMemory(db=SimpleNamespace(), conversation=None, model_instance=None)

    result = memory._trim_recent_messages(messages, max_tokens=1)

    assert sum(1 for m in result if isinstance(m, HumanMessage)) == 3
    assert result[0].content == "q2"
    assert result[-1].content == "a4"


class TestRequestImageLimit:
    """单请求图片上限：所有入口构造多模态消息的唯一出口，必须统一截断。

    上游网关对单请求图片数有硬限制（实测 opencode 400 "Too many images > 64"），
    超限会让整轮请求失败；截断（保留上传顺序靠前的图片）优于整轮报错。
    """

    def _model(self):
        """构造只用于验证 convert_to_human_message 的模型替身（无需真实推理实现）。"""
        from types import SimpleNamespace

        from internal.core.language_model.entities.model_entity import (
            BaseLanguageModel,
            ModelFeature,
        )

        model = SimpleNamespace(features=[ModelFeature.IMAGE_INPUT.value])
        model.convert_to_human_message = (
            lambda query, image_urls=None: BaseLanguageModel.convert_to_human_message(
                model, query, image_urls
            )
        )
        return model

    def test_images_beyond_limit_are_truncated(self):
        from internal.core.language_model.entities.model_entity import MAX_IMAGES_PER_REQUEST

        model = self._model()
        urls = [f"https://img/{index}.png" for index in range(MAX_IMAGES_PER_REQUEST + 5)]
        message = model.convert_to_human_message("看图", urls)

        image_chunks = [c for c in message.content if c.get("type") == "image_url"]
        assert len(image_chunks) == MAX_IMAGES_PER_REQUEST
        # 保留上传顺序靠前的图片
        assert image_chunks[0]["image_url"]["url"].endswith("/0.png")

    def test_images_within_limit_are_kept(self):
        model = self._model()
        urls = ["https://img/a.png", "https://img/b.png"]
        message = model.convert_to_human_message("看图", urls)
        image_chunks = [c for c in message.content if c.get("type") == "image_url"]
        assert len(image_chunks) == 2

    def test_empty_urls_fall_back_to_text_message(self):
        """全是空串的图片列表不应构造出「只有文本块」的多模态消息。"""
        model = self._model()
        message = model.convert_to_human_message("看图", ["", None])
        assert isinstance(message.content, str)
        assert message.content == "看图"


class TestPruneMessageImages:
    """checkpoint 历史图片裁剪：会话级 checkpoint 会把历史轮次图片带进下一轮。

    历史缺陷（真实用户链路）：连续发图几轮后，请求里的图片数线性累积
    （实测 400 "Too many images in request: 104 > 64"），整个对话再也发不出消息。
    """

    def _human(self, text: str, images: list[str]):
        from langchain_core.messages import HumanMessage

        content = [{"type": "text", "text": text}]
        content += [{"type": "image_url", "image_url": {"url": url}} for url in images]
        return HumanMessage(content=content)

    @staticmethod
    def _stub_image_download(monkeypatch):
        """历史图片裁剪会校验可达性并内联；这里直接桩掉内联函数（下载行为在专测中覆盖）。"""
        from internal.core.language_model.entities import model_entity

        model_entity._INLINE_IMAGE_CACHE.clear()
        monkeypatch.setattr(
            model_entity, "_inline_image_url", lambda url: "data:image/png;base64,AAAA"
        )

    def test_only_recent_messages_keep_images(self, monkeypatch):
        from internal.core.language_model.entities.model_entity import (
            MAX_IMAGE_HISTORY_MESSAGES,
            prune_message_images,
        )

        self._stub_image_download(monkeypatch)
        messages = [self._human(f"第{i}轮", [f"https://img/{i}.png"]) for i in range(5)]
        pruned = prune_message_images(messages)

        def _images(message):
            return [b for b in message.content if b.get("type") == "image_url"]

        # 只有最近 MAX_IMAGE_HISTORY_MESSAGES 条保留图片
        assert [_images(m) for m in pruned[-MAX_IMAGE_HISTORY_MESSAGES:]].count([]) == 0
        assert all(_images(m) == [] for m in pruned[:-MAX_IMAGE_HISTORY_MESSAGES])
        # 被省略处留下占位文本，上下文不静默缺失
        assert any(
            b.get("text") == "[图片]" for b in pruned[0].content if b.get("type") == "text"
        )
        # 原始消息不被修改（state 仍保留原始消息）
        assert len([b for b in messages[0].content if b.get("type") == "image_url"]) == 1
        # 保留下来的图片已内联为 data URI（过期签名 URL 不再直传上游）
        kept_urls = [
            b["image_url"]["url"]
            for m in pruned
            for b in m.content
            if isinstance(b, dict) and b.get("type") == "image_url"
        ]
        assert kept_urls and all(url.startswith("data:image/") for url in kept_urls)

    def test_unreachable_history_images_are_dropped(self, monkeypatch):
        from internal.core.language_model.entities import model_entity
        from internal.core.language_model.entities.model_entity import prune_message_images

        model_entity._INLINE_IMAGE_CACHE.clear()
        monkeypatch.setattr(model_entity, "_inline_image_url", lambda url: "")
        messages = [self._human("看图", ["https://img/expired.png?"])]
        pruned = prune_message_images(messages)
        # 不可达的历史图片被丢弃（否则上游会因媒体抓取失败整轮 400）
        assert all(
            b.get("type") != "image_url"
            for b in pruned[0].content
            if isinstance(b, dict)
        )
        assert any(
            b.get("text") == "[图片]" for b in pruned[0].content if isinstance(b, dict)
        )

    def test_total_images_capped_across_kept_messages(self, monkeypatch):
        from internal.core.language_model.entities.model_entity import (
            MAX_IMAGES_PER_REQUEST,
            prune_message_images,
        )

        self._stub_image_download(monkeypatch)
        messages = [self._human(f"第{i}轮", [f"https://img/{i}-{n}.png" for n in range(10)]) for i in range(3)]
        pruned = prune_message_images(messages)
        total = sum(
            len([b for b in m.content if b.get("type") == "image_url"]) for m in pruned
        )
        assert total <= MAX_IMAGES_PER_REQUEST

    def test_text_only_messages_are_untouched(self):
        from langchain_core.messages import HumanMessage

        from internal.core.language_model.entities.model_entity import prune_message_images

        messages = [HumanMessage(content="纯文本一"), HumanMessage(content="纯文本二")]
        pruned = prune_message_images(messages)
        assert [m.content for m in pruned] == ["纯文本一", "纯文本二"]
