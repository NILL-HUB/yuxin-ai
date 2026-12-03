"""通用图片生成工具（按能力场景从模型池选模型）。

## 为什么取代 25 个专用工具（2026-12-02 架构重构）

改造前每个模型一个工具（`atlascloud_gpt_image_2_text_to_image`、
`qwen_image_edit_2509`、`siliconflow_kolors_text_to_image`…）：

- 加模型要新写四件套（py + yaml + positions + providers 登记）；
- Agent 面对 18 个同质工具按 `task_keywords` 自然语言匹配，**选错概率高**；
- 能力边界（能否编辑 / 出 PSD / 透明背景）无法程序判定，只能靠名字猜。

现在收敛为**一个工具 + `scene` 参数**：

| scene | 用户意图 | 典型模型 |
|---|---|---|
| `text_to_image` | 文生图（默认） | Seedream-5.5 / Qwen-Image / MiniMax |
| `image_edit` | 改图 / 局部编辑 / 换风格 | Seedream-5.5 / Qwen-Image-Edit |
| `image_to_image` | 参考图生成 | Seedream-5.5 |
| `layer_split` | 拆图层（PSD 源文件） | Seedream-5.5 |
| `transparent` | 透明/半透明背景 | Seedream-5.5 |
| `text_render` | 图内文字渲染（海报字） | Seedream-5.5 |

模型选择走 `generation/scene_router.py`（复用模型池的 `scene:*` 标签），
请求/响应适配走 `generation/dialects.py`（按 provider 方言）。

## 计费

按实际用量落档：`quantity`（张数）+ `meter_value`（单张百万像素）。
例如出 3 张 4.19M 像素的图 → 落 `P≤4.63M` 档，0.23 × 3（详见
`pricing_engine._resolve_quantity_tiers`）。
"""

from __future__ import annotations

import json
import logging
from typing import Any

from langchain_core.tools import StructuredTool
from pydantic import BaseModel, Field

from internal.exception import FailException
from internal.lib import http_compat as requests
from internal.lib.helper import add_attribute
from internal.service.language_model_service import LanguageModelService

from ..generated_asset_persistence import persist_remote_image
from ..generation import dialects, scene_router
from ..image_result import build_image_result

logger = logging.getLogger(__name__)


class ImageGenerateArgsSchema(BaseModel):
    """通用图片生成/编辑参数。

    字段覆盖跨模型通用能力；各 provider 的专有参数通过 ``extra_params`` 透传
    （按 provider 能力白名单裁剪，不支持的静默丢弃）。
    """

    scene: str = Field(
        default="text_to_image",
        description=(
            "生成场景（决定用哪个模型）：\n"
            "- text_to_image：文生图（默认，只给描述）\n"
            "- image_edit：改图/局部编辑/换风格（需给 image_urls）\n"
            "- image_to_image：参考图生成（需给 image_urls）\n"
            "- layer_split：拆图层、要 PSD 源文件（需给 image_urls）\n"
            "- transparent：透明/半透明背景（需给 image_urls 或描述）\n"
            "- text_render：图内要清晰中文文字（海报字/标语）"
        ),
    )
    prompt: str = Field(description="画面描述（越具体越好；含文字时把文字内容写进描述）")
    image_urls: list[str] = Field(
        default_factory=list,
        description="参考图 URL（编辑/图生图/拆图层场景必填；文生图留空）",
    )
    size: str = Field(
        default="",
        description="输出尺寸，如 1024x1024 / 2048x2048；留空用模型默认",
    )
    extra_params: str = Field(
        default="",
        description=(
            "模型专有参数（可选，JSON 字符串，如 {\"quality\":\"high\",\"seed\":42}）。"
            "常用键：quality=low|medium|high、seed=整数、watermark=布尔、"
            "num_inference_steps=整数、cfg=浮点、negative_prompt=字符串。"
            "不适用于当前模型的会自动忽略。留空即可。"
        ),
    )


def _resolve_watermark_flag(account_id: Any) -> bool:
    """读账号设置里的「AI 水印」开关（默认 False）。

    为什么必须有默认值而不是"不传"：方舟的 `watermark` 缺省为 **True**，
    不传就等于给商业素材烧上「AI生成」角标（2026-12-03 用户实测反馈）。
    所以这里恒返回布尔值，由 `build_image_request` 显式写进请求体。

    取值失败（无账号 / 表未就绪 / 异常）一律返回 False：**宁可无水印**，
    由用户在设置里主动打开——水印是"可选合规声明"，不是强制的默认行为。
    """
    if not account_id:
        return False
    try:
        from uuid import UUID

        from internal.extension.database_extension import db
        from internal.model.account_setting import AccountSetting

        row = (
            db.session.query(AccountSetting)
            .filter(AccountSetting.account_id == UUID(str(account_id)))
            .first()
        )
        return bool(getattr(row, "ai_watermark", False)) if row is not None else False
    except Exception:  # noqa: BLE001 - 设置读不到不该阻断生成
        logger.debug("image_generate: 读取 ai_watermark 设置失败，按无水印处理", exc_info=True)
        return False


def _resolve_model_and_call(
    *,
    scene: str,
    prompt: str,
    image_urls: list[str],
    size: str,
    extra_params: dict[str, Any],
    account_id: Any = None,
) -> str:
    """按场景选模型 → 发请求 → 解析结果（逐候选降级）。"""
    candidates = scene_router.resolve_candidates("image_generation", scene)
    if not candidates:
        raise FailException(f"没有可用的图片模型支持场景「{scene}」")

    # **AI 水印：账号设置为唯一权威**（2026-12-03 用户反馈）。
    # 方舟默认会烧「AI生成」角标，商业海报素材直接不可用。设置项默认关闭，
    # 用户主动打开才加——所以这里在**未显式指定**时总是写入 False，
    # 而不是「什么都不传」（不传 = 用供应商默认 = 带水印）。
    # 调用方显式传了 watermark 就尊重调用方（便于单独调试/合规场景）。
    params = dict(extra_params)
    if "watermark" not in params:
        params["watermark"] = _resolve_watermark_flag(account_id)

    last_error: Exception | None = None
    for creds in candidates:
        provider = dialects.provider_of(
            creds.get("base_url", ""), creds.get("provider", "")
        )
        model_name = str(creds.get("model") or "").strip()
        api_key = str(creds.get("api_key") or "").strip()
        base_url = str(creds.get("base_url") or "").rstrip("/")
        if not (model_name and api_key and base_url):
            continue

        try:
            body = dialects.build_image_request(
                provider=provider,
                model=model_name,
                prompt=prompt,
                size=size,
                image_urls=image_urls,
                **params,
            )
            response = requests.post(
                f"{base_url}/images/generations",
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                },
                json=body,
                timeout=180,
            )
            # **4xx 必须留下响应体**：`raise_for_status()` 只保留一行 "HTTP 400"，
            # 而各家供应商把真正原因放在 error.message 里（实测方舟会给出
            # "image area must be at least 921600 pixels" /
            #  "parameter xxx is not supported by the current model"）。
            # 历史上正因为丢了响应体，线上只能看到"参数不被支持"而无法定位
            # 到底是哪个参数（2026-12-03 真实案例）。
            #
            # 用 `getattr` 取状态码：测试替身可以只实现 json()/raise_for_status，
            # 不必为了这一处断言补齐整个 Response 协议。
            status_code = int(getattr(response, "status_code", 200) or 200)
            if status_code >= 400:
                raise FailException(
                    f"HTTP {status_code}：{dialects.extract_error_message(response)}"
                )
            payload = response.json()

            urls = dialects.parse_image_response(provider, payload)
            if not urls:
                shape = dialects.expected_response_shape(provider)
                raise FailException(
                    f"模型返回成功但没解析到图片（期望结构 {shape}），"
                    f"实际字段：{sorted(payload.keys())[:8]}"
                )

            assets = [
                persist_remote_image(
                    url,
                    source=f"image_generate/{scene}",
                    account_id=account_id,
                )
                for url in urls
            ]
            return build_image_result(
                assets,
                model=model_name,
                message=f"已生成 {len(assets)} 张图片（场景：{scene}）。",
                extra={"scene": scene, "usage": payload.get("usage") or {}},
            )
        except Exception as error:  # noqa: BLE001 - 逐候选降级
            last_error = error
            logger.warning(
                "图片生成候选失败 provider=%s model=%s scene=%s: %s",
                provider,
                model_name,
                scene,
                error,
            )

    raise FailException(f"图片生成失败（所有候选均失败）：{last_error}")


def _parse_extra_params(raw: Any) -> dict[str, Any]:
    """把 ``extra_params`` 归一为 dict。

    YAML 参数类型只允许 string/number/boolean/select（`ToolEntity` 校验），
    所以工具签名收 JSON 字符串；也兼容直接传 dict（内部调用）。
    非法 JSON 静默忽略——专有参数是增强项，不能因为格式错误让整个生成失败。
    """
    if isinstance(raw, dict):
        return dict(raw)
    text = str(raw or "").strip()
    if not text:
        return {}
    try:
        parsed = json.loads(text)
        return dict(parsed) if isinstance(parsed, dict) else {}
    except Exception:
        logger.warning("image_generate: extra_params 不是合法 JSON，已忽略：%s", text[:80])
        return {}


@add_attribute("args_schema", ImageGenerateArgsSchema)
def image_generate(**kwargs: Any) -> Tool:
    """通用图片生成/编辑工具（按 scene 自动选模型）。

    **上下文必须从工厂 kwargs 捕获**（2026-12-02 修正）：`account_id` 由
    `build_builtin_tool` 在**实例化时**注入，而 `_run` 的 `**inner` 只收到
    工具调用参数——早前从 `inner` 取 `account_id` 恒为空，产物无法落进该账号
    的文件中心（只写公共目录，用户在自己的文件中心看不到）。
    """
    factory_account = str(kwargs.get("account_id") or kwargs.get("requester") or "").strip()

    def _run(
        prompt: str,
        scene: str = "text_to_image",
        image_urls: list[str] | None = None,
        size: str = "",
        extra_params: str | dict[str, Any] | None = None,
        **inner: Any,
    ) -> str:
        normalized_prompt = str(prompt or "").strip()
        if not normalized_prompt:
            raise FailException("图片生成失败：prompt 不能为空")

        normalized_scene = scene_router.normalize_scene("image_generation", scene)
        urls = [str(u).strip() for u in (image_urls or []) if str(u).strip()]

        # 编辑/图生图/拆图层必须有参考图——提前拦截，避免把空请求发给模型
        needs_image = normalized_scene in {
            "image_edit", "image_to_image", "layer_split",
        }
        if needs_image and not urls:
            raise FailException(
                f"场景「{normalized_scene}」需要参考图：请在 image_urls 里传图片地址"
            )

        return _resolve_model_and_call(
            scene=normalized_scene,
            prompt=normalized_prompt,
            image_urls=urls,
            size=str(size or "").strip(),
            extra_params=_parse_extra_params(extra_params),
            account_id=factory_account
            or str(inner.get("account_id") or inner.get("requester") or "").strip()
            or None,        )

    return StructuredTool.from_function(
        func=_run,
        name="image_generate",
        description=(
            "生成或编辑图片（自动选择最合适的模型）。\n"
            "scene 决定用途：text_to_image（文生图，默认）/ image_edit（改图、局部编辑、换风格）"
            "/ image_to_image（参考图生成）/ layer_split（拆图层要 PSD 源文件）"
            "/ transparent（透明背景）/ text_render（图内清晰中文文字）。\n"
            "编辑类场景必须传 image_urls（参考图地址）。\n"
            "模型专有参数放 extra_params（quality/seed/watermark/negative_prompt 等），"
            "不适用的会自动忽略。"
        ),
        args_schema=ImageGenerateArgsSchema,
    )


__all__ = ["image_generate", "ImageGenerateArgsSchema"]
