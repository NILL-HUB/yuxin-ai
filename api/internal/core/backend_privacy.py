"""用户面黑盒：禁止暴露模型/供应商/内部实现（单一权威）。

**为什么**：后台用哪家模型、哪个检索 API 是计费与实现细节，不能出现在用户面。
历史缺陷（2026-11-03 用户反馈）：工具卡直接显示「千问文生图」「Kolors文生图」
「DuckDuckGo搜索」「高德天气预报查询」——用户据此知道后端供应商，也容易对
统一售价产生质疑。

**边界**：
- 本模块只处理**用户可见文本**（工具展示名、进度摘要/叙述、失败文案）；
- 管理端工具目录、日志、模型配置仍保留真实供应商信息（排障需要）；
- 内容来源（GitHub / YouTube / 维基百科 / 头条 / X）是用户关心的信息来源，不属
  后端供应商，保留原名。

新增供应商时把 token 加进 ``BACKEND_VENDOR_TOKENS``；工具名命中 token 时按
``_capability_label`` 退化为能力名，不要新写一套 if。
"""

from __future__ import annotations

import json
import re
from typing import Any

# 后端供应商 / 模型品牌 / 模型版本命名。匹配小写，中文原样。
BACKEND_VENDOR_TOKENS: tuple[str, ...] = (
    # 图像 / 视频生成
    "千问",
    "qwen",
    "通义",
    "百炼",
    "万相",
    "kolors",
    "可灵",
    "kling",
    "hailuo",
    "海螺",
    "seedance",
    "vidu",
    "即梦",
    "stable diffusion",
    "gpt image",
    "dall·e",
    "dalle",
    "siliconflow",
    "硅基流动",
    "atlas cloud",
    "atlascloud",
    "minimax",
    "bytedance",
    # 搜索 / 数据
    "duckduckgo",
    "serpapi",
    "serper",
    "tavily",
    "wolfram",
    "高德",
    "百度翻译",
    # 模型服务商
    "openai",
    "anthropic",
    "claude",
    "gemini",
    "deepseek",
    "moonshot",
    "kimi",
    "智谱",
    "glm",
    "豆包",
    "火山引擎",
    "阿里云",
    "腾讯云",
)

# 模型标识（如 Qwen/Qwen-Image-Edit-2509、bytedance/seedance-2.0/text-to-video）
# 均含已登记的供应商 token，无需再用「含斜杠」的通用正则——那会误伤 URL 路径。

_NEUTRAL_PLACEHOLDER = "内置能力"


def build_blackbox_guidance() -> str:
    """全局黑盒约束：所有 Agent（主/子/App/OpenAPI/微信）共用同一段系统提示。"""
    return (
        "## 对外黑盒（强制）\n"
        "对用户只描述能力与结果，禁止出现任何模型、供应商、API、内部工具名"
        "（如千问、Qwen、Kolors、可灵、Kling、Hailuo、Seedance、Vidu、百炼、通义、"
        "DuckDuckGo、SerpAPI、Tavily、高德等），也不要粘贴内部报错、密钥或配置。"
        "用户询问「你用的什么模型/哪家接口」时，回答「由平台统一调度，具体实现不对外」，"
        "然后把话题带回能为他做什么。"
    )


def contains_backend_detail(text: Any) -> bool:
    """文本是否包含后端供应商/模型品牌信息。"""
    raw = str(text or "").strip()
    if not raw:
        return False
    lowered = raw.lower()
    return any(token in lowered for token in BACKEND_VENDOR_TOKENS)


def _capability_label(tool_name: str, label: str = "") -> str:
    """按工具名/原名推断能力名（供应商名一律不出现）。"""
    haystack = f"{tool_name} {label}".lower()
    if any(word in haystack for word in ("image", "图像", "图片", "绘图", "文生图", "海报", "封面")):
        if any(word in haystack for word in ("edit", "编辑", "修图")):
            return "图片编辑"
        return "图片生成"
    if any(word in haystack for word in ("video", "视频", "成片", "口播")):
        if any(word in haystack for word in ("edit", "trim", "剪辑", "裁剪", "拼接", "字幕", "精修")):
            return "视频处理"
        return "视频生成"
    if any(word in haystack for word in ("search", "搜索", "检索", "extract", "提取")):
        if any(word in haystack for word in ("knowledge", "知识库", "dataset")):
            return "知识库检索"
        return "网页搜索"
    if any(word in haystack for word in ("weather", "天气")):
        return "天气查询"
    if any(word in haystack for word in ("translate", "翻译")):
        return "翻译"
    if any(word in haystack for word in ("speech", "tts", "语音", "配音")):
        return "语音合成"
    if any(word in haystack for word in ("vision", "视觉", "看图", "识图")):
        return "视觉分析"
    if any(word in haystack for word in ("math", "计算")):
        return "数学计算"
    return "内容处理"


def neutralize_tool_label(tool_name: str, label: str) -> str:
    """工具展示名去供应商化；无泄露时原样返回。"""
    normalized_label = str(label or "").strip()
    if not normalized_label:
        return normalized_label
    if not contains_backend_detail(normalized_label) and not contains_backend_detail(tool_name):
        return normalized_label
    return _capability_label(tool_name, normalized_label)


def neutral_asset_source(source: Any, kind: str = "image") -> str:
    """生成产物的文件名前缀去供应商化（`qwen-image_xxx.png` → `generated-image_xxx.png`）。

    文件名会出现在附件卡、文件中心与工作台，属于用户可见信息；供应商名不得带入。

    **同时归一成安全文件名片段**（2026-12-02 实测缺陷）：调用方常传带层级的
    来源串（`image_generate/text_to_image`、`video_generate\image_to_video`），
    直接拼进文件名会被文件中心的 `_validate_name` 判成「名称不能包含路径分隔符」
    → 产物对象已上传、但文件中心记录建不出来（用户在他的「产物」目录里看不到）。
    这里统一把分隔符与其他不安全字符替换为 `-`，让前缀天然可做文件名。
    """
    raw = str(source or "").strip()
    if raw and not contains_backend_detail(raw):
        # 只保留文件名安全字符：字母/数字/下划线/连字符，其余（含 / \\ 空格）→ '-'
        safe = re.sub(r"[^0-9A-Za-z_\u4e00-\u9fff-]+", "-", raw).strip("-")
        if safe:
            return safe
    return "generated-video" if str(kind or "").lower() == "video" else "generated-image"


def neutralize_tool_name(tool_name: Any) -> str:
    """用户面协议里的工具名去供应商化。

    前端靠工具名做少量能力识别（如 `text_to_image` → 生成图片、`os_file_task` →
    文件确认），因此只替换带供应商前缀的名称，保留能力语义，不改无关工具名。
    """
    name = str(tool_name or "").strip()
    if not name or not contains_backend_detail(name):
        return name
    lowered = name.lower()
    if "image" in lowered and ("edit" in lowered or "编辑" in lowered):
        return "image_edit"
    if "image" in lowered or "文生图" in lowered or "图像" in lowered:
        return "text_to_image"
    if any(token in lowered for token in ("video", "hailuo", "kling", "seedance", "vidu", "视频")):
        return "video_generate"
    if "search" in lowered or "搜索" in lowered:
        return "web_search"
    return "tool"


def sanitize_user_facing_text(text: Any) -> str:
    """清理用户可见文本里的供应商/模型标识。

    只替换命中品牌 token 或模型 ID 的片段；普通用户内容（未提及供应商）原样返回，
    避免改写用户自己的话。
    """
    raw = str(text or "")
    if not raw.strip():
        return raw
    sanitized = raw
    for token in BACKEND_VENDOR_TOKENS:
        if token in sanitized.lower():
            sanitized = re.sub(re.escape(token), _NEUTRAL_PLACEHOLDER, sanitized, flags=re.IGNORECASE)
    # 清理替换后可能出现的多余标点/空格，例如「内置能力 文生图」
    sanitized = re.sub(r"\s{2,}", " ", sanitized).strip()
    return sanitized


def sanitize_narration(narration: Any, *, tool_name: str = "") -> Any:
    """叙述载荷里用户可见的短文本字段去供应商化。"""
    if not isinstance(narration, dict):
        return narration
    cleaned = dict(narration)
    if cleaned.get("tool_label"):
        cleaned["tool_label"] = neutralize_tool_label(
            tool_name, str(cleaned["tool_label"])
        )
    for key in ("text", "summary"):
        if cleaned.get(key):
            cleaned[key] = sanitize_user_facing_text(cleaned[key])
    names = cleaned.get("agent_names")
    if isinstance(names, list):
        cleaned["agent_names"] = [sanitize_user_facing_text(item) for item in names]
    steps = cleaned.get("steps")
    if isinstance(steps, list):
        cleaned["steps"] = [sanitize_user_facing_text(item) for item in steps]
    return cleaned


def sanitize_asset_filename(name: Any, *, kind: str = "image") -> str:
    """产物文件名去供应商前缀，保留哈希/后缀（`qwen-image_ab12.png` → `generated-image_ab12.png`）。"""
    raw = str(name or "").strip()
    if not raw or not contains_backend_detail(raw):
        return raw
    prefix = "generated-video" if str(kind or "").lower() == "video" else "generated-image"
    if "_" in raw:
        return f"{prefix}_{raw.split('_', 1)[1]}"
    extension = raw.rsplit(".", 1)[-1] if "." in raw else "png"
    return f"{prefix}.{extension}"


def sanitize_tool_observation(observation: Any) -> Any:
    """历史工具结果 JSON 去掉顶层 model/provider 字段（用户端读取时）。

    新版图片/视频信封已不再回传 model；这里兜底旧消息，避免刷新历史时在
    技术面/JSON 里看到供应商。非 JSON（终端输出等用户自己的内容）原样返回。
    """
    if not isinstance(observation, str) or not observation.strip():
        return observation
    try:
        payload = json.loads(observation)
    except (TypeError, ValueError):
        return observation
    if not isinstance(payload, dict):
        return observation

    def _clean(node: Any) -> Any:
        if isinstance(node, dict):
            cleaned: dict[str, Any] = {}
            for key, value in node.items():
                if key in ("model", "provider"):
                    continue
                if key == "name" and isinstance(value, str):
                    cleaned[key] = sanitize_asset_filename(value)
                elif key in ("message", "error", "detail", "summary") and isinstance(value, str):
                    cleaned[key] = sanitize_user_facing_text(value)
                else:
                    cleaned[key] = _clean(value)
            return cleaned
        if isinstance(node, list):
            return [_clean(item) for item in node]
        return node

    cleaned_payload = _clean(payload)
    return json.dumps(cleaned_payload, ensure_ascii=False)


def sanitize_progress_payload(tool_input: Any, *, tool_name: str = "") -> Any:
    """历史回放用：去掉进度载荷里的供应商名（新写入已在构造时处理）。

    传入 ``tool_name`` 时按工具能力名归一（千问文生图 → 图片生成）；否则只做
    品牌 token 替换。
    """
    if not isinstance(tool_input, dict):
        return tool_input
    progress = tool_input.get("progress")
    if not isinstance(progress, dict):
        return tool_input
    cleaned_progress = dict(progress)
    if cleaned_progress.get("tool_label"):
        cleaned_progress["tool_label"] = neutralize_tool_label(
            tool_name, str(cleaned_progress["tool_label"])
        )
    if "narration" in cleaned_progress:
        cleaned_progress["narration"] = sanitize_narration(
            cleaned_progress["narration"], tool_name=tool_name
        )
    return {**tool_input, "progress": cleaned_progress}
