"""图片类工具的统一产物回传信封单测。

历史缺陷：图片生成/编辑工具各写一套返回值（有的只回「✓ 成功」、有的拼多行文本），
而前端只认「JSON 且 ok=true 且带 artifact/artifacts」——图片生成成功也持久化了，
**用户侧却看不到图**（没有图片卡片）。
"""
import json

from internal.core.tools.builtin_tools.providers.image_result import (
    build_image_result,
    persist_and_build_result,
)


def test_single_image_returns_artifact_and_artifacts():
    payload = json.loads(build_image_result([{"url": "https://cdn/x.png"}], model="m1"))

    assert payload["ok"] is True
    assert payload["count"] == 1
    assert payload["artifacts"][0]["url"] == "https://cdn/x.png"
    # 单图同时给 artifact（既有提取路径优先读 artifact，双写保证两条都能命中）
    assert payload["artifact"]["url"] == "https://cdn/x.png"


def test_multiple_images_have_no_single_artifact_key():
    payload = json.loads(
        build_image_result(
            [{"url": "https://cdn/1.png"}, {"url": "https://cdn/2.png"}],
            model="m1",
        )
    )
    assert payload["count"] == 2
    assert "artifact" not in payload


def test_images_without_url_are_skipped_and_all_missing_is_error():
    payload = json.loads(build_image_result([{"url": ""}, {"url": "https://cdn/ok.png"}]))
    assert payload["ok"] is True
    assert payload["count"] == 1

    failed = json.loads(build_image_result([{"url": ""}]))
    assert failed["ok"] is False
    assert "没有可用的图片地址" in failed["error"]


def test_error_path_returns_ok_false_without_artifacts():
    payload = json.loads(build_image_result([], model="m1", error="上游 400"))
    # 模型标识只进日志，不进退回体（用户面黑盒）
    assert payload == {"ok": False, "error": "上游 400"}


def test_model_name_never_leaks_into_image_payload():
    success = json.loads(build_image_result([{"url": "https://cdn/x.png"}], model="Qwen/Qwen-Image"))
    failure = json.loads(build_image_result([], model="Qwen/Qwen-Image", error="x"))
    assert "model" not in success
    assert "Qwen" not in json.dumps(success, ensure_ascii=False)
    assert "Qwen" not in json.dumps(failure, ensure_ascii=False)


def test_extra_fields_are_flattened():
    payload = json.loads(
        build_image_result(
            [{"url": "https://cdn/x.png"}],
            model="m1",
            extra={"inference_seconds": 3.2, "seed": 42, "input_image_count": 2},
        )
    )
    assert payload["inference_seconds"] == 3.2
    assert payload["seed"] == 42
    assert payload["input_image_count"] == 2


def test_persist_and_build_result_carries_file_id_and_falls_back(monkeypatch):
    """产物必须带 `id`（UploadFile 主键）：小钰靠它把生成图建档入知识库当画中画素材；
    持久化失败时回退原始地址（仍要有图可看）。"""
    from internal.core.tools.builtin_tools.providers import generated_asset_persistence

    def _fake_persist(url, *, source, account_id=None, **kwargs):
        if url.endswith("bad.png"):
            raise RuntimeError("storage down")
        return {
            "url": f"https://cos/{url.rsplit('/', 1)[-1]}",
            "id": "uf-123",
            "name": "qwen-image_abc.png",
            "extension": "png",
        }

    monkeypatch.setattr(generated_asset_persistence, "persist_remote_image", _fake_persist)

    payload = json.loads(
        persist_and_build_result(
            ["https://up/good.png", "https://up/bad.png"],
            source="qwen-image-edit-2509",
            model="Qwen/Qwen-Image-Edit-2509",
            account_id="acc-1",
        )
    )

    assert [item["url"] for item in payload["artifacts"]] == [
        "https://cos/good.png",
        "https://up/bad.png",
    ]
    # 成功落库的那张带 file_id（→ artifact.id）；失败回退的那张没有 id
    assert payload["artifacts"][0]["id"] == "uf-123"
    assert "id" not in payload["artifacts"][1]
    # 持久化失败的回退名也不能带供应商前缀
    assert "qwen" not in payload["artifacts"][1]["name"].lower()


def test_kolors_returns_persisted_artifact_envelope(monkeypatch):
    """Kolors 必须返回统一 artifacts（持久化后的地址），不得回传临时 URL 文本。"""
    import json

    import importlib

    from internal.core.tools.builtin_tools.providers import generated_asset_persistence

    kolors = importlib.import_module(
        "internal.core.tools.builtin_tools.providers.siliconflow."
        "siliconflow_kolors_text_to_image"
    )

    class _Resp:
        def raise_for_status(self):
            return None

        def json(self):
            return {
                "images": [{"url": "https://tmp.example/a.png"}],
                "timings": {"inference": 1.2},
                "seed": 7,
            }

    monkeypatch.setattr(kolors.requests, "post", lambda *args, **kwargs: _Resp())
    monkeypatch.setattr(
        kolors.LanguageModelService,
        "get_provider_credentials",
        classmethod(lambda cls, provider=None: {"api_key": "k", "base_url": "https://api"}),
    )
    monkeypatch.setattr(
        generated_asset_persistence,
        "persist_remote_image",
        lambda url, source, account_id=None: {
            "url": "https://cos.example/a.png",
            "name": "a.png",
            "id": "file-1",
        },
    )

    payload = json.loads(kolors._generate_image("a cat"))

    assert payload["ok"] is True
    assert payload["artifacts"][0]["url"] == "https://cos.example/a.png"
    assert payload["artifacts"][0]["id"] == "file-1"
    assert "tmp.example" not in json.dumps(payload)
