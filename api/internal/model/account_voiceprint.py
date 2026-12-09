"""账号声纹模型（2026-12-10）。

存放用户**声纹特征向量**（不是原始录音）：
- 只存提取后的 embedding（float32 序列，Fernet 加密后的 base64 字符串）；
- 每个账号唯一一行，跨设备生效（桌面端登录后拉取并缓存到本机）；
- 唤醒时的比对在本机完成（音频不出设备），云端只做存储与多端同步。

安全约定：
- embedding 属生物特征，必须经 `tool_credential_encryptor.encrypt_value`
  加密落库（复用 MODEL_KEY_ENCRYPTION_KEY，不引入新密钥）；
- `model_name` / `dimension` 参与比对前校验：不同模型产出的向量不可比，
  版本不一致时必须提示重新录入，不能静默算出错误相似度。
"""
from datetime import UTC, datetime

from sqlalchemy import (
    Column,
    DateTime,
    ForeignKey,
    Integer,
    PrimaryKeyConstraint,
    String,
    Text,
    UniqueConstraint,
    UUID,
    text,
)

from pkg.sqlalchemy import Base


def _utcnow_naive() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


class AccountVoiceprint(Base):
    __tablename__ = "account_voiceprint"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_account_voiceprint_id"),
        UniqueConstraint("account_id", name="uq_account_voiceprint_account_id"),
    )

    id = Column(UUID, nullable=False, server_default=text("uuid_generate_v4()"))
    account_id = Column(
        UUID,
        ForeignKey("account.id", name="fk_account_voiceprint_account_id_account", ondelete="CASCADE"),
        nullable=False,
    )
    # Fernet 加密后的 base64（原始 float32 字节序列的 base64 再加密）
    embedding_encrypted = Column(Text, nullable=False, server_default=text("''::text"))
    # 向量维度（与 model_name 一起作为「可比性」校验）
    dimension = Column(Integer, nullable=False, server_default=text("0"))
    # 声纹模型标识（例如 campplus_zh-cn_16k）；模型升级后旧向量需重新录入
    model_name = Column(String(128), nullable=False, server_default=text("''::character varying"))
    # 录入时聚合的样本段数（多次录入取平均时累加，便于排障）
    sample_count = Column(Integer, nullable=False, server_default=text("1"))
    updated_at = Column(
        DateTime,
        nullable=False,
        server_default=text("CURRENT_TIMESTAMP(0)"),
        server_onupdate=text("CURRENT_TIMESTAMP(0)"),
        default=_utcnow_naive,
    )
    created_at = Column(DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP(0)"))
