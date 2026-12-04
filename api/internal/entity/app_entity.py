from enum import Enum


class AppStatus(str, Enum):
    """应用状态枚举类"""
    DRAFT = "draft"
    PUBLISHED = "published"


class AppType(str, Enum):
    """应用类型枚举。

    工作流型（``workflow``）已于 2026-12-04 下线：工作流只作为**确定性组件**
    被 App/Agent 以工具方式调用（``app_config.workflows`` → ``wf_*`` 工具），
    不再存在独立的「工作流应用」。
    """
    CHATBOT = "chatbot"        # 对话型（默认）
    AGENT = "agent"            # Agent 型（带工具调用）


class AppConfigType(str, Enum):
    """应用配置类型枚举类"""
    DRAFT = "draft"
    PUBLISHED = "published"


# 应用默认配置信息
# 注意：app_type 是 App 级别属性（存储在 App 表），不放在 AppConfigVersion 配置中
# model_config 默认为空字典，运行时由 LanguageModelService 从 admin 数据库统一解析
DEFAULT_APP_CONFIG = {
    "model_config": {},
    "dialog_round": 3,
    "preset_prompt": "",
    "tools": [],
    "mcp_bindings": [],
    "mcp_tool_snapshots": [],
    "skills": [],
    "workflows": [],
    # 知识库 id 列表，App 配置主用字段
    "knowledge_base_ids": [],
    "retrieval_config": {
        "retrieval_strategy": "semantic",
        "k": 10,
        "score": 0.5,
    },
    "long_term_memory": {
        "enable": True,
    },
    "opening_statement": "",
    "opening_questions": [],
    "speech_to_text": {
        "enable": True,
    },
    "text_to_speech": {
        "enable": True,
        "voice": "alex",
        "auto_play": True,
    },
    "suggested_after_answer": {
        "enable": True,
    },
    "review_config": {
        "enable": False,
        "keywords": [],
        "inputs_config": {
            "enable": False,
            "preset_response": "",
        },
        "outputs_config": {
            "enable": False,
        },
    },
}
