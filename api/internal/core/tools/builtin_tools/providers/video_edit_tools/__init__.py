"""视频编辑工具包（裁剪 / 拼接 / 加字幕 / 成片编排）。

必须重导出工厂函数：`Provider._provider_init` 通过
`dynamic_import("...providers.video_edit_tools", "<tool_name>")`（即
`getattr(importlib.import_module(pkg), tool_name)`）取工厂函数，
故包的顶层必须能直接取到与工具同名的可调用对象。
这与同层其它 33 个 provider 的约定一致（见 video_render_tools/__init__.py）。
"""
from .video_asset_clean import video_asset_clean
from .video_draft_tools import (
    video_create_draft,
    video_edit_draft,
    video_get_draft,
    video_list_drafts,
    video_render_draft,
)
from .video_concat import video_concat
from .video_finish import video_finish
from .video_reassemble import video_reassemble
from .video_style_learn import video_style_learn
from .video_subtitle import video_subtitle
from .video_trim import video_trim

__all__ = [
    "video_asset_clean",
    "video_create_draft",
    "video_edit_draft",
    "video_get_draft",
    "video_list_drafts",
    "video_render_draft",
    "video_concat",
    "video_finish",
    "video_reassemble",
    "video_style_learn",
    "video_subtitle",
    "video_trim",
]
