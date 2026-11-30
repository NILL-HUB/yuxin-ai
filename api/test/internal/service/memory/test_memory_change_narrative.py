"""记忆变化叙事：同主题新旧合并成「现在 A；此前 B（记录于 时间）」。

## 需求来源（2026-11-30 用户原话）

> 「记忆流水账的问题 AB 都做，并且需要融合优点，这样模型就可以回答
> 『我记得你以前很爱吃辣，但是最近不爱吃了，好像是因为肠胃炎』这种回复……
> 最重要的时间轴标记，不然模型分不清先后次序，不记得是先爱吃辣还是先不爱吃辣。」

## 修复前的问题

`_render_explicit_profile` 把每条记忆平铺成「偏好：爱吃辣、不爱吃辣」——
模型看到两条并列，**不知道哪条是现在、哪条是过去**，也无法叙述「为什么变」。

## 修复后

同主题聚成一条，带明确时间轴：
```
- **偏好**：现在：不爱吃辣了，因为肠胃炎；此前：爱吃辣（记录于 2026-11-20）
```
模型据此可以回答「以前爱、现在不爱、因为肠胃炎」。
"""
from internal.service.memory.digest_manager import (
    _render_with_change_narrative,
    _same_topic,
    _topic_tokens,
)


def _item(text: str, recorded: str = "", polarity: str = "positive") -> dict:
    return {
        "text": text,
        "recorded": recorded,
        "created_at": None,
        "category": "preference",
        "polarity": polarity,
    }


def test_same_topic_detects_preference_change():
    """「爱吃辣」与「不爱吃辣了」必须是同主题（否则无法合并成变化叙事）。"""
    assert _same_topic("爱吃辣", "不爱吃辣了，因为肠胃炎") is True


def test_same_topic_rejects_different_preferences():
    """不同偏好不能被误并为同主题。"""
    assert _same_topic("爱吃辣", "爱喝咖啡") is False
    assert _same_topic("爱吃辣", "喜欢跑步") is False


def test_render_merges_change_into_one_line():
    """同主题多条 → 合成一条「现在：…；此前：…（记录于 …）」。"""
    items = [
        _item("不爱吃辣了，因为肠胃炎", "2026-11-30", "negative"),
        _item("爱吃辣", "2026-11-20", "positive"),
    ]
    rendered = _render_with_change_narrative(items)

    assert len(rendered) == 1, f"应合并成 1 条，实际 {len(rendered)}: {rendered}"
    line = rendered[0]
    assert line.startswith("现在：")
    assert "不爱吃辣了" in line
    assert "此前：" in line
    assert "爱吃辣" in line
    assert "2026-11-20" in line, "历史条目必须带记录日期（时间轴标记）"


def test_render_keeps_unrelated_items_separate():
    """不同主题保持独立条目，不强行合并。"""
    items = [
        _item("爱喝咖啡", "2026-11-30"),
        _item("爱吃辣", "2026-11-20"),
    ]
    rendered = _render_with_change_narrative(items)
    assert len(rendered) == 2


def test_render_single_item_unchanged():
    """单条主题不包装成「现在/此前」，但**带记录日期**（时间轴锚点）。

    日期挂载是 `_render_with_change_narrative` 的唯一职责（2026-12-01 修复）：
    调用方只传 `recorded` 字段，不再预拼进 text（否则日期出现两次）。
    """
    items = [_item("爱吃辣", "2026-11-20")]
    assert _render_with_change_narrative(items) == ["爱吃辣（记录于 2026-11-20）"]


def test_render_caps_history_at_two():
    """同主题历史最多回溯 2 条（再多对回答无帮助，只占 token）。"""
    items = [
        _item("不爱吃辣了", "2026-11-30", "negative"),
        _item("爱吃辣", "2026-11-20"),
        _item("很爱吃辣", "2026-11-10"),
        _item("超级爱吃辣", "2026-11-01"),
    ]
    rendered = _render_with_change_narrative(items)
    assert len(rendered) == 1
    assert rendered[0].count("此前：") == 2, "最多 2 条历史"


def test_render_empty_returns_empty():
    assert _render_with_change_narrative([]) == []


def test_topic_tokens_strips_punctuation_and_keeps_chinese():
    tokens = _topic_tokens("不爱吃辣了，因为肠胃炎！")
    assert "吃辣" in tokens
    assert "肠胃" in tokens
    # 标点不应进入 token
    assert not any("，" in t or "！" in t for t in tokens)


def test_digest_manager_class_is_not_split():
    """守卫：`DigestManager` 的方法不能被「检测式插入」挤出类边界。

    ## 真实事故（2026-11-30）

    为加「变化叙事」在 `_render_explicit_profile` 之后插入了模块级函数，
    结果把类**劈成两段**：`_fetch_entity_profile` 之后的 14 个方法
    （含 `_cache_key`）全部落到模块级。

    **诡异之处**：
    - `ast.parse` 通过（语法合法——4 空格缩进的模块级代码是合法续行）
    - 新加的变化叙事测试全过（它只测新函数）
    - **只有跑 memory 全量才暴露**（31 个测试报 `AttributeError: _cache_key`）

    这条守卫用 AST 检查关键方法**确实在类体内**，防止同类事故再发生。
    """
    import ast
    from pathlib import Path

    import internal.service.memory.digest_manager as module

    src = Path(module.__file__).read_text(encoding="utf-8")
    tree = ast.parse(src)

    target = None
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef) and node.name == "DigestManager":
            target = node
            break
    assert target is not None, "找不到 DigestManager 类"

    method_names = {
        n.name for n in target.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    # 这些是类方法，缺任何一个都说明类被劈开了
    required = {
        "get_digest",
        "invalidate",
        "update_digest",
        "_fetch_profile",
        "_fetch_explicit_memories",
        "_render_explicit_profile",
        "_fetch_entity_profile",
        "_cache_key",
        "_count_tokens",
    }
    missing = required - method_names
    assert not missing, (
        f"DigestManager 缺少方法 {sorted(missing)}——类很可能被插入代码劈成两段"
        f"（当前只有 {len(method_names)} 个方法）"
    )
    assert len(method_names) >= 18, (
        f"DigestManager 方法数异常偏少（{len(method_names)}），检查是否有方法落到模块级"
    )


# ============================================================
# 日期只挂一次（2026-12-01 生产实测缺陷）
# ============================================================


class TestDateRenderedExactlyOnce:
    """日期必须只出现一次——生产实测出现「（记录于 X）（记录于 X）」嵌套。

    ## 缺陷链

    调用方把 `recorded` 拼进 `text`：
        `summary = f"{summary}（记录于 {recorded}）"`
    渲染函数又按 `recorded` 追加一次：
        `suffix = f"（记录于 {recorded}）"`
    → 输出 `…（记录于 2026-12-01）（记录于 2026-12-01）`

    修复：日期挂载收敛到 `_render_with_change_narrative` 的 `_with_date` 一处，
    调用方只传 `recorded` 字段、不拼进 text。
    """

    def test_single_item_has_one_date(self):
        out = _render_with_change_narrative([_item("我特别爱吃辣", "2026-12-01")])
        assert out == ["我特别爱吃辣（记录于 2026-12-01）"]
        assert out[0].count("记录于") == 1, "日期只能出现一次"

    def test_change_narrative_has_one_date_each(self):
        out = _render_with_change_narrative(
            [
                _item("不爱吃辣了，因为肠胃炎", "2026-12-01", "negative"),
                _item("爱吃辣", "2026-11-20", "positive"),
            ]
        )
        assert len(out) == 1, "同主题必须合并成一条变化叙事"
        rendered = out[0]
        assert rendered.count("记录于") == 2, "现在 1 次 + 此前 1 次，共两次"
        assert "（记录于 2026-12-01）（记录于" not in rendered, "不得嵌套叠加"

    def test_no_date_when_recorded_missing(self):
        out = _render_with_change_narrative([_item("我特别爱吃辣", "")])
        assert "记录于" not in out[0]


# ============================================================
# 显式通道优先于落库通道（2026-12-01 修复）
# ============================================================


class TestExplicitChannelTakesPrecedence:
    """有显式陈述时必须用带时间轴的通道，不能被落库通道短路。

    ## 缺陷

    `_fetch_profile` 原实现「落库非空就 return」，而落库通道
    （`get_profile_text` 读 Trait/Preference 节点）**没有时间轴**——
    生产实测画像退化成同主题三条并列，模型无法判断「先爱吃辣还是先不爱吃」。
    """

    @staticmethod
    def _digest_with(monkeypatch, *, explicit_text, stored_text):
        from internal.service.memory import digest_manager as dm_mod

        store: dict = {}

        class _FakeProfileService:
            def __init__(self, neo4j_driver=None):
                pass

            def sync_from_explicit_episodes(self, owner_key):
                store["synced"] = True

            def get_profile_text(self, owner_key):
                return stored_text

        import internal.service.memory.profile_graph as pg_mod

        monkeypatch.setattr(pg_mod, "ProfileGraphService", _FakeProfileService)
        monkeypatch.setattr(dm_mod.settings.consolidation, "profile_enabled", True)

        manager = dm_mod.DigestManager.__new__(dm_mod.DigestManager)
        monkeypatch.setattr(
            manager, "_fetch_explicit_memories", lambda k: explicit_text, raising=False
        )
        monkeypatch.setattr(
            manager, "_fetch_entity_profile", lambda k: "暂无用户画像数据", raising=False
        )
        monkeypatch.setattr(
            manager, "_get_driver", lambda: object(), raising=False
        )
        return manager, store

    def test_explicit_channel_wins_over_stored(self, monkeypatch):
        manager, store = self._digest_with(
            monkeypatch,
            explicit_text="- **偏好**：现在：不太能吃辣（记录于 2026-12-01）；此前：爱吃辣（记录于 2026-11-20）",
            stored_text="- **偏好**：爱吃辣、不爱吃辣、特别爱吃辣",
        )
        out = manager._fetch_profile("u1")

        assert "此前" in out, "必须用带时间轴的显式通道"
        assert "特别爱吃辣、不爱吃辣" not in out, "落库的无时间轴版本不得覆盖显式版本"
        assert store.get("synced") is True, "落库同步仍要执行（维护 Trait/Preference 供其它读路径）"

    def test_stored_used_when_explicit_empty(self, monkeypatch):
        """显式通道为空时（如只有 Agent 写入的画像）回退落库通道。"""
        manager, _ = self._digest_with(
            monkeypatch,
            explicit_text="",
            stored_text="- **偏好**：喜欢简洁的回答",
        )
        out = manager._fetch_profile("u1")
        assert "喜欢简洁的回答" in out


# ============================================================
# 时序必须严格（2026-12-01 生产实测：新旧写反）
# ============================================================


class TestChronologicalOrderIsStrict:
    """变化叙事判定「现在/此前」必须依据真实时间，不能被显著性干扰。

    ## 真实缺陷（生产实测输出）

    ```
    现在：用户表示自己特别爱吃辣、无辣不欢（记录于 2026-12-01）
    此前：陈师傅口味：原本特别爱吃辣，但因胃不好…目前基本不吃辣了（记录于 2026-12-01）
    ```

    **时序完全颠倒**：真实是「以前爱吃 → 现在不吃」，输出却说「现在爱吃」。

    ## 根因

    `_profile_weight = (0.5 + salience) / (1 + age_days/180)` 把显著性与时间
    揉成一个浮点数。同一天写入的条目 age_days 完全相同，权重差异只来自
    salience——「特别爱吃辣」走显式快路径 salience=1.0，于是排在
    「现在基本不吃辣了」之前。

    用户原话正是：「不然模型分不清先爱吃辣还是先不爱吃辣」。
    """

    def test_chronological_sort_ignores_salience(self):
        """同一天的两条：即使旧事实 salience 更高，也必须在后面。"""
        from internal.service.memory.digest_manager import _profile_sort_key

        high_salience_old = {
            "text": "爱吃辣",
            "created_at": "2026-12-01T02:00:00+00:00",
            "salience_score": 1.0,
        }
        low_salience_new = {
            "text": "现在不吃辣了",
            "created_at": "2026-12-01T03:00:00+00:00",
            "salience_score": 0.3,
        }
        ordered = sorted(
            [high_salience_old, low_salience_new],
            key=_profile_sort_key,
            reverse=True,
        )
        assert ordered[0]["text"] == "现在不吃辣了", (
            "严格时间序：更晚写入的必须是「现在」，salience 不得干扰"
        )

    def test_render_puts_latest_first(self):
        """端到端：时间更新的条目渲染为「现在」。"""
        out = _render_with_change_narrative(
            [
                _item("不爱吃辣了，因为肠胃炎", "2026-12-01", "negative"),
                _item("爱吃辣", "2026-11-20", "positive"),
            ]
        )
        assert out[0].startswith("现在：不爱吃辣了"), "最新的必须是「现在」"
        assert "此前：爱吃辣" in out[0]

    def test_missing_timestamp_sorts_last(self):
        """无时间戳的条目排在最后（不臆测它的时间）。"""
        from internal.service.memory.digest_manager import _profile_sort_key

        with_ts = {"created_at": "2026-12-01T00:00:00+00:00", "salience_score": 0.1}
        without_ts = {"created_at": None, "salience_score": 1.0}

        assert _profile_sort_key(with_ts) > _profile_sort_key(without_ts)

    def test_sort_is_stable_for_identical_timestamps(self):
        """同一时刻的两条保持原顺序（不臆测谁更新）。"""
        from internal.service.memory.digest_manager import _profile_sort_key

        a = {"text": "A", "created_at": "2026-12-01T00:00:00+00:00", "salience_score": 0.1}
        b = {"text": "B", "created_at": "2026-12-01T00:00:00+00:00", "salience_score": 0.9}

        ordered = sorted([a, b], key=_profile_sort_key, reverse=True)
        assert [r["text"] for r in ordered] == ["A", "B"], (
            "同一时刻保持原始顺序，不得按 salience 重排（会臆测新旧）"
        )


# ============================================================
# 正负偏好必须在同一组内合并（2026-12-01 修复）
# ============================================================


class TestPolarityMustNotSplitGroups:
    """同 category 的正负偏好必须进同一组，否则变化叙事永远无法成立。

    ## 真实缺陷

    `_render_explicit_profile` 原实现：

    ```python
    if category == "preference" and polarity == "negative":
        groups["厌恶"].append(item)     # 负向偏好 → 厌恶组
    elif category == "preference":
        groups["偏好"].append(item)     # 正向偏好 → 偏好组
    ```

    而变化叙事只在**组内**聚类 → 「爱吃辣」(偏好组) 与「不吃辣了」(厌恶组)
    永远无法合并。用户原话要求的「我记得你以前很爱吃辣，但是最近不爱吃了」
    因此无法实现——**即使 polarity 判对了也不行**。
    """

    @staticmethod
    def _render(records):
        from internal.service.memory.digest_manager import DigestManager

        manager = DigestManager.__new__(DigestManager)
        return manager._render_explicit_profile(records)

    def test_positive_and_negative_preference_merge(self):
        out = self._render(
            [
                {
                    "category": "preference",
                    "polarity": "negative",
                    "content": "不爱吃辣了，因为肠胃炎",
                    "created_at": "2026-12-01T03:00:00+00:00",
                },
                {
                    "category": "preference",
                    "polarity": "positive",
                    "content": "爱吃辣",
                    "created_at": "2026-11-20T03:00:00+00:00",
                },
            ]
        )
        assert out.count("**偏好**") == 1, "正负偏好必须同组（否则无法合并变化叙事）"
        assert "厌恶" not in out, "负向偏好不得被塞进厌恶组"
        assert "现在：" in out and "此前：" in out, "必须渲染成变化叙事"

    def test_aversion_still_separate_group(self):
        """aversion 是独立类别（「讨厌被推销」≠「爱吃辣」），仍单独成组。"""
        out = self._render(
            [
                {
                    "category": "aversion",
                    "polarity": "negative",
                    "content": "讨厌一上来就推销的销售",
                    "created_at": "2026-12-01T03:00:00+00:00",
                },
                {
                    "category": "preference",
                    "polarity": "positive",
                    "content": "爱吃辣",
                    "created_at": "2026-12-01T02:00:00+00:00",
                },
            ]
        )
        assert "**厌恶**" in out, "aversion 必须单独成组"
        assert "**偏好**" in out


class TestPolarityFlipIsAnnotated:
    """极性翻转时必须显式标注方向，模型无需自行推理。"""

    def test_flip_renders_direction(self):
        out = _render_with_change_narrative(
            [
                _item("不爱吃辣了，因为肠胃炎", "2026-12-01", "negative"),
                _item("爱吃辣", "2026-11-20", "positive"),
            ]
        )
        rendered = out[0]
        assert "偏好变化" in rendered, "极性翻转必须显式标注方向"
        assert "喜欢/保持" in rendered and "不喜欢/已停止" in rendered, (
            "方向必须用中文语义表达，不能暴露 positive/negative 英文枚举"
        )

    def test_no_annotation_when_polarity_same(self):
        out = _render_with_change_narrative(
            [
                _item("每天六点半起床去工地", "2026-12-01", "neutral"),
                _item("每天六点起床", "2026-11-20", "neutral"),
            ]
        )
        assert "偏好变化" not in out[0], "极性未变时不该标注方向"

    def test_polarity_cn_covers_unknown(self):
        """未知极性值原样返回（不崩、不吞）。"""
        from internal.service.memory.digest_manager import _polarity_cn

        assert _polarity_cn("weird_value") == "weird_value"
        assert _polarity_cn("") == ""


# ============================================================
# 长综述 vs 短记忆：必须判同主题（2026-12-01 生产实测缺陷）
# ============================================================


class TestLongSummaryVersusShortMemory:
    """「短记忆」与「长综述」必须判为同主题。

    ## 真实缺陷（生产实测数据）

    ```
    A（长综述，59 tokens）:
      「2026年10月（上个月）查出胃炎，医生要求戒辣，目前已基本不碰辣；
        曾是无辣不欢的重口味。相关建议（餐饮推荐、菜品、厨房配置）
        不再往辣上靠，改为清淡、养胃方向。」
    B（短记忆，14 tokens）:
      「用户极爱吃辣，无辣不欢，口味偏重辣」

    交集 = {无辣, 辣不, 不欢, 口味} = 4
    覆盖率 = 4/14 = 0.286 < 0.5  →  判为「不同主题」✗
    ```

    但两者显然讲同一件事（吃辣偏好），导致变化叙事**无法合并**，
    模型只能看到两条孤立事实。

    ## 根因

    bigram 在短句里产生**跨词噪音**：B 切出 `户极`(用户+极爱)、
    `欢口`(不欢+口味)、`辣无`(无辣+无辣不欢) 等组合，它们在长综述里
    不可能出现——13 个「区分度词」里 9 个天然缺失，任何 bigram 判据都失效。

    ## 修法

    长度差距明显（短 ≤ 长的一半）时，改用**实义单字覆盖**判断：
    「同主题」的本质是讲同一样东西，共享的是字而非 bigram 边界。
    仍要求覆盖 ≥ 2 个不同实义字且覆盖率 ≥ 30%，防止单字误并。
    """

    LONG = (
        "2026年10月（上个月）查出胃炎，医生要求戒辣，目前已基本不碰辣；"
        "曾是无辣不欢的重口味。相关建议（餐饮推荐、菜品、厨房配置）"
        "不再往辣上靠，改为清淡、养胃方向。"
    )
    SHORT = "用户极爱吃辣，无辣不欢，口味偏重辣"

    def test_production_case_now_merges(self):
        assert _same_topic(self.LONG, self.SHORT) is True, (
            "生产实测的长综述/短记忆必须判同主题，否则变化叙事永远无法合并"
        )

    def test_production_case_renders_change_narrative(self):
        out = _render_with_change_narrative(
            [
                _item(self.LONG, "2026-12-01", "positive"),
                _item(self.SHORT, "2026-12-01", "positive"),
            ]
        )
        # 极性相同 → 不标注方向，但必须合并成一条「现在/此前」
        assert len(out) == 1, "必须合并成一条"
        assert "现在：" in out[0] and "此前：" in out[0]

    def test_long_summary_other_topic_still_separate(self):
        """长综述与无关主题仍必须分开（补充判据不能放宽成误并）。"""
        assert _same_topic(self.LONG, "我在杭州开面馆做了八年") is False

    def test_length_similar_uses_coverage_not_char_rule(self):
        """长度接近时不走字符补充判据（避免放宽误并）。"""
        assert _same_topic("爱吃辣", "爱喝咖啡") is False

    def test_unrelated_short_pairs_stay_separate(self):
        assert _same_topic("主要接二手房翻新，用立邦乳胶漆", "爱吃辣无辣不欢") is False
