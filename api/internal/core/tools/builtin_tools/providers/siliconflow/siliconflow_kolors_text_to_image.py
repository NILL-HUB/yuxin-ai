from internal.lib import http_compat as requests
from langchain_core.tools import Tool
from pydantic import BaseModel, Field
from internal.lib.helper import add_attribute
from internal.service.language_model_service import LanguageModelService
from ..image_result import persist_and_build_result


class SiliconFlowKolorsTextToImageArgsSchema(BaseModel):
    """SiliconFlow Kolors文生图参数描述"""
    prompt: str = Field(description="图像生成的文本描述，支持中英文，详细描述想要生成的图像内容")


def _generate_image(prompt: str, **kwargs) -> str:
    """使用SiliconFlow Kolors生成图像"""
    creds = LanguageModelService.get_provider_credentials(provider="SiliconFlow")
    api_key = (creds.get("api_key") or "").strip()
    base_url = (creds.get("base_url") or "").rstrip("/")
    if not api_key or not base_url:
        return "错误：数据库未配置 SiliconFlow 凭证，请在 admin 后台配置 provider=SiliconFlow 的模型及对应 key"

    url = f"{base_url}/images/generations"

    # 获取参数，使用默认值
    image_size = kwargs.get("image_size", "1024x1024")
    batch_size = kwargs.get("batch_size", 1)
    num_inference_steps = kwargs.get("num_inference_steps", 20)
    guidance_scale = kwargs.get("guidance_scale", 7.5)
    seed = kwargs.get("seed")
    negative_prompt = kwargs.get("negative_prompt", "")

    # 验证参数范围
    if batch_size < 1 or batch_size > 4:
        batch_size = 1
    if num_inference_steps < 1 or num_inference_steps > 100:
        num_inference_steps = 20
    if guidance_scale < 0 or guidance_scale > 20:
        guidance_scale = 7.5

    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json"
    }

    body = {
        "model": "Kwai-Kolors/Kolors",
        "prompt": prompt,
        "image_size": image_size,
        "batch_size": batch_size,
        "num_inference_steps": num_inference_steps,
        "guidance_scale": guidance_scale
    }

    # 添加可选参数
    if negative_prompt:
        body["negative_prompt"] = negative_prompt
    if seed is not None:
        body["seed"] = seed

    try:
        response = requests.post(url, headers=headers, json=body, timeout=60)
        response.raise_for_status()

        data = response.json()

        if "images" in data and len(data["images"]) > 0:
            image_urls = [
                str(img.get("url") or "")
                for img in data["images"]
                if str(img.get("url") or "").strip()
            ]
            if not image_urls:
                return "图像生成失败：未返回可用图像地址"

            # 统一图片产物信封：先下载并持久化到平台存储，再返回 artifacts。
            # 历史缺陷：直接回传供应商临时 URL（1 小时失效、含临时路径），
            # 前端拿不到 artifact 约定、多张图只显示一张，模型还会把签名 URL 原文发给用户。
            timings = data.get("timings") or {}
            return persist_and_build_result(
                image_urls,
                source="kolors",
                model="Kwai-Kolors/Kolors",
                message="已按描述生成图片，可直接查看或下载。",
                account_id=kwargs.get("account_id"),
                extra={
                    "inference_seconds": timings.get("inference"),
                    "seed": data.get("seed"),
                },
            )
        else:
            return "图像生成失败：未返回图像数据"

    except requests.exceptions.Timeout:
        return "图像生成超时：请求时间过长，请稍后重试"
    except requests.exceptions.HTTPError as e:
        error_msg = f"HTTP错误 {e.response.status_code}"
        try:
            error_data = e.response.json()
            error_detail = error_data.get("error", {}).get("message", str(e))
            error_msg += f": {error_detail}"
        except:
            error_msg += f": {str(e)}"
        return f"图像生成失败：{error_msg}"
    except Exception as e:
        return f"生成图像时出错：{str(e)}"


@add_attribute("args_schema", SiliconFlowKolorsTextToImageArgsSchema)
def siliconflow_kolors_text_to_image(**kwargs) -> Tool:
    """SiliconFlow Kolors文生图工具"""
    return Tool(
        name="siliconflow_kolors_text_to_image",
        description=(
            "使用快手Kolors大模型生成高质量图像。"
            "该模型特别擅长理解中文提示词和生成中文字符。"
            "支持多种图片尺寸，可配置推理步数和引导系数。"
            "输入应该是详细的图像描述，支持中英文。"
        ),
        func=lambda prompt: _generate_image(prompt, **kwargs),
        args_schema=SiliconFlowKolorsTextToImageArgsSchema
    )
