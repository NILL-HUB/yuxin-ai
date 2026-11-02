"""定时任务配置助手的时间上下文：日期换算由系统提供，不反问用户。"""

from internal.service.schedule_intent_parser import ScheduleIntentParser


def test_messages_include_business_time_context():
    parser = ScheduleIntentParser()

    messages = parser._build_messages("系统提示", "明天上午 9 点提醒我开会", [])

    system_content = messages[0].content
    assert "当前时间：" in system_content
    assert "不要反问用户今天是几号" in system_content
    # 必须带绝对日期，否则模型仍无法换算「明天」
    assert system_content.count("-") >= 2
    assert messages[-1].content == "明天上午 9 点提醒我开会"
