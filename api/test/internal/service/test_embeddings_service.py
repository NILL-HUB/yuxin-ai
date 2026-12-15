from contextlib import contextmanager
from datetime import datetime
from io import BytesIO
from types import SimpleNamespace
from uuid import uuid4
import json

import pytest
from werkzeug.datastructures import FileStorage

from internal.core.agent.entities.queue_entity import AgentThought, QueueEvent
from internal.entity.app_entity import DEFAULT_APP_CONFIG
from internal.entity.conversation_entity import InvokeFrom
from internal.entity.workflow_entity import WorkflowStatus
from internal.exception import FailException, NotFoundException
from internal.model import ApiTool, Message, Workflow
from internal.service.app_config_service import AppConfigService
from internal.service.assistant_agent_service import AssistantAgentService
from internal.service.cos_service import CosService
from internal.service.embeddings_service import EmbeddingsService
from internal.service.faiss_service import FaissService
from internal.service.upload_file_service import UploadFileService


@contextmanager
def _null_context():
    yield


class _QueryStub:
    def __init__(self, *, all_result=None):
        self._all_result = all_result if all_result is not None else []

    def filter(self, *_args, **_kwargs):
        return self

    def all(self):
        return self._all_result


class TestEmbeddingsService:
    def test_init_should_construct_store_embeddings_and_cache(self, monkeypatch):
        store = object()
        embeddings = object()
        cache_embeddings = object()

        monkeypatch.setattr("internal.service.embeddings_service.RedisStore", lambda client: store)
        monkeypatch.setattr("internal.service.embeddings_service.OpenAIEmbeddings", lambda **kwargs: embeddings)
        monkeypatch.setattr(
            "internal.service.embeddings_service.CacheBackedEmbeddings.from_bytes_store",
            staticmethod(lambda _embeddings, _store, namespace, key_encoder, **kwargs: cache_embeddings),
        )
        from internal.service.language_model_service import LanguageModelService
        monkeypatch.setattr(
            LanguageModelService,
            "get_provider_credentials",
            classmethod(lambda cls, provider=None, model_type=None: {
                "api_key": "test-key",
                "base_url": "https://api.example.com/v1",
                "model": "Qwen/Qwen3-Embedding-8B",
                "provider": "SiliconFlow",
            } if model_type == "embedding" else {}),
        )

        service = EmbeddingsService(redis=SimpleNamespace())

        assert service.embeddings is embeddings
        assert service.cache_backed_embeddings is cache_embeddings

    def test_calculate_token_count_should_use_tiktoken_encoder(self, monkeypatch):
        monkeypatch.setattr(
            "internal.service.embeddings_service.tiktoken.encoding_for_model",
            lambda _model: SimpleNamespace(encode=lambda text: list(text)),
        )

        assert EmbeddingsService.calculate_token_count("abcd") == 4


from redis import Redis as _RedisBase


class _RedisStub(_RedisBase):
    """isinstance(Redis) 校验通过但覆盖读写方法的测试替身（不建立真实连接）。"""

    def __init__(self):
        super().__init__(host="127.0.0.1", port=1)
        self.data = {}
        self.ttls = {}

    def get(self, key):
        return self.data.get(key)

    def setex(self, key, ttl, value):
        self.data[key] = value
        self.ttls[key] = ttl


class _EmbeddingsStub:
    def __init__(self, dimension=4):
        self.dimension = dimension
        self.query_calls = []
        self.document_calls = []

    def embed_query(self, text):
        self.query_calls.append(text)
        return [float(len(text)), 1.0, 2.0, 3.0][: self.dimension]

    def embed_documents(self, texts):
        self.document_calls.append(list(texts))
        return [[float(len(text)), 1.0, 2.0, 3.0][: self.dimension] for text in texts]


def _service_with_stub(redis=None, embeddings=None, dimension=4):
    service = EmbeddingsService(redis=redis or _RedisStub())
    stub = embeddings or _EmbeddingsStub(dimension)
    service.get_embeddings_for_model_id = lambda model_id: (stub, dimension)  # type: ignore[assignment]
    service._provider = "SiliconFlow"
    service._model = "BAAI/bge-m3"
    return service, stub


def test_embed_query_cached_hits_redis_and_reuses_vector():
    redis = _RedisStub()
    service, stub = _service_with_stub(redis=redis)

    first, dim = service.embed_query_cached("知识库向量缓存", None)
    second, dim2 = service.embed_query_cached("知识库向量缓存", None)

    assert dim == dim2 == 4
    assert first == second
    assert stub.query_calls == ["知识库向量缓存"]
    assert len(redis.data) == 1
    assert list(redis.ttls.values())[0] == 3600


def test_embed_query_cached_isolates_models_and_different_queries():
    redis = _RedisStub()
    service, stub = _service_with_stub(redis=redis)

    service.embed_query_cached("同一句话", "model-a")
    service.embed_query_cached("同一句话", "model-b")
    service.embed_query_cached("另一句话", "model-a")

    assert len(stub.query_calls) == 3
    assert len(redis.data) == 3


def test_embed_query_cached_falls_back_when_redis_fails():
    class _BrokenRedis(_RedisBase):
        def __init__(self):
            super().__init__(host="127.0.0.1", port=1)

        def get(self, key):
            raise RuntimeError("redis down")

        def setex(self, key, ttl, value):
            raise RuntimeError("redis down")

    service = EmbeddingsService(redis=_BrokenRedis())
    stub = _EmbeddingsStub()
    service.get_embeddings_for_model_id = lambda model_id: (stub, 4)  # type: ignore[assignment]
    service._provider = "SiliconFlow"
    service._model = "BAAI/bge-m3"

    vector, dim = service.embed_query_cached("q", None)

    assert dim == 4 and len(vector) == 4
    assert stub.query_calls == ["q"]


def test_embed_documents_with_model_batches_once():
    service, stub = _service_with_stub()

    vectors, dim = service.embed_documents_with_model(["a", "bb", "ccc"], "model-1")

    assert dim == 4
    assert len(vectors) == 3
    assert stub.document_calls == [["a", "bb", "ccc"]]
    assert stub.query_calls == []
