"""三端登录会话隔离的端到端回归（真实 DB + 真实 service）。

背景（2026-12-13 用户实测）：浏览器 /m 登录把桌面客户端挤下线。根因两层：
1) `_resolve_client_type` 把「UA 含 electron」一律判 desktop —— ZCode 等其它 Electron
   壳的内嵌浏览器被当成桌面客户端，与真实桌面端同池互顶；
2) 登录请求没带 `X-Device-Id`（前端只在有 token 时带 + 桌面 CORS 预检不允许该头），
   device_id 恒空 → 同一 client_type 内退化为「单会话」互相吊销。

本用例不 mock service：用真实账号分别以 desktop/web/mobile 三种身份登录，
断言三条会话同时有效、互不吊销；并验证「未绑定邮箱/手机时不触发二次验证」。

请求头通过 `internal.context.set_request_scope` 注入（与 Quart 路由中间件同一入口），
DB 与 current_app 由真实应用上下文提供——不依赖测试专用请求上下文。
"""
from __future__ import annotations

import base64
import os
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

from werkzeug.datastructures import MultiDict

from app.http.app import app as flask_app
from internal import context as runtime_context
from internal.extension.database_extension import db
from internal.model import Account, AccountSession
from internal.service.account_service import AccountService
from pkg.password.password import hash_password


def _hash_password(password: str) -> tuple[str, str]:
    salt = os.urandom(16)
    return (
        base64.b64encode(hash_password(password, salt)).decode(),
        base64.b64encode(salt).decode(),
    )


def _request_scope(headers: dict[str, str]):
    return SimpleNamespace(
        headers=dict(headers),
        remote_addr="10.9.9.9",
        method="POST",
        args={},
        json=None,
        form=MultiDict(),
        files=MultiDict(),
        cookies={},
    )


def _active_sessions(account_id) -> list[AccountSession]:
    now = datetime.now(UTC).replace(tzinfo=None)
    rows = (
        db.session.query(AccountSession)
        .filter(AccountSession.account_id == account_id)
        .all()
    )
    return [
        row
        for row in rows
        if row.revoked_at is None and (row.expires_at is None or row.expires_at >= now)
    ]


def test_three_client_types_keep_independent_sessions():
    username = f"authtest{uuid4().hex[:8]}"
    password = "AuthTest123"
    hashed, salt = _hash_password(password)
    account_id = uuid4()

    with flask_app.app_context():
        service = flask_app.injector.get(AccountService)
        service.create_account(
            id=account_id,
            name="authtest",
            username=username,
            email="",
            password=hashed,
            password_salt=salt,
            password_version=2,
            status="active",
        )

    try:
        identities = [
            ("desktop", "e2e-device-desktop", "yujianwo-desktop-dev/0.1.56 Electron/43"),
            ("web", "e2e-device-web", "Mozilla/5.0 (Windows NT 10.0) Chrome/130.0"),
            (
                "mobile",
                "e2e-device-mobile",
                "Mozilla/5.0 (Linux; Android 14; wv) Chrome/130 Mobile Safari/537.36",
            ),
        ]
        for client_type, device_id, user_agent in identities:
            runtime_context.set_request_scope(
                _request_scope(
                    {
                        "X-Client-Type": client_type,
                        "X-Device-Id": device_id,
                        "User-Agent": user_agent,
                    }
                )
            )
            try:
                with flask_app.app_context():
                    result = service.password_login(username, password)
            finally:
                runtime_context.clear_request_scope()

            # 账号未绑定已验证邮箱/手机 → 新设备挑战无通道可用，必须直接放行
            assert result.get("challenge_required") is not True
            assert result.get("access_token")

        with flask_app.app_context():
            db.session.expire_all()
            active = _active_sessions(account_id)
            assert {row.client_type for row in active} == {"desktop", "web", "mobile"}
            assert {row.device_id for row in active} == {
                "e2e-device-desktop",
                "e2e-device-web",
                "e2e-device-mobile",
            }
    finally:
        # 定向清理本用例数据（不动其它账号/会话）
        with flask_app.app_context():
            db.session.query(AccountSession).filter(
                AccountSession.account_id == account_id
            ).delete()
            db.session.query(Account).filter(Account.id == account_id).delete()
            db.session.commit()
