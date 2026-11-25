from internal.lib import http_compat as requests
from langchain_core.tools import StructuredTool
from pydantic import BaseModel, Field
from internal.exception import FailException
from internal.lib.helper import add_attribute
from internal.service.language_model_service import LanguageModelService
from ..image_result import build_image_result
from ..generated_asset_persistence import persist_remote_image


class QwenImageEdit2509ArgsSchema(BaseModel):
    """千问图像编辑2509参数描述"""
    prompt: str = Field(description="图像编辑的文本描述，描述想要的编辑效果")
    image: str = Field(description="第一张输入图片，可以是URL或base64格式(data:image/png;base64,XXX)")
    image2: str = Field(default="", description="第二张输入图片（可选），可以是URL或base64格式")
    image3: str = Field(default="", description="第三张输入图片（可选），可以是URL或base64格式")


def _edit_image(prompt: str, image: str, image2: str = "", image3: str = "", **kwargs) -> str:
    """使用千问Qwen-Image-Edit-2509编辑图像"""
    creds = LanguageModelService.get_provider_credentials(provider="SiliconFlow")
    api_key = (creds.get("api_key") or "").strip()
    base_url = (creds.get("base_url") or "").rstrip("/")
    if not api_key or not base_url:
        raise FailException("数据库未配置 SiliconFlow 凭证，请在 admin 后台配置 provider=SiliconFlow 的模型及对应 key")

    url = f"{base_url}/images/generations"

    # 获取参数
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

    body = {
        "model": "Qwen/Qwen-Image-Edit-2509",
        "prompt": prompt,
        "image": image,
        "num_inference_steps": num_inference_steps,
        "cfg": cfg
    }

    # 添加可选图片
    if image2:
        body["image2"] = image2
    if image3:
        body["image3"] = image3

    # 添加其他可选参数
    if negative_prompt:
        body["negative_prompt"] = negative_prompt
    if seed is not None:
        body["seed"] = seed

    # 统计输入图片数量
    image_count = 1 + (1 if image2 else 0) + (1 if image3 else 0)

    try:
        response = requests.post(url, headers=headers, json=body, timeout=60)
        response.raise_for_status()

        data = response.json()
        if "images" not in data or len(data["images"]) == 0:
            raise FailException("图像编辑失败：未返回图像数据")

        # 逐张持久化到平台存储（原图可能过期），再走统一产物信封回传
        assets: list[dict] = []
        for img in data["images"]:
            assets.append(
                persist_remote_image(
                    img.get("url", ""),
                    source="qwen-image-edit-2509",
                    account_id=kwargs.get("account_id"),
                )
            )

        timings = data.get("timings") or {}
        return build_image_result(
            assets,
            model="Qwen/Qwen-Image-Edit-2509",
            message=f"已按要求完成图像编辑（输入 {image_count} 张图），结果图可直接查看或下载。",
            extra={
                "inference_seconds": timings.get("inference"),
                "seed": data.get("seed"),
                "input_image_count": image_count,
            },
        )
    except requests.exceptions.Timeout as e:
        raise FailException("图像编辑超时：请求时间过长，请稍后重试") from e
    except requests.exceptions.HTTPError as e:
        error_msg = f"HTTP错误 {e.response.status_code}"
        try:
            error_data = e.response.json()
            error_detail = error_data.get("error", {}).get("message", str(e))
            error_msg += f": {error_detail}"
        except Exception:
            error_msg += f": {str(e)}"
        raise FailException(f"图像编辑失败：{error_msg}") from e
    except FailException:
        raise
    except Exception as e:
        raise FailException(f"编辑图像时出错：{str(e)}") from e


@add_attribute("args_schema", QwenImageEdit2509ArgsSchema)
def qwen_image_edit_2509(**kwargs) -> StructuredTool:
    """千问Qwen-Image-Edit-2509图像编辑工具"""
    return StructuredTool.from_function(
        name="qwen_image_edit_2509",
        description=(
            "使用阿里千问Qwen-Image-Edit-2509模型编辑图像。"
            "支持最多3张图片输入，可进行图像编辑、融合、风格转换等操作。"
            "输入需要包含编辑描述和至少一张图片URL或base64数据。"
        ),
        func=lambda prompt, image, image2="", image3="": _edit_image(**{
            **kwargs,
            "prompt": prompt,
            "image": image,
            "image2": image2,
            "image3": image3,
        }),
        args_schema=QwenImageEdit2509ArgsSchema,
    )
