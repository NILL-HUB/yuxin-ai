from scripts import computer_control_worker as ccw
from scripts.computer_control_worker import _run_actions, _validate_actions


def test_validate_actions_normalizes_mixed_sequence():
    actions, error = _validate_actions(
        [
            {"action": "move", "x": 100, "y": 200},
            {"action": "click", "x": 100, "y": 200, "button": "right"},
            {"action": "type", "text": "hello"},
            {"action": "hotkey", "keys": ["ctrl", "c"]},
        ]
    )

    assert error == ""
    assert [item["action"] for item in actions] == ["move", "click", "type", "hotkey"]
    assert actions[1]["button"] == "right"


def test_validate_actions_rejects_unsupported_action():
    _, error = _validate_actions([{"action": "shell", "command": "rm -rf"}])
    assert "不支持的计算机操作" in error


def test_validate_actions_rejects_bad_coordinate():
    _, error = _validate_actions([{"action": "click", "x": "abc", "y": 1}])
    assert "需要整数 x/y" in error


def test_validate_actions_rejects_unknown_key():
    _, error = _validate_actions([{"action": "press", "key": "super-secret-key"}])
    assert "不支持的按键" in error


def test_run_actions_returns_install_error_when_no_backend(monkeypatch):
    """两个后端都不可用时返回明确错误（强制 pyautogui 后端 + 模拟依赖缺失）。"""
    actions, _ = _validate_actions([{"action": "move", "x": 1, "y": 1}])
    monkeypatch.setattr(ccw, "_resolve_backend", lambda explicit="": "pyautogui")
    monkeypatch.setattr(ccw, "_run_actions_pyautogui", lambda acts: {
        "ok": False,
        "error": "计算机控制 worker 未安装 pyautogui，且 cua-driver 后端不可用；"
                 "请安装 cua-driver 或 pip install pyautogui pillow",
    })
    result = _run_actions(actions)
    assert result["ok"] is False
    assert "pyautogui" in result["error"]


def test_cua_only_action_fails_without_cua_driver(monkeypatch):
    """cua 专有能力（如 capture）在无 cua-driver 时返回明确错误。"""
    monkeypatch.setattr(ccw.cua_driver_client, "is_available", lambda: False)
    actions, error = _validate_actions([{"action": "capture", "pid": 1, "window_id": 2}])
    assert error == ""
    result = _run_actions(actions)
    assert result["ok"] is False
    assert "cua-driver" in result["error"]


def test_capture_action_normalizes_cua_params():
    """capture 动作应保留 pid/window_id 与截图开关。"""
    actions, error = _validate_actions([
        {"action": "capture", "pid": 100, "window_id": 200, "include_screenshot": False},
    ])
    assert error == ""
    assert actions[0]["pid"] == 100
    assert actions[0]["window_id"] == 200
    assert actions[0]["include_screenshot"] is False
    assert actions[0]["include_accessibility_tree"] is True


def test_click_action_accepts_element_index_without_coordinates():
    """cua 元素寻址：带 element_index 时不需要 x/y。"""
    actions, error = _validate_actions([
        {"action": "click", "pid": 1, "window_id": 2, "element_index": 7},
    ])
    assert error == ""
    assert actions[0]["element_index"] == 7
    assert "x" not in actions[0]


def test_launch_app_requires_target():
    _, error = _validate_actions([{"action": "launch_app"}])
    assert "launch_app" in error


# ---------------------------------------------------------------------------
# P2 新动作：wait_for / multi_select / multi_edit / focus_window / resize_window
# ---------------------------------------------------------------------------


def test_wait_for_requires_condition_and_text():
    _, error = _validate_actions([{"action": "wait_for", "text": "登录"}])
    assert "condition" in error
    _, error = _validate_actions([{"action": "wait_for", "condition": "text_exists"}])
    assert "text" in error


def test_wait_for_element_condition_requires_window_target_and_clamps():
    _, error = _validate_actions([{"action": "wait_for", "condition": "text_exists", "text": "登录"}])
    assert "pid" in error

    actions, error = _validate_actions([
        {"action": "wait_for", "condition": "text_exists", "text": "登录", "pid": 1, "timeout": 500, "interval": 5},
    ])
    assert error == ""
    assert actions[0]["timeout"] == 60
    assert actions[0]["interval"] == 2.0


def test_wait_for_window_condition_does_not_require_pid():
    actions, error = _validate_actions([
        {"action": "wait_for", "condition": "window_exists", "text": "记事本"},
    ])
    assert error == ""
    assert actions[0]["condition"] == "window_exists"


def test_multi_select_validates_targets():
    _, error = _validate_actions([{"action": "multi_select"}])
    assert "targets" in error
    _, error = _validate_actions([{"action": "multi_select", "targets": [{"x": 1}]}])
    assert "targets[0]" in error

    actions, error = _validate_actions([
        {"action": "multi_select", "pid": 1, "targets": [{"element_index": 3}, {"x": 10, "y": 20}]},
    ])
    assert error == ""
    assert actions[0]["targets"][0] == {"element_index": 3}
    assert actions[0]["targets"][1] == {"x": 10, "y": 20}


def test_multi_select_rejects_too_many_targets():
    targets = [{"x": i, "y": i} for i in range(21)]
    _, error = _validate_actions([{"action": "multi_select", "targets": targets}])
    assert "上限" in error


def test_multi_edit_requires_text_per_target():
    _, error = _validate_actions([{"action": "multi_edit", "targets": [{"x": 1, "y": 2}]}])
    assert "text" in error

    actions, error = _validate_actions([
        {"action": "multi_edit", "clear": True, "targets": [{"element_index": 3, "text": "张三"}]},
    ])
    assert error == ""
    assert actions[0]["targets"][0] == {"element_index": 3, "text": "张三"}
    assert actions[0]["clear"] is True


def test_focus_and_resize_window_validation():
    _, error = _validate_actions([{"action": "focus_window"}])
    assert "pid" in error
    _, error = _validate_actions([{"action": "focus_window", "pid": 5}])
    assert error == ""

    _, error = _validate_actions([{"action": "resize_window", "pid": 5}])
    assert "window_id" in error
    _, error = _validate_actions([{"action": "resize_window", "pid": 5, "window_id": 6}])
    assert "至少一个" in error
    actions, error = _validate_actions([
        {"action": "resize_window", "pid": 5, "window_id": 6, "width": 1280, "height": 720},
    ])
    assert error == ""
    assert actions[0]["frame"] == {"width": 1280, "height": 720}


def test_drag_rejects_element_targets_explicitly():
    """此前 from_element 被"接受但丢弃"（静默无效）；现在显式拒绝，避免假支持。"""
    _, error = _validate_actions([
        {"action": "drag", "from_element": 3, "to_x": 100, "to_y": 200},
    ])
    assert "仅支持坐标" in error


def test_type_normalizes_clear_and_press_enter():
    actions, error = _validate_actions([
        {"action": "type", "text": "你好", "clear": True, "press_enter": True},
    ])
    assert error == ""
    assert actions[0]["clear"] is True
    assert actions[0]["press_enter"] is True


def test_multi_select_cua_executes_and_aggregates(monkeypatch):
    """cua 后端：逐项点击 + 聚合回执（单项失败不中断）。"""
    calls = []

    def fake_call_tool(tool, args):
        calls.append((tool, args))
        if args.get("element_index") == 2:
            return {"ok": False, "error": "元素失效"}
        return {"ok": True, "result": {}}

    monkeypatch.setattr(ccw.cua_driver_client, "call_tool", fake_call_tool)
    outcome = ccw._multi_select_cua({
        "action": "multi_select", "pid": 9, "window_id": 8,
        "targets": [{"element_index": 1}, {"element_index": 2}, {"x": 10, "y": 20}],
        "press_ctrl": False,
    })

    assert outcome["ok"] is True
    assert outcome["result"]["selected_count"] == 2
    assert outcome["result"]["partial"] is True
    assert outcome["result"]["items"][1]["ok"] is False
    assert [call[0] for call in calls] == ["click", "click", "click"]
    assert calls[0][1]["pid"] == 9 and calls[0][1]["element_index"] == 1
    assert calls[2][1]["x"] == 10


def test_multi_select_cua_rejects_press_ctrl():
    outcome = ccw._multi_select_cua({
        "action": "multi_select", "targets": [{"x": 1, "y": 2}], "press_ctrl": True,
    })
    assert outcome["ok"] is False
    assert "press_ctrl" in outcome["error"]


def test_wait_for_cua_matches_element_projection(monkeypatch):
    """wait_for：get_window_state(query) 投影非空即命中。"""

    def fake_call_tool(tool, args):
        assert tool == "get_window_state"
        assert args["query"] == "登录"
        assert args["include_screenshot"] is False
        return {
            "ok": True,
            "result": {
                "elements": [{"element_index": 4, "label": "登录", "role": "Button"}],
                "returned_element_count": 1,
                "total_element_count": 88,
            },
        }

    monkeypatch.setattr(ccw.cua_driver_client, "call_tool", fake_call_tool)
    outcome = ccw._wait_for_cua({
        "action": "wait_for", "condition": "text_exists", "text": "登录",
        "pid": 1, "window_id": 2, "timeout": 5, "interval": 0.2,
    })

    assert outcome["ok"] is True
    assert outcome["result"]["matched"] is True
    assert outcome["result"]["matched_state"]["element_index"] == 4


def test_wait_for_cua_timeout(monkeypatch):
    def fake_call_tool(tool, args):
        return {"ok": True, "result": {"elements": [], "returned_element_count": 0}}

    monkeypatch.setattr(ccw.cua_driver_client, "call_tool", fake_call_tool)
    outcome = ccw._wait_for_cua({
        "action": "wait_for", "condition": "text_exists", "text": "永不出现",
        "pid": 1, "timeout": 1, "interval": 0.2,
    })

    assert outcome["ok"] is False
    assert outcome["result"]["matched"] is False


def test_focus_window_cua_calls_bring_to_front(monkeypatch):
    calls = []

    def fake_call_tool(tool, args):
        calls.append((tool, args))
        return {"ok": True, "result": {"previous_fg_hwnd": 1, "now_fg_hwnd": 2}}

    monkeypatch.setattr(ccw.cua_driver_client, "call_tool", fake_call_tool)
    outcome = ccw._run_cua_action({"action": "focus_window", "pid": 5, "window_id": 6})

    assert outcome["ok"] is True
    assert calls == [("bring_to_front", {"pid": 5, "window_id": 6})]


def test_resize_window_cua_merges_current_bounds(monkeypatch):
    """缺省字段从 list_windows 的 bounds（{x,y,width,height}，真机实测结构）取当前值后合并。"""
    calls = []

    def fake_call_tool(tool, args):
        calls.append((tool, args))
        if tool == "list_windows":
            return {
                "ok": True,
                "result": {"windows": [{"window_id": 6, "pid": 5, "bounds": {"x": 10, "y": 20, "width": 800, "height": 600}}]},
            }
        return {"ok": True, "result": {"verified_geometry": {"x": 10, "y": 20, "width": 1280, "height": 720}}}

    monkeypatch.setattr(ccw.cua_driver_client, "call_tool", fake_call_tool)
    outcome = ccw._resize_window_cua({
        "action": "resize_window", "pid": 5, "window_id": 6, "frame": {"width": 1280, "height": 720},
    })

    assert outcome["ok"] is True
    assert calls[0][0] == "list_windows"
    assert calls[1] == (
        "set_window_frame",
        {"pid": 5, "window_id": 6, "width": 1280, "height": 720, "x": 10, "y": 20},
    )


class TestComputerTakeoverGate:
    """电脑接管闸门（2026-12-10）。

    前台 pyautogui 会抢焦点、移动真实鼠标：未接管必须结构化拒绝，
    且回执要能指导用户「去哪开启」；安卓目标与 cua 后台动作不受影响。
    """

    def test_will_use_foreground_for_pyautogui(self, monkeypatch):
        from scripts import computer_control_worker as ccw

        monkeypatch.setattr(ccw, "_resolve_backend", lambda: "pyautogui")
        actions = [{"action": "click", "x": 10, "y": 20}]
        assert ccw._will_use_foreground(actions, target="desktop") is True

    def test_will_not_use_foreground_for_cua(self, monkeypatch):
        from scripts import computer_control_worker as ccw

        monkeypatch.setattr(ccw, "_resolve_backend", lambda: "cua")
        assert ccw._will_use_foreground([{"action": "click", "x": 1, "y": 2}]) is False

    def test_will_not_use_foreground_for_android(self, monkeypatch):
        from scripts import computer_control_worker as ccw

        monkeypatch.setattr(ccw, "_resolve_backend", lambda: "pyautogui")
        assert ccw._will_use_foreground([{"action": "click", "x": 1, "y": 2}], target="android") is False

    def test_foreground_query_fail_closed(self, monkeypatch):
        """bridge 不在线/未配置 → 视为不允许降级（绝不默认放行）。"""
        from scripts import computer_control_worker as ccw

        monkeypatch.delenv("COMPUTER_FOREGROUND_URL", raising=False)
        assert ccw.computer_foreground_allowed() is False

        # 变量名与 desktop/main.js 注入的一致：COMPUTER_FOREGROUND_URL
        monkeypatch.setenv("COMPUTER_FOREGROUND_URL", "http://127.0.0.1:1/computer-foreground")
        monkeypatch.setenv("COMPUTER_BRIDGE_TOKEN", "t")
        # 端口不可达：_post_bridge 返回 None → False
        assert ccw.computer_foreground_allowed() is False

    def test_foreground_query_reads_mode_flag(self, monkeypatch):
        from scripts import computer_control_worker as ccw

        monkeypatch.setenv("COMPUTER_FOREGROUND_URL", "http://bridge/computer-foreground")
        monkeypatch.setattr(ccw, "_post_bridge", lambda *a, **kw: {"ok": True, "active": True})
        assert ccw.computer_foreground_allowed() is True
        monkeypatch.setattr(ccw, "_post_bridge", lambda *a, **kw: {"ok": True, "active": False})
        assert ccw.computer_foreground_allowed() is False


class TestActivityLabel:
    """动作文案：给用户看的话术，不能把内部动作名直接抛出去。"""

    def test_click_label(self):
        from scripts import computer_control_worker as ccw

        assert ccw._activity_label({"action": "click"}) == "点击界面"

    def test_click_element_label(self):
        from scripts import computer_control_worker as ccw

        assert ccw._activity_label({"action": "click", "element_index": 3}) == "点击界面元素 #3"

    def test_hotkey_label(self):
        from scripts import computer_control_worker as ccw

        assert ccw._activity_label({"action": "hotkey", "keys": ["ctrl", "s"]}) == "按下 ctrl+s"

    def test_launch_app_label(self):
        from scripts import computer_control_worker as ccw

        assert ccw._activity_label({"action": "launch_app", "app": "微信"}) == "打开「微信」"


class TestActivityReport:
    """轨迹上报：带坐标才上报坐标；不带坐标也要上报文案（状态条仍要更新）。"""

    def test_reports_coordinates_and_labels(self, monkeypatch):
        from scripts import computer_control_worker as ccw

        monkeypatch.setenv("COMPUTER_BRIDGE_URL", "http://bridge/computer-activity")
        sent = []
        monkeypatch.setattr(
            ccw, "_post_bridge", lambda url, payload, timeout: sent.append(payload) or {"ok": True}
        )
        ccw.report_computer_activity(
            [{"action": "click", "x": 120, "y": 340}, {"action": "click", "element_index": 2}],
            [{"ok": True}, {"ok": False}],
            foreground=True,
        )
        # 上报在后台线程：轮询等它完成（有上限，避免挂死）
        import time

        for _ in range(100):
            if len(sent) >= 2:
                break
            time.sleep(0.01)

        assert len(sent) == 2
        assert sent[0]["x"] == 120 and sent[0]["y"] == 340
        assert sent[0]["label"] == "点击界面"
        assert sent[0]["step"] == 1 and sent[0]["foreground"] is True
        # 元素寻址：不伪造坐标
        assert "x" not in sent[1] and "y" not in sent[1]
        assert sent[1]["label"] == "点击界面元素 #2"
        assert sent[1]["ok"] is False

    def test_no_url_no_report(self, monkeypatch):
        from scripts import computer_control_worker as ccw

        monkeypatch.delenv("COMPUTER_BRIDGE_URL", raising=False)
        called = []
        monkeypatch.setattr(ccw, "_post_bridge", lambda *a, **kw: called.append(1) or {})
        ccw.report_computer_activity([{"action": "click", "x": 1, "y": 2}], [{"ok": True}], foreground=False)
        assert called == []
