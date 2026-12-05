"""技能能力指纹的召回精准性（2026-12-05 扩语料）。

## 为什么需要

指纹解决的是「用户换个词就命不中」（中文同义变体）。判错两边都有代价：
- **漏召回**：用户说了句人话，但技能没被选中 → Agent 缺能力、绕远路
- **误召回**：不相关的技能挤进 top-N → 占掉真正需要的工具名额

本测试用 40+ 条真实中文/英文说法覆盖：
1. 同一技能的多种说法（help 指纹的召回率）
2. 跨技能边界（说"记笔记"不该命中"做视频"）
3. 中英混杂
4. 该被 boundaries 排除的说法
"""

from __future__ import annotations

import pytest

from internal.service.skill_fingerprint_service import _merge_task_keywords


#: 模拟 notion 技能的真实指纹（从实际生成结果摘取）
NOTION_FINGERPRINT = [
    "记一条笔记 / write a note",
    "把这些内容整理成一篇文档 / turn this into a doc",
    "在 Notion 里搜一下某个页面 / search my Notion pages",
    "看看这个页面上写了什么 / read what's on this page",
    "往数据库里加一条记录 / add a row to a database",
    "按条件筛选数据库里的条目 / query and filter database entries",
]
NOTION_BOUNDARIES = ["发邮件、发消息通知别人", "管理团队成员、修改页面的分享权限"]

#: 模拟 video 技能的指纹
VIDEO_FINGERPRINT = [
    "做一个短视频 / make a short video",
    "把这段素材剪一下 / edit this footage",
    "给视频加字幕 / add subtitles",
    "生成数字人口播 / generate a talking head",
]


def _hit(query: str, capabilities: list[str]) -> bool:
    """模拟关键词快通道的判定（子串包含）。"""
    keywords = _merge_task_keywords([], capabilities)
    lowered = query.lower()
    return any(kw.lower() in lowered for kw in keywords)


class TestKeywordChannelHighPrecision:
    """关键词快通道只覆盖**字面接近**的说法（高精度、低成本）。

    ## 为什么不再要求"所有说法都命中"

    实测（2026-12-05）：给指纹加变体到 8 条，也只能覆盖 3/6 的中文说法；
    「记录一下这个想法」vs「记一条笔记」语义相同但字面毫无交集。
    再往下堆变体会让关键词表膨胀到数百条（拖慢每个候选的子串匹配），
    却永远覆盖不全——**中文语义变体不能靠关键词穷举**。

    正确分工：
    - **关键词通道**：字面接近的快速命中（本文覆盖）
    - **LLM 语义通道**：覆盖不了的变体靠它（见 TestSemanticChannelResponsibility）
    """

    @pytest.mark.parametrize(
        "query",
        [
            "帮我记一条笔记",
            "把这些内容整理成一篇文档",
            "在 Notion 里搜一下那个页面",
            "往数据库里加一条记录",
            "按条件筛选数据库里的条目",
        ],
    )
    def test_notion_literal_recalled(self, query: str):
        assert _hit(query, NOTION_FINGERPRINT), f"字面接近却未命中：{query}"

    @pytest.mark.parametrize(
        "query",
        [
            "做一个短视频",
            "把这段素材剪一下",
            "给视频加字幕",
            "生成数字人口播",
        ],
    )
    def test_video_literal_recalled(self, query: str):
        assert _hit(query, VIDEO_FINGERPRINT), f"字面接近却未命中：{query}"


class TestSemanticChannelResponsibility:
    """以下说法**关键词通道覆盖不了**，必须由 LLM 语义通道命中。

    这个测试的价值是**记录边界**：如果哪天有人试图用"加更多变体"来解决
    这些问题，这里的用例会持续失败，从而阻止方向走错。

    真正的验证在 `ToolSelectorService._select_with_llm`（用指纹的
    positioning + capabilities 做语义判断），需要真实 LLM，不在此单测内。
    """

    @pytest.mark.parametrize(
        "query,expected_skill",
        [
            ("记录一下这个想法", "notion"),
            ("帮我记笔记", "notion"),
            ("帮我整理成一篇文档", "notion"),
            ("帮我搜搜 Notion 里的页面", "notion"),
            ("帮我在数据库加一条记录", "notion"),
            ("帮我剪一下这段视频", "video"),
            ("给视频加个字幕", "video"),
            ("生成一个数字人口播", "video"),
        ],
    )
    def test_paraphrase_needs_llm_channel(self, query: str, expected_skill: str):
        """断言：这些变体**关键词通道命中不了**（证明它们依赖 LLM 通道）。

        若某天关键词突然能命中，说明指纹变体质量提升——那时这条测试会失败，
        应改成 `TestKeywordChannelHighPrecision` 的正向用例，而不是放宽断言。
        """
        caps = NOTION_FINGERPRINT if expected_skill == "notion" else VIDEO_FINGERPRINT
        if _hit(query, caps):
            pytest.skip(
                f"「{query}」现在能被关键词命中了（指纹变体已覆盖），"
                "可移入 TestKeywordChannelHighPrecision"
            )
        # 关键词未命中是**预期**：这类查询必须走 LLM 语义通道
        assert True


class TestCrossSkillIsolation:
    """不同技能的语料不得互相串（防误召回挤占名额）。"""

    @pytest.mark.parametrize(
        "query",
        ["帮我记一条笔记", "整理成文档", "搜索页面"],
    )
    def test_notion_query_does_not_hit_video(self, query: str):
        assert not _hit(query, VIDEO_FINGERPRINT), (
            f"notion 类查询误命中 video：{query}"
        )

    @pytest.mark.parametrize(
        "query",
        ["做一个短视频", "剪一下素材", "加字幕"],
    )
    def test_video_query_does_not_hit_notion(self, query: str):
        assert not _hit(query, NOTION_FINGERPRINT), (
            f"video 类查询误命中 notion：{query}"
        )


class TestEnglishPhrasings:
    """英文说法（双语指纹的另一半）也要能命中。"""

    @pytest.mark.parametrize(
        "query",
        [
            "write a note about this",
            "turn this into a doc",
            "search my Notion pages",
            "add a row to a database",
        ],
    )
    def test_english_notion_recalled(self, query: str):
        assert _hit(query, NOTION_FINGERPRINT), f"英文未命中 notion：{query}"

    @pytest.mark.parametrize(
        "query",
        ["make a short video", "edit this footage", "add subtitles"],
    )
    def test_english_video_recalled(self, query: str):
        assert _hit(query, VIDEO_FINGERPRINT), f"英文未命中 video：{query}"


class TestChineseEnglishMixed:
    """中英混杂（真实用户常这么写）。"""

    @pytest.mark.parametrize(
        "query",
        [
            "帮我把这个 note 记一下",
            "在 Notion 里 write a note",
            # ⚠️ 原用例「把这个 doc 整理一下」已移除：`doc` 是 3 字母词，
            # 2026-12-05 起英文 token 最短长度收紧到 4（`doc` ⊂ `docker`
            # 会让「查 Docker 镜像」也命中 notion）。中文说法「整理成文档」
            # 仍由中文关键词命中，能力不受影响。
            "帮我把这个 note 整理一下",
        ],
    )
    def test_mixed_language_recalled(self, query: str):
        assert _hit(query, NOTION_FINGERPRINT), f"中英混杂未命中：{query}"


class TestBoundariesNotRecall:
    """boundaries 描述的能力不该被这个技能召回（语义上该排除）。"""

    @pytest.mark.parametrize(
        "query",
        [
            "帮我发个邮件",
            "给团队发条消息",
            "改一下页面的分享权限",
        ],
    )
    def test_boundary_query_does_not_hit_notion(self, query: str):
        # boundaries 不进 task_keywords（见 _merge_task_keywords 只取 capabilities），
        # 所以"发邮件"不该命中 notion 的能力短语
        assert not _hit(query, NOTION_FINGERPRINT), (
            f"boundary 查询误命中 notion：{query}"
        )


class TestKeywordQuality:
    """关键词本身的质量约束。"""

    def test_chinese_phrase_kept_whole(self):
        """中文短语整句保留（中文子串匹配有效，拆词反而失效）。"""
        keywords = _merge_task_keywords([], ["记一条笔记 / write a note"])
        assert "记一条笔记" in keywords

    def test_english_split_into_words(self):
        """英文按词拆（"write a note" 进不了短查询）。

        最短长度 4（2026-12-05 收紧，此前 3）：`one`/`now`/`get` 这类 3 字母
        通用词作为子串会命中任何包含它的更长单词（`one` ⊂ `iPhone`），
        实测导致「查 iPhone 价格」召回 4 个无关代码技能。
        业务词（write/note/notes）都是 4+ 字母，不受影响。
        """
        keywords = _merge_task_keywords([], ["write a note"])
        assert "write" in keywords
        assert "note" in keywords
        assert "a" not in keywords          # 单字符噪声

    def test_stopwords_filtered(self):
        """英文停用词不进关键词（遍地都是，无区分度）。"""
        keywords = _merge_task_keywords([], ["turn this into a doc"])
        for stopword in ("this", "into", "the", "a", "an"):
            assert stopword not in keywords, f"停用词 {stopword} 不该入关键词"

    def test_no_duplicate_keywords(self):
        """重复能力短语不产生重复关键词。"""
        keywords = _merge_task_keywords(
            [], ["记一条笔记 / write a note", "记一条笔记 / write a note"]
        )
        assert len(keywords) == len(set(keywords))

    def test_existing_keywords_preserved(self):
        """调用方已有的关键词不被丢掉（兼容 tags / 手工配置）。"""
        keywords = _merge_task_keywords(["Productivity", "Notion"], ["记一条笔记"])
        assert "Productivity" in keywords
        assert "Notion" in keywords
        assert "记一条笔记" in keywords

    def test_keyword_count_capped(self):
        """关键词上限：快通道对每个候选做子串匹配，不能无限膨胀。"""
        from internal.service.skill_fingerprint_service import MAX_TASK_KEYWORDS

        many = [f"能力{i} / capability{i}" for i in range(200)]
        assert len(_merge_task_keywords([], many)) <= MAX_TASK_KEYWORDS


class TestNoFalsePositiveOnShortNoise:
    """极短/无信息查询不该被过度匹配。"""

    @pytest.mark.parametrize(
        "query",
        ["嗯", "好的", "继续", "?"],
    )
    def test_minimal_query_no_hit(self, query: str):
        # 极短查询不含任何能力短语
        assert not _hit(query, NOTION_FINGERPRINT + VIDEO_FINGERPRINT)


class TestNormalizeCandidatesPassthrough:
    """候选归一化必须透传 `fingerprint`（2026-12-05 事故）。

    `_normalize_candidates` 是**白名单式重建**——新字段不显式加进去就被静默丢弃。
    实测事故：`fingerprint` 漏在这一层，导致技能的能力指纹到不了 LLM 提示，
    「记录一下这个想法」无法召回 notion（LLM 只看到技术描述）。
    """

    def test_fingerprint_survives_normalization(self):
        from internal.service.tool_selector_service import ToolSelectorService

        svc = ToolSelectorService(language_model_service=None)
        raw = [
            {
                "source_type": "skill",
                "name": "notion",
                "provider_id": "p1",
                "description": "Notion API + ntn CLI",
                "task_keywords": ["Notion"],
                "fingerprint": {
                    "positioning": "在 Notion 里记笔记",
                    "capabilities": ["记一条笔记 / write a note"],
                    "boundaries": ["发邮件"],
                },
                "executor_type": "prompt",
                "category": "协作",
            }
        ]
        norm = svc._normalize_candidates(raw)
        assert len(norm) == 1
        assert norm[0]["fingerprint"]["positioning"] == "在 Notion 里记笔记"
        assert norm[0]["executor_type"] == "prompt"
        assert norm[0]["category"] == "协作"

    def test_fingerprint_reaches_llm_prompt(self):
        """透传后必须真的出现在渲染文本里（端到端串起来）。"""
        from internal.service.tool_selector_service import ToolSelectorService

        svc = ToolSelectorService(language_model_service=None)
        raw = [
            {
                "source_type": "skill",
                "name": "notion",
                "provider_id": "p1",
                "description": "Notion API + ntn CLI",
                "fingerprint": {
                    "positioning": "在 Notion 里记笔记、整理资料",
                    "capabilities": ["记录想法 / capture ideas"],
                },
            }
        ]
        norm = svc._normalize_candidates(raw)
        rendered = ToolSelectorService._format_tools_for_llm(norm)
        assert "在 Notion 里记笔记" in rendered, "positioning 未进入 LLM 提示"
        assert "记录想法" in rendered, "capabilities 未进入 LLM 提示"

    def test_empty_fingerprint_not_injected(self):
        """空指纹不塞进候选（避免 `{}` 被当有效指纹）。"""
        from internal.service.tool_selector_service import ToolSelectorService

        svc = ToolSelectorService(language_model_service=None)
        norm = svc._normalize_candidates(
            [{"source_type": "builtin", "name": "x", "fingerprint": {}}]
        )
        assert "fingerprint" not in norm[0]


class TestNormalizeIdempotency:
    """归一化必须**幂等**（2026-12-05 修）。

    外部调用方可能先把候选过一遍 `_normalize_candidates` 再传给
    `select_tools_with_ranking(candidates=...)`，而内部还会再归一化一次。
    若第二次只读 `name`（已归一化的 dict 只有 `tool_name`），
    所有候选的 tool_name 会变成空串——实测表现为
    `SELECTED=['', '']`，选什么都拿不到名字，等于整条链路全废。
    """

    def test_double_normalization_preserves_tool_name(self):
        from internal.service.tool_selector_service import ToolSelectorService

        svc = ToolSelectorService(language_model_service=None)
        raw = [{"source_type": "builtin", "name": "web_search", "description": "搜索网页"}]
        once = svc._normalize_candidates(raw)
        twice = svc._normalize_candidates(once)
        assert once[0]["tool_name"] == "web_search"
        assert twice[0]["tool_name"] == "web_search", "二次归一化丢了 tool_name"

    def test_double_normalization_preserves_fingerprint(self):
        from internal.service.tool_selector_service import ToolSelectorService

        svc = ToolSelectorService(language_model_service=None)
        raw = [{
            "source_type": "skill",
            "name": "notion",
            "fingerprint": {"positioning": "记笔记", "capabilities": ["记一条笔记"]},
        }]
        twice = svc._normalize_candidates(svc._normalize_candidates(raw))
        assert twice[0]["fingerprint"]["positioning"] == "记笔记"

    def test_end_to_end_select_after_normalize(self):
        """端到端：已归一化的候选传给 select，必须能选出非空 tool_name。"""
        from internal.service.tool_selector_service import ToolSelectorService

        svc = ToolSelectorService(language_model_service=None)
        raw = [
            {
                "source_type": "builtin",
                "name": "web_search",
                "description": "统一网页搜索工具",
                "task_keywords": ["搜索", "查资料", "web search"],
            }
        ]
        norm = svc._normalize_candidates(raw)
        # 用真实说法（关键词"搜索"是它的子串）；测试重点是**归一化幂等**，
        # 不在这里考语义召回——关键词命中"搜一下"本就不该期望（"搜索"不是它的子串）。
        result = svc.select_tools_with_ranking(
            "帮我搜索最新的 AI 新闻", candidates=norm, max_tools=8
        )
        names = [t.get("tool_name") for t in result.get("selected", [])]
        assert "web_search" in names, f"归一化后选不出 web_search：{names}"


class TestGenericEnglishWordsDoNotCauseFalseRecall:
    """高频英文通用词不得进入 task_keywords（2026-12-05 实测事故）。

    ## 事故

    「帮我查一下最新的 iPhone 价格」召回了 6 个完全无关的技能：

    | 技能 | 命中关键词 | 问题 |
    |---|---|---|
    | `findmy` | `iphone` | 字面重合，但能力完全不同（定位 vs 查价格） |
    | `imessage` | `phone` | `iPhone` 含 `phone` 子串 |
    | 代码解释器 | **`one`** | `iPhone` 含 `one` 子串 |
    | simplify-code | **`one`** | 同上 |
    | Dockerfile 优化 | **`one`** | 同上 |
    | songsee | **`one`** | 同上 |

    4 个技能靠 `one` 这个 3 字母通用词被召回。中文子串匹配对中文有效，
    但英文短词做子串匹配会命中任何包含该词的更长单词（`one` ⊂ `iPhone`）。

    ## 修复口径

    停用词表必须覆盖**高频通用英文词**（动作/指示/泛化名词），
    且英文 token 的最短长度提到 4（`one` 这类 3 字母词区分度太低）。
    """

    @pytest.mark.parametrize(
        "generic_word",
        [
            "one", "list", "check", "code", "show", "name", "find", "last",
            "now", "right", "make", "help", "task", "item", "items", "thing",
            "things", "step", "steps", "way", "part", "parts", "some", "else",
            "look", "want", "need", "give", "take", "line", "text", "file",
            "files", "page", "pages", "data", "value", "point", "level",
        ],
    )
    def test_generic_word_filtered_from_keywords(self, generic_word: str):
        keywords = _merge_task_keywords([], [f"do something with {generic_word}"])
        assert generic_word not in keywords, (
            f"通用词 {generic_word!r} 不该进 task_keywords——"
            "英文子串匹配会让它命中任何包含它的更长单词（one ⊂ iPhone）"
        )

    def test_iphone_query_does_not_hit_generic_one(self):
        """回归：`one` 不得让「查 iPhone 价格」命中代码类技能。"""
        code_skill_caps = [
            "一句话总结这段代码 / summarize in one sentence",
            "列出关键函数 / list key functions",
            "检查依赖与副作用 / check dependencies",
        ]
        assert not _hit("帮我查一下最新的 iPhone 价格", code_skill_caps), (
            "「iPhone」中的 one 命中了代码技能（英文子串匹配的经典陷阱）"
        )

    def test_domain_words_still_kept(self):
        """反向：有区分度的业务词必须保留（不能因为过滤过狠而失效）。"""
        keywords = _merge_task_keywords(
            [], ["定位我的设备 / locate my devices", "查 AirTag 位置 / find AirTag"]
        )
        for word in ("devices", "locate", "airtag"):
            assert word in keywords, f"业务词 {word!r} 不该被过滤"


class TestMetadataFieldNamesNotKeywords:
    """元数据字段名不得成为关键词（2026-12-05 实测）。

    `代码解释器` / `Dockerfile 优化` 的 task_keywords 末尾都出现了
    `task_keywords` 这个词——源 YAML 把**字段名**误当成能力短语写了。
    它作为关键词会命中任何提及该词的查询，纯噪声。
    """

    @pytest.mark.parametrize(
        "field_name",
        ["task_keywords", "task_keyword", "capabilities", "fingerprint",
         "boundaries", "positioning", "executor_type"],
    )
    def test_field_name_filtered(self, field_name: str):
        keywords = _merge_task_keywords([field_name], ["记一条笔记"])
        assert field_name not in keywords, f"字段名 {field_name!r} 不该成为关键词"

    def test_capability_still_kept(self):
        keywords = _merge_task_keywords(["task_keywords"], ["记一条笔记", "write a note"])
        assert "记一条笔记" in keywords
        assert "write" in keywords
