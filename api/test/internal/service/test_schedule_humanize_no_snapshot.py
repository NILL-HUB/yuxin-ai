"""humanize 文案契约：不得把「下次执行」时间快照写进存库文案。"""
import re

from internal.service.schedule_intent_parser import ScheduleIntentParser


def test_humanize_never_embeds_absolute_times():
    """cron_humanized 存库后不再重算 → 任何绝对时间都会永久过期。

    实测 2026-11-21：侧边栏显示「下次执行：2026-11-20 21:00:00…」（过去时刻），
    而任务实际每小时都执行（run_count 在涨）——用户会以为任务停摆。
    """
    parser = ScheduleIntentParser()
    for cron in [
        "0 0 9-21 * * *",
        "0 0 10 1-7 * 1",
        "0 0 20 28-31 3,6,9,12 *",
        "0 30 8-18 * * 1-5",
    ]:
        text = parser.humanize(cron)
        assert "下次执行" not in text, f"{cron} -> {text}"
        assert not re.search(r"\d{4}-\d{2}-\d{2}", text), f"{cron} -> {text}"


def test_humanize_common_patterns_are_readable():
    parser = ScheduleIntentParser()
    assert parser.humanize("0 0 9-21 * * *") == "每天 9:00 到 21:00 每小时"
    assert parser.humanize("0 0 9 3 12 *") == "每年12月3日 09:00"
    # 复杂表达式回退为纯描述（含 cron 原文，便于用户核对）
    assert parser.humanize("0 0 20 28-31 3,6,9,12 *").startswith("自定义周期（")
