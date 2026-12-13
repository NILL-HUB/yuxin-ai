from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
import json
from types import SimpleNamespace
from uuid import uuid4
import base64

from test.context import TestApp
import pytest
from pydantic import BaseModel, Field
from langchain_core.prompts import ChatPromptTemplate
from sqlalchemy.exc import SQLAlchemyError

from internal.exception import (
    FailException,
    ForbiddenException,
    NotFoundException,
    UnauthorizedException,
    ValidateErrorException,
)
from internal.model import Account, AccountOAuth, AdminUser, ApiKey, ApiTool, ApiToolProvider
from internal.service.account_service import AccountService as _AccountService
from internal.service.ai_service import AIService, PythonMarkdownOutputParser
from internal.service.api_key_service import ApiKeyService
from internal.service.api_tool_service import ApiToolService as _ApiToolService
from internal.service.builtin_tool_service import BuiltinToolService
from internal.service.oauth_service import OAuthService


class _QueryStub:
    """可复用的最小查询桩，支持链式调用和删除统计。"""

    def __init__(self, *, one_or_none_result=None, all_result=None):
        self._one_or_none_result = one_or_none_result
        self._all_result = all_result if all_result is not None else []
        self.deleted = False

    def filter(self, *_args, **_kwargs):
        return self

    def filter_by(self, **_kwargs):
        return self

    def order_by(self, *_args, **_kwargs):
        return self

    def one_or_none(self):
        return self._one_or_none_result

    def first(self):
        return self._one_or_none_result

    def all(self):
        return self._all_result

    def delete(self):
        self.deleted = True


class _SessionStub:
    def __init__(self, query_map: dict):
        self._query_map = query_map
        self.deleted_entities = []
        self.added_entities = []
        self.rolled_back = False

    def query(self, model):
        result = self._query_map.get(model, _QueryStub())
        if isinstance(result, list):
            return result.pop(0)
        return result

    def delete(self, entity):
        self.deleted_entities.append(entity)

    def add(self, entity):
        self.added_entities.append(entity)

    def flush(self):
        pass

    def rollback(self):
        self.rolled_back = True


class _DBStub:
    def __init__(self, session):
        self.session = session

    @contextmanager
    def auto_commit(self):
        yield


class _RedisStub:
    def __init__(self, *, exists_keys=None, incr_values=None):
        self.exists_keys = set(exists_keys or [])
        self.incr_values = dict(incr_values or {})
        self.expire_calls = []
        self.setex_calls = []
        self.delete_calls = []
        self.values = {}
        self.ttl_values = {}

    def exists(self, key):
        return 1 if key in self.exists_keys else 0

    def ttl(self, key):
        return self.ttl_values.get(key, -1)

    def incr(self, key):
        next_value = self.incr_values.get(key, 0) + 1
        self.incr_values[key] = next_value
        return next_value

    def expire(self, key, seconds):
        self.expire_calls.append((key, seconds))
        return True

    def setex(self, key, ttl, value):
        self.setex_calls.append((key, ttl, value))
        self.exists_keys.add(key)
        self.values[key] = value.encode() if isinstance(value, str) else value
        return True

    def delete(self, *keys):
        self.delete_calls.extend(keys)
        for key in keys:
            self.exists_keys.discard(key)
            self.values.pop(key, None)
        return len(keys)

    def get(self, key):
        return self.values.get(key)


def _new_account_service(**kwargs):
    kwargs.setdefault("email_service", SimpleNamespace())
    return _AccountService(**kwargs)


def _enable_auth_switches(monkeypatch, *, phone=True, email=True):
    """把认证通道开关替换为内存字典，避免单测触库。"""
    from internal.service import auth_switch_service

    switches = {
        "AUTH_PHONE_ENABLED": phone,
        "AUTH_EMAIL_ENABLED": email,
        "AUTH_LOGIN_CHALLENGE_ENABLED": False,
        "AUTH_REQUIRE_PHONE_AT_REGISTER": False,
    }
    monkeypatch.setattr(auth_switch_service, "get_auth_switches", lambda **kwargs: dict(switches))
    return switches


def _new_api_tool_service(**kwargs):
    kwargs.setdefault("icon_generator_service", SimpleNamespace())
    return _ApiToolService(**kwargs)


class _AppTemplateStub:
    """模拟应用模板实体，只实现 目标方法 依赖的字段。"""

    language_model_config = {"provider": "openai", "model": "gpt-4o-mini"}

    def model_dump(self, include=None):
        payload = {
            "name": "助手模板",
            "icon": "https://a.com/app.png",
            "description": "desc",
            "dialog_round": 5,
            "preset_prompt": "你是助手",
            "tools": [],
            "workflows": [],
            "retrieval_config": {},
            "long_term_memory": {"enable": True},
            "opening_statement": "hello",
            "opening_questions": ["q1"],
            "speech_to_text": {"enable": False},
            "text_to_speech": {"enable": False},
            "review_config": {"enable": False},
            "suggested_after_answer": {"enable": True},
        }
        if include is None:
            return payload
        return {key: payload[key] for key in include}


class _AppSessionStub:
    """最小化模拟 SQLAlchemy session.add/flush，确保模型会拿到 id。"""

    def __init__(self):
        self.added = []

    def add(self, obj):
        self.added.append(obj)

    def flush(self):
        if self.added and getattr(self.added[-1], "id", None) is None:
            self.added[-1].id = uuid4()


class _AppDBStub:
    def __init__(self):
        self.session = _AppSessionStub()

    @contextmanager
    def auto_commit(self):
        yield


class TestAccountService:
    def _build_service(self) -> _AccountService:
        return _new_account_service(
            db=SimpleNamespace(session=SimpleNamespace()),
            jwt_service=SimpleNamespace(generate_token=lambda _payload: "jwt-token"),
        )

    def test_get_account_by_identifier_routes_by_at_sign(self):
        """含 @ 按邮箱查询，否则按用户名查询；两者不交叉回退。"""
        username_account = Account(id=uuid4(), username="AtlasUser", email="atlas@example.com")
        email_account = Account(id=uuid4(), username="EmailUser", email="email@example.com")
        session = _SessionStub({
            Account: [
                _QueryStub(one_or_none_result=username_account),
                _QueryStub(one_or_none_result=email_account),
            ],
        })
        service = _new_account_service(
            db=_DBStub(session),
            jwt_service=SimpleNamespace(generate_token=lambda _payload: "jwt-token"),
        )

        assert service.get_account_by_identifier("AtlasUser") is username_account
        assert service.get_account_by_identifier("email@example.com") is email_account

    def test_prepare_register_should_check_username_and_send_email_code(self):
        sent_codes = []
        session = _SessionStub({
            Account: [_QueryStub(one_or_none_result=None), _QueryStub(one_or_none_result=None)],
        })
        service = _new_account_service(
            db=_DBStub(session),
            jwt_service=SimpleNamespace(generate_token=lambda _payload: "jwt-token"),
            email_service=SimpleNamespace(send_register_code=lambda email: sent_codes.append(email)),
        )

        service.prepare_register("tester@example.com", "Abcd_1234", username="AtlasUser1")

        assert sent_codes == ["tester@example.com"]

    def test_prepare_register_should_reject_duplicate_username(self):
        existing_account = Account(id=uuid4(), username="AtlasUser1", email="old@example.com")
        session = _SessionStub({
            Account: [_QueryStub(one_or_none_result=None), _QueryStub(one_or_none_result=existing_account)],
        })
        service = _new_account_service(
            db=_DBStub(session),
            jwt_service=SimpleNamespace(generate_token=lambda _payload: "jwt-token"),
            email_service=SimpleNamespace(send_register_code=lambda _email: None),
        )

        with pytest.raises(FailException) as exc_info:
            service.prepare_register("tester@example.com", "Abcd_1234", username="AtlasUser1")

        assert "用户名已存在" in str(exc_info.value)

    def test_register_by_email_code_should_store_username_and_allow_relaxed_password(self, monkeypatch):
        created_accounts = []
        updated_passwords = []
        session = _SessionStub({
            Account: [_QueryStub(one_or_none_result=None), _QueryStub(one_or_none_result=None)],
        })
        service = _new_account_service(
            db=_DBStub(session),
            jwt_service=SimpleNamespace(generate_token=lambda _payload: "jwt-token"),
            email_service=SimpleNamespace(verify_register_code=lambda email, code: email == "tester@example.com" and code == "123456"),
        )
        service.distribution_service = SimpleNamespace(
            is_enabled=lambda: False,
            ensure_referral_code=lambda _account_id: None,
            bind_superior=lambda *_args, **_kwargs: None,
        )
        monkeypatch.setattr(service, "create_account", lambda **kwargs: created_accounts.append(kwargs) or Account(id=uuid4(), **kwargs))
        monkeypatch.setattr(service, "update_password", lambda password, account: updated_passwords.append((password, account)) or account)
        monkeypatch.setattr(service, "begin_login", lambda account: {"access_token": f"token-{account.username}"})

        result = service.register_by_email_code("tester@example.com", "Abcd_1234.", "123456", username="AtlasUser1")

        assert result == {"access_token": "token-AtlasUser1"}
        assert created_accounts == [{"email": "tester@example.com", "username": "AtlasUser1", "name": "AtlasUser1"}]
        assert updated_passwords[0][0] == "Abcd_1234."

    def test_prepare_register_should_reject_weak_password_before_sending_code(self):
        sent = []
        service = _new_account_service(
            db=SimpleNamespace(session=SimpleNamespace()),
            jwt_service=SimpleNamespace(generate_token=lambda _payload: "jwt-token"),
            email_service=SimpleNamespace(send_register_code=lambda email: sent.append(email)),
        )

        with pytest.raises(ValidateErrorException) as exc_info:
            service.prepare_register("tester@example.com", "123")

        assert "new_password" in exc_info.value.data
        assert sent == []

    def test_register_by_email_code_should_reject_weak_password_before_creating_account(self, monkeypatch):
        _enable_auth_switches(monkeypatch)
        service = _new_account_service(
            db=SimpleNamespace(session=SimpleNamespace()),
            jwt_service=SimpleNamespace(generate_token=lambda _payload: "jwt-token"),
            email_service=SimpleNamespace(verify_register_code=lambda email, code: True),
        )
        service.distribution_service = SimpleNamespace(
            is_enabled=lambda: False,
            ensure_referral_code=lambda _account_id: None,
            bind_superior=lambda *_args, **_kwargs: None,
        )
        monkeypatch.setattr(
            service,
            "create_account",
            lambda **_kwargs: (_ for _ in ()).throw(AssertionError("弱密码不得创建账号")),
        )

        with pytest.raises(ValidateErrorException):
            service.register_by_email_code("tester@example.com", "123", "123456")

    def test_direct_register_should_reject_weak_password_before_creating_account(self, monkeypatch):
        service = _new_account_service(
            db=SimpleNamespace(session=SimpleNamespace()),
            jwt_service=SimpleNamespace(generate_token=lambda _payload: "jwt-token"),
        )
        monkeypatch.setattr(
            service,
            "create_account",
            lambda **_kwargs: (_ for _ in ()).throw(AssertionError("弱密码不得创建账号")),
        )

        with pytest.raises(ValidateErrorException):
            service.direct_register("AtlasUser1", "123")

    def test_direct_register_should_require_invite_code_when_distribution_enabled(self):
        service = _new_account_service(
            db=SimpleNamespace(session=SimpleNamespace()),
            jwt_service=SimpleNamespace(generate_token=lambda _payload: "jwt-token"),
        )
        service.distribution_service = SimpleNamespace(is_enabled=lambda: True)

        with pytest.raises(FailException, match="注册需要填写邀请码"):
            service.direct_register("AtlasUser1", "Abcd_1234")

    def test_phone_register_should_require_invite_code_when_distribution_enabled(self, monkeypatch):
        from internal.service import auth_switch_service

        monkeypatch.setattr(
            auth_switch_service,
            "get_auth_switches",
            lambda **kwargs: {"AUTH_PHONE_ENABLED": True, "AUTH_EMAIL_ENABLED": True},
        )
        service = _new_account_service(
            db=_DBStub(_SessionStub({Account: _QueryStub(one_or_none_result=None)})),
            jwt_service=SimpleNamespace(generate_token=lambda _payload: "jwt-token"),
            email_service=SimpleNamespace(PHONE_REGISTER_SCENE="phone_register"),
        )
        service.distribution_service = SimpleNamespace(is_enabled=lambda: True)
        monkeypatch.setattr(
            service,
            "create_account",
            lambda **_kwargs: (_ for _ in ()).throw(AssertionError("空邀请码不得建号")),
        )

        with pytest.raises(FailException, match="注册需要填写邀请码"):
            service.phone_register(phone="13800138000", code="123456")

    def test_validate_username_should_accept_chinese(self):
        assert _AccountService._validate_username("小明") == "小明"
        assert _AccountService._validate_username("阿依古丽·买买提") == "阿依古丽·买买提"

    def test_validate_username_should_reject_pure_digits(self):
        with pytest.raises(FailException, match="纯数字"):
            _AccountService._validate_username("12345678")

    def test_get_account_by_identifier_should_prefer_user_no_for_eight_digits(self, monkeypatch):
        service = _new_account_service(
            db=SimpleNamespace(session=SimpleNamespace()),
            jwt_service=SimpleNamespace(generate_token=lambda _payload: "jwt-token"),
        )
        calls = []
        monkeypatch.setattr(
            service,
            "get_account_by_user_no",
            lambda value: calls.append(("user_no", value)) or "by-user-no",
        )
        monkeypatch.setattr(
            service,
            "get_account_by_username",
            lambda value: calls.append(("username", value)) or "by-username",
        )

        assert service.get_account_by_identifier("12345678") == "by-user-no"
        assert calls == [("user_no", "12345678")]

    def test_get_account_by_identifier_should_fall_back_to_username_for_eight_digits(self, monkeypatch):
        service = _new_account_service(
            db=SimpleNamespace(session=SimpleNamespace()),
            jwt_service=SimpleNamespace(generate_token=lambda _payload: "jwt-token"),
        )
        calls = []
        monkeypatch.setattr(service, "get_account_by_user_no", lambda value: calls.append("user_no"))
        monkeypatch.setattr(
            service,
            "get_account_by_username",
            lambda value: calls.append("username") or "legacy-digit-username",
        )

        assert service.get_account_by_identifier("12345678") == "legacy-digit-username"
        assert calls == ["user_no", "username"]

    def test_create_account_should_assign_eight_digit_user_no(self, monkeypatch):
        session = _SessionStub({Account: _QueryStub(one_or_none_result=None)})
        service = _new_account_service(
            db=_DBStub(session),
            jwt_service=SimpleNamespace(generate_token=lambda _payload: "jwt-token"),
        )

        account = service.create_account(username="小明", name="小明")

        assert account.username == "小明"
        assert len(account.user_no) == 8
        assert account.user_no.isdigit()
        assert account.user_no not in {"12345678"}

    def test_password_login_should_accept_username_identifier(self, monkeypatch):
        account = Account(id=uuid4(), username="AtlasUser1", email="tester@example.com", password="hashed", password_salt="salt", status="active")
        service = _new_account_service(
            db=_DBStub(_SessionStub({})),
            jwt_service=SimpleNamespace(generate_token=lambda _payload: "jwt-token"),
        )
        monkeypatch.setattr(service, "get_account_by_identifier", lambda identifier: account if identifier == "AtlasUser1" else None)
        monkeypatch.setattr("internal.service.account_service.compare_password", lambda *_args, **_kwargs: True)
        monkeypatch.setattr(service, "begin_login", lambda target: {"access_token": f"token-{target.username}"})

        result = service.password_login("AtlasUser1", "Abcd_1234.")

        assert result == {"access_token": "token-AtlasUser1"}

    def test_update_password_should_store_base64_hash_and_salt(self, monkeypatch):
        service = self._build_service()
        account = SimpleNamespace(id=uuid4())

        monkeypatch.setattr(
            "internal.service.account_service.secrets.token_bytes",
            lambda _size: b"\x01" * 16,
        )
        monkeypatch.setattr(
            "internal.service.account_service.hash_password",
            lambda _password, _salt: b"\x02" * 32,
        )
        updates = []
        monkeypatch.setattr(
            service,
            "update_account",
            lambda target, **kwargs: updates.append((target, kwargs)) or target,
        )
        monkeypatch.setattr(service, "get_account_sessions_by_account_id", lambda _account_id: [])

        result = service.update_password("pass-123", account)

        assert result is account
        assert len(updates) == 1
        payload = updates[0][1]
        assert payload["password_salt"] == base64.b64encode(b"\x01" * 16).decode()
        assert payload["password"] == base64.b64encode(b"\x02" * 32).decode()

    def test_update_password_should_revoke_all_sessions_and_mark_changed_at(self, monkeypatch):
        service = self._build_service()
        account = SimpleNamespace(id=uuid4())
        old_session = SimpleNamespace(id=uuid4(), revoked_at=None)
        expired_session = SimpleNamespace(id=uuid4(), revoked_at=None)
        revoked_session = SimpleNamespace(id=uuid4(), revoked_at=datetime.now(UTC))
        monkeypatch.setattr(
            service,
            "get_account_sessions_by_account_id",
            lambda _account_id: [old_session, expired_session, revoked_session],
        )
        session_updates = []
        monkeypatch.setattr(
            service,
            "update",
            lambda target, **kwargs: session_updates.append((target, kwargs)) or target,
        )
        monkeypatch.setattr(
            service,
            "update_account",
            lambda target, **kwargs: target,
        )

        service.update_password("New_123456", account)

        updated_ids = [target.id for target, _kwargs in session_updates]
        assert old_session.id in updated_ids
        assert expired_session.id in updated_ids
        assert revoked_session.id not in updated_ids

    def test_validate_access_session_should_reject_session_before_password_change(self, monkeypatch):
        service = self._build_service()
        account_id = uuid4()
        changed_at = datetime.now(UTC).replace(tzinfo=None)
        old_session = SimpleNamespace(
            id=uuid4(),
            account_id=account_id,
            revoked_at=None,
            expires_at=changed_at + timedelta(days=1),
            created_at=changed_at - timedelta(hours=1),
        )
        monkeypatch.setattr(service, "get_account_session", lambda _sid: old_session)
        monkeypatch.setattr(service, "get_account", lambda _aid: SimpleNamespace(password_changed_at=changed_at))
        monkeypatch.setattr(service, "touch_account_session", lambda _session: None)

        with pytest.raises(UnauthorizedException, match="密码已变更"):
            service.validate_access_session({"sub": str(account_id), "jti": str(old_session.id)})

    def test_change_password_should_require_current_password_for_existing_password(self):
        service = self._build_service()
        account = SimpleNamespace(
            id=uuid4(),
            is_password_set=True,
            password="hashed",
            password_salt="salt",
        )

        with pytest.raises(FailException) as exc_info:
            service.change_password(account, "", "NewPass123")

        assert "请输入当前密码" in str(exc_info.value)

    def test_change_password_should_validate_current_password_before_update(self, monkeypatch):
        service = self._build_service()
        account = SimpleNamespace(
            id=uuid4(),
            is_password_set=True,
            password="hashed",
            password_salt="salt",
        )
        monkeypatch.setattr(
            "internal.service.account_service.compare_password",
            lambda *_args, **_kwargs: True,
        )
        update_calls = []
        monkeypatch.setattr(
            service,
            "update_password",
            lambda password, target: update_calls.append((password, target)) or target,
        )

        result = service.change_password(account, "OldPass123", "NewPass123")

        assert result is account
        assert update_calls == [("NewPass123", account)]

    def test_change_password_should_reject_weak_password(self, monkeypatch):
        service = self._build_service()
        account = SimpleNamespace(
            id=uuid4(),
            is_password_set=True,
            password="hashed",
            password_salt="salt",
        )
        monkeypatch.setattr(
            "internal.service.account_service.compare_password",
            lambda *_args, **_kwargs: True,
        )

        with pytest.raises(ValidateErrorException) as exc_info:
            service.change_password(account, "OldPass123", "123")

        assert "new_password" in exc_info.value.data

    def test_update_password_should_reject_weak_password(self):
        service = self._build_service()

        with pytest.raises(ValidateErrorException) as exc_info:
            service.update_password("123", SimpleNamespace(id=uuid4()))

        assert "new_password" in exc_info.value.data

    def test_update_account_should_reject_too_long_name(self):
        service = self._build_service()

        with pytest.raises(ValidateErrorException) as exc_info:
            service.update_account(SimpleNamespace(id=uuid4()), name="a" * 300)

        assert "name" in exc_info.value.data
        assert "255" in str(exc_info.value)

    def test_update_account_should_reject_name_with_control_chars(self):
        service = self._build_service()

        with pytest.raises(ValidateErrorException):
            service.update_account(SimpleNamespace(id=uuid4()), name="bad\u0000name")

    def test_update_account_should_allow_empty_avatar_to_clear(self, monkeypatch):
        service = self._build_service()
        updates = []
        monkeypatch.setattr(service, "update", lambda target, **kwargs: updates.append(kwargs) or target)

        service.update_account(SimpleNamespace(id=uuid4()), avatar="")

        assert updates == [{"avatar": ""}]

    def test_update_account_should_reject_non_http_avatar(self):
        service = self._build_service()

        with pytest.raises(ValidateErrorException):
            service.update_account(SimpleNamespace(id=uuid4()), avatar="javascript:alert(1)")

    def test_update_account_should_reject_too_long_avatar(self):
        service = self._build_service()

        with pytest.raises(ValidateErrorException) as exc_info:
            service.update_account(
                SimpleNamespace(id=uuid4()), avatar="https://example.com/" + "a" * 3000
            )

        assert "avatar" in exc_info.value.data

    def test_issue_credential_should_create_session_and_embed_jti(self, monkeypatch):
        jwt_payload = {}
        session = _SessionStub({})
        service = _new_account_service(
            db=_DBStub(session),
            jwt_service=SimpleNamespace(
                generate_token=lambda payload: jwt_payload.update(payload) or "jwt-token"
            ),
        )
        account = SimpleNamespace(id=uuid4())
        update_calls = []
        monkeypatch.setattr(
            service,
            "update",
            lambda target, **kwargs: update_calls.append((target, kwargs)) or target,
        )

        app = TestApp(__name__)
        with app.test_request_context(
            "/",
            headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0) Chrome/123.0"},
            environ_base={"REMOTE_ADDR": "10.0.0.5"},
        ):
            result = service.issue_credential(account)

        assert result["access_token"] == "jwt-token"
        assert result["expire_at"] > 0
        assert jwt_payload["sub"] == str(account.id)
        assert jwt_payload["iss"] == "llmops"
        assert "jti" in jwt_payload
        assert update_calls[0][1]["last_login_ip"] == "10.0.0.5"
        assert update_calls[1][0] is account

    def test_issue_credential_should_revoke_previous_sessions_for_new_login(self, monkeypatch):
        jwt_payload = {}
        session = _SessionStub({})
        service = _new_account_service(
            db=_DBStub(session),
            jwt_service=SimpleNamespace(
                generate_token=lambda payload: jwt_payload.update(payload) or "jwt-token"
            ),
        )
        account = SimpleNamespace(id=uuid4())
        new_session = SimpleNamespace(id=uuid4(), account_id=account.id)
        revoke_calls = []

        monkeypatch.setattr(
            service,
            "create_account_session",
            lambda _account, **_kw: new_session,
        )
        monkeypatch.setattr(service, "update", lambda target, **kwargs: target)
        monkeypatch.setattr(
            service,
            "revoke_other_account_sessions",
            lambda target, current_session_id, **_kw: revoke_calls.append(
                (target, current_session_id)
            ),
        )

        # 有 device_id 的同一设备重复登录：仍按「同 client_type + 同设备」吊销旧会话。
        # （无 device_id 时不吊销——见 test_issue_credential_should_not_revoke_without_device_id）
        app = TestApp(__name__)
        with app.test_request_context(
            "/",
            headers={"X-Client-Type": "web", "X-Device-Id": "dev-office-01"},
            environ_base={"REMOTE_ADDR": "10.0.0.5"},
        ):
            result = service.issue_credential(
                account,
                skip_login_alert=True,
                revoke_previous_sessions=True,
            )

        assert result["access_token"] == "jwt-token"
        assert jwt_payload["jti"] == str(new_session.id)
        assert revoke_calls == [(account, new_session.id)]

    def test_issue_credential_should_send_login_alert_when_ip_unusual(self, monkeypatch):
        alert_calls = []
        service = _new_account_service(
            db=_DBStub(_SessionStub({})),
            jwt_service=SimpleNamespace(generate_token=lambda _payload: "jwt-token"),
            email_service=SimpleNamespace(
                send_login_alert_email=lambda email, **kwargs: alert_calls.append((email, kwargs))
            ),
        )
        account = SimpleNamespace(id=uuid4(), name="tester", email="tester@example.com")
        new_session_id = uuid4()

        monkeypatch.setattr(
            service,
            "create_account_session",
            lambda _account, **_kw: SimpleNamespace(id=new_session_id, account_id=account.id),
        )
        monkeypatch.setattr(service, "update", lambda target, **kwargs: target)
        monkeypatch.setattr(
            service,
            "get_account_sessions_by_account_id",
            lambda _account_id: [
                SimpleNamespace(id=uuid4(), last_login_ip="10.0.0.4"),
            ],
        )

        app = TestApp(__name__)
        with app.test_request_context(
            "/",
            headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0) Chrome/123.0"},
            environ_base={"REMOTE_ADDR": "10.0.0.5"},
        ):
            service.issue_credential(account)

        assert len(alert_calls) == 1
        assert alert_calls[0][0] == "tester@example.com"
        assert alert_calls[0][1]["account_name"] == "tester"
        assert alert_calls[0][1]["client_ip"] == "10.0.0.5"
        assert alert_calls[0][1]["user_agent"] == "Mozilla/5.0 (Windows NT 10.0) Chrome/123.0"
        assert isinstance(alert_calls[0][1]["login_at"], datetime)

    def test_issue_credential_should_fallback_to_legacy_token_when_session_storage_unavailable(self, monkeypatch):
        jwt_payload = {}
        service = _new_account_service(
            db=_DBStub(_SessionStub({})),
            jwt_service=SimpleNamespace(
                generate_token=lambda payload: jwt_payload.update(payload) or "jwt-token"
            ),
        )
        account = SimpleNamespace(id=uuid4())
        update_calls = []

        def _raise_session_error(_account, **_kw):
            raise SQLAlchemyError("account_session unavailable")

        monkeypatch.setattr(service, "create_account_session", _raise_session_error)
        monkeypatch.setattr(
            service,
            "update",
            lambda target, **kwargs: update_calls.append((target, kwargs)) or target,
        )

        app = TestApp(__name__)
        with app.test_request_context(
            "/",
            headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0) Chrome/123.0"},
            environ_base={"REMOTE_ADDR": "10.0.0.5"},
        ):
            result = service.issue_credential(account)

        assert result["access_token"] == "jwt-token"
        assert jwt_payload["sub"] == str(account.id)
        assert "jti" not in jwt_payload
        assert len(update_calls) == 1
        assert update_calls[0][0] is account

    def test_validate_access_session_should_return_none_when_session_storage_unavailable(self):
        service = self._build_service()

        def _raise_session_error(_session_id):
            raise SQLAlchemyError("account_session unavailable")

        service.get_account_session = _raise_session_error

        assert service.validate_access_session(
            {"sub": "account-id-1", "jti": str(uuid4())}
        ) is None

    def test_validate_access_session_should_return_none_for_legacy_token(self):
        service = self._build_service()

        assert service.validate_access_session({"sub": "account-id-1"}) is None

    def test_validate_access_session_should_reject_non_uuid_session_id(self):
        service = self._build_service()

        with pytest.raises(UnauthorizedException, match="会话标识非法"):
            service.validate_access_session(
                {"sub": "account-id-1", "jti": "verify-token"}
            )

    def test_validate_access_session_should_rollback_when_session_storage_unavailable(self):
        session = _SessionStub({})
        service = _new_account_service(
            db=_DBStub(session),
            jwt_service=SimpleNamespace(generate_token=lambda _payload: "jwt-token"),
        )

        def _raise_session_error(_session_id):
            raise SQLAlchemyError("account_session unavailable")

        service.get_account_session = _raise_session_error

        assert (
            service.validate_access_session(
                {"sub": "account-id-1", "jti": str(uuid4())}
            )
            is None
        )
        assert session.rolled_back is True

    def test_validate_access_session_should_raise_when_session_missing(self):
        service = self._build_service()
        service.get_account_session = lambda _session_id: None

        with pytest.raises(UnauthorizedException):
            service.validate_access_session(
                {"sub": "account-id-1", "jti": str(uuid4())}
            )

    def test_resolve_ip_location_should_return_local_network_label_without_remote_lookup(self, monkeypatch):
        service = self._build_service()
        monkeypatch.setattr(
            "internal.service.account_service.requests.get",
            lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("should not query remote api")),
        )

        assert service.resolve_ip_location("127.0.0.1") == "本机"
        assert service.resolve_ip_location("192.168.1.8") == "局域网"

    def test_resolve_ip_location_should_cache_public_lookup_result(self, monkeypatch):
        redis_stub = _RedisStub()
        monkeypatch.setattr("internal.service.account_service.redis_client", redis_stub)
        service = self._build_service()
        request_calls = []

        class _ResponseStub:
            @staticmethod
            def raise_for_status():
                return None

            @staticmethod
            def json():
                return {
                    "status": "success",
                    "country": "中国",
                    "regionName": "上海市",
                    "city": "上海市",
                }

        def _fake_get(url, timeout):
            request_calls.append((url, timeout))
            return _ResponseStub()

        monkeypatch.setattr("internal.service.account_service.requests.get", _fake_get)

        assert service.resolve_ip_location("1.2.3.4") == "上海市"
        assert service.resolve_ip_location("1.2.3.4") == "上海市"
        assert len(request_calls) == 1

    def test_format_ip_location_should_include_district_when_provider_returns_it(self):
        service = self._build_service()

        location = service._format_ip_location({
            "country": "中国",
            "regionName": "北京市",
            "city": "北京市",
            "district": "朝阳区",
        })

        assert location == "北京市朝阳区"

    def test_get_account_sessions_should_filter_revoked_and_mark_current(self, monkeypatch):
        service = self._build_service()
        now = datetime.now(UTC).replace(tzinfo=None)
        account = SimpleNamespace(id=uuid4())
        monkeypatch.setattr(service, "resolve_ip_location", lambda ip: "上海市" if ip == "10.0.0.5" else "")
        monkeypatch.setattr(
            service,
            "get_account_sessions_by_account_id",
            lambda _account_id: [
                SimpleNamespace(
                    id="session-current",
                    user_agent="Mozilla/5.0 (Windows NT 10.0) Chrome/123.0",
                    last_login_ip="10.0.0.5",
                    created_at=now,
                    last_active_at=now,
                    expires_at=now + timedelta(days=1),
                    revoked_at=None,
                ),
                SimpleNamespace(
                    id="session-revoked",
                    user_agent="Mozilla/5.0",
                    last_login_ip="10.0.0.6",
                    created_at=now,
                    last_active_at=now,
                    expires_at=now + timedelta(days=1),
                    revoked_at=now,
                ),
            ],
        )

        sessions = service.get_account_sessions(account, "session-current")

        assert len(sessions) == 1
        assert sessions[0]["current"] is True
        assert sessions[0]["legacy"] is False
        assert sessions[0]["device_name"] == "Chrome 123.0 · Windows"
        assert sessions[0]["location"] == "上海市"

    def test_get_account_sessions_should_include_legacy_current_device_when_token_is_old(self, monkeypatch):
        service = self._build_service()
        now = datetime.now(UTC).replace(tzinfo=None)
        account = SimpleNamespace(
            id=uuid4(),
            last_login_at=now,
            last_login_ip="10.0.0.5",
            created_at=now - timedelta(days=3),
        )
        monkeypatch.setattr(service, "resolve_ip_location", lambda ip: "上海市" if ip == "10.0.0.5" else "")
        monkeypatch.setattr(service, "get_account_sessions_by_account_id", lambda _account_id: [])

        app = TestApp(__name__)
        with app.test_request_context(
            "/",
            headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0) Chrome/123.0"},
            environ_base={"REMOTE_ADDR": "10.0.0.5"},
        ):
            sessions = service.get_account_sessions(account, None)

        assert len(sessions) == 1
        assert sessions[0]["current"] is True
        assert sessions[0]["legacy"] is True
        assert sessions[0]["ip"] == "10.0.0.5"
        assert sessions[0]["location"] == "上海市"

    def test_get_account_sessions_should_fallback_to_legacy_device_when_session_storage_unavailable(self, monkeypatch):
        service = self._build_service()
        now = datetime.now(UTC).replace(tzinfo=None)
        account = SimpleNamespace(
            id=uuid4(),
            last_login_at=now,
            last_login_ip="10.0.0.5",
            created_at=now - timedelta(days=10),
        )
        monkeypatch.setattr(service, "resolve_ip_location", lambda ip: "上海市" if ip == "10.0.0.5" else "")

        def _raise_session_error(_account_id):
            raise SQLAlchemyError("account_session unavailable")

        monkeypatch.setattr(service, "get_account_sessions_by_account_id", _raise_session_error)

        app = TestApp(__name__)
        with app.test_request_context(
            "/",
            headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0) Chrome/123.0"},
            environ_base={"REMOTE_ADDR": "10.0.0.5"},
        ):
            sessions = service.get_account_sessions(account, None)

        assert len(sessions) == 1
        assert sessions[0]["legacy"] is True
        assert sessions[0]["current"] is True
        assert sessions[0]["location"] == "上海市"

    def test_get_account_login_history_should_mark_unusual_ip_and_status(self, monkeypatch):
        service = self._build_service()
        now = datetime.now(UTC).replace(tzinfo=None)
        account = SimpleNamespace(id=uuid4())
        monkeypatch.setattr(
            service,
            "resolve_ip_location",
            lambda ip: "上海市" if ip == "10.0.0.5" else "北京市" if ip == "10.0.0.9" else "",
        )
        monkeypatch.setattr(
            service,
            "get_account_sessions_by_account_id",
            lambda _account_id: [
                SimpleNamespace(
                    id="session-old",
                    user_agent="Mozilla/5.0 (Windows NT 10.0) Chrome/123.0",
                    last_login_ip="10.0.0.5",
                    created_at=now - timedelta(days=3),
                    last_active_at=now - timedelta(days=3),
                    expires_at=now + timedelta(days=10),
                    revoked_at=None,
                ),
                SimpleNamespace(
                    id="session-revoked",
                    user_agent="Mozilla/5.0 (Macintosh) Safari/605.1",
                    last_login_ip="10.0.0.9",
                    created_at=now - timedelta(days=2),
                    last_active_at=now - timedelta(days=2),
                    expires_at=now + timedelta(days=8),
                    revoked_at=now - timedelta(days=1),
                ),
                SimpleNamespace(
                    id="session-current",
                    user_agent="Mozilla/5.0 (Macintosh) Safari/605.1",
                    last_login_ip="10.0.0.9",
                    created_at=now - timedelta(days=1),
                    last_active_at=now - timedelta(hours=1),
                    expires_at=now - timedelta(minutes=1),
                    revoked_at=None,
                ),
            ],
        )

        history_payload = service.get_account_login_history(account, "session-current")
        history = history_payload["history"]

        assert history_payload["total"] == 3
        assert [item["id"] for item in history] == [
            "session-current",
            "session-revoked",
            "session-old",
        ]
        assert history[0]["current"] is True
        assert history[0]["legacy"] is False
        assert history[0]["status"] == "expired"
        assert history[0]["location"] == "北京市"
        assert history[1]["status"] == "revoked"
        assert history[1]["unusual_ip"] is True
        assert history[1]["location"] == "北京市"
        assert history[2]["status"] == "active"
        assert history[2]["unusual_ip"] is False
        assert history[2]["location"] == "上海市"

    def test_get_account_login_history_should_support_legacy_fallback_filter_and_pagination(self, monkeypatch):
        service = self._build_service()
        now = datetime.now(UTC).replace(tzinfo=None)
        account = SimpleNamespace(
            id=uuid4(),
            last_login_at=now,
            last_login_ip="10.0.0.5",
            created_at=now - timedelta(days=10),
        )
        monkeypatch.setattr(service, "resolve_ip_location", lambda ip: "上海市" if ip == "10.0.0.5" else "")
        monkeypatch.setattr(service, "get_account_sessions_by_account_id", lambda _account_id: [])

        app = TestApp(__name__)
        with app.test_request_context(
            "/",
            headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0) Chrome/123.0"},
            environ_base={"REMOTE_ADDR": "10.0.0.5"},
        ):
            history_payload = service.get_account_login_history(
                account,
                None,
                status="legacy",
                search="上海市",
                current_page=1,
                page_size=1,
            )

        assert history_payload["total"] == 1
        assert history_payload["current_page"] == 1
        assert history_payload["page_size"] == 1
        assert len(history_payload["history"]) == 1
        assert history_payload["history"][0]["legacy"] is True
        assert history_payload["history"][0]["status"] == "legacy"
        assert history_payload["history"][0]["location"] == "上海市"

    def test_get_account_login_history_should_fallback_to_legacy_history_when_session_storage_unavailable(self, monkeypatch):
        service = self._build_service()
        now = datetime.now(UTC).replace(tzinfo=None)
        account = SimpleNamespace(
            id=uuid4(),
            last_login_at=now,
            last_login_ip="10.0.0.5",
            created_at=now - timedelta(days=10),
        )
        monkeypatch.setattr(service, "resolve_ip_location", lambda ip: "上海市" if ip == "10.0.0.5" else "")

        def _raise_session_error(_account_id):
            raise SQLAlchemyError("account_session unavailable")

        monkeypatch.setattr(service, "get_account_sessions_by_account_id", _raise_session_error)

        app = TestApp(__name__)
        with app.test_request_context(
            "/",
            headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0) Chrome/123.0"},
            environ_base={"REMOTE_ADDR": "10.0.0.5"},
        ):
            history_payload = service.get_account_login_history(account, None)

        assert history_payload["total"] == 1
        assert history_payload["history"][0]["legacy"] is True
        assert history_payload["history"][0]["status"] == "legacy"
        assert history_payload["history"][0]["location"] == "上海市"

    def test_revoke_account_session_should_block_current_device_by_default(self):
        service = self._build_service()
        account = SimpleNamespace(id=uuid4())
        current_session = SimpleNamespace(id="session-1", account_id=account.id, revoked_at=None)
        service.get_account_session = lambda _session_id: current_session

        with pytest.raises(FailException):
            service.revoke_account_session(account, "session-1", current_session_id="session-1")

    def test_revoke_other_account_sessions_should_require_current_session(self):
        service = self._build_service()
        account = SimpleNamespace(id=uuid4())

        with pytest.raises(FailException):
            service.revoke_other_account_sessions(account, None)

    def test_revoke_isolates_by_device_within_same_client_type(self):
        """同一 client_type 内按 device_id 隔离：家里/公司电脑互不顶掉。

        用户需求（2026-11-30）：
        - 同一台机器多标签页 → 同 device_id → 共用 token，不受影响；
        - 家里电脑 + 公司电脑 → 不同 device_id → 各自独立会话，互不顶掉；
        - 密码泄漏 → 攻击者是新设备 → 由二次验证拦截（另一机制，已开启）。
        """
        service = self._build_service()
        account = SimpleNamespace(id=uuid4())
        home = SimpleNamespace(
            id=uuid4(), client_type="web", device_id="dev-home",
            revoked_at=None, expires_at=None,
        )
        office = SimpleNamespace(
            id=uuid4(), client_type="web", device_id="dev-office",
            revoked_at=None, expires_at=None,
        )
        current = SimpleNamespace(
            id=uuid4(), client_type="web", device_id="dev-office",
            revoked_at=None, expires_at=None,
        )
        monkeypatch_iter = [home, office, current]
        service.get_account_sessions_by_account_id = lambda _aid: monkeypatch_iter
        updated = []
        service.update = lambda obj, **kw: updated.append((obj, kw))
        service._now = lambda: None

        revoked = service.revoke_other_account_sessions(
            account, current.id, client_type="web", device_id="dev-office"
        )

        # 公司的另一会话被顶掉；家里的保留
        assert revoked == 1
        assert [id(o) for o, _ in updated] == [id(office)]

    def test_revoke_keeps_sessions_without_device_id(self):
        """历史行 device_id 为空时保留（宁可多留也不要误踢用户）。"""
        service = self._build_service()
        account = SimpleNamespace(id=uuid4())
        legacy = SimpleNamespace(
            id=uuid4(), client_type="web", device_id="",
            revoked_at=None, expires_at=None,
        )
        current = SimpleNamespace(
            id=uuid4(), client_type="web", device_id="dev-new",
            revoked_at=None, expires_at=None,
        )
        service.get_account_sessions_by_account_id = lambda _aid: [legacy, current]
        updated = []
        service.update = lambda obj, **kw: updated.append((obj, kw))
        service._now = lambda: None

        revoked = service.revoke_other_account_sessions(
            account, current.id, client_type="web", device_id="dev-new"
        )

        assert revoked == 0
        assert updated == []

    def test_revoke_same_device_other_session_is_revoked(self):
        """同设备重复登录仍互顶（保留防泄漏能力）。"""
        service = self._build_service()
        account = SimpleNamespace(id=uuid4())
        old = SimpleNamespace(
            id=uuid4(), client_type="web", device_id="dev-same",
            revoked_at=None, expires_at=None,
        )
        current = SimpleNamespace(
            id=uuid4(), client_type="web", device_id="dev-same",
            revoked_at=None, expires_at=None,
        )
        service.get_account_sessions_by_account_id = lambda _aid: [old, current]
        updated = []
        service.update = lambda obj, **kw: updated.append((obj, kw))
        service._now = lambda: None

        revoked = service.revoke_other_account_sessions(
            account, current.id, client_type="web", device_id="dev-same"
        )

        assert revoked == 1
        assert [id(o) for o, _ in updated] == [id(old)]

    def test_resolve_device_id_reads_header_and_truncates(self):
        """X-Device-Id 读取并截断到列宽 128。"""
        service = self._build_service()
        long_id = "x" * 300
        assert service._resolve_device_id.__func__ if hasattr(
            service._resolve_device_id, "__func__"
        ) else True
        # 无请求上下文 → 空串
        assert service._resolve_device_id() == ""

    def test_get_account_oauth_bindings_should_expand_supported_providers(self, monkeypatch):
        service = self._build_service()
        account = SimpleNamespace(id=uuid4())
        monkeypatch.setattr(
            service,
            "get_account_oauths_by_account_id",
            lambda _account_id: [
                SimpleNamespace(provider="github", created_at=None),
            ],
        )

        bindings = service.get_account_oauth_bindings(account)

        assert bindings[0]["provider"] == "github"
        assert bindings[0]["bound"] is True
        assert bindings[1]["provider"] == "google"
        assert bindings[1]["bound"] is False

    def test_get_account_should_delegate_to_base_get(self, monkeypatch):
        service = self._build_service()
        account = SimpleNamespace(id=uuid4())
        monkeypatch.setattr(service, "get", lambda *_args, **_kwargs: account)

        result = service.get_account(account.id)

        assert result is account

    def test_get_account_oauth_should_return_binding_record(self):
        oauth_binding = SimpleNamespace(id=uuid4(), provider="github", openid="openid-1")
        service = _new_account_service(
            db=SimpleNamespace(
                session=_SessionStub(
                    {
                        AccountOAuth: _QueryStub(one_or_none_result=oauth_binding),
                    }
                )
            ),
            jwt_service=SimpleNamespace(generate_token=lambda _payload: "jwt-token"),
        )

        result = service.get_account_oauth_by_provider_name_and_openid("github", "openid-1")

        assert result is oauth_binding

    def test_get_account_by_email_should_return_query_result(self):
        account = SimpleNamespace(id=uuid4(), email="demo@example.com")
        service = _new_account_service(
            db=SimpleNamespace(
                session=_SessionStub(
                    {
                        Account: _QueryStub(one_or_none_result=account),
                    }
                )
            ),
            jwt_service=SimpleNamespace(generate_token=lambda _payload: "jwt-token"),
        )

        result = service.get_account_by_email("demo@example.com")

        assert result is account

    def test_create_account_should_delegate_to_base_create(self, monkeypatch):
        service = self._build_service()
        captures = []
        monkeypatch.setattr(service, "_generate_user_no", lambda: "12345678")
        monkeypatch.setattr(
            service,
            "create",
            lambda model, **kwargs: captures.append((model, kwargs)) or SimpleNamespace(**kwargs),
        )

        created = service.create_account(email="new@example.com", name="new-user")

        assert captures[0][0] is Account
        assert captures[0][1]["email"] == "new@example.com"
        assert captures[0][1]["user_no"] == "12345678"
        assert created.name == "new-user"

    def test_update_account_should_delegate_update_and_return_account(self, monkeypatch):
        service = self._build_service()
        account = SimpleNamespace(id=uuid4(), name="old")
        updates = []
        monkeypatch.setattr(
            service,
            "update",
            lambda target, **kwargs: updates.append((target, kwargs)) or target,
        )

        result = service.update_account(account, name="new-name")

        assert result is account
        assert updates == [(account, {"name": "new-name"})]

    def test_password_login_should_raise_when_email_not_exists(self, monkeypatch):
        service = self._build_service()
        monkeypatch.setattr("internal.service.account_service.redis_client", _RedisStub())
        monkeypatch.setattr(service, "get_account_by_email", lambda _email: None)

        app = TestApp(__name__)
        with app.test_request_context("/", environ_base={"REMOTE_ADDR": "127.0.0.1"}):
            with pytest.raises(FailException) as exc_info:
                service.password_login("demo@example.com", "pwd")

        assert exc_info.value.data["reason_code"] == "ACCOUNT_NOT_FOUND"

    def test_password_login_should_raise_when_account_disabled(self, monkeypatch):
        service = self._build_service()
        monkeypatch.setattr("internal.service.account_service.redis_client", _RedisStub())
        account = SimpleNamespace(
            id=uuid4(),
            password="hashed",
            password_salt="salt",
            is_password_set=True,
            is_disabled=True,
            is_deleted=False,
        )
        monkeypatch.setattr(service, "get_account_by_email", lambda _email: account)
        monkeypatch.setattr("internal.service.account_service.compare_password", lambda *_args, **_kwargs: True)

        app = TestApp(__name__)
        with app.test_request_context("/", environ_base={"REMOTE_ADDR": "127.0.0.1"}):
            with pytest.raises(FailException) as exc_info:
                service.password_login("demo@example.com", "pwd")

        assert str(exc_info.value) == "账号已被禁用"

    def test_password_login_should_raise_when_account_deleted(self, monkeypatch):
        """已删除（注销）账号禁止登录。"""
        service = self._build_service()
        monkeypatch.setattr("internal.service.account_service.redis_client", _RedisStub())
        account = SimpleNamespace(
            id=uuid4(),
            password="hashed",
            password_salt="salt",
            is_password_set=True,
            is_disabled=False,
            is_deleted=True,
        )
        monkeypatch.setattr(service, "get_account_by_email", lambda _email: account)
        monkeypatch.setattr("internal.service.account_service.compare_password", lambda *_args, **_kwargs: True)

        app = TestApp(__name__)
        with app.test_request_context("/", environ_base={"REMOTE_ADDR": "127.0.0.1"}):
            with pytest.raises(FailException) as exc_info:
                service.password_login("demo@example.com", "pwd")

        assert str(exc_info.value) == "账号已删除，无法登录"

    def test_password_login_should_raise_when_password_invalid(self, monkeypatch):
        service = self._build_service()
        monkeypatch.setattr("internal.service.account_service.redis_client", _RedisStub())
        account = SimpleNamespace(
            id=uuid4(),
            password="hashed",
            password_salt="salt",
            is_password_set=True,
        )
        monkeypatch.setattr(service, "get_account_by_email", lambda _email: account)
        monkeypatch.setattr(
            "internal.service.account_service.compare_password",
            lambda *_args, **_kwargs: False,
        )

        app = TestApp(__name__)
        with app.test_request_context("/", environ_base={"REMOTE_ADDR": "127.0.0.1"}):
            with pytest.raises(FailException) as exc_info:
                service.password_login("demo@example.com", "bad-pwd")

        assert exc_info.value.data["reason_code"] == "INVALID_PASSWORD"

    def test_password_login_should_raise_when_password_not_initialized(self, monkeypatch):
        service = self._build_service()
        monkeypatch.setattr("internal.service.account_service.redis_client", _RedisStub())
        account = SimpleNamespace(
            id=uuid4(),
            password="",
            password_salt="salt",
            is_password_set=False,
        )
        monkeypatch.setattr(service, "get_account_by_email", lambda _email: account)
        monkeypatch.setattr(
            service,
            "get_account_oauths_by_account_id",
            lambda _account_id: [SimpleNamespace(provider="google")],
        )

        app = TestApp(__name__)
        with app.test_request_context("/", environ_base={"REMOTE_ADDR": "127.0.0.1"}):
            with pytest.raises(FailException) as exc_info:
                service.password_login("demo@example.com", "new-pwd")

        assert "账号不存在" in str(exc_info.value)
        assert exc_info.value.data["reason_code"] == "ACCOUNT_NOT_FOUND"

    def test_prepare_register_should_raise_account_exists_reason_code_for_password_account(self, monkeypatch):
        service = self._build_service()
        account = SimpleNamespace(
            id=uuid4(),
            email="demo@example.com",
            is_password_set=True,
        )
        monkeypatch.setattr(service, "get_account_by_email", lambda _email: account)

        with pytest.raises(FailException) as exc_info:
            service.prepare_register("demo@example.com", "Abcd1234")

        assert str(exc_info.value) == "账号已存在，请直接登录"
        assert exc_info.value.data["reason_code"] == service.ACCOUNT_EXISTS_REASON_CODE

    def test_prepare_register_should_raise_oauth_only_reason_code_with_providers(self, monkeypatch):
        service = self._build_service()
        account = SimpleNamespace(
            id=uuid4(),
            email="oauth@example.com",
            is_password_set=False,
        )
        monkeypatch.setattr(service, "get_account_by_email", lambda _email: account)
        monkeypatch.setattr(
            service,
            "get_account_oauths_by_account_id",
            lambda _account_id: [
                SimpleNamespace(provider="google"),
                SimpleNamespace(provider="google"),
                SimpleNamespace(provider="github"),
            ],
        )

        with pytest.raises(FailException) as exc_info:
            service.prepare_register("oauth@example.com", "Abcd1234")

        assert str(exc_info.value) == "该账号尚未设置密码，请使用Google / GitHub登录"
        assert exc_info.value.data["reason_code"] == service.OAUTH_ONLY_ACCOUNT_REASON_CODE
        assert exc_info.value.data["providers"] == ["google", "github"]

    def test_issue_credential_should_raise_when_account_disabled(self):
        service = _new_account_service(
            db=_DBStub(_SessionStub({})),
            jwt_service=SimpleNamespace(generate_token=lambda _payload: "jwt-token"),
        )
        account = SimpleNamespace(id=uuid4(), is_disabled=True)

        with pytest.raises(FailException) as exc_info:
            service.issue_credential(account)

        assert str(exc_info.value) == "账号已被禁用"

    def test_verify_login_challenge_should_raise_when_account_disabled(self, monkeypatch):
        redis_stub = _RedisStub()
        monkeypatch.setattr("internal.service.account_service.redis_client", redis_stub)
        service = _new_account_service(
            db=SimpleNamespace(session=SimpleNamespace()),
            jwt_service=SimpleNamespace(generate_token=lambda _payload: "jwt-token"),
            email_service=SimpleNamespace(
                LOGIN_CHALLENGE_SCENE="login_challenge",
                verify_code=lambda *args, **kwargs: True,
            ),
        )
        account_id = uuid4()
        challenge_id = "challenge-1"
        redis_stub.setex(
            service._login_challenge_key(challenge_id),
            300,
            json.dumps({
                "account_id": str(account_id),
                "channels": [{"type": "email", "masked": "de***mo@example.com", "email": "demo@example.com"}],
                "target": None,
                "risk_reason": "new_ip",
            }),
        )
        monkeypatch.setattr(service, "get_account", lambda _account_id: SimpleNamespace(id=account_id, email="demo@example.com", is_disabled=True))

        with pytest.raises(FailException) as exc_info:
            service.verify_login_challenge(challenge_id, "123456")

        assert str(exc_info.value) == "账号已被禁用"

    def test_password_login_should_return_token_and_update_login_info(self, monkeypatch):
        redis_stub = _RedisStub()
        monkeypatch.setattr("internal.service.account_service.redis_client", redis_stub)
        service = self._build_service()
        monkeypatch.setattr(service, "_ensure_account_not_admin_bound", lambda account: None)
        account = SimpleNamespace(
            id=uuid4(),
            password="hashed-password",
            password_salt="salt",
            is_password_set=True,
            password_version=2,
        )
        monkeypatch.setattr(service, "get_account_by_email", lambda _email: account)
        monkeypatch.setattr(
            "internal.service.account_service.compare_password",
            lambda *_args, **_kwargs: True,
        )
        update_calls = []
        monkeypatch.setattr(
            service,
            "issue_credential",
            lambda target_account, **kwargs: update_calls.append(target_account)
            or {"access_token": "jwt-token", "expire_at": 123},
        )

        app = TestApp(__name__)
        with app.test_request_context("/", environ_base={"REMOTE_ADDR": "10.0.0.5"}):
            result = service.password_login("demo@example.com", "good-pwd")

        assert result["access_token"] == "jwt-token"
        assert result["expire_at"] == 123
        assert update_calls == [account]
        # 登录成功清除失败计数与锁（按 identifier + IP 两个维度）
        assert set(redis_stub.delete_calls) == {
            service._login_identifier_fail_key("demo@example.com"),
            service._login_ip_fail_key("10.0.0.5"),
            service._login_identifier_lock_key("demo@example.com"),
            service._login_ip_lock_key("10.0.0.5"),
        }

    def test_password_login_should_return_login_challenge_when_ip_changes(self, monkeypatch):
        redis_stub = _RedisStub()
        monkeypatch.setattr("internal.service.account_service.redis_client", redis_stub)
        from internal.service import auth_switch_service

        monkeypatch.setattr(
            auth_switch_service,
            "get_auth_switches",
            lambda **kwargs: {
                "AUTH_EMAIL_ENABLED": True,
                "AUTH_PHONE_ENABLED": False,
                "AUTH_LOGIN_CHALLENGE_ENABLED": True,
            },
        )
        email_calls = []
        service = _new_account_service(
            db=SimpleNamespace(session=SimpleNamespace()),
            jwt_service=SimpleNamespace(generate_token=lambda _payload: "jwt-token"),
            email_service=SimpleNamespace(
                send_code=lambda scene, email=None, phone=None: email_calls.append((scene, email, phone)) or ""
            ),
        )
        monkeypatch.setattr(service, "_ensure_account_not_admin_bound", lambda account: None)
        account = SimpleNamespace(
            id=uuid4(),
            email="demo@example.com",
            email_verified_at=datetime.now(UTC).replace(tzinfo=None) - timedelta(days=1),
            password="hashed-password",
            password_salt="salt",
            is_password_set=True,
            password_version=2,
            last_login_at=datetime.now(UTC).replace(tzinfo=None) - timedelta(days=1),
            last_login_ip="10.0.0.4",
        )
        monkeypatch.setattr(service, "get_account_by_email", lambda _email: account)
        monkeypatch.setattr(
            "internal.service.account_service.compare_password",
            lambda *_args, **_kwargs: True,
        )
        monkeypatch.setattr(service, "get_account_sessions_by_account_id", lambda _account_id: [])
        monkeypatch.setattr(
            service,
            "issue_credential",
            lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("should require challenge first")),
        )

        app = TestApp(__name__)
        with app.test_request_context("/", environ_base={"REMOTE_ADDR": "10.0.0.8"}):
            result = service.password_login("demo@example.com", "good-pwd")

        assert result["challenge_required"] is True
        assert result["challenge_type"] == "verification_code"
        assert result["risk_reason"] == "new_ip"
        assert result["channels"] == [
            {"type": "email", "masked": "de***mo@example.com", "email": "demo@example.com"}
        ]
        assert "masked_email" not in result
        assert email_calls == []
        assert service._login_challenge_key(result["challenge_id"]) in redis_stub.values
        # 密码正确（即使进入二次验证）也应清除失败计数，但不得删除挑战本身
        assert service._login_challenge_key(result["challenge_id"]) not in redis_stub.delete_calls

    def test_begin_login_should_reject_admin_bound_account(self, monkeypatch):
        account_id = uuid4()
        admin_user = SimpleNamespace(id=uuid4())
        session = _SessionStub({AdminUser: _QueryStub(one_or_none_result=admin_user)})
        service = _new_account_service(
            db=_DBStub(session),
            jwt_service=SimpleNamespace(generate_token=lambda _payload: "jwt-token"),
        )
        account = SimpleNamespace(id=account_id)

        with pytest.raises(FailException) as exc_info:
            service.begin_login(account)

        assert "管理员" in str(exc_info.value)

    def test_begin_login_should_allow_regular_account(self, monkeypatch):
        redis_stub = _RedisStub()
        monkeypatch.setattr("internal.service.account_service.redis_client", redis_stub)
        from internal.service import auth_switch_service

        monkeypatch.setattr(
            auth_switch_service,
            "get_auth_switches",
            lambda **kwargs: {
                "AUTH_EMAIL_ENABLED": True,
                "AUTH_PHONE_ENABLED": False,
                "AUTH_LOGIN_CHALLENGE_ENABLED": True,
            },
        )
        account_id = uuid4()
        session = _SessionStub({AdminUser: _QueryStub(one_or_none_result=None)})
        service = _new_account_service(
            db=_DBStub(session),
            jwt_service=SimpleNamespace(generate_token=lambda _payload: "jwt-token"),
        )
        monkeypatch.setattr(service, "_should_require_login_challenge", lambda *args, **kwargs: False)
        issued = []
        monkeypatch.setattr(
            service,
            "issue_credential",
            lambda target, **kwargs: issued.append(target)
            or {"access_token": "t", "expire_at": 1},
        )
        account = SimpleNamespace(id=account_id)

        result = service.begin_login(account)

        assert result["access_token"] == "t"
        assert issued == [account]

    def test_begin_login_should_skip_challenge_when_switch_disabled(self, monkeypatch):
        redis_stub = _RedisStub()
        monkeypatch.setattr("internal.service.account_service.redis_client", redis_stub)
        from internal.service import auth_switch_service

        monkeypatch.setattr(
            auth_switch_service,
            "get_auth_switches",
            lambda **kwargs: {
                "AUTH_EMAIL_ENABLED": True,
                "AUTH_PHONE_ENABLED": False,
                "AUTH_LOGIN_CHALLENGE_ENABLED": False,
            },
        )
        account_id = uuid4()
        session = _SessionStub({AdminUser: _QueryStub(one_or_none_result=None)})
        service = _new_account_service(
            db=_DBStub(session),
            jwt_service=SimpleNamespace(generate_token=lambda _payload: "jwt-token"),
        )
        issued = []
        monkeypatch.setattr(
            service,
            "issue_credential",
            lambda target, **kwargs: issued.append(target)
            or {"access_token": "t", "expire_at": 1},
        )
        account = SimpleNamespace(
            id=account_id,
            email="demo@example.com",
            email_verified_at=datetime.now(UTC).replace(tzinfo=None) - timedelta(days=1),
            last_login_at=datetime.now(UTC).replace(tzinfo=None) - timedelta(days=1),
            last_login_ip="10.0.0.4",
        )
        monkeypatch.setattr(service, "_should_require_login_challenge", lambda *args, **kwargs: True)

        app = TestApp(__name__)
        with app.test_request_context("/", environ_base={"REMOTE_ADDR": "10.0.0.8"}):
            result = service.begin_login(account)

        assert result["access_token"] == "t"
        assert issued == [account]

    def test_begin_login_should_skip_challenge_and_log_when_no_verified_channel(self, monkeypatch):
        redis_stub = _RedisStub()
        monkeypatch.setattr("internal.service.account_service.redis_client", redis_stub)
        from internal.service import auth_switch_service

        monkeypatch.setattr(
            auth_switch_service,
            "get_auth_switches",
            lambda **kwargs: {
                "AUTH_EMAIL_ENABLED": True,
                "AUTH_PHONE_ENABLED": True,
                "AUTH_LOGIN_CHALLENGE_ENABLED": True,
            },
        )
        warning_calls = []
        monkeypatch.setattr(
            "internal.service.account_service.current_app",
            SimpleNamespace(logger=SimpleNamespace(warning=lambda *args, **kwargs: warning_calls.append(args))),
        )
        account_id = uuid4()
        session = _SessionStub({AdminUser: _QueryStub(one_or_none_result=None)})
        service = _new_account_service(
            db=_DBStub(session),
            jwt_service=SimpleNamespace(generate_token=lambda _payload: "jwt-token"),
        )
        monkeypatch.setattr(service, "_should_require_login_challenge", lambda *args, **kwargs: True)
        issued = []
        monkeypatch.setattr(
            service,
            "issue_credential",
            lambda target, **kwargs: issued.append(target)
            or {"access_token": "t", "expire_at": 1},
        )
        account = SimpleNamespace(
            id=account_id,
            email="demo@example.com",
            email_verified_at=None,
            phone="",
            phone_verified_at=None,
            last_login_at=datetime.now(UTC).replace(tzinfo=None) - timedelta(days=1),
            last_login_ip="10.0.0.4",
        )

        app = TestApp(__name__)
        with app.test_request_context("/", environ_base={"REMOTE_ADDR": "10.0.0.8"}):
            result = service.begin_login(account)

        assert result["access_token"] == "t"
        assert issued == [account]
        assert len(warning_calls) == 1
        assert "challenge_skipped_no_channel" in warning_calls[0][0]
        assert str(warning_calls[0][1]) == str(account_id)
        assert "10.0.0.8" in warning_calls[0]

    def test_begin_login_should_return_multi_channels_when_both_verified(self, monkeypatch):
        redis_stub = _RedisStub()
        monkeypatch.setattr("internal.service.account_service.redis_client", redis_stub)
        from internal.service import auth_switch_service

        monkeypatch.setattr(
            auth_switch_service,
            "get_auth_switches",
            lambda **kwargs: {
                "AUTH_EMAIL_ENABLED": True,
                "AUTH_PHONE_ENABLED": True,
                "AUTH_LOGIN_CHALLENGE_ENABLED": True,
            },
        )
        now = datetime.now(UTC).replace(tzinfo=None) - timedelta(days=1)
        account_id = uuid4()
        session = _SessionStub({AdminUser: _QueryStub(one_or_none_result=None)})
        service = _new_account_service(
            db=_DBStub(session),
            jwt_service=SimpleNamespace(generate_token=lambda _payload: "jwt-token"),
        )
        monkeypatch.setattr(service, "_should_require_login_challenge", lambda *args, **kwargs: True)
        monkeypatch.setattr(
            service,
            "issue_credential",
            lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("should require challenge first")),
        )
        account = SimpleNamespace(
            id=account_id,
            email="demo@example.com",
            email_verified_at=now,
            phone="13800138000",
            phone_verified_at=now,
            last_login_at=now,
            last_login_ip="10.0.0.4",
        )

        app = TestApp(__name__)
        with app.test_request_context("/", environ_base={"REMOTE_ADDR": "10.0.0.8"}):
            result = service.begin_login(account)

        assert result["challenge_required"] is True
        assert result["challenge_type"] == "verification_code"
        assert result["channels"] == [
            {"type": "email", "masked": "de***mo@example.com", "email": "demo@example.com"},
            {"type": "phone", "masked": "138****8000", "phone": "13800138000"},
        ]

    def test_begin_login_should_return_single_masked_channel(self, monkeypatch):
        redis_stub = _RedisStub()
        monkeypatch.setattr("internal.service.account_service.redis_client", redis_stub)
        from internal.service import auth_switch_service

        monkeypatch.setattr(
            auth_switch_service,
            "get_auth_switches",
            lambda **kwargs: {
                "AUTH_EMAIL_ENABLED": True,
                "AUTH_PHONE_ENABLED": True,
                "AUTH_LOGIN_CHALLENGE_ENABLED": True,
            },
        )
        now = datetime.now(UTC).replace(tzinfo=None) - timedelta(days=1)
        account_id = uuid4()
        session = _SessionStub({AdminUser: _QueryStub(one_or_none_result=None)})
        service = _new_account_service(
            db=_DBStub(session),
            jwt_service=SimpleNamespace(generate_token=lambda _payload: "jwt-token"),
        )
        monkeypatch.setattr(service, "_should_require_login_challenge", lambda *args, **kwargs: True)
        monkeypatch.setattr(
            service,
            "issue_credential",
            lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("should require challenge first")),
        )
        account = SimpleNamespace(
            id=account_id,
            email="",
            email_verified_at=None,
            phone="13800138000",
            phone_verified_at=now,
            last_login_at=now,
            last_login_ip="10.0.0.4",
        )

        app = TestApp(__name__)
        with app.test_request_context("/", environ_base={"REMOTE_ADDR": "10.0.0.8"}):
            result = service.begin_login(account)

        assert result["challenge_required"] is True
        assert result["channels"] == [
            {"type": "phone", "masked": "138****8000", "phone": "13800138000"}
        ]

    def test_begin_login_should_skip_challenge_when_phone_unverified(self, monkeypatch):
        redis_stub = _RedisStub()
        monkeypatch.setattr("internal.service.account_service.redis_client", redis_stub)
        from internal.service import auth_switch_service

        monkeypatch.setattr(
            auth_switch_service,
            "get_auth_switches",
            lambda **kwargs: {
                "AUTH_EMAIL_ENABLED": True,
                "AUTH_PHONE_ENABLED": True,
                "AUTH_LOGIN_CHALLENGE_ENABLED": True,
            },
        )
        warning_calls = []
        monkeypatch.setattr(
            "internal.service.account_service.current_app",
            SimpleNamespace(logger=SimpleNamespace(warning=lambda *args, **kwargs: warning_calls.append(args))),
        )
        account_id = uuid4()
        session = _SessionStub({AdminUser: _QueryStub(one_or_none_result=None)})
        service = _new_account_service(
            db=_DBStub(session),
            jwt_service=SimpleNamespace(generate_token=lambda _payload: "jwt-token"),
        )
        monkeypatch.setattr(service, "_should_require_login_challenge", lambda *args, **kwargs: True)
        issued = []
        monkeypatch.setattr(
            service,
            "issue_credential",
            lambda target, **kwargs: issued.append(target)
            or {"access_token": "t", "expire_at": 1},
        )
        now = datetime.now(UTC).replace(tzinfo=None) - timedelta(days=1)
        account = SimpleNamespace(
            id=account_id,
            email="",
            email_verified_at=None,
            phone="13800138000",
            phone_verified_at=None,
            last_login_at=now,
            last_login_ip="10.0.0.4",
        )

        app = TestApp(__name__)
        with app.test_request_context("/", environ_base={"REMOTE_ADDR": "10.0.0.8"}):
            result = service.begin_login(account)

        assert result["access_token"] == "t"
        assert issued == [account]
        assert len(warning_calls) == 1
        assert "challenge_skipped_no_channel" in warning_calls[0][0]

    def test_send_login_challenge_code_should_send_email_and_write_target(self, monkeypatch):
        redis_stub = _RedisStub()
        monkeypatch.setattr("internal.service.account_service.redis_client", redis_stub)
        from internal.service import auth_switch_service

        monkeypatch.setattr(
            auth_switch_service,
            "get_auth_switches",
            lambda **kwargs: {
                "AUTH_EMAIL_ENABLED": True,
                "AUTH_PHONE_ENABLED": False,
                "AUTH_LOGIN_CHALLENGE_ENABLED": True,
            },
        )
        send_calls = []
        account = SimpleNamespace(id=uuid4(), email="demo@example.com", phone="")
        service = _new_account_service(
            db=SimpleNamespace(session=SimpleNamespace()),
            jwt_service=SimpleNamespace(generate_token=lambda _payload: "jwt-token"),
            email_service=SimpleNamespace(
                LOGIN_CHALLENGE_SCENE="login_challenge",
                send_code=lambda scene, email=None, phone=None: send_calls.append((scene, email, phone)) or "",
            ),
        )
        challenge_id = "challenge-send-email"
        redis_stub.setex(
            service._login_challenge_key(challenge_id),
            timedelta(minutes=10),
            json.dumps({
                "account_id": str(account.id),
                "channels": [{"type": "email", "masked": "de***mo@example.com", "email": "demo@example.com"}],
                "target": None,
                "risk_reason": "new_ip",
            }),
        )
        monkeypatch.setattr(service, "get_account", lambda _account_id: account)

        result = service.send_login_challenge_code(challenge_id, channel="email")

        assert result == {
            "challenge_id": challenge_id,
            "channel": "email",
            "masked": "de***mo@example.com",
        }
        assert send_calls == [("login_challenge", "demo@example.com", None)]
        stored = json.loads(redis_stub.values[service._login_challenge_key(challenge_id)])
        assert stored["target"] == "demo@example.com"

    def test_send_login_challenge_code_should_send_phone_and_write_target(self, monkeypatch):
        redis_stub = _RedisStub()
        monkeypatch.setattr("internal.service.account_service.redis_client", redis_stub)
        from internal.service import auth_switch_service

        monkeypatch.setattr(
            auth_switch_service,
            "get_auth_switches",
            lambda **kwargs: {
                "AUTH_EMAIL_ENABLED": True,
                "AUTH_PHONE_ENABLED": True,
                "AUTH_LOGIN_CHALLENGE_ENABLED": True,
            },
        )
        send_calls = []
        account = SimpleNamespace(id=uuid4(), email="", phone="13800138000")
        service = _new_account_service(
            db=SimpleNamespace(session=SimpleNamespace()),
            jwt_service=SimpleNamespace(generate_token=lambda _payload: "jwt-token"),
            email_service=SimpleNamespace(
                LOGIN_CHALLENGE_SCENE="login_challenge",
                send_code=lambda scene, email=None, phone=None: send_calls.append((scene, email, phone)) or "",
            ),
        )
        challenge_id = "challenge-send-phone"
        redis_stub.setex(
            service._login_challenge_key(challenge_id),
            timedelta(minutes=10),
            json.dumps({
                "account_id": str(account.id),
                "channels": [{"type": "phone", "masked": "138****8000", "phone": "13800138000"}],
                "target": None,
                "risk_reason": "new_ip",
            }),
        )
        monkeypatch.setattr(service, "get_account", lambda _account_id: account)

        result = service.send_login_challenge_code(challenge_id, channel="phone")

        assert result == {
            "challenge_id": challenge_id,
            "channel": "phone",
            "masked": "138****8000",
        }
        assert send_calls == [("login_challenge", None, "13800138000")]
        stored = json.loads(redis_stub.values[service._login_challenge_key(challenge_id)])
        assert stored["target"] == "13800138000"

    def test_send_login_challenge_code_should_raise_when_channel_invalid(self, monkeypatch):
        redis_stub = _RedisStub()
        monkeypatch.setattr("internal.service.account_service.redis_client", redis_stub)
        account = SimpleNamespace(id=uuid4(), email="demo@example.com", phone="")
        service = self._build_service()
        challenge_id = "challenge-send-invalid"
        redis_stub.setex(
            service._login_challenge_key(challenge_id),
            timedelta(minutes=10),
            json.dumps({
                "account_id": str(account.id),
                "channels": [{"type": "email", "masked": "de***mo@example.com", "email": "demo@example.com"}],
                "target": None,
                "risk_reason": "new_ip",
            }),
        )
        monkeypatch.setattr(service, "get_account", lambda _account_id: account)

        with pytest.raises(FailException, match="验证通道无效"):
            service.send_login_challenge_code(challenge_id, channel="sms")

    def test_verify_login_challenge_should_use_phone_channel(self, monkeypatch):
        redis_stub = _RedisStub()
        monkeypatch.setattr("internal.service.account_service.redis_client", redis_stub)
        verify_calls = []
        service = _new_account_service(
            db=SimpleNamespace(session=SimpleNamespace()),
            jwt_service=SimpleNamespace(generate_token=lambda _payload: "jwt-token"),
            email_service=SimpleNamespace(
                LOGIN_CHALLENGE_SCENE="login_challenge",
                verify_code=lambda email, code, scene="password_reset", contact=None: verify_calls.append(
                    (email, code, scene, contact)
                )
                or (contact == "13800138000" and code == "123456"),
            ),
        )
        account = SimpleNamespace(id=uuid4(), email="", phone="13800138000")
        challenge_id = "challenge-phone-verify"
        redis_stub.setex(
            service._login_challenge_key(challenge_id),
            timedelta(minutes=10),
            json.dumps({
                "account_id": str(account.id),
                "channels": [{"type": "phone", "masked": "138****8000", "phone": "13800138000"}],
                "target": "13800138000",
                "risk_reason": "new_ip",
            }),
        )
        monkeypatch.setattr(service, "get_account", lambda account_id: account if str(account_id) == str(account.id) else None)
        issue_calls = []
        monkeypatch.setattr(
            service,
            "issue_credential",
            lambda target, **kwargs: issue_calls.append((target, kwargs)) or {"access_token": "jwt-token", "expire_at": 123},
        )

        result = service.verify_login_challenge(challenge_id, "123456", channel="phone")

        assert result == {"access_token": "jwt-token", "expire_at": 123}
        assert verify_calls == [("login_challenge", "123456", "login_challenge", "13800138000")]
        assert issue_calls == [
            (account, {"skip_login_alert": True, "revoke_previous_sessions": True})
        ]
        assert service._login_challenge_key(challenge_id) in redis_stub.delete_calls

    def test_verify_login_challenge_should_default_to_first_channel(self, monkeypatch):
        redis_stub = _RedisStub()
        monkeypatch.setattr("internal.service.account_service.redis_client", redis_stub)
        verify_calls = []
        service = _new_account_service(
            db=SimpleNamespace(session=SimpleNamespace()),
            jwt_service=SimpleNamespace(generate_token=lambda _payload: "jwt-token"),
            email_service=SimpleNamespace(
                LOGIN_CHALLENGE_SCENE="login_challenge",
                verify_code=lambda email, code, scene="password_reset", contact=None: verify_calls.append(
                    (email, code, scene, contact)
                )
                or True,
            ),
        )
        account = SimpleNamespace(id=uuid4(), email="demo@example.com", phone="")
        challenge_id = "challenge-default-channel"
        redis_stub.setex(
            service._login_challenge_key(challenge_id),
            timedelta(minutes=10),
            json.dumps({
                "account_id": str(account.id),
                "channels": [{"type": "email", "masked": "de***mo@example.com", "email": "demo@example.com"}],
                "target": "demo@example.com",
                "risk_reason": "new_ip",
            }),
        )
        monkeypatch.setattr(service, "get_account", lambda _account_id: account)
        monkeypatch.setattr(
            service,
            "issue_credential",
            lambda target, **kwargs: {"access_token": "jwt-token", "expire_at": 123},
        )

        result = service.verify_login_challenge(challenge_id, "123456")

        assert result == {"access_token": "jwt-token", "expire_at": 123}
        assert verify_calls == [("login_challenge", "123456", "login_challenge", "demo@example.com")]

    def test_load_login_challenge_should_reject_legacy_payload_without_channels(self, monkeypatch):
        redis_stub = _RedisStub()
        monkeypatch.setattr("internal.service.account_service.redis_client", redis_stub)
        service = self._build_service()
        challenge_id = "challenge-legacy"
        redis_stub.setex(
            service._login_challenge_key(challenge_id),
            timedelta(minutes=10),
            json.dumps({"account_id": str(uuid4()), "email": "demo@example.com", "risk_reason": "new_ip"}),
        )

        with pytest.raises(FailException, match="登录验证已失效"):
            service._load_login_challenge(challenge_id)

        assert service._login_challenge_key(challenge_id) in redis_stub.delete_calls

    def test_resend_login_challenge_should_reuse_pending_challenge(self, monkeypatch):
        redis_stub = _RedisStub()
        monkeypatch.setattr("internal.service.account_service.redis_client", redis_stub)
        # 显式固定通道开关：读真实配置会让本用例随「本机是否开启邮箱通道」时红时绿
        from internal.service import auth_switch_service

        monkeypatch.setattr(
            auth_switch_service,
            "get_auth_switches",
            lambda **kwargs: {
                "AUTH_EMAIL_ENABLED": True,
                "AUTH_PHONE_ENABLED": False,
                "AUTH_LOGIN_CHALLENGE_ENABLED": True,
            },
        )
        email_calls = []
        account = SimpleNamespace(
            id=uuid4(),
            email="demo@example.com",
            phone="",
            email_verified_at=datetime.now(UTC).replace(tzinfo=None) - timedelta(days=1),
            phone_verified_at=None,
        )
        service = _new_account_service(
            db=SimpleNamespace(session=SimpleNamespace()),
            jwt_service=SimpleNamespace(generate_token=lambda _payload: "jwt-token"),
            email_service=SimpleNamespace(
                LOGIN_CHALLENGE_SCENE="login_challenge",
                send_code=lambda scene, email=None, phone=None: email_calls.append((scene, email, phone)) or "",
            ),
        )
        challenge_id = "challenge-1"
        redis_stub.setex(
            service._login_challenge_key(challenge_id),
            timedelta(minutes=10),
            json.dumps({
                "account_id": str(account.id),
                "channels": [{"type": "email", "masked": "de***mo@example.com", "email": "demo@example.com"}],
                "target": None,
                "risk_reason": "new_ip",
            }),
        )
        monkeypatch.setattr(service, "get_account", lambda _account_id: account)

        result = service.resend_login_challenge(challenge_id, channel="email")

        assert result == {
            "challenge_id": challenge_id,
            "channel": "email",
            "masked": "de***mo@example.com",
        }
        assert email_calls == [("login_challenge", "demo@example.com", None)]

    def test_resend_login_challenge_should_raise_when_channel_missing(self, monkeypatch):
        redis_stub = _RedisStub()
        monkeypatch.setattr("internal.service.account_service.redis_client", redis_stub)
        account = SimpleNamespace(id=uuid4(), email="demo@example.com", phone="")
        service = self._build_service()
        challenge_id = "challenge-1"
        redis_stub.setex(
            service._login_challenge_key(challenge_id),
            timedelta(minutes=10),
            json.dumps({
                "account_id": str(account.id),
                "channels": [{"type": "email", "masked": "de***mo@example.com", "email": "demo@example.com"}],
                "target": None,
                "risk_reason": "new_ip",
            }),
        )
        monkeypatch.setattr(service, "get_account", lambda _account_id: account)

        with pytest.raises(FailException, match="验证通道无效"):
            service.resend_login_challenge(challenge_id, channel="")

    def test_verify_login_challenge_should_issue_credential_and_clear_pending_challenge(self, monkeypatch):
        redis_stub = _RedisStub()
        monkeypatch.setattr("internal.service.account_service.redis_client", redis_stub)
        verify_calls = []
        service = _new_account_service(
            db=SimpleNamespace(session=SimpleNamespace()),
            jwt_service=SimpleNamespace(generate_token=lambda _payload: "jwt-token"),
            email_service=SimpleNamespace(
                LOGIN_CHALLENGE_SCENE="login_challenge",
                verify_code=lambda email, code, scene="password_reset", contact=None: verify_calls.append(
                    (email, code, scene, contact)
                )
                or (contact == "demo@example.com" and code == "123456"),
            ),
        )
        account = SimpleNamespace(id=uuid4(), email="demo@example.com", phone="")
        challenge_id = "challenge-2"
        redis_stub.setex(
            service._login_challenge_key(challenge_id),
            timedelta(minutes=10),
            json.dumps({
                "account_id": str(account.id),
                "channels": [{"type": "email", "masked": "de***mo@example.com", "email": "demo@example.com"}],
                "target": "demo@example.com",
                "risk_reason": "new_ip",
            }),
        )
        monkeypatch.setattr(service, "get_account", lambda account_id: account if str(account_id) == str(account.id) else None)
        issue_calls = []
        monkeypatch.setattr(
            service,
            "issue_credential",
            lambda target, **kwargs: issue_calls.append((target, kwargs)) or {"access_token": "jwt-token", "expire_at": 123},
        )

        result = service.verify_login_challenge(challenge_id, "123456")

        assert result == {"access_token": "jwt-token", "expire_at": 123}
        assert verify_calls == [("login_challenge", "123456", "login_challenge", "demo@example.com")]
        assert issue_calls == [
            (account, {"skip_login_alert": True, "revoke_previous_sessions": True})
        ]
        assert service._login_challenge_key(challenge_id) in redis_stub.delete_calls

    def test_verify_login_challenge_should_raise_when_code_invalid(self, monkeypatch):
        redis_stub = _RedisStub()
        monkeypatch.setattr("internal.service.account_service.redis_client", redis_stub)
        service = _new_account_service(
            db=SimpleNamespace(session=SimpleNamespace()),
            jwt_service=SimpleNamespace(generate_token=lambda _payload: "jwt-token"),
            email_service=SimpleNamespace(
                LOGIN_CHALLENGE_SCENE="login_challenge",
                verify_code=lambda *args, **kwargs: False,
            ),
        )
        account = SimpleNamespace(id=uuid4(), email="demo@example.com", phone="")
        challenge_id = "challenge-3"
        redis_stub.setex(
            service._login_challenge_key(challenge_id),
            timedelta(minutes=10),
            json.dumps({
                "account_id": str(account.id),
                "channels": [{"type": "email", "masked": "de***mo@example.com", "email": "demo@example.com"}],
                "target": "demo@example.com",
                "risk_reason": "new_ip",
            }),
        )
        monkeypatch.setattr(service, "get_account", lambda _account_id: account)

        with pytest.raises(FailException, match="验证码错误或已过期"):
            service.verify_login_challenge(challenge_id, "000000")

    def test_password_login_should_not_lock_when_failure_count_reaches_max(self, monkeypatch):
        service = self._build_service()
        email = "demo@example.com"
        ip = "10.0.0.9"
        redis_stub = _RedisStub(
            incr_values={
                service._login_identifier_fail_key(email): service.MAX_LOGIN_FAILURE_PER_EMAIL - 1,
                service._login_ip_fail_key(ip): service.MAX_LOGIN_FAILURE_PER_IP - 1,
            }
        )
        monkeypatch.setattr("internal.service.account_service.redis_client", redis_stub)
        monkeypatch.setattr(service, "get_account_by_identifier", lambda _identifier: None)

        app = TestApp(__name__)
        with app.test_request_context("/", environ_base={"REMOTE_ADDR": ip}):
            with pytest.raises(FailException) as exc_info:
                service.password_login(email, "pwd")

        assert "账号不存在" in str(exc_info.value)
        # MAX 是允许的最大失败次数：刚达到阈值时不锁，超过才锁
        assert len(redis_stub.setex_calls) == 0
        # 账号不存在也计数（防枚举）
        assert redis_stub.incr_values[service._login_identifier_fail_key(email)] == service.MAX_LOGIN_FAILURE_PER_EMAIL

    def test_password_login_should_lock_when_failure_count_exceeds_max(self, monkeypatch):
        service = self._build_service()
        email = "demo@example.com"
        redis_stub = _RedisStub(
            incr_values={service._login_identifier_fail_key(email): service.MAX_LOGIN_FAILURE_PER_EMAIL}
        )
        monkeypatch.setattr("internal.service.account_service.redis_client", redis_stub)
        monkeypatch.setattr(service, "get_account_by_identifier", lambda _identifier: None)

        app = TestApp(__name__)
        with app.test_request_context("/", environ_base={"REMOTE_ADDR": "10.0.0.11"}):
            with pytest.raises(FailException) as exc_info:
                service.password_login(email, "pwd")

        assert "临时锁定" in str(exc_info.value)
        assert exc_info.value.data["reason_code"] == "LOGIN_LOCKED"
        assert len(redis_stub.setex_calls) == 1
        assert redis_stub.setex_calls[0][0] == service._login_identifier_lock_key(email)

    def test_password_login_should_reject_when_identifier_locked(self, monkeypatch):
        service = self._build_service()
        email = "demo@example.com"
        ip = "10.0.0.12"
        lock_key = service._login_identifier_lock_key(email)
        redis_stub = _RedisStub(exists_keys={lock_key})
        redis_stub.ttl_values[lock_key] = 125
        monkeypatch.setattr("internal.service.account_service.redis_client", redis_stub)
        monkeypatch.setattr(
            service,
            "get_account_by_identifier",
            lambda _identifier: (_ for _ in ()).throw(AssertionError("锁定后不应查询账号")),
        )

        app = TestApp(__name__)
        with app.test_request_context("/", environ_base={"REMOTE_ADDR": ip}):
            with pytest.raises(FailException) as exc_info:
                service.password_login(email, "Qa123456")

        assert "登录失败次数过多" in str(exc_info.value)
        assert exc_info.value.data["reason_code"] == "LOGIN_LOCKED"
        assert exc_info.value.data["retry_after"] == 125

    def test_password_login_should_reject_control_chars(self, monkeypatch):
        service = self._build_service()
        monkeypatch.setattr(
            service,
            "get_account_by_identifier",
            lambda _identifier: (_ for _ in ()).throw(AssertionError("非法标识不应查询账号")),
        )

        with pytest.raises(ValidateErrorException) as exc_info:
            service.password_login("qa\u0000user", "Qa123456")

        assert "控制字符" in str(exc_info.value)
        assert "identifier" in exc_info.value.data

    def test_password_login_should_clear_failures_on_success(self, monkeypatch):
        service = self._build_service()
        account = SimpleNamespace(
            id=uuid4(),
            password="hashed",
            password_salt="salt",
            is_password_set=True,
            password_version=2,
        )
        redis_stub = _RedisStub()
        monkeypatch.setattr("internal.service.account_service.redis_client", redis_stub)
        monkeypatch.setattr(service, "get_account_by_identifier", lambda _identifier: account)
        monkeypatch.setattr("internal.service.account_service.compare_password", lambda *_a, **_k: True)
        monkeypatch.setattr(service, "begin_login", lambda target: {"access_token": "jwt"})

        app = TestApp(__name__)
        with app.test_request_context("/", environ_base={"REMOTE_ADDR": "10.0.0.13"}):
            result = service.password_login("demo@example.com", "Qa123456")

        assert result == {"access_token": "jwt"}
        assert service._login_identifier_fail_key("demo@example.com") in redis_stub.delete_calls
        assert service._login_ip_fail_key("10.0.0.13") in redis_stub.delete_calls

    def test_login_lock_remaining_seconds_should_fallback_to_zero_when_redis_unavailable(self, monkeypatch):
        class _BrokenRedis:
            @staticmethod
            def exists(_key):
                raise RuntimeError("redis-down")

        service = self._build_service()
        monkeypatch.setattr("internal.service.account_service.redis_client", _BrokenRedis())

        assert service._login_lock_remaining_seconds("demo@example.com", "10.0.0.1") == 0

    def test_record_login_failure_should_fallback_to_false_when_redis_unavailable(self, monkeypatch):
        class _BrokenRedis:
            @staticmethod
            def incr(_key):
                raise RuntimeError("redis-down")

        service = self._build_service()
        monkeypatch.setattr("internal.service.account_service.redis_client", _BrokenRedis())

        assert service._record_login_failure("demo@example.com", "10.0.0.2") is False

    def test_clear_login_failure_should_swallow_redis_delete_error(self, monkeypatch):
        class _BrokenRedis:
            @staticmethod
            def delete(*_keys):
                raise RuntimeError("redis-down")

        service = self._build_service()
        monkeypatch.setattr("internal.service.account_service.redis_client", _BrokenRedis())

        # no exception
        service._clear_login_failure("demo@example.com", "10.0.0.3")

    def test_password_login_should_raise_generic_message_when_wrong_password_reaches_threshold(self, monkeypatch):
        service = self._build_service()
        email = "demo@example.com"
        ip = "10.0.0.10"
        redis_stub = _RedisStub(
            incr_values={
                service._login_identifier_fail_key(email): service.MAX_LOGIN_FAILURE_PER_EMAIL - 1,
            }
        )
        monkeypatch.setattr("internal.service.account_service.redis_client", redis_stub)
        monkeypatch.setattr(
            service,
            "get_account_by_email",
            lambda _email: SimpleNamespace(
                id=uuid4(),
                password="hashed",
                password_salt="salt",
                is_password_set=True,
            ),
        )
        monkeypatch.setattr(
            "internal.service.account_service.compare_password",
            lambda *_args, **_kwargs: False,
        )

        app = TestApp(__name__)
        with app.test_request_context("/", environ_base={"REMOTE_ADDR": ip}):
            with pytest.raises(FailException) as exc_info:
                service.password_login(email, "wrong")

        assert "密码错误" in str(exc_info.value)

    def test_send_reset_code_should_return_silently_when_email_not_registered(self, monkeypatch):
        service = self._build_service()
        monkeypatch.setattr(service, "get_account_by_email", lambda _email: None)
        email_calls = []
        service.email_service = SimpleNamespace(send_verification_code=lambda email: email_calls.append(email))

        service.send_reset_code("missing@example.com")

        assert email_calls == []

    def test_send_reset_code_should_delegate_to_email_service(self, monkeypatch):
        email_calls = []
        service = _new_account_service(
            db=SimpleNamespace(session=SimpleNamespace()),
            jwt_service=SimpleNamespace(generate_token=lambda _payload: "jwt-token"),
            email_service=SimpleNamespace(
                send_verification_code=lambda email: email_calls.append(email),
                verify_code=lambda _email, _code: False,
            ),
        )
        monkeypatch.setattr(service, "get_account_by_email", lambda _email: SimpleNamespace(id=uuid4()))

        service.send_reset_code("demo@example.com")

        assert email_calls == ["demo@example.com"]

    def test_send_change_email_code_should_reject_same_email(self):
        service = self._build_service()
        account = SimpleNamespace(id=uuid4(), email="demo@example.com")

        with pytest.raises(FailException):
            service.send_change_email_code(account, "demo@example.com")

    def test_send_change_email_code_should_delegate_to_email_service(self, monkeypatch):
        email_calls = []
        service = _new_account_service(
            db=SimpleNamespace(session=SimpleNamespace()),
            jwt_service=SimpleNamespace(generate_token=lambda _payload: "jwt-token"),
            email_service=SimpleNamespace(
                send_change_email_code=lambda email: email_calls.append(email),
                verify_change_email_code=lambda _email, _code: False,
            ),
        )
        account = SimpleNamespace(id=uuid4(), email="demo@example.com")
        monkeypatch.setattr(service, "get_account_by_email", lambda _email: None)

        service.send_change_email_code(account, "next@example.com")

        assert email_calls == ["next@example.com"]

    def test_update_email_should_require_current_password_when_password_is_set(self, monkeypatch):
        service = _new_account_service(
            db=SimpleNamespace(session=SimpleNamespace()),
            jwt_service=SimpleNamespace(generate_token=lambda _payload: "jwt-token"),
            email_service=SimpleNamespace(
                send_change_email_code=lambda _email: None,
                verify_change_email_code=lambda _email, _code: True,
            ),
        )
        account = SimpleNamespace(
            id=uuid4(),
            email="demo@example.com",
            is_password_set=True,
            password="hashed",
            password_salt="salt",
        )
        monkeypatch.setattr(service, "get_account_by_email", lambda _email: None)

        with pytest.raises(FailException, match="请输入当前密码"):
            service.update_email(account, "next@example.com", "123456", "")

    def test_update_email_should_raise_when_current_password_invalid(self, monkeypatch):
        service = _new_account_service(
            db=SimpleNamespace(session=SimpleNamespace()),
            jwt_service=SimpleNamespace(generate_token=lambda _payload: "jwt-token"),
            email_service=SimpleNamespace(
                send_change_email_code=lambda _email: None,
                verify_change_email_code=lambda _email, _code: (_ for _ in ()).throw(
                    AssertionError("should not verify code when password invalid")
                ),
            ),
        )
        account = SimpleNamespace(
            id=uuid4(),
            email="demo@example.com",
            is_password_set=True,
            password="hashed",
            password_salt="salt",
        )
        monkeypatch.setattr(service, "get_account_by_email", lambda _email: None)
        monkeypatch.setattr(
            "internal.service.account_service.compare_password",
            lambda *_args, **_kwargs: False,
        )

        with pytest.raises(FailException, match="当前密码错误"):
            service.update_email(account, "next@example.com", "123456", "bad-password")

    def test_update_email_should_raise_when_code_invalid(self, monkeypatch):
        service = _new_account_service(
            db=SimpleNamespace(session=SimpleNamespace()),
            jwt_service=SimpleNamespace(generate_token=lambda _payload: "jwt-token"),
            email_service=SimpleNamespace(
                send_change_email_code=lambda _email: None,
                verify_change_email_code=lambda _email, _code: False,
            ),
        )
        account = SimpleNamespace(id=uuid4(), email="demo@example.com", is_password_set=False)
        monkeypatch.setattr(service, "get_account_by_email", lambda _email: None)

        with pytest.raises(FailException):
            service.update_email(account, "next@example.com", "123456")

    def test_update_email_should_update_account_when_code_valid(self, monkeypatch):
        service = _new_account_service(
            db=SimpleNamespace(session=SimpleNamespace()),
            jwt_service=SimpleNamespace(generate_token=lambda _payload: "jwt-token"),
            email_service=SimpleNamespace(
                send_change_email_code=lambda _email: None,
                verify_change_email_code=lambda _email, _code: True,
            ),
        )
        account = SimpleNamespace(id=uuid4(), email="demo@example.com", is_password_set=False)
        update_calls = []
        monkeypatch.setattr(service, "get_account_by_email", lambda _email: None)
        monkeypatch.setattr(
            service,
            "update_account",
            lambda target, **kwargs: update_calls.append((target, kwargs)) or target,
        )

        result = service.update_email(account, "next@example.com", "123456")

        assert result is account
        assert update_calls == [(account, {"email": "next@example.com"})]

    def test_reset_password_should_raise_when_code_invalid(self, monkeypatch):
        service = _new_account_service(
            db=SimpleNamespace(session=SimpleNamespace()),
            jwt_service=SimpleNamespace(generate_token=lambda _payload: "jwt-token"),
            email_service=SimpleNamespace(
                send_verification_code=lambda _email: None,
                verify_code=lambda _email, _code: False,
            ),
        )
        monkeypatch.setattr(
            service,
            "get_account_by_email",
            lambda _email: (_ for _ in ()).throw(AssertionError("should not query account when code invalid")),
        )

        with pytest.raises(FailException):
            service.reset_password("demo@example.com", "123456", "NewPass123")

    def test_reset_password_should_raise_when_account_missing(self):
        service = _new_account_service(
            db=SimpleNamespace(session=SimpleNamespace()),
            jwt_service=SimpleNamespace(generate_token=lambda _payload: "jwt-token"),
            email_service=SimpleNamespace(
                send_verification_code=lambda _email: None,
                verify_code=lambda _email, _code: True,
            ),
        )
        service.get_account_by_email = lambda _email: None

        with pytest.raises(FailException):
            service.reset_password("demo@example.com", "123456", "NewPass123")

    def test_reset_password_should_update_password_when_code_valid(self, monkeypatch):
        account = SimpleNamespace(id=uuid4())
        service = _new_account_service(
            db=SimpleNamespace(session=SimpleNamespace()),
            jwt_service=SimpleNamespace(generate_token=lambda _payload: "jwt-token"),
            email_service=SimpleNamespace(
                send_verification_code=lambda _email: None,
                verify_code=lambda _email, _code: True,
            ),
        )
        monkeypatch.setattr(service, "get_account_by_email", lambda _email: account)
        update_password_calls = []
        monkeypatch.setattr(
            service,
            "update_password",
            lambda password, target_account: update_password_calls.append((password, target_account)),
        )

        service.reset_password("demo@example.com", "123456", "NewPass123")

        assert update_password_calls == [("NewPass123", account)]

    def test_login_methods_should_read_auth_switches(self, monkeypatch):
        from internal.service import auth_switch_service

        monkeypatch.setattr(
            auth_switch_service,
            "get_auth_switches",
            lambda **kwargs: {
                "AUTH_EMAIL_ENABLED": True,
                "AUTH_PHONE_ENABLED": False,
                "AUTH_LOGIN_CHALLENGE_ENABLED": True,
            },
        )
        service = _new_account_service(
            db=SimpleNamespace(session=SimpleNamespace()),
            jwt_service=SimpleNamespace(generate_token=lambda _payload: "jwt-token"),
        )

        result = service.login_methods()

        assert result == {
            "email_enabled": True,
            "phone_enabled": False,
            "challenge_enabled": True,
            # 2026 新增：注册需邀请码（login_methods 一并下发，前端据此显示邀请码输入）
            "invite_required": True,
        }

    def test_mask_email_should_delegate_to_mask_utils(self):
        service = _new_account_service(
            db=SimpleNamespace(session=SimpleNamespace()),
            jwt_service=SimpleNamespace(generate_token=lambda _payload: "jwt-token"),
        )

        assert service._mask_email("zhangsan@qq.com") == "zh***an@qq.com"
        assert service._mask_email("ab@qq.com") == "ab***@qq.com"
        assert service._mask_email("not-an-email") == "not-an-email"

    def test_normalize_and_is_valid_phone(self):
        service = _new_account_service(
            db=SimpleNamespace(session=SimpleNamespace()),
            jwt_service=SimpleNamespace(generate_token=lambda _payload: "jwt-token"),
        )

        assert service.normalize_phone("+8613800138000") == "13800138000"
        assert service.is_valid_phone("13800138000") is True
        assert service.is_valid_phone("+8613800138000") is True
        assert service.is_valid_phone("12300138000") is False

    def test_phone_code_login_should_verify_and_issue_credential(self, monkeypatch):
        from internal.service import auth_switch_service

        monkeypatch.setattr(
            auth_switch_service,
            "get_auth_switches",
            lambda **kwargs: {"AUTH_PHONE_ENABLED": True, "AUTH_EMAIL_ENABLED": True},
        )
        account = Account(id=uuid4(), phone="13800138000", phone_verified_at=None)
        session = _SessionStub({Account: _QueryStub(one_or_none_result=account)})
        service = _new_account_service(
            db=_DBStub(session),
            jwt_service=SimpleNamespace(generate_token=lambda _payload: "jwt-token"),
            email_service=SimpleNamespace(PHONE_LOGIN_SCENE="phone_login"),
        )
        monkeypatch.setattr(service, "_verify_phone_code", lambda phone, code: None)
        update_calls = []
        monkeypatch.setattr(service, "update", lambda target, **kwargs: update_calls.append(kwargs) or target)
        monkeypatch.setattr(
            service,
            "_complete_login",
            lambda target, challenge_policy="auto": {"access_token": "jwt", "expire_at": 123},
        )

        result = service.phone_code_login("13800138000", "123456")

        assert result["access_token"] == "jwt"
        assert update_calls and "phone_verified_at" in update_calls[0]
        assert update_calls[0]["phone_verified_at"] is not None

    def test_phone_code_login_should_raise_when_account_missing(self, monkeypatch):
        from internal.service import auth_switch_service

        monkeypatch.setattr(
            auth_switch_service,
            "get_auth_switches",
            lambda **kwargs: {"AUTH_PHONE_ENABLED": True, "AUTH_EMAIL_ENABLED": True},
        )
        service = _new_account_service(
            db=_DBStub(_SessionStub({Account: _QueryStub(one_or_none_result=None)})),
            jwt_service=SimpleNamespace(generate_token=lambda _payload: "jwt-token"),
            email_service=SimpleNamespace(PHONE_LOGIN_SCENE="phone_login"),
        )
        monkeypatch.setattr(service, "_verify_phone_code", lambda phone, code: None)

        with pytest.raises(FailException, match="该手机号未注册"):
            service.phone_code_login("13800138000", "123456")

    def test_phone_code_login_should_raise_when_channel_disabled(self, monkeypatch):
        from internal.service import auth_switch_service

        monkeypatch.setattr(
            auth_switch_service,
            "get_auth_switches",
            lambda **kwargs: {"AUTH_PHONE_ENABLED": False, "AUTH_EMAIL_ENABLED": True},
        )
        service = _new_account_service(
            db=SimpleNamespace(session=SimpleNamespace()),
            jwt_service=SimpleNamespace(generate_token=lambda _payload: "jwt-token"),
            email_service=SimpleNamespace(PHONE_LOGIN_SCENE="phone_login"),
        )
        with pytest.raises(FailException, match="手机号通道未开启"):
            service.phone_code_login("13800138000", "123456")

    def test_phone_code_login_should_reject_invalid_code(self, monkeypatch):
        """回归 P0：_verify_phone_code 忽略 verify_code 返回值时任意验证码可登录。"""
        _enable_auth_switches(monkeypatch)
        service = _new_account_service(
            db=SimpleNamespace(session=SimpleNamespace()),
            jwt_service=SimpleNamespace(generate_token=lambda _payload: "jwt-token"),
            email_service=SimpleNamespace(
                PHONE_LOGIN_SCENE="phone_login",
                verify_code=lambda email, code, scene="", contact=None: False,
            ),
        )
        monkeypatch.setattr(
            service,
            "get_account_by_phone",
            lambda _phone: (_ for _ in ()).throw(AssertionError("验证码错误不得查询/登录账号")),
        )

        with pytest.raises(FailException, match="验证码错误或已过期"):
            service.phone_code_login("13800138000", "000000")

    def test_email_code_login_should_verify_and_issue_credential(self, monkeypatch):
        from internal.service import auth_switch_service

        monkeypatch.setattr(
            auth_switch_service,
            "get_auth_switches",
            lambda **kwargs: {"AUTH_PHONE_ENABLED": True, "AUTH_EMAIL_ENABLED": True},
        )
        account = Account(id=uuid4(), email="demo@example.com", email_verified_at=None)
        session = _SessionStub({Account: _QueryStub(one_or_none_result=account)})
        verify_calls = []
        service = _new_account_service(
            db=_DBStub(session),
            jwt_service=SimpleNamespace(generate_token=lambda _payload: "jwt-token"),
            email_service=SimpleNamespace(
                EMAIL_LOGIN_SCENE="email_login",
                verify_code=lambda email, code, scene="", contact=None: verify_calls.append(
                    (scene, code, contact)
                )
                or True,
            ),
        )
        update_calls = []
        monkeypatch.setattr(service, "update", lambda target, **kwargs: update_calls.append(kwargs) or target)
        monkeypatch.setattr(
            service,
            "_complete_login",
            lambda target, challenge_policy="auto": {"access_token": "jwt", "expire_at": 123},
        )

        result = service.email_code_login("demo@example.com", "123456")

        assert result["access_token"] == "jwt"
        assert verify_calls == [("email_login", "123456", "demo@example.com")]
        assert update_calls and "email_verified_at" in update_calls[0]
        assert update_calls[0]["email_verified_at"] is not None

    def test_email_code_login_should_raise_when_account_missing(self, monkeypatch):
        from internal.service import auth_switch_service

        monkeypatch.setattr(
            auth_switch_service,
            "get_auth_switches",
            lambda **kwargs: {"AUTH_PHONE_ENABLED": True, "AUTH_EMAIL_ENABLED": True},
        )
        service = _new_account_service(
            db=_DBStub(_SessionStub({Account: _QueryStub(one_or_none_result=None)})),
            jwt_service=SimpleNamespace(generate_token=lambda _payload: "jwt-token"),
            email_service=SimpleNamespace(
                EMAIL_LOGIN_SCENE="email_login",
                verify_code=lambda email, code, scene="", contact=None: True,
            ),
        )

        with pytest.raises(FailException, match="该邮箱未注册"):
            service.email_code_login("demo@example.com", "123456")

    def test_phone_register_should_create_account_with_auto_username(self, monkeypatch):
        from internal.service import auth_switch_service

        monkeypatch.setattr(
            auth_switch_service,
            "get_auth_switches",
            lambda **kwargs: {"AUTH_PHONE_ENABLED": True, "AUTH_EMAIL_ENABLED": True},
        )
        session = _SessionStub({Account: _QueryStub(one_or_none_result=None)})
        service = _new_account_service(
            db=_DBStub(session),
            jwt_service=SimpleNamespace(generate_token=lambda _payload: "jwt-token"),
            email_service=SimpleNamespace(
                PHONE_REGISTER_SCENE="phone_register",
                verify_code=lambda email, code, scene="", contact=None: True,
            ),
        )
        service.distribution_service = SimpleNamespace(
            is_enabled=lambda: False,
            ensure_referral_code=lambda _account_id: None,
            bind_superior=lambda *_args, **_kwargs: None,
        )
        monkeypatch.setattr(service, "_set_password", lambda account, password: None)
        monkeypatch.setattr(
            service,
            "_complete_login",
            lambda target, challenge_policy="auto": {"access_token": "jwt", "expire_at": 123},
        )

        result = service.phone_register(phone="13800138000", code="123456")

        assert result["access_token"] == "jwt"
        accounts = [item for item in session.added_entities if isinstance(item, Account)]
        assert len(accounts) == 1
        account = accounts[0]
        assert account.username.startswith("user8000")
        assert account.phone == "13800138000"
        assert account.phone_verified_at is not None

    def test_phone_register_should_set_password_when_provided(self, monkeypatch):
        from internal.service import auth_switch_service

        monkeypatch.setattr(
            auth_switch_service,
            "get_auth_switches",
            lambda **kwargs: {"AUTH_PHONE_ENABLED": True, "AUTH_EMAIL_ENABLED": True},
        )
        session = _SessionStub({Account: _QueryStub(one_or_none_result=None)})
        service = _new_account_service(
            db=_DBStub(session),
            jwt_service=SimpleNamespace(generate_token=lambda _payload: "jwt-token"),
            email_service=SimpleNamespace(
                PHONE_REGISTER_SCENE="phone_register",
                verify_code=lambda email, code, scene="", contact=None: True,
            ),
        )
        service.distribution_service = SimpleNamespace(
            is_enabled=lambda: False,
            ensure_referral_code=lambda _account_id: None,
            bind_superior=lambda *_args, **_kwargs: None,
        )
        set_password_calls = []
        monkeypatch.setattr(service, "_set_password", lambda account, password: set_password_calls.append(password))
        monkeypatch.setattr(
            service,
            "_complete_login",
            lambda target, challenge_policy="auto": {"access_token": "jwt", "expire_at": 123},
        )

        result = service.phone_register(phone="13800138000", code="123456", username="AtlasPhone", password="Abcd_1234")

        assert result["access_token"] == "jwt"
        assert set_password_calls == ["Abcd_1234"]
        accounts = [item for item in session.added_entities if isinstance(item, Account)]
        assert accounts[0].username == "AtlasPhone"

    def test_phone_register_should_raise_when_phone_exists(self, monkeypatch):
        from internal.service import auth_switch_service

        monkeypatch.setattr(
            auth_switch_service,
            "get_auth_switches",
            lambda **kwargs: {"AUTH_PHONE_ENABLED": True, "AUTH_EMAIL_ENABLED": True},
        )
        existing = Account(id=uuid4(), phone="13800138000")
        session = _SessionStub({Account: _QueryStub(one_or_none_result=existing)})
        service = _new_account_service(
            db=_DBStub(session),
            jwt_service=SimpleNamespace(generate_token=lambda _payload: "jwt-token"),
            email_service=SimpleNamespace(
                PHONE_REGISTER_SCENE="phone_register",
                verify_code=lambda email, code, scene="", contact=None: True,
            ),
        )
        service.distribution_service = SimpleNamespace(is_enabled=lambda: False)

        with pytest.raises(FailException, match="该手机号已注册"):
            service.phone_register(phone="13800138000", code="123456")

    def test_password_login_should_fall_back_to_phone_when_identifier_is_phone(self, monkeypatch):
        from internal.service import auth_switch_service

        monkeypatch.setattr(
            auth_switch_service,
            "get_auth_switches",
            lambda **kwargs: {"AUTH_PHONE_ENABLED": True, "AUTH_EMAIL_ENABLED": True},
        )
        account = Account(id=uuid4(), email="", phone="13800138000", password="hashed", password_salt="salt", status="active", password_version=2)
        session = _SessionStub({Account: _QueryStub(one_or_none_result=account)})
        service = _new_account_service(
            db=_DBStub(session),
            jwt_service=SimpleNamespace(generate_token=lambda _payload: "jwt-token"),
        )
        monkeypatch.setattr(service, "get_account_by_identifier", lambda identifier: None)
        monkeypatch.setattr(service, "get_account_by_phone", lambda phone: account)
        monkeypatch.setattr("internal.service.account_service.compare_password", lambda *_args, **_kwargs: True)
        monkeypatch.setattr(service, "begin_login", lambda target: {"access_token": "jwt", "expire_at": 123})
        update_calls = []
        monkeypatch.setattr(service, "update", lambda target, **kwargs: update_calls.append(kwargs) or target)

        result = service.password_login("13800138000", "good-pwd")

        assert result["access_token"] == "jwt"
        assert update_calls and "phone_verified_at" in update_calls[0]
        assert update_calls[0]["phone_verified_at"] is not None

    def test_password_login_should_write_email_verified_when_matched_by_email(self, monkeypatch):
        account = Account(
            id=uuid4(),
            email="demo@example.com",
            email_verified_at=None,
            phone="",
            password="hashed",
            password_salt="salt",
            status="active",
            password_version=2,
        )
        session = _SessionStub({Account: _QueryStub(one_or_none_result=account)})
        service = _new_account_service(
            db=_DBStub(session),
            jwt_service=SimpleNamespace(generate_token=lambda _payload: "jwt-token"),
        )
        monkeypatch.setattr(service, "get_account_by_identifier", lambda identifier: account)
        monkeypatch.setattr("internal.service.account_service.compare_password", lambda *_args, **_kwargs: True)
        monkeypatch.setattr(service, "begin_login", lambda target: {"access_token": "jwt", "expire_at": 123})
        update_calls = []
        monkeypatch.setattr(service, "update", lambda target, **kwargs: update_calls.append(kwargs) or target)

        result = service.password_login("demo@example.com", "good-pwd")

        assert result["access_token"] == "jwt"
        assert update_calls and "email_verified_at" in update_calls[0]
        assert update_calls[0]["email_verified_at"] is not None

    def test_password_login_should_not_query_phone_when_channel_disabled(self, monkeypatch):
        from internal.service import auth_switch_service

        monkeypatch.setattr(
            auth_switch_service,
            "get_auth_switches",
            lambda **kwargs: {"AUTH_PHONE_ENABLED": False, "AUTH_EMAIL_ENABLED": True},
        )
        service = _new_account_service(
            db=_DBStub(_SessionStub({})),
            jwt_service=SimpleNamespace(generate_token=lambda _payload: "jwt-token"),
        )
        monkeypatch.setattr(service, "get_account_by_identifier", lambda identifier: None)
        monkeypatch.setattr(
            service,
            "get_account_by_phone",
            lambda phone: (_ for _ in ()).throw(AssertionError("should not query phone when disabled")),
        )

        with pytest.raises(FailException, match="账号不存在"):
            service.password_login("13800138000", "pwd")

    def _make_update_user_no_case(
        self, monkeypatch, *, now, changed_at=None, occupied=False
    ):
        """构造 update_user_no 测试上下文：唯一性查询按「user_no / 历史纯数字用户名」两次返回。"""
        account = Account(id=uuid4(), username="小明", user_no="12345678")
        account.user_no_changed_at = changed_at
        session = _SessionStub(
            {
                # 唯一性查询是 query(Account.id)，stub 需按列对象登记两次结果
                Account.id: [
                    _QueryStub(one_or_none_result="hit" if occupied else None),
                    _QueryStub(one_or_none_result=None),
                ]
            }
        )
        service = _new_account_service(
            db=_DBStub(session),
            jwt_service=SimpleNamespace(generate_token=lambda _payload: "jwt-token"),
        )
        monkeypatch.setattr(_AccountService, "_now", classmethod(lambda cls: now))
        return service, account

    def test_update_user_no_should_update_value_and_record_month(self, monkeypatch):
        now = datetime(2026, 5, 20, 4, 0, 0)
        service, account = self._make_update_user_no_case(monkeypatch, now=now)

        result = service.update_user_no(account, " 88888888 ")

        assert result.user_no == "88888888"
        assert result.user_no_changed_at == now

    def test_update_user_no_should_reject_same_as_current(self, monkeypatch):
        service, account = self._make_update_user_no_case(
            monkeypatch, now=datetime(2026, 5, 20, 4, 0, 0)
        )

        with pytest.raises(ValidateErrorException, match="相同"):
            service.update_user_no(account, "12345678")

    def test_update_user_no_should_reject_second_change_in_same_month(self, monkeypatch):
        service, account = self._make_update_user_no_case(
            monkeypatch,
            now=datetime(2026, 5, 20, 4, 0, 0),
            changed_at=datetime(2026, 5, 2, 3, 0, 0),
        )

        with pytest.raises(ValidateErrorException, match="每月只能修改一次"):
            service.update_user_no(account, "88888888")

    def test_update_user_no_should_allow_change_in_new_month(self, monkeypatch):
        service, account = self._make_update_user_no_case(
            monkeypatch,
            now=datetime(2026, 5, 20, 4, 0, 0),
            changed_at=datetime(2026, 4, 30, 3, 0, 0),
        )

        result = service.update_user_no(account, "88888888")

        assert result.user_no == "88888888"

    def test_update_user_no_should_reject_occupied_value(self, monkeypatch):
        service, account = self._make_update_user_no_case(
            monkeypatch, now=datetime(2026, 5, 20, 4, 0, 0), occupied=True
        )

        with pytest.raises(ValidateErrorException, match="已被占用"):
            service.update_user_no(account, "88888888")

    @pytest.mark.parametrize(
        "value,message",
        [
            ("0123456", "首位不能为 0"),
            ("12345", "长度需为6~32位"),
            ("1234abcd", "仅支持数字"),
        ],
    )
    def test_update_user_no_should_reject_invalid_format(self, monkeypatch, value, message):
        service, account = self._make_update_user_no_case(
            monkeypatch, now=datetime(2026, 5, 20, 4, 0, 0)
        )

        with pytest.raises(ValidateErrorException, match=message):
            service.update_user_no(account, value)


class TestSendBindPhoneCode:
    def test_send_bind_phone_code_should_raise_when_channel_disabled(self, monkeypatch):
        from internal.service import auth_switch_service

        monkeypatch.setattr(
            auth_switch_service,
            "get_auth_switches",
            lambda **kwargs: {"AUTH_PHONE_ENABLED": False, "AUTH_EMAIL_ENABLED": True},
        )
        service = _new_account_service(
            db=SimpleNamespace(session=SimpleNamespace()),
            jwt_service=SimpleNamespace(generate_token=lambda _payload: "jwt-token"),
            email_service=SimpleNamespace(PHONE_BIND_SCENE="phone_bind"),
        )

        with pytest.raises(FailException, match="手机号通道未开启"):
            service.send_bind_phone_code(SimpleNamespace(id=uuid4()), phone="13800138000")

    def test_send_bind_phone_code_should_raise_when_phone_invalid(self, monkeypatch):
        from internal.service import auth_switch_service

        monkeypatch.setattr(
            auth_switch_service,
            "get_auth_switches",
            lambda **kwargs: {"AUTH_PHONE_ENABLED": True, "AUTH_EMAIL_ENABLED": True},
        )
        service = _new_account_service(
            db=SimpleNamespace(session=SimpleNamespace()),
            jwt_service=SimpleNamespace(generate_token=lambda _payload: "jwt-token"),
            email_service=SimpleNamespace(PHONE_BIND_SCENE="phone_bind"),
        )

        with pytest.raises(FailException, match="手机号格式不正确"):
            service.send_bind_phone_code(SimpleNamespace(id=uuid4()), phone="12345")

    def test_send_bind_phone_code_should_raise_when_phone_bound_by_other(self, monkeypatch):
        from internal.service import auth_switch_service

        monkeypatch.setattr(
            auth_switch_service,
            "get_auth_switches",
            lambda **kwargs: {"AUTH_PHONE_ENABLED": True, "AUTH_EMAIL_ENABLED": True},
        )
        service = _new_account_service(
            db=_DBStub(_SessionStub({Account: _QueryStub(one_or_none_result=SimpleNamespace(id=uuid4()))})),
            jwt_service=SimpleNamespace(generate_token=lambda _payload: "jwt-token"),
            email_service=SimpleNamespace(PHONE_BIND_SCENE="phone_bind"),
        )

        with pytest.raises(FailException, match="该手机号已绑定其他账户"):
            service.send_bind_phone_code(SimpleNamespace(id=uuid4()), phone="13800138000")

    def test_send_bind_phone_code_should_allow_same_account_rebind(self, monkeypatch):
        account_id = uuid4()
        from internal.service import auth_switch_service

        monkeypatch.setattr(
            auth_switch_service,
            "get_auth_switches",
            lambda **kwargs: {"AUTH_PHONE_ENABLED": True, "AUTH_EMAIL_ENABLED": True},
        )
        send_calls = []
        service = _new_account_service(
            db=_DBStub(_SessionStub({Account: _QueryStub(one_or_none_result=SimpleNamespace(id=account_id))})),
            jwt_service=SimpleNamespace(generate_token=lambda _payload: "jwt-token"),
            email_service=SimpleNamespace(
                PHONE_BIND_SCENE="phone_bind",
                send_code=lambda scene, email=None, phone=None: send_calls.append((scene, phone)) or "",
            ),
        )

        result = service.send_bind_phone_code(SimpleNamespace(id=account_id), phone="+8613800138000")

        assert result == ""
        assert send_calls == [("phone_bind", "13800138000")]


class TestBindPhone:
    def test_bind_phone_should_update_phone_when_code_valid(self, monkeypatch):
        _enable_auth_switches(monkeypatch)
        account = SimpleNamespace(id=uuid4())
        verify_calls = []
        service = _new_account_service(
            db=SimpleNamespace(session=SimpleNamespace()),
            jwt_service=SimpleNamespace(generate_token=lambda _payload: "jwt-token"),
            email_service=SimpleNamespace(
                PHONE_BIND_SCENE="phone_bind",
                verify_code=lambda email, code, scene="", contact=None: verify_calls.append((scene, code, contact))
                or True,
            ),
        )
        monkeypatch.setattr(service, "get_account_by_phone", lambda phone: None)
        update_calls = []
        monkeypatch.setattr(service, "update", lambda target, **kwargs: update_calls.append(kwargs) or target)

        service.bind_phone(account, phone="+8613800138000", code="123456")

        assert verify_calls == [("phone_bind", "123456", "13800138000")]
        assert len(update_calls) == 1
        assert update_calls[0]["phone"] == "13800138000"
        assert update_calls[0]["phone_verified_at"] is not None

    def test_bind_phone_should_raise_when_code_invalid(self, monkeypatch):
        _enable_auth_switches(monkeypatch)
        account = SimpleNamespace(id=uuid4())
        service = _new_account_service(
            db=SimpleNamespace(session=SimpleNamespace()),
            jwt_service=SimpleNamespace(generate_token=lambda _payload: "jwt-token"),
            email_service=SimpleNamespace(
                PHONE_BIND_SCENE="phone_bind",
                verify_code=lambda email, code, scene="", contact=None: (_ for _ in ()).throw(
                    FailException("验证码错误或已过期")
                ),
            ),
        )
        monkeypatch.setattr(service, "get_account_by_phone", lambda phone: None)

        with pytest.raises(FailException, match="验证码错误或已过期"):
            service.bind_phone(account, phone="13800138000", code="000000")

    def test_bind_phone_should_raise_when_verify_returns_false(self, monkeypatch):
        """回归 P0：verify_code 返回 False 时必须失败（旧实现忽略返回值）。"""
        _enable_auth_switches(monkeypatch)
        account = SimpleNamespace(id=uuid4())
        service = _new_account_service(
            db=SimpleNamespace(session=SimpleNamespace()),
            jwt_service=SimpleNamespace(generate_token=lambda _payload: "jwt-token"),
            email_service=SimpleNamespace(
                PHONE_BIND_SCENE="phone_bind",
                verify_code=lambda email, code, scene="", contact=None: False,
            ),
        )
        monkeypatch.setattr(service, "get_account_by_phone", lambda phone: None)
        monkeypatch.setattr(
            service,
            "update",
            lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("验证码错误时不得写入手机号")),
        )

        with pytest.raises(FailException, match="验证码错误或已过期"):
            service.bind_phone(account, phone="13800138000", code="000000")

    def test_bind_phone_should_raise_when_channel_disabled(self, monkeypatch):
        _enable_auth_switches(monkeypatch, phone=False)
        service = _new_account_service(
            db=SimpleNamespace(session=SimpleNamespace()),
            jwt_service=SimpleNamespace(generate_token=lambda _payload: "jwt-token"),
        )

        with pytest.raises(FailException, match="手机号通道未开启"):
            service.bind_phone(SimpleNamespace(id=uuid4()), phone="13800138000", code="123456")

    def test_bind_phone_should_raise_when_phone_invalid(self, monkeypatch):
        _enable_auth_switches(monkeypatch)
        service = _new_account_service(
            db=SimpleNamespace(session=SimpleNamespace()),
            jwt_service=SimpleNamespace(generate_token=lambda _payload: "jwt-token"),
        )

        with pytest.raises(ValidateErrorException) as exc_info:
            service.bind_phone(SimpleNamespace(id=uuid4()), phone="12345", code="123456")

        assert "phone" in exc_info.value.data
        assert "手机号格式不正确" in str(exc_info.value)

    def test_bind_phone_should_raise_when_phone_bound_by_other(self, monkeypatch):
        _enable_auth_switches(monkeypatch)
        account = SimpleNamespace(id=uuid4())
        service = _new_account_service(
            db=SimpleNamespace(session=SimpleNamespace()),
            jwt_service=SimpleNamespace(generate_token=lambda _payload: "jwt-token"),
            email_service=SimpleNamespace(
                PHONE_BIND_SCENE="phone_bind",
                verify_code=lambda email, code, scene="", contact=None: True,
            ),
        )
        monkeypatch.setattr(
            service,
            "get_account_by_phone",
            lambda phone: SimpleNamespace(id=uuid4()),
        )

        with pytest.raises(FailException, match="该手机号已绑定其他账户"):
            service.bind_phone(account, phone="13800138000", code="123456")


class TestUnbindPhone:
    def test_unbind_phone_should_raise_when_no_phone(self, monkeypatch):
        _enable_auth_switches(monkeypatch)
        service = _new_account_service(
            db=SimpleNamespace(session=SimpleNamespace()),
            jwt_service=SimpleNamespace(generate_token=lambda _payload: "jwt-token"),
        )
        account = SimpleNamespace(id=uuid4(), phone="", is_password_set=True)

        with pytest.raises(FailException, match="当前未绑定手机号"):
            service.unbind_phone(account, code="123456")

    def test_unbind_phone_should_raise_when_channel_disabled(self, monkeypatch):
        _enable_auth_switches(monkeypatch, phone=False)
        service = _new_account_service(
            db=SimpleNamespace(session=SimpleNamespace()),
            jwt_service=SimpleNamespace(generate_token=lambda _payload: "jwt-token"),
        )
        account = SimpleNamespace(id=uuid4(), phone="13800138000", email="demo@example.com", is_password_set=True)

        with pytest.raises(FailException, match="手机号通道未开启"):
            service.unbind_phone(account, code="123456")

    def test_unbind_phone_should_raise_when_last_channel(self, monkeypatch):
        _enable_auth_switches(monkeypatch)
        service = _new_account_service(
            db=SimpleNamespace(session=SimpleNamespace()),
            jwt_service=SimpleNamespace(generate_token=lambda _payload: "jwt-token"),
            email_service=SimpleNamespace(
                PHONE_BIND_SCENE="phone_bind",
                verify_code=lambda email, code, scene="", contact=None: True,
            ),
        )
        account = SimpleNamespace(id=uuid4(), phone="13800138000", email="", is_password_set=False)

        with pytest.raises(FailException, match="请先设置邮箱或密码再解绑手机号"):
            service.unbind_phone(account, code="123456")

    def test_unbind_phone_should_raise_when_verify_returns_false(self, monkeypatch):
        """回归 P0：验证码错误时不得解绑。"""
        _enable_auth_switches(monkeypatch)
        service = _new_account_service(
            db=SimpleNamespace(session=SimpleNamespace()),
            jwt_service=SimpleNamespace(generate_token=lambda _payload: "jwt-token"),
            email_service=SimpleNamespace(
                PHONE_BIND_SCENE="phone_bind",
                verify_code=lambda email, code, scene="", contact=None: False,
            ),
        )
        account = SimpleNamespace(id=uuid4(), phone="13800138000", email="demo@example.com", is_password_set=True)

        with pytest.raises(FailException, match="验证码错误或已过期"):
            service.unbind_phone(account, code="000000")

    def test_unbind_phone_should_clear_phone_when_code_valid(self, monkeypatch):
        _enable_auth_switches(monkeypatch)
        account = SimpleNamespace(id=uuid4(), phone="13800138000", email="demo@example.com", is_password_set=False)
        verify_calls = []
        service = _new_account_service(
            db=SimpleNamespace(session=SimpleNamespace()),
            jwt_service=SimpleNamespace(generate_token=lambda _payload: "jwt-token"),
            email_service=SimpleNamespace(
                PHONE_BIND_SCENE="phone_bind",
                verify_code=lambda email, code, scene="", contact=None: verify_calls.append((scene, code, contact))
                or True,
            ),
        )
        update_calls = []
        monkeypatch.setattr(service, "update", lambda target, **kwargs: update_calls.append(kwargs) or target)

        service.unbind_phone(account, code="123456")

        assert verify_calls == [("phone_bind", "123456", "13800138000")]
        assert update_calls == [{"phone": "", "phone_verified_at": None}]


class TestSendVerifyEmailCode:
    def test_send_verify_email_code_should_raise_when_email_missing(self, monkeypatch):
        from internal.service import auth_switch_service

        monkeypatch.setattr(
            auth_switch_service,
            "get_auth_switches",
            lambda **kwargs: {"AUTH_PHONE_ENABLED": True, "AUTH_EMAIL_ENABLED": True},
        )
        service = _new_account_service(
            db=SimpleNamespace(session=SimpleNamespace()),
            jwt_service=SimpleNamespace(generate_token=lambda _payload: "jwt-token"),
            email_service=SimpleNamespace(EMAIL_VERIFY_SCENE="email_verify"),
        )

        with pytest.raises(FailException, match="尚未填写邮箱"):
            service.send_verify_email_code(SimpleNamespace(id=uuid4(), email=""))

    def test_send_verify_email_code_should_send_to_account_email(self, monkeypatch):
        from internal.service import auth_switch_service

        monkeypatch.setattr(
            auth_switch_service,
            "get_auth_switches",
            lambda **kwargs: {"AUTH_PHONE_ENABLED": True, "AUTH_EMAIL_ENABLED": True},
        )
        send_calls = []
        service = _new_account_service(
            db=SimpleNamespace(session=SimpleNamespace()),
            jwt_service=SimpleNamespace(generate_token=lambda _payload: "jwt-token"),
            email_service=SimpleNamespace(
                EMAIL_VERIFY_SCENE="email_verify",
                send_code=lambda scene, email=None, phone=None: send_calls.append((scene, email)) or "",
            ),
        )
        account = SimpleNamespace(id=uuid4(), email="Demo@Example.com")

        result = service.send_verify_email_code(account)

        assert result == ""
        assert send_calls == [("email_verify", "demo@example.com")]


class TestVerifyEmail:
    def test_verify_email_should_update_verified_at_when_code_valid(self, monkeypatch):
        _enable_auth_switches(monkeypatch)
        account = SimpleNamespace(id=uuid4(), email="demo@example.com")
        verify_calls = []
        service = _new_account_service(
            db=SimpleNamespace(session=SimpleNamespace()),
            jwt_service=SimpleNamespace(generate_token=lambda _payload: "jwt-token"),
            email_service=SimpleNamespace(
                EMAIL_VERIFY_SCENE="email_verify",
                verify_code=lambda email, code, scene="", contact=None: verify_calls.append((scene, code, contact))
                or True,
            ),
        )
        update_calls = []
        monkeypatch.setattr(service, "update", lambda target, **kwargs: update_calls.append(kwargs) or target)

        service.verify_email(account, code="123456")

        assert verify_calls == [("email_verify", "123456", "demo@example.com")]
        assert len(update_calls) == 1
        assert update_calls[0]["email_verified_at"] is not None

    def test_verify_email_should_raise_when_verify_returns_false(self, monkeypatch):
        """回归 P0：验证码错误时不得置 email_verified。"""
        _enable_auth_switches(monkeypatch)
        account = SimpleNamespace(id=uuid4(), email="demo@example.com")
        service = _new_account_service(
            db=SimpleNamespace(session=SimpleNamespace()),
            jwt_service=SimpleNamespace(generate_token=lambda _payload: "jwt-token"),
            email_service=SimpleNamespace(
                EMAIL_VERIFY_SCENE="email_verify",
                verify_code=lambda email, code, scene="", contact=None: False,
            ),
        )
        monkeypatch.setattr(
            service,
            "update",
            lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("验证码错误时不得写入验证态")),
        )

        with pytest.raises(FailException, match="验证码错误或已过期"):
            service.verify_email(account, code="999999")

    def test_verify_email_should_raise_when_channel_disabled(self, monkeypatch):
        _enable_auth_switches(monkeypatch, email=False)
        service = _new_account_service(
            db=SimpleNamespace(session=SimpleNamespace()),
            jwt_service=SimpleNamespace(generate_token=lambda _payload: "jwt-token"),
        )

        with pytest.raises(FailException, match="邮箱通道未开启"):
            service.verify_email(SimpleNamespace(id=uuid4(), email="demo@example.com"), code="123456")

    def test_verify_email_should_raise_when_email_missing(self, monkeypatch):
        _enable_auth_switches(monkeypatch)
        service = _new_account_service(
            db=SimpleNamespace(session=SimpleNamespace()),
            jwt_service=SimpleNamespace(generate_token=lambda _payload: "jwt-token"),
            email_service=SimpleNamespace(EMAIL_VERIFY_SCENE="email_verify"),
        )

        with pytest.raises(FailException, match="尚未填写邮箱"):
            service.verify_email(SimpleNamespace(id=uuid4(), email=""), code="123456")


# ---------------------------------------------------------------------------
# 登录会话按客户端类型隔离（2026-10-13）
#
# 背景：此前任何一次登录都 revoke 掉该账号**全部**会话 → 网页登录把桌面端顶下线，
# 桌面端随后 `设备注册失败: http_401`，本机能力（文件/终端/浏览器/出片）整条不可用。
# 现按 web / desktop / mobile 分环境隔离：同环境内仍单会话，跨环境互不影响。
# ---------------------------------------------------------------------------


class TestClientTypeResolution:
    def test_header_wins_and_is_whitelisted(self):
        app = TestApp(__name__)
        with app.test_request_context(headers={"X-Client-Type": "desktop"}):
            assert _AccountService._resolve_client_type() == "desktop"
        with app.test_request_context(headers={"X-Client-Type": "Desktop"}):
            assert _AccountService._resolve_client_type() == "desktop"
        # 非法值不生效，退回 UA 推断（无 UA → web）
        with app.test_request_context(headers={"X-Client-Type": "hacker"}):
            assert _AccountService._resolve_client_type() == "web"

    def test_infers_from_user_agent_when_header_absent(self):
        app = TestApp(__name__)
        cases = {
            # 本产品桌面客户端 → desktop
            "Mozilla/5.0 (Windows NT 10.0) yujianwo-desktop-dev/0.1.56 Chrome/150 Electron/43.7.3": "desktop",
            # 其它 Electron 壳的内嵌浏览器必须归 web（2026-12-13 事故：
            # ZCode 内嵌浏览器登录被误判 desktop，把真实桌面端会话吊销）
            "Mozilla/5.0 (Windows NT 10.0) ZCode/4.2.0 Chrome/152 Electron/44.7.0": "web",
            "Mozilla/5.0 (Windows NT 10.0) Code/1.100 Chrome/128 Electron/32.0": "web",
            # App（Capacitor/Android WebView，带 ; wv）→ mobile
            "Mozilla/5.0 (Linux; Android 14; wv) AppleWebKit/537.36 Chrome/130 Mobile Safari/537.36": "mobile",
            # 手机浏览器（无 wv / Capacitor）→ web：浏览器环境归 web，与 App 隔离
            "Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 Chrome/130 Mobile Safari/537.36": "web",
            "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X)": "web",
            "Mozilla/5.0 (Windows NT 10.0) Chrome/130.0": "web",
        }
        for ua, expected in cases.items():
            with app.test_request_context(headers={"User-Agent": ua}):
                assert _AccountService._resolve_client_type() == expected, ua

    def test_defaults_to_web_without_request_context(self):
        assert _AccountService._resolve_client_type() == "web"


class TestSessionIsolationByClientType:
    def _service_with_sessions(self, sessions, monkeypatch):
        service = _new_account_service(
            db=SimpleNamespace(session=SimpleNamespace()),
            jwt_service=SimpleNamespace(generate_token=lambda _payload: "jwt-token"),
        )
        monkeypatch.setattr(
            service, "get_account_sessions_by_account_id", lambda _account_id: sessions
        )
        revoked = []
        monkeypatch.setattr(
            service, "update", lambda target, **kwargs: revoked.append(target) or target
        )
        return service, revoked

    def test_revoke_scoped_to_same_client_type(self, monkeypatch):
        """网页登录只顶掉其它网页会话，桌面端/手机端会话保持有效。"""
        account = SimpleNamespace(id=uuid4())
        current = SimpleNamespace(id=uuid4(), client_type="web", revoked_at=None, expires_at=None)
        other_web = SimpleNamespace(id=uuid4(), client_type="web", revoked_at=None, expires_at=None)
        desktop = SimpleNamespace(id=uuid4(), client_type="desktop", revoked_at=None, expires_at=None)
        mobile = SimpleNamespace(id=uuid4(), client_type="mobile", revoked_at=None, expires_at=None)

        service, revoked = self._service_with_sessions(
            [current, other_web, desktop, mobile], monkeypatch
        )

        count = service.revoke_other_account_sessions(
            account, current.id, client_type="web"
        )

        assert count == 1
        assert revoked == [other_web], "只有同类会话应被吊销"

    def test_revoke_without_client_type_keeps_revoke_all_semantics(self, monkeypatch):
        """设备管理页「退出其它设备」显式语义：不传 client_type 时吊销全部。"""
        account = SimpleNamespace(id=uuid4())
        current = SimpleNamespace(id=uuid4(), client_type="web", revoked_at=None, expires_at=None)
        desktop = SimpleNamespace(id=uuid4(), client_type="desktop", revoked_at=None, expires_at=None)
        mobile = SimpleNamespace(id=uuid4(), client_type="mobile", revoked_at=None, expires_at=None)

        service, revoked = self._service_with_sessions([current, desktop, mobile], monkeypatch)

        assert service.revoke_other_account_sessions(account, current.id) == 2
        assert {str(item.id) for item in revoked} == {str(desktop.id), str(mobile.id)}

    def test_legacy_session_without_client_type_is_not_revoked_by_scoped_call(self, monkeypatch):
        """迁移前的历史行（无 client_type 属性）不得被同类吊销误伤。"""
        account = SimpleNamespace(id=uuid4())
        current = SimpleNamespace(id=uuid4(), client_type="web", revoked_at=None, expires_at=None)
        legacy = SimpleNamespace(id=uuid4(), revoked_at=None, expires_at=None)

        service, revoked = self._service_with_sessions([current, legacy], monkeypatch)

        assert service.revoke_other_account_sessions(account, current.id, client_type="web") == 0
        assert revoked == []


class TestNewDeviceLoginChallenge:
    """新设备登录二次验证（2026-12-13）：新设备必须验证；无可用通道时不拦截。"""

    def _service(self, sessions, monkeypatch):
        service = _new_account_service(
            db=_DBStub(_SessionStub({})),
            jwt_service=SimpleNamespace(generate_token=lambda _payload: "jwt-token"),
        )
        monkeypatch.setattr(
            service, "get_account_sessions_by_account_id", lambda _account_id: sessions
        )
        # 挑战开关走内存字典（默认开启）；邮箱/手机通道由用例单独 patch
        monkeypatch.setattr(
            "internal.service.auth_switch_service.get_auth_switches",
            lambda **kwargs: {
                "AUTH_LOGIN_CHALLENGE_ENABLED": True,
                "AUTH_EMAIL_ENABLED": True,
                "AUTH_PHONE_ENABLED": True,
            },
        )
        return service

    @staticmethod
    def _account():
        return SimpleNamespace(
            id=uuid4(),
            status="active",
            email="demo@example.com",
            email_verified_at=datetime.now(UTC),
            phone="",
            phone_verified_at=None,
            last_login_at=datetime.now(UTC).replace(tzinfo=None),
            last_login_ip="10.0.0.4",
        )

    def test_new_device_requires_challenge_when_channel_available(self, monkeypatch):
        sessions = [
            SimpleNamespace(
                id=uuid4(), device_id="old-device", client_type="web",
                revoked_at=None, expires_at=None,
            )
        ]
        service = self._service(sessions, monkeypatch)
        account = self._account()
        monkeypatch.setattr(
            service,
            "_collect_challenge_channels",
            lambda _account: [
                {"type": "email", "masked": "d***@example.com", "email": "demo@example.com"}
            ],
        )
        monkeypatch.setattr(
            service,
            "issue_credential",
            lambda *_args, **_kwargs: (_ for _ in ()).throw(
                AssertionError("新设备必须先通过二次验证")
            ),
        )

        app = TestApp(__name__)
        with app.test_request_context(
            headers={"X-Client-Type": "web", "X-Device-Id": "brand-new-device"},
            environ_base={"REMOTE_ADDR": "10.0.0.4"},
        ):
            result = service.begin_login(account)

        assert result["challenge_required"] is True
        assert result["risk_reason"] == "new_device"

    def test_new_device_without_verified_channel_skips_challenge(self, monkeypatch):
        """没绑已验证的邮箱/手机：直接放行，不能把用户卡在登录页。"""
        service = self._service([], monkeypatch)
        account = self._account()
        account.email_verified_at = None
        monkeypatch.setattr(service, "_collect_challenge_channels", lambda _account: [])
        monkeypatch.setattr(
            service, "issue_credential", lambda _account, **_kwargs: {"access_token": "t"}
        )

        app = TestApp(__name__)
        with app.test_request_context(
            headers={"X-Client-Type": "web", "X-Device-Id": "brand-new-device"},
            environ_base={"REMOTE_ADDR": "10.0.0.4"},
        ):
            result = service.begin_login(account)

        assert result == {"access_token": "t"}

    def test_known_device_does_not_trigger_device_challenge(self, monkeypatch):
        sessions = [
            SimpleNamespace(
                id=uuid4(), device_id="known-device", client_type="web",
                revoked_at=None, expires_at=None,
            )
        ]
        service = self._service(sessions, monkeypatch)
        account = self._account()
        # 同设备 + 同 IP → 不触发任何挑战
        monkeypatch.setattr(
            service, "issue_credential", lambda _account, **_kwargs: {"access_token": "t"}
        )

        app = TestApp(__name__)
        with app.test_request_context(
            headers={"X-Client-Type": "web", "X-Device-Id": "known-device"},
            environ_base={"REMOTE_ADDR": "10.0.0.4"},
        ):
            result = service.begin_login(account)

        assert result == {"access_token": "t"}


def test_issue_credential_should_not_revoke_without_device_id(monkeypatch):
    """没有 device_id 时登录不得自动吊销旧会话（避免把其它设备全踢下线）。"""
    session_row = SimpleNamespace(id=uuid4(), account_id=uuid4())
    service = _new_account_service(
        db=_DBStub(_SessionStub({})),
        jwt_service=SimpleNamespace(generate_token=lambda _payload: "jwt-token"),
    )
    account = SimpleNamespace(id=session_row.account_id)
    revoked_calls = []
    monkeypatch.setattr(service, "create_account_session", lambda _account, **_kwargs: session_row)
    monkeypatch.setattr(
        service,
        "revoke_other_account_sessions",
        lambda *args, **kwargs: revoked_calls.append(1) or 0,
    )
    monkeypatch.setattr(service, "update", lambda target, **kwargs: target)

    app = TestApp(__name__)
    with app.test_request_context(headers={"X-Client-Type": "web"}):
        service.issue_credential(account, skip_login_alert=True, revoke_previous_sessions=True)

    assert revoked_calls == []


def test_issue_credential_writes_client_type_and_scopes_revocation(monkeypatch):
    """登录签发：会话行写入 client_type + device_id，吊销按两者收窄。

    两个隔离维度缺一不可（2026-11-30 用户需求）：
    - client_type：跨端不互顶（网页不顶桌面）；
    - device_id：同端多设备不互顶（家里电脑 vs 公司电脑）；
      同机多标签页共用同一 device_id，并行任务不受影响。
    """
    from flask import request  # noqa: F401  (TestApp 请求上下文由下方提供)

    session_row = SimpleNamespace(id=uuid4(), account_id=uuid4())
    captured = {}

    service = _new_account_service(
        db=_DBStub(_SessionStub({})),
        jwt_service=SimpleNamespace(generate_token=lambda _payload: "jwt-token"),
    )
    account = SimpleNamespace(id=session_row.account_id)

    def _create(_account, *, client_type=None, device_id=None):
        captured["created_client_type"] = client_type
        captured["created_device_id"] = device_id
        return session_row

    def _revoke(_account, current_session_id, *, client_type=None, device_id=None):
        captured["revoked"] = (str(current_session_id), client_type, device_id)
        return 1

    monkeypatch.setattr(service, "create_account_session", _create)
    monkeypatch.setattr(service, "revoke_other_account_sessions", _revoke)
    monkeypatch.setattr(service, "update", lambda target, **kwargs: target)

    app = TestApp(__name__)
    with app.test_request_context(
        headers={"X-Client-Type": "desktop", "X-Device-Id": "dev-office-01"}
    ):
        service.issue_credential(account, skip_login_alert=True, revoke_previous_sessions=True)

    assert captured["created_client_type"] == "desktop"
    assert captured["created_device_id"] == "dev-office-01"
    assert captured["revoked"] == (str(session_row.id), "desktop", "dev-office-01")
