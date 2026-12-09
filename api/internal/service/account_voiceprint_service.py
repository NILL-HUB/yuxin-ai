"""账号声纹服务（2026-12-10）。

职责边界（单一权威）：
- **存储**：每个账号一行声纹向量（Fernet 加密），跨设备同步；
- **校验**：保存时校验维度/长度/模型名；模型不一致必须拒绝（不同模型的向量不可比）；
- **委托**：向量提取与比对都在**本机**（桌面 worker，sherpa-onnx speaker embedding），
  服务端只做存储与下发，不接收原始录音。

安全：
- embedding 经 `tool_credential_encryptor.encrypt_value` 加密落库（复用
  `MODEL_KEY_ENCRYPTION_KEY`，不新增密钥）；
- 读取向量（`get_vector`）属于生物特征明文下发，只允许账号本人（路由层 JWT 鉴权）。
"""
from __future__ import annotations

import base64
import binascii
import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from injector import inject

from internal.exception import ValidateErrorException
from internal.model import Account, AccountVoiceprint
from pkg.sqlalchemy import SQLAlchemy

logger = logging.getLogger(__name__)


@inject
@dataclass
class AccountVoiceprintService:
    """声纹向量的存取与校验（不负责音频处理）。"""

    #: 允许的声纹模型标识（与桌面端随包模型一致；新增模型必须同步这里，
    #: 否则保存会被拒——防止不同模型向量混用导致比对失真）
    SUPPORTED_MODELS = frozenset(
        {
            "campplus_zh-cn_16k",
            "campplus_zh_en_16k_advanced",
        }
    )
    #: 维度合法区间（campplus/eres2net 常见 192/256/512）
    MIN_DIMENSION = 64
    MAX_DIMENSION = 1024

    db: SQLAlchemy

    # ------------------------------------------------------------------
    # 读取
    # ------------------------------------------------------------------
    def _get_row(self, account: Account) -> AccountVoiceprint | None:
        return (
            self.db.session.query(AccountVoiceprint)
            .filter(AccountVoiceprint.account_id == account.id)
            .one_or_none()
        )

    def get_status(self, account: Account) -> dict[str, Any]:
        """返回录入状态（不含向量本身）。"""
        row = self._get_row(account)
        if row is None:
            return {"enrolled": False, "model_name": "", "dimension": 0, "updated_at": None}
        return {
            "enrolled": True,
            "model_name": str(row.model_name or ""),
            "dimension": int(row.dimension or 0),
            "sample_count": int(row.sample_count or 1),
            "updated_at": row.updated_at.isoformat() if row.updated_at else None,
        }

    def get_vector(self, account: Account) -> dict[str, Any]:
        """返回解密后的向量（base64 float32 字节）供本机缓存。

        明文只在 HTTPS 响应体里出现一次，本机缓存由桌面端自行保管；
        服务端不落明文、不写日志。
        """
        row = self._get_row(account)
        if row is None:
            raise ValidateErrorException("该账号尚未录入声纹")
        from internal.service.tool_credential_encryptor import decrypt_value

        try:
            embedding_b64 = decrypt_value(str(row.embedding_encrypted or ""))
        except Exception as exc:  # noqa: BLE001 - 解密失败属配置/密钥问题
            logger.warning("声纹向量解密失败 account_id=%s", account.id, exc_info=True)
            raise ValidateErrorException(
                "声纹数据无法解密（可能密钥已更换），请在设置中重新录入"
            ) from exc
        return {
            "embedding": embedding_b64,
            "dimension": int(row.dimension or 0),
            "model_name": str(row.model_name or ""),
            "sample_count": int(row.sample_count or 1),
        }

    # ------------------------------------------------------------------
    # 写入
    # ------------------------------------------------------------------
    @staticmethod
    def _decode_embedding(embedding: str, dimension: int) -> bytes:
        """解析 base64 → 校验字节数 = dimension × 4（float32）。"""
        raw = str(embedding or "").strip()
        if not raw:
            raise ValidateErrorException("声纹向量不能为空")
        try:
            payload = base64.b64decode(raw, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise ValidateErrorException("声纹向量必须是 base64 编码") from exc
        if len(payload) != dimension * 4:
            raise ValidateErrorException(
                f"声纹向量长度与维度不匹配：期望 {dimension * 4} 字节，实际 {len(payload)} 字节"
            )
        return payload

    def save_vector(
        self,
        account: Account,
        *,
        embedding: str,
        dimension: int,
        model_name: str,
        sample_count: int = 1,
    ) -> dict[str, Any]:
        """新增或覆盖当前账号的声纹向量。"""
        model = str(model_name or "").strip()
        if model not in self.SUPPORTED_MODELS:
            raise ValidateErrorException(
                f"不支持的声纹模型：{model or '(空)'}（可用：{', '.join(sorted(self.SUPPORTED_MODELS))}）"
            )
        try:
            dim = int(dimension)
        except (TypeError, ValueError) as exc:
            raise ValidateErrorException("声纹维度必须是整数") from exc
        if dim < self.MIN_DIMENSION or dim > self.MAX_DIMENSION:
            raise ValidateErrorException(
                f"声纹维度不合法：{dim}（应在 {self.MIN_DIMENSION}–{self.MAX_DIMENSION} 之间）"
            )
        self._decode_embedding(embedding, dim)

        from internal.service.tool_credential_encryptor import encrypt_value

        encrypted = encrypt_value(str(embedding).strip())
        now = datetime.now(UTC).replace(tzinfo=None)
        row = self._get_row(account)
        if row is None:
            row = AccountVoiceprint(
                account_id=account.id,
                embedding_encrypted=encrypted,
                dimension=dim,
                model_name=model,
                sample_count=max(int(sample_count or 1), 1),
                created_at=now,
                updated_at=now,
            )
            self.db.session.add(row)
        else:
            row.embedding_encrypted = encrypted
            row.dimension = dim
            row.model_name = model
            row.sample_count = max(int(sample_count or 1), 1)
            row.updated_at = now
        self.db.session.commit()
        return self.get_status(account)

    def delete(self, account: Account) -> dict[str, Any]:
        """删除声纹（没有记录也视为成功，幂等）。"""
        row = self._get_row(account)
        if row is not None:
            self.db.session.delete(row)
            self.db.session.commit()
        return {"enrolled": False}
