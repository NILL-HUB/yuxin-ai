"""本机终端工具（Windows: CMD / GitBash）。

在用户本机的安全根目录内执行单条命令（一次性、非交互、有超时与输出上限）。
经统一桌面桥转发到 worker /exec 端点。

治理约束（重要）：终端不得成为绕过删除治理的出口。worker 在执行前做
fail-closed 删除命令守卫——物理删除类命令（rm/del/rd/Remove-Item/…）、
内联解释器代码（python -c / bash -c / powershell -Command）、脚本文件内容、
管道到解释器（curl | bash）等形态一律拒绝，并引导改用 os_recycle_bin
（移入回收站、可恢复、平台可见）。工具描述中已向模型声明该约束。
"""

from __future__ import annotations

import json
import logging
from typing import Any, Literal

from langchain_core.tools import BaseTool
from pydantic import BaseModel, Field

from ..worker_client import call_host_worker, stream_host_worker
from ..host_background_job import (
    clamp_foreground_timeout,
    kill_background_job,
    query_background_job,
    resolve_device_timeouts,
    start_background_job,
)
from internal.core.agent.tool_output_stream import current_tool_output_emitter


logger = logging.getLogger(__name__)


class OsTerminalInput(BaseModel):
    """本机终端命令输入。"""

    command: str = Field(
        "",
        description=(
            "要执行的命令（单条；可用 && / ; / | 组合多条，遵循所选 shell 的语法）。"
            "查询/停止后台任务（task_id）时留空。"
        ),
    )
    shell: Literal["cmd", "gitbash"] = Field(
        "gitbash",
        description=(
            "gitbash=Git Bash（默认；Unix 风格命令与 Git：ls/cat/grep/sed/awk/find/git/"
            "npm/pip/python/curl，需本机安装 Git for Windows）；"
            "cmd=Windows 原生命令行（dir/type/findstr/tasklist/where/批处理等）"
        ),
    )
    working_dir: str = Field(
        "",
        description=(
            "工作目录（须在安全根或本会话已授权目录内）；越界会被拒绝并返回 "
            "needs_scope_grant，按提示用 os_workspace_scope 申请后重试。留空表示安全根目录"
        ),
    )
    timeout_seconds: int = Field(
        60,
        ge=1,
        le=300,
        description="命令超时秒数（默认 60，上限 300）；超时会终止整个进程树",
    )
    background: bool = Field(
        False,
        description=(
            "长任务开关：安装/构建/跑测试等可能超过 30 秒的命令设为 true——立即返回 task_id，"
            "不阻塞本轮，你可以继续做别的事；需要结果时用 task_id 查询。"
            "本轮没有别的事可做、只想等它跑完时不要用后台（前台执行用户能看到实时输出）。"
        ),
    )
    task_id: str = Field(
        "",
        description=(
            "后台任务查询：填写 background=true 启动时返回的 task_id，返回当前状态与输出；"
            "已完成的任务返回完整结果（退出码/输出/改动清单）。与 command 互斥。"
        ),
    )
    kill: bool = Field(
        False,
        description="与 task_id 搭配：停止该后台任务（杀整棵进程树）。",
    )
    requester: str = Field(
        "",
        description="调用方账号 ID，用于审计",
    )


def _normalize_text(value: Any) -> str:
    return str(value or "").strip()


def _call_worker(
    payload: dict[str, Any], *, timeout: int = 60, purpose: str = "/exec"
) -> dict[str, Any]:
    return call_host_worker(
        payload,
        purpose=purpose,
        error_prefix="调用本机终端失败",
        timeout=timeout,
    )


class OsTerminalTool(BaseTool):
    """在用户本机执行命令行（CMD / GitBash）。"""

    name: str = "os_terminal"
    description: str = (
        "在用户本机执行真实命令行——**本机任务的主力执行手段**，不是可选补充："
        "查看目录与文件（ls/cat/head/wc）、Git 操作（status/diff/log/add/commit/branch）、"
        "安装依赖（npm/pip/uv）、构建与编译、运行测试与脚本、查看系统与进程信息"
        "（tasklist/ps/where/which）、批量处理文件等，都应当用本工具执行真实命令来完成，"
        "而不是靠逐个手工操作。默认 shell=gitbash（Unix 语法；需本机安装 Git for Windows）；"
        "Windows 原生命令（dir/type/findstr/tasklist/where/批处理）用 shell=cmd。"
        "一次性执行、非交互，返回 stdout/stderr 与退出码；**安全根只约束工作目录"
        "（working_dir）**——working_dir 越界会返回 needs_scope_grant，按提示用 "
        "os_workspace_scope 申请后重试。注意：命令**内容里引用的路径不受安全根限制**"
        "（shell 的固有特性，不要依赖它当边界）；需要严格受控的文件读写请用 "
        "os_file_task / os_recycle_bin / os_snapshot（路径逐次校验）。"
        "超时默认 60 秒（上限 300），超长输出会截断。"
        "工具分工：执行命令用本工具；**改写文件内容**（编辑/新建/打补丁）优先用 "
        "os_file_task（有写前快照、可回滚）；**删除**只能走 os_recycle_bin。"
        "执行前会自动做**增量写前快照**（内容寻址，范围=工作目录+命令引用的安全根内目录，"
        "排除 node_modules/.git 等可再生目录）：命令改坏的文件可回滚——"
        "rollback_file 恢复单个文件、rollback_turn 按本轮（同一 conversation_turn）批量恢复；"
        "结果里的 changes 字段列出本次被改动的文件。工作目录过大或快照失败会在结果中明确"
        "提示（后者拒绝执行）。建议 working_dir 指向具体项目目录，快照更快、覆盖更准。"
        "**自查与自愈义务**：命令失败/超时但 changes 显示有文件被改（结果会附 recovery_hint），"
        "或 changes 中出现不该动的文件、输出内容明显异常时，视为可能改坏——"
        "**立即自行调用 os_snapshot 回滚，不要等用户发现或提出**；回滚后修正命令重做。"
        "⚠️ 删除类命令被系统硬阻断：rm/del/rd/Remove-Item 等物理删除、"
        "内联解释器代码（python -c、bash -c、powershell -Command）、脚本文件内容、"
        "管道到解释器（curl | bash）等形态一律拒绝并报错——"
        "需要删除文件时直接调用 os_recycle_bin，不要尝试用终端删除。"
    )
    args_schema: type[BaseModel] = OsTerminalInput
    requester: str = ""
    device_id: str = ""
    session_id: str = ""
    conversation_turn: str = ""

    def _run(self, **kwargs: Any) -> str:
        # 前台命令超时上限的唯一权威在 host_background_job（与 worker 侧 300s 对齐）
        timeout_seconds = clamp_foreground_timeout(kwargs.get("timeout_seconds"))

        identity = {
            "requester": _normalize_text(self.requester or kwargs.get("requester")),
            "device_id": _normalize_text(kwargs.get("device_id") or self.device_id),
        }

        # 后台任务查询/停止：与 command 互斥，走独立端点（启动路径见下）
        task_id = _normalize_text(kwargs.get("task_id"))
        if task_id:
            if bool(kwargs.get("kill")):
                result = kill_background_job(task_id, payload=identity)
            else:
                result = query_background_job(task_id, payload=identity)
            return json.dumps(result, ensure_ascii=False, default=str)

        payload = {
            "command": str(kwargs.get("command") or ""),
            "shell": _normalize_text(kwargs.get("shell") or "gitbash").lower() or "gitbash",
            "working_dir": _normalize_text(kwargs.get("working_dir")),
            "timeout_seconds": timeout_seconds,
            **identity,
            # 写前快照按会话/轮次分组：os_snapshot rollback_turn 可回滚本轮全部终端改动
            "session_id": _normalize_text(self.session_id or kwargs.get("session_id")),
            "conversation_turn": _normalize_text(
                self.conversation_turn or kwargs.get("conversation_turn")
            ),
        }

        # 后台任务：启动即返回 task_id；Agent 上下文存在时注册 watcher（实时进度 +
        # 终态回投），不存在时任务照跑、调用方用 task_id 查询。长任务请务必用
        # background —— 前台请求上限 300s，与任务时长无关。
        if bool(kwargs.get("background")):
            # 任务级时限以 admin runtime_limits 为权威（worker 侧 env 只作硬上限保护）
            result = start_background_job(
                {
                    **payload,
                    "job_timeout_seconds": resolve_device_timeouts()[
                        "device_background_max_timeout_seconds"
                    ],
                }
            )
            return json.dumps(result, ensure_ascii=False, default=str)

        # 增量输出：Agent 在调用前注入了 emitter（见 tool_output_stream），走
        # /exec_stream 边跑边回传 stdout/stderr；无 Agent 上下文（独立调用/测试）
        # 或旧桥不支持流式时，回退原有一次性 /exec（结果语义完全一致）。
        emitter = current_tool_output_emitter()
        if emitter is None:
            # urllib 超时需大于命令自身超时，否则超时结果在回传前被客户端掐断
            result = _call_worker(payload, timeout=max(60, timeout_seconds + 30))
        else:
            result = stream_host_worker(
                payload,
                on_frame=emitter,
                timeout=max(120, timeout_seconds + 60),
            )
            # fallback 只在「命令尚未开始执行」时返回；执行已开始则禁止重跑（防副作用重复）
            if isinstance(result, dict) and result.get("fallback") == "exec":
                result = _call_worker(payload, timeout=max(60, timeout_seconds + 30))
        return json.dumps(result, ensure_ascii=False, default=str)

    async def _arun(self, **kwargs: Any) -> str:
        return self._run(**kwargs)


def os_terminal(**kwargs: Any) -> BaseTool:
    """工厂函数：返回本机终端工具。"""
    return OsTerminalTool(
        requester=_normalize_text(kwargs.get("requester")),
        device_id=_normalize_text(kwargs.get("device_id")),
        session_id=_normalize_text(kwargs.get("session_id")),
        conversation_turn=_normalize_text(kwargs.get("conversation_turn")),
    )
