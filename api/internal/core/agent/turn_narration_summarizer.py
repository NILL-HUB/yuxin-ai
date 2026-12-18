"""异步思考摘要：把「本轮已完成的工具动作」压成一句第一人称旁白。

设计边界（与主回答/主链式严格解耦）：

- **不阻塞主流式**：独立线程池 + 独立 app context；主 Agent 的 LLM 回流不等待它。
- **按批触发**：``_tools_node`` 每批工具全部执行完后调用 ``schedule_turn_summary``；
  快照取**整轮动作台账**（不是只取触发它的那一个工具），因此同一批里的
  「工具调用 + 写文件」都会包含；后续批次会带全量台账再补一次，最新 revision 生效。
- **只在没有模型前言/推理时**触发：模型已经自己说了「让我先查一下」就不花这次调用；
  由调用方判断后决定是否 schedule。
- **有界输入**：只传用户问题、计划步骤、工具中文名/状态/结果摘要（各截断），
  不传完整系统提示词、原始 stdout、工具参数或隐藏 CoT。
- **乱序保护**：每批递增 ``revision``；前端只接受更高版本，先发后至的旧摘要不会覆盖新摘要。
"""
from __future__ import annotations

import json
import logging
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any, Callable

logger = logging.getLogger(__name__)

_SUMMARY_MAX_CHARS = 80
_ACTIONS_MAX_ITEMS = 8
_ACTION_SUMMARY_MAX_CHARS = 80
_QUERY_MAX_CHARS = 300
_PLAN_MAX_ITEMS = 6

_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="turn-narration")
_lock = threading.Lock()
_running: set[str] = set()
_pending: dict[str, "TurnSummaryRequest"] = {}


@dataclass
class TurnSummaryRequest:
    task_id: str
    event_id: str
    query: str
    plan_steps: list[str] = field(default_factory=list)
    actions: list[dict[str, Any]] = field(default_factory=list)
    revision: int = 0
    # 入口类别（ConversationProfile.entry_kind）：仅用户端助手注入人格表达层，
    # 应用运行时/调试保持中性旁白。
    entry_kind: str = "assistant_agent"
    publisher: Callable[[str, str, int], None] = field(default=lambda *_args: None)


def _sanitize(text: Any) -> str:
    value = str(text or "").strip()
    if not value:
        return ""
    value = re.sub(r"```.*?```", " ", value, flags=re.S)
    value = re.sub(r"`[^`]*`", " ", value)
    value = re.sub(r"\s+", " ", value).strip()
    return value[:_SUMMARY_MAX_CHARS]


def _facts(request: TurnSummaryRequest) -> dict[str, Any]:
    actions = []
    for item in (request.actions or [])[-_ACTIONS_MAX_ITEMS:]:
        if not isinstance(item, dict):
            continue
        actions.append(
            {
                "tool": str(item.get("tool_label") or "工具")[:40],
                "status": str(item.get("status") or "")[:16],
                "summary": _sanitize(item.get("summary"))[:_ACTION_SUMMARY_MAX_CHARS],
            }
        )
    return {
        "user_query": str(request.query or "")[:_QUERY_MAX_CHARS],
        "plan": [str(item)[:80] for item in (request.plan_steps or [])[:_PLAN_MAX_ITEMS]],
        "actions": actions,
    }


def _generate(request: TurnSummaryRequest) -> str:
    from langchain_core.messages import HumanMessage, SystemMessage

    from internal.core.agent.prompt_policy import narrator_system_prompt
    from internal.service.language_model_service import LanguageModelService
    from internal.service.system_prompt_library_service import SystemPromptLibraryService

    base_prompt = SystemPromptLibraryService().get_prompt_or_default(
        "thought_summary_system_prompt"
    )
    prompt = narrator_system_prompt(request.entry_kind, task_prompt=base_prompt)
    if not prompt:
        return ""
    llm = LanguageModelService.get_feature_model("thought_summary")
    result = llm.invoke(
        [
            SystemMessage(content=prompt),
            HumanMessage(content=json.dumps(_facts(request), ensure_ascii=False)),
        ]
    )
    return _sanitize(getattr(result, "content", result))


def _run(request: TurnSummaryRequest) -> None:
    from internal.lib.runtime_context import run_in_app_context

    try:
        text = run_in_app_context(_generate)(request)
        if text:
            request.publisher(request.task_id, text, request.revision)
    except Exception:
        logger.warning(
            "异步思考摘要失败（不影响主流程）task=%s", request.task_id, exc_info=True
        )
    finally:
        next_request = None
        with _lock:
            _running.discard(request.task_id)
            # 同一轮在摘要运行期间又有新批次：用最新快照再跑一次（旧结果已发布，
            # revision 较低，前端会保留新结果）。
            next_request = _pending.pop(request.task_id, None)
        if next_request is not None:
            _submit(next_request)


def _submit(request: TurnSummaryRequest) -> None:
    with _lock:
        if request.task_id in _running:
            _pending[request.task_id] = request
            return
        _running.add(request.task_id)
    try:
        from internal.service.model_failover_context import propagate_context

        _executor.submit(propagate_context(_run), request)
    except Exception:
        with _lock:
            _running.discard(request.task_id)
        logger.warning("异步思考摘要提交失败（不影响主流程）", exc_info=True)


def schedule_turn_summary(
    *,
    task_id: Any,
    event_id: Any,
    query: str,
    plan_steps: list[str] | None = None,
    actions: list[dict[str, Any]] | None = None,
    revision: int = 0,
    entry_kind: str = "assistant_agent",
    publisher: Callable[[str, str, int], None],
) -> None:
    """调度一次异步摘要；调用方应只在「本批没有模型前言/推理」时调用。"""
    if not actions:
        return
    request = TurnSummaryRequest(
        task_id=str(task_id or ""),
        event_id=str(event_id or ""),
        query=str(query or ""),
        plan_steps=list(plan_steps or []),
        actions=list(actions or []),
        revision=max(int(revision or 0), 1),
        entry_kind=str(entry_kind or "assistant_agent"),
        publisher=publisher,
    )
    _submit(request)
