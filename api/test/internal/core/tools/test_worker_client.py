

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
