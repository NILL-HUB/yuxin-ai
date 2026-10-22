"""机密记忆内容编解码（写入即加密、授权读取时解密）。

口径：
- 只有「机密」记忆才加密：`memory_type in {secret, confidential}`，或正文命中
  `sensitivity.classify()` 的任意敏感类型（邮箱/手机号/身份证/银行卡/密码/
  验证码/密钥）。
- 存储字段：
  - `content`：Fernet 密文（不可读；静态加密的落点）；
  - `content_preview`：打码预览（图谱/列表/未授权详情展示）；
  - `summary`：打码预览（召回摘要等非授权展示）；
  - `sensitivity` / `sensitivity_types`：分级元数据。
- 读取：
  - 普通展示 → `content_preview`；
  - 授权后（隐私密码解锁）→ `decode(content)` 还原正文。

加密复用 `tool_credential_encryptor`（全仓 Fernet 单一入口），不新建密钥体系。
"""

from __future__ import annotations

from internal.service.memory.sensitivity import (
    SENSITIVITY_CONFIDENTIAL,
    classify,
    is_confidential,
    redacted_preview,
)
from internal.service.tool_credential_encryptor import (
    decrypt_value,
    encrypt_value,
    is_encrypted,
)

SECRET_MEMORY_TYPES = frozenset({"secret", "confidential"})
MASKED_PLACEHOLDER = "【机密内容，验证隐私密码后查看】"


class ConfidentialContentService:
    """机密记忆的写入编码 / 读取解码 / 展示打码。"""

    @classmethod
    def is_secret(cls, text: str, memory_type: str = "") -> bool:
        if str(memory_type or "").strip().lower() in SECRET_MEMORY_TYPES:
            return True
        level, _types = classify(text)
        return is_confidential(level)

    @classmethod
    def encode(
        cls,
        text: str,
        memory_type: str = "",
        *,
        preview_limit: int = 200,
    ) -> dict:
        """把正文编码为可存储字段。

        Returns:
            ``{"content", "content_preview", "sensitivity", "sensitivity_types", "encrypted"}``
            - 非机密：content=原文，content_preview=None
            - 机密：content=密文，content_preview=打码预览
        """
        raw = str(text or "")
        level, types = classify(raw)
        secret = cls.is_secret(raw, memory_type)
        if not secret:
            return {
                "content": raw,
                "content_preview": None,
                "sensitivity": level,
                "sensitivity_types": list(types),
                "encrypted": False,
            }
        preview = redacted_preview(raw, limit=preview_limit) or MASKED_PLACEHOLDER
        return {
            "content": encrypt_value(raw),
            "content_preview": preview,
            "sensitivity": SENSITIVITY_CONFIDENTIAL,
            "sensitivity_types": list(types),
            "encrypted": True,
        }

    @classmethod
    def is_encrypted_content(cls, text: str | None) -> bool:
        return is_encrypted(str(text or ""))

    @classmethod
    def decode(cls, text: str | None) -> str:
        """还原正文；非密文/解密失败时返回原值（失败不抛，避免阻断页面）。"""
        raw = str(text or "")
        if not raw or not is_encrypted(raw):
            return raw
        try:
            return decrypt_value(raw) or ""
        except Exception:
            return ""

    @classmethod
    def preview_for(cls, record: dict) -> str:
        """从节点/行字典取可安全展示的预览（绝不返回密文）。"""
        preview = record.get("content_preview")
        if preview:
            return str(preview)
        content = str(record.get("content") or "")
        if is_encrypted(content):
            return MASKED_PLACEHOLDER
        return content

    @classmethod
    def sanitize_record(cls, record: dict) -> dict:
        """把节点字典中的密文替换为预览，并移除任何密文字段。

        用于图谱/列表等**未授权**展示路径：即使存储层字段名变化，也不把
        密文或原文泄露给前端。
        """
        if not isinstance(record, dict):
            return record
        if is_encrypted(str(record.get("content") or "")):
            record["content"] = cls.preview_for(record)
        summary = str(record.get("summary") or "")
        if is_encrypted(summary):
            record["summary"] = record.get("content_preview") or MASKED_PLACEHOLDER
        record.pop("content_encrypted", None)
        record.pop("raw_content_encrypted", None)
        return record
