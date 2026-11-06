from dataclasses import dataclass
from typing import Any

from injector import inject

from internal.service.audit_log_service import AuditLogService


SENSITIVE_ARGUMENT_NAMES = {"api_key", "token", "password", "secret", "credential"}


@inject
@dataclass
class ToolInvocationAuditService:
    def build_payload(
        self,
        *,
        audit_context: dict[str, Any],
        account_id: str,
        agent_id: str,
        request_id: str,
        arguments: dict[str, Any],
        latency_ms: int,
        status: str,
        failure_reason: str,
    ) -> dict[str, Any]:
        return {
            "tool_id": str(audit_context.get("tool_id") or ""),
            "runtime_name": str(audit_context.get("runtime_name") or ""),
            "source_type": str(audit_context.get("source_type") or ""),
            "provider_id": str(audit_context.get("provider_id") or ""),
            "account_id": account_id,
            "agent_id": agent_id,
            "request_id": request_id,
            "input_summary": self._input_summary(arguments),
            "latency_ms": max(int(latency_ms), 0),
            "status": status,
            "failure_reason": failure_reason,
        }

    def persist(
        self,
        *,
        account_id: str,
        payload: dict[str, Any],
        resource_id: str = "",
        commit: bool = True,
    ) -> Any:
        service = AuditLogService()
        return service.record_for_tool_invocation(
            account_id=account_id,
            action="tool_invocation",
            resource_type="tool",
            resource_id=resource_id or payload.get("tool_id", ""),
            after_data=payload,
            commit=commit,
        )

    def record(
        self,
        *,
        account_id: str,
        tool_name: str,
        risk_level: str,
        input_data: dict[str, Any] | None = None,
        action: str,
        decision: str,
        failure_reason: str = "",
        resource_id: str = "",
        commit: bool = True,
        tool_id: str = "",
        runtime_name: str = "",
        source_type: str = "",
        latency_ms: int = 0,
    ) -> Any:
        # 与 tool_usage_daily 聚合契约对齐：聚合按 after_data['tool_id'] 分组、
        # 按 after_data['status'] 统计成功率。历史版本只写 tool_name/decision，
        # 导致每日统计恒为 0（表长期为空），此处补齐标准字段。
        normalized_decision = str(decision or "").strip().lower()
        status = (
            "success"
            if normalized_decision in {"approved", "allow", "allowed", "success", "ok", "completed"}
            else "failed"
        )
        after_data = {
            "account_id": str(account_id or ""),
            "tool_name": str(tool_name or ""),
            "tool_id": str(tool_id or tool_name or ""),
            "runtime_name": str(runtime_name or tool_name or ""),
            "source_type": str(source_type or "builtin"),
            "latency_ms": max(int(latency_ms or 0), 0),
            "risk_level": str(risk_level or ""),
            "input": self._input_summary(input_data or {}),
            "decision": str(decision or ""),
            "status": status,
            "failure_reason": str(failure_reason or ""),
            "action": str(action or ""),
        }
        service = AuditLogService()
        return service.record_for_tool_invocation(
            account_id=account_id,
            action=action,
            resource_type="tool",
            resource_id=resource_id or tool_name,
            after_data=after_data,
            commit=commit,
        )

    @staticmethod
    def _input_summary(arguments: dict[str, Any]) -> dict[str, list[str]]:
        keys = sorted(str(key) for key in arguments.keys())
        redacted_keys = [
            key
            for key in keys
            if any(fragment in key.lower() for fragment in SENSITIVE_ARGUMENT_NAMES)
        ]
        return {"keys": keys, "redacted_keys": redacted_keys}
