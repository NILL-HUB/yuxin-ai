"""成片精修的 ffmpeg 命令构造（纯函数，便于单测）。

职责边界与 ``ffmpeg_edit`` 一致：**只构造命令与文本，不碰 subprocess / 文件系统**。
执行侧在**用户设备**（重算力外部化）：``scripts/render_worker._run_finish`` 负责
下载素材、执行这些命令、回传产物路径；服务端只做编排（``VideoEditService.
build_finish_payload``：解析引用 / 签名直链 / 渲染 ASS）与落库
（``VideoEditService.store_local_artifact``）。

一次编码完成（避免多轮重编码累积画质损失）：

1. 每段：trim(in/out) → 变速(setpts) → 统一分辨率/帧率/像素格式 → 调色预设 → 可选防抖（前置两遍预处理）
   **图片素材（静帧）例外**：没有自身时长，按 clip 的 ``out_sec-in_sec`` 用
   ``-loop 1`` + ``-t`` 循环铺满，并补 ``anullsrc`` 静音音轨（否则装配遍的
   ``[i:a]`` 直接失败；历史缺陷：图片被 trim 成单帧 ≈0.04s → 「成片时长过短」）
2. 音频：trim → atempo → 高通 80Hz → afftdn 降噪 → **段间响度对齐**（按分析所得增益）→ 拼接(acrossfade)
3. BGM：按成片长度取片段/循环（`aloop`）→ 增益/淡入淡出 → **侧链压缩**（原声出现时自动压低 BGM）→ amix
4. 整轨：loudnorm(I=-14) 响度归一 + 首尾 afade
5. 视频：xfade 转场 + 首尾 fade
6. 字幕：`subtitles` + **force_style 安全区**（FontSize/MarginL/R/V/WrapStyle 按输出尺寸推导，
   修复 9:16 窄幅下长句溢出画面——2026-10-13 实测缺陷）

实测约束（业务 worker 的静态 ffmpeg 7.0.2-static）：vidstab* / afftdn / loudnorm /
sidechaincompress / acompressor / eq / curves / xfade / setpts / atempo / subtitles /
amix / afade / aloop / highpass / unsharp / delogo 均可用。
"""

from __future__ import annotations

import json
import math
import re
from typing import Any

__all__ = [
    "GRADE_PRESETS",
    "build_speed_curve_setpts",
    "curve_output_time",
    "normalize_speed_curve",
    "build_clip_normalize_command",
    "build_finish_command",
    "build_loudness_analysis_command",
    "build_loudness_normalize_command",
    "build_stabilize_detect_command",
    "compute_subtitle_style",
    "render_ass",
    "normalize_plan",
    "estimate_output_seconds",
    "normalize_cue_role",
    "parse_loudness_json",
    "parse_loudness_report",
    "atempo_chain",
]

# 调色预设别名 → 规范值（**单一权威**：模型常写自然说法，如 "warm"/"暖"）。
# 2026-10-13 实测：小钰写 `grade: "warm"` 被严格校验拒绝，它没有改就重试到迭代超限，
# 整条出片链路因此卡死。风格枚举属「意图明确、写法自由」的一类，宜归一而非硬拒。
GRADE_ALIASES: dict[str, str] = {
    "warm": "warm_soft", "warmsoft": "warm_soft", "暖": "warm_soft", "暖调": "warm_soft",
    "电影": "cinematic", "电影感": "cinematic", "cinematic": "cinematic",
    "黑白": "mono", "mono": "mono", "grayscale": "mono",
    "清新": "fresh", "fresh": "fresh",
    "胶片": "film", "film": "film", "复古": "film",
    "soft": "warm_soft", "温馨": "warm_soft",
    "cool": "clean_cool", "coolclean": "clean_cool", "冷": "clean_cool", "冷调": "clean_cool",
    "clean": "clean_cool", "清爽": "clean_cool",
    "vivid": "vivid", "鲜艳": "vivid", "饱和": "vivid", "高饱和": "vivid",
    "none": "none", "无": "none", "原色": "none", "不调色": "none",
}

# 调色预设：仅用 eq/colorbalance（轻量、可叠加、不引入 LUT 文件依赖）
GRADE_PRESETS: dict[str, str] = {
    "none": "",
    "warm_soft": "eq=brightness=0.02:contrast=1.04:saturation=1.05,colorbalance=rs=0.03:gs=0.01:bs=-0.02",
    "clean_cool": "eq=brightness=0.01:contrast=1.06:saturation=1.02,colorbalance=rs=-0.02:gs=0.0:bs=0.03",
    "vivid": "eq=contrast=1.08:saturation=1.15:brightness=0.01",
    # 2026-10-16 扩展（用户「剪辑效果差点意思」）：电影感 / 黑白 / 清新 / 胶片
    "cinematic": "eq=contrast=1.12:brightness=-0.01:saturation=0.92,colorbalance=rs=0.02:gs=0.0:bs=0.05",
    "mono": "hue=s=0,eq=contrast=1.08",
    "fresh": "eq=brightness=0.03:contrast=1.03:saturation=1.08,colorbalance=rs=-0.01:gs=0.01:bs=0.02",
    "film": "eq=contrast=1.10:saturation=0.85:brightness=0.01,colorbalance=rs=0.04:gs=0.02:bs=-0.03",
}

_VIDEO_ENCODER = "libx264"
_AUDIO_ENCODER = "aac"
_ENCODE_PRESET = "medium"
_ENCODE_CRF = "20"
# 逐段归一：更快预设 + 更高质量，避免二次编码累积损失
_NORMALIZE_PRESET = "veryfast"
_NORMALIZE_CRF = "17"
_AUDIO_BITRATE = "192k"
_SAMPLE_RATE = 48000
# 近静音判定（LUFS）：loudnorm 对纯静音输出 -inf/极小值，任何增益都只会放大底噪
_SILENCE_LUFS = -70.0

# 短视频平台安全区经验值（视频号/小红书底部 UI 会遮挡约 12% 高度）
_SUBTITLE_FONT_RATIO = 0.032  # FontSize ≈ 输出高度 × 3.2%
# 开场标题（hook 大字）比例：约 7% 高度、顶部居中、半透明底框（短视频开场 3 秒的常规做法）
_TITLE_FONT_RATIO = 0.07
_TITLE_MARGIN_V_RATIO = 0.10
_TITLE_MAX_CHARS = 8
# 贴纸/画中画：数量与最小宽度（防越界与滥用）
_MAX_OVERLAYS = 6
_OVERLAY_MIN_WIDTH = 60
_SUBTITLE_MARGIN_V_RATIO = 0.12
_SUBTITLE_MARGIN_H_RATIO = 0.06

_SPEED_MIN = 0.25
_SPEED_MAX = 4.0
# 变速曲线点位上限（超过则拆分过碎、收益递减）
_SPEED_CURVE_MAX_POINTS = 8
# 补帧模式（none / optical_flow 光流插帧）
_INTERPOLATE_MODES = ("none", "optical_flow")
_INTERPOLATE_ALIASES = {
    "none": "none", "": "none", "无": "none", "off": "none",
    "optical_flow": "optical_flow", "opticalflow": "optical_flow",
    "flow": "optical_flow", "光流": "optical_flow", "补帧": "optical_flow",
    "interpolate": "optical_flow",
}
# 素材类型（随 clip 传递，服务端按 knowledge_document.media_type 覆盖写入）：
# image = 静帧（无自身时长，按计划窗口循环铺满），video = 有自身时长的视频。
_SOURCE_KINDS = ("image", "video")
# 转场枚举（xfade 支持的常用集；别名归一否则严格拒绝）
_TRANSITION_TYPES = (
    "none", "fade", "dissolve", "fadeblack", "fadewhite",
    "slideleft", "slideright", "slideup", "slidedown",
    "circleopen", "circleclose", "radial",
    "smoothleft", "smoothright", "pixelize", "wipeleft", "wiperight",
)
_TRANSITION_ALIASES = {
    "": "fade", "淡入淡出": "fade", "叠化": "dissolve", "dissolve": "dissolve",
    "黑场": "fadeblack", "fadeblack": "fadeblack",
    "白场": "fadewhite", "fadewhite": "fadewhite",
    "左滑": "slideleft", "slidleft": "slideleft", "slideleft": "slideleft",
    "右滑": "slideright", "slideright": "slideright",
    "上滑": "slideup", "slideup": "slideup",
    "下滑": "slidedown", "slidedown": "slidedown",
    "圆形打开": "circleopen", "circleopen": "circleopen",
    "圆形关闭": "circleclose", "circleclose": "circleclose",
    "径向": "radial", "radial": "radial",
    "平滑左": "smoothleft", "smoothleft": "smoothleft",
    "平滑右": "smoothright", "smoothright": "smoothright",
    "像素化": "pixelize", "pixelize": "pixelize",
    "擦除左": "wipeleft", "wipeleft": "wipeleft",
    "擦除右": "wiperight", "wiperight": "wiperight",
    "无": "none", "none": "none",
}


def normalize_speed_curve(curve_raw: Any) -> list[dict[str, float]] | None:
    """校验并归一变速曲线（点位式）：[{pos: 0~1, speed: 0.25~4}]。

    归一化动作：按 pos 排序、首尾补端点（缺 pos=0/1 时用最近点速度补齐）。
    语义：**分段线性速度**——pos 之间的速度线性过渡（渲染端 setpts 分段积分
    表达式实现；音频按同一边界分段 atempo，段边界精确对齐）。
    """
    if curve_raw is None:
        return None
    if not isinstance(curve_raw, list) or len(curve_raw) < 2:
        raise ValueError("speed_curve 至少需要 2 个点位（[{pos, speed}, ...]）")
    if len(curve_raw) > _SPEED_CURVE_MAX_POINTS:
        raise ValueError(f"speed_curve 最多 {_SPEED_CURVE_MAX_POINTS} 个点位")
    points: list[dict[str, float]] = []
    for idx, item in enumerate(curve_raw):
        if not isinstance(item, dict):
            raise ValueError(f"speed_curve[{idx}] 必须是对象")
        try:
            pos = float(item.get("pos"))
            speed = float(item.get("speed"))
        except (TypeError, ValueError):
            raise ValueError(f"speed_curve[{idx}] 的 pos/speed 必须是数字") from None
        if not (0.0 <= pos <= 1.0):
            raise ValueError(f"speed_curve[{idx}].pos 需在 0–1 之间")
        if not (_SPEED_MIN <= speed <= _SPEED_MAX):
            raise ValueError(
                f"speed_curve[{idx}].speed 需在 {_SPEED_MIN}–{_SPEED_MAX} 之间"
            )
        points.append({"pos": pos, "speed": speed})
    points.sort(key=lambda point: point["pos"])
    for prev, cur in zip(points, points[1:]):
        if cur["pos"] - prev["pos"] < 1e-6:
            raise ValueError("speed_curve 的 pos 必须严格递增（无重复点）")
    if points[0]["pos"] > 1e-6:
        points.insert(0, {"pos": 0.0, "speed": points[0]["speed"]})
    if points[-1]["pos"] < 1.0 - 1e-6:
        points.append({"pos": 1.0, "speed": points[-1]["speed"]})
    return points


def _curve_segment_integral(
    points: list[dict[str, float]], idx: int, duration: float, local_sec: float | None = None
) -> float:
    """段 idx 从段起点积分到 local_sec 的输出时长（None=到段终点）。

    **单一数学**：F(t)=∫du/s(u)，段内线性速度 s(u)=s_i+k·u →
    k≈0 时 u/s_i，否则 ln((s_i+k·u)/s_i)/k。表达式生成（_expr_for_segment）、
    音频分段时长（curve_output_time）、段平均速度推导共用本函数——防"表达式
    与音频时长各算一套"的漂移（一致性由单测锁死）。
    """
    import math

    seg_start = points[idx]["pos"] * duration
    seg_end = points[idx + 1]["pos"] * duration
    span = max(0.0, seg_end - seg_start)
    local = span if local_sec is None else max(0.0, min(local_sec, span))
    s0 = points[idx]["speed"]
    s1 = points[idx + 1]["speed"]
    k = (s1 - s0) / max(1e-9, span)
    if abs(k) < 1e-9:
        return local / s0
    return math.log((s0 + k * local) / s0) / k


def curve_output_time(points: list[dict[str, float]], duration: float, at_sec: float) -> float:
    """分段线性速度曲线的**输出时间**（秒）：F(t) = ∫0^t du / s(u)。

    供音频分段时长/段平均速度推导；与 setpts 表达式同一数学（见
    `_curve_segment_integral`）。
    """
    if duration <= 0:
        return at_sec
    t = max(0.0, min(at_sec, duration))
    acc = 0.0
    for idx in range(len(points) - 1):
        seg_start = points[idx]["pos"] * duration
        if t <= seg_start:
            break
        acc += _curve_segment_integral(points, idx, duration, local_sec=t - seg_start)
        if t <= points[idx + 1]["pos"] * duration:
            break
    return acc


def build_speed_curve_setpts(points: list[dict[str, float]], duration: float) -> str:
    """分段线性速度曲线 → setpts **表达式**（返回秒；调用方接 ``/TB``）。

    段内速度 s(u)=s_i+k(u-t_i)：F(t) = C_i + ln(s(t)/s_i)/k（k≠0）或
    C_i + (t-t_i)/s_i；嵌套 if 按段链式拼接，端点外按末段外推。
    """
    exprs: list[str] = []
    constants: list[float] = [0.0]
    for idx in range(len(points) - 1):
        seg_start = points[idx]["pos"] * duration
        seg_end = points[idx + 1]["pos"] * duration
        s0 = points[idx]["speed"]
        s1 = points[idx + 1]["speed"]
        k = (s1 - s0) / max(1e-9, seg_end - seg_start)
        const = constants[idx]
        if abs(k) < 1e-9:
            expr = f"{const:.6f}+(T-{seg_start:.6f})/{s0:.6f}"
        else:
            expr = (
                f"{const:.6f}+log(({s0:.6f}+{k:.6f}*(T-{seg_start:.6f}))/{s0:.6f})/{k:.6f}"
            )
        exprs.append(expr)
        constants.append(
            float(constants[idx] + _curve_segment_integral(points, idx, duration))
        )
    # 链式 if：T < t1 ? e0 : (T < t2 ? e1 : ...)  （末段外推）
    out = exprs[-1]
    for idx in range(len(exprs) - 2, -1, -1):
        seg_end = points[idx + 1]["pos"] * duration
        out = f"if(lt(T,{seg_end:.6f}),{exprs[idx]},{out})"
    # filtergraph 里逗号是**滤镜分隔符**：表达式内逗号必须转义（\,），否则
    # ffmpeg 把 `lt(T,0.8)` 拆成两个滤镜并报 "No such filter"（实测 2026-10-16）
    return out.replace(",", "\\,")


_DEFAULT_TRANSITION_SEC = 0.35
_DEFAULT_LOUDNESS = -14.0
_HEAD_FADE_SEC = 0.6
_TAIL_FADE_SEC = 0.8


def atempo_chain(speed: float) -> str:
    """把任意倍率拆成 atempo 链（单级仅支持 0.5–2.0，且保持音高）。"""
    value = float(speed)
    if abs(value - 1.0) < 1e-6:
        return "anull"
    parts: list[str] = []
    while value > 2.0:
        parts.append("atempo=2.0")
        value /= 2.0
    while value < 0.5:
        parts.append("atempo=0.5")
        value /= 0.5
    parts.append(f"atempo={value:.4f}")
    return ",".join(parts)


#: 脚本（分镜表）里每一镜的素材状态枚举。
#: - ready         已有可用素材（material.document_id 必填）
#: - needs_edit    有素材但要先加工（去水印/裁剪/变速）
#: - needs_generate 确实缺，需要生成（material.generate_prompt 建议填写）
#: - missing       缺口未定（既没素材也没生成描述）
SCRIPT_MATERIAL_STATUSES: tuple[str, ...] = (
    "ready",
    "needs_edit",
    "needs_generate",
    "missing",
)


def normalize_script(script: Any) -> dict[str, Any]:
    """校验并归一「分镜脚本」（plan.script）；非法抛 ``ValueError``。

    ## 为什么引入 script 字段（2026-12-09 用户要求）

    用户明确指出视频创作应「先根据主题做好脚本，再按脚本选素材，最后缺的才生成」。
    但草稿 plan 只有 clips（必须带 document_id 的真实素材），没有承载「计划要什么画面」
    的位置——用户只给主题时，模型只能先生成素材凑 clips（实测 250s 烧 4 次视频生成）。

    script 是**规划层**：它描述「每一镜要什么」，material.status 标明该镜素材从哪来。
    脚本态草稿（``script.only=true``）允许 clips 为空；渲染前必须由调用方把 script
    落成 clips（单一方向：script → clips，不反向推导）。
    """
    if not isinstance(script, dict):
        raise ValueError("script 必须是对象")
    shots_in = script.get("shots")
    if not isinstance(shots_in, list) or not shots_in:
        raise ValueError("script.shots 至少需要一镜")
    shots: list[dict[str, Any]] = []
    total_sec = 0.0
    for index, raw in enumerate(shots_in):
        if not isinstance(raw, dict):
            raise ValueError(f"script.shots[{index}] 必须是对象")
        try:
            duration = float(raw.get("duration_sec") or 0)
        except (TypeError, ValueError):
            raise ValueError(f"script.shots[{index}].duration_sec 必须是数字")
        if duration <= 0:
            raise ValueError(f"script.shots[{index}].duration_sec 必须大于 0")
        visual = str(raw.get("visual") or "").strip()
        if not visual:
            raise ValueError(f"script.shots[{index}].visual 不能为空（写清这一镜要什么画面）")
        material_in = raw.get("material") if isinstance(raw.get("material"), dict) else {}
        status = str(material_in.get("status") or "").strip().lower()
        if status and status not in SCRIPT_MATERIAL_STATUSES:
            raise ValueError(
                f"script.shots[{index}].material.status 非法：{status}"
                f"（可选 {'/'.join(SCRIPT_MATERIAL_STATUSES)}）"
            )
        if not status:
            # 未标注时按「有 document_id 就是 ready，否则 missing」推断，
            # 避免模型漏填导致后续无法判断缺口
            status = "ready" if str(material_in.get("document_id") or "").strip() else "missing"
        if status in {"ready", "needs_edit"} and not str(
            material_in.get("document_id") or ""
        ).strip():
            raise ValueError(
                f"script.shots[{index}] 标了 {status} 但没有 material.document_id"
            )
        shots.append(
            {
                "index": int(raw.get("index") or index + 1),
                "duration_sec": round(duration, 2),
                "visual": visual,
                "subtitle": str(raw.get("subtitle") or "").strip(),
                "material": {
                    "status": status,
                    "document_id": str(material_in.get("document_id") or "").strip(),
                    "generate_prompt": str(material_in.get("generate_prompt") or "").strip(),
                    "note": str(material_in.get("note") or "").strip(),
                },
            }
        )
        total_sec += duration
    return {
        "only": bool(script.get("only")),
        "hook": str(script.get("hook") or "").strip(),
        "shots": shots,
        "cta": str(script.get("cta") or "").strip(),
        "planned_duration_sec": round(total_sec, 2),
        "missing_count": sum(
            1 for s in shots if s["material"]["status"] in {"needs_generate", "missing"}
        ),
    }


def normalize_plan(plan: Any, *, allow_script_only: bool = False) -> dict[str, Any]:
    """校验并补全编辑计划；非法输入抛 ``ValueError``（可读中文原因）。

    计划形状见 ``video_finish`` 工具描述；这里只做**确定性归一**，不猜测意图。

    ``allow_script_only``（2026-12-09）：草稿允许「只有脚本、没有 clips」的规划态
    （``plan.script.only=true``）。**出片路径必须保持 False**——渲染没有素材是
    必然失败，提前拒绝比跑一半再报错好。
    """
    if not isinstance(plan, dict):
        raise ValueError("编辑计划必须是对象")
    script_in = plan.get("script")
    script = normalize_script(script_in) if isinstance(script_in, dict) else None
    clips_in = plan.get("clips")
    if not isinstance(clips_in, list) or not clips_in:
        if not (allow_script_only and script and script.get("only")):
            raise ValueError(
                "编辑计划至少需要一段 clips"
                + (
                    ""
                    if not allow_script_only
                    else "（只有脚本时请设 script.only=true）"
                )
            )
        clips_in = []
    # 段数上限（2026-11-21 从「硬顶 12 段」改为按时长推导）：
    #   一条 60 秒成片用 25 个 2.4 秒镜头是正常剪辑节奏，硬顶 12 段会被迫拉长镜头、
    #   锁死表达。真实约束是 ffmpeg filter 链规模（甚至可写 script 文件规避命令行
    #   长度），因此按「总时长 ÷ 单段最短时长」给额度，只留极端兜底。
    #   例：44 秒成片 → 最多 max(12, 44/1.2)=36 段；5 分钟 → 触顶 _MAX_CLIPS_CEILING。
    _MAX_CLIPS_CEILING = 90
    _MIN_CLIP_SECONDS = 1.2
    _estimated_seconds = 0.0
    for _raw in clips_in:
        if not isinstance(_raw, dict):
            continue
        try:
            _start = float(_raw.get("in_sec") or 0.0)
            _end = _raw.get("out_sec")
            if _end is not None:
                _estimated_seconds += max(float(_end) - _start, 0.0)
        except (TypeError, ValueError):
            continue
    _clip_limit = min(
        _MAX_CLIPS_CEILING,
        max(12, int(_estimated_seconds / _MIN_CLIP_SECONDS) + 1),
    )
    if len(clips_in) > _clip_limit:
        raise ValueError(
            f"单条成片最多 {_clip_limit} 段（按总时长 {_estimated_seconds:.1f} 秒推导，"
            "每段至少 1.2 秒）；请合并相邻镜头或拆成多条成片"
        )

    clips: list[dict[str, Any]] = []
    for index, raw in enumerate(clips_in):
        if not isinstance(raw, dict):
            raise ValueError(f"clips[{index}] 必须是对象")
        document_id = str(raw.get("document_id") or "").strip()
        if not document_id:
            raise ValueError(f"clips[{index}].document_id 不能为空")
        start = float(raw.get("in_sec") or 0.0)
        end_raw = raw.get("out_sec")
        end = float(end_raw) if end_raw is not None else None
        if end is not None and end <= start:
            raise ValueError(f"clips[{index}].out_sec 必须大于 in_sec")
        speed = float(raw.get("speed") or 1.0)
        speed_curve = normalize_speed_curve(raw.get("speed_curve"))
        if speed_curve is not None:
            # 曲线优先：允许 out_sec 缺省（跑满整段素材）——但成片时长需可推导，
            # 有曲线时要求 out_sec 明确（trim 区间=L，曲线 pos 才有基于的时长）
            if end is None:
                raise ValueError(
                    f"clips[{index}] 使用 speed_curve 时 out_sec 必填（曲线需要明确素材区间）"
                )
            speed = 1.0  # 曲线与固定 speed 并存时曲线权威（归一为 1.0 消歧义）
        elif not (_SPEED_MIN <= speed <= _SPEED_MAX):
            raise ValueError(
                f"clips[{index}].speed 需在 {_SPEED_MIN}–{_SPEED_MAX} 之间"
            )
        interpolate_raw = str(raw.get("interpolate") or "none").strip().lower()
        interpolate = _INTERPOLATE_ALIASES.get(interpolate_raw)
        if interpolate is None:
            raise ValueError(
                f"clips[{index}].interpolate 非法：{interpolate_raw}（可选 none / optical_flow）"
            )
        grade_raw = str(raw.get("grade") or "none").strip() or "none"
        # 先按别名归一（大小写/下划线不敏感），再做严格校验
        grade = GRADE_ALIASES.get(
            grade_raw.lower().replace("_", "").replace("-", ""), grade_raw
        )
        if grade not in GRADE_PRESETS:
            raise ValueError(
                f"clips[{index}].grade 非法：{grade}（可选 {sorted(GRADE_PRESETS)}）"
            )
        # 素材类型（image/video）由服务端按素材真实归属写入并覆盖；
        # 这里只做白名单归一（未知值丢弃，不猜测），供 worker 判断是否按静帧循环。
        source_kind = str(raw.get("source_kind") or "").strip().lower()
        if source_kind not in _SOURCE_KINDS:
            source_kind = ""
        clip_plan = {
            "document_id": document_id,
            # 允许逐段指定知识库（素材分散在多个库时用；缺省用工具级 knowledge_base_id）
            "knowledge_base_id": str(raw.get("knowledge_base_id") or "").strip(),
            "in_sec": max(0.0, start),
            "out_sec": end,
            "speed": speed,
            "speed_curve": speed_curve,
            "interpolate": interpolate,
            "stabilize": bool(raw.get("stabilize", False)),
            "denoise": bool(raw.get("denoise", True)),
            "grade": grade,
        }
        if source_kind:
            clip_plan["source_kind"] = source_kind
        clips.append(clip_plan)

    transitions = plan.get("transitions") or {}
    transition_type = str(transitions.get("type") or "fade").strip().lower() or "fade"
    transition_type = _TRANSITION_ALIASES.get(transition_type, transition_type)
    if transition_type not in _TRANSITION_TYPES:
        raise ValueError(
            f"transitions.type 非法：{transition_type}（可选 {sorted(_TRANSITION_TYPES)}）"
        )
    duration = float(transitions.get("duration_sec") or _DEFAULT_TRANSITION_SEC)
    duration = max(0.0, min(duration, 1.0))
    if transition_type == "none":
        duration = 0.0

    audio = plan.get("audio") or {}
    loudness = float(audio.get("loudness_lufs") or _DEFAULT_LOUDNESS)
    loudness = max(-24.0, min(loudness, -8.0))
    bgm = audio.get("bgm") or None
    if bgm is not None:
        if not isinstance(bgm, dict):
            raise ValueError("audio.bgm 必须是对象")
        bgm_document = str(bgm.get("document_id") or "").strip()
        if not bgm_document:
            raise ValueError("audio.bgm.document_id 不能为空")
        bgm = {
            "document_id": bgm_document,
            "knowledge_base_id": str(bgm.get("knowledge_base_id") or "").strip(),
            "gain_db": float(bgm.get("gain_db") if bgm.get("gain_db") is not None else -18.0),
            "duck": bool(bgm.get("duck", True)),
            "loop": bool(bgm.get("loop", True)),
            "in_sec": max(0.0, float(bgm.get("in_sec") or 0.0)),
            "fade_out_sec": max(0.0, float(bgm.get("fade_out_sec") or 2.0)),
        }

    subtitles = plan.get("subtitles") or {}
    cues = subtitles.get("cues") or []
    if not isinstance(cues, list):
        raise ValueError("subtitles.cues 必须是数组")
    normalized_cues = []
    for index, cue in enumerate(cues):
        if not isinstance(cue, dict):
            raise ValueError(f"subtitles.cues[{index}] 必须是对象")
        text = str(cue.get("text") or "").strip()
        if not text:
            continue
        start = float(cue.get("start") or 0.0)
        end = float(cue.get("end") or 0.0)
        if end <= start:
            raise ValueError(f"subtitles.cues[{index}] 结束时间必须晚于开始时间")
        # role 必须透传：render_ass 按它分流 Title（开场大字）/ Default 两种样式；
        # 这里丢弃会导致「模型写了 role=title 但成片没有大标题」（丢字段断链）。
        normalized_cues.append(
            {"start": start, "end": end, "text": text, "role": normalize_cue_role(cue.get("role"))}
        )

    # 注意：上面的 clips 循环把 raw 复用成了最后一个 clip，这里必须读函数入参 plan
    overlays_raw = plan.get("overlays") or []
    if isinstance(overlays_raw, dict):
        overlays_raw = [overlays_raw]
    if not isinstance(overlays_raw, list):
        raise ValueError("overlays 必须是数组（每项 {document_id,start,end,width,anchor}）")
    if len(overlays_raw) > _MAX_OVERLAYS:
        raise ValueError(f"贴纸/画中画最多 {_MAX_OVERLAYS} 个（收到 {len(overlays_raw)}）")
    overlays: list[dict[str, Any]] = []
    for index, item in enumerate(overlays_raw):
        if not isinstance(item, dict):
            raise ValueError(f"overlays[{index}] 必须是对象")
        document_id = str(item.get("document_id") or "").strip()
        if not document_id:
            raise ValueError(f"overlays[{index}].document_id 不能为空")
        try:
            start = float(item.get("start") or 0.0)
            end = float(item.get("end") or 0.0)
            overlay_width = int(item.get("width") or 0)
        except (TypeError, ValueError):
            raise ValueError(f"overlays[{index}] 的 start/end/width 必须是数字") from None
        if end <= start:
            raise ValueError(f"overlays[{index}] 的 end 必须晚于 start")
        if overlay_width < _OVERLAY_MIN_WIDTH:
            raise ValueError(
                f"overlays[{index}].width 至少 {_OVERLAY_MIN_WIDTH}px（收到 {overlay_width}）"
            )
        anchor_name = str(item.get("anchor") or "bottom_right").strip().lower()
        if anchor_name not in _OVERLAY_ANCHORS:
            anchor_name = "bottom_right"  # 未知锚点按右下（与 _overlay_position 同口径）
        try:
            opacity = float(item.get("opacity") if item.get("opacity") is not None else 1.0)
        except (TypeError, ValueError):
            opacity = 1.0
        overlays.append({
            "document_id": document_id,
            "start": max(0.0, start),
            "end": end,
            "width": overlay_width,
            "anchor": anchor_name,
            "margin": max(0, int(item.get("margin") or 40)),
            "opacity": max(0.05, min(1.0, opacity)),
            "x": item.get("x"),
            "y": item.get("y"),
        })

    output = plan.get("output") or {}
    width = int(output.get("width") or 1080)
    height = int(output.get("height") or 1920)
    if width < 320 or height < 320 or width > 4096 or height > 4096:
        raise ValueError("output 尺寸需在 320–4096 之间")
    fps = int(output.get("fps") or 30)
    if fps not in {24, 25, 30, 50, 60}:
        raise ValueError("output.fps 仅支持 24/25/30/50/60")

    result: dict[str, Any] = {
        "clips": clips,
        "transitions": {"type": transition_type, "duration_sec": duration},
        "overlays": overlays,
        "audio": {
            "loudness_lufs": loudness,
            "denoise": bool(audio.get("denoise", True)),
            "highpass_hz": int(audio.get("highpass_hz") or 80),
            "bgm": bgm,
        },
        "subtitles": {"cues": normalized_cues, "safe_area": bool(subtitles.get("safe_area", True))},
        "output": {
            "width": width,
            "height": height,
            "fps": fps,
            "name": str(output.get("name") or "").strip(),
        },
    }
    # 脚本（分镜表）随计划一起持久化：它是「这一版要拍什么」的规划层，
    # 工作台据此展示镜头表、渲染前据此校验缺口。**不要**在这里丢掉——
    # 白名单重建是本仓高频丢字段点。
    if script is not None:
        result["script"] = script
    return result


def _filter_path(path: Any) -> str:
    """把文件路径转成 ffmpeg filtergraph 参数里**可解析**的写法（含单引号包裹）。

    filtergraph 里 `:` 是选项分隔符、`\\` 是转义符、`'` 是引号——Windows 绝对路径
    （`C:\\Users\\...`）裸写进去必然解析失败：2026-10-13 实测
    `vidstabdetect=...:result=C:/Users/...` 报 `No option name near '/Users/...'`，
    探测遍整条失败 → **防抖在本机静默失效**（worker 捕获异常后跳过，成片看不出防抖）。
    统一处置（本仓全部滤镜路径参数**只此一处**转义）：
    反斜杠转正斜杠 + 转义 `:` 与 `'` + 单引号包裹。实测 detect/transform/subtitles
    三处均正常。
    """
    raw = str(path).replace("\\", "/").replace(":", "\\:").replace("'", "\\'")
    return f"'{raw}'"


def _ass_timestamp(seconds: float) -> str:
    """秒 → ASS 时间戳 `H:MM:SS.cc`（百分秒，ASS 规范）。"""
    value = max(0.0, float(seconds))
    total_cs = int(round(value * 100))
    hours, remainder = divmod(total_cs, 360000)
    minutes, remainder = divmod(remainder, 6000)
    secs, centis = divmod(remainder, 100)
    return f"{hours:d}:{minutes:02d}:{secs:02d}.{centis:02d}"


_CJK_BREAK_PUNCT = "，。、！？；：,.!?;:）)》」』"


def _wrap_cjk(text: str, max_chars: int) -> str:
    """CJK 换行：**标点优先、字数兜底**，插 `\\N` 硬换行（libass 智能换行不会断句）。

    为什么不能纯按字数切：实测 17 字的「唱佛歌、执笔落墨，在修行里遇见自己」按 14
    字硬切会断成「…在修行里遇 / 见自己」，把词切开、观感很差。故先把文本按标点切成
    语义片段（标点跟随前段），再贪心装行（不超过 max_chars）；单个语义片段本身就超长
    时才硬切。
    """
    limit = max(4, int(max_chars))
    if len(text) <= limit:
        return text

    segments: list[str] = []
    current = ""
    for char in text:
        current += char
        if char in _CJK_BREAK_PUNCT:
            segments.append(current)
            current = ""
    if current:
        segments.append(current)

    lines: list[str] = []
    line = ""
    for segment in segments:
        # 单段自身超长（长句无标点）：先硬切，最后一片留给后续贪心
        while len(segment) > limit:
            if line:
                lines.append(line)
                line = ""
            lines.append(segment[:limit])
            segment = segment[limit:]
        if not segment:
            continue
        if line and len(line) + len(segment) > limit:
            lines.append(line)
            line = segment
        else:
            line += segment
    if line:
        lines.append(line)
    return "\\N".join(lines) if lines else text


def compute_subtitle_style(width: int, height: int) -> str:
    """（兼容保留）按输出尺寸推导 libass 样式串。

    新代码请用 `render_ass`：显式 ASS + PlayRes=视频尺寸，字号/边距为**像素**，
    不受 SRT→ASS 默认 PlayRes 影响（2026-10-13 实测：force_style 的 FontSize
    按默认 PlayRes 缩放，61 被放大成约 400px、整条字幕爆出画面）。
    """
    font_size = max(24, int(round(height * _SUBTITLE_FONT_RATIO)))
    margin_v = max(40, int(round(height * _SUBTITLE_MARGIN_V_RATIO)))
    margin_h = max(24, int(round(width * _SUBTITLE_MARGIN_H_RATIO)))
    return (
        f"FontName=Noto Serif CJK SC,FontSize={font_size},"
        f"PrimaryColour=&H00FFFFFF,OutlineColour=&H00000000,Outline=3,Shadow=1,"
        f"BorderStyle=1,Alignment=2,MarginV={margin_v},MarginL={margin_h},MarginR={margin_h},"
        f"WrapStyle=0,Spacing=0"
    )


# cue.role → ASS 样式名（单一权威：渲染与校验共用；别名/大小写不敏感）
_CUE_ROLE_ALIASES = {
    "subtitle": "subtitle", "字幕": "subtitle", "正文": "subtitle", "旁白": "subtitle",
    "title": "title", "标题": "title", "大标题": "title", "开场": "title", "hook": "title",
}


def normalize_cue_role(value: Any) -> str:
    """cue.role 归一；未知值按 subtitle 处理（不阻断出片）。

    为什么容忍别名：模型常写「标题/大标题/hook」这类自然说法，硬拒只会让它重试到迭代超限
    （与调色预设别名同一教训）。
    """
    raw = str(value or "").strip().lower().replace("_", "").replace("-", "")
    return _CUE_ROLE_ALIASES.get(raw, "subtitle")


def render_ass(
    cues: list[dict[str, Any]],
    *,
    width: int,
    height: int,
    font_name: str = "Noto Serif CJK SC",
    max_chars_per_line: int = 14,
) -> str:
    """把字幕条目渲染为 **ASS**（PlayRes = 输出尺寸，字号/边距按像素）。

    为什么不用 SRT + force_style：`force_style` 的 FontSize/Margin 以脚本默认
    PlayRes 为基准（与视频尺寸无关），9:16 竖屏下同一份样式在不同分辨率上表现不同；
    且 CJK 无空格导致智能换行不断句 → 实测字幕爆框。显式 ASS 把 PlayResX/Y 设为
    视频尺寸后，FontSize=像素、MarginV/L/R=像素，并按 `max_chars_per_line` 硬换行
    （成片规范：每行 ≤14 字）。
    """
    font_size = max(24, int(round(height * _SUBTITLE_FONT_RATIO)))
    margin_v = max(40, int(round(height * _SUBTITLE_MARGIN_V_RATIO)))
    margin_h = max(24, int(round(width * _SUBTITLE_MARGIN_H_RATIO)))
    # 开场标题（hook 大字）：约 7% 高度、顶部居中、半透明底框——短视频开场 3 秒的常规做法
    title_size = max(40, int(round(height * _TITLE_FONT_RATIO)))
    title_margin_v = max(60, int(round(height * _TITLE_MARGIN_V_RATIO)))
    header = "\n".join(
        [
            "[Script Info]",
            "ScriptType: v4.00+",
            f"PlayResX: {int(width)}",
            f"PlayResY: {int(height)}",
            "WrapStyle: 0",
            "ScaledBorderAndShadow: yes",
            "",
            "[V4+ Styles]",
            "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, "
            "BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, "
            "BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
            "Style: Default,"
            f"{font_name},{font_size},&H00FFFFFF,&H000000FF,&H00000000,&H80000000,"
            f"-1,0,0,0,100,100,0,0,1,3,1,2,{margin_h},{margin_h},{margin_v},1",
            # 开场标题：加粗大字、顶部居中、半透明黑底框（对齐=8 顶部居中，BorderStyle=3 铺底框）
            "Style: Title,"
            f"{font_name},{title_size},&H00FFFFFF,&H000000FF,&H00000000,&H64000000,"
            f"-1,0,0,0,100,100,2,0,3,4,1,8,{margin_h},{margin_h},{title_margin_v},1",
            "",
            "[Events]",
            "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
        ]
    )
    lines = [header]
    for cue in cues:
        text = str(cue.get("text") or "").strip()
        if not text:
            continue
        start = _ass_timestamp(float(cue.get("start") or 0.0))
        end = _ass_timestamp(float(cue.get("end") or 0.0))
        if end == start:
            continue
        role = normalize_cue_role(cue.get("role"))
        if role == "title":
            # 标题走 Title 样式（大字 + 顶部底框），行宽更紧；layer=1 保证压在字幕之上
            style, limit, layer = "Title", min(max_chars_per_line, _TITLE_MAX_CHARS), 1
        else:
            style, limit, layer = "Default", max_chars_per_line, 0
        lines.append(
            f"Dialogue: {layer},{start},{end},{style},,0,0,0,,{_wrap_cjk(text, limit)}"
        )
    return "\n".join(lines) + "\n"


def build_stabilize_detect_command(
    ffmpeg_exe: str, *, source: str, transform_file: str
) -> list[str]:
    """防抖**分析遍**（vidstabdetect，只读不写视频）。

    变换（vidstabtransform）并入逐段归一那一遍（`build_clip_normalize_command`
    的 `transform_file`）——两遍防抖 + 归一合成两步，减少一次全片重编码。
    `-an` 跳过音频解码：分析只看画面，少解一路无用流（降低本机内存与耗时）。
    """
    return [
        ffmpeg_exe, "-y", "-i", str(source),
        "-vf", f"vidstabdetect=shakiness=6:accuracy=9:result={_filter_path(transform_file)}",
        "-an", "-f", "null", "-",
    ]


def build_loudness_analysis_command(ffmpeg_exe: str, *, source: str) -> list[str]:
    """测源音频整体响度（loudnorm 单遍 JSON 报告），用于**段间响度对齐**。

    `-vn` 跳过视频解码：本遍只测响度，源多为 2K 竖屏，解视频纯属浪费。
    """
    return [
        ffmpeg_exe, "-y", "-i", str(source),
        "-vn", "-af", "loudnorm=I=-14:TP=-1.5:LRA=11:print_format=json",
        "-f", "null", "-",
    ]


_LOUDNESS_JSON_RE = re.compile(r"\{[^{}]*\"input_i\"[^{}]*\}", re.S)


def parse_loudness_report(text: str) -> dict[str, Any] | None:
    """从 loudnorm 的 stderr 里取完整测量块；解析失败返回 None。

    第二遍成片归一需要 input_i / input_tp / input_lra / input_thresh /
    target_offset 走 `measured_*` 精确模式（单遍 loudnorm 只是近似：实测成片
    -12.2 LUFS，偏离 -14 目标 1.8dB，且采样率被抬到 96kHz）。
    """
    if not text:
        return None
    match = _LOUDNESS_JSON_RE.search(text)
    if not match:
        return None
    try:
        payload = json.loads(match.group(0))
    except (TypeError, ValueError):
        return None
    return payload if isinstance(payload, dict) else None


def parse_loudness_json(text: str) -> float | None:
    """从 loudnorm 的 stderr 里取 ``input_i``（LUFS）；解析失败返回 None。"""
    payload = parse_loudness_report(text)
    if not payload:
        return None
    try:
        value = float(payload.get("input_i"))
    except (TypeError, ValueError):
        return None
    # loudnorm 对静音/极低电平会给 -inf 或极小值 → 视为不可用
    if value <= _SILENCE_LUFS:
        return None
    return value


def gain_for_loudness(current_lufs: float | None, target_lufs: float) -> float:
    """段间对齐增益（dB），限制在 ±12dB 避免把底噪抬起来。"""
    if current_lufs is None:
        return 0.0
    gain = float(target_lufs) - float(current_lufs)
    return max(-12.0, min(12.0, gain))


def _clip_duration(clip: dict[str, Any], probed_sec: float) -> float:
    """该段在成片中的时长（秒）。

    `probed_sec` 是**归一后**片段的实测时长——归一那一遍已把 setpts 变速与
    atempo 施加完，故它就是成片时长，**不可再除一次 speed**（历史缺陷：再除一次
    会让 xfade offset 与 `-t` 都按更短的时长计算，变速片段的转场/结尾被截断）。
    """
    return max(0.05, float(probed_sec))


def estimate_output_seconds(plan: dict[str, Any]) -> float:
    """按**计划**估算成片时长（秒）：Σ段输出时长 − Σ转场重叠。

    **计划里的段窗口之和 ≠ 成片时长**：xfade 转场让相邻段重叠 d 秒，n 段共吃掉
    (n−1)×d。实测（2026-10-19）3 段共 15.0s + fade 0.4s → 成片 14.233s，Agent 据此判
    「15±0.5 未达标」；有本估算放进渲染结果，它规划阶段就能把转场算进去。

    与 `build_finish_command` 的 `total = sum(durations) - transition*(n-1)` **同源公式**，
    差别只在段时长来源：渲染用**实测**的归一后片段时长，这里按 `in/out` 与 `speed` /
    曲线推导——素材本身短于区间时实测会更短，故该值是**上界估算**（够用：让 Agent 算得清）。

    图片（`source_kind=image`）没有自身时长，变速对它不生效：按窗口长度铺满，
    不能按 `span/speed` 估算（否则 planned_sec 与实测对不上）。
    """
    clips = plan.get("clips") or []
    total = 0.0
    for clip in clips:
        span = max(0.0, float(clip.get("out_sec") or 0.0) - float(clip.get("in_sec") or 0.0))
        if str(clip.get("source_kind") or "") == "image":
            total += span
            continue
        curve = normalize_speed_curve(clip.get("speed_curve"))
        if curve:
            total += curve_output_time(curve, span, span)
            continue
        speed = float(clip.get("speed") or 1.0) or 1.0
        total += span / speed
    transitions = plan.get("transitions") or {}
    transition = float(transitions.get("duration_sec") or 0.0)
    if str(transitions.get("type") or "").strip().lower() == "none":
        transition = 0.0
    total -= transition * max(0, len(clips) - 1)
    return round(max(0.0, total), 3)


def build_clip_normalize_command(
    ffmpeg_exe: str,
    *,
    source: str,
    output: str,
    clip: dict[str, Any],
    width: int,
    height: int,
    fps: int,
    transform_file: str | None = None,
    source_is_image: bool = False,
    source_has_audio: bool = True,
) -> list[str]:
    """逐段归一（独立一遍，低内存）：防抖变换 + 掐头去尾 + 变速 + 调色 + 统一规格 + 音频降噪/增益。

    为什么拆成独立一遍：把多路 1440×2560 原片塞进同一个 filter_complex 做
    trim/scale/xfade/字幕，ffmpeg 会在各 link 上缓冲大量原始帧——实测在 5.8G 宿主上
    被 SIGKILL（exit -9）。逐段归一后，装配只面对**统一小规格**输入，内存可控。

    Args:
        source_is_image: 源是**静帧图片**（服务端按 ``knowledge_document.media_type``
            判定）。图片没有自身时长：``trim=end`` 只会留下约 0.04s 的单帧
            （2026-11 实测：图片草稿因此报「成片时长过短」），故改为
            ``-loop 1 -framerate N`` 循环铺满 ``out_sec-in_sec``，``speed`` 不适用。
        source_has_audio: 源视频是否含音轨。缺音轨时用 ``anullsrc`` 补静音
            （装配遍按 ``[i:a]`` 做 acrossfade/concat，缺音轨会直接报
            "matches no streams"）。
    """
    speed = float(clip["speed"])
    start = float(clip["in_sec"])
    end = clip["out_sec"]
    curve = clip.get("speed_curve") or None
    span = (float(end) - start) if end is not None else 0.0
    has_curve = bool(curve) and span > 0
    grade = GRADE_PRESETS.get(clip["grade"], "")
    trim_range = f":end={float(end):.3f}" if end is not None else ""

    encode_tail = [
        "-c:v", _VIDEO_ENCODER, "-preset", _NORMALIZE_PRESET, "-crf", _NORMALIZE_CRF,
        "-pix_fmt", "yuv420p",
        "-c:a", _AUDIO_ENCODER, "-b:a", _AUDIO_BITRATE, "-ar", str(_SAMPLE_RATE), "-ac", "2",
        "-movflags", "+faststart",
        str(output),
    ]

    if source_is_image:
        # 静帧：clip 的 in/out 只表达「在成片里占多久」，没有可 trim 的时间轴。
        if span <= 0:
            raise ValueError("图片素材没有自身时长，clip 必须给出 out_sec（按该区间循环铺满）")
        still = [
            f"scale={width}:{height}:force_original_aspect_ratio=decrease",
            "setsar=1",
            f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2",
            f"fps={fps}",
            "format=yuv420p",
        ]
        if grade:
            still.append(grade)
        # 静音音轨与视频在同一次编码里生成（装配遍要求每段都有 [i:a]）：
        # anullsrc 无限长，由输出侧 `-t span` 与视频一起收敛到窗口长度。
        silence = f"anullsrc=channel_layout=stereo:sample_rate={_SAMPLE_RATE},aresample={_SAMPLE_RATE}"
        filter_complex = f"[0:v]{','.join(still)}[vout];{silence}[aout]"
        return [
            ffmpeg_exe, "-y",
            "-loop", "1", "-framerate", str(fps), "-i", str(source),
            "-filter_complex", filter_complex,
            "-map", "[vout]", "-map", "[aout]",
            "-t", f"{span:.3f}",
            *encode_tail,
        ]

    video: list[str] = []
    if transform_file:
        video.append(
            f"vidstabtransform=input={_filter_path(transform_file)}"
            ":smoothing=15:zoom=2:optzoom=1,unsharp=5:5:0.6"
        )
    video.append(f"trim=start={start:.3f}{trim_range}")
    if has_curve:
        # 曲线变速：PTS 归零后按分段线性速度曲线的时间映射重写（表达式见
        # build_speed_curve_setpts；音频同边界分段 atempo 对齐）
        expr = build_speed_curve_setpts(curve, span)
        video.append("setpts=PTS-STARTPTS")
        video.append(f"setpts=({expr})/TB")
    else:
        video.append(
            f"setpts=(PTS-STARTPTS)/{speed:.4f}" if speed != 1.0 else "setpts=PTS-STARTPTS"
        )
    video += [
        f"scale={width}:{height}:force_original_aspect_ratio=decrease",
        "setsar=1",
        f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2",
        f"fps={fps}",
    ]
    if clip.get("interpolate") == "optical_flow":
        # 光流补帧（运动补偿插帧）：变速后帧率不足时补回目标帧率。CPU 开销大
        # （分钟级）——渲染提示更久；ffmpeg 内置实现（无需外部模型）。
        video.append(
            f"minterpolate=fps={fps}:mi_mode=mci:mc_mode=aobmc:me_mode=bidir:vsbmc=1"
        )
    video += ["format=yuv420p"]
    if grade:
        video.append(grade)

    audio_tail: list[str] = []
    if clip.get("denoise", True):
        audio_tail += ["highpass=f=80", "afftdn=nf=-25"]
    gain = float(clip.get("gain_db") or 0.0)
    if abs(gain) > 0.01:
        audio_tail.append(f"volume={gain:.2f}dB")
    audio_tail.append(f"aresample={_SAMPLE_RATE}")

    if not source_has_audio:
        # 静音视频：源没有音轨，装配遍却按 [i:a] 拼接。用 anullsrc 补齐；
        # `-shortest` 以视频流为准（不改变成片时长语义）。
        silence = f"anullsrc=channel_layout=stereo:sample_rate={_SAMPLE_RATE},aresample={_SAMPLE_RATE}"
        filter_complex = f"[0:v]{','.join(video)}[vout];{silence}[aout]"
        return [
            ffmpeg_exe, "-y", "-i", str(source),
            "-filter_complex", filter_complex,
            "-map", "[vout]", "-map", "[aout]",
            "-shortest",
            *encode_tail,
        ]

    if has_curve:
        # 音频分段 atempo + concat（段边界=曲线点位；段平均速度=段素材时长/段输出时长，
        # 与视频表达式共用 _curve_segment_integral 同一数学——边界精确对齐不跑调）
        parts: list[str] = []
        labels: list[str] = []
        for idx in range(len(curve) - 1):
            seg_start = start + curve[idx]["pos"] * span
            seg_end = start + curve[idx + 1]["pos"] * span
            out_secs = _curve_segment_integral(curve, idx, span)
            if out_secs <= 1e-6 or seg_end - seg_start <= 1e-6:
                continue
            factor = (seg_end - seg_start) / out_secs
            parts.append(
                f"[0:a]atrim=start={seg_start:.3f}:end={seg_end:.3f},"
                f"asetpts=PTS-STARTPTS,{atempo_chain(factor)}[aseg{idx}]"
            )
            labels.append(f"[aseg{idx}]")
        parts.append(f"{''.join(labels)}concat=n={len(labels)}:v=0:a=1[acurve]")
        parts.append(f"[acurve]{','.join(audio_tail)}[aout]")
        filter_complex = ";".join([f"[0:v]{','.join(video)}[vout]", *parts])
        return [
            ffmpeg_exe, "-y", "-i", str(source),
            "-filter_complex", filter_complex,
            "-map", "[vout]", "-map", "[aout]",
            *encode_tail,
        ]

    audio: list[str] = [
        f"atrim=start={start:.3f}{trim_range}",
        "asetpts=PTS-STARTPTS",
        atempo_chain(speed),
        *audio_tail,
    ]

    return [
        ffmpeg_exe, "-y", "-i", str(source),
        "-vf", ",".join(video),
        "-af", ",".join(audio),
        *encode_tail,
    ]


def build_loudness_normalize_command(
    ffmpeg_exe: str,
    *,
    source: str,
    output: str,
    measured: dict[str, Any],
    target_lufs: float = -14.0,
    target_tp: float = -1.5,
) -> list[str]:
    """成片响度归一的**第二遍**（单一权威，**确定性线性增益**）。

    为什么不用 loudnorm 做这一步：它按 linear/dynamic 模式自适应，且 Dynamic 模式下
    对高动态范围素材会**拒绝衰减**——2026-10-13 实测本片（原声近静音 + BGM 音乐，
    LRA≈21.9）二次应用后仍停在 -11.85 LUFS（偏目标 2.15dB），行为不可预测、不可解释。

    改为按**实测值**算确定性增益：
        gain = min(target_LUFS − measured_I, target_TP − measured_TP)
    —— 同时满足「响度达标」与「真峰不越界」两个约束；后接样本峰限幅器兜住个别
    瞬态（限幅器只在这两个约束仍不足时动作，不改变整体响度）。

    视频流 `-c:v copy` 直接复制，只重编码音频——画质零影响。采样率在此显式落回
    48kHz（loudnorm 链路曾把音轨写成 96kHz）。
    """
    def _num(key: str, default: float | None) -> float | None:
        try:
            value = float(measured.get(key))
        except (TypeError, ValueError):
            return default
        # loudnorm 对**纯静音**给出 "-inf"/"nan"：float() 能解析 -inf，
        # 直接参与运算会得到 `volume=infdB` → 成片音轨变成满幅直流（实测 -1.5dB
        # RMS 的“静音”），听感是爆音。非有限值一律按「不可用」处理。
        if not math.isfinite(value):
            return default
        return value

    measured_i = _num("input_i", None)
    measured_tp = _num("input_tp", None)
    if measured_i is None or measured_i <= _SILENCE_LUFS:
        # 近静音（无 BGM 的图片/静音视频）：不放大底噪，保持静音
        gain_db = 0.0
    else:
        # 真峰不可用时只按响度约束（不因缺 TP 就放弃提升）
        peak_gain = float("inf") if measured_tp is None else target_tp - measured_tp
        gain_db = min(target_lufs - measured_i, peak_gain)
    chain = (
        f"volume={gain_db:.2f}dB,"
        f"alimiter=limit={target_tp:.2f}dB:level=0,"
        "aresample=48000"
    )
    return [
        ffmpeg_exe, "-y", "-i", str(source),
        "-c:v", "copy",
        "-af", chain,
        "-c:a", _AUDIO_ENCODER, "-b:a", _AUDIO_BITRATE, "-ar", str(_SAMPLE_RATE), "-ac", "2",
        "-movflags", "+faststart",
        str(output),
    ]


_OVERLAY_ANCHORS = ("top_left", "top_right", "bottom_left", "bottom_right", "center")


def _overlay_position(overlay: dict[str, Any], *, width: int, height: int) -> tuple[int, int]:
    """计算贴纸左上角坐标：显式 x/y 优先，否则按锚点 + 边距推导。

    为什么提供锚点：模型按像素写坐标很容易算错（画面尺寸/贴纸尺寸都要心里有数）；
    写 `anchor: "bottom_right"` 则语义明确、不会越界（锚点算法保证在画面内）。
    """
    if overlay.get("x") is not None and overlay.get("y") is not None:
        x = max(0, min(int(width - 1), int(overlay["x"])))
        y = max(0, min(int(height - 1), int(overlay["y"])))
        return x, y
    anchor = str(overlay.get("anchor") or "bottom_right").strip().lower()
    if anchor not in _OVERLAY_ANCHORS:
        anchor = "bottom_right"
    margin = max(0, int(overlay.get("margin") or 40))
    # 贴纸宽度已知、高度按等比（scale=-2）——这里用宽度保守估算占位高度
    ow = int(overlay["width"])
    oh = ow  # 保守：按方形估位，避免底部/右侧越界
    if anchor == "top_left":
        return margin, margin
    if anchor == "top_right":
        return max(0, width - ow - margin), margin
    if anchor == "bottom_left":
        return margin, max(0, height - oh - margin)
    if anchor == "center":
        return max(0, (width - ow) // 2), max(0, (height - oh) // 2)
    return max(0, width - ow - margin), max(0, height - oh - margin)


def build_finish_command(
    ffmpeg_exe: str,
    *,
    clip_paths: list[str],
    clip_durations: list[float],
    plan: dict[str, Any],
    output: str,
    srt_path: str | None = None,
    bgm_path: str | None = None,
    bgm_gain_db: float = 0.0,
    overlay_paths: list[str] | None = None,
) -> list[str]:
    """装配成片（一次编码）：转场 + 首尾 fade + 安全区字幕 + 音频拼接 + BGM 混音 + 响度归一。

    输入应是 `build_clip_normalize_command` 产出的**统一规格**片段（同分辨率/帧率/采样率），
    故这里不再 trim/scale/调色——那部分在逐段归一里已完成。
    """
    clips = plan["clips"]
    if len(clip_paths) != len(clips) or len(clip_durations) != len(clips):
        raise ValueError("clip_paths / clip_durations 必须与 plan.clips 一一对应")

    width = plan["output"]["width"]
    height = plan["output"]["height"]
    transition = plan["transitions"]["duration_sec"]
    # 转场类型（xfade transition 名）：normalize 后是规范值；直接构造 plan 的
    # 调用方（工具/测试）可能未归一——此处兜底再归一一次（别名表同源）
    transition_type = str(plan["transitions"].get("type") or "fade").strip().lower() or "fade"
    transition_type = _TRANSITION_ALIASES.get(transition_type, transition_type)
    if transition_type not in _TRANSITION_TYPES:
        transition_type = "fade"
    audio_plan = plan["audio"]

    durations = [_clip_duration(clip, dur) for clip, dur in zip(clips, clip_durations)]
    total = sum(durations) - transition * (len(durations) - 1)
    if total <= 0.5:
        raise ValueError("成片时长过短（<0.5s），请检查 in_sec/out_sec 与转场时长")

    inputs: list[str] = []
    for path in clip_paths:
        inputs += ["-i", str(path)]
    overlay_plan = list(plan.get("overlays") or [])
    overlay_paths = list(overlay_paths or [])
    if len(overlay_paths) != len(overlay_plan):
        raise ValueError("overlay_paths 必须与 plan.overlays 一一对应")
    overlay_input_index: list[int] = []
    for path in overlay_paths:
        # 循环铺满其可见时间段（图片=单帧循环，视频=循环播放）；音频丢弃
        inputs += ["-stream_loop", "-1", "-i", str(path)]
        overlay_input_index.append(len(clip_paths) + len(overlay_input_index))
    bgm_input_index = None
    if bgm_path:
        if audio_plan["bgm"] and audio_plan["bgm"]["loop"]:
            inputs += ["-stream_loop", "-1"]
        bgm_input_index = len(clip_paths) + len(overlay_input_index)
        inputs += ["-i", str(bgm_path)]

    filters: list[str] = []
    video_out = "0:v"
    if len(clips) > 1 and transition > 0:
        offset = durations[0] - transition
        current = "0:v"
        for index in range(1, len(clips)):
            label = f"vx{index}"
            filters.append(
                f"[{current}][{index}:v]xfade=transition={transition_type}:duration={transition:.3f}"
                f":offset={max(0.0, offset):.3f}[{label}]"
            )
            offset += durations[index] - transition
            current = label
        video_out = current
    elif len(clips) > 1:
        filters.append(
            "".join(f"[{i}:v]" for i in range(len(clips)))
            + f"concat=n={len(clips)}:v=1:a=0[vcat]"
        )
        video_out = "vcat"

    tail_start = max(0.0, total - _TAIL_FADE_SEC)
    filters.append(
        f"[{video_out}]fade=t=in:st=0:d={_HEAD_FADE_SEC},"
        f"fade=t=out:st={tail_start:.3f}:d={_TAIL_FADE_SEC}[vout]"
    )
    video_out = "vout"

    # 画中画/贴纸层：在**字幕之前**叠加（字幕始终在最上层，避免被贴纸压住）
    for index, overlay in enumerate(overlay_plan):
        input_index = overlay_input_index[index]
        x, y = _overlay_position(overlay, width=width, height=height)
        chain = [f"scale={int(overlay['width'])}:-2"]
        opacity = float(overlay.get("opacity") or 1.0)
        if opacity < 0.999:
            chain.append(f"colorchannelmixer=aa={opacity:.2f}")
        # 时间对齐：贴纸自身的 0 时刻对应成片 start；只在其时间段内可见
        chain += [
            "format=yuva420p",
            f"setpts=PTS-STARTPTS+{float(overlay['start']):.3f}/TB",
        ]
        filters.append(f"[{input_index}:v]" + ",".join(chain) + f"[ovl{index}]")
        label = f"vovl{index}"
        filters.append(
            f"[{video_out}][ovl{index}]overlay=x={x}:y={y}"
            f":enable='between(t,{float(overlay['start']):.3f},{float(overlay['end']):.3f})'"
            f":eof_action=pass[{label}]"
        )
        video_out = label

    if srt_path:
        # 显式 ASS（PlayRes=输出尺寸，见 render_ass）：字号/边距/换行全部确定性，
        # 不再走 force_style（其 FontSize 以脚本默认 PlayRes 为基准，实测字幕爆框）
        filters.append(f"[{video_out}]subtitles=filename={_filter_path(srt_path)}[vsub]")
        video_out = "vsub"

    audio_out = "0:a"
    if len(clips) > 1 and transition > 0:
        current = "0:a"
        for index in range(1, len(clips)):
            label = f"ax{index}"
            filters.append(
                f"[{current}][{index}:a]acrossfade=d={transition:.3f}:c1=tri:c2=tri[{label}]"
            )
            current = label
        audio_out = current
    elif len(clips) > 1:
        filters.append(
            "".join(f"[{i}:a]" for i in range(len(clips)))
            + f"concat=n={len(clips)}:v=0:a=1[aconcat]"
        )
        audio_out = "aconcat"

    if bgm_input_index is not None:
        bgm_plan = audio_plan["bgm"]
        bgm_chain = [
            f"atrim=start={bgm_plan['in_sec']:.3f}:end={bgm_plan['in_sec'] + total + 0.5:.3f}",
            "asetpts=PTS-STARTPTS",
            f"volume={bgm_gain_db:.2f}dB",
            "afade=t=in:st=0:d=1.2",
        ]
        if bgm_plan["fade_out_sec"] > 0:
            bgm_chain.append(
                f"afade=t=out:st={max(0.0, total - bgm_plan['fade_out_sec']):.3f}"
                f":d={bgm_plan['fade_out_sec']:.3f}"
            )
        filters.append(f"[{bgm_input_index}:a]" + ",".join(bgm_chain) + "[bgmraw]")
        if bgm_plan["duck"]:
            # 原声要同时供 sidechain（压低 BGM）与 amix（混音）——ffmpeg 标签只能消费
            # 一次，必须先 asplit 分流（2026-10-13 实测：直接复用报 "Invalid stream specifier"）
            filters.append(f"[{audio_out}]asplit=2[voicemix][voicesc]")
            filters.append(
                "[bgmraw][voicesc]sidechaincompress=threshold=0.05:ratio=8"
                ":attack=20:release=500:makeup=1[bgmduck]"
            )
            filters.append(
                "[voicemix][bgmduck]amix=inputs=2:duration=first:dropout_transition=0"
                ":normalize=0[amixed]"
            )
        else:
            filters.append(
                f"[{audio_out}][bgmraw]amix=inputs=2:duration=first:dropout_transition=0"
                f":normalize=0[amixed]"
            )
        audio_out = "amixed"

    # 装配遍只负责**混音**，不做响度归一：归一收敛为装配后的
    # `build_loudness_normalize_command`（两遍、视频流 copy、只重编码音频）。
    # 这里仅加真峰护栏——中间文件在进 AAC 编码前不得削顶（护栏不是归一，
    # 它不改动整体响度）。`level=0` 关掉自动电平（否则会把混音整体再抬一次）。
    filters.append(f"[{audio_out}]alimiter=limit=-1.0dB:level=0[aout]")

    command = [ffmpeg_exe, "-y", *inputs]
    command += ["-filter_complex", ";".join(filters)]
    command += [
        "-map", f"[{video_out}]",
        "-map", "[aout]",
        "-c:v", _VIDEO_ENCODER, "-preset", _ENCODE_PRESET, "-crf", _ENCODE_CRF,
        "-pix_fmt", "yuv420p",
        "-c:a", _AUDIO_ENCODER, "-b:a", _AUDIO_BITRATE,
        "-ar", str(_SAMPLE_RATE), "-ac", "2",
        "-movflags", "+faststart",
        "-t", f"{total:.3f}",
        str(output),
    ]
    return command
