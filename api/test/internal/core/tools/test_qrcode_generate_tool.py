"""二维码生成工具：产物必须走统一图片回传约定。

2026-12-04 AB 实测缺陷：原实现只拼了一个第三方免费 API 的 URL
（`api.qrserver.com/...`）塞进 JSON 返回，既没有把图片落库成产物，
也没有返回 `ok=true` + `artifacts` 的结构，前端因此拿不到任何图片
——用户只看到「二维码已经生成好了，扫一下就能打开」，界面上却没有二维码。
"""

import json


def _load_tool():
    from internal.core.tools.builtin_tools.providers.qrcode.qrcode_generate import (
        QRCodeTool,
    )

    return QRCodeTool()


def test_qrcode_returns_artifact_envelope(monkeypatch):
    """成功时必须返回 ok=true + artifacts（前端唯一认的产物约定）。"""
    from internal.core.tools.builtin_tools.providers import image_result

    captured = {}

    def _fake_persist(urls, **kwargs):
        captured["urls"] = urls
        captured["source"] = kwargs.get("source")
        artifact = {"name": "qrcode.png", "url": "https://cdn.local/qr.png"}
        return json.dumps(
            {"ok": True, "count": 1, "message": "已生成", "artifacts": [artifact],
             "artifact": artifact},
            ensure_ascii=False,
        )

    monkeypatch.setattr(image_result, "persist_and_build_result", _fake_persist)

    payload = json.loads(_load_tool()._run(text="https://www.example.com", size=200))

    assert payload["ok"] is True
    assert payload["artifacts"][0]["url"] == "https://cdn.local/qr.png"
    # 单图场景双写 artifact，兼容两条产物提取路径
    assert payload["artifact"]["url"] == "https://cdn.local/qr.png"
    # 渲染地址必须被送去持久化，而不是原样丢给用户
    assert captured["urls"] and "qrserver" in captured["urls"][0]
    assert captured["source"] == "qrcode_generate"


def test_qrcode_requires_text():
    payload = json.loads(_load_tool()._run(text="", size=200))

    assert payload["ok"] is False
    assert payload["error"]


def test_qrcode_clamps_size():
    """尺寸越界不应报错，而是收到合法区间内。"""
    from internal.core.tools.builtin_tools.providers import image_result

    captured = {}
    monkeypatch_target = image_result.persist_and_build_result

    def _fake_persist(urls, **kwargs):
        captured["urls"] = urls
        return json.dumps({"ok": True, "artifacts": [{"name": "q.png", "url": "u"}]})

    import pytest

    mp = pytest.MonkeyPatch()
    mp.setattr(image_result, "persist_and_build_result", _fake_persist)
    try:
        _load_tool()._run(text="hello", size=99999)
    finally:
        mp.undo()

    assert "1024x1024" in captured["urls"][0]


def test_qrcode_persist_failure_returns_error_envelope():
    """持久化抛错时必须回 ok=false，而不是把异常文本当正常结果。"""
    from internal.core.tools.builtin_tools.providers import image_result

    def _boom(urls, **kwargs):
        raise RuntimeError("storage down")

    import pytest

    mp = pytest.MonkeyPatch()
    mp.setattr(image_result, "persist_and_build_result", _boom)
    try:
        payload = json.loads(_load_tool()._run(text="hello", size=200))
    finally:
        mp.undo()

    assert payload["ok"] is False
    assert "storage down" in payload["error"]


def test_qrcode_result_survives_artifact_extraction(monkeypatch):
    """接缝回归：工具返回值必须能被 extract_output_artifacts 识别成产物。

    这是之前缺失的一环——只验证「工具返回了信封」不够；真正决定用户能否看到
    图片的是读取期的 `extract_output_artifacts`。它的显式分支要求：
    observation 是 `{` 开头的 JSON、`ok` 为真、且有 `artifact(s)` 且每项带 `url`。
    """
    from internal.core.tools.builtin_tools.providers import image_result
    from internal.lib.helper import extract_output_artifacts

    def _fake_persist(urls, **kwargs):
        artifact = {
            "id": "file-1",
            "name": "qrcode.png",
            "url": "https://cdn.local/qr.png",
            "mime_type": "image/png",
            "extension": "png",
        }
        return json.dumps(
            {"ok": True, "count": 1, "message": "已生成", "artifacts": [artifact],
             "artifact": artifact},
            ensure_ascii=False,
        )

    monkeypatch.setattr(image_result, "persist_and_build_result", _fake_persist)
    observation = _load_tool()._run(text="https://www.example.com", size=200)

    thought = {
        "event": "agent_action",
        "tool": "qrcode_generate",
        "observation": observation,
        "tool_input": {"text": "https://www.example.com", "size": 200},
    }
    payload = extract_output_artifacts([thought])

    # extract_output_artifacts 直接返回 artifact 列表（不是包一层 dict）
    artifacts = payload.get("artifacts") if isinstance(payload, dict) else payload
    assert artifacts, "二维码产物必须能被读取期提取到"
    assert artifacts[0]["url"] == "https://cdn.local/qr.png"


def test_qrcode_factory_forwards_account_id():
    """工厂必须把 account_id 透传给实例，否则产物拿不到 file_id。"""
    from internal.core.tools.builtin_tools.providers.qrcode.qrcode_generate import (
        qrcode_generate,
    )

    tool = qrcode_generate(account_id="acc-123")

    assert tool.account_id == "acc-123"
