"""日记内容卫生与召回范围（2026-11-15 NILL 实测缺陷回归）。

## 缺陷现场

NILL 账号上用户问「现在几点了」，小钰回答：

> 我记得你之前提到过：用户：第十轮：用 Markdown 列出上一轮答案…；助手：**上一轮答案**…
> 这次我会按你的偏好来考虑。

两层根因：

1. **写入层**：`_write_diary` 把「用户：query；助手：answer」整段写进日记。
   助手回答是**生成结果**，不属于用户事实——问「现在几点」、助手答「18:11」，
   这条流水被召回后模型就说「我记得你提过 18:11」，荒谬。
2. **召回层**：`_append_diary_recall` 对**任何**查询都无条件补 20 条日记。
   日记是「今天干了什么」的流水，拿它答事实提问必然牛头不对马嘴。

## 本文件守住的不变量

- 日记 content **只含用户侧**，绝不出现「助手：」段；
- 普通事实查询（intent=factual）**不补**日记；
- 回顾/自我指涉类（intent=reflection / open_ended_recall）**补**日记。
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from uuid import uuid4

OWNER = str(uuid4())


class _SpyLedger:
    def __init__(self):
        self.contents: list[str] = []

    def write_diary_path(self, **kwargs):
        self.contents.append(str(kwargs.get("content") or ""))
        return {"projection_id": "p-1", "memory_id": "n-1"}


def _service(ledger):
    from internal.service.memory.memory_write_service import MemoryWriteService

    svc = MemoryWriteService.__new__(MemoryWriteService)
    svc.ledger_writer = ledger
    svc._embed_text = lambda text: [0.1] * 4
    svc._attach_anchors = lambda *a, **k: None
    return svc


def _event(query: str, answer: str):
    from internal.model.memory_models import EventSource, MemoryEvent

    return MemoryEvent(
        content=f"User: {query}\nAssistant: {answer}",
        source=EventSource.USER_MESSAGE,
        user_id=OWNER,
        metadata={"query": query, "answer": answer},
    )


def test_diary_content_excludes_assistant_answer():
    """日记只记用户侧；助手回答绝不进 content（否则模型会复述「助手：…」）。"""
    ledger = _SpyLedger()
    svc = _service(ledger)

    svc._write_diary(
        _event("现在几点了？", "现在是 2026-11-15 18:11，周六傍晚。"),
        owner_key=None,
        salience_score=0.3,
    )

    assert ledger.contents, "应当写入一条日记"
    content = ledger.contents[0]
    assert "助手" not in content, f"日记不得包含助手段：{content!r}"
    assert "18:11" not in content, "助手回答的结论也不得进日记（它是生成结果）"
    assert "现在几点了" in content, "用户侧必须保留（时间线要能看出他问过什么）"


def test_diary_content_keeps_user_query_when_answer_empty():
    """助手空回复时也要有内容（不能写成空串导致无向量）。"""
    ledger = _SpyLedger()
    svc = _service(ledger)

    svc._write_diary(_event("帮我查下快递", ""), owner_key=None, salience_score=0.3)

    assert ledger.contents and "帮我查下快递" in ledger.contents[0]


# ---------------------------------------------------------------------------
# 召回范围
# ---------------------------------------------------------------------------


def _retriever_with_diaries(monkeypatch, n: int = 5):
    from internal.service.memory.recall_policy import MemoryRecallPolicy
    from internal.service.memory.retriever import MemoryRetriever

    retriever = MemoryRetriever(db=None)

    class _R:
        def __init__(self, i):
            self.memory_id = f"d{i}"
            self.content = f"用户问过：第{i}轮"
            self.score = 0.9
            self.source = "semantic"
            self.timestamp = datetime.now(UTC)
            self.metadata = {}
            self.evidence_chain = None

    monkeypatch.setattr(
        MemoryRetriever,
        "_system2_deep_search",
        lambda self, q, o, opts: [_R(i) for i in range(n)],
    )
    return retriever, MemoryRecallPolicy


def test_factual_query_does_not_supplement_diaries(monkeypatch):
    """普通事实查询不得补日记（「现在几点」不该召回「第 N 轮…」）。"""
    from internal.model.memory_models import RetrievalOptions

    retriever, Policy = _retriever_with_diaries(monkeypatch)
    plan = Policy.build("现在几点了", OWNER)
    # 强制标注为事实类且**无主题词**：寒暄/时间类由最上游的召回判定门拦成 none，
    # 这里验证「即便漏到这一层，没有主题词也不补日记」。
    plan = replace(
        plan,
        intent="factual",
        open_ended_recall=False,
        deep_recall=False,
        topic_terms=(),
    )

    out = retriever._append_diary_recall(
        "现在几点了", OWNER, RetrievalOptions(top_k=12), plan, []
    )

    assert out == [], "事实查询不应补日记流水"


def test_reflection_query_supplements_diaries(monkeypatch):
    """回顾类查询在**主视图不含 diary 时**仍要补（"我今天做了什么"靠它）。

    注意：`_append_view_recall` 有前置条件——主视图已含 diary 时直接返回
    （主深检已经查过，不需要重复补）。所以这里显式把 views 收窄到 profile，
    模拟「主视图没覆盖 diary」的场景。
    """
    from internal.model.memory_models import RetrievalOptions

    retriever, Policy = _retriever_with_diaries(monkeypatch)
    plan = replace(
        Policy.build("我今天做了什么", OWNER),
        intent="reflection",
        views=("profile",),
        allow_digest_fallback=True,
    )

    out = retriever._append_diary_recall(
        "我今天做了什么", OWNER, RetrievalOptions(top_k=12), plan, []
    )

    assert out, "主视图不含 diary 时，回顾类查询必须能补到日记"
    assert all(x.metadata.get("recall_segment") == "diary_supplement" for x in out)


def test_factual_with_topic_supplements_diary_strictly(monkeypatch):
    """事实类提问有明确主题时，也允许补 diary（严格模式）。

    2026-11-16 实测：日记里存着「我给她买了一个32片的恐龙拼图」，但 factual
    视图不含 diary → 问「我女儿最近在玩什么」只能答「没有记录」（漏召）。
    """
    from dataclasses import replace
    from datetime import UTC, datetime

    from internal.model.memory_models import RetrievalOptions
    from internal.service.memory.recall_policy import MemoryRecallPolicy
    from internal.service.memory.retriever import MemoryRetriever

    retriever = MemoryRetriever(db=None)
    now = datetime.now(UTC)

    class _R:
        def __init__(self, mid, content, score):
            self.memory_id = mid
            self.content = content
            self.score = score
            self.source = "semantic"
            self.timestamp = now
            self.metadata = {}
            self.evidence_chain = None

    candidates = [
        _R("d1", "用户提到：我给她买了一个32片的恐龙拼图", 0.9),
        _R("d2", "用户提到：我最近在研究杭州到厦门的高铁", 0.3),
    ]
    monkeypatch.setattr(
        MemoryRetriever, "_system2_deep_search", lambda self, q, o, opts: candidates
    )
    plan = replace(
        MemoryRecallPolicy.build("我女儿最近在玩什么", OWNER),
        intent="factual",
        open_ended_recall=False,
        deep_recall=False,
        views=("profile", "knowledge"),
        topic_terms=("女儿", "玩"),
        allow_digest_fallback=True,
    )

    out = retriever._append_diary_recall(
        "我女儿最近在玩什么", OWNER, RetrievalOptions(top_k=12), plan, []
    )

    # 只留与最高分接近的（0.9 → 门槛 0.72，0.3 被滤）
    assert [x.memory_id for x in out] == ["d1"]
    assert out[0].metadata.get("recall_segment") == "diary_supplement"


def test_factual_without_topic_does_not_supplement_diary(monkeypatch):
    """没有明确主题词的事实提问不补 diary（防「问几句闲话也塞流水」）。"""
    from dataclasses import replace

    from internal.model.memory_models import RetrievalOptions
    from internal.service.memory.recall_policy import MemoryRecallPolicy

    retriever, _Policy = _retriever_with_diaries(monkeypatch)
    plan = replace(
        MemoryRecallPolicy.build("帮我看看", OWNER),
        intent="factual",
        open_ended_recall=False,
        deep_recall=False,
        views=("profile", "knowledge"),
        topic_terms=(),
        allow_digest_fallback=True,
    )

    out = retriever._append_diary_recall(
        "帮我看看", OWNER, RetrievalOptions(top_k=12), plan, []
    )
    assert out == []


def test_diary_in_main_views_means_no_supplement(monkeypatch):
    """主视图已含 diary 时不重复补（补召是兜底，不是二次检索）。"""
    from internal.model.memory_models import RetrievalOptions

    retriever, Policy = _retriever_with_diaries(monkeypatch)
    plan = replace(
        Policy.build("我今天做了什么", OWNER),
        intent="reflection",
        views=("diary",),
        allow_digest_fallback=True,
    )

    out = retriever._append_diary_recall(
        "我今天做了什么", OWNER, RetrievalOptions(top_k=12), plan, []
    )
    assert out == []

# ---------------------------------------------------------------------------
# 查询侧指令前缀（Qwen3-Embedding）
# ---------------------------------------------------------------------------


class _RecordingEmbeddings:
    def __init__(self, model: str):
        self.model = model
        self.seen: list[str] = []

    def embed_query(self, text: str):
        self.seen.append(text)
        return [0.1] * 4


class _RecordingService:
    def __init__(self, model: str):
        self.embeddings = _RecordingEmbeddings(model)


def test_embed_query_prefixes_qwen3_only():
    """Qwen3-Embedding 查询侧要带 Instruct 前缀；bge-m3 不能带（实测加了更差）。"""
    from internal.service.memory.retriever import MemoryRetriever

    qwen = _RecordingService("Qwen/Qwen3-Embedding-8B")
    retriever = MemoryRetriever(db=None)
    retriever._embeddings_service = qwen
    retriever._embed_query("我女儿最近在玩什么")
    assert qwen.embeddings.seen[0].startswith("Instruct:")
    assert qwen.embeddings.seen[0].endswith("我女儿最近在玩什么")

    bge = _RecordingService("BAAI/bge-m3")
    retriever2 = MemoryRetriever(db=None)
    retriever2._embeddings_service = bge
    retriever2._embed_query("我女儿最近在玩什么")
    assert bge.embeddings.seen[0] == "我女儿最近在玩什么"
