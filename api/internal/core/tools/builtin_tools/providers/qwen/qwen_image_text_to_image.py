import logging

from internal.lib import http_compat as requests
from langchain_core.tools import Tool
from pydantic import BaseModel, Field
from internal.exception import FailException

logger = logging.getLogger(__name__)
from internal.lib.helper import add_attribute
from internal.service.language_model_service import LanguageModelService
from ..image_result import build_image_result
from ..generated_asset_persistence import persist_remote_image


class QwenImageTextToImageArgsSchema(BaseModel):
    """千问文生图参数描述"""
    prompt: str = Field(description="图像生成的文本描述，详细描述想要生成的图像内容")


def _resolve_image_credential_candidates() -> list[dict]:
    """图片生成凭证候选：模型池 image_generation 中**声明支持文生图**的模型。

    ## 为什么改（2026-12-02）

    原实现靠名字猜能力：
    ```python
    include_keywords=("Image",), exclude_keywords=("Edit",)
    ```
    模型命名各供应商不一致（`gpt-image-2/edit`、`Qwen-Image-Edit-2509`、
    `doubao-seedream-5-5`），且**一个模型可能同时支持生图和编辑**
    （如 Seedream-5.5），用名字排除会把能用的模型误杀。

    现改为按 `capabilities` 里的结构化场景标识过滤：
    `scene:text_to_image`。**未声明 scene 的模型不参与**（fail-closed），
    宁可少一个候选，也不把编辑模型当生图模型用错。
    """
    try:
        candidates = LanguageModelService.list_provider_credentials(
            "image_generation", scenes=("text_to_image",)
        )
        if candidates:
            return candidates
    except Exception:  # noqa: BLE001 - 模型池不可用时走 provider 直连兜底
        pass
    fallback = LanguageModelService.get_provider_credentials(provider="SiliconFlow")
    if (fallback.get("api_key") or "").strip() and (fallback.get("base_url") or "").strip():
        fallback.setdefault("model", "Qwen/Qwen-Image")
        return [fallback]
    return []


def _generate_image(prompt: str, **kwargs) -> str:
    """使用模型池选中的图像生成模型（默认千问 Qwen-Image）生成图像。"""
    candidates = _resolve_image_credential_candidates()
    if not candidates:
        raise FailException(
            "数据库未配置图片生成凭证（模型池 image_generation 或 SiliconFlow provider）"
        )
    last_error: Exception | None = None
    for creds in candidates:
        try:
            return _generate_with_credentials(creds, prompt, **kwargs)
        except Exception as error:  # noqa: BLE001 - 逐个候选降级
            last_error = error
            logger.warning(
                "图片生成候选失败 provider=%s model=%s: %s",
                creds.get("provider"), creds.get("model"), error,
            )
    raise FailException(f"图像生成失败（所有候选均失败）：{last_error}")


def _generate_with_credentials(creds: dict, prompt: str, **kwargs) -> str:
    model_name = (creds.get("model") or "").strip() or "Qwen/Qwen-Image"
    api_key = (creds.get("api_key") or "").strip()
    base_url = (creds.get("base_url") or "").rstrip("/")
    if not api_key or not base_url:
        raise FailException("图片生成凭证不完整（缺少 api_key/base_url）")

    url = f"{base_url}/images/generations"

    # 获取参数
    image_size = kwargs.get("image_size", "1328x1328")
    num_inference_steps = kwargs.get("num_inference_steps", 50)
    cfg = kwargs.get("cfg", 4.0)
    seed = kwargs.get("seed")
    negative_prompt = kwargs.get("negative_prompt", "")

    # 验证参数范围
    if num_inference_steps < 1 or num_inference_steps > 100:
        num_inference_steps = 50
    if cfg < 0.1 or cfg > 20:
        cfg = 4.0

    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json"
    }

    # ── 请求体按 provider 方言适配（2026-12-02）─────────────────────────
    #
    # 同一个 `/images/generations` 端点，各家参数名不同：
    #
    # | 参数 | SiliconFlow | 火山方舟（Ark） |
    # |---|---|---|
    # | 尺寸 | `image_size` | `size` |
    # | 采样步数 | `num_inference_steps` | 不支持（忽略） |
    # | CFG | `cfg` | 不支持（忽略） |
    # | 返回格式 | 固定 url | `response_format: url|b64_json` |
    #
    # 原实现只发 SiliconFlow 方言，接方舟模型会因缺 `size` 而失败/出默认尺寸。
    # 这里按 base_url 判定方言：火山方舟域名含 `volces.com`（Ark）。
    is_ark = "volces.com" in base_url.lower()
    if is_ark:
        body = {
            "model": model_name,
            "prompt": prompt,
            # Ark 的 size 支持 "1024x1024" 形式与 "2K"/"4K" 档位
            "size": image_size,
            "response_format": "url",
        }
        if seed is not None:
            body["seed"] = seed
        # Ark 不支持 negative_prompt（官方无此字段），静默忽略以免 400
    else:
        body = {
            "model": model_name,
            "prompt": prompt,
            "image_size": image_size,
            "num_inference_steps": num_inference_steps,
            "cfg": cfg,
        }
        if negative_prompt:
            body["negative_prompt"] = negative_prompt
        if seed is not None:
            body["seed"] = seed

    try:
        response = requests.post(url, headers=headers, json=body, timeout=60)
        response.raise_for_status()

        data = response.json()

        # ── 响应解析按方言适配（2026-12-02）──────────────────────────────
        # SiliconFlow: {"images": [{"url": "..."}], "timings": {...}, "seed": N}
        # 火山方舟:    {"data": [{"url": "..."}], "usage": {...}}
        # 原实现只认 `images`，接方舟成功率会被判成「未返回图像数据」。
        if is_ark:
            items = data.get("data") or []
            urls = [str(x.get("url") or "") for x in items if isinstance(x, dict)]
            urls = [u for u in urls if u]
            if not urls:
                raise FailException("图像生成失败：未返回图像数据（Ark data[].url 为空）")
            assets = [
                persist_remote_image(
                    u, source="ark-image", account_id=kwargs.get("account_id")
                )
                for u in urls
            ]
            return build_image_result(
                assets,
                model=model_name,
                message="已按描述生成图片，可直接查看或下载。",
                extra={"usage": data.get("usage") or {}},
            )

        if "images" not in data or len(data["images"]) == 0:
            raise FailException("图像生成失败：未返回图像数据")

        assets: list[dict] = []
        for img in data["images"]:
            assets.append(
                persist_remote_image(
                    img.get("url", ""),
                    source="qwen-image",
                    account_id=kwargs.get("account_id"),
                )
            )

        timings = data.get("timings") or {}
        return build_image_result(
            assets,
            model=model_name,
            message="已按描述生成图片，可直接查看或下载。",
            extra={"inference_seconds": timings.get("inference"), "seed": data.get("seed")},
        )
    except requests.exceptions.Timeout as e:
        raise FailException("图像生成超时：请求时间过长，请稍后重试") from e
    except requests.exceptions.HTTPError as e:
        error_msg = f"HTTP错误 {e.response.status_code}"
        try:
            error_data = e.response.json()
            error_detail = error_data.get("error", {}).get("message", str(e))
            error_msg += f": {error_detail}"
        except Exception:
            error_msg += f": {str(e)}"
        raise FailException(f"图像生成失败：{error_msg}") from e
    except FailException:
        raise
    except Exception as e:
        raise FailException(f"生成图像时出错：{str(e)}") from e


@add_attribute("args_schema", QwenImageTextToImageArgsSchema)
def qwen_image_text_to_image(**kwargs) -> Tool:
    """千问Qwen-Image文生图工具"""
    return Tool(
        name="qwen_image_text_to_image",
        description=(
            "使用阿里千问Qwen-Image模型生成高质量图像。"
            "支持多种图片尺寸（1:1、16:9、9:16、4:3、3:4、3:2、2:3）。"
            "使用CFG参数控制生成精度和创造性。"
            "输入应该是详细的图像描述。"
        ),
        func=lambda prompt: _generate_image(prompt, **kwargs),
        args_schema=QwenImageTextToImageArgsSchema
    )
