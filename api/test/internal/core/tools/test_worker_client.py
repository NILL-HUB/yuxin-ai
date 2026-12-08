

import pytest

from internal.core.tools.builtin_tools.providers import worker_client


def test_bridge_401_is_translated_into_actionable_message(monkeypatch):
    """桥返回 401/unauthorized 时必须翻译成可操作提示。

    实测背景：设备心跳超出租约（180s）后服务端回退静态 token → 桥拒收 → 用户只看到
    裸 `unauthorized`，既不知道是桌面端离线、也不知道该怎么办（历史观感：本机功能"突然坏了"）。
    """
    import urllib.error

    from internal.core.tools.builtin_tools.providers import worker_client

    # 解析器是在函数体内导入的，必须打桩**来源模块**（打桩 worker_client 的属性无效）
    monkeypatch.setattr(
        "internal.service.desktop_bridge_resolver.resolve_desktop_bridge",
        lambda *_args, **_kwargs: ("http://host.docker.internal:9876", "stale-token"),
    )

    def _raise_401(*_args, **_kwargs):
        raise urllib.error.HTTPError(
            url="http://host.docker.internal:9876/exec",
            code=401,
            msg="Unauthorized",
            hdrs=None,
            fp=__import__("io").BytesIO(b'{"ok": false, "error": "unauthorized"}'),
        )

    monkeypatch.setattr(worker_client.urllib.request, "urlopen", _raise_401)

    result = worker_client.call_host_worker(
        {"requester": "acc-1"},
        purpose="/exec",
        error_prefix="调用本机终端失败",
        static_url_env="OS_AUTOMATION_URL",
        static_token_env="OS_AUTOMATION_TOKEN",
    )

    assert result["ok"] is False
    assert result["error_code"] == "desktop_unauthorized"
    assert "桌面端" in result["error"]
    assert "登录" in result["error"]
    # 原始错误保留在 detail，便于排障
    assert result["detail"] == "unauthorized"


def test_bridge_404_is_translated_into_client_upgrade_hint(monkeypatch):
    """旧版桌面端不含新端点（如 /system）时，404/not_found 必须翻译成「更新客户端」引导。

    背景：2026-10-13 系统能力内化新增的 /system 端点与桥/网关路由随桌面端发版生效；
    旧版 bridge 对未知 purpose 回 404 not_found——裸错误对用户毫无信息量。
    """
    import io
    import urllib.error

    from internal.core.tools.builtin_tools.providers import worker_client

    monkeypatch.setattr(
        "internal.service.desktop_bridge_resolver.resolve_desktop_bridge",
        lambda *_args, **_kwargs: ("http://host.docker.internal:9876", "bridge-token"),
    )

    def _raise_404(*_args, **_kwargs):
        raise urllib.error.HTTPError(
            url="http://host.docker.internal:9876/system",
            code=404,
            msg="Not Found",
            hdrs=None,
            fp=io.BytesIO(b'{"ok": false, "error": "not_found"}'),
        )

    monkeypatch.setattr(worker_client.urllib.request, "urlopen", _raise_404)

    result = worker_client.call_host_worker(
        {"requester": "acc-1"},
        purpose="/system",
        error_prefix="查询本机系统信息失败",
    )

    assert result["ok"] is False
    assert result["error_code"] == "desktop_outdated"
    assert "更新桌面端" in result["error"]
    assert result["detail"] == "not_found"


class _FakeStreamResponse:
    """伪 NDJSON 响应：headers 供 Content-Type 判定，迭代逐行产出。"""

    def __init__(self, lines, *, content_type="application/x-ndjson; charset=utf-8", raise_after=None):
        self._lines = lines
        self.headers = {"Content-Type": content_type}
        self._raise_after = raise_after

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def __iter__(self):
        for index, line in enumerate(self._lines):
            if self._raise_after is not None and index >= self._raise_after:
                raise ConnectionResetError("stream broken")
            yield line


def _ndjson(payload):
    import json

    return (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")


def _patch_stream_target(monkeypatch, worker_client):
    monkeypatch.setattr(worker_client, "_resolve_gateway_mode", lambda: "off")
    monkeypatch.setattr(
        worker_client,
        "resolve_direct_worker",
        lambda *_args, **_kwargs: ("http://host.docker.internal:9876/exec_stream", "bridge-token"),
    )


def _patch_stream_task_id(monkeypatch, worker_client, task_id="task-test-1"):
    class _FakeUUID:
        hex = task_id

    monkeypatch.setattr(worker_client.uuid, "uuid4", lambda: _FakeUUID())
    return task_id


def test_stream_host_worker_forwards_frames_and_returns_final_result(monkeypatch):
    """NDJSON 流：start/stdout/stderr 逐帧回调，result 帧作为最终工具结果返回。"""
    from internal.core.tools.builtin_tools.providers import worker_client

    _patch_stream_target(monkeypatch, worker_client)
    task_id = _patch_stream_task_id(monkeypatch, worker_client)
    lines = [
        _ndjson({"type": "start", "task_id": task_id, "command": "echo hi", "cwd": "D:/w", "shell": "gitbash"}),
        _ndjson({"type": "stdout", "data": "hi\n"}),
        _ndjson({"type": "stderr", "data": "warn\n"}),
        _ndjson({"type": "result", "result": {"ok": True, "exit_code": 0, "stdout": "hi\n"}}),
    ]
    monkeypatch.setattr(
        worker_client.urllib.request,
        "urlopen",
        lambda *_args, **_kwargs: _FakeStreamResponse(lines),
    )

    frames = []
    result = worker_client.stream_host_worker({"requester": "acc-1"}, on_frame=frames.append)

    assert result["ok"] is True
    assert result["exit_code"] == 0
    assert result["stdout"] == "hi\n"
    # start 也回调给上层（用于展示命令），result 帧不进 on_frame
    assert [frame["type"] for frame in frames] == ["start", "stdout", "stderr"]


def test_stream_host_worker_rejects_non_streaming_worker_without_reexec(monkeypatch):
    """非流式 worker 属于协议不匹配：明确失败，不回退重跑（新系统不留旧桥兼容）。"""
    from internal.core.tools.builtin_tools.providers import worker_client

    _patch_stream_target(monkeypatch, worker_client)
    monkeypatch.setattr(
        worker_client.urllib.request,
        "urlopen",
        lambda *_args, **_kwargs: _FakeStreamResponse(
            [_ndjson({"ok": False, "error": "not_found"})],
            content_type="application/json; charset=utf-8",
        ),
    )

    frames = []
    result = worker_client.stream_host_worker({"requester": "acc-1"}, on_frame=frames.append)

    assert result["ok"] is False
    assert "fallback" not in result
    assert result["error_code"] == "worker_protocol_mismatch"
    assert frames == []


def test_stream_host_worker_rejects_missing_task_id_echo(monkeypatch):
    """start 帧未回传停止句柄 → 协议不匹配，绝不假装可停止。"""
    from internal.core.tools.builtin_tools.providers import worker_client

    _patch_stream_target(monkeypatch, worker_client)
    _patch_stream_task_id(monkeypatch, worker_client)
    lines = [
        _ndjson({"type": "start", "command": "echo hi"}),
        _ndjson({"type": "stdout", "data": "hi\n"}),
        _ndjson({"type": "result", "result": {"ok": True, "exit_code": 0, "stdout": "hi\n"}}),
    ]
    monkeypatch.setattr(
        worker_client.urllib.request,
        "urlopen",
        lambda *_args, **_kwargs: _FakeStreamResponse(lines),
    )

    result = worker_client.stream_host_worker({"requester": "acc-1"}, on_frame=lambda _f: None)

    assert result["ok"] is False
    assert result["error_code"] == "worker_protocol_mismatch"
    assert "fallback" not in result


def test_stream_host_worker_does_not_fallback_after_stream_started(monkeypatch):
    """流中断但已收到帧：命令已在用户机器执行，禁止回退重跑（防副作用重复）。"""
    from internal.core.tools.builtin_tools.providers import worker_client

    _patch_stream_target(monkeypatch, worker_client)
    task_id = _patch_stream_task_id(monkeypatch, worker_client)
    lines = [
        _ndjson({"type": "start", "task_id": task_id, "command": "npm install"}),
        _ndjson({"type": "stdout", "data": "installing...\n"}),
        _ndjson({"type": "stdout", "data": "still running\n"}),
    ]
    monkeypatch.setattr(
        worker_client.urllib.request,
        "urlopen",
        lambda *_args, **_kwargs: _FakeStreamResponse(lines, raise_after=2),
    )

    frames = []
    result = worker_client.stream_host_worker({"requester": "acc-1"}, on_frame=frames.append)

    assert result["ok"] is False
    assert "fallback" not in result
    assert "中断" in result["error"]
    assert len(frames) == 2


def test_stream_host_worker_skips_gateway_mode(monkeypatch):
    """设备网关是请求/响应模型：prefer 模式下直接让调用方回退非流式。"""
    from internal.core.tools.builtin_tools.providers import worker_client

    monkeypatch.setattr(worker_client, "_resolve_gateway_mode", lambda: "prefer")
    result = worker_client.stream_host_worker({"requester": "acc-1"}, on_frame=lambda _frame: None)

    assert result["ok"] is False
    assert result["fallback"] == "exec"


def test_inject_session_scopes_skips_invalid_account_id():
    """模型把 requester 写成 "user" 时不能查 SQL，否则事务 aborted 会拖垮整轮工具。"""
    from internal.core.tools.builtin_tools.providers.worker_client import (
        _inject_session_scopes,
    )

    payload = {"requester": "user", "session_id": "conv-1", "op": "read"}

    assert _inject_session_scopes(payload) == payload


def test_stream_host_worker_preassigns_task_id_for_remote_stop(monkeypatch):
    """停止协议：请求体必须带服务端预生成的 task_id，设备端据此杀进程树。"""
    from internal.core.tools.builtin_tools.providers import worker_client

    _patch_stream_target(monkeypatch, worker_client)
    captured = {}

    class _Response:
        headers = {"Content-Type": "application/x-ndjson"}

        def __iter__(self):
            return iter(
                [
                    _ndjson(
                        {
                            "type": "result",
                            "result": {"ok": True, "exit_code": 0, "stdout": ""},
                        }
                    )
                ]
            )

        def close(self):
            pass

    def _urlopen(request, **_kwargs):
        import json

        captured["payload"] = json.loads(request.data.decode("utf-8"))
        return _Response()

    monkeypatch.setattr(worker_client.urllib.request, "urlopen", _urlopen)

    worker_client.stream_host_worker({"requester": "acc-1"}, on_frame=lambda _f: None)

    assert captured["payload"]["task_id"]
    assert len(captured["payload"]["task_id"]) == 32


def test_kill_remote_stream_task_calls_exec_kill(monkeypatch):
    from internal.core.tools.builtin_tools.providers import worker_client

    captured = {}

    def _call(payload, **kwargs):
        captured["payload"] = payload
        captured.update(kwargs)
        return {"ok": True}

    monkeypatch.setattr(worker_client, "call_host_worker", _call)

    worker_client._kill_remote_stream_task(
        {"requester": "acc-1", "device_id": "dev-9"}, "task-abc"
    )

    assert captured["purpose"] == "/exec_kill"
    assert captured["payload"] == {
        "task_id": "task-abc",
        "requester": "acc-1",
        "device_id": "dev-9",
    }


# ---------------------------------------------------------------------------
# 桌面不可用 → 硬停止语义（2026-12-09 AB 实测修复）
#
# 实测缺陷：桌面端离线时，os_terminal 只返回裸错误，模型以为可以重试 → 连调 5 次，
# 最终回答里把「客户端不在线」重复了 4 段。此前 annotate_desktop_unavailable 只被
# browser_action / computer_action 显式调用，host_os 系列全漏。现收敛到
# call_host_worker / stream_host_worker 出口统一注入。
# ---------------------------------------------------------------------------


def test_desktop_offline_result_gets_hard_stop():
    result = worker_client.annotate_desktop_unavailable(
        {"ok": False, "error": "指定的设备当前不可用", "error_code": "desktop_offline"}
    )

    assert result["hard_stop"] is True
    assert "os_terminal" in result["fallback_forbidden"]
    assert "【停止】" in result["error"]
    assert "一次" in result["error"] or "结束本轮" in result["error"]


def test_annotate_is_idempotent():
    """browser/computer 既走出口又自己调用一次，重复标注不能拼接两遍。"""
    first = worker_client.annotate_desktop_unavailable(
        {"ok": False, "error": "离线", "error_code": "desktop_offline"}
    )
    second = worker_client.annotate_desktop_unavailable(dict(first))

    assert first["error"] == second["error"]
    assert second["error"].count("【停止】") == 1


def test_success_result_is_untouched():
    ok = {"ok": True, "stdout": "hello"}
    assert worker_client.annotate_desktop_unavailable(dict(ok)) == ok


def test_business_error_without_desktop_code_is_not_hard_stop():
    """普通业务错误（文件不存在等）不得被标成硬停止，否则会误终止正常重试。"""
    result = worker_client.annotate_desktop_unavailable(
        {"ok": False, "error": "文件不存在"}
    )
    assert "hard_stop" not in result
    assert "【停止】" not in result["error"]


@pytest.mark.parametrize(
    "code",
    ["desktop_offline", "desktop_unreachable", "desktop_unauthorized", "desktop_outdated"],
)
def test_all_desktop_error_codes_are_hard_stop(code):
    result = worker_client.annotate_desktop_unavailable(
        {"ok": False, "error": "x", "error_code": code}
    )
    assert result["hard_stop"] is True


def test_call_host_worker_annotates_through_single_exit(monkeypatch):
    """守卫：call_host_worker 必须在出口统一 annotate（本机工具唯一出口）。

    若有人把包装拆掉、改回直接返回 _call_host_worker_raw 的结果，本测试失败。
    """
    monkeypatch.setattr(
        worker_client,
        "_call_host_worker_raw",
        lambda *a, **k: {"ok": False, "error": "离线", "error_code": "desktop_offline"},
    )

    result = worker_client.call_host_worker({}, purpose="/exec", error_prefix="x")

    assert result["hard_stop"] is True


def test_stream_host_worker_annotates_through_single_exit(monkeypatch):
    monkeypatch.setattr(
        worker_client,
        "_stream_host_worker_raw",
        lambda *a, **k: {"ok": False, "error": "离线", "error_code": "desktop_offline"},
    )

    result = worker_client.stream_host_worker({}, on_frame=lambda f: None)

    assert result["hard_stop"] is True
