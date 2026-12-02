"""通用生成类工具（图片/视频/音频）。

方案 C（2026-12-02）：通用工具作默认入口，专用工具保留独特参数能力但标注用途边界。

单一权威：
- `dialects.py`：各供应商 HTTP 方言适配
- `scene_router.py`：按能力场景从模型池选模型（复用 `scene:*` 标签）
- `image_generate.py` / `video_generate.py`：工具本体
"""

from .image_generate import ImageGenerateArgsSchema, image_generate
from .video_generate import VideoGenerateArgsSchema, video_generate

__all__ = [
    "image_generate",
    "ImageGenerateArgsSchema",
    "video_generate",
    "VideoGenerateArgsSchema",
]
