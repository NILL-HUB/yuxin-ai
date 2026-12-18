from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest

from internal.core.billing.refund_policy import (
    compute_refund_quote,
    is_refund_window_open,
    refund_window_deadline,
)
from internal.exception import FailException
from internal.model.billing import CreditAccount, CreditEntitlementLot, CreditTransaction, Membership, Plan, PlanEntitlement
from internal.model.distribution import BalanceTransaction, PurchaseOrder, ReturnRequest, WithdrawalRequest
from internal.service.payment.protocol import PaymentChannelNotConfigured, PaymentRefundError
from internal.service.refund_service import RefundService
from internal.service.withdrawal_service import WithdrawalService


class _QueryStub:
    def __init__(self, *, one_or_none_result=None, all_result=None, count_result=0, first_result=None):
        self._one_or_none_result = one_or_none_result
        self._all_result = [] if all_result is None else all_result
        self._count_result = count_result
        self._first_result = first_result

    def filter(self, *args, **kwargs):
        return self

    def order_by(self, *args, **kwargs):
        return self

    def with_for_update(self):
        return self

    def join(self, *args, **kwargs):
        return self

    def outerjoin(self, *args, **kwargs):
        return self

    def offset(self, _value):
        return self

    def limit(self, _value):
        return self

    def one_or_none(self):
        return self._one_or_none_result

    def first(self):
        return self._first_result

    def all(self):
        return self._all_result

    def count(self):
        return self._count_result


class _SessionStub:
    def __init__(self, queries=None):
        self._queries = list(queries or [])
        self.added = []
        self.commits = 0
        self.rollbacks = 0

    def query(self, *_args, **_kwargs):
        if self._queries:
            return self._queries.pop(0)
        return _QueryStub()

    def add(self, value):
        self.added.append(value)

    def flush(self):
        for item in self.added:
            if getattr(item, "id", None) is None:
                item.id = uuid4()

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1


class _BalanceStub:
    def __init__(self, debit_error=None, balance=Decimal("1000.00")):
        self.debit_error = debit_error
        self.balance = balance
        self.credits = []
        self.debits = []
        self.frozen_debits = []

    def ensure_account(self, account_id):
        return object()

    def get_balance(self, account_id):
        return self.balance

    def release_matured_frozen(self, account_id=None, **_kwargs):
        return 0

    def credit(self, account_id, amount, *, source, source_id, amount_type, rate=None, description=""):
        self.credits.append({"account_id": account_id, "amount": Decimal(str(amount)), "amount_type": amount_type, "source": source, "source_id": source_id})
        return object()

    def debit(self, account_id, amount, *, source, source_id, amount_type, description=""):
        if self.debit_error:
            raise ValueError(self.debit_error)
        self.debits.append({"account_id": account_id, "amount": Decimal(str(amount)), "amount_type": amount_type, "source": source, "source_id": source_id})
        return object()

    def get_frozen_balance(self, account_id):
        return Decimal("0.00")

    def debit_frozen_commission(self, account_id, amount, *, source, source_id, amount_type="refund", description=""):
        if getattr(self, "frozen_debit_error", None):
            raise ValueError(self.frozen_debit_error)
        self.frozen_debits.append({"account_id": account_id, "amount": Decimal(str(amount)), "amount_type": amount_type, "source": source, "source_id": source_id})
        return object()


class _PaymentConfigStub:
    def __init__(self, enabled=True, config=None):
        self.enabled = enabled
        self.config = config if config is not None else {"app_id": "demo"}

    def is_enabled(self, provider):
        return self.enabled

    def get(self, provider):
        return {"provider": provider}

    def decrypt_payload(self, config):
        return self.config


class _RefundAdapterStub:
    def __init__(self, result=None, error=None):
        self.result = result
        self.error = error
        self.calls = []

    def refund(self, order, *, amount, refund_no, reason=""):
        self.calls.append({"order_no": order.order_no, "amount": amount, "refund_no": refund_no, "reason": reason})
        if self.error:
            raise self.error
        return self.result or {"refund_id": "wx-refund-1", "status": "SUCCESS", "refund_no": refund_no}


VALID_PAYOUT = {
    "account_name": "张三",
    "bank_card_no": "62220212345678903",
    "bank_name": "中国工商银行北京分行",
    "phone": "13800138000",
}


def _order(account_id, plan_id=None, plan_type="membership", pay_method="balance", amount="100.00", status="paid"):
    return PurchaseOrder(
        id=uuid4(),
        account_id=account_id,
        order_no="PO-1",
        plan_id=plan_id or uuid4(),
        plan_type=plan_type,
        amount=amount,
        pay_method=pay_method,
        status=status,
        paid_at=datetime.now(UTC).replace(tzinfo=None) - timedelta(hours=1),
    )


def _lot(account_id, order_id, *, pool="quota", granted=100, consumed=0, remaining=None, status="active"):
    if remaining is None:
        remaining = max(int(granted) - int(consumed), 0)
    lot = CreditEntitlementLot(
        account_id=account_id,
        source="order",
        source_id=order_id,
        pool=pool,
        granted_credits=granted,
        consumed_credits=consumed,
        remaining_credits=remaining,
        status=status,
    )
    lot.id = uuid4()
    return lot


def _plan(grant=100, plan_type="membership"):
    return Plan(id=uuid4(), code="pro", name="Pro", plan_type=plan_type, grant_token_credits=grant, status="active")


def _membership(account_id, order_id):
    return Membership(
        account_id=account_id,
        plan_id=uuid4(),
        status="active",
        started_at=datetime.now(UTC).replace(tzinfo=None),
        expires_at=datetime.now(UTC).replace(tzinfo=None) + timedelta(days=30),
        source="order",
        source_id=order_id,
    )


def _credit(account_id, permanent=0, quota=0):
    return CreditAccount(account_id=account_id, permanent_credit=permanent, quota_credit=quota, total_granted=0, total_consumed=0)


def _commission_tx(account_id):
    return BalanceTransaction(account_id=account_id, amount=Decimal("30.00"), balance_after=Decimal("30.00"), amount_type="commission", source="order", source_id=uuid4())


def _consume_tx(account_id, credits):
    return CreditTransaction(
        account_id=account_id,
        amount=-int(credits),
        balance_after=0,
        transaction_type="consume",
        source="msg",
        source_id=uuid4(),
        description="consume",
    )


class TestWithdrawal:
    def test_create_should_debit_and_persist_payout_info(self):
        account_id = uuid4()
        balance_stub = _BalanceStub()
        session = _SessionStub([])
        service = WithdrawalService(session=session, balance_service=balance_stub)

        row = service.create(account_id, "50.00", **VALID_PAYOUT)

        assert row.id is not None
        assert row.status == "pending"
        assert float(row.amount) == 50.00
        assert row.account_name == "张三"
        assert row.bank_card_no == "62220212345678903"
        assert row.bank_name == "中国工商银行北京分行"
        assert row.phone == "13800138000"
        assert len(balance_stub.debits) == 1
        assert balance_stub.debits[0]["amount_type"] == "withdraw"

    def test_create_should_require_payout_info(self):
        service = WithdrawalService(session=_SessionStub([]), balance_service=_BalanceStub())
        with pytest.raises(FailException, match="持卡人姓名"):
            service.create(uuid4(), "50.00")
        with pytest.raises(FailException, match="开户行"):
            service.create(uuid4(), "50.00", **{**VALID_PAYOUT, "bank_name": ""})
        with pytest.raises(FailException, match="11 位手机号"):
            service.create(uuid4(), "50.00", **{**VALID_PAYOUT, "phone": "12345"})
        with pytest.raises(FailException, match="银行卡号"):
            service.create(uuid4(), "50.00", **{**VALID_PAYOUT, "bank_card_no": "622202"})
        with pytest.raises(FailException, match="校验未通过"):
            service.create(uuid4(), "50.00", **{**VALID_PAYOUT, "bank_card_no": "62220212345678904"})

    def test_normalize_payout_info_strips_common_separators(self):
        info = WithdrawalService.normalize_payout_info(
            " 李四 ",
            "6222 0212 3456 7890 3",
            " 招商银行 ",
            "+86 138-0013-8000",
        )
        assert info == {
            "account_name": "李四",
            "bank_card_no": "62220212345678903",
            "bank_name": "招商银行",
            "phone": "13800138000",
        }

    def test_create_should_reject_below_minimum(self):
        service = WithdrawalService(session=_SessionStub([]), balance_service=_BalanceStub())
        with pytest.raises(FailException, match="最低提现金额"):
            service.create(uuid4(), "0.50", **VALID_PAYOUT)

    @pytest.mark.parametrize("raw", ["nan", "NaN", "Infinity", "-Infinity", "abc", "", "-1", "0", "999999999999999999999"])
    def test_create_should_reject_non_finite_or_out_of_range_without_side_effects(self, raw):
        """NaN / Infinity / 超大数 / 非法文本一律业务错误，绝不进入 Numeric(12,2)。"""
        session = _SessionStub([])
        balance_stub = _BalanceStub()
        service = WithdrawalService(session=session, balance_service=balance_stub)

        with pytest.raises(FailException):
            service.create(uuid4(), raw, **VALID_PAYOUT)

        assert session.added == []
        assert balance_stub.debits == []

    def test_create_should_reject_amount_over_balance(self):
        session = _SessionStub([])
        balance_stub = _BalanceStub(balance=Decimal("10.00"))
        service = WithdrawalService(session=session, balance_service=balance_stub)

        with pytest.raises(FailException, match="可用余额"):
            service.create(uuid4(), "50.00", **VALID_PAYOUT)

        assert session.added == []
        assert balance_stub.debits == []

    def test_cancel_should_refund_balance(self):
        account_id = uuid4()
        balance_stub = _BalanceStub()
        row = WithdrawalRequest(account_id=account_id, amount=Decimal("50.00"), status="pending")
        session = _SessionStub([_QueryStub(one_or_none_result=row)])
        service = WithdrawalService(session=session, balance_service=balance_stub)

        service.cancel(account_id, row.id)

        assert row.status == "cancelled"
        assert len(balance_stub.credits) == 1
        assert balance_stub.credits[0]["amount_type"] == "refund"

    def test_reject_should_refund_and_close(self):
        account_id = uuid4()
        balance_stub = _BalanceStub()
        row = WithdrawalRequest(account_id=account_id, amount=Decimal("50.00"), status="pending")
        session = _SessionStub([_QueryStub(one_or_none_result=row)])
        service = WithdrawalService(session=session, balance_service=balance_stub)

        row = service.reject(row.id, reviewer_id=uuid4(), review_note="拒绝")

        assert row.status == "rejected"
        assert len(balance_stub.credits) == 1
        assert session.commits == 1

    def test_approve_should_record_payout_note(self):
        row = WithdrawalRequest(account_id=uuid4(), amount=Decimal("50.00"), status="pending", **VALID_PAYOUT)
        session = _SessionStub([_QueryStub(one_or_none_result=row)])
        service = WithdrawalService(session=session, balance_service=_BalanceStub())

        row = service.approve(row.id, reviewer_id=uuid4(), review_note="已打款", payout_note="流水号 20261219001")

        assert row.status == "approved"
        assert row.payout_note == "流水号 20261219001"

    def test_serialize_masks_payout_info_for_user_and_exposes_full_for_admin(self):
        row = WithdrawalRequest(account_id=uuid4(), amount=Decimal("50.00"), status="pending", **VALID_PAYOUT)
        row.id = uuid4()
        user_view = WithdrawalService._serialize(row)
        admin_view = WithdrawalService._serialize(row, admin=True)

        assert user_view["bank_card_masked"] == "6222 **** **** 8903"
        assert user_view["phone_masked"] == "138****8000"
        assert "bank_card_no" not in user_view
        assert "phone" not in user_view
        assert admin_view["bank_card_no"] == "62220212345678903"
        assert admin_view["phone"] == "13800138000"


class TestRefundPolicy:
    def test_unconsumed_order_refunds_full_amount(self):
        quote = compute_refund_quote(order_amount="100.00", grant_credits=10000, consumed_credits=0, credits_per_yuan=100)
        assert quote.deducted_amount == Decimal("0.00")
        assert quote.refund_amount == Decimal("100.00")
        assert quote.refundable is True

    def test_single_consumed_credit_still_deducts_minimum_010(self):
        quote = compute_refund_quote(order_amount="100.00", grant_credits=10000, consumed_credits=1, credits_per_yuan=100)
        assert quote.deducted_amount == Decimal("0.10")
        assert quote.refund_amount == Decimal("99.90")

    def test_consumed_credits_convert_at_current_rate(self):
        quote = compute_refund_quote(order_amount="100.00", grant_credits=10000, consumed_credits=500, credits_per_yuan=100)
        assert quote.deducted_amount == Decimal("5.00")
        assert quote.refund_amount == Decimal("95.00")

    def test_fractional_deduction_rounds_up_to_cents(self):
        # 消耗 3 算力 / 汇率 100 = 0.03 元；向上取整到分仍为 0.03（最低 0.10 生效前先看是否高于最低）
        quote = compute_refund_quote(order_amount="100.00", grant_credits=10000, consumed_credits=15, credits_per_yuan=100)
        assert quote.deducted_amount == Decimal("0.15")
        assert quote.refund_amount == Decimal("99.85")

    def test_consumed_capped_by_order_grant(self):
        quote = compute_refund_quote(order_amount="100.00", grant_credits=100, consumed_credits=5000, credits_per_yuan=1)
        assert quote.consumed_credits == 100
        assert quote.refund_amount == Decimal("0.00")
        assert quote.refundable is False

    def test_deduction_over_order_amount_is_not_refundable(self):
        quote = compute_refund_quote(order_amount="0.05", grant_credits=100, consumed_credits=1, credits_per_yuan=100)
        assert quote.deducted_amount == Decimal("0.10")
        assert quote.refund_amount == Decimal("0.00")
        assert quote.refundable is False

    def test_invalid_rate_falls_back_to_default_100(self):
        quote = compute_refund_quote(order_amount="100.00", grant_credits=10000, consumed_credits=500, credits_per_yuan=0)
        assert quote.credits_per_yuan == Decimal("100")
        assert quote.deducted_amount == Decimal("5.00")

    def test_refund_window_is_seven_days_inclusive(self):
        paid_at = datetime(2026, 12, 19, 10, 0, 0)
        assert refund_window_deadline(paid_at) == paid_at + timedelta(days=7)
        assert is_refund_window_open(paid_at, now=paid_at + timedelta(days=7)) is True
        assert is_refund_window_open(paid_at, now=paid_at + timedelta(days=7, seconds=1)) is False
        assert is_refund_window_open(None) is False


class TestRefundCreate:
    def test_create_should_require_paid_order(self):
        account_id = uuid4()
        order = _order(account_id, status="pending")
        session = _SessionStub([_QueryStub(one_or_none_result=order)])
        service = RefundService(session=session, balance_service=_BalanceStub())
        with pytest.raises(FailException, match="仅已支付"):
            service.create(account_id, "PO-1")

    def test_create_should_reject_duplicate_pending_request(self):
        account_id = uuid4()
        order = _order(account_id)
        existing = ReturnRequest(account_id=account_id, order_id=order.id, amount=order.amount, status="pending")
        session = _SessionStub([
            _QueryStub(one_or_none_result=order),
            _QueryStub(first_result=existing),
        ])
        service = RefundService(session=session, balance_service=_BalanceStub())
        with pytest.raises(FailException, match="待处理"):
            service.create(account_id, "PO-1")

    def test_create_should_reject_order_paid_more_than_7_days_ago(self):
        account_id = uuid4()
        order = _order(account_id)
        order.paid_at = datetime.now(UTC).replace(tzinfo=None) - timedelta(days=8)
        session = _SessionStub([_QueryStub(one_or_none_result=order)])
        service = RefundService(session=session, balance_service=_BalanceStub())
        with pytest.raises(FailException, match="超过 7 天"):
            service.create(account_id, "PO-1")

    def test_preview_should_report_expired_refund_window(self):
        account_id = uuid4()
        order = _order(account_id)
        order.paid_at = datetime.now(UTC).replace(tzinfo=None) - timedelta(days=8)
        session = _SessionStub([
            _QueryStub(one_or_none_result=order),
            _QueryStub(one_or_none_result=SimpleNamespace(value_numeric=100)),
        ])
        service = RefundService(session=session, balance_service=_BalanceStub())
        result = service.preview(account_id, "PO-1")
        assert result["refundable"] is False
        assert result["not_refundable_reason"] == "refund_window_expired"
        assert result["refund_deadline"] is not None

    def test_create_should_reject_when_existing_request_was_rejected(self):
        """return_request.order_id 唯一约束：被驳回后再次申请必须给业务错误而不是 500。"""
        account_id = uuid4()
        order = _order(account_id)
        existing = ReturnRequest(account_id=account_id, order_id=order.id, amount=order.amount, status="rejected")
        session = _SessionStub([
            _QueryStub(one_or_none_result=order),
            _QueryStub(first_result=existing),
        ])
        service = RefundService(session=session, balance_service=_BalanceStub())
        with pytest.raises(FailException, match="已被驳回"):
            service.create(account_id, "PO-1")

    def test_create_should_map_concurrent_duplicate_integrity_error_to_business_error(self):
        account_id = uuid4()
        plan = _plan(grant=100)
        order = _order(account_id, plan_id=plan.id)

        class _RaceSession(_SessionStub):
            def commit(self):
                from sqlalchemy.exc import IntegrityError

                raise IntegrityError("stmt", {}, Exception("uq_return_request_order_id"))

        session = _RaceSession([
            _QueryStub(one_or_none_result=order),
            _QueryStub(first_result=None),
            _QueryStub(first_result=_lot(account_id, order.id, granted=100, consumed=0)),  # 批次
            _QueryStub(one_or_none_result=None),  # BillingConfig
        ])
        service = RefundService(session=session, balance_service=_BalanceStub())
        with pytest.raises(FailException, match="已有退款申请"):
            service.create(account_id, "PO-1")
        assert session.rollbacks == 1

    def test_create_should_reject_when_consumption_exceeds_order_amount(self):
        account_id = uuid4()
        plan = _plan(grant=100)
        order = _order(account_id, plan_id=plan.id)
        session = _SessionStub([
            _QueryStub(one_or_none_result=order),
            _QueryStub(first_result=None),
            _QueryStub(first_result=_lot(account_id, order.id, granted=100, consumed=100)),
            _QueryStub(one_or_none_result=SimpleNamespace(value_numeric=1)),
        ])
        service = RefundService(session=session, balance_service=_BalanceStub())
        with pytest.raises(FailException, match="已超过可退金额"):
            service.create(account_id, "PO-1")

    def test_create_should_allow_partial_refund_after_usage_with_deduction(self):
        account_id = uuid4()
        plan = _plan(grant=100)
        order = _order(account_id, plan_id=plan.id, amount="100.00")
        session = _SessionStub([
            _QueryStub(one_or_none_result=order),
            _QueryStub(first_result=None),
            _QueryStub(first_result=_lot(account_id, order.id, granted=100, consumed=1)),
            _QueryStub(one_or_none_result=SimpleNamespace(value_numeric=100)),
        ])
        service = RefundService(session=session, balance_service=_BalanceStub())
        refund = service.create(account_id, "PO-1", reason="用了一点")
        assert refund.status == "pending"
        assert refund.consumed_credits == 1
        assert float(refund.deducted_amount) == 0.10
        assert float(refund.refund_amount) == 99.90
        assert any(isinstance(item, ReturnRequest) for item in session.added)

    def test_create_should_allow_when_unconsumed(self):
        account_id = uuid4()
        plan = _plan(grant=100)
        order = _order(account_id, plan_id=plan.id, amount="100.00")
        session = _SessionStub([
            _QueryStub(one_or_none_result=order),
            _QueryStub(first_result=None),
            _QueryStub(first_result=_lot(account_id, order.id, granted=100, consumed=0)),
            _QueryStub(one_or_none_result=None),
        ])
        service = RefundService(session=session, balance_service=_BalanceStub())
        refund = service.create(account_id, "PO-1", reason="不想要了")
        assert refund.status == "pending"
        assert float(refund.deducted_amount) == 0.00
        assert float(refund.refund_amount) == 100.00

    def test_create_should_reject_when_order_lot_is_missing_for_positive_grant(self):
        """新订单都有批次；缺失批次且套餐有授予（历史/异常数据）→ 拒绝而不是按 0 消耗全额退。"""
        account_id = uuid4()
        plan = _plan(grant=100)
        order = _order(account_id, plan_id=plan.id)
        session = _SessionStub([
            _QueryStub(one_or_none_result=order),
            _QueryStub(first_result=None),
            _QueryStub(first_result=None),          # 无批次
            _QueryStub(one_or_none_result=plan),    # 查套餐确认应有授予
        ])
        service = RefundService(session=session, balance_service=_BalanceStub())
        with pytest.raises(FailException, match="缺少算力权益批次记录"):
            service.create(account_id, "PO-1")

    def test_create_should_reject_storage_addon_when_usage_exceeds_remaining_quota(self, monkeypatch):
        account_id = uuid4()
        plan = _plan(grant=0, plan_type="storage_addon")
        order = _order(account_id, plan_id=plan.id, plan_type="storage_addon", amount="10.00")
        entitlement = PlanEntitlement(plan_id=plan.id, feature_key="storage_quota_gb", feature_value="10", value_type="number")
        session = _SessionStub([
            _QueryStub(one_or_none_result=order),
            _QueryStub(first_result=None),
            _QueryStub(one_or_none_result=None),       # read_credits_per_yuan
            _QueryStub(one_or_none_result=plan),       # _ensure_storage_addon_refundable → _plan_for
            _QueryStub(one_or_none_result=entitlement),
        ])
        service = RefundService(session=session, balance_service=_BalanceStub())
        gb = 1024 ** 3
        monkeypatch.setattr(service, "_storage_addon_quota_snapshot", lambda _order: (15 * gb, 6 * gb))
        with pytest.raises(FailException, match="已用存储超过退款后可用容量"):
            service.create(account_id, "PO-1")

        session = _SessionStub([
            _QueryStub(one_or_none_result=order),
            _QueryStub(first_result=None),
            _QueryStub(one_or_none_result=None),
            _QueryStub(one_or_none_result=plan),
            _QueryStub(one_or_none_result=entitlement),
        ])
        service = RefundService(session=session, balance_service=_BalanceStub())
        monkeypatch.setattr(service, "_storage_addon_quota_snapshot", lambda _order: (15 * gb, 4 * gb))
        refund = service.create(account_id, "PO-1")
        assert float(refund.refund_amount) == 10.00


class TestRefundApprove:
    def test_approve_balance_membership_order_should_refund_and_clawback(self):
        account_id = uuid4()
        inviter_id = uuid4()
        plan = _plan(grant=100)
        order = _order(account_id, plan_id=plan.id)
        member = _membership(account_id, order.id)
        lot = _lot(account_id, order.id, pool="quota", granted=100, consumed=0)
        credit = _credit(account_id, permanent=0, quota=100)
        commission = _commission_tx(inviter_id)
        refund = ReturnRequest(account_id=account_id, order_id=order.id, amount=order.amount, status="pending")
        session = _SessionStub([
            _QueryStub(one_or_none_result=refund),          # ReturnRequest
            _QueryStub(one_or_none_result=order),           # PurchaseOrder
            _QueryStub(first_result=lot),                   # 折算：订单批次
            _QueryStub(one_or_none_result=None),            # BillingConfig
            _QueryStub(first_result=member),                # membership
            _QueryStub(first_result=lot),                   # 回收：订单批次
            _QueryStub(one_or_none_result=credit),          # 回收：CreditAccount
            _QueryStub(one_or_none_result=commission),      # _clawback_commission
        ])
        balance_stub = _BalanceStub()
        service = RefundService(session=session, balance_service=balance_stub)

        refund = service.approve(refund.id)

        assert refund.status == "approved"
        assert order.status == "refunded"
        assert member.status == "expired"
        assert lot.status == "reclaimed" and lot.remaining_credits == 0
        assert credit.quota_credit == 0
        assert refund.refund_channel == "balance"
        assert refund.channel_status == "success"
        assert float(refund.refund_amount) == 100.00
        assert len(balance_stub.credits) == 1
        assert balance_stub.credits[0]["amount_type"] == "refund"
        assert balance_stub.credits[0]["amount"] == Decimal("100.00")
        assert len(balance_stub.debits) == 1
        assert balance_stub.debits[0]["amount_type"] == "refund"
        assert session.commits == 1

    def test_approve_should_deduct_consumed_credits_from_balance_refund(self):
        account_id = uuid4()
        plan = _plan(grant=10000)
        order = _order(account_id, plan_id=plan.id, amount="100.00")
        member = _membership(account_id, order.id)
        lot = _lot(account_id, order.id, pool="quota", granted=10000, consumed=500)
        credit = _credit(account_id, permanent=0, quota=9500)
        refund = ReturnRequest(account_id=account_id, order_id=order.id, amount=order.amount, status="pending")
        session = _SessionStub([
            _QueryStub(one_or_none_result=refund),
            _QueryStub(one_or_none_result=order),
            _QueryStub(first_result=lot),                   # 折算批次
            _QueryStub(one_or_none_result=SimpleNamespace(value_numeric=100)),
            _QueryStub(first_result=member),
            _QueryStub(first_result=lot),                   # 回收批次
            _QueryStub(one_or_none_result=credit),
            _QueryStub(one_or_none_result=None),            # 无佣金流水
        ])
        balance_stub = _BalanceStub()
        service = RefundService(session=session, balance_service=balance_stub)

        refund = service.approve(refund.id)

        assert refund.status == "approved"
        assert credit.quota_credit == 0
        assert lot.status == "reclaimed" and lot.remaining_credits == 0
        assert refund.consumed_credits == 500
        assert float(refund.deducted_amount) == 5.00
        assert float(refund.refund_amount) == 95.00
        assert balance_stub.credits[0]["amount"] == Decimal("95.00")

    def test_approve_should_reject_order_after_refund_window(self):
        account_id = uuid4()
        order = _order(account_id)
        order.paid_at = datetime.now(UTC).replace(tzinfo=None) - timedelta(days=8)
        refund = ReturnRequest(account_id=account_id, order_id=order.id, amount=order.amount, status="pending")
        session = _SessionStub([
            _QueryStub(one_or_none_result=refund),
            _QueryStub(one_or_none_result=order),
        ])
        service = RefundService(session=session, balance_service=_BalanceStub())
        with pytest.raises(FailException, match="超过 7 天"):
            service.approve(refund.id)

    def test_approve_should_clawback_frozen_commission_without_touching_available_balance(self):
        """7 天窗口内退款的佣金回扣直接扣冻结佣金，不动上级可用余额、不会为负。"""
        account_id = uuid4()
        inviter_id = uuid4()
        plan = _plan(grant=1000)
        order = _order(account_id, plan_id=plan.id)
        member = _membership(account_id, order.id)
        lot = _lot(account_id, order.id, pool="quota", granted=1000, consumed=0)
        credit = _credit(account_id, permanent=0, quota=1000)
        commission = BalanceTransaction(
            account_id=inviter_id,
            amount=Decimal("30.00"),
            balance_after=Decimal("0.00"),
            amount_type="commission",
            source="order",
            source_id=order.id,
            description="下级购买返佣 30%",
            frozen_until=datetime.now(UTC).replace(tzinfo=None) + timedelta(days=6),
        )
        refund = ReturnRequest(account_id=account_id, order_id=order.id, amount=order.amount, status="pending")
        session = _SessionStub([
            _QueryStub(one_or_none_result=refund),
            _QueryStub(one_or_none_result=order),
            _QueryStub(first_result=lot),
            _QueryStub(one_or_none_result=None),
            _QueryStub(first_result=member),
            _QueryStub(first_result=lot),
            _QueryStub(one_or_none_result=credit),
            _QueryStub(one_or_none_result=commission),
        ])
        balance_stub = _BalanceStub()
        service = RefundService(session=session, balance_service=balance_stub)

        refund = service.approve(refund.id)

        assert refund.status == "approved"
        assert order.status == "refunded"
        assert balance_stub.debits == []  # 不动可用余额
        assert len(balance_stub.frozen_debits) == 1
        assert balance_stub.frozen_debits[0]["amount"] == Decimal("30.00")
        assert commission.frozen_resolved_at is not None

    def test_approve_should_hold_when_clawback_insufficient(self):
        account_id = uuid4()
        inviter_id = uuid4()
        plan = _plan(grant=100)
        order = _order(account_id, plan_id=plan.id)
        member = _membership(account_id, order.id)
        lot = _lot(account_id, order.id, pool="quota", granted=100, consumed=0)
        credit = _credit(account_id, permanent=0, quota=100)
        commission = _commission_tx(inviter_id)
        refund = ReturnRequest(account_id=account_id, order_id=order.id, amount=order.amount, status="pending")
        session = _SessionStub([
            _QueryStub(one_or_none_result=refund),
            _QueryStub(one_or_none_result=order),
            _QueryStub(first_result=lot),
            _QueryStub(one_or_none_result=None),
            _QueryStub(first_result=member),
            _QueryStub(first_result=lot),
            _QueryStub(one_or_none_result=credit),
            _QueryStub(one_or_none_result=commission),
        ])
        balance_stub = _BalanceStub(debit_error="余额不足")
        service = RefundService(session=session, balance_service=balance_stub)

        refund = service.approve(refund.id)

        assert refund.status == "approved"
        assert order.status == "refund_hold"
        assert "人工" in refund.review_note

    def test_approve_should_preserve_other_orders_credits_when_reclaiming_order_lot(self):
        """按订单拆分核心：回收只扣本订单批次剩余，不动同账户其它订单/加油包的额度。"""
        account_id = uuid4()
        plan = _plan(grant=10000)
        order = _order(account_id, plan_id=plan.id, amount="100.00")
        member = _membership(account_id, order.id)
        # 本订单批次：授予 10000，已用 500，剩余 9500
        lot = _lot(account_id, order.id, pool="quota", granted=10000, consumed=500, remaining=9500)
        # 账户配额池共 14500 = 本订单剩余 9500 + 另一张订单/卡密剩余 5000
        credit = _credit(account_id, permanent=0, quota=14500)
        refund = ReturnRequest(account_id=account_id, order_id=order.id, amount=order.amount, status="pending")
        session = _SessionStub([
            _QueryStub(one_or_none_result=refund),
            _QueryStub(one_or_none_result=order),
            _QueryStub(first_result=lot),
            _QueryStub(one_or_none_result=SimpleNamespace(value_numeric=100)),
            _QueryStub(first_result=member),
            _QueryStub(first_result=lot),
            _QueryStub(one_or_none_result=credit),
            _QueryStub(one_or_none_result=None),
        ])
        service = RefundService(session=session, balance_service=_BalanceStub())

        refund = service.approve(refund.id)

        assert refund.status == "approved"
        assert credit.quota_credit == 5000  # 其它来源的 5000 额度保留
        assert lot.status == "reclaimed" and lot.remaining_credits == 0
        assert refund.refund_amount == Decimal("95.00")

    def test_approve_balance_topup_order_should_refund_via_channel_and_deduct_balance(self, monkeypatch):
        from internal.service.payment import gateway_base

        account_id = uuid4()
        order = _order(account_id, plan_type="balance", pay_method="alipay", amount="50.00")
        refund = ReturnRequest(account_id=account_id, order_id=order.id, amount=order.amount, status="pending")
        session = _SessionStub([
            _QueryStub(one_or_none_result=refund),
            _QueryStub(one_or_none_result=order),
            _QueryStub(one_or_none_result=None),             # BillingConfig
        ])
        balance_stub = _BalanceStub()
        adapter = _RefundAdapterStub(result={"refund_id": "ali-1", "status": "SUCCESS"})
        monkeypatch.setattr(gateway_base, "get_payment_adapter", lambda provider, config: adapter)
        service = RefundService(session=session, balance_service=balance_stub, payment_config_service=_PaymentConfigStub())

        refund = service.approve(refund.id)

        assert order.status == "refunded"
        assert refund.status == "approved"
        assert refund.refund_channel == "alipay"
        assert refund.refund_no == "RFPO-1"
        assert refund.channel_status == "success"
        assert len(adapter.calls) == 1
        assert adapter.calls[0]["amount"] == 50.0
        assert len(balance_stub.debits) == 1
        assert balance_stub.debits[0]["amount_type"] == "refund"
        assert balance_stub.debits[0]["amount"] == Decimal("50.00")

    def test_approve_balance_topup_should_go_manual_when_channel_fails(self, monkeypatch):
        from internal.service.payment import gateway_base

        account_id = uuid4()
        order = _order(account_id, plan_type="balance", pay_method="wechat", amount="50.00")
        refund = ReturnRequest(account_id=account_id, order_id=order.id, amount=order.amount, status="pending")
        session = _SessionStub([
            _QueryStub(one_or_none_result=refund),
            _QueryStub(one_or_none_result=order),
            _QueryStub(one_or_none_result=None),             # BillingConfig
        ])
        balance_stub = _BalanceStub()
        adapter = _RefundAdapterStub(error=PaymentRefundError("商户退款余额不足"))
        monkeypatch.setattr(gateway_base, "get_payment_adapter", lambda provider, config: adapter)
        service = RefundService(session=session, balance_service=balance_stub, payment_config_service=_PaymentConfigStub())

        refund = service.approve(refund.id)

        assert refund.status == "manual_pending"
        assert order.status == "paid"
        assert balance_stub.debits == []
        assert "商户退款余额不足" in refund.channel_message
        assert float(refund.refund_amount) == 50.00

    def test_approve_online_credits_order_should_refund_via_channel_and_reclaim_remaining(self, monkeypatch):
        from internal.service.payment import gateway_base

        account_id = uuid4()
        plan = _plan(grant=100, plan_type="credits")
        order = _order(account_id, plan_id=plan.id, plan_type="credits", pay_method="wechat", amount="100.00")
        lot = _lot(account_id, order.id, pool="permanent", granted=100, consumed=0)
        credit = _credit(account_id, permanent=100, quota=0)
        refund = ReturnRequest(account_id=account_id, order_id=order.id, amount=order.amount, status="pending")
        session = _SessionStub([
            _QueryStub(one_or_none_result=refund),
            _QueryStub(one_or_none_result=order),
            _QueryStub(first_result=lot),                   # 折算批次
            _QueryStub(one_or_none_result=None),             # BillingConfig
            _QueryStub(first_result=lot),                   # 回收批次
            _QueryStub(one_or_none_result=credit),           # 回收 CreditAccount
            _QueryStub(one_or_none_result=None),             # 无佣金流水
        ])
        adapter = _RefundAdapterStub()
        monkeypatch.setattr(gateway_base, "get_payment_adapter", lambda provider, config: adapter)
        service = RefundService(session=session, balance_service=_BalanceStub(), payment_config_service=_PaymentConfigStub())

        refund = service.approve(refund.id)

        assert refund.status == "approved"
        assert order.status == "refunded"
        assert refund.refund_channel == "wechat"
        assert refund.refund_no == "RFPO-1"
        assert refund.channel_status == "success"
        assert credit.permanent_credit == 0
        assert lot.status == "reclaimed" and lot.remaining_credits == 0
        assert len(adapter.calls) == 1
        assert adapter.calls[0]["amount"] == 100.0

    def test_approve_online_should_go_manual_when_channel_not_configured(self, monkeypatch):
        from internal.service.payment import gateway_base

        account_id = uuid4()
        plan = _plan(grant=100, plan_type="credits")
        order = _order(account_id, plan_id=plan.id, plan_type="credits", pay_method="alipay", amount="100.00")
        lot = _lot(account_id, order.id, pool="permanent", granted=100, consumed=0)
        credit = _credit(account_id, permanent=100, quota=0)
        refund = ReturnRequest(account_id=account_id, order_id=order.id, amount=order.amount, status="pending")
        session = _SessionStub([
            _QueryStub(one_or_none_result=refund),
            _QueryStub(one_or_none_result=order),
            _QueryStub(first_result=lot),
            _QueryStub(one_or_none_result=None),
        ])

        def _raise_not_configured(provider, config):
            raise PaymentChannelNotConfigured("支付宝渠道未启用")

        monkeypatch.setattr(gateway_base, "get_payment_adapter", _raise_not_configured)
        service = RefundService(session=session, balance_service=_BalanceStub(), payment_config_service=_PaymentConfigStub(enabled=False))

        refund = service.approve(refund.id)

        assert refund.status == "manual_pending"
        assert order.status == "paid"
        assert credit.permanent_credit == 100
        assert lot.remaining_credits == 100
        assert "未配置或未启用" in refund.channel_message

    def test_manual_complete_should_reclaim_rights_and_close_manual_pending(self):
        account_id = uuid4()
        plan = _plan(grant=100, plan_type="credits")
        order = _order(account_id, plan_id=plan.id, plan_type="credits", pay_method="wechat", amount="100.00")
        lot = _lot(account_id, order.id, pool="permanent", granted=100, consumed=0)
        credit = _credit(account_id, permanent=100, quota=0)
        refund = ReturnRequest(
            account_id=account_id,
            order_id=order.id,
            amount=order.amount,
            status="manual_pending",
            consumed_credits=0,
            deducted_amount=Decimal("0.00"),
            refund_amount=Decimal("100.00"),
            refund_channel="wechat",
            channel_status="failed",
            channel_message="渠道退款失败",
        )
        session = _SessionStub([
            _QueryStub(one_or_none_result=refund),
            _QueryStub(one_or_none_result=order),
            _QueryStub(first_result=lot),        # 回收批次
            _QueryStub(one_or_none_result=credit),
            _QueryStub(one_or_none_result=None),
        ])
        service = RefundService(session=session, balance_service=_BalanceStub())

        refund = service.manual_complete(refund.id, reviewer_id=uuid4(), review_note="已通过微信商户后台人工退款")

        assert refund.status == "approved"
        assert refund.channel_status == "manual"
        assert order.status == "refunded"
        assert credit.permanent_credit == 0
        assert lot.status == "reclaimed" and lot.remaining_credits == 0

    def test_approve_should_reject_when_consumption_exceeds_refundable_amount(self):
        account_id = uuid4()
        plan = _plan(grant=100)
        order = _order(account_id, plan_id=plan.id, amount="100.00")
        lot = _lot(account_id, order.id, pool="quota", granted=100, consumed=100)
        refund = ReturnRequest(account_id=account_id, order_id=order.id, amount=order.amount, status="pending")
        session = _SessionStub([
            _QueryStub(one_or_none_result=refund),
            _QueryStub(one_or_none_result=order),
            _QueryStub(first_result=lot),
            _QueryStub(one_or_none_result=SimpleNamespace(value_numeric=1)),
        ])
        service = RefundService(session=session, balance_service=_BalanceStub())
        with pytest.raises(FailException, match="已超过可退金额"):
            service.approve(refund.id)

    def test_approve_storage_addon_should_refund_balance_and_release_quota(self, monkeypatch):
        account_id = uuid4()
        plan = _plan(grant=0, plan_type="storage_addon")
        order = _order(account_id, plan_id=plan.id, plan_type="storage_addon", pay_method="balance", amount="10.00")
        entitlement = PlanEntitlement(plan_id=plan.id, feature_key="storage_quota_gb", feature_value="10", value_type="number")
        refund = ReturnRequest(account_id=account_id, order_id=order.id, amount=order.amount, status="pending")
        session = _SessionStub([
            _QueryStub(one_or_none_result=refund),
            _QueryStub(one_or_none_result=order),
            _QueryStub(one_or_none_result=None),       # read_credits_per_yuan
            _QueryStub(one_or_none_result=plan),       # _ensure_storage_addon_refundable → Plan
            _QueryStub(one_or_none_result=entitlement),
            _QueryStub(one_or_none_result=None),       # 无佣金流水
        ])
        balance_stub = _BalanceStub()
        service = RefundService(session=session, balance_service=balance_stub)
        gb = 1024 ** 3
        monkeypatch.setattr(service, "_storage_addon_quota_snapshot", lambda _order: (15 * gb, 4 * gb))

        refund = service.approve(refund.id)

        assert refund.status == "approved"
        assert order.status == "refunded"
        assert refund.refund_channel == "balance"
        assert balance_stub.credits[0]["amount"] == Decimal("10.00")

    def test_approve_should_reject_storage_addon_when_usage_exceeds_remaining_quota(self, monkeypatch):
        account_id = uuid4()
        plan = _plan(grant=0, plan_type="storage_addon")
        order = _order(account_id, plan_id=plan.id, plan_type="storage_addon", pay_method="balance", amount="10.00")
        entitlement = PlanEntitlement(plan_id=plan.id, feature_key="storage_quota_gb", feature_value="10", value_type="number")
        refund = ReturnRequest(account_id=account_id, order_id=order.id, amount=order.amount, status="pending")
        session = _SessionStub([
            _QueryStub(one_or_none_result=refund),
            _QueryStub(one_or_none_result=order),
            _QueryStub(one_or_none_result=None),
            _QueryStub(one_or_none_result=plan),
            _QueryStub(one_or_none_result=entitlement),
        ])
        service = RefundService(session=session, balance_service=_BalanceStub())
        gb = 1024 ** 3
        monkeypatch.setattr(service, "_storage_addon_quota_snapshot", lambda _order: (15 * gb, 6 * gb))
        with pytest.raises(FailException, match="已用存储超过退款后可用容量"):
            service.approve(refund.id)

    def test_reject_should_close_request(self):
        account_id = uuid4()
        order = _order(account_id)
        refund = ReturnRequest(account_id=account_id, order_id=order.id, amount=order.amount, status="pending")
        session = _SessionStub([_QueryStub(one_or_none_result=refund)])
        service = RefundService(session=session, balance_service=_BalanceStub())

        refund = service.reject(refund.id, review_note="不符合退款条件")

        assert refund.status == "rejected"
        assert session.commits == 1
