"""图片工具必须按 provider 方言与能力场景适配（2026-12-02）。

## 问题一：靠名字猜能力

工具按 `include_keywords=("Image",)` + `exclude_keywords=("Edit",)` 选模型。
模型命名各供应商不一致（`gpt-image-2/edit`、`Qwen-Image-Edit-2509`、
`doubao-seedream-5-5`），且**一个模型可能同时支持生图和编辑**（Seedream-5.5），
名字排除会误杀。

改为按 `capabilities` 的 `scene:text_to_image` 结构化标识过滤。

## 问题二：请求/响应只有一种方言

同一 `/images/generations` 端点，各家参数不同：

| 参数 | SiliconFlow | 火山方舟（Ark） |
|---|---|---|
| 尺寸 | `image_size` | `size` |
| 采样步数 | `num_inference_steps` | 不支持 |
| CFG | `cfg` | 不支持 |
| 返回 | `images[].url` | `data[].url` + `response_format` |

原实现只发/只读 SiliconFlow 方言 → 接 Ark 模型缺 `size` 报错，
响应只认 `images` 被判成「未返回图像数据」。
"""
from pathlib import Path

_MOD_PATH = (
    Path(__file__).resolve().parents[4]
    / "internal/core/tools/builtin_tools/providers/qwen/qwen_image_text_to_image.py"
)
SRC = _MOD_PATH.read_text(encoding="utf-8")


class TestSceneBasedModelSelection:
    def test_uses_scene_filter(self):
        assert "scenes=(" in SRC and "text_to_image" in SRC, (
            "必须按 scene 过滤选模型，而不是靠名字猜能力"
        )

    def test_no_name_keyword_guessing(self):
        """不得再用 include/exclude_keywords 猜能力。

        注意：docstring 里为了说明历史问题会引用旧写法，因此先剥掉注释/docstring
        再断言（否则会误报）。
        """
        import ast
        import io
        import tokenize

        # 用 tokenize 去掉注释与字符串，只留真实代码
        code_only = []
        for tok in tokenize.generate_tokens(io.StringIO(SRC).readline):
            if tok.type in (tokenize.COMMENT, tokenize.STRING):
                continue
            code_only.append(tok.string)
        code = " ".join(code_only)
        assert "exclude_keywords" not in code, (
            "不得再用 include/exclude_keywords 猜能力（docstring 说明不算）"
        )


class TestArkDialect:
    def test_request_body_uses_size(self):
        assert '"size": image_size' in SRC, "Ark 请求体必须用 size"

    def test_request_declares_response_format(self):
        assert '"response_format": "url"' in SRC, "Ark 需显式声明返回格式"

    def test_ark_omits_unsupported_params(self):
        """Ark 不支持 num_inference_steps / cfg / negative_prompt（注释不算）。

        用 tokenize 剥掉注释与字符串——实现里有一行「Ark 不支持 negative_prompt」
        的说明注释，直接做子串判断会误报。
        """
        import io
        import tokenize

        start = SRC.index("if is_ark:")
        end = SRC.index("\n    else:", start)
        branch_src = SRC[start:end]
        parts = [
            tok.string
            for tok in tokenize.generate_tokens(io.StringIO(branch_src).readline)
            if tok.type not in (tokenize.COMMENT, tokenize.STRING)
        ]
        code = " " + " ".join(parts) + " "
        assert "num_inference_steps" not in code, "Ark 不得带采样步数"
        assert "negative_prompt" not in code, "Ark 不得带 negative_prompt"
        assert " cfg " not in code, "Ark 不得带 cfg"

    def test_siliconflow_keeps_original_dialect(self):
        assert '"image_size": image_size' in SRC
        assert '"num_inference_steps": num_inference_steps' in SRC
        assert '"cfg": cfg' in SRC

    def test_detects_ark_by_hostname(self):
        assert 'is_ark = "volces.com" in base_url.lower()' in SRC

    def test_parses_ark_data_array(self):
        assert 'data.get("data")' in SRC, "必须能解析 Ark 的 data[] 数组"
        assert "Ark data[].url 为空" in SRC, "空结果要有明确错误"

    def test_still_parses_siliconflow_images(self):
        assert '"images" not in data' in SRC

    def test_ark_returns_real_model_name(self):
        """Ark 分支必须回传真实模型名（否则用户看到的模型与实际不符）。"""
        ark_part = SRC[SRC.index("if is_ark:", SRC.index("response.json()")):]
        assert "model=model_name," in ark_part
