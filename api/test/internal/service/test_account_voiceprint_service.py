"""账号声纹服务测试（存储/校验/加密往返）。

覆盖：
- 未录入状态 → 保存 → 状态/向量可读 → 删除（幂等）
- 维度/长度/模型名校验（不同模型向量不可混比）
- 落库内容必须是密文（不出现原始 base64），解密后才能还原
"""
from __future__ import annotations

import base64
import struct
from types import SimpleNamespace
from uuid import uuid4

import pytest

from internal.exception import ValidateErrorException
from internal.service.account_voiceprint_service import AccountVoiceprintService


class _FakeQuery:
    def __init__(self, result):
        self._result = result

    def filter(self, *_args):
        return self

    def one_or_none(self):
        return self._result


class _FakeSession:
    def __init__(self):
        self.row = None
        self.added = []
        self.deleted = []
        self.commits = 0

    def query(self, _model):
        return _FakeQuery(self.row)

    def add(self, obj):
        self.added.append(obj)
        self.row = obj

    def delete(self, obj):
        self.deleted.append(obj)
        self.row = None

    def commit(self):
        self.commits += 1


class _FakeDB:
    def __init__(self):
        self.session = _FakeSession()


def _embedding(dimension: int = 192) -> str:
    values = [0.01 * (i + 1) for i in range(dimension)]
    return base64.b64encode(struct.pack(f"<{dimension}f", *values)).decode("ascii")


def _service() -> tuple[AccountVoiceprintService, _FakeDB]:
    db = _FakeDB()
    service = AccountVoiceprintService(db=db)  # type: ignore[arg-type]
    return service, db


def _account():
    return SimpleNamespace(id=uuid4())


def test_save_then_status_and_vector_roundtrip(monkeypatch):
    monkeypatch.setenv("MODEL_KEY_ENCRYPTION_KEY", base64.urlsafe_b64encode(b"x" * 32).decode())
    service, db = _service()
    account = _account()
    embedding = _embedding()

    status = service.save_vector(
        account, embedding=embedding, dimension=192, model_name="campplus_zh-cn_16k"
    )
    assert status["enrolled"] is True
    assert status["dimension"] == 192

    row = db.session.row
    assert row is not None
    # 落库必须是密文：不能出现原始 base64 明文
    assert embedding not in str(row.embedding_encrypted)
    assert str(row.embedding_encrypted).startswith("gAAAA")

    vector = service.get_vector(account)
    assert vector["embedding"] == embedding
    assert vector["model_name"] == "campplus_zh-cn_16k"

    service.delete(account)
    assert db.session.deleted
    assert service.get_status(account)["enrolled"] is False
    # 删除幂等
    service.delete(account)


def test_save_rejects_unknown_model(monkeypatch):
    monkeypatch.setenv("MODEL_KEY_ENCRYPTION_KEY", base64.urlsafe_b64encode(b"y" * 32).decode())
    service, _ = _service()
    with pytest.raises(ValidateErrorException) as exc:
        service.save_vector(
            _account(), embedding=_embedding(), dimension=192, model_name="unknown_model"
        )
    assert "不支持的声纹模型" in str(exc.value)


def test_save_rejects_dimension_length_mismatch(monkeypatch):
    monkeypatch.setenv("MODEL_KEY_ENCRYPTION_KEY", base64.urlsafe_b64encode(b"z" * 32).decode())
    service, _ = _service()
    with pytest.raises(ValidateErrorException) as exc:
        service.save_vector(
            _account(),
            embedding=_embedding(192),
            dimension=256,
            model_name="campplus_zh-cn_16k",
        )
    assert "长度与维度不匹配" in str(exc.value)


def test_save_rejects_bad_base64(monkeypatch):
    monkeypatch.setenv("MODEL_KEY_ENCRYPTION_KEY", base64.urlsafe_b64encode(b"w" * 32).decode())
    service, _ = _service()
    with pytest.raises(ValidateErrorException) as exc:
        service.save_vector(
            _account(), embedding="not-base64!!", dimension=192, model_name="campplus_zh-cn_16k"
        )
    assert "base64" in str(exc.value)


def test_get_vector_without_enrollment_raises():
    service, _ = _service()
    with pytest.raises(ValidateErrorException) as exc:
        service.get_vector(_account())
    assert "尚未录入" in str(exc.value)
