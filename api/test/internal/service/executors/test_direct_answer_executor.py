import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from internal.core.agent.entities.queue_entity import QueueEvent
from internal.core.agent.usage_utils import extract_token_usage, normalize_token_usage
from internal.service.executors.direct_answer_executor import DirectAnswerExecutor
from internal.service.system_prompt_library_service import SystemPromptLibraryService

SYSTEM_PROMPT = "system-prompt"
TIME_CONTEXT = "## 当前时间（重要）\n- 当前时间：2026-10-12 20:00:00 CST（周一）"
# 直答路径的时间/记忆已移到用户消息（system 保持稳定前缀），system 只含静态提示词
EXPECTED_SYSTEM = SYSTEM_PROMPT


def _patch_prompts():
    """按 prompt_key 返回不同内容（避免所有 key 都返回同一份文本）。"""

    def _fake_prompt(*args, **_kwargs):
        key = args[0] if args and isinstance(args[0], str) else ""
        return TIME_CONTEXT if key == "current_time_context" else SYSTEM_PROMPT

    return patch.object(SystemPromptLibraryService, "get_prompt_or_default", side_effect=_fake_prompt)


class _FakeDelta:
    def __init__(self, content="", reasoning_content="", tool_calls=None):
        self.content = content
        self.reasoning_content = reasoning_content
        self.tool_calls = tool_calls


class _FakeChoice:
    def __init__(self, content="", reasoning_content="", tool_calls=None):
        self.delta = _FakeDelta(content=content, reasoning_content=reasoning_content, tool_calls=tool_calls)
        self.usage = None


class _FakeChunk:
    def __init__(self, content="", reasoning_content="", tool_calls=None):
        self.choices = [_FakeChoice(content=content, reasoning_content=reasoning_content, tool_calls=tool_calls)]


class _UsageChunk:
    """OpenAI 兼容流末尾的 usage chunk：choices 为空数组，usage 在顶层。"""

    def __init__(self, usage):
        self.usage = usage
        self.choices = []


class TestDirectAnswerExecutor:
    def _build_executor(self, llm):
        return DirectAnswerExecutor(llm=llm)

    def _parse_payload(self, sse_event):
        return json.loads(sse_event.split("data:", 1)[1].strip())

    def test_stream_clarification_ends_turn_with_question(self):
        from internal.core.agent.meta_tools.clarification_tool import build_clarification_tool

        llm = MagicMock()
        llm.client.create.return_value = [
            _FakeChunk(
                content="",
                tool_calls=[
                    SimpleNamespace(
                        index=0,
                        id="call-1",
                        function=SimpleNamespace(
                            name="request_clarification",
                            arguments=json.dumps(
                                {
                                    "question": "你要发到哪个邮箱？",
                                    "options": ["a@example.com", "b@example.com"],
                                },
                                ensure_ascii=False,
                            ),
                        ),
                    )
                ],
            )
        ]
        executor = DirectAnswerExecutor(llm=llm, tools=[build_clarification_tool()])

        with _patch_prompts():
            events = list(executor.stream(query="发给客户", conversation_id="conv-1", message_id="msg-1"))

        assert executor.last_answer == "你要发到哪个邮箱？"
        progress_events = [e for e in events if f"event: {QueueEvent.AGENT_PROGRESS.value}" in e]
        assert progress_events
        payload = self._parse_payload(progress_events[-1])
        progress = payload["tool_input"]["progress"]
        assert progress["user_action"]["type"] == "clarify"
        assert progress["narration"]["ask_kind"] == "clarify"
        assert progress["narration"]["options"] == ["a@example.com", "b@example.com"]

    def test_stream_emits_memory_narration_before_answer(self):
        llm = MagicMock()
        llm.client.create.return_value = [_FakeChunk(content="好")]
        executor = DirectAnswerExecutor(
            llm=llm,
            user_memory_text="偏好用终端和搜索处理任务。\n喜欢简洁的三条要点总结。",
        )

        with _patch_prompts():
            events = list(executor.stream(query="你好", conversation_id="conv-1", message_id="msg-1"))

        assert events[0].startswith(f"event: {QueueEvent.AGENT_PROGRESS.value}")
        payload = self._parse_payload(events[0])
        progress = payload["tool_input"]["progress"]
        assert progress["stage"] == "memory"
        assert progress["narration"]["kind"] == "memory"
        assert "偏好用终端和搜索处理任务" in progress["narration"]["memory_items"][0]
        assert events[1].startswith(f"event: {QueueEvent.AGENT_MESSAGE.value}")

    def test_stream_converts_text_question_to_structured_clarification(self):
        from internal.core.agent.meta_tools.clarification_tool import build_clarification_tool

        question = "可以帮你发，但还需要补充：这份文档要发给哪个客户？"
        llm = MagicMock()
        llm.client.create.return_value = [_FakeChunk(content=question)]
        executor = DirectAnswerExecutor(llm=llm, tools=[build_clarification_tool()])

        with _patch_prompts():
            events = list(executor.stream(query="发给客户", conversation_id="conv-1", message_id="msg-1"))

        assert executor.last_answer == question
        progress_events = [e for e in events if f"event: {QueueEvent.AGENT_PROGRESS.value}" in e]
        assert progress_events
        payload = self._parse_payload(progress_events[-1])
        progress = payload["tool_input"]["progress"]
        assert progress["user_action"]["type"] == "clarify"
        assert progress["user_action"]["allow_free_text"] is True
        assert progress["narration"]["ask_kind"] == "clarify"
        assert "哪个客户" in progress["narration"]["question"]

    def test_stream_success_yields_agent_message_events(self):
        llm = MagicMock()
        llm.client.create.return_value = [
            _FakeChunk(content="你好"),
            _FakeChunk(content="，我是智能助手。"),
        ]
        executor = self._build_executor(llm)

        with _patch_prompts():
            events = list(executor.stream(query="你好", conversation_id="conv-1", message_id="msg-1"))

        assert len(events) == 2
        assert all(e.startswith(f"event: {QueueEvent.AGENT_MESSAGE.value}") for e in events)

        message_payload = self._parse_payload(events[0])
        assert message_payload["answer"] == "你好"
        assert message_payload["conversation_id"] == "conv-1"
        assert message_payload["message_id"] == "msg-1"
        assert message_payload["id"] == "msg-1"

        assert executor.last_answer == "你好，我是智能助手。"

        llm.client.create.assert_called_once()
        invoked_messages = llm.client.create.call_args.kwargs["messages"]
        assert invoked_messages[0] == {"role": "system", "content": EXPECTED_SYSTEM}
        # 时间/记忆在用户消息里，原始提问保持末尾
        assert invoked_messages[-1]["role"] == "user"
        assert invoked_messages[-1]["content"].endswith("你好")
        assert TIME_CONTEXT in invoked_messages[-1]["content"]

    def test_stream_success_includes_history_messages(self):
        """直答路径必须带上会话历史：指挥官会把「上一轮…」判成 direct_answer。"""
        from langchain_core.messages import AIMessage, HumanMessage

        llm = MagicMock()
        llm.client.create.return_value = [_FakeChunk(content="好的")]
        executor = DirectAnswerExecutor(
            llm=llm,
            history=[
                HumanMessage(content="上一轮问题"),
                AIMessage(content="上一轮回答"),
            ],
        )

        with _patch_prompts():
            list(executor.stream(query="继续", conversation_id="c", message_id="m"))

        invoked_messages = llm.client.create.call_args.kwargs["messages"]
        assert len(invoked_messages) == 4
        assert invoked_messages[0] == {"role": "system", "content": EXPECTED_SYSTEM}
        assert invoked_messages[1] == {"role": "user", "content": "上一轮问题"}
        assert invoked_messages[2] == {"role": "assistant", "content": "上一轮回答"}
        assert invoked_messages[3]["role"] == "user"
        assert invoked_messages[3]["content"].endswith("继续")

    def test_stream_accepts_openai_dict_history(self):
        """历史也允许是 OpenAI dict 列表（兼容直接构造执行器的调用方）。"""
        llm = MagicMock()
        llm.client.create.return_value = [_FakeChunk(content="好的")]
        executor = DirectAnswerExecutor(
            llm=llm,
            history=[
                {"role": "user", "content": "第一轮问题"},
                {"role": "assistant", "content": "第一轮回答"},
            ],
        )

        with _patch_prompts():
            list(executor.stream(query="继续", conversation_id="c", message_id="m"))

        invoked_messages = llm.client.create.call_args.kwargs["messages"]
        assert invoked_messages[1] == {"role": "user", "content": "第一轮问题"}
        assert invoked_messages[2] == {"role": "assistant", "content": "第一轮回答"}

    def test_stream_injects_distant_summary_into_user_message(self):
        """远期摘要（长会话压缩结果）也必须进入直答上下文，否则压缩后直答失忆。"""
        llm = MagicMock()
        llm.client.create.return_value = [_FakeChunk(content="好的")]
        executor = DirectAnswerExecutor(llm=llm, distant_summary="更早的对话摘要：用户在整理文件中心")

        with _patch_prompts():
            list(executor.stream(query="继续", conversation_id="c", message_id="m"))

        invoked_user = llm.client.create.call_args.kwargs["messages"][-1]["content"]
        assert "<长期记忆>" in invoked_user
        assert "更早的对话摘要：用户在整理文件中心" in invoked_user

    def test_stream_should_inject_user_memory_into_user_message(self):
        """direct_answer 流式路径必须把召回的长期记忆注入用户消息（记忆读回闭环）"""
        llm = MagicMock()
        llm.client.create.return_value = [_FakeChunk(content="好的")]
        executor = DirectAnswerExecutor(llm=llm, user_memory_text="用户偏好简洁回答")

        with _patch_prompts():
            list(executor.stream(query="你好", conversation_id="conv-1", message_id="msg-1"))

        invoked_system = llm.client.create.call_args.kwargs["messages"][0]["content"]
        invoked_user = llm.client.create.call_args.kwargs["messages"][-1]["content"]
        assert "<用户长期记忆>" not in invoked_system
        assert "<用户长期记忆>" in invoked_user
        assert "用户偏好简洁回答" in invoked_user
        assert invoked_user.endswith("你好")

    def test_stream_should_keep_user_goals_out_of_memory_progress_and_system(self):
        """长期目标作为独立 section 注入用户消息，不混入记忆召回进度载荷。"""
        llm = MagicMock()
        llm.client.create.return_value = [_FakeChunk(content="好的")]
        executor = DirectAnswerExecutor(
            llm=llm,
            user_memory_text="用户偏好简洁回答",
            user_goals_text="## 用户长期目标\n- 完成周报",
            turn_context_entry_kind="assistant_agent",
            turn_context_sections=[
                {
                    "kind": "schedules",
                    "tag": "临近日程",
                    "text": "明早的日程",
                    "source": "schedule_task_service",
                }
            ],
        )

        with _patch_prompts():
            events = list(executor.stream(query="你好", conversation_id="conv-1", message_id="msg-1"))

        invoked_system = llm.client.create.call_args.kwargs["messages"][0]["content"]
        invoked_user = llm.client.create.call_args.kwargs["messages"][-1]["content"]
        assert "<用户长期目标>" not in invoked_system
        assert "<用户长期目标>" in invoked_user
        assert "完成周报" in invoked_user
        assert "<临近日程>" in invoked_user and "明早的日程" in invoked_user
        assert "明早的日程" not in invoked_system
        progress_events = [e for e in events if "event: agent_progress" in e]
        assert all("完成周报" not in e for e in progress_events)

        goals_only = DirectAnswerExecutor(llm=MagicMock(), user_goals_text="目标X")
        assert goals_only._memory_progress_sse("m", "c") == ""

    def test_stream_should_not_inject_user_goals_for_app_runtime_profile(self):
        llm = MagicMock()
        llm.client.create.return_value = [_FakeChunk(content="好的")]
        executor = DirectAnswerExecutor(
            llm=llm,
            user_goals_text="## 用户长期目标\n- 完成周报",
            turn_context_entry_kind="web_app",
            turn_context_sections=[
                {
                    "kind": "schedules",
                    "tag": "临近日程",
                    "text": "明早的日程",
                    "source": "schedule_task_service",
                }
            ],
        )

        with _patch_prompts():
            list(executor.stream(query="你好", conversation_id="conv-1", message_id="msg-1"))

        invoked_user = llm.client.create.call_args.kwargs["messages"][-1]["content"]
        assert "<用户长期目标>" not in invoked_user
        assert "<临近日程>" not in invoked_user

    def test_stream_should_omit_memory_block_without_user_memory(self):
        """无召回记忆时不得注入空的 <用户长期记忆> 区段"""
        llm = MagicMock()
        llm.client.create.return_value = [_FakeChunk(content="好的")]
        executor = DirectAnswerExecutor(llm=llm, user_memory_text="   ")

        with _patch_prompts():
            list(executor.stream(query="你好", conversation_id="conv-1", message_id="msg-1"))

        invoked_system = llm.client.create.call_args.kwargs["messages"][0]["content"]
        invoked_user = llm.client.create.call_args.kwargs["messages"][-1]["content"]
        assert invoked_system == EXPECTED_SYSTEM
        assert "<用户长期记忆>" not in invoked_user

    def test_execute_should_inject_user_memory_into_user_message(self):
        """direct_answer 的 coordinator execute 路径同样必须注入长期记忆"""
        llm = MagicMock()
        llm.stream.return_value = [_FakeChunk(content="好的")]
        executor = DirectAnswerExecutor(llm=llm, user_memory_text="用户偏好简洁回答")
        item = SimpleNamespace(description="你好", task_id="task-1", title="标题")

        with _patch_prompts():
            executor.execute(item)

        invoked_messages = llm.stream.call_args.args[0]
        assert "<用户长期记忆>" not in invoked_messages[0].content
        assert "<用户长期记忆>" in invoked_messages[-1].content
        assert "用户偏好简洁回答" in invoked_messages[-1].content

    def test_execute_injects_context_history(self):
        """coordinator execute 路径与 stream 同源同一份历史（不能有一条路径失忆）。"""
        from langchain_core.messages import AIMessage, HumanMessage

        llm = MagicMock()
        llm.stream.return_value = [_FakeChunk(content="好的")]
        executor = DirectAnswerExecutor(
            llm=llm,
            history=[
                HumanMessage(content="上一轮问题"),
                AIMessage(content="上一轮回答"),
            ],
        )
        item = SimpleNamespace(description="继续", task_id="task-1", title="标题")

        with _patch_prompts():
            executor.execute(item)

        invoked_messages = llm.stream.call_args.args[0]
        assert invoked_messages[1].content == "上一轮问题"
        assert invoked_messages[2].content == "上一轮回答"
        assert invoked_messages[-1].content.endswith("继续")

    def test_stream_error_yields_error_event(self):
        llm = MagicMock()
        llm.client.create.side_effect = RuntimeError("模型调用失败")
        executor = self._build_executor(llm)

        with _patch_prompts():
            events = list(executor.stream(query="你好", conversation_id="conv-1", message_id="msg-1"))

        assert len(events) == 1
        assert events[0].startswith(f"event: {QueueEvent.ERROR.value}")

        error_payload = self._parse_payload(events[0])
        assert "模型调用失败" in error_payload["observation"]
        assert error_payload["conversation_id"] == "conv-1"
        assert error_payload["message_id"] == "msg-1"

        llm.client.create.assert_called_once()

    def test_stream_request_should_enable_include_usage(self):
        llm = MagicMock()
        llm.client.create.return_value = [_FakeChunk(content="好的")]
        executor = self._build_executor(llm)

        with _patch_prompts():
            list(executor.stream(query="你好", conversation_id="conv-1", message_id="msg-1"))

        kwargs = llm.client.create.call_args.kwargs
        assert kwargs["stream"] is True
        assert kwargs["stream_options"] == {"include_usage": True}

    def test_stream_should_capture_usage_from_empty_choices_chunk(self):
        usage = SimpleNamespace(prompt_tokens=10, completion_tokens=5, total_tokens=15)
        llm = MagicMock()
        llm.client.create.return_value = [
            _FakeChunk(content="答案"),
            _UsageChunk(usage=usage),
        ]
        executor = self._build_executor(llm)

        with _patch_prompts():
            events = list(executor.stream(query="你好", conversation_id="conv-1", message_id="msg-1"))

        assert any(e.startswith(f"event: {QueueEvent.AGENT_MESSAGE.value}") for e in events)
        assert executor.last_answer == "答案"
        assert executor.last_token_usage == {
            "prompt_tokens": 10,
            "completion_tokens": 5,
            "total_tokens": 15,
            "cached_tokens": 0,
        }

    def test_extract_token_usage_from_sdk_usage_object_attributes(self):
        response = SimpleNamespace(
            prompt_tokens=10,
            completion_tokens=5,
            total_tokens=15,
            response_metadata={},
        )
        result = extract_token_usage(response)
        assert result == {
            "prompt_tokens": 10,
            "completion_tokens": 5,
            "total_tokens": 15,
            "cached_tokens": 0,
        }

    def test_extract_token_usage_returns_none_without_any_usage(self):
        response = SimpleNamespace(response_metadata={})
        assert extract_token_usage(response) is None

    def test_stream_should_take_usage_from_final_choice_when_no_top_usage(self):
        llm = MagicMock()
        llm.client.create.return_value = [
            _FakeChunk(content="好的"),
        ]
        executor = self._build_executor(llm)
        # 无 usage chunk 时 last_token_usage 应为 None，且不抛异常
        with _patch_prompts():
            list(executor.stream(query="你好", conversation_id="conv-1", message_id="msg-1"))
        assert executor.last_answer == "好的"
        assert executor.last_token_usage is None

    def test_extract_token_usage_includes_cached_tokens_from_metadata_dict(self):
        usage = {
            "prompt_tokens": 100,
            "completion_tokens": 50,
            "total_tokens": 150,
            "prompt_tokens_details": {"cached_tokens": 40},
        }
        result = extract_token_usage(
            SimpleNamespace(response_metadata={"token_usage": usage})
        )
        assert result["cached_tokens"] == 40
        assert result["prompt_tokens"] == 100
        assert result["completion_tokens"] == 50
        assert result["total_tokens"] == 150

    def test_extract_token_usage_includes_cached_tokens_from_usage_object(self):
        response = SimpleNamespace(
            prompt_tokens=100,
            completion_tokens=50,
            total_tokens=150,
            prompt_tokens_details=SimpleNamespace(cached_tokens=40),
            response_metadata={},
        )
        result = extract_token_usage(response)
        assert result["cached_tokens"] == 40
        assert result["prompt_tokens"] == 100
        assert result["completion_tokens"] == 50
        assert result["total_tokens"] == 150

    def test_extract_token_usage_from_dict_includes_cached_tokens(self):
        usage = {
            "prompt_tokens": 100,
            "completion_tokens": 50,
            "total_tokens": 150,
            "prompt_tokens_details": {"cached_tokens": 40},
        }
        result = normalize_token_usage(usage)
        assert result["cached_tokens"] == 40
