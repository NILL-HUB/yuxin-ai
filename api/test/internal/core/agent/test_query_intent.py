"""自我指涉记忆查询判定与工具过滤的单元测试。"""

from __future__ import annotations

from internal.core.agent.query_intent import (
    filter_tools_for_query_intent,
    is_self_referential_memory_query,
)


class TestSelfReferentialMemoryQuery:
    def test_remembers_me_question(self):
        assert is_self_referential_memory_query("你记得我在做抄经视频吗？")

    def test_recent_project_question(self):
        assert is_self_referential_memory_query("我最近在做什么项目？")

    def test_my_preferences(self):
        assert is_self_referential_memory_query("我的偏好是什么")

    def test_explicit_knowledge_base_is_not_self_referential(self):
        assert not is_self_referential_memory_query("我的知识库里有哪些抄经资料？")

    def test_explicit_file_is_not_self_referential(self):
        assert not is_self_referential_memory_query("我记得上传过一个 Excel 文件，帮我找一下")

    def test_plain_task_is_not_self_referential(self):
        assert not is_self_referential_memory_query("帮我生成一份本周待办")


class TestFilterToolsForQueryIntent:
    def _candidates(self):
        return [
            {
                "source_type": "knowledge",
                "provider_name": "user_memory",
                "name": "user_memory_retriever",
            },
            {
                "source_type": "knowledge",
                "provider_name": "knowledge_base",
                "name": "抄经素材库",
            },
            {
                "source_type": "builtin",
                "provider_name": "file_center",
                "name": "file_center",
            },
            {
                "source_type": "builtin",
                "provider_name": "time",
                "name": "current_time",
            },
        ]

    def test_keeps_memory_and_general_tools_excludes_knowledge_and_files(self):
        filtered = filter_tools_for_query_intent("你记得我在做抄经视频吗？", self._candidates())
        names = {item["name"] for item in filtered}
        assert names == {"user_memory_retriever", "current_time"}

    def test_explicit_retrieval_query_keeps_all(self):
        candidates = self._candidates()
        filtered = filter_tools_for_query_intent("我的知识库里有哪些抄经资料？", candidates)
        assert filtered == candidates
