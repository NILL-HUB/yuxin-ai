"""`image_generate` 通用工具的**可调用性**守卫（2026-12-02）。

## 为什么单独写这个文件

2026-12-02 实测发现：`image_generate` 与 `video_generate` 都用 `Tool(...)` 构造，
而 LangChain 的 `Tool` 是**单输入工具**——`tool.invoke({...})` 会把 dict 展开成
位置参数，直接抛：

```
ToolException: Too many arguments to single-input tool image_generate.
```

后果是「工具已注册、模型池已配好、场景全通」，但**Agent 一调用就炸**。
单测此前只测方言层与解析函数，绕过了工具实例化这一环，因此全绿却不可用。

本文件只守一件事：**工具实例必须能被 invoke，且参数 schema 完整**。
任何把构造方式退回 `Tool(...)`、或漏掉参数声明的改动都会在这里失败。
"""
import importlib

import pytest

from internal.exception import FailException

img = importlib.import_module(
    "internal.core.tools.builtin_tools.providers.generation.image_generate"
)


class TestToolIsCallable:
    def test_is_structured_tool(self):
        """必须是 StructuredTool（单输入 Tool 无法接收多参数 schema）。"""
        tool = img.image_generate(account_id="acc-1")
        assert type(tool).__name__ == "StructuredTool"

    def test_schema_declares_all_arguments(self):
        tool = img.image_generate(account_id="acc-1")
        properties = tool.args_schema.model_json_schema().get("properties") or {}
        # 这些参数少一个，Agent 就没法表达对应能力
        for field in ("scene", "prompt", "image_urls", "size", "extra_params"):
            assert field in properties, f"schema 缺少参数 {field}"

    def test_invoke_reaches_business_logic(self, monkeypatch):
        """invoke({...}) 必须真的走到业务逻辑（而不是在参数展开阶段炸掉）。

        用非法场景触发业务层 ValueError 来证明「已进入 _run」——如果构造方式
        退回 Tool(...)，这里会抛 ToolException 而不是 ValueError。
        """
        tool = img.image_generate(account_id="acc-1")
        with pytest.raises(ValueError) as exc:
            tool.invoke({"prompt": "一只猫", "scene": "not_a_scene"})
        assert "not_a_scene" in str(exc.value)


class TestValidation:
    def test_empty_prompt_rejected(self):
        tool = img.image_generate(account_id="acc-1")
        with pytest.raises(FailException) as exc:
            tool.invoke({"prompt": "  "})
        assert "prompt" in str(exc.value)

    @pytest.mark.parametrize(
        "scene", ["image_edit", "image_to_image", "layer_split"]
    )
    def test_edit_scenes_require_reference_image(self, scene):
        """编辑类场景缺参考图必须在**调模型前**拦掉（白占配额）。"""
        tool = img.image_generate(account_id="acc-1")
        with pytest.raises(FailException) as exc:
            tool.invoke({"prompt": "换成夜景", "scene": scene})
        assert "参考图" in str(exc.value)

    def test_transparent_does_not_require_image(self):
        """透明背景可用纯描述（部分模型支持文生透明图），不强制参考图。"""
        tool = img.image_generate(account_id="acc-1")
        with pytest.raises(Exception) as exc:
            # 会走到「没有可用模型」而不是「缺参考图」
            tool.invoke({"prompt": "一个苹果", "scene": "transparent"})
        assert "参考图" not in str(exc.value)


class TestContextInjection:
    def test_account_id_comes_from_factory(self, monkeypatch):
        """account_id 由工厂注入（实例化期），必须传到产物落库调用里。

        背景：早前从 `_run(**inner)` 取 account_id 恒为空 —— `inner` 只有工具
        调用参数，没有工厂上下文。表现是产物落到公共目录、用户在自己的文件
        中心看不到。这里用替身截获落库调用参数来锁住该链路。
        """
        captured = {}

        def _fake_resolve(**kwargs):
            captured.update(kwargs)
            return "{}"

        monkeypatch.setattr(img, "_resolve_model_and_call", _fake_resolve)
        monkeypatch.setattr(
            img.scene_router, "normalize_scene", lambda mt, s: "text_to_image"
        )

        tool = img.image_generate(account_id="acc-42")
        tool.invoke({"prompt": "海"})

        assert captured["account_id"] == "acc-42"


class TestArtifactEnvelope:
    """产物回传契约（从已下线的 `qwen_image_text_to_image` 测试迁移而来）。

    这三个断言覆盖的是**用户能否看到图**，与具体用哪个模型无关，因此必须挂在
    通用工具上继续守：

    1. `ok=True` + `artifacts[]`：前端只认这个信封（历史上返回纯文本多行 URL，
       用户「生成成功但看不到图」）；
    2. `artifact.id` 透传 file_id：小钰靠它把生成图建档入知识库当画中画素材；
    3. 落库失败必须抛错：不能吞掉后返回一个供应商临时直链（几分钟后失效）。
    """

    def _install(self, monkeypatch, *, persist):
        monkeypatch.setattr(img.scene_router, "resolve_candidates", lambda *a, **kw: [
            {"provider": "VolcanoArk", "model": "doubao-seedream-5-5-261028",
             "base_url": "https://ark.cn-beijing.volces.com/api/v3", "api_key": "k"},
        ])
        monkeypatch.setattr(img.dialects, "provider_of", lambda *a, **kw: "ark")
        monkeypatch.setattr(img.dialects, "build_image_request", lambda **kw: {"prompt": "x"})

        class _Resp:
            @staticmethod
            def raise_for_status():
                return None

            @staticmethod
            def json():
                return {"data": [{"url": "https://temporary.example.com/output.png?token=1"}]}

        monkeypatch.setattr(img.requests, "post", lambda *a, **kw: _Resp())
        monkeypatch.setattr(img, "persist_remote_image", persist)

    def test_success_returns_artifact_envelope(self, monkeypatch):
        import json

        captured = {}

        def _persist(image_url, *, source, account_id=None, **_kw):
            captured.update({"url": image_url, "source": source, "account_id": account_id})
            return {
                "url": "https://cos.example.com/generated.png",
                "id": "uf-42",
                "name": "generated.png",
                "extension": "png",
            }

        self._install(monkeypatch, persist=_persist)
        tool = img.image_generate(account_id="acc-1")
        payload = json.loads(tool.invoke({"prompt": "上海初夏旅行穿搭"}))

        assert captured["url"].startswith("https://temporary.example.com/output.png")
        assert captured["account_id"] == "acc-1"
        assert payload["ok"] is True
        assert payload["artifacts"][0]["url"] == "https://cos.example.com/generated.png"
        assert payload["artifact"]["url"] == "https://cos.example.com/generated.png"
        # file_id 透传成 artifact.id：小钰靠它把生成图建档入知识库当画中画素材
        assert payload["artifact"]["id"] == "uf-42"

    def test_source_is_user_facing_safe(self, monkeypatch):
        """source 进入文件名，必须是去供应商化的前缀且可做文件名。"""
        import json

        captured = {}

        def _persist(image_url, *, source, account_id=None, **_kw):
            captured["source"] = source
            return {"url": "https://cos/x.png", "id": "uf-1", "name": "x.png", "extension": "png"}

        self._install(monkeypatch, persist=_persist)
        tool = img.image_generate(account_id="acc-1")
        payload = json.loads(tool.invoke({"prompt": "海", "scene": "text_to_image"}))

        assert "volcano" not in captured["source"].lower()
        assert "seedream" not in captured["source"].lower()
        # 产物命名应体现能力场景
        assert "text_to_image" in captured["source"]
        assert payload["ok"] is True

    def test_persistence_failure_raises(self, monkeypatch):
        """落库失败必须抛错：静默返回供应商临时直链会在几分钟后失效。"""
        self._install(
            monkeypatch,
            persist=lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("cos down")),
        )
        tool = img.image_generate(account_id="acc-1")
        with pytest.raises(Exception) as exc:
            tool.invoke({"prompt": "上海初夏旅行穿搭"})
        assert "cos down" in str(exc.value)


class TestCandidateFallback:
    """多候选降级与场景过滤（从已下线的 `qwen_image_text_to_image` 迁入）。

    降级语义是「生成成功率」的关键保障，与具体模型无关，必须继续守：
    主候选挂掉要自动试下一个，全部挂掉要给出可读错误而不是静默返回空。
    """

    def _install_router(self, monkeypatch, candidates):
        monkeypatch.setattr(
            img.scene_router, "resolve_candidates", lambda *a, **kw: list(candidates)
        )

    def test_falls_back_to_next_candidate(self, monkeypatch):
        """主候选失败 → 自动试下一个（不能一次失败就整体失败）。"""
        import json

        self._install_router(monkeypatch, [
            {"provider": "VolcanoArk", "model": "model-a",
             "base_url": "https://ark.cn-beijing.volces.com/api/v3", "api_key": "k1"},
            {"provider": "SiliconFlow", "model": "model-b",
             "base_url": "https://api.siliconflow.cn/v1", "api_key": "k2"},
        ])
        tried: list[str] = []

        class _Ok:
            status_code = 200

            @staticmethod
            def raise_for_status():
                return None

            @staticmethod
            def json():
                return {"data": [{"url": "https://v/ok.png"}], "images": [{"url": "https://v/ok.png"}]}

        def _post(url, **kwargs):
            model = kwargs.get("json", {}).get("model", "")
            tried.append(model)
            if model == "model-a":
                raise RuntimeError("primary failed")
            return _Ok()

        monkeypatch.setattr(img.requests, "post", _post)
        monkeypatch.setattr(
            img, "persist_remote_image",
            lambda url, **kw: {"url": "https://cos/ok.png", "id": "uf-1",
                               "name": "ok.png", "extension": "png"},
        )

        tool = img.image_generate(account_id="acc-1")
        payload = json.loads(tool.invoke({"prompt": "一只橘猫"}))

        assert tried == ["model-a", "model-b"], "必须降级到第二个候选"
        assert payload["ok"] is True

    def test_raises_when_all_candidates_fail(self, monkeypatch):
        """全部候选失败：给可读错误（含最后一次原因），不静默返回空。"""
        self._install_router(monkeypatch, [
            {"provider": "VolcanoArk", "model": "model-a",
             "base_url": "https://ark.cn-beijing.volces.com/api/v3", "api_key": "k1"},
        ])
        monkeypatch.setattr(
            img.requests, "post",
            lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("upstream down")),
        )
        tool = img.image_generate(account_id="acc-1")
        with pytest.raises(FailException) as exc:
            tool.invoke({"prompt": "x"})
        assert "所有候选均失败" in str(exc.value)
        assert "upstream down" in str(exc.value)

    def test_scene_filter_passed_to_router(self, monkeypatch):
        """必须向场景路由传具体 scene（不靠模型名猜能力）。

        2026-12-02 变更：原实现用 `include_keywords=("Image",)` +
        `exclude_keywords=("Edit",)` 猜能力，会把同时支持生图和编辑的模型
        （如 Seedream-5.5）误杀。
        """
        captured = {}

        def _resolve(model_type, scene, **kw):
            captured["model_type"] = model_type
            captured["scene"] = scene
            return []

        monkeypatch.setattr(img.scene_router, "resolve_candidates", _resolve)
        tool = img.image_generate(account_id="acc-1")
        with pytest.raises(FailException):
            tool.invoke({"prompt": "x", "scene": "image_edit", "image_urls": ["https://a/1.png"]})

        assert captured["model_type"] == "image_generation"
        assert captured["scene"] == "image_edit"


class TestBilling:
    """图片生成计费链路（2026-12-03 修复）。

    核查背景：用户反馈「豆包 5.5 生成两张图（一失败一成功）只扣 6 算力，
    疑似只算了 LLM」。实测确认 `image_generate` 从未调用 `charge_resource`，
    模型池里配好的按次分档价（Seedream-5.5：0.13/0.23/0.52 元/张）完全没生效，
    那 6 算力是同轮 LLM 的 token 费用。

    这里守三件事：
    1. 成功出图必须按「张数 × 单张像素档位」扣费（不是按调用次数）；
    2. 全部候选失败时不得扣费（用户没拿到东西）；
    3. 计费异常不得影响已生成的图交付。
    """

    _CREDS = {
        "provider": "VolcanoArk",
        "model": "doubao-seedream-5-5-261028",
        "base_url": "https://ark.cn-beijing.volces.com/api/v3",
        "api_key": "k",
        "id": "resource-42",
    }

    def _install(self, monkeypatch, *, urls, megapixels=4.19):
        monkeypatch.setattr(
            img.scene_router, "resolve_candidates", lambda *a, **kw: [dict(self._CREDS)]
        )
        monkeypatch.setattr(img.dialects, "provider_of", lambda *a, **kw: "ark")
        monkeypatch.setattr(img.dialects, "build_image_request", lambda **kw: {"prompt": "x"})
        monkeypatch.setattr(
            img.dialects, "parse_image_response", lambda *a, **kw: list(urls)
        )

        class _Resp:
            status_code = 200

            @staticmethod
            def json():
                return {"data": [{"url": u} for u in urls]}

        monkeypatch.setattr(img.requests, "post", lambda *a, **kw: _Resp())
        monkeypatch.setattr(
            img,
            "persist_remote_image",
            lambda url, **kw: {
                "url": f"https://cos/{url.rsplit('/', 1)[-1]}",
                "id": "uf-1",
                "name": "x.png",
                "extension": "png",
            },
        )
        monkeypatch.setattr(
            img, "_measure_image_megapixels", lambda asset: megapixels
        )

    def _capture_charge(self, monkeypatch):
        calls = []

        def _charge(account_id, **kwargs):
            calls.append({"account_id": account_id, **kwargs})
            return {"skipped": False}

        import internal.service.resource_billing_service as billing

        monkeypatch.setattr(billing, "charge_resource", _charge)
        return calls

    def test_charges_per_image_with_megapixel_tier(self, monkeypatch):
        self._install(monkeypatch, urls=["https://tmp/a.png", "https://tmp/b.png"])
        calls = self._capture_charge(monkeypatch)

        tool = img.image_generate(account_id="acc-1", message_id="msg-9")
        tool.invoke({"prompt": "两只猫"})

        assert len(calls) == 1
        call = calls[0]
        assert call["account_id"] == "acc-1"
        assert call["resource_id"] == "resource-42"
        # 按张数计费
        assert call["quantity"] == 2
        assert call["unit"] == "image"
        # 档位判据是单张百万像素，不是张数
        assert call["meter_value"] == 4.19
        assert call["feature_key"] == "image_generation"
        assert call["resource_kind"] == "image_generation"
        # 同一消息内重试只扣一次
        assert call["task_id"] == "msg-9"

    def test_no_charge_when_all_candidates_fail(self, monkeypatch):
        import pytest as _pytest

        monkeypatch.setattr(
            img.scene_router, "resolve_candidates", lambda *a, **kw: [dict(self._CREDS)]
        )
        monkeypatch.setattr(img.dialects, "provider_of", lambda *a, **kw: "ark")
        monkeypatch.setattr(img.dialects, "build_image_request", lambda **kw: {})
        monkeypatch.setattr(
            img.requests,
            "post",
            lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("upstream down")),
        )
        calls = self._capture_charge(monkeypatch)

        tool = img.image_generate(account_id="acc-1")
        with _pytest.raises(Exception):
            tool.invoke({"prompt": "猫"})

        assert calls == []

    def test_billing_failure_does_not_break_delivery(self, monkeypatch):
        """图已经生成并落库：扣费异常只记日志，不能让用户拿不到图。"""
        import json

        self._install(monkeypatch, urls=["https://tmp/a.png"])
        import internal.service.resource_billing_service as billing

        monkeypatch.setattr(
            billing,
            "charge_resource",
            lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("billing down")),
        )

        tool = img.image_generate(account_id="acc-1")
        payload = json.loads(tool.invoke({"prompt": "猫"}))

        assert payload["ok"] is True
        assert payload["artifacts"][0]["url"].endswith("a.png")

    def test_missing_resource_id_skips_charging(self, monkeypatch):
        """模型池记录没有 id（历史凭证）时跳过计费，而不是拿空 id 去扣。"""
        creds_without_id = {k: v for k, v in self._CREDS.items() if k != "id"}
        monkeypatch.setattr(
            img.scene_router, "resolve_candidates", lambda *a, **kw: [dict(creds_without_id)]
        )
        monkeypatch.setattr(img.dialects, "provider_of", lambda *a, **kw: "ark")
        monkeypatch.setattr(img.dialects, "build_image_request", lambda **kw: {})
        monkeypatch.setattr(
            img.dialects, "parse_image_response", lambda *a, **kw: ["https://tmp/a.png"]
        )

        class _Resp:
            status_code = 200

            @staticmethod
            def json():
                return {"data": [{"url": "https://tmp/a.png"}]}

        monkeypatch.setattr(img.requests, "post", lambda *a, **kw: _Resp())
        monkeypatch.setattr(
            img,
            "persist_remote_image",
            lambda url, **kw: {"url": "https://cos/a.png", "id": "", "name": "a.png"},
        )
        monkeypatch.setattr(img, "_measure_image_megapixels", lambda asset: 1.0)
        calls = self._capture_charge(monkeypatch)

        tool = img.image_generate(account_id="acc-1")
        tool.invoke({"prompt": "猫"})

        assert calls == []


def test_measure_image_megapixels_reads_real_size(monkeypatch):
    """档位判据必须用真实图片尺寸（供应商可能改尺寸），读不到按 0（最低档）。"""
    from io import BytesIO

    from PIL import Image

    buffer = BytesIO()
    Image.new("RGB", (2048, 2048), "white").save(buffer, format="PNG")

    class _Resp:
        content = buffer.getvalue()

        @staticmethod
        def raise_for_status():
            return None

    monkeypatch.setattr(img, "requests", type("R", (), {"get": staticmethod(lambda *a, **kw: _Resp())}))

    value = img._measure_image_megapixels({"url": "https://cos/x.png"})

    assert value == 4.194  # 2048*2048 / 1e6


def test_measure_image_megapixels_returns_zero_when_unreadable(monkeypatch):
    monkeypatch.setattr(
        img, "requests", type("R", (), {"get": staticmethod(lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("x")))})
    )
    assert img._measure_image_megapixels({"url": "https://cos/x.png"}) == 0.0
