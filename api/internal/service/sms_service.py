"""短信发送服务：读取 sms_config（provider: aliyun/tencent），httpx 直连发送。

配置以单行 JSONB 持久化（id=1），provider 为空表示通道未开启。

安全与字段约定（与 push_config 对齐）：
- 敏感字段（access_key/access_secret）落库前 Fernet 加密、运行时解密（兼容历史明文），
  admin 展示走 ``get_masked_config()``（掩码值回传不覆盖密文）；
- ``callback_secret`` 为上行回复回调的路径密钥（首次配置自动生成），是自生成的路由段
  而非第三方凭证——不掩码，管理员需将其复制到腾讯云控制台的「回复回调配置」。

通道能力：验证码（verify_code_template）；通知类（notification_template_code，
审批等下行短信，多变量模板）；上行接收（仅腾讯云，回复回调 → 回调路由）。
"""
from __future__ import annotations

import logging
import secrets

import httpx

from internal.extension.database_extension import db
from internal.model.auth_channel_config import SmsConfig
from internal.service.sms.aliyun import build_aliyun_request
from internal.service.sms.tencent import build_tencent_request
from internal.service.tool_credential_encryptor import (
    decrypt_value,
    encrypt_value,
    is_encrypted,
)

logger = logging.getLogger(__name__)

DEFAULTS = {
    "provider": "",
    "access_key": "",
    "access_secret": "",
    "sign_name": "",
    "region": "",
    "sdk_app_id": "",
    "verify_code_template": "",
    # 通知模板（审批等下行；与验证码模板分开向运营商报备）：
    # notification=单条待决（含"回复 Y/N"引导）；aggregate=多条待决的聚合提醒
    "notification_template_code": "",
    "aggregate_template_code": "",
    # 上行回复回调路径密钥（自生成；仅腾讯云支持上行接收）
    "callback_secret": "",
}

VALID_PROVIDERS = ("", "aliyun", "tencent")
# 第三方凭证类字段：落库加密、对外掩码
SENSITIVE_KEYS = ("access_key", "access_secret")
_MASK_SENTINEL = "******"


class SmsService:
    """短信发送配置与发送：单行记录（id=1），configs JSONB 持久化网关参数。"""

    def __init__(self, session=None, http: httpx.Client | None = None):
        self.session = session or db.session
        self._http = http or httpx.Client(timeout=15)

    def _row(self) -> SmsConfig:
        row = self.session.query(SmsConfig).filter(SmsConfig.id == 1).one_or_none()
        if row is None:
            row = SmsConfig(id=1, configs={})
            self.session.add(row)
            self.session.flush()
        return row

    @staticmethod
    def _decode_field(key: str, value: str) -> str:
        """运行时读取：敏感字段解密（兼容历史明文；密钥不匹配时返回空串并告警）。"""
        if key not in SENSITIVE_KEYS or not value:
            return value
        if not is_encrypted(value):
            return value
        try:
            return decrypt_value(value)
        except Exception:
            logger.warning("短信配置字段解密失败（密钥变更？）key=%s", key)
            return ""

    def get_config(self) -> dict:
        """运行时配置（敏感字段已解密）。"""
        cfg = dict(DEFAULTS)
        row = self._row()
        if row.configs:
            cfg.update({k: v for k, v in row.configs.items() if k in DEFAULTS})
        for key in SENSITIVE_KEYS:
            cfg[key] = self._decode_field(key, str(cfg.get(key) or ""))
        return cfg

    def get_masked_config(self) -> dict:
        """admin 展示配置：敏感字段以固定哨兵掩码。

        与 PushConfigService 采用同一模式（固定 "******" 而非逐字符掩码）：
        哨兵回传在 update_config 中不覆盖真实凭证，避免"掩码即覆盖"事故。
        """
        cfg = self.get_config()
        for key in SENSITIVE_KEYS:
            if cfg.get(key):
                cfg[key] = _MASK_SENTINEL
        return cfg

    def update_config(self, payload: dict) -> dict:
        cfg = self.get_config()
        for k in DEFAULTS:
            if k not in payload:
                continue
            val = payload[k]
            text = str(val).strip() if val is not None else ""
            if text == "" or text == _MASK_SENTINEL:
                continue  # 空值/掩码回传不覆盖
            cfg[k] = text
        if cfg["provider"] not in VALID_PROVIDERS:
            raise ValueError("provider 仅支持 aliyun/tencent")
        if cfg["provider"] and not (
            cfg["access_key"]
            and cfg["access_secret"]
            and cfg["sign_name"]
            and cfg["verify_code_template"]
        ):
            raise ValueError("开启短信需完整填写 access_key/access_secret/sign_name/验证码模板")
        if cfg["provider"] == "tencent" and not cfg["sdk_app_id"]:
            raise ValueError("腾讯云短信需填写 SmsSdkAppId（控制台短信应用 ID）")
        if (
            not cfg["callback_secret"]
            and cfg["provider"]
            and str(cfg.get("notification_template_code") or "").strip()
        ):
            # 上行回复回调路径密钥：仅在**审批通道就绪**（provider + 通知模板）后生成——
            # 只配验证码（无通知模板）时不生成，避免意外打开上行处理链路。
            cfg["callback_secret"] = secrets.token_urlsafe(24)
        row = self._row()
        row.configs = {
            k: (encrypt_value(v) if k in SENSITIVE_KEYS and v else v) for k, v in cfg.items()
        }
        self.session.commit()
        return self.get_masked_config()

    def is_configured(self) -> bool:
        cfg = self.get_config()
        return bool(cfg["provider"] and cfg["access_key"] and cfg["verify_code_template"])

    def is_notification_ready(self) -> bool:
        """审批通知通道是否就绪（短信审批功能的**单一启用判据**）。

        就绪 = provider 已配置 + 通知模板已配置（``notification_template_code``）。
        调用方：``SmsNotifyService``（下行四重门控）、回复回调路由（上行处理）、
        ``GET /account`` 的 ``sms_notify_available``（审批页开关显隐）。

        **未就绪时全链路静默（「未配置即停机，配置即启用」）**：只配置验证码
        （无通知模板）不会触发任何审批短信与上行处理。
        """
        try:
            cfg = self.get_config()
        except Exception:
            logger.warning("短信通知就绪检查失败", exc_info=True)
            return False
        return bool(cfg.get("provider")) and bool(
            str(cfg.get("notification_template_code") or "").strip()
        )

    def send_verification_code(self, phone: str, code: str) -> None:
        """发送短信验证码（供验证码统一入口调用）。"""
        cfg = self.get_config()
        if not self.is_configured():
            raise RuntimeError("短信发送未配置，请联系管理员配置短信通道")
        self._send(
            cfg,
            phone=phone,
            template_code=cfg["verify_code_template"],
            params={"code": code},
        )

    def send_notification(self, phone: str, params: dict, *, template_code: str = "") -> dict:
        """发送通知类短信（多变量模板，如审批待决议）。

        params 的数字键（"1"/"2"/…）按序对应腾讯云模板占位符 {1}{2}。
        """
        cfg = self.get_config()
        code = (template_code or str(cfg.get("notification_template_code") or "")).strip()
        if not self.is_configured():
            raise RuntimeError("短信发送未配置，请联系管理员配置短信通道")
        if not code:
            raise RuntimeError("短信通知模板未配置（notification_template_code）")
        return self._send(cfg, phone=phone, template_code=code, params=params)

    def _send(self, cfg: dict, *, phone: str, template_code: str, params: dict) -> dict:
        provider = cfg["provider"]
        if provider == "aliyun":
            req = build_aliyun_request(
                access_key=cfg["access_key"],
                access_secret=cfg["access_secret"],
                sign_name=cfg["sign_name"],
                phone=phone,
                template_code=template_code,
                params=params,
            )
            resp = self._http.post(req["url"], data=req["body"])
            body = resp.json()
            if body.get("Code") != "OK":
                raise RuntimeError(
                    f"阿里云短信失败: {body.get('Code')} {body.get('Message', '')[:200]}"
                )
            return {"provider": "aliyun", "code": body.get("Code")}
        if provider == "tencent":
            req = build_tencent_request(
                access_key=cfg["access_key"],
                access_secret=cfg["access_secret"],
                region=cfg.get("region", ""),
                sign_name=cfg["sign_name"],
                phone=phone,
                template_code=template_code,
                params=params,
                sdk_app_id=str(cfg.get("sdk_app_id") or ""),
            )
            resp = self._http.post(req["url"], headers=req["headers"], content=req["body"])
            body = resp.json()
            err = (body.get("Response") or {}).get("Error")
            if err:
                raise RuntimeError(
                    f"腾讯云短信失败: {err.get('Code')} {err.get('Message', '')[:200]}"
                )
            return {"provider": "tencent", "code": "OK"}
        raise RuntimeError("短信发送未配置")

    def send_test(self, *, recipient: str) -> dict:
        cfg = self.get_config()
        if not self.is_configured():
            raise RuntimeError("短信发送未配置")
        return {
            "ok": True,
            **self._send(
                cfg,
                phone=recipient,
                template_code=cfg["verify_code_template"],
                params={"code": "123456"},
            ),
        }
