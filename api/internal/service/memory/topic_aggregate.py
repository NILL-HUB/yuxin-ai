"""主题聚合核心逻辑（纯函数，无 IO —— 便于单测与审计）。

## 为什么需要（2026-11-13 定向实验）

针毡测试用同一批 50 根针、150 条问法、同一份代码，只改语料密度：

| 语料密度（cos>0.75 近邻数） | 规模 | 针召回 |
|---|---|---|
| 6.4（接近真实用户 1.1） | 74 条 | 98.0% |
| 219（同主题流水堆积） | 500 条 | 74.0% |

即「记忆越多越笨」。根因是**蒸馏速度跟不上写入速度**：

- 既有 `_phase1_episodic_to_semantic` 阈值 0.8（只并近重复），
  cos 0.70–0.80 的**同主题**流水永远聚不起来；
- 即使聚出语义节点，**原 Episode 仍 active 参与召回** → 密度不降。

本模块提供「聚成簇 → 判断是否值得聚合 → 生成可追溯元数据」三步的纯逻辑，
由 `ConsolidationEngine` 落在既有的 EXTRACT 阶段上（不新建阶段，避免两套巩固）。

## 设计取向

- **确定性**：不使用随机/时间相关分支，同输入必得同输出，否则巩固结果无法审计；
- **保守**：规模与时间跨度双门槛，避免把「今天连说五句」当成阶段性事实；
- **证据可回溯**：聚合体记录 `aggregated_from` 与 `time_range`，原条目只改状态不删除。
"""

from __future__ import annotations

import re
from datetime import UTC, datetime

# 参与主题聚合的「流水型」类型；显式陈述（画像/身份/目标）是结论而非流水，绝不聚合
_FLOW_TYPES = frozenset({"episode", "diary"})

# 「事实锚点」特征：具体值（数字 / 编号 / 日期 / 邮箱 / URL / 型号）**或事实类别**。
# 2026-11-14 实测：embedding 对同质语料区分度不足（干草堆内部 p50 0.743 vs
# 针-干草堆 0.686，只差 0.06，重叠严重），**没有干净阈值**能把「流水」和
# 「事实」分开。而业务上区分很清楚：用户问的永远是具体值（车牌号/保单号/
# 纪念日），纯描述（今天很累、看了个电影）才该被压成阶段事实。
# 所以归档判定改用「是否含具体值」这条业务规则，与相似度无关。
#
# 2026-12-05 补「事实类别」分支：此前只认**具体值**，导致
# 「我上次跟你说过我的身份证号是多少？」（含"身份证"但无号码）被当成纯流水
# 归档——用户再问只剩泛化摘要「用户多日重复询问…身份证号」，拿不到具体答案。
# 实测：巩固后 active 里仅剩 3 条含"身份证"的记忆，检索 TOP1 全是泛化摘要。
#
# 判据：提问里**点名了一类个人事实**（身份证/手机号/密码/地址/生日…），
# 说明这条流水承载着"某类事实存在"的信号；压掉它就断了索引链。
#
# 2026-12-05 补「限定语境的汉字数字」：实测「下周三要去医院」「第三章节」
# 这类无阿拉伯数字的日期被判可归档。但**不能**全量匹配汉字数字——语料里
# 19.6%（44/225）含"三/五/十/百"这类字（"三思""十分""一会儿"），
# 全量匹配会让锚点率从 3.6% 涨到 20%+，聚合功能直接失效。
#
# 所以只匹配**日期/序数语境**下的汉字数字：
#   下周X / 本周X / 周X / 星期X / 礼拜X / 第X天|周|章|节|次|名|位 / X月X日
# 这类组合明确指向一个具体时点，与"三思而后行"式副词有本质区别。
_FACT_ANCHOR_RE = re.compile(
    r"\d"                       # 任何数字（含金额/时长/日期/编号）
    r"|@|https?://"              # 邮箱 / 链接
    r"|[A-Za-z]{1,6}\d"         # 型号/编号（如 hz2024、A12345、PMP2）
    r"|一\s*[〇零一二三四五六七八九]"  # 中文日期（二〇一九）
    # 日期/序数语境的汉字数字（限定前缀，避免"三思/十分"误命中）
    r"|(?:下周|本周|上周|这周|周|星期|礼拜)[一二三四五六日天]"
    r"|第[一二三四五六七八九十]+(?:天|周|月|年|章|节|次|名|位|条|款|项)"
    r"|[一二三四五六七八九十]+点(?:钟|半)?"
    # 事实类别关键词：出现即说明该条涉及可被追问的个人事实
    r"|身份证|护照|驾驶证|社保|银行卡|卡号|手机号|电话号码|账号|账户"
    r"|密码|验证码|地址|住址|生日|出生|邮箱|邮编|车牌|保单|合同编号"
)


def is_fact_anchor(content: str) -> bool:
    """这条记忆是否含「具体值」（事实锚点）——事实锚点**永不归档**。

    归档只针对纯描述性流水；一旦压掉「车牌号是浙A12345」这类事实，
    用户再问就永远召回不到（实测 50 根针被整簇归档 47 根）。
    """
    return bool(_FACT_ANCHOR_RE.search(str(content or "")))


def _normalize(vec: list[float]) -> list[float]:
    norm = sum(x * x for x in vec) ** 0.5
    if norm <= 0:
        return list(vec)
    return [x / norm for x in vec]


def _cosine(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b))


def cluster_by_cosine(
    vectors: list[list[float]], threshold: float, *, max_size: int = 20
) -> list[list[int]]:
    """按 `cos >= threshold` 做**单链接连通聚类**（确定性 + 簇大小封顶）。

    单链接（与簇内任一成员相似即入簇）而不是与质心比较：同主题流水常呈
    「链式渐变」（A~B、B~C、但 A 与 C 略远），质心法会把 C 甩出去，
    导致同一主题被切成多簇、聚合不彻底。

    **但单链接必须封顶**（2026-11-13 实测教训）：高度同质语料里链式连通会
    把 476 条并成 1 个巨簇，压成一条「阶段事实」等于毁掉全部细节。
    `max_size` 达到后不再扩，后续相似项开新簇——多簇各压一条，
    既降密度又保住粒度。

    Args:
        vectors: 已归一化或未归一化皆可（内部会归一化）
        threshold: 余弦阈值（同一簇的最小相似度）
        max_size: 单簇成员上限（默认 20）

    Returns:
        簇列表，每项是输入向量的下标列表；顺序稳定（按首次出现顺序）。
    """
    if not vectors:
        return []
    cap = max(int(max_size or 0), 2)
    normalized = [_normalize(v) for v in vectors]
    clusters: list[list[int]] = []
    for idx, vec in enumerate(normalized):
        placed = False
        for cluster in clusters:
            if len(cluster) >= cap:
                continue
            if any(_cosine(vec, normalized[j]) >= threshold for j in cluster):
                cluster.append(idx)
                placed = True
                break
        if not placed:
            clusters.append([idx])
    return clusters


def is_cluster_eligible(
    timestamps: list[float], *, min_size: int, min_span_days: float
) -> bool:
    """簇是否值得聚合：规模够 **且** 时间跨度够。

    时间跨度门槛的作用：同一天连说五句「我在减脂」不是阶段性事实，
    压成一条会丢掉「具体哪天说了什么」；跨周/跨月反复出现才是。
    """
    if len(timestamps) < max(int(min_size), 2):
        return False
    if not timestamps:
        return False
    span_days = (max(timestamps) - min(timestamps)) / 86400.0
    return span_days >= float(min_span_days)


def pick_archive_members(
    vectors: list[list[float]],
    indices: list[int],
    threshold: float,
    *,
    min_neighbors: int = 3,
    contents: list[str] | None = None,
) -> list[int]:
    """从簇里挑出**核心成员**（与簇内 ≥ min_neighbors 个成员相似）才允许归档。

    为什么不能整簇归档（2026-11-13 实测事故）：单链接聚类会把「独特事实」
    （如「我的车牌号是浙A12345」）拉进某个同主题簇——因为 embedding 基线偏高，
    它与任意一条干草堆的 cos 常 ≥0.70。整簇归档把 50 根针里的 **47 根**一起
    归档了，等于把用户唯一能问的具体事实删掉。

    k-core 的作用：只有「确实反复出现在同一主题里」的条目（与多个邻居都相似）
    才是流水，才值得压成阶段事实；只沾一个邻居的是**边界条目**，保留原文。

    Args:
        contents: 与 `vectors` 同序的原文；提供时**事实锚点一律排除**
            （含数字/编号/邮箱/URL 的记忆永不归档）

    Returns:
        允许归档的下标列表（可能为空 → 该簇不聚合）。
    """
    if len(indices) < 2:
        return []
    normalized = {i: _normalize(vectors[i]) for i in indices}
    core: list[int] = []
    for i in indices:
        if contents is not None and is_fact_anchor(contents[i]):
            continue
        degree = sum(
            1
            for j in indices
            if j != i and _cosine(normalized[i], normalized[j]) >= threshold
        )
        if degree >= max(int(min_neighbors), 1):
            core.append(i)
    return core


def is_member_eligible(*, memory_type: str, explicit_category: str | None) -> bool:
    """单条记忆是否可作为聚合原料。

    显式陈述（`explicit_category` 非空，如 preference/identity/goal）是**结论**，
    不是流水——把它们压进「阶段性事实」会毁掉画像的精确性。
    """
    if explicit_category:
        return False
    return str(memory_type or "").strip().lower() in _FLOW_TYPES


def build_aggregate_metadata(
    *,
    member_ids: list[str],
    timestamps: list[float],
    similarity: float,
    owner_type: str,
) -> dict:
    """构造聚合体的 metadata（证据链 + 时间范围 + 来源标记）。"""
    start = datetime.fromtimestamp(min(timestamps), tz=UTC).isoformat() if timestamps else ""
    end = datetime.fromtimestamp(max(timestamps), tz=UTC).isoformat() if timestamps else ""
    return {
        "aggregated_from": list(member_ids),
        "cluster_size": len(member_ids),
        "time_range": {"start": start, "end": end},
        "aggregation_similarity": round(float(similarity), 4),
        "owner_type": str(owner_type or "user"),
        "source": "topic_aggregate",
    }
