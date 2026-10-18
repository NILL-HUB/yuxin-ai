"""宿主机磁盘清理引擎（独立实现，供 os_automation_worker 的 /cleanup 端点调用）。

设计原则（安全优先）：
- **白名单根目录**：只清理下方显式登记的临时 / 缓存 / 日志目录；用户文档、桌面、
  下载等目录永不在扫描范围内。
- **时间阈值**：默认只清理超过阈值未修改的文件（临时文件 24h、日志 7 天），
  避免打断正在写入的程序。
- **不跟随链接**：遍历时跳过 symlink / junction（重解析点），防止跨卷误删。
- **保护名单**：文档 / 表格 / 演示 / PDF / 设计稿 / 压缩包 / 音视频等用户产物
  扩展名一律跳过；即使它们出现在缓存目录里也不动。
- **只读扫描**：scan 不产生任何写入；clean 逐文件删除并统计失败（占用中的文件
  跳过，不强制解锁）。
- **高风险项只报告**：pagefile / hiberfil / WinSxS / DriverStore / Windows.old /
  .NET NativeImages 只统计体积、不给删除入口（应走系统工具或 DISM）。

本模块不依赖第三方库，可在宿主机 worker 与容器测试中运行。
"""

from __future__ import annotations

import fnmatch
import glob
import os
import shutil
import stat
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable


# 用户产物扩展名保护名单：命中即跳过（大小写不敏感）。
PROTECTED_EXTENSIONS: frozenset[str] = frozenset({
    ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".wps", ".et", ".dps",
    ".pdf", ".txt", ".rtf", ".md", ".csv",
    ".psd", ".ai", ".indd", ".cdr", ".dwg", ".dxf",
    ".zip", ".rar", ".7z", ".tar", ".gz", ".bz2", ".xz",
    ".mp3", ".flac", ".wav", ".m4a", ".aac",
    ".mp4", ".mov", ".avi", ".mkv", ".flv", ".wmv", ".webm",
    ".db", ".sqlite", ".sqlite3", ".mdb", ".accdb",
    ".jpg", ".jpeg", ".png", ".gif", ".bmp", ".tif", ".tiff", ".webp", ".heic",
})

# 目录名保护名单：任何层级命中即跳过整棵子树。
PROTECTED_DIR_NAMES: frozenset[str] = frozenset({
    "documents", "desktop", "pictures", "videos", "music", "downloads",
    "wechat files", "wechatfiles", "onedrive", "dropbox",
    "system volume information", "$recycle.bin",
})


@dataclass
class CleanupCategory:
    """一个清理分类的定义。"""

    id: str
    label: str
    description: str
    risk: str  # safe / moderate / report_only
    default_enabled: bool
    min_age_hours: int
    patterns: tuple[str, ...] = ()
    file_patterns: tuple[str, ...] = ("*",)
    max_depth: int = 12
    needs_admin: bool = False
    extra_protected: tuple[str, ...] = ()

    def as_public(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "label": self.label,
            "description": self.description,
            "risk": self.risk,
            "default_enabled": self.default_enabled,
            "min_age_hours": self.min_age_hours,
            "needs_admin": self.needs_admin,
            "report_only": self.risk == "report_only",
        }


def _pct(var: str) -> str:
    return "%" + var + "%"


_USER_TEMP = (
    _pct("TEMP"),
    _pct("LOCALAPPDATA") + r"\Temp",
    _pct("USERPROFILE") + r"\AppData\Local\Temp",
)
_LOCAL = _pct("LOCALAPPDATA")
_ROAMING = _pct("APPDATA")
_WINDIR = _pct("WINDIR")
_SYSTEMDRIVE = _pct("SYSTEMDRIVE")


def _chromium_cache_patterns(browser_root: str) -> tuple[str, ...]:
    """Chromium 系浏览器的缓存目录（只碰 Cache 类目录，不碰历史/密码/书签）。"""
    subs = (
        "Cache", "Code Cache", "GPUCache", "ShaderCache", "GrShaderCache",
        "DawnCache", "DawnGraphiteCache", "DawnWebGPUCache",
    )
    patterns: list[str] = []
    for sub in subs:
        patterns.append(browser_root + "\\*\\" + sub)
    return tuple(patterns)


CATEGORIES: tuple[CleanupCategory, ...] = (
    CleanupCategory(
        id="user_temp",
        label="用户临时文件",
        description="当前用户 Temp 与 Windows Temp 下的临时文件（安装包残留、解压临时目录等）",
        risk="safe",
        default_enabled=True,
        min_age_hours=24,
        patterns=_USER_TEMP + (_WINDIR + r"\Temp",),
    ),
    CleanupCategory(
        id="browser_cache",
        label="浏览器缓存",
        description="Chrome / Edge / Firefox / 360 / QQ / 搜狗等浏览器的网页缓存与着色器缓存（不含历史、Cookie、密码）",
        risk="safe",
        default_enabled=True,
        min_age_hours=72,
        patterns=(
            *_chromium_cache_patterns(_LOCAL + r"\Google\Chrome\User Data"),
            *_chromium_cache_patterns(_LOCAL + r"\Microsoft\Edge\User Data"),
            *_chromium_cache_patterns(_LOCAL + r"\BraveSoftware\Brave-Browser\User Data"),
            *_chromium_cache_patterns(_LOCAL + r"\Vivaldi\User Data"),
            *_chromium_cache_patterns(_LOCAL + r"\360Chrome\Chrome\User Data"),
            *_chromium_cache_patterns(_LOCAL + r"\360ChromeX\Chrome\User Data"),
            *_chromium_cache_patterns(_LOCAL + r"\Tencent\QQBrowser\User Data"),
            *_chromium_cache_patterns(_LOCAL + r"\SogouExplorer\User Data"),
            *_chromium_cache_patterns(_LOCAL + r"\2345Explorer\User Data"),
            *_chromium_cache_patterns(_LOCAL + r"\Doubao\User Data"),
            _ROAMING + r"\Mozilla\Firefox\Profiles\*\cache2",
            _LOCAL + r"\Opera Software\Opera Stable\Cache",
            _LOCAL + r"\Opera Software\Opera Stable\Code Cache",
        ),
    ),
    CleanupCategory(
        id="app_cache",
        label="软件缓存与日志",
        description="常见软件（WPS / 飞书 / Steam / QQ 系 / 音乐 / 网盘等）的缓存、下载缓存与日志目录",
        risk="moderate",
        default_enabled=True,
        min_age_hours=72,
        patterns=(
            _ROAMING + r"\kingsoft\office6\cache",
            _ROAMING + r"\kingsoft\wps\addons\pool",
            _ROAMING + r"\LarkShell\sdk_storage\log",
            _LOCAL + r"\Feishu\sdk_storage\log",
            _LOCAL + r"\Steam\htmlcache",
            _ROAMING + r"\Tencent\Logs",
            _ROAMING + r"\duowan\yy\log",
            _ROAMING + r"\Netease\UU",
            _ROAMING + r"\BaiduYunKernel\Data",
            _LOCAL + r"\Microsoft\OneDrive\logs",
            _ROAMING + r"\QQ\dynamic_package",
            _ROAMING + r"\Tencent\QQ\Logs",
            _LOCAL + r"\Tencent\QQ\Logs",
        ),
        file_patterns=("*.log", "*.tlg", "*.tmp", "*.dmp", "*.old", "*.zip", "*.7z", "*.exe", "*.merge"),
    ),
    CleanupCategory(
        id="d3d_cache",
        label="显卡着色器缓存",
        description="DirectX / NVIDIA / AMD 着色器缓存（删除后由驱动自动重建）",
        risk="safe",
        default_enabled=True,
        min_age_hours=24,
        patterns=(
            _LOCAL + r"\D3DSCache",
            _LOCAL + r"\NVIDIA\DXCache",
            _LOCAL + r"\NVIDIA\GLCache",
            _LOCAL + r"\AMD\DxCache",
            _LOCAL + r"\AMD\GLCache",
        ),
    ),
    CleanupCategory(
        id="crash_dumps",
        label="崩溃转储",
        description="程序崩溃产生的 dump 文件（仅保留最近 24 小时）",
        risk="safe",
        default_enabled=True,
        min_age_hours=24,
        patterns=(
            _LOCAL + r"\CrashDumps",
            _WINDIR + r"\Minidump",
        ),
        file_patterns=("*.dmp", "*.mdmp", "*.hdmp"),
    ),
    CleanupCategory(
        id="system_logs",
        label="系统日志与安装日志",
        description="Windows 日志、WMI 跟踪、安装/升级日志（仅清理 7 天前）",
        risk="moderate",
        default_enabled=True,
        min_age_hours=168,
        patterns=(
            _WINDIR + r"\Logs",
            _WINDIR + r"\System32\LogFiles\WMI",
            _WINDIR + r"\Panther",
            _WINDIR + r"\debug",
        ),
        file_patterns=("*.log", "*.etl", "*.evtx", "*.txt", "*.cab"),
        needs_admin=True,
    ),
    CleanupCategory(
        id="windows_update_cache",
        label="Windows 更新缓存",
        description="已下载的更新包缓存（需要管理员权限；占用中的文件自动跳过）",
        risk="moderate",
        default_enabled=False,
        min_age_hours=72,
        patterns=(_WINDIR + r"\SoftwareDistribution\Download",),
        needs_admin=True,
    ),
    CleanupCategory(
        id="thumbnail_cache",
        label="缩略图缓存",
        description="资源管理器缩略图 / 图标缓存（被占用时自动跳过，重启后重建）",
        risk="safe",
        default_enabled=True,
        min_age_hours=24,
        patterns=(_LOCAL + r"\Microsoft\Windows\Explorer",),
        file_patterns=("thumbcache_*.db", "iconcache_*.db"),
        max_depth=0,
        # 缩略图/图标缓存本身是 .db 文件，显式豁免全局 .db 保护
        extra_protected=(".db",),
    ),
    CleanupCategory(
        id="recent_items",
        label="最近使用痕迹",
        description="开始菜单与资源管理器「最近使用的文件」快捷方式（隐私清理；只删快捷方式，不动原文件）",
        risk="moderate",
        default_enabled=False,
        min_age_hours=0,
        patterns=(_ROAMING + r"\Microsoft\Windows\Recent",),
        file_patterns=("*.lnk", "*.automaticDestinations-ms", "*.customDestinations-ms"),
        max_depth=0,
    ),
    CleanupCategory(
        id="recycle_bin",
        label="系统回收站",
        description="各磁盘 $Recycle.Bin 中已删除文件（永久清空，清空前请确认没有待恢复文件）",
        risk="moderate",
        default_enabled=False,
        min_age_hours=0,
        patterns=(_SYSTEMDRIVE + r"\$Recycle.Bin",),
        max_depth=3,
    ),
    # ---- 只报告，不提供删除 ----
    CleanupCategory(
        id="report_pagefile",
        label="虚拟内存/休眠文件（只报告）",
        description="pagefile.sys / hiberfil.sys / swapfile.sys：由系统管理，如需调整请在系统设置中操作",
        risk="report_only",
        default_enabled=True,
        min_age_hours=0,
        patterns=(
            _SYSTEMDRIVE + r"\pagefile.sys",
            _SYSTEMDRIVE + r"\hiberfil.sys",
            _SYSTEMDRIVE + r"\swapfile.sys",
        ),
        max_depth=0,
    ),
    CleanupCategory(
        id="report_component_store",
        label="组件存储与驱动仓库（只报告）",
        description="WinSxS / DriverStore：系统组件存储，请使用 DISM 或磁盘清理工具处理，直接删除会破坏系统",
        risk="report_only",
        default_enabled=True,
        min_age_hours=0,
        patterns=(
            _WINDIR + r"\WinSxS",
            _WINDIR + r"\System32\DriverStore\FileRepository",
        ),
    ),
    CleanupCategory(
        id="report_dotnet_images",
        label=".NET 本机映像缓存（只报告）",
        description="C:\\Windows\\assembly\\NativeImages_*：.NET 预编译映像，删除后需重新编译且可能影响程序启动",
        risk="report_only",
        default_enabled=True,
        min_age_hours=0,
        patterns=(_WINDIR + r"\assembly\NativeImages_*",),
    ),
    CleanupCategory(
        id="report_windows_old",
        label="旧版系统备份（只报告）",
        description="Windows.old：系统升级前的旧版本备份，请在「存储感知/磁盘清理」中删除",
        risk="report_only",
        default_enabled=True,
        min_age_hours=0,
        patterns=(_SYSTEMDRIVE + r"\Windows.old",),
    ),
)

_CATEGORY_INDEX: dict[str, CleanupCategory] = {c.id: c for c in CATEGORIES}


def _expand_pattern(pattern: str) -> list[Path]:
    """展开含 %ENV% 与通配符的路径模板；不存在的路径直接忽略。"""
    expanded = os.path.expandvars(pattern)
    if "%" in expanded:  # 未解析的自定义变量（如 %PROGRAMFILES(X86)%）尝试手工替换
        for name, value in (
            ("PROGRAMFILES(X86)", os.environ.get("ProgramFiles(x86)", "")),
            ("PROGRAMFILES", os.environ.get("ProgramFiles", "")),
            ("COMMONPROGRAMFILES", os.environ.get("CommonProgramFiles", "")),
        ):
            expanded = expanded.replace("%" + name + "%", value)
    if "%" in expanded and not os.path.exists(expanded):
        return []
    if any(ch in expanded for ch in "*?"):
        try:
            return [Path(p) for p in glob.glob(expanded)]
        except OSError:
            return []
    path = Path(expanded)
    return [path] if path.exists() else []


def resolve_category_roots(category: CleanupCategory) -> list[Path]:
    """解析分类的全部根路径（去重、保序）。"""
    seen: set[str] = set()
    roots: list[Path] = []
    for pattern in category.patterns:
        for path in _expand_pattern(pattern):
            key = os.path.normcase(str(path))
            if key in seen:
                continue
            seen.add(key)
            roots.append(path)
    return roots


def _is_reparse_point(entry: os.DirEntry[str]) -> bool:
    try:
        if entry.is_symlink():
            return True
        st = entry.stat(follow_symlinks=False)
        return bool(getattr(st, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)
    except OSError:
        return True  # 读不到属性时按危险处理，跳过


def _is_protected_file(path: Path, category: CleanupCategory) -> bool:
    suffix = path.suffix.lower()
    if suffix in PROTECTED_EXTENSIONS and suffix not in category.extra_protected:
        return True
    return False


def _allocated_size(path: Path, st: os.stat_result) -> int:
    """文件在磁盘上的实际占用（稀疏文件不能按逻辑大小统计）。

    Windows 用 GetCompressedFileSizeW（同时覆盖压缩与稀疏文件），失败回退 st_size；
    POSIX 用 st_blocks * 512。历史坑：NVIDIA DXCache 的 .nvph 是稀疏文件，
    逻辑大小可达 32GB 而实际占用极小，按 st_size 统计会严重虚报可释放空间。
    """
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes

            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            get_size = kernel32.GetCompressedFileSizeW
            get_size.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(wintypes.DWORD)]
            get_size.restype = wintypes.DWORD
            high = wintypes.DWORD(0)
            low = get_size(str(path), ctypes.byref(high))
            if low == 0xFFFFFFFF and ctypes.get_last_error() != 0:
                return st.st_size
            return (int(high.value) << 32) | int(low)
        except Exception:
            return st.st_size
    blocks = getattr(st, "st_blocks", None)
    if blocks:
        return int(blocks) * 512
    return st.st_size


def _is_protected_dir(name: str) -> bool:
    return name.lower() in PROTECTED_DIR_NAMES


def _iter_category_files(
    root: Path,
    category: CleanupCategory,
    *,
    item_limit: int,
    deadline: float,
    counter: list[int],
) -> Iterable[tuple[Path, int, float]]:
    """迭代分类根下的候选文件，产出 (path, size, mtime)。

    - 跳过符号链接 / junction；跳过保护目录；按 max_depth 限制深度；
    - 达到 item_limit 或 deadline 即停止（由调用方标记 truncated）。
    """
    if root.is_file():
        try:
            st = root.stat()
        except OSError:
            return
        if _match_file_patterns(root.name, category.file_patterns):
            counter[0] += 1
            yield root, _allocated_size(root, st), st.st_mtime
        return

    if not root.is_dir():
        return

    stack: list[tuple[Path, int]] = [(root, 0)]
    while stack:
        if counter[0] >= item_limit or time.monotonic() > deadline:
            return
        current, depth = stack.pop()
        try:
            entries = list(os.scandir(current))
        except OSError:
            continue
        for entry in entries:
            if counter[0] >= item_limit or time.monotonic() > deadline:
                return
            try:
                if entry.is_dir(follow_symlinks=False):
                    if _is_reparse_point(entry):
                        continue
                    if _is_protected_dir(entry.name):
                        continue
                    if depth + 1 > category.max_depth:
                        continue
                    stack.append((Path(entry.path), depth + 1))
                    continue
                if not entry.is_file(follow_symlinks=False):
                    continue
            except OSError:
                continue
            if not _match_file_patterns(entry.name, category.file_patterns):
                continue
            try:
                st = entry.stat(follow_symlinks=False)
            except OSError:
                continue
            counter[0] += 1
            yield Path(entry.path), _allocated_size(Path(entry.path), st), st.st_mtime


def _match_file_patterns(name: str, patterns: tuple[str, ...]) -> bool:
    if not patterns or patterns == ("*",):
        return True
    lowered = name.lower()
    return any(fnmatch.fnmatch(lowered, pattern.lower()) for pattern in patterns)


def _disk_free_bytes(path: Path) -> int:
    try:
        anchor = path.anchor or str(path)
        return int(shutil.disk_usage(anchor).free)
    except OSError:
        return -1


def _resolve_categories(category_ids: Iterable[str] | None, *, default_only: bool) -> tuple[list[CleanupCategory], list[str]]:
    """把请求的分类 ID 解析为分类对象；返回 (分类, 未知 ID)。"""
    if category_ids:
        wanted = [str(cid).strip() for cid in category_ids if str(cid).strip()]
        resolved: list[CleanupCategory] = []
        unknown: list[str] = []
        for cid in wanted:
            category = _CATEGORY_INDEX.get(cid)
            if category is None:
                unknown.append(cid)
            elif category not in resolved:
                resolved.append(category)
        return resolved, unknown
    if default_only:
        return [c for c in CATEGORIES if c.default_enabled], []
    return list(CATEGORIES), []


def _override_roots(roots_override: dict[str, Any] | None, category: CleanupCategory) -> list[Path] | None:
    if not roots_override:
        return None
    raw = roots_override.get(category.id)
    if raw is None:
        return None
    if isinstance(raw, (str, os.PathLike)):
        raw = [raw]
    return [Path(str(p)) for p in raw]


def scan_categories(
    category_ids: Iterable[str] | None = None,
    *,
    min_age_hours: int = 0,
    sample_limit: int = 8,
    item_limit: int = 200000,
    deadline_seconds: float = 90.0,
    roots_override: dict[str, Any] | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """只读扫描：统计各分类的可清理文件数量、体积与最大样本。"""
    categories, unknown = _resolve_categories(category_ids, default_only=True)
    if category_ids:
        # 显式指定分类时，report_only 也允许（只报告）
        pass
    now = now if now is not None else time.time()
    deadline = time.monotonic() + max(deadline_seconds, 1.0)
    results: list[dict[str, Any]] = []
    total_bytes = 0
    total_files = 0
    free_before = -1

    for category in categories:
        roots = _override_roots(roots_override, category) or resolve_category_roots(category)
        if not roots:
            results.append({
                **category.as_public(),
                "roots": [],
                "files": 0,
                "bytes": 0,
                "samples": [],
                "truncated": False,
                "available": False,
            })
            continue
        if free_before < 0:
            free_before = _disk_free_bytes(roots[0])
        age_hours = min_age_hours or category.min_age_hours
        cutoff = now - age_hours * 3600 if age_hours > 0 else None
        counter = [0]
        files = 0
        bytes_total = 0
        samples: list[tuple[int, str]] = []
        for path, size, mtime in _iter_many(
            roots, category, item_limit=item_limit, deadline=deadline, counter=counter
        ):
            if cutoff is not None and mtime > cutoff:
                continue
            if _is_protected_file(path, category):
                continue
            files += 1
            bytes_total += size
            samples.append((size, str(path)))
            if len(samples) > sample_limit * 4:
                samples.sort(reverse=True)
                del samples[sample_limit:]
        samples.sort(reverse=True)
        truncated = counter[0] >= item_limit or time.monotonic() > deadline
        total_bytes += bytes_total
        total_files += files
        results.append({
            **category.as_public(),
            "roots": [str(p) for p in roots],
            "files": files,
            "bytes": bytes_total,
            "samples": [{"path": p, "size": s} for s, p in samples[:sample_limit]],
            "truncated": truncated,
            "available": True,
        })

    return {
        "ok": True,
        "op": "scan",
        "categories": results,
        "unknown_categories": unknown,
        "total_files": total_files,
        "total_bytes": total_bytes,
        "free_bytes_before": free_before,
        "scanned_at": int(now),
    }


def _iter_many(
    roots: list[Path],
    category: CleanupCategory,
    *,
    item_limit: int,
    deadline: float,
    counter: list[int],
) -> Iterable[tuple[Path, int, float]]:
    for root in roots:
        yield from _iter_category_files(root, category, item_limit=item_limit, deadline=deadline, counter=counter)


def clean_categories(
    category_ids: Iterable[str] | None = None,
    *,
    min_age_hours: int = 0,
    max_files: int = 200000,
    deadline_seconds: float = 900.0,
    roots_override: dict[str, Any] | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """执行清理（永久删除）：逐文件删除，占用中 / 保护名单自动跳过。"""
    categories, unknown = _resolve_categories(category_ids, default_only=False)
    if not category_ids:
        # 未指定分类时只清理默认启用且非 report_only 的分类
        categories = [c for c in categories if c.default_enabled and c.risk != "report_only"]
    deletable = [c for c in categories if c.risk != "report_only"]
    skipped_report = [c.id for c in categories if c.risk == "report_only"]

    now = now if now is not None else time.time()
    deadline = time.monotonic() + max(deadline_seconds, 1.0)
    results: list[dict[str, Any]] = []
    total_deleted = 0
    total_bytes = 0
    total_failed = 0
    total_skipped_locked = 0
    free_before = -1

    for category in deletable:
        roots = _override_roots(roots_override, category) or resolve_category_roots(category)
        if free_before < 0 and roots:
            free_before = _disk_free_bytes(roots[0])
        age_hours = min_age_hours or category.min_age_hours
        cutoff = now - age_hours * 3600 if age_hours > 0 else None
        counter = [0]
        deleted = 0
        deleted_bytes = 0
        failed = 0
        locked = 0
        dirs_touched: set[Path] = set()
        for path, size, mtime in _iter_many(
            roots, category, item_limit=max_files, deadline=deadline, counter=counter
        ):
            if total_deleted >= max_files or time.monotonic() > deadline:
                break
            if cutoff is not None and mtime > cutoff:
                continue
            if _is_protected_file(path, category):
                continue
            if _delete_file(path):
                deleted += 1
                deleted_bytes += size
                dirs_touched.add(path.parent)
            else:
                failed += 1
                if _is_locked_error(path):
                    locked += 1
        _prune_empty_dirs(dirs_touched, roots)
        total_deleted += deleted
        total_bytes += deleted_bytes
        total_failed += failed
        total_skipped_locked += locked
        results.append({
            **category.as_public(),
            "roots": [str(p) for p in roots],
            "deleted_files": deleted,
            "deleted_bytes": deleted_bytes,
            "failed_files": failed,
            "locked_files": locked,
        })

    free_after = -1
    for category in deletable:
        roots = _override_roots(roots_override, category) or resolve_category_roots(category)
        if roots:
            free_after = _disk_free_bytes(roots[0])
            break

    return {
        "ok": True,
        "op": "clean",
        "categories": results,
        "unknown_categories": unknown,
        "skipped_report_only": skipped_report,
        "deleted_files": total_deleted,
        "deleted_bytes": total_bytes,
        "failed_files": total_failed,
        "locked_files": total_skipped_locked,
        "free_bytes_before": free_before,
        "free_bytes_after": free_after,
        "finished_at": int(now),
    }


def _delete_file(path: Path) -> bool:
    try:
        os.remove(path)
        return True
    except PermissionError:
        # 只读属性导致失败时尝试去掉只读再删一次
        try:
            os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
            os.remove(path)
            return True
        except OSError:
            return False
    except OSError:
        return False


def _is_locked_error(path: Path) -> bool:
    """判断文件是否仍被占用（占用类失败不计入「异常」，只是跳过）。"""
    if not path.exists():
        return False
    try:
        with open(path, "rb"):
            return False
    except PermissionError:
        return True
    except OSError:
        return False


def _prune_empty_dirs(dirs: Iterable[Path], roots: list[Path]) -> None:
    """自底向上删除清理后变空的子目录（保留分类根目录本身）。"""
    root_keys = {os.path.normcase(str(root)) for root in roots}
    for directory in sorted(set(dirs), key=lambda p: len(str(p)), reverse=True):
        current = directory
        while True:
            key = os.path.normcase(str(current))
            if key in root_keys or not current.name:
                break
            try:
                current.rmdir()
            except OSError:
                break
            parent = current.parent
            if parent == current:
                break
            current = parent


def list_categories() -> dict[str, Any]:
    """列出全部分类元数据（含只报告项）。"""
    return {"ok": True, "op": "list", "categories": [c.as_public() for c in CATEGORIES]}
