from internal.core.agent.entities.tool_policy_entity import (
    KNOWLEDGE_RETRIEVAL_TOOL_NAME,
    ToolPolicy,
)


def test_tool_policy_should_expose_default_shared_strategy():
    policy = ToolPolicy()

    assert policy.dataset_retrieval_tool_name == "dataset_retrieval"
    assert policy.resolve_tool_name("recall_dataset") == KNOWLEDGE_RETRIEVAL_TOOL_NAME
    assert policy.resolve_tool_name("dataset_retrieval") == KNOWLEDGE_RETRIEVAL_TOOL_NAME
    assert policy.is_hard_fail_tool("qwen_image_edit")
    assert policy.is_hard_fail_tool("qwen_image_edit_2509")
    assert policy.is_image_result_tool("qwen_image_text_to_image")
    # 记忆删除不可逆：必须走确认卡，而不是让模型用自然语言「确认」代替
    assert policy.is_high_risk_tool("memory_remove")
    assert policy.requires_confirmation("memory_remove", {})


def test_tool_policy_should_support_custom_overrides():
    policy = ToolPolicy(
        hard_fail_tool_names=("custom_hard_fail_tool",),
        tool_alias_synonyms={"custom_alias": "custom_tool"},
        image_result_tool_names=("custom_image_tool",),
    )

    assert policy.resolve_tool_name("custom_alias") == "custom_tool"
    assert policy.is_hard_fail_tool("custom_hard_fail_tool")
    assert policy.is_image_result_tool("custom_image_tool")
    assert not policy.is_hard_fail_tool("qwen_image_edit")
    assert not policy.is_image_result_tool("qwen_image_text_to_image")


def test_computer_action_is_image_result_tool_by_default():
    policy = ToolPolicy()

    assert policy.is_image_result_tool("computer_action")
    # 截图回填不改变审批语义：computer_action 属 medium（可撤销 GUI 写），不属 hard-fail
    assert not policy.is_hard_fail_tool("computer_action")
    assert policy.is_medium_risk_tool("computer_action")
    assert not policy.is_high_risk_tool("computer_action")
    # 账号主题/资料有单槽撤销，不再进入确认链路
    assert not policy.is_high_risk_tool("account_set_theme")
    assert not policy.is_high_risk_tool("account_update_profile")
    assert not policy.requires_confirmation("account_set_theme", {"theme": "barbie-dark"})
    assert not policy.requires_confirmation("account_update_profile", {"name": "x"})
    # 原有默认成员不回归
    assert policy.is_image_result_tool("qwen_image_text_to_image")
    assert policy.is_hard_fail_tool("qwen_image_edit")


def test_requires_confirmation_skips_observation_only_computer_actions():
    """纯观察动作（截图/元素树/列表）零写入零焦点影响，免确认——GUI 任务不被逐步打断。"""
    policy = ToolPolicy()

    assert policy.requires_confirmation(
        "computer_action", {"actions": [{"action": "capture"}]}
    ) is False
    assert policy.requires_confirmation(
        "computer_action",
        {"actions": [{"action": "screenshot"}, {"action": "list_windows"}]},
    ) is False
    assert policy.requires_confirmation(
        "computer_action", {"actions": [{"action": "list_apps"}]}
    ) is False


def test_requires_confirmation_keeps_mutating_computer_actions():
    """会改变 GUI 状态的动作（含观察+操作混合序列）仍按高风险确认。"""
    policy = ToolPolicy()

    assert policy.requires_confirmation(
        "computer_action", {"actions": [{"action": "click", "x": 10, "y": 20}]}
    ) is True
    assert policy.requires_confirmation(
        "computer_action",
        {"actions": [{"action": "capture"}, {"action": "click", "x": 10, "y": 20}]},
    ) is True
    assert policy.requires_confirmation(
        "computer_action", {"actions": [{"action": "type", "text": "hi"}]}
    ) is True


def test_requires_confirmation_falls_back_when_actions_missing():
    """actions 缺失/为空时按保守语义确认（无法证明是纯观察）。"""
    policy = ToolPolicy()

    assert policy.requires_confirmation("computer_action", None) is True
    assert policy.requires_confirmation("computer_action", {}) is True
    assert policy.requires_confirmation("computer_action", {"actions": []}) is True
    # 非法条目（非 dict）不能通过观察判定
    assert policy.requires_confirmation(
        "computer_action", {"actions": ["capture"]}
    ) is True


def test_requires_confirmation_other_tools_unaffected():
    """其他高风险工具维持确认；非高风险工具依旧免确认。"""
    policy = ToolPolicy()

    assert policy.requires_confirmation("send_email", {}) is True
    assert policy.requires_confirmation("execute_code", {"command": "print(1)"}) is True
    # browser_action 已从 high 降为 medium：只读观察不打断用户
    assert policy.is_high_risk_tool("browser_action") is False
    assert policy.is_medium_risk_tool("browser_action") is True
    assert policy.requires_confirmation("browser_action", {"action": "snapshot"}) is False
    assert policy.requires_confirmation("browser_action", {"action": "navigate"}) is False
    assert policy.requires_confirmation("browser_action", {"action": "screenshot"}) is False
    # 会改变页面/提交数据的动作仍需一次轮内确认，且风险等级显示 medium
    assert policy.requires_confirmation("browser_action", {"action": "type"}) is True
    assert policy.requires_confirmation("browser_action", {"action": "click"}) is True
    assert policy.requires_confirmation("browser_action", {"action": "press"}) is True
    assert policy.risk_level_for("browser_action", {"action": "type"}) == "medium"
    assert policy.risk_level_for("send_email", {}) == "sensitive"
    assert policy.requires_confirmation("os_file_task", {"op": "read", "path": "x"}) is False
    assert policy.requires_confirmation("os_terminal", {"command": "ls"}) is False


class TestConfirmationCopyIsUserReadable:
    """审批文案用户化：用户看到「要发生什么」，而不是内部工具名。

    历史缺陷：审批卡片/推送/审批中心直接展示 `高风险工具 execute_code 需要用户授权`，
    普通用户无法判断这是什么操作。
    """

    def test_summary_leads_with_readable_action(self):
        from internal.core.agent.agents.function_call_agent import FunctionCallAgent

        summary = FunctionCallAgent._build_confirmation_summary("execute_code", {})
        assert summary.startswith("需要你授权：在隔离环境中运行一段代码")
        # 工具名降级为技术细节（括注），不再作为主文案
        assert "execute_code" in summary

    def test_known_tools_have_labels(self):
        from internal.core.agent.agents.function_call_agent import FunctionCallAgent

        assert FunctionCallAgent._describe_tool_action("computer_action") == "操作你的电脑（鼠标、键盘或应用窗口）"
        assert FunctionCallAgent._describe_tool_action("os_file_task") == "整理你电脑上的文件"

    def test_unknown_tool_uses_generic_copy(self):
        """未登记工具不臆测具体行为，用通用文案兜底。"""
        from internal.core.agent.agents.function_call_agent import FunctionCallAgent

        assert FunctionCallAgent._describe_tool_action("some_new_tool") == "执行一项需要你确认的操作"
        assert FunctionCallAgent._describe_tool_action("") == "执行一项需要你确认的操作"

    def test_os_workspace_scope_keeps_path_copy(self):
        from internal.core.agent.agents.function_call_agent import FunctionCallAgent

        summary = FunctionCallAgent._build_confirmation_summary(
            "os_workspace_scope", {"path": "D:/data", "reason": "需要读取报表"}
        )
        assert "D:/data" in summary
        assert "需要读取报表" in summary


def test_purge_recycle_bin_item_always_requires_confirmation():
    from internal.core.agent.entities.tool_policy_entity import ToolPolicy

    policy = ToolPolicy()
    assert policy.requires_confirmation("purge_recycle_bin_item", {"item_id": 1}) is True
    assert policy.always_requires_confirmation("purge_recycle_bin_item") is True
