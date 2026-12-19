"""记忆召回纯函数缓存（查询理解 / 查询向量 / rerank 分数）的回归测试。

守住：
1. 三类缓存按模型/提示词/输入哈希隔离，命中不重复计算；
2. 模型或输入变化自然失配，不返回旧模型/旧内容结果；
3. Redis 不可用或抛异常时全部 fail-open 回落原始计算；
4. 不缓存最终记忆结果（删改记忆后检索新鲜度不变）。
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from internal.service.memory import recall_cache


class _FakePipeline:
    def __init__(self, redis):
        self._redis = redis
        self._ops: list[tuple[str, int, object]] = []

    def setex(self, key, ttl, value):
        self._ops.append((key, ttl, value))
        return self

    def execute(self):
        for key, ttl, value in self._ops:
            self._redis.data[key] = value
            self._redis.ttls[key] = ttl
        self._ops.clear()
        return [True] * len(self._ops)


class _FakeRedis:
    def __init__(self):
        self.data: dict[str, object] = {}
        self.ttls: dict[str, int] = {}

    def get(self, key):
        return self.data.get(key)

    def setex(self, key, ttl, value):
        self.data[key] = value
        self.ttls[key] = ttl
        return True

    def mget(self, keys):
        return [self.data.get(k) for k in keys]

    def pipeline(self, transaction=False):  # noqa: ARG002
        return _FakePipeline(self)

    def scan_iter(self, match=None):
        import fnmatch

        for key in list(self.data):
            if match is None or fnmatch.fnmatchcase(key, match):
                yield key

    def delete(self, *keys):
        n = 0
        for key in keys:
            if key in self.data:
                del self.data[key]
                n += 1
        return n


class _BoomRedis:
    def get(self, *a, **k):
        raise RuntimeError("redis down")

    def setex(self, *a, **k):
        raise RuntimeError("redis down")

    def mget(self, *a, **k):
        raise RuntimeError("redis down")


@pytest.fixture(autouse=True)
def _fresh_cache(monkeypatch):
    from internal.config.memory_settings import settings

    monkeypatch.setattr(settings.recall_cache, "enabled", True, raising=False)
    fake = _FakeRedis()
    monkeypatch.setattr(recall_cache, "_redis", lambda: fake)
    return fake


def test_query_understanding_cache_roundtrip_and_isolation(_fresh_cache):
    owner = "user-uuid-1"
    key_args = (
        owner,
        "跨语言翻译",
        "commandcode:deepseek:pool1",
        "prompt-hash",
        "原句",
    )
    assert recall_cache.get_query_understanding(*key_args) is None
    recall_cache.set_query_understanding(*key_args, value="中文查询")
    assert recall_cache.get_query_understanding(*key_args) == "中文查询"
    # 原句 / 提示词 / 模型 / 主体变化都必须 miss
    assert recall_cache.get_query_understanding(
        owner, "跨语言翻译", "commandcode:deepseek:pool1", "prompt-hash", "另一句"
    ) is None
    assert recall_cache.get_query_understanding(
        owner, "跨语言翻译", "commandcode:deepseek:pool1", "另一提示词", "原句"
    ) is None
    assert recall_cache.get_query_understanding(
        owner, "跨语言翻译", "other-model:pool2", "prompt-hash", "原句"
    ) is None
    assert recall_cache.get_query_understanding(
        "user-uuid-2", "跨语言翻译", "commandcode:deepseek:pool1", "prompt-hash", "原句"
    ) is None
    # 键含 owner 段供治理清理，但不落原始 query 明文
    assert any(f":{owner}:" in k for k in _fresh_cache.data)
    assert all("原句" not in k for k in _fresh_cache.data)
    # 主体清理只删该主体的键
    recall_cache.set_query_understanding(
        "user-uuid-2", "跨语言翻译", "m", "p", "o", value="他人查询"
    )
    assert recall_cache.purge_owner(owner) == 1
    assert recall_cache.get_query_understanding(*key_args) is None
    assert recall_cache.get_query_understanding(
        "user-uuid-2", "跨语言翻译", "m", "p", "o"
    ) == "他人查询"


def test_rerank_batch_scores_roundtrip_and_isolation(_fresh_cache):
    docs = ["d1", "d2", "d3"]
    model = "SiliconFlow:BAAI/bge-reranker-v2-m3:http://x"
    assert recall_cache.get_rerank_scores("owner1", model, "q", docs) is None
    recall_cache.set_rerank_scores("owner1", model, "q", docs, [0.8, 0.2, 0.1])
    assert recall_cache.get_rerank_scores("owner1", model, "q", docs) == pytest.approx(
        [0.8, 0.2, 0.1]
    )
    # query / 模型 / 文档 / 主体变化 → 全 miss
    assert recall_cache.get_rerank_scores("owner1", model, "q2", docs) is None
    assert recall_cache.get_rerank_scores("owner1", "other-model", "q", docs) is None
    assert recall_cache.get_rerank_scores("owner1", model, "q", ["d1", "d2-x", "d3"]) is None
    assert recall_cache.get_rerank_scores("owner2", model, "q", docs) is None
    # 坏值（长度/编码不匹配）按 miss 处理，不抛异常
    from internal.service.memory.recall_cache import _rerank_cache_key

    bad_key = _rerank_cache_key("owner1", model, "bad", docs)
    _fresh_cache.data[bad_key] = b"not-a-vector"
    assert recall_cache.get_rerank_scores("owner1", model, "bad", docs) is None


def test_cache_disabled_and_redis_failure_fail_open(monkeypatch):
    from internal.config.memory_settings import settings

    monkeypatch.setattr(settings.recall_cache, "enabled", False, raising=False)
    assert recall_cache.get_query_understanding("u", "t", "m", "p", "o") is None
    recall_cache.set_query_understanding("u", "t", "m", "p", "o", "v")  # no-op no raise
    assert recall_cache.get_rerank_scores("u", "m", "q", ["d"]) is None

    monkeypatch.setattr(settings.recall_cache, "enabled", True, raising=False)
    monkeypatch.setattr(recall_cache, "_redis", lambda: _BoomRedis())
    assert recall_cache.get_query_understanding("u", "t", "m", "p", "o") is None
    recall_cache.set_query_understanding("u", "t", "m", "p", "o", "v")
    assert recall_cache.get_rerank_scores("u", "m", "q", ["d"]) is None
    recall_cache.set_rerank_scores("u", "m", "q", ["d"], [0.5])
    assert recall_cache.purge_owner("u") == 0


def test_query_rewriter_uses_cache_only_for_real_model_signature(monkeypatch):
    from internal.config.memory_settings import settings
    from internal.service.memory.query_rewriter import MemoryQueryRewriter

    monkeypatch.setattr(settings.query_rewrite, "enabled", True, raising=False)
    monkeypatch.setattr(settings.query_rewrite, "timeout_seconds", 1.0, raising=False)
    MemoryQueryRewriter._inflight = 0

    class _SigModel:
        model_name = "test-model"
        _pool_model_id = "pool1"
        _requested_model_ref = {"provider": "p"}

    class _Msg:
        content = "补全后的查询"

    class _OkFuture:
        def result(self, timeout=None):  # noqa: ARG002
            return _Msg()

        def cancel(self):
            return False

    class _CountExecutor:
        def __init__(self):
            self.submits = 0

        def submit(self, *a, **k):
            self.submits += 1
            return _OkFuture()

    executor = _CountExecutor()
    monkeypatch.setattr(MemoryQueryRewriter, "_executor", executor)
    rw = MemoryQueryRewriter()
    rw._get_model = lambda: _SigModel()
    assert rw._complete("prompt-x", "原句", tag="改写", cache_scope="owner1") == "补全后的查询"
    assert rw._complete("prompt-x", "原句", tag="改写", cache_scope="owner1") == "补全后的查询"
    assert executor.submits == 1, "相同主体/模型/提示词/原句第二次应命中缓存"
    # 模型身份变化 → 新 key，必须重新调用
    class _SigModel2(_SigModel):
        model_name = "test-model-v2"

    rw._get_model = lambda: _SigModel2()
    rw._complete("prompt-x", "原句", tag="改写", cache_scope="owner1")
    assert executor.submits == 2
    # 主体变化 → 新 key，必须重新调用（不跨用户复用派生查询）
    rw._get_model = lambda: _SigModel()
    rw._complete("prompt-x", "原句", tag="改写", cache_scope="owner2")
    assert executor.submits == 3


def test_query_rewriter_fake_model_without_signature_bypasses_cache(monkeypatch):
    from internal.config.memory_settings import settings
    from internal.service.memory.query_rewriter import MemoryQueryRewriter

    monkeypatch.setattr(settings.query_rewrite, "enabled", True, raising=False)
    monkeypatch.setattr(settings.query_rewrite, "timeout_seconds", 1.0, raising=False)
    MemoryQueryRewriter._inflight = 0

    class _Msg:
        content = "补全后的查询"

    class _F:
        def result(self, timeout=None):  # noqa: ARG002
            return _Msg()

        def cancel(self):
            return False

    class _Ex:
        def __init__(self):
            self.submits = 0

        def submit(self, *a, **k):
            self.submits += 1
            return _F()

    ex = _Ex()
    monkeypatch.setattr(MemoryQueryRewriter, "_executor", ex)
    rw = MemoryQueryRewriter()
    rw._get_model = lambda: object()  # 测试 fake：无模型身份，必须跳过缓存
    assert rw._complete("prompt-y", "原句", tag="改写", cache_scope="owner1") == "补全后的查询"
    assert rw._complete("prompt-y", "原句", tag="改写", cache_scope="owner1") == "补全后的查询"
    assert ex.submits == 2


def test_retriever_reuses_existing_embedding_query_cache(monkeypatch):
    """查询向量必须复用 EmbeddingsService.embed_query_cached，不另建平行缓存。"""
    from internal.service.memory.retriever import MemoryRetriever

    class _Service:
        def __init__(self):
            self.embeddings = SimpleNamespace(model="BAAI/bge-m3")
            self.cache: dict[str, list[float]] = {}
            self.calls: list[str] = []
            self.underlying = 0

        def embed_query_cached(self, text):
            self.calls.append(text)
            if text not in self.cache:
                self.underlying += 1
                self.cache[text] = [0.1, 0.2, 0.3]
            vector = self.cache[text]
            return vector, len(vector)

    svc = _Service()
    r1 = MemoryRetriever(embeddings_service=svc)
    r2 = MemoryRetriever(embeddings_service=svc)
    assert r1._embed_query("相同问句") == pytest.approx([0.1, 0.2, 0.3])
    assert r2._embed_query("相同问句") == pytest.approx([0.1, 0.2, 0.3])
    assert svc.calls == ["相同问句", "相同问句"], "每个新 retriever 实例都应走既有缓存入口"
    assert svc.underlying == 1, "底层远程 embedding 只应计算一次（跨实例复用）"
    # 同一实例重复调用命中 L1 实例缓存，不再访问 service
    assert r1._embed_query("相同问句") == pytest.approx([0.1, 0.2, 0.3])
    assert svc.calls == ["相同问句", "相同问句"]


def test_retriever_embedding_falls_back_when_cached_interface_absent():
    from internal.service.memory.retriever import MemoryRetriever

    class _Emb:
        model = "BAAI/bge-m3"

        def __init__(self):
            self.calls = 0

        def embed_query(self, text):  # noqa: ARG002
            self.calls += 1
            return [0.4, 0.5]

    emb = _Emb()
    r = MemoryRetriever(embeddings_service=SimpleNamespace(embeddings=emb))
    assert r._embed_query("旧服务无缓存接口") == pytest.approx([0.4, 0.5])
    assert emb.calls == 1


def test_reranker_reuses_cached_scores_and_recomputes_changed_doc(monkeypatch):
    from internal.service.memory.reranker import MemoryReranker

    class _Item:
        def __init__(self, mid, content, score=0.5):
            self.memory_id = mid
            self.content = content
            self.score = score
            self.source = "hybrid"
            self.metadata = {}

    reranker = MemoryReranker(max_candidates=2, batch_size=0)
    monkeypatch.setattr(
        reranker,
        "_load_credentials",
        lambda: {
            "provider": "SiliconFlow",
            "model": "BAAI/bge-reranker-v2-m3",
            "base_url": "http://rerank.local",
            "api_key": "placeholder",
        },
    )
    score_calls: list[list[str]] = []

    def _fake_score(query, documents, creds):  # noqa: ARG001
        score_calls.append(list(documents))
        return {i: (0.9 if "target" in d else 0.1) for i, d in enumerate(documents)}

    monkeypatch.setattr(reranker, "_score_documents", _fake_score)

    first = reranker.rerank(
        "q", [_Item("1", "target doc"), _Item("2", "noise doc")], cache_scope="owner1"
    )
    assert [x.memory_id for x in first] == ["1", "2"]
    assert len(score_calls) == 1

    # 新对象同文档同 query：整批命中 score 缓存，不再调用远程 rerank
    second = reranker.rerank(
        "q", [_Item("1b", "target doc"), _Item("2b", "noise doc")], cache_scope="owner1"
    )
    assert [x.memory_id for x in second] == ["1b", "2b"]
    assert len(score_calls) == 1
    # 候选顺序抖动（同一批文档逆序）仍命中 canonical 缓存，分数按原 index 回填
    reordered = reranker.rerank(
        "q", [_Item("2d", "noise doc"), _Item("1d", "target doc")], cache_scope="owner1"
    )
    assert [x.memory_id for x in reordered] == ["1d", "2d"]
    assert len(score_calls) == 1
    # 不同主体不复用同一批候选分数
    reranker.rerank(
        "q", [_Item("3", "target doc"), _Item("4", "noise doc")], cache_scope="owner2"
    )
    assert len(score_calls) == 2

    # 一条文档内容变化：整批 cache key 失配，需要重排全部候选（结果按新分数排序）
    third = reranker.rerank(
        "q",
        [_Item("1c", "target doc changed"), _Item("2c", "noise doc")],
        cache_scope="owner1",
    )
    assert [x.memory_id for x in third] == ["1c", "2c"]
    assert len(score_calls) == 3
    assert len(score_calls[-1]) == 2
    # 无 cache_scope（测试/旧调用）直接走原始重排
    reranker.rerank("q", [_Item("5", "target doc"), _Item("6", "noise doc")])
    assert len(score_calls) == 4
