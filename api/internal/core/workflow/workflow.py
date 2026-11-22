import logging
import re
import time
from datetime import date, datetime
from typing import Any, Optional, Iterator
from uuid import UUID

from pydantic import PrivateAttr, BaseModel, Field, create_model
from langchain_core.runnables import RunnableConfig
from langchain_core.runnables.utils import Input, Output
from langchain_core.tools import BaseTool

from .entities.node_entity import NodeType
from .entities.variable_entity import VARIABLE_TYPE_MAP
from internal.exception import FailException
from .entities.workflow_entity import WorkflowConfig
from .graph_engine import GraphEngine
from .real_node_executor import RealNodeExecutor
from .variable_pool import VariablePool

logger = logging.getLogger(__name__)


class WorkflowToolAdapter(BaseTool):
    """基于 GraphEngine 的工作流 LangChain 工具适配器。

    替代旧版基于 LangGraph 的 ``Workflow`` 类。对外仍为 ``BaseTool``，
    供 Agent 将已发布工作流作为工具调用；内部通过 ``GraphEngine`` +
    ``RealNodeExecutor`` 执行，统一编排引擎。

    与旧版 ``Workflow`` 的差异：
    - 不再依赖 LangGraph StateGraph/CompiledStateGraph
    - 执行走 GraphEngine 拓扑分层 + 同层并行
    - 条件分支由 GraphEngine 通过 if_else 节点输出 + 边的 source_handle 处理
    - stream 方法返回 GraphEngine 的事件流
    """

    _workflow_config: WorkflowConfig = PrivateAttr(None)

    def __init__(self, workflow_config: WorkflowConfig, **kwargs: Any) -> None:
        super().__init__(
            name=workflow_config.name,
            description=workflow_config.description,
            args_schema=self._build_args_schema(workflow_config),
            **kwargs,
        )
        self._workflow_config = workflow_config

    @classmethod
    def _build_args_schema(cls, workflow_config: WorkflowConfig) -> type[BaseModel]:
        """构建输入参数结构体（从 start 节点提取）。"""
        fields: dict[str, Any] = {}
        inputs = next(
            (node.inputs for node in workflow_config.nodes if node.node_type == NodeType.START.value),
            [],
        )
        for input_field in inputs:
            field_name = input_field.name
            field_type = VARIABLE_TYPE_MAP.get(input_field.type, str)
            field_required = input_field.required
            field_description = input_field.description
            if field_required:
                fields[field_name] = (field_type, Field(description=field_description))
            else:
                # 非必填必须给 default=None：只写 Optional[T] 而不给默认值，pydantic
                # 仍视为 required（历史缺陷：工作流工具的可选参数全部强制必填，
                # 模型每次调用都被迫填齐所有字段）。
                fields[field_name] = (
                    Optional[field_type],
                    Field(default=None, description=field_description),
                )
        return create_model("DynamicModel", **fields)

    def _build_engine(self, inputs: dict[str, Any]) -> GraphEngine:
        """构建 GraphEngine 实例。"""
        variable_pool = VariablePool()
        # 在应用上下文外（如测试）降级为 None
        try:
            from internal.context import current_app
            flask_app = current_app._get_current_object()
        except RuntimeError:
            flask_app = None

        executor = RealNodeExecutor(
            flask_app=flask_app,
            account_id=self._workflow_config.account_id,
        )
        return GraphEngine(
            workflow_config=self._workflow_config,
            variable_pool=variable_pool,
            node_executor=executor,
        )

    def _run(self, *args: Any, **kwargs: Any) -> Any:
        """同步执行工作流，返回 end 节点输出；记录组件调用（best-effort）。"""
        started = time.perf_counter()
        try:
            start_node = next(
                (
                    node
                    for node in self._workflow_config.nodes
                    if node.node_type == NodeType.START.value
                ),
                None,
            )
            if start_node is not None:
                self._validate_values(kwargs, start_node.inputs, "输入")
            engine = self._build_engine(kwargs)
            outputs: dict[str, Any] = {}
            finished: dict[str, Any] = {}
            for event in engine.execute(kwargs):
                if event.get("event") == "workflow_finished":
                    finished = event.get("data") or {}
            # 节点失败时引擎不会终止工作流（失败上游的下游被跳过），END 节点可能
            # 完全没执行——此时 `_extract_end_outputs` 会报「缺少字段 X」，把真正的
            # 失败原因（如 LLM 节点报错）掩盖掉（2026-11-20 组件实测踩中）。
            # 单权威：先按 workflow_finished 的 status/node_errors 给出可读失败原因。
            status = str(finished.get("status") or "")
            if status and status != "succeeded":
                node_errors = finished.get("node_errors") or []
                detail = "；".join(str(x) for x in node_errors) or str(finished.get("error") or "")
                raise FailException(
                    f"工作流执行失败（{status}）"
                    + (f"：{detail}" if detail else "")
                )
            outputs = self._extract_end_outputs(engine.variable_pool)
            self._record_call("succeeded", "", started)
            return outputs
        except Exception as exc:
            self._record_call(
                "failed", self._error_code_for_exception(exc), started
            )
            raise

    def _record_call(self, status: str, error_code: str, started: float) -> None:
        """记录一次组件调用；失败只记日志，绝不影响工作流执行。"""
        workflow_id = getattr(self._workflow_config, "workflow_id", None)
        if workflow_id is None:
            return
        try:
            from app.http.module import injector
            from internal.model.workflow_component_call import WorkflowComponentCall
            from pkg.sqlalchemy import SQLAlchemy

            db = injector.get(SQLAlchemy)
            db.session.add(
                WorkflowComponentCall(
                    workflow_id=workflow_id,
                    version=getattr(self._workflow_config, "version", None),
                    account_id=getattr(self._workflow_config, "account_id", None),
                    status=status,
                    error_code=error_code,
                    latency_ms=int((time.perf_counter() - started) * 1000),
                )
            )
            db.session.commit()
        except Exception:
            logger.debug("工作流组件调用记录写入失败", exc_info=True)
            try:
                db.session.rollback()
            except Exception:
                pass

    def stream(
        self,
        input: Input,
        config: Optional[RunnableConfig] = None,
        **kwargs: Optional[Any],
    ) -> Iterator[Output]:
        """流式执行工作流，yield GraphEngine 事件。"""
        if isinstance(input, dict):
            inputs = input
        else:
            inputs = {}
        engine = self._build_engine(inputs)
        for event in engine.execute(inputs):
            yield event

    def _extract_end_outputs(self, variable_pool: VariablePool) -> dict[str, Any]:
        """从 VariablePool 提取 end 节点输出，并按声明做业务级校验。"""
        end_node = next(
            (node for node in self._workflow_config.nodes if node.node_type == NodeType.END.value),
            None,
        )
        if end_node is None:
            return {}
        outputs = variable_pool.get_node_output(str(end_node.id))
        result = dict(outputs) if isinstance(outputs, dict) else {}
        if not result:
            # END 节点被跳过（上游失败）时 pool 里没有它的输出；直接给可读原因，
            # 不要落到「缺少字段 X」这种掩盖真实故障的提示。
            raise FailException(
                "工作流未产生输出：END 节点未执行（上游节点执行失败）"
            )
        self._validate_outputs(result, end_node)
        return result

    @classmethod
    def _validate_outputs(cls, outputs: dict[str, Any], end_node: Any) -> None:
        """按 end 节点声明校验输出：存在/必填/类型 + 业务语义规则（meta.validation）。"""
        cls._validate_values(outputs, getattr(end_node, "outputs", None) or [], "输出")

    @classmethod
    def _validate_values(
        cls, values: dict[str, Any], variables: list[Any], label: str
    ) -> None:
        """通用契约校验：存在、必填、类型与 meta.validation 业务规则。"""
        for variable in variables or []:
            name = str(getattr(variable, "name", "") or "").strip()
            if not name:
                continue
            required = bool(getattr(variable, "required", True))
            if name not in values:
                if required:
                    raise FailException(f"工作流{label}校验失败：缺少字段 {name}")
                continue
            value = values[name]
            if value is None:
                if required:
                    raise FailException(f"工作流{label}校验失败：必填{label} {name} 为空")
                continue
            expected = VARIABLE_TYPE_MAP.get(
                str(getattr(variable, "type", "") or ""), str
            )
            if expected is float and isinstance(value, int) and not isinstance(value, bool):
                pass
            elif expected is int and isinstance(value, bool):
                raise FailException(
                    f"工作流{label}校验失败：字段 {name} 期望 int，实际 boolean"
                )
            elif not isinstance(value, expected):
                raise FailException(
                    f"工作流{label}校验失败：字段 {name} 期望 {expected.__name__}，"
                    f"实际 {type(value).__name__}"
                )
            meta = getattr(variable, "meta", None) or {}
            rules = meta.get("validation") if isinstance(meta, dict) else {}
            if not isinstance(rules, dict):
                rules = {}
            if isinstance(value, str):
                allow_empty = bool(rules.get("allow_empty", not required))
                if not allow_empty and not value.strip():
                    raise FailException(
                        f"工作流{label}语义校验失败：字段 {name} 不能为空"
                    )
            if rules:
                cls._apply_semantic_rules(name, value, rules, label, required)

    @classmethod
    def _apply_semantic_rules(
        cls,
        name: str,
        value: Any,
        rules: dict[str, Any],
        label: str,
        required: bool,
    ) -> None:
        """业务语义规则（声明在变量 meta.validation 中）。

        支持：allow_empty / min_length / max_length / pattern / enum / min / max /
        format（date/datetime/email/url/uuid）。规则非法时忽略该条，不影响执行。
        """
        prefix = f"工作流{label}语义校验失败：字段 {name}"
        allowed = rules.get("enum")
        if isinstance(allowed, list) and allowed and value not in allowed:
            raise FailException(f"{prefix} 不在允许值 {allowed} 内")

        if isinstance(value, str):
            allow_empty = bool(rules.get("allow_empty", not required))
            if not allow_empty and not value.strip():
                raise FailException(f"{prefix} 不能为空")
            min_length = rules.get("min_length")
            if isinstance(min_length, int) and len(value) < min_length:
                raise FailException(f"{prefix} 长度不能小于 {min_length}")
            max_length = rules.get("max_length")
            if isinstance(max_length, int) and len(value) > max_length:
                raise FailException(f"{prefix} 长度不能超过 {max_length}")
            pattern = rules.get("pattern")
            if isinstance(pattern, str) and pattern:
                try:
                    if re.search(pattern, value) is None:
                        raise FailException(f"{prefix} 不匹配格式要求")
                except re.error:
                    pass
            fmt = str(rules.get("format") or "").strip().lower()
            if fmt:
                cls._validate_format(name, value, fmt, label)

        if isinstance(value, (int, float)) and not isinstance(value, bool):
            minimum = rules.get("min")
            if isinstance(minimum, (int, float)) and value < minimum:
                raise FailException(f"{prefix} 不能小于 {minimum}")
            maximum = rules.get("max")
            if isinstance(maximum, (int, float)) and value > maximum:
                raise FailException(f"{prefix} 不能大于 {maximum}")

    @staticmethod
    def _validate_format(name: str, value: str, fmt: str, label: str) -> None:
        prefix = f"工作流{label}语义校验失败：字段 {name}"
        try:
            if fmt == "date":
                date.fromisoformat(value)
            elif fmt == "datetime":
                datetime.fromisoformat(value)
            elif fmt == "email":
                if not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", value):
                    raise ValueError
            elif fmt == "url":
                if not re.match(r"^https?://[^\s]+$", value):
                    raise ValueError
            elif fmt == "uuid":
                UUID(value)
        except (ValueError, TypeError):
            raise FailException(f"{prefix} 不是合法的 {fmt}")

    @staticmethod
    def _error_code_for_exception(exc: Exception) -> str:
        if isinstance(exc, FailException):
            text = str(exc)
            if "输出语义校验失败" in text:
                return "output_semantic_failed"
            if "输出校验失败" in text:
                return "output_validation_failed"
            if "输入语义校验失败" in text:
                return "input_semantic_failed"
            if "输入校验失败" in text:
                return "input_validation_failed"
        return type(exc).__name__[:64]



