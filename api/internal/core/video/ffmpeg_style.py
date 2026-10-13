"""风格学习的 ffmpeg 命令与画像组装（纯函数，便于单测）。

职责边界同其它视频模块：**只构造命令与文本，不碰 subprocess / 文件系统**。
执行侧在用户设备（``scripts/render_worker._run_style_probe``）。

需求（用户原话）：「用户给出分享链接，小钰可以自己去学习目标账号的剪辑风格和
内容风格，然后根据用户提供的主题主动完成内容的创作」。

拆成两层：
1. **可测量的部分（本模块）**：节奏（切点密度/平均镜头长度）、画幅/帧率、响度、
   时长——这些是确定性信号，机器测得准，也最影响「像不像那个账号」；
2. **需理解的部分（交模型）**：文案风格、结构（钩子/价值点/CTA）、字幕视觉样式——
   参考视频入库后会走 L2 解析（ASR 转写 + 视觉时间线），由小钰读取后归纳。

画像 schema（`build_style_profile` 的产物，单一权威）：
``{"source", "samples": [{...}], "rhythm", "format", "audio", "reference_documents"}``
"""

from __future__ import annotations

import re
from typing import Any

__all__ = [
    "build_frame_extract_command",
    "build_scene_probe_command",
    "build_style_profile",
    "classify_cut_density",
    "parse_scene_times",
    "render_style_profile_markdown",
    "summarize_rhythm",
]

# 切点判定阈值：硬切接近 1.0，淡入淡出类软转场在 0.2~0.35（2026-10-13 实测：
# 5 段 xfade 成片在 0.2 阈值下命中 10 处、0.3 阈值下命中 2 处）。0.25 兼顾两者。
_DEFAULT_SCENE_THRESHOLD = 0.25

_SCENE_TIME_RE = re.compile(r"pts_time:([0-9.]+)")


def build_scene_probe_command(
    ffmpeg_exe: str, *, source: str, threshold: float = _DEFAULT_SCENE_THRESHOLD
) -> list[str]:
    """切点探测：`select` 挑出场景分数超过阈值的帧，`metadata=print` 打印时间点。

    `-an` 跳过音频解码（只看画面）；`-f null -` 不写任何输出。
    """
    return [
        ffmpeg_exe, "-hide_banner", "-nostats", "-i", str(source),
        "-vf", f"select='gt(scene,{float(threshold):.3f})',metadata=print",
        "-an", "-f", "null", "-",
    ]


def parse_scene_times(stderr_text: str) -> list[float]:
    """从 `metadata=print` 的 stderr 里取切点时间（秒，升序去重）。"""
    times: list[float] = []
    for match in _SCENE_TIME_RE.finditer(stderr_text or ""):
        try:
            value = float(match.group(1))
        except (TypeError, ValueError):
            continue
        if value <= 0:
            continue
        if not times or value - times[-1] > 0.05:
            times.append(value)
    return times


def classify_cut_density(avg_shot_sec: float) -> str:
    """平均镜头长度 → 节奏档（短视频经验值）。"""
    if avg_shot_sec <= 0:
        return "未知"
    if avg_shot_sec < 1.5:
        return "极快"
    if avg_shot_sec < 3.0:
        return "快"
    if avg_shot_sec < 6.0:
        return "中"
    return "慢"


def summarize_rhythm(cut_times: list[float], duration: float) -> dict[str, Any]:
    """切点列表 → 节奏指标（镜头数/平均镜头长度/节奏档/首镜长度）。

    `duration<=0`（探测失败）时按「单镜头」处理，避免除零。
    """
    total = float(duration or 0.0)
    cuts = sorted(float(t) for t in (cut_times or []) if 0 < float(t) < total)
    shot_count = len(cuts) + 1
    avg_shot = (total / shot_count) if (total > 0 and shot_count > 0) else 0.0
    return {
        "shot_count": shot_count,
        "cut_count": len(cuts),
        "avg_shot_sec": round(avg_shot, 2),
        "first_shot_sec": round(cuts[0], 2) if cuts else round(total, 2),
        "cut_density": classify_cut_density(avg_shot),
    }


def build_frame_extract_command(
    ffmpeg_exe: str, *, source: str, time_sec: float, output: str, width: int = 360
) -> list[str]:
    """抽单帧（缩到 `width` 宽，控制回传体积；供视觉模型看字幕样式/色调）。"""
    return [
        ffmpeg_exe, "-y", "-hide_banner", "-loglevel", "error",
        "-ss", f"{max(0.0, float(time_sec)):.3f}", "-i", str(source),
        "-frames:v", "1",
        "-vf", f"scale={int(width)}:-2",
        "-update", "1",
        str(output),
    ]


def _median(values: list[float]) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    mid = len(ordered) // 2
    if len(ordered) % 2:
        return float(ordered[mid])
    return (float(ordered[mid - 1]) + float(ordered[mid])) / 2.0


def build_style_profile(
    *,
    source_link: str,
    samples: list[dict[str, Any]],
    reference_documents: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """把各参考视频的测量结果**归纳**成风格画像（确定性聚合，可单测）。

    `samples` 每项：``{document_id?, name, duration, width, height, fps,
    loudness_lufs, shot_count, cut_count, avg_shot_sec, cut_density}``。

    聚合口径：节奏取**中位数**（避免一条异常样本带偏），画幅取众数，响度取中位数。
    """
    clean = [s for s in (samples or []) if isinstance(s, dict)]
    durations = [float(s.get("duration") or 0) for s in clean]
    avg_shots = [float(s.get("avg_shot_sec") or 0) for s in clean if float(s.get("avg_shot_sec") or 0) > 0]
    loudness = [float(s.get("loudness_lufs")) for s in clean if s.get("loudness_lufs") is not None]

    aspects: dict[str, int] = {}
    for sample in clean:
        width = int(sample.get("width") or 0)
        height = int(sample.get("height") or 0)
        if width > 0 and height > 0:
            ratio = width / height
            key = "9:16" if ratio < 0.75 else ("1:1" if ratio < 1.2 else "16:9")
            aspects[key] = aspects.get(key, 0) + 1

    median_shot = _median(avg_shots)
    return {
        "source": str(source_link or ""),
        "sample_count": len(clean),
        "rhythm": {
            "avg_shot_sec": round(median_shot, 2),
            "cut_density": classify_cut_density(median_shot),
            "shot_count_range": [
                min((int(s.get("shot_count") or 0) for s in clean), default=0),
                max((int(s.get("shot_count") or 0) for s in clean), default=0),
            ],
            "avg_video_sec": round(sum(durations) / len(durations), 2) if durations else 0.0,
        },
        "format": {
            "aspect": max(aspects, key=lambda k: aspects[k]) if aspects else "",
            "fps": max((int(s.get("fps") or 0) for s in clean), default=0),
        },
        "audio": {
            "loudness_lufs": round(_median(loudness), 1) if loudness else None,
        },
        "samples": [
            {
                "document_id": s.get("document_id") or "",
                "name": s.get("name") or "",
                "duration": round(float(s.get("duration") or 0), 2),
                "width": int(s.get("width") or 0),
                "height": int(s.get("height") or 0),
                "fps": int(s.get("fps") or 0),
                "avg_shot_sec": float(s.get("avg_shot_sec") or 0),
                "cut_density": s.get("cut_density") or "",
                "loudness_lufs": s.get("loudness_lufs"),
            }
            for s in clean
        ],
        "reference_documents": list(reference_documents or []),
        "notes": (
            "节奏/画幅/响度为**实测**；文案风格与结构请读取参考素材的转写与视觉时间线"
            "（reference_documents 里的 document_id），字幕视觉样式可对参考素材抽帧后"
            "用 vision_analyze 观察。"
        ),
    }


def render_style_profile_markdown(profile: dict[str, Any]) -> str:
    """画像 → Markdown 文档（存知识库，人可读、模型可检索）。

    同时保留 JSON 代码块：程序化复用（小钰写 video_finish 计划时按画像设参数）可直接解析。
    """
    import json

    rhythm = profile.get("rhythm") or {}
    fmt = profile.get("format") or {}
    audio = profile.get("audio") or {}
    lines = [
        f"# 剪辑风格画像：{profile.get('source') or '未命名'}",
        "",
        f"- 样本数：{profile.get('sample_count') or 0}",
        f"- 节奏：平均镜头 {rhythm.get('avg_shot_sec') or 0}s（{rhythm.get('cut_density') or '未知'}），"
        f"样本镜头数 {rhythm.get('shot_count_range') or [0, 0]}，平均时长 {rhythm.get('avg_video_sec') or 0}s",
        f"- 画幅：{fmt.get('aspect') or '未知'} @ {fmt.get('fps') or 0}fps",
        f"- 响度：{audio.get('loudness_lufs') if audio.get('loudness_lufs') is not None else '未测得'} LUFS",
        "",
        "## 参考素材",
        "",
    ]
    for sample in profile.get("samples") or []:
        lines.append(
            f"- {sample.get('name')}：{sample.get('duration')}s / "
            f"{sample.get('width')}x{sample.get('height')} @ {sample.get('fps')}fps / "
            f"平均镜头 {sample.get('avg_shot_sec')}s（{sample.get('cut_density')}）"
            + (f" / document_id={sample.get('document_id')}" if sample.get("document_id") else "")
        )
    lines += [
        "",
        "## 用法",
        "",
        profile.get("notes") or "",
        "",
        "```json",
        json.dumps(profile, ensure_ascii=False, indent=2),
        "```",
        "",
    ]
    return "\n".join(lines)
