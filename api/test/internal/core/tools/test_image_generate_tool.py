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
