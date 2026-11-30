"""记忆分类扩展：补 health / relationship / constraint 三类（2026-12-01）。

## 为什么需要（生产语料实测）

真实用户语料里大量内容被迫塞进不合适的类：

| 真实内容 | 原归类 | 问题 |
|---|---|---|
| 「查出胃炎，医生要求戒辣」 | preference/habit | 健康事实被当成口味偏好 |
| 「手下带五个人」「客户多在城西」 | identity | 人际/合作 ≠ 「我是谁」 |
| 「只接二手房翻新」「装修只用立邦漆」 | preference | 硬约束 ≠ 可商量的喜好 |

三类内容记错都会直接造成伤害或事故（推荐了致敏食物、违反客户业务边界），
信息价值高于普通偏好。

## 本次覆盖的接线点（新增分类必须逐一补齐，漏一处即断链）

| 接线点 | 作用 | 漏掉的后果 |
|---|---|---|
| `ExplicitCategory` 枚举 | 定义 | 无法表示 |
| `_EXPLICIT_PATTERNS` 正则 | LLM 的 hint / 降级兜底 | 只能靠 LLM，无兜底 |
| 提示词分类说明 | LLM 判定依据 | LLM 猜错类别 |
| `_PROFILE_EXPLICIT_CATEGORIES` | 决定是否落 FULL | 记忆进日记，画像拿不到 |
| `MemoryWriteService._PROFILE_TYPES` | 决定是否升级 memory_type | 有数据但类型仍是 episode |
| `DECAY_EXEMPTION_BY_CATEGORY` | 衰减豁免 | 健康/约束被当普通事件遗忘 |
| `retention_policy.CATEGORY_EXEMPTION` | 保留策略（引用同一张表） | 两处口径漂移 |
| `ProfileGraphService._map_category` | 落 Trait/Preference 节点 | **静默不进画像**（无报错） |
| `DigestManager._render_explicit_profile` 分组 | Digest 渲染 | 内容被丢弃或混进偏好组 |

本测试逐项锁死。
"""
import pytest

from internal.model.memory_models import ExplicitCategory
from internal.service.memory.encoding_policy import _PROFILE_EXPLICIT_CATEGORIES
from internal.service.memory.explicit_detector import _EXPLICIT_PATTERNS


def _first_category(text: str) -> str:
    """按优先级返回首个命中的类别（模拟 _regex_prescan 的 hits[0]）。"""
    for category, patterns in _EXPLICIT_PATTERNS.items():
        for pattern, _polarity in patterns:
            if pattern.search(text):
                return category.value
    return "none"


# ============================================================
# 接线点 1：枚举定义
# ============================================================


def test_new_categories_exist_in_enum():
    assert ExplicitCategory.HEALTH.value == "health"
    assert ExplicitCategory.RELATIONSHIP.value == "relationship"
    assert ExplicitCategory.CONSTRAINT.value == "constraint"


def test_enum_has_no_duplicate_values():
    values = [c.value for c in ExplicitCategory]
    assert len(values) == len(set(values)), "枚举值不得重复"


# ============================================================
# 接线点 2：正则 + 优先级（health 必须早于 aversion）
# ============================================================


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        # health：疾病 / 医嘱 / 忌口 / 过敏 / 康复
        ("我有胃炎，医生让我戒辣", "health"),
        ("我查出高血压了", "health"),
        ("我对花粉过敏", "health"),
        ("我不能吃海鲜", "health"),
        ("我做过心脏手术", "health"),
        # constraint：只/仅/一律/必须/从不
        ("只接二手房翻新", "constraint"),
        ("装修只用立邦漆，别的一概不用", "constraint"),
        ("必须走公司账户", "constraint"),
        ("我从不接清包", "constraint"),
        # relationship：下属 / 家人 / 客户
        ("我手下带五个人", "relationship"),
        ("我老婆在城西开店", "relationship"),
        ("我的客户主要在城西", "relationship"),
    ],
)
def test_new_categories_are_recognized(text, expected):
    assert _first_category(text) == expected, f"「{text}」应识别为 {expected}"


def test_health_takes_priority_over_aversion_for_allergy():
    """「我对花粉过敏」必须是 health，不是 aversion（2026-12-01 关键修复）。

    过敏是**身体事实**，影响的是安全决策（推荐食物/材料）；
    归进 aversion 会让模型以为「用户不喜欢花粉」，而不是「接触会出事」。
    """
    assert _first_category("我对花粉过敏") == "health"

    # 同时确认 aversion 仍能识别真正的主观喜恶
    assert _first_category("我讨厌花粉") == "aversion"


def test_constraint_does_not_require_subject_prefix():
    """约束表达常省略「我」——「只接二手房翻新」也是约束。

    带「我」前缀的版本曾因正则过严全部漏检（2026-12-01 实测）。
    """
    assert _first_category("只接二手房翻新") == "constraint"
    assert _first_category("我一概不做清包") == "constraint"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        # 旧类别不能被新规则抢走
        ("我很爱吃辣", "preference"),
        ("我讨厌一上来就推销的销售", "aversion"),
        ("我每天早上六点半起床", "habit"),
        ("我姓王，在杭州开面馆", "identity"),
        ("我想学做饭", "goal"),
        ("我擅长算数", "capability"),
        # 普通提问/指令仍不命中
        ("今天杭州天气怎么样", "none"),
        ("帮我算瓷砖用量", "none"),
    ],
)
def test_old_categories_not_hijacked(text, expected):
    assert _first_category(text) == expected, f"「{text}」不该被新规则抢走"


# ============================================================
# 接线点 3~9：下游映射必须全部覆盖新类别
# ============================================================


_NEW = ("health", "relationship", "constraint")


def test_profile_explicit_categories_include_new():
    for category in _NEW:
        assert category in _PROFILE_EXPLICIT_CATEGORIES, (
            f"{category} 必须落 FULL，否则记忆进日记、画像永远拿不到"
        )


def test_write_service_profile_types_match():
    """与 `_PROFILE_EXPLICIT_CATEGORIES` 同源（否则「升级了但没数据」）。"""
    from internal.service.memory.memory_write_service import MemoryWriteService

    assert set(_PROFILE_EXPLICIT_CATEGORIES) == set(MemoryWriteService._PROFILE_TYPES)


def test_decay_exemption_covers_new():
    from internal.service.memory.hebbian_decay import DECAY_EXEMPTION_BY_CATEGORY

    for category in _NEW:
        assert category in DECAY_EXEMPTION_BY_CATEGORY, f"{category} 必须登记衰减豁免"
    # health / constraint 记错会造成伤害，必须强豁免
    assert DECAY_EXEMPTION_BY_CATEGORY["health"] == 0.1
    assert DECAY_EXEMPTION_BY_CATEGORY["constraint"] == 0.1


def test_retention_reuses_same_table():
    """保留策略必须是**同一张表**，不是第二份字面量。

    历史缺陷：两处各写一份、注释却声称「共用同一张表」，新增分类必漏一处，
    行为取决于走哪条路径（衰减豁免了但保留没豁免）。
    """
    from internal.service.memory.hebbian_decay import DECAY_EXEMPTION_BY_CATEGORY
    from internal.service.memory.retention_policy import CATEGORY_EXEMPTION

    assert CATEGORY_EXEMPTION is DECAY_EXEMPTION_BY_CATEGORY, (
        "CATEGORY_EXEMPTION 必须直接引用权威表（同一对象），不得另写一份"
    )


def test_profile_graph_maps_new_categories():
    """画像映射必须覆盖新类别——漏掉会**静默**返回 None，不进画像且无报错。"""
    from internal.service.memory.profile_graph import ProfileGraphService

    service = ProfileGraphService.__new__(ProfileGraphService)
    for category in _NEW:
        node_type, key, _value, label_cn, _polarity = service._map_category(
            category, "neutral", "测试内容"
        )
        assert node_type in ("Trait", "Preference"), (
            f"{category} 必须映射到 Trait/Preference，否则永远进不了画像"
        )
        assert key, f"{category} 必须产出稳定 key（否则 MERGE 去重失效）"
        assert label_cn, f"{category} 必须有中文分组名"


def test_digest_groups_cover_new_categories():
    """Digest 渲染必须给新类别分配独立分组。"""
    from internal.service.memory.digest_manager import DigestManager

    rendered = DigestManager._render_explicit_profile(
        [
            {"category": "health", "polarity": "negative", "content": "查出胃炎，医生让戒辣"},
            {"category": "relationship", "polarity": "neutral", "content": "手下带五个人"},
            {"category": "constraint", "polarity": "neutral", "content": "只用立邦漆"},
        ]
    )
    assert "**健康**" in rendered, "健康必须独立成组，不能混进偏好"
    assert "**关系**" in rendered
    assert "**约束**" in rendered
    assert "胃炎" in rendered and "五个人" in rendered and "立邦" in rendered


# ============================================================
# 接线点：提示词（LLM 判定依据）
# ============================================================


def test_prompt_documents_new_categories():
    """提示词必须说明新类别及其与旧类别的边界，否则 LLM 仍按旧三类猜。"""
    import yaml
    from pathlib import Path

    root = Path(__file__).resolve().parents[4]
    data = yaml.safe_load(
        (root / "internal/core/prompts/system_prompts.yaml").read_text(encoding="utf-8")
    )
    content = next(
        p["content"] for p in data["prompts"] if p["key"] == "memory_explicit_detection_prompt"
    )
    for category in _NEW:
        assert f"**{category}" in content or f"- {category}" in content, (
            f"提示词必须说明 {category} 的定义"
        )
    # 边界说明：过敏归 health 不归 aversion
    assert "过敏" in content and "health" in content
    # 优先级说明：多类同时成立时取哪个
    assert "优先级" in content, "必须给出多类冲突时的优先级，否则 LLM 随机选"


# ============================================================
# 接线点：规则冲突检测必须纳入健康/约束
# ============================================================


class TestConflictDetectionIncludesNewCategories:
    """健康与约束必须参与规则冲突检测。

    ## 缺陷

    `SystemRulePriorityResolver.resolve()` 原逻辑 `if memory_type == "preference"`
    才把记忆当偏好。于是「胃炎忌辣」「只用立邦漆」这类**会约束行为**的记忆
    落进 neutral_facts，与它们相冲突的系统建议**不被检出**。

    同时该文件里并列声明了 `FACTUAL_MEMORY_TYPES = {"secret","event","project"}`
    却从未被引用——「声明一套、执行另一套」的死常量（已删除）。

    ## 为什么 health/constraint 比 preference 更该参与

    系统给出与「胃炎忌辣」冲突的建议（推荐辣菜）是**实质性错误**，
    比「上下文不符合口味」严重得多。
    """

    def test_health_and_constraint_count_as_preference_like(self):
        from internal.service.result_synthesizer_service import SystemRulePriorityResolver

        for mt in ("health", "constraint", "relationship"):
            assert mt in SystemRulePriorityResolver.PREFERENCE_LIKE_MEMORY_TYPES, (
                f"{mt} 必须参与规则冲突检测"
            )

    def test_pure_facts_still_excluded(self):
        from internal.service.result_synthesizer_service import SystemRulePriorityResolver

        for mt in ("secret", "event", "project", "diary", "episode"):
            assert mt not in SystemRulePriorityResolver.PREFERENCE_LIKE_MEMORY_TYPES

    def test_resolve_routes_health_into_preferences(self):
        from internal.service.result_synthesizer_service import SystemRulePriorityResolver

        service = SystemRulePriorityResolver.__new__(SystemRulePriorityResolver)
        out = service.resolve(
            [
                {
                    "knowledge_scope": "user_memory",
                    "memory_type": "health",
                    "content": "2026年10月查出胃炎，医生要求戒辣",
                },
                {
                    "knowledge_scope": "user_memory",
                    "memory_type": "constraint",
                    "content": "装修只用立邦乳胶漆",
                },
                {
                    "knowledge_scope": "user_memory",
                    "memory_type": "event",
                    "content": "上周去了趟工地",
                },
            ]
        )
        contents = " ".join(str(i.get("content") or "") for i in out["user_preferences"])
        assert "胃炎" in contents, "健康记忆必须进偏好区（参与冲突检测）"
        assert "立邦" in contents, "约束记忆必须进偏好区"
        facts = " ".join(str(i.get("content") or "") for i in out["neutral_facts"])
        assert "去了趟工地" in facts, "纯事件记忆仍归中性事实"


# ============================================================
# identity 不许吞掉关系/约束（2026-12-01 生产实测）
# ============================================================


class TestIdentityDoesNotSwallowOtherCategories:
    """identity 正则过宽会吞掉关系与约束表达。

    ## 真实缺陷（生产实测）

    `我(?:姓|做|干|搞|从事|经营|开)(?:着|的)?[一-鿿]` 的结尾 `[一-鿿]`
    匹配**任意汉字**，等于「我+动词+任何字」全中。实测：

    | 输入 | 期望 | 实际 |
    |---|---|---|
    | 我手下带了七个人 | relationship | **identity** |
    | 我的客户主要是二手房业主 | relationship | **identity** |
    | 我只接二手房翻新 | constraint | **identity** |
    | 我在杭州开面馆 | identity | none（漏检） |

    ## 修法

    动词后必须紧跟**行业/职业词**（白名单），并排除「带/管/有/的客户」等
    关系语义；「我在 X 开 Y」允许地点插在中间。
    """

    @pytest.mark.parametrize(
        "text",
        [
            "我手下带了七个人，都在城东干活",
            "我手下带五个人",
            "我的客户主要是二手房业主",
            "我只接二手房翻新，新房一概不接",
            "装修材料我只用立邦的乳胶漆",
        ],
    )
    def test_relationship_and_constraint_not_taken_by_identity(self, text):
        assert _first_category(text) != "identity", (
            f"「{text}」不该被判成 identity——那会让关系/约束事实混进「我是谁」"
        )

    @pytest.mark.parametrize(
        ("text", "expected"),
        [
            ("我做装修的", "identity"),
            ("我姓李", "identity"),
            ("我是干装修这行的", "identity"),
            ("我在杭州开面馆，做了八年", "identity"),
            ("我在城西开店", "identity"),
            ("我从事家装设计", "identity"),
        ],
    )
    def test_real_identity_still_detected(self, text, expected):
        assert _first_category(text) == expected

    @pytest.mark.parametrize(
        "text",
        [
            "我在考虑要不要换工作",
            "我做完了吗",
            "我今天做了三件事",
        ],
    )
    def test_open_ended_verb_phrases_not_identity(self, text):
        """「我在考虑」「我做完了」这类不是身份陈述。"""
        assert _first_category(text) != "identity", f"「{text}」不是身份陈述"


# ============================================================
# 接线点：检索视图白名单必须包含新类别（漏了永远召回不到）
# ============================================================


class TestRetrievalViewsIncludeNewCategories:
    """新增类别必须进检索视图白名单——否则**数据在库里也召回不到**。

    ## 真实缺陷（生产实测，qaclean5）

    `relationship` 记忆写入正确（`user_message | relationship | 手底下带六个人`），
    但问「我团队几个人」时 Agent 回答「查不到你团队的记录」。

    根因：`PolicyRouter` 把这类问题判成 `RELATIONAL` → 只选 `relations` 视图 →
    该视图此前只认 `memory_type='entity'`（图上的实体节点），不认 `relationship`
    类记忆。同时 `profile` 视图（FACTUAL 类提问的默认视图，占比 ~90%）
    的 `pg_memory_types` 也没把三类加进去。

    这类缺陷**没有任何报错**：数据在、分类对、就是检索视图把它们过滤掉了。
    """

    def test_profile_view_includes_all_new(self):
        from internal.service.memory.policy_router import PREDEFINED_VIEWS

        profile = PREDEFINED_VIEWS["profile"]
        for category in _NEW:
            assert category in profile.pg_memory_types, (
                f"{category} 必须进 profile.pg_memory_types——"
                "FACTUAL 类提问（~90%）默认只查 profile，漏了永远召回不到"
            )
            assert category in profile.episode_memory_types, (
                f"{category} 必须进 profile.episode_memory_types（图分支口径）"
            )

    def test_relations_view_includes_relationship(self):
        """「我团队几个人」判成 RELATIONAL → 只查 relations 视图。"""
        from internal.service.memory.policy_router import PREDEFINED_VIEWS

        relations = PREDEFINED_VIEWS["relations"]
        assert "relationship" in relations.pg_memory_types
        assert "relationship" in relations.episode_memory_types

    def test_relational_intent_also_reads_profile(self):
        """RELATIONAL 意图也要查 profile——人际信息也在画像里。"""
        from internal.service.memory.policy_router import (
            PREDEFINED_VIEWS,
            ConversationIntent,
            PolicyRouter,
        )

        router = PolicyRouter.__new__(PolicyRouter)
        from types import SimpleNamespace

        views = router.select_views(
            SimpleNamespace(intent=ConversationIntent.RELATIONAL, confidence=0.9), "u"
        )
        assert "relations" in views and "profile" in views
        assert all(v in PREDEFINED_VIEWS for v in views)

    def test_every_profile_type_covered_by_some_view(self):
        """所有画像类型必须至少被一个视图收录（防后续再加类别时漏掉）。"""
        from internal.service.memory.policy_router import PREDEFINED_VIEWS

        all_types: set[str] = set()
        for view in PREDEFINED_VIEWS.values():
            all_types.update(view.pg_memory_types)
            all_types.update(view.episode_memory_types)

        expected = {
            "preference", "habit", "identity", "goal", "capability", "aversion",
            "health", "relationship", "constraint",
        }
        missing = expected - all_types
        assert not missing, f"这些类型没有任何视图收录，永远召回不到: {missing}"
