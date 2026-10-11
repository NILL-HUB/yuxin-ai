"""编排层元工具：子代理执行中按需申请追加工具。

设计要点：
- 复用主链路唯一的工具选择入口（``OrchestratorService.build_tool_subset``）与
  治理（``RuntimeToolMountService``），不引入第二套选择/治理实现；
- 工具本身不接触工具清单，只把「能力描述」转交给注入的 provider；
- provider 返回新挂载的工具后，由调用方（``AgentTaskExecutor``）写回当前 Agent
  实例的 ``agent_config.tools``——``FunctionCallAgent._llm_node`` 每轮都会重读该
  列表，因此追加的工具在**本次执行的后续轮次**即生效。
"""
import logging
from typing import Callable

from langchain_core.tools import StructuredTool
from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)

REQUEST_MORE_TOOLS_NAME = "request_more_tools"

# provider 契约：(query, reason) -> 给模型看的说明文本。
# 工具追加动作由调用方（AgentTaskExecutor）负责写回 Agent 实例。
RequestMoreToolsProvider = Callable[[str, str], str]


class _RequestMoreToolsArgs(BaseModel):
    query: str = Field(description="描述你需要什么能力或工具，例如「查询企业工商信息」")
    reason: str = Field(default="", description="说明现有工具为什么不够用（可选）")


def build_request_more_tools_tool(provider: RequestMoreToolsProvider) -> StructuredTool:
    """构造 ``request_more_tools`` 元工具（闭包绑定注入的 provider）。"""

    def _run(query: str, reason: str = "") -> str:
        try:
            return provider(query, reason)
        except Exception:
            logger.warning("request_more_tools 申请追加工具失败", exc_info=True)
            return "申请追加工具失败，请继续用现有工具尽力完成，或说明缺少的能力。"

    return StructuredTool.from_function(
        func=_run,
        name=REQUEST_MORE_TOOLS_NAME,
        description=(
            "按能力描述检索平台工具目录，并把匹配到的工具挂载到本轮（后续轮次即可直接调用）。"
            "当需要的工具不在你当前的工具列表里时用它申请——例如「把内容导出成 Word」"
            "「查企业工商信息」「裁剪视频」。query 用**能力描述**而不是工具名；"
            "返回新挂载的工具清单（含用途），若平台没有对应能力会明确告知缺什么。"
            "已挂载的工具直接调用，不要用它替代正常调用。"
        ),
        args_schema=_RequestMoreToolsArgs,
    )
