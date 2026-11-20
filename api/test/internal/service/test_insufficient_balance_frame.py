"""余额拦截帧字段契约：前端消费 observation，缺它会让界面卡在「正在思考」。

实测（2026-11-20 新号）：0 算力账号发第一句话，后端 answer 已落库
「账户余额不足…」，但前端 `data.observation` 为空 → 正文空白。
"""
import json

from internal.service.assistant_agent_service import AssistantAgentService


def _parse(frame: str) -> dict:
    assert frame.startswith("event: error\n")
    data_line = [ln for ln in frame.splitlines() if ln.startswith("data:")][0]
    return json.loads(data_line[5:])


def test_frame_carries_observation_for_frontend():
    frame = next(AssistantAgentService._stream_insufficient_balance(None, "余额不足，请充值"))
    payload = _parse(frame)
    assert payload["observation"] == "余额不足，请充值"
    assert payload["error"] == "余额不足，请充值"
    assert payload["error_code"] == "insufficient_balance"


def test_frame_default_text_is_readable():
    frame = next(AssistantAgentService._stream_insufficient_balance(None))
    payload = _parse(frame)
    assert payload["observation"]
    assert "余额不足" in payload["observation"]
