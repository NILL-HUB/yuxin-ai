"""生成类方言适配层（`generation/dialects.py`）。

## 背景（2026-12-02 架构重构）

改造前每家供应商的差异写在**每个工具内部**：

```python
is_ark = "volces.com" in base_url.lower()
if is_ark:
    body = {"size": s, "response_format": "url"}
else:
    body = {"image_size": s, "num_inference_steps": n, "cfg": c}
```

加一个供应商就要在每个工具里加 `if`——补丁组成的轮胎。现收敛为本模块。
"""
import pytest

from internal.core.tools.builtin_tools.providers.generation import dialects


class TestProviderDetection:
    @pytest.mark.parametrize(
        ("base_url", "provider_name", "expected"),
        [
            ("https://ark.cn-beijing.volces.com/api/v3", "", "ark"),
            ("", "VolcanoArk", "ark"),
            ("", "volcengine", "ark"),
            ("https://api.siliconflow.cn/v1", "", "siliconflow"),
            ("", "SiliconFlow", "siliconflow"),
            ("https://api.atlascloud.com/v1", "", "atlascloud"),
            ("", "atlascloud", "atlascloud"),
            ("https://api.stability.ai", "", "stability"),
            ("https://api.openai.com/v1", "", "openai"),
            # 未知一律回落 openai（最通用）
            ("https://unknown.example.com/v1", "", "openai"),
            ("", "", "openai"),
        ],
    )
    def test_detect(self, base_url, provider_name, expected):
        assert dialects.provider_of(base_url, provider_name) == expected

    def test_provider_name_wins_over_url(self):
        """显式 provider 名优先于 URL 推断（模型池记录最准）。"""
        assert dialects.provider_of("https://ark.cn-beijing.volces.com", "SiliconFlow") == "siliconflow"


class TestBuildImageRequest:
    def test_ark_uses_size_and_response_format(self):
        body = dialects.build_image_request(
            provider="ark", model="doubao-seedream-5-5-261028",
            prompt="a cat", size="1024x1024",
        )
        assert body["size"] == "1024x1024"
        assert body["response_format"] == "url"
        assert "image_size" not in body, "Ark 不得用 image_size"
        assert "num_inference_steps" not in body

    def test_siliconflow_uses_image_size(self):
        body = dialects.build_image_request(
            provider="siliconflow", model="Qwen/Qwen-Image", prompt="a cat",
            size="1328x1328", num_inference_steps=30, cfg=5.0,
        )
        assert body["image_size"] == "1328x1328"
        assert body["num_inference_steps"] == 30
        assert body["cfg"] == 5.0
        assert "size" not in body

    def test_openai_standard(self):
        body = dialects.build_image_request(
            provider="openai", model="gpt-image-1", prompt="a cat",
            size="1024x1024", quality="high",
        )
        assert body["size"] == "1024x1024"
        assert body["quality"] == "high"

    def test_unsupported_params_dropped(self):
        """provider 不支持的参数必须丢弃（多传会 400）。"""
        body = dialects.build_image_request(
            provider="ark", model="m", prompt="p",
            num_inference_steps=50,   # Ark 不支持
            cfg=4.0,                  # Ark 不支持
            negative_prompt="ugly",   # Ark 不支持
        )
        assert "num_inference_steps" not in body
        assert "cfg" not in body
        assert "negative_prompt" not in body

    def test_empty_values_not_sent(self):
        body = dialects.build_image_request(
            provider="openai", model="m", prompt="p", size="", quality=None,
        )
        assert "size" not in body
        assert "quality" not in body

    def test_reference_images_field_differs(self):
        """参考图字段名各 provider 不同。"""
        ark = dialects.build_image_request(
            provider="ark", model="m", prompt="p", image_urls=["u1"],
        )
        assert ark["image"] == "u1"

        atlas = dialects.build_image_request(
            provider="atlascloud", model="m", prompt="p", image_urls=["u1", "u2"],
        )
        assert atlas["images"] == ["u1", "u2"]


class TestParseResponse:
    def test_ark_data_url(self):
        urls = dialects.parse_image_response(
            "ark", {"data": [{"url": "https://x/1.png"}]}
        )
        assert urls == ["https://x/1.png"]

    def test_siliconflow_images_url(self):
        urls = dialects.parse_image_response(
            "siliconflow", {"images": [{"url": "https://y/1.png"}]}
        )
        assert urls == ["https://y/1.png"]

    def test_atlascloud_outputs(self):
        assert dialects.parse_image_response(
            "atlascloud", {"outputs": ["https://z/1.png"]}
        ) == ["https://z/1.png"]
        assert dialects.parse_image_response(
            "atlascloud", {"outputs": [{"url": "https://z/2.png"}]}
        ) == ["https://z/2.png"]

    def test_stability_base64_not_url(self):
        """Stability 返回 base64，需上层转存——本层返回空列表。"""
        assert dialects.parse_image_response(
            "stability", {"artifacts": [{"base64": "AAAA"}]}
        ) == []

    def test_malformed_returns_empty_not_raise(self):
        """结构不匹配返回空列表，不抛异常（由调用方给业务错误）。"""
        assert dialects.parse_image_response("ark", {}) == []
        assert dialects.parse_image_response("ark", {"data": "not-a-list"}) == []
        assert dialects.parse_image_response("siliconflow", {"images": None}) == []


class TestSupportedParams:
    def test_ark_declares_its_params(self):
        params = dialects.supported_params("ark")
        assert "response_format" in params
        assert "watermark" in params

    def test_siliconflow_declares_its_params(self):
        params = dialects.supported_params("siliconflow")
        assert "num_inference_steps" in params
        assert "cfg" in params
        assert "negative_prompt" in params

    def test_unknown_falls_back_to_openai(self):
        assert dialects.supported_params("nonsense") == dialects.supported_params("openai")


class TestExpectedShape:
    def test_each_provider_has_hint(self):
        for prov in dialects.PROVIDERS:
            shape = dialects.expected_response_shape(prov)
            assert shape.startswith("{"), f"{prov} 的期望结构提示不能为空"


class TestArkSizeGuard:
    """方舟 `size` 面积下限兜底（2026-12-03：1024x768 被 400 拒绝的真实案例）。"""

    def test_rejects_area_below_threshold_is_scaled_up(self):
        # 1024x768 = 786432 < 921600 → 等比放大
        out = dialects.build_image_request(
            provider="ark", model="m", prompt="p", size="1024x768"
        )["size"]
        w, h = (int(v) for v in out.split("x"))
        assert w * h >= dialects.ARK_MIN_AREA, f"放大后仍不足：{out}"
        # 保持原 4:3 构图（允许 8 对齐带来的微小偏差）
        assert abs(w / h - 1024 / 768) < 0.05, f"宽高比被破坏：{out}"

    def test_compliant_area_passes_through_unchanged(self):
        for size in ("1024x1024", "2048x2048", "1200x900", "1280x720"):
            assert (
                dialects.build_image_request(
                    provider="ark", model="m", prompt="p", size=size
                )["size"]
                == size
            ), size

    def test_non_wxh_input_is_returned_as_is(self):
        # 2K / 空 等无法解析的形式交给服务端判断，不在本地臆断
        assert dialects._ark_safe_size("2K") == "2K"
        assert dialects._ark_safe_size("") == ""
        assert dialects._ark_safe_size("auto") == "auto"

    def test_other_providers_untouched(self):
        # 只对方舟生效：OpenAI 标准方言不改写尺寸
        assert (
            dialects.build_image_request(
                provider="openai", model="m", prompt="p", size="512x512"
            )["size"]
            == "512x512"
        )


class TestExtractErrorMessage:
    """失败响应体的可归因提取（此前只记 "HTTP 400"，排障无门）。"""

    class _Resp:
        def __init__(self, status_code, text, payload=None):
            self.status_code = status_code
            self.text = text
            self._payload = payload

        def json(self):
            if self._payload is None:
                raise ValueError("not json")
            return self._payload

    def test_ark_error_message_with_param(self):
        resp = self._Resp(
            400,
            "",
            {
                "error": {
                    "code": "InvalidParameter",
                    "message": "image area must be at least 921600 pixels",
                    "param": "size",
                }
            },
        )
        msg = dialects.extract_error_message(resp)
        assert "921600" in msg
        assert "param=size" in msg

    def test_openai_style_error_string(self):
        resp = self._Resp(401, "", {"error": "invalid api key"})
        assert dialects.extract_error_message(resp) == "invalid api key"

    def test_top_level_message(self):
        resp = self._Resp(429, "", {"message": "rate limited"})
        assert "rate limited" in dialects.extract_error_message(resp)

    def test_non_json_falls_back_to_compacted_text(self):
        resp = self._Resp(502, "<html>\n  <body>Bad Gateway</body>\n</html>")
        msg = dialects.extract_error_message(resp)
        assert "Bad Gateway" in msg
        assert "\n" not in msg, "多行文本必须压成单行，避免污染日志"

    def test_empty_body_is_still_actionable(self):
        resp = self._Resp(400, "")
        assert "400" in dialects.extract_error_message(resp)
