"""冻结佣金与可用余额拆分（BalanceService）单元测试。"""
from datetime import datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest

from internal.model.distribution import BalanceAccount, BalanceTransaction, ReturnRequest
from internal.service.balance_service import BalanceService


def _match(obj, expr):
    try:
        key = expr.left.key
    except Exception:
        return True
    op = getattr(getattr(expr, "operator", None), "__name__", "eq")
    attr = getattr(obj, key)
    if op == "is_":
        return attr is None
    if op in ("is_not", "isnot"):
        return attr is not None
    try:
        value = expr.right.value
    except Exception:
        return True
    if op == "le":
        return attr <= value
    if op == "lt":
        return attr < value
    if op == "ge":
        return attr >= value
    if op == "in_op":
        return attr in value
    return attr == value


class _Q:
    def __init__(self, items):
        self._items = list(items)

    def filter(self, *exprs):
        self._items = [i for i in self._items if all(_match(i, e) for e in exprs)]
        return self

    def with_for_update(self):
        return self

    def order_by(self, *_a, **_k):
        return self

    def offset(self, _n):
        return self

    def limit(self, _n):
        return self

    def all(self):
        return list(self._items)

    def first(self):
        return self._items[0] if self._items else None

    def one_or_none(self):
        return self._items[0] if self._items else None

    def count(self):
        return len(self._items)


class _FakeSession:
    def __init__(self, accounts=None, txns=None, return_requests=None):
        self.accounts = list(accounts or [])
        self.txns = list(txns or [])
        self.return_requests = list(return_requests or [])
        self.added = []
        self.commits = 0
        self.rollbacks = 0

    def add(self, obj):
        if getattr(obj, "id", None) is None:
            obj.id = uuid4()
        self.added.append(obj)
        if isinstance(obj, BalanceAccount):
            self.accounts.append(obj)
        elif isinstance(obj, BalanceTransaction):
            self.txns.append(obj)

    def query(self, model):
        if model is BalanceAccount:
            return _Q(self.accounts)
        if model is BalanceTransaction:
            return _Q(self.txns)
        return _Q(self.return_requests)

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1


def _account(account_id, balance="0.00", frozen="0.00"):
    return BalanceAccount(
        id=uuid4(),
        account_id=account_id,
        balance=Decimal(balance),
        frozen_balance=Decimal(frozen),
        total_recharged=Decimal("0.00"),
        total_commission=Decimal("0.00"),
        total_withdrawn=Decimal("0.00"),
        total_purchased=Decimal("0.00"),
        high_rate_locked=False,
    )


def test_frozen_commission_does_not_increase_available_balance_or_total_spendable():
    acc_id = uuid4()
    account = _account(acc_id, balance="100.00", frozen="0.00")
    session = _FakeSession(accounts=[account])
    svc = BalanceService(session=session)
    now = datetime(2026, 12, 19, 12, 0, 0)

    tx = svc.credit(
        acc_id,
        Decimal("30.00"),
        source="order",
        source_id=uuid4(),
        amount_type="commission",
        rate=Decimal("0.30"),
        description="下级购买返佣 30%",
        frozen_until=now + timedelta(days=7),
    )

    assert account.balance == Decimal("100.00")  # 可用余额不变
    assert account.frozen_balance == Decimal("30.00")
    assert tx.frozen_until == now + timedelta(days=7)
    assert tx.balance_after == Decimal("100.00")
    # 可消费/可提现只有 100，冻结 30 不可动用
    assert svc.get_balance(acc_id) == Decimal("100.00")
    with pytest.raises(ValueError, match="余额不足"):
        svc.debit(acc_id, Decimal("110.00"), source="withdrawal_request", source_id=uuid4(), amount_type="withdraw")
    assert account.frozen_balance == Decimal("30.00")


def test_debit_frozen_commission_reduces_frozen_only_and_is_idempotent():
    acc_id = uuid4()
    account = _account(acc_id, balance="50.00", frozen="30.00")
    session = _FakeSession(accounts=[account])
    svc = BalanceService(session=session)
    order_id = uuid4()

    tx = svc.debit_frozen_commission(
        acc_id, Decimal("30.00"), source="order", source_id=order_id, amount_type="refund", description="回扣"
    )
    assert account.frozen_balance == Decimal("0.00")
    assert account.balance == Decimal("50.00")  # 可用余额不受影响
    assert tx.amount == Decimal("-30.00")
    assert tx.balance_after == Decimal("50.00")

    # 同键再次调用幂等返回原流水，不重复扣
    again = svc.debit_frozen_commission(
        acc_id, Decimal("30.00"), source="order", source_id=order_id, amount_type="refund", description="回扣"
    )
    assert again is tx
    assert account.frozen_balance == Decimal("0.00")


def test_debit_frozen_commission_rejects_when_frozen_insufficient():
    acc_id = uuid4()
    session = _FakeSession(accounts=[_account(acc_id, balance="100.00", frozen="10.00")])
    svc = BalanceService(session=session)
    with pytest.raises(ValueError, match="冻结佣金不足"):
        svc.debit_frozen_commission(acc_id, Decimal("30.00"), source="order", source_id=uuid4(), amount_type="refund")


def test_release_matured_frozen_moves_to_available_and_is_idempotent():
    acc_id = uuid4()
    account = _account(acc_id, balance="50.00", frozen="30.00")
    due = datetime(2026, 12, 26, 12, 0, 0)
    tx = BalanceTransaction(
        id=uuid4(),
        account_id=acc_id,
        amount=Decimal("30.00"),
        balance_after=Decimal("50.00"),
        amount_type="commission",
        source="order",
        source_id=uuid4(),
        description="下级购买返佣",
        frozen_until=due,
        frozen_resolved_at=None,
    )
    session = _FakeSession(accounts=[account], txns=[tx])
    svc = BalanceService(session=session)

    # 未到期：不动
    assert svc.release_matured_frozen(acc_id, now=due - timedelta(seconds=1)) == 0
    assert account.frozen_balance == Decimal("30.00") and account.balance == Decimal("50.00")

    # 到期：转入可用余额，记录解冻时间
    assert svc.release_matured_frozen(acc_id, now=due) == 1
    assert account.frozen_balance == Decimal("0.00")
    assert account.balance == Decimal("80.00")
    assert tx.frozen_resolved_at == due

    # 再次调用不重复解冻
    assert svc.release_matured_frozen(acc_id, now=due + timedelta(days=1)) == 0
    assert account.balance == Decimal("80.00")


def test_release_matured_frozen_waits_for_manual_pending_refund():
    """审核已在窗口内通过、等待人工退款的订单：佣金继续冻结到人工完成，防挪用。"""
    acc_id = uuid4()
    account = _account(acc_id, balance="0.00", frozen="30.00")
    order_id = uuid4()
    due = datetime(2026, 12, 26, 12, 0, 0)
    tx = BalanceTransaction(
        id=uuid4(),
        account_id=acc_id,
        amount=Decimal("30.00"),
        balance_after=Decimal("0.00"),
        amount_type="commission",
        source="order",
        source_id=order_id,
        description="下级购买返佣",
        frozen_until=due,
        frozen_resolved_at=None,
    )
    manual = ReturnRequest(id=uuid4(), account_id=uuid4(), order_id=order_id, amount=Decimal("100.00"), status="manual_pending")
    session = _FakeSession(accounts=[account], txns=[tx], return_requests=[manual])
    svc = BalanceService(session=session)

    assert svc.release_matured_frozen(acc_id, now=due + timedelta(hours=1)) == 0
    assert account.frozen_balance == Decimal("30.00") and account.balance == Decimal("0.00")
    assert tx.frozen_resolved_at is None


def test_profile_exposes_available_and_frozen_and_releases_due_on_open():
    acc_id = uuid4()
    account = _account(acc_id, balance="100.00", frozen="30.00")
    due = datetime(2026, 12, 1, 0, 0, 0)  # 早已到期
    tx = BalanceTransaction(
        id=uuid4(),
        account_id=acc_id,
        amount=Decimal("30.00"),
        balance_after=Decimal("100.00"),
        amount_type="commission",
        source="redeem_code",
        source_id=None,
        description="卡密佣金",
        frozen_until=due,
        frozen_resolved_at=None,
    )
    session = _FakeSession(accounts=[account], txns=[tx])
    svc = BalanceService(session=session)

    result = svc.profile(acc_id)

    assert result["balance"] == 130.0
    assert result["available_balance"] == 130.0
    assert result["frozen_balance"] == 0.0
    assert result["commission_balance"] == 0.0  # total_commission 测试桩为 0
    assert session.commits == 1
    assert account.balance == Decimal("130.00") and account.frozen_balance == Decimal("0.00")
