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
    assert payload == {"ok": False, "error": "上游 400", "model": "m1"}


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


def test_persist_and_build_result_falls_back_to_original_url():
    calls: list[str] = []

    def _persist(url, *, source, account_id=None):
        calls.append(url)
        if url.endswith("bad.png"):
            raise RuntimeError("storage down")
        return f"https://cos/{url.rsplit('/', 1)[-1]}"

    payload = json.loads(
        persist_and_build_result(
            ["https://up/good.png", "https://up/bad.png"],
            persist=_persist,
            source="qwen-image-edit-2509",
            model="Qwen/Qwen-Image-Edit-2509",
            account_id="acc-1",
        )
    )

    assert calls == ["https://up/good.png", "https://up/bad.png"]
    assert [item["url"] for item in payload["artifacts"]] == [
        "https://cos/good.png",
        "https://up/bad.png",
    ]
