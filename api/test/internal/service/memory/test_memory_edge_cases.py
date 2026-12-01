"""记忆系统边缘场景守卫（2026-12-01 深度测试发现）。

## 缺陷一：配额文案误导

`memory_add` 配额是**账号级 24h 窗口 5 次**（`_check_quota` 的 Redis 键不含会话
维度）。但原返回文案是「已达本会话记忆写入上限，请下次对话再记录」——
Agent 据此告诉用户「重开会话就行」，而**重开会话并不会重置**，用户白折腾。

实测原文：
> 「这次没能写进长期记忆，本轮的记忆写入次数已经到上限了。
>   麻烦你下次开...」（用户以为重开就好）

## 缺陷二：同类别不同对象未拆分

摘要提示词 2b 只举例「跨类别必须拆」（胃炎/七个人/只接二手房），
LLM 遇到「同一个主题、多个对象」就不拆了：

```
输入：「我爸72岁有高血压糖尿病，我妈69岁膝盖不好；
      大儿子初三；小女儿小雨三年级学钢琴；老婆李平开小超市」
实际：一条 80+ 字的 relationship，五个人混装
应为：五条
```

后果：问「我爸有什么病」时这条记忆字面匹配不上（五个人混在一起，
向量也被稀释），实测召回质量明显下降。
"""
import yaml
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]


def _prompt(key: str) -> str:
    data = yaml.safe_load(
        (ROOT / "internal/core/prompts/system_prompts.yaml").read_text(encoding="utf-8")
    )
    return next(p["content"] for p in data["prompts"] if p["key"] == key)


class TestQuotaMessageNotMisleading:
    """配额耗尽时的文案不得诱导「重开会话」。"""

    def test_message_says_account_level(self):
        from internal.service.memory import agent_memory_tool as mod

        src = open(mod.__file__, encoding="utf-8").read()
        # 找配额耗尽分支的返回文案
        idx = src.index("_check_quota(self.account_id)")
        block = src[idx: idx + 900]
        assert "24 小时" in block, "必须说明是 24 小时窗口"
        assert "重开会话不会重置" in block, "必须点明重开会话没用（原文案误导点）"
        assert "不会重置" in block

    def test_message_reassures_auto_memory_still_works(self):
        """必须说明「正常聊天仍会自动记住」，否则用户以为系统彻底废了。"""
        from internal.service.memory import agent_memory_tool as mod

        src = open(mod.__file__, encoding="utf-8").read()
        idx = src.index("_check_quota(self.account_id)")
        block = src[idx: idx + 900]
        assert "自动记住" in block or "仍会自动" in block, (
            "必须说明自动记忆路径不受配额影响"
        )

    def test_tool_description_warns_not_to_say_reopen(self):
        from internal.service.memory.agent_memory_tool import MemoryAddTool

        desc = MemoryAddTool.model_fields["description"].default
        assert "不要告诉用户" in desc and "重开" in desc, (
            "工具描述必须显式禁止「重开会话」这种错误说法"
        )


class TestSummaryPromptSplitsByObject:
    """摘要提示词必须要求「按对象拆分」，不只是「按类别拆分」。"""

    def test_prompt_has_object_level_split_rule(self):
        content = _prompt("memory_entity_summary_prompt")
        assert "对象是否不同" in content, (
            "必须给出「按对象判断」的判据——只说「跨类别」时 LLM 会把同类别多对象合并"
        )
        assert "五条" in content, "必须给出家庭多人场景的具体示例"

    def test_prompt_allows_more_than_five_items(self):
        """上限从 5 提到 8：对象多时完整性优先于条数。"""
        content = _prompt("memory_entity_summary_prompt")
        assert "1–8 条" in content, "对象多时需要更多条数"

    def test_prompt_distinguishes_same_object_merge(self):
        """同一对象的多属性**可以**合并（防止拆得过碎）。"""
        content = _prompt("memory_entity_summary_prompt")
        assert "同一对象" in content and "可以合并" in content


class TestSummaryTruncationAllowsLongContent:
    """图节点 summary 截断必须 >= 提示词允许的总长，否则末尾信息静默丢失。"""

    def test_summary_cutoff_at_least_300(self):
        """图节点 summary 字段用 300 截断。

        注意：`summary or event.content[:200]` 是**摘要生成失败时的兜底**，
        不在本守卫范围（那是降级路径，200 字可接受）。
        这里只断言 `_create_episode_node` 的正常路径用 300。
        """
        import inspect

        from internal.service.memory.ledger_writer import LedgerWriter

        src = inspect.getsource(LedgerWriter._create_episode_node)
        assert "content[:300]" in src, (
            "summary 截断必须 >= 300（提示词允许总长 300），否则最后一条要点被切掉"
        )
        assert "content[:200]" not in src, "不得在该方法内保留旧的 200 截断"
