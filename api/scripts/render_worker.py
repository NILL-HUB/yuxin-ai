"""本机渲染 worker（用户设备侧出片）。

由桌面客户端（Electron 主进程）托管启动，经本地能力桥（desktop/bridge.js）
的 `/render` 路由被服务端调用；也可在服务端容器内独立运行（回退通道）。

与 browser/computer worker 同一范式：ThreadingHTTPServer + Bearer 常量时间鉴权。
差异点：渲染是分钟级长任务，且**不返回产物字节流**——只回传落盘路径与体积，
由调用方（服务端）自行取回入库，避免在 HTTP body 里搬运几十 MB 视频。

安全模型：
- 仅接受 Authorization: Bearer <RENDER_WORKER_TOKEN>；
- 未配置 token 时拒绝启动；
- 仅在调用方指定的工作目录内写文件，不暴露任意路径读能力。

硬依赖（与 hyperframes_renderer 一致，缺一不可）：
HYPERFRAMES_BROWSER_PATH / HYPERFRAMES_FFMPEG_PATH / HYPERFRAMES_FFPROBE_PATH。
"""

from __future__ import annotations

import argparse
import base64
import hmac
import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import Any

logger = logging.getLogger("render_worker")

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8768

_SAFE_NAME_RE = re.compile(r"[^A-Za-z0-9._-]+")

_REQUIRED_ENV_KEYS = (
    "HYPERFRAMES_BROWSER_PATH",
    "HYPERFRAMES_FFMPEG_PATH",
    "HYPERFRAMES_FFPROBE_PATH",
)


def _env(key: str, default: str = "") -> str:
    return str(os.environ.get(key, default) or "").strip()


def _authorized(header_value: str) -> bool:
    """常量时间比对 Bearer token；未配置 token 一律拒绝。"""
    expected = _env("RENDER_WORKER_TOKEN")
    if not expected:
        return False
    header = str(header_value or "")
    if not header.lower().startswith("bearer "):
        return False
    return hmac.compare_digest(header[7:].strip(), expected)


def _validate_payload(payload: dict[str, Any]) -> dict[str, Any] | None:
    """校验入参，返回错误 dict 或 None。"""
    composition = payload.get("composition")
    if not isinstance(composition, dict):
        return {"ok": False, "error": "composition 必须是对象"}
    segments = composition.get("segments")
    if not isinstance(segments, list) or not segments:
        return {"ok": False, "error": "composition.segments 必须是非空列表"}
    return None


def _load_settings() -> Any:
    """构造渲染器所需配置视图（属性访问语义，与 server 侧一致）。

    本 worker 不依赖 Flask / internal.context，直接读环境变量并包成对象——
    ``hyperframes_renderer`` 全部用 ``getattr(settings, "HYPERFRAMES_*")``
    属性读取，对 dict 做 getattr 会静默落空。
    """
    return SimpleNamespace(
        HYPERFRAMES_BROWSER_PATH=_env("HYPERFRAMES_BROWSER_PATH"),
        HYPERFRAMES_FFMPEG_PATH=_env("HYPERFRAMES_FFMPEG_PATH"),
        HYPERFRAMES_FFPROBE_PATH=_env("HYPERFRAMES_FFPROBE_PATH"),
        HYPERFRAMES_CLI_VERSION=_env("HYPERFRAMES_CLI_VERSION") or "0.8.42",
        HYPERFRAMES_CLI_BIN=_env("HYPERFRAMES_CLI_BIN"),
    )


def _render_composition(
    composition_spec: dict, *, output_path: str, settings: Any
) -> str:
    """默认实现：复用服务端渲染器的 CLI 调用（测试会替换本函数）。"""
    from internal.core.video.composition_builder import build_composition_html
    from internal.core.video.hyperframes_renderer import (
        RenderEnvironmentError,
        render_composition as render_impl,
    )

    missing = [key for key in _REQUIRED_ENV_KEYS if not getattr(settings, key, "")]
    if missing:
        raise RenderEnvironmentError("渲染环境缺少必需配置：" + "、".join(missing))

    work_dir = Path(output_path).parent
    (work_dir / "index.html").write_text(
        build_composition_html(composition_spec), encoding="utf-8"
    )
    render_impl(
        project_dir=work_dir,
        output_path=Path(output_path),
        settings=settings,
        quality="standard",
        fps=int(composition_spec.get("fps") or 30),
    )
    return str(output_path)


def _cleanup_dir(path: str) -> None:
    shutil.rmtree(path, ignore_errors=True)


# 成功作业的产物目录会**刻意保留**，等调用方经 /artifact 取回后再删。
# 但服务端取回可能失败或根本没取（如进程被杀、网络中断），若无兜底清理，
# 用户设备上的 %TEMP%/hf-local-* 会缓慢堆积。故在 worker 启动时
# 清扫超龄残留（默认 24h），以及长期未取回的中间目录。
#
# 两类作业各一种前缀（渲染 / 成片精修），**清扫与 /artifact 路径校验共用本元组**：
# 曾因 /artifact 只认渲染前缀，成片精修（hf-local-finish-*）取回被拒
# 「产物路径不在允许范围内」——新增作业类型时只需在这里加前缀，无第二处。
_RENDER_WORK_PREFIX = "hf-local-render-"
_FINISH_WORK_PREFIX = "hf-local-finish-"
_CLEAN_WORK_PREFIX = "hf-local-clean-"
_STYLE_WORK_PREFIX = "hf-local-style-"
_SUBTITLE_WORK_PREFIX = "hf-local-subtitle-"
_WORK_DIR_PREFIXES: tuple[str, ...] = (
    _RENDER_WORK_PREFIX,
    _FINISH_WORK_PREFIX,
    _CLEAN_WORK_PREFIX,
    _STYLE_WORK_PREFIX,
    _SUBTITLE_WORK_PREFIX,
)
_DEFAULT_WORK_DIR_TTL_SEC = 24 * 3600


def _work_dir_ttl_sec() -> int:
    """残留工作目录的存活上限（秒）；RENDER_WORKER_WORK_DIR_TTL_SEC 可覆盖。"""
    raw = _env("RENDER_WORKER_WORK_DIR_TTL_SEC")
    if not raw:
        return _DEFAULT_WORK_DIR_TTL_SEC
    try:
        value = int(raw)
    except (TypeError, ValueError):
        logger.warning("RENDER_WORKER_WORK_DIR_TTL_SEC 非法（%s），改用默认值", raw)
        return _DEFAULT_WORK_DIR_TTL_SEC
    return value if value > 0 else _DEFAULT_WORK_DIR_TTL_SEC


def sweep_stale_work_dirs(
    *, now: float | None = None, ttl_sec: int | None = None, tmp_root: str | None = None
) -> list[str]:
    """清扫超龄的残留工作目录，返回被删除的目录路径列表。

    安全边界（与 `_read_artifact` 同口径，避免误删用户文件）：
    - 只在系统临时目录的**直接子目录**里找；
    - 目录名必须以 `_WORK_DIR_PREFIXES` 之一开头（渲染 / 成片精修）；
    - 仅当 mtime 早于 `now - ttl_sec` 才删。

    Args:
        now: 当前时间戳（测试注入，默认 time.time()）。
        ttl_sec: 存活上限秒数（默认取 `_work_dir_ttl_sec()`）。
        tmp_root: 临时目录根（测试注入，默认 `tempfile.gettempdir()`）。
    """
    import time

    current = time.time() if now is None else now
    ttl = _work_dir_ttl_sec() if ttl_sec is None else ttl_sec
    root = Path(tmp_root or tempfile.gettempdir())

    removed: list[str] = []
    try:
        entries = list(root.iterdir())
    except OSError:
        logger.warning("清扫渲染残留目录失败：无法列出 %s", root, exc_info=True)
        return removed

    for entry in entries:
        try:
            if not entry.is_dir() or not entry.name.startswith(_WORK_DIR_PREFIXES):
                continue
            if entry.stat().st_mtime > current - ttl:
                continue
            _cleanup_dir(str(entry))
            removed.append(str(entry))
            logger.info("已清扫超龄渲染残留目录：%s", entry)
        except OSError:
            logger.warning("清扫渲染残留目录失败：%s", entry, exc_info=True)
    return removed


def _run_render(payload: dict[str, Any]) -> dict[str, Any]:
    """执行一次渲染，返回 {ok, path, size_bytes, name} 或 {ok: False, error}。"""
    validation_error = _validate_payload(payload)
    if validation_error is not None:
        return validation_error

    settings = _load_settings()
    composition = payload["composition"]
    name = str(payload.get("name") or "渲染成品").strip() or "渲染成品"
    work_dir = tempfile.mkdtemp(prefix=_RENDER_WORK_PREFIX)
    try:
        output_path = str(Path(work_dir) / "output.mp4")
        produced = _render_composition(
            composition, output_path=output_path, settings=settings
        )
        artifact = Path(produced)
        if not artifact.is_file() or artifact.stat().st_size <= 0:
            _cleanup_dir(work_dir)
            return {"ok": False, "error": "渲染未产出有效文件"}
    except Exception as exc:  # noqa: BLE001 - worker 边界必须转成 JSON 错误
        logger.warning("本机渲染失败: %s", exc, exc_info=True)
        _cleanup_dir(work_dir)
        return {"ok": False, "error": f"本机渲染失败: {exc}"}

    # 成功：**保留 work_dir**——调用方随后经 `/artifact` 取回产物，
    # 取走后由 `_read_artifact` 清理该目录。
    return {
        "ok": True,
        "path": str(artifact),
        "size_bytes": artifact.stat().st_size,
        "name": name,
    }


def _persist_to_local_dir(source: Path, persist_dir: str, name: str) -> tuple[str, int]:
    """把产物复制到用户本机的**本地库目录**，返回 (稳定路径, 字节数)。

    为什么必须搬：工作目录在用户 %TEMP% 下（`hf-local-*`，24h 后由清扫任务删除）。
    **本地知识库**登记的是"文件在用户电脑上的路径"，指向临时目录会让文件一天后消失
    （实测风险点）。搬到稳定目录后，该路径可长期复用（预览/发布/再次剪辑都靠它）。
    """
    target_dir = Path(persist_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    safe_name = re.sub(r'[\/:*?"<>|]+', "_", str(name or "artifact")).strip() or "artifact"
    suffix = source.suffix or ".mp4"
    if not safe_name.lower().endswith(suffix.lower()):
        safe_name = f"{safe_name}{suffix}"
    target = target_dir / safe_name
    if target.exists():
        target = target_dir / f"{Path(safe_name).stem}-{uuid.uuid4().hex[:8]}{suffix}"
    shutil.copy2(source, target)
    return str(target), target.stat().st_size


def _download_asset(url: str, dest: Path) -> None:
    """下载素材到本机工作目录（http/https；服务端下发的是带签名直链）。"""
    with urllib.request.urlopen(url, timeout=600) as response, open(dest, "wb") as handle:
        shutil.copyfileobj(response, handle)


def _probe_seconds(ffprobe_exe: str, path: str) -> float:
    """探测时长（秒）；失败返回 0。"""
    try:
        result = subprocess.run(
            [
                ffprobe_exe, "-v", "error",
                "-show_entries", "format=duration",
                "-of", "default=noprint_wrappers=1:nokey=1",
                path,
            ],
            capture_output=True, text=True, timeout=60, check=False,
        )
        return float((result.stdout or "0").strip() or 0)
    except Exception:  # noqa: BLE001
        return 0.0


def _probe_has_audio(ffprobe_exe: str, path: str) -> bool:
    """探测源素材是否含音轨；**探测失败按「有音轨」处理**（保持既有行为）。

    为什么需要：装配遍按 ``[i:a]`` 做 acrossfade/concat，输入缺音轨时 ffmpeg
    直接报 "Stream specifier ':a' ... matches no streams"。静音视频（录屏/动图
    转出的 mp4）并不少见，归一阶段补静音比在装配阶段逐段判空更稳。
    """
    try:
        result = subprocess.run(
            [
                ffprobe_exe, "-v", "error",
                "-select_streams", "a",
                "-show_entries", "stream=index",
                "-of", "csv=p=0",
                path,
            ],
            capture_output=True, text=True, timeout=60, check=False,
        )
        if getattr(result, "returncode", 0) != 0:
            return True
        return bool(str(getattr(result, "stdout", "") or "").strip())
    except Exception:  # noqa: BLE001 - 探测失败不阻断出片
        return True


def _measure_loudness(ffmpeg_exe: str, path: str) -> float | None:
    """测素材整体响度（LUFS）用于**段间对齐**；失败返回 None。"""
    from internal.core.video.ffmpeg_finish import (
        build_loudness_analysis_command,
        parse_loudness_json,
    )

    try:
        result = subprocess.run(
            build_loudness_analysis_command(ffmpeg_exe, source=path),
            capture_output=True, timeout=600, check=False,
        )
    except Exception:  # noqa: BLE001
        return None
    return parse_loudness_json((result.stderr or b"").decode("utf-8", errors="replace"))


def _run_finish(payload: dict[str, Any]) -> dict[str, Any]:
    """成片精修作业（**本机执行**）：下载素材 → 逐段归一 → 装配 → 回传产物路径。

    为什么在本机：精修是重任务（多路素材解码 + 两次编码 + 防抖），设计上重算力外部化
    到用户设备（云端常驻只做轻量内容）。产物同样只回传路径与体积（视频较大，不走
    HTTP body），由服务端经 `/artifact` 取回入库。
    """
    from internal.core.video.ffmpeg_finish import (
        build_clip_normalize_command,
        build_finish_command,
        build_loudness_analysis_command,
        build_loudness_normalize_command,
        build_stabilize_detect_command,
        gain_for_loudness,
        normalize_plan,
        parse_loudness_report,
    )

    finish = payload.get("finish")
    if not isinstance(finish, dict):
        return {"ok": False, "error": "finish 必须是对象"}
    clip_urls = finish.get("clips")
    if not isinstance(clip_urls, list) or not clip_urls:
        return {"ok": False, "error": "finish.clips 必须是非空列表"}

    ffmpeg_exe = _env("HYPERFRAMES_FFMPEG_PATH")
    ffprobe_exe = _env("HYPERFRAMES_FFPROBE_PATH")
    if not ffmpeg_exe or not ffprobe_exe:
        return {
            "ok": False,
            "error": "本机缺少 ffmpeg/ffprobe（HYPERFRAMES_FFMPEG_PATH / "
            "HYPERFRAMES_FFPROBE_PATH 未配置）",
        }

    name = str(payload.get("name") or "成片").strip() or "成片"
    work_dir = Path(tempfile.mkdtemp(prefix=_FINISH_WORK_PREFIX))
    try:
        normalized = normalize_plan(finish.get("plan"))
        if len(normalized["clips"]) != len(clip_urls):
            return {"ok": False, "error": "plan.clips 与 finish.clips 数量不一致"}

        sources: list[Path] = []
        for index, url in enumerate(clip_urls):
            dest = work_dir / f"src-{index}.mp4"
            _download_asset(str(url), dest)
            sources.append(dest)
        bgm_path: Path | None = None
        bgm_gain_db = 0.0
        bgm_plan = normalized["audio"]["bgm"]
        if bgm_plan and finish.get("bgm"):
            bgm_path = work_dir / "bgm-source"
            _download_asset(str(finish["bgm"]), bgm_path)

        # 贴纸/画中画素材（与 plan.overlays 一一对应）
        overlay_paths: list[str] = []
        for index, url in enumerate(finish.get("overlays") or []):
            dest = work_dir / f"overlay-{index}"
            _download_asset(str(url), dest)
            overlay_paths.append(str(dest))

        ass_path: Path | None = None
        if str(finish.get("ass") or "").strip():
            ass_path = work_dir / "subtitle.ass"
            ass_path.write_text(str(finish["ass"]), encoding="utf-8")

        target_loudness = normalized["audio"]["loudness_lufs"]
        clip_paths: list[str] = []
        durations: list[float] = []
        for index, clip in enumerate(normalized["clips"]):
            source = sources[index]
            # 图片 = 静帧（服务端按 knowledge_document.media_type 写入 source_kind）：
            # 没有自身时长，不能 trim（只会剩 ≈0.04s 单帧），按计划窗口循环铺满。
            is_image = str(clip.get("source_kind") or "") == "image"
            has_audio = (not is_image) and _probe_has_audio(ffprobe_exe, str(source))
            gain = 0.0
            if not is_image and has_audio:
                gain = gain_for_loudness(
                    _measure_loudness(ffmpeg_exe, str(source)), target_loudness
                )
            normalized["clips"][index]["gain_db"] = gain
            transform_file: str | None = None
            if clip["stabilize"] and not is_image:
                candidate = str(work_dir / f"stab-{index}.trf")
                detect = build_stabilize_detect_command(
                    ffmpeg_exe, source=str(source), transform_file=candidate
                )
                try:
                    subprocess.run(detect, capture_output=True, timeout=1800, check=True)
                    transform_file = candidate if Path(candidate).is_file() else None
                except Exception:  # noqa: BLE001 - 防抖失败不阻断出片
                    transform_file = None
            normalized_clip = work_dir / f"norm-{index}.mp4"
            if is_image:
                logger.info(
                    "第 %d 段为图片静帧：按窗口 %.2fs 循环铺满（不 trim / 不变速）",
                    index + 1,
                    max(0.0, float(clip.get("out_sec") or 0.0) - float(clip.get("in_sec") or 0.0)),
                )
            normalize_cmd = build_clip_normalize_command(
                ffmpeg_exe,
                source=str(source),
                output=str(normalized_clip),
                clip=normalized["clips"][index],
                width=normalized["output"]["width"],
                height=normalized["output"]["height"],
                fps=normalized["output"]["fps"],
                transform_file=transform_file,
                source_is_image=is_image,
                source_has_audio=has_audio,
            )
            proc = subprocess.run(normalize_cmd, capture_output=True, timeout=1800, check=False)
            if proc.returncode != 0 or not normalized_clip.is_file():
                detail = (proc.stderr or b"").decode("utf-8", errors="replace")[-300:]
                return {"ok": False, "error": f"第 {index + 1} 段归一失败：{detail}"}
            clip_paths.append(str(normalized_clip))
            durations.append(_probe_seconds(ffprobe_exe, str(normalized_clip)))

        if bgm_path is not None and bgm_plan:
            bgm_lufs = _measure_loudness(ffmpeg_exe, str(bgm_path))
            desired = target_loudness + float(bgm_plan["gain_db"])
            bgm_gain_db = (
                0.0 if bgm_lufs is None else max(-24.0, min(24.0, desired - bgm_lufs))
            )

        output_path = work_dir / "output.mp4"
        assemble_cmd = build_finish_command(
            ffmpeg_exe,
            clip_paths=clip_paths,
            clip_durations=durations,
            plan=normalized,
            output=str(output_path),
            srt_path=str(ass_path) if ass_path else None,
            bgm_path=str(bgm_path) if bgm_path else None,
            bgm_gain_db=bgm_gain_db,
            overlay_paths=overlay_paths,
        )
        proc = subprocess.run(assemble_cmd, capture_output=True, timeout=2400, check=False)
        if proc.returncode != 0 or not output_path.is_file():
            stderr_text = (proc.stderr or b"").decode("utf-8", errors="replace")
            detail = " | ".join(
                line.strip()
                for line in stderr_text.splitlines()
                if any(key in line for key in ("Error", "Invalid", "No such", "failed"))
            )[:300] or stderr_text[-200:]
            return {"ok": False, "error": f"成片装配失败：{detail}"}

        # 成片级响度归一（单一权威）：装配产物 → 实测 I/TP/LRA → 第二遍精确归一。
        # 视频流 `-c:v copy`，只重编码音频——画质零损失，几秒钟。失败不阻断出片：
        # 装配产物本身已可用（有真峰护栏），只是响度是近似的。
        measure_cmd = build_loudness_analysis_command(ffmpeg_exe, source=str(output_path))
        measured = subprocess.run(
            measure_cmd, capture_output=True, timeout=600, check=False
        )
        report = parse_loudness_report(
            (measured.stderr or b"").decode("utf-8", errors="replace")
        )
        if report:
            normalized_output = work_dir / "output-normalized.mp4"
            normalize_cmd = build_loudness_normalize_command(
                ffmpeg_exe,
                source=str(output_path),
                output=str(normalized_output),
                measured=report,
                target_lufs=float(target_loudness),
            )
            norm_proc = subprocess.run(
                normalize_cmd, capture_output=True, timeout=900, check=False
            )
            if norm_proc.returncode == 0 and normalized_output.is_file():
                output_path = normalized_output
            else:
                logger.warning(
                    "成片响度归一遍失败（沿用装配产物）：%s",
                    (norm_proc.stderr or b"").decode("utf-8", errors="replace")[-200:],
                )
        else:
            logger.warning("成片响度测量失败（沿用装配产物，响度为近似值）")
    except Exception as exc:  # noqa: BLE001 - worker 边界必须转成 JSON 错误
        logger.warning("本机成片精修失败: %s", exc, exc_info=True)
        _cleanup_dir(str(work_dir))
        return {"ok": False, "error": f"本机成片精修失败: {exc}"}

    # 成功：保留 work_dir；调用方经 /artifact 取回后由 _read_artifact 清理。
    # persist_dir 非空 = 产物要进「本地知识库」：搬到稳定目录并把该路径回给服务端登记
    # （工作目录会被清扫，不能作为长期路径）。
    persist_dir = str(payload.get("persist_dir") or "").strip()
    if persist_dir:
        try:
            persisted_path, persisted_size = _persist_to_local_dir(output_path, persist_dir, name)
        except Exception as exc:  # noqa: BLE001 - 搬运失败不否定已出的成片
            logger.warning("产物搬运到本地库目录失败: %s", exc, exc_info=True)
            return {
                "ok": True,
                "path": str(output_path),
                "size_bytes": output_path.stat().st_size,
                "name": name,
                "persist_error": f"搬运到本地库目录失败：{exc}",
                **_probe_output_media(ffprobe_exe, str(output_path)),
            }
        return {
            "ok": True,
            "path": persisted_path,
            "size_bytes": persisted_size,
            "name": name,
            "work_path": str(output_path),
            **_probe_output_media(ffprobe_exe, persisted_path),
        }
    return {
        "ok": True,
        "path": str(output_path),
        "size_bytes": output_path.stat().st_size,
        "name": name,
        **_probe_output_media(ffprobe_exe, str(output_path)),
    }


def _probe_output_media(ffprobe_exe: str, path: str) -> dict[str, Any]:
    """成片元信息（时长 / 分辨率）——**上报而非闸门**：探测失败只丢字段。

    为什么必须回传：Agent 的出片规范带硬约束（如「15 秒 ±0.5」），此前结果里只有
    产物路径与体积，自检只能另外起 shell 跑 ffprobe——2026-10-19 实测本机 PATH 里
    没有 ffprobe，Agent 反复重试直至撞上工具迭代上限中断，成片质量无法自我确认。
    渲染本来就依赖 ffprobe（下方 _probe_seconds/_probe_dimensions），探测成本可忽略。
    """
    info: dict[str, Any] = {}
    try:
        seconds = _probe_seconds(ffprobe_exe, path)
        if seconds > 0:
            info["duration_sec"] = round(seconds, 3)
    except Exception:  # noqa: BLE001 - 元信息探测失败不影响已出的成片
        logger.warning("成片时长探测失败: %s", path, exc_info=True)
    try:
        width, height = _probe_dimensions(ffprobe_exe, path)
        if width and height:
            info["width"] = int(width)
            info["height"] = int(height)
    except Exception:  # noqa: BLE001
        logger.warning("成片分辨率探测失败: %s", path, exc_info=True)
    return info


def _probe_fps(ffprobe_exe: str, path: str) -> int:
    """探测视频帧率（取分子/分母并四舍五入）；失败返回 0。"""
    try:
        result = subprocess.run(
            [
                ffprobe_exe, "-v", "error",
                "-select_streams", "v:0",
                "-show_entries", "stream=r_frame_rate",
                "-of", "default=noprint_wrappers=1:nokey=1",
                path,
            ],
            capture_output=True, text=True, timeout=60, check=False,
        )
        raw = (result.stdout or "").strip()
        if "/" in raw:
            num, den = raw.split("/", 1)
            return int(round(float(num) / float(den))) if float(den) else 0
        return int(round(float(raw))) if raw else 0
    except Exception:  # noqa: BLE001
        return 0


def _probe_dimensions(ffprobe_exe: str, path: str) -> tuple[int, int]:
    """探测视频宽高；失败返回 (0, 0)（调用方据此报可读错误）。"""
    try:
        result = subprocess.run(
            [
                ffprobe_exe, "-v", "error",
                "-select_streams", "v:0",
                "-show_entries", "stream=width,height",
                "-of", "default=noprint_wrappers=1:nokey=1",
                path,
            ],
            capture_output=True, text=True, timeout=60, check=False,
        )
        parts = [line.strip() for line in (result.stdout or "").splitlines() if line.strip()]
        if len(parts) >= 2:
            return int(parts[0]), int(parts[1])
    except Exception:  # noqa: BLE001
        pass
    return 0, 0


def _run_clean(payload: dict[str, Any]) -> dict[str, Any]:
    """素材加工作业（**本机执行**）：去水印 / 提清晰度 / 抽音频。

    为什么在本机：放大与去水印都要重编码整条素材（分钟级、吃 CPU），与成片精修同属
    重任务，按既定架构一律外部化到用户设备。

    负载形状（服务端组装）::

        {"job": "clean",
         "clean": {"source": <素材直链>, "ops": {crop/delogo/scale/width/sharpen},
                   "extract_audio": bool, "name": <成品名>}}

    返回 ``{ok, path, size_bytes, name, audio_path?, audio_size_bytes?, audio_name?}``
    ——产物只回传路径与体积，由服务端经 `/artifact` 取回（与 finish 同约定）。
    """
    from internal.core.video.ffmpeg_asset import (
        build_clean_command,
        build_extract_audio_command,
        normalize_clean_ops,
        validate_against_frame,
    )

    clean = payload.get("clean")
    if not isinstance(clean, dict):
        return {"ok": False, "error": "clean 必须是对象"}
    source_url = str(clean.get("source") or "").strip()
    if not source_url:
        return {"ok": False, "error": "clean.source 不能为空"}

    ffmpeg_exe = _env("HYPERFRAMES_FFMPEG_PATH")
    ffprobe_exe = _env("HYPERFRAMES_FFPROBE_PATH")
    if not ffmpeg_exe or not ffprobe_exe:
        return {
            "ok": False,
            "error": "本机缺少 ffmpeg/ffprobe（HYPERFRAMES_FFMPEG_PATH / "
            "HYPERFRAMES_FFPROBE_PATH 未配置）",
        }

    name = str(payload.get("name") or clean.get("name") or "素材加工").strip() or "素材加工"
    work_dir = Path(tempfile.mkdtemp(prefix=_CLEAN_WORK_PREFIX))
    try:
        source = work_dir / "source"
        _download_asset(source_url, source)
        src_width, src_height = _probe_dimensions(ffprobe_exe, str(source))
        if not src_width or not src_height:
            return {"ok": False, "error": "无法读取素材画面尺寸（文件损坏或不是视频）"}

        ops = normalize_clean_ops(clean.get("ops"))
        validate_against_frame(ops, src_width=src_width, src_height=src_height)

        output = work_dir / "cleaned.mp4"
        cmd = build_clean_command(
            ffmpeg_exe, source=str(source), output=str(output), ops=ops,
            src_width=src_width, src_height=src_height,
        )
        proc = subprocess.run(cmd, capture_output=True, timeout=2400, check=False)
        if proc.returncode != 0 or not output.is_file():
            stderr_text = (proc.stderr or b"").decode("utf-8", errors="replace")
            detail = " | ".join(
                line.strip()
                for line in stderr_text.splitlines()
                if any(key in line for key in ("Error", "Invalid", "No such", "failed"))
            )[:300] or stderr_text[-200:]
            return {"ok": False, "error": f"素材加工失败：{detail}"}

        result: dict[str, Any] = {
            "ok": True,
            "path": str(output),
            "size_bytes": output.stat().st_size,
            "name": name,
            "source_width": src_width,
            "source_height": src_height,
        }

        if bool(clean.get("extract_audio")):
            audio_out = work_dir / "audio.m4a"
            audio_cmd = build_extract_audio_command(
                ffmpeg_exe, source=str(output), output=str(audio_out)
            )
            audio_proc = subprocess.run(audio_cmd, capture_output=True, timeout=1200, check=False)
            if audio_proc.returncode != 0 or not audio_out.is_file():
                # 抽音频失败不否定素材加工本身：返回已完成的视频 + 可读原因
                detail = (audio_proc.stderr or b"").decode("utf-8", errors="replace")[-200:]
                result["audio_error"] = f"抽取音频失败：{detail}"
            else:
                result["audio_path"] = str(audio_out)
                result["audio_size_bytes"] = audio_out.stat().st_size
                result["audio_name"] = f"{name}-音频"
    except Exception as exc:  # noqa: BLE001 - worker 边界必须转成 JSON 错误
        logger.warning("本机素材加工失败: %s", exc, exc_info=True)
        _cleanup_dir(str(work_dir))
        return {"ok": False, "error": f"本机素材加工失败：{exc}"}

    # 成功：保留 work_dir；调用方经 /artifact 取回后由 _read_artifact 清理。
    # persist_dir 非空 = 产物要进「本地知识库」：搬到稳定目录（含抽出的音频）再回报。
    persist_dir = str(payload.get("persist_dir") or "").strip()
    if persist_dir:
        try:
            persisted_path, persisted_size = _persist_to_local_dir(
                Path(result["path"]), persist_dir, name
            )
            result["work_path"] = result["path"]
            result["path"] = persisted_path
            result["size_bytes"] = persisted_size
            audio_path = str(result.get("audio_path") or "")
            if audio_path and Path(audio_path).is_file():
                audio_persisted, audio_size = _persist_to_local_dir(
                    Path(audio_path),
                    persist_dir,
                    str(result.get("audio_name") or f"{name}-音频"),
                )
                result["audio_path"] = audio_persisted
                result["audio_size_bytes"] = audio_size
        except Exception as exc:  # noqa: BLE001 - 搬运失败不否定已完成的加工
            logger.warning("加工产物搬运到本地库目录失败: %s", exc, exc_info=True)
            result["persist_error"] = f"搬运到本地库目录失败：{exc}"
    return result


def _subtitle_render_is_visible(
    ffmpeg_exe: str, *, source: str, srt_path: str, work_dir: Path
) -> bool:
    """抽帧比对：烧字幕后的帧必须与源帧**不同**。

    为什么必须验：libass 找不到字体时**不报错退出**，而是静默跳过字幕渲染——
    产物与源帧逐像素相同、退出码仍是 0（仓库内既有实测缺陷）。这种「假成功」比
    失败更危险（用户以为加了字幕，实际没有）。这里用 1 帧比对把它变成可读错误。
    """
    from internal.core.video.ffmpeg_edit import build_subtitle_command

    probe_srt = work_dir / "probe.srt"
    # 用 chr(10) 拼 SRT：避免转义层把换行吃掉（本文件多处同因踩过）
    nl = chr(10)
    probe_srt.write_text(
        nl.join(["1", "00:00:00,000 --> 00:00:09,000", "字幕渲染自检 ABC 123", ""]),
        encoding="utf-8",
    )
    plain = work_dir / "probe-plain.png"
    burned = work_dir / "probe-burned.png"
    try:
        for output, srt in ((plain, None), (burned, str(probe_srt))):
            cmd = [
                ffmpeg_exe, "-y", "-hide_banner", "-loglevel", "error",
                "-ss", "1", "-i", str(source), "-frames:v", "1",
            ]
            if srt:
                cmd += ["-vf", f"subtitles='{srt.replace(chr(92), '/').replace(':', chr(92) + ':')}'"]
            cmd += ["-update", "1", str(output)]
            proc = subprocess.run(cmd, capture_output=True, timeout=300, check=False)
            if proc.returncode != 0 or not output.is_file():
                return True  # 探测本身失败时按「无法判定」处理，不阻断出片
        return plain.read_bytes() != burned.read_bytes()
    except Exception:  # noqa: BLE001
        return True
    finally:
        for f in (probe_srt, plain, burned):
            try:
                f.unlink()
            except OSError:
                pass


def _run_subtitle(payload: dict[str, Any]) -> dict[str, Any]:
    """字幕烧录作业（**本机执行**）：烧录必须重编码整条视频，属重任务。

    服务端只做「引用解析 + 时间轴解析（含 ASR 复用）+ SRT 渲染」，本机负责烧录与
    字体可用性自检（设备自带中文字体，服务端不再依赖镜像里的 fonts-noto-cjk）。

    负载形状::

        {"job": "subtitle",
         "subtitle": {"source": <素材直链>, "srt": <SRT 文本>, "name": <成品名>}}
    """
    from internal.core.video.ffmpeg_edit import build_subtitle_command

    subtitle = payload.get("subtitle")
    if not isinstance(subtitle, dict):
        return {"ok": False, "error": "subtitle 必须是对象"}
    source_url = str(subtitle.get("source") or "").strip()
    srt_text = str(subtitle.get("srt") or "").strip()
    if not source_url:
        return {"ok": False, "error": "subtitle.source 不能为空"}
    if not srt_text:
        return {"ok": False, "error": "subtitle.srt 不能为空"}

    ffmpeg_exe = _env("HYPERFRAMES_FFMPEG_PATH")
    if not ffmpeg_exe:
        return {
            "ok": False,
            "error": "本机缺少 ffmpeg（HYPERFRAMES_FFMPEG_PATH 未配置）",
        }

    name = str(payload.get("name") or subtitle.get("name") or "字幕视频").strip() or "字幕视频"
    work_dir = Path(tempfile.mkdtemp(prefix=_SUBTITLE_WORK_PREFIX))
    try:
        source = work_dir / "source"
        _download_asset(source_url, source)
        srt_path = work_dir / "subtitle.srt"
        srt_path.write_text(srt_text, encoding="utf-8")

        output = work_dir / "subtitled.mp4"
        cmd = build_subtitle_command(
            ffmpeg_exe, source=str(source), output=str(output), srt_path=str(srt_path)
        )
        proc = subprocess.run(cmd, capture_output=True, timeout=2400, check=False)
        if proc.returncode != 0 or not output.is_file():
            stderr_text = (proc.stderr or b"").decode("utf-8", errors="replace")
            detail = " | ".join(
                line.strip()
                for line in stderr_text.splitlines()
                if any(key in line for key in ("Error", "Invalid", "No such", "failed"))
            )[:300] or stderr_text[-200:]
            return {"ok": False, "error": f"字幕烧录失败：{detail}"}

        if not _subtitle_render_is_visible(
            ffmpeg_exe, source=str(source), srt_path=str(srt_path), work_dir=work_dir
        ):
            return {
                "ok": False,
                "error": (
                    "字幕没有渲染进画面：本机 libass 找不到可用字体（含中文字体）。"
                    "请安装中文字体后重试（Windows 一般自带微软雅黑）。"
                ),
            }
    except Exception as exc:  # noqa: BLE001
        logger.warning("本机字幕烧录失败: %s", exc, exc_info=True)
        _cleanup_dir(str(work_dir))
        return {"ok": False, "error": f"本机字幕烧录失败：{exc}"}

    return {
        "ok": True,
        "path": str(output),
        "size_bytes": output.stat().st_size,
        "name": name,
    }


def _run_style_probe(payload: dict[str, Any]) -> dict[str, Any]:
    """风格探测作业（**本机执行**）：切点节奏 + 画幅/帧率/时长/响度 + 抽帧。

    为什么在本机：切点检测要**完整解码**整条参考视频（与成片精修同级 CPU 开销），
    按既定架构一律外部化到用户设备。产物是**指标 + 少量抽帧图**（base64，几百 KB），
    不走 `/artifact`（没有大文件回传需求）。

    负载形状::

        {"job": "style_probe",
         "style": {"source": <参考视频直链>, "scene_threshold": 0.25, "frames": 3}}

    返回 ``{ok, metrics: {...}, frames: [{time, mime, content_base64}]}``。
    """
    from internal.core.video.ffmpeg_finish import (
        build_loudness_analysis_command,
        parse_loudness_json,
    )
    from internal.core.video.ffmpeg_style import (
        build_frame_extract_command,
        build_scene_probe_command,
        parse_scene_times,
        summarize_rhythm,
    )

    style = payload.get("style")
    if not isinstance(style, dict):
        return {"ok": False, "error": "style 必须是对象"}
    source_url = str(style.get("source") or "").strip()
    if not source_url:
        return {"ok": False, "error": "style.source 不能为空"}

    ffmpeg_exe = _env("HYPERFRAMES_FFMPEG_PATH")
    ffprobe_exe = _env("HYPERFRAMES_FFPROBE_PATH")
    if not ffmpeg_exe or not ffprobe_exe:
        return {
            "ok": False,
            "error": "本机缺少 ffmpeg/ffprobe（HYPERFRAMES_FFMPEG_PATH / "
            "HYPERFRAMES_FFPROBE_PATH 未配置）",
        }

    frame_count = max(1, min(6, int(style.get("frames") or 3)))
    threshold = float(style.get("scene_threshold") or 0.25)
    work_dir = Path(tempfile.mkdtemp(prefix=_STYLE_WORK_PREFIX))
    try:
        source = work_dir / "source"
        _download_asset(source_url, source)

        duration = _probe_seconds(ffprobe_exe, str(source))
        width, height = _probe_dimensions(ffprobe_exe, str(source))
        if not width or not height:
            return {"ok": False, "error": "无法读取参考视频画面尺寸（文件损坏或不是视频）"}
        fps = _probe_fps(ffprobe_exe, str(source))

        scene_proc = subprocess.run(
            build_scene_probe_command(ffmpeg_exe, source=str(source), threshold=threshold),
            capture_output=True, timeout=1800, check=False,
        )
        cut_times = parse_scene_times(
            (scene_proc.stderr or b"").decode("utf-8", errors="replace")
        )
        rhythm = summarize_rhythm(cut_times, duration)

        loudness_proc = subprocess.run(
            build_loudness_analysis_command(ffmpeg_exe, source=str(source)),
            capture_output=True, timeout=600, check=False,
        )
        loudness = parse_loudness_json(
            (loudness_proc.stderr or b"").decode("utf-8", errors="replace")
        )

        frames: list[dict[str, Any]] = []
        if duration > 0:
            for index in range(frame_count):
                # 均匀取样，避开首尾各 5%（片头片尾常是黑场/logo）
                ratio = 0.05 + (0.9 * (index + 0.5) / frame_count)
                at = max(0.0, duration * ratio)
                frame_file = work_dir / f"frame-{index}.png"
                proc = subprocess.run(
                    build_frame_extract_command(
                        ffmpeg_exe, source=str(source), time_sec=at, output=str(frame_file)
                    ),
                    capture_output=True, timeout=120, check=False,
                )
                if proc.returncode == 0 and frame_file.is_file():
                    frames.append(
                        {
                            "time": round(at, 2),
                            "mime": "image/png",
                            "content_base64": base64.b64encode(
                                frame_file.read_bytes()
                            ).decode("ascii"),
                        }
                    )

        return {
            "ok": True,
            "metrics": {
                "duration": round(float(duration or 0), 2),
                "width": width,
                "height": height,
                "fps": fps,
                "loudness_lufs": loudness,
                **rhythm,
            },
            "frames": frames,
        }
    except Exception as exc:  # noqa: BLE001 - worker 边界必须转成 JSON 错误
        logger.warning("本机风格探测失败: %s", exc, exc_info=True)
        return {"ok": False, "error": f"本机风格探测失败：{exc}"}
    finally:
        # 风格探测不留待取回产物：抽帧已随响应回传，工作目录可直接清理
        _cleanup_dir(str(work_dir))


def _read_artifact(payload: dict[str, Any]) -> dict[str, Any]:
    """读取本机作业产物（仅限本 worker 的临时工作目录，防止任意路径读取）。

    安全边界：产物路径必须位于系统临时目录下，且其所在目录名以
    `_WORK_DIR_PREFIXES` 之一开头（渲染 / 成片精修 / 素材加工），否则拒绝——避免该端点
    被用作任意文件读取。

    清理语义：默认取走即清理工作目录；**多产物作业**（素材加工同时产出视频与音频）
    由调用方在前几个产物上传 `cleanup: false`，最后一个再清理（2026-10-13 实测：
    取走视频即清目录，音频随之被删 → 「产物不存在或已被清理」）。
    """
    raw_path = str(payload.get("path") or "").strip()
    if not raw_path:
        return {"ok": False, "error": "path 不能为空"}
    artifact = Path(raw_path).resolve()
    tmp_root = Path(tempfile.gettempdir()).resolve()
    if not str(artifact).startswith(str(tmp_root)) or not artifact.parent.name.startswith(
        _WORK_DIR_PREFIXES
    ):
        return {"ok": False, "error": "产物路径不在允许范围内"}
    if not artifact.is_file():
        return {"ok": False, "error": "产物不存在或已被清理"}
    safe_name = _SAFE_NAME_RE.sub("_", artifact.name) or "render-output.mp4"
    with open(artifact, "rb") as fh:
        content = fh.read()
    # 产物已取走：默认清理工作目录，避免用户设备上残留；多产物作业由调用方
    # 通过 cleanup=false 延后清理（否则先取的产物会把同目录的其它产物一起删掉）
    if bool(payload.get("cleanup", True)):
        _cleanup_dir(str(artifact.parent))
    return {
        "ok": True,
        "name": safe_name,
        "size_bytes": len(content),
        "content_base64": base64.b64encode(content).decode("ascii"),
    }


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        logger.info("%s - %s", self.address_string(), fmt % args)

    def do_POST(self):  # noqa: N802
        route = self.path.rstrip("/")
        if route not in {"/render", "/artifact"}:
            self._json_response({"ok": False, "error": "not found"}, status=404)
            return
        if not _authorized(self.headers.get("Authorization", "")):
            self._json_response({"ok": False, "error": "unauthorized"}, status=401)
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
            payload = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
        except Exception:
            self._json_response({"ok": False, "error": "invalid json"}, status=400)
            return

        if route == "/artifact":
            self._json_response(_read_artifact(payload))
            return
        # 作业分流：composition=HyperFrames 渲染；finish=成片精修；clean=素材加工
        # （同通道、同鉴权；作业类型是**唯一分流依据**）
        job = str(payload.get("job") or "").strip()
        if job == "finish":
            self._json_response(_run_finish(payload))
            return
        if job == "clean":
            self._json_response(_run_clean(payload))
            return
        if job == "style_probe":
            self._json_response(_run_style_probe(payload))
            return
        if job == "subtitle":
            self._json_response(_run_subtitle(payload))
            return
        self._json_response(_run_render(payload))

    def _json_response(self, data: dict, status: int = 200):
        body = json.dumps(data, ensure_ascii=False, default=str).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def main() -> None:
    parser = argparse.ArgumentParser(description="Local render worker")
    parser.add_argument("--host", default=_env("RENDER_WORKER_HOST", DEFAULT_HOST))
    parser.add_argument(
        "--port", type=int, default=int(_env("RENDER_WORKER_PORT", str(DEFAULT_PORT)))
    )
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO)
    if not _env("RENDER_WORKER_TOKEN"):
        logger.error("RENDER_WORKER_TOKEN 未配置，拒绝启动")
        raise SystemExit(1)

    # 启动时清扫超龄残留：成功渲染的目录刻意保留待 /artifact 取回，
    # 但取回可能失败/根本没取，长期会堆积（见 sweep_stale_work_dirs 说明）。
    try:
        swept = sweep_stale_work_dirs()
        if swept:
            logger.info("启动清扫：已清理 %d 个超龄渲染残留目录", len(swept))
    except Exception:  # noqa: BLE001 - 清扫失败不应阻断 worker 启动
        logger.warning("启动清扫渲染残留目录失败（忽略，不影响渲染）", exc_info=True)

    server = ThreadingHTTPServer((args.host, args.port), _Handler)
    logger.info("Local render worker listening on %s:%s", args.host, args.port)
    server.serve_forever()


if __name__ == "__main__":
    main()
