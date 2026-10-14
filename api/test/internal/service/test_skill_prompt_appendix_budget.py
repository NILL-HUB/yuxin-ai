"""已绑定技能正文附录（build_skill_prompt_appendix）的长度预算测试。

预算意义：附录进每轮 system prompt（固定成本）；多技能绑定 + 长 readme 必须封顶，
超出按「头 70% + 尾 30%」截断并注明原始长度。
"""

from internal.service.app_runtime_service import (
    SKILL_APPENDIX_MAX_CHARS_PER_SKILL,
    SKILL_APPENDIX_MAX_TOTAL_CHARS,
    AppRuntimeService,
)


def test_appendix_empty_when_no_bindings():
    assert AppRuntimeService.build_skill_prompt_appendix([]) == ""
    assert AppRuntimeService.build_skill_prompt_appendix(None) == ""


def test_appendix_keeps_short_readme_intact():
    appendix = AppRuntimeService.build_skill_prompt_appendix(
        [{"label": "短技能", "readme": "简短指引"}]
    )
    assert "## 已绑定 Skills" in appendix
    assert "### 短技能" in appendix
    assert "简短指引" in appendix
    assert "已截断" not in appendix


def test_appendix_clips_oversized_single_readme():
    long_readme = "前" * 6000 + "尾" * 2000
    appendix = AppRuntimeService.build_skill_prompt_appendix(
        [{"label": "长技能", "readme": long_readme}]
    )
    assert "已截断" in appendix
    assert f"原长度 {len(long_readme)} 字符" in appendix
    # 头尾保留：开头与结尾片段都在
    assert "前" in appendix and "尾" in appendix
    # 单技能段落受单技能上限约束（加上标题与截断标记会略超，但远小于原文）
    assert len(appendix) < SKILL_APPENDIX_MAX_CHARS_PER_SKILL + 500


def test_appendix_respects_total_budget_across_skills():
    bindings = [
        {"label": f"技能{i}", "readme": "内" * 5000} for i in range(5)
    ]
    appendix = AppRuntimeService.build_skill_prompt_appendix(bindings)
    # 总长度封顶：允许截断标记带来少量溢出
    assert len(appendix) <= SKILL_APPENDIX_MAX_TOTAL_CHARS + 1000
