from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from test.context import TestApp
from langchain_core.messages import HumanMessage
from pydantic import BaseModel

from internal.exception import NotFoundException, ValidateErrorException
from internal.core.language_model.entities.model_entity import BaseLanguageModel, ModelFeature
from internal.service.language_model_service import (
    LanguageModelService,
    RuntimeFallbackLanguageModelProxy,
    _build_soft_timeout_model,
)
from langchain_openai import ChatOpenAI


class _Provider:
    def __init__(self, provider_entity, models):
        self.provider_entity = provider_entity
        self.name = getattr(provider_entity, "name", None)
        self.label = getattr(provider_entity, "label", None)
        self.icon = getattr(provider_entity, "icon", None)
        self.description = getattr(provider_entity, "description", None)
        self.background = getattr(provider_entity, "background", None)
        self.supported_model_types = getattr(provider_entity, "supported_model_types", None)
        self.position = 1
        self._models = models

    def get_model_entities(self):
        return list(self._models.values())

    def get_model_entity(self, model_name: str):
        return self._models.get(model_name)

    @staticmethod
    def get_model_class(_model_type: str):
        return lambda **kwargs: SimpleNamespace(**kwargs)


class _RuntimeFallbackFakeLLM:
    def __init__(self, **kwargs):
        self.model = kwargs.get("model", "fake-model")
        self.temperature = kwargs.get("temperature")
        self.max_tokens = kwargs.get("max_tokens")
        self.request_timeout = kwargs.get("request_timeout")
        self.max_retries = kwargs.get("max_retries")
        self.features = list(kwargs.get("features", []))
        self.metadata = dict(kwargs.get("metadata", {}))
        self.return_value = kwargs.get("return_value", "primary-result")
        self.stream_chunks = list(kwargs.get("stream_chunks", ["primary-chunk"]))
        self.fail_invoke_error = kwargs.get("fail_invoke_error")
        self.fail_stream_error = kwargs.get("fail_stream_error")
        self.invoke_inputs: list[object] = []
        self.stream_inputs: list[object] = []
        self.bound_tools = None
        self.bound_kwargs = None
        self.structured_schema = None

    def _clone(self, **overrides):
        payload = {
            "model": self.model,
            "temperature": self.temperature,
            "max_tokens": self.max_tokens,
            "request_timeout": self.request_timeout,
            "max_retries": self.max_retries,
            "features": list(self.features),
            "metadata": dict(self.metadata),
            "return_value": self.return_value,
            "stream_chunks": list(self.stream_chunks),
            "fail_invoke_error": self.fail_invoke_error,
            "fail_stream_error": self.fail_stream_error,
        }
        payload.update(overrides)
        return _RuntimeFallbackFakeLLM(**payload)

    def invoke(self, input_value, *args, **kwargs):
        self.invoke_inputs.append(input_value)
        if self.fail_invoke_error is not None:
            raise self.fail_invoke_error
        return self.return_value

    def stream(self, input_value, *args, **kwargs):
        self.stream_inputs.append(input_value)
        if self.fail_stream_error is not None:
            raise self.fail_stream_error
        for chunk in self.stream_chunks:
            yield chunk

    def bind_tools(self, tools):
        bound = self._clone()
        bound.bound_tools = list(tools)
        return bound

    def with_structured_output(self, schema):
        bound = self._clone()
        bound.structured_schema = schema
        return bound

    def bind(self, **kwargs):
        bound = self._clone()
        bound.bound_kwargs = dict(kwargs)
        return bound

    def model_copy(self, update=None, **_kwargs):
        payload = {
            "model": self.model,
            "temperature": self.temperature,
            "max_tokens": self.max_tokens,
            "request_timeout": self.request_timeout,
            "max_retries": self.max_retries,
            "features": list(self.features),
            "metadata": dict(self.metadata),
            "return_value": self.return_value,
            "stream_chunks": list(self.stream_chunks),
            "fail_invoke_error": self.fail_invoke_error,
            "fail_stream_error": self.fail_stream_error,
            "bound_tools": list(self.bound_tools) if self.bound_tools is not None else None,
            "bound_kwargs": dict(self.bound_kwargs) if self.bound_kwargs is not None else None,
            "structured_schema": self.structured_schema,
        }
        if update:
            payload.update(update)
        clone = _RuntimeFallbackFakeLLM(**payload)
        return clone

    def get_num_tokens_from_messages(self, messages):
        return len(messages)


class _RetryableRuntimeError(Exception):
    status_code = 504


class _NonRetryableRuntimeError(Exception):
    status_code = 400


class _RuntimeModelHolder(BaseModel):
    llm: BaseLanguageModel


def _build_service(manager):
    return LanguageModelService(db=SimpleNamespace(), language_model_manager=manager)


def _build_runtime_service(model_entity, model_class_factory, monkeypatch, default_model_config=None):
    """按当前架构构建服务：manager 使用 get_or_load_* 接口，隔离 DB / 注册表 / 默认模型配置。

    - get_or_load_provider / get_or_load_model_entity：新架构懒加载接口
    - ModelClassRegistry.resolve：返回测试用模型类工厂
    - _try_load_key_overrides_for_config：避免走真实 DB 加载 key
    - get_default_model_config：返回与请求模型不同的默认配置，确保运行时兜底代理被启用
    """
    manager = SimpleNamespace(
        get_or_load_provider=lambda _name: SimpleNamespace(name=_name),
        get_or_load_model_entity=lambda _provider, _model: model_entity,
    )
    service = _build_service(manager=manager)
    monkeypatch.setattr(
        "internal.core.language_model.model_class_registry.ModelClassRegistry.resolve",
        lambda _compatible_api, _model_type: model_class_factory,
    )
    monkeypatch.setattr(service, "_try_load_key_overrides_for_config", lambda _config: None)
    monkeypatch.setattr(
        LanguageModelService,
        "get_default_model_config",
        classmethod(
            lambda cls: default_model_config or {"provider": "default", "model": "default-model"}
        ),
    )
    return service


class TestLanguageModelService:
    def test_get_language_models_should_map_provider_and_models(self, monkeypatch):
        provider_entity = SimpleNamespace(
            name="openai",
            label="OpenAI",
            icon="openai.png",
            description="desc",
            background="#fff",
            supported_model_types=["chat"],
        )
        provider = _Provider(provider_entity=provider_entity, models={})
        manager = SimpleNamespace(get_providers=lambda: [provider])
        service = _build_service(manager=manager)

        class _PoolModel:
            id = "m1"
            provider = "openai"
            model_name = "gpt-4o-mini"
            display_name = "GPT-4o mini"
            model_type = "chat"
            capabilities = ["chat"]
            max_tokens = 128000
            max_input_tokens = 124000
            max_output_tokens = 4000
            tier = "standard"
            price_per_1k_tokens = 0.03
            embedding_dimension = 0
            status = "active"

        class _Query:
            def filter(self, *_args, **_kwargs):
                return self

            def all(self):
                return [_PoolModel()]

        # get_language_models 内部通过 database_extension 按需 import db，需 patch 该模块属性
        monkeypatch.setattr(
            "internal.extension.database_extension.db",
            SimpleNamespace(session=SimpleNamespace(query=lambda _model: _Query())),
        )

        result = service.get_language_models()

        assert result[0]["name"] == "openai"
        assert result[0]["label"] == "OpenAI"
        assert result[0]["models"][0]["model_name"] == "gpt-4o-mini"
        # 上下文窗口与输出上限拆分：输入侧来自 max_input_tokens，输出侧来自 max_output_tokens
        assert result[0]["models"][0]["context_windows"] == 124000
        assert result[0]["models"][0]["max_output_tokens"] == 4000

    def test_get_language_model_should_raise_when_provider_not_found(self):
        def _raise_not_found(_provider_name, _model_name):
            raise NotFoundException()

        service = _build_service(
            manager=SimpleNamespace(get_or_load_model_entity=_raise_not_found)
        )

        with pytest.raises(NotFoundException):
            service.get_language_model("missing", "gpt-4o-mini")

    def test_get_language_model_should_raise_when_model_not_found(self):
        def _raise_not_found(_provider_name, _model_name):
            raise NotFoundException()

        service = _build_service(
            manager=SimpleNamespace(get_or_load_model_entity=_raise_not_found)
        )

        with pytest.raises(NotFoundException):
            service.get_language_model("openai", "missing-model")

    def test_get_language_model_should_return_serialized_model(self, monkeypatch):
        model_entity = SimpleNamespace(name="gpt-4o-mini")
        provider = _Provider(provider_entity=SimpleNamespace(name="openai"), models={"gpt-4o-mini": model_entity})
        service = _build_service(
            manager=SimpleNamespace(
                get_or_load_model_entity=lambda _provider_name, _model_name: provider.get_model_entity(_model_name)
            )
        )
        monkeypatch.setattr(
            "internal.service.language_model_service.convert_model_to_dict",
            lambda model: {"name": model.name, "model_type": "chat"},
        )

        result = service.get_language_model("openai", "gpt-4o-mini")

        assert result["name"] == "gpt-4o-mini"
        assert result["model_type"] == "chat"

    def test_get_language_model_icon_should_return_bytes_and_mimetype(self, tmp_path):
        root_path = Path(tmp_path)
        icon_path = root_path / "internal/core/language_model/providers/openai/_asset/openai.png"
        icon_path.parent.mkdir(parents=True, exist_ok=True)
        icon_path.write_bytes(b"icon-bytes")

        # current_app.root_path 会向上回退两级，因此这里构造 api/app 目录让计算后回到 tmp_root。
        (root_path / "api/app").mkdir(parents=True, exist_ok=True)
        flask_app = TestApp(__name__, root_path=str(root_path / "api/app"))

        provider_entity = SimpleNamespace(icon="openai.png")
        service = _build_service(
            manager=SimpleNamespace(get_or_load_provider=lambda _name: provider_entity)
        )

        with flask_app.app_context():
            content, mimetype = service.get_language_model_icon("openai")

        # 新架构下 icon 从 DB 读取，本地文件名按纯文本图标标识返回
        assert content == b"openai.png"
        assert mimetype == "text/plain"

    def test_get_language_model_icon_should_raise_when_provider_missing(self):
        def _raise_not_found(_provider_name):
            raise NotFoundException()

        service = _build_service(manager=SimpleNamespace(get_or_load_provider=_raise_not_found))

        with pytest.raises(NotFoundException):
            service.get_language_model_icon("missing")

    def test_get_language_model_icon_should_raise_when_icon_missing(self):
        # 新架构下 icon 从 DB 读取；icon 为空字符串时抛 NotFoundException
        provider_entity = SimpleNamespace(icon="")
        service = _build_service(
            manager=SimpleNamespace(get_or_load_provider=lambda _name: provider_entity)
        )

        with pytest.raises(NotFoundException):
            service.get_language_model_icon("openai")

    def test_load_language_model_should_fallback_to_default_model(self, monkeypatch):
        service = _build_service(manager=SimpleNamespace(get_provider=lambda _name: None))
        marker = SimpleNamespace(name="fallback-model")
        monkeypatch.setattr(service, "load_default_language_model", lambda: marker)

        result = service.load_language_model({"provider": "missing", "model": "x"})

        assert result is marker

    def test_load_language_model_should_build_model_instance_when_config_valid(self, monkeypatch):
        model_entity = SimpleNamespace(
            model_type="chat",
            attributes={"model": "gpt-4o-mini", "temperature": 0.5},
            parameters=[
                SimpleNamespace(name="max_tokens"),
            ],
            features=[ModelFeature.TOOL_CALL.value],
            metadata={"ctx": 8192},
        )
        service = _build_runtime_service(
            model_entity=model_entity,
            model_class_factory=lambda **kwargs: SimpleNamespace(**kwargs),
            monkeypatch=monkeypatch,
        )

        llm = service.load_language_model(
            {
                "provider": "openai",
                "model": "gpt-4o-mini",
                "parameters": {"max_tokens": 4096},
            }
        )

        assert llm.model == "gpt-4o-mini"
        assert llm.temperature == 0.5
        assert llm.max_tokens == 4096
        assert llm.features == [ModelFeature.TOOL_CALL.value]
        assert llm.metadata.get("ctx") == 8192

    def test_load_language_model_should_satisfy_base_language_model_field_validation(self, monkeypatch):
        model_entity = SimpleNamespace(
            model_type="chat",
            attributes={"model": "gpt-4o-mini", "temperature": 0.5},
            parameters=[],
            features=[ModelFeature.TOOL_CALL.value],
            metadata={"ctx": 8192},
        )
        service = _build_runtime_service(
            model_entity=model_entity,
            model_class_factory=lambda **kwargs: SimpleNamespace(**kwargs),
            monkeypatch=monkeypatch,
        )

        llm = service.load_language_model(
            {
                "provider": "openai",
                "model": "gpt-4o-mini",
                "parameters": {},
            }
        )

        holder = _RuntimeModelHolder(llm=llm)

        assert isinstance(holder.llm, BaseLanguageModel)
        assert holder.llm.model == "gpt-4o-mini"

    def test_load_language_model_should_enable_runtime_fallback_and_apply_soft_timeout_on_bind(self, monkeypatch):
        model_entity = SimpleNamespace(
            model_type="chat",
            attributes={"model": "gpt-4o-mini", "temperature": 0.5},
            parameters=[],
            features=[ModelFeature.TOOL_CALL.value],
            metadata={"ctx": 8192},
        )
        service = _build_runtime_service(
            model_entity=model_entity,
            model_class_factory=lambda **kwargs: _RuntimeFallbackFakeLLM(
                **kwargs,
                request_timeout=1800,
                max_retries=2,
                fail_invoke_error=_RetryableRuntimeError("gateway timeout"),
                return_value="primary-result",
            ),
            monkeypatch=monkeypatch,
        )
        monkeypatch.setattr(
            service,
            "load_default_language_model",
            lambda: _RuntimeFallbackFakeLLM(
                model="deepseek-chat",
                return_value="fallback-result",
            ),
        )

        llm = service.load_language_model(
            {
                "provider": "openai",
                "model": "gpt-4o-mini",
                "parameters": {},
            }
        )

        bound_llm = llm.bind_tools(["tool-a"])

        # load_language_model 路径保留原始超时（软超时仅禁重试，不压缩 timeout）
        assert llm.request_timeout == 1800.0
        assert llm.max_retries == 2
        # bind 后的新代理应用软超时：保留 timeout，仅禁重试
        assert bound_llm.request_timeout == 1800.0
        assert bound_llm.max_retries == 0
        # 运行时兜底：主模型抛可重试错误时切换到默认模型
        assert llm.invoke("hello") == "fallback-result"

    def test_build_soft_timeout_model_should_disable_retries_and_preserve_timeout(self):
        original_model = ChatOpenAI(
            model="openai/gpt-5.2",
            api_key="test-key",
            base_url="https://api.atlascloud.ai/v1",
            request_timeout=1800,
            max_retries=2,
        )

        soft_timeout_model = _build_soft_timeout_model(original_model, 30.0)

        # 软超时模型不再压缩 timeout（由 LLMActivityProbe 接管死机检测），仅禁用重试
        assert soft_timeout_model.request_timeout == 1800.0
        assert soft_timeout_model.max_retries == 0
        assert soft_timeout_model is not original_model

    def test_load_language_model_should_strip_unsupported_parameters(self, monkeypatch):
        model_entity = SimpleNamespace(
            model_type="chat",
            attributes={"model": "gpt-5.2"},
            parameters=[
                SimpleNamespace(name="temperature"),
                SimpleNamespace(name="top_p"),
                SimpleNamespace(name="max_tokens"),
            ],
            features=[ModelFeature.TOOL_CALL.value],
            metadata={"ctx": 200000},
        )
        service = _build_runtime_service(
            model_entity=model_entity,
            model_class_factory=lambda **kwargs: SimpleNamespace(**kwargs),
            monkeypatch=monkeypatch,
        )

        llm = service.load_language_model(
            {
                "provider": "atlascloud",
                "model": "gpt-5.2",
                "parameters": {
                    "temperature": 0.7,
                    "top_p": 1,
                    "max_tokens": 4096,
                    "repetition_penalty": 1.2,
                },
            }
        )

        assert llm.temperature == 0.7
        assert llm.top_p == 1
        assert llm.max_tokens == 4096
        assert not hasattr(llm, "repetition_penalty")

    def test_load_default_language_model_should_use_expected_defaults(self, monkeypatch):
        from internal.model.resource_pool_entity import ModelKeyConfig, ResourcePoolConfig
        from internal.model.model_provider_entity import ModelProviderConfig

        class _OneResultQuery:
            def __init__(self, result):
                self._result = result

            def filter(self, *_args, **_kwargs):
                return self

            def filter_by(self, *_args, **_kwargs):
                return self

            def order_by(self, *_args, **_kwargs):
                return self

            def first(self):
                return self._result

            def all(self):
                return [self._result] if self._result is not None else []

            def one_or_none(self):
                return self._result

        class _DefaultModelSession:
            def __init__(self, model, provider_record, key_record):
                self._model = model
                self._provider_record = provider_record
                self._key_record = key_record

            def query(self, model_class):
                if model_class is ResourcePoolConfig:
                    return _OneResultQuery(self._model)
                if model_class is ModelProviderConfig:
                    return _OneResultQuery(self._provider_record)
                return _OneResultQuery(self._key_record)

        model = SimpleNamespace(
            provider="openai",
            model_name="gpt-4o-mini",
            compatible_api="openai",
            model_type="chat",
            max_output_tokens=8192,
            features=[ModelFeature.TOOL_CALL.value],
            metadata={"ctx": 8192},
        )
        provider_record = SimpleNamespace(default_base_url="https://api.example.com")
        key_record = SimpleNamespace(key_value_encrypted="not-a-real-token")

        service = LanguageModelService(
            db=SimpleNamespace(session=_DefaultModelSession(model, provider_record, key_record)),
            language_model_manager=SimpleNamespace(),
        )
        monkeypatch.setattr(service, "_try_resolve_pool_llm", lambda *_args, **_kwargs: None)
        monkeypatch.setattr(
            "internal.core.language_model.model_class_registry.ModelClassRegistry.resolve",
            lambda _compatible_api, _model_type: (lambda **kwargs: SimpleNamespace(**kwargs)),
        )

        llm = service.load_default_language_model()

        # 默认模型注入 temperature=1，输出上限取模型池配置 max_output_tokens
        assert llm.temperature == 1
        assert llm.max_tokens == 8192
        assert llm.features == [ModelFeature.TOOL_CALL.value]
        assert llm.metadata.get("ctx") == 8192

    def test_describe_runtime_capabilities_should_report_native_image_input(self, monkeypatch):
        image_model_entity = SimpleNamespace(
            model_type="chat",
            attributes={"model": "gpt-4o-mini"},
            features=[ModelFeature.TOOL_CALL.value, ModelFeature.IMAGE_INPUT.value],
            metadata={},
        )
        service = _build_runtime_service(
            model_entity=image_model_entity,
            model_class_factory=lambda **kwargs: SimpleNamespace(**kwargs),
            monkeypatch=monkeypatch,
        )

        capabilities = service.describe_runtime_capabilities(
            {"provider": "openai", "model": "gpt-4o-mini"},
            entrypoint=LanguageModelService.ENTRYPOINT_WEB_APP,
        )

        assert capabilities["image_input"]["enabled"] is True
        assert capabilities["image_input"]["via_fallback"] is False
        assert capabilities["effective_model"]["model"] == "gpt-4o-mini"
        assert capabilities["image_output"]["enabled"] is True
        assert capabilities["artifact_output"]["enabled"] is True

    def test_resolve_runtime_language_model_should_auto_upgrade_to_vision_fallback(self, monkeypatch):
        model_entities = {
            ("deepseek", "deepseek-chat"): SimpleNamespace(
                model_type="chat",
                attributes={"model": "deepseek-chat"},
                features=[ModelFeature.TOOL_CALL.value],
                metadata={},
            ),
            ("openai", "gpt-4o-mini"): SimpleNamespace(
                model_type="chat",
                attributes={"model": "gpt-4o-mini"},
                features=[ModelFeature.TOOL_CALL.value, ModelFeature.IMAGE_INPUT.value],
                metadata={},
            ),
        }

        manager = SimpleNamespace(
            get_or_load_provider=lambda _name: SimpleNamespace(name=_name),
            get_or_load_model_entity=lambda provider_name, model_name: model_entities.get(
                (provider_name, model_name)
            ),
        )
        service = _build_service(manager=manager)
        monkeypatch.setattr(
            "internal.core.language_model.model_class_registry.ModelClassRegistry.resolve",
            lambda _compatible_api, _model_type: (lambda **kwargs: SimpleNamespace(**kwargs)),
        )
        monkeypatch.setattr(service, "_try_load_key_overrides_for_config", lambda _config: None)
        monkeypatch.setattr(
            LanguageModelService,
            "get_default_model_config",
            classmethod(lambda cls: {"provider": "default", "model": "default-model"}),
        )
        # admin 全局控制配置是唯一权威：策略与兜底模型均来自 admin
        monkeypatch.setattr(
            "internal.service.language_model_service._global_control_config",
            lambda section: {
                "image_request_policy": {"policy": "auto_upgrade"},
                "vision_fallback": {"provider": "openai", "model": "gpt-4o-mini"},
            }.get(section, {}),
        )

        resolution = service.resolve_runtime_language_model(
            {"provider": "deepseek", "model": "deepseek-chat"},
            image_urls=["https://example.com/cat.png"],
            entrypoint=LanguageModelService.ENTRYPOINT_WEB_APP,
        )

        assert resolution.llm.model == "gpt-4o-mini"
        assert resolution.resolution_action == "auto_upgrade"
        assert resolution.capabilities["image_input"]["via_fallback"] is True

    def test_admin_image_policy_should_override_env(self, monkeypatch):
        """admin 策略优先于环境变量（历史缺陷：env 默认值 strict 一直压住 admin 配置）。"""
        service = _build_service(manager=SimpleNamespace())
        monkeypatch.setattr(
            "internal.service.language_model_service._global_control_config",
            lambda section: {"policy": "auto_upgrade"} if section == "image_request_policy" else {},
        )
        monkeypatch.setattr(
            service,
            "_get_config_value",
            lambda key, default=None: "strict" if key == "IMAGE_REQUEST_POLICY" else default,
        )

        assert (
            service._resolve_image_request_policy()
            == LanguageModelService.IMAGE_REQUEST_POLICY_AUTO_UPGRADE
        )

    def test_env_image_policy_used_only_when_admin_missing(self, monkeypatch):
        """admin 未配置时环境变量作首启兜底生效。"""
        service = _build_service(manager=SimpleNamespace())
        monkeypatch.setattr(
            "internal.service.language_model_service._global_control_config",
            lambda _section: {},
        )
        monkeypatch.setattr(
            service,
            "_get_config_value",
            lambda key, default=None: "auto_upgrade" if key == "IMAGE_REQUEST_POLICY" else default,
        )

        assert (
            service._resolve_image_request_policy()
            == LanguageModelService.IMAGE_REQUEST_POLICY_AUTO_UPGRADE
        )

    def test_resolve_runtime_language_model_should_raise_when_image_input_not_supported(self, monkeypatch):
        text_model_entity = SimpleNamespace(
            model_type="chat",
            attributes={"model": "deepseek-chat"},
            features=[ModelFeature.TOOL_CALL.value],
            metadata={},
        )
        service = _build_runtime_service(
            model_entity=text_model_entity,
            model_class_factory=lambda **kwargs: SimpleNamespace(**kwargs),
            monkeypatch=monkeypatch,
        )
        monkeypatch.setattr(service, "_get_config_value", lambda _key, default=None: default)
        # 显式声明前提：strict 策略下拒绝图片。不 mock 时该方法会回落到真实 DB 的
        # admin 配置（image_request_policy）——环境把 policy 调成 auto_upgrade 后
        # 本用例会静默换分支而误红（2026-10-11 实测踩到）。
        monkeypatch.setattr(
            service,
            "_resolve_image_request_policy",
            lambda: LanguageModelService.IMAGE_REQUEST_POLICY_STRICT,
        )

        with pytest.raises(ValidateErrorException) as exc:
            service.resolve_runtime_language_model(
                {"provider": "deepseek", "model": "deepseek-chat"},
                image_urls=["https://example.com/cat.png"],
                entrypoint=LanguageModelService.ENTRYPOINT_WEB_APP,
            )

        assert exc.value.data["image_input"]["reason_code"] == "IMAGE_INPUT_UNSUPPORTED"

    def test_load_language_model_should_fallback_to_default_model_for_retryable_text_errors(self, monkeypatch):
        model_entity = SimpleNamespace(
            model_type="chat",
            attributes={"model": "gpt-4o-mini", "temperature": 0.5},
            parameters=[],
            features=[ModelFeature.TOOL_CALL.value],
            metadata={"ctx": 8192},
        )

        service = _build_runtime_service(
            model_entity=model_entity,
            model_class_factory=lambda **kwargs: _RuntimeFallbackFakeLLM(
                **kwargs,
                fail_invoke_error=_RetryableRuntimeError("gateway timeout"),
                return_value="primary-result",
            ),
            monkeypatch=monkeypatch,
        )
        fallback_calls = []
        monkeypatch.setattr(
            service,
            "load_default_language_model",
            lambda: fallback_calls.append(1) or _RuntimeFallbackFakeLLM(
                model="deepseek-chat",
                return_value="fallback-result",
            ),
        )

        llm = service.load_language_model(
            {
                "provider": "openai",
                "model": "gpt-4o-mini",
                "parameters": {},
            }
        )

        assert llm.model == "gpt-4o-mini"
        assert llm.features == [ModelFeature.TOOL_CALL.value]
        assert llm.metadata.get("ctx") == 8192
        assert llm.invoke("hello") == "fallback-result"
        assert fallback_calls == [1]

    def test_load_language_model_should_keep_runtime_fallback_after_structured_binding(self, monkeypatch):
        model_entity = SimpleNamespace(
            model_type="chat",
            attributes={"model": "gpt-4o-mini"},
            parameters=[],
            features=[ModelFeature.TOOL_CALL.value],
            metadata={},
        )
        provider = SimpleNamespace(
            get_model_entity=lambda _name: model_entity,
            get_model_class=lambda _type: (
                lambda **kwargs: _RuntimeFallbackFakeLLM(
                    **kwargs,
                    fail_invoke_error=_RetryableRuntimeError("gateway timeout"),
                    return_value="primary-result",
                )
            ),
        )
        service = _build_service(manager=SimpleNamespace(get_provider=lambda _name: provider))
        monkeypatch.setattr(
            service,
            "load_default_language_model",
            lambda: _RuntimeFallbackFakeLLM(
                model="deepseek-chat",
                return_value="fallback-result",
            ),
        )

        llm = service.load_language_model(
            {
                "provider": "openai",
                "model": "gpt-4o-mini",
                "parameters": {},
            }
        )
        structured_llm = llm.with_structured_output(SimpleNamespace(name="Schema"))

        assert structured_llm.invoke("hello") == "fallback-result"

    def test_resolve_runtime_language_model_should_fallback_to_default_model_for_retryable_text_stream_errors(self, monkeypatch):
        model_entity = SimpleNamespace(
            model_type="chat",
            attributes={"model": "gpt-4o-mini"},
            parameters=[],
            features=[ModelFeature.TOOL_CALL.value],
            metadata={},
        )
        service = _build_runtime_service(
            model_entity=model_entity,
            model_class_factory=lambda **kwargs: _RuntimeFallbackFakeLLM(
                **kwargs,
                fail_stream_error=_RetryableRuntimeError("gateway timeout"),
            ),
            monkeypatch=monkeypatch,
        )
        fallback_calls = []
        monkeypatch.setattr(
            service,
            "load_default_language_model",
            lambda: fallback_calls.append(1) or _RuntimeFallbackFakeLLM(
                model="deepseek-chat",
                stream_chunks=["fallback-a", "fallback-b"],
            ),
        )

        resolution = service.resolve_runtime_language_model(
            {"provider": "openai", "model": "gpt-4o-mini"},
            image_urls=[],
            entrypoint=LanguageModelService.ENTRYPOINT_WEB_APP,
        )

        assert list(resolution.llm.stream("hello")) == ["fallback-a", "fallback-b"]
        assert fallback_calls == [1]

    def test_load_language_model_should_not_fallback_for_image_inputs(self, monkeypatch):
        model_entity = SimpleNamespace(
            model_type="chat",
            attributes={"model": "gpt-4o-mini"},
            parameters=[],
            features=[ModelFeature.TOOL_CALL.value],
            metadata={},
        )
        service = _build_runtime_service(
            model_entity=model_entity,
            model_class_factory=lambda **kwargs: _RuntimeFallbackFakeLLM(
                **kwargs,
                fail_invoke_error=_RetryableRuntimeError("gateway timeout"),
            ),
            monkeypatch=monkeypatch,
        )
        fallback_calls = []
        monkeypatch.setattr(
            service,
            "load_default_language_model",
            lambda: fallback_calls.append(1) or _RuntimeFallbackFakeLLM(
                model="deepseek-chat",
                return_value="fallback-result",
            ),
        )

        llm = service.load_language_model(
            {
                "provider": "openai",
                "model": "gpt-4o-mini",
                "parameters": {},
            }
        )

        with pytest.raises(_RetryableRuntimeError):
            llm.invoke([
                HumanMessage(
                    content=[
                        {"type": "text", "text": "hello"},
                        {"type": "image_url", "image_url": {"url": "https://example.com/cat.png"}},
                    ]
                )
            ])

        assert fallback_calls == []

    def test_load_language_model_should_not_fallback_for_non_retryable_errors(self, monkeypatch):
        model_entity = SimpleNamespace(
            model_type="chat",
            attributes={"model": "gpt-4o-mini"},
            parameters=[],
            features=[ModelFeature.TOOL_CALL.value],
            metadata={},
        )
        service = _build_runtime_service(
            model_entity=model_entity,
            model_class_factory=lambda **kwargs: _RuntimeFallbackFakeLLM(
                **kwargs,
                fail_invoke_error=_NonRetryableRuntimeError("bad request"),
            ),
            monkeypatch=monkeypatch,
        )
        fallback_calls = []
        monkeypatch.setattr(
            service,
            "load_default_language_model",
            lambda: fallback_calls.append(1) or _RuntimeFallbackFakeLLM(
                model="deepseek-chat",
                return_value="fallback-result",
            ),
        )

        llm = service.load_language_model(
            {
                "provider": "openai",
                "model": "gpt-4o-mini",
                "parameters": {},
            }
        )

        with pytest.raises(_NonRetryableRuntimeError):
            llm.invoke("hello")

        assert fallback_calls == []


class TestRuntimeFallbackCandidateRotation:
    """同档同类型候选模型轮换：重连耗尽后先换候选，候选全失败才回退默认。"""

    @staticmethod
    def _build_proxy(
        *,
        fail_primary: bool = True,
        candidate_fail: bool = False,
        fallback_value: str = "fallback-result",
        primary_value: str = "primary-result",
        retry_attempts: int = 5,
        candidate_count: int = 1,
    ):
        primary = _RuntimeFallbackFakeLLM(
            model="model-a",
            return_value=primary_value,
            fail_invoke_error=_RetryableRuntimeError("upstream 500") if fail_primary else None,
        )
        candidates = []
        for i in range(candidate_count):
            candidates.append(
                _RuntimeFallbackFakeLLM(
                    model=f"candidate-{i}",
                    return_value=f"candidate-result-{i}",
                    fail_invoke_error=_RetryableRuntimeError("candidate down") if candidate_fail else None,
                )
            )
        fallback = _RuntimeFallbackFakeLLM(model="default-model", return_value=fallback_value)
        proxy = RuntimeFallbackLanguageModelProxy.from_model(
            primary,
            fallback_loader=lambda: fallback,
            requested_model_config={"provider": "p", "model": "model-a"},
            runtime_fallback_enabled=True,
            retry_attempts=retry_attempts,
        )
        # 注入「已实例化」的候选（loader 直接返回现成实例）
        object.__setattr__(proxy, "_candidate_loader", lambda: candidates)
        object.__setattr__(proxy, "_candidate_models", [])
        return proxy, primary, candidates, fallback

    def test_primary_fails_retry_then_candidate_succeeds(self):
        proxy, primary, candidates, fallback = self._build_proxy()
        # 成功候选会被「粘性提升」为主模型；先记录原始主模型（软超时克隆体）
        actual_primary = object.__getattribute__(proxy, "_primary_model")
        result = proxy.invoke("hello")
        assert result == "candidate-result-0"
        # 主模型应被重连 retry_attempts 次
        assert len(actual_primary.invoke_inputs) == 5
        # 候选被调用，默认兜底未被调用
        assert len(candidates[0].invoke_inputs) == 1
        assert len(fallback.invoke_inputs) == 0
        # 成功后粘性切换：第二次调用不再撞原主模型
        assert proxy.invoke("hello-again") == "candidate-result-0"
        assert len(actual_primary.invoke_inputs) == 5
        promoted = object.__getattribute__(proxy, "_primary_model")
        assert promoted is not actual_primary
        # 提升后的克隆体从第二次调用开始计数（候选首次成功发生在提升前）
        assert len(promoted.invoke_inputs) == 1

    def test_primary_and_candidates_all_fail_then_fallback(self):
        proxy, primary, candidates, fallback = self._build_proxy(
            candidate_fail=True,
            candidate_count=2,
        )
        actual_primary = object.__getattribute__(proxy, "_primary_model")
        result = proxy.invoke("hello")
        assert result == "fallback-result"
        assert len(actual_primary.invoke_inputs) == 5
        # 两个候选各被尝试一次
        assert len(candidates[0].invoke_inputs) == 1
        assert len(candidates[1].invoke_inputs) == 1
        assert len(fallback.invoke_inputs) == 1

    def test_primary_succeeds_without_any_fallback(self):
        proxy, primary, candidates, fallback = self._build_proxy(fail_primary=False)
        result = proxy.invoke("hello")
        assert result == "primary-result"
        actual_primary = object.__getattribute__(proxy, "_primary_model")
        assert len(actual_primary.invoke_inputs) == 1
        assert len(candidates[0].invoke_inputs) == 0
        assert len(fallback.invoke_inputs) == 0

    def test_stream_retries_then_candidate_succeeds(self):
        primary = _RuntimeFallbackFakeLLM(
            model="model-a",
            stream_chunks=["chunk-primary"],
            fail_stream_error=_RetryableRuntimeError("upstream 500"),
        )
        candidate = _RuntimeFallbackFakeLLM(model="candidate-0", stream_chunks=["chunk-candidate"])
        fallback = _RuntimeFallbackFakeLLM(model="default-model", stream_chunks=["chunk-fallback"])
        proxy = RuntimeFallbackLanguageModelProxy.from_model(
            primary,
            fallback_loader=lambda: fallback,
            requested_model_config={"provider": "p", "model": "model-a"},
            runtime_fallback_enabled=True,
            retry_attempts=5,
        )
        object.__setattr__(proxy, "_candidate_loader", lambda: [candidate])
        object.__setattr__(proxy, "_candidate_models", [])

        actual_primary = object.__getattribute__(proxy, "_primary_model")
        chunks = list(proxy.stream("hello"))
        assert chunks == ["chunk-candidate"]
        assert len(actual_primary.stream_inputs) == 5
        assert len(candidate.stream_inputs) == 1
        assert len(fallback.stream_inputs) == 0

    def test_stream_yielded_chunk_then_failure_does_not_switch_model(self):
        """已产出 chunk 后失败不应切换模型（避免重复计费/重复推送）。"""
        primary = _RuntimeFallbackFakeLLM(model="model-a", stream_chunks=["partial-ok"])
        # 让流产出第一个 chunk 后在第二次迭代抛错：通过自定义流式行为模拟
        class _FailingAfterChunk:
            def __init__(self):
                self.model = "model-a"
                self.yielded = False

            def stream(self, _input_value, *args, **kwargs):
                yield "partial-ok"
                raise _RetryableRuntimeError("mid-stream disconnect")

        primary_failing = _FailingAfterChunk()
        candidate = _RuntimeFallbackFakeLLM(model="candidate-0", stream_chunks=["candidate-ok"])
        fallback = _RuntimeFallbackFakeLLM(model="default-model", stream_chunks=["fallback-ok"])
        proxy = RuntimeFallbackLanguageModelProxy.from_model(
            primary_failing,
            fallback_loader=lambda: fallback,
            requested_model_config={"provider": "p", "model": "model-a"},
            runtime_fallback_enabled=True,
            retry_attempts=5,
        )
        object.__setattr__(proxy, "_candidate_loader", lambda: [candidate])
        object.__setattr__(proxy, "_candidate_models", [])

        with pytest.raises(_RetryableRuntimeError):
            list(proxy.stream("hello"))
        assert len(candidate.stream_inputs) == 0
        assert len(fallback.stream_inputs) == 0


class TestRuntimeFallbackAuthFailover:
    """鉴权/Key 失效类错误必须快速转移，且 Key 池/候选链/观测全部生效。"""

    @staticmethod
    def _build_proxy(
        *,
        primary_error: Exception | None,
        candidate_error: Exception | None = None,
        key_variant_error: Exception | None = None,
        fallback_error: Exception | None = None,
        with_key_variant: bool = False,
        with_candidate: bool = True,
        reporter=None,
    ):
        primary = _RuntimeFallbackFakeLLM(
            model="opencode-model",
            fail_invoke_error=primary_error,
            return_value="primary-result",
        )
        key_variant = _RuntimeFallbackFakeLLM(
            model="opencode-model",
            return_value="key-variant-result",
            fail_invoke_error=key_variant_error,
        )
        candidate = _RuntimeFallbackFakeLLM(
            model="commandcode-model",
            return_value="candidate-result",
            fail_invoke_error=candidate_error,
        )
        fallback = _RuntimeFallbackFakeLLM(
            model="default-model",
            return_value="fallback-result",
            fail_invoke_error=fallback_error,
        )
        proxy = RuntimeFallbackLanguageModelProxy.from_model(
            primary,
            fallback_loader=lambda: fallback,
            requested_model_config={"provider": "opencode", "model": "opencode-model"},
            runtime_fallback_enabled=True,
            retry_attempts=5,
            key_variant_loader=(lambda: [key_variant]) if with_key_variant else None,
            failure_reporter=reporter,
            credential_key_id="key-primary",
        )
        object.__setattr__(
            proxy, "_candidate_loader", (lambda: [candidate]) if with_candidate else None
        )
        object.__setattr__(proxy, "_candidate_models", [])
        return proxy, primary, key_variant, candidate, fallback

    def test_auth_error_fails_fast_without_five_retries(self):
        proxy, primary, _key_variant, candidate, fallback = self._build_proxy(
            primary_error=_AuthenticationRuntimeError("api_key_expired")
        )
        actual_primary = object.__getattribute__(proxy, "_primary_model")
        result = proxy.invoke("hello")
        assert result == "candidate-result"
        assert len(actual_primary.invoke_inputs) == 1, "401 不应重试 5 次"
        assert len(candidate.invoke_inputs) == 1
        assert len(fallback.invoke_inputs) == 0

    def test_key_variant_rotated_before_model_candidate(self):
        proxy, _primary, key_variant, candidate, fallback = self._build_proxy(
            primary_error=_AuthenticationRuntimeError("api_key_expired"),
            with_key_variant=True,
        )
        result = proxy.invoke("hello")
        assert result == "key-variant-result"
        assert len(key_variant.invoke_inputs) == 1
        assert len(candidate.invoke_inputs) == 0
        assert len(fallback.invoke_inputs) == 0

    def test_failover_event_reported_with_attempt_details(self):
        events: list[dict] = []
        proxy, _primary, _key_variant, _candidate, _fallback = self._build_proxy(
            primary_error=_AuthenticationRuntimeError("api_key_expired"),
            reporter=events.append,
        )
        assert proxy.invoke("hello") == "candidate-result"
        assert len(events) == 1
        event = events[0]
        assert event["outcome"] == "recovered"
        assert event["requested"] == {"provider": "opencode", "model": "opencode-model"}
        assert event["effective"]["model"] == "commandcode-model"
        assert event["attempts"][0]["status_code"] == 401
        assert event["attempts"][0]["error_type"] == "_AuthenticationRuntimeError"
        assert event["attempts"][0]["immediate"] is True
        assert event["attempts"][0]["retries"] == 1
        # 主模型是代理内部裸 LLM：必须仍能记录请求模型与 Key（熔断依据）
        assert event["attempts"][0]["provider"] == "opencode"
        assert event["attempts"][0]["model"] == "opencode-model"
        assert event["attempts"][0]["key_id"] == "key-primary"

    def test_all_fail_reports_failed_outcome(self):
        events: list[dict] = []
        proxy, _primary, _key_variant, _candidate, _fallback = self._build_proxy(
            primary_error=_AuthenticationRuntimeError("api_key_expired"),
            candidate_error=_AuthenticationRuntimeError("model_not_found"),
            fallback_error=_AuthenticationRuntimeError("no available providers"),
            reporter=events.append,
        )
        with pytest.raises(_AuthenticationRuntimeError):
            proxy.invoke("hello")
        assert len(events) == 1
        assert events[0]["outcome"] == "failed"
        assert [a["error_type"] for a in events[0]["attempts"]] == [
            "_AuthenticationRuntimeError",
            "_AuthenticationRuntimeError",
            "_AuthenticationRuntimeError",
        ]

    def test_bind_tools_keeps_failover_after_promotion(self):
        proxy, _primary, _key_variant, _candidate, _fallback = self._build_proxy(
            primary_error=_AuthenticationRuntimeError("api_key_expired"),
        )
        assert proxy.invoke("hello") == "candidate-result"
        bound = proxy.bind_tools([])
        assert isinstance(bound, RuntimeFallbackLanguageModelProxy)
        assert object.__getattribute__(bound, "_runtime_fallback_enabled") is True
        assert bound.invoke("hello") == "candidate-result"

    def test_bind_tools_applies_transform_to_candidate_models(self):
        """故障转移到候选后，候选也必须带着同一套工具定义，不能退化成裸模型。"""
        proxy, _primary, _key_variant, _candidate, _fallback = self._build_proxy(
            primary_error=_AuthenticationRuntimeError("api_key_expired"),
        )
        bound = proxy.bind_tools(["tool-a"])
        loaded = object.__getattribute__(bound, "_candidate_loader")()
        assert loaded, "候选链不应为空"
        transformed_raw = object.__getattribute__(loaded[0], "_primary_model")
        assert transformed_raw.bound_tools == ["tool-a"]
        assert bound.invoke("hello") == "candidate-result"


class _NativeChunk:
    def __init__(self, content: str):
        self.choices = [
            SimpleNamespace(delta=SimpleNamespace(content=content, reasoning_content=None, tool_calls=None))
        ]
        self.usage = None


class _NativeFakeLLM:
    """模拟带原生 OpenAI client 的模型（直答执行器走这条路径）。"""

    def __init__(self, model: str, chunks: list[Any], error: Exception | None = None):
        self.model = model
        self.model_name = model
        self.features: list[Any] = []
        self.metadata: dict[str, Any] = {}
        self._chunks = chunks
        self._error = error
        self.create_calls: list[dict[str, Any]] = []
        self.client = SimpleNamespace(create=self._create)

    def _create(self, **kwargs):
        self.create_calls.append(kwargs)
        if self._error is not None:
            raise self._error
        return iter(self._chunks)


class TestRuntimeFallbackNativeStream:
    """直答原生 chunk 流式路径（保留 reasoning_content）也必须能故障转移。"""

    def test_primary_auth_error_switches_to_candidate_native_client(self):
        events: list[dict] = []
        primary = _NativeFakeLLM(
            "opencode-model", [], error=_AuthenticationRuntimeError("api_key_expired")
        )
        candidate = _NativeFakeLLM(
            "commandcode-model", [_NativeChunk("正"), _NativeChunk("常")]
        )
        proxy = RuntimeFallbackLanguageModelProxy.from_model(
            primary,
            fallback_loader=lambda: _NativeFakeLLM("default-model", [_NativeChunk("fallback")]),
            requested_model_config={"provider": "opencode", "model": "opencode-model"},
            runtime_fallback_enabled=True,
            retry_attempts=5,
            failure_reporter=events.append,
            credential_key_id="key-bad",
        )
        object.__setattr__(proxy, "_candidate_loader", lambda: [candidate])
        object.__setattr__(proxy, "_candidate_models", [])

        chunks = list(proxy.stream_openai_chunks([{"role": "user", "content": "hi"}]))
        assert [c.choices[0].delta.content for c in chunks] == ["正", "常"]
        assert len(primary.create_calls) == 1, "401 不应重试 5 次"
        assert len(candidate.create_calls) == 1
        assert events and events[0]["outcome"] == "recovered"
        assert events[0]["effective"]["model"] == "commandcode-model"


class TestModelFailoverObservability:
    """故障转移必须写 admin routing_log，并驱动 Key 池熔断/成功计数。"""

    def test_reporter_writes_routing_log_with_attempts_and_key_health(self, monkeypatch):
        from contextlib import contextmanager

        import internal.service.language_model_service as lms
        import internal.service.routing_log_service as routing_log_module
        import internal.service.runtime_model_pool_service as pool_module

        captured: dict = {}
        key_events: list[tuple] = []

        class _FakeRoutingLogService:
            def __init__(self, db=None):
                pass

            def record(self, **kwargs):
                captured.update(kwargs)

        class _FakePoolService:
            def __init__(self, db=None):
                pass

            def record_key_failure(self, key_id, *, immediate=False):
                key_events.append(("failure", key_id, immediate))

            def record_key_success(self, key_id):
                key_events.append(("success", key_id, False))

        @contextmanager
        def _noop_app_context():
            yield

        monkeypatch.setattr(routing_log_module, "RoutingLogService", _FakeRoutingLogService)
        monkeypatch.setattr(pool_module, "RuntimeModelPoolService", _FakePoolService)
        monkeypatch.setattr(lms, "_ensure_app_context", _noop_app_context)

        from internal.service.model_failover_context import model_failover_scope

        service = LanguageModelService(db=SimpleNamespace(), language_model_manager=None)
        with model_failover_scope(
            account_id="3a163105-5340-46c5-8f85-56123d7109d0",
            message_id=None,
            invoke_from="diagnostic",
            entrypoint="direct_answer_native",
        ):
            service._report_model_failover({
                "outcome": "recovered",
                "requested": {"provider": "opencode", "model": "deepseek-v4.1-flash"},
                "effective": {
                    "provider": "commandcode",
                    "model": "deepseek/deepseek-v4.1-flash",
                    "key_id": "key-ok",
                },
                "attempts": [{
                    "stage": "primary",
                    "provider": "opencode",
                    "model": "deepseek-v4.1-flash",
                    "key_id": "key-bad",
                    "error_type": "AuthenticationError",
                    "status_code": 401,
                    "immediate": True,
                    "retries": 1,
                }],
                "latency_ms": 123,
            })

        assert captured["status"] == "fallback"
        assert captured["fallback_reason"] == "model_unavailable:AuthenticationError:401"
        assert captured["model_selection"]["model_id"] == "commandcode/deepseek/deepseek-v4.1-flash"
        assert captured["model_selection"]["requested"]["provider"] == "opencode"
        assert captured["model_selection"]["attempts"][0]["key_id"] == "key-bad"
        assert captured["key_usage"]["failed_key_ids"] == ["key-bad"]
        assert captured["key_usage"]["effective_key_id"] == "key-ok"
        assert captured["invoke_from"] == "diagnostic"
        assert ("failure", "key-bad", True) in key_events
        assert ("success", "key-ok", False) in key_events


class _AuthenticationRuntimeError(Exception):
    status_code = 401


class _InvalidKeyBadRequestError(Exception):
    status_code = 400

    def __init__(self, message: str):
        super().__init__(message)
        self.body = {"message": message}


class TestRuntimeErrorClassification:
    """错误分类：鉴权/模型不存在可转移，纯请求错误不转移。"""

    def test_authentication_error_is_retryable_and_immediate(self):
        from internal.service.language_model_service import (
            _is_immediate_failover_error,
            _is_retryable_runtime_error,
        )

        exc = _AuthenticationRuntimeError("api_key_expired")
        assert _is_retryable_runtime_error(exc) is True
        assert _is_immediate_failover_error(exc) is True

    def test_invalid_key_in_400_body_is_failover_eligible(self):
        from internal.service.language_model_service import (
            _is_immediate_failover_error,
            _is_retryable_runtime_error,
        )

        exc = _InvalidKeyBadRequestError("invalid_api_key: api key expired")
        assert _is_retryable_runtime_error(exc) is True
        assert _is_immediate_failover_error(exc) is True

    def test_generic_bad_request_stays_non_retryable(self):
        from internal.service.language_model_service import (
            _is_immediate_failover_error,
            _is_retryable_runtime_error,
        )

        exc = _InvalidKeyBadRequestError("tool schema is invalid")
        assert _is_retryable_runtime_error(exc) is False
        assert _is_immediate_failover_error(exc) is False


class TestModelPriceReference:
    """同价位候选排序的售价参考值。"""

    def test_token_pricing_uses_input_output_split(self):
        model = SimpleNamespace(
            pricing_mode="token",
            input_price_per_1k_tokens=1.0,
            output_price_per_1k_tokens=2.0,
            price_per_1k_tokens=9.0,
        )
        assert LanguageModelService._model_price_reference(model) == 5.0

    def test_token_pricing_falls_back_to_legacy_price(self):
        model = SimpleNamespace(
            pricing_mode="token",
            input_price_per_1k_tokens=0,
            output_price_per_1k_tokens=0,
            price_per_1k_tokens=3.5,
        )
        assert LanguageModelService._model_price_reference(model) == 3.5

    def test_per_call_pricing_uses_price_per_call(self):
        model = SimpleNamespace(
            pricing_mode="per_call",
            price_per_call=0.02,
            input_price_per_1k_tokens=1.0,
            output_price_per_1k_tokens=2.0,
        )
        assert LanguageModelService._model_price_reference(model) == 0.02


class TestRuntimeFallbackConfigRead:
    """runtime_fallback 配置读取：admin 全局控制配置优先、env 兜底、默认值保底。"""

    @staticmethod
    def _stub_injector(monkeypatch, cfg):
        from app.http import module

        # cfg 为 runtime_fallback section 的扁平 dict（如 {"enabled": True, "retry_attempts": 9}），
        # 与新 global_control_config 单行 JSONB 结构一致。
        service = SimpleNamespace(get_config=lambda _section: dict(cfg or {}))
        monkeypatch.setattr(
            module,
            "injector",
            SimpleNamespace(get=lambda _cls: service),
        )

    def test_retry_attempts_should_prefer_admin_config(self, monkeypatch):
        from internal.service import language_model_service as lms

        self._stub_injector(monkeypatch, {"enabled": True, "retry_attempts": 9})
        monkeypatch.delenv("RUNTIME_FALLBACK_RETRY_ATTEMPTS", raising=False)
        assert lms._runtime_retry_attempts() == 9

    def test_retry_attempts_should_fallback_to_env_when_admin_empty(self, monkeypatch):
        from internal.service import language_model_service as lms

        self._stub_injector(monkeypatch, {"enabled": True})
        monkeypatch.setenv("RUNTIME_FALLBACK_RETRY_ATTEMPTS", "7")
        assert lms._runtime_retry_attempts() == 7

    def test_retry_attempts_should_ignore_invalid_admin_value(self, monkeypatch):
        from internal.service import language_model_service as lms

        self._stub_injector(monkeypatch, {"enabled": True, "retry_attempts": "abc"})
        monkeypatch.delenv("RUNTIME_FALLBACK_RETRY_ATTEMPTS", raising=False)
        assert lms._runtime_retry_attempts() == 5

    def test_retry_attempts_should_default_to_five(self, monkeypatch):
        from internal.service import language_model_service as lms

        self._stub_injector(monkeypatch, None)
        monkeypatch.delenv("RUNTIME_FALLBACK_RETRY_ATTEMPTS", raising=False)
        assert lms._runtime_retry_attempts() == 5

    def test_candidate_enabled_should_follow_admin_switch(self, monkeypatch):
        from internal.service import language_model_service as lms

        service = LanguageModelService(db=SimpleNamespace(), language_model_manager=SimpleNamespace())
        self._stub_injector(monkeypatch, {"enabled": False, "retry_attempts": 5})
        monkeypatch.delenv("RUNTIME_FALLBACK_ENABLE_POOL_CANDIDATES", raising=False)
        assert service._runtime_fallback_candidate_enabled() is False

        self._stub_injector(monkeypatch, {"enabled": True, "retry_attempts": 5})
        assert service._runtime_fallback_candidate_enabled() is True

    def test_candidate_enabled_should_fallback_to_env_when_admin_missing(self, monkeypatch):
        from internal.service import language_model_service as lms

        service = LanguageModelService(db=SimpleNamespace(), language_model_manager=SimpleNamespace())
        self._stub_injector(monkeypatch, None)
        monkeypatch.setenv("RUNTIME_FALLBACK_ENABLE_POOL_CANDIDATES", "off")
        assert service._runtime_fallback_candidate_enabled() is False
        monkeypatch.setenv("RUNTIME_FALLBACK_ENABLE_POOL_CANDIDATES", "1")
        assert service._runtime_fallback_candidate_enabled() is True

    def test_candidate_enabled_should_default_to_true(self, monkeypatch):
        from internal.service import language_model_service as lms

        service = LanguageModelService(db=SimpleNamespace(), language_model_manager=SimpleNamespace())
        self._stub_injector(monkeypatch, None)
        monkeypatch.delenv("RUNTIME_FALLBACK_ENABLE_POOL_CANDIDATES", raising=False)
        assert service._runtime_fallback_candidate_enabled() is True


# ── 代理模型的生成参数下沉（2026-10-14 实测：公开 Agent 二次筛选整条失败） ──
#
# 背景：调用方写 `if hasattr(llm, "temperature"): llm.temperature = 0`——代理是 pydantic
# 模型，包装对象的 __getattr__ 对配置键返回 None 使 hasattr 为 True，赋值却抛
# "RuntimeFallbackLanguageModelProxy object has no field temperature"，
# 于是「公开Agent二次筛选」每次都失败（日志 ERROR + 路由退化为不过滤）。


class TestApplyTemperatureOnProxy:
    def _proxy(self) -> RuntimeFallbackLanguageModelProxy:
        inner = ChatOpenAI(model="gpt-4o-mini", api_key="test-key", temperature=0.7)
        return RuntimeFallbackLanguageModelProxy.from_model(
            inner,
            fallback_loader=lambda: inner,
            requested_model_config={},
            runtime_fallback_enabled=False,
        )

    def test_apply_temperature_sinks_to_wrapped_model(self):
        proxy = self._proxy()
        proxy.apply_temperature(0)
        assert getattr(proxy._primary_model, "temperature") == 0

    def test_direct_assignment_still_raises_so_callers_must_not_do_it(self):
        """守卫历史写法：hasattr 为 True 但直接赋值必抛——调用方不得再用 hasattr 判断。"""
        proxy = self._proxy()
        assert hasattr(proxy, "temperature") is True
        with pytest.raises(ValueError):
            proxy.temperature = 0

    def test_apply_temperature_is_safe_when_inner_lacks_field(self):
        class _Bare:
            pass

        proxy = RuntimeFallbackLanguageModelProxy.from_model(
            _Bare(),
            fallback_loader=lambda: _Bare(),
            requested_model_config={},
            runtime_fallback_enabled=False,
        )
        proxy.apply_temperature(0)  # 不抛即可


def test_model_failure_cooldown_should_expire():
    from internal.service.language_model_service import (
        _is_model_in_cooldown,
        _mark_model_failure_cooldown,
        _model_failure_until,
    )

    _model_failure_until.pop("model-cooldown-test", None)
    assert _is_model_in_cooldown("model-cooldown-test") is False

    _mark_model_failure_cooldown("model-cooldown-test")
    assert _is_model_in_cooldown("model-cooldown-test") is True

    # 手动把 deadline 拨到过去，验证过期后会清理
    _model_failure_until["model-cooldown-test"] = 0.0
    assert _is_model_in_cooldown("model-cooldown-test") is False
    assert "model-cooldown-test" not in _model_failure_until
