"""Prompt 前缀指纹：度量缓存友好的稳定性。

缓存命中的前提是「同一模型 + 同一前缀」。这里只对「系统提示 + 工具 schema」做
归一化哈希，**不参与任何业务判断**——唯一用途是让报表能回答「前缀是否在相邻轮次
之间变了」，从而在新增动态内容时立刻发现缓存回归。
"""

from __future__ import annotations

import hashlib
import json
from typing import Any


def _jsonable(value: Any) -> Any:
    """把任意 schema 结构归一为可稳定序列化的 JSON 值。"""
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, dict):
        return {
            str(key): _jsonable(item)
            for key, item in sorted(value.items(), key=lambda pair: str(pair[0]))
        }
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    return str(value)


def _tool_signature(tool: Any) -> dict[str, Any]:
    """提取工具定义的稳定签名（OpenAI schema dict 与 LangChain BaseTool 共用）。"""
    if isinstance(tool, dict):
        function = tool.get("function") if isinstance(tool.get("function"), dict) else {}
        return {
            "name": tool.get("name") or function.get("name") or "",
            "description": tool.get("description") or function.get("description") or "",
            "args": _jsonable(
                tool.get("args")
                or tool.get("parameters")
                or function.get("parameters")
                or {}
            ),
        }

    name = getattr(tool, "name", "") or ""
    description = getattr(tool, "description", "") or ""
    args_schema = getattr(tool, "args_schema", None)
    if args_schema is not None and hasattr(args_schema, "model_json_schema"):
        try:
            args = args_schema.model_json_schema()
        except Exception:
            args = {}
    else:
        args = getattr(tool, "args", None) or {}
    return {"name": name, "description": description, "args": _jsonable(args)}


def _system_text(messages: list[Any]) -> str:
    for message in messages or []:
        if getattr(message, "type", "") != "system":
            continue
        content = getattr(message, "content", "")
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            # Anthropic 显式缓存断点会把 system 转成 content blocks；
            # 只取文本块参与哈希，忽略 cache_control 等传输层标记。
            return "\n".join(
                str(block.get("text") or "")
                for block in content
                if isinstance(block, dict) and block.get("type") == "text"
            )
        return str(content or "")
    return ""


def build_prefix_fingerprint(messages: list[Any], tools: list[Any] | None = None) -> str:
    """计算「系统提示 + 工具 schema」的稳定指纹（16 位十六进制）。

    - 只看 system 消息与工具定义，不看 history/user 消息：缓存按前缀命中，
      history 正常追加不应该让指纹变化。
    - 工具按名称排序后参与哈希：调用方传入顺序不同不应影响判定。
    """
    payload = {
        "system": _system_text(messages),
        "tools": sorted(
            (_tool_signature(tool) for tool in (tools or [])),
            key=lambda item: item.get("name") or "",
        ),
    }
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()[:16]
