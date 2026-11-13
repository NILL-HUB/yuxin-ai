"""召回矩阵测试（意图 × 数据类型 × 判别）。

守住 P1 修复的核心语义：System1/System2 都只能返回与查询相关的记忆。
- 相关偏好：必须命中；
- 无关科学/天气/新闻查询：不得返回同一份 Digest，也不得整批注入无关偏好；
- 日记/自我指涉：属于例外，允许 Digest 或日记/情景命中；
- 空查询/占位 Digest：不得作为实质命中；
- include_goals=False（外部资讯）：目标类记忆不得混入。
"""

from datetime import UTC, datetime
from uuid import uuid4

from internal.model.memory_models import RetrievalOptions, RetrievalResult
from internal.service.memory.recall_policy import MemoryRecallPolicy
from internal.service.memory.retriever import MemoryRetriever, digest_has_substance

OWNER = str(uuid4())

_REAL_DIGEST = (
    "【用户记忆摘要】\n"
    "- 用户画像：偏好：最喜欢蓝色\n"
    "- 已习得技能：无\n"
    "- 近期事件：今天去了公园\n"
)
_PLACEHOLDER_DIGEST = "【用户记忆摘要】\n- 更新时间：2026-10-26 10:00\n- 用户画像：暂无\n- 已习得技能：暂无\n"


class _DigestStub:
    def __init__(self, text):
        self.text = text
        self.calls = 0

    def get_digest(self, owner_key, **kwargs):  # allow_rebuild 等新契约参数
        self.calls += 1
        return self.text


def _deep(monkeypatch, results):
    monkeypatch.setattr(
        MemoryRetriever,
        "_system2_deep_search",
        lambda self, query, owner_key, options: list(results),
    )


def _result(memory_id, content, score=0.9, memory_type=None, explicit=None):
    metadata = {}
    if memory_type:
        metadata["memory_type"] = memory_type
    if explicit:
        metadata["explicit_category"] = explicit
    return RetrievalResult(
        memory_id=memory_id,
        content=content,
        score=score,
        source="hybrid",
        timestamp=datetime.now(UTC),
        metadata=metadata,
    )


# =========================================================
# 1. 相关偏好必须命中
# =========================================================


def test_related_preference_query_hits_preference(monkeypatch):
    blue = _result("m-blue", "用户最喜欢的颜色是蓝色", 0.9, explicit="meta_instruction")
    _deep(monkeypatch, [blue])
    retriever = MemoryRetriever(neo4j_driver=None, db=None)
    plan = MemoryRecallPolicy.build("我最喜欢什么颜色", OWNER)

    results = retriever.retrieve("我最喜欢什么颜色", OWNER, RetrievalOptions(top_k=5), plan)

    assert [item.memory_id for item in results] == ["m-blue"]


# =========================================================
# 2. 无关查询不得返回同一批画像
# =========================================================


def test_unrelated_science_query_does_not_inject_profile(monkeypatch):
    """无关查询：交叉编码器判为无关（rerank 概率 ~1e-5）的候选必须被滤掉。

    2026-11-07 起「防无关注入」的唯一权威是 rerank 分（绝对下限 1e-3）：
    混合分在 0.36–0.56 的窄带里，单靠它的相对门槛挡不住噪声（本用例两条候选
    0.47/0.46 都会通过 0.8×max），而交叉编码器给无关项的是 1e-5 量级。
    """
    noise = [
        _result("m-blue", "用户最喜欢的颜色是蓝色", 0.47, explicit="meta_instruction"),
        _result("m-code", "用户设定暗号为蓝鲸-7391", 0.46, explicit="meta_instruction"),
    ]
    for item in noise:
        item.metadata["rerank_score"] = 0.00001  # 交叉编码器：基本不相关
    # 关掉真实重排：本用例验证「门槛如何消费 rerank 分」，不应依赖外部模型服务
    monkeypatch.setattr(MemoryRetriever, "_maybe_rerank", lambda self, q, r, owner_key="": r)
    _deep(monkeypatch, noise)
    retriever = MemoryRetriever(neo4j_driver=None, db=None)
    plan = MemoryRecallPolicy.build("量子纠缠退相干", OWNER)

    results = retriever.retrieve("量子纠缠退相干", OWNER, RetrievalOptions(top_k=5), plan)

    assert results == []


def test_external_news_keeps_topic_preference_and_drops_video(monkeypatch):
    _deep(
        monkeypatch,
        [
            _result("m-video", "用户做视频草稿时先不渲染", 0.60, memory_type="episode"),
            _result("m-news", "用户看新闻偏好简洁，最多三条", 0.50, explicit="preference"),
            _result("m-goal", "用户计划下周完成季度报告", 0.55, explicit="goal"),
        ],
    )
    retriever = MemoryRetriever(neo4j_driver=None, db=None)
    plan = MemoryRecallPolicy.build("今天有什么新闻", OWNER)

    results = retriever.retrieve("今天有什么新闻", OWNER, RetrievalOptions(top_k=5), plan)

    assert [item.memory_id for item in results] == ["m-news"]


def test_weather_query_without_weather_memory_is_empty(monkeypatch):
    _deep(monkeypatch, [_result("m-blue", "用户最喜欢蓝色", 0.5, explicit="preference")])
    retriever = MemoryRetriever(neo4j_driver=None, db=None)
    plan = MemoryRecallPolicy.build("上海周末天气怎么样", OWNER)

    assert retriever.retrieve("天气预报", OWNER, RetrievalOptions(top_k=5), plan) == []


def test_goals_excluded_when_plan_disallows_goals(monkeypatch):
    _deep(
        monkeypatch,
        [
            _result("m-goal", "用户目标：完成季度报告", 0.9, explicit="goal"),
            _result("m-pref", "用户偏好简洁新闻", 0.9, explicit="preference"),
        ],
    )
    retriever = MemoryRetriever(neo4j_driver=None, db=None)
    plan = MemoryRecallPolicy.build("今天有什么新闻", OWNER)
    assert plan.include_goals is False

    results = retriever.apply_recall_plan(
        plan,
        [
            _result("m-goal", "用户目标：完成季度报告", 0.9, explicit="goal"),
            _result("m-pref", "用户偏好简洁新闻", 0.9, explicit="preference"),
        ],
    )

    assert [item.memory_id for item in results] == ["m-pref"]


# =========================================================
# 3. 自我指涉 / 日记例外
# =========================================================


def test_temporal_diary_query_hits_diary(monkeypatch):
    diary = _result("d-1", "用户：我今天下午去公园散步了。", 0.9, memory_type="diary")
    _deep(monkeypatch, [diary])
    retriever = MemoryRetriever(neo4j_driver=None, db=None)
    plan = MemoryRecallPolicy.build("我今天做了什么", OWNER)

    results = retriever.retrieve("我今天做了什么", OWNER, RetrievalOptions(top_k=5), plan)

    assert [item.memory_id for item in results] == ["d-1"]


def test_self_reference_query_allows_digest():
    digest = _DigestStub(_REAL_DIGEST)
    retriever = MemoryRetriever(neo4j_driver=None, db=None, digest_manager=digest)
    plan = MemoryRecallPolicy.build("你记得我什么", OWNER)

    results = retriever.retrieve("你记得我什么", OWNER, RetrievalOptions(top_k=5), plan)

    assert len(results) == 1 and results[0].source == "digest_cache"


def test_unrelated_query_rejects_digest_but_reads_cache():
    digest = _DigestStub(_REAL_DIGEST)
    retriever = MemoryRetriever(neo4j_driver=None, db=None, digest_manager=digest)
    plan = MemoryRecallPolicy.build("量子纠缠退相干", OWNER)

    results = retriever.retrieve("量子纠缠退相干", OWNER, RetrievalOptions(top_k=5), plan)

    assert results == []
    assert digest.calls == 1  # 读过缓存，但被 plan 判定为不相关


# =========================================================
# 4. 空结果 / 占位
# =========================================================


def test_empty_query_returns_empty_and_never_reads_digest():
    digest = _DigestStub(_REAL_DIGEST)
    retriever = MemoryRetriever(neo4j_driver=None, db=None, digest_manager=digest)

    assert retriever.retrieve("   ", OWNER) == []
    assert digest.calls == 0


def test_placeholder_digest_is_not_substantive():
    assert digest_has_substance(_PLACEHOLDER_DIGEST) is False
    assert digest_has_substance(_REAL_DIGEST) is True


def test_special_character_query_does_not_raise(monkeypatch):
    _deep(monkeypatch, [])
    retriever = MemoryRetriever(neo4j_driver=None, db=None)
    plan = MemoryRecallPolicy.build("量子：纠缠/退相干（）！@#￥%", OWNER)

    assert (
        retriever.retrieve(
            "量子：纠缠/退相干（）！@#￥%", OWNER, RetrievalOptions(top_k=5), plan
        )
        == []
    )
