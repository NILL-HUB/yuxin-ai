import pytest
from pydantic import BaseModel

from internal.lib.structured_output import (
    StructuredOutputFallbackRunnable,
    parse_json_blob,
    with_structured_output_fallback,
)


class _FakeResponse:
    def __init__(self):
        self.request = None
        self.status_code = 400
        self.headers = {}


class _FakeUnsupportedStructuredLLM:
    """模拟 provider 不支持 response_format：结构化输出直接抛 400。"""

    def with_structured_output(self, *_args, **_kwargs):
        from openai import BadRequestError

        raise BadRequestError(
            "This response_format type is unavailable now",
            response=_FakeResponse(),
            body=None,
        )

    def invoke(self, prompt):
        return '好的，结果如下：{"name": "测试会话", "summary": "用户想了解执行流程"}'

    async def ainvoke(self, prompt):
        return self.invoke(prompt)

    def stream(self, prompt):
        yield "好的，结果如下："
        yield '{"name": "测试会话", "summary": "用户想了解执行流程"}'

    async def astream(self, prompt):
        yield "好的，结果如下："
        yield '{"name": "测试会话", "summary": "用户想了解执行流程"}'


class _ConversationInfo(BaseModel):
    name: str
    summary: str = ""


def test_parse_json_blob_extracts_json_from_code_fence():
    text = "好的，结果是 ```json\n{\"a\": 1}\n``` 结束"

    assert parse_json_blob(text) == {"a": 1}


def test_structured_output_fallback_invoke_parses_json():
    llm = _FakeUnsupportedStructuredLLM()
    runnable = with_structured_output_fallback(llm, _ConversationInfo)

    result = runnable.invoke("请生成会话名")

    assert isinstance(result, _ConversationInfo)
    assert result.name == "测试会话"


def test_structured_output_fallback_stream_returns_model_chunk():
    llm = _FakeUnsupportedStructuredLLM()
    runnable = with_structured_output_fallback(llm, _ConversationInfo)

    chunks = list(runnable.stream("请生成会话名"))

    assert chunks
    assert isinstance(chunks[-1], _ConversationInfo)


@pytest.mark.asyncio
async def test_structured_output_fallback_async_methods():
    llm = _FakeUnsupportedStructuredLLM()
    runnable = with_structured_output_fallback(llm, _ConversationInfo)

    result = await runnable.ainvoke("请生成会话名")
    assert isinstance(result, _ConversationInfo)
    assert result.name == "测试会话"

    chunks = []
    async for chunk in runnable.astream("请生成会话名"):
        chunks.append(chunk)
    assert isinstance(chunks[-1], _ConversationInfo)


class _FakeSupportedStructuredLLM:
    """模拟原生结构化输出可用：with_structured_output 返回可调用对象。"""

    def with_structured_output(self, *_args, **_kwargs):
        return _FakeStructuredRunnable()


class _FakeStructuredRunnable:
    def invoke(self, input_value):
        assert input_value == {"query": "hello"}
        return _ConversationInfo(name="原生结果")


def test_structured_output_fallback_prefers_native_structured_output():
    llm = _FakeSupportedStructuredLLM()
    runnable = with_structured_output_fallback(llm, _ConversationInfo)

    result = runnable.invoke({"query": "hello"})

    assert isinstance(result, _ConversationInfo)
    assert result.name == "原生结果"


def test_fallback_runnable_can_be_composed_in_lcel_chain():
    from langchain_core.prompts import ChatPromptTemplate

    runnable = with_structured_output_fallback(
        _FakeUnsupportedStructuredLLM(), _ConversationInfo
    )

    chain = ChatPromptTemplate.from_messages([("human", "{q}")]) | runnable

    assert callable(chain.invoke)
    assert isinstance(runnable, StructuredOutputFallbackRunnable)


def test_unsupported_verdict_is_cached_and_skips_native_retry():
    """能力探测缓存：同一模型确认不支持后，后续调用不再重复发注定 400 的原生请求。"""
    from internal.lib import structured_output as mod

    class _CountingLLM(_FakeUnsupportedStructuredLLM):
        def __init__(self):
            self.structured_attempts = 0

        def with_structured_output(self, *_args, **_kwargs):
            self.structured_attempts += 1
            return super().with_structured_output(*_args, **_kwargs)

    mod._unsupported_cache.clear()
    llm = _CountingLLM()
    runnable = with_structured_output_fallback(llm, _ConversationInfo)

    first = runnable.invoke("总结一下")
    second = runnable.invoke("再总结一下")

    assert first.name == "测试会话"
    assert second.name == "测试会话"
    # 首次探测 1 次原生尝试；第二次直接走 JSON 文本路径，不再尝试原生
    assert llm.structured_attempts == 1
    mod._unsupported_cache.clear()


def test_cache_key_separates_models():
    """不同模型各自独立判定，避免一个模型的不支持结论污染另一个模型。"""
    from internal.lib import structured_output as mod

    class _LLM:
        def __init__(self, model_name, base_url):
            self.model_name = model_name
            self.openai_api_base = base_url

    key_a = mod._model_cache_key(_LLM("deepseek-v4.1-flash", "https://opencode.ai/zen/go/v1"))
    key_b = mod._model_cache_key(_LLM("gpt-4o-mini", "https://api.openai.com/v1"))
    key_a2 = mod._model_cache_key(_LLM("deepseek-v4.1-flash", "https://opencode.ai/zen/go/v1"))
    assert key_a != key_b
    assert key_a == key_a2
