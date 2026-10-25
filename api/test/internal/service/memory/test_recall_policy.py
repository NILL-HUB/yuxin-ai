"""MemoryRecallPolicy 单一权威测试（2026-10-24）。

守住的核心语义：外部资讯不是“无记忆”，而是“只从画像层取与主题相关的偏好”。
新闻/天气偏好必须仍可召回；视频/周报等无关画像必须被挡掉。
"""

from internal.service.memory.recall_policy import MemoryRecallPolicy


def test_news_query_uses_profile_only_and_keeps_news_preference():
    plan = MemoryRecallPolicy.build("搜新闻并汇报三条")

    assert plan.profile_only is True
    assert plan.views == ("profile",)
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
