from __future__ import annotations

import json
import logging
import hashlib
import shutil
import threading
import time
from dataclasses import dataclass, field
from functools import lru_cache
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import requests
from langchain_core.tools import BaseTool, StructuredTool

from internal.lib.tool_identity import make_tool_id
from .mcp_schema_compiler import McpSchemaCompiler
from .mcp_stdio_client import McpStdioClient

DEFAULT_MCP_TOOL_TIMEOUT_SECONDS = 30
SUPPORTED_HTTP_TRANSPORTS = {"http", "sse", "streamable_http", "streamable-http"}
SUPPORTED_STDIO_TRANSPORTS = {"stdio"}
SUPPORTED_CLI_TRANSPORTS = {"cli"}

# 自动发现失败后的冷却（秒）：MCP 服务不可达时不要在每一轮对话里重复连、
# 重复打完整堆栈；管理员手动「测试/刷新」不走该冷却。
_MCP_DISCOVERY_COOLDOWN_SECONDS = 60
_REMOTE_DISCOVERY_COOLDOWN: dict[str, float] = {}

# MCP Streamable HTTP 会话（`initialize` 握手 → `Mcp-Session-Id`）。
# 规范要求 tools/list / tools/call 之前先 initialize；不握手时规范严格的服务端
# （如魔搭 MCP 广场）返回 400「request without mcp-session-id header should be
# mcp initialize request」。会话按 binding 缓存复用，避免每次调用多两次往返。
MCP_PROTOCOL_VERSION = "2025-06-18"
_HTTP_SESSION_TTL_SECONDS = 1800
# 服务端不返回 session 时，缓存「不支持握手」判定，避免每次都先试一遍 initialize
_HTTP_NO_HANDSHAKE_TTL_SECONDS = 1800
_HTTP_SESSION_CACHE: dict[str, dict[str, Any]] = {}
_HTTP_SESSION_LOCK = threading.Lock()


def _clear_http_session_cache() -> None:
    """清空 HTTP 会话缓存（测试与凭证轮换后使用）。"""
    with _HTTP_SESSION_LOCK:
        _HTTP_SESSION_CACHE.clear()


def _header_value(headers: Any, name: str) -> str:
    """大小写无关地取响应头（requests 用 CaseInsensitiveDict，测试用普通 dict）。"""
    if not headers:
        return ""
    try:
        value = headers.get(name) or headers.get(name.lower())
        if value:
            return _normalize_text(value)
        wanted = name.lower()
        for key, raw in dict(headers).items():
            if str(key).lower() == wanted:
                return _normalize_text(raw)
    except Exception:
        return ""
    return ""


@dataclass(slots=True)
class McpToolListResult:
    """MCP 工具探测结果：区分「无工具」与「请求失败/前置缺失」。

    历史缺陷：`list_remote_tool_definitions` 在异常时返回 `[]`，调用方无法区分
    「服务端真的没有工具」与「连接/鉴权失败」，导致同步失败被静默吞掉（体检 P0-5）。
    """

    tools: list[dict[str, Any]] = field(default_factory=list)
    error: str = ""
    reason_code: str = ""  # "" | not_configured | unsupported_transport | missing_runtime | request_failed


def _normalize_text(value: Any) -> str:
    return str(value or "").strip()


def _normalize_headers(raw_headers: Any) -> dict[str, str]:
    headers: dict[str, str] = {}
    if not isinstance(raw_headers, list):
        return headers

    for header in raw_headers:
        if not isinstance(header, dict):
            continue
        key = _normalize_text(header.get("key"))
        value = _normalize_text(header.get("value"))
        if key:
            headers[key] = value
    return headers


def _parse_json_payload(text: str) -> dict[str, Any] | list[Any] | str | None:
    normalized = _normalize_text(text)
    if not normalized:
        return None

    try:
        payload = json.loads(normalized)
    except Exception:
        payload = None
    if isinstance(payload, (dict, list)):
        return payload

    data_blocks: list[str] = []
    for line in normalized.splitlines():
        if line.startswith("data:"):
            data_blocks.append(line[5:].strip())

    if data_blocks:
        merged = "\n".join(data_blocks).strip()
        try:
            payload = json.loads(merged)
        except Exception:
            payload = None
        if isinstance(payload, (dict, list)):
            return payload

    return normalized


def _extract_text_from_mcp_content(content: Any) -> str:
    if isinstance(content, str):
        return content.strip()

    if isinstance(content, list):
        fragments: list[str] = []
        for item in content:
            if isinstance(item, str):
                fragments.append(item)
                continue
            if not isinstance(item, dict):
                continue
            if item.get("type") == "text" and item.get("text"):
                fragments.append(str(item.get("text", "")).strip())
                continue
            if item.get("text"):
                fragments.append(str(item.get("text", "")).strip())
                continue
            fragments.append(json.dumps(item, ensure_ascii=False))
        return "\n".join(fragment for fragment in fragments if fragment).strip()

    if isinstance(content, dict):
        if content.get("text"):
            return str(content.get("text", "")).strip()
        return json.dumps(content, ensure_ascii=False)

    return str(content).strip()


def _normalize_tool_arguments(arguments: Any) -> Any:
    if hasattr(arguments, "model_dump") and callable(getattr(arguments, "model_dump")):
        arguments = arguments.model_dump()

    if isinstance(arguments, dict):
        return {key: _normalize_tool_arguments(value) for key, value in arguments.items()}
    if isinstance(arguments, list):
        return [_normalize_tool_arguments(value) for value in arguments]
    if isinstance(arguments, tuple):
        return [_normalize_tool_arguments(value) for value in arguments]
    return arguments


def _utc_timestamp() -> int:
    return int(datetime.now(UTC).timestamp())


@dataclass
class McpToolFactory:
    """将 MCP Server 绑定动态展开为 LangChain 工具。"""

    timeout_seconds: int = DEFAULT_MCP_TOOL_TIMEOUT_SECONDS
    schema_compiler: McpSchemaCompiler = field(default_factory=McpSchemaCompiler)
    _stdio_client: McpStdioClient = field(default_factory=McpStdioClient)

    @staticmethod
    def build_binding_identity(binding: dict[str, Any] | None) -> str:
        """构建 MCP 绑定的稳定标识，用于快照匹配。"""
        if not isinstance(binding, dict):
            return ""

        provider_key = _normalize_text(binding.get("provider_key"))
        if provider_key:
            return provider_key

        transport = _normalize_text(binding.get("transport")).lower() or "streamable_http"
        endpoint = _normalize_text(binding.get("url") or binding.get("command"))
        name = _normalize_text(binding.get("name"))
        if not endpoint and not name:
            return ""
        return f"{transport}:{endpoint}:{name}"

    @staticmethod
    def _normalize_snapshot_identity(snapshot: dict[str, Any] | None) -> str:
        if not isinstance(snapshot, dict):
            return ""
        identity = _normalize_text(snapshot.get("binding_identity"))
        if identity:
            return identity
        binding = snapshot.get("binding")
        if isinstance(binding, dict):
            return McpToolFactory.build_binding_identity(binding)
        return ""

    @staticmethod
    def _binding_hash(binding: dict[str, Any]) -> str:
        try:
            # 剥离下划线开头的内部字段（如 ADMIN-P5 的 `_principal_token`）：
            # 动态签名每次签发不同（JWT 含 iat/exp），若参与 hash 会令快照
            # 频繁失配（周期性多打 tools/list）。剥离后含/不含内部字段的
            # binding 产出相同 hash，快照复用不受影响（设计 §7.2）。
            stable = {k: v for k, v in (binding or {}).items() if not k.startswith("_")}
            payload = json.dumps(stable, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        except Exception:
            payload = json.dumps({}, ensure_ascii=False)
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    @staticmethod
    def _snapshot_tool_names(tool_definitions: list[dict[str, Any]] | None) -> list[str]:
        tool_names: list[str] = []
        for tool_definition in tool_definitions or []:
            if not isinstance(tool_definition, dict):
                continue
            tool_name = _normalize_text(tool_definition.get("name"))
            if tool_name:
                tool_names.append(tool_name)
        return tool_names

    @staticmethod
    def _snapshot_schema_hash(tool_definitions: list[dict[str, Any]] | None) -> str:
        try:
            payload = json.dumps(tool_definitions or [], ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        except Exception:
            payload = json.dumps([], ensure_ascii=False)
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def _build_snapshot_payload(
        self,
        *,
        binding: dict[str, Any],
        status: str,
        tool_definitions: list[dict[str, Any]] | None,
        existing_snapshot: dict[str, Any] | None = None,
        last_error: str = "",
        retryable: bool = False,
        retry_count: int | None = None,
        last_success_at: int | None = None,
        last_attempt_at: int | None = None,
    ) -> dict[str, Any]:
        normalized_binding = dict(binding)
        binding_identity = self.build_binding_identity(normalized_binding)
        existing_snapshot = existing_snapshot if isinstance(existing_snapshot, dict) else {}
        normalized_tool_definitions = [tool for tool in (tool_definitions or []) if isinstance(tool, dict)]
        tool_names = self._snapshot_tool_names(normalized_tool_definitions)
        binding_hash = self._binding_hash(normalized_binding)
        existing_tool_definitions = existing_snapshot.get("tool_definitions")
        if isinstance(existing_tool_definitions, list):
            existing_tool_definitions = [tool for tool in existing_tool_definitions if isinstance(tool, dict)]
        else:
            existing_tool_definitions = []

        if status == "warming" and not normalized_tool_definitions and existing_tool_definitions:
            normalized_tool_definitions = existing_tool_definitions
            tool_names = self._snapshot_tool_names(normalized_tool_definitions)

        if status in {"stale", "ready"} and not normalized_tool_definitions and existing_tool_definitions:
            normalized_tool_definitions = existing_tool_definitions
            tool_names = self._snapshot_tool_names(normalized_tool_definitions)

        if last_success_at is None:
            existing_last_success_at = existing_snapshot.get("last_success_at")
            if isinstance(existing_last_success_at, int):
                last_success_at = existing_last_success_at

        if last_attempt_at is None:
            last_attempt_at = _utc_timestamp()

        if not last_error:
            existing_last_error = existing_snapshot.get("last_error")
            if isinstance(existing_last_error, str):
                last_error = existing_last_error

        snapshot = {
            "binding_identity": binding_identity,
            "binding_hash": binding_hash,
            "binding": normalized_binding,
            "status": status,
            "tool_definitions": normalized_tool_definitions,
            "tool_names": tool_names,
            "tool_count": len(normalized_tool_definitions),
            "schema_hash": self._snapshot_schema_hash(normalized_tool_definitions),
            "last_attempt_at": last_attempt_at,
            "last_success_at": last_success_at,
            "last_error": last_error,
            "retry_count": int(existing_snapshot.get("retry_count") or 0) if retry_count is None else int(retry_count),
            "retryable": retryable,
        }
        return snapshot

    def prepare_binding_snapshots(
        self,
        mcp_bindings: list[dict[str, Any]] | None,
        existing_snapshots: list[dict[str, Any]] | None = None,
    ) -> list[dict[str, Any]]:
        """根据当前绑定列表准备预热中的 MCP 快照，不做远端发现。"""
        if not isinstance(mcp_bindings, list):
            return []

        snapshot_map = {
            self._normalize_snapshot_identity(snapshot): snapshot
            for snapshot in existing_snapshots or []
            if isinstance(snapshot, dict)
        }
        snapshots: list[dict[str, Any]] = []
        for binding in mcp_bindings:
            if not isinstance(binding, dict):
                continue

            binding_identity = self.build_binding_identity(binding)
            existing_snapshot = snapshot_map.get(binding_identity, {})
            status = "warming"
            retryable = True
            if not self._is_binding_enabled(binding):
                status = "disabled"
                retryable = False
            elif isinstance(existing_snapshot, dict):
                existing_status = _normalize_text(existing_snapshot.get("status")).lower()
                existing_tool_definitions = existing_snapshot.get("tool_definitions")
                has_existing_tools = isinstance(existing_tool_definitions, list) and bool(existing_tool_definitions)
                if existing_status == "ready" and has_existing_tools:
                    status = "ready"
                    retryable = False
                elif existing_status == "stale" and has_existing_tools:
                    status = "stale"
                elif existing_status == "failed" and has_existing_tools:
                    status = "stale"

            snapshots.append(
                self._build_snapshot_payload(
                    binding=binding,
                    status=status,
                    tool_definitions=(existing_snapshot.get("tool_definitions") if isinstance(existing_snapshot, dict) else []),
                    existing_snapshot=existing_snapshot,
                    retryable=retryable,
                )
            )

        return snapshots

    def refresh_binding_snapshots(
        self,
        mcp_bindings: list[dict[str, Any]] | None,
        existing_snapshots: list[dict[str, Any]] | None = None,
    ) -> list[dict[str, Any]]:
        """根据当前绑定列表远端刷新 MCP 快照。"""
        if not isinstance(mcp_bindings, list):
            return []

        snapshot_map = {
            self._normalize_snapshot_identity(snapshot): snapshot
            for snapshot in existing_snapshots or []
            if isinstance(snapshot, dict)
        }
        snapshots: list[dict[str, Any]] = []
        for binding in mcp_bindings:
            if not isinstance(binding, dict):
                continue

            binding_identity = self.build_binding_identity(binding)
            existing_snapshot = snapshot_map.get(binding_identity, {})
            if not self._is_binding_enabled(binding):
                snapshots.append(
                    self._build_snapshot_payload(
                        binding=binding,
                        status="disabled",
                        tool_definitions=existing_snapshot.get("tool_definitions") if isinstance(existing_snapshot, dict) else [],
                        existing_snapshot=existing_snapshot,
                        retry_count=int(existing_snapshot.get("retry_count") or 0) if isinstance(existing_snapshot, dict) else 0,
                        retryable=False,
                    )
                )
                continue

            transport = self._normalize_transport(binding.get("transport"))
            if not self._is_supported_transport(transport):
                snapshots.append(
                    self._build_snapshot_payload(
                        binding=binding,
                        status="unsupported",
                        tool_definitions=existing_snapshot.get("tool_definitions") if isinstance(existing_snapshot, dict) else [],
                        existing_snapshot=existing_snapshot,
                        last_error="不支持的 MCP transport",
                        retry_count=int(existing_snapshot.get("retry_count") or 0) if isinstance(existing_snapshot, dict) else 0,
                        retryable=False,
                    )
                )
                continue

            existing_binding_hash = _normalize_text(existing_snapshot.get("binding_hash")) if isinstance(existing_snapshot, dict) else ""
            current_binding_hash = self._binding_hash(binding)
            existing_status = _normalize_text(existing_snapshot.get("status")).lower() if isinstance(existing_snapshot, dict) else ""
            existing_tool_definitions = existing_snapshot.get("tool_definitions") if isinstance(existing_snapshot, dict) else []
            if (
                existing_snapshot
                and existing_binding_hash == current_binding_hash
                and existing_status == "ready"
                and isinstance(existing_tool_definitions, list)
                and existing_tool_definitions
            ):
                snapshots.append(
                    self._build_snapshot_payload(
                        binding=binding,
                        status="ready",
                        tool_definitions=existing_tool_definitions,
                        existing_snapshot=existing_snapshot,
                        retry_count=0,
                        retryable=False,
                    )
                )
                continue

            try:
                tool_definitions = self._list_remote_tools_cached(binding)
                allow_tool_names = {
                    _normalize_text(tool_name)
                    for tool_name in (binding.get("tool_names") or [])
                    if _normalize_text(tool_name)
                }
                if allow_tool_names:
                    tool_definitions = [
                        tool_definition
                        for tool_definition in tool_definitions
                        if _normalize_text(tool_definition.get("name")) in allow_tool_names
                    ]
                status = "ready" if tool_definitions else "empty"
                snapshots.append(
                    self._build_snapshot_payload(
                        binding=binding,
                        status=status,
                        tool_definitions=tool_definitions,
                        existing_snapshot=existing_snapshot,
                        last_success_at=_utc_timestamp(),
                        retry_count=0,
                        retryable=False,
                    )
                )
            except Exception as exc:
                self._log_discovery_failure(exc, binding)
                existing_tool_definitions = existing_snapshot.get("tool_definitions") if isinstance(existing_snapshot, dict) else []
                has_existing_tools = isinstance(existing_tool_definitions, list) and bool(existing_tool_definitions)
                retry_count = int(existing_snapshot.get("retry_count") or 0) + 1 if isinstance(existing_snapshot, dict) else 1
                snapshots.append(
                    self._build_snapshot_payload(
                        binding=binding,
                        status="stale" if has_existing_tools else "failed",
                        tool_definitions=existing_tool_definitions if has_existing_tools else [],
                        existing_snapshot=existing_snapshot,
                        last_error=str(exc),
                        retry_count=retry_count,
                        retryable=True,
                    )
                )

        return snapshots

    def get_tools(self, mcp_bindings: list[dict[str, Any]] | None, mcp_tool_snapshots: list[dict[str, Any]] | None = None,
                  billing_context: dict[str, Any] | None = None) -> list[BaseTool]:
        """根据 MCP 绑定列表构建 LangChain 工具列表。

        `billing_context` 传入 account_id/task_id 后，为配置了价格的 MCP/CLI 资源
        挂统一计费包装；不传则保持原行为（工作流/管理端无账号上下文）。
        """
        if mcp_tool_snapshots is not None:
            tools = self._get_tools_from_snapshots(mcp_bindings, mcp_tool_snapshots)
            return self._apply_billing(tools, billing_context)

        tools: list[BaseTool] = []
        for binding in mcp_bindings or []:
            if not isinstance(binding, dict):
                continue

            if not self._is_binding_enabled(binding):
                continue

            transport = self._normalize_transport(binding.get("transport"))
            if not self._is_supported_transport(transport):
                logging.warning("不支持的 MCP transport，已跳过: %s", transport)
                continue

            try:
                tool_definitions = self._list_remote_tools_cached(binding)
            except Exception as exc:
                self._log_discovery_failure(exc, binding)
                continue

            allow_tool_names = {
                _normalize_text(tool_name)
                for tool_name in (binding.get("tool_names") or [])
                if _normalize_text(tool_name)
            }

            for tool_definition in tool_definitions:
                tool_name = _normalize_text(tool_definition.get("name"))
                if not tool_name:
                    continue
                if allow_tool_names and tool_name not in allow_tool_names:
                    continue

                try:
                    tools.append(self._build_langchain_tool(binding, tool_definition))
                except Exception as exc:
                    logging.exception("构建 MCP 工具失败，已跳过: %s", exc)

        return self._apply_billing(tools, billing_context)

    def _apply_billing(self, tools: list[BaseTool], billing_context: dict[str, Any] | None) -> list[BaseTool]:
        ctx = billing_context or {}
        account_id = ctx.get("account_id")
        if not account_id:
            return tools
        from internal.service.tool_billing_wrapper import wrap_langchain_tool

        wrapped_tools = []
        for tool in tools:
            metadata = getattr(tool, "metadata", {}) or {}
            source_type = str(metadata.get("source_type") or "mcp").lower()
            resource_kind = "cli" if source_type == "cli" else "mcp"
            source_key = str(metadata.get("source_key") or metadata.get("binding_name") or "")
            wrapped_tools.append(
                wrap_langchain_tool(
                    tool,
                    account_id=account_id,
                    provider_key=f"{resource_kind}:{source_key}",
                    resource_kind=resource_kind,
                    task_id=str(ctx.get("task_id") or ""),
                )
            )
        return wrapped_tools

    def _get_tools_from_snapshots(
        self,
        mcp_bindings: list[dict[str, Any]] | None,
        mcp_tool_snapshots: list[dict[str, Any]] | None,
    ) -> list[BaseTool]:
        tools: list[BaseTool] = []
        if not isinstance(mcp_bindings, list) or not isinstance(mcp_tool_snapshots, list):
            return tools

        snapshot_map = {
            self._normalize_snapshot_identity(snapshot): snapshot
            for snapshot in mcp_tool_snapshots
            if isinstance(snapshot, dict)
        }

        for binding in mcp_bindings:
            if not isinstance(binding, dict):
                continue
            if not self._is_binding_enabled(binding):
                continue

            transport = self._normalize_transport(binding.get("transport"))
            if not self._is_supported_transport(transport):
                continue

            snapshot = snapshot_map.get(self.build_binding_identity(binding))
            if not isinstance(snapshot, dict):
                continue

            tool_definitions = snapshot.get("tool_definitions")
            if not isinstance(tool_definitions, list) or not tool_definitions:
                continue

            allow_tool_names = {
                _normalize_text(tool_name)
                for tool_name in (binding.get("tool_names") or [])
                if _normalize_text(tool_name)
            }
            for tool_definition in tool_definitions:
                if not isinstance(tool_definition, dict):
                    continue
                tool_name = _normalize_text(tool_definition.get("name"))
                if not tool_name:
                    continue
                if allow_tool_names and tool_name not in allow_tool_names:
                    continue

                try:
                    tools.append(self._build_langchain_tool(binding, tool_definition))
                except Exception as exc:
                    logging.exception("构建 MCP 快照工具失败，已跳过: %s", exc)

        return tools

    @staticmethod
    def _describe_exception(exc: BaseException, *, depth: int = 0) -> str:
        """把异常（含 ExceptionGroup 子异常）展开成可诊断文本。

        ExceptionGroup 的 str() 只有「N sub-exception」，看不到真因 —— time-mcp 曾
        因此长期无法定位（实际是 npm 包不存在）。这里递归展开子异常类型与消息。
        """
        head = f"{type(exc).__name__}: {exc}"
        children = getattr(exc, "exceptions", None)
        if not children or depth >= 3:
            return head
        parts = [head]
        for idx, child in enumerate(children, 1):
            parts.append(f"  [{idx}] {McpToolFactory._describe_exception(child, depth=depth + 1)}")
        return "\n".join(parts)

    def probe_remote_tool_definitions(self, binding: dict[str, Any]) -> McpToolListResult:
        """探测远程 MCP 工具定义，**不吞异常**：区分"无工具"与"失败/前置缺失"。"""
        if not isinstance(binding, dict):
            return McpToolListResult(error="绑定格式无效", reason_code="not_configured")

        if not self._is_binding_enabled(binding):
            return McpToolListResult(error="绑定未启用或缺少 url/command", reason_code="not_configured")

        transport = self._normalize_transport(binding.get("transport"))
        if not self._is_supported_transport(transport):
            return McpToolListResult(
                error=f"不支持的 transport: {transport}",
                reason_code="unsupported_transport",
            )

        if transport in SUPPORTED_STDIO_TRANSPORTS or transport in SUPPORTED_CLI_TRANSPORTS:
            raw_command = _normalize_text(binding.get("command"))
            command = raw_command.split(" ")[0] if raw_command else ""
            if command and shutil.which(command) is None:
                return McpToolListResult(
                    error=f"运行时缺失：容器内找不到命令 {command!r}（stdio/cli 型 MCP 需可执行该命令）",
                    reason_code="missing_runtime",
                )

        try:
            tool_definitions = self._list_remote_tools(binding)
        except Exception as exc:
            return McpToolListResult(
                error=self._describe_exception(exc)[:2000],
                reason_code="request_failed",
            )

        allow_tool_names = {
            _normalize_text(tool_name)
            for tool_name in (binding.get("tool_names") or [])
            if _normalize_text(tool_name)
        }
        if allow_tool_names:
            tool_definitions = [
                tool_definition
                for tool_definition in tool_definitions
                if _normalize_text(tool_definition.get("name")) in allow_tool_names
            ]

        return McpToolListResult(tools=list(tool_definitions))

    def _is_binding_enabled(self, binding: dict[str, Any]) -> bool:
        if "enabled" in binding and not bool(binding.get("enabled")):
            return False
        name = bool(_normalize_text(binding.get("name")))
        transport = self._normalize_transport(binding.get("transport"))
        if transport in SUPPORTED_STDIO_TRANSPORTS or transport in SUPPORTED_CLI_TRANSPORTS:
            return name and bool(_normalize_text(binding.get("command")))
        return name and bool(_normalize_text(binding.get("url")))

    def _normalize_transport(self, transport: Any) -> str:
        normalized = _normalize_text(transport).lower()
        if normalized in {"streamable-http", "streamable_http"}:
            return "streamable_http"
        return normalized or "streamable_http"

    def _is_supported_transport(self, transport: str) -> bool:
        return (
            transport in SUPPORTED_HTTP_TRANSPORTS
            or transport in SUPPORTED_STDIO_TRANSPORTS
            or transport in SUPPORTED_CLI_TRANSPORTS
        )

    def _build_langchain_tool(self, binding: dict[str, Any], tool_definition: dict[str, Any]) -> BaseTool:
        """将单个 MCP 工具定义封装为 LangChain 工具。"""
        binding_name = _normalize_text(binding.get("name")) or "mcp"
        binding_label = _normalize_text(binding.get("label"))
        binding_description = _normalize_text(binding.get("description"))
        raw_tool_name = _normalize_text(tool_definition.get("name"))
        tool_title = _normalize_text(tool_definition.get("title")) or raw_tool_name
        input_schema = tool_definition.get("inputSchema") or tool_definition.get("input_schema") or {}
        output_schema = tool_definition.get("outputSchema") or tool_definition.get("output_schema") or {}
        annotations = tool_definition.get("annotations") or {}
        raw_description = _normalize_text(tool_definition.get("description"))
        args_schema = self.schema_compiler.build_args_schema(input_schema, tool_name=raw_tool_name)
        namespaced_tool_name = f"mcp__{binding_name}__{raw_tool_name}"
        base_description = raw_description or binding_description or f"MCP 工具 {tool_title}"
        tool_description = self.schema_compiler.build_description(
            base_description=base_description,
            input_schema=input_schema,
            annotations=annotations,
        )
        if not tool_description:
            tool_description = base_description
        metadata = {
            "binding_name": binding_name,
            "binding_label": binding_label,
            "binding_description": binding_description,
            "source_key": _normalize_text(binding.get("source_key")),
            "source_type": _normalize_text(binding.get("source_type")),
            "transport": self._normalize_transport(binding.get("transport")),
            "tool_name": raw_tool_name,
            "tool_title": tool_title,
            "tool_description": raw_description,            "input_schema": input_schema if isinstance(input_schema, dict) else {},
            "output_schema": output_schema if isinstance(output_schema, dict) else {},
            "annotations": annotations if isinstance(annotations, dict) else {},
            "schema_summary": self.schema_compiler.build_schema_summary(input_schema),
            "input_schema_summary": self.schema_compiler.build_schema_summary(input_schema),
            "output_schema_summary": self.schema_compiler.build_schema_summary(output_schema),
            "annotations_summary": self.schema_compiler.build_annotations_summary(annotations),
            "aliases": [
                binding_name,
                binding_label,
                binding_description,
                raw_tool_name,
                tool_title,
                raw_description,
            ],
        }
        # 注入标准 tool_id：只有 binding 显式携带 provider_id 时才注入。
        # 不用 binding_name 兜底——它与候选池的 `mcp:{provider_uuid}:{tool}` 不一致，
        # 会命中错误策略，比「解析不到」更糟。
        provider_id = _normalize_text(binding.get("provider_id"))
        if provider_id:
            source_prefix = "cli" if self._normalize_transport(binding.get("transport")) == "cli" else "mcp"
            metadata["tool_id"] = make_tool_id(source_prefix, provider_id, raw_tool_name)
        tags = [
            tag
            for tag in (
                binding_name,
                binding_label,
                binding_description,
                raw_tool_name,
                tool_title,
                _normalize_text(binding.get("source_key")),
                _normalize_text(annotations.get("readOnlyHint")) if isinstance(annotations, dict) else "",
            )
            if tag
        ]

        def tool_func(**kwargs: Any) -> str:
            try:
                normalized_kwargs = _normalize_tool_arguments(kwargs)
                result = self._call_remote_tool(binding, raw_tool_name, normalized_kwargs)
            except Exception as exc:
                logging.exception("MCP 工具调用失败: %s", exc)
                return f"MCP 工具调用失败: {exc}"
            return result

        return StructuredTool.from_function(
            func=tool_func,
            name=namespaced_tool_name,
            description=tool_description,
            args_schema=args_schema,
            metadata=metadata,
            tags=tags,
        )

    def _list_remote_tools_cached(self, binding: dict[str, Any]) -> list[dict[str, Any]]:
        """自动发现带冷却：失败后 60s 内直接跳过，避免每轮对话重复连死服务。"""
        key = self._binding_hash(binding)
        now = time.monotonic()
        until = _REMOTE_DISCOVERY_COOLDOWN.get(key)
        if until and now < until:
            raise RuntimeError("MCP 服务暂时不可用（冷却中，稍后自动重试）")
        try:
            result = self._list_remote_tools(binding)
        except Exception:
            _REMOTE_DISCOVERY_COOLDOWN[key] = now + _MCP_DISCOVERY_COOLDOWN_SECONDS
            raise
        _REMOTE_DISCOVERY_COOLDOWN.pop(key, None)
        return result

    @staticmethod
    def _log_discovery_failure(exc: Exception, binding: dict[str, Any]) -> None:
        """连接类失败只记一行；其它异常保留堆栈便于排查。"""
        name = type(exc).__name__
        if isinstance(exc, (ConnectionError, TimeoutError)) or "ConnectionError" in name:
            logging.warning(
                "MCP 服务不可达，跳过本次工具发现并冷却 %ss: url=%s",
                _MCP_DISCOVERY_COOLDOWN_SECONDS,
                _normalize_text(binding.get("url") or binding.get("command")) or "unknown",
            )
            return
        logging.warning("读取 MCP 工具列表失败: %s", exc, exc_info=True)

    def _list_remote_tools(self, binding: dict[str, Any]) -> list[dict[str, Any]]:
        transport = self._normalize_transport(binding.get("transport"))
        if transport in SUPPORTED_CLI_TRANSPORTS:
            binding = {**binding, "protocol": "raw"}
        if transport in SUPPORTED_STDIO_TRANSPORTS or transport in SUPPORTED_CLI_TRANSPORTS:
            return self._stdio_client.list_tools_sync(binding)
        payload = self._jsonrpc_request(binding, "tools/list", params={})
        if isinstance(payload, dict):
            tools = payload.get("tools")
            if isinstance(tools, list):
                return [tool for tool in tools if isinstance(tool, dict)]
        if isinstance(payload, list):
            return [tool for tool in payload if isinstance(tool, dict)]
        return []

    def _call_remote_tool(self, binding: dict[str, Any], tool_name: str, arguments: dict[str, Any]) -> str:
        transport = self._normalize_transport(binding.get("transport"))
        if transport in SUPPORTED_CLI_TRANSPORTS:
            binding = {**binding, "protocol": "raw"}
        if transport in SUPPORTED_STDIO_TRANSPORTS or transport in SUPPORTED_CLI_TRANSPORTS:
            payload = self._stdio_client.call_tool_sync(binding, tool_name, arguments)
        else:
            payload = self._jsonrpc_request(
                binding,
                "tools/call",
                params={
                    "name": tool_name,
                    "arguments": arguments,
                },
            )
        if isinstance(payload, dict):
            if payload.get("isError") is True:
                return _extract_text_from_mcp_content(payload.get("content")) or json.dumps(payload, ensure_ascii=False)

            structured_content = payload.get("structuredContent")
            if structured_content is not None:
                text = _extract_text_from_mcp_content(structured_content)
                if text:
                    return text

            content = payload.get("content")
            text = _extract_text_from_mcp_content(content)
            if text:
                return text

            if payload:
                return json.dumps(payload, ensure_ascii=False)

        if isinstance(payload, list):
            text = _extract_text_from_mcp_content(payload)
            if text:
                return text
            return json.dumps(payload, ensure_ascii=False)

        if payload is None:
            return ""
        return str(payload)

    def _is_http_binding(self, binding: dict[str, Any]) -> bool:
        transport = self._normalize_transport(binding.get("transport"))
        return transport in SUPPORTED_HTTP_TRANSPORTS

    def _invalidate_http_session(self, binding: dict[str, Any]) -> None:
        key = self._binding_hash(binding)
        with _HTTP_SESSION_LOCK:
            _HTTP_SESSION_CACHE.pop(key, None)

    def _ensure_http_session(
        self,
        binding: dict[str, Any],
        base_headers: dict[str, str],
        url: str,
        *,
        refresh: bool = False,
    ) -> tuple[str, str]:
        """MCP Streamable HTTP 握手：`initialize` → 取 `Mcp-Session-Id` → `initialized`。

        返回 `(session_id, protocol_version)`；服务端不返回 session 时返回空串，
        调用方退回裸 JSON-RPC（兼容未实现握手的早期服务）。判定结果按 binding 缓存，
        避免每次工具调用都多打两次往返。
        """
        key = self._binding_hash(binding)
        now = time.monotonic()
        if not refresh:
            with _HTTP_SESSION_LOCK:
                state = _HTTP_SESSION_CACHE.get(key)
            if state and now < float(state.get("expires_at") or 0):
                return (
                    _normalize_text(state.get("session_id")),
                    _normalize_text(state.get("protocol_version")),
                )

        timeout = int(binding.get("timeout_seconds") or self.timeout_seconds)
        handshake_headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            **base_headers,
        }
        session_id = ""
        protocol = ""
        handshake_ok = False
        try:
            response = self._get_session().post(
                url,
                json={
                    "jsonrpc": "2.0",
                    "id": str(uuid4()),
                    "method": "initialize",
                    "params": {
                        "protocolVersion": MCP_PROTOCOL_VERSION,
                        "capabilities": {},
                        "clientInfo": {"name": "yujianwo-mcp-client", "version": "1.0"},
                    },
                },
                headers=handshake_headers,
                timeout=timeout,
            )
            decoded = _parse_json_payload(getattr(response, "text", ""))
            status = int(getattr(response, "status_code", 200) or 200)
            handshake_ok = status < 400 and not (
                isinstance(decoded, dict) and decoded.get("error")
            )
            if handshake_ok:
                session_id = _header_value(getattr(response, "headers", None), "Mcp-Session-Id")
                result = decoded.get("result") if isinstance(decoded, dict) else None
                if isinstance(result, dict):
                    protocol = _normalize_text(result.get("protocolVersion"))
        except Exception:
            # 服务端不支持 initialize（老实现）或网络异常：按无会话模式继续，
            # 真正的连接/鉴权错误会由随后的业务请求抛出，保留原错误语义。
            handshake_ok = False

        if handshake_ok and session_id:
            notify_headers = {**handshake_headers, "Mcp-Session-Id": session_id}
            if protocol:
                notify_headers["MCP-Protocol-Version"] = protocol
            try:
                self._get_session().post(
                    url,
                    json={"jsonrpc": "2.0", "method": "notifications/initialized"},
                    headers=notify_headers,
                    timeout=timeout,
                )
            except Exception:
                # 通知失败不影响后续请求：会话已在服务端建立
                logging.debug("MCP initialized 通知发送失败 url=%s", url, exc_info=True)

        ttl = (
            _HTTP_SESSION_TTL_SECONDS
            if (handshake_ok and session_id)
            else _HTTP_NO_HANDSHAKE_TTL_SECONDS
        )
        with _HTTP_SESSION_LOCK:
            _HTTP_SESSION_CACHE[key] = {
                "session_id": session_id,
                "protocol_version": protocol,
                "expires_at": now + ttl,
            }
        return session_id, protocol

    def _jsonrpc_request(
        self,
        binding: dict[str, Any],
        method: str,
        params: dict[str, Any] | None = None,
    ) -> Any:
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        # 运行时解密 headers：binding 来自 app_config，headers 中存储的是加密 token
        from internal.service.tool_credential_encryptor import decrypt_headers

        decrypted_headers = decrypt_headers(binding.get("headers"))
        headers.update(_normalize_headers(decrypted_headers))

        # ADMIN-P5 MCP 动态身份注入：装配期（AdminAgentService 侧）在 binding
        # 副本中注入 `_principal_token`（JWT HS256），此处原样放入请求头。
        # 独立内部字段：不进 `headers` 列表（规避 decrypt_headers 抛错路径）、
        # 不参与 `_binding_hash`（hash 剥离）、不落库（仅运行时副本存在）。
        principal_token = binding.get("_principal_token")
        if principal_token:
            headers["X-Admin-Agent-Principal"] = str(principal_token)

        url = _normalize_text(binding.get("url"))
        payload: dict[str, Any] = {
            "jsonrpc": "2.0",
            "id": str(uuid4()),
            "method": method,
        }
        if params is not None:
            payload["params"] = params

        timeout = int(binding.get("timeout_seconds") or self.timeout_seconds)
        session_id = ""
        if self._is_http_binding(binding):
            session_id, protocol = self._ensure_http_session(binding, headers, url)
            if session_id:
                headers["Mcp-Session-Id"] = session_id
            if protocol:
                headers["MCP-Protocol-Version"] = protocol

        response = self._get_session().post(
            url,
            json=payload,
            headers=headers,
            timeout=timeout,
        )
        # 会话过期：服务端返回 400/404 且提示 session 时，重新握手并重试一次。
        status = int(getattr(response, "status_code", 200) or 200)
        if (
            session_id
            and status in (400, 404)
            and "session" in _normalize_text(getattr(response, "text", "")).lower()
        ):
            self._invalidate_http_session(binding)
            # initialize 不能带过期会话头，其余凭证头保留
            retry_headers = {
                key: value
                for key, value in headers.items()
                if key not in ("Mcp-Session-Id", "MCP-Protocol-Version")
            }
            session_id, protocol = self._ensure_http_session(
                binding, retry_headers, url, refresh=True
            )
            if session_id:
                headers["Mcp-Session-Id"] = session_id
            else:
                headers.pop("Mcp-Session-Id", None)
            if protocol:
                headers["MCP-Protocol-Version"] = protocol
            response = self._get_session().post(
                url,
                json=payload,
                headers=headers,
                timeout=timeout,
            )
        response.raise_for_status()

        decoded = _parse_json_payload(response.text)
        if isinstance(decoded, dict):
            if "error" in decoded and decoded["error"]:
                error = decoded["error"]
                message = ""
                if isinstance(error, dict):
                    message = _normalize_text(error.get("message"))
                if not message:
                    message = "MCP 请求失败"
                raise RuntimeError(message)
            if "result" in decoded:
                return decoded["result"]
            return decoded
        return decoded

    @staticmethod
    @lru_cache(maxsize=1)
    def _get_session() -> requests.Session:
        session = requests.Session()
        # MCP 远端服务应直接访问公网地址，不继承当前进程里可能存在的错误代理配置。
        session.trust_env = False
        return session
