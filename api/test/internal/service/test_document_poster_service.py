"""素材封面服务单测（时间轴可视化的画面层）。

用户 2026-10-16：「时间轴只有小钰看得懂」→ 片段块要有画面缩略图 → 本服务
（视频首帧 / 图片原图 + 磁盘缓存）。此处覆盖最容易埋雷的纯逻辑：mime 兜底
（实测素材 mime_type 常为 octet-stream）、抽帧时间点归一、缓存扩展选择。
"""
from internal.service.document_poster_service import (
    DEFAULT_AT_SEC,
    DocumentPosterService,
    _EXT_BY_IMAGE_MIME,
    _MIME_BY_EXT,
)


def test_resolve_mime_falls_back_to_extension_for_octet_stream():
    # 实测：素材 mime_type=application/octet-stream——必须按扩展名兜底
    assert DocumentPosterService._resolve_mime("application/octet-stream", "a/b/c.mp4") == "video/mp4"
    assert DocumentPosterService._resolve_mime("", "x.png") == "image/png"
    # 声明值可用时不覆盖
    assert DocumentPosterService._resolve_mime("video/webm", "x.mkv") == "video/webm"
    # 未知扩展 + 无声明 → 保持空（上层报"不支持该类型"）
    assert DocumentPosterService._resolve_mime("", "x.xyz") == ""


def test_normalize_at_defaults_clamps_and_tolerates_garbage():
    assert DocumentPosterService._normalize_at(None) == DEFAULT_AT_SEC
    assert DocumentPosterService._normalize_at("") == DEFAULT_AT_SEC
    assert DocumentPosterService._normalize_at("1.5") == 1.5
    assert DocumentPosterService._normalize_at(-2) == 0.0
    assert DocumentPosterService._normalize_at("abc") == DEFAULT_AT_SEC
    assert DocumentPosterService._normalize_at(10**9) == 4 * 3600  # 上限夹紧


def test_ext_of_prefers_source_extension_then_mime():
    assert DocumentPosterService._ext_of("x/y.png", "image/png") == ".png"
    # 源扩展不可识别时按 mime 反查；都不可用兜底 .png（缓存文件仍需扩展）
    assert DocumentPosterService._ext_of("x/y", "image/webp") == ".webp"
    assert DocumentPosterService._ext_of("x/y", "") == ".png"


def test_mime_maps_cover_video_and_image_essentials():
    for ext in (".mp4", ".mov", ".webm"):
        assert _MIME_BY_EXT[ext].startswith("video/")
    for mime in ("image/jpeg", "image/png", "image/webp"):
        assert _EXT_BY_IMAGE_MIME[mime].startswith(".")


def test_strip_frame_count_scales_with_duration_and_caps():
    # 每秒 1 帧、向上取整、最多 12 帧（防超长片段把底图撑爆）
    assert DocumentPosterService._strip_frame_count(0.3) == 1
    assert DocumentPosterService._strip_frame_count(4.9) == 5
    assert DocumentPosterService._strip_frame_count(5.0) == 5
    assert DocumentPosterService._strip_frame_count(60.0) == 12
