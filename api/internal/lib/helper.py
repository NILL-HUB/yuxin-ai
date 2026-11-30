import importlib
import json
import random
import re
import string
from datetime import UTC, datetime, time as dt_time
from enum import Enum
from hashlib import sha3_256
from typing import Any
from urllib.parse import urlparse
from uuid import UUID

from langchain_core.documents import Document


_IMAGE_EXTENSIONS = frozenset(
    {".svg", ".jpg", ".tif", ".webp", ".gif", ".tiff", ".png", ".bmp", ".jpeg", ".avif"}
)
_IMAGE_MIME_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".bmp": "image/bmp",
    ".svg": "image/svg+xml",
    ".tif": "image/tiff",
    ".tiff": "image/tiff",
    ".avif": "image/avif",
}

_MARKDOWN_IMAGE_URL_PATTERN = re.compile(
    r"!\[[^\]]*\]\((https?://[^\s)]+)\)", re.IGNORECASE
)
_STRUCTURED_IMAGE_URL_PATTERN = re.compile(
    r"图片\s*\d+\s*:\s*(?:\n\s*)?URL\s*:\s*(https?://[^\s)]+)", re.IGNORECASE
)
_RAW_IMAGE_URL_PATTERN = re.compile(
    r"https?://[^\s<>()]+?\.(?:png|jpg|jpeg|gif|webp|bmp|svg|tiff|tif|avif)(?:\?[^\s<>()]*)?",
    re.IGNORECASE,
)

_TRAILING_URL_PUNCTUATION = ".,;)]}"
_DEFAULT_IMAGE_GROUP_NAME = "生成图片"

# 生成类工具名判定用的词表（`_is_generation_tool` 是唯一判断入口）。
# 只有生成类工具的「纯文本/JSON 裸媒体 URL」才可能是本轮产物；读取类工具
# （file_center / os_terminal / read_* / list_* 等）返回的是历史文件列表，
# 其中的图片 URL 属于被查询到的已有资源，不能回填到本轮消息。
_GENERATION_ACTION_TOKENS = frozenset(
    {
        "generate", "generation", "render", "draw", "paint", "poster",
        "talking", "qrcode", "t2i", "i2i", "t2v", "i2v", "v2v",
    }
)
_GENERATION_MEDIA_TOKENS = frozenset(
    {
        "image", "video", "img", "photo", "picture", "art", "cover",
        "avatar", "sticker", "chart", "diagram",
    }
)
# 读取/检索/整理动作：命中即判定为非生成类（优先于媒体名词），
# 避免 `video_get_draft`、`image_analyze` 这类「带媒体名但只做读取」的工具误判。
_NON_GENERATION_ACTION_TOKENS = frozenset(
    {
        "read", "list", "get", "query", "search", "find", "scan", "inspect",
        "analyze", "analyse", "check", "view", "show", "open", "browse",
        "preview", "status", "info", "clean", "trim", "concat", "merge",
        "split", "extract", "transcribe", "subtitle", "learn", "delete",
        "remove", "move", "rename", "copy", "upload", "download", "import",
        "export", "save", "draft", "plan", "center", "terminal",
        # 识别/理解类（如 skill__image-vision__recognize_image）：图片是输入，
        # 返回文本里的图片 URL 属于被分析对象，不是本轮产物。
        "recognize", "recognise", "describe", "caption", "detect", "identify",
        "classify", "ocr", "compare", "parse",
    }
)


def dynamic_import(module_name: str, symbol_name: str) -> Any:
    """动态导入特定模块下的特定功能"""
    module = importlib.import_module(module_name)
    return getattr(module, symbol_name)


def add_attribute(attr_name: str, attr_value: Any):
    """装饰器函数，为特定的函数添加相应的属性，第一个参数为属性名字，第二个参数为属性值"""

    def decorator(func):
        setattr(func, attr_name, attr_value)
        return func

    return decorator


def generate_text_hash(text: str) -> str:
    """根据传递的文本计算对应的哈希值"""
    text = str(text) + "None"
    return sha3_256(text.encode()).hexdigest()


def escape_like_pattern(value: Any) -> str:
    """转义 SQL LIKE/ILIKE 模式中的通配符，防止用户输入的 % 和 _ 影响匹配语义。"""
    text = str(value or "")
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def datetime_to_timestamp(dt: datetime | int | float | None) -> int | None:
    """将时间对象或已归一化的时间戳转换成秒级时间戳。"""
    if dt is None:
        return 0
    if isinstance(dt, (int, float)):
        return int(dt)
    from datetime import timezone

    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return int(dt.timestamp())


def utc_now() -> datetime:
    """返回带 UTC 时区的当前时间。"""
    return datetime.now(UTC)


def utc_now_naive() -> datetime:
    """返回无时区的 UTC 时间，兼容当前项目的 DateTime 列。"""
    return utc_now().replace(tzinfo=None)


def ensure_utc_naive(dt: datetime | None) -> datetime | None:
    """将任意 datetime 归一化为无时区的 UTC 时间。"""
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt
    return dt.astimezone(UTC).replace(tzinfo=None)


def utc_midnight_naive(reference: datetime | None = None) -> datetime:
    """返回指定时间所在 UTC 自然日的 00:00:00（无时区）。"""
    normalized = ensure_utc_naive(reference or utc_now())
    return datetime.combine(normalized.date(), dt_time.min)


def naive_utc_epoch(value: datetime | None, default: int | None = 0) -> int | None:
    """把数据库里的 datetime 转成 epoch 秒，**按 UTC 解释无时区值**。

    项目所有 ``Column(DateTime)``（无 timezone）配合
    ``server_default=CURRENT_TIMESTAMP`` 存的是 **naive UTC**。
    直接用 ``dt.timestamp()`` 会让 Python 按**本地时区**解释这个无时区值：
    在东八区机器上，2026-11-30 02:04:26（UTC）会被当成 CST 02:04，
    转出来的 epoch 比真实值小 8 小时——管理端的审计日志、提案审核时间
    因此全部显示早 8 小时（2026-11-30 生产实测）。

    这是「读侧时间口径」的单一权威入口：序列化 datetime 为 epoch 时一律走这里，
    不要在各 service 里各写一次 ``int(x.timestamp())``。

    ``default`` 允许传 None（部分接口用 null 表达「无值」而非 0）。
    """
    if value is None:
        return default
    try:
        if value.tzinfo is None:
            # naive：按 UTC 解释（与写入侧 CURRENT_TIMESTAMP 语义一致）
            return int(value.replace(tzinfo=UTC).timestamp())
        return int(value.timestamp())
    except Exception:
        return default


def combine_documents(documents: list[Document]) -> str:
    """将对应的文档列表使用换行符进行合并"""
    return "\n\n".join(document.page_content for document in documents)


def remove_fields(data_dict: dict, fields: list[str]) -> None:
    """根据传递的字段名移除字典中指定的字段"""
    for field in fields:
        data_dict.pop(field, None)


def convert_model_to_dict(obj, *args, **kwargs):
    """
    将Pydantic模型、UUID、Enum等对象转换为可序列化的字典或基本类型
    支持 Pydantic V1 和 V2 版本
    """
    if obj is None:
        return None

    if hasattr(obj, "model_dump"):
        obj_dict = obj.model_dump(*args, **kwargs)
        for key, value in obj_dict.items():
            obj_dict[key] = convert_model_to_dict(value, *args, **kwargs)
        return obj_dict

    if hasattr(obj, "dict"):
        obj_dict = obj.dict(*args, **kwargs)
        for key, value in obj_dict.items():
            obj_dict[key] = convert_model_to_dict(value, *args, **kwargs)
        return obj_dict

    if isinstance(obj, UUID):
        return str(obj)

    if isinstance(obj, Enum):
        return obj.value

    if isinstance(obj, datetime):
        return obj.isoformat()

    if isinstance(obj, list):
        return [convert_model_to_dict(item, *args, **kwargs) for item in obj]

    if isinstance(obj, dict):
        return {key: convert_model_to_dict(value, *args, **kwargs) for key, value in obj.items()}

    return obj


def get_value_type(value: Any) -> str:
    """根据传递的值获取变量的类型 并将str和bool转换成string和boolean"""
    value_type = type(value).__name__
    if value_type == "str":
        return "string"
    if value_type == "bool":
        return "boolean"
    return value_type


def generate_random_string(length) -> str:
    """根据传递的位数 生成随机的字符串"""
    chars = string.ascii_letters + string.digits
    random_str = "".join(random.choices(chars, k=length))
    return random_str


def build_image_part(image_url) -> dict:
    """构建统一的图片 part 结构。"""
    return {"type": "image", "url": str(image_url or "").strip()}


def build_input_parts(query, image_urls) -> list[dict]:
    """根据 query 与图片列表构建统一输入 parts。"""
    normalized_query = str(query or "")
    normalized_image_urls = [str(item or "").strip() for item in (image_urls or []) if str(item or "").strip()]
    parts: list[dict] = []
    if normalized_query != "":
        parts.append({"type": "text", "text": normalized_query})
    parts.extend(build_image_part(image_url) for image_url in normalized_image_urls)
    return parts


def _guess_image_extension(url) -> str:
    """根据 URL 后缀推断图片扩展名。"""
    normalized_path = urlparse(_clean_output_url(url)).path.lower()
    for extension in sorted(_IMAGE_EXTENSIONS, key=len, reverse=True):
        if normalized_path.endswith(extension):
            return extension.lstrip(".")
    return ""


def _guess_image_mime_type(url) -> str:
    """根据 URL 后缀推断图片 MIME 类型。"""
    extension = _guess_image_extension(url)
    if not extension:
        return ""
    return _IMAGE_MIME_TYPES.get(f".{extension}", "")


def _clean_output_url(url) -> str:
    """清洗输出中的 URL，去掉常见的尾部标点。"""
    normalized_url = str(url or "").strip()
    while normalized_url and normalized_url[-1] in _TRAILING_URL_PUNCTUATION:
        normalized_url = normalized_url[:-1]
    return normalized_url


def _is_image_url(url) -> bool:
    """判断 URL 是否明显指向图片资源。"""
    normalized_url = _clean_output_url(url)
    if normalized_url == "":
        return False
    return any(urlparse(normalized_url).path.lower().endswith(ext) for ext in _IMAGE_EXTENSIONS)


def _is_image_artifact(artifact) -> bool:
    """判断附件是否应被渲染为图片。"""
    mime_type = str(artifact.get("mime_type", "") or "").strip().lower()
    extension = str(artifact.get("extension", "") or "").strip().lower()
    if mime_type.startswith("image/"):
        return True
    if extension:
        normalized_extension = extension if extension.startswith(".") else f".{extension}"
        if normalized_extension in _IMAGE_EXTENSIONS:
            return True
    return _is_image_url(artifact.get("url", ""))


def _normalize_output_artifact(artifact):
    """归一化附件结构，输出稳定的用户侧字段。"""
    if not isinstance(artifact, dict):
        return None

    normalized_url = _clean_output_url(artifact.get("url", ""))
    if normalized_url == "":
        return None

    path = str(artifact.get("path", "") or "").strip()
    path_name = path.rsplit("/", 1)[-1] if path else ""
    url_path_name = urlparse(normalized_url).path.rsplit("/", 1)[-1] if normalized_url else ""
    normalized_name = str(artifact.get("name", "") or "").strip() or path_name or url_path_name or normalized_url

    normalized_artifact = {"name": normalized_name, "url": normalized_url}

    for key in ("id", "mime_type", "extension", "group_id", "group_name"):
        value = str(artifact.get(key, "") or "").strip()
        if value != "":
            normalized_artifact[key] = value

    size = artifact.get("size")
    if size is not None:
        try:
            normalized_artifact["size"] = int(size)
        except (TypeError, ValueError):
            pass

    if not str(normalized_artifact.get("extension", "") or "").strip():
        guessed_extension = _guess_image_extension(normalized_url)
        if guessed_extension:
            normalized_artifact["extension"] = guessed_extension

    if not str(normalized_artifact.get("mime_type", "") or "").strip():
        guessed_mime_type = _guess_image_mime_type(normalized_url)
        if guessed_mime_type:
            normalized_artifact["mime_type"] = guessed_mime_type

    return normalized_artifact


def _merge_artifact(existing, incoming):
    """合并重复附件，优先保留更完整的数据。"""
    merged = dict(existing)
    for key, value in incoming.items():
        if key not in merged or merged[key] in ("", None):
            merged[key] = value
        elif key == "size" and int(merged.get("size", 0) or 0) <= 0:
            merged[key] = value
    return merged


def _build_image_group_metadata(agent_thought):
    """为同一轮图片生成结果构建稳定分组信息。"""
    group_id = str(_read_object_field(agent_thought, "id", "") or "").strip()
    if not group_id:
        return {}
    return {"group_id": group_id, "group_name": _DEFAULT_IMAGE_GROUP_NAME}


def _extract_artifacts_from_observation(observation) -> list:
    """从工具返回体（observation）里提取产物条目（`artifact` 单条 / `artifacts` 多条）。

    为什么需要：视频渲染、沙箱代码执行等工具的产物是**同步就绪**的（本机渲染、
    沙箱执行完即出），产物地址在**工具返回值**里，而非 tool_input。
    既有链路只认 tool_input.artifact，故在此补一条从工具返回值提取的路径。

    只解析 JSON 且 `ok` 为真、明带 artifact/artifacts 字段的情形——不做模糊文本
    匹配，避免把普通回答里的 url 误判成产物。顺序上 `artifact` 在前（既有字段优先）。
    """
    text = str(observation or "").strip()
    if not text or not text.startswith("{"):
        return []
    try:
        payload = json.loads(text)
    except (TypeError, ValueError):
        return []
    if not isinstance(payload, dict):
        return []
    if not payload.get("ok"):
        return []

    candidates = []
    if payload.get("artifact") is not None:
        candidates.append(payload.get("artifact"))
    if isinstance(payload.get("artifacts"), list):
        candidates.extend(payload.get("artifacts"))
    return candidates


def _read_object_field(value, field, default):
    """兼容 dict / 对象 两种访问方式。"""
    if isinstance(value, dict):
        return value.get(field, default)
    return getattr(value, field, default)


def _is_generation_tool(tool_name) -> bool:
    """判断工具是否属于「生成类」——唯一判定入口。

    为什么需要：`extract_output_artifacts` 的第三兜底会扫描工具 thought/observation
    文本里的裸图片 URL。该兜底原本对**所有工具**生效，导致 `file_center`（recent/list）
    与 `os_terminal`（ls/dir）返回的历史图片列表被当成本轮生成产物（2026-11-12 实测：
    一封周报邮件带出 10 张历史图片）。裸 URL 本身无法区分「刚生成」与「被查询到」，
    因此只能按工具语义收敛：只有生成类工具的输出才可能是本轮产物。

    判定规则（按顺序）：
    1. 命中生成动作词（generate/render/talking/qrcode/t2i 等）→ 生成类；
    2. 命中读取/检索/整理动作词（read/list/get/search/analyze/trim/draft 等）→ 非生成类；
    3. 仅含媒体名词（image/video/picture 等）且无上述动作词 → 生成类
       （覆盖 `qwen_image_text_to_image`、`atlascloud_*_text_to_video` 等命名）；
    4. 空工具名 → 非生成类（无法证明来自本轮生成，宁可不回填）。

    显式产物（`tool_input.artifact` / observation 的 `artifact|artifacts`）不经过本函数，
    对全部工具生效——显式声明才是可信来源。
    """
    normalized = str(tool_name or "").strip().lower()
    if not normalized:
        return False
    tokens = {token for token in re.split(r"[^a-z0-9]+", normalized) if token}
    if tokens & _GENERATION_ACTION_TOKENS:
        return True
    if tokens & _NON_GENERATION_ACTION_TOKENS:
        return False
    return bool(tokens & _GENERATION_MEDIA_TOKENS)


def extract_output_artifacts(agent_thoughts):
    """从推理事件中提取稳定的多模态附件输出。"""
    artifacts_by_url = {}

    for agent_thought in (agent_thoughts or []):
        tool_input = _read_object_field(agent_thought, "tool_input", {}) or {}
        if isinstance(tool_input, str):
            try:
                tool_input = json.loads(tool_input)
            except Exception:
                tool_input = {}
        if not isinstance(tool_input, dict):
            tool_input = {}

        artifact = _normalize_output_artifact(tool_input.get("artifact"))
        artifacts_from_thought = [artifact] if artifact is not None else []
        if not artifacts_from_thought:
            # 视频渲染/剪辑、沙箱代码执行等工具的产物在**工具返回值**里（同步就绪场景），
            # 既有链路只认 tool_input.artifact，故补这条提取路径（支持 artifact/artifacts）。
            for candidate in _extract_artifacts_from_observation(
                _read_object_field(agent_thought, "observation", "")
            ):
                normalized = _normalize_output_artifact(candidate)
                if normalized is not None:
                    artifacts_from_thought.append(normalized)
        if not artifacts_from_thought:
            event = _read_object_field(agent_thought, "event", "")
            normalized_event = str(getattr(event, "value", event) or "").strip().lower()
            if normalized_event == "deep_artifact_created":
                deep_artifact = _normalize_output_artifact(
                    {
                        "name": _read_object_field(agent_thought, "thought", ""),
                        "url": _read_object_field(agent_thought, "observation", ""),
                    }
                )
                if deep_artifact is not None:
                    artifacts_from_thought.append(deep_artifact)

        if not artifacts_from_thought:
            # 第三兜底（文本/JSON 裸图片 URL 扫描）只对生成类工具生效：读取类工具
            # （file_center / os_terminal / read_* / list_* 等）返回的是历史文件列表，
            # 其中的图片 URL 属于被查询到的已有资源，不是本轮生成的产物。
            if not _is_generation_tool(_read_object_field(agent_thought, "tool", "")):
                continue

            combined_text = "\n".join(
                [
                    str(_read_object_field(agent_thought, "thought", "") or "").strip(),
                    str(_read_object_field(agent_thought, "observation", "") or "").strip(),
                ]
            ).strip()
            if not combined_text:
                continue

            inline_urls = _extract_inline_image_urls(
                combined_text, set(artifacts_by_url.keys())
            )
            if not inline_urls:
                continue

            group_metadata = _build_image_group_metadata(agent_thought)
            for inline_index, inline_url in enumerate(inline_urls, 1):
                inline_artifact = _normalize_output_artifact(
                    {
                        "name": _DEFAULT_IMAGE_GROUP_NAME if len(inline_urls) == 1 else f"{_DEFAULT_IMAGE_GROUP_NAME} {inline_index}",
                        "url": inline_url,
                        **group_metadata,
                    }
                )
                if inline_artifact is None:
                    continue
                if inline_url in artifacts_by_url:
                    artifacts_by_url[inline_url] = _merge_artifact(artifacts_by_url[inline_url], inline_artifact)
                else:
                    artifacts_by_url[inline_url] = inline_artifact
            continue

        for artifact in artifacts_from_thought:
            if _is_image_artifact(artifact):
                group_metadata = _build_image_group_metadata(agent_thought)
                for key, value in group_metadata.items():
                    if not str(artifact.get(key, "") or "").strip():
                        artifact[key] = value

            artifact_url = artifact["url"]
            if artifact_url in artifacts_by_url:
                artifacts_by_url[artifact_url] = _merge_artifact(
                    artifacts_by_url[artifact_url], artifact
                )
            else:
                artifacts_by_url[artifact_url] = artifact

    return list(artifacts_by_url.values())


def _build_artifact_part(artifact):
    """根据附件构建 artifact 输出 part。"""
    return {
        k: v
        for k, v in {
            "type": "artifact",
            "name": artifact.get("name", ""),
            "url": artifact.get("url", ""),
            "mime_type": artifact.get("mime_type", ""),
            "extension": artifact.get("extension", ""),
            "size": artifact.get("size"),
            "group_id": artifact.get("group_id", ""),
            "group_name": artifact.get("group_name", ""),
        }.items()
        if v not in ("", None)
    }


def _build_output_image_part(image_url, name="", mime_type="", extension="", group_id="", group_name=""):
    """构建输出侧图片 part。"""
    return {
        k: v
        for k, v in {
            "type": "image",
            "url": _clean_output_url(image_url),
            "name": str(name or "").strip(),
            "mime_type": str(mime_type or "").strip(),
            "extension": str(extension or "").strip(),
            "group_id": str(group_id or "").strip(),
            "group_name": str(group_name or "").strip(),
        }.items()
        if v not in ("", None)
    }


def _extract_inline_image_urls(answer, existing_urls):
    """从文本中提取图片 URL，兼容文生图工具的纯文本返回。"""
    urls = existing_urls or set()
    image_urls = []
    for pattern in (_MARKDOWN_IMAGE_URL_PATTERN, _STRUCTURED_IMAGE_URL_PATTERN, _RAW_IMAGE_URL_PATTERN):
        for match in pattern.findall(answer or ""):
            normalized_url = _clean_output_url(match)
            if normalized_url == "" or normalized_url in urls:
                continue
            urls.add(normalized_url)
            image_urls.append(normalized_url)
    return image_urls


def _extract_inline_image_parts(answer, existing_urls):
    """从文本答案里兜底识别图片 URL，兼容文生图工具的纯文本返回。"""
    return [_build_output_image_part(url) for url in _extract_inline_image_urls(answer, existing_urls)]


def build_output_parts(answer, artifacts=None) -> list[dict]:
    """根据答案和附件构建统一输出 parts。"""
    normalized_answer = str(answer or "")

    normalized_artifacts = []
    for artifact in (artifacts or []):
        normalized_artifact = _normalize_output_artifact(artifact)
        if normalized_artifact is not None:
            normalized_artifacts.append(normalized_artifact)

    parts: list[dict] = []

    if normalized_answer != "":
        parts.append({"type": "text", "text": normalized_answer})

    image_urls = set()
    for artifact in normalized_artifacts:
        if not _is_image_artifact(artifact):
            continue
        image_urls.add(str(artifact.get("url", "")))
        parts.append(
            _build_output_image_part(
                str(artifact.get("url", "")),
                name=str(artifact.get("name", "")),
                mime_type=str(artifact.get("mime_type", "")),
                extension=str(artifact.get("extension", "")),
                group_id=str(artifact.get("group_id", "")),
                group_name=str(artifact.get("group_name", "")),
            )
        )

    parts.extend(_extract_inline_image_parts(normalized_answer, image_urls))

    for artifact in normalized_artifacts:
        if _is_image_artifact(artifact):
            continue
        parts.append(_build_artifact_part(artifact))

    return parts


def build_output_payload(answer, agent_thoughts) -> dict:
    """构建统一的多模态输出载荷。"""
    # 延迟导入：helper 被 model 层依赖，顶层导入 service 包会形成循环导入。
    from internal.lib.asset_url_resolver import (
        refresh_asset_url,
        refresh_asset_urls_in_text,
    )

    artifacts = extract_output_artifacts(agent_thoughts)
    for artifact in artifacts:
        artifact["url"] = refresh_asset_url(artifact.get("url"))
    # 历史消息里存的是 1 小时有效的 COS 预签名 URL；读取时按 key 重签，
    # 否则刷新页面后图片/附件全部 403（2026-11-04 实测）。
    refreshed_answer = refresh_asset_urls_in_text(answer)
    return {
        "answer_parts": build_output_parts(refreshed_answer, artifacts=artifacts),
        "artifacts": artifacts,
    }
