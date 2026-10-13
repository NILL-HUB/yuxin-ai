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
_WORK_DIR_PREFIXES: tuple[str, ...] = (_RENDER_WORK_PREFIX, _FINISH_WORK_PREFIX)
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

        ass_path: Path | None = None
        if str(finish.get("ass") or "").strip():
            ass_path = work_dir / "subtitle.ass"
            ass_path.write_text(str(finish["ass"]), encoding="utf-8")

        target_loudness = normalized["audio"]["loudness_lufs"]
        clip_paths: list[str] = []
        durations: list[float] = []
        for index, clip in enumerate(normalized["clips"]):
            source = sources[index]
            gain = gain_for_loudness(_measure_loudness(ffmpeg_exe, str(source)), target_loudness)
            normalized["clips"][index]["gain_db"] = gain
            transform_file: str | None = None
            if clip["stabilize"]:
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
            normalize_cmd = build_clip_normalize_command(
                ffmpeg_exe,
                source=str(source),
                output=str(normalized_clip),
                clip=normalized["clips"][index],
                width=normalized["output"]["width"],
                height=normalized["output"]["height"],
                fps=normalized["output"]["fps"],
                transform_file=transform_file,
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

    # 成功：保留 work_dir；调用方经 /artifact 取回后由 _read_artifact 清理
    return {
        "ok": True,
        "path": str(output_path),
        "size_bytes": output_path.stat().st_size,
        "name": name,
    }


def _read_artifact(payload: dict[str, Any]) -> dict[str, Any]:
    """读取本机作业产物（仅限本 worker 的临时工作目录，防止任意路径读取）。

    安全边界：产物路径必须位于系统临时目录下，且其所在目录名以
    `_WORK_DIR_PREFIXES` 之一开头（渲染 / 成片精修），否则拒绝——避免该端点
    被用作任意文件读取。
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
    # 产物已取走，清理渲染临时目录，避免用户设备上残留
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
        # 作业分流：composition=HyperFrames 渲染；finish=成片精修（同通道、同鉴权）
        if str(payload.get("job") or "").strip() == "finish":
            self._json_response(_run_finish(payload))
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
