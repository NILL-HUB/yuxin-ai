"""单条记忆内的三路抽取并行化（2026-11-12）。

背景与实测：`_write_full` 串行执行三次**互不依赖**的 LLM 调用，
16 并发阶段剖析（`scripts/memory_eval/profile_write_stages.py`）显示：

| 阶段 | 平均 | 占比 |
|---|---|---|
| summary | 8.8s | 10.4% |
| entities | 26.4s | 31.1% |
| ledger（图+DB 写入） | 0.55s | 0.6% |
| anchor | 48.2s | 56.9% |

三者都只依赖原文 → 应并行。本测试固定三条不变量：

1. **结果不丢**：并行后 summary / entities / relations / anchors 与串行一一对应；
2. **互不拖累**：任一路抛异常只让该路退化为空值，其余两路照常；
3. **锚点单一权威**：`attach_precomputed` 与 `attach` 写同一份 metadata，
   不允许为并行再写第二套写入逻辑。
"""

from __future__ import annotations

import threading

import pytest


@pytest.fixture(autouse=True)
def _enable_anchors(monkeypatch):
    """本文件专测锚点并行路径：conftest 全局关了锚点，这里显式打开。"""
    from internal.config.memory_settings import settings

    monkeypatch.setattr(settings.anchor, "enabled", True, raising=False)


class _FakeExtractor:
    """三路抽取的替身：每路返回可识别的哨兵值，并记录调用线程。"""

    def __init__(self, summary="摘要要点", entities=None, relations=None, boom=None):
        self._summary = summary
        self._entities = entities if entities is not None else [{"name": "空气炸锅"}]
        self._relations = relations if relations is not None else [{"subject": "我", "relation": "用", "object": "空气炸锅"}]
        self._boom = boom or set()
        self.threads: dict[str, int] = {}

    def generate_summary(self, text):
        self.threads["summary"] = threading.get_ident()
        if "summary" in self._boom:
            raise RuntimeError("summary boom")
        return self._summary

    def extract_entities_and_relations(self, text, max_entities=None):
        self.threads["entities"] = threading.get_ident()
        self.last_max_entities = max_entities
        if "entities" in self._boom:
            raise RuntimeError("entities boom")
        return list(self._entities), list(self._relations)


class _FakeAnchor:
    """锚点服务替身：extract 记录调用线程，attach_precomputed 记录写入。"""

    def __init__(self, anchors=None, boom=False):
        self._anchors = anchors or {
            "aliases": ["做饭", "晚饭"],
            "memory_point": "空气炸锅处理鸡胸肉",
            "questions": ["我晚饭吃什么"],
        }
        self._boom = boom
        self.extract_threads: list[int] = []
        self.attached: list[tuple] = []

    def extract(self, text):
        self.extract_threads.append(threading.get_ident())
        if self._boom:
            raise RuntimeError("anchor boom")
        return dict(self._anchors)

    def attach_precomputed(self, memory_id, owner_key, anchors):
        self.attached.append((memory_id, owner_key, anchors))
        return anchors

    def attach(self, memory_id, owner_key, text):
        anchors = self.extract(text)
        return self.attach_precomputed(memory_id, owner_key, anchors)


def _service(extractor, anchor):
    """短路构造：只装配并行抽取所需的两个依赖。"""
    from internal.service.memory.memory_write_service import MemoryWriteService

    svc = MemoryWriteService.__new__(MemoryWriteService)
    svc.entity_extractor = extractor
    return svc


def test_parallel_extract_returns_three_channels(monkeypatch):
    """三路都拿到结果，且 max_entities 透传给实体抽取。"""
    import internal.service.memory.memory_anchor_service as anchor_mod

    fake_anchor = _FakeAnchor()
    monkeypatch.setattr(anchor_mod, "MemoryAnchorService", lambda: fake_anchor)

    ext = _FakeExtractor()
    svc = _service(ext, fake_anchor)

    summary, entities, relations, anchors = svc._parallel_extract("原文", max_entities=5)

    assert summary == "摘要要点"
    assert entities == [{"name": "空气炸锅"}]
    assert relations[0]["object"] == "空气炸锅"
    assert anchors["aliases"] == ["做饭", "晚饭"]
    assert ext.last_max_entities == 5


def test_parallel_extract_isolates_failures(monkeypatch):
    """单路抛异常只退化该路，其余两路仍返回（互不拖累）。"""
    import internal.service.memory.memory_anchor_service as anchor_mod

    fake_anchor = _FakeAnchor(boom=True)
    monkeypatch.setattr(anchor_mod, "MemoryAnchorService", lambda: fake_anchor)

    ext = _FakeExtractor(boom={"entities"})
    svc = _service(ext, fake_anchor)

    summary, entities, relations, anchors = svc._parallel_extract("原文")

    assert summary == "摘要要点"      # summary 正常
    assert entities == [] and relations == []  # 实体路退化
    assert anchors["aliases"] == []   # 锚点路退化
    assert anchors["questions"] == []


def test_parallel_extract_all_failures_still_returns_empty(monkeypatch):
    """全失败也不抛（写入主流程不得因增强项崩溃）。"""
    import internal.service.memory.memory_anchor_service as anchor_mod

    fake_anchor = _FakeAnchor(boom=True)
    monkeypatch.setattr(anchor_mod, "MemoryAnchorService", lambda: fake_anchor)

    ext = _FakeExtractor(boom={"summary", "entities"})
    svc = _service(ext, fake_anchor)

    summary, entities, relations, anchors = svc._parallel_extract("原文")

    assert summary == ""
    assert entities == [] and relations == []
    assert anchors == {"aliases": [], "memory_point": "", "questions": []}


def test_attach_precomputed_skips_llm(monkeypatch):
    """预生成锚点写入不再触发 extract（否则并行收益被抵消）。"""
    from internal.service.memory.memory_anchor_service import MemoryAnchorService

    calls = {"update": 0, "qvec": 0}

    class _FakeDB:
        class session:
            @staticmethod
            def execute(*a, **k):
                calls["update"] += 1

                class _R:
                    rowcount = 1

                return _R()

            @staticmethod
            def commit():
                return None

            @staticmethod
            def rollback():
                return None

    import internal.extension.database_extension as db_mod

    monkeypatch.setattr(db_mod, "db", _FakeDB())

    svc = MemoryAnchorService.__new__(MemoryAnchorService)
    svc._upsert_question_vectors = lambda *a, **k: calls.__setitem__("qvec", calls["qvec"] + 1)
    svc.extract = lambda text: pytest.fail("attach_precomputed 不得再调用 extract")

    out = svc.attach_precomputed(
        "mem-1",
        "00000000-0000-0000-0000-000000000001",
        {"aliases": ["a"], "memory_point": "p", "questions": []},
    )

    assert out["aliases"] == ["a"]
    assert calls["update"] == 1


def test_attach_delegates_to_precomputed(monkeypatch):
    """attach = extract + attach_precomputed（单一权威，不写第二套）。"""
    from internal.service.memory.memory_anchor_service import MemoryAnchorService

    svc = MemoryAnchorService.__new__(MemoryAnchorService)
    seen = {}
    svc.extract = lambda text: {"aliases": ["x"], "memory_point": "y", "questions": []}
    svc.attach_precomputed = lambda mid, key, anchors: seen.update(
        {"mid": mid, "key": key, "anchors": anchors}
    ) or anchors

    out = svc.attach("mem-9", "user:abc", "原文")

    assert seen["mid"] == "mem-9"
    assert seen["anchors"]["aliases"] == ["x"]
    assert out["memory_point"] == "y"
