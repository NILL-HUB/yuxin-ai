from enum import Enum


class WorkflowStatus(str, Enum):
    """工作流状态类型枚举"""
    DRAFT = "draft"
    PUBLISHED = "published"
    # 管理员下架后的终态：运行期只认 PUBLISHED，因此下架即退出应用绑定与工具清单。
    # 该字面量早已由 admin 下架链路写入 DB，此处补齐枚举以消除越界值。
    OFFLINE = "offline"


class WorkflowResultStatus(str, Enum):
    """工作流运行结果状态"""
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


class WorkflowRunStatus(str, Enum):
    """工作流执行状态枚举"""
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    STOPPED = "stopped"


class WorkflowNodeExecutionStatus(str, Enum):
    """工作流节点执行状态枚举"""
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    SKIPPED = "skipped"


class WorkflowTriggerSource(str, Enum):
    """工作流触发源枚举"""
    DEBUG = "debug"
    APP = "app"
    SCHEDULE = "schedule"
    API = "api"


# 工作流默认配置信息，默认添加一个空的工作流
DEFAULT_WORKFLOW_CONFIG = {
    "graph": {},
    "draft_graph": {
        "nodes": [],
        "edges": []
    },
}
