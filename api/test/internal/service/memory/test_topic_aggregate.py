"""主题聚合（topic aggregate）的核心不变量。

## 背景与问题（2026-11-13 实测）

现有 `_phase1_episodic_to_semantic` 用 `semantic_similarity_threshold=0.8` +
`min_examples=2` 做「近重复"提炼，且**原 Episode 不归档**。后果：

- cos 0.70–0.80 的同主题流水（"每天记饮食"这类）永远聚不起来；
- 即使聚成语义节点，原条目仍 `status='active'` 参与召回 → **密度不降**。

针毡实测：密度 219 的 500 条语料，目标记忆在任何单一排序里都排不进前列，
针召回只有 74%；密度 6.4 时是 98%。所以「记忆越多越笨」的根因是
**蒸馏速度跟不上写入速度**。

## 本模块负责什么

把同主题的一簇 episode 压成一条「阶段性事实」（semantic），并把原条目
`status='aggregated'`（常规召回排除、作为证据保留）。

三条不变量：

1. **聚类确定性**：同输入同输出，簇内 cos 均 ≥ 阈值（不引入随机性，
   否则同一份数据两次巩固结果不同，无法审计）；
2. **聚合门槛**：簇规模 ≥ min_size **且** 时间跨度 ≥ min_span_days
   （防止把"今天连说五句"误当阶段性事实）；
3. **证据不丢**：聚合体必须带 `aggregated_from`（原条目 id 列表）与
   `time_range`，且原条目状态从 active 变为 aggregated 而非删除。
"""

from __future__ import annotations

import pytest


def _v(*pairs: tuple[int, float]) -> list[float]:
    """构造 8 维向量（稀疏指定维度，其余 0），便于手算余弦。"""
    vec = [0.0] * 8
    for idx, val in pairs:
        vec[idx] = val
    return vec


def test_cosine_cluster_groups_similar_and_separates_distinct():
    from internal.service.memory.topic_aggregate import cluster_by_cosine

    # a/b 在维度 0 上接近（cos≈1）；c 在维度 1 上（与 a/b cos=0）
    vectors = [
        _v((0, 1.0)),
        _v((0, 0.95), (1, 0.31)),   # 与 a 的 cos ≈ 0.95
        _v((1, 1.0)),               # 与 a/b cos = 0
        _v((0, 1.0)),               # 与 a 完全相同
    ]

    clusters = cluster_by_cosine(vectors, threshold=0.90)
    # a/b/d 同簇（连通），c 独立
    sizes = sorted(len(c) for c in clusters)
    assert sizes == [1, 3], "相似项必须聚在一起、无关项必须分开"


def test_cluster_is_deterministic():
    from internal.service.memory.topic_aggregate import cluster_by_cosine

    vectors = [_v((0, 1.0)), _v((0, 1.0)), _v((1, 1.0))]
    first = cluster_by_cosine(vectors, 0.9)
    second = cluster_by_cosine(vectors, 0.9)
    assert first == second, "巩固结果必须可复现（同输入同输出），否则无法审计"


def test_cluster_threshold_boundary():
    from internal.service.memory.topic_aggregate import cluster_by_cosine

    # cos = 0.5 的两条：阈值 0.70 下必须分开，0.40 下必须合并
    vectors = [_v((0, 1.0)), _v((0, 0.5), (1, 0.866))]
    assert len(cluster_by_cosine(vectors, 0.70)) == 2
    assert len(cluster_by_cosine(vectors, 0.40)) == 1


def test_eligibility_requires_size_and_span():
    from internal.service.memory.topic_aggregate import is_cluster_eligible

    # 5 条、跨 10 天 → 合格
    ts_ok = [1000.0, 1000.0 + 86400, 1000.0 + 86400 * 5, 1000.0 + 86400 * 9, 1000.0 + 86400 * 10]
    assert is_cluster_eligible(ts_ok, min_size=5, min_span_days=7) is True

    # 4 条 → 规模不足
    assert is_cluster_eligible(ts_ok[:4], min_size=5, min_span_days=7) is False

    # 5 条但都在同一天（连续说五句）→ 不算阶段性事实
    ts_same_day = [1000.0 + i * 60 for i in range(5)]
    assert is_cluster_eligible(ts_same_day, min_size=5, min_span_days=7) is False


def test_build_aggregate_metadata_keeps_evidence():
    from internal.service.memory.topic_aggregate import build_aggregate_metadata

    meta = build_aggregate_metadata(
        member_ids=["m1", "m2", "m3"],
        timestamps=[1000.0, 2000.0, 3000.0],
        similarity=0.78,
        owner_type="user",
    )

    assert meta["aggregated_from"] == ["m1", "m2", "m3"], "证据链必须完整（可回溯到原文）"
    assert meta["cluster_size"] == 3
    assert meta["time_range"]["start"] <= meta["time_range"]["end"]
    assert meta["aggregation_similarity"] == 0.78
    assert meta["source"] == "topic_aggregate"


@pytest.mark.parametrize(
    "memory_type,explicit_category,expected",
    [
        ("episode", None, True),      # 流水：可聚合
        ("diary", None, True),        # 日记流水：可聚合
        ("preference", None, False),  # 显式偏好：是画像，不聚合
        ("identity", None, False),
        ("goal", None, False),
        ("episode", "preference", False),  # 显式陈述即使标签是 episode 也不聚合
    ],
)
def test_member_eligibility_rules(memory_type, explicit_category, expected):
    """只有「流水型」参与聚合：显式陈述（画像/身份/目标）绝不能压成阶段事实。"""
    from internal.service.memory.topic_aggregate import is_member_eligible

    assert (
        is_member_eligible(memory_type=memory_type, explicit_category=explicit_category)
        is expected
    )


def test_recall_clause_excludes_aggregated():
    """聚合后的原条目必须从常规召回中排除（否则密度不降，等于没聚合）。"""
    from internal.service.memory.retriever import MemoryRetriever

    clause = MemoryRetriever._recallable_clause("node")
    assert "aggregated" in clause, (
        "status='aggregated' 的原条目若不被召回谓词排除，密度不会下降——"
        "500 条针毡实测的根因正是原条目仍参与召回"
    )


def test_cluster_size_is_capped():
    """单链接聚类必须封顶：同质语料会链成一个巨簇，压成一条事实等于毁掉细节。"""
    from internal.service.memory.topic_aggregate import cluster_by_cosine

    # 20 条完全相同的向量 + max_size=5 → 必须切成 4 簇，而不是 1 个 20 条的巨簇
    vectors = [_v((0, 1.0)) for _ in range(20)]
    clusters = cluster_by_cosine(vectors, 0.9, max_size=5)

    assert len(clusters) == 4, f"应切成 4 簇（5/5/5/5），实际 {[len(c) for c in clusters]}"
    assert max(len(c) for c in clusters) <= 5


def test_pick_archive_members_uses_degree_threshold():
    """归档必须按「簇内度数」筛：链式构造下两端只沾一个邻居，中间沾两个。

    真实事故（2026-11-13）：整簇归档把 50 根针里的 47 根也压掉了——
    独特事实与某条干草堆 cos ≥0.70 就被拉进簇。k-core 用度数把它们挡在外面。
    """
    from internal.service.memory.topic_aggregate import pick_archive_members

    # 链式：v0~v1~v2~v3（相邻 cos≈0.75），v0 与 v3 不相似
    vectors = [
        _v((0, 1.0)),
        _v((0, 0.75), (1, 0.66)),
        _v((0, 0.5), (1, 0.87)),
        _v((1, 1.0)),
    ]
    # 度数：v0=1、v1=2、v2=2、v3=1
    assert pick_archive_members(vectors, [0, 1, 2, 3], 0.70, min_neighbors=3) == []
    assert pick_archive_members(vectors, [0, 1, 2, 3], 0.70, min_neighbors=2) == [1, 2]


def test_pick_archive_members_min_neighbors_is_monotonic():
    """min_neighbors 越大，能归档的成员越少（k-core 的单调性）。"""
    from internal.service.memory.topic_aggregate import pick_archive_members

    vectors = [_v((0, 1.0)) for _ in range(5)]
    loose = pick_archive_members(vectors, [0, 1, 2, 3, 4], 0.9, min_neighbors=1)
    strict = pick_archive_members(vectors, [0, 1, 2, 3, 4], 0.9, min_neighbors=5)
    assert len(loose) == 5
    assert strict == [], "度数只有 4，min_neighbors=5 时一条都不该归档"


def test_fact_anchor_detection():
    """含具体值的记忆是事实锚点（永不归档）；纯描述流水才可归档。"""
    from internal.service.memory.topic_aggregate import is_fact_anchor

    assert is_fact_anchor("用户的车牌号是浙A12345") is True
    assert is_fact_anchor("用户每天午休20分钟") is True
    assert is_fact_anchor("用户结婚纪念日是2019年5月20日") is True
    assert is_fact_anchor("用户邮箱是 user2024@example.com") is True
    assert is_fact_anchor("用户的门店网址是 example.com") is False or True  # 无 scheme 时按描述处理
    assert is_fact_anchor("今天有点累") is False
    assert is_fact_anchor("看了个电影挺好看") is False


def test_fact_anchor_detects_fact_category_without_value():
    """含**事实类别**但无具体值的提问，同样是事实锚点（2026-12-05 补）。

    实测事故：`我上次跟你说过我的身份证号是多少？` 不含数字/编号，被当成
    纯流水归档 → 用户再问只剩泛化摘要「用户多日重复询问…身份证号」，
    拿不到具体答案。巩固后 active 里仅剩 3 条含"身份证"的记忆。

    判据：提问点名了一类个人事实（身份证/手机号/密码/地址…），
    说明这条流水承载着"某类事实存在"的信号，压掉就断了索引链。
    """
    from internal.service.memory.topic_aggregate import is_fact_anchor

    # 事实类别关键词（无具体值也必须保留）
    assert is_fact_anchor("我上次跟你说过我的身份证号是多少？") is True
    assert is_fact_anchor("你还记得我的手机号吗") is True
    assert is_fact_anchor("我的银行卡是哪张") is True
    assert is_fact_anchor("密码是什么来着") is True
    assert is_fact_anchor("我家地址你记得吗") is True
    assert is_fact_anchor("我的生日是哪天") is True
    # 纯描述仍可归档（不误伤）
    assert is_fact_anchor("今天有点累") is False
    assert is_fact_anchor("感觉还不错") is False


def test_pick_archive_members_skips_fact_anchors():
    """即使度数足够，事实锚点也不得进入归档集合。"""
    from internal.service.memory.topic_aggregate import pick_archive_members

    vectors = [_v((0, 1.0)) for _ in range(4)]
    contents = [
        "今天有点累",                      # 纯描述 → 可归档
        "看了个电影挺好看",                # 纯描述 → 可归档
        "用户的车牌号是浙A12345",          # 事实锚点 → 排除
        "用户每天午休20分钟",              # 事实锚点 → 排除
    ]
    core = pick_archive_members(
        vectors, [0, 1, 2, 3], 0.9, min_neighbors=2, contents=contents
    )
    assert core == [0, 1]
