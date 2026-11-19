from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest

from internal.core.agent.entities.queue_entity import AgentThought, QueueEvent
from internal.entity.conversation_entity import InvokeFrom
from internal.exception import NotFoundException, ValidateErrorException
from internal.model import Conversation, Message
from internal.service.conversation_service import ConversationService


def _build_agent_message_thought(answer: str = "hello", total_token_count: int = 0) -> AgentThought:
    return AgentThought(
        id=uuid4(),
        task_id=uuid4(),
        event=QueueEvent.AGENT_MESSAGE.value,
        answer=answer,
        message=[{"role": "assistant", "content": answer}],
        total_token_count=total_token_count,
        latency=0.1,
    )


def _build_error_thought(observation: str = "boom") -> AgentThought:
    return AgentThought(
        id=uuid4(),
        task_id=uuid4(),
        event=QueueEvent.ERROR.value,
        observation=observation,
        latency=0.1,
    )


def _build_service(monkeypatch, conversation, message):
    service = ConversationService(db=SimpleNamespace())

    def fake_get(model, _id):
        if model is Conversation:
            return conversation
        if model is Message:
            return message
        raise AssertionError(f"unexpected model: {model}")

    def fake_update(target, **kwargs):
        for key, value in kwargs.items():
            setattr(target, key, value)
        return target

    monkeypatch.setattr(service, "get", fake_get)
    monkeypatch.setattr(service, "create", lambda *_args, **_kwargs: SimpleNamespace())
    monkeypatch.setattr(service, "update", fake_update)

    return service


class TestConversationServiceSaveAgentThoughts:
    def test_should_rename_when_conversation_is_new(self, monkeypatch):
        conversation = SimpleNamespace(id=uuid4(), is_new=True, name="自定义会话", summary="")
        message = SimpleNamespace(id=uuid4(), query="你好", answer="", invoke_from=InvokeFrom.ASSISTANT_AGENT.value)
        service = _build_service(monkeypatch, conversation, message)

        rename_calls = []
        monkeypatch.setattr(
            service,
            "_generate_conversation_name_and_update",
            lambda **kwargs: rename_calls.append(kwargs),
        )
        monkeypatch.setattr(service, "_schedule_segment_close", lambda **_kwargs: None)

        service.save_agent_thoughts(
            account_id=uuid4(),
            app_id=uuid4(),
            app_config={"long_term_memory": {"enable": False}},
            conversation_id=conversation.id,
            message_id=message.id,
            agent_thoughts=[_build_agent_message_thought()],
        )

        assert len(rename_calls) == 1
        assert rename_calls[0]["conversation_id"] == conversation.id
        assert rename_calls[0]["query"] == "你好"

    def test_should_rename_when_name_is_default_even_if_not_new(self, monkeypatch):
        conversation = SimpleNamespace(id=uuid4(), is_new=False, name="New Conversation", summary="")
        message = SimpleNamespace(id=uuid4(), query="hello", answer="", invoke_from=InvokeFrom.ASSISTANT_AGENT.value)
        service = _build_service(monkeypatch, conversation, message)

        rename_calls = []
        monkeypatch.setattr(
            service,
            "_generate_conversation_name_and_update",
            lambda **kwargs: rename_calls.append(kwargs),
        )
        monkeypatch.setattr(service, "_schedule_segment_close", lambda **_kwargs: None)

        service.save_agent_thoughts(
            account_id=uuid4(),
            app_id=uuid4(),
            app_config={"long_term_memory": {"enable": False}},
            conversation_id=conversation.id,
            message_id=message.id,
            agent_thoughts=[_build_agent_message_thought()],
        )

        assert len(rename_calls) == 1
        assert rename_calls[0]["conversation_id"] == conversation.id

    def test_should_not_rename_when_not_new_and_name_is_not_default(self, monkeypatch):
        conversation = SimpleNamespace(id=uuid4(), is_new=False, name="项目讨论", summary="")
        message = SimpleNamespace(id=uuid4(), query="hello", answer="", invoke_from=InvokeFrom.ASSISTANT_AGENT.value)
        service = _build_service(monkeypatch, conversation, message)

        rename_calls = []
        monkeypatch.setattr(
            service,
            "_generate_conversation_name_and_update",
            lambda **kwargs: rename_calls.append(kwargs),
        )
        monkeypatch.setattr(service, "_schedule_segment_close", lambda **_kwargs: None)

        service.save_agent_thoughts(
            account_id=uuid4(),
            app_id=uuid4(),
            app_config={"long_term_memory": {"enable": False}},
            conversation_id=conversation.id,
            message_id=message.id,
            agent_thoughts=[_build_agent_message_thought()],
        )

        assert rename_calls == []

    def test_should_schedule_segment_close_regardless_of_long_term_memory(self, monkeypatch):
        conversation = SimpleNamespace(id=uuid4(), is_new=False, name="自定义", summary="old")
        message = SimpleNamespace(id=uuid4(), query="这个问题", answer="", invoke_from=InvokeFrom.ASSISTANT_AGENT.value)
        service = _build_service(monkeypatch, conversation, message)

        summary_calls = []
        monkeypatch.setattr(
            service,
            "_schedule_segment_close",
            lambda **kwargs: summary_calls.append(kwargs),
        )
        monkeypatch.setattr(service, "_generate_conversation_name_and_update", lambda **_kwargs: None)

        service.save_agent_thoughts(
            account_id=uuid4(),
            app_id=uuid4(),
            app_config={"long_term_memory": {"enable": False}},
            conversation_id=conversation.id,
            message_id=message.id,
            agent_thoughts=[_build_agent_message_thought(answer="这是答案")],
        )

        # 分段摘要是上下文治理能力，不再依赖长期记忆开关。
        assert len(summary_calls) == 1
        assert summary_calls[0]["conversation_id"] == conversation.id

    def test_should_mark_message_error_on_error_event(self, monkeypatch):
        conversation = SimpleNamespace(id=uuid4(), is_new=False, name="自定义", summary="")
        message = SimpleNamespace(id=uuid4(), query="hello", answer="", status="", error="")
        service = _build_service(monkeypatch, conversation, message)

        monkeypatch.setattr(service, "_schedule_segment_close", lambda **_kwargs: None)
        monkeypatch.setattr(service, "_generate_conversation_name_and_update", lambda **_kwargs: None)

        service.save_agent_thoughts(
            account_id=uuid4(),
            app_id=uuid4(),
            app_config={"long_term_memory": {"enable": False}},
            conversation_id=conversation.id,
            message_id=message.id,
            agent_thoughts=[_build_error_thought("agent error")],
        )

        assert message.status == QueueEvent.ERROR.value
        assert message.error == "agent error"

    def test_should_consume_compute_units_after_message_usage_saved(self, monkeypatch):
        account_id = uuid4()
        conversation = SimpleNamespace(id=uuid4(), is_new=False, name="自定义", summary="")
        message = SimpleNamespace(id=uuid4(), query="hello", answer="", invoke_from=InvokeFrom.ASSISTANT_AGENT.value)
        service = _build_service(monkeypatch, conversation, message)
        consume_calls = []
        service.credit_service = SimpleNamespace(
            consume_for_message=lambda *args, **kwargs: consume_calls.append((args, kwargs))
        )
        monkeypatch.setattr(service, "_schedule_segment_close", lambda **_kwargs: None)
        monkeypatch.setattr(service, "_generate_conversation_name_and_update", lambda **_kwargs: None)

        service.save_agent_thoughts(
            account_id=account_id,
            app_id=uuid4(),
            app_config={"long_term_memory": {"enable": False}},
            conversation_id=conversation.id,
            message_id=message.id,
            agent_thoughts=[_build_agent_message_thought(total_token_count=2500)],
        )

        assert message.total_token_count == 2500
        assert consume_calls == [((account_id, message.id), {"token_count": 2500})]

    def test_should_skip_compute_consumption_when_usage_is_zero(self, monkeypatch):
        conversation = SimpleNamespace(id=uuid4(), is_new=False, name="自定义", summary="")
        message = SimpleNamespace(id=uuid4(), query="hello", answer="", invoke_from=InvokeFrom.ASSISTANT_AGENT.value)
        service = _build_service(monkeypatch, conversation, message)
        consume_calls = []
        service.credit_service = SimpleNamespace(
            consume_for_message=lambda *args, **kwargs: consume_calls.append((args, kwargs))
        )
        monkeypatch.setattr(service, "_schedule_segment_close", lambda **_kwargs: None)
        monkeypatch.setattr(service, "_generate_conversation_name_and_update", lambda **_kwargs: None)

        service.save_agent_thoughts(
            account_id=uuid4(),
            app_id=uuid4(),
            app_config={"long_term_memory": {"enable": False}},
            conversation_id=conversation.id,
            message_id=message.id,
            agent_thoughts=[_build_agent_message_thought(total_token_count=0)],
        )

        assert consume_calls == []

    def test_should_not_persist_routing_decision_as_user_thought(self, monkeypatch):
        conversation = SimpleNamespace(id=uuid4(), is_new=False, name="自定义", summary="")
        message = SimpleNamespace(id=uuid4(), query="hello", answer="", invoke_from=InvokeFrom.ASSISTANT_AGENT.value)
        service = _build_service(monkeypatch, conversation, message)
        created = []
        monkeypatch.setattr(
            service,
            "create",
            lambda *_args, **_kwargs: created.append(_kwargs) or SimpleNamespace(),
        )
        monkeypatch.setattr(service, "_schedule_segment_close", lambda **_kwargs: None)
        monkeypatch.setattr(service, "_generate_conversation_name_and_update", lambda **_kwargs: None)

        service.save_agent_thoughts(
            account_id=uuid4(),
            app_id=uuid4(),
            app_config={"long_term_memory": {"enable": False}},
            conversation_id=conversation.id,
            message_id=message.id,
            agent_thoughts=[_build_agent_message_thought(answer="这是回答")],
            routing_decision={
                "intent": "tool_task",
                "execution_mode": "single_agent_with_tools",
            },
        )

        assert created
        assert all(item.get("tool") != "orchestrator" for item in created)
        assert all(item.get("thought") != "Orchestrator routing decision" for item in created)


    def test_should_persist_agent_progress_thoughts(self, monkeypatch):
        """用户面任务进度必须落库，否则刷新后步骤清单/智能体卡片整段丢失。"""
        conversation = SimpleNamespace(id=uuid4(), is_new=False, name="自定义", summary="")
        message = SimpleNamespace(id=uuid4(), query="hello", answer="", invoke_from=InvokeFrom.ASSISTANT_AGENT.value)
        service = _build_service(monkeypatch, conversation, message)
        created = []
        monkeypatch.setattr(
            service,
            "create",
            lambda *_args, **_kwargs: created.append(_kwargs) or SimpleNamespace(),
        )
        monkeypatch.setattr(service, "_schedule_segment_close", lambda **_kwargs: None)
        monkeypatch.setattr(service, "_generate_conversation_name_and_update", lambda **_kwargs: None)

        from internal.core.agent.user_progress import (
            ProgressStatus,
            build_tool_progress_thought,
        )

        progress = build_tool_progress_thought(
            task_id=message.id,
            event_id=uuid4(),
            tool_name="search_knowledge_base",
            status=ProgressStatus.SUCCESS,
        )
        service.save_agent_thoughts(
            account_id=uuid4(),
            app_id=uuid4(),
            app_config={"long_term_memory": {"enable": False}},
            conversation_id=conversation.id,
            message_id=message.id,
            agent_thoughts=[progress],
            routing_decision=None,
        )

        persisted = [
            item for item in created
            if item.get("event") == QueueEvent.AGENT_PROGRESS.value
        ]
        assert len(persisted) == 1
        assert persisted[0]["tool_input"]["progress"]["tool_label"] == "知识库检索"


    def test_should_merge_streaming_message_chunks_into_single_row(self, monkeypatch):
        """流式回答的同 id 分块合并为一行：answer 拼接、统计取末条、其余事件不动。

        历史缺陷：438 条 chunk 逐条落库（每条带完整 messages JSONB + 单条 commit）
        使流末尾延迟约 39s，前端一直停在「回答中」。
        """
        conversation = SimpleNamespace(id=uuid4(), is_new=False, name="自定义", summary="")
        message = SimpleNamespace(id=uuid4(), query="hello", answer="", invoke_from=InvokeFrom.ASSISTANT_AGENT.value)
        service = _build_service(monkeypatch, conversation, message)
        created = []
        monkeypatch.setattr(
            service,
            "create",
            lambda *_args, **_kwargs: created.append(_kwargs) or SimpleNamespace(),
        )
        monkeypatch.setattr(service, "_schedule_segment_close", lambda **_kwargs: None)
        monkeypatch.setattr(service, "_generate_conversation_name_and_update", lambda **_kwargs: None)

        stream_id = uuid4()
        action_thought = AgentThought(
            id=uuid4(),
            task_id=uuid4(),
            event=QueueEvent.AGENT_ACTION.value,
            tool="web_search",
            observation="ok",
        )
        chunks = [
            AgentThought(
                id=stream_id,
                task_id=uuid4(),
                event=QueueEvent.AGENT_MESSAGE.value,
                answer=part,
                message=[{"role": "assistant", "content": part}],
                answer_token_count=index,
            )
            for index, part in enumerate(["你", "好", "，我是小钰"], start=1)
        ]

        service.save_agent_thoughts(
            account_id=uuid4(),
            app_id=uuid4(),
            app_config={"long_term_memory": {"enable": False}},
            conversation_id=conversation.id,
            message_id=message.id,
            agent_thoughts=[action_thought, *chunks],
            routing_decision=None,
        )

        message_rows = [
            item for item in created
            if item.get("event") == QueueEvent.AGENT_MESSAGE.value
        ]
        assert len(message_rows) == 1
        assert message_rows[0]["answer"] == "你好，我是小钰"
        assert message_rows[0]["answer_token_count"] == 3
        assert message_rows[0]["message"] == [{"role": "assistant", "content": "，我是小钰"}]
        # 其他事件逐条保留
        assert [item.get("event") for item in created if item.get("event") == QueueEvent.AGENT_ACTION.value] == [
            QueueEvent.AGENT_ACTION.value
        ]
        # 未流式输出时用合并后的完整文本兜底回填
        assert message.answer == "你好，我是小钰"


class TestConversationServiceBasics:
    @pytest.fixture
    def app_ctx(self, app):
        app.config["ASSISTANT_AGENT_ID"] = uuid4()
        with app.app_context():
            yield app

    def _build_service(self) -> ConversationService:
        return ConversationService(db=SimpleNamespace(session=SimpleNamespace()))

    @pytest.fixture(autouse=True)
    def _clear_conversation_name_cache(self):
        with ConversationService._conversation_name_cache_lock:
            ConversationService._conversation_name_cache.clear()
        yield
        with ConversationService._conversation_name_cache_lock:
            ConversationService._conversation_name_cache.clear()

    def test_set_cached_conversation_name_should_evict_oldest_when_limit_exceeded(self):
        original_limit = ConversationService._conversation_name_cache_limit
        ConversationService._conversation_name_cache_limit = 1
        try:
            first_id = uuid4()
            second_id = uuid4()
            ConversationService._set_cached_conversation_name(first_id, "q1", "n1")
            ConversationService._set_cached_conversation_name(second_id, "q2", "n2")

            assert ConversationService._get_cached_conversation_name(first_id, "q1") is None
            assert ConversationService._get_cached_conversation_name(second_id, "q2") == "n2"
        finally:
            ConversationService._conversation_name_cache_limit = original_limit

    def test_generate_conversation_name_should_truncate_long_query_and_remove_newline(self, monkeypatch):
        captured_query = {}

        class _Prompt:
            def __or__(self, other):
                return other

        class _StructuredLLM:
            def invoke(self, payload, **_kwargs):
                captured_query["value"] = payload["query"]
                return SimpleNamespace(subject="会话标题")

        monkeypatch.setattr(
            "internal.service.conversation_service.ChatPromptTemplate.from_messages",
            lambda _messages: _Prompt(),
        )
        monkeypatch.setattr(
            "internal.service.conversation_service.ConversationService._load_summary_llm",
            lambda: SimpleNamespace(
                with_structured_output=lambda _schema: _StructuredLLM(),
            ),
        )

        query = ("a" * 1200) + "\n" + ("b" * 1201)
        name = ConversationService.generate_conversation_name(query)

        normalized_query = captured_query["value"]
        assert name == "会话标题"
        assert "\n" not in normalized_query
        assert "...[TRUNCATED]..." in normalized_query
        assert normalized_query.startswith("a" * 300)
        assert normalized_query.endswith("b" * 300)

    def test_generate_conversation_name_should_fallback_when_subject_extract_failed(self, monkeypatch):
        class _Prompt:
            def __or__(self, other):
                return other

        class _ConversationInfo:
            def __init__(self):
                self._read_count = 0

            @property
            def subject(self):
                # 第一次读取用于 hasattr，第二次读取模拟运行期异常，覆盖异常兜底分支。
                self._read_count += 1
                if self._read_count == 1:
                    return "中间值"
                raise RuntimeError("subject read failed")

        class _StructuredLLM:
            def invoke(self, _payload, **_kwargs):
                return _ConversationInfo()

        logged = {}
        monkeypatch.setattr(
            "internal.service.conversation_service.ChatPromptTemplate.from_messages",
            lambda _messages: _Prompt(),
        )
        monkeypatch.setattr(
            "internal.service.conversation_service.ConversationService._load_summary_llm",
            lambda: SimpleNamespace(
                with_structured_output=lambda _schema: _StructuredLLM(),
            ),
        )
        monkeypatch.setattr(
            "internal.service.conversation_service.logging.exception",
            lambda message: logged.setdefault("message", message),
        )

        name = ConversationService.generate_conversation_name("hello")

        assert name == "新的会话"
        assert "提取会话名称出错" in logged["message"]

    def test_generate_conversation_name_should_truncate_long_subject(self, monkeypatch):
        class _Prompt:
            def __or__(self, other):
                return other

        class _StructuredLLM:
            def invoke(self, _payload, **_kwargs):
                return SimpleNamespace(subject="x" * 130)

        monkeypatch.setattr(
            "internal.service.conversation_service.ChatPromptTemplate.from_messages",
            lambda _messages: _Prompt(),
        )
        monkeypatch.setattr(
            "internal.service.conversation_service.ConversationService._load_summary_llm",
            lambda: SimpleNamespace(
                with_structured_output=lambda _schema: _StructuredLLM(),
            ),
        )

        name = ConversationService.generate_conversation_name("hello")

        assert name.endswith("...")
        assert len(name) == 123

    def test_generate_conversation_name_should_return_default_when_subject_missing(self, monkeypatch):
        class _Prompt:
            def __or__(self, other):
                return other

        class _StructuredLLM:
            def invoke(self, _payload, **_kwargs):
                return SimpleNamespace()

        monkeypatch.setattr(
            "internal.service.conversation_service.ChatPromptTemplate.from_messages",
            lambda _messages: _Prompt(),
        )
        monkeypatch.setattr(
            "internal.service.conversation_service.ConversationService._load_summary_llm",
            lambda: SimpleNamespace(
                with_structured_output=lambda _schema: _StructuredLLM(),
            ),
        )

        name = ConversationService.generate_conversation_name("hello")

        assert name == "新的会话"

    def test_generate_suggested_questions_should_limit_to_three(self, monkeypatch):
        captured_histories = {}

        class _Prompt:
            def __or__(self, other):
                return other

        class _StructuredLLM:
            def invoke(self, payload, **_kwargs):
                captured_histories["value"] = payload["histories"]
                return SimpleNamespace(questions=["q1", "q2", "q3", "q4"])

        monkeypatch.setattr(
            "internal.service.conversation_service.ChatPromptTemplate.from_messages",
            lambda _messages: _Prompt(),
        )
        monkeypatch.setattr(
            "internal.service.conversation_service.ConversationService._load_summary_llm",
            lambda: SimpleNamespace(
                with_structured_output=lambda _schema: _StructuredLLM(),
            ),
        )

        questions = ConversationService.generate_suggested_questions("Human: hi\nAI: hello")

        assert captured_histories["value"] == "Human: hi\nAI: hello"
        assert questions == ["q1", "q2", "q3"]

    def test_generate_suggested_questions_should_fallback_on_extract_error(self, monkeypatch):
        class _Prompt:
            def __or__(self, other):
                return other

        class _SuggestedQuestions:
            def __init__(self):
                self._read_count = 0

            @property
            def questions(self):
                # 与会话命名一致，第一次用于 hasattr，第二次故障触发异常兜底。
                self._read_count += 1
                if self._read_count == 1:
                    return ["候选问题"]
                raise RuntimeError("questions read failed")

        class _StructuredLLM:
            def invoke(self, _payload, **_kwargs):
                return _SuggestedQuestions()

        logged = {}
        monkeypatch.setattr(
            "internal.service.conversation_service.ChatPromptTemplate.from_messages",
            lambda _messages: _Prompt(),
        )
        monkeypatch.setattr(
            "internal.service.conversation_service.ConversationService._load_summary_llm",
            lambda: SimpleNamespace(
                with_structured_output=lambda _schema: _StructuredLLM(),
            ),
        )
        monkeypatch.setattr(
            "internal.service.conversation_service.logging.exception",
            lambda message: logged.setdefault("message", message),
        )

        questions = ConversationService.generate_suggested_questions("history")

        assert questions == []
        assert "生成建议问题出错" in logged["message"]

    def test_generate_suggested_questions_should_return_empty_when_questions_missing(self, monkeypatch):
        class _Prompt:
            def __or__(self, other):
                return other

        class _StructuredLLM:
            def invoke(self, _payload, **_kwargs):
                return SimpleNamespace()

        monkeypatch.setattr(
            "internal.service.conversation_service.ChatPromptTemplate.from_messages",
            lambda _messages: _Prompt(),
        )
        monkeypatch.setattr(
            "internal.service.conversation_service.ConversationService._load_summary_llm",
            lambda: SimpleNamespace(
                with_structured_output=lambda _schema: _StructuredLLM(),
            ),
        )

        questions = ConversationService.generate_suggested_questions("history")

        assert questions == []

    def test_generate_conversation_name_and_update_should_update_name(self, monkeypatch):
        service = self._build_service()
        conversation = SimpleNamespace(id=uuid4(), name="旧名字")
        monkeypatch.setattr(service, "get", lambda *_args, **_kwargs: conversation)
        monkeypatch.setattr(service, "generate_conversation_name", lambda _query, **_kwargs: "新名字")
        updates = []
        monkeypatch.setattr(
            service,
            "update",
            lambda target, **kwargs: updates.append((target, kwargs)) or target,
        )

        service._generate_conversation_name_and_update(
            conversation_id=conversation.id,
            query="如何写测试",
        )

        assert updates == [(conversation, {"name": "新名字"})]

    def test_generate_conversation_name_and_update_should_reuse_cached_name_for_same_query(self, monkeypatch):
        service = self._build_service()
        conversation = SimpleNamespace(id=uuid4(), name="旧名字")
        monkeypatch.setattr(service, "get", lambda *_args, **_kwargs: conversation)

        generate_calls = []
        monkeypatch.setattr(
            service,
            "generate_conversation_name",
            lambda query, **_kwargs: generate_calls.append(query) or "缓存主题",
        )
        updates = []

        def _fake_update(target, **kwargs):
            updates.append((target, kwargs))
            for key, value in kwargs.items():
                setattr(target, key, value)
            return target

        monkeypatch.setattr(service, "update", _fake_update)

        service._generate_conversation_name_and_update(
            conversation_id=conversation.id,
            query="你好\n世界",
        )
        service._generate_conversation_name_and_update(
            conversation_id=conversation.id,
            query="你好\n世界",
        )

        assert len(generate_calls) == 1
        assert updates == [(conversation, {"name": "缓存主题"})]

    def test_generate_conversation_name_and_update_should_update_when_cache_hit_with_different_name(self, monkeypatch):
        service = self._build_service()
        conversation = SimpleNamespace(id=uuid4(), name="旧名字")
        monkeypatch.setattr(service, "get", lambda *_args, **_kwargs: conversation)

        normalized_query = ConversationService._normalize_conversation_name_query("同一个问题")
        ConversationService._set_cached_conversation_name(conversation.id, normalized_query, "缓存主题")
        updates = []
        monkeypatch.setattr(
            service,
            "update",
            lambda target, **kwargs: updates.append((target, kwargs)) or target,
        )

        service._generate_conversation_name_and_update(
            conversation_id=conversation.id,
            query="同一个问题",
        )

        assert updates == [(conversation, {"name": "缓存主题"})]

    def test_generate_conversation_name_and_update_should_regenerate_when_query_changed(self, monkeypatch):
        service = self._build_service()
        conversation = SimpleNamespace(id=uuid4(), name="旧名字")
        monkeypatch.setattr(service, "get", lambda *_args, **_kwargs: conversation)

        generate_calls = []

        def _fake_generate(query, **_kwargs):
            generate_calls.append(query)
            return f"主题:{query}"

        monkeypatch.setattr(service, "generate_conversation_name", _fake_generate)
        updates = []

        def _fake_update(target, **kwargs):
            updates.append((target, kwargs))
            for key, value in kwargs.items():
                setattr(target, key, value)
            return target

        monkeypatch.setattr(service, "update", _fake_update)

        service._generate_conversation_name_and_update(
            conversation_id=conversation.id,
            query="第一个问题",
        )
        service._generate_conversation_name_and_update(
            conversation_id=conversation.id,
            query="第二个问题",
        )

        assert len(generate_calls) == 2
        assert updates == [
            (conversation, {"name": "主题:第一个问题"}),
            (conversation, {"name": "主题:第二个问题"}),
        ]

    def test_generate_conversation_name_and_update_should_skip_update_when_generated_name_unchanged(self, monkeypatch):
        service = self._build_service()
        conversation = SimpleNamespace(id=uuid4(), name="固定主题")
        monkeypatch.setattr(service, "get", lambda *_args, **_kwargs: conversation)
        monkeypatch.setattr(service, "generate_conversation_name", lambda _query, **_kwargs: "固定主题")
        updates = []
        monkeypatch.setattr(
            service,
            "update",
            lambda target, **kwargs: updates.append((target, kwargs)) or target,
        )

        service._generate_conversation_name_and_update(
            conversation_id=conversation.id,
            query="新问题",
        )

        assert updates == []

    def test_set_cached_conversation_name_should_evict_oldest_when_exceeding_limit(self):
        original_limit = ConversationService._conversation_name_cache_limit
        try:
            ConversationService._conversation_name_cache_limit = 1
            first_id = uuid4()
            second_id = uuid4()

            ConversationService._set_cached_conversation_name(first_id, "q1", "n1")
            ConversationService._set_cached_conversation_name(second_id, "q2", "n2")

            assert ConversationService._get_cached_conversation_name(first_id, "q1") is None
            assert ConversationService._get_cached_conversation_name(second_id, "q2") == "n2"
        finally:
            ConversationService._conversation_name_cache_limit = original_limit

    def test_get_message_should_raise_when_message_not_owned(self, monkeypatch):
        service = self._build_service()
        account = SimpleNamespace(id=uuid4())
        message = SimpleNamespace(created_by=uuid4(), is_deleted=False)
        monkeypatch.setattr(service, "get", lambda *_args, **_kwargs: message)

        with pytest.raises(NotFoundException):
            service.get_message(uuid4(), account)

    def test_get_message_should_return_when_message_owned_and_not_deleted(self, monkeypatch):
        service = self._build_service()
        account = SimpleNamespace(id=uuid4())
        message = SimpleNamespace(created_by=account.id, is_deleted=False)
        monkeypatch.setattr(service, "get", lambda *_args, **_kwargs: message)

        result = service.get_message(uuid4(), account)

        assert result is message

    def test_get_conversation_should_raise_when_not_owned_or_deleted(self, monkeypatch):
        service = self._build_service()
        account = SimpleNamespace(id=uuid4())
        conversation = SimpleNamespace(created_by=uuid4(), is_deleted=False)
        monkeypatch.setattr(service, "get", lambda *_args, **_kwargs: conversation)

        with pytest.raises(NotFoundException):
            service.get_conversation(uuid4(), account)

    def test_get_conversation_should_return_when_owned_and_not_deleted(self, monkeypatch):
        service = self._build_service()
        account = SimpleNamespace(id=uuid4())
        conversation = SimpleNamespace(id=uuid4(), created_by=account.id, is_deleted=False)
        monkeypatch.setattr(service, "get", lambda *_args, **_kwargs: conversation)

        result = service.get_conversation(conversation.id, account)

        assert result is conversation

    def test_get_execution_target_maps_null_to_cloud_and_id_to_device(self, monkeypatch):
        service = self._build_service()
        account = SimpleNamespace(id=uuid4())
        conversation = SimpleNamespace(
            id=uuid4(), created_by=account.id, is_deleted=False, desktop_device_id=None
        )
        monkeypatch.setattr(service, "get", lambda *_args, **_kwargs: conversation)

        assert service.get_execution_target(conversation.id, account).is_cloud is True

        conversation.desktop_device_id = "device-1"
        target = service.get_execution_target(conversation.id, account)
        assert target.is_device is True
        assert target.device_id == "device-1"

    def test_update_execution_target_cloud_clears_binding(self, monkeypatch):
        service = self._build_service()
        account = SimpleNamespace(id=uuid4())
        conversation = SimpleNamespace(
            id=uuid4(),
            created_by=account.id,
            is_deleted=False,
            desktop_device_id="device-1",
        )
        monkeypatch.setattr(
            service, "get_conversation", lambda *_args, **_kwargs: conversation
        )
        updates = []
        monkeypatch.setattr(
            service,
            "update",
            lambda target, **kwargs: updates.append((target, kwargs)) or target,
        )

        target = service.update_execution_target(
            conversation.id, account, scope="cloud"
        )

        assert target.is_cloud is True
        assert updates == [(conversation, {"desktop_device_id": None})]

    def test_update_execution_target_device_validates_bindable(self, monkeypatch):
        service = self._build_service()
        account = SimpleNamespace(id=uuid4())
        conversation = SimpleNamespace(
            id=uuid4(),
            created_by=account.id,
            is_deleted=False,
            desktop_device_id=None,
        )
        monkeypatch.setattr(
            service, "get_conversation", lambda *_args, **_kwargs: conversation
        )
        updates = []
        monkeypatch.setattr(
            service,
            "update",
            lambda target, **kwargs: updates.append((target, kwargs)) or target,
        )

        from internal.service.desktop_device_service import DesktopDeviceService

        monkeypatch.setattr(
            DesktopDeviceService,
            "device_bindable",
            lambda self, account_id, device_id: device_id == "device-1",
        )

        target = service.update_execution_target(
            conversation.id, account, scope="device", device_id="device-1"
        )

        assert target.is_device is True
        assert updates == [(conversation, {"desktop_device_id": "device-1"})]

        with pytest.raises(NotFoundException):
            service.update_execution_target(
                conversation.id, account, scope="device", device_id="device-2"
            )

    def test_delete_message_should_mark_message_deleted_when_conversation_matched(self, monkeypatch):
        service = self._build_service()
        account = SimpleNamespace(id=uuid4())
        conversation = SimpleNamespace(id=uuid4(), created_by=account.id, is_deleted=False)
        message = SimpleNamespace(id=uuid4(), conversation_id=conversation.id, created_by=account.id, is_deleted=False)

        monkeypatch.setattr(service, "get_conversation", lambda *_args, **_kwargs: conversation)
        monkeypatch.setattr(service, "get_message", lambda *_args, **_kwargs: message)
        updates = []
        monkeypatch.setattr(
            service,
            "update",
            lambda target, **kwargs: updates.append((target, kwargs)) or target,
        )

        result = service.delete_message(conversation.id, message.id, account)

        assert result is message
        assert updates == [(message, {"is_deleted": True})]

    def test_delete_message_should_raise_when_message_not_in_conversation(self, monkeypatch):
        service = self._build_service()
        account = SimpleNamespace(id=uuid4())
        conversation = SimpleNamespace(id=uuid4(), created_by=account.id, is_deleted=False)
        message = SimpleNamespace(id=uuid4(), conversation_id=uuid4(), created_by=account.id, is_deleted=False)

        monkeypatch.setattr(service, "get_conversation", lambda *_args, **_kwargs: conversation)
        monkeypatch.setattr(service, "get_message", lambda *_args, **_kwargs: message)

        with pytest.raises(NotFoundException):
            service.delete_message(conversation.id, message.id, account)

    def test_update_conversation_should_delegate_update(self, monkeypatch):
        service = self._build_service()
        account = SimpleNamespace(id=uuid4())
        conversation = SimpleNamespace(id=uuid4(), created_by=account.id, is_deleted=False, name="旧名字")

        monkeypatch.setattr(service, "get_conversation", lambda *_args, **_kwargs: conversation)
        updates = []
        monkeypatch.setattr(
            service,
            "update",
            lambda target, **kwargs: updates.append((target, kwargs)) or target,
        )

        result = service.update_conversation(conversation.id, account, name="新名字")

        assert result is conversation
        assert updates == [(conversation, {"name": "新名字"})]

    def test_get_conversation_messages_with_page_should_paginate_and_load_messages(self, monkeypatch):
        service = self._build_service()
        account = SimpleNamespace(id=uuid4())
        conversation_id = uuid4()
        conversation = SimpleNamespace(id=conversation_id, created_by=account.id, is_deleted=False)
        message_1 = SimpleNamespace(id=uuid4())
        message_2 = SimpleNamespace(id=uuid4())

        class _Query:
            def __init__(self, all_result=None):
                self._all_result = all_result if all_result is not None else []
                self.filter_calls = []
                self.order_by_calls = []

            def join(self, *_args, **_kwargs):
                return self

            def filter(self, *args, **_kwargs):
                self.filter_calls.append(args)
                return self

            def order_by(self, *_args, **_kwargs):
                self.order_by_calls.append(_args)
                return self

            def options(self, *_args, **_kwargs):
                return self

            def all(self):
                return self._all_result

        id_query = _Query()
        message_query = _Query(all_result=[message_1, message_2])

        class _Session:
            def query(self, model):
                if getattr(model, "key", "") == "id":
                    return id_query
                if getattr(model, "__name__", "") == "MessageFeedback":
                    return _Query()
                return message_query

        class _Paginator:
            def __init__(self, db, req):
                self.db = db
                self.req = req
                self.paginate_called = False

            def paginate(self, query):
                self.paginate_called = True
                assert query is id_query
                return [message_1.id, message_2.id]

        service.db = SimpleNamespace(session=_Session())
        req = SimpleNamespace(created_at=SimpleNamespace(data=1704067200))
        monkeypatch.setattr(service, "get_conversation", lambda *_args, **_kwargs: conversation)
        monkeypatch.setattr("internal.service.conversation_service.Paginator", _Paginator)

        messages, paginator = service.get_conversation_messages_with_page(
            conversation_id=conversation_id,
            req=req,
            account=account,
        )

        assert messages == [message_1, message_2]
        assert isinstance(paginator, _Paginator)
        assert paginator.paginate_called is True
        assert len(id_query.filter_calls[0]) == 5
        assert message_query.filter_calls[0][0].right.value == [message_1.id, message_2.id]
        assert tuple(str(arg) for arg in id_query.order_by_calls[0]) == (
            "message.created_at DESC",
            "message.id DESC",
        )
        assert tuple(str(arg) for arg in message_query.order_by_calls[0]) == (
            "message.created_at DESC",
            "message.id DESC",
        )

    def test_get_conversation_messages_with_page_should_normalize_row_like_paginated_ids(
        self, monkeypatch
    ):
        service = self._build_service()
        account = SimpleNamespace(id=uuid4())
        conversation_id = uuid4()
        conversation = SimpleNamespace(id=conversation_id, created_by=account.id, is_deleted=False)
        message = SimpleNamespace(id=uuid4())

        class _RowLike:
            def __init__(self, value):
                self._mapping = {"id": value}

        class _Query:
            def __init__(self, all_result=None):
                self._all_result = all_result if all_result is not None else []
                self.filter_calls = []

            def join(self, *_args, **_kwargs):
                return self

            def filter(self, *args, **_kwargs):
                self.filter_calls.append(args)
                return self

            def order_by(self, *_args, **_kwargs):
                return self

            def options(self, *_args, **_kwargs):
                return self

            def all(self):
                return self._all_result

        id_query = _Query()
        message_query = _Query(all_result=[message])

        class _Session:
            def query(self, model):
                if getattr(model, "key", "") == "id":
                    return id_query
                if getattr(model, "__name__", "") == "MessageFeedback":
                    return _Query()
                return message_query

        class _Paginator:
            def __init__(self, db, req):
                pass

            def paginate(self, query):
                assert query is id_query
                return [_RowLike(message.id)]

        service.db = SimpleNamespace(session=_Session())
        req = SimpleNamespace(created_at=SimpleNamespace(data=None))
        monkeypatch.setattr(service, "get_conversation", lambda *_args, **_kwargs: conversation)
        monkeypatch.setattr("internal.service.conversation_service.Paginator", _Paginator)

        messages, _paginator = service.get_conversation_messages_with_page(
            conversation_id=conversation_id,
            req=req,
            account=account,
        )

        assert messages == [message]
        assert message_query.filter_calls[0][0].right.value == [message.id]

    def test_get_conversation_messages_with_page_should_skip_created_at_filter_when_absent(self, monkeypatch):
        service = self._build_service()
        account = SimpleNamespace(id=uuid4())
        conversation_id = uuid4()
        conversation = SimpleNamespace(id=conversation_id, created_by=account.id, is_deleted=False)
        message = SimpleNamespace(id=uuid4())

        class _Query:
            def __init__(self, all_result=None):
                self._all_result = all_result if all_result is not None else []
                self.filter_calls = []

            def join(self, *_args, **_kwargs):
                return self

            def filter(self, *args, **_kwargs):
                self.filter_calls.append(args)
                return self

            def order_by(self, *_args, **_kwargs):
                return self

            def options(self, *_args, **_kwargs):
                return self

            def all(self):
                return self._all_result

        id_query = _Query()
        message_query = _Query(all_result=[message])

        class _Session:
            def query(self, model):
                if getattr(model, "key", "") == "id":
                    return id_query
                if getattr(model, "__name__", "") == "MessageFeedback":
                    return _Query()
                return message_query

        class _Paginator:
            def __init__(self, db, req):
                pass

            def paginate(self, query):
                assert query is id_query
                return [message.id]

        service.db = SimpleNamespace(session=_Session())
        req = SimpleNamespace(created_at=SimpleNamespace(data=None))
        monkeypatch.setattr(service, "get_conversation", lambda *_args, **_kwargs: conversation)
        monkeypatch.setattr("internal.service.conversation_service.Paginator", _Paginator)

        messages, _paginator = service.get_conversation_messages_with_page(
            conversation_id=conversation_id,
            req=req,
            account=account,
        )

        assert messages == [message]
        assert len(id_query.filter_calls[0]) == 4

    def test_delete_conversation_should_mark_deleted(self, monkeypatch):
        service = self._build_service()
        account = SimpleNamespace(id=uuid4(), assistant_agent_conversation_id=None)
        conversation = SimpleNamespace(
            id=uuid4(),
            created_by=account.id,
            is_deleted=False,
            invoke_from=InvokeFrom.WEB_APP.value,
            app_id=uuid4(),
        )
        monkeypatch.setattr(service, "get_conversation", lambda *_args, **_kwargs: conversation)
        updates = []
        monkeypatch.setattr(
            service,
            "update",
            lambda target, **kwargs: updates.append((target, kwargs)) or target,
        )

        result = service.delete_conversation(conversation.id, account)

        assert result is conversation
        assert updates == [(conversation, {"is_deleted": True})]

    def test_batch_delete_conversations_should_delete_each_and_report_failures(self, monkeypatch):
        service = self._build_service()
        account = SimpleNamespace(id=uuid4())
        ids = [uuid4(), uuid4(), uuid4()]
        calls = []

        def fake_delete(conversation_id, _account, *, retention_days=None):
            calls.append((conversation_id, retention_days))
            if conversation_id == ids[1]:
                raise NotFoundException("该会话不存在或被删除")
            return SimpleNamespace(id=conversation_id)

        monkeypatch.setattr(service, "delete_conversation", fake_delete)

        result = service.batch_delete_conversations(
            [ids[0], ids[1], ids[0], ids[2]],
            account,
            retention_days=7,
        )

        assert result == {"deleted_count": 2, "failed_ids": [str(ids[1])]}
        # 重复 id 只删一次；失败项不中断后续删除
        assert calls == [(ids[0], 7), (ids[1], 7), (ids[2], 7)]

    def test_batch_delete_conversations_should_reject_empty_and_oversized_batches(self):
        service = self._build_service()
        account = SimpleNamespace(id=uuid4())

        with pytest.raises(ValidateErrorException):
            service.batch_delete_conversations([], account)
        with pytest.raises(ValidateErrorException):
            service.batch_delete_conversations([uuid4() for _ in range(201)], account)

    def test_get_recent_conversations_should_return_assistant_and_debugger_items(self, app_ctx):
        service = self._build_service()
        account_id = uuid4()
        now = datetime(2026, 3, 1, tzinfo=UTC)
        assistant_conversation = SimpleNamespace(
            id=uuid4(),
            name="助手会话",
            created_by=account_id,
            is_deleted=False,
            created_at=now,
            invoke_from=None,
            desktop_device_id=None,
        )
        debugger_conversation = SimpleNamespace(
            id=uuid4(),
            name="调试会话",
            created_by=account_id,
            is_deleted=False,
            created_at=now,
            invoke_from=None,
            desktop_device_id=None,
        )
        app = SimpleNamespace(
            id=uuid4(),
            name="调试应用",
            account_id=account_id,
            debug_conversation_id=debugger_conversation.id,
        )
        message_assistant = SimpleNamespace(
            id=uuid4(),
            conversation_id=assistant_conversation.id,
            invoke_from=InvokeFrom.ASSISTANT_AGENT.value,
            app_id=None,
            query="你好",
            answer="你好，我是助手",
            created_at=now,
        )
        message_debugger = SimpleNamespace(
            id=uuid4(),
            conversation_id=debugger_conversation.id,
            invoke_from=InvokeFrom.DEBUGGER.value,
            app_id=app.id,
            query="调试问题",
            answer="调试结果",
            created_at=now,
        )
        duplicated_old_message = SimpleNamespace(
            id=uuid4(),
            conversation_id=assistant_conversation.id,
            invoke_from=InvokeFrom.ASSISTANT_AGENT.value,
            app_id=None,
            query="旧问题",
            answer="旧答案",
            created_at=now,
        )

        class _Query:
            def __init__(self, all_result):
                self._all_result = all_result

            def join(self, *_args, **_kwargs):
                return self

            def filter(self, *_args, **_kwargs):
                return self

            def order_by(self, *_args, **_kwargs):
                return self

            def limit(self, *_args, **_kwargs):
                return self

            def all(self):
                return self._all_result

        class _Session:
            def query(self, model):
                model_name = getattr(model, "__name__", "")
                if model_name == "Message":
                    return _Query([message_assistant, message_debugger, duplicated_old_message])
                if model_name == "Conversation":
                    return _Query([assistant_conversation, debugger_conversation])
                if model_name == "App":
                    return _Query([app])
                raise AssertionError(f"unexpected query model: {model_name}")

        service.db = SimpleNamespace(session=_Session())
        account = SimpleNamespace(
            id=account_id,
            assistant_agent_conversation_id=assistant_conversation.id,
        )

        conversations = service.get_recent_conversations(account, limit=20)

        assert len(conversations) == 2
        assert conversations[0]["source_type"] == "assistant_agent"
        assert conversations[0]["is_active"] is True
        assert conversations[1]["source_type"] == "app_debugger"
        assert conversations[1]["app_name"] == "调试应用"
        assert conversations[1]["app_id"] == str(app.id)
        assert conversations[1]["is_active"] is True

    def test_get_recent_conversations_should_return_empty_when_no_recent_messages(self):
        service = self._build_service()
        account = SimpleNamespace(id=uuid4(), assistant_agent_conversation_id=None)

        class _Query:
            def join(self, *_args, **_kwargs):
                return self

            def filter(self, *_args, **_kwargs):
                return self

            def order_by(self, *_args, **_kwargs):
                return self

            def limit(self, *_args, **_kwargs):
                return self

            @staticmethod
            def all():
                return []

        service.db = SimpleNamespace(session=SimpleNamespace(query=lambda _model: _Query()))

        assert service.get_recent_conversations(account, limit=20) == []

    def test_get_recent_conversations_should_break_after_reaching_limit(self, app_ctx):
        service = self._build_service()
        account_id = uuid4()
        now = datetime(2026, 3, 1, tzinfo=UTC)
        conversation_a = SimpleNamespace(id=uuid4(), desktop_device_id=None, name="A", created_at=now, created_by=account_id, is_deleted=False, invoke_from=None)
        conversation_b = SimpleNamespace(id=uuid4(), desktop_device_id=None, name="B", created_at=now, created_by=account_id, is_deleted=False, invoke_from=None)
        message_a = SimpleNamespace(id=uuid4(), conversation_id=conversation_a.id, invoke_from=InvokeFrom.ASSISTANT_AGENT.value, app_id=None, query="A", answer="A-answer", created_at=now)
        message_b = SimpleNamespace(id=uuid4(), conversation_id=conversation_b.id, invoke_from=InvokeFrom.ASSISTANT_AGENT.value, app_id=None, query="B", answer="B-answer", created_at=now)

        class _Query:
            def __init__(self, all_result):
                self._all_result = all_result

            def join(self, *_args, **_kwargs):
                return self

            def filter(self, *_args, **_kwargs):
                return self

            def order_by(self, *_args, **_kwargs):
                return self

            def limit(self, *_args, **_kwargs):
                return self

            def all(self):
                return self._all_result

        class _Session:
            def query(self, model):
                model_name = getattr(model, "__name__", "")
                if model_name == "Message":
                    return _Query([message_a, message_b])
                if model_name == "Conversation":
                    return _Query([conversation_a, conversation_b])
                if model_name == "App":
                    return _Query([])
                raise AssertionError(f"unexpected model: {model_name}")

        service.db = SimpleNamespace(session=_Session())
        account = SimpleNamespace(id=account_id, assistant_agent_conversation_id=conversation_a.id)

        conversations = service.get_recent_conversations(account, limit=1)

        assert len(conversations) == 1
        assert conversations[0]["id"] == str(conversation_a.id)

    def test_get_recent_conversations_should_skip_message_when_conversation_not_found(self, app_ctx):
        service = self._build_service()
        account_id = uuid4()
        now = datetime(2026, 3, 1, tzinfo=UTC)
        message = SimpleNamespace(
            id=uuid4(),
            conversation_id=uuid4(),
            invoke_from=InvokeFrom.ASSISTANT_AGENT.value,
            app_id=None,
            query="missing",
            answer="missing-answer",
            created_at=now,
        )

        class _Query:
            def __init__(self, all_result):
                self._all_result = all_result

            def join(self, *_args, **_kwargs):
                return self

            def filter(self, *_args, **_kwargs):
                return self

            def order_by(self, *_args, **_kwargs):
                return self

            def limit(self, *_args, **_kwargs):
                return self

            def all(self):
                return self._all_result

        class _Session:
            def query(self, model):
                model_name = getattr(model, "__name__", "")
                if model_name == "Message":
                    return _Query([message])
                if model_name == "Conversation":
                    return _Query([])
                if model_name == "App":
                    return _Query([])
                raise AssertionError(f"unexpected model: {model_name}")

        service.db = SimpleNamespace(session=_Session())
        account = SimpleNamespace(id=account_id, assistant_agent_conversation_id=None)

        assert service.get_recent_conversations(account, limit=20) == []

    def test_get_recent_conversations_should_skip_debugger_message_when_app_not_found(self, app_ctx):
        service = self._build_service()
        account_id = uuid4()
        now = datetime(2026, 3, 1, tzinfo=UTC)
        conversation = SimpleNamespace(id=uuid4(), name="debug", created_by=account_id, is_deleted=False, created_at=now)
        message = SimpleNamespace(
            id=uuid4(),
            conversation_id=conversation.id,
            invoke_from=InvokeFrom.DEBUGGER.value,
            app_id=uuid4(),
            query="debug",
            answer="debug-answer",
            created_at=now,
        )

        class _Query:
            def __init__(self, all_result):
                self._all_result = all_result

            def join(self, *_args, **_kwargs):
                return self

            def filter(self, *_args, **_kwargs):
                return self

            def order_by(self, *_args, **_kwargs):
                return self

            def limit(self, *_args, **_kwargs):
                return self

            def all(self):
                return self._all_result

        class _Session:
            def query(self, model):
                model_name = getattr(model, "__name__", "")
                if model_name == "Message":
                    return _Query([message])
                if model_name == "Conversation":
                    return _Query([conversation])
                if model_name == "App":
                    return _Query([])
                raise AssertionError(f"unexpected model: {model_name}")

        service.db = SimpleNamespace(session=_Session())
        account = SimpleNamespace(id=account_id, assistant_agent_conversation_id=None)

        assert service.get_recent_conversations(account, limit=20) == []

    def test_delete_conversation_should_clear_assistant_agent_pointer(self, monkeypatch):
        service = self._build_service()
        account = SimpleNamespace(id=uuid4(), assistant_agent_conversation_id=uuid4())
        conversation = SimpleNamespace(
            id=account.assistant_agent_conversation_id,
            created_by=account.id,
            is_deleted=False,
            invoke_from=InvokeFrom.ASSISTANT_AGENT.value,
            app_id=None,
        )
        monkeypatch.setattr(service, "get_conversation", lambda *_args, **_kwargs: conversation)
        clear_calls = []
        monkeypatch.setattr(service, "_clear_cached_conversation_name", lambda conversation_id: clear_calls.append(conversation_id))
        updates = []
        monkeypatch.setattr(
            service,
            "update",
            lambda target, **kwargs: updates.append((target, kwargs)) or target,
        )

        service.delete_conversation(conversation.id, account)

        assert updates[0] == (account, {"assistant_agent_conversation_id": None})
        assert updates[1] == (conversation, {"is_deleted": True})
        assert clear_calls == [conversation.id]

    def test_delete_conversation_should_clear_debugger_app_pointer(self, monkeypatch):
        service = self._build_service()
        account = SimpleNamespace(id=uuid4(), assistant_agent_conversation_id=None)
        app = SimpleNamespace(id=uuid4(), account_id=account.id, debug_conversation_id=uuid4())
        conversation = SimpleNamespace(
            id=app.debug_conversation_id,
            created_by=account.id,
            is_deleted=False,
            invoke_from=InvokeFrom.DEBUGGER.value,
            app_id=app.id,
        )
        monkeypatch.setattr(service, "get_conversation", lambda *_args, **_kwargs: conversation)
        monkeypatch.setattr(service, "get", lambda *_args, **_kwargs: app)
        clear_calls = []
        monkeypatch.setattr(service, "_clear_cached_conversation_name", lambda conversation_id: clear_calls.append(conversation_id))
        updates = []
        monkeypatch.setattr(
            service,
            "update",
            lambda target, **kwargs: updates.append((target, kwargs)) or target,
        )

        service.delete_conversation(conversation.id, account)

        assert updates[0] == (app, {"debug_conversation_id": None})
        assert updates[1] == (conversation, {"is_deleted": True})
        assert clear_calls == [conversation.id]

    def test_delete_conversation_should_not_update_debugger_pointer_when_app_not_owned(self, monkeypatch):
        service = self._build_service()
        account = SimpleNamespace(id=uuid4(), assistant_agent_conversation_id=None)
        conversation = SimpleNamespace(
            id=uuid4(),
            created_by=account.id,
            is_deleted=False,
            invoke_from=InvokeFrom.DEBUGGER.value,
            app_id=uuid4(),
        )
        foreign_app = SimpleNamespace(
            id=conversation.app_id,
            account_id=uuid4(),
            debug_conversation_id=conversation.id,
        )
        monkeypatch.setattr(service, "get_conversation", lambda *_args, **_kwargs: conversation)
        monkeypatch.setattr(service, "get", lambda *_args, **_kwargs: foreign_app)
        clear_calls = []
        monkeypatch.setattr(service, "_clear_cached_conversation_name", lambda conversation_id: clear_calls.append(conversation_id))
        updates = []
        monkeypatch.setattr(
            service,
            "update",
            lambda target, **kwargs: updates.append((target, kwargs)) or target,
        )

        service.delete_conversation(conversation.id, account)

        assert updates == [(conversation, {"is_deleted": True})]
        assert clear_calls == [conversation.id]

    def test_generate_conversation_name_and_update_should_update_when_cache_hit_but_name_different(self, monkeypatch):
        service = self._build_service()
        conversation = SimpleNamespace(id=uuid4(), name="旧名字")
        monkeypatch.setattr(service, "get", lambda *_args, **_kwargs: conversation)
        updates = []
        monkeypatch.setattr(
            service,
            "update",
            lambda target, **kwargs: updates.append((target, kwargs)) or target,
        )
        query = "缓存命中的问题"
        normalized_query = ConversationService._normalize_conversation_name_query(query)
        ConversationService._set_cached_conversation_name(
            conversation_id=conversation.id,
            normalized_query=normalized_query,
            conversation_name="缓存主题",
        )

        service._generate_conversation_name_and_update(
            conversation_id=conversation.id,
            query=query,
        )

        assert updates == [(conversation, {"name": "缓存主题"})]

    def test_get_recent_conversations_should_return_empty_when_no_messages(self):
        service = self._build_service()

        class _Query:
            def join(self, *_args, **_kwargs):
                return self

            def filter(self, *_args, **_kwargs):
                return self

            def order_by(self, *_args, **_kwargs):
                return self

            def limit(self, *_args, **_kwargs):
                return self

            @staticmethod
            def all():
                return []

        class _Session:
            def query(self, _model):
                return _Query()

        service.db = SimpleNamespace(session=_Session())
        account = SimpleNamespace(id=uuid4(), assistant_agent_conversation_id=None)

        assert service.get_recent_conversations(account, limit=10) == []

    def test_get_recent_conversations_should_break_when_reach_limit(self, app_ctx):
        service = self._build_service()
        account_id = uuid4()
        now = datetime(2026, 3, 1, tzinfo=UTC)
        conversation_1 = SimpleNamespace(id=uuid4(), name="会话1", created_by=account_id, is_deleted=False, created_at=now, invoke_from=None, desktop_device_id=None)
        conversation_2 = SimpleNamespace(id=uuid4(), name="会话2", created_by=account_id, is_deleted=False, created_at=now, invoke_from=None, desktop_device_id=None)
        message_1 = SimpleNamespace(
            id=uuid4(),
            conversation_id=conversation_1.id,
            invoke_from=InvokeFrom.ASSISTANT_AGENT.value,
            app_id=None,
            query="会话1",
            answer="会话1-answer",
            created_at=now,
        )
        message_2 = SimpleNamespace(
            id=uuid4(),
            conversation_id=conversation_2.id,
            invoke_from=InvokeFrom.ASSISTANT_AGENT.value,
            app_id=None,
            query="会话2",
            answer="会话2-answer",
            created_at=now,
        )

        class _Query:
            def __init__(self, all_result):
                self._all_result = all_result

            def join(self, *_args, **_kwargs):
                return self

            def filter(self, *_args, **_kwargs):
                return self

            def order_by(self, *_args, **_kwargs):
                return self

            def limit(self, *_args, **_kwargs):
                return self

            def all(self):
                return self._all_result

        class _Session:
            def query(self, model):
                model_name = getattr(model, "__name__", "")
                if model_name == "Message":
                    return _Query([message_1, message_2])
                if model_name == "Conversation":
                    return _Query([conversation_1, conversation_2])
                if model_name == "App":
                    return _Query([])
                raise AssertionError(f"unexpected query model: {model_name}")

        service.db = SimpleNamespace(session=_Session())
        account = SimpleNamespace(id=account_id, assistant_agent_conversation_id=conversation_1.id)

        conversations = service.get_recent_conversations(account, limit=1)

        assert len(conversations) == 1
        assert conversations[0]["id"] == str(conversation_1.id)

    def test_get_recent_conversations_should_allow_more_than_fifty_items(self, app_ctx):
        service = self._build_service()
        account_id = uuid4()
        now = datetime(2026, 3, 1, tzinfo=UTC)
        conversations_data = [
            SimpleNamespace(
                id=uuid4(),
                name=f"会话{index + 1}",
                created_by=account_id,
                is_deleted=False,
                created_at=now,
                invoke_from=None,
                desktop_device_id=None,
            )
            for index in range(60)
        ]
        messages_data = [
            SimpleNamespace(
                id=uuid4(),
                conversation_id=conversation.id,
                invoke_from=InvokeFrom.ASSISTANT_AGENT.value,
                app_id=None,
                query=f"会话{index + 1}",
                answer=f"会话{index + 1}-answer",
                created_at=now,
            )
            for index, conversation in enumerate(conversations_data)
        ]

        class _Query:
            def __init__(self, all_result):
                self._all_result = all_result

            def join(self, *_args, **_kwargs):
                return self

            def filter(self, *_args, **_kwargs):
                return self

            def order_by(self, *_args, **_kwargs):
                return self

            def limit(self, *_args, **_kwargs):
                return self

            def all(self):
                return self._all_result

        class _Session:
            def query(self, model):
                model_name = getattr(model, "__name__", "")
                if model_name == "Message":
                    return _Query(messages_data)
                if model_name == "Conversation":
                    return _Query(conversations_data)
                if model_name == "App":
                    return _Query([])
                raise AssertionError(f"unexpected query model: {model_name}")

        service.db = SimpleNamespace(session=_Session())
        account = SimpleNamespace(id=account_id, assistant_agent_conversation_id=None)

        conversations = service.get_recent_conversations(account, limit=60)

        assert len(conversations) == 60
        assert conversations[0]["id"] == str(conversations_data[0].id)
        assert conversations[-1]["id"] == str(conversations_data[-1].id)

    def test_get_recent_conversations_should_only_include_account_owned_public_app_conversations(
        self, app_ctx
    ):
        """最近会话必须严格按 `created_by` 归属，且按最近活跃混合排序。

        回归背景（P0）：历史实现把 `invoke_from=service_api` 的消息**全量**查出
        后混入列表，会话查询又用 `created_by == me OR invoke_from == service_api`
        放行，导致任何账号都能看到超级管理员的公开应用预览会话（含全文）。
        修复后：消息与会话两级都只允许 `created_by == 当前账号`。
        """
        service = self._build_service()
        account_id = uuid4()
        other_account_id = uuid4()
        app_id = uuid4()
        base = datetime(2026, 3, 1, tzinfo=UTC)
        private_old = SimpleNamespace(
            id=uuid4(),
            name="旧助手会话",
            created_by=account_id,
            is_deleted=False,
            created_at=base,
            invoke_from=None,
            desktop_device_id=None,
        )
        private_new = SimpleNamespace(
            id=uuid4(),
            name="新助手会话",
            created_by=account_id,
            is_deleted=False,
            created_at=base,
            invoke_from=None,
            desktop_device_id=None,
        )
        own_public_newest = SimpleNamespace(
            id=uuid4(),
            name="本人公开应用预览会话",
            created_by=account_id,
            is_deleted=False,
            created_at=base,
            invoke_from=InvokeFrom.SERVICE_API.value,
            desktop_device_id=None,
        )
        foreign_public = SimpleNamespace(
            id=uuid4(),
            name="他人公开应用预览会话",
            created_by=other_account_id,
            is_deleted=False,
            created_at=base,
            invoke_from=InvokeFrom.SERVICE_API.value,
            desktop_device_id=None,
        )
        app = SimpleNamespace(id=app_id, name="公开应用")
        messages_data = [
            SimpleNamespace(
                id=uuid4(),
                conversation_id=private_old.id,
                created_by=account_id,
                invoke_from=InvokeFrom.ASSISTANT_AGENT.value,
                app_id=None,
                query="old",
                answer="old",
                created_at=base.replace(hour=9),
            ),
            SimpleNamespace(
                id=uuid4(),
                conversation_id=private_new.id,
                created_by=account_id,
                invoke_from=InvokeFrom.ASSISTANT_AGENT.value,
                app_id=None,
                query="new",
                answer="new",
                created_at=base.replace(hour=11),
            ),
            SimpleNamespace(
                id=uuid4(),
                conversation_id=own_public_newest.id,
                created_by=account_id,
                invoke_from=InvokeFrom.SERVICE_API.value,
                app_id=app_id,
                query="own public",
                answer="own public",
                created_at=base.replace(hour=13),
            ),
            SimpleNamespace(
                id=uuid4(),
                conversation_id=foreign_public.id,
                created_by=other_account_id,
                invoke_from=InvokeFrom.SERVICE_API.value,
                app_id=app_id,
                query="foreign public",
                answer="foreign public",
                created_at=base.replace(hour=15),
            ),
        ]
        conversations_data = [private_old, private_new, own_public_newest, foreign_public]

        def _created_by_filter_value(filter_args):
            for clause in filter_args:
                if getattr(getattr(clause, "left", None), "key", None) != "created_by":
                    continue
                value = getattr(getattr(clause, "right", None), "value", None)
                if value is not None:
                    return value
            return None

        class _Query:
            def __init__(self, rows):
                self._rows = rows
                self._limit = None
                self.filter_calls = []

            def join(self, *_args, **_kwargs):
                return self

            def filter(self, *filter_args):
                self.filter_calls.append(filter_args)
                created_by = _created_by_filter_value(filter_args)
                if created_by is not None:
                    self._rows = [
                        row for row in self._rows if getattr(row, "created_by", None) == created_by
                    ]
                return self

            def order_by(self, *_args, **_kwargs):
                # 模拟 SQL `order_by(desc(Message.created_at))`
                self._rows = sorted(
                    self._rows,
                    key=lambda row: getattr(row, "created_at", None) or datetime.min.replace(tzinfo=UTC),
                    reverse=True,
                )
                return self

            def limit(self, value):
                self._limit = int(value)
                return self

            def all(self):
                return self._rows if self._limit is None else self._rows[: self._limit]

        class _Session:
            def __init__(self):
                self.message_query = None
                self.conversation_query = None

            def query(self, model):
                model_name = getattr(model, "__name__", "")
                if model_name == "Message":
                    self.message_query = _Query(list(messages_data))
                    return self.message_query
                if model_name == "Conversation":
                    self.conversation_query = _Query(list(conversations_data))
                    return self.conversation_query
                if model_name == "App":
                    return _Query([app])
                raise AssertionError(f"unexpected query model: {model_name}")

        account = SimpleNamespace(id=account_id, assistant_agent_conversation_id=None)

        session = _Session()
        service.db = SimpleNamespace(session=session)
        conversations = service.get_recent_conversations(account, limit=10)

        # 消息与会话两级都必须带 created_by 过滤（任一级缺失都会重新打开越权入口）
        assert _created_by_filter_value(session.message_query.filter_calls[0]) == account_id
        assert _created_by_filter_value(session.conversation_query.filter_calls[0]) == account_id
        # 会话查询不得再出现 invoke_from=service_api 的 OR 放行
        assert all(
            "invoke_from" not in str(clause)
            for clause in session.conversation_query.filter_calls[0]
        )

        # 本人公开应用预览会话保留并参与混合排序；他人会话不出现
        assert [item["id"] for item in conversations] == [
            str(own_public_newest.id),
            str(private_new.id),
            str(private_old.id),
        ]
        assert conversations[0]["source_type"] == "public_app"
        assert conversations[0]["app_name"] == "公开应用"
        assert conversations[0]["human_message"] == "own public"
        assert foreign_public.id not in {item["id"] for item in conversations}
        assert [item["latest_message_at"] for item in conversations] == [
            int(base.replace(hour=13).timestamp()),
            int(base.replace(hour=11).timestamp()),
            int(base.replace(hour=9).timestamp()),
        ]

        # limit 截断也必须保留最新的本人会话
        service.db = SimpleNamespace(session=_Session())
        conversations = service.get_recent_conversations(account, limit=1)
        assert [item["id"] for item in conversations] == [str(own_public_newest.id)]

    def test_get_recent_conversations_should_skip_missing_conversation_and_missing_debugger_app(self, app_ctx):
        service = self._build_service()
        account_id = uuid4()
        now = datetime(2026, 3, 1, tzinfo=UTC)
        missing_conversation_id = uuid4()
        existing_conversation = SimpleNamespace(
            id=uuid4(),
            name="调试会话",
            created_by=account_id,
            is_deleted=False,
            created_at=now,
            invoke_from=None,
            desktop_device_id=None,
        )
        message_missing_conversation = SimpleNamespace(
            id=uuid4(),
            conversation_id=missing_conversation_id,
            invoke_from=InvokeFrom.ASSISTANT_AGENT.value,
            app_id=None,
            query="missing-conversation",
            answer="missing-conversation-answer",
            created_at=now,
        )
        message_missing_app = SimpleNamespace(
            id=uuid4(),
            conversation_id=existing_conversation.id,
            invoke_from=InvokeFrom.DEBUGGER.value,
            app_id=uuid4(),
            query="missing-app",
            answer="missing-app-answer",
            created_at=now,
        )

        class _Query:
            def __init__(self, all_result):
                self._all_result = all_result

            def join(self, *_args, **_kwargs):
                return self

            def filter(self, *_args, **_kwargs):
                return self

            def order_by(self, *_args, **_kwargs):
                return self

            def limit(self, *_args, **_kwargs):
                return self

            def all(self):
                return self._all_result

        class _Session:
            def query(self, model):
                model_name = getattr(model, "__name__", "")
                if model_name == "Message":
                    return _Query([message_missing_conversation, message_missing_app])
                if model_name == "Conversation":
                    return _Query([existing_conversation])
                if model_name == "App":
                    return _Query([])
                raise AssertionError(f"unexpected query model: {model_name}")

        service.db = SimpleNamespace(session=_Session())
        account = SimpleNamespace(id=account_id, assistant_agent_conversation_id=None)

        conversations = service.get_recent_conversations(account, limit=10)

        assert conversations == []

    def test_delete_conversation_should_skip_debugger_pointer_clear_when_app_not_active(self, monkeypatch):
        service = self._build_service()
        account = SimpleNamespace(id=uuid4(), assistant_agent_conversation_id=None)
        app = SimpleNamespace(id=uuid4(), account_id=account.id, debug_conversation_id=uuid4())
        conversation = SimpleNamespace(
            id=uuid4(),
            created_by=account.id,
            is_deleted=False,
            invoke_from=InvokeFrom.DEBUGGER.value,
            app_id=app.id,
        )
        monkeypatch.setattr(service, "get_conversation", lambda *_args, **_kwargs: conversation)
        monkeypatch.setattr(service, "get", lambda *_args, **_kwargs: app)
        monkeypatch.setattr(service, "_clear_cached_conversation_name", lambda *_args, **_kwargs: None)
        updates = []
        monkeypatch.setattr(
            service,
            "update",
            lambda target, **kwargs: updates.append((target, kwargs)) or target,
        )

        service.delete_conversation(conversation.id, account)

        assert updates == [(conversation, {"is_deleted": True})]

    def test_delete_conversation_removes_from_list(self, monkeypatch):
        """测试删除对话后不再出现在列表中"""
        service = self._build_service()
        account = SimpleNamespace(id=uuid4(), assistant_agent_conversation_id=None)

        # 创建两个对话
        conv1 = SimpleNamespace(
            id=uuid4(),
            created_by=account.id,
            is_deleted=False,
            invoke_from=InvokeFrom.ASSISTANT_AGENT.value,
            app_id=None,
        )
        conv2 = SimpleNamespace(
            id=uuid4(),
            created_by=account.id,
            is_deleted=False,
            invoke_from=InvokeFrom.ASSISTANT_AGENT.value,
            app_id=None,
        )

        # Mock get_conversation
        def mock_get_conversation(conv_id, _account):
            if conv_id == conv1.id:
                return conv1
            if conv_id == conv2.id:
                return conv2
            raise NotFoundException()

        monkeypatch.setattr(service, "get_conversation", mock_get_conversation)
        monkeypatch.setattr(service, "_clear_cached_conversation_name", lambda *_args, **_kwargs: None)

        updates = []
        def mock_update(target, **kwargs):
            updates.append((target, kwargs))
            return target

        monkeypatch.setattr(service, "update", mock_update)

        # 删除第一个对话
        service.delete_conversation(conv1.id, account)

        # 验证删除标记
        assert len(updates) == 1
        assert updates[0][1] == {"is_deleted": True}

    def test_update_conversation_name(self, monkeypatch):
        """测试更新对话名称"""
        service = self._build_service()
        account = SimpleNamespace(id=uuid4())
        conversation = SimpleNamespace(
            id=uuid4(),
            created_by=account.id,
            name="旧名称",
        )

        monkeypatch.setattr(service, "get_conversation", lambda *_args, **_kwargs: conversation)
        monkeypatch.setattr(service, "_clear_cached_conversation_name", lambda *_args, **_kwargs: None)

        updates = []
        def mock_update(target, **kwargs):
            updates.append((target, kwargs))
            for key, value in kwargs.items():
                setattr(target, key, value)
            return target

        monkeypatch.setattr(service, "update", mock_update)

        # 更新名称
        service.update_conversation(conversation.id, account, name="新名称")

        # 验证更新
        assert len(updates) == 1
        assert updates[0][1] == {"name": "新名称"}
        assert conversation.name == "新名称"

    def test_rename_and_delete_workflow(self, monkeypatch):
        """测试重命名和删除的完整流程"""
        service = self._build_service()
        account = SimpleNamespace(id=uuid4(), assistant_agent_conversation_id=None)
        conversation = SimpleNamespace(
            id=uuid4(),
            created_by=account.id,
            name="原始名称",
            is_deleted=False,
            invoke_from=InvokeFrom.ASSISTANT_AGENT.value,
            app_id=None,
        )

        monkeypatch.setattr(service, "get_conversation", lambda *_args, **_kwargs: conversation)
        monkeypatch.setattr(service, "_clear_cached_conversation_name", lambda *_args, **_kwargs: None)

        updates = []
        def mock_update(target, **kwargs):
            updates.append((target, kwargs))
            for key, value in kwargs.items():
                setattr(target, key, value)
            return target

        monkeypatch.setattr(service, "update", mock_update)

        # 1. 重命名
        service.update_conversation(conversation.id, account, name="新名称")
        assert conversation.name == "新名称"
        assert len(updates) == 1

        # 2. 删除
        service.delete_conversation(conversation.id, account)
        assert len(updates) == 2
        assert updates[1][1] == {"is_deleted": True}


class TestConversationCreditsSummary:
    """会话算力汇总：聊天卡片回显历史消耗（2026-10-08 反馈：刷新后卡片消失）。"""

    class _QueryStub:
        def __init__(self, rows=None):
            self._rows = rows or []

        def filter(self, *_args, **_kwargs):
            return self

        def join(self, *_args, **_kwargs):
            return self

        def group_by(self, *_args, **_kwargs):
            return self

        def all(self):
            return self._rows

    class _SessionStub:
        def __init__(self, aggregate_rows):
            self._aggregate_rows = aggregate_rows
            self.calls = 0

        def query(self, *_args, **_kwargs):
            # JOIN 改造后只有一次聚合查询（不再预查全量 message id）。
            self.calls += 1
            return TestConversationCreditsSummary._QueryStub(self._aggregate_rows)

    def _build(self, monkeypatch, aggregate_rows):
        account = SimpleNamespace(id=uuid4())
        conversation_id = uuid4()
        session = self._SessionStub(aggregate_rows)
        service = ConversationService(db=SimpleNamespace(session=session))
        monkeypatch.setattr(
            service,
            "get_conversation",
            lambda *_args, **_kwargs: SimpleNamespace(id=conversation_id),
        )
        return service, conversation_id, account

    def test_aggregates_per_message_and_total(self, monkeypatch):
        message_a, message_b = uuid4(), uuid4()
        service, conversation_id, account = self._build(
            monkeypatch,
            [(message_a, -3), (message_b, -2), (None, -99)],
        )

        result = service.summarize_conversation_credits(conversation_id, account)

        # 净额取绝对值（退款/回补会抵消）；无 source_id 的行忽略
        assert result["message_credits"] == {str(message_a): 3, str(message_b): 2}
        assert result["total_credits"] == 5

    def test_returns_zero_when_conversation_has_no_messages(self, monkeypatch):
        service, conversation_id, account = self._build(monkeypatch, [])

        assert service.summarize_conversation_credits(conversation_id, account) == {
            "total_credits": 0,
            "message_credits": {},
        }


def test_partial_progress_thoughts_are_not_persisted():
    """增量进度帧（partial=True）只服务实时 SSE，不落库（防长命令产生成百上千行）。"""
    from internal.service.conversation_service import _is_partial_progress_thought

    partial = AgentThought(
        id=uuid4(),
        task_id=uuid4(),
        event=QueueEvent.AGENT_PROGRESS.value,
        tool_input={"progress": {"stage": "tool", "partial": True}},
    )
    final = AgentThought(
        id=uuid4(),
        task_id=uuid4(),
        event=QueueEvent.AGENT_PROGRESS.value,
        tool_input={"progress": {"stage": "tool", "status": "success"}},
    )
    other_event = AgentThought(
        id=uuid4(),
        task_id=uuid4(),
        event=QueueEvent.AGENT_ACTION.value,
        tool_input={"progress": {"partial": True}},
    )

    assert _is_partial_progress_thought(partial) is True
    assert _is_partial_progress_thought(final) is False
    assert _is_partial_progress_thought(other_event) is False


def test_build_conversation_name_input_includes_answer_preview():
    from internal.service.conversation_service import build_conversation_name_input

    text = build_conversation_name_input(
        "帮我看看这个合同", "合同有三处风险：付款紧、违约金高、无验收标准"
    )

    assert "帮我看看这个合同" in text
    assert "付款紧" in text


def test_build_conversation_name_input_caps_answer_preview():
    from internal.service.conversation_service import build_conversation_name_input

    text = build_conversation_name_input("帮我总结", "答" * 500)

    assert "答" * 300 in text
    assert "答" * 301 not in text


def test_build_conversation_name_input_without_answer_returns_query():
    from internal.service.conversation_service import build_conversation_name_input

    assert build_conversation_name_input("  帮我写周报  ", "") == "帮我写周报"
