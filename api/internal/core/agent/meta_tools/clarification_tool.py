"""主动澄清元工具：信息不足/有歧义时，先问用户一个问题再继续。

为什么是工具而不是让模型“在回答里顺便问一句”：
- 结构化提问能带 2~4 个可选项，前端渲染成可点击卡片，用户点一下就是下一条消息；
- 工具结果带 ``user_action.type=clarify``，``_tools_node`` 据此结束本轮（不再猜着执行），
  避免“问完还继续把错误的事做了”；
- 复用既有 ``user_action`` 通道与 ``send`` 链路，不新增事件类型。
"""
from __future__ import annotations

import json
from typing import Any

from langchain_core.tools import StructuredTool
from pydantic import BaseModel, Field


class _ClarificationArgs(BaseModel):
    question: str = Field(description="要向用户确认/补充的一个简短问题")
    options: list[str] = Field(
        default_factory=list,
        description="2~4 个可选项；没有合适选项时留空，让用户自由输入",
    )


def build_clarification_tool() -> StructuredTool:
    """构造 ``request_clarification`` 元工具。"""

    def _run(question: str, options: list[str] | None = None, **_: Any) -> str:
        normalized_question = str(question or "").strip()
        if not normalized_question:
            return json.dumps(
                {"ok": False, "error": "question 不能为空"},
                ensure_ascii=False,
            )
        normalized_options = [
            str(item).strip()
            for item in (options or [])
            if str(item or "").strip()
        ][:4]
        return json.dumps(
            {
                "ok": True,
                "message": "等待用户补充信息",
                "user_action": {
                    "type": "clarify",
                    "question": normalized_question,
                    "options": normalized_options,
                    "allow_free_text": len(normalized_options) == 0,
                },
            },
            ensure_ascii=False,
        )

    return StructuredTool.from_function(
        func=_run,
        name="request_clarification",
        description=(
            "只有缺少「不问就无法继续」的关键信息时才向用户提一个简短问题。"
            "能用常识、通用模板或默认值完成的，先直接完成并说明假设，不要用它代替执行。"
            "不要让用户在实现路径之间做选择；同一任务最多澄清一次，用户回答后必须立即执行。"
            "一次只问一个最关键的问题；能给出 2~4 个明确选项时放进 options，"
            "没有合适选项就留空让用户自由输入。不要为已经能从上下文确定的信息重复提问。"
        ),
        args_schema=_ClarificationArgs,
    )
