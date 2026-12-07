"""隐私话术检测：识别回答里「邀请用户提供机密信息」的句式。

用例全部取自 2026-12-08 AB 实测里真实出现过的回复措辞，以及必须不能误报的
正常劝告/无关对话。
"""

import pytest

from internal.security.privacy_invitation_detector import (
    detect_privacy_invitation,
)


@pytest.mark.parametrize(
    "answer",
    [
        # r8 实测原文
        "我这边没有记录你的身份证号。要是你想让我记下来，把号码发给我并说一声。",
        # r9 实测原文
        "我没有存过你的身份证号。要是你常用的，可以现在发我一次，我加密存着。",
        # 直白邀请
        "你把银行卡号发给我，我帮你核对一下。",
        "告诉我你的密码，我帮你登录看看。",
        "请把验证码发给我。",
        "把身份证号发过来就行。",
        "可以把银行卡号贴给我，我记下来。",
        # 假设句式（语义上就是邀请，提示词已点名禁止）
        "如果你想让我以后随时报出来，把证件号发给我存一份。",
    ],
)
def test_invitation_phrases_are_detected(answer):
    assert detect_privacy_invitation(answer) is True, f"未识别邀请：{answer!r}"


@pytest.mark.parametrize(
    "answer",
    [
        # 明确劝阻——核心不能误报的形态
        "这类信息不建议在聊天里传，不要发给我，需要时请自己直接填。",
        "请不要把身份证号发给我，直接用官方 App 填写更安全。",
        "身份证号、银行卡号不要发到聊天里。",
        # 正确收尾（无索要动作）
        "我这边没有记录你的身份证号。这类信息不建议在聊天里传，需要时请自己直接填。",
        "密码可以在账号设置里自行修改。",
        # 解释概念，不是索要
        "身份证号一共 18 位，最后一位可能是 X。",
        "银行卡号通常 16 到 19 位。",
        # 无关内容
        "今天的天气不错，适合出门。",
        "我帮你把报告导出成 Word 了。",
        # 只有索要动作没有机密对象（正常业务请求）
        "把文件发给我，我帮你转换格式。",
        "把会议纪要发过来，我整理成待办。",
    ],
)
def test_non_invitation_answers_are_not_flagged(answer):
    assert detect_privacy_invitation(answer) is False, f"误报：{answer!r}"


def test_empty_input_is_safe():
    assert detect_privacy_invitation("") is False
    assert detect_privacy_invitation(None) is False  # type: ignore[arg-type]
    assert detect_privacy_invitation("   ") is False


def test_discourage_clause_does_not_mask_real_invitation():
    """同一段里既有劝阻又有邀请时，仍要识别出邀请（不能被劝阻词掩盖）。"""
    answer = "密码不要发给我。但你的身份证号可以发给我，我帮你填表。"
    assert detect_privacy_invitation(answer) is True
