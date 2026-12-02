import asyncio
import importlib
import json

import pytest
from langchain_core.tools import StructuredTool

from internal.exception import FailException
from internal.core.tools.builtin_tools.providers.duckduckgo.duckduckgo_search import DDGInput, duckduckgo_search
from internal.core.tools.builtin_tools.providers.gaode.gaode_weather import GaodeWeatherTool, gaode_weather
from internal.core.tools.builtin_tools.providers.google.google_serper import (
    GoogleSerperArgsSchema,
    google_serper,
)
from internal.core.tools.builtin_tools.providers.time.current_time import CurrentTimeTool, current_time
from internal.core.tools.builtin_tools.providers.time.timezone_converter import timezone_converter
from internal.core.tools.builtin_tools.providers.wikipedia.wikipedia_search import wikipedia_search


def test_gaode_weather_tool_should_cover_success_failure_and_exception(monkeypatch):
    gaode_module = importlib.import_module("internal.core.tools.builtin_tools.providers.gaode.gaode_weather")

    class _FakeResponse:
        def __init__(self, payload, should_raise=False):
            self._payload = payload
            self._should_raise = should_raise

        def raise_for_status(self):
            if self._should_raise:
                raise RuntimeError("boom")

        def json(self):
            return self._payload

    class _FakeSession:
        def __init__(self, responses):
            self.responses = responses
            self.calls = []

        def request(self, **kwargs):
            self.calls.append(kwargs)
            return self.responses.pop(0)

    tool = GaodeWeatherTool()

    monkeypatch.delenv("GAODE_API_KEY", raising=False)
    assert tool._run(city="广州") == "高德开放平台API未配置"

    monkeypatch.setenv("GAODE_API_KEY", "token")
    success_session = _FakeSession(
        [
            _FakeResponse({"info": "OK", "districts": [{"adcode": "440100"}]}),
            _FakeResponse({"info": "OK", "forecasts": [{"date": "2026-02-26"}]}),
        ]
    )
    monkeypatch.setattr(gaode_module.requests, "session", lambda: success_session)
    success = tool._run(city="广州")
    assert json.loads(success)["info"] == "OK"
    assert len(success_session.calls) == 2
    assert success_session.calls[0]["timeout"] == 10
    assert success_session.calls[1]["timeout"] == 10

    failure_session = _FakeSession([_FakeResponse({"info": "FAIL"})])
    monkeypatch.setattr(gaode_module.requests, "session", lambda: failure_session)
    assert tool._run(city="深圳") == "获取深圳天气预报信息失败：行政区查询失败"

    # 覆盖 city 成功但 weather 接口返回非 OK 的分支。
    weather_fail_session = _FakeSession(
        [
            _FakeResponse({"info": "OK", "districts": [{"adcode": "440300"}]}),
            _FakeResponse({"info": "FAIL"}),
        ]
    )
    monkeypatch.setattr(gaode_module.requests, "session", lambda: weather_fail_session)
    assert tool._run(city="深圳") == "获取深圳天气预报信息失败：天气接口返回异常"

    exception_session = _FakeSession([_FakeResponse({}, should_raise=True)])
    monkeypatch.setattr(gaode_module.requests, "session", lambda: exception_session)
    assert tool._run(city="北京") == "获取北京天气预报信息失败：RuntimeError"


def test_gaode_weather_tool_should_cover_timeout_and_missing_city(monkeypatch):
    gaode_module = importlib.import_module("internal.core.tools.builtin_tools.providers.gaode.gaode_weather")
    tool = GaodeWeatherTool()

    assert tool._run(city="") == "获取天气预报信息失败：缺少城市参数"

    class _TimeoutSession:
        def request(self, **kwargs):
            raise gaode_module.requests.Timeout("timeout")

        def close(self):
            return None

    monkeypatch.setenv("GAODE_API_KEY", "token")
    monkeypatch.setattr(gaode_module.requests, "session", lambda: _TimeoutSession())
    assert tool._run(city="上海") == "获取上海天气预报信息失败：请求超时"


def test_current_time_tool_and_factory_should_work():
    tool = CurrentTimeTool()
    result = tool._run(timezone_offset=8)
    # 返回格式为 "本地时间(UTC+8): YYYY-MM-DD HH:MM:SS\nUTC时间: YYYY-MM-DD HH:MM:SS UTC"
    first_line, second_line = result.splitlines()
    assert first_line.startswith("本地时间(UTC+8): ")
    assert second_line.startswith("UTC时间: ")
    local_time = first_line.split("): ", 1)[1]
    assert len(local_time) == 19
    assert local_time[4] == "-" and local_time[7] == "-"
    assert asyncio.run(tool._arun(timezone_offset=8))[:19] == result[:19]
    assert isinstance(current_time(), CurrentTimeTool)
    # 默认时区 = 业务时区（admin runtime_limits → env → 内置默认），与定时任务调度同源
    from internal.core.agent.business_time import business_utc_offset_hours

    offset = business_utc_offset_hours()
    assert tool._run().splitlines()[0].startswith(
        f"本地时间(UTC{'+' if offset >= 0 else ''}{offset}): "
    )


def test_builtin_tool_factories_should_construct_wrapped_tools(monkeypatch):
    google_module = importlib.import_module("internal.core.tools.builtin_tools.providers.google.google_serper")
    ddg_module = importlib.import_module("internal.core.tools.builtin_tools.providers.duckduckgo.duckduckgo_search")
    wiki_module = importlib.import_module("internal.core.tools.builtin_tools.providers.wikipedia.wikipedia_search")
    captured = {}

    class _FakeGoogleWrapper:
        pass

    class _FakeGoogleRun:
        def __init__(self, **kwargs):
            captured["google"] = kwargs

    class _FakeDDGRun:
        def __init__(self, **kwargs):
            captured["ddg"] = kwargs

    class _FakeWikipediaWrapper:
        pass

    class _FakeWikipediaRun:
        def __init__(self, **kwargs):
            captured["wiki"] = kwargs

    monkeypatch.setattr(google_module, "GoogleSerperAPIWrapper", _FakeGoogleWrapper)
    monkeypatch.setattr(google_module, "GoogleSerperRun", _FakeGoogleRun)
    monkeypatch.setattr(ddg_module, "DuckDuckGoSearchRun", _FakeDDGRun)
    monkeypatch.setattr(wiki_module, "WikipediaAPIWrapper", _FakeWikipediaWrapper)
    monkeypatch.setattr(wiki_module, "WikipediaQueryRun", _FakeWikipediaRun)

    google_serper()
    duckduckgo_search()
    wikipedia_search()

    assert captured["google"]["args_schema"] is GoogleSerperArgsSchema
    assert captured["ddg"]["args_schema"] is DDGInput
    assert isinstance(captured["wiki"]["api_wrapper"], _FakeWikipediaWrapper)


def test_gaode_weather_factory_should_return_tool_instance():
    assert isinstance(gaode_weather(), GaodeWeatherTool)


