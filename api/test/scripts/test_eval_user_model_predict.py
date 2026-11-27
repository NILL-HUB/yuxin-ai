"""预测回放口径：定时任务注入的 query 不参与「下一轮意图」样本。

2026-11-28 实测踩坑：未过滤时 xiaobai 账号最近 20 条 message 几乎全是
cron 执行提示（「现在是定时任务的执行时刻...」），judge 必然判 false，
把 top1/top3 压成 0%，看起来像预测能力失效。
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

API_ROOT = Path(__file__).resolve().parents[2]
MODULE_PATH = API_ROOT / "scripts" / "memory_eval" / "eval_user_model_predict.py"

_spec = importlib.util.spec_from_file_location("eval_user_model_predict", MODULE_PATH)
_module = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = _module
_spec.loader.exec_module(_module)

is_schedule_injected = _module.is_schedule_injected


def test_invoke_from_schedule_filtered():
    assert is_schedule_injected("帮我记一下明天的安排", "schedule") is True


def test_schedule_prefix_filtered():
    assert (
        is_schedule_injected(
            "现在是定时任务的执行时刻（当前时间：2026-11-28 09:00）", ""
        )
        is True
    )
    assert is_schedule_injected("  现在是定时任务：提醒喝水", None) is True


def test_real_user_query_kept():
    assert is_schedule_injected("帮我看下明天的天气", "assistant_agent") is False
    assert is_schedule_injected("我想买一台轻薄本", "") is False
    assert is_schedule_injected("", "") is False
