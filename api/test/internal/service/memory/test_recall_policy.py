"""MemoryRecallPolicy 单一权威测试（2026-10-24）。

守住的核心语义：外部资讯不是“无记忆”，而是“只从画像层取与主题相关的偏好”。
新闻/天气偏好必须仍可召回；视频/周报等无关画像必须被挡掉。
"""

from internal.service.memory.recall_policy import MemoryRecallPolicy


def test_news_query_uses_profile_only_and_keeps_news_preference():
    plan = MemoryRecallPolicy.build("搜新闻并汇报三条")

    assert plan.profile_only is True
    # profile 视图（落库画像）+ 带 explicit_category 的显式陈述 Episode；
    # 普通活动流水由 retriever 的画像证据过滤挡掉（见 _is_profile_evidence）。
    assert plan.views == ("profile", "episodes")
    assert plan.include_goals is False
    assert plan.allow_digest_fallback is False
    assert "新闻" in plan.topic_terms
    assert plan.matches_external_topic(
        "用户看新闻偏好：最多三条简洁摘要，优先 AI/技术新闻，并希望每条附深度解读",
        0.40,
    )
    assert not plan.matches_external_topic(
        "用户做视频草稿时先不渲染，打开右侧工作台审阅",
        0.50,
    )


def test_weather_query_matches_weather_preference_not_video():
    plan = MemoryRecallPolicy.build("上海周末天气怎么样？")

    assert plan.profile_only is True
    assert plan.matches_external_topic(
        "用户关注上海天气，常查周末和未来几天的天气", 0.35
    )
    assert not plan.matches_external_topic(
        "用户近期在制作「静心抄经」竖屏短视频", 0.50
    )


def test_self_queries_keep_full_views_and_goals():
    video = MemoryRecallPolicy.build("我最近在做什么视频？")
    weekly = MemoryRecallPolicy.build("我写周报有什么偏好？")

    assert video.profile_only is False
    assert video.include_goals is True
    assert "episodes" in video.views
    assert weekly.profile_only is False
    assert weekly.include_goals is True
    assert "profile" in weekly.views


def test_history_news_query_allows_episodes_for_recall():
    plan = MemoryRecallPolicy.build("我上次让你查的新闻")

    assert plan.profile_only is False
    assert plan.include_goals is True
    assert plan.allow_digest_fallback is True


def test_empty_query_has_no_recall_plan():
    plan = MemoryRecallPolicy.build("")

    assert plan.views == ()
    assert plan.include_goals is False
    assert plan.allow_digest_fallback is False


# ---------------------------------------------------------------- P1 收尾回归

_DIGEST = "【用户记忆摘要】\n- 用户画像：偏好：最喜欢蓝色\n- 近期事件：今天去了公园\n"


def test_imperative_task_with_first_person_verb_is_not_self_reference():
    """「帮我写一个快速排序」中的「我写」是主语，不是「关于我的记忆」。

    P1 真机缺陷：该查询被判为自我指涉，System1 直接返回整份 Digest，
    违反「无关查询不得返回同一份摘要」。
    """
    plan = MemoryRecallPolicy.build("帮我写一个快速排序")

    assert plan.self_reference is False
    assert plan.open_ended_recall is False
    assert plan.digest_allowed(_DIGEST) is False


def test_explicit_memory_recall_still_bypasses_topic_filter():
    plan = MemoryRecallPolicy.build("你记得我什么")

    assert plan.open_ended_recall is True
    assert plan.digest_allowed(_DIGEST) is True
    # 开放式自我追问：任何画像内容都算命中（不再要求字面主题词）。
    assert plan.matches_query_topic("用户看新闻偏好简洁", 0.37) is True


def test_attribute_question_requires_topic_relevance():
    """第一人称属性问句仍需题材过滤，避免整批偏好一起注入。"""
    plan = MemoryRecallPolicy.build("我最喜欢喝什么")

    assert plan.self_reference is True
    assert plan.open_ended_recall is False
    assert plan.matches_query_topic("用户看新闻偏好简洁，最多三条", 0.37) is False
    assert plan.matches_query_topic("用户最喜欢的饮品是青柠气泡水", 0.37) is True


def test_external_unrelated_high_baseline_similarity_is_rejected():
    """实测无关组合（天气 × 新闻偏好）相似度 0.551，不得靠语义兜底放行。"""
    plan = MemoryRecallPolicy.build("上海周末天气怎么样")

    assert plan.profile_only is True
    assert plan.matches_external_topic("用户看新闻偏好简洁，最多三条", 0.551) is False
    assert plan.matches_external_topic("用户关注上海天气，常查周末天气", 0.35) is True



# ---------------------------------------------------------------- 召回预算分档

def test_recall_budget_tiers_by_memory_dependence():
    """记忆越重要，允许的召回预算越长；外部资讯最短。

    预算唯一权威是 `recall_budget_for_plan(plan)`（按已构建的 plan 取档），
    不存在按 query 直接算预算的第二套实现。
    """
    def _budget(query: str) -> float:
        return MemoryRecallPolicy.recall_budget_for_plan(MemoryRecallPolicy.build(query))

    assert _budget("你记得我什么") == 20.0
    assert _budget("上海周末天气怎么样") == 14.0
    assert _budget("帮我写一个快速排序") == 18.0
