"""生成类媒体资产统一落库（generated_asset_persistence）与视频产物信封单测。

历史缺陷（2026-10-14 真机验收实测）：qwen 与 atlascloud 各写一份 persist_remote_image，
都只返回 URL、丢掉 UploadFile.id → 小钰生成的图片在对话里只有链接、没有 file_id，
`upload_to_knowledge_base` 无法建档 → `video_finish` 的 overlays（画中画/贴纸）无料可用。
"""
import json
from types import SimpleNamespace

from internal.core.tools.builtin_tools.providers import generated_asset_persistence as gap
from internal.core.tools.builtin_tools.providers.video_result import build_video_result


class _FakeResponse:
    def __init__(self, content=b"bytes", content_type="image/png", status=200):
        self.content = content
        self.headers = {"Content-Type": content_type}
        self.status_code = status

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


def test_guess_asset_extension_prefers_url_then_content_type():
    assert gap.guess_asset_extension("https://x/a.webp", "image/png", kind="image") == "webp"
    assert gap.guess_asset_extension("https://x/a", "image/jpeg", kind="image") == "jpg"
    assert gap.guess_asset_extension("https://x/a", "video/mp4", kind="video") == "mp4"
    # 未知一律回落默认值（图片 png / 视频 mp4）
    assert gap.guess_asset_extension("https://x/a", "", kind="image") == "png"
    assert gap.guess_asset_extension("https://x/a", "", kind="video") == "mp4"
    # kind 与扩展名不匹配时按 content-type 推断（防止把 mp4 存成 png）
    assert gap.guess_asset_extension("https://x/a.png", "video/mp4", kind="video") == "mp4"


def test_persist_remote_image_returns_file_id_when_account_given(monkeypatch):
    """有 account_id 时必须建 UploadFile 记录并把 id 带出来（产物可被后续引用）。"""
    captured = {}

    class FakeFileCenter:
        def save_generated_asset(self, account_id, *, filename, content, folder, mime_type=None):
            captured.update(
                account_id=account_id, filename=filename, content=content,
                folder=folder, mime_type=mime_type,
            )
            return {
                "url": "https://cos/generated.png",
                "upload_file": SimpleNamespace(id="uf-777"),
            }

    monkeypatch.setattr(gap.requests, "get", lambda url, timeout=None: _FakeResponse())
    import app.http.module as module

    monkeypatch.setattr(
        module.injector, "get", lambda cls: FakeFileCenter(), raising=False
    )

    asset = gap.persist_remote_image(
        "https://up/a.png", source="qwen-image", account_id="acc-1"
    )
    assert asset["url"] == "https://cos/generated.png"
    assert asset["id"] == "uf-777"
    assert asset["extension"] == "png"
    assert asset["mime_type"] == "image/png"
    assert captured["folder"] == "generated-images"
    # 文件名是用户可见信息：供应商名不得进入（qwen-image → generated-image）
    assert captured["filename"].startswith("generated-image_")
    assert "qwen" not in captured["filename"].lower()


def test_persist_remote_video_without_account_uses_storage_port():
    """未提供账号时只落对象、不建记录（file_id 为空）——保持既有行为。"""
    class FakeStorage:
        def upload_bytes_without_record(self, *, filename, content, folder):
            return f"https://cos/{folder}/{filename}"

    import internal.core.tools.builtin_tools.providers.generated_asset_persistence as mod

    original = mod.requests.get
    mod.requests.get = lambda url, timeout=None: _FakeResponse(
        content=b"v", content_type="video/mp4"
    )
    try:
        asset = mod.persist_remote_video(
            "https://up/a", source="seedance", storage_port=FakeStorage()
        )
    finally:
        mod.requests.get = original

    assert asset["id"] == ""
    assert asset["extension"] == "mp4"
    assert "/generated-videos/" in asset["url"]


def test_build_video_result_envelope_matches_image_contract():
    payload = json.loads(
        build_video_result(
            [{"url": "https://cos/v.mp4", "id": "uf-1", "name": "v.mp4"}],
            model="bytedance/seedance-2.0/text-to-video",
            extra={"duration": 5},
        )
    )
    assert payload["ok"] is True
    assert payload["count"] == 1
    assert payload["artifact"]["url"] == "https://cos/v.mp4"
    assert payload["artifact"]["id"] == "uf-1"
    assert payload["duration"] == 5
    # 模型供应商信息只进日志，不进退回体（用户面黑盒）
    assert "model" not in payload
    assert "bytedance" not in json.dumps(payload, ensure_ascii=False)


def test_build_video_result_error_and_empty_are_ok_false():
    assert json.loads(build_video_result([], error="上游超时"))["ok"] is False
    assert json.loads(build_video_result([{"url": ""}]))["ok"] is False


def test_octet_stream_image_falls_back_to_extension_mime(monkeypatch):
    """供应商直链返回 application/octet-stream 时，图片 mime 必须按扩展名归一。"""
    monkeypatch.setattr(
        gap.requests,
        "get",
        lambda url, timeout=None: _FakeResponse(content_type="application/octet-stream"),
    )

    class FakeFileCenter:
        def save_generated_asset(self, account_id, *, filename, content, folder, mime_type=None):
            return {
                "url": f"https://cos/{filename}",
                "upload_file": SimpleNamespace(id="uf-1"),
            }

    import app.http.module as module

    monkeypatch.setattr(module.injector, "get", lambda cls: FakeFileCenter(), raising=False)

    asset = gap.persist_remote_image("https://up/a", source="kolors", account_id="acc-1")

    assert asset["extension"] == "png"
    assert asset["mime_type"] == "image/png"
