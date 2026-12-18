"""运营手动调整算力（补偿 / 追缴）。

## 需求来源（2026-11-30 用户明确要求）

> 「运营给用户后台加减算力确实需要做，不然补偿和盗刷代扣没法做……
> 减的话可以允许负数，负数了需要充值补足才能继续用，类似追缴的机制。」

## 两种语义（本文件锁死）

| 场景 | 方向 | transaction_type |
|---|---|---|
| 服务故障补偿 / 活动赠送 / 客服挽留 | 加 | `admin_grant` |
| 盗刷代扣 / 误发放回收 / 违规扣减 | 减（**允许扣成负数**） | `admin_clawback` |

**允许负数是刻意的**：禁止负数会导致「扣不干净」，运营失去止损手段。
负数账户由余额门槛拦住（默认 1），充值后先补足再能正常用——即「追缴」。
"""
from types import SimpleNamespace
from uuid import uuid4

import pytest

from internal.exception import FailException, ValidateErrorException
from internal.service.admin_credit_adjust_service import (
    SOURCE_ADMIN_ADJUST,
    TRANSACTION_CLAWBACK,
    TRANSACTION_GRANT,
    AdminCreditAdjustService,
)


class _FakeSession:
    def __init__(self, account=None, credit_account=None, existing_tx=None):
        self._account = account
        self._credit = credit_account
        self._existing = existing_tx
        self.added: list = []
        self.flushed = 0

    def query(self, model):
        outer = self

        class _Q:
            def filter(self, *_a, **_kw):
                return self

            def with_for_update(self):
                return self

            def order_by(self, *_a, **_kw):
                return self

            def all(self):
                return []

            def one_or_none(self):
                name = getattr(model, "__name__", "")
                if name == "Account":
                    return outer._account
                if name == "CreditAccount":
                    return outer._credit
                if name == "CreditTransaction":
                    return outer._existing
                return None

        return _Q()

    def add(self, obj):
        self.added.append(obj)

    def flush(self):
        self.flushed += 1


def _service(session):
    audit_calls = []

    class _Audit:
        def record(self, **kwargs):
            audit_calls.append(kwargs)

    svc = AdminCreditAdjustService.__new__(AdminCreditAdjustService)
    svc.db = SimpleNamespace(session=session)
    svc.audit_log_service = _Audit()
    return svc, audit_calls


def _setup(balance=1000):
    account = SimpleNamespace(id=uuid4(), name="测试用户", email="t@x.com")
    credit = SimpleNamespace(
        account_id=account.id,
        permanent_credit=balance,
        total_granted=0,
        quota_credit=0,
    )
    return account, credit


def test_grant_increases_balance():
    """赠送/补偿：余额增加，记 admin_grant。"""
    account, credit = _setup(1000)
    session = _FakeSession(account=account, credit_account=credit)
    svc, audit_calls = _service(session)

    result = svc.adjust_credits(
        account.id, 500, reason="服务故障补偿", operator_admin_id=uuid4()
    )

    assert result["balance_before"] == 1000
    assert result["balance_after"] == 1500
    assert result["amount"] == 500
    assert credit.permanent_credit == 1500
    assert credit.total_granted == 500
    tx = session.added[0]
    assert tx.transaction_type == TRANSACTION_GRANT
    assert tx.source == SOURCE_ADMIN_ADJUST
    assert "服务故障补偿" in tx.description
    from internal.model.billing import CreditEntitlementLot

    lots = [x for x in session.added if isinstance(x, CreditEntitlementLot)]
    assert len(lots) == 1
    assert lots[0].pool == "permanent" and lots[0].granted_credits == 500 and lots[0].source == SOURCE_ADMIN_ADJUST
    assert len(audit_calls) == 1
    assert audit_calls[0]["action"] == "account.credit.grant"


def test_clawback_allows_negative_balance():
    """追缴：允许扣成负数（不 clamp 到 0），否则运营「扣不干净」。"""
    account, credit = _setup(300)
    session = _FakeSession(account=account, credit_account=credit)
    svc, _audit = _service(session)

    result = svc.adjust_credits(
        account.id, -800, reason="盗刷代扣追缴", operator_admin_id=uuid4()
    )

    assert result["balance_before"] == 300
    assert result["balance_after"] == -500, "必须允许负数（追缴语义）"
    assert credit.permanent_credit == -500
    # 负数不加 total_granted
    assert credit.total_granted == 0
    tx = session.added[0]
    assert tx.transaction_type == TRANSACTION_CLAWBACK
    assert tx.amount == -800


def test_zero_amount_rejected():
    account, credit = _setup()
    svc, _ = _service(_FakeSession(account=account, credit_account=credit))
    with pytest.raises(ValidateErrorException, match="不能为 0"):
        svc.adjust_credits(account.id, 0, reason="x", operator_admin_id=uuid4())


def test_empty_reason_rejected():
    """reason 必填：无理由的算力变动无法审计。"""
    account, credit = _setup()
    svc, _ = _service(_FakeSession(account=account, credit_account=credit))
    with pytest.raises(ValidateErrorException, match="必须填写调整原因"):
        svc.adjust_credits(account.id, 100, reason="   ", operator_admin_id=uuid4())


def test_single_adjust_over_limit_rejected():
    """单次上限：防误操作按错零。"""
    account, credit = _setup()
    svc, _ = _service(_FakeSession(account=account, credit_account=credit))
    with pytest.raises(ValidateErrorException, match="不能超过"):
        svc.adjust_credits(
            account.id, 2_000_000, reason="x", operator_admin_id=uuid4()
        )


def test_account_not_found():
    svc, _ = _service(_FakeSession(account=None, credit_account=None))
    with pytest.raises(FailException, match="账号不存在"):
        svc.adjust_credits(uuid4(), 100, reason="x", operator_admin_id=uuid4())


def test_credit_account_missing():
    account, _ = _setup()
    svc, _ = _service(_FakeSession(account=account, credit_account=None))
    with pytest.raises(FailException, match="没有算力账户"):
        svc.adjust_credits(account.id, 100, reason="x", operator_admin_id=uuid4())


def test_idempotent_with_same_request_id():
    """幂等：同一 request_id 重复提交只执行一次（防网络重试/连点重复扣）。"""
    account, credit = _setup(1000)
    request_id = str(uuid4())
    existing_tx = SimpleNamespace(
        id=uuid4(), amount=-500, balance_after=500
    )
    session = _FakeSession(
        account=account, credit_account=credit, existing_tx=existing_tx
    )
    svc, _ = _service(session)

    result = svc.adjust_credits(
        account.id,
        -500,
        reason="追缴",
        operator_admin_id=uuid4(),
        request_id=request_id,
    )

    assert result["idempotent"] is True
    assert result["balance_after"] == 500
    # 没有新增交易、没有改动余额
    assert session.added == []
    assert credit.permanent_credit == 1000


def test_audit_failure_does_not_block_adjust():
    """审计写失败不能阻断算力调整（且要留 warning）。"""
    account, credit = _setup(1000)
    session = _FakeSession(account=account, credit_account=credit)
    svc, _ = _service(session)

    class _BoomAudit:
        def record(self, **_kw):
            raise RuntimeError("audit down")

    svc.audit_log_service = _BoomAudit()
    result = svc.adjust_credits(
        account.id, 100, reason="补偿", operator_admin_id=uuid4()
    )

    assert result["balance_after"] == 1100
