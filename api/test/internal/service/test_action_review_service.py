"""B-7 行动审查：后果解析、规则四档、授权开关与模型兜底。"""

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from internal.service.action_content_reviewer import ContentVerdict
from internal.service.action_consequence import (
    CONSEQUENCE_DELETE,
    CONSEQUENCE_EXTERNAL,
    CONSEQUENCE_MONEY,
    CONSEQUENCE_READ,
    CONSEQUENCE_UNKNOWN,
    CONSEQUENCE_WRITE_LOCAL,
    extract_content,
    resolve_consequence,
)
from internal.service.action_review_service import (
    ACTION_AUTO_ALLOW,
    ACTION_DENY,
    ACTION_REQUIRE_CONFIRM,
    ActionReviewService,
)


def _service(grants=None):
    service = ActionReviewService.__new__(ActionReviewService)
    service.db = MagicMock()
    # 默认没有任何管理员强制确认策略 / 用户工具授权（否则 MagicMock 恒真会全部拦截）
    service.db.session.query.return_value.filter.return_value.first.return_value = None
    service.create = MagicMock()
    service.update = MagicMock()
    # 默认无管理员免确认/强制确认/用户工具授权（真实空库语义）；
    # 不显式置 False 时 MagicMock 会被当成 truthy，导致测试与线上行为不一致。
    service._admin_allows_auto = MagicMock(return_value=False)
    service._admin_force_confirm = MagicMock(return_value=False)
    service._has_user_grant = MagicMock(return_value=False)
    service.get_grants = MagicMock(
        return_value={
            CONSEQUENCE_READ: True,
            CONSEQUENCE_WRITE_LOCAL: True,
            CONSEQUENCE_EXTERNAL: False,
            CONSEQUENCE_MONEY: False,
            CONSEQUENCE_DELETE: False,
            "spend_money_locked": True,
            **(grants or {}),
        }
    )
    return service


class TestConsequenceResolution:
    def test_name_families(self):
        assert resolve_consequence("send_email").consequence == CONSEQUENCE_EXTERNAL
        assert resolve_consequence("delete_file").consequence == CONSEQUENCE_DELETE
        assert resolve_consequence("read_file").consequence == CONSEQUENCE_READ
        assert resolve_consequence("pay_order").consequence == CONSEQUENCE_MONEY
        assert resolve_consequence("update_profile").consequence == CONSEQUENCE_WRITE_LOCAL

    def test_operation_overrides_read_from_write_tool(self):
        assert resolve_consequence("os_disk_cleanup", {"action": "scan"}).consequence == CONSEQUENCE_READ
        assert resolve_consequence("os_disk_cleanup", {"action": "clean"}).consequence == CONSEQUENCE_DELETE
        assert resolve_consequence("computer_action", {"action": "screenshot"}).consequence == CONSEQUENCE_READ
        assert resolve_consequence("computer_action", {"action": "click"}).consequence == CONSEQUENCE_WRITE_LOCAL
        # 浏览器自动化：只读观察是 read；click/type 与本机写入同档（用户默认授权）
        assert resolve_consequence("browser_action", {"action": "snapshot"}).consequence == CONSEQUENCE_READ
        assert resolve_consequence("browser_action", {"action": "navigate"}).consequence == CONSEQUENCE_READ
        assert resolve_consequence("browser_action", {"action": "type"}).consequence == CONSEQUENCE_WRITE_LOCAL

    def test_unknown_tool_stays_unknown(self):
        assert resolve_consequence("weird_tool").consequence == CONSEQUENCE_UNKNOWN

    def test_irreversible_delete_marked(self):
        assert resolve_consequence("purge_recycle_bin_item").reversible is False

    def test_extract_content_prefers_known_fields(self):
        assert "hello" in extract_content({"content": "hello", "title": "world"})


class TestReviewRules:
    def test_dangerous_tool_is_denied(self):
        decision = _service().review("a", "format_disk", {})

        assert decision.action == ACTION_DENY
        assert decision.denied

    def test_always_confirm_tool_requires_confirmation(self):
        decision = _service().review("a", "platform_publish", {"content": "hi"})

        assert decision.action == ACTION_REQUIRE_CONFIRM
        assert "rule:always_confirm" in decision.rule_hits

    def test_unknown_consequence_fails_closed(self):
        decision = _service().review("a", "weird_tool", {})

        assert decision.action == ACTION_REQUIRE_CONFIRM
        assert "rule:unknown_consequence" in decision.rule_hits

    def test_money_always_confirm_even_when_granted(self):
        service = _service({CONSEQUENCE_MONEY: True})

        decision = service.review("a", "transfer_funds", {})

        assert decision.action == ACTION_REQUIRE_CONFIRM
        assert "rule:money_always_confirm" in decision.rule_hits

    def test_irreversible_delete_always_confirm(self):
        service = _service({CONSEQUENCE_DELETE: True})

        decision = service.review("a", "purge_recycle_bin_item", {})

        assert decision.action == ACTION_REQUIRE_CONFIRM
        # 该工具同时命中 always_confirm 与不可逆删除，任一保护规则生效即可
        assert {"rule:always_confirm", "rule:irreversible_delete"} & set(decision.rule_hits)

    def test_irreversible_delete_tool_not_in_always_confirm_still_blocks(self):
        service = _service({CONSEQUENCE_DELETE: True})

        decision = service.review("a", "execute_sql", {"sql": "drop table x"})

        assert decision.action == ACTION_REQUIRE_CONFIRM
        assert "rule:irreversible_delete" in decision.rule_hits

    def test_grant_denied_requires_confirmation(self):
        decision = _service().review("a", "send_email", {"content": "hi"})

        assert decision.action == ACTION_REQUIRE_CONFIRM
        assert "grant:denied:external_send" in decision.rule_hits

    def test_granted_local_write_auto_allows_when_admin_policy_allows(self):
        service = _service()
        service._admin_allows_auto = MagicMock(return_value=True)

        decision = service.review("a", "write_file", {"path": "a.txt"})

        assert decision.action == ACTION_AUTO_ALLOW
        assert decision.consequence == CONSEQUENCE_WRITE_LOCAL

    def test_no_admin_policy_does_not_block_granted_local_write(self):
        """未配置管理员免确认策略时，不再默认弹卡：以用户的后果授权为准。

        历史缺陷：规则 7 把「未命中管理员免确认策略」当成确认，导致用户已授权
        本机写入，主题切换/代码执行/电脑操作等良性工具仍反复弹卡。
        """
        service = _service()
        service._admin_allows_auto = MagicMock(return_value=False)

        decision = service.review("a", "write_file", {"path": "a.txt"})

        assert decision.action == ACTION_AUTO_ALLOW
        assert "rule:admin_policy_confirm" not in decision.rule_hits

    def test_browser_write_uses_local_write_grant(self):
        """浏览器 click/type 与其余本机写入同档：用户已授权时不再弹卡。"""
        decision = _service().review(
            "a", "browser_action", {"action": "type", "selector": "#email", "text": "a@b.com"}
        )

        assert decision.action == ACTION_AUTO_ALLOW
        assert decision.consequence == CONSEQUENCE_WRITE_LOCAL

    def test_external_content_high_risk_requires_confirmation(self):
        service = _service({CONSEQUENCE_EXTERNAL: True})
        service._admin_allows_auto = MagicMock(return_value=True)
        service._review_content = MagicMock(
            return_value=ContentVerdict(risk="high", categories=["承诺"], reason="含收益承诺")
        )

        decision = service.review(
            "a", "send_email", {"content": "保证月入过万"},
            user_query="帮我回复客户",
        )

        assert decision.action == ACTION_REQUIRE_CONFIRM
        assert decision.model_verdict["risk"] == "high"

    def test_external_content_low_risk_auto_allows(self):
        service = _service({CONSEQUENCE_EXTERNAL: True})
        service._admin_allows_auto = MagicMock(return_value=True)
        service._review_content = MagicMock(
            return_value=ContentVerdict(risk="low", reason="正常回复")
        )

        decision = service.review("a", "send_email", {"content": "收到，谢谢"})

        assert decision.action == ACTION_AUTO_ALLOW

    def test_external_content_reviewer_unavailable_fails_closed(self):
        service = _service({CONSEQUENCE_EXTERNAL: True})
        service._admin_allows_auto = MagicMock(return_value=True)
        service._review_content = MagicMock(return_value=None)

        decision = service.review("a", "send_email", {"content": "收到"})

        assert decision.action == ACTION_REQUIRE_CONFIRM
        assert "model:unavailable" in decision.rule_hits

    def test_review_writes_audit(self):
        service = _service()
        service._admin_allows_auto = MagicMock(return_value=True)

        service.review("a", "write_file", {"path": "a.txt"}, conversation_id=None)

        service.create.assert_called_once()


class TestGrants:
    def test_defaults_when_no_setting_row(self):
        service = ActionReviewService.__new__(ActionReviewService)
        service.db = MagicMock()
        service.db.session.query.return_value.filter.return_value.first.return_value = None

        grants = service.get_grants("a")

        assert grants[CONSEQUENCE_READ] is True
        assert grants[CONSEQUENCE_WRITE_LOCAL] is True
        assert grants[CONSEQUENCE_EXTERNAL] is False
        assert grants[CONSEQUENCE_MONEY] is False
        assert grants[CONSEQUENCE_DELETE] is False
        assert grants["spend_money_locked"] is True

    def test_set_grants_rejects_non_boolean(self):
        service = ActionReviewService.__new__(ActionReviewService)
        service.db = MagicMock()

        with pytest.raises(ValueError):
            service.set_grants("a", {CONSEQUENCE_EXTERNAL: "yes"})

    def test_set_grants_updates_existing_row(self):
        service = ActionReviewService.__new__(ActionReviewService)
        service.db = MagicMock()
        row = SimpleNamespace(grant_external_send=False)
        service.db.session.query.return_value.filter.return_value.first.return_value = row
        service.update = MagicMock()
        service.get_grants = MagicMock(return_value={CONSEQUENCE_EXTERNAL: True})

        result = service.set_grants("a", {CONSEQUENCE_EXTERNAL: True})

        service.update.assert_called_once_with(row, grant_external_send=True)
        assert result[CONSEQUENCE_EXTERNAL] is True


class TestCacheability:
    def test_hard_rules_are_not_cached_within_turn(self):
        money = _service({CONSEQUENCE_MONEY: True}).review("a", "transfer_funds", {})
        sql = _service({CONSEQUENCE_DELETE: True}).review(
            "a", "execute_sql", {"sql": "drop table x"}
        )

        assert money.cacheable is False
        assert sql.cacheable is False

    def test_normal_confirmation_is_cacheable(self):
        service = _service()

        # 可回滚删除但用户尚未授权删除：仍确认，但确认后可轮内复用
        decision = service.review("a", "delete_resource", {"resource_id": "x"})

        assert decision.action == ACTION_REQUIRE_CONFIRM
        assert decision.cacheable is True


class TestUserApprovalSurface:
    def test_user_tool_grant_auto_allows_even_without_consequence_grant(self):
        service = _service()  # 后果授权全部关闭
        service._has_user_grant = MagicMock(return_value=True)

        decision = service.review("a", "write_file", {"path": "a.txt"})

        assert decision.action == ACTION_AUTO_ALLOW
        assert "grant:user_tool" in decision.rule_hits

    def test_user_tool_grant_does_not_skip_external_content_review(self):
        """「以后不再询问」不能绕过外发内容审查。"""
        service = _service()
        service._has_user_grant = MagicMock(return_value=True)
        service._review_content = MagicMock(
            return_value=ContentVerdict(risk="high", categories=["承诺"], reason="含收益承诺")
        )

        decision = service.review("a", "send_email", {"content": "保证月入过万"})

        assert decision.action == ACTION_REQUIRE_CONFIRM
        assert decision.model_verdict["risk"] == "high"

    def test_admin_force_confirm_beats_user_grant(self):
        service = _service()
        service._has_user_grant = MagicMock(return_value=True)
        service._admin_force_confirm = MagicMock(return_value=True)

        decision = service.review("a", "write_file", {"path": "a.txt"})

        assert decision.action == ACTION_REQUIRE_CONFIRM
        assert "rule:admin_force_confirm" in decision.rule_hits
        assert decision.grantable is False
        assert decision.cacheable is False

    def test_grantable_flags(self):
        service = _service()
        service._admin_force_confirm = MagicMock(return_value=False)

        assert service.is_grantable("write_file") is True
        assert service.is_grantable("send_email") is True
        assert service.is_grantable("transfer_funds") is False   # 资金
        assert service.is_grantable("purge_recycle_bin_item") is False  # always_confirm
        assert service.is_grantable("format_disk") is False      # 危险
        assert service.is_grantable("weird_tool") is False       # 未知后果
        assert service.is_grantable("browser_action") is True    # 浏览器写=可授权本机写入
        assert service.is_grantable("os_app_mover") is False     # 搬家 always confirm


def test_dangerous_container_command_keeps_confirmation_with_write_grant():
    """「本机写入」授权不能放行特权容器/宿主权限命令。"""
    service = _service({CONSEQUENCE_WRITE_LOCAL: True})

    decision = service.review(
        "a",
        "execute_code",
        {"command": "docker run --privileged -v /:/host alpine sh"},
    )

    assert decision.action == ACTION_REQUIRE_CONFIRM
    assert "rule:dangerous_container_command" in decision.rule_hits
    assert decision.grantable is False
