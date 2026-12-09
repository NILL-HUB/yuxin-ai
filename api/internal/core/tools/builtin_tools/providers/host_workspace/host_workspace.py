"""会员常驻工作区工具（P1，2026-12-10）。

## 与一次性沙箱的分工（必须让模型看懂）

| 工具 | 生命周期 | 文件系统 | 适用 |
|---|---|---|---|
| `execute_code` / `skill_exec` | 任务结束即销毁 | 每次全新 | 跑一段代码、验证一段逻辑 |
| `browser_action` | 会话内持久（10 分钟空闲回收） | 无 | 网页操作 |
| **`host_workspace`** | **常驻（空闲 30 分钟休眠，卷永久）** | **`/work` 持久** | 下载→处理→上传、跨天继续、24 小时任务 |

模型选错工具的典型后果：用 `execute_code` 下载 500MB 数据集 → 任务结束丢失；
用 `host_workspace` 跑一次性计算 → 多花一次唤醒时间。所以 description 里把
边界写死。

## 动作

- `exec`：执行 shell 命令（工作目录 `/work`，可在命令里 `cd`）
- `write_file`：写文件（内容走 base64，避免 heredoc 引号地狱）
- `read_file`：读文本文件（默认前 2000 行 / 上限 100KB）
- `list_files`：列目录
- `status`：查看工作区状态（不触发唤醒）

## 会员校验在服务层

本工具**不做**会员判断，直接调 `AgentWorkspaceService`——后者是唯一权威
（非会员抛 `WorkspaceMembershipRequired`）。工具层再判一次会让两处口径分叉。

## 安全

命令在**隔离容器**内执行（生产 gVisor、只读根、cap-drop ALL），只能读写
该会员自己的 `/work` 卷。工具层不做 shell 解析或白名单——`sh -lc` 的语义
就是执行任意命令，这是 Manus 等产品的既定形态；边界由容器承担，不由字符串
过滤承担（字符串过滤永远能被绕过，反而给人虚假安全感）。
"""

from __future__ import annotations

import base64
import json
import logging
from typing import Any, Literal

from langchain_core.tools import BaseTool
from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)

#: write_file 的单次内容上限（解码后字节）。更大的文件应分片或用 exec 下载。
MAX_WRITE_BYTES = 200 * 1024
#: read_file 的单次输出上限（字节）
MAX_READ_BYTES = 100 * 1024


class HostWorkspaceInput(BaseModel):
    """常驻工作区操作输入。"""

    action: Literal["exec", "write_file", "read_file", "list_files", "status"] = Field(
        "exec",
        description=(
            "工作区操作：exec=执行 shell 命令；write_file=写文件（需 path+content）；"
            "read_file=读文本文件（需 path）；list_files=列目录（path 默认 /work）；"
            "status=查看工作区状态（不唤醒）"
        ),
    )
    command: str = Field("", description="要执行的命令（exec 必填），工作目录为 /work")
    path: str = Field(
        "",
        description="文件/目录路径（容器内绝对路径，如 /work/data.csv；write_file/read_file 必填）",
    )
    content: str = Field("", description="写入的文本内容（write_file 必填）")
    timeout_seconds: int = Field(
        60, ge=1, le=600, description="命令超时秒数（默认 60，最大 600）"
    )
    workdir: str = Field("", description="命令工作目录（默认 /work）")


class HostWorkspaceTool(BaseTool):
    """在会员的常驻 Linux 工作区里执行命令与文件操作。"""

    name: str = "host_workspace"
    description: str = (
        "在会员的**常驻 Linux 工作区**（持久文件系统 /work，无图形界面）里执行 shell 命令、"
        "读写文件。适用于：需要跨多步/跨天保留文件的串行任务（下载→解压→处理→上传）、"
        "用户关掉电脑后仍要继续的长任务、需要安装软件包并保留环境的工作。"
        "**不要**用它跑一次性的代码验证（那是 execute_code）；也不要指望它有图形界面。"
        "文件都在 /work 下，重启/休眠后仍在；pip install --user 与 npm i -g 会落到 /work，"
        "重启后仍可用。"
    )
    args_schema: type[BaseModel] = HostWorkspaceInput
    #: 由 build_builtin_tool 按装配点注入（不信任模型传参）
    account_id: str = ""
    #: 工具级预算：命令上限 600s + HTTP/唤醒缓冲。由 tool_runtime 读取，
    #: 走到 worker 线程池执行（同步 HTTP 调用不阻塞事件循环）。
    timeout_seconds: int = 660

    def _run(
        self,
        action: str = "exec",
        command: str = "",
        path: str = "",
        content: str = "",
        timeout_seconds: int = 60,
        workdir: str = "",
        **kwargs: Any,
    ) -> str:
        from internal.service.agent_workspace_service import (
            AgentWorkspaceService,
            WorkspaceDisabled,
            WorkspaceError,
            WorkspaceMembershipRequired,
        )

        service = AgentWorkspaceService()
        action = str(action or "exec").strip().lower()
        try:
            if action == "status":
                return _dump(service.status(self.account_id))
            if action == "exec":
                if not str(command or "").strip():
                    return _dump({"ok": False, "error": "exec 缺少 command"})
                result = service.exec(
                    self.account_id,
                    command=command,
                    timeout_seconds=timeout_seconds,
                    workdir=workdir,
                )
                return _dump(_normalize_exec(result))
            if action == "write_file":
                return self._write_file(service, path, content)
            if action == "read_file":
                return self._read_file(service, path)
            if action == "list_files":
                return self._list_files(service, path, timeout_seconds)
        except WorkspaceMembershipRequired as exc:
            return _dump(
                {
                    "ok": False,
                    "error": str(exc),
                    "error_code": "membership_required",
                    "hint": "如果用户不是会员，改用 execute_code 完成一次性任务",
                }
            )
        except WorkspaceDisabled as exc:
            return _dump({"ok": False, "error": str(exc), "error_code": "disabled"})
        except WorkspaceError as exc:
            return _dump({"ok": False, "error": str(exc), "error_code": "workspace_error"})
        except Exception as exc:  # noqa: BLE001 - 工具必须返回可读错误而不是抛栈
            logger.warning("host_workspace 执行失败", exc_info=True)
            return _dump({"ok": False, "error": f"工作区操作失败：{exc}"})
        return _dump({"ok": False, "error": f"未知动作：{action}"})

    async def _arun(self, **kwargs: Any) -> str:
        # 工具内部是同步 HTTP 调用；执行器统一在线程池里跑同步工具。
        return self._run(**kwargs)

    # ------------------------------------------------------------------
    def _write_file(self, service, path: str, content: str) -> str:
        path = _abs_path(path)
        if not path:
            return _dump({"ok": False, "error": "write_file 缺少 path"})
        raw = str(content or "").encode("utf-8")
        if len(raw) > MAX_WRITE_BYTES:
            return _dump(
                {
                    "ok": False,
                    "error": (
                        f"内容 {len(raw)} 字节超过单次上限 {MAX_WRITE_BYTES}；"
                        "大文件请分片写入或用 exec（curl/git）下载"
                    ),
                }
            )
        encoded = base64.b64encode(raw).decode("ascii")
        parent = path.rsplit("/", 1)[0] or "/work"
        result = service.exec(
            self.account_id,
            command=(
                f"mkdir -p {_sh(parent)} && "
                f"printf %s '{encoded}' | base64 -d > {_sh(path)} && wc -c < {_sh(path)}"
            ),
            timeout_seconds=60,
        )
        normalized = _normalize_exec(result)
        if normalized.get("exit_code") == 0:
            return _dump(
                {
                    "ok": True,
                    "path": path,
                    "bytes": len(raw),
                    "verify": normalized.get("stdout", "").strip(),
                }
            )
        return _dump({"ok": False, "path": path, **normalized})

    def _read_file(self, service, path: str) -> str:
        path = _abs_path(path)
        if not path:
            return _dump({"ok": False, "error": "read_file 缺少 path"})
        result = service.exec(
            self.account_id,
            command=f"head -c {MAX_READ_BYTES} {_sh(path)}",
            timeout_seconds=60,
        )
        normalized = _normalize_exec(result)
        if normalized.get("exit_code") != 0:
            return _dump({"ok": False, "path": path, **normalized})
        content = normalized.get("stdout", "")
        # 只读前 MAX_READ_BYTES 字节；读满即视为可能被截断（提示模型分段读）
        possibly_truncated = len(content.encode("utf-8")) >= MAX_READ_BYTES
        return _dump(
            {
                "ok": True,
                "path": path,
                "content": content,
                "possibly_truncated": possibly_truncated,
                "stderr": normalized.get("stderr", ""),
            }
        )

    def _list_files(self, service, path: str, timeout_seconds: int) -> str:
        target = _abs_path(path) or "/work"
        result = service.exec(
            self.account_id,
            command=f"ls -la {_sh(target)}",
            timeout_seconds=max(15, min(timeout_seconds, 120)),
        )
        normalized = _normalize_exec(result)
        if normalized.get("exit_code") != 0:
            return _dump({"ok": False, "path": target, **normalized})
        return _dump(
            {"ok": True, "path": target, "listing": normalized.get("stdout", "")}
        )


def _normalize_exec(result: dict) -> dict:
    """把 daemon 的 exec 结果转成「模型能直接判断成败」的形态。"""
    timed_out = bool(result.get("timed_out"))
    exit_code = result.get("exit_code")
    return {
        "ok": (not timed_out) and exit_code == 0,
        "exit_code": exit_code,
        "stdout": result.get("stdout", ""),
        "stderr": result.get("stderr", ""),
        "timed_out": timed_out,
        "truncated": bool(result.get("truncated")),
        "duration_ms": result.get("duration_ms"),
        "note": result.get("note", ""),
    }


def _dump(data: dict) -> str:
    return json.dumps(data, ensure_ascii=False, default=str)


def _abs_path(path: str) -> str:
    """只接受容器内绝对路径；相对路径视为非法（避免模型误写到 / 下）。"""
    text = str(path or "").strip()
    if not text:
        return ""
    if not text.startswith("/"):
        return ""
    if ".." in text.split("/"):
        return ""
    return text


def _sh(value: str) -> str:
    """单引号包裹 + 转义（路径来自模型，必须防注入到相邻命令）。"""
    return "'" + str(value).replace("'", "'\\''") + "'"


def host_workspace(**kwargs: Any) -> BaseTool:
    """工厂函数：返回常驻工作区工具。"""
    return HostWorkspaceTool(account_id=str(kwargs.get("account_id") or ""))
