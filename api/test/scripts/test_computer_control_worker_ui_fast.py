"""computer_control_worker 的 ui_* 快速路径接入测试（mock UIA，纯逻辑）。"""

from __future__ import annotations

import time

import pytest

from scripts import computer_control_worker as ccw
from scripts import ui_fast_path as ufp


@pytest.fixture(autouse=True)
def _reset_ui_state():
    ccw._reset_ui_fast_state()
    yield
    ccw._reset_ui_fast_state()


def _layer(hwnd=111, title="计算器"):
    nodes = [
        {"index": 0, "path": "root", "role": "Window", "name": title, "value": "",
         "automation_id": "", "bbox": [0, 0, 800, 600], "enabled": True, "offscreen": False},
        {"index": 1, "path": "0", "role": "Button", "name": "7", "value": "",
         "automation_id": "", "bbox": [10, 10, 110, 40], "enabled": True, "offscreen": False},
        {"index": 2, "path": "1", "role": "Button", "name": "=", "value": "",
         "automation_id": "", "bbox": [200, 10, 300, 40], "enabled": True, "offscreen": False},
        {"index": 3, "path": "2", "role": "Edit", "name": "Name", "value": "",
         "automation_id": "", "bbox": [100, 100, 300, 140], "enabled": True, "offscreen": False},
    ]
    stream = ufp.build_stream_from_nodes(nodes, title, [0, 0, 800, 600])
    return {
        "key": str(hwnd),
        "hwnd": hwnd,
        "title": title,
        "window_rect": [0, 0, 800, 600],
        "stream_text": stream["stream_text"],
        "elements": stream["elements"],
        "lines": stream["lines"],
        "fingerprint": ufp.strict_fingerprint(stream["stream_text"]),
        "structural_fingerprint": ufp.structural_fingerprint(stream["elements"]),
        "created_at": time.time(),
        "capture_ms": 1.0,
        "serialize_ms": 0.5,
        "truncated": False,
        "stats": stream["stats"],
    }


def _fake_success(**kwargs):
    return {
        "ok": True,
        "action": kwargs.get("action", {}).get("action"),
        "matched": {"role": "Button", "name": kwargs.get("action", {}).get("name")},
        "method": "invoke",
        "backend": "uia_fast",
        "elapsed_ms": 1.0,
    }


class TestUiFastValidation:
    def test_ui_observe_defaults_and_selectors(self):
        actions, error = ccw._validate_actions(
            [{"action": "ui_observe", "title": "  记事本  ", "include_stream": "false"}]
        )
        assert error == ""
        item = actions[0]
        assert item["action"] == "ui_observe"
        assert item["title"] == "记事本"
        assert item["include_stream"] is False
        assert item["refresh"] is True

    def test_ui_observe_selector_validation(self):
        _, error = ccw._validate_actions([{"action": "ui_observe", "hwnd": "abc"}])
        assert "hwnd 需为整数" in error
        _, error = ccw._validate_actions([{"action": "ui_observe", "pid": 0}])
        assert "正整数" in error
        _, error = ccw._validate_actions([{"action": "ui_observe", "include_stream": "maybe"}])
        assert "需为布尔值" in error
        actions, error = ccw._validate_actions(
            [{"action": "ui_observe", "hwnd": "123", "pid": "456", "window_id": "789"}]
        )
        assert error == ""
        assert actions[0]["hwnd"] == 123 and actions[0]["pid"] == 456
        assert actions[0]["window_id"] == 789
        _, error = ccw._validate_actions([{"action": "ui_observe", "window_id": "win-abc"}])
        assert "window_id 需为整数" in error
        _, error = ccw._validate_actions([{"action": "ui_observe", "window_id": True}])
        assert "window_id 需为整数" in error
        _, error = ccw._validate_actions([{"action": "ui_observe", "window_id": 0}])
        assert "正整数" in error

    def test_ui_click_and_set_value_normalization(self):
        actions, error = ccw._validate_actions(
            [{"action": "ui_click", "name": " 7 ", "role": "ButtonControl", "dry_run": "true", "hwnd": 10}]
        )
        assert error == ""
        item = actions[0]
        assert item["action"] == "ui_click"
        assert item["name"] == "7" and item["role"] == "Button"
        assert item["dry_run"] is True and item["hwnd"] == 10

        actions, error = ccw._validate_actions(
            [{"action": "ui_set_value", "name": "Name", "value": "小钰", "hwnd": 10}]
        )
        assert error == ""
        item = actions[0]
        assert item["action"] == "ui_set_value"
        assert item["text"] == "小钰"

        _, error = ccw._validate_actions([{"action": "ui_set_value", "name": "Name"}])
        assert "需要 text" in error
        _, error = ccw._validate_actions([{"action": "ui_click", "name": ""}])
        assert "需要 name" in error
        _, error = ccw._validate_actions([{"action": "ui_set_value", "name": "Name", "text": "x" * 4001}])
        assert "4000" in error

    def test_ui_actions_cannot_mix_with_legacy_actions(self):
        _, error = ccw._validate_actions(
            [{"action": "ui_observe", "hwnd": 1}, {"action": "move", "x": 1, "y": 2}]
        )
        assert "不能与其它动作混排" in error

    def test_ui_execute_plan_ndjson(self):
        plan = '```json\n{"action":"ui_click","name":"7"}\n{"action":"ui_set_value","name":"Name","text":"Bob"}\n```'
        actions, error = ccw._validate_actions([{"action": "ui_execute_plan", "plan": plan, "hwnd": 111}])
        assert error == ""
        item = actions[0]
        assert item["action"] == "ui_execute_plan"
        assert [s["action"] for s in item["steps"]] == ["click", "set_value"]
        assert item["steps"][1]["text"] == "Bob"
        assert item["dry_run"] is False
        assert item["stop_on_error"] is True
        assert item["refresh_after"] is True
        assert item["include_stream"] is True

    def test_ui_execute_plan_steps_list_and_boolean_overrides(self):
        actions, error = ccw._validate_actions(
            [
                {
                    "action": "ui_execute_plan",
                    "steps": [
                        {"action": "ui_click", "name": "7", "dry_run": "false"},
                        {"action": "ui_click", "name": "=", "dry_run": True},
                    ],
                    "stop_on_error": "false",
                    "refresh_after": 0,
                }
            ]
        )
        assert error == ""
        item = actions[0]
        assert item["steps"][0]["dry_run"] is False
        assert item["steps"][1]["dry_run"] is True
        assert item["stop_on_error"] is False
        assert item["refresh_after"] is False

    def test_ui_execute_plan_rejects_bad_plan_or_step(self):
        _, error = ccw._validate_actions(
            [{"action": "ui_execute_plan", "plan": '{"action":"ui_click","name":"7"}\nnot-json\n'}]
        )
        assert "解析失败" in error and "line 2" in error
        _, error = ccw._validate_actions([{"action": "ui_execute_plan", "plan": "```json\n```"}])
        assert "至少需要一个步骤" in error
        _, error = ccw._validate_actions(
            [{"action": "ui_execute_plan", "steps": [{"action": "move", "x": 1, "y": 2}]}]
        )
        assert "只支持 click/set_value" in error
        _, error = ccw._validate_actions([{"action": "ui_execute_plan"}])
        assert "需要 plan" in error

    def test_ui_screenshot_change_threshold_validation(self):
        actions, error = ccw._validate_actions([{"action": "ui_screenshot_change", "hwnd": 111}])
        assert error == "" and actions[0]["threshold"] == 12
        _, error = ccw._validate_actions([{"action": "ui_screenshot_change", "threshold": 300}])
        assert "0-255" in error
        _, error = ccw._validate_actions([{"action": "ui_screenshot_change", "threshold": True}])
        assert "需为整数" in error
        _, error = ccw._validate_actions([{"action": "ui_screenshot_change", "threshold": "x"}])
        assert "需为整数" in error

    def test_ui_actions_never_use_foreground(self, monkeypatch):
        actions, _ = ccw._validate_actions([{"action": "ui_observe", "hwnd": 1}])
        monkeypatch.setattr(ccw, "_resolve_backend", lambda explicit="": "pyautogui")
        assert ccw._will_use_foreground(actions) is False
        actions, _ = ccw._validate_actions([{"action": "ui_click", "name": "7", "hwnd": 1}])
        assert ccw._will_use_foreground(actions) is False

    def test_run_actions_rejects_mixed_sequence(self, monkeypatch):
        monkeypatch.setattr(ccw, "_resolve_backend", lambda explicit="": "pyautogui")
        result = ccw._run_actions(
            [
                {"action": "ui_observe", "hwnd": 1},
                {"action": "move", "x": 1, "y": 1},
            ]
        )
        assert result["ok"] is False and "不能与其它动作混排" in result["error"]


class TestUiObserveRuntime:
    def test_observe_caches_and_refresh_false_hits_cache(self, monkeypatch):
        layer = _layer(hwnd=111)
        observed = []

        monkeypatch.setattr(ufp, "resolve_window_hwnd", lambda **kw: (111, ""))
        monkeypatch.setattr(ufp, "observe_window", lambda **kw: (observed.append(kw) or layer, ""))

        actions, _ = ccw._validate_actions([{"action": "ui_observe", "hwnd": 111}])
        out = ccw._run_actions(actions)
        assert out["ok"] is True and out["backend"] == "uia_fast"
        result = out["results"][0]
        assert result["action"] == "ui_observe"
        assert result["cache_hit"] is False
        assert "stream_text" in result and 'Button "7"' in result["stream_text"]
        assert result["strict_fingerprint"] == layer["fingerprint"]
        assert result["structural_fingerprint"] == layer["structural_fingerprint"]
        assert result["cache"]["windows"] == 1
        assert len(observed) == 1

        actions, _ = ccw._validate_actions(
            [{"action": "ui_observe", "hwnd": 111, "refresh": False, "include_stream": False}]
        )
        out = ccw._run_actions(actions)
        result = out["results"][0]
        assert result["ok"] is True and result["cache_hit"] is True
        assert "stream_text" not in result
        assert len(observed) == 1

    def test_observe_failure_returns_structured_error(self, monkeypatch):
        monkeypatch.setattr(ufp, "resolve_window_hwnd", lambda **kw: (111, ""))
        monkeypatch.setattr(ufp, "observe_window", lambda **kw: (None, "UIA 采集失败: boom"))
        actions, _ = ccw._validate_actions([{"action": "ui_observe", "hwnd": 111}])
        out = ccw._run_actions(actions)
        assert out["ok"] is False
        assert out["code"] == "uia_failed"
        assert "boom" in out["error"]

    def test_resolve_window_failure_returns_window_not_found(self, monkeypatch):
        monkeypatch.setattr(ufp, "resolve_window_hwnd", lambda **kw: (None, "找不到窗口"))
        actions, _ = ccw._validate_actions([{"action": "ui_observe", "hwnd": 999}])
        out = ccw._run_actions(actions)
        assert out["ok"] is False and out["code"] == "window_not_found"
        assert "找不到窗口" in out["error"]


class TestUiMutateRuntime:
    def test_ui_click_dry_run_uses_observe_and_does_not_execute(self, monkeypatch):
        layer = _layer(hwnd=111)
        observed = []

        monkeypatch.setattr(ufp, "resolve_window_hwnd", lambda **kw: (111, ""))
        monkeypatch.setattr(ufp, "observe_window", lambda **kw: (observed.append(kw) or layer, ""))

        actions, error = ccw._validate_actions(
            [{"action": "ui_click", "name": "7", "dry_run": True, "hwnd": 111}]
        )
        assert error == ""
        out = ccw._run_actions(actions)
        assert out["ok"] is True
        result = out["results"][0]
        assert result["ok"] is True and result["dry_run"] is True
        assert result["action"] == "ui_click" and result["ui_action"] == "click"
        assert result["matched"]["name"] == "7" and result["matched"]["role"] == "Button"
        assert len(observed) == 1

    def test_ui_click_executes_with_observed_layer_then_uses_cache(self, monkeypatch):
        layer = _layer(hwnd=111)
        observed = []
        executed = []

        def fake_execute(hwnd, action, cached_layer, **kwargs):
            executed.append({"hwnd": hwnd, "action": dict(action), "version": cached_layer.get("version"), **kwargs})
            return _fake_success(action=action)

        monkeypatch.setattr(ufp, "resolve_window_hwnd", lambda **kw: (111, ""))
        monkeypatch.setattr(ufp, "observe_window", lambda **kw: (observed.append(kw) or layer, ""))
        monkeypatch.setattr(ufp, "execute_ui_action", fake_execute)

        actions, _ = ccw._validate_actions([{"action": "ui_click", "name": "7", "hwnd": 111}])
        out = ccw._run_actions(actions)
        assert out["ok"] is True
        result = out["results"][0]
        assert result["action"] == "ui_click" and result["ui_action"] == "click"
        assert result["cache_hit"] is False
        assert result["reobserved"] is False
        assert len(observed) == 1
        assert executed[0]["hwnd"] == 111
        assert executed[0]["action"] == {"action": "click", "name": "7", "dry_run": False}
        assert executed[0]["dry_run"] is False

        actions, _ = ccw._validate_actions([{"action": "ui_click", "name": "=", "hwnd": 111}])
        out = ccw._run_actions(actions)
        result = out["results"][0]
        assert result["ok"] is True and result["cache_hit"] is True
        assert len(observed) == 1
        assert executed[1]["action"]["name"] == "="

    def test_set_value_payload_includes_text_and_role(self, monkeypatch):
        layer = _layer(hwnd=111)
        executed = []

        def fake_execute(hwnd, action, cached_layer, **kwargs):
            executed.append(dict(action))
            return _fake_success(action=action)

        monkeypatch.setattr(ufp, "resolve_window_hwnd", lambda **kw: (111, ""))
        monkeypatch.setattr(ufp, "observe_window", lambda **kw: (layer, ""))
        monkeypatch.setattr(ufp, "execute_ui_action", fake_execute)

        actions, _ = ccw._validate_actions(
            [{"action": "ui_set_value", "name": "Name", "text": "小钰", "hwnd": 111}]
        )
        out = ccw._run_actions(actions)
        assert out["ok"] is True
        assert out["results"][0]["action"] == "ui_set_value"
        assert executed[0] == {"action": "set_value", "name": "Name", "dry_run": False, "text": "小钰"}

    def test_stale_cache_triggers_reobserve_and_single_retry(self, monkeypatch):
        observed = []
        attempts = []

        def fake_observe(**kwargs):
            observed.append(kwargs)
            fresh = _layer(hwnd=111, title=f"计算器-{len(observed)}")
            return fresh, ""

        def fake_execute(hwnd, action, cached_layer, **kwargs):
            attempts.append(cached_layer.get("version"))
            if len(attempts) == 1:
                return {"ok": False, "code": "stale_cache", "error": "控件位置已变化（缓存过期）"}
            return _fake_success(action=action)

        monkeypatch.setattr(ufp, "resolve_window_hwnd", lambda **kw: (111, ""))
        monkeypatch.setattr(ufp, "observe_window", fake_observe)
        monkeypatch.setattr(ufp, "execute_ui_action", fake_execute)

        actions, _ = ccw._validate_actions([{"action": "ui_click", "name": "7", "hwnd": 111}])
        out = ccw._run_actions(actions)
        assert out["ok"] is True
        result = out["results"][0]
        assert result["ok"] is True and result["reobserved"] is True
        assert len(observed) == 2
        assert len(attempts) == 2 and attempts[1] > attempts[0]
        assert ccw._UI_CACHE.stats()["layers"] == 2

    def test_execute_failed_is_not_retried(self, monkeypatch):
        layer = _layer(hwnd=111)
        observed = []
        attempts = []

        def fake_execute(hwnd, action, cached_layer, **kwargs):
            attempts.append(1)
            return {"ok": False, "code": "execute_failed", "error": "invoke failed"}

        monkeypatch.setattr(ufp, "resolve_window_hwnd", lambda **kw: (111, ""))
        monkeypatch.setattr(ufp, "observe_window", lambda **kw: (observed.append(kw) or layer, ""))
        monkeypatch.setattr(ufp, "execute_ui_action", fake_execute)

        actions, _ = ccw._validate_actions([{"action": "ui_click", "name": "7", "hwnd": 111}])
        out = ccw._run_actions(actions)
        assert out["ok"] is False and out["code"] == "execute_failed"
        assert len(attempts) == 1 and len(observed) == 1
        assert out["results"][0]["reobserved"] is False

    def test_loop_guard_trips_on_third_identical_click_across_requests(self, monkeypatch):
        layer = _layer(hwnd=111)
        executed = []

        def fake_execute(hwnd, action, cached_layer, **kwargs):
            executed.append(dict(action))
            return _fake_success(action=action)

        monkeypatch.setattr(ufp, "resolve_window_hwnd", lambda **kw: (111, ""))
        monkeypatch.setattr(ufp, "observe_window", lambda **kw: (layer, ""))
        monkeypatch.setattr(ufp, "execute_ui_action", fake_execute)

        actions, _ = ccw._validate_actions([{"action": "ui_click", "name": "7", "hwnd": 111}])
        assert ccw._run_actions(actions)["ok"] is True
        assert ccw._run_actions(actions)["ok"] is True
        out = ccw._run_actions(actions)
        assert out["ok"] is False and out["code"] == "loop_detected"
        assert len(executed) == 2
        # 不同动作重置计数
        actions, _ = ccw._validate_actions([{"action": "ui_click", "name": "=", "hwnd": 111}])
        assert ccw._run_actions(actions)["ok"] is True

    def test_loop_guard_does_not_trip_on_dry_run(self, monkeypatch):
        layer = _layer(hwnd=111)
        executed = []

        def fake_execute(hwnd, action, cached_layer, **kwargs):
            executed.append(dict(action))
            return dict(_fake_success(action=action), dry_run=True)

        monkeypatch.setattr(ufp, "resolve_window_hwnd", lambda **kw: (111, ""))
        monkeypatch.setattr(ufp, "observe_window", lambda **kw: (layer, ""))
        monkeypatch.setattr(ufp, "execute_ui_action", fake_execute)

        actions, _ = ccw._validate_actions(
            [{"action": "ui_click", "name": "7", "dry_run": True, "hwnd": 111}]
        )
        for _ in range(4):
            assert ccw._run_actions(actions)["ok"] is True
        assert len(executed) == 4


class TestUiExecutePlanRuntime:
    def _setup(self, monkeypatch, executed):
        layer = _layer(hwnd=111)

        def fake_execute(hwnd, action, cached_layer, **kwargs):
            executed.append({"action": dict(action), "dry_run": kwargs.get("dry_run", False)})
            return _fake_success(action=action)

        monkeypatch.setattr(ufp, "resolve_window_hwnd", lambda **kw: (111, ""))
        monkeypatch.setattr(ufp, "observe_window", lambda **kw: (layer, ""))
        monkeypatch.setattr(ufp, "execute_ui_action", fake_execute)
        return layer

    def test_plan_executes_steps_and_refreshes_post_observe(self, monkeypatch):
        executed = []
        self._setup(monkeypatch, executed)
        plan = '{"action":"ui_click","name":"7"}\n{"action":"ui_set_value","name":"Name","text":"Bob"}'
        actions, error = ccw._validate_actions([{"action": "ui_execute_plan", "plan": plan, "hwnd": 111}])
        assert error == ""
        out = ccw._run_actions(actions)
        assert out["ok"] is True
        result = out["results"][0]
        assert result["action"] == "ui_execute_plan"
        assert result["cache_hit"] is False
        assert result["steps_total"] == 2 and result["steps_ok"] == 2
        assert [r["action"] for r in result["results"]] == ["ui_click", "ui_set_value"]
        assert result["results"][0]["ui_action"] == "click"
        assert result["results"][1]["ui_action"] == "set_value"
        assert executed[0]["action"] == {"action": "click", "name": "7", "dry_run": False}
        assert executed[1]["action"] == {
            "action": "set_value", "name": "Name", "dry_run": False, "text": "Bob",
        }
        assert "post_observe" in result
        assert "stream_text" in result["post_observe"]
        assert result["cache"]["windows"] == 1

    def test_plan_dry_run_skips_guard_and_post_observe(self, monkeypatch):
        executed = []
        self._setup(monkeypatch, executed)
        actions, _ = ccw._validate_actions(
            [
                {
                    "action": "ui_execute_plan",
                    "dry_run": True,
                    "hwnd": 111,
                    "steps": [
                        {"action": "ui_click", "name": "7"},
                        {"action": "ui_click", "name": "7"},
                        {"action": "ui_click", "name": "7"},
                    ],
                }
            ]
        )
        out = ccw._run_actions(actions)
        assert out["ok"] is True
        result = out["results"][0]
        assert result["dry_run"] is True and result["steps_ok"] == 3
        assert "post_observe" not in result
        assert all(item["dry_run"] is True for item in executed)

    def test_plan_stops_on_first_error_by_default(self, monkeypatch):
        executed = []
        layer = _layer(hwnd=111)

        def fake_execute(hwnd, action, cached_layer, **kwargs):
            executed.append(dict(action))
            if len(executed) == 1:
                return {"ok": False, "code": "execute_failed", "error": "第一步失败"}
            return _fake_success(action=action)

        monkeypatch.setattr(ufp, "resolve_window_hwnd", lambda **kw: (111, ""))
        monkeypatch.setattr(ufp, "observe_window", lambda **kw: (layer, ""))
        monkeypatch.setattr(ufp, "execute_ui_action", fake_execute)

        actions, _ = ccw._validate_actions(
            [
                {
                    "action": "ui_execute_plan",
                    "hwnd": 111,
                    "steps": [
                        {"action": "ui_click", "name": "7"},
                        {"action": "ui_click", "name": "="},
                    ],
                }
            ]
        )
        out = ccw._run_actions(actions)
        assert out["ok"] is False and out["code"] == "execute_failed"
        result = out["results"][0]
        assert result["steps_total"] == 2 and result["steps_ok"] == 0
        assert len(result["results"]) == 1
        assert len(executed) == 1
        assert result.get("error") == "第一步失败"

    def test_plan_continue_on_error_when_stop_on_error_false(self, monkeypatch):
        executed = []
        layer = _layer(hwnd=111)

        def fake_execute(hwnd, action, cached_layer, **kwargs):
            executed.append(dict(action))
            if len(executed) == 1:
                return {"ok": False, "code": "execute_failed", "error": "第一步失败"}
            return _fake_success(action=action)

        monkeypatch.setattr(ufp, "resolve_window_hwnd", lambda **kw: (111, ""))
        monkeypatch.setattr(ufp, "observe_window", lambda **kw: (layer, ""))
        monkeypatch.setattr(ufp, "execute_ui_action", fake_execute)

        actions, _ = ccw._validate_actions(
            [
                {
                    "action": "ui_execute_plan",
                    "hwnd": 111,
                    "stop_on_error": False,
                    "steps": [
                        {"action": "ui_click", "name": "7"},
                        {"action": "ui_click", "name": "="},
                    ],
                }
            ]
        )
        out = ccw._run_actions(actions)
        assert out["ok"] is False and out["code"] == "execute_failed"
        result = out["results"][0]
        assert result["steps_total"] == 2 and result["steps_ok"] == 1
        assert len(result["results"]) == 2
        assert len(executed) == 2
        assert "post_observe" in result

    def test_plan_loop_guard_blocks_third_identical_step(self, monkeypatch):
        executed = []
        self._setup(monkeypatch, executed)
        actions, _ = ccw._validate_actions(
            [
                {
                    "action": "ui_execute_plan",
                    "hwnd": 111,
                    "steps": [
                        {"action": "ui_click", "name": "7"},
                        {"action": "ui_click", "name": "7"},
                        {"action": "ui_click", "name": "7"},
                    ],
                }
            ]
        )
        out = ccw._run_actions(actions)
        assert out["ok"] is False and out["code"] == "loop_detected"
        result = out["results"][0]
        assert result["steps_ok"] == 2 and len(result["results"]) == 3
        assert result["results"][2]["code"] == "loop_detected"
        assert len(executed) == 2

    def test_plan_step_failure_hides_post_observe_when_refresh_after_false(self, monkeypatch):
        executed = []
        self._setup(monkeypatch, executed)
        actions, _ = ccw._validate_actions(
            [
                {
                    "action": "ui_execute_plan",
                    "hwnd": 111,
                    "refresh_after": False,
                    "steps": [{"action": "ui_click", "name": "7"}],
                }
            ]
        )
        out = ccw._run_actions(actions)
        result = out["results"][0]
        assert out["ok"] is True and "post_observe" not in result


class TestUiScreenshotChangeRuntime:
    def test_screenshot_change_passes_threshold_and_returns_info(self, monkeypatch):
        calls = []

        def fake_change(hwnd, store, **kwargs):
            calls.append({"hwnd": hwnd, "store": store, "threshold": kwargs.get("threshold")})
            return {"ok": True, "changed": True, "first_frame": True, "bbox": None, "roi_fraction": None}

        monkeypatch.setattr(ufp, "resolve_window_hwnd", lambda **kw: (111, ""))
        monkeypatch.setattr(ufp, "screenshot_change", fake_change)
        actions, error = ccw._validate_actions(
            [{"action": "ui_screenshot_change", "hwnd": 111, "threshold": 20}]
        )
        assert error == ""
        out = ccw._run_actions(actions)
        assert out["ok"] is True
        result = out["results"][0]
        assert result["action"] == "ui_screenshot_change"
        assert result["hwnd"] == 111
        assert result["changed"] is True
        assert calls == [{"hwnd": 111, "store": ccw._UI_ROI_GATE, "threshold": 20}]

    def test_screenshot_change_window_not_found(self, monkeypatch):
        monkeypatch.setattr(ufp, "resolve_window_hwnd", lambda **kw: (None, "找不到窗口"))
        actions, _ = ccw._validate_actions([{"action": "ui_screenshot_change"}])
        out = ccw._run_actions(actions)
        assert out["ok"] is False and out["code"] == "window_not_found"

    def test_screenshot_change_error_propagates(self, monkeypatch):
        monkeypatch.setattr(ufp, "resolve_window_hwnd", lambda **kw: (111, ""))
        monkeypatch.setattr(
            ufp, "screenshot_change", lambda *a, **kw: {"ok": False, "code": "screenshot_failed", "error": "窗口截屏失败"}
        )
        actions, _ = ccw._validate_actions([{"action": "ui_screenshot_change", "hwnd": 111}])
        out = ccw._run_actions(actions)
        assert out["ok"] is False and out["code"] == "screenshot_failed"


def test_reset_ui_fast_state_clears_all():
    ccw._UI_CACHE.put("1", {"k": 1})
    ccw._UI_LOOP_GUARD.allow("x")
    ccw._UI_LOOP_GUARD.allow("x")
    ccw._UI_ROI_GATE.update("1", None, 12)
    ccw._reset_ui_fast_state()
    assert ccw._UI_CACHE.stats()["windows"] == 0
    assert ccw._UI_LOOP_GUARD.allow("x") is True
    assert ccw._UI_ROI_GATE._items == {}
