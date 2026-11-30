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
    items = [_item("爱吃辣", "2026-11-20")]
    assert _render_with_change_narrative(items) == ["爱吃辣"]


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
