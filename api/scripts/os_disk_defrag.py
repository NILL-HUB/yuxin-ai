"""宿主机「磁盘碎片整理 / 优化」引擎（独立实现，供 os_automation_worker 的 /defrag 端点调用）。

实现路径刻意选择 **Windows 官方 defrag.exe**（受支持、随系统更新、自带介质感知）：
- `analyze`：`defrag <盘> /A /V` 只读分析，解析卷大小 / 可用空间 / 碎片率 / 媒体类型；
- `optimize`：`defrag <盘> /O /V`（按介质自动选择：SSD 走 retrim、HDD 走整理），
  也支持显式 `/D`（整理）、`/X`（合并可用空间）、`/K`（slab 合并）、`/L`（SSD 重修剪）；
- 每次执行记录 manifest（时间 / 前后碎片率 / 耗时），供 `status` 查询。

安全边界：
- 只允许**固定本地盘**（GetDriveType == DRIVE_FIXED），拒绝网络盘、光驱、可移动盘；
- 需要管理员权限（defrag 的卷访问要求），非管理员返回可操作提示而不是静默失败；
- `optimize` 必须 `confirm=true`；SSD 默认只做 retrim 语义（`/O` 由系统判定），
  避免对固态盘做无意义的全盘重排。
"""

from __future__ import annotations

import ctypes
import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any


RUNS_DIR_NAME = "yujianwo-defrag"
MANIFEST_NAME = "runs.jsonl"
DEFAULT_TIMEOUT_SECONDS = 7200
# env 兜底的绝对上限（默认 12h）；实际任务预算由服务端按 admin 配置下发
MAX_TIMEOUT_SECONDS = 12 * 3600


def _max_timeout_seconds() -> int:
    """整理时长绝对上限（秒）：`OS_DEFRAG_MAX_TIMEOUT_SECONDS` 可配（默认 12h）。

    实际任务预算由服务端下发（admin runtime_limits 的
    `device_defrag_max_timeout_seconds`，默认 4h）；这里是 env 兜底的最后防线，
    默认比 admin 上限宽松，管理员在 admin 调高时不需要再改环境变量。
    """
    try:
        value = int(
            os.environ.get("OS_DEFRAG_MAX_TIMEOUT_SECONDS", "") or MAX_TIMEOUT_SECONDS
        )
    except (TypeError, ValueError):
        value = MAX_TIMEOUT_SECONDS
    return max(300, min(value, 24 * 3600))

_MODES = {
    "auto": "/O",        # 由系统按介质类型选择优化方式
    "defrag": "/D",      # 传统碎片整理（HDD）
    "consolidate": "/X",  # 合并可用空间
    "slab": "/K",        # slab 合并
    "retrim": "/L",      # SSD 重新修剪
}


def _is_windows() -> bool:
    return os.name == "nt"


def is_admin() -> bool:
    if not _is_windows():
        return False
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def _drive_type(root: str) -> int:
    if not _is_windows():
        return 3 if root in ("/", "\\") else 0
    try:
        return int(ctypes.windll.kernel32.GetDriveTypeW(root))
    except Exception:
        return 0


def _fixed_drives() -> list[str]:
    if not _is_windows():
        return ["/"] if os.path.isdir("/") else []
    drives: list[str] = []
    bitmask = ctypes.windll.kernel32.GetLogicalDrives()
    for index in range(26):
        if not bitmask & (1 << index):
            continue
        letter = chr(ord("A") + index)
        root = f"{letter}:\\"
        if _drive_type(root) == 3:  # DRIVE_FIXED
            drives.append(f"{letter}:")
    return drives


def _filesystem(drive: str) -> str:
    if not _is_windows():
        return ""
    try:
        buffer = ctypes.create_unicode_buffer(64)
        ctypes.windll.kernel32.GetVolumeInformationW(
            drive.rstrip("\\") + "\\", None, 0, None, None, None, buffer, 64
        )
        return buffer.value
    except Exception:
        return ""


def _media_type_hint() -> str:
    """SSD/HDD 提示（非权威，仅在没有 defrag 输出时兜底）。"""
    if not _is_windows():
        return "unknown"
    try:
        completed = subprocess.run(
            [
                "powershell", "-NoProfile", "-Command",
                "(Get-PhysicalDisk | Select-Object -ExpandProperty MediaType -Unique) -join ','",
            ],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired):
        return "unknown"
    value = (completed.stdout or "").strip().lower()
    if "ssd" in value:
        return "ssd"
    if "hdd" in value:
        return "hdd"
    return "unknown"


def _parse_defrag_output(output: str) -> dict[str, Any]:
    """解析 defrag 输出（中英文兼容），提取碎片率 / 媒体类型 / 卷信息。"""
    parsed: dict[str, Any] = {}
    frag = re.search(r"(?:总碎片率|碎片率|Total fragmentation|Fragmentation)[^\d%]*?(\d+(?:\.\d+)?)\s*%", output)
    if not frag:
        frag = re.search(r"(\d+(?:\.\d+)?)\s*%", output)
    if frag:
        parsed["fragmentation_percent"] = float(frag.group(1))
    media = re.search(r"(?:媒体类型|Media type)[^\n]*?[=:]\s*([^\r\n]+)", output)
    if media:
        raw = media.group(1).strip().lower()
        if "固态" in raw or "solid state" in raw or "ssd" in raw:
            parsed["media_type"] = "ssd"
        elif "硬盘" in raw or "hard disk" in raw or "hdd" in raw:
            parsed["media_type"] = "hdd"
        else:
            parsed["media_type"] = raw[:40]
    for pattern, key in (
        (r"(?:卷大小|Volume size)[^\d]*?([\d.]+)\s*(GB|MB|TB)", "volume_size"),
        (r"(?:可用空间|Free space)[^\d]*?([\d.]+)\s*(GB|MB|TB)", "free_space"),
    ):
        match = re.search(pattern, output, re.IGNORECASE)
        if match:
            parsed[key] = f"{match.group(1)} {match.group(2).upper()}"
    parsed["needs_admin"] = bool(re.search(r"需要管理员|Access is denied|拒绝访问|管理员权限", output))
    parsed["output_tail"] = output[-3000:]
    return parsed


def list_volumes() -> dict[str, Any]:
    """列出可整理的固定本地盘及容量/文件系统。"""
    volumes: list[dict[str, Any]] = []
    system_drive = os.environ.get("SystemDrive", "C:").upper()
    for drive in _fixed_drives():
        root = drive.rstrip("\\") + ("\\" if _is_windows() else "")
        try:
            usage = shutil.disk_usage(root)
        except OSError:
            continue
        volumes.append({
            "drive": drive.upper(),
            "filesystem": _filesystem(drive),
            "total_bytes": usage.total,
            "free_bytes": usage.free,
            "is_system_drive": drive.upper() == system_drive,
        })
    return {"ok": True, "op": "list_volumes", "volumes": volumes, "is_admin": is_admin()}


def _validate_drive(drive: str) -> dict[str, Any]:
    """归一盘符并校验是固定本地盘。

    **容错（2026-12-03 实测）**：模型/用户常传 `C`、`c:`、`C:\\`、`C:/`，
    旧实现只接受严格 `C:` 并回一句 `drive 形如 C:` —— 模型无法自行纠正，
    表现为「工具一直失败」。这里统一宽松归一，只在真正无法识别时报错。
    """
    raw = str(drive or "").strip()
    # 宽松归一：C / c: / C:\ / C:/ / D: => C: / D:
    normalized = raw.replace("/", "\\").rstrip("\\").strip().upper()
    if len(normalized) == 1 and normalized.isalpha():
        normalized = normalized + ":"
    if not normalized:
        normalized = os.environ.get("SystemDrive", "C:").strip().upper()
        if not normalized.endswith(":"):
            normalized = normalized.rstrip("\\") + ":"

    if not re.fullmatch(r"[A-Za-z]:", normalized):
        return {
            "ok": False,
            "error": (
                f"无法识别盘符 {raw!r}。请传盘符本身（如 C: 或 C），"
                "不要传路径（如 C:\\Windows）"
            ),
        }
    drive = normalized
    if _is_windows() and _drive_type(drive + "\\") != 3:
        return {"ok": False, "error": f"{drive} 不是固定本地盘（不支持网络盘/光驱/可移动盘）"}
    if not _is_windows() and drive != "/":
        return {"ok": False, "error": "非 Windows 平台仅支持 /"}
    return {"ok": True, "drive": drive}


def _runs_root() -> Path:
    override = os.environ.get("OS_DEFRAG_MANIFEST_DIR", "").strip()
    if override:
        return Path(override)
    base = os.environ.get("LOCALAPPDATA") or os.environ.get("TEMP") or str(Path.home())
    return Path(base) / RUNS_DIR_NAME


def _manifest_path() -> Path:
    root = _runs_root()
    root.mkdir(parents=True, exist_ok=True)
    return root / MANIFEST_NAME


def _append_run(entry: dict[str, Any]) -> None:
    with _manifest_path().open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry, ensure_ascii=False) + "\n")


def _read_runs() -> list[dict[str, Any]]:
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


def _run_defrag(drive: str, flag: str, *, timeout_seconds: int) -> dict[str, Any]:
    command = ["defrag", drive, flag, "/V"]
    try:
        completed = subprocess.run(
            command, capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=timeout_seconds,
        )
    except FileNotFoundError:
        return {"ok": False, "error": "defrag.exe 不可用（需要 Windows）"}
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": f"defrag 超时（>{timeout_seconds}s）"}
    output = (completed.stdout or "") + "\n" + (completed.stderr or "")
    return {
        "ok": completed.returncode == 0,
        "returncode": completed.returncode,
        "output": output,
        "parsed": _parse_defrag_output(output),
    }


def analyze(drive: str = "", *, timeout_seconds: int = 300) -> dict[str, Any]:
    """只读分析：碎片率 / 媒体类型 / 容量（需要管理员权限）。"""
    validated = _validate_drive(drive)
    if not validated["ok"]:
        return {"ok": False, "op": "analyze", "error": validated["error"]}
    drive = validated["drive"]

    volume: dict[str, Any] = {"drive": drive, "filesystem": _filesystem(drive)}
    try:
        usage = shutil.disk_usage(drive.rstrip("\\") + ("\\" if _is_windows() else ""))
        volume.update({"total_bytes": usage.total, "free_bytes": usage.free})
    except OSError:
        pass

    if not _is_windows():
        return {"ok": True, "op": "analyze", "volume": volume, "needs_admin": False,
                "note": "非 Windows 平台不提供碎片分析"}
    if not is_admin():
        return {
            "ok": True,
            "op": "analyze",
            "volume": volume,
            "needs_admin": True,
            # 可提权指引（2026-12-03）：告诉模型/用户存在 os_elevated 这条路，
            # 而不是让用户自己去「以管理员身份运行桌面客户端」。
            "elevatable": True,
            "elevate_purpose": "/defrag",
            "elevate_payload": {"op": "analyze", "drive": drive},
            "media_type": _media_type_hint(),
            "message": (
                "碎片分析需要管理员权限。可以让小钰用 os_elevated 提权执行"
                "（会弹出一次 Windows 授权窗口，点「是」即可）。"
            ),
        }
    result = _run_defrag(drive, "/A", timeout_seconds=max(60, min(timeout_seconds, 1800)))
    if not result.get("ok"):
        parsed = result.get("parsed") or {}
        return {
            "ok": False,
            "op": "analyze",
            "volume": volume,
            "error": result.get("error") or f"defrag /A 失败（rc={result.get('returncode')}）",
            "needs_admin": bool(parsed.get("needs_admin")),
            "output_tail": parsed.get("output_tail", ""),
        }
    parsed = result["parsed"]
    return {
        "ok": True,
        "op": "analyze",
        "volume": volume,
        "fragmentation_percent": parsed.get("fragmentation_percent"),
        "media_type": parsed.get("media_type") or _media_type_hint(),
        "recommendation": _recommend(parsed.get("media_type") or "", parsed.get("fragmentation_percent")),
        "output_tail": parsed.get("output_tail", ""),
    }


def _recommend(media_type: str, fragmentation: Any) -> str:
    if media_type == "ssd":
        return "固态盘：建议使用优化（自动重修剪/TRIM），不需要传统碎片整理"
    if isinstance(fragmentation, (int, float)):
        if fragmentation >= 10:
            return "机械盘碎片率偏高，建议执行碎片整理"
        return "机械盘碎片率正常，可暂不整理"
    return "建议先做只读分析确认碎片率"


def optimize(
    drive: str = "",
    *,
    mode: str = "auto",
    confirm: bool = False,
    timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    """执行优化/整理（需要 confirm=true 与管理员权限）。"""
    validated = _validate_drive(drive)
    if not validated["ok"]:
        return {"ok": False, "op": "optimize", "error": validated["error"]}
    drive = validated["drive"]
    mode = (mode or "auto").strip().lower()
    if mode not in _MODES:
        return {"ok": False, "op": "optimize", "error": f"mode 必须为 {'/'.join(_MODES)}"}
    if not confirm:
        return {
            "ok": True,
            "op": "optimize",
            "dry_run": True,
            "plan": {"drive": drive, "mode": mode, "flag": _MODES[mode]},
        }
    if not _is_windows():
        return {"ok": False, "op": "optimize", "error": "碎片整理仅支持 Windows"}
    if not is_admin():
        return {
            "ok": False,
            "op": "optimize",
            "needs_admin": True,
            "elevatable": True,
            "elevate_purpose": "/defrag",
            "elevate_payload": {"op": "optimize", "drive": drive, "mode": mode, "confirm": True},
            "error": (
                "磁盘整理需要管理员权限。可以让小钰用 os_elevated 提权执行"
                "（会弹出一次 Windows 授权窗口，点「是」即可）。"
            ),
        }

    timeout_seconds = max(
        60, min(int(timeout_seconds or DEFAULT_TIMEOUT_SECONDS), _max_timeout_seconds())
    )
    started = time.time()
    result = _run_defrag(drive, _MODES[mode], timeout_seconds=timeout_seconds)
    entry = {
        "drive": drive,
        "mode": mode,
        "started_at": int(started),
        "duration_seconds": int(time.time() - started),
        "ok": bool(result.get("ok")),
        "returncode": result.get("returncode"),
        "fragmentation_percent": (result.get("parsed") or {}).get("fragmentation_percent"),
        "media_type": (result.get("parsed") or {}).get("media_type"),
    }
    _append_run(entry)
    if not result.get("ok"):
        return {
            "ok": False,
            "op": "optimize",
            "entry": entry,
            "error": result.get("error") or f"defrag 失败（rc={result.get('returncode')}）",
            "output_tail": (result.get("parsed") or {}).get("output_tail", ""),
        }
    return {
        "ok": True,
        "op": "optimize",
        "entry": entry,
        "fragmentation_percent": entry["fragmentation_percent"],
        "media_type": entry["media_type"],
        "output_tail": (result.get("parsed") or {}).get("output_tail", ""),
    }


def status(drive: str = "") -> dict[str, Any]:
    """返回历史整理记录（可按盘过滤）。"""
    entries = _read_runs()
    if drive:
        wanted = drive.strip().upper().rstrip("\\")
        entries = [e for e in entries if str(e.get("drive", "")).upper() == wanted]
    return {"ok": True, "op": "status", "runs": entries[-20:], "is_admin": is_admin()}


def defrag_operation(payload: dict[str, Any]) -> dict[str, Any]:
    """worker /defrag 端点的 op 分派。"""
    op = str(payload.get("op") or "").strip().lower()
    if op == "list_volumes":
        return list_volumes()
    if op == "analyze":
        return analyze(str(payload.get("drive") or ""))
    if op == "optimize":
        return optimize(
            str(payload.get("drive") or ""),
            mode=str(payload.get("mode") or "auto"),
            confirm=bool(payload.get("confirm")),
            timeout_seconds=int(payload.get("timeout_seconds") or DEFAULT_TIMEOUT_SECONDS),
        )
    if op == "status":
        return status(str(payload.get("drive") or ""))
    return {"ok": False, "error": "op 必须为 list_volumes/analyze/optimize/status"}
