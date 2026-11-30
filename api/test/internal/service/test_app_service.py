from contextlib import contextmanager
import json
import random
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import UUID, uuid4

import pytest
from test.context import TestApp

from internal.core.agent.entities.queue_entity import AgentThought, QueueEvent
from internal.entity.app_entity import AppConfigType, AppStatus
from internal.entity.conversation_entity import InvokeFrom
from internal.entity.knowledge_entity import KnowledgeScope
from internal.entity.memory_recall_entity import MemoryRecallOutcome
from internal.entity.audio_entity import ALLOWED_AUDIO_VOICES
from internal.core.language_model.entities.model_entity import ModelParameterType
from internal.exception import FailException, ForbiddenException, NotFoundException, ValidateErrorException
from internal.model import Account, ApiTool, KnowledgeBase, Workflow
from internal.service.app_debug_service import AppDebugService
from internal.service.app_runtime_service import AppRuntimeService
from internal.service.app_service import AppService


class _DummyQuery:
    def __init__(self):
        self.filtered = False
        self.deleted = False

    def filter(self, *_args):
        self.filtered = True
        return self

    def order_by(self, *_args):
        return self

    def delete(self):
        self.deleted = True

    # 补齐 SQLAlchemy Query 的常用终止方法：debug_chat 现在会经 ContextSegmentService
    # 查会话分段（.order_by(...).first()），桩缺方法会直接 AttributeError。
    def first(self):
        return None

    def one_or_none(self):
        return None

    def all(self):
        return []

    def scalar(self):
        return None

    def count(self):
        return 0

    def limit(self, *_args):
        return self


class _DummySession:
    def __init__(self):
        self.query_model = None
        self.query_instance = _DummyQuery()

    def query(self, model):
        self.query_model = model
        return self.query_instance


class _DummyDB:
    def __init__(self):
        self.session = _DummySession()
        self.auto_commit_count = 0

    @contextmanager
    def auto_commit(self):
        self.auto_commit_count += 1
        yield


def _new_app_service(**kwargs) -> AppService:
    icon_generator = kwargs.get("icon_generator_service") or SimpleNamespace(
        generate_icon=lambda name, description: "http://mock-icon-url",
    )
    kwargs.setdefault("icon_generator_service", icon_generator)
    if "app_icon_service" not in kwargs:
        from internal.service.app_icon_service import AppIconService
        app_icon = AppIconService.__new__(AppIconService)
        app_icon.db = kwargs.get("db")
        app_icon.icon_generator_service = icon_generator
        kwargs["app_icon_service"] = app_icon
    return AppService(**kwargs)


def _build_service() -> AppService:
    return _new_app_service(
        db=_DummyDB(),
        redis_client=SimpleNamespace(),
        cos_service=SimpleNamespace(),
        retrieval_service=SimpleNamespace(),
        app_config_service=SimpleNamespace(
            _build_agent_runtime_tool_name=lambda target_app_id: f"agent_app_{str(target_app_id).replace('-', '')}",
            get_langchain_tools_by_tools_config=lambda *_args, **_kwargs: [],
            get_langchain_tools_by_mcp_bindings=lambda *_args, **_kwargs: [],
            get_langchain_tools_by_workflow_ids=lambda *_args, **_kwargs: [],
            get_version_display_config=lambda *_args, **_kwargs: {},
        ),
        api_provider_manager=SimpleNamespace(),
        conversation_service=SimpleNamespace(),
        language_model_manager=SimpleNamespace(),
        language_model_service=SimpleNamespace(),
        builtin_provider_manager=SimpleNamespace(),
    )


def _new_app_runtime_service(**kwargs) -> AppRuntimeService:
    kwargs.setdefault("db", _DummyDB())
    kwargs.setdefault(
        "app_config_service",
        SimpleNamespace(
            _build_agent_runtime_tool_name=lambda target_app_id: f"agent_app_{str(target_app_id).replace('-', '')}",
            get_langchain_tools_by_tools_config=lambda *_args, **_kwargs: [],
            get_langchain_tools_by_mcp_bindings=lambda *_args, **_kwargs: [],
            get_langchain_tools_by_workflow_ids=lambda *_args, **_kwargs: [],
        ),
    )
    kwargs.setdefault("retrieval_service", SimpleNamespace())
    kwargs.setdefault("language_model_service", SimpleNamespace())
    kwargs.setdefault("language_model_manager", SimpleNamespace())
    kwargs.setdefault("builtin_provider_manager", SimpleNamespace())
    kwargs.setdefault("conversation_service", SimpleNamespace())
    return AppRuntimeService(**kwargs)


def _new_app_debug_service(**kwargs) -> AppDebugService:
    app_service = kwargs.get("app_service") or _build_service()
    kwargs.setdefault("app_service", app_service)
    kwargs.setdefault("app_runtime_service", _new_app_runtime_service(db=app_service.db))
    kwargs.setdefault("language_model_service", SimpleNamespace())
    kwargs.setdefault("conversation_service", SimpleNamespace())
    kwargs.setdefault("db", app_service.db)
    return AppDebugService(**kwargs)


class TestAppService:
    def test_create_app_should_create_app_and_draft_config(self):
        class _CreateSession:
            def __init__(self):
                self.added = []

            def add(self, obj):
                self.added.append(obj)

            def flush(self):
                if self.added and getattr(self.added[-1], "id", None) is None:
                    self.added[-1].id = uuid4()

        class _CreateDB:
            def __init__(self):
                self.session = _CreateSession()
                self.auto_commit_count = 0

            @contextmanager
            def auto_commit(self):
                self.auto_commit_count += 1
                yield

        create_db = _CreateDB()
        service = _new_app_service(
            db=create_db,
            redis_client=SimpleNamespace(),
            cos_service=SimpleNamespace(),
            retrieval_service=SimpleNamespace(),
            app_config_service=SimpleNamespace(),
            api_provider_manager=SimpleNamespace(),
            conversation_service=SimpleNamespace(),
            language_model_manager=SimpleNamespace(),
            language_model_service=SimpleNamespace(),
            builtin_provider_manager=SimpleNamespace(),
        )
        account = SimpleNamespace(id=uuid4())
        req = SimpleNamespace(
            name=SimpleNamespace(data="测试应用"),
            icon=SimpleNamespace(data="https://a.com/icon.png"),
            description=SimpleNamespace(data="应用描述"),
        )

        app = service.create_app(req, account)

        assert create_db.auto_commit_count == 1
        assert len(create_db.session.added) == 2
        assert app.account_id == account.id
        assert app.name == "测试应用"
        assert app.icon == "https://a.com/icon.png"
        assert app.description == "应用描述"
        assert app.draft_app_config_id == create_db.session.added[1].id

    def test_create_platform_app_for_admin_must_set_icon(self):
        """平台级 App 必须显式给 icon：ORM 传 None 会覆盖 server_default 导致 500。

        历史事故（2026-11-30 生产实测）：审批 Agent 提案走
        `create_and_publish_platform_agent` → `create_platform_app_for_admin`，
        构造 `App(...)` 时没传 `icon`；`model/app.py` 里 icon 是
        `nullable=False, server_default=''`，但 **ORM 显式插入 NULL 会覆盖
        server_default**，于是 `NotNullViolation: null value in column "icon"`，
        整条「审批建 Agent / 自进化」链路 100% 不可用，还残留脏行。
        """

        class _Session:
            def __init__(self):
                self.added = []

            def add(self, obj):
                self.added.append(obj)

            def flush(self):
                if self.added and getattr(self.added[-1], "id", None) is None:
                    self.added[-1].id = uuid4()

        class _DB:
            def __init__(self):
                self.session = _Session()

            @contextmanager
            def auto_commit(self):
                yield

        icon_stub = SimpleNamespace(
            _generate_default_icon=lambda name: f"default-icon::{name}"
        )
        service = _new_app_service(
            db=_DB(),
            app_icon_service=icon_stub,
            redis_client=SimpleNamespace(),
            cos_service=SimpleNamespace(),
            retrieval_service=SimpleNamespace(),
            app_config_service=SimpleNamespace(),
            api_provider_manager=SimpleNamespace(),
            conversation_service=SimpleNamespace(),
            language_model_manager=SimpleNamespace(),
            language_model_service=SimpleNamespace(),
            builtin_provider_manager=SimpleNamespace(),
        )

        app = service.create_platform_app_for_admin(name="周报助手")

        assert app.account_id is None
        # 关键断言：icon 不是 None（否则真实库里必然 500）
        assert app.icon is not None
        assert app.icon == "default-icon::周报助手"

    def test_get_app_owner_account_for_admin_platform_app_gives_actionable_error(self):
        """平台级 App（无归属账号）的报错必须**可操作**，而不是「账号不存在」。"""
        from internal.service.app_service import AppService

        app_id = uuid4()
        service = _new_app_service(
            db=_DummyDB(),
            redis_client=SimpleNamespace(),
            cos_service=SimpleNamespace(),
            retrieval_service=SimpleNamespace(),
            app_config_service=SimpleNamespace(),
            api_provider_manager=SimpleNamespace(),
            conversation_service=SimpleNamespace(),
            language_model_manager=SimpleNamespace(),
            language_model_service=SimpleNamespace(),
            builtin_provider_manager=SimpleNamespace(),
        )
        service._get_app_for_admin = lambda _id: SimpleNamespace(
            id=app_id, account_id=None
        )

        with pytest.raises(FailException) as exc:
            service.get_app_owner_account_for_admin(app_id)

        message = str(exc.value)
        assert "平台级资源" in message
        assert "debug_account_id" in message

    def test_auto_create_app_should_create_agent_with_generated_config(self, monkeypatch):
        account = SimpleNamespace(id=uuid4())

        class _AccountQuery:
            def get(self, account_id):
                assert account_id == account.id
                return account

        class _AutoCreateSession:
            def __init__(self):
                self.added = []

            def query(self, _model):
                return _AccountQuery()

            def add(self, obj):
                self.added.append(obj)

            def flush(self):
                if self.added and getattr(self.added[-1], "id", None) is None:
                    self.added[-1].id = uuid4()

        class _AutoCreateDB:
            def __init__(self):
                self.session = _AutoCreateSession()
                self.auto_commit_count = 0

            @contextmanager
            def auto_commit(self):
                self.auto_commit_count += 1
                yield

        class _Pipe:
            def __or__(self, _other):
                return self

            @staticmethod
            def invoke(_payload):
                return "你是一个专业助手"

        monkeypatch.setattr("internal.service.app_service.ChatPromptTemplate.from_messages", lambda _messages: _Pipe())
        monkeypatch.setattr("internal.service.app_service.StrOutputParser", lambda: object())
        mock_icon_generator = SimpleNamespace(
            generate_icon=Mock(return_value="https://cos.example.com/icons/demo.png")
        )
        service = _new_app_service(
            db=_AutoCreateDB(),
            redis_client=SimpleNamespace(),
            cos_service=SimpleNamespace(),
            retrieval_service=SimpleNamespace(),
            app_config_service=SimpleNamespace(),
            api_provider_manager=SimpleNamespace(),
            conversation_service=SimpleNamespace(
                generate_suggested_questions=lambda _histories: [" 你好 ", "", "你好", "问题2", "问题3", "问题4"]
            ),
            language_model_manager=SimpleNamespace(),
            language_model_service=SimpleNamespace(get_feature_model=lambda _feature: object()),
            builtin_provider_manager=SimpleNamespace(),
            icon_generator_service=mock_icon_generator,
        )

        service.auto_create_app(" 智能助手 ", " 负责回答问题 ", account.id)

        assert service.db.auto_commit_count == 1
        assert len(service.db.session.added) == 2
        app_record, draft_config = service.db.session.added
        assert app_record.name == "智能助手"
        assert app_record.description == "负责回答问题"
        assert app_record.icon == "https://cos.example.com/icons/demo.png"
        assert draft_config.preset_prompt == "你是一个专业助手"
        assert draft_config.tools == AppService.AUTO_CREATE_DEFAULT_TOOLS
        assert draft_config.tools[2]["provider_id"] == "qwen"
        assert draft_config.tools[2]["tool_id"] == "qwen_image_text_to_image"
        assert draft_config.opening_statement == "负责回答问题"
        assert draft_config.opening_questions == ["你好", "问题2", "问题3"]
        assert draft_config.speech_to_text["enable"] is True
        assert draft_config.text_to_speech["enable"] is True
        mock_icon_generator.generate_icon.assert_called_once_with(
            name="智能助手",
            description="负责回答问题",
        )

    def test_normalize_opening_questions_should_filter_invalid_and_fill_fallback(self):
        questions = AppService._normalize_opening_questions([123, " ", "问题A", "问题A"])

        assert len(questions) == 3
        assert questions[0] == "问题A"
        assert questions[1] == "这个Agent可以帮我做什么？"
        assert questions[2] == "我先提供哪些信息会更高效？"

    def test_normalize_opening_questions_should_skip_existing_fallback_question(self):
        # 当用户问题已包含兜底题时，不应重复插入同一题目。
        questions = AppService._normalize_opening_questions(["这个Agent可以帮我做什么？"])

        assert len(questions) == 3
        assert questions[0] == "这个Agent可以帮我做什么？"
        assert questions[1] == "我先提供哪些信息会更高效？"
        assert questions[2] == "可以先给我一个示例任务吗？"

    @pytest.mark.parametrize("seed", [7, 19, 43])
    def test_normalize_opening_questions_property_should_hold_invariants_under_random_inputs(self, seed):
        fallback_questions = [
            "这个Agent可以帮我做什么？",
            "我先提供哪些信息会更高效？",
            "可以先给我一个示例任务吗？",
        ]
        candidate_values = [
            None,
            0,
            {},
            "",
            " ",
            "  ",
            "问题A",
            "问题B",
            "问题C",
            " 问题D ",
            fallback_questions[0],
            fallback_questions[1],
            fallback_questions[2],
        ]
        rng = random.Random(seed)

        for _ in range(120):
            raw_questions = [
                rng.choice(candidate_values)
                for _ in range(rng.randint(0, 12))
            ]
            normalized_questions = AppService._normalize_opening_questions(raw_questions)

            assert len(normalized_questions) == 3
            assert len(set(normalized_questions)) == 3
            assert all(
                isinstance(question, str) and question and question.strip() == question
                for question in normalized_questions
            )

            expected_prefix = []
            for raw_question in raw_questions:
                if not isinstance(raw_question, str):
                    continue
                question = raw_question.strip()
                if not question:
                    continue
                if question in expected_prefix:
                    continue
                expected_prefix.append(question)
                if len(expected_prefix) >= 3:
                    break

            assert normalized_questions[:len(expected_prefix)] == expected_prefix
            assert all(
                question in expected_prefix or question in fallback_questions
                for question in normalized_questions
            )

    def test_auto_create_app_should_fallback_opening_statement_when_description_empty(self, monkeypatch):
        account = SimpleNamespace(id=uuid4())

        class _AccountQuery:
            def get(self, account_id):
                assert account_id == account.id
                return account

        class _AutoCreateSession:
            def __init__(self):
                self.added = []

            def query(self, _model):
                return _AccountQuery()

            def add(self, obj):
                self.added.append(obj)

            def flush(self):
                if self.added and getattr(self.added[-1], "id", None) is None:
                    self.added[-1].id = uuid4()

        class _AutoCreateDB:
            def __init__(self):
                self.session = _AutoCreateSession()

            @contextmanager
            def auto_commit(self):
                yield

        class _Pipe:
            def __or__(self, _other):
                return self

            @staticmethod
            def invoke(_payload):
                return "你是一个专业助手"

        monkeypatch.setattr("internal.service.app_service.ChatPromptTemplate.from_messages", lambda _messages: _Pipe())
        monkeypatch.setattr("internal.service.app_service.StrOutputParser", lambda: object())
        mock_icon_generator = SimpleNamespace(
            generate_icon=Mock(return_value="https://cos.example.com/icons/demo.png")
        )

        service = _new_app_service(
            db=_AutoCreateDB(),
            redis_client=SimpleNamespace(),
            cos_service=SimpleNamespace(),
            retrieval_service=SimpleNamespace(),
            app_config_service=SimpleNamespace(),
            api_provider_manager=SimpleNamespace(),
            conversation_service=SimpleNamespace(
                generate_suggested_questions=lambda _histories: (_ for _ in ()).throw(RuntimeError("llm failed"))
            ),
            language_model_manager=SimpleNamespace(),
            language_model_service=SimpleNamespace(get_feature_model=lambda _feature: object()),
            builtin_provider_manager=SimpleNamespace(),
            icon_generator_service=mock_icon_generator,
        )

        service.auto_create_app("助手", "", account.id)

        draft_config = service.db.session.added[1]
        assert draft_config.opening_statement.startswith("你好，我是助手")
        assert len(draft_config.opening_questions) == 3
        mock_icon_generator.generate_icon.assert_called_once_with(
            name="助手",
            description="",
        )

    def test_auto_create_app_should_raise_when_icon_generation_failed(self, monkeypatch):
        class _Pipe:
            def __or__(self, _other):
                return self

            @staticmethod
            def invoke(_payload):
                return "你是一个专业助手"

        monkeypatch.setattr("internal.service.app_service.ChatPromptTemplate.from_messages", lambda _messages: _Pipe())
        monkeypatch.setattr("internal.service.app_service.StrOutputParser", lambda: object())
        service = _new_app_service(
            db=_DummyDB(),
            redis_client=SimpleNamespace(),
            cos_service=SimpleNamespace(),
            retrieval_service=SimpleNamespace(),
            app_config_service=SimpleNamespace(),
            api_provider_manager=SimpleNamespace(),
            conversation_service=SimpleNamespace(generate_suggested_questions=lambda _histories: []),
            language_model_manager=SimpleNamespace(),
            language_model_service=SimpleNamespace(get_feature_model=lambda _feature: object()),
            builtin_provider_manager=SimpleNamespace(),
            icon_generator_service=SimpleNamespace(
                generate_icon=Mock(side_effect=FailException("icon failed"))
            ),
        )
        service.conversation_service = SimpleNamespace(generate_suggested_questions=lambda _histories: [])

        with pytest.raises(FailException):
            service.auto_create_app("助手", "x" * 2101, uuid4())

    def test_cancel_publish_should_raise_when_app_is_not_published(self, monkeypatch):
        service = _build_service()
        app = SimpleNamespace(status=AppStatus.DRAFT.value)
        monkeypatch.setattr(service, "get_app", lambda *_args, **_kwargs: app)

        with pytest.raises(FailException):
            service.cancel_publish_app_config(uuid4(), SimpleNamespace(id=uuid4()))

    def test_cancel_publish_should_update_status_and_delete_joins(self, monkeypatch):
        service = _build_service()
        removed_app_ids = []
        service.public_agent_registry_service = SimpleNamespace(
            remove_public_app=lambda app_id: removed_app_ids.append(app_id),
        )
        app = SimpleNamespace(id=uuid4(), status=AppStatus.PUBLISHED.value, app_config_id=uuid4())
        monkeypatch.setattr(service, "get_app", lambda *_args, **_kwargs: app)

        update_calls = []
        monkeypatch.setattr(
            service,
            "update",
            lambda target, **kwargs: update_calls.append((target, kwargs)) or target,
        )

        result = service.cancel_publish_app_config(uuid4(), SimpleNamespace(id=uuid4()))

        assert result is app
        assert update_calls[0][0] is app
        assert update_calls[0][1]["status"] == AppStatus.DRAFT.value
        assert update_calls[0][1]["app_config_id"] is None
        assert update_calls[0][1]["is_public"] is False
        assert update_calls[0][1]["published_at"] is None
        assert service.db.session.query_instance.filtered is False
        assert service.db.session.query_instance.deleted is False
        assert service.db.auto_commit_count == 0
        assert removed_app_ids == [app.id]

    def test_cancel_publish_should_fallback_to_enqueue_when_remove_public_app_failed(self, monkeypatch):
        service = _build_service()
        app = SimpleNamespace(id=uuid4(), status=AppStatus.PUBLISHED.value, app_config_id=uuid4())
        monkeypatch.setattr(service, "get_app", lambda *_args, **_kwargs: app)
        monkeypatch.setattr(service, "update", lambda target, **kwargs: target)

        enqueued_app_ids = []
        service.public_agent_registry_service = SimpleNamespace(
            remove_public_app=Mock(side_effect=RuntimeError("faiss down")),
        )
        monkeypatch.setattr(
            service,
            "_enqueue_public_app_registry_sync",
            lambda app_id: enqueued_app_ids.append(app_id),
        )

        result = service.cancel_publish_app_config(uuid4(), SimpleNamespace(id=uuid4()))

        assert result is app
        assert enqueued_app_ids == [app.id]

    def test_enqueue_public_app_registry_sync_should_use_apply_async_without_result_backend(self, monkeypatch):
        apply_async = Mock()
        monkeypatch.setattr(
            "internal.service.app_service.sync_public_app_registry",
            SimpleNamespace(apply_async=apply_async),
        )

        app_id = uuid4()
        AppService._enqueue_public_app_registry_sync(app_id)

        apply_async.assert_called_once_with(
            args=(str(app_id),),
            ignore_result=True,
            retry=False,
        )

    def test_get_debug_conversation_summary_should_raise_when_long_term_memory_disabled(self, monkeypatch):
        service = _build_service()
        debug_service = _new_app_debug_service(app_service=service)
        app = SimpleNamespace(debug_conversation_id=uuid4(), debug_conversation=SimpleNamespace(summary="old"))
        monkeypatch.setattr(service, "get_app", lambda *_args, **_kwargs: app)
        monkeypatch.setattr(
            service,
            "get_draft_app_config",
            lambda *_args, **_kwargs: {"long_term_memory": {"enable": False}},
        )

        with pytest.raises(FailException):
            debug_service.get_debug_conversation_summary(uuid4(), SimpleNamespace(id=uuid4()))

    def test_get_debug_conversation_summary_should_return_summary_when_enabled(self, monkeypatch):
        service = _build_service()
        debug_service = _new_app_debug_service(app_service=service)
        conv_id = uuid4()
        app = SimpleNamespace(debug_conversation_id=conv_id, debug_conversation=SimpleNamespace(id=conv_id, summary="new-summary"))
        monkeypatch.setattr(service, "get_app", lambda *_args, **_kwargs: app)
        monkeypatch.setattr(
            service,
            "get_draft_app_config",
            lambda *_args, **_kwargs: {"long_term_memory": {"enable": True}},
        )
        # 摘要已改为从 ContextSegmentService 读（不再读 conversation.summary）
        from internal.service.context_segment_service import ContextSegmentService

        seen = {}
        monkeypatch.setattr(
            ContextSegmentService,
            "latest_summary",
            lambda self, cid: seen.setdefault("cid", cid) and "new-summary",
        )

        result = debug_service.get_debug_conversation_summary(uuid4(), SimpleNamespace(id=uuid4()))

        assert result == "new-summary"
        assert seen["cid"] == conv_id

    def test_update_debug_conversation_summary_should_update_when_enabled(self, monkeypatch):
        service = _build_service()
        debug_service = _new_app_debug_service(app_service=service)
        conv_id = uuid4()
        debug_conversation = SimpleNamespace(id=conv_id, summary="old-summary")
        app = SimpleNamespace(debug_conversation_id=conv_id, debug_conversation=debug_conversation)
        monkeypatch.setattr(service, "get_app", lambda *_args, **_kwargs: app)
        monkeypatch.setattr(
            service,
            "get_draft_app_config",
            lambda *_args, **_kwargs: {"long_term_memory": {"enable": True}},
        )
        # 摘要写入已改为 ContextSegmentService.set_manual_summary（段落模型）
        from internal.service.context_segment_service import ContextSegmentService

        updates = []
        monkeypatch.setattr(
            ContextSegmentService,
            "set_manual_summary",
            lambda self, cid, summary: updates.append((cid, summary)),
        )

        result = debug_service.update_debug_conversation_summary(
            uuid4(),
            "fresh-summary",
            SimpleNamespace(id=uuid4()),
        )

        assert result is debug_conversation
        assert updates == [(conv_id, "fresh-summary")]

    def test_update_debug_conversation_summary_should_raise_when_long_term_memory_disabled(self, monkeypatch):
        service = _build_service()
        debug_service = _new_app_debug_service(app_service=service)
        app = SimpleNamespace(debug_conversation=SimpleNamespace(summary="old-summary"))
        monkeypatch.setattr(service, "get_app", lambda *_args, **_kwargs: app)
        monkeypatch.setattr(
            service,
            "get_draft_app_config",
            lambda *_args, **_kwargs: {"long_term_memory": {"enable": False}},
        )

        with pytest.raises(FailException):
            debug_service.update_debug_conversation_summary(uuid4(), "fresh-summary", SimpleNamespace(id=uuid4()))

    def test_delete_debug_conversation_should_noop_when_not_exists(self, monkeypatch):
        service = _build_service()
        debug_service = _new_app_debug_service(app_service=service)
        app = SimpleNamespace(debug_conversation_id=None)
        monkeypatch.setattr(service, "get_app", lambda *_args, **_kwargs: app)

        update_calls = []
        monkeypatch.setattr(
            debug_service,
            "update",
            lambda target, **kwargs: update_calls.append((target, kwargs)) or target,
        )

        result = debug_service.delete_debug_conversation(uuid4(), SimpleNamespace(id=uuid4()))

        assert result is app
        assert update_calls == []

    def test_delete_debug_conversation_should_clear_debug_conversation_id(self, monkeypatch):
        service = _build_service()
        debug_service = _new_app_debug_service(app_service=service)
        app = SimpleNamespace(debug_conversation_id=uuid4())
        monkeypatch.setattr(service, "get_app", lambda *_args, **_kwargs: app)

        updates = []
        monkeypatch.setattr(
            debug_service,
            "update",
            lambda target, **kwargs: updates.append((target, kwargs)) or target,
        )

        result = debug_service.delete_debug_conversation(uuid4(), SimpleNamespace(id=uuid4()))

        assert result is app
        assert updates[0][0] is app
        assert updates[0][1]["debug_conversation_id"] is None

    def test_regenerate_web_app_token_should_raise_when_not_published(self, monkeypatch):
        service = _build_service()
        app = SimpleNamespace(status=AppStatus.DRAFT.value)
        monkeypatch.setattr(service.app_icon_service, "get_app", lambda *_args, **_kwargs: app)

        with pytest.raises(FailException):
            service.regenerate_web_app_token(uuid4(), SimpleNamespace(id=uuid4()))

    def test_regenerate_web_app_token_should_update_token_when_published(self, monkeypatch):
        service = _build_service()
        app = SimpleNamespace(status=AppStatus.PUBLISHED.value, token="")
        monkeypatch.setattr(service.app_icon_service, "get_app", lambda *_args, **_kwargs: app)
        monkeypatch.setattr("internal.service.app_icon_service.generate_random_string", lambda _length: "fixed-token-1234")

        updates = []
        monkeypatch.setattr(
            service.app_icon_service,
            "update",
            lambda target, **kwargs: updates.append((target, kwargs)) or target,
        )

        token = service.regenerate_web_app_token(uuid4(), SimpleNamespace(id=uuid4()))

        assert token == "fixed-token-1234"
        assert updates[0][0] is app
        assert updates[0][1]["token"] == "fixed-token-1234"

    def test_delete_app_should_enter_recycle_bin_and_return_app(self, monkeypatch):
        service = _build_service()
        account = SimpleNamespace(id=uuid4())
        app = SimpleNamespace(id=uuid4(), account_id=account.id, name="测试应用")
        monkeypatch.setattr(service, "get_app", lambda *_args, **_kwargs: app)
        calls = []
        monkeypatch.setattr(
            "internal.service.recycle_bin_service.RecycleBinService.delete_resource",
            lambda self, **kwargs: calls.append(kwargs) or True,
        )

        result = service.delete_app(app.id, account)

        assert result is app
        assert calls[0]["resource_type"] == "app"
        assert calls[0]["resource_id"] == app.id
        assert calls[0]["resource_name"] == app.name
        assert calls[0]["deleted_by"] == account.id

    def test_update_app_should_delegate_update_and_return_app(self, monkeypatch):
        service = _build_service()
        account = SimpleNamespace(id=uuid4())
        app = SimpleNamespace(id=uuid4(), account_id=account.id, name="old")
        monkeypatch.setattr(service, "get_app", lambda *_args, **_kwargs: app)
        updates = []
        monkeypatch.setattr(
            service,
            "update",
            lambda target, **kwargs: updates.append((target, kwargs)) or target,
        )

        result = service.update_app(app.id, account, name="new")

        assert result is app
        assert updates == [(app, {"name": "new"})]

    def test_get_app_should_raise_when_not_found(self, monkeypatch):
        service = _build_service()
        monkeypatch.setattr(service, "get", lambda *_args, **_kwargs: None)

        with pytest.raises(NotFoundException):
            service.get_app(uuid4(), SimpleNamespace(id=uuid4()))

    def test_get_app_should_raise_when_account_has_no_permission(self, monkeypatch):
        service = _build_service()
        monkeypatch.setattr(
            service,
            "get",
            lambda *_args, **_kwargs: SimpleNamespace(id=uuid4(), account_id=uuid4()),
        )

        with pytest.raises(ForbiddenException):
            service.get_app(uuid4(), SimpleNamespace(id=uuid4()))

    def test_get_app_should_return_record_when_owned(self, monkeypatch):
        service = _build_service()
        account = SimpleNamespace(id=uuid4())
        app = SimpleNamespace(id=uuid4(), account_id=account.id)
        monkeypatch.setattr(service, "get", lambda *_args, **_kwargs: app)

        result = service.get_app(app.id, account)

        assert result is app

    def test_get_draft_app_config_should_delegate_to_app_config_service(self, monkeypatch):
        service = _build_service()
        app = SimpleNamespace(id=uuid4())
        monkeypatch.setattr(service, "get_app", lambda *_args, **_kwargs: app)
        service.app_config_service = SimpleNamespace(
            get_draft_app_config=lambda target_app: {"app_id": target_app.id, "preset_prompt": "prompt"}
        )

        result = service.get_draft_app_config(app.id, SimpleNamespace(id=uuid4()))

        assert result["app_id"] == app.id

    def test_get_draft_app_config_should_attach_runtime_capabilities(self, monkeypatch):
        service = _build_service()
        app = SimpleNamespace(id=uuid4())
        draft_config = {
            "app_id": app.id,
            "preset_prompt": "prompt",
            "model_config": {"provider": "openai", "model": "gpt-4o-mini"},
        }
        capabilities = {"image_input": {"enabled": True}}
        monkeypatch.setattr(service, "get_app", lambda *_args, **_kwargs: app)
        service.app_config_service = SimpleNamespace(
            get_draft_app_config=lambda target_app: draft_config
        )
        service.language_model_service = SimpleNamespace(
            describe_runtime_capabilities=lambda model_config, entrypoint: capabilities
            if model_config == draft_config["model_config"] and entrypoint == "debugger"
            else None
        )

        result = service.get_draft_app_config(app.id, SimpleNamespace(id=uuid4()))

        assert result["capabilities"] == capabilities

    def test_build_runtime_tools_for_config_should_merge_mcp_and_agent_bindings(self):
        service = _build_service()
        runtime_service = _new_app_runtime_service()
        app_id = uuid4()
        agent_binding_calls = []
        service.app_config_service = SimpleNamespace(
            get_langchain_tools_by_tools_config=lambda tools, *_args, **_kwargs: ["tool-a"] if tools == [{"type": "builtin_tool"}] else [],
            get_langchain_tools_by_mcp_bindings=lambda mcp_bindings, mcp_tool_snapshots=None: (
                ["mcp-a"] if mcp_bindings == [{"name": "mcp"}] and mcp_tool_snapshots == [] else []
            ),
            get_langchain_tools_by_workflow_ids=lambda bindings, **_kwargs: ["wf-a"] if bindings == [{"id": "wf-1"}] else [],
        )
        service.retrieval_service = SimpleNamespace()
        runtime_service.get_langchain_tools_by_agent_bindings = lambda agent_bindings, **kwargs: agent_binding_calls.append(
            {"agent_bindings": agent_bindings, "kwargs": kwargs}
        ) or (["agent-a"] if agent_bindings == [{"app_id": "agent-1"}] else [])

        tools = AppRuntimeService.build_runtime_tools_for_config(
            app_config_service=service.app_config_service,
            retrieval_service=service.retrieval_service,
            app_service=runtime_service,
            account=SimpleNamespace(id=uuid4()),
            app_id=app_id,
            draft_app_config={
                "tools": [{"type": "builtin_tool"}],
                "mcp_bindings": [{"name": "mcp"}],
                "workflows": [{"id": "wf-1"}],
                "agent_bindings": [{"app_id": "agent-1"}],
                "knowledge_base_ids": [],
            },
        )

        # 断言「四类来源都被装配进来」即可，不锁定精确列表：
        # 记忆工具（MemoryAddTool 等）会按账号自动挂载，属于后续迭代新增，
        # 严格相等会让这些测试在无关改动下失效（2026-11-30 实测 5 个用例已因此过期）。
        for expected in ("tool-a", "mcp-a", "wf-a", "agent-a"):
            assert expected in tools, f"缺少 {expected}，实际：{tools}"
        assert agent_binding_calls[0]["agent_bindings"] == [{"app_id": "agent-1"}]
        assert agent_binding_calls[0]["kwargs"]["app_id"] == app_id

    def test_create_runtime_agent_should_select_deep_thinking_agent_and_forward_runtime_context(
        self, monkeypatch
    ):
        account = SimpleNamespace(id=uuid4())
        llm = SimpleNamespace(features=[])
        draft_app_config = {
            "preset_prompt": "prompt",
            "long_term_memory": {"enable": True},
            "review_config": {"enable": False},
            "skills": [
                {
                    "label": "网页研究",
                    "readme": "# Web Research\nUse browser tools for research.",
                    "executor_type": "scf",
                }
            ],
        }
        capture = {}

        class _FakeDeepThinkingAgent:
            def __init__(self, llm, agent_config):
                capture["llm"] = llm
                capture["agent_config"] = agent_config

        monkeypatch.setattr(
            "internal.service.app_runtime_service.AgentConfig",
            lambda **kwargs: SimpleNamespace(**kwargs),
        )
        monkeypatch.setattr(
            "internal.service.app_runtime_service.DeepThinkingAgent",
            _FakeDeepThinkingAgent,
        )

        agent = AppRuntimeService.create_runtime_agent(
            llm=llm,
            account=account,
            draft_app_config=draft_app_config,
            tools=["tool-a"],
            reasoning_effort="max",
            flask_app="flask-app",
            invoke_from=InvokeFrom.WEB_APP.value,
        )

        assert isinstance(agent, _FakeDeepThinkingAgent)
        assert capture["llm"] is llm
        assert capture["agent_config"].reasoning_effort == "max"
        assert capture["agent_config"].runtime_flask_app == "flask-app"
        assert capture["agent_config"].invoke_from == InvokeFrom.WEB_APP.value
        assert capture["agent_config"].tools == ["tool-a"]
        assert "已绑定 Skills" in capture["agent_config"].preset_prompt
        assert "Web Research" in capture["agent_config"].preset_prompt

    def test_create_runtime_agent_should_append_mcp_prompt(self, monkeypatch):
        account = SimpleNamespace(id=uuid4())
        llm = SimpleNamespace(features=[])
        draft_app_config = {
            "preset_prompt": "prompt",
            "long_term_memory": {"enable": True},
            "review_config": {"enable": False},
            "mcp_bindings": [
                {
                    "name": "12306-mcp",
                    "label": "12306 车票查询 MCP",
                    "description": "免费直连的 12306 车票查询 MCP，适合铁路出行与余票查询。",
                    "source_key": "@Joooook/12306-mcp",
                    "enabled": True,
                }
            ],
        }
        capture = {}

        class _FakeDeepThinkingAgent:
            def __init__(self, llm, agent_config):
                capture["llm"] = llm
                capture["agent_config"] = agent_config

        monkeypatch.setattr(
            "internal.service.app_runtime_service.AgentConfig",
            lambda **kwargs: SimpleNamespace(**kwargs),
        )
        monkeypatch.setattr(
            "internal.service.app_runtime_service.DeepThinkingAgent",
            _FakeDeepThinkingAgent,
        )

        agent = AppRuntimeService.create_runtime_agent(
            llm=llm,
            account=account,
            draft_app_config=draft_app_config,
            tools=["tool-a"],
            reasoning_effort="max",
            flask_app="flask-app",
            invoke_from=InvokeFrom.WEB_APP.value,
        )

        assert isinstance(agent, _FakeDeepThinkingAgent)
        assert capture["agent_config"].tools == ["tool-a"]
        assert "已绑定 MCP" in capture["agent_config"].preset_prompt
        assert "12306 车票查询 MCP" in capture["agent_config"].preset_prompt
        assert "请优先调用对应 MCP" in capture["agent_config"].preset_prompt

    def test_create_runtime_agent_should_append_agent_binding_prompt(self, monkeypatch):
        account = SimpleNamespace(id=uuid4())
        llm = SimpleNamespace(features=[])
        draft_app_config = {
            "preset_prompt": "prompt",
            "long_term_memory": {"enable": True},
            "review_config": {"enable": False},
            "agent_bindings": [
                {
                    "app_id": str(uuid4()),
                    "name": "singleton-smoke-20260404",
                    "description": "A2A 应用广场 · 公开应用",
                    "source_scope": "public",
                    "invoke_mode": "a2a",
                    "tool_name": "agent_app_singleton_smoke_20260404",
                }
            ],
        }
        capture = {}

        class _FakeDeepThinkingAgent:
            def __init__(self, llm, agent_config):
                capture["llm"] = llm
                capture["agent_config"] = agent_config

        monkeypatch.setattr(
            "internal.service.app_runtime_service.AgentConfig",
            lambda **kwargs: SimpleNamespace(**kwargs),
        )
        monkeypatch.setattr(
            "internal.service.app_runtime_service.DeepThinkingAgent",
            _FakeDeepThinkingAgent,
        )

        agent = AppRuntimeService.create_runtime_agent(
            llm=llm,
            account=account,
            draft_app_config=draft_app_config,
            tools=["tool-a"],
            reasoning_effort="max",
            flask_app="flask-app",
            invoke_from=InvokeFrom.WEB_APP.value,
        )

        assert isinstance(agent, _FakeDeepThinkingAgent)
        assert capture["agent_config"].tools == ["tool-a"]
        assert "已绑定 Agent 子应用" in capture["agent_config"].preset_prompt
        assert "singleton-smoke-20260404" in capture["agent_config"].preset_prompt
        assert "agent_app_singleton_smoke_20260404" in capture["agent_config"].preset_prompt
        assert "通过 A2A 协议委派" in capture["agent_config"].preset_prompt

    def test_create_runtime_agent_should_append_runtime_mcp_tool_names(self, monkeypatch):
        account = SimpleNamespace(id=uuid4())
        llm = SimpleNamespace(features=[])
        draft_app_config = {
            "preset_prompt": "prompt",
            "long_term_memory": {"enable": True},
            "review_config": {"enable": False},
        }
        capture = {}

        class _FakeTool:
            def __init__(self, name, description):
                self.name = name
                self.description = description

        class _FakeDeepThinkingAgent:
            def __init__(self, llm, agent_config):
                capture["llm"] = llm
                capture["agent_config"] = agent_config

        monkeypatch.setattr(
            "internal.service.app_runtime_service.AgentConfig",
            lambda **kwargs: SimpleNamespace(**kwargs),
        )
        monkeypatch.setattr(
            "internal.service.app_runtime_service.DeepThinkingAgent",
            _FakeDeepThinkingAgent,
        )

        agent = AppRuntimeService.create_runtime_agent(
            llm=llm,
            account=account,
            draft_app_config=draft_app_config,
            tools=[
                _FakeTool("mcp__12306-mcp__query_train_info", "查询列车信息"),
                _FakeTool("mcp__12306-mcp__query_train_info_by_station", "按车站查询列车信息"),
                _FakeTool("dataset_retrieval", "知识库检索"),
            ],
            reasoning_effort="max",
            flask_app="flask-app",
            invoke_from=InvokeFrom.WEB_APP.value,
        )

        assert isinstance(agent, _FakeDeepThinkingAgent)
        assert "运行时可用的 MCP 工具" in capture["agent_config"].preset_prompt
        assert "mcp__12306-mcp__query_train_info" in capture["agent_config"].preset_prompt
        assert "mcp__12306-mcp__query_train_info_by_station" in capture["agent_config"].preset_prompt
        assert "12306 MCP 使用流程" not in capture["agent_config"].preset_prompt
        assert "dataset_retrieval" not in capture["agent_config"].preset_prompt

    def test_copy_app_should_clone_app_and_draft_config(self, monkeypatch):
        class _Session:
            def __init__(self):
                self.added = []

            def add(self, obj):
                self.added.append(obj)

            def flush(self):
                if self.added and getattr(self.added[-1], "id", None) is None:
                    self.added[-1].id = uuid4()

        class _DB:
            def __init__(self):
                self.session = _Session()

            @contextmanager
            def auto_commit(self):
                yield

        class _FakeApp:
            def __init__(self, **kwargs):
                for key, value in kwargs.items():
                    setattr(self, key, value)
                self.id = getattr(self, "id", None)

        class _FakeAppConfigVersion:
            def __init__(self, **kwargs):
                for key, value in kwargs.items():
                    setattr(self, key, value)
                self.id = getattr(self, "id", None)

        service = _new_app_service(
            db=_DB(),
            redis_client=SimpleNamespace(),
            cos_service=SimpleNamespace(),
            retrieval_service=SimpleNamespace(),
            app_config_service=SimpleNamespace(),
            api_provider_manager=SimpleNamespace(),
            conversation_service=SimpleNamespace(),
            language_model_manager=SimpleNamespace(),
            language_model_service=SimpleNamespace(),
            builtin_provider_manager=SimpleNamespace(),
        )
        account = SimpleNamespace(id=uuid4())
        draft_config = SimpleNamespace(
            id=uuid4(),
            app_id=uuid4(),
            version=5,
            updated_at=None,
            created_at=None,
            dialog_round=3,
            preset_prompt="prompt",
            model_config={"provider": "openai", "model": "gpt-4o-mini"},
            tools=[],
            workflows=[],
            knowledge_base_ids=[],
            retrieval_config={},
            long_term_memory={"enable": True},
            opening_statement="hello",
            opening_questions=["q1"],
            speech_to_text={"enable": False},
            text_to_speech={"enable": False},
            suggested_after_answer={"enable": True},
            review_config={"enable": False},
        )
        app = SimpleNamespace(
            id=uuid4(),
            app_config_id=uuid4(),
            draft_app_config_id=draft_config.id,
            debug_conversation_id=uuid4(),
            status=AppStatus.PUBLISHED.value,
            updated_at=None,
            created_at=None,
            account_id=account.id,
            name="原应用",
            icon="https://a.com/app.png",
            description="desc",
            draft_app_config=draft_config,
        )

        monkeypatch.setattr(service, "get_app", lambda *_args, **_kwargs: app)
        monkeypatch.setattr("internal.service.app_service.App", _FakeApp)
        monkeypatch.setattr("internal.service.app_service.AppConfigVersion", _FakeAppConfigVersion)

        new_app = service.copy_app(app.id, account)

        assert new_app.status == AppStatus.DRAFT.value
        assert len(service.db.session.added) == 2
        copied_draft = service.db.session.added[1]
        assert copied_draft.app_id == new_app.id
        assert copied_draft.version == 0
        assert new_app.draft_app_config_id == copied_draft.id

    def test_get_apps_with_page_should_use_paginator(self, monkeypatch):
        service = _build_service()
        account = SimpleNamespace(id=uuid4())
        captures = {}

        class _Paginator:
            def __init__(self, db, req):
                captures["db"] = db
                captures["req"] = req

            def paginate(self, query):
                captures["query"] = query
                return ["app-1"]

        monkeypatch.setattr("internal.service.app_service.Paginator", _Paginator)
        req = SimpleNamespace(
            current_page=SimpleNamespace(data=1),
            page_size=SimpleNamespace(data=20),
            search_word=SimpleNamespace(data="demo"),
        )

        apps, paginator = service.get_apps_with_page(req, account)

        assert apps == ["app-1"]
        assert captures["req"] is req
        assert captures["db"] is service.db
        assert captures["query"] is not None
        assert isinstance(paginator, _Paginator)

    def test_get_apps_with_page_should_build_default_filter_when_search_word_empty(self, monkeypatch):
        service = _build_service()
        account = SimpleNamespace(id=uuid4())
        captured = {}

        class _Query:
            def __init__(self):
                self.filter_calls = []

            def filter(self, *args, **_kwargs):
                self.filter_calls.append(args)
                return self

            def order_by(self, *_args, **_kwargs):
                return self

        query = _Query()
        service.db.session = SimpleNamespace(query=lambda _model: query)

        class _Paginator:
            def __init__(self, db, req):
                pass

            def paginate(self, query_obj):
                captured["query"] = query_obj
                return ["app-a"]

        monkeypatch.setattr("internal.service.app_service.Paginator", _Paginator)
        req = SimpleNamespace(
            current_page=SimpleNamespace(data=1),
            page_size=SimpleNamespace(data=20),
            search_word=SimpleNamespace(data=""),
        )

        apps, _paginator = service.get_apps_with_page(req, account)

        assert apps == ["app-a"]
        assert captured["query"] is query
        assert len(query.filter_calls[0]) == 1

    def test_update_draft_app_config_should_validate_and_update_record(self, monkeypatch):
        service = _build_service()
        service.app_config_service = SimpleNamespace(
            prepare_mcp_tool_snapshots=lambda _bindings, existing_snapshots=None: existing_snapshots or []
        )
        account = SimpleNamespace(id=uuid4())
        draft_record = SimpleNamespace(id=uuid4())
        app = SimpleNamespace(id=uuid4(), draft_app_config=draft_record)
        monkeypatch.setattr(service, "get_app", lambda *_args, **_kwargs: app)
        monkeypatch.setattr(
            service,
            "_validate_draft_app_config",
            lambda draft_config, _account, *_args: {"model_config": draft_config["model_config"]},
        )
        updates = []
        monkeypatch.setattr(
            service,
            "update",
            lambda target, **kwargs: updates.append((target, kwargs)) or target,
        )
        enqueued = []
        monkeypatch.setattr(
            service,
            "_enqueue_mcp_tool_snapshot_prewarm",
            lambda app_id, config_type: enqueued.append((app_id, config_type)),
        )

        result = service.update_draft_app_config(
            app.id,
            {"model_config": {"provider": "openai", "model": "gpt-4o-mini", "parameters": {}}},
            account,
        )

        assert result is draft_record
        assert updates[0][0] is draft_record
        assert "updated_at" in updates[0][1]
        assert updates[0][1]["model_config"]["model"] == "gpt-4o-mini"
        assert enqueued == [(app.id, AppConfigType.DRAFT.value)]

    def test_validate_draft_app_config_should_allow_agent_bindings(self):
        service = _build_service()
        app_id = uuid4()
        account = SimpleNamespace(id=uuid4())
        target_app_id = uuid4()
        validate_bindings = [
            {
                "app_id": str(target_app_id),
                "invoke_mode": "a2a",
                "name": "客服助手",
                "icon": "",
                "description": "示例 Agent",
                "source_scope": "public",
                "is_public": True,
                "status": AppStatus.PUBLISHED.value,
                "tool_name": "agent_app_target",
            }
        ]
        calls = {}

        def _process_and_validate_agent_bindings(agent_bindings, **kwargs):
            calls["agent_bindings"] = agent_bindings
            calls["kwargs"] = kwargs
            return [], validate_bindings

        service.app_config_service = SimpleNamespace(
            process_and_validate_agent_bindings=_process_and_validate_agent_bindings
        )

        payload = {"agent_bindings": [{"app_id": str(target_app_id)}]}

        validated = service._validate_draft_app_config(payload, account, app_id)

        assert calls["agent_bindings"] == [
            {"app_id": str(target_app_id)}
        ]
        assert calls["kwargs"]["current_account_id"] == account.id
        assert calls["kwargs"]["current_app_id"] == app_id
        assert validated["agent_bindings"] == validate_bindings

    def test_publish_draft_app_config_should_create_runtime_config_and_history(self, monkeypatch):
        class _ScalarQuery:
            def __init__(self, value):
                self.value = value

            def filter(self, *_args):
                return self

            def scalar(self):
                return self.value

        class _Session:
            def __init__(self, scalar_query):
                self.scalar_query = scalar_query

            def query(self, _model):
                return self.scalar_query

        class _DB:
            def __init__(self, session):
                self.session = session
                self.auto_commit_count = 0

            @contextmanager
            def auto_commit(self):
                self.auto_commit_count += 1
                yield

        scalar_query = _ScalarQuery(2)
        synced_app_ids = []
        service = _new_app_service(
            db=_DB(_Session(scalar_query)),
            redis_client=SimpleNamespace(),
            cos_service=SimpleNamespace(),
            retrieval_service=SimpleNamespace(),
            app_config_service=SimpleNamespace(),
            api_provider_manager=SimpleNamespace(),
            conversation_service=SimpleNamespace(),
            language_model_manager=SimpleNamespace(),
            language_model_service=SimpleNamespace(),
            builtin_provider_manager=SimpleNamespace(),
            public_agent_registry_service=SimpleNamespace(),
        )
        monkeypatch.setattr(
            "internal.service.app_service.sync_public_app_registry",
            SimpleNamespace(delay=lambda app_id: synced_app_ids.append(app_id)),
        )
        account = SimpleNamespace(id=uuid4())
        app_id = uuid4()
        mcp_tool_snapshots = [
            {
                "binding_identity": "streamable_http:https://mcp.example.com:Weather MCP",
                "binding_hash": "hash-1",
                "binding": {
                    "name": "Weather MCP",
                    "description": "weather",
                    "transport": "streamable_http",
                    "url": "https://mcp.example.com",
                    "enabled": True,
                    "headers": [],
                    "tool_names": [],
                    "timeout_seconds": 30,
                    "args": [],
                    "env": {},
                },
                "status": "ready",
                "tool_definitions": [
                    {
                        "name": "weather",
                        "description": "天气查询",
                        "inputSchema": {"type": "object", "properties": {}},
                    }
                ],
                "tool_names": ["weather"],
                "tool_count": 1,
                "schema_hash": "schema-hash-1",
                "last_attempt_at": 1,
                "last_success_at": 1,
                "last_error": "",
                "retry_count": 0,
                "retryable": False,
            }
        ]
        app = SimpleNamespace(
            id=app_id,
            published_at=None,
            draft_app_config=SimpleNamespace(
                id=uuid4(),
                app_id=app_id,
                version=0,
                config_type="draft",
                updated_at=None,
                created_at=None,
                model_config={"provider": "openai", "model": "gpt-4o-mini"},
                dialog_round=3,
                preset_prompt="prompt",
                tools=[],
                workflows=[],
                knowledge_base_ids=[],
                retrieval_config={},
                long_term_memory={"enable": True},
                opening_statement="hello",
                opening_questions=["q1"],
                speech_to_text={"enable": False},
                text_to_speech={"enable": False},
                suggested_after_answer={"enable": True},
                review_config={"enable": False},
                mcp_bindings=[
                    {
                        "name": "Weather MCP",
                        "description": "weather",
                        "transport": "streamable_http",
                        "url": "https://mcp.example.com",
                        "enabled": True,
                        "headers": [],
                        "tool_names": [],
                        "timeout_seconds": 30,
                        "args": [],
                        "env": {},
                    }
                ],
                agent_bindings=[
                    {
                        "app_id": str(uuid4()),
                        "invoke_mode": "a2a",
                        "name": "客服助手",
                        "icon": "",
                        "description": "示例 Agent",
                        "source_scope": "public",
                        "is_public": True,
                        "status": AppStatus.PUBLISHED.value,
                        "tool_name": "agent_app_target",
                    }
                ],
                mcp_tool_snapshots=mcp_tool_snapshots,
            ),
        )
        monkeypatch.setattr(service, "get_app", lambda *_args, **_kwargs: app)
        monkeypatch.setattr(
            service,
            "get_draft_app_config",
            lambda *_args, **_kwargs: {
                "model_config": {"provider": "openai", "model": "gpt-4o-mini"},
                "dialog_round": 3,
                "preset_prompt": "prompt",
                "tools": [
                    {
                        "type": "builtin_tool",
                        "provider": {"id": "search"},
                        "tool": {"name": "web_search", "params": {"query": "weather"}},
                    }
                ],
                "workflows": [{"id": "wf-1"}],
                "knowledge_base_ids": ["dataset-1"],
                "retrieval_config": {},
                "long_term_memory": {"enable": True},
                "opening_statement": "hello",
                "opening_questions": ["q1"],
                "speech_to_text": {"enable": False},
                "text_to_speech": {"enable": False},
                "suggested_after_answer": {"enable": True},
                "review_config": {"enable": False},
                "mcp_bindings": [
                    {
                        "name": "Weather MCP",
                        "description": "weather",
                        "transport": "streamable_http",
                        "url": "https://mcp.example.com",
                        "enabled": True,
                        "headers": [],
                        "tool_names": [],
                        "timeout_seconds": 30,
                        "args": [],
                        "env": {},
                    }
                ],
                "agent_bindings": [
                    {
                        "app_id": app.draft_app_config.agent_bindings[0]["app_id"],
                        "invoke_mode": "a2a",
                        "name": "客服助手",
                        "icon": "",
                        "description": "示例 Agent",
                        "source_scope": "public",
                        "is_public": True,
                        "status": AppStatus.PUBLISHED.value,
                        "tool_name": "agent_app_target",
                    }
                ],
                "mcp_tool_snapshots": mcp_tool_snapshots,
            },
        )

        create_calls = []

        def _create(model, **kwargs):
            create_calls.append((model, kwargs))
            return SimpleNamespace(id=uuid4(), **kwargs)

        monkeypatch.setattr(service, "create", _create)
        updates = []
        monkeypatch.setattr(
            service,
            "update",
            lambda target, **kwargs: updates.append((target, kwargs)) or target,
        )
        prewarm_calls = []
        monkeypatch.setattr(
            service,
            "_enqueue_mcp_tool_snapshot_prewarm",
            lambda app_id, config_type: prewarm_calls.append((app_id, config_type)),
        )

        result = service.publish_draft_app_config(app_id, account, share_to_square=False)

        assert result is app
        assert any(payload.get("status") == AppStatus.PUBLISHED.value for _, payload in updates)
        app_config_call = [payload for model, payload in create_calls if model.__name__ == "AppConfig"][0]
        assert app_config_call["mcp_bindings"] == [
            {
                "name": "Weather MCP",
                "description": "weather",
                "transport": "streamable_http",
                "url": "https://mcp.example.com",
                "enabled": True,
                "headers": [],
                "tool_names": [],
                "timeout_seconds": 30,
                "args": [],
                "env": {},
            }
        ]
        assert app_config_call["agent_bindings"] == app.draft_app_config.agent_bindings
        assert app_config_call["mcp_tool_snapshots"] == mcp_tool_snapshots
        history_call = [payload for model, payload in create_calls if model.__name__ == "AppConfigVersion"][0]
        assert history_call["version"] == 3
        assert history_call["mcp_bindings"] == [
            {
                "name": "Weather MCP",
                "description": "weather",
                "transport": "streamable_http",
                "url": "https://mcp.example.com",
                "enabled": True,
                "headers": [],
                "tool_names": [],
                "timeout_seconds": 30,
                "args": [],
                "env": {},
            }
        ]
        assert history_call["agent_bindings"] == app.draft_app_config.agent_bindings
        assert history_call["mcp_tool_snapshots"] == mcp_tool_snapshots
        assert synced_app_ids == [str(app_id)]
        assert prewarm_calls == [(app.id, AppConfigType.PUBLISHED.value)]

    def test_publish_draft_app_config_should_skip_public_and_published_at_when_not_shared_and_already_published(self, monkeypatch):
        class _ScalarQuery:
            def __init__(self, value):
                self.value = value

            def filter(self, *_args):
                return self

            def scalar(self):
                return self.value

        class _Session:
            def __init__(self, scalar_query):
                self.scalar_query = scalar_query

            def query(self, _model):
                return self.scalar_query

        class _DB:
            def __init__(self, session):
                self.session = session
                self.auto_commit_count = 0

            @contextmanager
            def auto_commit(self):
                self.auto_commit_count += 1
                yield

        scalar_query = _ScalarQuery(5)
        service = _new_app_service(
            db=_DB(_Session(scalar_query)),
            redis_client=SimpleNamespace(),
            cos_service=SimpleNamespace(),
            retrieval_service=SimpleNamespace(),
            app_config_service=SimpleNamespace(),
            api_provider_manager=SimpleNamespace(),
            conversation_service=SimpleNamespace(),
            language_model_manager=SimpleNamespace(),
            language_model_service=SimpleNamespace(),
            builtin_provider_manager=SimpleNamespace(),
        )
        account = SimpleNamespace(id=uuid4())
        app_id = uuid4()
        app = SimpleNamespace(
            id=app_id,
            published_at=object(),
            draft_app_config=SimpleNamespace(
                id=uuid4(),
                app_id=app_id,
                version=0,
                config_type="draft",
                updated_at=None,
                created_at=None,
                model_config={"provider": "openai", "model": "gpt-4o-mini"},
                dialog_round=3,
                preset_prompt="prompt",
                tools=[],
                workflows=[],
                knowledge_base_ids=[],
                retrieval_config={},
                long_term_memory={"enable": False},
                opening_statement="hello",
                opening_questions=["q1"],
                speech_to_text={"enable": False},
                text_to_speech={"enable": False},
                suggested_after_answer={"enable": True},
                review_config={"enable": False},
            ),
        )
        monkeypatch.setattr(service, "get_app", lambda *_args, **_kwargs: app)
        monkeypatch.setattr(
            service,
            "get_draft_app_config",
            lambda *_args, **_kwargs: {
                "model_config": {"provider": "openai", "model": "gpt-4o-mini"},
                "dialog_round": 3,
                "preset_prompt": "prompt",
                "tools": [],
                "workflows": [],
                "knowledge_base_ids": [],
                "retrieval_config": {},
                "long_term_memory": {"enable": False},
                "opening_statement": "hello",
                "opening_questions": ["q1"],
                "speech_to_text": {"enable": False},
                "text_to_speech": {"enable": False},
                "suggested_after_answer": {"enable": True},
                "review_config": {"enable": False},
            },
        )

        create_calls = []

        def _create(model, **kwargs):
            create_calls.append((model, kwargs))
            return SimpleNamespace(id=uuid4(), **kwargs)

        monkeypatch.setattr(service, "create", _create)
        updates = []
        monkeypatch.setattr(
            service,
            "update",
            lambda target, **kwargs: updates.append((target, kwargs)) or target,
        )
        monkeypatch.setattr(service, "_enqueue_mcp_tool_snapshot_prewarm", lambda *_args, **_kwargs: None)

        result = service.publish_draft_app_config(app_id, account, share_to_square=False)

        assert result is app
        update_payload = updates[0][1]
        assert update_payload["status"] == AppStatus.PUBLISHED.value
        assert "is_public" not in update_payload
        assert "published_at" not in update_payload
        assert any(model.__name__ == "AppConfigVersion" for model, _ in create_calls)

    def test_get_publish_histories_with_page_should_use_paginator(self, monkeypatch):
        service = _build_service()
        account = SimpleNamespace(id=uuid4())
        app_id = uuid4()
        monkeypatch.setattr(service, "get_app", lambda *_args, **_kwargs: SimpleNamespace(id=app_id))
        captures = {}

        class _Paginator:
            def __init__(self, db, req):
                captures["db"] = db
                captures["req"] = req

            def paginate(self, query):
                captures["query"] = query
                return ["history-1"]

        monkeypatch.setattr("internal.service.app_service.Paginator", _Paginator)
        req = SimpleNamespace(current_page=SimpleNamespace(data=1), page_size=SimpleNamespace(data=20))

        histories, paginator = service.get_publish_histories_with_page(app_id, req, account)

        assert histories == ["history-1"]
        assert captures["req"] is req
        assert captures["db"] is service.db
        assert captures["query"] is not None
        assert isinstance(paginator, _Paginator)

    def test_get_versions_should_return_draft_and_mark_current_published(self, monkeypatch):
        service = _build_service()
        account = SimpleNamespace(id=uuid4())
        app_id = uuid4()
        display_configs = {}
        draft_version = SimpleNamespace(
            id=uuid4(),
            app_id=app_id,
            version=0,
            config_type=AppConfigType.DRAFT.value,
        )
        published_latest = SimpleNamespace(
            id=uuid4(),
            app_id=app_id,
            version=3,
            config_type=AppConfigType.PUBLISHED.value,
        )
        published_history = SimpleNamespace(
            id=uuid4(),
            app_id=app_id,
            version=2,
            config_type=AppConfigType.PUBLISHED.value,
        )
        app = SimpleNamespace(
            id=app_id,
            status=AppStatus.PUBLISHED.value,
            draft_app_config=draft_version,
        )
        service.app_config_service.get_version_display_config = lambda version, **_kwargs: display_configs.setdefault(
            version.id,
            {
                "id": str(version.id),
                "tools": [{"provider": {"label": "搜索服务"}, "tool": {"label": "天气查询"}}],
                "agent_bindings": [
                    {
                        "app_id": str(uuid4()),
                        "name": "Agent 子应用",
                        "icon": "/icons/agent.png",
                        "description": "说明",
                        "source_scope": "public",
                        "invoke_mode": "a2a",
                        "is_public": True,
                        "status": AppStatus.PUBLISHED.value,
                        "tool_name": "agent_app_demo",
                    }
                ],
            },
        )
        monkeypatch.setattr(service, "get_app", lambda *_args, **_kwargs: app)

        class _VersionsQuery:
            def filter(self, *_args, **_kwargs):
                return self

            def order_by(self, *_args, **_kwargs):
                return self

            def all(self):
                return [published_latest, published_history]

        service.db.session.query = lambda _model: _VersionsQuery()

        versions = service.get_versions(app_id, account)

        assert versions == [draft_version, published_latest, published_history]
        assert draft_version.is_current_published is False
        assert draft_version.display_config == display_configs[draft_version.id]
        assert draft_version.display_config["agent_bindings"][0]["invoke_mode"] == "a2a"
        assert published_latest.is_current_published is True
        assert published_latest.display_config == display_configs[published_latest.id]
        assert published_latest.display_config["agent_bindings"][0]["source_scope"] == "public"
        assert published_history.is_current_published is False
        assert published_history.display_config == display_configs[published_history.id]

    def test_fallback_history_to_draft_should_validate_and_update_draft_record(self, monkeypatch):
        service = _build_service()
        service.app_config_service = SimpleNamespace(
            prepare_mcp_tool_snapshots=lambda _bindings, existing_snapshots=None: existing_snapshots or []
        )
        account = SimpleNamespace(id=uuid4())
        draft_record = SimpleNamespace(id=uuid4())
        app = SimpleNamespace(id=uuid4(), draft_app_config=draft_record)
        history = SimpleNamespace(
            id=uuid4(),
            app_id=app.id,
            version=2,
            config_type="published",
            updated_at=None,
            created_at=None,
            model_config={"provider": "openai"},
            dialog_round=3,
            preset_prompt="prompt",
            tools=[],
            workflows=[],
            knowledge_base_ids=[],
            retrieval_config={},
            long_term_memory={"enable": True},
            opening_statement="hello",
            opening_questions=["q1"],
            speech_to_text={"enable": False},
            text_to_speech={"enable": False},
            suggested_after_answer={"enable": True},
            review_config={"enable": False},
            mcp_bindings=[
                {
                    "name": "Weather MCP",
                    "description": "weather",
                    "transport": "streamable_http",
                    "url": "https://mcp.example.com",
                    "enabled": True,
                    "headers": [],
                    "tool_names": [],
                    "timeout_seconds": 30,
                    "args": [],
                    "env": {},
                }
            ],
            mcp_tool_snapshots=[],
        )
        monkeypatch.setattr(service, "get_app", lambda *_args, **_kwargs: app)
        monkeypatch.setattr(service, "get", lambda *_args, **_kwargs: history)
        monkeypatch.setattr(service, "_validate_draft_app_config", lambda payload, _account, *_args: payload)
        updates = []
        monkeypatch.setattr(
            service,
            "update",
            lambda target, **kwargs: updates.append((target, kwargs)) or target,
        )
        prewarm_calls = []
        monkeypatch.setattr(
            service,
            "_enqueue_mcp_tool_snapshot_prewarm",
            lambda app_id, config_type: prewarm_calls.append((app_id, config_type)),
        )

        result = service.fallback_history_to_draft(app.id, history.id, account)

        assert result is draft_record
        assert updates[0][0] is draft_record
        assert "updated_at" in updates[0][1]
        assert updates[0][1]["preset_prompt"] == "prompt"
        assert prewarm_calls == [(app.id, AppConfigType.DRAFT.value)]

    def test_fallback_history_to_draft_should_raise_when_history_not_found(self, monkeypatch):
        service = _build_service()
        app = SimpleNamespace(id=uuid4(), draft_app_config=SimpleNamespace(id=uuid4()))
        monkeypatch.setattr(service, "get_app", lambda *_args, **_kwargs: app)
        monkeypatch.setattr(service, "get", lambda *_args, **_kwargs: None)

        with pytest.raises(NotFoundException):
            service.fallback_history_to_draft(app.id, uuid4(), SimpleNamespace(id=uuid4()))

    def test_debug_chat_should_stream_agent_events_and_persist_thoughts(self, monkeypatch):
        service = _build_service()
        debug_service = _new_app_debug_service(app_service=service)
        account = SimpleNamespace(id=uuid4())
        app_id = uuid4()
        conversation = SimpleNamespace(id=uuid4(), summary="memory")
        app = SimpleNamespace(id=app_id, debug_conversation=conversation)
        message = SimpleNamespace(id=uuid4())
        req = SimpleNamespace(
            query=SimpleNamespace(data="你好"),
            image_urls=SimpleNamespace(data=[]),
            conversation_id=SimpleNamespace(data=""),
            reasoning_effort=SimpleNamespace(data=""),
        )
        draft_config = {
            "model_config": {"provider": "openai", "model": "gpt-4o-mini"},
            "dialog_round": 3,
            "tools": [],
            "knowledge_base_ids": [],
            "workflows": [],
            "retrieval_config": {},
            "preset_prompt": "prompt",
            "long_term_memory": {"enable": True},
            "review_config": {"enable": False},
        }

        class _Event:
            def __init__(self, value):
                self.value = value

            def __eq__(self, other):
                return self.value == getattr(other, "value", other)

        class _Thought:
            def __init__(self):
                self.id = uuid4()
                self.task_id = uuid4()
                self.event = _Event("agent_message")
                self.thought = "思考"
                self.observation = ""
                self.tool = ""
                self.tool_input = ""
                self.answer = "最终答案"
                self.total_token_count = 10
                self.total_price = 0.0
                self.latency = 0.1
                self.message = [{"role": "assistant", "content": "最终答案"}]
                self.message_token_count = 5
                self.message_unit_price = 0.0
                self.message_price_unit = 0.0
                self.answer_token_count = 5
                self.answer_unit_price = 0.0
                self.answer_price_unit = 0.0
                self.confirmation_id = ""
                self.confirmation_status = ""
                self.execution_summary = ""

            def model_dump(self, include=None):
                payload = {
                    "event": self.event.value,
                    "thought": self.thought,
                    "observation": self.observation,
                    "tool": self.tool,
                    "tool_input": self.tool_input,
                    "answer": self.answer,
                    "total_token_count": self.total_token_count,
                    "total_price": self.total_price,
                    "latency": self.latency,
                    "confirmation_id": self.confirmation_id,
                    "confirmation_status": self.confirmation_status,
                    "execution_summary": self.execution_summary,
                    # AgentThought 新增字段（确认卡风险等级 / 是否可授权）
                    "risk_level": "",
                    "grantable": False,
                }
                if include is None:
                    return payload
                return {key: payload[key] for key in include}

            def model_copy(self, update):
                copied = _Thought()
                copied.__dict__.update(self.__dict__)
                copied.__dict__.update(update)
                return copied

        class _Agent:
            def __init__(self, **_kwargs):
                pass

            @staticmethod
            def stream(_payload):
                return [_Thought()]

        llm = SimpleNamespace(
            features=["tool_call"],
            convert_to_human_message=lambda query, image_urls: {"query": query, "image_urls": image_urls},
        )
        monkeypatch.setattr(service, "get_app", lambda *_args, **_kwargs: app)
        monkeypatch.setattr(service, "get_draft_app_config", lambda *_args, **_kwargs: draft_config)
        monkeypatch.setattr(debug_service, "create", lambda *_args, **_kwargs: message)
        debug_service.language_model_service = SimpleNamespace(load_language_model=lambda _config: llm)
        debug_service.app_runtime_service.app_config_service = SimpleNamespace(
            get_langchain_tools_by_tools_config=lambda _tools, *_args, **_kwargs: [],
            get_langchain_tools_by_workflow_ids=lambda _workflow_ids, **_kwargs: [],
        )
        # 上下文构建 2026-10 起为 ContextOrchestrator（原 TokenBufferMemory 已移除）
        monkeypatch.setattr(
            "internal.core.context.ContextOrchestrator",
            lambda **_kwargs: SimpleNamespace(build_history=lambda **_args: []),
        )
        monkeypatch.setattr("internal.service.app_runtime_service.FunctionCallAgent", _Agent)
        save_calls = []
        debug_service.conversation_service = SimpleNamespace(
            save_agent_thoughts=lambda **kwargs: save_calls.append(kwargs),
        )

        events = list(debug_service.debug_chat(app_id, req, account))

        assert len(events) == 1
        assert events[0].startswith("event: agent_message")
        assert save_calls[0]["app_id"] == app_id
        assert save_calls[0]["message_id"] == message.id
        assert len(save_calls[0]["agent_thoughts"]) == 1

    def test_debug_chat_should_inject_recalled_user_memory(self, monkeypatch):
        """应用调试对话必须把用户长期记忆注入 Agent（与应用工具/上下文并列）。"""
        service = _build_service()
        debug_service = _new_app_debug_service(app_service=service)
        account = SimpleNamespace(id=uuid4())
        app_id = uuid4()
        conversation = SimpleNamespace(id=uuid4(), summary="会话摘要")
        app = SimpleNamespace(id=app_id, debug_conversation=conversation)
        req = SimpleNamespace(
            query=SimpleNamespace(data="帮我写周报"),
            image_urls=SimpleNamespace(data=[]),
            conversation_id=SimpleNamespace(data=""),
            reasoning_effort=SimpleNamespace(data=""),
        )
        draft_config = {
            "model_config": {"provider": "openai", "model": "gpt-4o-mini"},
            "dialog_round": 3,
            "tools": [],
            "knowledge_base_ids": [],
            "workflows": [],
            "retrieval_config": {},
            "preset_prompt": "prompt",
            "long_term_memory": {"enable": True},
            "review_config": {"enable": False},
        }
        captured: dict = {}

        monkeypatch.setattr(service, "get_app", lambda *_args, **_kwargs: app)
        monkeypatch.setattr(service, "get_draft_app_config", lambda *_args, **_kwargs: draft_config)
        monkeypatch.setattr(debug_service, "create", lambda *_args, **_kwargs: SimpleNamespace(id=uuid4()))
        debug_service.language_model_service = SimpleNamespace(
            load_language_model=lambda _config: SimpleNamespace(features=["tool_call"])
        )
        monkeypatch.setattr(
            "internal.core.context.ContextOrchestrator",
            lambda **_kwargs: SimpleNamespace(build_history=lambda **_args: []),
        )
        monkeypatch.setattr(
            "internal.service.app_debug_service.recall_user_memory_for_chat",
            lambda **_kwargs: MemoryRecallOutcome(text="用户偏好简洁回答"),
        )
        # long_term_memory 段来自 ContextSegmentService.latest_summary（原 conversation.summary）
        from internal.service.context_segment_service import ContextSegmentService

        monkeypatch.setattr(
            ContextSegmentService,
            "latest_summary",
            lambda self, _cid: "会话摘要",
        )

        def _capture_stream(**kwargs):
            captured.update(kwargs)
            return iter([])

        monkeypatch.setattr(debug_service.app_runtime_service, "stream_agent_events", _capture_stream)
        debug_service.conversation_service = SimpleNamespace(save_agent_thoughts=lambda **kwargs: None)

        list(debug_service.debug_chat(app_id, req, account))

        assert captured["user_memory"] == "用户偏好简洁回答"
        assert captured["long_term_memory"] == "会话摘要"

    def test_debug_chat_should_attach_dataset_workflow_tools_and_merge_agent_messages(self, monkeypatch):
        service = _build_service()
        debug_service = _new_app_debug_service(app_service=service)
        account = SimpleNamespace(id=uuid4())
        app_id = uuid4()
        conversation = SimpleNamespace(id=uuid4(), summary="memory")
        app = SimpleNamespace(id=app_id, debug_conversation=conversation)
        message = SimpleNamespace(id=uuid4())
        dataset_id = str(uuid4())
        workflow_id = str(uuid4())
        req = SimpleNamespace(
            query=SimpleNamespace(data="你好"),
            image_urls=SimpleNamespace(data=[]),
            conversation_id=SimpleNamespace(data=""),
            reasoning_effort=SimpleNamespace(data=""),
        )
        draft_config = {
            "model_config": {"provider": "openai", "model": "gpt-4o-mini"},
            "dialog_round": 3,
            "tools": [],
            "knowledge_base_ids": [dataset_id],
            "workflows": [{"id": workflow_id}],
            "retrieval_config": {"retrieval_strategy": "semantic", "k": 2, "score": 0.3},
            "preset_prompt": "prompt",
            "long_term_memory": {"enable": True},
            "review_config": {"enable": False},
        }

        llm = SimpleNamespace(
            features=["tool_call"],
            convert_to_human_message=lambda query, image_urls: {"query": query, "image_urls": image_urls},
        )
        monkeypatch.setattr(service, "get_app", lambda *_args, **_kwargs: app)
        monkeypatch.setattr(service, "get_draft_app_config", lambda *_args, **_kwargs: draft_config)
        monkeypatch.setattr(debug_service, "create", lambda *_args, **_kwargs: message)
        debug_service.language_model_service = SimpleNamespace(load_language_model=lambda _config: llm)

        retrieval_capture = {}
        debug_service.app_runtime_service.retrieval_service = SimpleNamespace(
            create_knowledge_retrieval_tool=lambda **kwargs: retrieval_capture.update(kwargs) or "dataset-tool"
        )
        workflow_capture = {}
        debug_service.app_runtime_service.app_config_service = SimpleNamespace(
            get_langchain_tools_by_tools_config=lambda _tools, *_args, **_kwargs: ["builtin-tool"],
            get_langchain_tools_by_workflow_ids=lambda workflow_ids, **_kwargs: workflow_capture.update({"ids": workflow_ids})
            or ["workflow-tool"],
        )
        monkeypatch.setattr(
            "internal.core.context.ContextOrchestrator",
            lambda **_kwargs: SimpleNamespace(build_history=lambda **_args: ["history"]),
        )
        monkeypatch.setattr(
            "internal.service.app_runtime_service.AgentConfig",
            lambda **kwargs: SimpleNamespace(**kwargs),
        )

        shared_event_id = uuid4()
        shared_task_id = uuid4()
        stream_events = [
            AgentThought(id=uuid4(), task_id=shared_task_id, event=QueueEvent.PING),
            AgentThought(
                id=shared_event_id,
                task_id=shared_task_id,
                event=QueueEvent.AGENT_MESSAGE,
                thought="A",
                answer="A",
                latency=0.1,
            ),
            AgentThought(
                id=shared_event_id,
                task_id=shared_task_id,
                event=QueueEvent.AGENT_MESSAGE,
                thought="B",
                answer="B",
                latency=0.2,
            ),
            AgentThought(
                id=uuid4(),
                task_id=shared_task_id,
                event=QueueEvent.AGENT_ACTION,
                tool="tool-x",
                tool_input={"q": "weather"},
                observation="ok",
                latency=0.3,
            ),
        ]
        agent_capture = {}

        class _Agent:
            def __init__(self, llm, agent_config):
                agent_capture["tools"] = agent_config.tools

            @staticmethod
            def stream(_payload):
                return iter(stream_events)

        monkeypatch.setattr("internal.service.app_runtime_service.FunctionCallAgent", _Agent)
        save_calls = []
        debug_service.conversation_service = SimpleNamespace(
            save_agent_thoughts=lambda **kwargs: save_calls.append(kwargs),
        )

        with TestApp(__name__).app_context():
            events = list(debug_service.debug_chat(app_id, req, account))

        assert len(events) == 4
        assert events[0].startswith("event: ping")
        assert retrieval_capture["knowledge_base_ids"] == [UUID(dataset_id)]
        assert retrieval_capture["retrieval_strategy"] == "semantic"
        assert workflow_capture["ids"] == [{"id": workflow_id}]
        # 三类来源各装配 1 个即可；记忆工具（MemoryAddTool 等）会按账号自动附加，
        # 精确计数会随记忆能力迭代失效（2026-11-30 实测已从 3 涨到 7）
        tool_names = [str(getattr(t, "name", t)) for t in agent_capture["tools"]]
        for expected in ("builtin-tool", "dataset-tool", "workflow-tool"):
            assert expected in tool_names, f"缺少 {expected}，实际：{tool_names}"
        assert len(save_calls[0]["agent_thoughts"]) == 2
        merged = [item for item in save_calls[0]["agent_thoughts"] if item.event == QueueEvent.AGENT_MESSAGE][0]
        assert merged.thought == "AB"
        assert merged.answer == "AB"

    def test_debug_chat_should_emit_aggregate_metrics(self, monkeypatch):
        service = _build_service()
        debug_service = _new_app_debug_service(app_service=service)
        account = SimpleNamespace(id=uuid4())
        app_id = uuid4()
        conversation = SimpleNamespace(id=uuid4(), summary="memory")
        app = SimpleNamespace(id=app_id, debug_conversation=conversation)
        message = SimpleNamespace(id=uuid4())
        req = SimpleNamespace(
            query=SimpleNamespace(data="你好"),
            image_urls=SimpleNamespace(data=[]),
            conversation_id=SimpleNamespace(data=""),
            reasoning_effort=SimpleNamespace(data=""),
        )
        draft_config = {
            "model_config": {"provider": "openai", "model": "gpt-4o-mini"},
            "dialog_round": 3,
            "tools": [],
            "knowledge_base_ids": [],
            "workflows": [],
            "retrieval_config": {},
            "preset_prompt": "prompt",
            "long_term_memory": {"enable": True},
            "review_config": {"enable": False},
        }

        llm = SimpleNamespace(
            features=["tool_call"],
            convert_to_human_message=lambda query, image_urls: {"query": query, "image_urls": image_urls},
        )
        monkeypatch.setattr(service, "get_app", lambda *_args, **_kwargs: app)
        monkeypatch.setattr(service, "get_draft_app_config", lambda *_args, **_kwargs: draft_config)
        monkeypatch.setattr(debug_service, "create", lambda *_args, **_kwargs: message)
        debug_service.language_model_service = SimpleNamespace(load_language_model=lambda _config: llm)
        debug_service.app_runtime_service.app_config_service = SimpleNamespace(
            get_langchain_tools_by_tools_config=lambda _tools, *_args, **_kwargs: [],
            get_langchain_tools_by_workflow_ids=lambda _workflow_ids, **_kwargs: [],
        )
        monkeypatch.setattr(
            "internal.core.context.ContextOrchestrator",
            lambda **_kwargs: SimpleNamespace(build_history=lambda **_args: []),
        )

        task_id = uuid4()
        message_event_id = uuid4()
        stream_events = [
            AgentThought(
                id=uuid4(),
                task_id=task_id,
                event=QueueEvent.DEEP_COMPLETE,
                total_token_count=120,
                total_price=0.12,
                latency=20,
            ),
            AgentThought(
                id=message_event_id,
                task_id=task_id,
                event=QueueEvent.AGENT_MESSAGE,
                thought="最终答案",
                answer="最终答案",
                message=[{"role": "assistant", "content": "最终答案"}],
                total_token_count=30,
                total_price=0.03,
                latency=5,
            ),
        ]

        class _Agent:
            def __init__(self, **_kwargs):
                pass

            @staticmethod
            def stream(_payload):
                return iter(stream_events)

        monkeypatch.setattr("internal.service.app_runtime_service.FunctionCallAgent", _Agent)
        debug_service.conversation_service = SimpleNamespace(save_agent_thoughts=lambda **_kwargs: None)

        events = list(debug_service.debug_chat(app_id, req, account))

        first_payload = json.loads(events[0].split("data:", 1)[1])
        second_payload = json.loads(events[1].split("data:", 1)[1])

        assert first_payload["aggregate_total_token_count"] == 120
        assert first_payload["aggregate_latency"] == 20
        assert second_payload["aggregate_total_token_count"] == 150
        assert second_payload["aggregate_latency"] == 25

    def test_debug_chat_should_use_runtime_model_resolution_when_available(
        self, monkeypatch
    ):
        service = _build_service()
        debug_service = _new_app_debug_service(app_service=service)
        account = SimpleNamespace(id=uuid4())
        app_id = uuid4()
        conversation = SimpleNamespace(id=uuid4(), summary="memory")
        app = SimpleNamespace(id=app_id, debug_conversation=conversation)
        message = SimpleNamespace(id=uuid4())
        req = SimpleNamespace(
            query=SimpleNamespace(data="请分析图片"),
            image_urls=SimpleNamespace(data=["https://a.com/1.png"]),
            conversation_id=SimpleNamespace(data=""),
            reasoning_effort=SimpleNamespace(data="max"),
        )
        draft_config = {
            "model_config": {"provider": "openai", "model": "gpt-4o-mini"},
            "dialog_round": 2,
            "tools": [],
            "knowledge_base_ids": [],
            "workflows": [],
            "retrieval_config": {},
            "preset_prompt": "prompt",
            "long_term_memory": {"enable": True},
            "review_config": {"enable": False},
        }
        llm = SimpleNamespace()
        capabilities = {"image_input": {"enabled": True, "via_fallback": False}}
        resolution_capture = {}
        stream_capture = {}
        save_calls = []

        monkeypatch.setattr(service, "get_app", lambda *_args, **_kwargs: app)
        monkeypatch.setattr(service, "get_draft_app_config", lambda *_args, **_kwargs: draft_config)
        monkeypatch.setattr(debug_service, "create", lambda *_args, **_kwargs: message)
        debug_service.language_model_service = SimpleNamespace(
            resolve_runtime_language_model=lambda model_config, image_urls, entrypoint: resolution_capture.update(
                {
                    "model_config": model_config,
                    "image_urls": image_urls,
                    "entrypoint": entrypoint,
                }
            )
            or SimpleNamespace(llm=llm, capabilities=capabilities)
        )
        monkeypatch.setattr(
            "internal.core.context.ContextOrchestrator",
            lambda **_kwargs: SimpleNamespace(
                build_history=lambda **_args: ["history"]
            ),
        )
        monkeypatch.setattr(
            debug_service.app_runtime_service,
            "stream_agent_events",
            lambda **kwargs: stream_capture.update(kwargs)
            or iter(["event: agent_end\ndata:{}\n\n"]),
        )
        debug_service.conversation_service = SimpleNamespace(
            save_agent_thoughts=lambda **kwargs: save_calls.append(kwargs),
        )

        with TestApp(__name__).app_context():
            events = list(debug_service.debug_chat(app_id, req, account))

        assert events == ["event: agent_end\ndata:{}\n\n"]
        assert resolution_capture == {
            "model_config": {"provider": "openai", "model": "gpt-4o-mini"},
            "image_urls": req.image_urls.data,
            "entrypoint": "debugger",
        }
        assert draft_config["capabilities"] == capabilities
        assert stream_capture["llm"] is llm
        assert stream_capture["reasoning_effort"] == "max"
        assert save_calls[0]["app_config"]["capabilities"] == capabilities

    def test_stop_debug_chat_should_validate_app_then_set_stop_flag(self, monkeypatch):
        service = _build_service()
        debug_service = _new_app_debug_service(app_service=service)
        account = SimpleNamespace(id=uuid4())
        app_id = uuid4()
        task_id = uuid4()
        monkeypatch.setattr(service, "get_app", lambda *_args, **_kwargs: SimpleNamespace(id=app_id))
        captures = {}
        monkeypatch.setattr(
            "internal.service.app_debug_service.AgentQueueManager.set_stop_flag",
            lambda _task_id, invoke_from, account_id: captures.update(
                {"task_id": _task_id, "invoke_from": invoke_from, "account_id": account_id}
            ),
        )

        debug_service.stop_debug_chat(app_id, task_id, account)

        assert captures["task_id"] == task_id
        assert captures["account_id"] == account.id

    def test_prompt_compare_chat_should_stream_events_with_overridden_prompt_only(self, monkeypatch):
        service = _build_service()
        debug_service = _new_app_debug_service(app_service=service)
        account = SimpleNamespace(id=uuid4())
        app_id = uuid4()
        app = SimpleNamespace(id=app_id, debug_conversation_id=uuid4())
        req = SimpleNamespace(
            lane_id=SimpleNamespace(data="lane-1"),
            query=SimpleNamespace(data="你好"),
            preset_prompt=SimpleNamespace(data="候选提示词"),
            model_config=SimpleNamespace(
                data={"provider": "openai", "model": "gpt-4o-mini", "parameters": {}}
            ),
            history=SimpleNamespace(data=[{"query": "历史问题", "answer": "历史答案"}]),
        )
        draft_config = {
            "model_config": {"provider": "openai", "model": "gpt-4o-mini", "parameters": {}},
            "dialog_round": 3,
            "tools": [],
            "knowledge_base_ids": [],
            "workflows": [],
            "retrieval_config": {},
            "preset_prompt": "默认提示词",
            "long_term_memory": {"enable": True},
            "review_config": {"enable": False},
        }
        llm = SimpleNamespace()
        stream_capture = {}
        save_guard = []

        monkeypatch.setattr(service, "get_app", lambda *_args, **_kwargs: app)
        monkeypatch.setattr(service, "get_draft_app_config", lambda *_args, **_kwargs: draft_config.copy())
        monkeypatch.setattr(
            service,
            "_validate_draft_app_config",
            lambda payload, _account: payload,
        )
        monkeypatch.setattr(
            debug_service,
            "_build_compare_history_prompt_messages",
            lambda **_kwargs: ["history"],
        )
        monkeypatch.setattr(
            debug_service,
            "_get_debug_long_term_memory_snapshot",
            lambda *_args, **_kwargs: "memory",
        )
        monkeypatch.setattr(
            debug_service.app_runtime_service,
            "stream_agent_events",
            lambda **kwargs: stream_capture.update(kwargs) or iter(["event: agent_message\ndata:{}\n\n"]),
        )
        debug_service.language_model_service = SimpleNamespace(load_language_model=lambda _config: llm)
        debug_service.conversation_service = SimpleNamespace(
            save_agent_thoughts=lambda **_kwargs: save_guard.append("called"),
        )

        events = list(debug_service.prompt_compare_chat(app_id, req, account))

        assert events == ["event: agent_message\ndata:{}\n\n"]
        assert stream_capture["query"] == "你好"
        assert stream_capture["history"] == ["history"]
        assert stream_capture["long_term_memory"] == "memory"
        assert stream_capture["conversation_id"] == "lane-1"
        assert stream_capture["draft_app_config"]["preset_prompt"] == "候选提示词"
        assert stream_capture["draft_app_config"]["model_config"]["model"] == "gpt-4o-mini"
        assert stream_capture["llm"] is llm
        assert save_guard == []

    def test_stop_prompt_compare_chat_should_validate_app_then_set_stop_flag(self, monkeypatch):
        service = _build_service()
        debug_service = _new_app_debug_service(app_service=service)
        account = SimpleNamespace(id=uuid4())
        app_id = uuid4()
        task_id = uuid4()
        monkeypatch.setattr(service, "get_app", lambda *_args, **_kwargs: SimpleNamespace(id=app_id))
        captures = {}
        monkeypatch.setattr(
            "internal.service.app_debug_service.AgentQueueManager.set_stop_flag",
            lambda _task_id, invoke_from, account_id: captures.update(
                {"task_id": _task_id, "invoke_from": invoke_from, "account_id": account_id}
            ),
        )

        debug_service.stop_prompt_compare_chat(app_id, task_id, account)

        assert captures["task_id"] == task_id
        assert captures["account_id"] == account.id

    def test_get_debug_conversation_messages_with_page_should_paginate_and_fetch_full_messages(self, monkeypatch):
        service = _build_service()
        debug_service = _new_app_debug_service(app_service=service)
        account = SimpleNamespace(id=uuid4())
        app = SimpleNamespace(id=uuid4(), debug_conversation=SimpleNamespace(id=uuid4()))
        message = SimpleNamespace(id=uuid4())
        monkeypatch.setattr(service, "get_app", lambda *_args, **_kwargs: app)

        class _Query:
            def __init__(self, all_result=None):
                self.filter_calls = []
                self.order_by_calls = []
                self._all_result = all_result if all_result is not None else []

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
        msg_query = _Query(all_result=[message])

        class _Session:
            def query(self, model):
                return id_query if getattr(model, "key", "") == "id" else msg_query

        service.db.session = _Session()
        captures = {}

        class _Paginator:
            def __init__(self, db, req):
                captures["db"] = db
                captures["req"] = req

            def paginate(self, query):
                captures["query"] = query
                return [message.id]

        monkeypatch.setattr("internal.service.app_debug_service.Paginator", _Paginator)
        req = SimpleNamespace(
            created_at=SimpleNamespace(data=1704067200),
            conversation_id=SimpleNamespace(data=""),
        )

        messages, paginator = debug_service.get_debug_conversation_messages_with_page(app.id, req, account)

        assert messages == [message]
        assert captures["req"] is req
        assert captures["db"] is service.db
        assert captures["query"] is id_query
        assert isinstance(paginator, _Paginator)
        # 4 个固定过滤项 + created_at 过滤项
        assert len(id_query.filter_calls[0]) == 5
        assert tuple(str(arg) for arg in id_query.order_by_calls[0]) == (
            "message.created_at DESC",
            "message.id DESC",
        )
        assert tuple(str(arg) for arg in msg_query.order_by_calls[0]) == (
            "message.created_at DESC",
            "message.id DESC",
        )

    def test_get_debug_conversation_messages_with_page_should_normalize_row_like_paginated_ids(
        self, monkeypatch
    ):
        service = _build_service()
        debug_service = _new_app_debug_service(app_service=service)
        account = SimpleNamespace(id=uuid4())
        app = SimpleNamespace(id=uuid4(), debug_conversation=SimpleNamespace(id=uuid4()))
        message = SimpleNamespace(id=uuid4())
        monkeypatch.setattr(service, "get_app", lambda *_args, **_kwargs: app)

        class _RowLike:
            def __init__(self, value):
                self._mapping = {"id": value}

        class _Query:
            def __init__(self, all_result=None):
                self.filter_calls = []
                self._all_result = all_result if all_result is not None else []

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
        msg_query = _Query(all_result=[message])

        class _Session:
            def query(self, model):
                return id_query if getattr(model, "key", "") == "id" else msg_query

        service.db.session = _Session()
        captures = {}

        class _Paginator:
            def __init__(self, db, req):
                captures["db"] = db
                captures["req"] = req

            def paginate(self, query):
                captures["query"] = query
                return [_RowLike(message.id)]

        monkeypatch.setattr("internal.service.app_debug_service.Paginator", _Paginator)
        req = SimpleNamespace(
            created_at=SimpleNamespace(data=None),
            conversation_id=SimpleNamespace(data=""),
        )

        messages, paginator = debug_service.get_debug_conversation_messages_with_page(app.id, req, account)

        assert messages == [message]
        assert captures["req"] is req
        assert captures["db"] is service.db
        assert captures["query"] is id_query
        assert isinstance(paginator, _Paginator)
        assert msg_query.filter_calls[0][0].right.value == [message.id]

    def test_get_debug_conversation_messages_with_page_should_skip_created_at_filter_when_absent(self, monkeypatch):
        service = _build_service()
        debug_service = _new_app_debug_service(app_service=service)
        account = SimpleNamespace(id=uuid4())
        app = SimpleNamespace(id=uuid4(), debug_conversation=SimpleNamespace(id=uuid4()))
        message = SimpleNamespace(id=uuid4())
        monkeypatch.setattr(service, "get_app", lambda *_args, **_kwargs: app)

        class _Query:
            def __init__(self, all_result=None):
                self.filter_calls = []
                self._all_result = all_result if all_result is not None else []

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
        msg_query = _Query(all_result=[message])

        class _Session:
            def query(self, model):
                return id_query if getattr(model, "key", "") == "id" else msg_query

        class _Paginator:
            def __init__(self, db, req):
                pass

            def paginate(self, query):
                assert query is id_query
                return [message.id]

        service.db.session = _Session()
        monkeypatch.setattr("internal.service.app_debug_service.Paginator", _Paginator)
        req = SimpleNamespace(
            created_at=SimpleNamespace(data=None),
            conversation_id=SimpleNamespace(data=""),
        )

        messages, _paginator = debug_service.get_debug_conversation_messages_with_page(app.id, req, account)

        assert messages == [message]
        assert len(id_query.filter_calls[0]) == 4

    def test_get_published_config_should_return_web_app_config_view(self, monkeypatch):
        service = _build_service()
        app = SimpleNamespace(
            token_with_default="token-1",
            status=AppStatus.PUBLISHED.value,
            is_public=False,
            category="general",
        )
        monkeypatch.setattr(service, "get_app", lambda *_args, **_kwargs: app)

        result = service.get_published_config(uuid4(), SimpleNamespace(id=uuid4()))

        assert result == {
            "web_app": {"token": "token-1", "status": AppStatus.PUBLISHED.value},
            "is_public": False,
            "category": "general",
        }

    def test_get_published_config_should_fallback_to_default_category_when_app_has_no_category(
        self, monkeypatch
    ):
        service = _build_service()
        app = SimpleNamespace(
            token_with_default="token-1",
            status=AppStatus.PUBLISHED.value,
            is_public=True,
        )
        monkeypatch.setattr(service, "get_app", lambda *_args, **_kwargs: app)

        result = service.get_published_config(uuid4(), SimpleNamespace(id=uuid4()))

        assert result == {
            "web_app": {"token": "token-1", "status": AppStatus.PUBLISHED.value},
            "is_public": True,
            "category": "general",
        }

    # ---------------- 应用导出 / 导入（format=yujianwo-app） ----------------

    def test_export_app_should_build_yujianwo_app_payload(self, monkeypatch):
        draft_config = SimpleNamespace(
            model_config={"provider": "openai", "model": "gpt-4o-mini"},
            dialog_round=4,
            preset_prompt="prompt",
            tools=[],
            mcp_bindings=[],
            mcp_tool_snapshots=[],
            skills=[],
            agent_bindings=[],
            workflows=[],
            knowledge_base_ids=[],
            embedding_model_id=None,
            retrieval_config={},
            long_term_memory={"enable": True},
            opening_statement="hello",
            opening_questions=["q1"],
            speech_to_text={"enable": True},
            text_to_speech={"enable": True, "voice": "alex"},
            suggested_after_answer={"enable": True},
            review_config={"enable": False},
            workflow_id=None,
        )

        class _ExportQuery:
            def filter(self, *_args, **_kwargs):
                return self

            def one_or_none(self):
                return draft_config

        class _ExportSession:
            def query(self, _model):
                return _ExportQuery()

        service = _build_service()
        service.db.session = _ExportSession()
        app = SimpleNamespace(
            id=uuid4(),
            account_id=uuid4(),
            name="测试应用",
            icon="https://icon",
            description="desc",
            app_type="chatbot",
            tags=["t1"],
            agent_metadata={"a": 1},
        )
        monkeypatch.setattr(service, "get_app", lambda *_args, **_kwargs: app)

        payload = service.export_app(uuid4(), SimpleNamespace(id=app.account_id))

        assert payload["format"] == "yujianwo-app"
        assert payload["version"] == "1.0"
        assert payload["app"]["name"] == "测试应用"
        assert payload["app"]["tags"] == ["t1"]
        assert payload["config"]["preset_prompt"] == "prompt"
        assert payload["config"]["opening_statement"] == "hello"

    def test_import_app_should_create_app_and_tolerate_missing_references(self, monkeypatch):
        account = SimpleNamespace(id=uuid4())

        class _ImportSession:
            def __init__(self):
                self.added = []

            def query(self, model):
                if model is Account:
                    return _ValidationQuery(one_or_none_result=account)
                # App 同名冲突检查：无同名应用
                return _ValidationQuery(one_or_none_result=None)

            def add(self, obj):
                self.added.append(obj)

            def flush(self):
                for obj in self.added:
                    if getattr(obj, "id", None) is None:
                        obj.id = uuid4()

        service = _build_service()
        service.db.session = _ImportSession()
        monkeypatch.setattr(
            service,
            "icon_generator_service",
            SimpleNamespace(generate_icon=lambda name, description: "https://icon"),
        )

        payload = {
            "format": "yujianwo-app",
            "version": "1.0",
            "app": {
                "name": "导入应用",
                "icon": "",
                "description": "desc",
                "app_type": "chatbot",
                "tags": ["t1"],
                "agent_metadata": {},
            },
            "config": {
                "preset_prompt": "prompt",
                # 引用容错：目标环境缺少的 tools / knowledge_base_ids 原样写入草稿
                "tools": [{"type": "builtin_tool", "provider_id": "missing"}],
                "knowledge_base_ids": ["missing-kb-id"],
            },
        }

        new_app = service.import_app(payload, account.id, overwrite_name=False)

        assert new_app.name == "导入应用"
        assert new_app.status == AppStatus.DRAFT.value
        assert len(service.db.session.added) == 2
        draft_config = service.db.session.added[1]
        assert draft_config.preset_prompt == "prompt"
        assert draft_config.tools == [{"type": "builtin_tool", "provider_id": "missing"}]
        assert draft_config.knowledge_base_ids == ["missing-kb-id"]
        assert new_app.draft_app_config_id == draft_config.id

    def test_import_app_should_append_suffix_when_name_conflict(self, monkeypatch):
        account = SimpleNamespace(id=uuid4())

        class _ConflictSession:
            def __init__(self):
                self.added = []

            def query(self, model):
                if model is Account:
                    return _ValidationQuery(one_or_none_result=account)
                # 存在同名应用，触发名称后缀
                return _ValidationQuery(one_or_none_result=SimpleNamespace(id=uuid4()))

            def add(self, obj):
                self.added.append(obj)

            def flush(self):
                for obj in self.added:
                    if getattr(obj, "id", None) is None:
                        obj.id = uuid4()

        service = _build_service()
        service.db.session = _ConflictSession()
        monkeypatch.setattr(
            service,
            "icon_generator_service",
            SimpleNamespace(generate_icon=lambda name, description: "https://icon"),
        )

        payload = {
            "format": "yujianwo-app",
            "version": "1.0",
            "app": {"name": "已有应用", "icon": "", "description": "desc", "app_type": "chatbot"},
            "config": {},
        }

        new_app = service.import_app(payload, account.id, overwrite_name=False)

        assert new_app.name.startswith("已有应用_imported_")

    def test_import_app_should_reject_unknown_format_and_version(self):
        service = _build_service()

        with pytest.raises(ValidateErrorException):
            service.import_app({"format": "unknown", "version": "1.0", "app": {"name": "x"}}, uuid4())
        # 旧版 openagent-app 格式已下线，不再接受
        with pytest.raises(ValidateErrorException):
            service.import_app({"format": "openagent-app", "version": "1.0", "app": {"name": "x"}}, uuid4())
        with pytest.raises(ValidateErrorException):
            service.import_app({"format": "yujianwo-app", "version": "2.0", "app": {"name": "x"}}, uuid4())


class _ValidationQuery:
    def __init__(self, *, one_or_none_result=None, all_result=None):
        self._one_or_none_result = one_or_none_result
        self._all_result = all_result if all_result is not None else []

    def filter(self, *_args, **_kwargs):
        return self

    def one_or_none(self):
        return self._one_or_none_result

    def all(self):
        return self._all_result


class _ValidationSession:
    def __init__(self, *, api_tool_results=None, workflow_records=None, knowledge_base_records=None):
        self._api_tool_results = list(api_tool_results or [])
        self._workflow_records = list(workflow_records or [])
        self._knowledge_base_records = list(knowledge_base_records or [])

    def query(self, model):
        if model is ApiTool:
            result = self._api_tool_results.pop(0) if self._api_tool_results else None
            return _ValidationQuery(one_or_none_result=result)
        if model is Workflow:
            return _ValidationQuery(all_result=self._workflow_records)
        if model is KnowledgeBase:
            return _ValidationQuery(all_result=self._knowledge_base_records)
        raise AssertionError(f"unexpected query model: {model}")


def _build_validation_service(session=None, builtin_lookup=None):
    service = _build_service()
    service.db = SimpleNamespace(session=session or _ValidationSession())
    service.builtin_provider_manager = SimpleNamespace(
        get_tool=builtin_lookup
        or (lambda provider_id, tool_id: object() if (provider_id, tool_id) == ("builtin-provider", "builtin-tool") else None)
    )
    model_entity = SimpleNamespace(
        parameters=[
            # 构造一个覆盖 required/options/min/max/type 分支的参数集合，验证参数清洗逻辑。
            SimpleNamespace(
                name="req_int",
                required=True,
                default=3,
                type=ModelParameterType.INT,
                options=[],
                min=1,
                max=5,
            ),
            SimpleNamespace(
                name="mode",
                required=False,
                default="auto",
                type=ModelParameterType.STRING,
                options=["auto", "manual"],
                min=None,
                max=None,
            ),
            SimpleNamespace(
                name="temp",
                required=False,
                default=0.7,
                type=ModelParameterType.FLOAT,
                options=[],
                min=0.1,
                max=1.0,
            ),
            SimpleNamespace(
                name="flag",
                required=False,
                default=False,
                type=ModelParameterType.BOOLEAN,
                options=[],
                min=None,
                max=None,
            ),
        ]
    )
    provider = SimpleNamespace(
        get_model_entity=lambda model_name: model_entity if model_name == "model-a" else None
    )

    def _raise_not_found(*_args, **_kwargs):
        raise NotFoundException()

    service.language_model_manager = SimpleNamespace(
        get_or_load_provider=lambda provider_name: provider if provider_name == "provider-a" else _raise_not_found(),
        get_or_load_model_entity=lambda provider_name, model_name: model_entity
        if provider_name == "provider-a" and model_name == "model-a"
        else _raise_not_found(),
    )
    return service


class TestAppServiceDraftConfigValidation:
    @pytest.mark.parametrize(
        "payload",
        [
            None,
            [],
            {"unexpected": "x"},
        ],
    )
    def test_validate_should_raise_when_payload_shape_invalid(self, payload):
        service = _build_validation_service()

        with pytest.raises(ValidateErrorException):
            service._validate_draft_app_config(payload, SimpleNamespace(id=uuid4()))

    @pytest.mark.parametrize(
        "model_config",
        [
            "not-a-dict",
            {"provider": "provider-a"},
            {"provider": "", "model": "model-a", "parameters": {}},
            {"provider": "provider-a", "model": "", "parameters": {}},
            {"provider": "missing-provider", "model": "model-a", "parameters": {}},
            {"provider": "provider-a", "model": "missing-model", "parameters": {}},
        ],
    )
    def test_validate_should_raise_when_model_config_invalid(self, model_config):
        service = _build_validation_service()

        with pytest.raises(ValidateErrorException):
            service._validate_draft_app_config({"model_config": model_config}, SimpleNamespace(id=uuid4()))

    def test_validate_should_sanitize_model_parameters_with_defaults(self):
        service = _build_validation_service()
        payload = {
            "model_config": {
                "provider": "provider-a",
                "model": "model-a",
                "parameters": {
                    "req_int": None,
                    "mode": "invalid-option",
                    "temp": 9.9,
                    "flag": "not-bool",
                    "extra": "ignored",
                },
            }
        }

        validated = service._validate_draft_app_config(payload, SimpleNamespace(id=uuid4()))
        parameters = validated["model_config"]["parameters"]

        assert parameters["req_int"] == 3
        assert parameters["mode"] == "auto"
        assert parameters["temp"] == 0.7
        assert parameters["flag"] is False
        assert "extra" not in parameters

    def test_validate_should_reset_required_parameter_when_type_mismatched(self):
        service = _build_validation_service()
        payload = {
            "model_config": {
                "provider": "provider-a",
                "model": "model-a",
                "parameters": {
                    "req_int": "not-int",
                    "mode": "auto",
                    "temp": 0.8,
                    "flag": True,
                },
            }
        }

        validated = service._validate_draft_app_config(payload, SimpleNamespace(id=uuid4()))

        assert validated["model_config"]["parameters"]["req_int"] == 3

    def test_validate_should_keep_required_and_optional_values_when_types_valid(self):
        service = _build_validation_service()
        payload = {
            "model_config": {
                "provider": "provider-a",
                "model": "model-a",
                "parameters": {
                    "req_int": 4,
                    "mode": None,
                    "temp": 0.8,
                    "flag": True,
                },
            }
        }

        validated = service._validate_draft_app_config(payload, SimpleNamespace(id=uuid4()))
        parameters = validated["model_config"]["parameters"]

        assert parameters["req_int"] == 4
        assert parameters["mode"] == "auto"
        assert parameters["temp"] == 0.8
        assert parameters["flag"] is True

    def test_validate_should_filter_tools_workflows_and_knowledge_base_ids(self):
        workflow_ok = uuid4()
        workflow_skip = uuid4()
        dataset_ok = uuid4()
        dataset_skip = uuid4()
        session = _ValidationSession(
            api_tool_results=[SimpleNamespace(id=uuid4()), None],
            workflow_records=[SimpleNamespace(id=workflow_ok)],
            knowledge_base_records=[
                SimpleNamespace(
                    id=dataset_ok,
                    name="ok-kb",
                    knowledge_scope=KnowledgeScope.SYSTEM.value,
                    owner_account_id=None,
                )
            ],
        )
        service = _build_validation_service(session=session)
        account = SimpleNamespace(id=uuid4())
        payload = {
            "tools": [
                {
                    "type": "builtin_tool",
                    "provider_id": "builtin-provider",
                    "tool_id": "builtin-tool",
                    "params": {"k": 1},
                },
                {
                    "type": "builtin_tool",
                    "provider_id": "builtin-provider",
                    "tool_id": "missing-tool",
                    "params": {},
                },
                {
                    "type": "api_tool",
                    "provider_id": "api-provider",
                    "tool_id": "api-ok",
                    "params": {},
                },
                {
                    "type": "api_tool",
                    "provider_id": "api-provider",
                    "tool_id": "api-missing",
                    "params": {},
                },
            ],
            "workflows": [str(workflow_ok), str(workflow_skip)],
            "knowledge_base_ids": [str(dataset_ok), str(dataset_skip)],
        }

        validated = service._validate_draft_app_config(payload, account)

        assert len(validated["tools"]) == 2
        assert validated["tools"][0]["tool_id"] == "builtin-tool"
        assert validated["tools"][1]["tool_id"] == "api-ok"
        assert validated["workflows"] == [str(workflow_ok)]
        assert validated["knowledge_base_ids"] == [str(dataset_ok)]

    def test_validate_should_reject_cross_account_knowledge_base_binding(self):
        """跨账号引用必须**显式报错**，不得"保存成功"后被读路径静默抹掉。

        回归锁（2026-10-12 实测缺陷）：写路径只校验存在性与 enabled，读路径
        （`AppConfigService._process_and_validate_knowledge_base_ids`）按归属剔除
        并回写草稿——管理员把 A 账号的 user_content 库绑到 B 账号的应用时，
        POST 返回成功、GET 返回空列表，绑定凭空消失且无任何提示。
        """
        other_account_kb = uuid4()
        session = _ValidationSession(
            knowledge_base_records=[
                SimpleNamespace(
                    id=other_account_kb,
                    name="别人的库",
                    knowledge_scope=KnowledgeScope.USER_CONTENT.value,
                    owner_account_id=uuid4(),
                )
            ],
        )
        service = _build_validation_service(session=session)

        with pytest.raises(ValidateErrorException) as excinfo:
            service._validate_draft_app_config(
                {"knowledge_base_ids": [str(other_account_kb)]},
                SimpleNamespace(id=uuid4()),
            )

        assert "无法绑定" in str(excinfo.value)

    def test_validate_should_accept_own_account_knowledge_base(self):
        """本人 user_content 库可绑定（读路径同规则放行，两侧一致）。"""
        account = SimpleNamespace(id=uuid4())
        own_kb = uuid4()
        session = _ValidationSession(
            knowledge_base_records=[
                SimpleNamespace(
                    id=own_kb,
                    name="我的库",
                    knowledge_scope=KnowledgeScope.USER_CONTENT.value,
                    owner_account_id=account.id,
                )
            ],
        )
        service = _build_validation_service(session=session)

        validated = service._validate_draft_app_config(
            {"knowledge_base_ids": [str(own_kb)]}, account
        )

        assert validated["knowledge_base_ids"] == [str(own_kb)]

    @pytest.mark.parametrize(
        "payload",
        [
            {
                "tools": [
                    {"type": "builtin_tool", "provider_id": "builtin-provider", "tool_id": "builtin-tool", "params": {}},
                    {"type": "builtin_tool", "provider_id": "builtin-provider", "tool_id": "builtin-tool", "params": {}},
                ]
            },
            {"workflows": [str(uuid4()), str(uuid4())[:8]]},
            # 数量上限是 20（`_WORKFLOW_COUNT_HARD_CEILING`），用 21 个才越界；
            # 原先写 6 个是旧上限留下的过期断言（2026-11-30 实测已不报错）。
            {"workflows": [str(uuid4()) for _ in range(21)]},
            {"knowledge_base_ids": [str(uuid4()), str(uuid4())[:8]]},
            # 同上：上限 20（`_KB_COUNT_HARD_CEILING`）
            {"knowledge_base_ids": [str(uuid4()) for _ in range(21)]},
        ],
    )
    def test_validate_should_raise_for_invalid_tools_workflows_or_knowledge_base_ids(self, payload):
        service = _build_validation_service()

        with pytest.raises(ValidateErrorException):
            service._validate_draft_app_config(payload, SimpleNamespace(id=uuid4()))

    def test_validate_should_raise_for_duplicate_workflows_and_knowledge_base_ids(self):
        service = _build_validation_service()
        repeated_workflow_id = str(uuid4())
        repeated_dataset_id = str(uuid4())

        with pytest.raises(ValidateErrorException):
            service._validate_draft_app_config(
                {"workflows": [repeated_workflow_id, repeated_workflow_id]},
                SimpleNamespace(id=uuid4()),
            )

        with pytest.raises(ValidateErrorException):
            service._validate_draft_app_config(
                {"knowledge_base_ids": [repeated_dataset_id, repeated_dataset_id]},
                SimpleNamespace(id=uuid4()),
            )

    def test_validate_should_accept_complete_valid_misc_config(self):
        service = _build_validation_service()
        payload = {
            "dialog_round": 10,
            "preset_prompt": "你是一个助手",
            "retrieval_config": {"retrieval_strategy": "hybrid", "k": 3, "score": 0.7},
            "long_term_memory": {"enable": True},
            "opening_statement": "你好，我可以帮你分析问题。",
            "opening_questions": ["你能做什么", "如何开始"],
            "speech_to_text": {"enable": False},
            "text_to_speech": {"enable": True, "voice": ALLOWED_AUDIO_VOICES[0], "auto_play": True},
            "suggested_after_answer": {"enable": True},
            "review_config": {
                "enable": True,
                "keywords": ["敏感词"],
                "inputs_config": {"enable": True, "preset_response": "输入不合规"},
                "outputs_config": {"enable": False},
            },
        }

        validated = service._validate_draft_app_config(payload, SimpleNamespace(id=uuid4()))

        assert validated["dialog_round"] == 10
        assert validated["retrieval_config"]["retrieval_strategy"] == "hybrid"
        assert validated["text_to_speech"]["voice"] == ALLOWED_AUDIO_VOICES[0]
        assert validated["review_config"]["inputs_config"]["enable"] is True

    def test_validate_should_accept_and_normalize_mcp_bindings(self):
        service = _build_validation_service()
        payload = {
            "mcp_bindings": [
                {
                    "name": "Weather MCP",
                    "description": "ModelScope weather",
                    "transport": "streamable_http",
                    "url": "https://mcp.example.com",
                    "enabled": True,
                    "headers": [{"key": " Authorization ", "value": " Bearer token "}],
                    "tool_names": ["weather"],
                    "timeout_seconds": 20,
                    "args": ["--flag"],
                    "env": {" API_KEY ": " secret "},
                }
            ]
        }

        validated = service._validate_draft_app_config(payload, SimpleNamespace(id=uuid4()))

        binding = validated["mcp_bindings"][0]
        assert binding["name"] == "Weather MCP"
        assert binding["description"] == "ModelScope weather"
        assert binding["transport"] == "streamable_http"
        assert binding["url"] == "https://mcp.example.com"
        assert binding["command"] == ""
        assert binding["enabled"] is True
        assert binding["tool_names"] == ["weather"]
        assert binding["timeout_seconds"] == 20
        assert binding["args"] == ["--flag"]
        assert binding["tool_schema"] == {}
        assert binding["protocol"] == ""
        assert binding["provider_key"] == ""
        assert binding["source_type"] == ""
        assert binding["source_key"] == ""
        assert binding["source_url"] == ""
        assert binding["label"] == ""
        assert binding["icon"] == ""
        assert binding["category"] == ""

        # env/headers 落库必须是密文：运行时 McpStdioClient 走 decrypt_env、
        # McpToolFactory 走 decrypt_headers，明文会抛 ValueError（迁移
        # d5e6f7a8b9c2 专门加密过历史 app_config.mcp_bindings 即此契约）。
        from internal.service.tool_credential_encryptor import (
            decrypt_env,
            decrypt_headers,
            is_encrypted,
        )

        assert binding["headers"][0]["key"] == "Authorization"
        assert is_encrypted(binding["headers"][0]["value"])
        assert decrypt_headers(binding["headers"]) == [{"key": "Authorization", "value": "Bearer token"}]
        assert is_encrypted(binding["env"]["API_KEY"])
        assert decrypt_env(binding["env"]) == {"API_KEY": "secret"}

    def test_validate_should_accept_provider_binding_roundtrip(self):
        """回归 S1：McpProviderResp 回传的 binding（含 protocol/tool_schema）必须能再次通过校验。

        前端 marketplace 选中 provider 后会把 provider.binding 直接塞回 mcp_bindings，
        因此 _normalize_binding 的完整输出（含新增的 protocol/tool_schema）必须落在
        _validate_draft_app_config 的 allowed_keys 白名单内，否则所有 transport
        （不只 cli）在保存时都会被拒绝为「MCP绑定参数出错」。
        """
        from internal.service.mcp_service import McpService

        service = _build_validation_service()
        binding = McpService._normalize_binding(
            SimpleNamespace(),
            {
                "name": "Weather MCP",
                "description": "ModelScope weather",
                "transport": "streamable_http",
                "url": "https://mcp.example.com",
                "enabled": True,
            },
        )

        validated = service._validate_draft_app_config(
            {"mcp_bindings": [binding]}, SimpleNamespace(id=uuid4())
        )

        assert validated["mcp_bindings"][0]["tool_schema"] == {}
        assert "protocol" in validated["mcp_bindings"][0]

    def test_validate_should_encrypt_binding_env_and_headers(self):
        """回归 P1：应用层绑定的 env/headers 必须在落库前加密。

        运行时 McpStdioClient._build_subprocess_env 会 decrypt_env(binding.env)、
        McpToolFactory 会 decrypt_headers(binding.headers)，两者对明文都抛
        ValueError。若应用层（update_draft_app_config）保存的是明文，带密钥的
        stdio/cli 绑定运行时会报「工具凭证解密失败」，因此这里断言写入值已加密。
        """
        from internal.service.tool_credential_encryptor import is_encrypted

        service = _build_validation_service()
        payload = {
            "mcp_bindings": [
                {
                    "name": "cli-secret",
                    "description": "CLI with secret",
                    "transport": "cli",
                    "command": "npx",
                    "args": ["-y", "demo"],
                    "env": {"DASHSCOPE_API_KEY": "sk-plain-secret"},
                    "headers": [{"key": "Authorization", "value": "Bearer plain"}],
                    "tool_schema": {
                        "run": {"description": "run", "parameters": {"type": "object", "properties": {}}}
                    },
                    "enabled": True,
                }
            ]
        }

        validated = service._validate_draft_app_config(payload, SimpleNamespace(id=uuid4()))
        binding = validated["mcp_bindings"][0]

        assert binding["env"]["DASHSCOPE_API_KEY"] != "sk-plain-secret"
        assert is_encrypted(binding["env"]["DASHSCOPE_API_KEY"])
        assert binding["headers"][0]["value"] != "Bearer plain"
        assert is_encrypted(binding["headers"][0]["value"])

    def test_validate_should_keep_encrypted_binding_env_idempotent(self):
        """回归 P1：已加密的绑定（provider 回传）再次校验时不得二次加密或损坏。"""
        from internal.service.tool_credential_encryptor import encrypt_env, is_encrypted

        service = _build_validation_service()
        encrypted_env = encrypt_env({"DASHSCOPE_API_KEY": "sk-plain-secret"})
        payload = {
            "mcp_bindings": [
                {
                    "name": "cli-secret",
                    "description": "CLI with secret",
                    "transport": "cli",
                    "command": "npx",
                    "args": ["-y", "demo"],
                    "env": encrypted_env,
                    "tool_schema": {
                        "run": {"description": "run", "parameters": {"type": "object", "properties": {}}}
                    },
                    "enabled": True,
                }
            ]
        }

        validated = service._validate_draft_app_config(payload, SimpleNamespace(id=uuid4()))
        binding = validated["mcp_bindings"][0]

        assert binding["env"]["DASHSCOPE_API_KEY"] == encrypted_env["DASHSCOPE_API_KEY"]
        assert is_encrypted(binding["env"]["DASHSCOPE_API_KEY"])

    def test_validate_should_accept_review_config_when_disabled(self):
        service = _build_validation_service()
        payload = {
            "review_config": {
                "enable": False,
                "keywords": [],
                "inputs_config": {"enable": False, "preset_response": ""},
                "outputs_config": {"enable": False},
            }
        }

        validated = service._validate_draft_app_config(payload, SimpleNamespace(id=uuid4()))

        assert validated["review_config"]["enable"] is False
        assert validated["review_config"]["keywords"] == []

    @pytest.mark.parametrize(
        "payload",
        [
            {"dialog_round": -1},
            {"preset_prompt": 123},
            {"retrieval_config": {"retrieval_strategy": "semantic", "k": 3, "score": 1}},
            {"long_term_memory": {"enable": "yes"}},
            {"opening_statement": 123},
            {"opening_questions": ["ok", 1]},
            {"speech_to_text": {"enable": "yes"}},
            {"text_to_speech": {"enable": True, "voice": "invalid-voice", "auto_play": True}},
            {"suggested_after_answer": {"enable": "yes"}},
            {
                "review_config": {
                    "enable": True,
                    "keywords": ["敏感词"],
                    "inputs_config": {"enable": False, "preset_response": ""},
                    "outputs_config": {"enable": False},
                }
            },
            {
                "review_config": {
                    "enable": True,
                    "keywords": ["敏感词"],
                    "inputs_config": {"enable": True, "preset_response": "   "},
                    "outputs_config": {"enable": True},
                }
            },
        ],
    )
    def test_validate_should_raise_for_invalid_misc_config(self, payload):
        service = _build_validation_service()

        with pytest.raises(ValidateErrorException):
            service._validate_draft_app_config(payload, SimpleNamespace(id=uuid4()))

    @pytest.mark.parametrize(
        "payload",
        [
            {"tools": "bad"},
            {
                # 工具数量上限是 30（_TOOL_COUNT_HARD_CEILING），用 31 个才越界；
                # 原先写 6 个是旧上限留下的过期断言（2026-11-30 实测不再报错）
                "tools": [
                    {"type": "builtin_tool", "provider_id": "p", "tool_id": f"t{i}", "params": {}}
                    for i in range(31)
                ]
            },
            {"tools": [None]},
            # 只声明 type 现在**是合法**的（装配阶段按 provider 默认解析），
            # 原先期望报错属过期断言；改成真正的非法形态（未知 type）
            {"tools": [{"type": "unknown_tool_kind"}]},
            {"tools": [{"type": "unknown", "provider_id": "p", "tool_id": "t", "params": {}}]},
            {"tools": [{"type": "builtin_tool", "provider_id": "", "tool_id": "t", "params": {}}]},
            {"tools": [{"type": "builtin_tool", "provider_id": "p", "tool_id": "t", "params": []}]},
            {"workflows": "bad"},
            {"knowledge_base_ids": "bad"},
            {"retrieval_config": []},
            {"retrieval_config": {"retrieval_strategy": "semantic", "k": 2}},
            {"retrieval_config": {"retrieval_strategy": "invalid", "k": 2, "score": 0.3}},
            {"retrieval_config": {"retrieval_strategy": "semantic", "k": 11, "score": 0.3}},
            {"long_term_memory": []},
            {"opening_questions": ["q1", "q2", "q3", "q4"]},
            {"speech_to_text": []},
            {"text_to_speech": []},
            {"suggested_after_answer": []},
            {"review_config": []},
            {"review_config": {"enable": True}},
            {
                "review_config": {
                    "enable": "yes",
                    "keywords": ["敏感词"],
                    "inputs_config": {"enable": False, "preset_response": ""},
                    "outputs_config": {"enable": True},
                }
            },
            {
                "review_config": {
                    "enable": True,
                    "keywords": [],
                    "inputs_config": {"enable": False, "preset_response": ""},
                    "outputs_config": {"enable": True},
                }
            },
            {
                "review_config": {
                    "enable": True,
                    "keywords": ["ok", 1],
                    "inputs_config": {"enable": False, "preset_response": ""},
                    "outputs_config": {"enable": True},
                }
            },
            {
                "review_config": {
                    "enable": True,
                    "keywords": ["ok"],
                    "inputs_config": {},
                    "outputs_config": {"enable": True},
                }
            },
            {
                "review_config": {
                    "enable": True,
                    "keywords": ["ok"],
                    "inputs_config": {"enable": False, "preset_response": ""},
                    "outputs_config": {},
                }
            },
        ],
    )
    def test_validate_should_raise_for_additional_invalid_branch_inputs(self, payload):
        service = _build_validation_service()

        with pytest.raises(ValidateErrorException):
            service._validate_draft_app_config(payload, SimpleNamespace(id=uuid4()))

    def test_create_app_with_auto_generated_icon(self, monkeypatch):
        """测试创建应用时自动生成图标"""
        class _CreateSession:
            def __init__(self):
                self.added = []

            def add(self, obj):
                self.added.append(obj)

            def flush(self):
                if self.added and getattr(self.added[-1], "id", None) is None:
                    self.added[-1].id = uuid4()

        class _CreateDB:
            def __init__(self):
                self.session = _CreateSession()
                self.auto_commit_count = 0

            @contextmanager
            def auto_commit(self):
                self.auto_commit_count += 1
                yield

        # Mock icon generator service
        mock_icon_generator = SimpleNamespace(
            generate_icon=Mock(return_value="https://cos.com/generated-icon.png")
        )

        create_db = _CreateDB()
        service = _new_app_service(
            db=create_db,
            redis_client=SimpleNamespace(),
            cos_service=SimpleNamespace(),
            retrieval_service=SimpleNamespace(),
            app_config_service=SimpleNamespace(),
            api_provider_manager=SimpleNamespace(),
            conversation_service=SimpleNamespace(),
            language_model_manager=SimpleNamespace(),
            language_model_service=SimpleNamespace(),
            builtin_provider_manager=SimpleNamespace(),
            icon_generator_service=mock_icon_generator,
        )

        account = SimpleNamespace(id=uuid4())
        req = SimpleNamespace(
            name=SimpleNamespace(data="测试应用"),
            icon=SimpleNamespace(data=""),  # 空图标，触发自动生成
            description=SimpleNamespace(data="应用描述"),
        )

        app = service.create_app(req, account)

        assert create_db.auto_commit_count == 1
        assert app.icon == "https://cos.com/generated-icon.png"
        mock_icon_generator.generate_icon.assert_called_once_with(
            name="测试应用",
            description="应用描述"
        )

    def test_create_app_with_icon_generation_failure_uses_default(self, monkeypatch):
        """测试图标生成失败时使用默认图标"""
        class _CreateSession:
            def __init__(self):
                self.added = []

            def add(self, obj):
                self.added.append(obj)

            def flush(self):
                if self.added and getattr(self.added[-1], "id", None) is None:
                    self.added[-1].id = uuid4()

        class _CreateDB:
            def __init__(self):
                self.session = _CreateSession()
                self.auto_commit_count = 0

            @contextmanager
            def auto_commit(self):
                self.auto_commit_count += 1
                yield

        # Mock icon generator service that fails
        mock_icon_generator = SimpleNamespace(
            generate_icon=Mock(side_effect=Exception("生成失败"))
        )

        create_db = _CreateDB()
        service = _new_app_service(
            db=create_db,
            redis_client=SimpleNamespace(),
            cos_service=SimpleNamespace(),
            retrieval_service=SimpleNamespace(),
            app_config_service=SimpleNamespace(),
            api_provider_manager=SimpleNamespace(),
            conversation_service=SimpleNamespace(),
            language_model_manager=SimpleNamespace(),
            language_model_service=SimpleNamespace(),
            builtin_provider_manager=SimpleNamespace(),
            icon_generator_service=mock_icon_generator,
        )

        account = SimpleNamespace(id=uuid4())
        req = SimpleNamespace(
            name=SimpleNamespace(data="测试应用"),
            icon=SimpleNamespace(data=None),  # None 图标，触发自动生成
            description=SimpleNamespace(data="应用描述"),
        )

        app = service.create_app(req, account)

        assert create_db.auto_commit_count == 1
        # app.icon 列为 VARCHAR(255)，无法容纳 data URI，回退为空字符串由前端渲染默认图标
        assert app.icon == ""

    def test_regenerate_icon_success(self):
        """测试重新生成图标成功"""
        app_id = uuid4()
        account_id = uuid4()
        app = SimpleNamespace(
            id=app_id,
            account_id=account_id,
            name="测试应用",
            description="应用描述",
            icon="https://old-icon.com/icon.png"
        )

        # Mock icon generator service
        mock_icon_generator = SimpleNamespace(
            generate_icon=Mock(return_value="https://cos.com/new-icon.png")
        )

        service = _new_app_service(
            db=_DummyDB(),
            redis_client=SimpleNamespace(),
            cos_service=SimpleNamespace(),
            retrieval_service=SimpleNamespace(),
            app_config_service=SimpleNamespace(),
            api_provider_manager=SimpleNamespace(),
            conversation_service=SimpleNamespace(),
            language_model_manager=SimpleNamespace(),
            language_model_service=SimpleNamespace(),
            builtin_provider_manager=SimpleNamespace(),
            icon_generator_service=mock_icon_generator,
        )

        # Mock get_app method
        service.app_icon_service.get_app = Mock(return_value=app)
        service.app_icon_service.update = Mock()

        account = SimpleNamespace(id=account_id)
        icon_url = service.regenerate_icon(app_id, account)

        assert icon_url == "https://cos.com/new-icon.png"
        mock_icon_generator.generate_icon.assert_called_once_with(
            name="测试应用",
            description="应用描述"
        )
        service.app_icon_service.update.assert_called_once_with(app, icon="https://cos.com/new-icon.png")

    def test_regenerate_icon_failure(self):
        """测试重新生成图标失败"""
        app_id = uuid4()
        account_id = uuid4()
        app = SimpleNamespace(
            id=app_id,
            account_id=account_id,
            name="测试应用",
            description="应用描述",
            icon="https://old-icon.com/icon.png"
        )

        # Mock icon generator service that fails
        mock_icon_generator = SimpleNamespace(
            generate_icon=Mock(side_effect=Exception("生成失败"))
        )

        service = _new_app_service(
            db=_DummyDB(),
            redis_client=SimpleNamespace(),
            cos_service=SimpleNamespace(),
            retrieval_service=SimpleNamespace(),
            app_config_service=SimpleNamespace(),
            api_provider_manager=SimpleNamespace(),
            conversation_service=SimpleNamespace(),
            language_model_manager=SimpleNamespace(),
            language_model_service=SimpleNamespace(),
            builtin_provider_manager=SimpleNamespace(),
            icon_generator_service=mock_icon_generator,
        )

        # Mock get_app method
        service.app_icon_service.get_app = Mock(return_value=app)

        account = SimpleNamespace(id=account_id)

        with pytest.raises(Exception) as exc_info:
            service.regenerate_icon(app_id, account)

        assert "生成失败" in str(exc_info.value)

    def test_resolve_debug_conversation_should_raise_when_conversation_invalid(self, monkeypatch):
        debug_service = _new_app_debug_service()
        account = SimpleNamespace(id=uuid4())
        app = SimpleNamespace(id=uuid4(), debug_conversation_id=None, debug_conversation=None)
        invalid_conversation = SimpleNamespace(
            id=uuid4(),
            app_id=uuid4(),
            created_by=account.id,
            is_deleted=False,
            invoke_from=InvokeFrom.DEBUGGER.value,
        )
        monkeypatch.setattr(debug_service, "get", lambda *_args, **_kwargs: invalid_conversation)

        with pytest.raises(NotFoundException):
            debug_service._resolve_debug_conversation(
                app=app,
                account=account,
                conversation_id=uuid4(),
                sync_active=False,
            )

    def test_resolve_debug_conversation_should_sync_active_debug_pointer(self, monkeypatch):
        debug_service = _new_app_debug_service()
        account = SimpleNamespace(id=uuid4())
        app = SimpleNamespace(id=uuid4(), debug_conversation_id=uuid4(), debug_conversation=None)
        conversation = SimpleNamespace(
            id=uuid4(),
            app_id=app.id,
            created_by=account.id,
            is_deleted=False,
            invoke_from=InvokeFrom.DEBUGGER.value,
        )
        updates = []
        monkeypatch.setattr(debug_service, "get", lambda *_args, **_kwargs: conversation)
        monkeypatch.setattr(
            debug_service,
            "update",
            lambda target, **kwargs: updates.append((target, kwargs)) or target,
        )

        result = debug_service._resolve_debug_conversation(
            app=app,
            account=account,
            conversation_id=conversation.id,
            sync_active=True,
        )

        assert result is conversation
        assert updates == [(app, {"debug_conversation_id": conversation.id})]

    def test_resolve_debug_conversation_should_skip_update_when_pointer_already_synced(self, monkeypatch):
        debug_service = _new_app_debug_service()
        account = SimpleNamespace(id=uuid4())
        conversation_id = uuid4()
        app = SimpleNamespace(id=uuid4(), debug_conversation_id=conversation_id, debug_conversation=None)
        conversation = SimpleNamespace(
            id=conversation_id,
            app_id=app.id,
            created_by=account.id,
            is_deleted=False,
            invoke_from=InvokeFrom.DEBUGGER.value,
        )
        updates = []
        monkeypatch.setattr(debug_service, "get", lambda *_args, **_kwargs: conversation)
        monkeypatch.setattr(
            debug_service,
            "update",
            lambda target, **kwargs: updates.append((target, kwargs)) or target,
        )

        result = debug_service._resolve_debug_conversation(
            app=app,
            account=account,
            conversation_id=conversation.id,
            sync_active=True,
        )

        assert result is conversation
        assert updates == []

    def test_generate_icon_preview_should_return_icon_url(self):
        mock_icon_generator = SimpleNamespace(
            generate_icon=Mock(return_value="https://cos.com/preview-icon.png"),
        )
        service = _new_app_service(
            db=_DummyDB(),
            redis_client=SimpleNamespace(),
            cos_service=SimpleNamespace(),
            retrieval_service=SimpleNamespace(),
            app_config_service=SimpleNamespace(),
            api_provider_manager=SimpleNamespace(),
            conversation_service=SimpleNamespace(),
            language_model_manager=SimpleNamespace(),
            language_model_service=SimpleNamespace(),
            builtin_provider_manager=SimpleNamespace(),
            icon_generator_service=mock_icon_generator,
        )

        icon_url = service.generate_icon_preview(name="预览应用", description="应用描述")

        assert icon_url == "https://cos.com/preview-icon.png"
        mock_icon_generator.generate_icon.assert_called_once_with(
            name="预览应用",
            description="应用描述",
        )

    def test_generate_icon_preview_should_raise_when_generator_failed(self):
        mock_icon_generator = SimpleNamespace(
            generate_icon=Mock(side_effect=RuntimeError("preview failed")),
        )
        service = _new_app_service(
            db=_DummyDB(),
            redis_client=SimpleNamespace(),
            cos_service=SimpleNamespace(),
            retrieval_service=SimpleNamespace(),
            app_config_service=SimpleNamespace(),
            api_provider_manager=SimpleNamespace(),
            conversation_service=SimpleNamespace(),
            language_model_manager=SimpleNamespace(),
            language_model_service=SimpleNamespace(),
            builtin_provider_manager=SimpleNamespace(),
            icon_generator_service=mock_icon_generator,
        )

        with pytest.raises(RuntimeError, match="preview failed"):
            service.generate_icon_preview(name="预览应用", description="应用描述")

    def test_publish_draft_app_config_should_not_force_public_when_share_to_square_disabled(self, monkeypatch):
        class _ScalarQuery:
            def filter(self, *_args):
                return self

            @staticmethod
            def scalar():
                return 1

        class _Session:
            def query(self, _model):
                return _ScalarQuery()

        class _DB:
            def __init__(self):
                self.session = _Session()

            @staticmethod
            @contextmanager
            def auto_commit():
                yield

        service = _new_app_service(
            db=_DB(),
            redis_client=SimpleNamespace(),
            cos_service=SimpleNamespace(),
            retrieval_service=SimpleNamespace(),
            app_config_service=SimpleNamespace(),
            api_provider_manager=SimpleNamespace(),
            conversation_service=SimpleNamespace(),
            language_model_manager=SimpleNamespace(),
            language_model_service=SimpleNamespace(),
            builtin_provider_manager=SimpleNamespace(),
            icon_generator_service=SimpleNamespace(),
        )

        app_id = uuid4()
        account = SimpleNamespace(id=uuid4())
        app = SimpleNamespace(
            id=app_id,
            published_at="already-published",
            draft_app_config=SimpleNamespace(
                id=uuid4(),
                app_id=app_id,
                version=0,
                config_type="draft",
                updated_at=None,
                created_at=None,
                model_config={"provider": "openai", "model": "gpt-4o-mini"},
                dialog_round=3,
                preset_prompt="prompt",
                tools=[],
                workflows=[],
                knowledge_base_ids=[],
                retrieval_config={},
                long_term_memory={"enable": True},
                opening_statement="hello",
                opening_questions=["q1"],
                speech_to_text={"enable": False},
                text_to_speech={"enable": False},
                suggested_after_answer={"enable": True},
                review_config={"enable": False},
            ),
        )
        monkeypatch.setattr(service, "get_app", lambda *_args, **_kwargs: app)
        monkeypatch.setattr(
            service,
            "get_draft_app_config",
            lambda *_args, **_kwargs: {
                "model_config": {"provider": "openai", "model": "gpt-4o-mini"},
                "dialog_round": 3,
                "preset_prompt": "prompt",
                "tools": [],
                "workflows": [],
                "knowledge_base_ids": [],
                "retrieval_config": {},
                "long_term_memory": {"enable": True},
                "opening_statement": "hello",
                "opening_questions": ["q1"],
                "speech_to_text": {"enable": False},
                "text_to_speech": {"enable": False},
                "suggested_after_answer": {"enable": True},
                "review_config": {"enable": False},
            },
        )
        monkeypatch.setattr(service, "create", lambda _model, **kwargs: SimpleNamespace(id=uuid4(), **kwargs))
        updates = []
        monkeypatch.setattr(
            service,
            "update",
            lambda target, **kwargs: updates.append((target, kwargs)) or target,
        )
        monkeypatch.setattr(service, "_enqueue_mcp_tool_snapshot_prewarm", lambda *_args, **_kwargs: None)

        service.publish_draft_app_config(app_id, account, share_to_square=False)

        update_payload = updates[0][1]
        assert "is_public" not in update_payload
        assert "published_at" not in update_payload

    def test_publish_draft_app_config_should_not_fail_when_public_registry_enqueue_failed(self, monkeypatch):
        class _ScalarQuery:
            def filter(self, *_args):
                return self

            @staticmethod
            def scalar():
                return 1

        class _Session:
            def query(self, _model):
                return _ScalarQuery()

        class _DB:
            def __init__(self):
                self.session = _Session()

            @staticmethod
            @contextmanager
            def auto_commit():
                yield

        service = _new_app_service(
            db=_DB(),
            redis_client=SimpleNamespace(),
            cos_service=SimpleNamespace(),
            retrieval_service=SimpleNamespace(),
            app_config_service=SimpleNamespace(),
            api_provider_manager=SimpleNamespace(),
            conversation_service=SimpleNamespace(),
            language_model_manager=SimpleNamespace(),
            language_model_service=SimpleNamespace(),
            builtin_provider_manager=SimpleNamespace(),
            icon_generator_service=SimpleNamespace(),
            public_agent_registry_service=SimpleNamespace(),
        )
        monkeypatch.setattr(
            "internal.service.app_service.sync_public_app_registry",
            SimpleNamespace(delay=Mock(side_effect=RuntimeError("queue down"))),
        )

        app_id = uuid4()
        account = SimpleNamespace(id=uuid4())
        app = SimpleNamespace(
            id=app_id,
            published_at=None,
            draft_app_config=SimpleNamespace(
                id=uuid4(),
                app_id=app_id,
                version=0,
                config_type="draft",
                updated_at=None,
                created_at=None,
                model_config={"provider": "openai", "model": "gpt-4o-mini"},
                dialog_round=3,
                preset_prompt="prompt",
                tools=[],
                workflows=[],
                knowledge_base_ids=[],
                retrieval_config={},
                long_term_memory={"enable": True},
                opening_statement="hello",
                opening_questions=["q1"],
                speech_to_text={"enable": False},
                text_to_speech={"enable": False},
                suggested_after_answer={"enable": True},
                review_config={"enable": False},
            ),
        )
        monkeypatch.setattr(service, "get_app", lambda *_args, **_kwargs: app)
        monkeypatch.setattr(
            service,
            "get_draft_app_config",
            lambda *_args, **_kwargs: {
                "model_config": {"provider": "openai", "model": "gpt-4o-mini"},
                "dialog_round": 3,
                "preset_prompt": "prompt",
                "tools": [],
                "workflows": [],
                "knowledge_base_ids": [],
                "retrieval_config": {},
                "long_term_memory": {"enable": True},
                "opening_statement": "hello",
                "opening_questions": ["q1"],
                "speech_to_text": {"enable": False},
                "text_to_speech": {"enable": False},
                "suggested_after_answer": {"enable": True},
                "review_config": {"enable": False},
            },
        )
        monkeypatch.setattr(service, "create", lambda _model, **kwargs: SimpleNamespace(id=uuid4(), **kwargs))
        updates = []
        monkeypatch.setattr(
            service,
            "update",
            lambda target, **kwargs: updates.append((target, kwargs)) or target,
        )
        monkeypatch.setattr(service, "_enqueue_mcp_tool_snapshot_prewarm", lambda *_args, **_kwargs: None)

        result = service.publish_draft_app_config(app_id, account, share_to_square=False)

        assert result is app
        assert updates[0][1]["status"] == AppStatus.PUBLISHED.value


class TestAdminPlatformAppResources:
    """平台级应用（account_id 为空）的管理端读取入口。

    这些入口曾统一走 `get_app_owner_account_for_admin` → 平台级资源直接报
    「暂不支持以账号维度执行该操作」，导致管理员看不到发布配置、版本历史，
    也无法重生成 WebApp 凭证。修复方向是「同一构建实现 + 两条入口」：
    用户入口带归属校验，admin 入口不带，平台级按平台作用域展示。
    """

    def _platform_app(self):
        draft_config = SimpleNamespace(
            id=uuid4(),
            model_config={},
            tools=[],
            knowledge_base_ids=[],
            workflows=[],
            mcp_bindings=[],
            mcp_tool_snapshots=[],
            skills=[],
            agent_bindings=[],
        )
        return SimpleNamespace(
            id=uuid4(),
            account_id=None,
            status=AppStatus.PUBLISHED.value,
            is_public=True,
            category="general",
            token="",
            token_with_default="web-token",
            draft_app_config=draft_config,
        )

    def test_get_published_config_for_admin_supports_platform_app(self, monkeypatch):
        app = self._platform_app()
        service = _build_service()
        monkeypatch.setattr(service, "_get_app_for_admin", lambda _app_id: app)

        result = service.get_published_config_for_admin(app.id)

        assert result["web_app"]["token"] == "web-token"
        assert result["is_public"] is True

    def test_get_versions_for_admin_uses_platform_scope(self, monkeypatch):
        app = self._platform_app()
        service = _build_service()
        monkeypatch.setattr(service, "_get_app_for_admin", lambda _app_id: app)
        monkeypatch.setattr(service, "_build_versions", lambda target, *, current_account_id: [
            (target.id, current_account_id)
        ])

        result = service.get_versions_for_admin(app.id)

        assert result == [(app.id, None)]

    def test_regenerate_web_app_token_for_admin_delegates_without_owner_account(self, monkeypatch):
        service = _build_service()
        calls = []
        service.app_icon_service = SimpleNamespace(
            regenerate_web_app_token_for_admin=lambda app_id: calls.append(app_id) or "token"
        )

        result = service.regenerate_web_app_token_for_admin(uuid4())

        assert result == "token"
        assert len(calls) == 1


class TestAppServiceModelParametersWithoutWhitelist:
    """模型元数据没有 parameters 白名单时，必须保留用户提交值。

    ## 真实故障（2026-11-30 生产实测，超管 E 报告）

    对 DeepSeek-V4.1-Flash-1017 提交
    ``{"temperature":0.35,"max_tokens":2048,"top_p":0.9}``
    → 接口返回 200「更新应用草稿配置成功」→ 回读 ``parameters:{}`` 全空。

    根因：历史实现无条件用 ``for parameter in model_entity.parameters``
    重建参数；该模型元数据里 ``parameters`` 是 ``null``，循环零次执行，
    用户提交值被整体丢弃且无任何提示。

    没有白名单 = 无法校验；此时「原样保留」远好于「静默清空」。
    """

    @staticmethod
    def _service_without_parameter_whitelist():
        service = _build_service()
        service.db = SimpleNamespace(session=_ValidationSession())
        service.builtin_provider_manager = SimpleNamespace(get_tool=lambda *_: None)
        model_entity = SimpleNamespace(parameters=None)
        provider = SimpleNamespace(get_model_entity=lambda _name: model_entity)

        def _raise_not_found(*_args, **_kwargs):
            raise NotFoundException()

        service.language_model_manager = SimpleNamespace(
            get_or_load_provider=lambda name: provider
            if name == "provider-a"
            else _raise_not_found(),
            get_or_load_model_entity=lambda p, m: model_entity
            if (p, m) == ("provider-a", "model-a")
            else _raise_not_found(),
        )
        return service

    def test_parameters_are_preserved_when_whitelist_is_none(self):
        service = self._service_without_parameter_whitelist()
        submitted = {"temperature": 0.35, "max_tokens": 2048, "top_p": 0.9}
        payload = {
            "model_config": {
                "provider": "provider-a",
                "model": "model-a",
                "parameters": dict(submitted),
            }
        }

        validated = service._validate_draft_app_config(payload, SimpleNamespace(id=uuid4()))

        assert validated["model_config"]["parameters"] == submitted, (
            "白名单为空时不能清空用户提交的模型参数（历史 bug：静默返回 {}）"
        )

    def test_parameters_are_preserved_when_whitelist_is_empty_list(self):
        """空列表与 None 同语义：都无法校验，都不应清空。"""
        service = self._service_without_parameter_whitelist()
        service.language_model_manager.get_or_load_model_entity = (
            lambda p, m: SimpleNamespace(parameters=[])
        )
        payload = {
            "model_config": {
                "provider": "provider-a",
                "model": "model-a",
                "parameters": {"temperature": 0.2},
            }
        }

        validated = service._validate_draft_app_config(payload, SimpleNamespace(id=uuid4()))

        assert validated["model_config"]["parameters"] == {"temperature": 0.2}
