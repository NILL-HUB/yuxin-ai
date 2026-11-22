"""宿主机「软件搬家」引擎（独立实现，供 os_automation_worker 的 /mover 端点调用）。

原理（与主流搬家工具一致，非复制任何第三方实现）：
1. 把程序安装目录用 robocopy 复制到目标盘（`/E /COPYALL` 保留 ACL）；
2. 删除原目录，并在原路径创建 **junction（目录联接）** 指回新位置——
   程序的绝对路径不变，注册表/服务/快捷方式无需改写即可继续工作；
3. 全过程记录 manifest，可一键回滚（删链接 → 搬回 → 删目标目录）。

安全边界（fail-closed）：
- 只处理**固定本地盘**上的程序目录；拒绝 Windows / WindowsApps / ProgramData\\Package Cache /
  Common Files 等系统区域与盘根、Program Files 根；
- 名称黑名单拒绝系统运行库（VC++/.NET/SDK）、驱动、杀软与反作弊程序；
- 拒绝安装目录被 Windows 服务（ImagePath）引用的程序（服务改写风险）；
- 移动前检测该目录下是否有进程在运行；
- 检测悬空 junction（目标已丢失）并拒绝/提示，避免把坏链接当成正常目录搬走；
- 目标盘剩余空间需 ≥ 目录体积 × 1.1；单次搬家体积上限默认 500 GB。
"""

from __future__ import annotations

import json
import os
import re
import shutil
import stat
import subprocess
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Iterable

try:  # 与清理引擎共用「磁盘实际占用」统计，避免重复实现
    from scripts.os_cleanup import allocated_size
except ImportError:  # 直接以脚本方式运行时的回退
    from os_cleanup import allocated_size  # type: ignore


MOVES_DIR_NAME = "yujianwo-mover"
MANIFEST_NAME = "moves.jsonl"
DEFAULT_MAX_MOVE_BYTES = 500 * 1024 * 1024 * 1024
SPACE_HEADROOM_RATIO = 1.1
# robocopy 单次搬移时长上限：原来硬编码 7200s（2h），大目录/慢盘搬不完只能失败重来。
# 改为 env 可配（默认 2h、上限 4h，与设备后台任务硬天花板对齐）。
DEFAULT_COPY_TIMEOUT_SECONDS = 7200
MAX_COPY_TIMEOUT_SECONDS = 4 * 3600


def _copy_timeout_seconds(payload: dict[str, Any] | None = None) -> int:
    """robocopy 超时（秒）：服务端下发（admin runtime_limits）优先。

    缺省用 `OS_MOVER_TIMEOUT_SECONDS`（默认 2h），最终夹到绝对上限 4h——
    admin 配错也不会让搬移跑到失控。
    """
    raw = (payload or {}).get("timeout_seconds")
    if raw is None:
        raw = os.environ.get("OS_MOVER_TIMEOUT_SECONDS", "") or DEFAULT_COPY_TIMEOUT_SECONDS
    try:
        value = int(raw)
    except (TypeError, ValueError):
        value = DEFAULT_COPY_TIMEOUT_SECONDS
    return max(60, min(value, MAX_COPY_TIMEOUT_SECONDS))

# 路径段黑名单：命中即拒绝（小写、不含盘符）
DENY_PATH_SEGMENTS: tuple[str, ...] = (
    "\\windows",
    "\\windowsapps",
    "\\programdata\\package cache",
    "\\program files\\common files",
    "\\program files (x86)\\common files",
    "\\system32",
    "\\syswow64",
    "\\windows\\assembly",
    "\\drivers",
    "\\$recycle.bin",
    "\\system volume information",
)

# 名称黑名单：系统组件 / 运行库 / 驱动 / 安全软件 / 反作弊（命中即拒绝搬家）
DENY_NAME_PATTERNS: tuple[str, ...] = (
    r"microsoft visual c\+\+",
    r"microsoft \.net",
    r"\.net (framework|runtime|sdk)",
    r"windows (sdk|driver|software development)",
    r"microsoft edge( webview)?",
    r"windows app runtime",
    r"microsoft office",
    r"visual studio",
    r"\bdriver\b",
    r"antivirus|anti-virus|security|defender",
    r"easyanticheat|battleye|anticheat|anti-cheat",
    r"vmware tools|virtualbox guest",
    r"intel|nvidia|amd|realtek|qualcomm",
)


def _is_windows() -> bool:
    return os.name == "nt"


def _norm(path: str) -> str:
    """统一比较用路径：分隔符归一到反斜杠 + 小写（跨平台稳定，Windows 不区分大小写）。"""
    return os.path.normpath(str(path)).replace("/", "\\").lower()


def _expand(path: str) -> str:
    return os.path.expandvars(str(path))


def _allocated_dir_size(path: Path, *, item_limit: int = 2000000, deadline: float | None = None) -> int:
    total = 0
    count = 0
    for root, dirs, files in os.walk(path, followlinks=False):
        if deadline is not None and time.monotonic() > deadline:
            break
        for name in files:
            if count >= item_limit:
                return total
            fp = Path(root) / name
            try:
                st = fp.lstat()
            except OSError:
                continue
            total += allocated_size(fp, st)
            count += 1
    return total


def list_drives() -> dict[str, Any]:
    """列出固定本地盘及可用空间（供用户选择搬家目标盘）。"""
    drives: list[dict[str, Any]] = []
    if _is_windows():
        import ctypes

        bitmask = ctypes.windll.kernel32.GetLogicalDrives()
        system_drive = _norm(os.environ.get("SystemDrive", "C:") + "\\")
        for index in range(26):
            if not bitmask & (1 << index):
                continue
            letter = chr(ord("A") + index)
            root = f"{letter}:\\"
            try:
                drive_type = ctypes.windll.kernel32.GetDriveTypeW(root)
            except Exception:
                continue
            if drive_type != 3:  # DRIVE_FIXED
                continue
            try:
                usage = shutil.disk_usage(root)
            except OSError:
                continue
            drives.append({
                "drive": f"{letter}:",
                "root": root,
                "total_bytes": usage.total,
                "free_bytes": usage.free,
                "is_system_drive": _norm(root) == system_drive,
            })
    else:  # 非 Windows（测试/容器）：退化为根分区
        try:
            usage = shutil.disk_usage("/")
            drives.append({
                "drive": "/",
                "root": "/",
                "total_bytes": usage.total,
                "free_bytes": usage.free,
                "is_system_drive": True,
            })
        except OSError:
            pass
    return {"ok": True, "op": "list_drives", "drives": drives}


def _is_junction(path: Path) -> bool:
    try:
        st = path.lstat()
    except OSError:
        return False
    tag = getattr(st, "st_reparse_tag", 0)
    return bool(tag and tag == getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", 0xA0000003))


def _junction_target(path: Path) -> str:
    """返回 junction 的目标路径（解析失败返回空串）。"""
    try:
        raw = os.readlink(str(path))
    except (OSError, ValueError, AttributeError):
        return ""
    raw = str(raw)
    if raw.startswith("\\??\\"):
        raw = raw[4:]
    return raw.rstrip("\\")


def _junction_state(path: Path) -> dict[str, Any]:
    """判定路径的链接状态：none / junction_ok / junction_dangling。"""
    if not _is_junction(path):
        return {"kind": "none", "target": ""}
    target = _junction_target(path)
    if target and os.path.isdir(target):
        return {"kind": "junction_ok", "target": target}
    return {"kind": "junction_dangling", "target": target}


# 单层路径且命中这些名字时视为「系统根目录」，拒绝搬家
ROOT_LIKE_SEGMENTS: frozenset[str] = frozenset({
    "program files", "program files (x86)", "windows", "users", "programdata",
    "documents and settings", "system volume information",
})


def _deny_reason(install_dir: str, name: str) -> str:
    lowered = _norm(install_dir)
    for segment in DENY_PATH_SEGMENTS:
        if segment in lowered:
            return f"位于系统区域（{segment.lstrip(chr(92))}），禁止搬家"
    for pattern in DENY_NAME_PATTERNS:
        if re.search(pattern, name, re.IGNORECASE):
            return "系统组件/运行库/驱动/安全软件，禁止搬家"
    segments = [s for s in lowered.split("\\") if s and not s.endswith(":")]
    if not segments:
        return "路径为盘根，禁止搬家"
    if len(segments) == 1 and segments[0] in ROOT_LIKE_SEGMENTS:
        return "路径为系统根目录（如 Program Files / Windows / Users），禁止搬家"
    return ""


def _services_under(install_dir: str) -> list[str]:
    """列出 ImagePath 落在该目录下的 Windows 服务（有服务引用则拒绝搬家）。"""
    if not _is_windows():
        return []
    hits: list[str] = []
    try:
        import winreg
    except ImportError:
        return []
    lowered = _norm(install_dir)
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Services") as services:
            index = 0
            while True:
                try:
                    service_name = winreg.EnumKey(services, index)
                except OSError:
                    break
                index += 1
                try:
                    with winreg.OpenKey(services, service_name) as service:
                        image_path, _ = winreg.QueryValueEx(service, "ImagePath")
                except OSError:
                    continue
                if lowered in _norm(str(image_path)):
                    hits.append(service_name)
    except OSError:
        return []
    return hits


def _running_processes_under(install_dir: str) -> list[dict[str, Any]]:
    try:
        import psutil
    except ImportError:
        return []
    lowered = _norm(install_dir)
    running: list[dict[str, Any]] = []
    for proc in psutil.process_iter(["pid", "name", "exe"]):
        try:
            exe = str(proc.info.get("exe") or "")
        except Exception:
            continue
        if exe and lowered in _norm(exe):
            running.append({"pid": proc.info.get("pid"), "name": proc.info.get("name"), "exe": exe})
    return running


def _registry_installed_apps() -> list[dict[str, Any]]:
    """读取注册表卸载信息，得到已安装程序清单（非 Windows 返回空）。"""
    if not _is_windows():
        return []
    try:
        import winreg
    except ImportError:
        return []
    roots = (
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
    )
    apps: list[dict[str, Any]] = []
    for hive, subkey in roots:
        try:
            key = winreg.OpenKey(hive, subkey)
        except OSError:
            continue
        index = 0
        while True:
            try:
                child_name = winreg.EnumKey(key, index)
            except OSError:
                break
            index += 1
            try:
                with winreg.OpenKey(key, child_name) as child:
                    def _get(field: str, default: Any = "") -> Any:
                        try:
                            return winreg.QueryValueEx(child, field)[0]
                        except OSError:
                            return default

                    display_name = str(_get("DisplayName") or "").strip()
                    install_location = str(_get("InstallLocation") or "").strip()
                    display_icon = str(_get("DisplayIcon") or "").strip()
                    publisher = str(_get("Publisher") or "").strip()
                    estimated_kb = _get("EstimatedSize", 0)
            except OSError:
                continue
            if not display_name:
                continue
            if not install_location and display_icon:
                candidate = display_icon.split(",")[0].strip('"')
                if candidate.lower().endswith(".exe"):
                    install_location = str(Path(candidate).parent)
            if not install_location:
                continue
            apps.append({
                "name": display_name,
                "install_dir": install_location,
                "main_exe": display_icon.split(",")[0].strip('"') if display_icon else "",
                "publisher": publisher,
                "estimated_bytes": int(estimated_kb or 0) * 1024,
                "source_key": child_name,
            })
    return apps


def scan_candidates(
    source_drive: str = "",
    *,
    registry_entries: list[dict[str, Any]] | None = None,
    max_items: int = 200,
    size_deadline_seconds: float = 20.0,
    include_sizes: bool = True,
) -> dict[str, Any]:
    """扫描可搬家候选：注册表安装目录 ∩ 源盘 ∩ 白名单过滤。

    只读：不做任何修改。返回候选（含体积、主程序、链接状态）与拒绝原因。
    """
    source_drive = (source_drive or os.environ.get("SystemDrive", "C:")).strip().rstrip("\\")
    if not re.fullmatch(r"[A-Za-z]:", source_drive):
        return {"ok": False, "error": "source_drive 形如 C:"}
    entries = registry_entries if registry_entries is not None else _registry_installed_apps()
    prefix = _norm(source_drive + "\\")
    deadline = time.monotonic() + max(size_deadline_seconds, 1.0)

    candidates: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    seen: set[str] = set()

    for entry in entries:
        install_dir = _expand(str(entry.get("install_dir") or "").strip())
        name = str(entry.get("name") or "").strip()
        if not install_dir or not name:
            continue
        key = _norm(install_dir)
        if key in seen:
            continue
        seen.add(key)
        if not _norm(install_dir).startswith(prefix):
            continue  # 不在源盘
        path = Path(install_dir)
        if not path.is_dir():
            continue
        state = _junction_state(path)
        if state["kind"] == "junction_dangling":
            rejected.append({"name": name, "install_dir": install_dir, "reason": "悬空 junction（目标已丢失），请先修复链接"})
            continue
        reason = _deny_reason(install_dir, name)
        if reason:
            rejected.append({"name": name, "install_dir": install_dir, "reason": reason})
            continue
        services = _services_under(install_dir)
        if services:
            rejected.append({"name": name, "install_dir": install_dir, "reason": f"被系统服务引用（{', '.join(services[:3])}），禁止搬家"})
            continue
        size = 0
        if include_sizes:
            size = _allocated_dir_size(path, deadline=deadline)
        candidates.append({
            "name": name,
            "install_dir": install_dir,
            "main_exe": str(entry.get("main_exe") or ""),
            "publisher": str(entry.get("publisher") or ""),
            "size_bytes": size,
            "link_state": state["kind"],
            "link_target": state["target"],
            "running_processes": _running_processes_under(install_dir),
        })
        if len(candidates) >= max_items:
            break

    candidates.sort(key=lambda item: item["size_bytes"], reverse=True)
    return {
        "ok": True,
        "op": "scan",
        "source_drive": source_drive,
        "candidates": candidates,
        "rejected": rejected,
        "scanned_at": int(time.time()),
    }


def _moves_root() -> Path:
    override = os.environ.get("OS_MOVER_MANIFEST_DIR", "").strip()
    if override:
        return Path(override)
    base = os.environ.get("LOCALAPPDATA") or os.environ.get("TEMP") or str(Path.home())
    return Path(base) / MOVES_DIR_NAME


def _manifest_path() -> Path:
    root = _moves_root()
    root.mkdir(parents=True, exist_ok=True)
    return root / MANIFEST_NAME


def _read_moves() -> list[dict[str, Any]]:
    path = _manifest_path()
    if not path.is_file():
        return []
    entries: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            entries.append(json.loads(line))
        except ValueError:
            continue
    return entries


def _append_move(entry: dict[str, Any]) -> None:
    with _manifest_path().open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry, ensure_ascii=False) + "\n")


def _rewrite_moves(entries: list[dict[str, Any]]) -> None:
    path = _manifest_path()
    path.write_text(
        "".join(json.dumps(entry, ensure_ascii=False) + "\n" for entry in entries),
        encoding="utf-8",
    )


def _drive_free_bytes(drive: str) -> int:
    try:
        return int(shutil.disk_usage(drive.rstrip("\\") + "\\").free)
    except OSError:
        return -1


def _drive_of(path: str) -> str:
    return os.path.splitdrive(os.path.abspath(path))[0].upper()


def _validate_move(install_dir: str, target_root: str, *, size_bytes: int = 0) -> dict[str, Any]:
    """搬家前置校验（不做任何修改）：返回 {ok, errors, warnings, dst, size_bytes}。"""
    errors: list[str] = []
    warnings: list[str] = []
    source = Path(install_dir)
    if not source.is_dir():
        return {"ok": False, "errors": ["安装目录不存在"], "warnings": [], "dst": "", "size_bytes": 0}
    state = _junction_state(source)
    if state["kind"] == "junction_dangling":
        return {"ok": False, "errors": ["源路径是悬空 junction（目标已丢失），请先修复"], "warnings": [], "dst": "", "size_bytes": 0}
    if state["kind"] == "junction_ok":
        return {"ok": False, "errors": [f"源路径已是链接（指向 {state['target']}），无需重复搬家"], "warnings": [], "dst": "", "size_bytes": 0}
    name = source.name
    reason = _deny_reason(str(source), name)
    if reason:
        errors.append(reason)
    services = _services_under(str(source))
    if services:
        errors.append(f"被系统服务引用（{', '.join(services[:3])}），禁止搬家")
    running = _running_processes_under(str(source))
    if running:
        errors.append("程序正在运行：" + ", ".join(f"{p['name']}({p['pid']})" for p in running[:5]))

    target_root = _expand(target_root).strip()
    if not target_root:
        errors.append("目标目录不能为空（形如 D:\\软件搬家目录）")
        dst = ""
    else:
        dst_path = Path(target_root) / name
        dst = str(dst_path)
        target_drive = _drive_of(str(dst_path))
        if not target_drive or not re.fullmatch(r"[A-Za-z]:", target_drive):
            errors.append("目标必须是本地盘符路径")
        elif target_drive == _drive_of(str(source)):
            errors.append("目标盘与源盘相同，搬家无收益")
        else:
            if dst_path.exists():
                errors.append(f"目标路径已存在：{dst}")
            free = _drive_free_bytes(target_drive)
            if free >= 0 and size_bytes and free < size_bytes * SPACE_HEADROOM_RATIO:
                errors.append(
                    f"目标盘剩余空间不足（需 {int(size_bytes * SPACE_HEADROOM_RATIO / 1048576)} MB，"
                    f"可用 {int(free / 1048576)} MB）"
                )
        if _norm(str(source)) in _norm(dst):
            errors.append("目标路径不能位于源目录内部")
    if size_bytes > DEFAULT_MAX_MOVE_BYTES:
        errors.append(f"单次搬家体积超上限（{size_bytes / 1073741824:.1f} GB > {DEFAULT_MAX_MOVE_BYTES / 1073741824:.0f} GB）")
    if size_bytes == 0:
        warnings.append("未提供目录体积，跳过空间校验")
    return {"ok": not errors, "errors": errors, "warnings": warnings, "dst": dst, "size_bytes": size_bytes}


def _robocopy(
    source: str,
    target: str,
    *,
    move: bool = False,
    timeout_seconds: int | None = None,
) -> dict[str, Any]:
    """执行 robocopy（保留 ACL）。返回 {ok, returncode, output_tail}。"""
    args = [
        "robocopy", source, target, "/E", "/COPYALL", "/R:2", "/W:2",
        "/NFL", "/NDL", "/NJH", "/NJS", "/NP",
    ]
    if move:
        args.append("/MOVE")
    try:
        completed = subprocess.run(
            args, capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=int(timeout_seconds or _copy_timeout_seconds()),
        )
    except FileNotFoundError:
        return {"ok": False, "returncode": -1, "output_tail": "robocopy 不可用"}
    except subprocess.TimeoutExpired:
        return {"ok": False, "returncode": -2, "output_tail": "robocopy 超时"}
    output = (completed.stdout or "") + (completed.stderr or "")
    return {
        "ok": completed.returncode < 8,  # robocopy: 0-7 为成功类返回码
        "returncode": completed.returncode,
        "output_tail": output[-2000:],
    }


def _create_junction(link: str, target: str) -> dict[str, Any]:
    """创建目录 junction（mklink /J，不需要管理员权限）。"""
    if not _is_windows():
        return {"ok": False, "error": "非 Windows 平台不支持 junction"}
    command = f'cmd.exe /d /c mklink /J "{link}" "{target}"'
    try:
        completed = subprocess.run(
            command, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"ok": False, "error": f"创建链接失败：{exc}"}
    if completed.returncode != 0 or not _is_junction(Path(link)):
        return {"ok": False, "error": (completed.stdout or completed.stderr or "mklink 失败").strip()[:400]}
    return {"ok": True, "target": _junction_target(Path(link))}


def _remove_tree(path: Path) -> None:
    def _on_error(func: Callable[..., Any], target: str, _exc: Any) -> None:
        try:
            os.chmod(target, stat.S_IWRITE)
            func(target)
        except OSError:
            pass

    shutil.rmtree(path, onerror=_on_error)


def move_app(
    install_dir: str,
    target_root: str,
    *,
    name: str = "",
    size_bytes: int = 0,
    confirm: bool = False,
    requester: str = "",
    task_id: str = "",
    timeout_seconds: int | None = None,
    link_factory: Callable[[str, str], dict[str, Any]] | None = None,
    copier: Callable[..., dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """执行搬家：robocopy 复制 → 删除源目录 → 建 junction → 记录 manifest。

    confirm=False 时只做校验并返回计划（dry-run），不修改任何文件。
    link_factory / copier 仅供测试注入。
    """
    source = Path(_expand(install_dir))
    plan = _validate_move(str(source), target_root, size_bytes=size_bytes)
    if not plan["ok"]:
        return {"ok": False, "op": "move", "errors": plan["errors"], "warnings": plan["warnings"], "dst": plan["dst"]}
    if not confirm:
        return {
            "ok": True,
            "op": "move",
            "dry_run": True,
            "plan": {"source": str(source), "dst": plan["dst"], "size_bytes": plan["size_bytes"]},
            "warnings": plan["warnings"],
        }

    dst = Path(plan["dst"])
    copier = copier or _robocopy
    link_factory = link_factory or _create_junction

    dst.parent.mkdir(parents=True, exist_ok=True)
    copy_result = (
        copier(str(source), str(dst), timeout_seconds=timeout_seconds)
        if timeout_seconds
        else copier(str(source), str(dst))
    )
    if not copy_result.get("ok"):
        # 复制失败：清理半成品目标，源目录保持原样
        try:
            if dst.exists():
                _remove_tree(dst)
        except OSError:
            pass
        return {
            "ok": False,
            "op": "move",
            "stage": "copy",
            "errors": [f"复制失败（robocopy rc={copy_result.get('returncode')}）"],
            "output_tail": copy_result.get("output_tail", ""),
        }

    # 复制成功 → 删除源目录 → 建链接；建链接失败则把文件搬回
    try:
        _remove_tree(source)
    except OSError as exc:
        try:
            if dst.exists():
                _remove_tree(dst)
        except OSError:
            pass
        return {"ok": False, "op": "move", "stage": "cleanup_source", "errors": [f"删除源目录失败：{exc}"]}

    link_result = link_factory(str(source), str(dst))
    if not link_result.get("ok"):
        back = copier(str(dst), str(source), move=True)
        try:
            if dst.exists():
                _remove_tree(dst)
        except OSError:
            pass
        return {
            "ok": False,
            "op": "move",
            "stage": "link",
            "errors": [f"创建链接失败并已尝试搬回：{link_result.get('error')}"],
            "restored": bool(back.get("ok")),
        }

    entry = {
        "id": uuid.uuid4().hex[:12],
        "name": name or source.name,
        "src": str(source),
        "dst": str(dst),
        "size_bytes": plan["size_bytes"],
        "moved_at": int(time.time()),
        "status": "moved",
        "requester": requester,
        "task_id": task_id,
    }
    _append_move(entry)
    return {"ok": True, "op": "move", "entry": entry}


def list_moves() -> dict[str, Any]:
    """列出历史搬家记录及其当前状态（含链接是否有效）。"""
    entries = []
    for entry in _read_moves():
        src = Path(str(entry.get("src") or ""))
        state = _junction_state(src) if src.exists() or _is_junction(src) else {"kind": "missing", "target": ""}
        entries.append({**entry, "current_link_state": state["kind"], "current_link_target": state["target"]})
    return {"ok": True, "op": "list_moves", "entries": entries}


def rollback_move(
    move_id: str,
    *,
    confirm: bool = False,
    link_remover: Callable[[str], dict[str, Any]] | None = None,
    copier: Callable[..., dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """回滚一次搬家：删除 junction → 把文件搬回源目录 → 删除目标目录。"""
    entries = _read_moves()
    target_entry = next((e for e in entries if str(e.get("id")) == str(move_id)), None)
    if target_entry is None:
        return {"ok": False, "error": f"未找到搬家记录 {move_id}"}
    if str(target_entry.get("status")) != "moved":
        return {"ok": False, "error": f"该记录状态为 {target_entry.get('status')}，不可回滚"}

    src = Path(str(target_entry.get("src")))
    dst = Path(str(target_entry.get("dst")))
    if not confirm:
        return {
            "ok": True,
            "op": "rollback",
            "dry_run": True,
            "plan": {"src": str(src), "dst": str(dst), "size_bytes": target_entry.get("size_bytes", 0)},
        }

    if not dst.is_dir():
        return {"ok": False, "error": f"目标目录已不存在：{dst}（无法回滚）"}
    state = _junction_state(src)
    if state["kind"] == "junction_dangling" or state["kind"] == "junction_ok":
        if state["kind"] == "junction_ok" and _norm(state["target"]) != _norm(str(dst)):
            return {"ok": False, "error": f"源路径链接指向 {state['target']}，与记录不一致，请人工确认"}
        remover = link_remover or _remove_junction
        removed = remover(str(src))
        if not removed.get("ok"):
            return {"ok": False, "error": f"删除链接失败：{removed.get('error')}"}
    elif src.exists():
        return {"ok": False, "error": f"源路径已被真实目录占用：{src}，请人工确认"}

    running = _running_processes_under(str(dst))
    if running:
        return {"ok": False, "error": "程序正在运行，无法回滚：" + ", ".join(f"{p['name']}({p['pid']})" for p in running[:5])}

    free = _drive_free_bytes(_drive_of(str(src)))
    size_bytes = int(target_entry.get("size_bytes") or 0)
    if free >= 0 and size_bytes and free < size_bytes * SPACE_HEADROOM_RATIO:
        return {"ok": False, "error": f"源盘剩余空间不足，无法回滚（需 {int(size_bytes / 1048576)} MB）"}

    copier = copier or _robocopy
    copy_result = copier(str(dst), str(src), move=True)
    if not copy_result.get("ok"):
        return {
            "ok": False,
            "stage": "copy_back",
            "error": f"搬回失败（robocopy rc={copy_result.get('returncode')}）",
            "output_tail": copy_result.get("output_tail", ""),
        }
    try:
        if dst.exists():
            _remove_tree(dst)
    except OSError:
        pass
    updated = [{**e, "status": "rolled_back", "rolled_back_at": int(time.time())} if e is target_entry else e for e in entries]
    _rewrite_moves(updated)
    return {"ok": True, "op": "rollback", "entry": {**target_entry, "status": "rolled_back"}}


def _remove_junction(link: str) -> dict[str, Any]:
    """删除 junction（只删链接本身，不动目标内容）。"""
    if not _is_windows():
        return {"ok": False, "error": "非 Windows 平台不支持 junction"}
    command = f'cmd.exe /d /c rmdir "{link}"'
    try:
        completed = subprocess.run(
            command, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"ok": False, "error": str(exc)}
    if completed.returncode != 0 or _is_junction(Path(link)):
        return {"ok": False, "error": (completed.stdout or completed.stderr or "rmdir 失败").strip()[:400]}
    return {"ok": True}


def move_operation(payload: dict[str, Any]) -> dict[str, Any]:
    """worker /mover 端点的 op 分派。"""
    op = str(payload.get("op") or "").strip().lower()
    if op == "list_drives":
        return list_drives()
    if op == "scan":
        # 扫描结果里带上固定盘空间：前端卡片据此让用户直接选目标盘（无需再调一次 list_drives）
        result = scan_candidates(
            str(payload.get("source_drive") or ""),
            include_sizes=bool(payload.get("include_sizes", True)),
        )
        if result.get("ok"):
            result = {**result, "drives": list_drives().get("drives", [])}
        return result
    if op == "list_moves":
        return list_moves()
    if op == "move":
        return move_app(
            str(payload.get("install_dir") or ""),
            str(payload.get("target_root") or ""),
            name=str(payload.get("name") or ""),
            size_bytes=int(payload.get("size_bytes") or 0),
            confirm=bool(payload.get("confirm")),
            requester=str(payload.get("requester") or ""),
            task_id=str(payload.get("task_id") or ""),
            timeout_seconds=_copy_timeout_seconds(payload),
        )
    if op == "rollback":
        return rollback_move(str(payload.get("move_id") or ""), confirm=bool(payload.get("confirm")))
    return {"ok": False, "error": "op 必须为 list_drives/scan/move/rollback/list_moves"}
