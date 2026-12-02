"""宿主机 OS 自动化 worker。

运行在真实 Windows/Linux 主机上，通过受保护的本机 HTTP 接口接收平台请求，
执行文件操作（读/搜/V4A 补丁）、回收站删除/恢复/清理、文件写前快照/回滚，
以及终端命令执行（Windows: CMD / GitBash），不依赖外部 CLI。

安全模型：
- 仅接受 Authorization: Bearer <OS_AUTOMATION_TOKEN> 的请求。
- /file 的 patch apply 直接执行（不要求用户逐次确认）：每次真实写文件前自动
  捕获写前快照，Agent 可经 /snapshot 端点或 os_snapshot 工具一键回滚；删除类
  补丁移入本机回收站（可恢复）。mode=preview 仍可做只读 dry-run 校验。
- 每次真实写文件（UPDATE/DELETE/MOVE）前先做内容快照（写前快照，fail-closed），
  Agent 可通过 /snapshot 端点或 os_snapshot 工具一键回滚。快照全存本机隐藏目录，
  默认留存 7 天后由 GC 清理。
- /exec 的终端命令在执行前经删除命令守卫（fail-closed）扫描：物理删除类命令
  （rm/del/rd/Remove-Item/…、含内联代码、脚本文件、管道到解释器等形态）一律拒绝
  并引导改用 os_recycle_bin——终端不得绕过"删除只进回收站"的治理。工作目录必须
  落在安全根内；子进程环境剥离 worker 自身 token；超时杀进程树、输出限长。
- /cleanup 的 C 盘清理为**永久删除**（清理的目的就是释放空间），但边界收紧到
  白名单根目录（临时/缓存/日志），并叠加时间阈值、保护扩展名、链接跳过与
  只报告分类（pagefile/WinSxS/DriverStore/Windows.old/.NET 映像不提供删除）；
  执行前必须 confirm=true，占用中的文件跳过而非强制解锁。
- 默认只监听本机回环地址（127.0.0.1）；若需容器/跨机访问，显式以
  `--host 0.0.0.0` 或 `OS_AUTOMATION_HOST` 覆盖，并必须配置强 token。
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import json
import locale
import logging
import os
import queue
import re
import shutil
import subprocess
import tempfile
import threading
import time
import traceback
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

logger = logging.getLogger("os_automation_worker")

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765
DEFAULT_SAFE_ROOT = ""
RECYCLE_DIR_NAME = ".yujianwo_recycle"
SNAPSHOT_DIR_NAME = ".yujianwo_snapshots"
SNAPSHOT_FILES_DIR_NAME = "files"
MANIFEST_FILENAME = "manifest.jsonl"
DEFAULT_RECYCLE_RETENTION_DAYS = 30
DEFAULT_SNAPSHOT_RETENTION_DAYS = 7
DEFAULT_SNAPSHOT_MAX_BYTES = 50 * 1024 * 1024

# 可重入锁：_delete_into_recycle 持有锁后调用 _append_recycle_manifest（内部再次加锁）
_recycle_lock = threading.RLock()
# 快照全局锁：保护快照 manifest 的追加/重写与快照文件写（内容寻址，幂等可重入）
_snapshot_lock = threading.RLock()
# 每路径锁：进程内按 resolved path 互斥“快照→写”与“回滚→写回”，避免并发写同一文件。
# 与 Hermes file_state 思路一致：快照与写落在同一临界区。
_file_locks: dict[str, threading.RLock] = {}
_file_locks_guard = threading.Lock()


def _file_path_lock(resolved_path: str) -> threading.RLock:
    """返回按规范化路径共享的可重入锁（进程内，防止并发写同一文件）。"""
    with _file_locks_guard:
        return _file_locks.setdefault(resolved_path, threading.RLock())


class _locked_paths:
    """按规范化路径排序获取一组可重入路径锁，退出上下文时逆序释放。

    用于把“写前快照 → 真实写”与“回滚读/写回”放进同一临界区，保证并发请求
    不会交错修改同一文件（借鉴 Hermes file_state 的每文件锁思路）。
    """

    def __init__(self, paths: list[str]) -> None:
        unique = sorted({p for p in paths if p})
        self._locks = [_file_path_lock(p) for p in unique]

    def __enter__(self) -> "_locked_paths":
        for lock in self._locks:
            lock.acquire()
        return self

    def __exit__(self, *_exc: Any) -> bool:
        for lock in reversed(self._locks):
            lock.release()
        return False


def _env(key: str, default: str = "") -> str:
    return str(os.environ.get(key, default) or "").strip()


def _env_int(key: str, default: int) -> int:
    """读取整数型环境变量；非法值回退默认（不让配置笔误拖垮 worker 启动）。"""
    raw = _env(key, "")
    if not raw:
        return default
    try:
        return int(float(raw))
    except (TypeError, ValueError):
        return default


def _resolve_safe_root(requested_root: str) -> str:
    """确定文件操作允许的根目录。

    安全规则：写操作只允许落在 safe_root 内；safe_root 来自
    OS_AUTOMATION_SAFE_ROOT 环境变量，缺省为当前用户主目录。
    请求方传入的 working_dir 必须位于 safe_root 之内。
    """
    safe_root = _env("OS_AUTOMATION_SAFE_ROOT", DEFAULT_SAFE_ROOT)
    if not safe_root:
        safe_root = str(Path.home())
    try:
        resolved = str(Path(safe_root).expanduser().resolve())
    except OSError:
        resolved = safe_root
    if not requested_root:
        return resolved
    try:
        requested = str(Path(requested_root).expanduser().resolve())
    except OSError:
        requested = requested_root
    if requested == resolved or requested.startswith(resolved + os.sep):
        return requested
    return resolved


def _is_path_within(root: str, candidate: str) -> bool:
    try:
        resolved = str(Path(candidate).expanduser().resolve())
    except OSError:
        return False
    return resolved == root or resolved.startswith(root + os.sep)


def _allowed_scope_roots(payload: dict[str, Any]) -> list[str]:
    """允许操作的根目录集合 = 静态安全根 + 会话授权根（payload.session_scopes）。

    会话授权根来自平台侧「用户批准的会话工作区」（见
    docs/superpowers/specs/2026-10-04-session-workspace-scope-design.md）：
    worker 信任 payload（平台为可信方、token 鉴权 + 本机回环），但只接受
    「绝对路径、真实存在、是目录」的条目，最多 16 个。
    """
    roots = [_resolve_safe_root(str(payload.get("safe_root") or "").strip())]
    scopes = payload.get("session_scopes")
    if not isinstance(scopes, list):
        return roots
    for entry in scopes[:16]:
        raw = str(entry or "").strip()
        if not raw:
            continue
        try:
            resolved = str(Path(raw).expanduser().resolve())
        except OSError:
            continue
        if not os.path.isabs(resolved) or not os.path.isdir(resolved):
            continue
        if resolved not in roots:
            roots.append(resolved)
    return roots


def _match_allowed_root(path: str, allowed_roots: list[str]) -> str | None:
    """返回包含 path 的允许根（无匹配返回 None）。"""
    for root in allowed_roots:
        if _is_path_within(root, path):
            return root
    return None


def _resolve_allowed_working_dir(
    requested: str, allowed_roots: list[str]
) -> tuple[str, dict[str, Any] | None]:
    """把请求的工作目录解析到允许根集合内。

    返回 (生效工作目录, 拒绝信息)：
    - 未指定 → 静态安全根（allowed_roots[0]）；
    - 命中某个允许根（含安全根）→ 请求目录自身；
    - 真实存在但不在允许集合内 → 回退安全根并返回 needs_scope_grant
      （Agent 应经 os_workspace_scope 请求用户授权后重试）；
    - 不存在（typo 等）→ 宽容回退安全根，附 missing_path 说明。
    """
    base = allowed_roots[0]
    raw = str(requested or "").strip()
    if not raw:
        return base, None
    try:
        resolved = str(Path(raw).expanduser().resolve())
    except OSError:
        resolved = raw
    if _match_allowed_root(resolved, allowed_roots):
        return resolved, None
    if os.path.exists(resolved):
        return base, {
            "needs_scope_grant": True,
            "requested_path": resolved,
            "message": (
                f"目录 {resolved} 不在当前会话的允许范围内（安全根与会话授权根之外）。"
                "如需在该目录操作，请先调用 os_workspace_scope 请求用户授权该目录"
                "（用户会收到授权确认），批准后重试本操作；不要改用电脑控制或绕过。"
            ),
        }
    return base, {
        "missing_path": resolved,
        "message": f"目录 {resolved} 不存在，已回退到默认根 {base}。",
    }


def _resolve_scope_context(
    payload: dict[str, Any],
) -> tuple[str, str, list[str], dict[str, Any] | None]:
    """解析会话作用域上下文，返回 (操作根, 工作目录, 允许根集合, 拒绝信息)。

    操作根 = 包含工作目录的允许根（安全根或会话授权根）——快照/回收站 manifest
    与路径校验以它为基点；工作目录 = 请求目录自身（在允许集合内时），否则回退
    操作根。拒绝信息为 needs_scope_grant 时，调用方用 _scope_denied_response
    转成结构化响应返回（不执行）。
    """
    allowed_roots = _allowed_scope_roots(payload)
    working_dir, denied = _resolve_allowed_working_dir(
        str(payload.get("working_dir") or "").strip(), allowed_roots
    )
    root = _match_allowed_root(working_dir, allowed_roots) or allowed_roots[0]
    return root, working_dir, allowed_roots, denied


def _root_for_path(path: str, working_dir: str, allowed_roots: list[str]) -> str:
    """路径所属的允许根（相对路径按 working_dir 解析）；无匹配时回退工作目录所在根。

    用于让 read/list/search 等"目标路径可能与工作目录不同根"的操作在会话授权
    范围内跨根工作（如 cwd 在安全根、读取某授权根内的文件）。
    """
    try:
        resolved = _normalize_resolved_path(path, working_dir)
    except OSError:
        resolved = path
    matched = _match_allowed_root(resolved, allowed_roots)
    if matched:
        return matched
    return _match_allowed_root(working_dir, allowed_roots) or allowed_roots[0]


def _scope_denied_response(denied: dict[str, Any] | None) -> dict[str, Any] | None:
    """needs_scope_grant 时构造统一的结构化拒绝响应（其余情况返回 None 继续执行）。"""
    if denied and denied.get("needs_scope_grant"):
        return {
            "ok": False,
            "needs_scope_grant": True,
            "path": denied.get("requested_path", ""),
            "error": denied.get("message", ""),
            "message": denied.get("message", ""),
        }
    return None


def _normalize_op_path(workdir: str, path: str) -> str:
    """V4A 补丁操作路径的规范形态（真实 apply 与 dry-run 共用）。

    与 _RootedFileOps 的语义一致：只展开 ~、相对路径拼接到 working_dir，
    不做 resolve —— 保留 .. 段，由后续 _is_path_within 统一 resolve 判定，
    保证真实 apply 与临时副本镜像对同一路径得到同一越界结论。
    """
    expanded = str(Path(path).expanduser())
    if not Path(expanded).is_absolute():
        expanded = str(Path(workdir) / expanded)
    return expanded


# ---------------------------------------------------------------------------
# 敏感路径读黑名单：os_file_task 免确认放开写删后，读取面由本黑名单兜底。
# 命中敏感路径（凭据/密钥/浏览器数据/回收站快照）的 read/search 直接拒绝，
# 借鉴 Hermes file_safety 思路：路径段/文件名命中即不可读，不读取任何内容。
# ---------------------------------------------------------------------------
# 路径任意层级命中即视为敏感的目录段（小写、含 .yujianwo 自管目录）
_SENSITIVE_READ_DIR_SEGMENTS: frozenset[str] = frozenset(
    {
        ".ssh",
        ".aws",
        ".azure",
        ".gcloud",
        ".gnupg",
        ".kube",
        ".docker",
        ".npm",
        ".m2",
        ".gradle",
        ".mozilla",
        "firefox",
        "google-chrome",
        "chromium",
        "microsoft-edge",
        "bravesoftware",
        "user data",
        "keychain",
        "vault",
        ".yujianwo_recycle",
        ".yujianwo_snapshots",
        "system volume information",
        "$recycle.bin",
    }
)
# 文件名（小写）命中即视为敏感：SSH/私钥、.env 密钥文件、浏览器凭据库等
_SENSITIVE_READ_FILE_NAMES: frozenset[str] = frozenset(
    {
        "id_rsa",
        "id_dsa",
        "id_ecdsa",
        "id_ed25519",
        "id_25519",
        "private_key.pem",
        "key.pem",
        "credentials",
        "credentials.json",
        "serviceaccount.json",
        "service-account.json",
        ".netrc",
        "_netrc",
        "logins.json",
        "key4.db",
        "cert9.db",
        "login data",
        "cookies",
        "web data",
    }
)


def _sensitive_read_hit(raw_path: str) -> str:
    """判定路径是否命中敏感读黑名单；未命中返回空字符串，命中返回说明。"""
    try:
        resolved = str(Path(raw_path).expanduser().resolve())
    except OSError:
        resolved = raw_path
    parts = [part for part in resolved.split(os.sep) if part]
    lowered = [part.lower() for part in parts]
    for part in lowered:
        if part in _SENSITIVE_READ_DIR_SEGMENTS:
            return f"路径命中敏感目录（{part}），凭据/密钥/系统数据不可读取"
    if not lowered:
        return ""
    filename = lowered[-1]
    if filename in _SENSITIVE_READ_FILE_NAMES:
        return f"路径命中敏感文件（{filename}），凭据/密钥/系统数据不可读取"
    if filename.startswith(".env") and not filename.startswith(".env.example") and not filename.startswith(".env.sample"):
        return "路径命中敏感文件（.env*），环境变量/密钥不可读取"
    if filename.endswith(".pem") or filename.endswith(".pfx") or filename.endswith(".p12"):
        return f"路径命中敏感文件（{filename}），私钥/证书密钥不可读取"
    return ""


def _sensitive_search_globs() -> list[str]:
    """rg 排除 glob：搜索内容时跳过敏感目录段与敏感文件名。"""
    globs: list[str] = []
    for segment in _SENSITIVE_READ_DIR_SEGMENTS:
        if segment in (".yujianwo_recycle", ".yujianwo_snapshots"):
            globs.append(f"!**/{segment}/**")
        else:
            globs.append(f"!**/{segment}/**")
            globs.append(f"!**/{segment}")
    for name in _SENSITIVE_READ_FILE_NAMES:
        globs.append(f"!**/{name}")
    globs.append("!**/.env")
    globs.append("!**/.env.*")
    return globs


def _file_list_dir(path: str, root: str, limit: int = 0) -> dict[str, Any]:
    """枚举目录内的直接子项（名称/类型/大小/修改时间），敏感项跳过。

    仅列一层（不做递归），便于 Agent 与用户逐级浏览；越界与敏感路径拒绝。
    """
    try:
        resolved = str(Path(path).expanduser().resolve()) if path else root
    except OSError:
        return {"ok": False, "error": f"路径无法解析: {path}"}
    if not _is_path_within(root, resolved):
        return {"ok": False, "error": f"目录越界（安全根 {root}）"}
    if not os.path.isdir(resolved):
        return {"ok": False, "error": "目标不是目录或不存在"}
    entries: list[dict[str, Any]] = []
    try:
        with os.scandir(resolved) as scan:
            for item in scan:
                if _sensitive_read_hit(item.path):
                    continue
                try:
                    stat = item.stat()
                except OSError:
                    continue
                entries.append(
                    {
                        "name": item.name,
                        "is_dir": item.is_dir(),
                        "size": stat.st_size,
                        "modified_at": int(stat.st_mtime),
                    }
                )
    except PermissionError as exc:
        return {"ok": False, "error": f"无权限访问: {exc}"}
    entries.sort(key=lambda entry: (not entry["is_dir"], str(entry["name"]).lower()))
    truncated = False
    if limit and limit > 0 and len(entries) > limit:
        entries = entries[:limit]
        truncated = True
    return {"ok": True, "path": resolved, "entries": entries, "truncated": truncated}


def _file_safe_read(path: str, root: str, offset: int = 0, limit: int = 0) -> dict[str, Any]:
    if not _is_path_within(root, path):
        return {"ok": False, "error": "路径超出允许目录", "path": path}
    sensitive = _sensitive_read_hit(path)
    if sensitive:
        return {"ok": False, "error": f"{sensitive}（读取已拒绝）", "path": path}
    target = Path(path)
    if not target.is_file():
        return {"ok": False, "error": "文件不存在", "path": path}
    try:
        content = target.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        try:
            content = target.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            return {"ok": False, "error": f"读取失败: {exc}", "path": path}
    except OSError as exc:
        return {"ok": False, "error": f"读取失败: {exc}", "path": path}

    # 分页：offset 为行号（0 基线），limit>0 时只返回该窗口的若干行。
    try:
        offset = max(int(offset or 0), 0)
    except (TypeError, ValueError):
        offset = 0
    try:
        limit = max(int(limit or 0), 0)
    except (TypeError, ValueError):
        limit = 0
    if offset > 0 or limit > 0:
        lines = content.splitlines()
        if offset >= len(lines):
            return {
                "ok": True,
                "path": str(target),
                "content": "",
                "truncated": False,
                "total_chars": len(content),
                "total_lines": len(lines),
                "offset": offset,
                "limit": limit,
            }
        window = lines[offset : offset + limit if limit else offset + 200]
        return {
            "ok": True,
            "path": str(target),
            "content": "\n".join(window),
            "truncated": len(window) < len(lines) - offset,
            "total_chars": len(content),
            "total_lines": len(lines),
            "offset": offset,
            "limit": limit,
            "read_lines": len(window),
        }

    max_chars = int(_env("OS_AUTOMATION_FILE_READ_MAX_CHARS", "100000"))
    truncated = len(content) > max_chars
    return {
        "ok": True,
        "path": str(target),
        "content": content[:max_chars],
        "truncated": truncated,
        "total_chars": len(content),
    }


def _file_search(pattern: str, root: str, working_dir: str, path: str = "") -> dict[str, Any]:
    """在允许目录内递归搜索文件与内容（对齐 Hermes search_files 的 rg 语义）。

    敏感路径不参与搜索：搜索目标自身命中黑名单时直接拒绝；普通目录内搜索时
    用 rg 排除 glob 跳过敏感目录段与敏感文件名（.ssh/.env/浏览器凭据等）。
    """
    scope = working_dir or root
    if path:
        candidate = str(Path(path).expanduser())
        if not Path(candidate).is_absolute():
            candidate = str(Path(scope) / candidate)
        if not _is_path_within(scope, candidate):
            return {"ok": False, "error": f"路径超出允许目录: {candidate}"}
        sensitive = _sensitive_read_hit(candidate)
        if sensitive:
            return {"ok": False, "error": f"{sensitive}（搜索已拒绝）", "path": candidate}
        if Path(candidate).is_file():
            scope = str(Path(candidate).parent)
        else:
            scope = candidate
    else:
        sensitive = _sensitive_read_hit(scope)
        if sensitive:
            return {"ok": False, "error": f"{sensitive}（搜索已拒绝）", "path": scope}
    if not _is_path_within(root, scope):
        return {"ok": False, "error": "搜索范围超出允许目录"}
    if not pattern:
        return {"ok": False, "error": "pattern 不能为空"}

    try:
        import subprocess

        cmd = ["rg", "--no-heading", "--line-number", "--color", "never"]
        if _env("OS_AUTOMATION_SEARCH_MAX_RESULTS", "100"):
            try:
                cmd += ["-m", str(max(int(_env("OS_AUTOMATION_SEARCH_MAX_RESULTS", "100")), 1))]
            except ValueError:
                pass
        cmd += [pattern, scope, "-g", "!.git/**", "-g", "!node_modules/**", "-g", "!__pycache__/**"]
        cmd += _sensitive_search_globs()
        result = subprocess.run(cmd, capture_output=True, timeout=30)
        output = result.stdout.decode("utf-8", errors="replace")
        lines = [line for line in output.splitlines() if line.strip()]
        return {
            "ok": True,
            "pattern": pattern,
            "scope": scope,
            "count": len(lines),
            "matches": lines,
        }
    except FileNotFoundError:
        return {
            "ok": False,
            "error": "宿主环境未安装 ripgrep（rg），请先安装后启用 search_files",
        }
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "搜索超时（30 秒）"}
    except Exception as exc:
        return {"ok": False, "error": f"搜索失败: {exc}"}


def _file_apply_patch(
    patch: str,
    root: str,
    working_dir: str,
    dry_run: bool = False,
    snapshot_meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """在宿主机执行 V4A 补丁，并验证所有目标路径都落在允许目录内。

    dry_run=True（preview）时把补丁整体模拟到临时副本目录上：ADD/UPDATE/
    DELETE/MOVE 全部操作逻辑复用 apply_v4a_operations，但读到的永远是副本
    状态、写的也是副本，delete 只是从副本移除（绝不真移入回收站）。返回结构
    与 apply 一致并附 dry_run 标记，真实文件不会被触碰。

    真实 apply 前对补丁将修改/删除/移动的已存在文件做写前快照（fail-closed：
    快照失败则拒绝本次 patch，保证“没有快照就没有修改”）。快照上下文
    （session_id/conversation_turn/source）经 snapshot_meta 传入。
    """
    try:
        from internal.core.agent.adapters.hermes.v4a_patch import (
            FileTextOps,
            parse_v4a_patch,
            apply_v4a_operations,
        )
    except Exception as exc:
        return {"ok": False, "error": f"补丁执行器不可用: {exc}"}

    operations, parse_error = parse_v4a_patch(patch)
    if parse_error:
        return {"ok": False, "error": parse_error}

    for op in operations:
        for candidate in (op.file_path, op.new_path if op.operation == "move" else None):
            if not candidate:
                continue
            if not _is_path_within(root, _normalize_op_path(working_dir, candidate)):
                return {"ok": False, "error": f"路径超出允许目录: {candidate}"}

    if dry_run:
        return _file_dry_run_patch(operations, root, working_dir)

    # 写前快照：对本次 patch 将触碰的已存在文件先捕获内容，失败则拒绝本次写。
    # 锁顺序：先取路径锁（快照与写落在同一临界区），manifest 追加只在各自函数
    # 内短持 _snapshot_lock；回滚路径同样先取路径锁，避免与写交错/死锁。
    meta = snapshot_meta or {}
    try:
        touched = [
            str(Path(_normalize_op_path(working_dir, raw)).expanduser().resolve())
            for op in operations
            for raw in (op.file_path, op.new_path if op.operation == "move" else None)
            if raw
        ]
    except OSError:
        touched = []
    with _locked_paths(touched):
        try:
            _snap_entries, snap_skipped = _snapshot_entries_before_patch(
                operations,
                root,
                working_dir,
                source=str(meta.get("source") or "os_file_task"),
                session_id=str(meta.get("session_id") or ""),
                conversation_turn=str(meta.get("conversation_turn") or ""),
            )
        except OSError as exc:
            return {"ok": False, "error": f"写前快照失败，已拒绝本次修改: {exc}"}

        class _RootedFileOps(FileTextOps):
            def __init__(self, root: str, workdir: str) -> None:
                self.root = root
                self.workdir = workdir

            def _resolve(self, path: str) -> str:
                return _normalize_op_path(self.workdir, path)

            def read_text(self, path: str) -> str | None:
                resolved = self._resolve(path)
                if not _is_path_within(self.root, resolved):
                    return None
                return super().read_text(resolved)

            def write_text(self, path: str, content: str) -> None:
                resolved = self._resolve(path)
                if not _is_path_within(self.root, resolved):
                    raise PermissionError(f"路径超出允许目录: {resolved}")
                super().write_text(resolved, content)

            def delete_file(self, path: str) -> None:
                resolved = self._resolve(path)
                if not _is_path_within(self.root, resolved):
                    raise PermissionError(f"路径超出允许目录: {resolved}")
                # 安全删除：移入本机回收站而非物理删除，保证可恢复
                moved = _delete_into_recycle(resolved, self.root, reason="V4A Delete File")
                if moved is None:
                    raise OSError(f"删除文件失败（移入回收站失败）: {resolved}")

            def move_file(self, path: str, new_path: str) -> None:
                resolved = self._resolve(path)
                resolved_new = self._resolve(new_path)
                if not _is_path_within(self.root, resolved) or not _is_path_within(
                    self.root, resolved_new
                ):
                    raise PermissionError(f"路径超出允许目录: {resolved} -> {resolved_new}")
                super().move_file(resolved, resolved_new)

            def exists(self, path: str) -> bool:
                resolved = self._resolve(path)
                return super().exists(resolved)

        warnings: list[str] = []
        for skipped in snap_skipped:
            if skipped.get("reason") == "too_large":
                warnings.append(
                    f"跳过超大文件快照（{skipped.get('size')} 字节，上限 "
                    f"{skipped.get('max_bytes')}）: {skipped.get('path')}"
                )
        results: list[str] = []
        try:
            results = apply_v4a_operations(operations, _RootedFileOps(root, working_dir))
        except PermissionError as exc:
            return {"ok": False, "error": str(exc), "results": results, "warnings": warnings}
        except Exception as exc:
            return {"ok": False, "error": f"补丁应用失败: {exc}", "warnings": warnings}
        errors = [r for r in results if r.startswith("ERROR:")]
        response: dict[str, Any] = {"ok": not errors, "results": results, "errors": errors}
        if warnings:
            response["warnings"] = warnings
        if _snap_entries:
            response["snapshot_batch_id"] = _snap_entries[0].get("batch_id")
        return response


def _file_dry_run_patch(
    operations: list[Any],
    root: str,
    working_dir: str,
) -> dict[str, Any]:
    """在临时副本目录上模拟整个 V4A 补丁，验证可应用性且不触碰真实文件。

    把补丁涉及的源文件用 shutil.copy2 复制进临时副本树，然后对副本运行
    与真实 apply 完全相同的逻辑：UPDATE 读副本内容、ADD/UPDATE/MOVE 写副本、
    DELETE 删除副本。delete 不调用 _delete_into_recycle，因此回收站清单与
    真实文件均保持不变；临时副本在函数返回后自动清理。
    """
    try:
        from internal.core.agent.adapters.hermes.v4a_patch import (
            FileTextOps,
            apply_v4a_operations,
        )
    except Exception as exc:
        return {"ok": False, "error": f"补丁执行器不可用: {exc}"}

    mirror_root = Path(root)
    operations = list(operations)
    normalized: list[tuple[str, str]] = []
    for op in operations:
        for field in ("file_path", "new_path") if op.operation == "move" else ("file_path",):
            value = str(getattr(op, field) or "").strip()
            if not value:
                continue
            resolved = str(Path(_normalize_op_path(working_dir, value)).expanduser().resolve())
            if not _is_path_within(root, resolved):
                return {"ok": False, "error": f"路径超出允许目录: {value}", "dry_run": True}
            normalized.append((value, resolved))

    with tempfile.TemporaryDirectory(prefix="os_worker_dry_run_") as scratch:
        scratch_path = Path(scratch)

        def mirrored(real_path: str) -> str:
            resolved = str(Path(real_path).expanduser().resolve())
            relative = Path(resolved).relative_to(mirror_root)
            return str(scratch_path / relative)

        for value, resolved in sorted(normalized, key=lambda item: item[1]):
            source = Path(resolved)
            if not source.is_file():
                continue
            copy_target = Path(mirrored(resolved))
            try:
                copy_target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(str(source), str(copy_target))
            except OSError:
                continue

        class _SandboxFileOps(FileTextOps):
            def __init__(self, mirror: str, workdir: str, mirror_root: Path) -> None:
                self.mirror = mirror
                self.workdir = workdir
                self.mirror_root = mirror_root

            def _remap(self, path: str) -> str:
                resolved = str(Path(_normalize_op_path(self.workdir, path)).expanduser().resolve())
                if not _is_path_within(str(self.mirror_root), resolved):
                    raise PermissionError(f"路径超出允许目录: {path}")
                relative = Path(resolved).relative_to(self.mirror_root)
                return str(Path(self.mirror) / relative)

            def read_text(self, path: str) -> str | None:
                try:
                    return super().read_text(self._remap(path))
                except PermissionError:
                    return None

            def write_text(self, path: str, content: str) -> None:
                super().write_text(self._remap(path), content)

            def delete_file(self, path: str) -> None:
                target = Path(self._remap(path))
                if target.is_file():
                    target.unlink()

            def move_file(self, path: str, new_path: str) -> None:
                super().move_file(self._remap(path), self._remap(new_path))

            def exists(self, path: str) -> bool:
                try:
                    return Path(self._remap(path)).is_file()
                except PermissionError:
                    return False

        results: list[str] = []
        try:
            results = apply_v4a_operations(
                operations, _SandboxFileOps(str(scratch), working_dir, mirror_root)
            )
        except PermissionError as exc:
            return {"ok": False, "error": str(exc), "results": results, "dry_run": True}
        except Exception as exc:
            return {"ok": False, "error": f"补丁应用失败: {exc}", "dry_run": True}

    errors = [r for r in results if r.startswith("ERROR:")]
    return {
        "ok": not errors,
        "results": results,
        "errors": errors,
        "dry_run": True,
    }


def _file_operation(payload: dict[str, Any]) -> dict[str, Any]:
    """执行文件操作：read/search 只读；patch 分 preview 与 apply。

    preview 为只读 dry-run：在临时副本上模拟补丁校验可应用性与影响范围，
    不修改/删除任何真实文件、不写回收站清单（可用于变更前的预检查）。
    apply 直接执行真实修改——每次写文件前自动捕获写前快照（快照失败拒绝
    本次写），删除类操作移入本机回收站；改错可经 /snapshot 或 os_snapshot
    回滚，因此不再要求 approval_token 逐次确认。
    """
    op = str(payload.get("op") or "").strip().lower()
    root, working_dir, allowed_roots, denied = _resolve_scope_context(payload)
    denied_response = _scope_denied_response(denied)
    if denied_response:
        return denied_response

    if op == "read":
        path = str(payload.get("path") or "").strip()
        if not path:
            return {"ok": False, "error": "path 不能为空"}
        result = _file_safe_read(
            path,
            _root_for_path(path, working_dir, allowed_roots),
            offset=payload.get("offset", 0),
            limit=payload.get("limit", 0),
        )
        return result

    if op == "list":
        path = str(payload.get("path") or "").strip() or working_dir
        result = _file_list_dir(
            path,
            _root_for_path(path, working_dir, allowed_roots),
            limit=int(payload.get("limit") or 0),
        )
        return result

    if op == "search":
        pattern = str(payload.get("pattern") or "").strip()
        path = str(payload.get("path") or "").strip()
        result = _file_search(
            pattern,
            _root_for_path(path or working_dir, working_dir, allowed_roots),
            working_dir,
            path=path,
        )
        return result

    if op == "patch":
        mode = str(payload.get("mode") or "preview").strip().lower()
        patch = str(payload.get("patch") or "").strip()
        if not patch:
            return {"ok": False, "error": "patch 不能为空"}
        if mode == "apply":
            # 写前快照已兜底（改错可回滚、删除入回收站可恢复）：apply 直接执行，
            # 不再要求用户逐次确认/approval_token。root（安全根）作为路径校验与
            # 快照存储的基点，working_dir 仅作操作基准：两者都归一 resolve 后，
            # root 总为 working_dir 的祖先，快照目录落在 <root>/.yujianwo_snapshots，
            # 与回滚侧 _resolve_safe_root 读取 manifest 的基点一致。
            result = _file_apply_patch(
                patch,
                root,
                working_dir,
                snapshot_meta={
                    "source": "os_file_task",
                    "session_id": str(payload.get("session_id") or "").strip(),
                    "conversation_turn": str(payload.get("conversation_turn") or "").strip(),
                },
            )
            return result
        if mode == "preview":
            # 只读 dry-run：在临时副本上模拟补丁，只做路径/格式/可应用性校验并返回
            # 影响结果；不修改真实文件、不删除文件、不移入回收站（B1 回归）。
            validation = _file_apply_patch(
                patch, root, working_dir, dry_run=True
            )
            if not validation.get("ok"):
                return validation
            return {
                "ok": True,
                "mode": "preview",
                "validation": validation,
            }
        return {"ok": False, "error": "mode 必须为 preview 或 apply"}

    return {"ok": False, "error": "op 必须为 read、list、search 或 patch"}


def _detect_lan_ip() -> str:
    """探测本机非回环 IPv4 地址（UDP connect 不真正发包）。

    优先取默认路由出网 IP；失败时回退主机名解析的第一个非回环地址。
    """
    try:
        import socket

        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.settimeout(1)
            sock.connect(("8.8.8.8", 80))
            ip = sock.getsockname()[0]
            if ip and not ip.startswith("127."):
                return ip
        finally:
            sock.close()
    except Exception:
        pass
    try:
        import socket

        for ip in socket.gethostbyname_ex(socket.gethostname())[2]:
            if ip and not ip.startswith("127."):
                return ip
    except Exception:
        pass
    return ""


def _device_info() -> dict[str, str]:
    """返回当前设备信息：名称取系统用户名，IP 取本机出网地址。

    支持 OS_AUTOMATION_DEVICE_IP / OS_AUTOMATION_DEVICE_NAME 环境变量覆盖
    （容器 / 多网卡环境下自动探测可能不准确）。
    """
    name = _env("OS_AUTOMATION_DEVICE_NAME")
    if not name:
        try:
            import getpass

            name = getpass.getuser()
        except Exception:
            name = ""
    if not name:
        name = _env("USERNAME") or _env("USER") or ""
    ip = _env("OS_AUTOMATION_DEVICE_IP") or _detect_lan_ip()
    return {"ip": ip, "name": name}


def _recycle_root(safe_root: str) -> Path:
    return Path(safe_root) / RECYCLE_DIR_NAME


def _recycle_manifest_path(safe_root: str) -> Path:
    root = _recycle_root(safe_root)
    root.mkdir(parents=True, exist_ok=True)
    return root / MANIFEST_FILENAME


def _read_recycle_manifest(safe_root: str) -> list[dict[str, Any]]:
    manifest_path = _recycle_manifest_path(safe_root)
    if not manifest_path.is_file():
        return []
    entries: list[dict[str, Any]] = []
    try:
        for line in manifest_path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                entries.append(json.loads(line))
            except ValueError:
                continue
    except OSError:
        return []
    return entries


def _append_recycle_manifest(safe_root: str, entry: dict[str, Any]) -> None:
    manifest_path = _recycle_manifest_path(safe_root)
    with _recycle_lock:
        with manifest_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry, ensure_ascii=False) + "\n")


def _rewrite_recycle_manifest(safe_root: str, entries: list[dict[str, Any]]) -> None:
    manifest_path = _recycle_manifest_path(safe_root)
    with _recycle_lock:
        manifest_path.write_text(
            "".join(json.dumps(entry, ensure_ascii=False) + "\n" for entry in entries),
            encoding="utf-8",
        )


def _path_size(path: Path) -> int:
    if path.is_file():
        try:
            return path.stat().st_size
        except OSError:
            return 0
    total = 0
    for child in path.rglob("*"):
        try:
            if child.is_file():
                total += child.stat().st_size
        except OSError:
            continue
    return total


def _safe_delete(payload: dict[str, Any]) -> dict[str, Any]:
    """把本机文件/目录移入回收站并记录清单，不执行物理删除。

    每个目标文件进**其所属允许根**（安全根或会话授权根）下的回收站——
    一次批量删除可跨多个已授权目录，各自可独立恢复。
    """
    root, working_dir, allowed_roots, denied = _resolve_scope_context(payload)
    denied_response = _scope_denied_response(denied)
    if denied_response:
        return denied_response
    recycle = _recycle_root(root)
    paths = payload.get("paths") or []
    if not isinstance(paths, list) or not paths:
        return {"ok": False, "error": "paths 不能为空"}
    task_id = str(payload.get("task_id") or "").strip()
    reason = str(payload.get("reason") or "").strip()
    retention_days = max(int(payload.get("retention_days") or DEFAULT_RECYCLE_RETENTION_DAYS), 1)

    entries: list[dict[str, Any]] = []
    errors: list[str] = []
    for raw in paths:
        raw_path = str(raw or "").strip()
        if not raw_path:
            continue
        entry = _delete_into_recycle(
            raw_path,
            _root_for_path(raw_path, working_dir, allowed_roots),
            reason=reason,
            task_id=task_id,
            retention_days=retention_days,
        )
        if entry is None:
            errors.append(f"无法删除: {raw_path}")
        else:
            entries.append(entry)
    return {"ok": not errors, "entries": entries, "errors": errors, "recycle_root": str(recycle)}


def _delete_into_recycle(
    raw_path: str,
    root: str,
    *,
    reason: str = "",
    task_id: str = "",
    retention_days: int = DEFAULT_RECYCLE_RETENTION_DAYS,
) -> dict[str, Any] | None:
    """把单个文件/目录移入本机回收站并追加清单，返回清单条目；失败返回 None。

    供 os_recycle_bin delete 与 V4A Delete File 共用，保证删除可恢复。
    """
    root_path = Path(root)
    recycle = _recycle_root(root)
    try:
        resolved = Path(raw_path).expanduser().resolve()
    except OSError:
        return None
    if not _is_path_within(root, str(resolved)) or str(resolved).startswith(str(recycle) + os.sep):
        return None
    if not resolved.exists():
        return None
    try:
        relative = resolved.relative_to(root_path)
    except ValueError:
        return None
    with _recycle_lock:
        dest = recycle / relative
        dest.parent.mkdir(parents=True, exist_ok=True)
        entry_id = uuid.uuid4().hex
        entry = {
            "entry_id": entry_id,
            "original_path": str(resolved),
            "relative_path": str(relative),
            "moved_to": str(dest),
            "recycle_root": str(recycle),
            "safe_root": root,
            "size": _path_size(resolved),
            "is_dir": resolved.is_dir(),
            "deleted_at": time.time(),
            "retention_days": retention_days,
            "expire_at": time.time() + retention_days * 86400,
            "task_id": task_id,
            "reason": reason,
            "device_info": _device_info(),
            "restored": False,
        }
        shutil.move(str(resolved), str(dest))
        _append_recycle_manifest(root, entry)
    return entry


def _list_recycle(payload: dict[str, Any]) -> dict[str, Any]:
    root, _working_dir, _allowed_roots, denied = _resolve_scope_context(payload)
    denied_response = _scope_denied_response(denied)
    if denied_response:
        return denied_response
    entries = _read_recycle_manifest(root)
    keyword = str(payload.get("keyword") or "").strip().lower()
    task_id = str(payload.get("task_id") or "").strip()
    only_restorable = bool(payload.get("only_restorable", True))
    result = []
    for entry in entries:
        if only_restorable and entry.get("restored"):
            continue
        if task_id and entry.get("task_id") != task_id:
            continue
        if keyword:
            haystack = f"{entry.get('original_path', '')} {entry.get('reason', '')} {entry.get('task_id', '')}".lower()
            if keyword not in haystack:
                continue
        result.append(entry)
    return {"ok": True, "entries": result, "count": len(result)}


def _restore_single_recycle_entry(
    entry: dict[str, Any],
    root: str,
    entries: list[dict[str, Any]],
    *,
    target_path: str = "",
) -> tuple[bool, dict[str, Any], str]:
    """恢复单个回收站条目。返回 (ok, entry_or_error, restored_path)。

    target_path 非空时把文件恢复到自选目标路径（仍须位于安全根目录内）。
    """
    moved_to = Path(str(entry["moved_to"]))
    if not moved_to.exists():
        return False, {"entry_id": entry.get("entry_id"), "error": f"回收站文件缺失: {moved_to}"}, ""
    if target_path.strip():
        destination = Path(target_path.strip()).expanduser().resolve()
    else:
        destination = Path(str(entry["original_path"])).expanduser().resolve()
    if not _is_path_within(root, str(destination)):
        return False, {"entry_id": entry.get("entry_id"), "error": "恢复目标超出允许目录"}, ""
    if destination.exists():
        suffix = f".restored-{uuid.uuid4().hex[:8]}"
        destination = destination.with_name(destination.name + suffix)
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(moved_to), str(destination))
    entry["restored"] = True
    entry["restored_at"] = time.time()
    entry["restored_to"] = str(destination)
    return True, entry, str(destination)


def _restore_recycle(payload: dict[str, Any]) -> dict[str, Any]:
    root, _working_dir, _allowed_roots, denied = _resolve_scope_context(payload)
    denied_response = _scope_denied_response(denied)
    if denied_response:
        return denied_response
    entry_id = str(payload.get("entry_id") or "").strip()
    original_path = str(payload.get("path") or "").strip()
    task_id_filter = str(payload.get("task_id") or "").strip()
    target_path = str(payload.get("target_path") or "").strip()
    check_device = bool(payload.get("check_device"))
    confirm_device_mismatch = bool(payload.get("confirm_device_mismatch"))
    entries = _read_recycle_manifest(root)

    if not entry_id and not original_path and task_id_filter:
        # 批量恢复：一次任务误删多条时整批找回
        restored: list[dict[str, Any]] = []
        errors: list[dict[str, Any]] = []
        changed = False
        for entry in entries:
            if entry.get("restored") or entry.get("task_id") != task_id_filter:
                continue
            ok, result, _path = _restore_single_recycle_entry(entry, root, entries)
            changed = True
            if ok:
                restored.append(result)
            else:
                errors.append(result)
        if not changed:
            return {"ok": False, "error": f"未找到 task_id={task_id_filter} 的可恢复条目"}
        if restored or errors:
            _rewrite_recycle_manifest(root, entries)
        return {"ok": not errors, "restored": restored, "errors": errors}

    target = None
    for entry in entries:
        if entry.get("restored"):
            continue
        if entry_id and entry.get("entry_id") == entry_id:
            target = entry
            break
        if original_path and entry.get("original_path") == original_path:
            target = entry
            break
    if target is None:
        return {"ok": False, "error": "回收站中未找到对应条目"}
    if check_device and not confirm_device_mismatch:
        recorded = target.get("device_info") or {}
        current = _device_info()
        if (recorded.get("ip") or recorded.get("name")) and (
            recorded.get("ip") != current.get("ip")
            or recorded.get("name") != current.get("name")
        ):
            return {
                "ok": False,
                "code": "device_mismatch",
                "error": "该文件并非在本机删除，恢复前请确认恢复方式",
                "device_mismatch": True,
                "recorded_device": recorded,
                "current_device": current,
                "entry_id": target.get("entry_id"),
            }
    ok, result, restored_path = _restore_single_recycle_entry(
        target,
        root,
        entries,
        target_path=target_path,
    )
    if ok:
        _rewrite_recycle_manifest(root, entries)
        return {"ok": True, "entry": result, "restored_to": restored_path}
    return {"ok": False, "error": result.get("error", "恢复失败"), "entry_id": result.get("entry_id")}


def _purge_recycle(payload: dict[str, Any]) -> dict[str, Any]:
    """物理清理已过留存期的回收站条目，并同步清单。

    支持指定 ``entry_id`` 精确清理单条（平台回收站到期销毁时携带）；
    未指定时批量清理所有已过期条目。
    """
    root, _working_dir, _allowed_roots, denied = _resolve_scope_context(payload)
    denied_response = _scope_denied_response(denied)
    if denied_response:
        return denied_response
    now = time.time()
    entry_id = str(payload.get("entry_id") or "").strip()
    entries = _read_recycle_manifest(root)
    remaining: list[dict[str, Any]] = []
    purged: list[dict[str, Any]] = []
    errors: list[str] = []
    for entry in entries:
        if entry.get("restored"):
            remaining.append(entry)
            continue
        if entry_id and str(entry.get("entry_id") or "") != entry_id:
            # 精确清理模式：仅处理目标条目，其余原样保留
            remaining.append(entry)
            continue
        expire_at = float(entry.get("expire_at") or 0)
        if not entry_id and expire_at > now:
            remaining.append(entry)
            continue
        moved_to = Path(str(entry.get("moved_to") or ""))
        try:
            if moved_to.exists():
                if moved_to.is_dir() and not moved_to.is_symlink():
                    shutil.rmtree(moved_to)
                else:
                    moved_to.unlink()
            purged.append(entry)
        except OSError as exc:
            errors.append(f"{entry.get('original_path', '')}: {exc}")
            remaining.append(entry)
    if purged or errors:
        _rewrite_recycle_manifest(root, remaining)
    return {"ok": not errors, "purged": purged, "errors": errors}


def _recycle_operation(payload: dict[str, Any]) -> dict[str, Any]:
    op = str(payload.get("op") or "").strip().lower()
    if op == "delete":
        return _safe_delete(payload)
    if op == "list":
        return _list_recycle(payload)
    if op == "restore":
        return _restore_recycle(payload)
    if op == "purge":
        return _purge_recycle(payload)
    return {"ok": False, "error": "op 必须为 delete/list/restore/purge"}


def _snapshot_root(safe_root: str) -> Path:
    """快照根目录：OS_AUTOMATION_SNAPSHOT_DIR 覆盖，缺省 <safe_root>/.yujianwo_snapshots。"""
    override = _env("OS_AUTOMATION_SNAPSHOT_DIR")
    if override:
        try:
            return Path(override).expanduser().resolve()
        except OSError:
            return Path(override).expanduser()
    return Path(safe_root) / SNAPSHOT_DIR_NAME


def _snapshot_manifest_path(safe_root: str) -> Path:
    root = _snapshot_root(safe_root)
    root.mkdir(parents=True, exist_ok=True)
    return root / MANIFEST_FILENAME


def _read_snapshot_manifest(safe_root: str) -> list[dict[str, Any]]:
    manifest_path = _snapshot_manifest_path(safe_root)
    if not manifest_path.is_file():
        return []
    entries: list[dict[str, Any]] = []
    try:
        for line in manifest_path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                entries.append(json.loads(line))
            except ValueError:
                continue
    except OSError:
        return []
    return entries


def _append_snapshot_manifest(safe_root: str, entry: dict[str, Any]) -> None:
    manifest_path = _snapshot_manifest_path(safe_root)
    with _snapshot_lock:
        with manifest_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry, ensure_ascii=False) + "\n")


def _rewrite_snapshot_manifest(safe_root: str, entries: list[dict[str, Any]]) -> None:
    manifest_path = _snapshot_manifest_path(safe_root)
    with _snapshot_lock:
        manifest_path.write_text(
            "".join(json.dumps(entry, ensure_ascii=False) + "\n" for entry in entries),
            encoding="utf-8",
        )


def _snapshot_max_bytes() -> int:
    try:
        return max(int(_env("OS_AUTOMATION_SNAPSHOT_MAX_BYTES", str(DEFAULT_SNAPSHOT_MAX_BYTES))), 0)
    except ValueError:
        return DEFAULT_SNAPSHOT_MAX_BYTES


def _file_sha256_path(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _capture_single_file_snapshot(
    resolved_path: str,
    safe_root: str,
    *,
    source: str,
    session_id: str,
    conversation_turn: str,
    batch_id: str,
    taken_before: str,
    move_target: str = "",
) -> dict[str, Any]:
    """对单个已存在文件捕获内容快照并追加 manifest，返回条目。

    fail-closed：快照写入失败（磁盘满/权限等）抛 OSError，由调用方拒绝本次写操作；
    文件体积超过 OS_AUTOMATION_SNAPSHOT_MAX_BYTES 时跳过快照，返回带 skipped 标记
    的条目（不阻断写，由调用方转成 warning）。
    """
    target = Path(resolved_path)
    if not target.is_file():
        return {"skipped": True, "reason": "missing", "path": resolved_path}
    try:
        size = target.stat().st_size
    except OSError as exc:
        raise OSError(f"快照读取文件状态失败: {resolved_path}: {exc}") from exc
    max_bytes = _snapshot_max_bytes()
    if max_bytes > 0 and size > max_bytes:
        logger.warning(
            "跳过超大文件快照（%d 字节 > 上限 %d）: %s", size, max_bytes, resolved_path
        )
        return {
            "skipped": True,
            "reason": "too_large",
            "size": size,
            "max_bytes": max_bytes,
            "path": resolved_path,
        }

    try:
        content_sha256 = _file_sha256_path(target)
    except OSError as exc:
        raise OSError(f"快照计算文件哈希失败: {resolved_path}: {exc}") from exc

    root = Path(safe_root)
    snapshot_files_dir = _snapshot_root(safe_root) / SNAPSHOT_FILES_DIR_NAME
    snap_file = snapshot_files_dir / f"{content_sha256}.snap"
    if not snap_file.is_file():
        try:
            snapshot_files_dir.mkdir(parents=True, exist_ok=True)
            with snap_file.open("xb") as handle:
                handle.write(target.read_bytes())
        except FileExistsError:
            pass
        except OSError as exc:
            raise OSError(f"快照内容写入失败: {snap_file}: {exc}") from exc

    try:
        relative = target.relative_to(root)
        relative_path = str(relative)
    except ValueError:
        relative_path = str(target)
    try:
        stat = target.stat()
        mode = "file"
        size = stat.st_size
    except OSError:
        mode = "file"
        size = 0
    now = time.time()
    entry = {
        "snapshot_id": f"{content_sha256[:16]}-{int(now * 1000)}",
        "path": str(target),
        "relative_path": relative_path,
        "content_sha256": content_sha256,
        "mode": mode,
        "source": source,
        "session_id": session_id,
        "conversation_turn": conversation_turn,
        "batch_id": batch_id,
        "taken_before": taken_before,
        "created_at": now,
        "size": size,
        "rolled_back": False,
    }
    if move_target:
        entry["move_target"] = move_target
    _append_snapshot_manifest(safe_root, entry)
    return entry


def _match_snapshot_path(entry: dict[str, Any], target: str) -> bool:
    """manifest 条目与回滚目标路径匹配（绝对路径或相对路径任一命中）。"""
    if not entry.get("path") or not target:
        return False
    target = str(Path(target).expanduser())
    if not Path(target).is_absolute():
        target = str(Path(target).expanduser().resolve())
    candidate = str(Path(str(entry["path"])).expanduser())
    if not Path(candidate).is_absolute():
        try:
            candidate = str(Path(candidate).resolve())
        except OSError:
            pass
    return candidate == target or str(entry.get("relative_path") or "") == target


def _normalize_resolved_path(path: str, working_dir: str) -> str:
    """把用户输入路径规范成绝对路径（相对路径拼 working_dir 再 resolve）。"""
    expanded = str(Path(path).expanduser())
    if not Path(expanded).is_absolute():
        expanded = str(Path(working_dir) / expanded)
    try:
        return str(Path(expanded).resolve())
    except OSError:
        return expanded


def _snapshot_entries_before_patch(
    patch_operations: list[Any],
    root: str,
    working_dir: str,
    *,
    source: str,
    session_id: str,
    conversation_turn: str,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """apply 前对补丁将修改/删除/移动的已存在文件批量快照。

    返回 (快照条目, 跳过条目)。ADD 新文件无需回滚（本批不做 ADD 撤销语义）；
    UPDATE/DELETE/MOVE 的源文件只要存在就快照其当前内容。全部写操作共享同一
    batch_id，供按 batch 审计/回滚。
    """
    try:
        from internal.core.agent.adapters.hermes.v4a_patch import OperationType
    except Exception:
        OperationType = None

    entries: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    batch_id = uuid.uuid4().hex
    # 同一补丁内对同一文件的多次操作只保留最早一份快照（apply 前状态）。
    seen: set[str] = set()
    for op in patch_operations:
        op_type = getattr(op, "operation", None)
        if OperationType is not None and op_type == OperationType.ADD:
            continue
        raw_path = str(getattr(op, "file_path", "") or "").strip()
        if not raw_path:
            continue
        resolved = _normalize_resolved_path(raw_path, working_dir)
        if not _is_path_within(root, resolved):
            continue
        if resolved in seen:
            continue
        seen.add(resolved)
        move_target = ""
        if OperationType is not None and op_type == OperationType.MOVE:
            raw_new = str(getattr(op, "new_path", "") or "").strip()
            if raw_new:
                move_target = _normalize_resolved_path(raw_new, working_dir)
        captured = _capture_single_file_snapshot(
            resolved,
            root,
            source=source,
            session_id=session_id,
            conversation_turn=conversation_turn,
            batch_id=batch_id,
            taken_before="patch",
            move_target=move_target,
        )
        if captured.get("skipped"):
            skipped.append(captured)
        else:
            entries.append(captured)
    return entries, skipped


def _snapshot_file_content(safe_root: str, content_sha256: str) -> bytes | None:
    """按内容哈希读取 .snap 文件内容；缺失返回 None。"""
    snap_file = _snapshot_root(safe_root) / SNAPSHOT_FILES_DIR_NAME / f"{content_sha256}.snap"
    try:
        return snap_file.read_bytes()
    except OSError:
        return None


def _do_rollback_entry(
    entry: dict[str, Any],
    safe_root: str,
    *,
    guard_source: str = "os_snapshot",
) -> tuple[bool, dict[str, Any], str]:
    """回滚单条快照条目：把快照内容写回原路径（MOVE 时额外收回目标副本）。

    返回 (ok, result/error_dict, restored_path)。回滚前若原路径当前有内容，先对当前
    内容再做一次快照（rollback_guard），防止回滚本身出错导致二次丢失。
    """
    path = str(entry.get("path") or "").strip()
    if not path:
        return False, {"snapshot_id": entry.get("snapshot_id"), "error": "快照条目缺少 path"}, ""
    if not _is_path_within(safe_root, path):
        return False, {"snapshot_id": entry.get("snapshot_id"), "error": "回滚目标超出允许目录"}, ""
    content_sha256 = str(entry.get("content_sha256") or "").strip()
    if not content_sha256:
        return False, {"snapshot_id": entry.get("snapshot_id"), "error": "快照条目缺少 content_sha256"}, ""
    content = _snapshot_file_content(safe_root, content_sha256)
    if content is None:
        return False, {
            "snapshot_id": entry.get("snapshot_id"),
            "error": f"快照内容缺失: files/{content_sha256}.snap",
        }, ""

    target = Path(path)
    guard_batch = uuid.uuid4().hex
    # 回滚前 guard：目标当前存在则保留一份当前内容快照（防回滚出错二次丢失）。
    if target.is_file():
        try:
            _capture_single_file_snapshot(
                str(target),
                safe_root,
                source=guard_source,
                session_id=str(entry.get("session_id") or ""),
                conversation_turn=str(entry.get("conversation_turn") or ""),
                batch_id=guard_batch,
                taken_before="rollback_guard",
            )
        except OSError as exc:
            return False, {
                "snapshot_id": entry.get("snapshot_id"),
                "error": f"回滚前保护性快照失败，已中止回滚: {exc}",
            }, ""

    # MOVE 撤销：若目标副本仍停留在 move 落点且未被二次修改，收回以避免双副本。
    move_target = str(entry.get("move_target") or "").strip()
    if move_target:
        moved = Path(move_target)
        if moved.is_file() and _is_path_within(safe_root, str(moved)):
            try:
                if _file_sha256_path(moved) == content_sha256:
                    moved.unlink()
            except OSError:
                pass

    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("wb") as handle:
            handle.write(content)
    except OSError as exc:
        return False, {"snapshot_id": entry.get("snapshot_id"), "error": f"回滚写回失败: {exc}"}, ""
    return True, entry, str(target)


def _rollback_file(payload: dict[str, Any]) -> dict[str, Any]:
    """按路径回滚单文件（可选 snapshot_id 精确回滚到指定版本）。"""
    root, working_dir, allowed_roots, denied = _resolve_scope_context(payload)
    denied_response = _scope_denied_response(denied)
    if denied_response:
        return denied_response
    path = str(payload.get("path") or "").strip()
    snapshot_id = str(payload.get("snapshot_id") or "").strip()
    if not path:
        return {"ok": False, "error": "path 不能为空"}
    resolved = _normalize_resolved_path(path, working_dir)
    # 路径校验用允许集合（安全根 ∪ 会话授权根）；manifest 基点仍是操作根
    if not _match_allowed_root(resolved, allowed_roots):
        return {"ok": False, "error": "路径超出允许目录"}

    # 先取目标路径锁，再短持快照 manifest 锁：与 apply（路径锁外层）保持同一
    # 锁顺序，避免死锁；manifest 读写 + 内容写回落在同一临界区。
    with _file_path_lock(resolved):
        with _snapshot_lock:
            entries = _read_snapshot_manifest(root)
            candidates = [e for e in entries if _match_snapshot_path(e, resolved)]
            target_entry = None
            if snapshot_id:
                for e in candidates:
                    if str(e.get("snapshot_id") or "") == snapshot_id and not e.get("rolled_back"):
                        target_entry = e
                        break
                if target_entry is None:
                    return {"ok": False, "error": f"未找到可回滚快照 snapshot_id={snapshot_id}"}
            else:
                # 默认取该文件最新一次未回滚“写前快照”（排除回滚 guard：guard 是
                # 回滚动作自身的副产物，不参与“内容已一致后无限回滚”的默认语义，
                # 仍可通过显式 snapshot_id 精确回滚）。
                active = [
                    e
                    for e in candidates
                    if not e.get("rolled_back")
                    and str(e.get("taken_before") or "") != "rollback_guard"
                ]
                if not active:
                    return {"ok": False, "error": "该文件无可用快照（可能已全部回滚）"}
                target_entry = max(active, key=lambda e: float(e.get("created_at") or 0))
            target_id = str(target_entry.get("snapshot_id") or "")

            ok, result, restored_path = _do_rollback_entry(target_entry, root)
            if not ok:
                return {"ok": False, **result}
            # _do_rollback_entry 可能追加 rollback_guard 条目，重读后按 id 标记回滚，
            # 避免用陈旧列表重写时把 guard 快照丢回滚掉。
            fresh = _read_snapshot_manifest(root)
            for e in fresh:
                if str(e.get("snapshot_id") or "") == target_id and not e.get("rolled_back"):
                    e["rolled_back"] = True
                    e["rolled_back_at"] = time.time()
                    break
            _rewrite_snapshot_manifest(root, fresh)
    return {
        "ok": True,
        "restored": restored_path,
        "snapshot_id": target_id,
        "content_sha256": target_entry.get("content_sha256"),
    }


def _rollback_turn(payload: dict[str, Any]) -> dict[str, Any]:
    """按 conversation_turn 批量回滚该 turn 涉及的全部文件。

    语义 = 回到用户消息发出前：取该 turn 内各文件最早的快照（即该 turn 第一个
    写操作发生前的状态）逐一写回。逐文件持路径锁再短持 manifest 锁，锁序与
    _rollback_file / apply 一致。
    """
    root, _working_dir, _allowed_roots, denied = _resolve_scope_context(payload)
    denied_response = _scope_denied_response(denied)
    if denied_response:
        return denied_response
    turn = str(payload.get("conversation_turn") or "").strip()
    if not turn:
        return {"ok": False, "error": "conversation_turn 不能为空"}

    with _snapshot_lock:
        entries = _read_snapshot_manifest(root)
        turn_entries = [e for e in entries if str(e.get("conversation_turn") or "") == turn]
        if not turn_entries:
            return {"ok": False, "error": f"未找到 conversation_turn={turn} 的快照"}
        # 每个文件取该 turn 内最早的“写前快照”作为恢复目标（排除 rollback_guard）。
        by_path: dict[str, dict[str, Any]] = {}
        for e in turn_entries:
            p = str(e.get("path") or "")
            if not p:
                continue
            if str(e.get("taken_before") or "") == "rollback_guard":
                continue
            if p not in by_path or float(e.get("created_at") or 0) < float(
                by_path[p].get("created_at") or 0
            ):
                by_path[p] = e
        if not by_path:
            return {"ok": False, "error": f"conversation_turn={turn} 无可用快照"}

    restored: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    for _path, entry in by_path.items():
        resolved = str(entry.get("path") or "")
        if not _is_path_within(root, resolved):
            errors.append({"path": resolved, "error": "路径超出允许目录"})
            continue
        with _file_path_lock(resolved):
            with _snapshot_lock:
                entries = _read_snapshot_manifest(root)
                target_entry = None
                for e in entries:
                    if (
                        str(e.get("snapshot_id") or "") == str(entry.get("snapshot_id") or "")
                        and not e.get("rolled_back")
                    ):
                        target_entry = e
                        break
                if target_entry is None:
                    errors.append(
                        {
                            "path": resolved,
                            "snapshot_id": entry.get("snapshot_id"),
                            "error": "该文件该 turn 快照已回滚或不存在",
                        }
                    )
                    continue
                ok, result, restored_path = _do_rollback_entry(target_entry, root)
                if ok:
                    # _do_rollback_entry 可能追加 rollback_guard 条目，重读后按 id
                    # 标记回滚，避免陈旧列表重写丢掉 guard 快照。
                    fresh = _read_snapshot_manifest(root)
                    for e in fresh:
                        if (
                            str(e.get("snapshot_id") or "") == str(target_entry.get("snapshot_id") or "")
                            and not e.get("rolled_back")
                        ):
                            e["rolled_back"] = True
                            e["rolled_back_at"] = time.time()
                            break
                    _rewrite_snapshot_manifest(root, fresh)
                    restored.append(
                        {
                            "path": restored_path,
                            "snapshot_id": target_entry.get("snapshot_id"),
                            "content_sha256": target_entry.get("content_sha256"),
                        }
                    )
                else:
                    errors.append(result)
    return {
        "ok": not errors or bool(restored),
        "restored": restored,
        "errors": errors,
        "count": len(restored),
    }


def _list_snapshots(payload: dict[str, Any]) -> dict[str, Any]:
    root, working_dir, _allowed_roots, denied = _resolve_scope_context(payload)
    denied_response = _scope_denied_response(denied)
    if denied_response:
        return denied_response
    path = str(payload.get("path") or "").strip()
    turn = str(payload.get("conversation_turn") or "").strip()
    try:
        limit = max(int(payload.get("limit") or 0), 0)
    except (TypeError, ValueError):
        limit = 0
    entries = _read_snapshot_manifest(root)
    if path:
        resolved = _normalize_resolved_path(path, working_dir)
        entries = [e for e in entries if _match_snapshot_path(e, resolved)]
    if turn:
        entries = [e for e in entries if str(e.get("conversation_turn") or "") == turn]
    entries = sorted(entries, key=lambda e: float(e.get("created_at") or 0), reverse=True)
    if limit > 0:
        entries = entries[:limit]
    metadata = []
    for e in entries:
        metadata.append(
            {
                "snapshot_id": e.get("snapshot_id"),
                "path": e.get("path"),
                "relative_path": e.get("relative_path"),
                "content_sha256": e.get("content_sha256"),
                "mode": e.get("mode"),
                "source": e.get("source"),
                "session_id": e.get("session_id"),
                "conversation_turn": e.get("conversation_turn"),
                "batch_id": e.get("batch_id"),
                "taken_before": e.get("taken_before"),
                "created_at": e.get("created_at"),
                "size": e.get("size"),
                "rolled_back": bool(e.get("rolled_back")),
            }
        )
    return {"ok": True, "entries": metadata, "count": len(metadata)}


def _snapshot_retention_seconds() -> int:
    try:
        return max(int(_env("OS_AUTOMATION_SNAPSHOT_RETENTION_DAYS", str(DEFAULT_SNAPSHOT_RETENTION_DAYS))), 1) * 86400
    except ValueError:
        return DEFAULT_SNAPSHOT_RETENTION_DAYS * 86400


def _gc_snapshots(safe_root: str) -> dict[str, Any]:
    """清理超过留存期的快照条目与对应 .snap 文件。

    内容寻址：.snap 被清理前检查是否仍被其它（未过期）条目引用，是则保留。
    """
    with _snapshot_lock:
        entries = _read_snapshot_manifest(safe_root)
        if not entries:
            return {"ok": True, "purged": [], "removed_files": []}
        now = time.time()
        retention = _snapshot_retention_seconds()
        remaining: list[dict[str, Any]] = []
        purged: list[dict[str, Any]] = []
        expired_shas: set[str] = set()
        for e in entries:
            created_at = float(e.get("created_at") or 0)
            if created_at and now - created_at > retention:
                purged.append(e)
                sha = str(e.get("content_sha256") or "")
                if sha:
                    expired_shas.add(sha)
            else:
                remaining.append(e)
        if not purged:
            return {"ok": True, "purged": [], "removed_files": []}

        live_shas = {str(e.get("content_sha256") or "") for e in remaining if e.get("content_sha256")}
        removed_files: list[str] = []
        files_dir = _snapshot_root(safe_root) / SNAPSHOT_FILES_DIR_NAME
        for sha in expired_shas:
            if sha in live_shas:
                continue
            snap_file = files_dir / f"{sha}.snap"
            try:
                if snap_file.is_file():
                    snap_file.unlink()
                    removed_files.append(str(snap_file))
            except OSError as exc:
                logger.warning("清理快照文件失败: %s: %s", snap_file, exc)
        _rewrite_snapshot_manifest(safe_root, remaining)
    return {"ok": True, "purged": purged, "removed_files": removed_files}


def _snapshot_operation(payload: dict[str, Any]) -> dict[str, Any]:
    """/snapshot 端点调度：rollback_file / rollback_turn / list_snapshots。"""
    root, _working_dir, _allowed_roots, denied = _resolve_scope_context(payload)
    denied_response = _scope_denied_response(denied)
    if denied_response:
        return denied_response
    op = str(payload.get("op") or "").strip().lower()
    if op in {"rollback_file", "rollback_turn"}:
        try:
            _gc_snapshots(root)
        except Exception as exc:
            logger.warning("快照 GC 失败（不影响回滚）: %s", exc)
    if op == "rollback_file":
        return _rollback_file(payload)
    if op == "rollback_turn":
        return _rollback_turn(payload)
    if op == "list_snapshots":
        return _list_snapshots(payload)
    return {"ok": False, "error": "op 必须为 rollback_file/rollback_turn/list_snapshots"}


# ---------------------------------------------------------------------------
# 终端执行（Windows: CMD / GitBash）与删除命令守卫
#
# 治理约束：本机删除只能走回收站通道（os_recycle_bin / V4A Delete File）。
# 终端是任意命令通道，物理删除命令（rm/del/rd/Remove-Item…）一旦放行即可绕过
# 回收站，因此 /exec 在执行**前**做 fail-closed 扫描：命中即拒绝并引导改用
# os_recycle_bin，而不是"执行后再补救"。守卫是对抗性文本解析，定位为护栏而非
# 形式化沙箱保证（已知绕过面见 docs/prd/modules/08-os-automation.md）。
# ---------------------------------------------------------------------------
TERMINAL_DEFAULT_TIMEOUT_SECONDS = 60
# 前台 /exec / /exec_stream：单次同步请求上限。请求时长 ≠ 任务时长——长任务走后台。
TERMINAL_MAX_TIMEOUT_SECONDS = 300
# 后台任务（/exec_background）：请求只负责启动/查询/停止，任务本身按下面三级管理。
#   任务预算：优先用服务端下发的 `job_timeout_seconds`（admin runtime_limits 权威），
#             缺省用 BACKGROUND_DEFAULT_TIMEOUT_SECONDS；
#   软预算：超过只标记 over_budget（不杀），供前端提示「已超预期，可停止」；
#   绝对上限：env 兜底的最后防线（admin 配错也不会让设备进程跑到天荒地老）。
BACKGROUND_SOFT_BUDGET_SECONDS = max(
    60, _env_int("OS_AUTOMATION_BACKGROUND_SOFT_BUDGET_SECONDS", 30 * 60)
)
BACKGROUND_DEFAULT_TIMEOUT_SECONDS = 4 * 3600
BACKGROUND_MAX_TIMEOUT_SECONDS = max(
    TERMINAL_MAX_TIMEOUT_SECONDS,
    _env_int("OS_AUTOMATION_BACKGROUND_MAX_TIMEOUT_SECONDS", 24 * 3600),
)
TERMINAL_MAX_COMMAND_CHARS = 8000
TERMINAL_MAX_OUTPUT_CHARS = 200_000
TERMINAL_SCRIPT_SCAN_MAX_BYTES = 256 * 1024
_GUARD_MAX_DEPTH = 3

# --- 终端写前快照（增量）---
# 终端命令会改哪些文件无法预知，不能像 V4A 补丁那样"按目标文件精确快照"。折中：
# 以工作目录为单位做增量快照（内容寻址，与补丁共用 manifest 与 os_snapshot 回滚链路），
# 让「一条命令改坏文件」可恢复。代价与边界：
# - 排除可再生目录（node_modules/.git/dist 等）与 worker 自管目录（回收站/快照）；
# - 单次扫描文件数/总字节超限时降级为"不快照"并在结果中明确提示（引导指定更小的
#   working_dir），保证终端不被超大目录卡死；
# - 首次在某工作目录执行是全量，之后按 (size, mtime_ns) 增量，只快照变化的文件；
# - 快照失败（磁盘满/权限等）时拒绝执行命令（fail-closed：不可回滚的命令不跑）。
EXEC_SNAPSHOT_MAX_FILES = 20000
EXEC_SNAPSHOT_MAX_TOTAL_BYTES = 500 * 1024 * 1024
EXEC_SNAPSHOT_SKIPPED_HINT = (
    "工作目录过大，本次未做写前快照：该次命令若改坏文件将无法经 os_snapshot 回滚。"
    "请把 working_dir 指向具体项目目录；改写文件内容优先用 os_file_task（有精确快照）。"
)
EXEC_RECOVERY_HINT = (
    "命令执行失败/超时，但已有文件被本次命令改动（见 changes）：请检查这些文件是否被改坏；"
    "确认改坏时立即自行调用 os_snapshot 回滚（rollback_file 恢复单文件、rollback_turn "
    "按本轮批量恢复），不要等用户提出。"
)
_EXEC_SNAPSHOT_EXCLUDE_DIRS: frozenset[str] = frozenset(
    {
        SNAPSHOT_DIR_NAME.lower(),
        RECYCLE_DIR_NAME.lower(),
        ".git",
        "node_modules",
        "__pycache__",
        ".venv",
        "venv",
        "dist",
        "build",
        ".next",
        ".nuxt",
        "target",
        ".cache",
        ".tox",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        ".idea",
        ".vscode",
        "$recycle.bin",
        "system volume information",
    }
)
# 工作目录 → {文件绝对路径: (size, mtime_ns)}，记录「最近一次已快照时的指纹」
_exec_tree_state: dict[str, dict[str, tuple[int, int]]] = {}
_exec_tree_state_lock = threading.Lock()

# 终端命令不得读到 worker 自身凭证：否则一条 echo %OS_AUTOMATION_TOKEN% 即可
# 拿到直接调用本机 worker 全部端点的能力，绕过所有平台侧治理。
_CHILD_ENV_STRIPPED_KEYS = (
    "OS_AUTOMATION_TOKEN",
    "DESKTOP_BRIDGE_TOKEN",
    "BROWSER_AUTOMATION_TOKEN",
    "COMPUTER_CONTROL_TOKEN",
    "RENDER_WORKER_TOKEN",
    "WAKE_WORD_TOKEN",
)

# 物理删除语义的命令名（归一化后小写）→ 中文说明
_DELETE_COMMAND_NAMES: dict[str, str] = {
    "rm": "rm 物理删除（未经回收站）",
    "del": "del 物理删除（未经回收站）",
    "erase": "erase 物理删除（del 别名）",
    "rmdir": "rmdir 物理删除目录",
    "rd": "rd 物理删除目录（rmdir 别名）",
    "unlink": "unlink 物理删除文件",
    "remove-item": "PowerShell Remove-Item 物理删除",
    "ri": "PowerShell Remove-Item 别名（物理删除）",
    "shred": "shred 覆写删除（不可恢复）",
    "sdelete": "sdelete 安全删除（不可恢复）",
    "trash": "trash 第三方删除命令（不进平台回收站）",
    "format": "format 磁盘格式化（不可恢复）",
    "diskpart": "diskpart 分区/卷操作（不可恢复）",
}
_DELETE_NAME_SET: frozenset[str] = frozenset(_DELETE_COMMAND_NAMES)

# 删除语义的代码 API（仅在内联代码/脚本内容上扫描，避免 echo "rm -rf" 误伤）
_DELETE_CODE_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"shutil\s*\.\s*rmtree\s*\(", re.IGNORECASE), "shutil.rmtree（Python 递归删除）"),
    (
        re.compile(r"os\s*\.\s*(?:remove|removedirs)\s*\(", re.IGNORECASE),
        "os.remove/removedirs（Python 删除）",
    ),
    (re.compile(r"os\s*\.\s*unlink\s*\(", re.IGNORECASE), "os.unlink（Python 删除文件）"),
    (re.compile(r"os\s*\.\s*rmdir\s*\(", re.IGNORECASE), "os.rmdir（Python 删除目录）"),
    (re.compile(r"\.\s*unlink\s*\(\s*\)", re.IGNORECASE), ".unlink()（Python 删除文件）"),
    (
        re.compile(r"\b(?:rmSync|unlinkSync|rmdirSync)\s*\(", re.IGNORECASE),
        "Node.js fs 同步删除 API",
    ),
    (
        re.compile(
            r"fs\s*\.\s*(?:promises\s*\.\s*)?(?:rm|rmSync|unlink|unlinkSync|rmdir|rmdirSync)\s*\(",
            re.IGNORECASE,
        ),
        "Node.js fs 删除 API",
    ),
    (
        re.compile(
            r"\[\s*(?:System\s*\.\s*)?IO\s*\.\s*(?:File|Directory)\s*\]\s*::\s*Delete",
            re.IGNORECASE,
        ),
        ".NET IO 删除 API",
    ),
)

# 可执行内联代码的解释器（其内联参数会被递归扫描）
_SHELL_INTERPRETERS = frozenset(
    {
        "cmd",
        "bash",
        "sh",
        "zsh",
        "dash",
        "powershell",
        "pwsh",
        "python",
        "python3",
        "py",
        "node",
        "perl",
        "ruby",
        "forfiles",
    }
)

# 解释器的内联代码开关 → 其后的剩余 token 视为代码文本再扫描
_INLINE_CODE_FLAGS: dict[str, tuple[str, ...]] = {
    "cmd": ("/c", "/k", "//c", "//k"),
    "powershell": ("-command", "-c", "-encodedcommand"),
    "pwsh": ("-command", "-c", "-encodedcommand"),
    "bash": ("-c",),
    "sh": ("-c",),
    "zsh": ("-c",),
    "dash": ("-c",),
    "python": ("-c",),
    "python3": ("-c",),
    "py": ("-c",),
    "node": ("-e", "--eval", "-p", "--print"),
    "perl": ("-e",),
    "ruby": ("-e",),
    "forfiles": ("/c",),
}

# 命令包装器：跳过它们（及其选项/数字/赋值参数）后再判定真实命令名（sudo rm / timeout 30 rm）
_COMMAND_WRAPPERS = frozenset(
    {"sudo", "doas", "env", "nohup", "exec", "command", "wsl", "busybox", "nice", "timeout", "start"}
)

_QUOTE_CHARS_RE = re.compile(r"['\"`]")
_EXEC_SUFFIX_RE = re.compile(r"\.(exe|cmd|bat|com|ps1)$", re.IGNORECASE)
_NUMERIC_ARG_RE = re.compile(r"\d+[smhd]?")
_INLINE_B64_RE = re.compile(r"(?:b64decode|atob)\s*\(\s*['\"]([A-Za-z0-9+/=]{16,})['\"]")


def _guard_block_reason(detail: str) -> str:
    """删除守卫的统一拒绝文案（含 Agent 可执行的替代路径）。"""
    return (
        f"终端删除命令已被系统阻断（{detail}）。本机删除只能走删除工具，"
        "请调用 os_recycle_bin(op=delete, paths=[...]) 移入回收站（可恢复、平台可见）；"
        "在补丁中删除文件请改用 os_file_task 的 V4A `*** Delete File`（同样进回收站）。"
    )


def _command_token_names(token: str) -> set[str]:
    """把单个 token 归一化为候选命令名集合。

    - 去引号（含 r''m 这类空引号拼接）与路径前缀、去 .exe/.cmd/.bat 等后缀；
    - 兼容 r\\m 形态（去掉反斜杠后再取一次），Windows 路径参数不受影响；
    - 仅按逗号切分（引号串内的空格是参数语义：`print('rm -rf')` 里的 `rm -rf`
      是一个字符串参数，不得拆成命令名 `rm`；`['rm','-f']` 才按逗号还原为命令名）。
    """
    names: set[str] = set()
    for variant in (token, token.replace("\\", "")):
        cleaned = _QUOTE_CHARS_RE.sub("", variant).strip()
        for piece in cleaned.split(","):
            piece = piece.split("/")[-1].split("\\")[-1]
            piece = _EXEC_SUFFIX_RE.sub("", piece).strip().lower()
            if piece:
                names.add(piece)
    return names


def _split_shell_tokens(text: str) -> list[str]:
    """引号感知分词：引号内空格不切分，引号符本身不入 token（r''m → rm）。"""
    tokens: list[str] = []
    current: list[str] = []
    quote = ""
    for ch in text:
        if quote:
            if ch == quote:
                quote = ""
            else:
                current.append(ch)
        elif ch in "'\"`":
            quote = ch
        elif ch.isspace():
            if current:
                tokens.append("".join(current))
                current = []
        else:
            current.append(ch)
    if current:
        tokens.append("".join(current))
    return tokens


def _iter_command_segments(text: str) -> list[tuple[str, bool]]:
    """按 shell 分隔符切分命令，返回 [(段文本, 是否管道下游)]。

    引号感知：引号内的 `;` `|` `(` 等是数据而非分隔符（`python -c "a; b()"` 必须
    整体作为一段，否则内联代码会被切碎、绕过删除扫描）。
    """
    segments: list[tuple[str, bool]] = []
    buf: list[str] = []
    pipe_target = False
    quote = ""
    idx = 0
    length = len(text)
    while idx < length:
        ch = text[idx]
        if quote:
            buf.append(ch)
            if ch == quote:
                quote = ""
            idx += 1
            continue
        if ch in "'\"`":
            quote = ch
            buf.append(ch)
            idx += 1
            continue
        two = text[idx: idx + 2]
        if two in ("||", "&&"):
            _flush_segment(segments, buf, pipe_target)
            pipe_target = False
            idx += 2
            continue
        if ch == "|":
            _flush_segment(segments, buf, pipe_target)
            pipe_target = True
            idx += 1
            continue
        if ch in ";&\r\n(){}":
            _flush_segment(segments, buf, pipe_target)
            pipe_target = False
            idx += 1
            continue
        buf.append(ch)
        idx += 1
    _flush_segment(segments, buf, pipe_target)
    return segments


def _flush_segment(
    segments: list[tuple[str, bool]], buf: list[str], pipe_target: bool
) -> None:
    text = "".join(buf).strip()
    buf.clear()
    if text:
        segments.append((text, pipe_target))


def _skip_command_wrappers(tokens: list[str]) -> list[str]:
    """跳过 sudo/env/timeout 等命令包装器与选项，返回用于判定的有效 token 序列。"""
    idx = 0
    for _ in range(8):
        if idx >= len(tokens):
            break
        if not (_command_token_names(tokens[idx]) & _COMMAND_WRAPPERS):
            break
        idx += 1
        while idx < len(tokens):
            tok = tokens[idx]
            if tok.startswith("-") or "=" in tok or _NUMERIC_ARG_RE.fullmatch(tok):
                idx += 1
                continue
            break
    return tokens[idx:]


def _extract_inline_code(tokens: list[str]) -> list[tuple[str, str]]:
    """提取解释器内联代码，返回 [(代码文本, "inline"|"encoded")]。"""
    flags: set[str] = set()
    for name in _command_token_names(tokens[0]):
        flags.update(_INLINE_CODE_FLAGS.get(name, ()))
    if not flags:
        return []
    for idx in range(1, len(tokens)):
        low = tokens[idx].lower()
        if low in flags:
            code = " ".join(tokens[idx + 1:]).strip()
            if not code:
                return []
            kind = "encoded" if low == "-encodedcommand" else "inline"
            return [(code, kind)]
    return []


def _script_file_candidates(tokens: list[str], cwd: str) -> list[str]:
    """段内指向真实存在文件的参数（用于读脚本内容递归扫描）。"""
    out: list[str] = []
    base = cwd or os.getcwd()
    for tok in tokens[1:]:
        if not tok or tok.startswith("-") or len(tok) > 512:
            continue
        # 跳过 cmd 风格开关（/F /S /Q）：只认「斜杠 + 单字符」，
        # 否则 POSIX 绝对路径（如 /tmp/x.sh）会被误当开关，
        # 使 `bash /abs/path/script.sh` 里的删除命令漏扫（守卫被绕过）。
        if tok.startswith("/") and len(tok) <= 2:
            continue
        path = tok if os.path.isabs(tok) else os.path.join(base, tok)
        try:
            if os.path.isfile(path):
                out.append(path)
        except OSError:
            continue
    return out


def _read_script_text(path: str) -> str | None:
    """读取脚本内容用于扫描；二进制文件返回 None（不误报）。"""
    try:
        with open(path, "rb") as fh:
            raw = fh.read(TERMINAL_SCRIPT_SCAN_MAX_BYTES)
    except OSError:
        return None
    if b"\x00" in raw[:4096]:
        return None
    # GBK/UTF-8 混用时按 UTF-8 忽略错误解码：删除命令均为 ASCII，不受影响
    return raw.decode("utf-8", errors="ignore")


def _decode_encoded_payload(payload: str) -> str:
    """解码 base64 载荷（UTF-8 或 UTF-16LE）；无法解码返回空串。"""
    import base64 as _b64

    text = str(payload or "").strip().strip("'\"")
    if not text or len(text) > 65536:
        return ""
    try:
        raw = _b64.b64decode(text + "=" * (-len(text) % 4))
    except Exception:
        return ""
    for encoding in ("utf-8", "utf-16-le"):
        try:
            decoded = raw.decode(encoding)
        except (UnicodeDecodeError, LookupError):
            continue
        if "\x00" in decoded:
            continue
        if decoded.strip():
            return decoded
    return ""


def _match_dangerous_code(code: str) -> str | None:
    """在内联代码/脚本内容上匹配删除 API 模式。"""
    for pattern, label in _DELETE_CODE_PATTERNS:
        if pattern.search(code):
            return label
    return None


def _find_blocked_delete(
    command: str,
    *,
    cwd: str = "",
    _depth: int = 0,
) -> dict[str, str] | None:
    """扫描命令文本，命中删除语义返回 {command, reason}；未命中返回 None（fail-closed）。

    多层解析：分段 → 跳过包装器 → 段首命令名 → 组合形态（git rm / xargs / find /
    robocopy / rsync / 管道到解释器）→ 内联代码递归（含 base64 载荷与删除 API 模式）
    → 脚本文件内容递归。嵌套超过深度上限时拒绝执行（无法完成核验的命令不放行）。
    """
    if _depth > _GUARD_MAX_DEPTH:
        return {
            "command": str(command or "")[:200],
            "reason": _guard_block_reason("命令嵌套层级过深，无法完成删除风险核验"),
        }

    for seg_text, pipe_target in _iter_command_segments(str(command or "")):
        tokens = _split_shell_tokens(seg_text)
        if not tokens:
            continue
        head_tokens = _skip_command_wrappers(tokens)
        if not head_tokens:
            continue
        names = _command_token_names(head_tokens[0])

        # 1) 段首即删除命令
        for name in sorted(names):
            if name in _DELETE_NAME_SET:
                return {
                    "command": seg_text[:200],
                    "reason": _guard_block_reason(f"{name}：{_DELETE_COMMAND_NAMES[name]}"),
                }

        # 2) git rm / git clean（会移除工作区文件）
        if "git" in names:
            for tok in tokens[1:6]:
                if tok.lower() in {"rm", "clean"}:
                    return {
                        "command": seg_text[:200],
                        "reason": _guard_block_reason(f"git {tok.lower()}（移除工作区文件）"),
                    }

        # 3) xargs 后接删除命令
        if "xargs" in names:
            for tok in tokens[1:]:
                if _command_token_names(tok) & _DELETE_NAME_SET:
                    return {
                        "command": seg_text[:200],
                        "reason": _guard_block_reason("xargs 后接删除命令"),
                    }

        # 4) find -delete / find -exec rm
        if "find" in names:
            lowered = [tok.lower() for tok in tokens[1:]]
            if "-delete" in lowered:
                return {
                    "command": seg_text[:200],
                    "reason": _guard_block_reason("find -delete"),
                }
            for idx, tok in enumerate(lowered):
                if tok == "-exec":
                    for follow in tokens[idx + 1: idx + 3]:
                        if _command_token_names(follow) & _DELETE_NAME_SET:
                            return {
                                "command": seg_text[:200],
                                "reason": _guard_block_reason("find -exec 删除命令"),
                            }

        # 5) robocopy /MIR 与 rsync --delete（镜像/同步会删除目标端多余文件）
        if "robocopy" in names and any(tok.lower() == "/mir" for tok in tokens[1:]):
            return {
                "command": seg_text[:200],
                "reason": _guard_block_reason("robocopy /MIR 镜像删除"),
            }
        if "rsync" in names and any(tok.lower() == "--delete" for tok in tokens[1:]):
            return {
                "command": seg_text[:200],
                "reason": _guard_block_reason("rsync --delete"),
            }

        interpreter_names = names & _SHELL_INTERPRETERS
        inline_codes = _extract_inline_code(head_tokens) if interpreter_names else []
        script_files = _script_file_candidates(head_tokens, cwd) if interpreter_names else []

        # 6) 管道内容直接交给解释器（内容不可审计）
        if pipe_target and interpreter_names and not inline_codes and not script_files:
            return {
                "command": seg_text[:200],
                "reason": _guard_block_reason("管道内容直接交给解释器执行，无法审计"),
            }

        # 7) 内联代码递归（编码载荷先解码，再做文本与 API 模式扫描）
        for code, kind in inline_codes:
            if kind == "encoded":
                decoded = _decode_encoded_payload(code)
                if decoded:
                    hit = _find_blocked_delete(decoded, cwd=cwd, _depth=_depth + 1)
                    if hit:
                        return hit
                continue
            hit = _find_blocked_delete(code, cwd=cwd, _depth=_depth + 1)
            if hit:
                return hit
            label = _match_dangerous_code(code)
            if label:
                return {"command": seg_text[:200], "reason": _guard_block_reason(label)}
            for payload in _INLINE_B64_RE.findall(code):
                decoded = _decode_encoded_payload(payload)
                if decoded:
                    hit = _find_blocked_delete(decoded, cwd=cwd, _depth=_depth + 1)
                    if hit:
                        return hit

        # 8) 脚本文件内容递归
        for path in script_files:
            content = _read_script_text(path)
            if not content:
                continue
            hit = _find_blocked_delete(content, cwd=cwd, _depth=_depth + 1)
            if hit:
                return hit
            label = _match_dangerous_code(content)
            if label:
                return {
                    "command": os.path.basename(path),
                    "reason": _guard_block_reason(f"{label}（脚本 {os.path.basename(path)}）"),
                }

    return None


def _git_bash_candidates() -> list[str]:
    """GitBash 的 bash.exe 候选路径（显式配置优先，其次常见安装位置）。"""
    candidates: list[str] = []
    configured = _env("GIT_BASH_PATH")
    if configured:
        candidates.append(configured)
    for base in (
        os.environ.get("ProgramFiles"),
        os.environ.get("ProgramFiles(x86)"),
        os.environ.get("ProgramW6432"),
    ):
        if base:
            candidates.append(os.path.join(base, "Git", "bin", "bash.exe"))
    local_appdata = os.environ.get("LOCALAPPDATA")
    if local_appdata:
        candidates.append(os.path.join(local_appdata, "Programs", "Git", "bin", "bash.exe"))
    candidates.append(os.path.expanduser("~/scoop/apps/git/current/bin/bash.exe"))
    return candidates


def _resolve_terminal_shell(shell: str) -> tuple[str | None, str]:
    """解析 shell 可执行文件；返回 (可执行路径, 错误文案)。"""
    name = str(shell or "").strip().lower()
    if os.name == "nt":
        if name == "cmd":
            comspec = _env("COMSPEC") or os.path.join(
                os.environ.get("SystemRoot", r"C:\Windows"), "System32", "cmd.exe"
            )
            if os.path.isfile(comspec):
                return comspec, ""
            return None, "未找到 cmd.exe（COMSPEC 与 System32 均不可用）"
        if name in {"gitbash", "bash"}:
            for candidate in _git_bash_candidates():
                try:
                    if candidate and os.path.isfile(candidate):
                        return candidate, ""
                except OSError:
                    continue
            found = shutil.which("bash")
            # System32 下的 bash.exe 是 WSL 入口，不是 GitBash，不能当作 gitbash 使用
            if found and "system32" not in found.lower():
                return found, ""
            return None, (
                "未找到 GitBash（bash.exe）：请安装 Git for Windows，"
                "或设置 GIT_BASH_PATH 指向 bash.exe；shell=cmd 仍可用。"
            )
        return None, f"不支持的 shell：{shell}（Windows 支持 cmd / gitbash）"
    # 非 Windows：cmd/gitbash 统一映射到 sh，保持工具接口跨平台一致
    if name in {"cmd", "gitbash", "bash", "sh"}:
        found = shutil.which("sh") or shutil.which("bash")
        if found:
            return found, ""
        return None, "未找到 /bin/sh 或 bash"
    return None, f"不支持的 shell：{shell}"


def _build_child_env() -> dict[str, str]:
    """终端子进程环境：剥离 worker 自身凭证，避免命令直接读走平台 token。"""
    env = dict(os.environ)
    for key in _CHILD_ENV_STRIPPED_KEYS:
        env.pop(key, None)
    return env


def _truncate_output(
    text: str, limit: int = TERMINAL_MAX_OUTPUT_CHARS
) -> tuple[str, bool]:
    """输出限长（防止超长输出撑爆工具结果与上下文）。"""
    if len(text) <= limit:
        return text, False
    return text[:limit] + f"\n...（输出超过 {limit} 字符上限，已截断）", True


def _decode_console_output(raw: bytes) -> str:
    """控制台输出解码：UTF-8 优先，回退系统 ANSI 代码页（中文 Windows 为 cp936）。"""
    if not raw:
        return ""
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        pass
    for encoding in (locale.getpreferredencoding(False), "mbcs"):
        if not encoding:
            continue
        try:
            return raw.decode(encoding)
        except (UnicodeDecodeError, LookupError):
            continue
    return raw.decode("utf-8", errors="replace")


def _kill_process_tree(proc: "subprocess.Popen[bytes]") -> None:
    """终止进程树（Windows: taskkill /T；POSIX: killpg），避免孙进程残留。"""
    if os.name == "nt":
        try:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                capture_output=True,
                check=False,
            )
            return
        except OSError:
            pass
    else:
        import signal as _signal

        try:
            os.killpg(os.getpgid(proc.pid), _signal.SIGKILL)
            return
        except (OSError, ProcessLookupError):
            pass
    try:
        proc.kill()
    except OSError:
        pass


def _communicate_with_stream(
    proc: "subprocess.Popen[bytes]",
    timeout_seconds: int,
    stream_callback: Any,
    *,
    max_stream_bytes: int = 256 * 1024,
) -> tuple[bytes, bytes, bool]:
    """读取 stdout/stderr 并**边读边回调**（/exec_stream 的增量输出）。

    返回 ``(raw_out, raw_err, timed_out)``，与 ``proc.communicate`` 的结果同形。
    为什么用双 reader 线程 + 队列：Windows 管道上 stdout/stderr 必须并发读取，
    否则一个流写满缓冲区就会把子进程卡死（经典 PIPE 死锁）。回调只做「转发」，
    超过 ``max_stream_bytes`` 后停止回传增量但仍继续累计，保证最终结果完整。
    超时沿用调用方语义：杀整棵进程树后返回已读内容。
    """
    out_buf: list[bytes] = []
    err_buf: list[bytes] = []
    events: "queue.Queue[tuple[str, bytes | None]]" = queue.Queue()
    streamed_bytes = 0
    callback = stream_callback

    def _reader(kind: str, stream: Any, buf: list[bytes]) -> None:
        try:
            for line in iter(stream.readline, b""):
                buf.append(line)
                events.put((kind, line))
        except Exception:  # noqa: BLE001 - 读取异常按流结束处理
            pass
        finally:
            events.put((kind, None))
            try:
                stream.close()
            except Exception:  # noqa: BLE001
                pass

    threads = [
        threading.Thread(target=_reader, args=("stdout", proc.stdout, out_buf), daemon=True),
        threading.Thread(target=_reader, args=("stderr", proc.stderr, err_buf), daemon=True),
    ]
    for thread in threads:
        thread.start()

    deadline = time.monotonic() + max(1, timeout_seconds)
    pending = len(threads)
    timed_out = False
    while pending > 0:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            timed_out = True
            break
        try:
            kind, chunk = events.get(timeout=min(remaining, 0.5))
        except queue.Empty:
            continue
        if chunk is None:
            pending -= 1
            continue
        streamed_bytes += len(chunk)
        if callback is not None and streamed_bytes <= max_stream_bytes:
            try:
                callback(kind, chunk)
            except (BrokenPipeError, ConnectionResetError):
                # 客户端断开：停止回传增量（进程继续跑完，最终结果仍可用于审计）
                callback = None
            except Exception:  # noqa: BLE001 - 回调失败不影响命令执行
                callback = None

    if timed_out:
        _kill_process_tree(proc)
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        pass
    for thread in threads:
        thread.join(timeout=5)
    return b"".join(out_buf), b"".join(err_buf), timed_out


# 命令文本中的绝对路径（Windows 盘符形式；MSYS/GitBash 的 /d/... 在单独正则中映射）
_WIN_ABS_PATH_RE = re.compile(r"[A-Za-z]:[\\/][^\s;|&<>\"'`]*")
_MSYS_ABS_PATH_RE = re.compile(r"(?<![\w:])/(?![/])[A-Za-z](?:/[^\s;|&<>\"'`]*)?")
# POSIX 绝对路径（≥2 段，如 /tmp/proj/doc.txt）：仅用于「cwd 之外的写入面」识别。
# 单段（/F、/tmp 之类）不在此列——cmd 开关与根目录本身不构成额外快照根；
# 命中后仍要过「真实存在 + 在允许根内」两道校验（见 _add_target）。
_POSIX_ABS_PATH_RE = re.compile(r"(?<![\w:])/(?![/])[^\s;|&<>\"'`]+/[^\s;|&<>\"'`]*")
_TRAILING_PUNCT_RE = re.compile(r"[.,;:)\]}>'\"]+$")
_EXEC_SNAPSHOT_EXTRA_ROOTS_LIMIT = 8


def _collect_exec_snapshot_roots(command: str, cwd: str, allowed_roots: list[str]) -> list[str]:
    """收集本次执行需要纳入写前快照的目录根。

    cwd 之外：命令文本中出现的、**允许集合内**（安全根 ∪ 会话授权根）真实存在的绝对
    路径（Windows 盘符形式与 GitBash 的 /d/... 形式）取其最近存在祖先目录。用于覆盖
    「一条命令顺手改了 cwd 之外的文件」的场景——快照/回滚范围必须跟随 Agent 的实际
    写入面，而不是只盯 cwd。cwd 内的路径天然被 cwd 扫描覆盖，自动去重；
    上限 _EXEC_SNAPSHOT_EXTRA_ROOTS_LIMIT。
    """
    roots: list[str] = [cwd]
    seen = {cwd}

    def _add_target(target: str) -> None:
        if not target or _is_path_within(cwd, target):
            return
        if not _match_allowed_root(target, allowed_roots):
            return
        if target not in seen and len(roots) < _EXEC_SNAPSHOT_EXTRA_ROOTS_LIMIT:
            seen.add(target)
            roots.append(target)

    candidates: list[str] = []
    for match in _WIN_ABS_PATH_RE.finditer(command or ""):
        candidates.append(_TRAILING_PUNCT_RE.sub("", match.group(0)))
    for match in _MSYS_ABS_PATH_RE.finditer(command or ""):
        raw = _TRAILING_PUNCT_RE.sub("", match.group(0))
        # GitBash 的 /d/proj → D:\proj（仅单盘符字母；/usr 等映射不在安全根内会被拒绝）
        if len(raw) >= 3 and raw[1] == "/" and raw[0].isalpha():
            candidates.append(f"{raw[1].upper()}:{raw[2:]}")
    # POSIX 宿主（Linux/macOS worker）：/a/b 形式的绝对路径同样纳入
    for match in _POSIX_ABS_PATH_RE.finditer(command or ""):
        raw = _TRAILING_PUNCT_RE.sub("", match.group(0))
        # 排除已被 MSYS 规则处理过的 /d/proj 形态（避免重复候选）
        if len(raw) >= 3 and raw[1] == "/" and raw[0].isalpha() and raw.count("/") == 1:
            continue
        candidates.append(raw)

    for raw in candidates:
        if not raw or len(raw) > 512:
            continue
        probe = Path(raw).expanduser()
        target = None
        for _ in range(8):
            try:
                if probe.exists():
                    target = str(probe if probe.is_dir() else probe.parent)
                    break
            except OSError:
                pass
            if len(probe.parts) <= 2:
                break
            probe = probe.parent
        if target:
            _add_target(target)
    return roots


def _scan_exec_tree(root: str) -> tuple[dict[str, tuple[int, int]], int, int] | None:
    """扫描工作目录下需纳入快照的文件指纹。

    返回 (指纹表, 文件数, 总字节)；返回 None 表示降级不做快照（目录过大/不可遍历）。
    不跟随符号链接（避免越界与循环）；排除目录按名称小写匹配（Windows 大小写不敏感）。
    """
    state: dict[str, tuple[int, int]] = {}
    file_count = 0
    total_bytes = 0
    stack = [Path(root)]
    while stack:
        current = stack.pop()
        try:
            entries = list(os.scandir(current))
        except OSError:
            continue
        for entry in entries:
            try:
                if entry.is_dir(follow_symlinks=False):
                    if entry.name.lower() in _EXEC_SNAPSHOT_EXCLUDE_DIRS:
                        continue
                    stack.append(Path(entry.path))
                    continue
                if not entry.is_file(follow_symlinks=False):
                    continue
                stat = entry.stat()
            except OSError:
                continue
            file_count += 1
            total_bytes += stat.st_size
            if (
                file_count > EXEC_SNAPSHOT_MAX_FILES
                or total_bytes > EXEC_SNAPSHOT_MAX_TOTAL_BYTES
            ):
                return None
            state[entry.path] = (stat.st_size, stat.st_mtime_ns)
    return state, file_count, total_bytes


def _snapshot_exec_tree_before(
    roots: list[str],
    *,
    safe_root: str,
    session_id: str,
    conversation_turn: str,
) -> tuple[dict[str, Any], dict[str, tuple[int, int]] | None]:
    """终端执行前的增量写前快照；返回 (报告, 执行前合并指纹表)。

    roots[0] 是工作目录，其余为命令文本中引用的、安全根内的外部目录（覆盖
    "一条命令顺手改了 cwd 之外文件"的场景）。**manifest 与 .snap 统一落安全根**
    （safe_root），否则多根场景下条目分裂、rollback_file/rollback_turn 找不到；
    指纹缓存仍按扫描根维护。快照写入失败时抛 OSError，由调用方 fail-closed
    拒绝执行——保证"执行了就可回滚"这一不变式。部分根超限降级时状态为 partial。
    """
    with _exec_tree_state_lock:
        baselines = {root: dict(_exec_tree_state.get(root) or {}) for root in roots}
    batch_id = uuid.uuid4().hex
    merged: dict[str, tuple[int, int]] = {}
    captured = 0
    skipped_large = 0
    inspected = 0
    degraded_roots: list[str] = []
    for root in roots:
        scanned = _scan_exec_tree(root)
        if scanned is None:
            degraded_roots.append(root)
            continue
        state, file_count, total_bytes = scanned
        inspected += file_count
        merged.update(state)
        previous = baselines.get(root) or {}
        for path, meta in state.items():
            # 与上次快照时指纹一致 → 内容已快照过（内容寻址去重），无需重复
            if previous.get(path) == meta:
                continue
            entry = _capture_single_file_snapshot(
                path,
                safe_root,
                source="os_terminal",
                session_id=session_id,
                conversation_turn=conversation_turn,
                batch_id=batch_id,
                taken_before="terminal",
            )
            if entry.get("skipped"):
                skipped_large += 1
            else:
                captured += 1
    if degraded_roots and not merged:
        return (
            {
                "status": "skipped_too_large",
                "hint": EXEC_SNAPSHOT_SKIPPED_HINT,
                "max_files": EXEC_SNAPSHOT_MAX_FILES,
                "max_total_bytes": EXEC_SNAPSHOT_MAX_TOTAL_BYTES,
            },
            None,
        )
    report: dict[str, Any] = {
        "status": "partial" if degraded_roots else "captured",
        "captured": captured,
        "inspected": inspected,
        "skipped_large": skipped_large,
        "roots": roots,
        "batch_id": batch_id,
    }
    if degraded_roots:
        report["degraded_roots"] = degraded_roots
        report["hint"] = EXEC_SNAPSHOT_SKIPPED_HINT
    return report, merged


def _diff_exec_tree(
    before: dict[str, tuple[int, int]] | None,
    after: dict[str, tuple[int, int]] | None,
    *,
    root: str,
    limit: int = 50,
) -> dict[str, Any] | None:
    """对比执行前后指纹，给出本次命令的改动清单（相对工作目录，截断展示）。"""
    if before is None or after is None:
        return None

    def _relative(path: str) -> str:
        # cwd 内的改动显示相对路径；cwd 外（多根覆盖场景）显示绝对路径，避免 ..\ 误导
        try:
            rel = os.path.relpath(path, root)
        except ValueError:
            return path
        if rel.startswith(".."):
            return path
        return rel

    modified = sorted(p for p, meta in after.items() if p in before and before[p] != meta)
    created = sorted(p for p in after if p not in before)
    removed = sorted(p for p in before if p not in after)
    return {
        "modified": [_relative(p) for p in modified[:limit]],
        "modified_count": len(modified),
        "created": [_relative(p) for p in created[:limit]],
        "created_count": len(created),
        "removed": [_relative(p) for p in removed[:limit]],
        "removed_count": len(removed),
    }


def _exec_operation(
    payload: dict[str, Any],
    stream_callback: Any = None,
    on_started: Any = None,
    max_timeout: int | None = None,
) -> dict[str, Any]:
    """/exec 端点：在本机以 cmd / GitBash 执行单条命令（删除命令硬阻断）。

    执行前对工作目录做增量写前快照（可经 os_snapshot 回滚），执行后返回改动清单。

    ``stream_callback``：可选 ``(kind, chunk_bytes)`` 回调；提供时走增量读取
    （``_communicate_with_stream``，stdout/stderr 边跑边回调），否则保持原有
    ``communicate`` 一次性读取语义。最终结果（截断后的 stdout/stderr、退出码、
    改动清单）两种路径完全一致。
    ``on_started``：可选 ``(proc)`` 回调，Popen 成功后立即调用（后台任务据此登记
    进程句柄并在需要时立刻终止，见 _exec_background_*）。
    ``max_timeout``：本次执行的时长上限（秒）。前台请求默认
    ``TERMINAL_MAX_TIMEOUT_SECONDS``（300s，防同步请求挂死）；后台任务由
    ``_exec_background_start`` 传 ``BACKGROUND_MAX_TIMEOUT_SECONDS``，使任务时长
    不再被单次 HTTP 请求时长封顶。
    """
    command = str(payload.get("command") or "").strip()
    # 默认 gitbash（Unix 语法对模型更友好）；不可用时返回可读错误并提示改用 cmd
    shell = str(payload.get("shell") or "gitbash").strip().lower() or "gitbash"
    # root = 操作根（manifest/校验基点，安全根或会话授权根）；
    # working_dir = 真实 cwd（请求目录自身，在允许集合内时）
    root, working_dir, allowed_roots, denied = _resolve_scope_context(payload)
    denied_response = _scope_denied_response(denied)
    if denied_response:
        return denied_response
    try:
        timeout_seconds = int(
            payload.get("timeout_seconds") or TERMINAL_DEFAULT_TIMEOUT_SECONDS
        )
    except (TypeError, ValueError):
        timeout_seconds = TERMINAL_DEFAULT_TIMEOUT_SECONDS
    limit = int(max_timeout) if max_timeout else TERMINAL_MAX_TIMEOUT_SECONDS
    timeout_seconds = max(1, min(timeout_seconds, limit))

    if not command:
        return {"ok": False, "error": "命令不能为空"}
    if len(command) > TERMINAL_MAX_COMMAND_CHARS:
        return {"ok": False, "error": f"命令过长（上限 {TERMINAL_MAX_COMMAND_CHARS} 字符）"}

    blocked = _find_blocked_delete(command, cwd=working_dir)
    if blocked:
        return {
            "ok": False,
            "blocked": True,
            "command": blocked["command"],
            "reason": blocked["reason"],
            "error": blocked["reason"],
        }

    executable, error = _resolve_terminal_shell(shell)
    if executable is None:
        return {"ok": False, "error": error, "shell": shell}

    # 写前快照（fail-closed）：范围 = cwd + 命令引用的允许集合内目录（覆盖 cwd 外写入）；
    # manifest 落 cwd 所在的操作根（安全根或会话授权根）。快照失败说明环境异常
    # （磁盘满/权限），此时拒绝执行，保证「执行过的命令都可回滚」。
    snapshot_roots = _collect_exec_snapshot_roots(command, working_dir, allowed_roots)
    try:
        snapshot_report, before_state = _snapshot_exec_tree_before(
            snapshot_roots,
            safe_root=root,
            session_id=str(payload.get("session_id") or ""),
            conversation_turn=str(payload.get("conversation_turn") or ""),
        )
    except OSError as exc:
        logger.warning("终端写前快照失败，拒绝执行命令: %s", exc)
        return {
            "ok": False,
            "error": f"写前快照失败，已拒绝执行（保证改动可回滚）: {exc}",
            "snapshot": {"status": "failed", "error": str(exc)},
            "shell": shell,
        }

    if os.name == "nt":
        if shell == "cmd":
            # 必须用字符串命令行：Python 对 list 参数的 list2cmdline 转义（\" 等）与
            # cmd.exe 自身的解析规则不兼容，会把命令里的引号路径（> "C:\a b\x.txt"）
            # 弄坏成非法文件名。/s 的语义正是"剥掉外层引号、其余原样保留"，
            # 因此这里手动包一层引号把命令原文逐字交给 cmd。
            args: Any = f'"{executable}" /d /s /c "{command}"'
        else:
            args = [executable, "-c", command]
        popen_kwargs: dict[str, Any] = {
            "creationflags": subprocess.CREATE_NEW_PROCESS_GROUP
        }
    else:
        args = [executable, "-c", command]
        popen_kwargs = {"start_new_session": True}

    started = time.monotonic()
    try:
        proc = subprocess.Popen(
            args,
            cwd=working_dir,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=_build_child_env(),
            **popen_kwargs,
        )
    except OSError as exc:
        return {"ok": False, "error": f"启动命令失败: {exc}", "shell": shell}

    if on_started is not None:
        try:
            on_started(proc)
        except Exception:  # noqa: BLE001 - 登记失败不影响命令执行
            logger.warning("on_started 回调失败", exc_info=True)

    timed_out = False
    if stream_callback is None:
        try:
            raw_out, raw_err = proc.communicate(timeout=timeout_seconds)
        except subprocess.TimeoutExpired:
            timed_out = True
            _kill_process_tree(proc)
            try:
                raw_out, raw_err = proc.communicate(timeout=10)
            except subprocess.TimeoutExpired:
                raw_out, raw_err = b"", b""
    else:
        raw_out, raw_err, timed_out = _communicate_with_stream(
            proc, timeout_seconds, stream_callback
        )

    duration_ms = int((time.monotonic() - started) * 1000)
    stdout, out_truncated = _truncate_output(_decode_console_output(raw_out or b""))
    stderr, err_truncated = _truncate_output(_decode_console_output(raw_err or b""))
    exit_code = proc.returncode

    # 执行后指纹：产出本次改动清单，并作为"下一次执行前的已快照基线"
    merged_after: dict[str, tuple[int, int]] = {}
    for scan_root in snapshot_roots:
        after_one = _scan_exec_tree(scan_root)
        with _exec_tree_state_lock:
            if after_one is None:
                # 降级/不可遍历：清基线，避免下次误判"已快照"
                _exec_tree_state.pop(scan_root, None)
            else:
                merged_after.update(after_one[0])
                _exec_tree_state[scan_root] = after_one[0]
    changes = _diff_exec_tree(before_state, merged_after or None, root=working_dir)

    result: dict[str, Any] = {
        "ok": (not timed_out) and exit_code == 0,
        "exit_code": exit_code,
        "stdout": stdout,
        "stderr": stderr,
        "shell": shell,
        "cwd": working_dir,
        "duration_ms": duration_ms,
        "truncated": out_truncated or err_truncated,
        "snapshot": snapshot_report,
    }
    if changes is not None:
        result["changes"] = changes
    # 自愈信号：命令失败/超时但已有文件被改动——最典型的"改坏了"场景，
    # 引导 Agent 自查并主动回滚（回滚是 Agent 的自主义务，不等用户提出）
    if changes and (
        changes.get("modified_count")
        or changes.get("created_count")
        or changes.get("removed_count")
    ) and (timed_out or exit_code != 0):
        result["recovery_hint"] = EXEC_RECOVERY_HINT
    if timed_out:
        result["timed_out"] = True
        result["error"] = f"命令执行超时（{timeout_seconds}s），已终止进程树"
    elif exit_code != 0:
        result["error"] = f"命令退出码 {exit_code}"
    return result


def _exec_stream_operation(payload: dict[str, Any], write_frame: Any) -> dict[str, Any]:
    """/exec_stream 端点：与 /exec 同一执行语义，额外按 NDJSON 回传增量输出。

    帧序列：``start``（命令/目录/Shell/task_id）→ 若干 ``stdout``/``stderr``（逐行）→
    ``result``（与 /exec 完全一致的最终 JSON）。快照、删除守卫、超时、改动清单
    全部复用 ``_exec_operation``，不维护第二套执行逻辑。

    ``task_id`` 用于远程停止：服务端在请求体里预生成 id，用户点停止时调用
    ``/exec_kill``，本端杀整棵进程树（与后台任务共用终止入口）。
    """
    command = str(payload.get("command") or "").strip()
    shell = str(payload.get("shell") or "gitbash").strip().lower() or "gitbash"
    task_id = str(payload.get("task_id") or "").strip()
    if not task_id:
        # 新协议：流式执行必须由服务端下发停止句柄；缺省直接拒绝，
        # 不生成临时 id（否则停止请求无 id 可杀，等于没有停止能力）。
        return {
            "ok": False,
            "error": "缺少 task_id：/exec_stream 必须携带服务端预生成的停止句柄",
            "error_code": "task_id_required",
        }
    task: dict[str, Any] = {
        "id": task_id,
        "status": "running",
        "proc": None,
        "kill_requested": False,
        "started_at": time.time(),
    }
    with _BACKGROUND_EXEC_LOCK:
        _STREAM_EXEC_TASKS[task_id] = task

    _root, working_dir, _allowed_roots, denied = _resolve_scope_context(payload)
    if not denied:
        write_frame(
            {
                "type": "start",
                "task_id": task_id,
                "command": command,
                "shell": shell,
                "cwd": working_dir,
            }
        )

    def _on_output(kind: str, chunk: bytes) -> None:
        text = _decode_console_output(chunk)
        if text:
            write_frame({"type": kind, "data": text})

    def _on_started(proc: Any) -> None:
        with _BACKGROUND_EXEC_LOCK:
            task["proc"] = proc
            kill_requested = bool(task.get("kill_requested"))
        if kill_requested:
            _kill_process_tree(proc)

    try:
        result = _exec_operation(
            payload, stream_callback=_on_output, on_started=_on_started
        )
        if task.get("kill_requested"):
            result["cancelled"] = True
            result["ok"] = False
            result["error"] = result.get("error") or "命令已被用户停止"
    finally:
        with _BACKGROUND_EXEC_LOCK:
            task["proc"] = None
            task["status"] = "finished"
            _STREAM_EXEC_TASKS.pop(task_id, None)
    write_frame({"type": "result", "result": result})
    return result


# ──────────────────────────────────────────────────────────────────────────────
# /exec_background 端点：后台任务注册表（启动即返回 / 状态查询 / 终止）
#
# 与 /exec 共用 `_exec_operation`（快照、删除守卫、超时、改动清单全部一致），
# 差别只在「不等待」：命令在 daemon 线程里跑，输出进有界缓冲，调用方拿 task_id
# 轮询 /exec_status。任务完成后再保留 TTL（默认 30 分钟）供查询，过期即回收。
# ──────────────────────────────────────────────────────────────────────────────

_BACKGROUND_EXEC_TASKS: dict[str, dict[str, Any]] = {}
# 前台流式执行的在跑命令（/exec_stream）：只用于远程停止，执行结束即摘除。
_STREAM_EXEC_TASKS: dict[str, dict[str, Any]] = {}
_BACKGROUND_EXEC_LOCK = threading.Lock()
_BACKGROUND_EXEC_TTL_SECONDS = 1800
_BACKGROUND_EXEC_PREVIEW_CHARS = 2000
_BACKGROUND_EXEC_PREVIEW_LINES = 20


def _purge_background_exec_tasks(now: float | None = None) -> None:
    """回收已结束且超过 TTL 的后台任务（只回收 finished，运行中的不动）。"""
    current = now or time.time()
    with _BACKGROUND_EXEC_LOCK:
        expired = [
            task_id
            for task_id, task in _BACKGROUND_EXEC_TASKS.items()
            if task.get("finished_at")
            and current - float(task["finished_at"]) > _BACKGROUND_EXEC_TTL_SECONDS
        ]
        for task_id in expired:
            _BACKGROUND_EXEC_TASKS.pop(task_id, None)


def _background_exec_preview(task: dict[str, Any]) -> tuple[str, int, bool]:
    """后台任务的输出预览（末尾 20 行 / 2000 字符）。"""
    with _BACKGROUND_EXEC_LOCK:
        text = "".join(task.get("output") or [])
    lines = text.splitlines()
    total_lines = len(lines)
    preview = "\n".join(lines[-_BACKGROUND_EXEC_PREVIEW_LINES:])
    truncated = (
        total_lines > _BACKGROUND_EXEC_PREVIEW_LINES
        or len(text) > _BACKGROUND_EXEC_PREVIEW_CHARS
    )
    if len(preview) > _BACKGROUND_EXEC_PREVIEW_CHARS:
        preview = preview[-_BACKGROUND_EXEC_PREVIEW_CHARS:]
    return preview, total_lines, truncated


def _exec_background_start(payload: dict[str, Any]) -> dict[str, Any]:
    """/exec_background：启动命令并立即返回 task_id（不等待执行完成）。"""
    command = str(payload.get("command") or "").strip()
    shell = str(payload.get("shell") or "gitbash").strip().lower() or "gitbash"
    if not command:
        return {"ok": False, "error": "命令不能为空"}
    if len(command) > TERMINAL_MAX_COMMAND_CHARS:
        return {"ok": False, "error": f"命令过长（上限 {TERMINAL_MAX_COMMAND_CHARS} 字符）"}
    _root, working_dir, _allowed_roots, denied = _resolve_scope_context(payload)
    if denied:
        return _scope_denied_response(denied)
    blocked = _find_blocked_delete(command, cwd=working_dir)
    if blocked:
        return {
            "ok": False,
            "blocked": True,
            "command": blocked["command"],
            "reason": blocked["reason"],
            "error": blocked["reason"],
        }
    executable, error = _resolve_terminal_shell(shell)
    if executable is None:
        return {"ok": False, "error": error, "shell": shell}

    _purge_background_exec_tasks()
    task_id = uuid.uuid4().hex
    task: dict[str, Any] = {
        "id": task_id,
        "status": "running",
        "command": command,
        "shell": shell,
        "cwd": working_dir,
        "output": [],
        "output_chars": 0,
        "exit_code": None,
        "result": None,
        "error": "",
        "started_at": time.time(),
        "finished_at": None,
        "last_output_at": None,
        "proc": None,
        "kill_requested": False,
    }
    with _BACKGROUND_EXEC_LOCK:
        _BACKGROUND_EXEC_TASKS[task_id] = task

    def _on_output(_kind: str, chunk: bytes) -> None:
        text = _decode_console_output(chunk)
        if not text:
            return
        with _BACKGROUND_EXEC_LOCK:
            task["output"].append(text)
            task["output_chars"] = int(task.get("output_chars") or 0) + len(text)
            task["last_output_at"] = time.time()
            # 有界缓冲：保留末尾 2× 上限字符（约 400k），避免长任务吃满内存
            if task["output_chars"] > TERMINAL_MAX_OUTPUT_CHARS * 2:
                joined = "".join(task["output"])[-TERMINAL_MAX_OUTPUT_CHARS:]
                task["output"] = [joined]
                task["output_chars"] = len(joined)

    def _on_started(proc: Any) -> None:
        with _BACKGROUND_EXEC_LOCK:
            task["proc"] = proc
            kill_requested = bool(task.get("kill_requested"))
        if kill_requested:
            # 终止请求早于 Popen：进程一起来就杀，避免"停止无效"
            _kill_process_tree(proc)

    def _runner() -> None:
        try:
            # 任务预算：服务端下发（admin runtime_limits）优先，缺省 4h；
            # 再夹到 env 绝对上限（默认 24h），admin 配错也不会拖垮设备进程。
            try:
                requested = int(
                    payload.get("job_timeout_seconds") or BACKGROUND_DEFAULT_TIMEOUT_SECONDS
                )
            except (TypeError, ValueError):
                requested = BACKGROUND_DEFAULT_TIMEOUT_SECONDS
            max_timeout = max(60, min(requested, BACKGROUND_MAX_TIMEOUT_SECONDS))
            result = _exec_operation(
                {**payload, "background": True},
                stream_callback=_on_output,
                on_started=_on_started,
                max_timeout=max_timeout,
            )
        except Exception as exc:  # noqa: BLE001 - 后台线程异常必须收敛成任务结果
            logger.exception("后台命令执行异常 task_id=%s", task_id)
            result = {"ok": False, "error": f"后台命令执行异常: {exc}"}
        with _BACKGROUND_EXEC_LOCK:
            task["proc"] = None
            task["result"] = result
            task["exit_code"] = result.get("exit_code")
            task["error"] = str(result.get("error") or "")
            task["status"] = "success" if result.get("ok") else "error"
            task["finished_at"] = time.time()
            if task.get("kill_requested") and not task["error"]:
                task["error"] = "任务已被用户停止"

    threading.Thread(target=_runner, daemon=True, name=f"exec-bg-{task_id[:8]}").start()
    return {
        "ok": True,
        "background": True,
        "task_id": task_id,
        "status": "running",
        "command": command,
        "shell": shell,
        "cwd": working_dir,
        "started_at": task["started_at"],
    }


def _exec_background_status(payload: dict[str, Any]) -> dict[str, Any]:
    """/exec_status：查询后台任务状态；完成时附带完整结果（含 changes/退出码）。"""
    task_id = str(payload.get("task_id") or "").strip()
    if not task_id:
        return {"ok": False, "error": "task_id 不能为空"}
    _purge_background_exec_tasks()
    with _BACKGROUND_EXEC_LOCK:
        task = _BACKGROUND_EXEC_TASKS.get(task_id)
    if not task:
        return {"ok": False, "error": "后台任务不存在或已过期（完成后保留 30 分钟）"}
    preview, total_lines, truncated = _background_exec_preview(task)
    status = str(task.get("status") or "running")
    if status == "running" and task.get("suspended"):
        status = "suspended"
    started_at = float(task.get("started_at") or 0)
    finished_at = float(task.get("finished_at") or 0)
    elapsed = (finished_at or time.time()) - started_at if started_at else 0.0
    response: dict[str, Any] = {
        "ok": True,
        "task_id": task_id,
        "status": status,
        "command": task.get("command") or "",
        "shell": task.get("shell") or "",
        "cwd": task.get("cwd") or "",
        "duration_ms": int(
            ((task.get("finished_at") or time.time()) - float(task.get("started_at") or 0)) * 1000
        ),
        "output_preview": preview,
        "output_lines": total_lines,
        "output_truncated": truncated,
        # 软预算：超过只提示、不杀任务（长任务正常跑，前端可据此显示「可停止」）
        "over_budget": bool(status in ("running", "suspended") and elapsed > BACKGROUND_SOFT_BUDGET_SECONDS),
        "soft_budget_seconds": BACKGROUND_SOFT_BUDGET_SECONDS,
        # 最近一次有输出的时间：用于区分「在跑」与「卡住无输出」
        "last_output_at": task.get("last_output_at"),
    }
    if status != "running":
        response["exit_code"] = task.get("exit_code")
        response["error"] = task.get("error") or ""
        response["result"] = task.get("result")
    return response


def _exec_background_kill(payload: dict[str, Any]) -> dict[str, Any]:
    """/exec_kill：终止后台任务（杀整棵进程树；未起来时登记 kill_requested）。"""
    task_id = str(payload.get("task_id") or "").strip()
    if not task_id:
        return {"ok": False, "error": "task_id 不能为空"}
    with _BACKGROUND_EXEC_LOCK:
        # 前台流式与后台任务共用终止入口：两者的执行/杀树语义完全一致
        task = _BACKGROUND_EXEC_TASKS.get(task_id) or _STREAM_EXEC_TASKS.get(task_id)
        if task is None:
            return {"ok": False, "error": "任务不存在或已结束"}
        if task.get("status") != "running":
            return {"ok": True, "task_id": task_id, "status": task.get("status")}
        task["kill_requested"] = True
        proc = task.get("proc")
    if proc is not None:
        _kill_process_tree(proc)
    return {"ok": True, "task_id": task_id, "status": "killing"}


def _suspend_process_tree(proc: "subprocess.Popen[bytes]") -> tuple[bool, str]:
    """挂起整棵进程树（psutil：Windows NtSuspendProcess / POSIX SIGSTOP）。

    先挂子进程再挂父进程，避免父进程挂起后子进程仍在产出输出。
    """
    try:
        import psutil

        root = psutil.Process(proc.pid)
        targets = list(root.children(recursive=True)) + [root]
        for target in reversed(targets):
            target.suspend()
        return True, ""
    except Exception as exc:
        return False, str(exc)


def _resume_process_tree(proc: "subprocess.Popen[bytes]") -> tuple[bool, str]:
    """恢复整棵进程树；顺序与挂起相反（先父后子）。"""
    try:
        import psutil

        root = psutil.Process(proc.pid)
        targets = [root] + list(root.children(recursive=True))
        for target in targets:
            target.resume()
        return True, ""
    except Exception as exc:
        return False, str(exc)


def _exec_background_pause(payload: dict[str, Any], *, resume: bool) -> dict[str, Any]:
    """/exec_pause / /exec_resume：进程级挂起与恢复（失败明确返回 unsupported）。"""
    task_id = str(payload.get("task_id") or "").strip()
    if not task_id:
        return {"ok": False, "error": "task_id 不能为空"}
    with _BACKGROUND_EXEC_LOCK:
        # 前台流式与后台任务共用终止入口：两者的执行/杀树语义完全一致
        task = _BACKGROUND_EXEC_TASKS.get(task_id) or _STREAM_EXEC_TASKS.get(task_id)
        if task is None:
            return {"ok": False, "error": "任务不存在或已结束"}
        if task.get("status") != "running":
            return {"ok": True, "task_id": task_id, "status": task.get("status")}
        suspended = bool(task.get("suspended"))
        proc = task.get("proc")
        if resume and not suspended:
            return {"ok": True, "task_id": task_id, "status": "running"}
        if not resume and suspended:
            return {"ok": True, "task_id": task_id, "status": "suspended"}
        if proc is None:
            return {"ok": False, "error": "进程尚未启动，无法挂起"}
    ok, error = (
        _resume_process_tree(proc) if resume else _suspend_process_tree(proc)
    )
    if not ok:
        return {
            "ok": False,
            "unsupported": True,
            "error": error or "当前系统不支持挂起进程",
        }
    with _BACKGROUND_EXEC_LOCK:
        task["suspended"] = not resume
    return {
        "ok": True,
        "task_id": task_id,
        "status": "running" if resume else "suspended",
    }


# ──────────────────────────────────────────────────────────────────────────────
# /system 端点：系统信息与系统操作（进程 / 显示器 / 注册表 / 剪贴板 / 通知）
#
# 安全模型：
# - 只读 op（process_list / display_info / registry_get / registry_list /
#   clipboard_get）无副作用，免确认；
# - 写 op（process_kill / registry_set / registry_delete / clipboard_set）由
#   平台侧工具确认卡把关，worker 侧再对不可恢复操作做 fail-closed 守卫
#   （关键系统进程黑名单、注册表敏感区域黑名单），命中即拒绝执行；
# - Windows 专属 op 在非 Windows 主机返回结构化错误（不在启动期硬依赖）。
# ──────────────────────────────────────────────────────────────────────────────

# 关键系统进程：终止会直接导致系统不稳定/崩溃，一律拒绝（名称不区分大小写）
_SYSTEM_PROTECTED_PROCESSES = frozenset({
    "system", "system idle process", "registry", "memory compression",
    "smss.exe", "csrss.exe", "wininit.exe", "winlogon.exe", "services.exe",
    "lsass.exe", "lsaiso.exe", "fontdrvhost.exe", "dwm.exe",
})

# 注册表敏感区域：写入/删除一律拒绝（按**路径段**精确匹配，避免 "Samsung" 被 "sam" 子串误伤）
_REGISTRY_WRITE_DENY_SEGMENTS = frozenset({
    "sam",                            # 账户数据库
    "security",                       # 安全策略
    "lsa",                            # 本地安全机构
    "winlogon",                       # 登录外壳 / 劫持高发点
    "image file execution options",   # IFEO 劫持高发点
    "policies",                       # 系统/用户策略（应走管理渠道）
})

_REGISTRY_WRITE_ALLOWED_HKLM_PREFIXES = ("software",)


def _system_require_windows() -> dict[str, Any] | None:
    """Windows 专属 op 的平台守卫（非 Windows 主机返回结构化错误）。"""
    if os.name != "nt":
        return {"ok": False, "error": "该操作仅支持 Windows 主机"}
    return None


def _system_process_list(payload: dict[str, Any]) -> dict[str, Any]:
    """列出本机进程（只读）：name_filter 子串过滤，sort_by=memory/cpu/name，limit<=50。"""
    try:
        import psutil
    except Exception:
        return {"ok": False, "error": "缺少 psutil 依赖（进程能力不可用）"}

    sort_by = str(payload.get("sort_by") or "memory").strip().lower()
    if sort_by not in {"memory", "cpu", "name"}:
        sort_by = "memory"
    try:
        limit = int(payload.get("limit") or 20)
    except (TypeError, ValueError):
        limit = 20
    limit = max(1, min(limit, 50))
    name_filter = str(payload.get("name_filter") or "").strip().lower()

    rows: list[dict[str, Any]] = []
    try:
        # cpu_percent 首次调用恒为 0：先对全部进程预热，再间隔采样取值
        for proc in psutil.process_iter(["pid", "name"]):
            try:
                proc.cpu_percent(None)
            except Exception:
                continue
        time.sleep(0.2)
        for proc in psutil.process_iter(["pid", "name", "memory_info"]):
            try:
                name = str(proc.info.get("name") or "")
                if name_filter and name_filter not in name.lower():
                    continue
                memory_info = proc.info.get("memory_info")
                rows.append({
                    "pid": int(proc.info.get("pid") or 0),
                    "name": name,
                    "cpu_percent": round(float(proc.cpu_percent(None) or 0.0), 1),
                    "memory_mb": round((getattr(memory_info, "rss", 0) or 0) / (1024 * 1024), 1),
                })
            except Exception:
                continue
    except Exception as exc:
        return {"ok": False, "error": f"读取进程列表失败: {exc}"}

    if sort_by == "name":
        rows.sort(key=lambda row: row["name"].lower())
    elif sort_by == "cpu":
        rows.sort(key=lambda row: row["cpu_percent"], reverse=True)
    else:
        rows.sort(key=lambda row: row["memory_mb"], reverse=True)
    return {"ok": True, "processes": rows[:limit], "total": len(rows), "sort_by": sort_by}


def _system_display_info(payload: dict[str, Any]) -> dict[str, Any]:
    """报告显示器布局与 DPI（只读）。"""
    del payload
    guard = _system_require_windows()
    if guard:
        return guard
    import ctypes
    from ctypes import wintypes

    # best-effort：让枚举结果使用物理像素坐标（与截图/交互坐标一致；失败忽略）
    try:
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except Exception:
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            pass

    user32 = ctypes.windll.user32
    shcore = getattr(ctypes.windll, "shcore", None)

    class RECT(ctypes.Structure):
        _fields_ = [
            ("left", wintypes.LONG),
            ("top", wintypes.LONG),
            ("right", wintypes.LONG),
            ("bottom", wintypes.LONG),
        ]

    class MONITORINFOEXW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("rcMonitor", RECT),
            ("rcWork", RECT),
            ("dwFlags", wintypes.DWORD),
            ("szDevice", wintypes.WCHAR * 32),
        ]

    monitors: list[dict[str, Any]] = []
    monitor_enum_proc = ctypes.WINFUNCTYPE(
        ctypes.c_int, wintypes.HANDLE, wintypes.HDC, ctypes.POINTER(RECT), wintypes.LPARAM
    )

    def _collect(hmonitor, _hdc, _rect, _lparam):
        info = MONITORINFOEXW()
        info.cbSize = ctypes.sizeof(MONITORINFOEXW)
        if not user32.GetMonitorInfoW(hmonitor, ctypes.byref(info)):
            return 1
        dpi_x = 96
        if shcore is not None:
            try:
                dx, dy = wintypes.UINT(), wintypes.UINT()
                if shcore.GetDpiForMonitor(hmonitor, 0, ctypes.byref(dx), ctypes.byref(dy)) == 0 and dx.value:
                    dpi_x = int(dx.value)
            except Exception:
                pass
        bounds = info.rcMonitor
        work = info.rcWork
        monitors.append({
            "index": len(monitors),
            "device": str(info.szDevice),
            "primary": bool(info.dwFlags & 1),
            "resolution": f"{bounds.right - bounds.left}x{bounds.bottom - bounds.top}",
            "bounds": {
                "left": bounds.left,
                "top": bounds.top,
                "right": bounds.right,
                "bottom": bounds.bottom,
            },
            "work_area": {
                "left": work.left,
                "top": work.top,
                "right": work.right,
                "bottom": work.bottom,
            },
            "effective_dpi": dpi_x,
            "scale": round(dpi_x / 96.0, 2),
        })
        return 1

    try:
        user32.EnumDisplayMonitors(None, None, monitor_enum_proc(_collect), 0)
    except Exception as exc:
        return {"ok": False, "error": f"读取显示器信息失败: {exc}"}
    return {"ok": True, "monitors": monitors, "count": len(monitors)}


def _registry_hive_value(name: str):
    """解析 hive 名到 winreg 常量（仅 Windows；调用方需先过平台守卫）。"""
    import winreg

    hives = {
        "HKCU": winreg.HKEY_CURRENT_USER,
        "HKLM": winreg.HKEY_LOCAL_MACHINE,
    }
    return hives.get(str(name or "").strip().upper())


def _registry_value_to_json(value: Any) -> Any:
    if isinstance(value, bytes):
        return value.hex()
    if isinstance(value, list):
        return [str(item) for item in value]
    return value


def _registry_type_name(value_type: int) -> str:
    import winreg

    for name in (
        "REG_SZ", "REG_EXPAND_SZ", "REG_BINARY", "REG_DWORD",
        "REG_QWORD", "REG_MULTI_SZ", "REG_NONE",
    ):
        if getattr(winreg, name, None) == value_type:
            return name
    return f"UNKNOWN({value_type})"


def _system_registry_get(payload: dict[str, Any]) -> dict[str, Any]:
    """读取注册表单个值（只读）。"""
    guard = _system_require_windows()
    if guard:
        return guard
    import winreg

    hive = _registry_hive_value(str(payload.get("hive") or "HKCU"))
    if hive is None:
        return {"ok": False, "error": "hive 仅支持 HKCU/HKLM"}
    path = str(payload.get("path") or "").strip()
    if not path:
        return {"ok": False, "error": "path 不能为空"}
    name = str(payload.get("name") or "").strip()
    try:
        with winreg.OpenKey(hive, path, 0, winreg.KEY_READ) as key:
            value, value_type = winreg.QueryValueEx(key, name)
    except FileNotFoundError:
        return {"ok": True, "exists": False}
    except OSError as exc:
        return {"ok": False, "error": f"读取注册表失败: {exc}"}
    return {
        "ok": True,
        "exists": True,
        "value": _registry_value_to_json(value),
        "type": _registry_type_name(value_type),
    }


def _system_registry_list(payload: dict[str, Any]) -> dict[str, Any]:
    """列出注册表键的子键与值（只读，单键上限 200 条）。"""
    guard = _system_require_windows()
    if guard:
        return guard
    import winreg

    hive = _registry_hive_value(str(payload.get("hive") or "HKCU"))
    if hive is None:
        return {"ok": False, "error": "hive 仅支持 HKCU/HKLM"}
    path = str(payload.get("path") or "").strip()
    if not path:
        return {"ok": False, "error": "path 不能为空"}

    subkeys: list[str] = []
    values: list[dict[str, Any]] = []
    try:
        with winreg.OpenKey(hive, path, 0, winreg.KEY_READ) as key:
            index = 0
            while len(subkeys) < 200:
                try:
                    subkeys.append(winreg.EnumKey(key, index))
                except OSError:
                    break
                index += 1
            index = 0
            while len(values) < 200:
                try:
                    value_name, value, value_type = winreg.EnumValue(key, index)
                except OSError:
                    break
                values.append({
                    "name": str(value_name),
                    "type": _registry_type_name(value_type),
                    "value": _registry_value_to_json(value),
                })
                index += 1
    except FileNotFoundError:
        return {"ok": True, "exists": False, "subkeys": [], "values": []}
    except OSError as exc:
        return {"ok": False, "error": f"读取注册表失败: {exc}"}
    return {"ok": True, "exists": True, "subkeys": subkeys, "values": values}


def _system_clipboard_get(payload: dict[str, Any]) -> dict[str, Any]:
    """读取系统剪贴板文本（只读；内容会进入对话上下文）。"""
    del payload
    try:
        import pyperclip
    except Exception:
        return {"ok": False, "error": "缺少剪贴板依赖（pyperclip）"}
    try:
        text = str(pyperclip.paste() or "")
    except Exception as exc:
        return {"ok": False, "error": f"读取剪贴板失败: {exc}"}
    return {"ok": True, "text": text, "length": len(text)}


def _system_clipboard_set(payload: dict[str, Any]) -> dict[str, Any]:
    """写入系统剪贴板文本（上限 10000 字符）。"""
    text = str(payload.get("text") or "")
    if not text:
        return {"ok": False, "error": "text 不能为空"}
    if len(text) > 10000:
        return {"ok": False, "error": "text 超长（上限 10000 字符）"}
    try:
        import pyperclip
    except Exception:
        return {"ok": False, "error": "缺少剪贴板依赖（pyperclip）"}
    try:
        pyperclip.copy(text)
    except Exception as exc:
        return {"ok": False, "error": f"写入剪贴板失败: {exc}"}
    return {"ok": True, "length": len(text)}


def _system_notify(payload: dict[str, Any]) -> dict[str, Any]:
    """发送 Windows 系统通知（toast）。文本经 base64 传递，避免 PowerShell 引号与编码坑。"""
    guard = _system_require_windows()
    if guard:
        return guard
    title = str(payload.get("title") or "").strip() or "钰见我"
    message = str(payload.get("message") or "").strip()
    if not message:
        return {"ok": False, "error": "message 不能为空"}
    title = title[:64]
    message = message[:256]
    title_b64 = base64.b64encode(title.encode("utf-8")).decode("ascii")
    message_b64 = base64.b64encode(message.encode("utf-8")).decode("ascii")
    script = (
        "$ErrorActionPreference='Stop';"
        f"$title=[Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('{title_b64}'));"
        f"$msg=[Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('{message_b64}'));"
        "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null;"
        "$tpl=[Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent("
        "[Windows.UI.Notifications.ToastTemplateType]::ToastText02);"
        "$texts=$tpl.GetElementsByTagName('text');"
        "$texts.Item(0).AppendChild($tpl.CreateTextNode($title)) | Out-Null;"
        "$texts.Item(1).AppendChild($tpl.CreateTextNode($msg)) | Out-Null;"
        "$toast=New-Object Windows.UI.Notifications.ToastNotification $tpl;"
        "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('钰见我').Show($toast);"
    )
    try:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True,
            timeout=20,
        )
    except Exception as exc:
        return {"ok": False, "error": f"发送系统通知失败: {exc}"}
    if proc.returncode != 0:
        stderr = (proc.stderr or b"").decode("utf-8", "replace").strip()[:300]
        return {"ok": False, "error": f"发送系统通知失败: {stderr or f'退出码 {proc.returncode}'}"}
    return {"ok": True}


def _process_kill_block_reason(pid: int, name: str) -> str:
    """进程终止守卫：返回拒绝原因（空字符串=放行）。fail-closed。

    保护对象：PID 0/4（系统空闲与内核）、worker 自身、worker 父进程（桌面端宿主）、
    受保护名单内的系统关键进程（终止会直接导致系统不稳定）。
    """
    if pid in (0, 4):
        return "系统关键进程（PID 0/4，终止会导致系统不稳定）"
    if pid == os.getpid():
        return "本机 worker 自身进程"
    if pid == os.getppid():
        return "桌面端宿主进程（worker 的父进程）"
    if str(name or "").strip().lower() in _SYSTEM_PROTECTED_PROCESSES:
        return f"系统关键进程（受保护名单: {name}）"
    return ""


def _registry_write_block_reason(hive_name: str, path: str) -> str:
    """注册表写入/删除守卫：返回拒绝原因（空字符串=放行）。fail-closed。

    规则：敏感路径段（SAM/SECURITY/Lsa/Winlogon/IFEO/Policies）一律拒绝；
    HKLM 仅允许 Software 子树；HKCU 允许（用户级配置）。
    """
    normalized = str(path or "").strip().replace("/", "\\")
    if not normalized:
        return "path 不能为空"
    segments = [seg.strip().lower() for seg in normalized.split("\\") if seg.strip()]
    for segment in segments:
        if segment in _REGISTRY_WRITE_DENY_SEGMENTS:
            return f"注册表敏感区域（{segment}）禁止写入"
    hive = str(hive_name or "").strip().upper()
    if hive == "HKCU":
        return ""
    if hive == "HKLM":
        if segments and segments[0] in _REGISTRY_WRITE_ALLOWED_HKLM_PREFIXES:
            return ""
        return "HKLM 仅允许写入 Software 子树"
    return "hive 仅支持 HKCU/HKLM"


def _system_process_kill(payload: dict[str, Any]) -> dict[str, Any]:
    """终止进程（平台侧确认后调用；worker 侧对关键进程 fail-closed 拒绝）。"""
    try:
        import psutil
    except Exception:
        return {"ok": False, "error": "缺少 psutil 依赖（进程能力不可用）"}

    raw_pid = payload.get("pid")
    name = str(payload.get("name") or "").strip()
    force = bool(payload.get("force"))
    if raw_pid in (None, "") and not name:
        return {"ok": False, "error": "pid 或 name 必须提供其一"}

    targets: list[Any] = []
    try:
        if raw_pid not in (None, ""):
            try:
                targets.append(psutil.Process(int(raw_pid)))
            except psutil.NoSuchProcess:
                return {"ok": False, "error": f"进程不存在: PID {raw_pid}"}
        else:
            for proc in psutil.process_iter(["pid", "name"]):
                try:
                    if str(proc.info.get("name") or "").lower() == name.lower():
                        targets.append(proc)
                except Exception:
                    continue
            if not targets:
                return {"ok": False, "error": f"未找到名为 {name} 的进程"}
    except (TypeError, ValueError):
        return {"ok": False, "error": "pid 必须为整数"}
    except Exception as exc:
        return {"ok": False, "error": f"定位进程失败: {exc}"}

    killed: list[dict[str, Any]] = []
    blocked: list[dict[str, Any]] = []
    for proc in targets:
        try:
            target_pid = int(proc.pid)
            target_name = str(proc.name() or "")
        except Exception:
            continue
        reason = _process_kill_block_reason(target_pid, target_name)
        if reason:
            blocked.append({"pid": target_pid, "name": target_name, "reason": reason})
            continue
        try:
            if force:
                proc.kill()
            else:
                proc.terminate()
            killed.append({"pid": target_pid, "name": target_name})
        except Exception as exc:
            blocked.append({"pid": target_pid, "name": target_name, "reason": f"终止失败: {exc}"})

    if not killed:
        return {
            "ok": False,
            "blocked": True,
            "reason": "所有目标进程均被守卫拒绝或终止失败",
            "blocked_targets": blocked,
        }
    return {"ok": True, "killed": killed, "blocked_targets": blocked}


def _system_registry_set(payload: dict[str, Any]) -> dict[str, Any]:
    """写入/更新注册表值（平台侧确认后调用；worker 侧守卫 fail-closed）。"""
    guard = _system_require_windows()
    if guard:
        return guard
    import winreg

    hive_name = str(payload.get("hive") or "HKCU")
    path = str(payload.get("path") or "").strip()
    name = str(payload.get("name") or "")
    value_type_name = str(payload.get("type") or "REG_SZ").strip().upper()

    reason = _registry_write_block_reason(hive_name, path)
    if reason:
        return {"ok": False, "blocked": True, "reason": reason}
    hive = _registry_hive_value(hive_name)
    if hive is None:
        return {"ok": False, "error": "hive 仅支持 HKCU/HKLM"}

    supported_types = {
        "REG_SZ": (winreg.REG_SZ, str),
        "REG_EXPAND_SZ": (winreg.REG_EXPAND_SZ, str),
        "REG_DWORD": (winreg.REG_DWORD, int),
        "REG_QWORD": (winreg.REG_QWORD, int),
    }
    if value_type_name not in supported_types:
        return {"ok": False, "error": "type 仅支持 REG_SZ/REG_EXPAND_SZ/REG_DWORD/REG_QWORD"}
    reg_type, caster = supported_types[value_type_name]
    try:
        cast_value = caster(payload.get("value"))
    except (TypeError, ValueError):
        return {"ok": False, "error": f"value 与类型 {value_type_name} 不匹配"}
    try:
        with winreg.CreateKeyEx(hive, path, 0, winreg.KEY_SET_VALUE) as key:
            winreg.SetValueEx(key, name, 0, reg_type, cast_value)
    except OSError as exc:
        return {"ok": False, "error": f"写入注册表失败: {exc}"}
    return {"ok": True, "hive": hive_name.strip().upper(), "path": path, "name": name, "type": value_type_name}


def _system_registry_delete(payload: dict[str, Any]) -> dict[str, Any]:
    """删除注册表值或空键（不递归；平台侧确认后调用，worker 侧守卫 fail-closed）。"""
    guard = _system_require_windows()
    if guard:
        return guard
    import winreg

    hive_name = str(payload.get("hive") or "HKCU")
    path = str(payload.get("path") or "").strip()
    name = str(payload.get("name") or "")

    reason = _registry_write_block_reason(hive_name, path)
    if reason:
        return {"ok": False, "blocked": True, "reason": reason}
    hive = _registry_hive_value(hive_name)
    if hive is None:
        return {"ok": False, "error": "hive 仅支持 HKCU/HKLM"}

    try:
        if name:
            with winreg.OpenKey(hive, path, 0, winreg.KEY_SET_VALUE) as key:
                winreg.DeleteValue(key, name)
            return {"ok": True, "deleted": "value", "path": path, "name": name}
        winreg.DeleteKey(hive, path)
        return {"ok": True, "deleted": "key", "path": path}
    except FileNotFoundError:
        return {"ok": True, "deleted": "none", "reason": "目标不存在（已幂等）"}
    except OSError as exc:
        return {"ok": False, "error": f"删除注册表失败: {exc}（非空键需先删除其子键与值，本工具不递归）"}


def _system_operation(payload: dict[str, Any]) -> dict[str, Any]:
    op = str(payload.get("op") or "").strip().lower()
    if op == "process_list":
        return _system_process_list(payload)
    if op == "process_kill":
        return _system_process_kill(payload)
    if op == "display_info":
        return _system_display_info(payload)
    if op == "registry_get":
        return _system_registry_get(payload)
    if op == "registry_list":
        return _system_registry_list(payload)
    if op == "registry_set":
        return _system_registry_set(payload)
    if op == "registry_delete":
        return _system_registry_delete(payload)
    if op == "clipboard_get":
        return _system_clipboard_get(payload)
    if op == "clipboard_set":
        return _system_clipboard_set(payload)
    if op == "notify":
        return _system_notify(payload)
    return {
        "ok": False,
        "error": (
            "op 必须为 process_list/process_kill/display_info/registry_get/registry_list/"
            "registry_set/registry_delete/clipboard_get/clipboard_set/notify"
        ),
    }


def _cleanup_operation(payload: dict[str, Any]) -> dict[str, Any]:
    """C 盘清理端点：list/scan/clean（白名单根目录 + 时间阈值 + 保护名单）。

    删除为**永久删除**（清理的意义就是释放空间），因此仅允许清理下方登记的
    临时/缓存/日志目录；用户文档目录、链接目录、保护扩展名一律跳过；
    report_only 分类（pagefile/WinSxS/DriverStore/Windows.old/.NET 映像）只统计体积。
    """
    try:
        from scripts.os_cleanup import clean_categories, list_categories, scan_categories
    except ImportError:  # 直接以脚本方式运行（非包导入）时的回退
        from os_cleanup import clean_categories, list_categories, scan_categories  # type: ignore

    op = str(payload.get("op") or "").strip().lower()
    categories = payload.get("categories") or []
    if not isinstance(categories, list):
        return {"ok": False, "error": "categories 必须为字符串数组"}
    try:
        min_age_hours = max(int(payload.get("min_age_hours") or 0), 0)
        max_files = max(int(payload.get("max_files") or 200000), 1)
    except (TypeError, ValueError):
        return {"ok": False, "error": "min_age_hours/max_files 必须为整数"}
    if op == "list":
        return list_categories()
    if op == "scan":
        return scan_categories(categories, min_age_hours=min_age_hours)
    if op == "clean":
        if not bool(payload.get("confirm")):
            return {"ok": False, "error": "clean 需要 confirm=true（请先 scan 并把清单交给用户确认）"}
        return clean_categories(
            categories,
            min_age_hours=min_age_hours,
            max_files=max_files,
        )
    return {"ok": False, "error": "op 必须为 list/scan/clean"}


def _mover_operation(payload: dict[str, Any]) -> dict[str, Any]:
    """软件搬家端点：list_drives/scan/move/rollback/list_moves。

    原理：robocopy 复制到目标盘 → 删除原目录 → 原路径建 junction（程序绝对路径不变）；
    全过程记录 manifest 可回滚。move/rollback 需 confirm=true；系统区域、系统组件、
    被服务引用的程序与运行中的程序一律拒绝。
    """
    try:
        from scripts.os_app_mover import move_operation
    except ImportError:  # 直接以脚本方式运行（非包导入）时的回退
        from os_app_mover import move_operation  # type: ignore

    return move_operation(payload)


def _defrag_operation(payload: dict[str, Any]) -> dict[str, Any]:
    """磁盘碎片整理端点：list_volumes/analyze/optimize/status。

    走 Windows 官方 defrag.exe：analyze 只读（/A），optimize（/O 或 /D /X /K /L）
    需管理员权限与 confirm=true；仅允许固定本地盘。
    """
    try:
        from scripts.os_disk_defrag import defrag_operation
    except ImportError:  # 直接以脚本方式运行（非包导入）时的回退
        from os_disk_defrag import defrag_operation  # type: ignore

    return defrag_operation(payload)


# ---------------------------------------------------------------------------
# 按需提权（2026-12-03）：单次管理员子进程
# ---------------------------------------------------------------------------
#
# 为什么不让整包 requireAdministrator（用户已否决方案 A）：
#   - 每次启动弹 UAC，比「看不懂命令行」更劝退；
#   - 主进程+worker+全部工具都在 admin 上下文 → 一次误删的权限范围从用户目录
#     变成整个系统盘，现有 needs_admin fail-closed 检测也会恒为 True 而失效。
#
# 本实现：只在某个具体动作上提权一次。父 worker（普通权限）经 ShellExecuteW
# "runas" 拉起**短命子进程**执行单个 purpose，结果写 stdout 后退出，不监听端口、
# 不常驻、不缓存授权。

#: 允许经提权执行的端点（**白名单**，非任意命令）。
#:
#: 收 `/exec` 是有意的：用户要的正是「命令行操作也能按需提权」。但 `/exec`
#: 在子进程里同样走既有删除命令守卫（rm/del/rd/Remove-Item 等 fail-closed），
#: 「删除只进回收站」的治理不因提权而松动。
#:
#: 不收 `/elevate` 自身 —— 否则等于提供提权放大器（子进程再拉起子进程）。
ELEVATABLE_PURPOSES = frozenset({
    "/file",
    "/recycle",
    "/snapshot",
    "/exec",
    "/exec_stream",
    "/system",
    "/cleanup",
    "/mover",
    "/defrag",
})

#: 提权子进程的环境变量名：父进程把本次要执行的 purpose/payload 经此传递，
#: 避免走命令行参数被 shell 解析（payload 里有引号/反斜杠/中文）。
ELEVATED_PAYLOAD_ENV = "OS_AUTOMATION_ELEVATED_PAYLOAD"
#: 提权子进程把执行结果 JSON 写到此路径（父进程指定），父进程轮询读取。
#: 不用 stdout：ShellExecuteW 无法重定向子进程输出。
ELEVATED_RESULT_ENV = "OS_AUTOMATION_ELEVATED_RESULT"

#: 单次提权执行的默认超时（秒）。父进程等待子进程的上限。
_DEFAULT_ELEVATE_TIMEOUT_SECONDS = 1800


def _elevation_supported() -> tuple[bool, str]:
    """当前平台能否做非交互提权。

    - Windows：能（ShellExecuteW + runas）；
    - Linux/macOS：`sudo` 需要 tty，非交互场景不可行 —— 明确不支持，
      **不假装成功**（与「说不能和说能一样要核实」同源）。
    """
    if os.name == "nt":
        return True, ""
    return False, "按需提权目前仅支持 Windows（Linux/macOS 的 sudo 需要交互终端）"


def _worker_exe_command() -> list[str]:
    """构造「以单次模式重启自己」的命令前缀。

    打包场景（桌面端）是 `yujianwo-worker.exe os ...`；开发模式是
    `python scripts/worker_super.py os ...`。两种都走 `os --elevated-once`。
    """
    import sys

    exe = sys.executable or ""
    frozen = bool(getattr(sys, "frozen", False))
    argv0 = sys.argv[0] if sys.argv else ""
    # PyInstaller 打包：sys.executable 是 yujianwo-worker.exe
    if frozen or str(argv0).lower().endswith(".exe"):
        return [exe, "os", "--elevated-once"]
    # 开发模式：从 worker_super 再走一次会更绕，直接跑本脚本
    return [exe, os.path.abspath(__file__), "--elevated-once"]


def _run_elevated_child(
    *,
    purpose: str,
    payload: dict[str, Any],
    timeout_seconds: int = _DEFAULT_ELEVATE_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    """经 UAC 拉起单次管理员子进程执行一个 purpose，并收集其执行结果。

    结果回传：子进程把结果 JSON 写入父进程指定的临时文件（路径经环境变量下发）。
    **不用 stdout**：ShellExecuteW 无法重定向子进程 stdout，且窗口隐藏时也读不到。

    Returns:
        ``{"ok": bool, "status": "succeeded"|"cancelled"|"rejected"|"unsupported"|
        "failed"|"timeout", "result": {…}, "error": str}``

    Raises:
        不抛：所有失败都转成结构化结果，由工具侧给出可读文案。
    """
    import base64
    import ctypes
    import tempfile
    import time as _time

    supported, reason = _elevation_supported()
    if not supported:
        return {"ok": False, "status": "unsupported", "error": reason}

    normalized = str(purpose or "").strip()
    if normalized not in ELEVATABLE_PURPOSES:
        return {
            "ok": False,
            "status": "rejected",
            "error": (
                f"不允许提权执行 {normalized or '（空）'!r}；"
                f"可提权端点：{sorted(ELEVATABLE_PURPOSES)}"
            ),
        }

    envelope = json.dumps(
        {"purpose": normalized, "payload": payload or {}},
        ensure_ascii=False,
        default=str,
    )
    encoded = base64.b64encode(envelope.encode("utf-8")).decode("ascii")

    cmd_prefix = _worker_exe_command()

    # 载荷与结果文件**必须走命令行参数**，不能靠环境变量。
    # 2026-12-03 实测：ShellExecuteW("runas") 经 UAC 代理进程重启子进程，
    # 调用方对 os.environ 的修改**不会被继承**——子进程读到空载荷，报
    # 「缺少提权载荷」后立即退出，父进程只能等到超时。
    result_file = Path(tempfile.gettempdir()) / f"yujianwo-elevated-{uuid.uuid4().hex}.json"
    params = " ".join(
        [f'"{part}"' for part in cmd_prefix[1:]]
        + [f'--elevated-payload "{encoded}"', f'--elevated-result "{result_file}"']
    )

    try:
        rc = int(
            ctypes.windll.shell32.ShellExecuteW(
                None, "runas", cmd_prefix[0], params, None, 0  # SW_HIDE
            )
        )
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "status": "failed", "error": f"拉起管理员进程异常：{exc}"}

    # ShellExecuteW 返回 >32 才是成功；<=32 是错误码（5 = 用户在 UAC 点了「否」）
    if rc <= 32:
        if rc in (0, 5):
            return {
                "ok": False,
                "status": "cancelled",
                "error": "你取消了系统授权，这一步没有执行。",
            }
        return {
            "ok": False,
            "status": "failed",
            "error": f"拉起管理员进程失败（ShellExecuteW 返回 {rc}）",
        }

    # 轮询等待结果文件（子进程跑完才写）
    deadline = _time.monotonic() + max(30, int(timeout_seconds or 0))
    while _time.monotonic() < deadline:
        if result_file.exists():
            break
        _time.sleep(0.4)

    try:
        if not result_file.exists():
            return {
                "ok": False,
                "status": "timeout",
                "error": (
                    "管理员进程超时未返回结果（任务可能仍在后台执行，"
                    "请稍后查看系统状态确认）"
                ),
            }
        text = result_file.read_text(encoding="utf-8", errors="replace")
        result = json.loads(text) if text.strip() else {}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "status": "failed", "error": f"读取提权结果失败：{exc}"}
    finally:
        try:
            result_file.unlink(missing_ok=True)
        except Exception:  # noqa: BLE001
            pass

    if not isinstance(result, dict):
        return {"ok": False, "status": "failed", "error": "提权结果格式异常"}
    return {
        "ok": bool(result.get("ok")),
        "status": "succeeded" if result.get("ok") else "failed",
        "result": result,
        "error": "" if result.get("ok") else str(result.get("error") or "执行失败"),
    }


def _execute_one_purpose(purpose: str, payload: dict[str, Any]) -> dict[str, Any]:
    """单次模式下的分派：按 purpose 调对应 operation（复用既有实现与守卫）。"""
    handlers = {
        "/file": _file_operation,
        "/recycle": _recycle_operation,
        "/snapshot": _snapshot_operation,
        "/exec": _exec_operation,
        "/system": _system_operation,
        "/cleanup": _cleanup_operation,
        "/mover": _mover_operation,
        "/defrag": _defrag_operation,
    }
    handler = handlers.get(str(purpose or "").strip())
    if handler is None:
        return {"ok": False, "error": f"单次模式不支持端点：{purpose}"}
    return handler(payload)


def _run_elevated_once(payload_arg: str = "", result_arg: str = "") -> int:
    """`--elevated-once` 入口：执行一个 purpose 后退出（不监听端口、不常驻）。

    子进程以管理员身份运行，因此这里**不做**额外的权限判断（父进程已校验白名单），
    但**保留**既有全部安全守卫：purpose 对应的 operation 内部照旧做删除守卫、
    快照、超时与输出限长。
    """
    import base64 as _b64
    import sys

    # 载荷优先取命令行参数（可靠），环境变量仅作向后兼容/手工调试兜底。
    # 为什么不用环境变量：ShellExecuteW("runas") 经 UAC 代理会重置子进程环境，
    # 父进程对 os.environ 的修改传不进去（2026-12-03 实测：「缺少提权载荷」）。
    raw = str(payload_arg or "").strip() or os.environ.get(ELEVATED_PAYLOAD_ENV, "").strip()
    if not raw:
        print("缺少提权载荷（--elevated-payload）", file=sys.stderr)
        return 2
    try:
        envelope = json.loads(_b64.b64decode(raw).decode("utf-8"))
    except Exception as exc:  # noqa: BLE001
        print(f"提权载荷解析失败：{exc}", file=sys.stderr)
        return 2

    purpose = str(envelope.get("purpose") or "").strip()
    payload = envelope.get("payload") or {}
    if purpose not in ELEVATABLE_PURPOSES:
        print(f"拒绝执行未授权端点：{purpose}", file=sys.stderr)
        return 2

    try:
        result = _execute_one_purpose(purpose, payload if isinstance(payload, dict) else {})
    except Exception as exc:  # noqa: BLE001
        logger.exception("提权单次执行异常")
        result = {"ok": False, "error": str(exc)}

    # 结果写父进程指定的文件；缺失则退回 stdout（便于手工排障）
    result_path = str(result_arg or "").strip() or os.environ.get(ELEVATED_RESULT_ENV, "").strip()
    body = json.dumps(result, ensure_ascii=False, default=str)
    if result_path:
        try:
            Path(result_path).write_text(body, encoding="utf-8")
        except Exception as exc:  # noqa: BLE001
            print(f"写入结果文件失败：{exc}", file=sys.stderr)
            print(body, flush=True)
            return 1
    else:
        print(body, flush=True)
    return 0 if bool((result or {}).get("ok")) else 1


class OsAutomationHandler(BaseHTTPRequestHandler):
    server_version = "YujianwoOSAutomation/0.1"

    def log_message(self, _format: str, *args: Any) -> None:
        logger.info("%s - %s", self.address_string(), _format % args)

    def _send_json(self, status: int, payload: dict[str, Any]) -> None:
        body = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _stream_exec(self, payload: dict[str, Any]) -> None:
        """/exec_stream：以 NDJSON 回传增量输出（start → stdout/stderr → result）。

        与 /exec 共用 `_exec_operation` 的执行/快照/守卫语义；HTTP/1.0 连接在
        响应结束（result 帧或客户端断开）后关闭，不需要 Content-Length/chunked。
        """
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()

        def write_frame(frame: dict[str, Any]) -> None:
            self.wfile.write(
                (json.dumps(frame, ensure_ascii=False, default=str) + "\n").encode("utf-8")
            )
            self.wfile.flush()

        try:
            _exec_stream_operation(payload, write_frame)
        except (BrokenPipeError, ConnectionResetError):
            logger.info("exec_stream 客户端断开，命令按自然结束/超时收尾")
        except Exception as exc:  # noqa: BLE001 - 保证任何异常都有终态帧或日志
            logger.exception("exec_stream 执行异常")
            try:
                write_frame({"type": "result", "result": {"ok": False, "error": str(exc)}})
            except Exception:  # noqa: BLE001
                pass

    def _authorized(self) -> bool:
        expected = _env("OS_AUTOMATION_TOKEN")
        if not expected:
            return False
        header = self.headers.get("Authorization", "")
        if not header.lower().startswith("bearer "):
            return False
        supplied = header[7:].strip()
        return hmac.compare_digest(supplied, expected)

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path != "/health":
            self._send_json(404, {"ok": False, "error": "not_found"})
            return
        if not self._authorized():
            self._send_json(401, {"ok": False, "error": "unauthorized"})
            return
        shells = {
            name: os.path.isfile(exe) if exe else False
            for name in ("cmd", "gitbash")
            for exe, _err in [_resolve_terminal_shell(name)]
        }
        self._send_json(
            200,
            {
                "ok": True,
                "status": "ready",
                "os": os.name,
                "pid": os.getpid(),
                "token_configured": bool(_env("OS_AUTOMATION_TOKEN")),
                "terminal_shells": shells,
            },
        )

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path not in {
            "/file", "/recycle", "/snapshot", "/exec", "/exec_stream", "/exec_background",
            "/exec_status", "/exec_kill", "/system", "/cleanup", "/mover", "/defrag",
            # 按需提权（2026-12-03）：父 worker 普通权限，仅投递「拉起一次管理员子进程」
            "/elevate",
        }:
            self._send_json(404, {"ok": False, "error": "not_found"})
            return
        if not self._authorized():
            self._send_json(401, {"ok": False, "error": "unauthorized"})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            payload = json.loads(self.rfile.read(length) or b"{}")
        except Exception:
            self._send_json(400, {"ok": False, "error": "invalid_json"})
            return

        try:
            if parsed.path == "/file":
                result = _file_operation(payload)
                self._send_json(200, result)
                return
            if parsed.path == "/recycle":
                result = _recycle_operation(payload)
                self._send_json(200, result)
                return
            if parsed.path == "/snapshot":
                result = _snapshot_operation(payload)
                self._send_json(200, result)
                return
            if parsed.path == "/exec":
                result = _exec_operation(payload)
                self._send_json(200, result)
                return
            if parsed.path == "/exec_stream":
                self._stream_exec(payload)
                return
            if parsed.path == "/exec_background":
                self._send_json(200, _exec_background_start(payload))
                return
            if parsed.path == "/exec_status":
                self._send_json(200, _exec_background_status(payload))
                return
            if parsed.path == "/exec_kill":
                self._send_json(200, _exec_background_kill(payload))
                return
            if parsed.path == "/exec_pause":
                self._send_json(200, _exec_background_pause(payload, resume=False))
                return
            if parsed.path == "/exec_resume":
                self._send_json(200, _exec_background_pause(payload, resume=True))
                return
            if parsed.path == "/system":
                result = _system_operation(payload)
                self._send_json(200, result)
                return
            if parsed.path == "/cleanup":
                result = _cleanup_operation(payload)
                self._send_json(200, result)
                return
            if parsed.path == "/mover":
                result = _mover_operation(payload)
                self._send_json(200, result)
                return
            if parsed.path == "/defrag":
                result = _defrag_operation(payload)
                self._send_json(200, result)
                return
            if parsed.path == "/elevate":
                # 按需提权：白名单校验在 _run_elevated_child 内（fail-closed）
                result = _run_elevated_child(
                    purpose=str(payload.get("purpose") or ""),
                    payload=payload.get("payload") or {},
                    timeout_seconds=int(
                        payload.get("timeout_seconds") or _DEFAULT_ELEVATE_TIMEOUT_SECONDS
                    ),
                )
                self._send_json(200, result)
                return
        except Exception as exc:
            logger.exception("OS 自动化任务执行异常")
            self._send_json(
                500,
                {"ok": False, "error": str(exc), "traceback": traceback.format_exc()},
            )


def _gc_snapshots_on_startup() -> None:
    """worker 启动时惰性清理过期快照（失败仅记录日志，不阻断启动）。"""
    try:
        _gc_snapshots(_resolve_safe_root(""))
    except Exception as exc:
        logger.warning("启动时快照 GC 失败: %s", exc)


def main() -> int:
    parser = argparse.ArgumentParser(description="Yujianwo OS automation worker")
    parser.add_argument("--host", default=_env("OS_AUTOMATION_HOST", DEFAULT_HOST))
    parser.add_argument("--port", type=int, default=int(_env("OS_AUTOMATION_PORT", DEFAULT_PORT)))
    # 单次模式（2026-12-03）：由父 worker 经 ShellExecuteW "runas" 拉起，
    # 以管理员身份执行**一个** purpose 后退出。不监听端口、不常驻、不缓存授权。
    parser.add_argument(
        "--elevated-once",
        action="store_true",
        help="单次提权模式：执行 --elevated-payload 指定的一个 purpose 后退出",
    )
    # 载荷与结果路径走命令行：ShellExecuteW("runas") 不继承父进程环境变量
    parser.add_argument("--elevated-payload", default="", help="base64(JSON{purpose,payload})")
    parser.add_argument("--elevated-result", default="", help="结果 JSON 写入路径")
    args = parser.parse_args()

    if args.elevated_once:
        return _run_elevated_once(
            payload_arg=str(args.elevated_payload or ""),
            result_arg=str(args.elevated_result or ""),
        )

    if not _env("OS_AUTOMATION_TOKEN"):
        print("OS_AUTOMATION_TOKEN 未配置，拒绝启动", file=__import__("sys").stderr)
        return 2

    _gc_snapshots_on_startup()
    server = ThreadingHTTPServer((args.host, args.port), OsAutomationHandler)
    print(
        f"OS automation worker listening on http://{args.host}:{args.port}",
        flush=True,
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
