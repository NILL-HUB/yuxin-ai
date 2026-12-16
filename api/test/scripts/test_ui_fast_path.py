"""ui_fast_path 纯逻辑与执行器单测（不依赖真实桌面窗口）。"""

from __future__ import annotations

import json
import time

import pytest
from PIL import Image, ImageDraw

from scripts import ui_fast_path as ufp


def _node(index, path, role, name, bbox, **extra):
    node = {
        "index": index,
        "path": path,
        "role": role,
        "name": name,
        "value": "",
        "automation_id": "",
        "bbox": bbox,
        "enabled": True,
        "offscreen": False,
        "interactive": False,
    }
    node.update(extra)
    return node


def _sample_layer():
    nodes = [
        _node(0, "root", "Window", "计算器", [0, 0, 800, 600]),
        _node(1, "0", "Button", "7", [10, 10, 110, 40]),
        _node(2, "1", "Edit", "Name", [100, 100, 300, 140], value="Alice"),
        _node(3, "2", "Button", "Submit", [400, 400, 480, 430]),
        _node(4, "3", "Button", "Submit", [400, 440, 480, 470]),
    ]
    return ufp.build_stream_from_nodes(nodes, "计算器", [0, 0, 800, 600])


class TestLabelAndRole:
    def test_clean_label_strips_zero_width_and_collapses_whitespace(self):
        raw = "\u200b 计算\u200d 机   \n 1 \ufeff"
        assert ufp.clean_label(raw) == "计算 机 1"

    def test_clean_label_truncates(self):
        assert ufp.clean_label("abcdef", limit=4) == "abcd"

    def test_name_key_casefold_and_space(self):
        assert ufp.name_key("  Button A  ") == "button a"

    def test_normalize_role(self):
        assert ufp.normalize_role("ButtonControl") == "Button"
        assert ufp.normalize_role("Edit") == "Edit"
        assert ufp.normalize_role("") == "Unknown"


class TestFingerprints:
    def test_strict_fingerprint_changes_on_text_change(self):
        assert ufp.strict_fingerprint("abc") != ufp.strict_fingerprint("abd")

    def test_structural_fingerprint_tolerates_value_change(self):
        base = [
            {"role": "Button", "name": "7", "bbox_xywh": [10, 10, 100, 30]},
            {"role": "Edit", "name": "Name", "bbox_xywh": [100, 100, 200, 40]},
        ]
        changed_value = [dict(base[0]), dict(base[1], value="Bob")]
        assert ufp.structural_fingerprint(base) == ufp.structural_fingerprint(changed_value)

    def test_structural_fingerprint_detects_control_rename_or_move(self):
        base = [{"role": "Button", "name": "7", "bbox_xywh": [10, 10, 100, 30]}]
        renamed = [{"role": "Button", "name": "8", "bbox_xywh": [10, 10, 100, 30]}]
        moved = [{"role": "Button", "name": "7", "bbox_xywh": [20, 10, 100, 30]}]
        assert ufp.structural_fingerprint(base) != ufp.structural_fingerprint(renamed)
        assert ufp.structural_fingerprint(base) != ufp.structural_fingerprint(moved)

    def test_structural_fingerprint_ignores_non_interactive_nodes(self):
        base = [{"role": "Button", "name": "OK", "bbox_xywh": [0, 0, 10, 10]}]
        with_label = base + [{"role": "Text", "name": "提示文本", "bbox_xywh": [0, 20, 100, 20]}]
        assert ufp.structural_fingerprint(base) == ufp.structural_fingerprint(with_label)


class TestStreamBuilding:
    def test_build_stream_filters_invisible_and_outside_nodes(self):
        nodes = [
            _node(0, "root", "Window", "窗口", [0, 0, 800, 600]),
            _node(1, "0", "Button", "7", [10, 10, 110, 40]),
            _node(2, "1", "Button", "离屏", [10, 10, 110, 40], offscreen=True),
            _node(3, "2", "Button", "零尺寸", [0, 0, 0, 0]),
            _node(4, "3", "Button", "窗外", [900, 700, 1000, 760]),
            _node(5, "4", "Edit", "Name", [100, 100, 300, 140], value="Bob"),
            _node(6, "5", "Text", "Hello", [100, 150, 300, 170]),
        ]
        stream = ufp.build_stream_from_nodes(nodes, "窗口", [0, 0, 800, 600])
        roles = [e["role"] for e in stream["elements"]]
        assert roles == ["Window", "Button", "Edit", "Text"]
        assert stream["stats"]["elements"] == 4
        assert stream["stats"]["chars"] == len(stream["stream_text"])
        line = stream["stream_text"].splitlines()[1]
        assert line == '[0] Window "窗口" @0,0,800x600'
        button_line = stream["stream_text"].splitlines()[2]
        assert button_line == '[1] Button "7" @10,10,100x30 interactive'
        assert set(stream["lines"].keys()) == {0, 1, 2, 3}

    def test_build_stream_only_keeps_value_for_value_roles(self):
        nodes = [
            _node(0, "0", "Edit", "Name", [10, 10, 110, 40], value="Bob"),
            _node(1, "1", "Button", "提交", [10, 60, 110, 90], value="不应该出现"),
        ]
        stream = ufp.build_stream_from_nodes(nodes, "w", [0, 0, 400, 300])
        by_role = {e["role"]: e for e in stream["elements"]}
        assert by_role["Edit"]["value"] == "Bob"
        assert "val=" in by_role["Edit"]["line"]
        assert by_role["Button"]["value"] == ""
        assert "val=" not in by_role["Button"]["line"]

    def test_build_stream_cleans_zero_width_and_marks_disabled(self):
        nodes = [
            _node(0, "0", "Button", "\u200b确定\u200d  ", [10, 10, 110, 40], enabled=False),
        ]
        stream = ufp.build_stream_from_nodes(nodes, "w", [0, 0, 300, 200])
        elem = stream["elements"][0]
        assert elem["name"] == "确定"
        assert elem["enabled"] is False
        assert "disabled" in elem["line"]


class TestResolveTarget:
    def test_resolve_exact_name_and_role(self):
        stream = _sample_layer()
        target, reason = ufp.resolve_target(stream["elements"], "7", "click")
        assert reason == ""
        assert target["role"] == "Button" and target["name"] == "7"

    def test_resolve_casefold_and_whitespace_tolerant(self):
        stream = _sample_layer()
        target, reason = ufp.resolve_target(stream["elements"], "  SUMBIT ", "click")
        # 拼写错误不命中
        assert target is None and reason == "element_not_found"
        target, reason = ufp.resolve_target(stream["elements"], "  SUBMIT ", "click")
        assert reason == "ambiguous_target" and target is None

    def test_role_disambiguates_duplicate_names(self):
        elements = [
            {"id": 0, "role": "Button", "name": "Submit", "bbox_xywh": [0, 0, 10, 10], "path": "0"},
            {"id": 1, "role": "Hyperlink", "name": "Submit", "bbox_xywh": [0, 20, 10, 10], "path": "1"},
        ]
        target, reason = ufp.resolve_target(elements, "Submit", "click", role="Hyperlink")
        assert reason == "" and target["id"] == 1
        target, reason = ufp.resolve_target(elements, "Submit", "click", role="Button")
        assert reason == "" and target["id"] == 0

    def test_ambiguous_when_multiple_allowed_targets(self):
        stream = _sample_layer()
        target, reason = ufp.resolve_target(stream["elements"], "Submit", "click")
        assert target is None and reason == "ambiguous_target"

    def test_role_not_allowed_for_action(self):
        stream = _sample_layer()
        target, reason = ufp.resolve_target(stream["elements"], "Name", "click")
        assert target is None and reason == "role_not_allowed"
        target, reason = ufp.resolve_target(stream["elements"], "Name", "set_value")
        assert reason == "" and target["role"] == "Edit"

    def test_empty_and_missing(self):
        stream = _sample_layer()
        assert ufp.resolve_target(stream["elements"], "  ", "click") == (None, "empty_name")
        assert ufp.resolve_target(stream["elements"], "不存在", "click") == (None, "element_not_found")


class TestUiStateCache:
    def test_max_layers_keeps_latest(self):
        cache = ufp.UiStateCache(max_windows=4, max_layers=2, ttl_seconds=600)
        first = cache.put("1", {"n": 1})
        second = cache.put("1", {"n": 2})
        third = cache.put("1", {"n": 3})
        current = cache.current("1")
        assert current is not None and current["n"] == 3
        assert third["version"] > second["version"] > first["version"]
        assert cache.stats()["layers"] == 2

    def test_max_windows_evicts_least_recently_used(self):
        cache = ufp.UiStateCache(max_windows=2, max_layers=2, ttl_seconds=600)
        cache.put("a", {"n": 1})
        cache.put("b", {"n": 1})
        cache.current("a")  # 刷新 a 的 last_used_at
        cache.put("c", {"n": 1})
        assert cache.current("a") is not None
        assert cache.current("b") is None
        assert cache.current("c") is not None
        assert cache.stats()["windows"] == 2

    def test_ttl_expiry_and_clear(self):
        cache = ufp.UiStateCache(max_windows=2, max_layers=2, ttl_seconds=0.02)
        cache.put("1", {"n": 1})
        assert cache.current("1") is not None
        time.sleep(0.04)
        assert cache.current("1") is None
        cache.put("2", {"n": 1})
        cache.clear()
        assert cache.stats()["windows"] == 0


class TestLoopGuard:
    def test_blocks_after_max_repeat(self):
        guard = ufp.LoopGuard(max_repeat=2)
        sig = json.dumps({"action": "click", "name": "7"}, sort_keys=True)
        assert guard.allow(sig) is True
        assert guard.allow(sig) is True
        assert guard.allow(sig) is False

    def test_different_signature_resets_and_reset_clears(self):
        guard = ufp.LoopGuard(max_repeat=1)
        assert guard.allow("a") is True
        assert guard.allow("a") is False
        assert guard.allow("b") is True
        guard.reset()
        assert guard.allow("b") is True


class TestRoi:
    def test_diff_roi_none_when_identical(self):
        img = Image.new("RGB", (100, 100), (255, 255, 255))
        assert ufp.diff_roi(img, img.copy(), threshold=12) is None

    def test_diff_roi_returns_changed_bbox(self):
        prev = Image.new("RGB", (100, 100), (255, 255, 255))
        cur = prev.copy()
        ImageDraw.Draw(cur).rectangle((10, 20, 29, 49), fill=(0, 0, 0))
        assert ufp.diff_roi(prev, cur, threshold=12) == (10, 20, 30, 50)

    def test_diff_roi_threshold_ignores_small_change(self):
        prev = Image.new("RGB", (100, 100), (255, 255, 255))
        cur = Image.new("RGB", (100, 100), (249, 249, 249))  # 差 6 <= 12
        assert ufp.diff_roi(prev, cur, threshold=12) is None
        assert ufp.diff_roi(prev, cur, threshold=3) == (0, 0, 100, 100)

    def test_diff_roi_size_change_returns_full_frame(self):
        prev = Image.new("RGB", (100, 100), (255, 255, 255))
        cur = Image.new("RGB", (120, 90), (255, 255, 255))
        assert ufp.diff_roi(prev, cur) == (0, 0, 120, 90)

    def test_roi_gate_store_first_change_and_static(self):
        store = ufp.RoiGateStore(max_entries=2, ttl_seconds=300)
        first = Image.new("RGB", (100, 100), (255, 255, 255))
        info = store.update("w", first, 12)
        assert info == {"changed": True, "first_frame": True, "bbox": None, "roi_fraction": None}
        same = store.update("w", first.copy(), 12)
        assert same["changed"] is False and same["first_frame"] is False
        assert same["roi_fraction"] == 0.0
        changed = first.copy()
        ImageDraw.Draw(changed).rectangle((10, 20, 29, 49), fill=(0, 0, 0))
        info = store.update("w", changed, 12)
        assert info["changed"] is True and info["first_frame"] is False
        assert info["bbox"] == [10, 20, 30, 50]
        assert info["roi_fraction"] == round(20 * 30 / 10000, 6)

    def test_roi_gate_store_bounded_entries(self):
        store = ufp.RoiGateStore(max_entries=2, ttl_seconds=300)
        img = Image.new("RGB", (10, 10), (255, 255, 255))
        store.update("a", img, 12)
        store.update("b", img, 12)
        store.update("c", img, 12)
        assert set(store._items.keys()) == {"b", "c"}


class TestNdjson:
    def test_parse_ndjson_ignores_fence_and_blank_lines(self):
        text = '```json\n{"action":"ui_click","name":"7"}\n\n{"action":"ui_set_value","name":"Name","text":"x"}\n```'
        actions = ufp.parse_ndjson_actions(text)
        assert len(actions) == 2
        assert actions[0]["name"] == "7"
        assert actions[1]["text"] == "x"

    def test_parse_ndjson_invalid_line_reports_lineno(self):
        with pytest.raises(ValueError) as excinfo:
            ufp.parse_ndjson_actions('{"action":"ui_click"}\nnot-json\n')
        assert "line 2" in str(excinfo.value)

    def test_parse_ndjson_rejects_non_object(self):
        with pytest.raises(ValueError) as excinfo:
            ufp.parse_ndjson_actions('["ui_click"]\n')
        assert "JSON object" in str(excinfo.value)


class TestNormalizeUiAction:
    def test_click_normalization(self):
        step, error = ufp.normalize_ui_action({"action": "ui_click", "name": " 7 ", "role": "ButtonControl"})
        assert error == ""
        assert step == {"action": "click", "name": "7", "dry_run": False, "role": "Button"}

    def test_set_value_requires_text_and_accepts_value_alias(self):
        step, error = ufp.normalize_ui_action({"action": "ui_set_value", "name": "Name", "value": "x"})
        assert error == "" and step["text"] == "x" and step["action"] == "set_value"
        step, error = ufp.normalize_ui_action({"action": "ui_set_value", "name": "Name"})
        assert step is None and "需要 text" in error
        step, error = ufp.normalize_ui_action({"action": "ui_click", "name": "a", "text": "ignored"})
        assert step is not None and "text" not in step

    def test_invalid_inputs(self):
        assert ufp.normalize_ui_action("x") == (None, "动作必须是对象")
        assert ufp.normalize_ui_action({"action": "ui_click", "name": " "}) == (None, "需要 name（目标控件显示名称）")
        assert ufp.normalize_ui_action({"action": "ui_execute_plan"})[0] is None
        step, error = ufp.normalize_ui_action({"action": "ui_set_value", "name": "Name", "text": "x" * 4001})
        assert step is None and "4000" in error


class TestExecuteUiActionDryRun:
    def test_dry_run_returns_matched_target_without_execution(self):
        layer = _sample_layer()
        result = ufp.execute_ui_action(123, {"action": "ui_click", "name": "7", "dry_run": True}, layer)
        assert result["ok"] is True and result["dry_run"] is True and result["simulated"] is True
        assert result["action"] == "click"
        assert result["matched"]["role"] == "Button"
        assert result["matched"]["name"] == "7"
        assert result["backend"] == "uia_fast"

    def test_dry_run_flag_argument_wins(self):
        layer = _sample_layer()
        result = ufp.execute_ui_action(123, {"action": "ui_click", "name": "7"}, layer, dry_run=True)
        assert result["ok"] is True and result["dry_run"] is True

    def test_dry_run_missing_or_ambiguous_codes(self):
        layer = _sample_layer()
        result = ufp.execute_ui_action(123, {"action": "ui_click", "name": "不存在", "dry_run": True}, layer)
        assert result["ok"] is False and result["code"] == "element_not_found"
        assert "未找到" in result["error"]
        result = ufp.execute_ui_action(123, {"action": "ui_click", "name": "Submit", "dry_run": True}, layer)
        assert result["code"] == "ambiguous_target"
        result = ufp.execute_ui_action(123, {"action": "ui_click", "name": "Name", "dry_run": True}, layer)
        assert result["code"] == "role_not_allowed"
        result = ufp.execute_ui_action(123, {"action": "ui_click", "dry_run": True}, layer)
        assert result["code"] == "invalid_action"

    def test_dry_run_does_not_touch_uia(self, monkeypatch):
        layer = _sample_layer()

        def _boom(*_args, **_kwargs):
            raise AssertionError("dry-run 不应解析真实控件")

        monkeypatch.setattr(ufp, "_resolve_control", _boom)
        monkeypatch.setattr(ufp, "uia_unavailable_reason", _boom)
        result = ufp.execute_ui_action(123, {"action": "ui_click", "name": "7"}, layer, dry_run=True)
        assert result["ok"] is True

    def test_uia_unavailable_returns_structured_error(self, monkeypatch):
        layer = _sample_layer()
        monkeypatch.setattr(ufp, "uia_unavailable_reason", lambda: "UIA 不可用")
        result = ufp.execute_ui_action(123, {"action": "ui_click", "name": "7"}, layer)
        assert result["ok"] is False and result["code"] == "uia_unavailable"


class _Rect:
    def __init__(self, left, top, right, bottom):
        self.left, self.top, self.right, self.bottom = left, top, right, bottom


class _FakePattern:
    def __init__(self, label, calls, fail=False, accept_wait=True):
        self.label = label
        self.calls = calls
        self.fail = fail
        self.accept_wait = accept_wait

    def _record(self, *args, **kwargs):
        self.calls.append((self.label, args, kwargs))

    def Invoke(self, *args, **kwargs):
        self._record(*args, **kwargs)
        if self.fail:
            raise RuntimeError("invoke failed")
        return True

    def Select(self, *args, **kwargs):
        if not self.accept_wait and (args or kwargs):
            raise TypeError("Select() takes no keyword arguments")
        self._record(*args, **kwargs)
        if self.fail:
            raise RuntimeError("select failed")
        return True

    def DoDefaultAction(self, *args, **kwargs):
        self._record(*args, **kwargs)
        return True

    def Toggle(self, *args, **kwargs):
        self._record(*args, **kwargs)
        return True

    def SetValue(self, value, *args, **kwargs):
        self._record(value, *args, **kwargs)
        if self.fail:
            raise RuntimeError("setvalue failed")
        return True


class _FakeControl:
    def __init__(self, role="ButtonControl", name="7", bbox=(10, 10, 110, 40)):
        self.ControlTypeName = role
        self.Name = name
        self.BoundingRectangle = _Rect(*bbox)
        self.invoke_patterns = {}
        self.value_pattern = None
        self.calls = []

    def GetInvokePattern(self):
        return self.invoke_patterns.get("invoke")

    def GetSelectionItemPattern(self):
        return self.invoke_patterns.get("selection")

    def GetTogglePattern(self):
        return self.invoke_patterns.get("toggle")

    def GetLegacyIAccessiblePattern(self):
        return self.invoke_patterns.get("legacy")

    def GetValuePattern(self):
        return self.value_pattern


class TestLiveIdentityAndExecution:
    def test_verify_live_target_accepts_matching(self):
        ctrl = _FakeControl()
        target = {"role": "Button", "name": "7", "bbox_xywh": [10, 10, 100, 30]}
        assert ufp._verify_live_target(ctrl, target) == (True, "")

    def test_verify_live_target_rejects_name_role_or_bbox_drift(self):
        target = {"role": "Button", "name": "7", "bbox_xywh": [10, 10, 100, 30]}
        ok, detail = ufp._verify_live_target(_FakeControl(name="8"), target)
        assert ok is False and "身份不匹配" in detail
        ok, detail = ufp._verify_live_target(_FakeControl(role="EditControl"), target)
        assert ok is False and "身份不匹配" in detail
        ok, detail = ufp._verify_live_target(_FakeControl(bbox=(30, 10, 130, 40)), target)
        assert ok is False and "位置已变化" in detail
        # 容差边界：偏移 8 可接受，9 拒绝
        assert ufp._verify_live_target(_FakeControl(bbox=(18, 10, 118, 40)), target)[0] is True
        assert ufp._verify_live_target(_FakeControl(bbox=(19, 10, 119, 40)), target)[0] is False

    def test_invoke_passes_fast_wait_time(self):
        ctrl = _FakeControl()
        pattern = _FakePattern("invoke", ctrl.calls)
        ctrl.invoke_patterns["invoke"] = pattern
        ok, detail, method = ufp._invoke_control(ctrl, ufp.DEFAULT_WAIT_SECONDS)
        assert (ok, detail, method) == (True, "", "invoke")
        assert ctrl.calls == [("invoke", (), {"waitTime": 0.02})]

    def test_invoke_falls_back_through_patterns(self):
        ctrl = _FakeControl()
        ctrl.invoke_patterns["invoke"] = _FakePattern("invoke", ctrl.calls, fail=True)
        ctrl.invoke_patterns["selection"] = _FakePattern("selection", ctrl.calls)
        ok, _detail, method = ufp._invoke_control(ctrl, 0.02)
        assert ok is True and method == "selection"
        assert ctrl.calls[-1] == ("selection", (), {"waitTime": 0.02})

    def test_invoke_retries_without_wait_kwarg_on_type_error(self):
        ctrl = _FakeControl()
        ctrl.invoke_patterns["selection"] = _FakePattern("selection", ctrl.calls, accept_wait=False)
        ok, _detail, method = ufp._invoke_control(ctrl, 0.02)
        assert ok is True and method == "selection"
        assert ctrl.calls == [("selection", (), {})]

    def test_invoke_reports_all_failures(self):
        ctrl = _FakeControl()
        ctrl.invoke_patterns["invoke"] = _FakePattern("invoke", ctrl.calls, fail=True)
        ok, detail, method = ufp._invoke_control(ctrl, 0.02)
        assert ok is False and method == "" and "invoke" in detail

    def test_set_value_passes_fast_wait_time(self):
        ctrl = _FakeControl(role="EditControl", name="Name")
        pattern = _FakePattern("value", ctrl.calls)
        ctrl.value_pattern = pattern
        ok, detail = ufp._set_control_value(ctrl, "hello", 0.02)
        assert (ok, detail) == (True, "")
        assert ctrl.calls == [("value", ("hello",), {"waitTime": 0.02})]

    def test_set_value_missing_pattern(self):
        ctrl = _FakeControl()
        ok, detail = ufp._set_control_value(ctrl, "hello", 0.02)
        assert ok is False and "ValuePattern" in detail

    def test_execute_live_path_with_fake_control(self, monkeypatch):
        layer = _sample_layer()
        ctrl = _FakeControl()
        ctrl.invoke_patterns["invoke"] = _FakePattern("invoke", ctrl.calls)
        monkeypatch.setattr(ufp, "uia_unavailable_reason", lambda: "")
        monkeypatch.setattr(ufp, "_resolve_control", lambda hwnd, path: ctrl)
        result = ufp.execute_ui_action(123, {"action": "ui_click", "name": "7"}, layer)
        assert result["ok"] is True and result["method"] == "invoke"
        assert ctrl.calls == [("invoke", (), {"waitTime": 0.02})]
        assert result["matched"]["name"] == "7"

    def test_execute_stale_cache_rejects_without_invoking(self, monkeypatch):
        layer = _sample_layer()
        ctrl = _FakeControl(name="Other")
        ctrl.invoke_patterns["invoke"] = _FakePattern("invoke", ctrl.calls)
        monkeypatch.setattr(ufp, "uia_unavailable_reason", lambda: "")
        monkeypatch.setattr(ufp, "_resolve_control", lambda hwnd, path: ctrl)
        result = ufp.execute_ui_action(123, {"action": "ui_click", "name": "7"}, layer)
        assert result["ok"] is False and result["code"] == "stale_cache"
        assert ctrl.calls == []
        assert "位置" in result["error"] or "身份" in result["error"]

    def test_execute_resolve_failure_maps_to_stale_cache(self, monkeypatch):
        layer = _sample_layer()
        monkeypatch.setattr(ufp, "uia_unavailable_reason", lambda: "")
        monkeypatch.setattr(ufp, "_resolve_control", lambda hwnd, path: (_ for _ in ()).throw(IndexError("gone")))
        result = ufp.execute_ui_action(123, {"action": "ui_click", "name": "7"}, layer)
        assert result["code"] == "stale_cache"

    def test_execute_click_failure_maps_to_execute_failed(self, monkeypatch):
        layer = _sample_layer()
        ctrl = _FakeControl()
        ctrl.invoke_patterns["invoke"] = _FakePattern("invoke", ctrl.calls, fail=True)
        monkeypatch.setattr(ufp, "uia_unavailable_reason", lambda: "")
        monkeypatch.setattr(ufp, "_resolve_control", lambda hwnd, path: ctrl)
        result = ufp.execute_ui_action(123, {"action": "ui_click", "name": "7"}, layer)
        assert result["ok"] is False and result["code"] == "execute_failed"
        assert "invoke" in result["error"]

    def test_execute_set_value_live_path(self, monkeypatch):
        layer = _sample_layer()
        ctrl = _FakeControl(role="EditControl", name="Name", bbox=(100, 100, 300, 140))
        ctrl.value_pattern = _FakePattern("value", ctrl.calls)
        monkeypatch.setattr(ufp, "uia_unavailable_reason", lambda: "")
        monkeypatch.setattr(ufp, "_resolve_control", lambda hwnd, path: ctrl)
        result = ufp.execute_ui_action(
            123, {"action": "ui_set_value", "name": "Name", "text": "hello"}, layer
        )
        assert result["ok"] is True and result["method"] == "set_value"
        assert result["text_length"] == 5
        assert ctrl.calls == [("value", ("hello",), {"waitTime": 0.02})]


class TestUiaAvailability:
    def test_non_windows_unavailable(self, monkeypatch):
        monkeypatch.setattr(ufp.sys, "platform", "linux")
        assert "Windows" in ufp.uia_unavailable_reason()

    def test_observe_window_unavailable_returns_error(self, monkeypatch):
        monkeypatch.setattr(ufp, "uia_unavailable_reason", lambda: "UIA 不可用")
        layer, error = ufp.observe_window(hwnd=1)
        assert layer is None and error == "UIA 不可用"


class TestResolveWindowHwnd:
    def test_explicit_invalid_hwnd_does_not_fall_back_to_foreground(self, monkeypatch):
        import sys
        import types

        calls = {"fg": 0}

        def _fake_fg():
            calls["fg"] += 1
            return 4242

        fake = types.SimpleNamespace(IsWindow=lambda _h: False, GetForegroundWindow=_fake_fg)
        monkeypatch.setitem(sys.modules, "win32gui", fake)
        hwnd, error = ufp.resolve_window_hwnd(hwnd=999999)
        assert hwnd is None and "窗口句柄无效" in error
        assert calls["fg"] == 0

    def test_invalid_window_id_type_returns_error(self, monkeypatch):
        import sys
        import types

        fake = types.SimpleNamespace(IsWindow=lambda _h: True, GetForegroundWindow=lambda: 4242)
        monkeypatch.setitem(sys.modules, "win32gui", fake)
        hwnd, error = ufp.resolve_window_hwnd(window_id="not-a-handle")
        assert hwnd is None and "需为整数" in error

    def test_no_selector_falls_back_to_foreground(self, monkeypatch):
        import sys
        import types

        fake = types.SimpleNamespace(IsWindow=lambda h: h == 4242, GetForegroundWindow=lambda: 4242)
        monkeypatch.setitem(sys.modules, "win32gui", fake)
        assert ufp.resolve_window_hwnd() == (4242, "")


class TestScreenshotChangeWrapper:
    def test_forwards_capture_metadata_and_diff(self, monkeypatch):
        img = Image.new("RGB", (10, 10), (255, 255, 255))
        meta = {
            "capture_method": "printwindow",
            "occluded": True,
            "reliable": False,
            "warning": "目标窗口被遮挡",
        }
        monkeypatch.setattr(ufp, "window_screenshot", lambda hwnd: (img, [0, 0, 10, 10], meta))
        store = ufp.RoiGateStore()
        first = ufp.screenshot_change(1, store, threshold=12)
        assert first["ok"] is True and first["first_frame"] is True
        assert first["capture_method"] == "printwindow"
        assert first["occluded"] is True and first["reliable"] is False
        assert first["warning"] == "目标窗口被遮挡"
        second = ufp.screenshot_change(1, store, threshold=12)
        assert second["ok"] is True and second["changed"] is False and second["first_frame"] is False

    def test_screenshot_failure_maps_to_structured_error(self, monkeypatch):
        def _boom(hwnd):
            raise RuntimeError("窗口已最小化，无法截屏")

        monkeypatch.setattr(ufp, "window_screenshot", _boom)
        result = ufp.screenshot_change(1, ufp.RoiGateStore(), threshold=12)
        assert result["ok"] is False and result["code"] == "screenshot_failed"
        assert "最小化" in result["error"]
