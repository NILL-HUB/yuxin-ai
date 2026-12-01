"""系统提示词必须告诉模型「`<用户长期记忆>` 块在用户消息里、要先读」。

## 真实缺陷（2026-12-01 生产实测）

记忆召回链路完全正常：

| 环节 | 状态 |
|---|---|
| 写入 | `relationship \| 用户手底下带了六个人` ✅ |
| 检索视图白名单 | `relations`/`profile` 已含 `relationship` ✅ |
| 召回 | 命中「六个人」（787 字符）✅ |
| Digest 缓存 | 命中 640 字符，含「手底下带六个人，其中两个跟用户干了快十年」✅ |
| 注入 | `<用户长期记忆>` 块拼进本轮用户消息 ✅ |

但 Agent 回答「我这边没有存你团队的人员记录」。

## 根因

2026-11 把记忆与时间从 system prompt 移到**当前用户消息**（为了 provider 前缀
缓存能跨轮命中），system 模板里的 `{user_memory}` 传空串后由
`strip_empty_memory_blocks` 删掉整个空块——**system 里再无记忆相关的任何内容**。

而规则第 3 条只写了「参考\`历史对话\`与\`长期记忆\`」，**从未提到
`<用户长期记忆>` 这个新载体**。模型看到一个不认识的 XML 块，又受
「本轮没有召回就不要编造「我记得」」约束，最保守的处理就是忽略它、说没有。

## 修法

规则里明确：
1. `<用户长期记忆>` / `<长期记忆>` 两个标签块由系统注入在用户消息开头；
2. 它们是**已确认事实**，优先级高于模型常识推断；
3. 用户问及自身情况时**必须先在块里查找**，查到就用；
4. **禁止**在块里已写明某项事实时回答「我这边没有记录」（错误否认）。
"""
import yaml
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]


def _prompt(key: str) -> str:
    data = yaml.safe_load(
        (ROOT / "internal/core/prompts/system_prompts.yaml").read_text(encoding="utf-8")
    )
    return next(p["content"] for p in data["prompts"] if p["key"] == key)


class TestMemoryBlockUsageDocumented:
    """两个主模板（有工具/无工具）都必须写明记忆块的用法。"""

    def test_tool_template_documents_block(self):
        content = _prompt("agent_system_prompt_template")
        assert "<用户长期记忆>" in content, "必须提到记忆块标签名"
        assert "系统自动注入" in content, "必须说明它是系统注入的"
        assert "已确认事实" in content, "必须说明它的可信度"
        assert "必须先读完" in content, "必须要求先读完再用"

    def test_no_tool_template_documents_block(self):
        content = _prompt("agent_system_prompt_template_no_tools")
        assert "<用户长期记忆>" in content
        assert "已确认事实" in content

    def test_forbids_false_denial(self):
        """核心：块里有事实时禁止回答「我没有记录」。"""
        for key in ("agent_system_prompt_template", "agent_system_prompt_template_no_tools"):
            content = _prompt(key)
            assert "错误否认" in content, f"{key} 必须禁止错误否认"
            assert "必须先在" in content, f"{key} 必须要求先查记忆块"

    def test_placeholders_preserved(self):
        """改文案不能弄丢模板占位符（历史事故：缩进丢失导致整份提示词失效）。"""
        for key in ("agent_system_prompt_template", "agent_system_prompt_template_no_tools"):
            content = _prompt(key)
            assert "{preset_prompt}" in content
            assert "{long_term_memory}" in content
            assert "{user_memory}" in content

    def test_invisibility_rule_still_present(self):
        """「隐形使用」规则不能被新文案挤掉（它是产品体验要求）。"""
        for key in ("agent_system_prompt_template", "agent_system_prompt_template_no_tools"):
            content = _prompt(key)
            assert "隐形使用" in content
            assert "不要主动说" in content
