"""账号鉴权路由模块（从 asgi_app.py 拆分）：/account/*、/auth/*、/oauth/*、/upload-files/*。"""
from uuid import UUID

from quart import Response, request

from app.http import support as _support
from app.http.support import (
    _err,
    _int_arg,
    _json_resp,
    _ok,
    _ok_msg,
    _resolve_account,
    _to_thread,
)
from internal.exception import FailException, NotFoundException, ValidateErrorException
from internal.service.account_service import AccountService
from internal.service.account_setting_service import AccountSettingService
from internal.service.jwt_service import JwtService
from internal.lib.helper import datetime_to_timestamp

_registered = False


def _privacy_status_payload(status: dict) -> dict:
    def _optional_timestamp(value):
        # 契约：未设置/未锁定必须是 null（前端模型为 number|null），不能把 None 转成 0
        return None if value is None else datetime_to_timestamp(value)

    return {
        "enabled": bool(status.get("enabled", False)),
        "pin_set_at": _optional_timestamp(status.get("pin_set_at")),
        "locked_until": _optional_timestamp(status.get("locked_until")),
    }


def _validation_error_response(error: ValidateErrorException) -> Response:
    """把服务层字段级校验错误映射为 HTTP 400 + validate_error。"""
    return _json_resp(
        code="validate_error",
        message=error.message,
        data=error.data if isinstance(error.data, dict) else {},
        status=400,
    )


def _optional_uuid_arg(name: str):
    """解析可选 UUID query 参数；非法值返回 400 invalid_param 响应。"""
    raw = (request.args.get(name) or "").strip()
    if not raw:
        return None, None
    try:
        return UUID(str(raw)), None
    except (ValueError, TypeError, AttributeError):
        message = f"{name} 参数格式非法"
        return None, _json_resp(
            code="invalid_param",
            message=message,
            data={name: [message]},
            status=400,
        )


def _current_session_id_from_token() -> UUID | None:
    """从 Authorization Bearer token 中解析当前会话 id（jti）；解析失败返回 None。"""
    auth_header = request.headers.get("Authorization") or ""
    if not auth_header.lower().startswith("bearer "):
        return None
    try:
        payload = JwtService.parse_token(auth_header[7:].strip())
    except Exception:
        return None
    if payload.get("realm") == "admin":
        return None
    try:
        return UUID(str(payload.get("jti")))
    except (TypeError, ValueError, AttributeError):
        return None


def _get_service(cls):
    return _support._get_service(cls)


def register_routes(quart_app):
    global _registered
    if _registered:
        return
    _registered = True

    @quart_app.get("/account")
    async def async_get_current_user() -> Response:
        """async 获取当前账号信息。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.schema.account_schema import GetCurrentUserResp
        from internal.lib.mask_utils import mask_phone

        account_service = _get_service(AccountService)
        setting_service = _get_service(AccountSettingService)
        try:
            setting = await _to_thread(setting_service.get_or_none, account)
        except Exception:
            # 迁移未执行/设置表暂不可用时，账号基础信息仍应可用（主题回退本地缓存）
            setting = None
        theme = (
            setting.theme
            if setting is not None and setting.theme in setting_service.THEME_IDS
            else None
        )
        privacy_enabled = bool(
            setting is not None
            and setting.privacy_pin_hash
            and setting.privacy_pin_salt
        )
        # 短信审批通道是否就绪（未配置即停机：就绪前审批页不显示短信开关，避免误导）
        sms_notify_available = False
        try:
            from internal.service.sms_service import SmsService

            sms_notify_available = await _to_thread(
                _get_service(SmsService).is_notification_ready
            )
        except Exception:
            sms_notify_available = False
        data = {
            "id": account.id,
            "name": account.name,
            "username": account.username or "",
            "user_no": account.user_no or "",
            "user_no_changed_at": getattr(account, "user_no_changed_at", None),
            "email": account.email,
            "email_verified": account.email_verified_at is not None,
            "phone": mask_phone(account.phone),
            "phone_verified": account.phone_verified_at is not None,
            "sms_notify_enabled": bool(getattr(account, "sms_notify_enabled", True)),
            "sms_notify_available": sms_notify_available,
            "avatar": account.avatar,
            "last_login_at": account.last_login_at,
            "last_login_ip": account.last_login_ip,
            "last_login_location": await _to_thread(
                account_service.resolve_ip_location, account.last_login_ip
            ),
            "created_at": account.created_at,
            "password_set": account.is_password_set,
            "theme": theme,
            "privacy_enabled": privacy_enabled,
            "oauth_bindings": await _to_thread(
                account_service.get_account_oauth_bindings, account
            ),
        }
        return _ok(GetCurrentUserResp().dump(data))

    @quart_app.post("/account/password")
    async def async_update_password() -> Response:
        """async 更新账号密码。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        payload = await request.get_json(force=True) or {}
        current_password = str(payload.get("current_password") or "")
        new_password = str(payload.get("new_password") or "")
        if not current_password or not new_password:
            return _err("invalid_param", "当前密码与新密码不能为空", 400)

        try:
            await _to_thread(
                _get_service(AccountService).change_password,
                account,
                current_password,
                new_password,
            )
        except ValidateErrorException as exc:
            return _validation_error_response(exc)
        return _ok_msg("更新账号密码成功")

    @quart_app.post("/account/sms-notify")
    async def async_update_sms_notify() -> Response:
        """更新短信通知开关（审批页：默认开启，可关闭；手机 APP 审批页复用同一接口）。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        payload = await request.get_json(force=True, silent=True) or {}
        enabled = payload.get("enabled")
        if not isinstance(enabled, bool):
            return _json_resp(
                code="validate_error",
                message="enabled 必须为布尔值",
                data={"enabled": ["enabled 必须为布尔值"]},
                status=400,
            )
        account_service = _get_service(AccountService)
        await _to_thread(account_service.update, account, sms_notify_enabled=enabled)
        return _ok({"sms_notify_enabled": enabled})

    @quart_app.post("/account/name")
    async def async_update_name() -> Response:
        """async 更新账号名称。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        payload = await request.get_json(force=True) or {}
        name = str(payload.get("name") or "")
        try:
            await _to_thread(_get_service(AccountService).update_account, account, name=name)
        except ValidateErrorException as exc:
            return _validation_error_response(exc)
        return _ok_msg("更新账号名称成功")

    @quart_app.post("/account/user-no")
    async def async_update_user_no() -> Response:
        """async 修改用户ID（仅数字、6~32 位、首位非 0、全局唯一、自然月限一次）。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        payload = await request.get_json(force=True) or {}
        user_no = str(payload.get("user_no") or "")
        try:
            await _to_thread(_get_service(AccountService).update_user_no, account, user_no)
        except ValidateErrorException as exc:
            return _validation_error_response(exc)

        from internal.schema.account_schema import _resolve_user_no_next_change_at

        return _ok({
            "user_no": account.user_no or "",
            "user_no_next_change_at": _resolve_user_no_next_change_at(
                getattr(account, "user_no_changed_at", None)
            ),
        })

    @quart_app.post("/account/avatar")
    async def async_update_avatar() -> Response:
        """async 更新账号头像（avatar 为空串表示清空头像）。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        payload = await request.get_json(force=True) or {}
        avatar = str(payload.get("avatar") or "")
        try:
            await _to_thread(_get_service(AccountService).update_account, account, avatar=avatar)
        except ValidateErrorException as exc:
            return _validation_error_response(exc)
        return _ok_msg("更新账号头像成功")

    @quart_app.post("/account/theme")
    async def async_update_theme() -> Response:
        """更新账号主题（跨设备跟随）。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        payload = await request.get_json(force=True, silent=True) or {}
        theme = str(payload.get("theme") or "").strip()
        saved = await _to_thread(
            _get_service(AccountSettingService).set_theme, account, theme
        )
        return _ok({"theme": saved})

    # ------------------------------------------------------------------
    # 声纹（语音唤醒）：只存特征向量，原始录音不出设备
    # ------------------------------------------------------------------
    @quart_app.get("/account/voiceprint")
    async def async_get_voiceprint_status() -> Response:
        """查询声纹录入状态（不含向量本身）。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.service.account_voiceprint_service import AccountVoiceprintService

        status = await _to_thread(
            _get_service(AccountVoiceprintService).get_status, account
        )
        return _ok(status)

    @quart_app.get("/account/voiceprint/vector")
    async def async_get_voiceprint_vector() -> Response:
        """下发声纹向量（base64 float32 字节），供桌面端缓存后本机比对。

        这是生物特征明文：仅账号本人可读（JWT 鉴权），服务端不落明文、不写日志。
        """
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.service.account_voiceprint_service import AccountVoiceprintService

        try:
            payload = await _to_thread(
                _get_service(AccountVoiceprintService).get_vector, account
            )
        except ValidateErrorException as exc:
            return _validation_error_response(exc)
        return _ok(payload)

    @quart_app.put("/account/voiceprint")
    async def async_save_voiceprint() -> Response:
        """保存/覆盖声纹向量（由桌面端本机提取后上传，不接收原始录音）。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        payload = await request.get_json(force=True, silent=True) or {}
        from internal.service.account_voiceprint_service import AccountVoiceprintService

        try:
            status = await _to_thread(
                _get_service(AccountVoiceprintService).save_vector,
                account,
                embedding=str(payload.get("embedding") or ""),
                dimension=payload.get("dimension") or 0,
                model_name=str(payload.get("model_name") or ""),
                sample_count=payload.get("sample_count") or 1,
            )
        except ValidateErrorException as exc:
            return _validation_error_response(exc)
        return _ok(status)

    @quart_app.delete("/account/voiceprint")
    async def async_delete_voiceprint() -> Response:
        """删除声纹（幂等）。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.service.account_voiceprint_service import AccountVoiceprintService

        status = await _to_thread(
            _get_service(AccountVoiceprintService).delete, account
        )
        return _ok(status)

    @quart_app.get("/account/ai-watermark")
    async def async_get_ai_watermark() -> Response:
        """查询「生成内容带 AI 水印」开关（默认关闭）。

        默认关闭是刻意的：生成的海报/图片是用户要直接拿去用的商业素材，
        烧上「AI生成」角标等于不可用。需要合规声明时由用户在设置里主动打开。
        """
        account, err = await _resolve_account()
        if err is not None:
            return err

        enabled = await _to_thread(
            _get_service(AccountSettingService).get_ai_watermark, account
        )
        return _ok({"enabled": enabled})

    @quart_app.post("/account/ai-watermark")
    async def async_set_ai_watermark() -> Response:
        """开关「生成内容带 AI 水印」。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        payload = await request.get_json(force=True, silent=True) or {}
        try:
            saved = await _to_thread(
                _get_service(AccountSettingService).set_ai_watermark,
                account,
                payload.get("enabled"),
            )
        except FailException as exc:
            return _err(str(exc))
        return _ok({"enabled": saved})

    @quart_app.get("/account/privacy")
    async def async_get_privacy_status() -> Response:
        """查询隐私密码状态（不返回哈希）。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        status = await _to_thread(
            _get_service(AccountSettingService).privacy_status, account
        )
        return _ok(_privacy_status_payload(status))

    @quart_app.post("/account/privacy/setup")
    async def async_setup_privacy() -> Response:
        """首次设置或修改隐私密码。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        payload = await request.get_json(force=True, silent=True) or {}
        status = await _to_thread(
            _get_service(AccountSettingService).setup_privacy_pin,
            account,
            str(payload.get("pin") or ""),
            current_pin=str(payload.get("current_pin") or ""),
        )
        return _ok(_privacy_status_payload(status))

    @quart_app.post("/account/privacy/change")
    async def async_change_privacy() -> Response:
        """修改隐私密码。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        payload = await request.get_json(force=True, silent=True) or {}
        status = await _to_thread(
            _get_service(AccountSettingService).change_privacy_pin,
            account,
            str(payload.get("current_pin") or ""),
            str(payload.get("new_pin") or ""),
        )
        return _ok(_privacy_status_payload(status))

    @quart_app.post("/account/privacy/disable")
    async def async_disable_privacy() -> Response:
        """关闭隐私密码（需验证当前密码）。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        payload = await request.get_json(force=True, silent=True) or {}
        status = await _to_thread(
            _get_service(AccountSettingService).disable_privacy,
            account,
            str(payload.get("pin") or ""),
        )
        return _ok(_privacy_status_payload(status))

    @quart_app.post("/account/privacy/verify")
    async def async_verify_privacy() -> Response:
        """验证隐私密码并签发短期解锁令牌。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        payload = await request.get_json(force=True, silent=True) or {}
        service = _get_service(AccountSettingService)
        await _to_thread(
            service.verify_privacy_pin, account, str(payload.get("pin") or "")
        )
        token_payload = await _to_thread(
            service.issue_unlock_token,
            account,
            scope=str(payload.get("scope") or "memory"),
        )
        return _ok({
            "enabled": True,
            "token": token_payload.get("token", ""),
            "scope": token_payload.get("scope", ""),
            "expires_at": datetime_to_timestamp(token_payload.get("expires_at")),
        })

    @quart_app.post("/account/privacy/reset/send-code")
    async def async_send_privacy_reset_code() -> Response:
        """向当前绑定邮箱发送隐私密码重置验证码。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        await _to_thread(_get_service(AccountSettingService).send_reset_code, account)
        return _ok_msg("验证码已发送到当前绑定邮箱")

    @quart_app.post("/account/privacy/reset")
    async def async_reset_privacy() -> Response:
        """用邮箱验证码重置隐私密码（忘记密码的唯一自助通道）。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        payload = await request.get_json(force=True, silent=True) or {}
        status = await _to_thread(
            _get_service(AccountSettingService).reset_privacy_pin,
            account,
            str(payload.get("code") or ""),
            str(payload.get("new_pin") or ""),
        )
        return _ok(_privacy_status_payload(status))

    @quart_app.post("/account/email/send-code")
    async def async_send_change_email_code() -> Response:
        """async 发送换绑邮箱验证码。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        payload = await request.get_json(force=True) or {}
        email = str(payload.get("email") or "")
        if not email:
            return _err("invalid_param", "邮箱不能为空", 400)

        await _to_thread(
            _get_service(AccountService).send_change_email_code, account, email
        )
        return _ok_msg("验证码已发送到新邮箱,请查收")

    @quart_app.post("/account/email")
    async def async_update_email() -> Response:
        """async 更新绑定邮箱。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        payload = await request.get_json(force=True) or {}
        email = str(payload.get("email") or "")
        code = str(payload.get("code") or "")
        current_password = str(payload.get("current_password") or "")
        if not email or not code:
            return _err("invalid_param", "邮箱与验证码不能为空", 400)

        await _to_thread(
            _get_service(AccountService).update_email,
            account,
            email,
            code,
            current_password,
        )
        return _ok_msg("绑定邮箱更新成功")

    @quart_app.get("/account/sessions")
    async def async_get_account_sessions() -> Response:
        """async 获取账号登录会话列表。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.schema.account_schema import GetAccountSessionsResp

        current_session_id, invalid = _optional_uuid_arg("session_id")
        if invalid is not None:
            return invalid
        sessions = await _to_thread(
            _get_service(AccountService).get_account_sessions,
            account,
            current_session_id,
        )
        return _ok(
            GetAccountSessionsResp().dump(
                {
                    "session_capable": current_session_id is not None,
                    "current_session_id": current_session_id,
                    "sessions": sessions,
                }
            )
        )

    @quart_app.get("/account/login-history")
    async def async_get_account_login_history() -> Response:
        """async 获取账号登录历史。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.schema.account_schema import GetAccountLoginHistoryResp

        current_session_id, invalid = _optional_uuid_arg("session_id")
        if invalid is not None:
            return invalid

        history = await _to_thread(
            _get_service(AccountService).get_account_login_history,
            account,
            current_session_id,
            status=request.args.get("status") or None,
            search=request.args.get("search") or None,
            current_page=_int_arg("current_page", 1),
            page_size=_int_arg("page_size", 20),
        )
        return _ok(GetAccountLoginHistoryResp().dump(history))

    @quart_app.post("/account/sessions/revoke-others")
    async def async_revoke_other_account_sessions() -> Response:
        """async 撤销其他登录会话。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        current_session_id, invalid = _optional_uuid_arg("session_id")
        if invalid is not None:
            return invalid
        await _to_thread(
            _get_service(AccountService).revoke_other_account_sessions,
            account,
            current_session_id,
        )
        return _ok_msg("其他登录设备已全部下线")

    @quart_app.post("/account/sessions/<uuid:session_id>/revoke")
    async def async_revoke_account_session(session_id) -> Response:
        """async 撤销指定登录会话。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        current_session_id, invalid = _optional_uuid_arg("session_id")
        if invalid is not None:
            return invalid
        await _to_thread(
            _get_service(AccountService).revoke_account_session,
            account,
            session_id,
            current_session_id=current_session_id,
        )
        return _ok_msg("登录设备已下线")

    @quart_app.post("/account/oauth/<string:provider_name>/unbind")
    async def async_unbind_oauth(provider_name) -> Response:
        """async 解绑第三方登录。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.service.oauth_service import OAuthService

        await _to_thread(
            _get_service(OAuthService).unbind_oauth, account, provider_name
        )
        return _ok_msg("解绑第三方账号成功")

    @quart_app.post("/account/security/send-bind-phone-code")
    async def async_send_bind_phone_code() -> Response:
        """async 发送绑定手机号验证码。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        payload = await request.get_json(force=True, silent=True) or {}
        phone = str(payload.get("phone") or "").strip()
        if not phone:
            return _json_resp(
                code="validate_error",
                message="手机号不能为空",
                data={"phone": ["手机号不能为空"]},
                status=400,
            )
        phone = _get_service(AccountService).normalize_phone(phone)
        if not _get_service(AccountService).is_valid_phone(phone):
            return _json_resp(
                code="validate_error",
                message="手机号格式不正确",
                data={"phone": ["手机号格式不正确"]},
                status=400,
            )
        await _to_thread(
            _get_service(AccountService).send_bind_phone_code, account, phone=phone
        )
        return _ok_msg("验证码已发送")

    @quart_app.post("/account/security/bind-phone")
    async def async_bind_phone() -> Response:
        """async 绑定手机号。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        payload = await request.get_json(force=True, silent=True) or {}
        phone = str(payload.get("phone") or "").strip()
        code = str(payload.get("code") or "")
        if not phone or not code:
            return _json_resp(
                code="validate_error",
                message="手机号与验证码不能为空",
                data={"phone": ["手机号与验证码不能为空"]},
                status=400,
            )
        phone = _get_service(AccountService).normalize_phone(phone)
        if not _get_service(AccountService).is_valid_phone(phone):
            return _json_resp(
                code="validate_error",
                message="手机号格式不正确",
                data={"phone": ["手机号格式不正确"]},
                status=400,
            )
        await _to_thread(
            _get_service(AccountService).bind_phone, account, phone=phone, code=code
        )
        return _ok_msg("手机号绑定成功")

    @quart_app.post("/account/security/unbind-phone")
    async def async_unbind_phone() -> Response:
        """async 解绑手机号。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        payload = await request.get_json(force=True, silent=True) or {}
        code = str(payload.get("code") or "")
        if not code:
            return _json_resp(
                code="validate_error",
                message="验证码不能为空",
                data={"code": ["验证码不能为空"]},
                status=400,
            )
        await _to_thread(_get_service(AccountService).unbind_phone, account, code=code)
        return _ok_msg("手机号解绑成功")

    @quart_app.post("/account/security/send-verify-email-code")
    async def async_send_verify_email_code() -> Response:
        """async 发送邮箱验证码。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        await _to_thread(_get_service(AccountService).send_verify_email_code, account)
        return _ok_msg("验证码已发送")

    @quart_app.post("/account/security/verify-email")
    async def async_verify_email() -> Response:
        """async 验证邮箱。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        payload = await request.get_json(force=True, silent=True) or {}
        code = str(payload.get("code") or "")
        if not code:
            return _json_resp(
                code="validate_error",
                message="验证码不能为空",
                data={"code": ["验证码不能为空"]},
                status=400,
            )
        await _to_thread(_get_service(AccountService).verify_email, account, code=code)
        return _ok_msg("邮箱验证成功")

    @quart_app.get("/auth/login-methods")
    async def async_login_methods() -> Response:
        """获取当前启用的登录方式开关。"""
        payload = await _to_thread(_get_service(AccountService).login_methods)
        return _ok(payload)

    @quart_app.post("/auth/password-login")
    async def async_password_login() -> Response:
        """async 账号密码登录。"""
        from internal.schema.auth_schema import PasswordLoginResp

        payload = await request.get_json(force=True, silent=True) or {}
        identifier = str(payload.get("identifier") or payload.get("email") or "").strip()
        password = str(payload.get("password") or "")
        if not identifier or not password:
            return _json_resp(
                code="validate_error",
                message="账号与密码不能为空",
                data={"identifier": ["账号与密码不能为空"]},
                status=400,
            )
        try:
            credential = await _to_thread(
                _get_service(AccountService).password_login, identifier, password
            )
        except ValidateErrorException as exc:
            return _validation_error_response(exc)
        return _ok(PasswordLoginResp().dump(credential))

    @quart_app.post("/auth/register/prepare")
    async def async_prepare_register() -> Response:
        """async 发送注册验证码。"""
        payload = await request.get_json(force=True, silent=True) or {}
        email = str(payload.get("email") or "").strip()
        password = str(payload.get("password") or "")
        if not email or not password:
            return _json_resp(
                code="validate_error",
                message="邮箱与密码不能为空",
                data={"email": ["邮箱与密码不能为空"]},
                status=400,
            )
        try:
            await _to_thread(
                _get_service(AccountService).prepare_register,
                email,
                password,
                username=str(payload.get("username") or "").strip() or None,
            )
        except ValidateErrorException as exc:
            return _validation_error_response(exc)
        return _ok_msg("验证码已发送到您的邮箱,请查收")

    @quart_app.post("/auth/register/direct")
    async def async_direct_register() -> Response:
        """async 直接注册（无需邮箱验证码）。"""
        from internal.schema.auth_schema import PasswordLoginResp

        payload = await request.get_json(force=True, silent=True) or {}
        username = str(payload.get("username") or "").strip()
        password = str(payload.get("password") or "")
        if not username or not password:
            return _json_resp(
                code="validate_error",
                message="用户名与密码不能为空",
                data={"username": ["用户名与密码不能为空"]},
                status=400,
            )
        try:
            credential = await _to_thread(
                _get_service(AccountService).direct_register,
                username,
                password,
                str(payload.get("invite_code") or "").strip(),
                phone=str(payload.get("phone") or "").strip(),
                phone_code=str(payload.get("phone_code") or "").strip(),
            )
        except ValidateErrorException as exc:
            return _validation_error_response(exc)
        return _ok(PasswordLoginResp().dump(credential))

    @quart_app.post("/auth/register/verify")
    async def async_verify_register() -> Response:
        """async 校验注册验证码并创建账号。"""
        from internal.schema.auth_schema import PasswordLoginResp

        payload = await request.get_json(force=True, silent=True) or {}
        email = str(payload.get("email") or "").strip()
        password = str(payload.get("password") or "")
        code = str(payload.get("code") or "")
        if not email or not password or not code:
            return _json_resp(
                code="validate_error",
                message="邮箱/密码/验证码不能为空",
                data={"email": ["邮箱/密码/验证码不能为空"]},
                status=400,
            )
        try:
            credential = await _to_thread(
                _get_service(AccountService).register_by_email_code,
                email,
                password,
                code,
                str(payload.get("username") or "").strip() or None,
                str(payload.get("invite_code") or "").strip(),
                phone=str(payload.get("phone") or "").strip(),
                phone_code=str(payload.get("phone_code") or "").strip(),
            )
        except ValidateErrorException as exc:
            return _validation_error_response(exc)
        return _ok(PasswordLoginResp().dump(credential))

    @quart_app.get("/auth/register/invite-info")
    async def async_register_invite_info() -> Response:
        """校验邀请码有效性并返回注册必填状态（扫码/分享链接预填用）。"""
        from internal.schema.distribution_schema import InviteInfoResp
        from internal.service.distribution_service import DistributionService

        code = str(request.args.get("code") or "").strip()
        result = await _to_thread(_get_service(DistributionService).invite_info, code)
        return _ok(InviteInfoResp().dump(result))

    @quart_app.post("/auth/logout")
    async def async_auth_logout() -> Response:
        """async 退出登录。

        吊销当前 Bearer token 绑定的会话（jti）；无凭证/凭证已失效时保持幂等成功。
        """
        account, err = await _resolve_account()
        if err is None and account is not None:
            target_session_id = _current_session_id_from_token()
            if target_session_id is not None:
                try:
                    await _to_thread(
                        _get_service(AccountService).revoke_account_session,
                        account,
                        target_session_id,
                        current_session_id=target_session_id,
                        allow_current=True,
                    )
                except NotFoundException:
                    # 会话已不存在/已吊销：登出保持幂等
                    pass
        return _ok_msg("退出登录成功")

    @quart_app.post("/auth/send-reset-code")
    async def async_send_reset_code() -> Response:
        """async 发送密码重置验证码。"""
        payload = await request.get_json(force=True, silent=True) or {}
        email = str(payload.get("email") or "").strip()
        if not email:
            return _json_resp(
                code="validate_error",
                message="邮箱不能为空",
                data={"email": ["邮箱不能为空"]},
                status=400,
            )
        await _to_thread(_get_service(AccountService).send_reset_code, email)
        return _ok_msg("如果该邮箱已注册，验证码已发送，请查收")

    @quart_app.post("/auth/reset-password")
    async def async_reset_password() -> Response:
        """async 重置密码。"""
        payload = await request.get_json(force=True, silent=True) or {}
        email = str(payload.get("email") or "").strip()
        code = str(payload.get("code") or "")
        new_password = str(payload.get("new_password") or "")
        if not email or not code or not new_password:
            return _json_resp(
                code="validate_error",
                message="邮箱/验证码/新密码不能为空",
                data={"email": ["邮箱/验证码/新密码不能为空"]},
                status=400,
            )
        try:
            await _to_thread(
                _get_service(AccountService).reset_password, email, code, new_password
            )
        except ValidateErrorException as exc:
            return _validation_error_response(exc)
        return _ok_msg("密码重置成功,请使用新密码登录")

    @quart_app.post("/auth/login-challenge/verify")
    async def async_verify_login_challenge() -> Response:
        """async 完成异常登录的二次验证码校验。"""
        from internal.schema.auth_schema import PasswordLoginResp

        payload = await request.get_json(force=True, silent=True) or {}
        challenge_id = str(payload.get("challenge_id") or "")
        code = str(payload.get("code") or "")
        channel = str(payload.get("channel") or "").strip()
        if not challenge_id or not code:
            return _json_resp(
                code="validate_error",
                message="challenge_id 与验证码不能为空",
                data={"challenge_id": ["challenge_id 与验证码不能为空"]},
                status=400,
            )
        credential = await _to_thread(
            _get_service(AccountService).verify_login_challenge,
            challenge_id,
            code,
            channel=channel,
        )
        return _ok(PasswordLoginResp().dump(credential))

    @quart_app.post("/auth/login-challenge/resend")
    async def async_resend_login_challenge() -> Response:
        """async 重发异常登录的二次验证码。"""
        payload = await request.get_json(force=True, silent=True) or {}
        challenge_id = str(payload.get("challenge_id") or "")
        channel = str(payload.get("channel") or "").strip()
        if not challenge_id or not channel:
            return _json_resp(
                code="validate_error",
                message="challenge_id 与 channel 不能为空",
                data={"challenge_id": ["challenge_id 与 channel 不能为空"]},
                status=400,
            )
        result = await _to_thread(
            _get_service(AccountService).resend_login_challenge,
            challenge_id,
            channel=channel,
        )
        return _ok(result)

    @quart_app.post("/auth/send-code")
    async def async_send_code() -> Response:
        """async 统一验证码发送入口（邮箱/手机号通道）。"""
        from internal.service.email_service import EmailService

        allowed_scenes = {
            "login_challenge",
            "phone_register",
            "phone_login",
            "phone_bind",
            "email_login",
            "email_verify",
            "password_reset",
            "change_email",
            "register",
        }
        payload = await request.get_json(force=True, silent=True) or {}
        scene = str(payload.get("scene") or "").strip()
        if scene not in allowed_scenes:
            return _json_resp(
                code="validate_error",
                message="scene 不合法",
                data={"scene": [f"scene 仅支持 {'/'.join(sorted(allowed_scenes))}"]},
                status=400,
            )
        email = str(payload.get("email") or "").strip()
        phone = str(payload.get("phone") or "").strip()
        if scene == "login_challenge":
            challenge_id = str(payload.get("challenge_id") or "").strip()
            channel = str(payload.get("channel") or "").strip()
            if not challenge_id or not channel:
                return _json_resp(
                    code="validate_error",
                    message="challenge_id 与 channel 不能为空",
                    data={"challenge_id": ["challenge_id 与 channel 不能为空"]},
                    status=400,
                )
            result = await _to_thread(
                _get_service(AccountService).send_login_challenge_code,
                challenge_id,
                channel=channel,
            )
            return _ok(result)
        if phone:
            phone = _get_service(AccountService).normalize_phone(phone)
            if not _get_service(AccountService).is_valid_phone(phone):
                return _json_resp(
                    code="validate_error",
                    message="手机号格式不正确",
                    data={"phone": ["手机号格式不正确"]},
                    status=400,
                )
        if not email and not phone:
            return _json_resp(
                code="validate_error",
                message="email/phone 至少提供一个",
                data={"email": ["email/phone 至少提供一个"]},
                status=400,
            )
        await _to_thread(
            _get_service(EmailService).send_code,
            scene,
            email=email or None,
            phone=phone or None,
        )
        return _ok_msg("验证码已发送")

    @quart_app.post("/auth/phone-code-login")
    async def async_phone_code_login() -> Response:
        """async 手机号验证码登录。"""
        from internal.schema.auth_schema import PasswordLoginResp

        payload = await request.get_json(force=True, silent=True) or {}
        phone = str(payload.get("phone") or "").strip()
        code = str(payload.get("code") or "")
        if not phone or not code:
            return _json_resp(
                code="validate_error",
                message="手机号与验证码不能为空",
                data={"phone": ["手机号与验证码不能为空"]},
                status=400,
            )
        phone = _get_service(AccountService).normalize_phone(phone)
        if not _get_service(AccountService).is_valid_phone(phone):
            return _json_resp(
                code="validate_error",
                message="手机号格式不正确",
                data={"phone": ["手机号格式不正确"]},
                status=400,
            )
        credential = await _to_thread(
            _get_service(AccountService).phone_code_login, phone, code
        )
        return _ok(PasswordLoginResp().dump(credential))

    @quart_app.post("/auth/email-code-login")
    async def async_email_code_login() -> Response:
        """async 邮箱验证码登录。"""
        from internal.schema.auth_schema import PasswordLoginResp

        payload = await request.get_json(force=True, silent=True) or {}
        email = str(payload.get("email") or "").strip()
        code = str(payload.get("code") or "")
        if not email or not code:
            return _json_resp(
                code="validate_error",
                message="邮箱与验证码不能为空",
                data={"email": ["邮箱与验证码不能为空"]},
                status=400,
            )
        credential = await _to_thread(
            _get_service(AccountService).email_code_login, email, code
        )
        return _ok(PasswordLoginResp().dump(credential))

    @quart_app.post("/auth/register/phone-prepare")
    async def async_phone_register_prepare() -> Response:
        """async 手机号注册：发送注册验证码。"""
        from internal.service.email_service import EmailService

        payload = await request.get_json(force=True, silent=True) or {}
        phone = str(payload.get("phone") or "").strip()
        if not phone:
            return _json_resp(
                code="validate_error",
                message="手机号不能为空",
                data={"phone": ["手机号不能为空"]},
                status=400,
            )
        phone = _get_service(AccountService).normalize_phone(phone)
        if not _get_service(AccountService).is_valid_phone(phone):
            return _json_resp(
                code="validate_error",
                message="手机号格式不正确",
                data={"phone": ["手机号格式不正确"]},
                status=400,
            )
        await _to_thread(
            _get_service(EmailService).send_code,
            EmailService.PHONE_REGISTER_SCENE,
            email=None,
            phone=phone,
        )
        return _ok_msg("验证码已发送")

    @quart_app.post("/auth/register/phone-verify")
    async def async_phone_register_verify() -> Response:
        """async 手机号注册：校验验证码并创建账号。"""
        from internal.schema.auth_schema import PasswordLoginResp

        payload = await request.get_json(force=True, silent=True) or {}
        phone = str(payload.get("phone") or "").strip()
        code = str(payload.get("code") or "")
        username = str(payload.get("username") or "").strip()
        password = str(payload.get("password") or "")
        invite_code = str(payload.get("invite_code") or "").strip()
        if not phone or not code:
            return _json_resp(
                code="validate_error",
                message="手机号与验证码不能为空",
                data={"phone": ["手机号与验证码不能为空"]},
                status=400,
            )
        phone = _get_service(AccountService).normalize_phone(phone)
        if not _get_service(AccountService).is_valid_phone(phone):
            return _json_resp(
                code="validate_error",
                message="手机号格式不正确",
                data={"phone": ["手机号格式不正确"]},
                status=400,
            )
        credential = await _to_thread(
            _get_service(AccountService).phone_register,
            phone=phone,
            code=code,
            username=username,
            password=password,
            invite_code=invite_code,
        )
        return _ok(PasswordLoginResp().dump(credential))

    @quart_app.get("/oauth/<string:provider_name>")
    async def async_oauth_provider(provider_name) -> Response:
        """async OAuth 授权入口（返回重定向地址）。"""
        from internal.service import OAuthService

        oauth = await _to_thread(
            _get_service(OAuthService).get_oauth_by_provider_name, provider_name
        )
        redirect_url = await _to_thread(oauth.get_authorization_url)
        return _ok({"redirect_url": redirect_url})

    @quart_app.post("/oauth/authorize/<string:provider_name>")
    async def async_oauth_authorize(provider_name) -> Response:
        """async OAuth 授权回调。"""
        from internal.schema.oauth_schema import AuthorizeResp
        from internal.service import OAuthService

        data = await request.get_json(force=True, silent=True) or {}
        code = str(data.get("code") or request.args.get("code") or "")
        if not code:
            return _json_resp(
                code="validate_error",
                message="授权 code 不能为空",
                data={"code": ["授权 code 不能为空"]},
                status=400,
            )
        intent = str(data.get("intent") or "login")
        if intent == "bind":
            account, err = await _resolve_account()
            if err is not None:
                return err
            credential = await _to_thread(
                _get_service(OAuthService).bind_oauth,
                account,
                provider_name,
                code,
                current_session=None,
            )
        else:
            credential = await _to_thread(
                _get_service(OAuthService).oauth_login, provider_name, code
            )
        return _ok(AuthorizeResp().dump(credential))

    @quart_app.post("/upload-files/file")
    async def async_upload_file() -> Response:
        """async 上传文件/文档。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.schema.upload_file_schema import UploadFileResp
        from internal.service import CosService

        files = await request.files
        file = files.get("file")
        if file is None or not file.filename:
            return _json_resp(
                code="validate_error",
                message="请选择要上传的文件",
                data={"file": ["请选择要上传的文件"]},
                status=400,
            )
        upload_file = await _to_thread(
            _get_service(CosService).upload_file, file, False, account
        )
        return _ok(UploadFileResp().dump(upload_file))

    @quart_app.post("/upload-files/image")
    async def async_upload_image() -> Response:
        """async 上传图片。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.service import CosService
        from internal.entity.upload_file_entity import MAX_IMAGE_UPLOAD_MB, MAX_IMAGE_UPLOAD_BYTES

        # 读取 multipart 前先按 Content-Length 拒绝超大图片：避免把整个文件读进内存。
        content_length = request.content_length or 0
        if content_length > MAX_IMAGE_UPLOAD_BYTES:
            return _json_resp(
                code="payload_too_large",
                message=f"图片不能超过 {MAX_IMAGE_UPLOAD_MB}MB，请压缩后重试",
                data=None,
                status=413,
            )

        files = await request.files
        file = files.get("file")
        if file is None or not file.filename:
            return _json_resp(
                code="validate_error",
                message="请选择要上传的图片",
                data={"file": ["请选择要上传的图片"]},
                status=400,
            )
        upload_file = await _to_thread(
            _get_service(CosService).upload_file, file, True, account
        )
        image_url = await _to_thread(
            _get_service(CosService).get_file_url, upload_file.key
        )
        return _ok({"image_url": image_url})

    @quart_app.post("/upload-files/audio")
    async def async_upload_audio() -> Response:
        """async 上传音频附件（对话记忆 ASR 转写用，≤20MB）。

        为什么单独一个端点：`/upload-files/file` 只允许文档扩展名，音频需要按
        `ALLOWED_AUDIO_EXTENSION` 校验并返回可直接下载的 URL（记忆写入进程
        按 URL 取回音频做转写）。
        """
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.entity.upload_file_entity import ALLOWED_AUDIO_EXTENSION
        from internal.service import CosService

        max_bytes = 20 * 1024 * 1024
        content_length = request.content_length or 0
        if content_length > max_bytes:
            return _json_resp(
                code="payload_too_large",
                message="音频不能超过 20MB，请压缩后重试",
                data=None,
                status=413,
            )

        files = await request.files
        file = files.get("file")
        if file is None or not file.filename:
            return _json_resp(
                code="validate_error",
                message="请选择要上传的音频",
                data={"file": ["请选择要上传的音频"]},
                status=400,
            )

        extension = (
            file.filename.rsplit(".", 1)[-1].lower() if "." in file.filename else ""
        )
        if extension not in ALLOWED_AUDIO_EXTENSION:
            allowed = "/".join(ALLOWED_AUDIO_EXTENSION)
            return _json_resp(
                code="validate_error",
                message=f"仅允许上传 {allowed} 音频文件",
                data={"file": [f"仅允许上传 {allowed} 音频文件"]},
                status=400,
            )

        upload_file = await _to_thread(
            _get_service(CosService).upload_file, file, False, account
        )
        audio_url = await _to_thread(
            _get_service(CosService).get_file_url, upload_file.key
        )
        return _ok({"audio_url": audio_url})

    @quart_app.post("/upload-files/video")
    async def async_upload_video() -> Response:
        """async 上传视频附件（对话记忆抽帧/抽音轨描述用，≤50MB）。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.entity.upload_file_entity import ALLOWED_VIDEO_EXTENSION
        from internal.service import CosService

        max_bytes = 50 * 1024 * 1024
        content_length = request.content_length or 0
        if content_length > max_bytes:
            return _json_resp(
                code="payload_too_large",
                message="视频不能超过 50MB，请压缩后重试",
                data=None,
                status=413,
            )

        files = await request.files
        file = files.get("file")
        if file is None or not file.filename:
            return _json_resp(
                code="validate_error",
                message="请选择要上传的视频",
                data={"file": ["请选择要上传的视频"]},
                status=400,
            )

        extension = (
            file.filename.rsplit(".", 1)[-1].lower() if "." in file.filename else ""
        )
        if extension not in ALLOWED_VIDEO_EXTENSION:
            allowed = "/".join(ALLOWED_VIDEO_EXTENSION)
            return _json_resp(
                code="validate_error",
                message=f"仅允许上传 {allowed} 视频文件",
                data={"file": [f"仅允许上传 {allowed} 视频文件"]},
                status=400,
            )

        upload_file = await _to_thread(
            _get_service(CosService).upload_file, file, False, account
        )
        video_url = await _to_thread(
            _get_service(CosService).get_file_url, upload_file.key
        )
        return _ok({"video_url": video_url})
