"""工作流模板（内置、可直接落库为 workflow App 的确定性编排）。"""

from .video_studio import build_video_studio_workflow

__all__ = ["build_video_studio_workflow"]
