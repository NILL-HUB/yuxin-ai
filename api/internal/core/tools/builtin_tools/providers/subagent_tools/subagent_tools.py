"""主代理对子代理的掌控工具（派单 / 催办 / 定向等待 / 列状态）。

四个工具严格对齐 ZCode 4.0 `session-control` 的语义（详见
`docs/superpowers/plans/2026-11-24-subagent-control-and-ui.md`）：

- ``spawn_subagent``：后台起一个子代理，**立即返回** subagent_id（不阻塞本轮）；
- ``send_to_subagent``：往子代理的消息队列投递（下一轮/检查点读取），
  返回 admission（已入队）——不代表已执行；
- ``wait_subagent``：定向等待一个或多个子代理进入终态（any/all、超时分档、
  timeout=0 只读快照）；
- ``list_subagents``：列出本父 run 下所有子代理的状态（谁在跑/谁卡住/谁完成）。

安全边界（对齐 ZCode）：模型只能给 subagent_id 与文本；身份/工具/LLM/父 run
全部来自运行时注入的 `SubagentHostContext`，模型无法伪造。
"""

from __future__ import annotations

import json
import logging
from typing import Any

from langchain_core.tools import BaseTool
from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)


def _host_or_error():
    from internal.core.agent.subagent_context import current_subagent_host

    host = current_subagent_host()
    if host is None or not host.is_usable():
        return None
    return host


def _service():
    from app.http.module import injector

    from internal.service.subagent_control_service import SubagentControlService

    try:
        return injector.get(SubagentControlService)
    except Exception:  # noqa: BLE001 - 未注册时退化为直接构造（无状态，Redis 全局）
        return SubagentControlService()


def _dump(payload: dict) -> str:
    return json.dumps(payload, ensure_ascii=False)


# ---------------------------------------------------------------------------
# spawn_subagent
# ---------------------------------------------------------------------------
class SpawnSubagentInput(BaseModel):
    prompt: str = Field(..., description="要派给子代理的完整任务描述（它看不到当前对话，必须自包含）")
    name: str = Field("", description="子代理显示名（短，用于卡片标题；留空取 prompt 前 24 字）")
    agent_id: str = Field("", description="可选：使用某个已配置 Agent 的身份与工具（留空用通用子代理）")


class SpawnSubagentTool(BaseTool):
    name: str = "spawn_subagent"
    description: str = (
        "派一个子代理在后台独立干活，立即返回 subagent_id（不阻塞你继续思考）。"
        "适用：可并行的独立子任务（互不依赖、各自能说清目标）。"
        "不适用：需要你亲自连续推理的任务、依赖下一步结果才能确定的活。"
        "派单后可用 wait_subagent 定向等待、send_to_subagent 补充指令、list_subagents 看状态。"
        "注意：子代理看不到当前对话上下文，prompt 必须自包含（目标/输入/输出要求）。"
    )
    args_schema: type[BaseModel] = SpawnSubagentInput
    account_id: str = ""

    def _run(self, prompt: str = "", name: str = "", agent_id: str = "", **kwargs: Any) -> str:
        host = _host_or_error()
        if host is None:
            return _dump({"ok": False, "error": "当前链路不支持派单（仅主对话支持子代理）"})
        try:
            result = _service().spawn(host, prompt=prompt, name=name, agent_id=agent_id)
        except Exception as exc:  # noqa: BLE001
            logger.warning("spawn_subagent 失败", exc_info=True)
            return _dump({"ok": False, "error": str(exc)[:500]})
        return _dump(result)


# ---------------------------------------------------------------------------
# send_to_subagent
# ---------------------------------------------------------------------------
class SendToSubagentInput(BaseModel):
    subagent_id: str = Field(..., description="目标子代理 id（spawn 或 list 返回）")
    message: str = Field(..., description="要补充/纠正的指令（进入子代理的下一轮或检查点）")


class SendToSubagentTool(BaseTool):
    name: str = "send_to_subagent"
    description: str = (
        "给正在运行的子代理投递补充指令（催办/纠正方向/补充约束）。"
        "消息进入它的下一轮或检查点读取；返回 accepted=True 只表示**已入队**，"
        "不表示它已经读到——需要确认执行可随后用 wait_subagent 或 list_subagents 观察。"
        "子代理已结束时无法投递（改用 spawn 重新派）。"
    )
    args_schema: type[BaseModel] = SendToSubagentInput
    account_id: str = ""

    def _run(self, subagent_id: str = "", message: str = "", **kwargs: Any) -> str:
        try:
            result = _service().send(subagent_id, message)
        except Exception as exc:  # noqa: BLE001
            logger.warning("send_to_subagent 失败", exc_info=True)
            return _dump({"ok": False, "error": str(exc)[:500]})
        return _dump(result)


# ---------------------------------------------------------------------------
# wait_subagent
# ---------------------------------------------------------------------------
class WaitSubagentInput(BaseModel):
    subagent_ids: list[str] = Field(..., description="要等待的子代理 id 列表（至少一个，不能重复）")
    mode: str = Field("all", description="all=全部到达终态才返回；any=任意一个到达即返回")
    timeout_ms: int = Field(
        0,
        description=(
            "等待上限（毫秒，0=只读当前快照立即返回，最大 300000）。"
            "轻任务建议 30000、常规任务 120000、视频/长任务 300000；留空按 30000。"
        ),
    )


class WaitSubagentTool(BaseTool):
    name: str = "wait_subagent"
    description: str = (
        "定向等待子代理进入终态（completed/interrupted/failed/needs_attention 任一即算终态）。"
        "mode=all 等全部、any 等任意一个；timeout_ms=0 只读当前状态（用于快速检查）。"
        "超时返回 timed_out=true 并附当前状态——此时子代理仍在跑，可继续做别的或稍后再等。"
        "不要用它做长时间轮询：单次等待有上限（300s），需要更长就分多次。"
    )
    args_schema: type[BaseModel] = WaitSubagentInput
    account_id: str = ""

    def _run(self, subagent_ids: list[str] | None = None, mode: str = "all", timeout_ms: int = 0, **kwargs: Any) -> str:
        ids = list(subagent_ids or [])
        if not ids:
            return _dump({"ok": False, "error": "subagent_ids 不能为空"})
        # timeout_ms=0 语义是「只读快照」，与缺省 30s 不同：这里显式传 0
        try:
            result = _service().wait(ids, mode=mode, timeout_ms=int(timeout_ms))
        except Exception as exc:  # noqa: BLE001
            logger.warning("wait_subagent 失败", exc_info=True)
            return _dump({"ok": False, "error": str(exc)[:500]})
        return _dump(result)


# ---------------------------------------------------------------------------
# list_subagents
# ---------------------------------------------------------------------------
class ListSubagentsInput(BaseModel):
    pass


class ListSubagentsTool(BaseTool):
    name: str = "list_subagents"
    description: str = (
        "列出本任务下所有子代理的当前状态（状态/耗时/摘要/attention）。"
        "用于：派单后确认谁在跑、谁卡住需要催办、谁已完成可汇总。"
    )
    args_schema: type[BaseModel] = ListSubagentsInput
    account_id: str = ""

    def _run(self, **kwargs: Any) -> str:
        host = _host_or_error()
        if host is None:
            return _dump({"ok": False, "error": "当前链路不支持子代理（仅主对话）"})
        try:
            items = _service().list(host.parent_run_id)
        except Exception as exc:  # noqa: BLE001
            logger.warning("list_subagents 失败", exc_info=True)
            return _dump({"ok": False, "error": str(exc)[:500]})
        return _dump({"ok": True, "count": len(items), "subagents": items})


# ---------------------------------------------------------------------------
# 工厂函数（BuiltinProviderManager 按「工具名 = 符号名」动态导入，见
# providers/builtin_provider_manager.py 的 Provider._provider_init）
# ---------------------------------------------------------------------------
def spawn_subagent(**kwargs: Any) -> BaseTool:
    return SpawnSubagentTool(**kwargs)


def send_to_subagent(**kwargs: Any) -> BaseTool:
    return SendToSubagentTool(**kwargs)


def wait_subagent(**kwargs: Any) -> BaseTool:
    return WaitSubagentTool(**kwargs)


def list_subagents(**kwargs: Any) -> BaseTool:
    return ListSubagentsTool(**kwargs)
