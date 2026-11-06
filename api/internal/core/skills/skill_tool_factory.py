from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import Any
from uuid import uuid4

from langchain_core.tools import BaseTool, StructuredTool
from pydantic import Field, create_model

from internal.lib.tool_identity import make_tool_id
from .skill_executor import SkillExecutor

logger = logging.getLogger(__name__)


def _normalize_text(value: Any) -> str:
    return str(value or "").strip()


def _json_schema_type_to_python(schema: dict[str, Any]) -> Any:
    schema_type = str(schema.get("type") or "string").strip().lower()
    if schema_type == "string":
        return str
    if schema_type == "integer":
        return int
    if schema_type == "number":
        return float
    if schema_type == "boolean":
        return bool
    if schema_type == "array":
        return list[Any]
    if schema_type == "object":
        return dict[str, Any]
    return Any


@dataclass(slots=True)
class SkillToolFactory:
    """将技能包工具定义展开为 LangChain 工具。

    执行本身委托给**单一入口** `SkillExecutor`（按 `skill_exec` 的 active 后端
    选协议）；本类只负责「定义 → 工具」的展开与结果序列化，不再自己做
    「先试 SCF 再兜沙箱」的协议选择（那是重复的决策点）。
    """

    skill_executor: SkillExecutor

    def build_tools(
        self,
        package_payload: dict[str, Any],
        tool_definitions: list[dict[str, Any]] | None,
        runtime_context: dict[str, Any] | None = None,
    ) -> list[BaseTool]:
        if _normalize_text(package_payload.get("executor_type")).lower() != "scf":
            return []
        if not isinstance(tool_definitions, list) or not tool_definitions:
            return []

        tools: list[BaseTool] = []
        for tool_definition in tool_definitions:
            if not isinstance(tool_definition, dict):
                continue

            tool_name = _normalize_text(tool_definition.get("name"))
            if not tool_name:
                continue

            try:
                tool = self._build_single_tool(
                    package_payload=package_payload,
                    tool_definition=tool_definition,
                    runtime_context=runtime_context or {},
                )
                # 统一计费挂载：资源行 provider=skill:<source_key>；未配置价格时原样返回。
                account_id = (runtime_context or {}).get("account_id")
                if account_id:
                    from internal.service.tool_billing_wrapper import wrap_langchain_tool

                    source_key = str(
                        package_payload.get("source_key")
                        or package_payload.get("name")
                        or package_payload.get("skill_id")
                        or ""
                    )
                    tool = wrap_langchain_tool(
                        tool,
                        account_id=account_id,
                        provider_key=f"skill:{source_key}",
                        resource_kind="skill",
                        task_id=str((runtime_context or {}).get("task_id") or ""),
                    )
                tools.append(tool)
            except Exception as exc:
                logger.exception("构建技能工具失败，已跳过: %s", exc)

        return tools

    def _build_single_tool(
        self,
        *,
        package_payload: dict[str, Any],
        tool_definition: dict[str, Any],
        runtime_context: dict[str, Any],
    ) -> BaseTool:
        tool_name = _normalize_text(tool_definition.get("name"))
        tool_label = _normalize_text(tool_definition.get("label") or tool_definition.get("title") or tool_name)
        tool_description = _normalize_text(tool_definition.get("description"))
        entrypoint = _normalize_text(tool_definition.get("entrypoint") or tool_name) or tool_name
        input_schema = tool_definition.get("input_schema") or tool_definition.get("inputSchema") or {}
        if not isinstance(input_schema, dict):
            input_schema = {}

        args_schema = self._build_args_schema(input_schema)
        namespaced_tool_name = f"skill__{package_payload['source_key']}__{tool_name}"
        description = tool_description or f"{package_payload['label']} · {tool_label}"

        def tool_func(**kwargs: Any) -> str:
            execution_id = str(uuid4())
            execution_payload = {
                "execution_id": execution_id,
                "skill_id": package_payload["skill_id"],
                "source_key": package_payload["source_key"],
                "package_name": package_payload["name"],
                "package_label": package_payload["label"],
                "tool_name": tool_name,
                "entrypoint": entrypoint,
                "input": kwargs,
                "runtime_context": runtime_context,
                "tool_definition": {
                    "name": tool_name,
                    "label": tool_label,
                    "description": tool_description,
                    "entrypoint": entrypoint,
                },
                "bundle": package_payload.get("bundle") or {},
            }
            try:
                logger.info(
                    "技能工具开始执行: execution_id=%s skill_id=%s source_key=%s tool_name=%s entrypoint=%s",
                    execution_id,
                    package_payload["skill_id"],
                    package_payload["source_key"],
                    tool_name,
                    entrypoint,
                )
                # 协议选择由 SkillExecutor 按 active 后端完成（此处不再 try/fallback，
                # 避免「先试 HTTP 再兜 E2B」把决策散落到调用方、并吞掉原始错误）
                result = self.skill_executor.execute_skill(execution_payload)
            except Exception as exc:
                logger.exception("技能工具执行失败: execution_id=%s error=%s", execution_id, exc)
                return f"技能执行失败: {exc}"

            if isinstance(result, (dict, list)):
                return json.dumps(result, ensure_ascii=False, default=str)
            return str(result)

        return StructuredTool.from_function(
            func=tool_func,
            name=namespaced_tool_name,
            description=description,
            args_schema=args_schema,
            # 用户面进度用展示名（否则进度卡只显示泛化的「工具」）
            metadata={
                "display_label": f"{_normalize_text(package_payload.get('label'))} · {tool_label}",
                # 治理/统计/审批的唯一定位键（包粒度，与候选池 `skill:{package_id}` 一致）
                "tool_id": make_tool_id("skill", package_payload.get("skill_id") or ""),
            },
        )

    def _build_args_schema(self, input_schema: dict[str, Any]) -> type:
        properties = input_schema.get("properties") or {}
        required_fields = set(input_schema.get("required") or [])
        fields: dict[str, tuple[Any, Field]] = {}

        if isinstance(properties, dict):
            for prop_name, prop_schema in properties.items():
                if not isinstance(prop_schema, dict):
                    prop_schema = {}
                python_type = _json_schema_type_to_python(prop_schema)
                description = _normalize_text(prop_schema.get("description"))
                default = prop_schema.get("default", ...)
                if prop_name not in required_fields and default is ...:
                    fields[prop_name] = (
                        python_type | None,
                        Field(default=None, description=description),
                    )
                else:
                    fields[prop_name] = (
                        python_type,
                        Field(default=default, description=description),
                    )

        if not fields:
            return create_model(f"SkillToolArgs_{uuid4().hex}")

        return create_model(f"SkillToolArgs_{uuid4().hex}", **fields)
