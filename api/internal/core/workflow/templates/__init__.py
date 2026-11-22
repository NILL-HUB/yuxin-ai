"""工作流模板（内置、可直接落库为 workflow App 的确定性编排）。"""

from .reference_study import build_reference_study_workflow, workflow_graph as reference_study_graph
from .video_studio import build_video_studio_workflow

__all__ = [
    "build_reference_study_workflow",
    "build_video_studio_workflow",
    "reference_study_graph",
]
