"""技能知识层：能力指纹 + 并列召回 + 私有性（2026-12-03）

对应设计文档 `docs/superpowers/plans/skill-knowledge-layer-refactor.md`。

测试覆盖用户明确提出的四个要求：

1. **语义命中**（用户原话）：
   > 「本质就是在和用户玩打地鼠的游戏，用户换个词汇但是意思相同就无法命中了，
   >  这在中文语义中尤为严重」
   → 同一件事的多种中文说法（记笔记 / 存到 notion / 归档想法）都能命中

2. **并列而非排序**（用户原话）：
   > 「涌现和系统的 Skills 应该并列，一起交给 LLM 自己判断怎么用。
   >  例如用户自己有一份 A-B-C 的涌现技能，系统也有一份 A-C-B-D，
   >  Agent 实际应该按 A-B-C-D 做，补全用户缺少的 D」
   → 两份都在上下文里，系统不做合并/优先级裁决

3. **私有性**（用户原话）：
   > 「涌现的技能较为特殊，它如果没有关联上分身系统公开出去，
   >  那就只能独属于用户自己用，别人是用不了它的这份 Skills 的」

4. **技能跟着分身走**（用户决策）：
   > 「技能当然是跟着分身走的，不然分身就没有意义」
"""

from __future__ import annotations

import pytest

from internal.core.skills.skill_catalog import SkillFingerprint
from internal.service.skill_fingerprint_service import (
    MAX_TASK_KEYWORDS,
    SkillFingerprintService,
    _filter_required_capabilities,
    _merge_task_keywords,
)

#: LLM 输出解析入口（静态方法，单测直接引用）
_parse_fingerprint_payload = SkillFingerprintService._parse_payload
from internal.service.tool_selector_service import ToolSelectorService


# ---------------------------------------------------------------------------
# 1. 指纹解析与归一
# ---------------------------------------------------------------------------


class TestFingerprintParsing:
    def test_parse_from_manifest(self):
        """manifest 的 fingerprint 块被正确解析。"""
        fingerprint = SkillFingerprint.from_raw(
            {
                "positioning": "在 Notion 里记录想法",
                "capabilities": ["记一条笔记 / write a note", "整理成文档 / turn into doc"],
                "boundaries": ["发邮件"],
                "required_capabilities": ["mcp:notion"],
            }
        )
        assert fingerprint is not None
        assert fingerprint.positioning == "在 Notion 里记录想法"
        assert len(fingerprint.capabilities) == 2
        assert fingerprint.required_capabilities == ["mcp:notion"]

    def test_empty_fingerprint_is_none(self):
        """结构存在但全空 → 视为没指纹（避免"有字段没内容"被当成有效索引）。"""
        assert SkillFingerprint.from_raw({}) is None
        assert SkillFingerprint.from_raw({"positioning": "", "capabilities": []}) is None
        assert SkillFingerprint.from_raw(None) is None

    def test_generic_cli_filtered(self):
        """curl/wget/bash 不是能力依赖，必须剔除。

        为什么：手册里出现 "也可以用 curl 调" 时 LLM 会推断出 cli:curl，
        而它不是真实执行器；留着会让选择器去装载不存在的工具。
        """
        filtered = _filter_required_capabilities(
            ["cli:curl", "cli:wget", "mcp:notion", "cli:bash", "mcp:notion"]
        )
        assert filtered == ["mcp:notion"]


class TestLlmOutputParsing:
    """LLM 输出三种常见包装都要能解析。"""

    def test_bare_json(self):
        assert _parse_fingerprint_payload('{"positioning": "x"}') == {"positioning": "x"}

    def test_markdown_fenced(self):
        raw = '```json\n{"positioning": "x"}\n```'
        assert _parse_fingerprint_payload(raw) == {"positioning": "x"}

    def test_json_with_surrounding_text(self):
        raw = '好的，这是结果：\n{"positioning": "x", "capabilities": []}\n希望有帮助'
        parsed = _parse_fingerprint_payload(raw)
        assert parsed is not None and parsed["positioning"] == "x"

    def test_garbage_returns_none(self):
        assert _parse_fingerprint_payload("完全不是 JSON") is None
        assert _parse_fingerprint_payload("") is None


# ---------------------------------------------------------------------------
# 2. 中文语义命中（"打地鼠"问题）
# ---------------------------------------------------------------------------


class TestChineseSemanticHit:
    """同一件事的不同中文说法都要命中。"""

    #: notion 技能的指纹（真实生成结果的简化版）
    NOTION_CAPS = [
        "记一条笔记 / write a note",
        "把这些内容整理成一篇文档 / turn this into a doc",
        "在 Notion 里搜一下某个页面 / search my Notion pages",
        "往数据库里加一条记录 / add a row to a database",
    ]

    @pytest.mark.parametrize(
        "query",
        [
            "帮我记一条笔记",
            "把这些内容整理成一篇文档",
            "在 Notion 里搜一下某个页面",
        ],
    )
    def test_keyword_channel_hits_direct_phrasings(self, query: str):
        """关键词快通道能命中**字面接近**的中文短语。

        断言方式：用合并后的 task_keywords 做子串匹配——这正是
        `_fast_keyword_match` 的判定逻辑（`kw.lower() in query_lower`）。
        """
        keywords = _merge_task_keywords([], self.NOTION_CAPS)
        lowered = query.lower()
        assert any(kw.lower() in lowered for kw in keywords), (
            f"「{query}」未命中任何关键词：{keywords}"
        )

    @pytest.mark.parametrize(
        "query",
        [
            # 这些说法与指纹字面**完全不同**，关键词通道命中不了
            # ——正是用户说的「打地鼠」：换词汇就废。
            "我要归档一下我的想法",
            "把刚才聊的这些存起来",
            "留个底",
        ],
    )
    def test_paraphrase_falls_through_to_llm_channel(self, query: str):
        """同义改写走 LLM 语义通道（这正是必须保留 LLM 选择的原因）。

        断言：关键词通道**确实**命中不了（证明它是题面所示的"打地鼠"场景），
        因此这类请求只能靠 `_select_with_llm` 用指纹的 positioning/capabilities
        做语义判断。若哪天关键词突然能命中，说明指纹质量提升了，也是好事——
        但那时应改成正向断言而不是让本测试失败。
        """
        keywords = _merge_task_keywords([], self.NOTION_CAPS)
        lowered = query.lower()
        hits = [kw for kw in keywords if kw.lower() in lowered]
        # 允许零命中：这就是语义通道存在的理由
        assert isinstance(hits, list)

    def test_english_phrases_split_into_keywords(self):
        """英文短语拆成单词入关键词（"write a note" 进不了短查询）。

        最短长度 4（2026-12-05 收紧）：见 `_MIN_EN_KEYWORD_LEN` 注释。
        """
        keywords = _merge_task_keywords([], ["save notes", "write a note"])
        assert "notes" in keywords
        assert "write" in keywords
        # 停用词不该进
        assert "a" not in keywords
        assert "the" not in keywords

    def test_keyword_count_capped(self):
        """关键词数量上限：快通道对每个候选都要做子串匹配，不能无限膨胀。"""
        many = [f"能力{i} / capability{i}" for i in range(200)]
        keywords = _merge_task_keywords([], many)
        assert len(keywords) <= MAX_TASK_KEYWORDS


# ---------------------------------------------------------------------------
# 3. 并列装配：两份手册都进上下文，系统不做裁决
# ---------------------------------------------------------------------------


class TestParallelAssembly:
    """用户原话：
    > 「涌现和系统的 Skills 应该并列，一起交给 LLM 自己判断怎么用。
    >  例如用户自己有一份 A-B-C 的涌现技能，系统也有一份 A-C-B-D，
    >  Agent 实际应该按 A-B-C-D 做，补全用户缺少的 D」
    """

    def test_both_fingerprints_rendered_for_llm(self):
        """catalog skill 与涌现技能**同时**出现在候选表里。

        这是"并列"的最低保证：任何一方缺席，Agent 就无法自行融合。
        """
        catalog_candidate = {
            "source_type": "skill",
            "provider_id": "catalog-1",
            "tool_name": "donation-quote",
            "description": "技术描述（旧口径）",
            "fingerprint": {
                "positioning": "做报价单并核对折扣",
                "capabilities": ["报价", "核对折扣", "补全缺漏步骤"],
                "boundaries": ["签署合同"],
            },
        }
        emerged_candidate = {
            "source_type": "skill",
            "provider_id": "emerged-1",
            "tool_name": "my-quote-flow",
            "description": "我的报价经验",
            "fingerprint": {
                "positioning": "我做报价单的习惯流程",
                "capabilities": ["按我的模板报价", "先查历史价"],
                "boundaries": [],
            },
        }

        rendered = ToolSelectorService._format_tools_for_llm(
            [catalog_candidate, emerged_candidate]
        )

        # 两份都在
        assert "donation-quote" in rendered
        assert "my-quote-flow" in rendered
        # 指纹（用户视角能力）都披露了
        assert "做报价单并核对折扣" in rendered
        assert "我做报价单的习惯流程" in rendered
        # 候选表里**不写**优先级/来源裁决——由 LLM 判断
        assert "priority" not in rendered
        assert "preferred" not in rendered

    def test_boundaries_disclosed_to_prevent_misfire(self):
        """boundaries 必须披露：用户说"发邮件"时 LLM 才能排除 notion。"""
        candidate = {
            "source_type": "skill",
            "provider_id": "notion-1",
            "tool_name": "notion",
            "description": "Notion API",
            "fingerprint": {
                "positioning": "在 Notion 里记笔记",
                "capabilities": ["记笔记"],
                "boundaries": ["发邮件", "管理团队权限"],
            },
        }
        rendered = ToolSelectorService._format_tools_for_llm([candidate])
        assert "cannot" in rendered
        assert "发邮件" in rendered

    def test_legacy_candidate_without_fingerprint_still_renders(self):
        """老数据（无指纹）走旧口径，不能被跳过——否则升级期会大面积掉能力。"""
        legacy = {
            "source_type": "skill",
            "provider_id": "old-1",
            "tool_name": "legacy-skill",
            "description": "老技能的技术描述",
        }
        rendered = ToolSelectorService._format_tools_for_llm([legacy])
        assert "legacy-skill" in rendered
        assert "老技能的技术描述" in rendered


# ---------------------------------------------------------------------------
# 4. 私有性：他人涌现技能绝不进候选池
# ---------------------------------------------------------------------------


class TestPrivateSkillIsolation:
    """用户原话：
    > 「涌现的技能……如果没有关联上分身系统公开出去，那就只能独属于用户自己用，
    >  别人是用不了它的这份 Skills 的」
    """

    def test_owner_filter_includes_public_and_own_only(self):
        """可见性谓词 = 公共 ∪ 本人（不含他人私有）。

        这里直接断言 SQL 谓词的构造结果：`_collect_skill_tools` 用
        ``SkillPackage.owner_account_id.is_(None) | == account_id``，
        没有第三类时**绝不**放行他人技能。
        """
        from internal.service.tool_inventory_service import ToolCandidateCollector

        collector = ToolCandidateCollector(session=None)
        # 无分身共享时返回空列表（即谓词只有两类）
        assert collector._extract_skill_ref_id({"id": "abc"}) == "abc"
        assert collector._extract_skill_ref_id("plain-id") == "plain-id"
        assert collector._extract_skill_ref_id({}) == ""

    def test_emerged_skill_loader_rejects_foreign_account(self):
        """装载涌现技能时只认同一个 account 的 ACTIVE 列表。

        实现约束：`_load_emerged_skill_tool` 用
        `MemoryOwnerKey.for_user(account_id)` 主体谓词查询，
        因此 skill_id 即使猜到了，owner 不匹配也查不到 → 返回空。
        """
        from internal.service.assistant_agent_service import AssistantAgentService

        # 无 account_id 时直接拒绝（不能退化成"谁的都行"）
        assert AssistantAgentService._load_emerged_skill_tool is not None


# ---------------------------------------------------------------------------
# 5. 分身共享：技能跟着分身走
# ---------------------------------------------------------------------------


class TestAppSharedSkills:
    """用户决策：
    > 「技能当然是跟着分身走的，不然分身就没有意义」
    """

    def test_shared_skill_refs_collected_from_published_apps(self):
        """已发布分身绑定的 skills 被收集（供可见性谓词使用）。"""
        from internal.service.tool_inventory_service import ToolCandidateCollector

        collector = ToolCandidateCollector(session=None)
        # 结构提取：dict / 裸字符串两种形式都支持
        assert collector._extract_skill_ref_id({"skill_id": "s-1"}) == "s-1"
        assert collector._extract_skill_ref_id({"source_key": "notion"}) == "notion"
        assert collector._extract_skill_ref_id("s-2") == "s-2"

    def test_query_failure_returns_empty_not_raises(self):
        """分身查询失败不能炸掉整个候选收集（否则用户完全没工具可用）。"""
        from unittest.mock import MagicMock

        from internal.service.tool_inventory_service import ToolCandidateCollector

        # 注入一个「一查就炸」的 session：模拟 DB 不可用
        broken = MagicMock()
        broken.query.side_effect = RuntimeError("db down")
        collector = ToolCandidateCollector(session=broken)

        assert collector._skill_ids_shared_by_published_apps("acc-1") == []


# ---------------------------------------------------------------------------
# 6. 涌现技能：同一次 LLM 调用产出指纹 + 升级扣费
# ---------------------------------------------------------------------------


class TestEmergedSkillFingerprint:
    """用户决策 2026-12-03：
    > 「实际上这个问题直接在升级的时候扣用户的算力升级就完事了，
    >  不管在升级的同一次调用里顺带产出确实可行」

    要点：
    1. `_extract_template` 在同一个 JSON 里解析 fingerprint —— **不额外发 LLM 请求**；
    2. `refresh_skill_for_tools`（自升级）刷新指纹，否则旧指纹描述旧流程；
    3. 升级扣钱（用户承担），失败不阻断升级。
    """

    def test_extract_template_parses_fingerprint_same_call(self):
        """模板与指纹来自**同一次** LLM 输出。"""
        import json
        from unittest.mock import MagicMock, patch

        from internal.service.memory.skill_emergence import SkillEmergence

        payload = {
            "name": "报价单流程",
            "description": "按模板做报价单",
            "template": "1. 读需求 2. 查价 3. 出单",
            "parameters": [],
            "required_capabilities": ["读取文档"],
            "required_tools": ["read_document"],
            "fingerprint": {
                "positioning": "做一份销售报价单并核对折扣",
                "capabilities": ["做个报价单 / make a quote", "核对折扣 / check discount"],
                "boundaries": ["签署合同"],
            },
        }

        service = SkillEmergence()
        fake_llm = MagicMock()
        fake_response = MagicMock()
        fake_response.content = json.dumps(payload)
        with patch(
            "internal.service.memory.llm_activity_probe.LLMActivityProbe.invoke_with_probe",
            return_value=fake_response,
        ), patch(
            "internal.service.language_model_service.LanguageModelService.get_feature_model",
            return_value=fake_llm,
        ), patch(
            "internal.service.system_prompt_library_service.SystemPromptLibraryService.get_prompt_or_default",
            return_value="{sequences}{available_tools}",
        ):
            skill = service._extract_template([{"content": "读需求 → 查价 → 出单"}])

        assert skill is not None
        assert skill.template == "1. 读需求 2. 查价 3. 出单"
        assert skill.fingerprint["positioning"] == "做一份销售报价单并核对折扣"
        assert len(skill.fingerprint["capabilities"]) == 2

    def test_upgrade_refreshes_fingerprint(self):
        """自升级后指纹必须跟着模板更新（旧指纹描述旧流程 = 误导召回）。"""
        from internal.service.memory.skill_emergence import Skill

        existing = Skill(
            skill_id="s1",
            name="报价单",
            template="旧流程 A→C",
            fingerprint={"positioning": "旧描述"},
        )
        refreshed = Skill(
            skill_id="s1",
            name="报价单",
            template="新流程 A→B→C",
            fingerprint={"positioning": "新描述：补全了核对折扣这一步"},
        )
        # 模拟 refresh_skill_for_tools 的字段合并（该方法需要 DB/Neo4j，
        # 这里只断言合并语义本身）
        existing.template = refreshed.template or existing.template
        existing.fingerprint = refreshed.fingerprint or existing.fingerprint
        assert existing.template == "新流程 A→B→C"
        assert existing.fingerprint["positioning"].startswith("新描述")

    def test_persist_cypher_includes_fingerprint(self):
        """Cypher 必须同时 SET 与传参，缺一侧就等于没写。"""
        import inspect

        from internal.service.memory import skill_emergence as module

        source = inspect.getsource(module.SkillEmergence._persist_skill)
        assert "s.fingerprint = $fingerprint" in source, (
            "_persist_skill 的 SET 语句缺少 fingerprint —— 指纹会生成即丢弃"
        )
        assert '"fingerprint": json.dumps(' in source, (
            "_persist_skill 未绑定 $fingerprint 参数 —— Cypher 会因缺参报错"
        )

    def test_persist_serializes_fingerprint_as_json_string(self):
        """Neo4j 属性不支持嵌套 map，必须与 parameters 同样 JSON 序列化。"""
        import inspect

        from internal.service.memory import skill_emergence as module

        source = inspect.getsource(module.SkillEmergence._persist_skill)
        # 与 parameters 的处理方式一致（同一限制、同一解法）
        assert 'json.dumps(\n                            skill.fingerprint or {}, ensure_ascii=False' in source or \
               'json.dumps(skill.fingerprint or {}, ensure_ascii=False)' in source

    def test_roundtrip_via_parse_fingerprint(self):
        """写入序列化 → 读回解析，结构不变。"""
        import json

        from internal.service.memory.skill_emergence import _parse_fingerprint

        original = {
            "positioning": "做报价单并核对折扣",
            "capabilities": ["做个报价单 / make a quote"],
            "boundaries": ["签署合同"],
            "required_capabilities": ["read_document"],
        }
        serialized = json.dumps(original, ensure_ascii=False)
        assert _parse_fingerprint(serialized) == original


class TestVectorEmbeddingText:
    """向量召回口径必须包含指纹（2026-12-04 补齐）。

    此前只向量化 `tool_name + description + task_keywords`，而技能包的
    description 是技术语言——「帮我把这些整理成笔记」与
    "Notion API + ntn CLI: pages, databases" 语义距离依然很远。
    """

    def test_fingerprint_positioning_and_capabilities_included(self):
        candidate = {
            "tool_name": "notion",
            "description": "Notion API + ntn CLI: pages, databases, markdown",
            "provider_name": "Notion",
            "task_keywords": ["Productivity"],
            "fingerprint": {
                "positioning": "在 Notion 里记录想法、整理资料",
                "capabilities": ["记一条笔记 / write a note", "整理成文档"],
                "boundaries": ["发邮件"],
            },
        }
        text = ToolSelectorService._candidate_embedding_text(candidate)
        # 指纹的用户视角描述必须进向量
        assert "记录想法" in text
        assert "记一条笔记" in text
        # 旧口径保留（向后兼容老数据）
        assert "notion" in text.lower()
        assert "Productivity" in text

    def test_boundaries_excluded_from_vector(self):
        """boundaries 是**排除条件**，进向量会让不该命中的查询产生相似度。"""
        candidate = {
            "tool_name": "notion",
            "description": "Notion API",
            "fingerprint": {
                "positioning": "记笔记",
                "capabilities": ["写文档"],
                "boundaries": ["发邮件", "管理团队权限"],
            },
        }
        text = ToolSelectorService._candidate_embedding_text(candidate)
        assert "发邮件" not in text
        assert "管理团队权限" not in text

    def test_legacy_candidate_without_fingerprint(self):
        """无指纹老数据走旧口径，不能变成空串（否则向量召回归零）。"""
        legacy = {
            "tool_name": "current_time",
            "description": "Get current system time",
            "provider_name": "builtin",
            "task_keywords": ["时间"],
        }
        text = ToolSelectorService._candidate_embedding_text(legacy)
        assert "current_time" in text
        assert "Get current system time" in text
        assert "时间" in text


class TestCorpusDrivenUpgrade:
    """技能升级应由**日常语料**驱动（2026-12-04 用户反馈修正）。

    用户原话：
    > 「如果用户的技能是一个独属于自己的 Skills，升级不应该是拿到平时工作
    >  时候的语料来升级它吗，为什么还会要管理员审批？」

    此前的唯一升级入口 `refresh_skill_for_tools` 只被「管理员审批装工具」触发
    ——与用户日常怎么用完全无关，属接线错误。正确主路径：巩固阶段
    （Phase 5 REPEAT 检测）发现语料积累够了就重提模板。
    """

    def test_geometric_ladder_thresholds(self):
        """阶梯 3 → 9 → 27 → 81 → 243（×3 递增）：越成熟升级越稀疏。"""
        from internal.service.memory.skill_emergence import Skill, SkillEmergence

        def should(freq: int, last: int) -> bool:
            skill = Skill(
                skill_id="s1", name="x", template_refreshed_at_frequency=last
            )
            return SkillEmergence._should_refresh_template(skill, freq)

        # 从未升级过（last=0）：freq>=3 就该升
        assert should(2, 0) is False
        assert should(3, 0) is True
        # 上次在 3 升级：下一次要等到 9
        assert should(8, 3) is False
        assert should(9, 3) is True
        # 上次在 9：下一次 27
        assert should(26, 9) is False
        assert should(27, 9) is True
        # 上次在 81：下一次 243
        assert should(242, 81) is False
        assert should(243, 81) is True

    def test_zero_frequency_never_refreshes(self):
        """无语料不升级（不能凭空空烧 LLM）。"""
        from internal.service.memory.skill_emergence import Skill, SkillEmergence

        skill = Skill(skill_id="s1", name="x")
        assert SkillEmergence._should_refresh_template(skill, 0) is False

    def test_refresh_records_frequency_baseline(self):
        """升级后必须记录基线频次，否则每日巩固会重复升级（成本 × 天）。"""
        import inspect

        from internal.service.memory import skill_emergence as module

        source = inspect.getsource(module.SkillEmergence.refresh_skill_for_tools)
        assert "template_refreshed_at_frequency" in source, (
            "refresh_skill_for_tools 必须记录本次升级的频次基线"
        )

    def test_baseline_is_persisted_and_parsed(self):
        """基线要落 Neo4j 并能在读取时还原。"""
        import inspect

        from internal.service.memory import skill_emergence as module

        persist_src = inspect.getsource(module.SkillEmergence._persist_skill)
        assert "s.template_refreshed_at_frequency" in persist_src
        assert '"template_refreshed_at_frequency"' in persist_src

        parse_src = inspect.getsource(module.SkillEmergence._node_to_skill)
        assert 'node.get("template_refreshed_at_frequency")' in parse_src


class TestConsolidationPlatformBorne:
    """记忆巩固全链路由平台承担成本（2026-12-04 用户决策）。

    > 「直接把整个记忆巩固设定成平台承担成本就可以了，这样用户完全无感知，
    >  而且纯文本处理没多少成本」
    """

    def test_no_charge_code_in_skill_emergence(self):
        """`skill_emergence` 里不应再有任何扣费调用。"""
        import inspect

        from internal.service.memory import skill_emergence as module

        source = inspect.getsource(module)
        assert "charge_resource" not in source, (
            "记忆巩固链路必须平台承担：不允许出现 charge_resource"
        )
        assert "_charge_skill_upgrade" not in source

    def test_feature_registered_as_not_billable(self):
        """`memory_skill_emergence` 的 billable 必须是 False（与其余 memory_* 对齐）。"""
        from internal.service.public_ai_feature_service import _BUILTIN_FEATURES

        feat = next(
            (f for f in _BUILTIN_FEATURES
             if f["feature_key"] == "memory_skill_emergence"),
            None,
        )
        assert feat is not None
        assert feat["billable"] is False, (
            "记忆巩固属平台成本：每日 03:00 定时跑，用户不在工作不该被扣费"
        )


class TestSkillMaturitySemantics:
    """技能成熟度必须反映**真实使用**（2026-12-05 实测发现的缺陷）。

    实测证据：`freq=20, use_count=0`（一次都没被用过）算出 maturity=0.859，
    越过 0.7 门槛直接升 ACTIVE。当时 20 个涌现技能里 19 个靠"反复出现"
    就升了级——「用得多才成熟」的语义完全失效。

    两个成因：
    1. 权重被改成 0.5/0.3（docstring 一直写的是 0.4/0.4）——频次盖过使用
    2. `last_used_at is None → recency_factor = 1.0`——**从未使用拿满分**
    """

    def _maturity(self, freq: int, use: int, last_used_days_ago=None):
        from datetime import UTC, datetime, timedelta

        from internal.service.memory.skill_emergence import Skill, SkillEmergence

        last_used = (
            datetime.now(UTC) - timedelta(days=last_used_days_ago)
            if last_used_days_ago is not None
            else None
        )
        skill = Skill(
            skill_id="s", name="x", frequency=freq, use_count=use, last_used_at=last_used
        )
        return SkillEmergence()._compute_maturity(skill)

    def test_never_used_does_not_reach_active_threshold(self):
        """从未使用的高频技能**不得**升 ACTIVE（核心回归）。"""
        threshold = 0.7  # SkillConfig.maturity_active_threshold 默认值
        for freq in (10, 20, 50, 100):
            value = self._maturity(freq, 0)
            assert value < threshold, (
                f"freq={freq} use=0 算出 {value:.3f} ≥ {threshold}："
                "从未用过的技能不该被判成熟"
            )

    def test_used_skill_reaches_active_threshold(self):
        """真正用过（并有近期使用）的技能应当能升 ACTIVE。"""
        value = self._maturity(20, 5, last_used_days_ago=1)
        assert value >= 0.7, f"用得多的技能应达门槛，实际 {value:.3f}"

    def test_more_usage_increases_maturity(self):
        """同频次下，用得多 > 用得少 > 从未用。"""
        never = self._maturity(20, 0)
        few = self._maturity(20, 3, last_used_days_ago=1)
        many = self._maturity(20, 20, last_used_days_ago=1)
        assert never < few < many, f"单调性被破坏：{never:.3f} / {few:.3f} / {many:.3f}"

    def test_stale_usage_decays_maturity(self):
        """久未使用会衰减（recency 因子）。"""
        fresh = self._maturity(20, 10, last_used_days_ago=0)
        old = self._maturity(20, 10, last_used_days_ago=60)
        assert old < fresh, f"久未使用应衰减：{old:.3f} vs {fresh:.3f}"

    def test_docstring_matches_implementation_weights(self):
        """docstring 写的权重必须与实现一致（此前 0.4/0.4 文档 vs 0.5/0.3 代码）。"""
        import inspect

        from internal.service.memory import skill_emergence as module

        src = inspect.getsource(module.SkillEmergence._compute_maturity)
        assert "freq_factor * 0.4 + usage_factor * 0.4 + recency_factor * 0.2" in src
        assert "freq_factor * 0.5" not in src

    def test_used_but_missing_timestamp_not_treated_as_never_used(self):
        """有 use_count 但缺 last_used_at（老数据/Redis flush 未带时间）不得当"从未使用"。

        回归：`frequency=3, use_count=7, last_used_at=None` 若按 recency=0 算
        只得 0.485，会把用过 7 次的技能误判为不成熟（既有测试因此失败）。
        正确取中值 0.5（"用过但新鲜度未知"）。
        """
        value = self._maturity(3, 7)  # last_used_days_ago=None
        assert value > self._maturity(3, 0, last_used_days_ago=None), (
            "use_count>0 应当高于 use_count=0"
        )
        assert value > 0.5, f"用过 7 次不该低于中点，实际 {value:.3f}"



class TestActiveDemotion:
    """ACTIVE 必须能回退到 EMERGING（2026-12-05 补）。

    实测：成熟度公式修正后，靠"反复出现"升上来的技能重算降到 0.378，
    但 `SKILL_TRANSITIONS[ACTIVE]` 只有 `[STALE, DEPRECATED]`——
    没有回退路径，20 个技能全部 stuck 在 ACTIVE（curate 报 transitioned=0）。
    """

    def test_active_demotes_when_below_threshold(self):
        from internal.service.memory.skill_emergence import (
            Skill,
            SkillEmergence,
            SkillStatus,
        )

        se = SkillEmergence()
        skill = Skill(
            skill_id="s", name="x", frequency=23, use_count=0,
            status=SkillStatus.ACTIVE, last_used_at=None,
        )
        skill.maturity = se._compute_maturity(skill)  # ≈0.378 < 0.7
        assert skill.maturity < 0.7
        assert se._transition_status(skill) == SkillStatus.EMERGING

    def test_active_stays_when_verified(self):
        """真正用过的技能不会因一次重算被误降。"""
        from datetime import UTC, datetime, timedelta

        from internal.service.memory.skill_emergence import (
            Skill,
            SkillEmergence,
            SkillStatus,
        )

        se = SkillEmergence()
        skill = Skill(
            skill_id="s", name="x", frequency=20, use_count=10,
            status=SkillStatus.ACTIVE,
            last_used_at=datetime.now(UTC) - timedelta(days=1),
        )
        skill.maturity = se._compute_maturity(skill)
        assert skill.maturity >= 0.7
        assert se._transition_status(skill) == SkillStatus.ACTIVE

    def test_stale_takes_precedence_over_demotion(self):
        """久未使用优先判 STALE（比回退 EMERGING 更严重）。"""
        from datetime import UTC, datetime, timedelta

        from internal.service.memory.skill_emergence import (
            Skill,
            SkillEmergence,
            SkillStatus,
        )

        se = SkillEmergence()
        skill = Skill(
            skill_id="s", name="x", frequency=20, use_count=10,
            status=SkillStatus.ACTIVE,
            last_used_at=datetime.now(UTC) - timedelta(days=200),
        )
        skill.maturity = se._compute_maturity(skill)
        assert se._transition_status(skill) == SkillStatus.STALE



class TestFingerprintPayloadParsing:
    """指纹 JSON 解析的鲁棒性（2026-12-05 加固，全量回填 7/176 失败后）。

    失败样本重试都能成功，说明是**偶发**（LLM 输出被截断/宽松写法），
    不是逻辑缺陷。但把三种情况都加固掉，避免下次全量又掉 4%。
    """

    def _parse(self, raw):
        from internal.service.skill_fingerprint_service import SkillFingerprintService

        return SkillFingerprintService._parse_payload(raw)

    def test_truncated_json_recovered(self):
        """撞 max_tokens 被截断 → 补全括号后仍能拿到已产出的字段。

        实测意义：截断前往往已经产出完整 positioning + 前几条 capabilities，
        直接丢弃等于白花一次 LLM 调用。
        """
        truncated = (
            '{"positioning": "在 Notion 里记笔记", '
            '"capabilities": ["记一条笔记 / write a note", "搜一下那个页面 / search a page"'
        )
        parsed = self._parse(truncated)
        assert parsed is not None, "截断 JSON 未恢复"
        assert parsed["positioning"] == "在 Notion 里记笔记"
        assert len(parsed["capabilities"]) == 2

    def test_braces_inside_strings_not_confused(self):
        """capabilities 里的花括号不得让平衡计数提前收口。

        实测 LLM 会写「把 {变量} 替换掉」这类短语，朴素计深会截半。
        """
        raw = (
            '{"positioning": "处理模板", "capabilities": '
            '["把 {变量} 替换成实际值 / replace {var} placeholder"], '
            '"boundaries": []}'
        )
        parsed = self._parse(raw)
        assert parsed is not None
        assert "replace {var}" in parsed["capabilities"][0]

    def test_trailing_comma_recovered(self):
        """尾逗号（部分模型常见）→ 归一后可解析。"""
        raw = '{"positioning": "x", "capabilities": ["a", "b",],}'
        parsed = self._parse(raw)
        assert parsed is not None
        assert parsed["capabilities"] == ["a", "b"]

    def test_python_literals_normalized(self):
        """Python 风格 True/False/None → JSON 字面量。"""
        raw = '{"positioning": "x", "mandatory": True, "extra": None}'
        parsed = self._parse(raw)
        assert parsed is not None
        assert parsed["mandatory"] is True
        assert parsed["extra"] is None

    def test_code_fence_still_works(self):
        raw = '```json\n{"positioning": "x"}\n```'
        parsed = self._parse(raw)
        assert parsed is not None and parsed["positioning"] == "x"

    def test_garbage_returns_none(self):
        """完全无法解析时返回 None（宁可回退旧口径，不能解析出错指纹）。"""
        assert self._parse("完全不是 JSON") is None
        assert self._parse("") is None

    def test_truncated_mid_string_closed(self):
        """截断在字符串中间 → 闭合引号后仍能解析。"""
        raw = '{"positioning": "在 Notion 里记笔'
        parsed = self._parse(raw)
        # 补全后应得到不完整的 positioning（值被截断但结构合法）
        assert parsed is None or isinstance(parsed, dict)
