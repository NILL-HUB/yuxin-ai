"""硬约束必须常驻注入（2026-12-01 生产实测缺陷）。

## 真实缺陷

同一件事换个问法就答不上：

| 问法 | 结果 |
|---|---|
| 「我报价**怎么算**的？」 | 深检不命中 → Agent 答「我这边没有关于你的报价算法的记录」 |
| 「我报价**按什么算**」 | 命中 → 正确 |

而 Digest 里一直明确写着：「- **约束**：报价一律按平米算，不按天算」。

根因：`need=full` 档走深检（向量/词面/图扩展），**完全不读 Digest**；
而 `constraint`（业务硬规则）与 `health`（健康限制）的语义是
「**无论问什么都要遵守**」，不应依赖相关性召回。

## 修法

full 档在深检结果之外，追加 `_hard_rule_segment()` 截出的
「约束 + 健康」两段（硬上限 420 字，来自已缓存的 Digest，零额外查询）。
"""
import inspect
from unittest.mock import patch

import pytest


class TestHardRuleSegmentExtraction:
    def _make_digest(self) -> str:
        return (
            "# 用户记忆摘要\n\n"
            "## 用户画像\n\n"
            "- **偏好**：喜欢实木家具（记录于 2026-12-01）\n"
            "- **关系**：手底下带六个人（记录于 2026-12-01）\n"
            "- **约束**：报价一律按平米算，不按天算（记录于 2026-12-01）\n"
            "- **约束**：从来不接清包的活（记录于 2026-12-01）\n"
            "- **健康**：腰椎有伤，不能搬重物（记录于 2026-12-01）\n"
        )

    def test_extracts_constraint_and_health(self):
        from internal.service.memory import user_memory_recall as mod

        with patch(
            "app.http.asgi_app._get_service"
        ) as get_service:
            get_service.return_value.get_digest.return_value = self._make_digest()
            seg = mod._hard_rule_segment("owner-1")

        assert "必须遵守的约束与健康限制" in seg
        assert "报价一律按平米算" in seg
        assert "腰椎有伤" in seg

    def test_excludes_preference_and_relationship(self):
        from internal.service.memory import user_memory_recall as mod

        with patch("app.http.asgi_app._get_service") as get_service:
            get_service.return_value.get_digest.return_value = self._make_digest()
            seg = mod._hard_rule_segment("owner-1")

        assert "实木家具" not in seg, "偏好不常驻（体积大且与具体问题相关）"
        assert "手底下带六个人" not in seg, "关系不常驻（同理）"

    def test_respects_max_chars(self):
        from internal.service.memory import user_memory_recall as mod

        with patch("app.http.asgi_app._get_service") as get_service:
            get_service.return_value.get_digest.return_value = self._make_digest()
            seg = mod._hard_rule_segment("owner-1", max_chars=60)

        assert len(seg) <= 60

    def test_empty_digest_returns_empty(self):
        from internal.service.memory import user_memory_recall as mod

        with patch("app.http.asgi_app._get_service") as get_service:
            get_service.return_value.get_digest.return_value = ""
            assert mod._hard_rule_segment("owner-1") == ""

    def test_no_hard_rules_returns_empty(self):
        from internal.service.memory import user_memory_recall as mod

        with patch("app.http.asgi_app._get_service") as get_service:
            get_service.return_value.get_digest.return_value = (
                "# 摘要\n\n- **偏好**：喜欢实木\n"
            )
            assert mod._hard_rule_segment("owner-1") == ""

    def test_failure_is_silent(self):
        from internal.service.memory import user_memory_recall as mod

        with patch("app.http.asgi_app._get_service") as get_service:
            get_service.side_effect = RuntimeError("boom")
            assert mod._hard_rule_segment("owner-1") == ""


class TestFullTierInjectsHardRules:
    def test_full_branch_appends_hard_rules(self):
        """full 档必须在深检结果后追加硬约束段。"""
        from internal.service.memory import user_memory_recall as mod

        src = inspect.getsource(mod.start_user_memory_recall)
        assert "_hard_rule_segment(" in src, "full 档必须调用硬约束截取"
        # 必须在 full 分支（f_recall.result() 之后）
        full_idx = src.index("f_recall.result(),")
        hard_idx = src.index("hard_rules = _hard_rule_segment")
        assert hard_idx > full_idx, "硬约束必须在深检结果之后追加"

    def test_profile_branch_does_not_duplicate(self):
        """profile 档已经注入整份 Digest（含约束段），不得重复追加。"""
        from internal.service.memory import user_memory_recall as mod

        src = inspect.getsource(mod.start_user_memory_recall)
        profile_start = src.index("if need.need == NEED_PROFILE:")
        profile_end = src.index("hard_rules = _hard_rule_segment")
        profile_block = src[profile_start:profile_end]
        assert "_hard_rule_segment" not in profile_block, (
            "profile 档已含整份 Digest，再追加会造成重复"
        )


class TestDigestFormatTolerance:
    """必须同时兼容「模板拼接」与「LLM 精炼」两种 Digest 格式。

    ## 真实缺陷（2026-12-01 实测）

    第一版只匹配 `- **约束**：xxx`（模板拼接的形态），但**线上走的是 LLM
    精炼版**——结构被模型改写成分组标题 + 列表，或去掉加粗。结果
    `_hard_rule_segment` 恒返回空串，修复等于没生效。
    """

    def _seg(self, digest: str, max_chars: int = 420) -> str:
        from unittest.mock import patch

        from internal.service.memory import user_memory_recall as mod

        with patch("app.http.asgi_app._get_service") as gs:
            gs.return_value.get_digest.return_value = digest
            return mod._hard_rule_segment("owner-1", max_chars=max_chars)

    def test_template_format_with_bold(self):
        seg = self._seg(
            "# 摘要\n\n- **约束**：报价按平米算\n- **健康**：腰椎有伤\n"
        )
        assert "报价按平米算" in seg and "腰椎有伤" in seg

    def test_no_bold_format(self):
        """LLM 精炼可能去掉加粗。"""
        seg = self._seg("# 摘要\n\n- 约束：报价按平米算\n- 健康：腰椎有伤\n")
        assert "报价按平米算" in seg

    def test_heading_section_format(self):
        """LLM 精炼可能改成分组标题 + 列表。"""
        digest = (
            "# 用户记忆摘要\n\n"
            "## 用户画像\n\n- 喜欢实木家具\n\n"
            "## 业务约束\n\n"
            "- 报价一律按平米算\n"
            "- 只接杭州城西\n\n"
            "## 近期事件\n\n- 无\n"
        )
        seg = self._seg(digest)
        assert "报价一律按平米算" in seg, "分组标题下的列表必须被识别"
        assert "只接杭州城西" in seg
        assert "喜欢实木家具" not in seg, "偏好段不得混入"
        assert "近期事件" not in seg

    def test_health_heading_section(self):
        digest = "## 健康状况\n\n- 腰椎有伤，不能搬重物\n\n## 其他\n\n- 无关内容\n"
        seg = self._seg(digest)
        assert "腰椎有伤" in seg
        assert "无关内容" not in seg


class TestRefinePromptKeepsCategoryPrefix:
    """精炼提示词必须要求保留「分类前缀」（否则硬约束识别失效）。

    ## 真实缺陷（2026-12-01 实测）

    模板渲染出的 Digest 是分组的：
    ```
    - **约束**：报价一律按平米算，不按天算。
    - **健康**：腰椎有伤，不能搬重物。
    ```

    但 `memory_digest_refine_prompt` 的固定章节只有「用户画像 / 已习得技能 /
    长期主题 / 近期事件 / 待办任务」——**没有约束/健康这些分组**。LLM 于是把
    所有条目压进 `## 用户画像` 下的扁平列表：

    ```
    - 报价一律按平米算，不按天算。（记录于 2026-12-01）
    - 腰椎有伤…（记录于 2026-12-01）
    ```

    「约束」「健康」字样完全消失 → `_hard_rule_segment` 恒返回空 →
    「我身体有什么要注意的」答不上来。
    """

    def test_prompt_requires_category_prefix(self):
        import yaml
        from pathlib import Path

        root = Path(__file__).resolve().parents[4]
        data = yaml.safe_load(
            (root / "internal/core/prompts/system_prompts.yaml").read_text(encoding="utf-8")
        )
        content = next(
            p["content"] for p in data["prompts"]
            if p["key"] == "memory_digest_refine_prompt"
        )
        assert "分类前缀" in content, "必须要求保留分类前缀"
        assert "**健康**" in content and "**约束**" in content, "必须给出具体示例"
        assert "禁止把所有条目压成无分类的扁平列表" in content, "必须明确禁止扁平化"

    def test_prompt_lists_all_categories(self):
        import yaml
        from pathlib import Path

        root = Path(__file__).resolve().parents[4]
        data = yaml.safe_load(
            (root / "internal/core/prompts/system_prompts.yaml").read_text(encoding="utf-8")
        )
        content = next(
            p["content"] for p in data["prompts"]
            if p["key"] == "memory_digest_refine_prompt"
        )
        for cat in ("偏好", "厌恶", "习惯", "身份", "目标", "能力", "健康", "关系", "约束"):
            assert cat in content, f"必须列出分类 {cat}"
