from urllib.parse import urlparse
from abc import ABC
from enum import Enum
from typing import Any, Optional
import logging

from langchain_core.messages import HumanMessage
from pydantic import BaseModel, Field
from langchain_core.language_models import BaseLanguageModel as LCBaseLanguageModel

from internal.exception import FailException

logger = logging.getLogger(__name__)

# 单请求图片总量上限：上游网关对图片数有硬限制（实测 opencode 400 "Too many images > 64"），
# 取 16 留足余量（本轮用户图片 + 历史回放 + 系统注入），避免一次上传过多图片让整轮失败。
MAX_IMAGES_PER_REQUEST = 16

# 历史消息中保留图片的条数上限：更早的消息降级为纯文本（保留「[图片]」占位）
MAX_IMAGE_HISTORY_MESSAGES = 2

# 图片块被省略后的文本占位（让模型知道这里曾有图片，而不是无端少了一段上下文）
_IMAGE_OMITTED_PLACEHOLDER = "[图片]"


def prune_message_images(
    messages: list[Any],
    *,
    keep_last: int = MAX_IMAGE_HISTORY_MESSAGES,
    max_images: int = MAX_IMAGES_PER_REQUEST,
) -> list[Any]:
    """按「只保留最近 keep_last 条消息的图片 + 图片总量 ≤ max_images」生成新的消息列表。

    **为什么必须做**：会话级 checkpoint（`thread_id = conv:<conversation_id>`）会把历史轮次的
    HumanMessage（含图片块）原样带进下一轮，图片数随轮次线性累积，最终触发上游硬限制
    （实测 400 "Too many images in request: 104 > 64"）——用户只是多发了几张图，
    整个对话就再也发不出消息。保留口径：最近的图最可能被用户指代（"刚才那张"），
    更早的消息降级为纯文本 + `[图片]` 占位，语义与「图片已省略」一致。

    不改动入参（LangGraph state 仍需保留原始消息供落库/回放），返回新列表。
    """
    if not messages:
        return list(messages or [])
    result = list(messages)
    remaining = max(0, int(max_images))
    keep_from = max(0, len(result) - max(0, int(keep_last)))
    for index in range(len(result) - 1, -1, -1):
        message = result[index]
        content = getattr(message, "content", None)
        if not isinstance(content, list):
            continue
        image_blocks = [
            block for block in content if isinstance(block, dict) and block.get("type") == "image_url"
        ]
        if not image_blocks:
            continue
        if index >= keep_from and remaining > 0:
            kept = image_blocks[:remaining]
            remaining -= len(kept)
            dropped = len(image_blocks) - len(kept)
            if dropped <= 0:
                continue
            new_content = [
                block for block in content
                if not (isinstance(block, dict) and block.get("type") == "image_url")
            ] + kept
        else:
            new_content = [
                block for block in content
                if not (isinstance(block, dict) and block.get("type") == "image_url")
            ]
        new_content.append({"type": "text", "text": _IMAGE_OMITTED_PLACEHOLDER})
        try:
            result[index] = message.model_copy(update={"content": new_content})
        except Exception:  # pragma: no cover - 非 pydantic 消息对象时退化为原对象
            logger.debug("消息图片裁剪跳过（对象不支持 model_copy）", exc_info=True)
    return result


class DefaultModelParameterName(str, Enum):
    """默认的参数名字，一般是所有LLM都有的一些参数"""
    TEMPERATURE = "temperature"  # 温度
    TOP_P = "top_p"  # 核采样率
    PRESENCE_PENALTY = "presence_penalty"  # 存在惩罚
    FREQUENCY_PENALTY = "frequency_penalty"  # 频率惩罚
    MAX_TOKENS = "max_tokens"  # 要生成的内容的最大tokens数


class ModelType(str, Enum):
    """模型类型枚举"""
    CHAT = "chat"  # 聊天模型
    EMBEDDING = "embedding"  # 文本嵌入模型
    MULTIMODAL = "multimodal"  # 多模态模型
    IMAGE_GENERATION = "image_generation"  # 图片生成模型
    VIDEO_GENERATION = "video_generation"  # 视频生成模型
    OCR = "ocr"  # OCR 文字识别
    TTS = "tts"  # 语音合成
    ASR = "asr"  # 语音识别
    RERANK = "rerank"  # 重排序模型
    VISUAL_EMBEDDING = "visual_embedding"  # 视觉编码模型（关键帧以图搜图）
    WEB_SEARCH = "web_search"  # 搜索供应商（按次计价的能力行，执行适配器见 web_tools/web_search.py）
    API_TOOL = "api_tool"  # API 工具资源（按次计价，执行适配器见 api_tools/providers/api_provider_manager）


class ModelParameterType(str, Enum):
    """模型参数类型"""
    FLOAT = "float"
    INT = "int"
    STRING = "string"
    BOOLEAN = "boolean"


class ModelParameterOption(BaseModel):
    """模型参数选项配置模型"""
    label: str  # 配置选项标签
    value: Any  # 配置选项对应的值


class ModelParameter(BaseModel):
    """模型参数实体信息"""
    name: str = ""  # 参数名字
    label: str = ""  # 参数标签
    type: ModelParameterType = ModelParameterType.STRING.value  # 参数的类型
    help: str = ""  # 帮助信息
    required: bool = False  # 是否必填
    default: Optional[Any] = None  # 默认参数值
    min: Optional[float] = None  # 最小值
    max: Optional[float] = None  # 最大值
    precision: int = 2  # 保留小数的位数
    options: list[ModelParameterOption] = Field(default_factory=list)  # 可选的参数配置


class ModelFeature(str, Enum):
    """模型特性，用于标记模型支持的特性信息，涵盖工具调用、智能体推理、图片输入"""
    TOOL_CALL = "tool_call"  # 工具调用
    AGENT_THOUGHT = "agent_thought"  # 是否支持智能体推理，一般要求参数量比较大，能回答通用型任务，如果不支持推理则会直接生成答案，而不进行中间步骤
    IMAGE_INPUT = "image_input"  # 图片输入，多模态大语言模型


class ModelEntity(BaseModel):
    """语言模型实体，记录模型的相关信息"""
    model_name: str = Field(default="", alias="model")  # 模型名字，使用model作为别名
    label: str = ""  # 模型标签
    model_type: ModelType = ModelType.CHAT.value  # 模型类型
    features: list[ModelFeature] = Field(default_factory=list)  # 模型特征信息
    context_window: int = 0  # 上下文窗口长度(输入+输出的总长度)
    max_output_tokens: int = 0  # 最大输出内容长度(输出)
    attributes: dict[str, Any] = Field(default_factory=dict)  # 模型固定属性字典
    parameters: list[ModelParameter] = Field(default_factory=list)  # 模型参数字段规则列表，用于记录模型的配置参数
    metadata: dict[str, Any] = Field(default_factory=dict)  # 模型元数据，用于存储模型的额外数据，例如价格、词表等等信息

    model_config = {
        "populate_by_name": True
    }


class BaseLanguageModel(LCBaseLanguageModel, ABC):
    """基础语言模型"""
    features: list[ModelFeature] = Field(default_factory=list)  # 模型特性
    metadata: dict[str, Any] = Field(default_factory=dict)  # 模型元数据信息

    def get_pricing(self) -> tuple[float, float, float]:
        """获取LLM对应的价格信息 返回数据格式为(输入价格,输出价格,单位)"""
        # 1.计算获取输入价格 输出价格 单位
        input_price = self.metadata.get("pricing", {}).get("input", 0.0)
        output_price = self.metadata.get("pricing", {}).get("output", 0.0)
        unit = self.metadata.get("pricing", {}).get("unit", 0.0)

        return input_price, output_price, unit

    def convert_to_human_message(self, query: str, image_urls: list[str] = None) -> HumanMessage:
        """将传递的query+image_url转换成人类消息HumanMessage，如果没有传递image_url或者该LLM不支持image_input，则直接返回普通人类消息"""
        # 1.判断图片url是否为空，或者该LLM不支持图片输入，则直接返回普通消息
        if image_urls is None or len(image_urls) == 0 or ModelFeature.IMAGE_INPUT.value not in self.features:
            return HumanMessage(content=query)

        # 2.存在图片输入并且支持多模态输入，则按照OpenAI规则转换成人类消息，如果模型有差异则直接继承重写
        #   链接: https://python.langchain.com/docs/how_to/multimodal_inputs/
        #   这里是**所有入口**（助手/WebApp/OpenAPI/调试/A2A/直答）构造多模态消息的唯一出口，
        #   图片总量上限在此统一收敛：上游网关对单请求图片数有硬限制（实测 opencode 返回
        #   400 "Too many images in request: 72 > 64"），超限会让**整轮请求**失败。
        normalized_urls = [url for url in image_urls if url]
        if len(normalized_urls) > MAX_IMAGES_PER_REQUEST:
            logger.warning(
                "单请求图片数 %s 超过上限 %s，按上传顺序截断（丢弃较早图片）",
                len(normalized_urls),
                MAX_IMAGES_PER_REQUEST,
            )
            normalized_urls = normalized_urls[:MAX_IMAGES_PER_REQUEST]
        if not normalized_urls:
            return HumanMessage(content=query)
        return HumanMessage(content=[
            {"type": "text", "text": query},
            *[
                {"type": "image_url", "image_url": {"url": _normalize_image_url_for_llm(image_url)}}
                for image_url in normalized_urls
            ],
        ])


def _normalize_image_url_for_llm(image_url: str) -> str:
    """规范化图片 URL；本地兜底路径已禁用。"""
    normalized_url = str(image_url or "").strip()
    if not normalized_url or normalized_url.startswith("data:"):
        return normalized_url

    parsed = urlparse(normalized_url)
    if parsed.path.startswith("/upload-files/local/"):
        raise FailException("本地图片存储已禁用，请重新上传图片后重试")

    return normalized_url
