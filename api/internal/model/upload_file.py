from sqlalchemy import (
    BigInteger,
    Column,
    UUID,
    String,
    DateTime,
    PrimaryKeyConstraint,
    text,
    Index
)
from datetime import UTC, datetime

from pkg.sqlalchemy import Base


def _utcnow_naive() -> datetime:
    """返回无时区的 UTC 时间，兼容数据库 DateTime 列且避免 utcnow 退化警告。"""
    return datetime.now(UTC).replace(tzinfo=None)
class UploadFile(Base):
    """上传文件模型"""
    __tablename__ = "upload_file"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_upload_file_id"),
        Index("upload_file_account_id", "account_id"),
    )

    id = Column(UUID, nullable=False, server_default=text('uuid_generate_v4()'))
    account_id = Column(UUID, nullable=True)
    name = Column(String(255), nullable=False, server_default=text("''::character varying"))
    key = Column(String(255), nullable=False, server_default=text("''::character varying"))
    # 文件字节数：BigInteger 支持数 GB 级视频素材
    size = Column(BigInteger, nullable=False, server_default=text('0'))
    extension = Column(String(255), nullable=False, server_default=text("''::character varying"))
    mime_type = Column(String(255), nullable=False, server_default=text("''::character varying"))
    hash = Column(String(255), nullable=False, server_default=text("''::character varying"))
    storage_backend = Column(String(32), nullable=True)
    # 文件所在设备（仅 desktop_local 用）：本地知识库的文件只存在于某台电脑上，
    # 多设备时必须知道"该去哪台机器取"（与 desktop_device.device_id 对齐）
    device_id = Column(String(128), nullable=True)
    updated_at = Column(
        DateTime,
        nullable=False,
        server_default=text('CURRENT_TIMESTAMP(0)'),
        server_onupdate=text('CURRENT_TIMESTAMP(0)'),
        default=_utcnow_naive,
    )
    created_at = Column(DateTime, nullable=False, server_default=text('CURRENT_TIMESTAMP(0)'))
