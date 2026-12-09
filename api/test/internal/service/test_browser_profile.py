"""云端浏览器持久登录态（P0，2026-12-10）。

## 为什么需要

`browser_automation_worker` 每次 `new_context()` 都是全新浏览器，登录态
一回收就丢。实测后果：用户在小红书/视频号后台扫码登录 → 10 分钟空闲回收 →
**再操作又要重新扫码**。

Manus 自己也在系统提示词里承认这个短板：
> "Suggest users to **temporarily take control of the browser** for sensitive
> operations when necessary"

本组测试锁定 P0 的三件事：
1. `storage_state` 按账号加密落库（Fernet），绝不跨账号共享
2. worker 能接收并应用 `storage_state`（新建 context 时注入一次）
3. 保存/清除的 action 契约（save_login / clear_login）

## 安全红线（必须测）

- 密文落库：DB 里不能出现 cookie 明文
- 账号隔离：A 的 profile 在 B 的查询里不可见
"""

from __future__ import annotations

import inspect
import json
import uuid

import pytest


SAMPLE_STATE = {
    "cookies": [
        {
            "name": "sessionid",
            "value": "SECRET-COOKIE-VALUE-12345",
            "domain": ".xiaohongshu.com",
            "path": "/",
            "expires": 4102444800,
            "httpOnly": True,
            "secure": True,
            "sameSite": "Lax",
        }
    ],
    "origins": [],
}


class TestBrowserProfileServiceEncryption:
    """登录态必须加密落库，且按账号严格隔离。"""

    def test_save_and_load_roundtrip(self):
        from internal.service.browser_profile_service import BrowserProfileService

        svc = BrowserProfileService()
        account_id = uuid.uuid4()
        try:
            assert svc.save(account_id, SAMPLE_STATE) is True
            loaded = svc.load(account_id)
            assert loaded is not None
            assert loaded["cookies"][0]["name"] == "sessionid"
            assert loaded["cookies"][0]["value"] == "SECRET-COOKIE-VALUE-12345"
        finally:
            svc.clear(account_id)

    def test_ciphertext_in_db_no_plaintext_cookie(self):
        """DB 里必须是密文：直接查 encrypted_state 不应包含 cookie 值。"""
        from sqlalchemy import text

        from internal.service.browser_profile_service import BrowserProfileService

        svc = BrowserProfileService()
        account_id = uuid.uuid4()
        try:
            svc.save(account_id, SAMPLE_STATE)
            row = svc.session.execute(
                text(
                    "SELECT encrypted_state FROM browser_profile "
                    "WHERE account_id = :aid"
                ),
                {"aid": str(account_id)},
            ).fetchone()
            assert row is not None, "记录未落库"
            cipher = str(row[0] or "")
            assert cipher, "密文为空"
            assert "SECRET-COOKIE-VALUE-12345" not in cipher, (
                "DB 里出现 cookie 明文——加密没生效"
            )
            assert "sessionid" not in cipher, "DB 里出现 cookie 名明文"
        finally:
            svc.clear(account_id)

    def test_account_isolation(self):
        """A 的 profile 在 B 的查询里必须不可见。"""
        from internal.service.browser_profile_service import BrowserProfileService

        svc = BrowserProfileService()
        a_id, b_id = uuid.uuid4(), uuid.uuid4()
        try:
            svc.save(a_id, SAMPLE_STATE)
            assert svc.load(a_id) is not None
            assert svc.load(b_id) is None, "B 账号读到了 A 的登录态——账号隔离失效"
            assert svc.status(b_id)["has_profile"] is False
        finally:
            svc.clear(a_id)
            svc.clear(b_id)

    def test_overwrite_updates_existing_row(self):
        """同一账号再次保存是覆盖（唯一索引），不产生第二行。"""
        from sqlalchemy import text

        from internal.service.browser_profile_service import BrowserProfileService

        svc = BrowserProfileService()
        account_id = uuid.uuid4()
        second = dict(SAMPLE_STATE)
        second["cookies"] = [{**SAMPLE_STATE["cookies"][0], "value": "NEW-VALUE"}]
        try:
            svc.save(account_id, SAMPLE_STATE)
            svc.save(account_id, second)
            count = svc.session.execute(
                text("SELECT count(*) FROM browser_profile WHERE account_id = :aid"),
                {"aid": str(account_id)},
            ).scalar()
            assert int(count) == 1, f"同一账号产生了 {count} 行"
            assert svc.load(account_id)["cookies"][0]["value"] == "NEW-VALUE"
        finally:
            svc.clear(account_id)

    def test_oversized_state_rejected(self):
        """超过 2MB 的 profile 拒绝保存（防异常堆积）。"""
        from internal.service.browser_profile_service import BrowserProfileService

        svc = BrowserProfileService()
        account_id = uuid.uuid4()
        huge = {
            "cookies": [
                {
                    "name": "x",
                    "value": "v" * (3 * 1024 * 1024),
                    "domain": ".example.com",
                    "path": "/",
                }
            ]
        }
        try:
            assert svc.save(account_id, huge) is False
            assert svc.load(account_id) is None
        finally:
            svc.clear(account_id)

    def test_status_does_not_leak_cookie(self):
        """status 只给概况，不给 cookie 内容。"""
        from internal.service.browser_profile_service import BrowserProfileService

        svc = BrowserProfileService()
        account_id = uuid.uuid4()
        try:
            svc.save(account_id, SAMPLE_STATE)
            status = svc.status(account_id)
            assert status["has_profile"] is True
            assert status["state_bytes"] > 0
            dumped = json.dumps(status)
            assert "SECRET-COOKIE-VALUE" not in dumped
        finally:
            svc.clear(account_id)

    def test_invalid_account_id_does_not_raise(self):
        """脏参数（非 UUID）不炸，按无记录处理。"""
        from internal.service.browser_profile_service import BrowserProfileService

        svc = BrowserProfileService()
        assert svc.load("not-a-uuid") is None
        assert svc.save("not-a-uuid", SAMPLE_STATE) is False
        assert svc.status("not-a-uuid")["has_profile"] is False


class TestWorkerAcceptsStorageState:
    """worker 必须能接收并应用 storage_state（新建 context 时注入一次）。"""

    def _source(self) -> str:
        from pathlib import Path

        path = (
            Path(__file__).resolve().parents[3]
            / "scripts"
            / "browser_automation_worker.py"
        )
        return path.read_text(encoding="utf-8")

    def test_new_context_applies_storage_state(self):
        source = self._source()
        assert 'context_kwargs["storage_state"] = storage_state' in source, (
            "worker 新建 context 时没有应用 storage_state —— 登录态注入失效"
        )

    def test_storage_state_only_injected_for_new_sessions(self):
        """已存在的会话不重复注入（否则每次请求都覆盖 context，登录态反而丢）。"""
        source = self._source()
        assert "if key not in self._sessions:" in source, (
            "worker 未判断「会话是否已存在」，会对已有会话重复注入"
        )

    def test_save_profile_action_exists(self):
        source = self._source()
        assert '"save_profile"' in source
        assert "storage_state()" in source, (
            "worker 未调用 Playwright 的 storage_state() 导出登录态"
        )


class TestBrowserActionProfileContract:
    """工具的 save_login / clear_login 契约。"""

    def _source(self) -> str:
        from pathlib import Path

        path = (
            Path(__file__).resolve().parents[3]
            / "internal"
            / "core"
            / "tools"
            / "builtin_tools"
            / "providers"
            / "browser_automation"
            / "browser_action.py"
        )
        return path.read_text(encoding="utf-8")

    def test_schema_declares_profile_actions(self):
        source = self._source()
        assert '"save_login"' in source and '"clear_login"' in source

    def test_profile_actions_bypass_page_actions(self):
        """save_login/clear_login 必须在普通页面动作之前分流，不进 payload 动作路径。"""
        source = self._source()
        assert '_handle_profile_action(action_name, session_key)' in source

    def test_injects_profile_state_before_worker_call(self):
        """普通动作前要注入登录态（否则 worker 拿到的是空 context）。"""
        source = self._source()
        assert "self._inject_profile_state(payload)" in source

    def test_inject_uses_requester_as_account(self):
        """账号来自 requester（工具装配时注入的 account_id），不信任模型传参。"""
        source = self._source()
        idx = source.find("def _inject_profile_state")
        assert idx > 0
        block = source[idx: idx + 600]
        assert "self.requester" in block, (
            "注入登录态时没用 self.requester 作为账号 —— 可能被模型伪造 account"
        )
