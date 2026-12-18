from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from decimal import Decimal

from internal.exception import FailException
from internal.model.account import Account
from internal.model.billing import Membership, Plan
from internal.model.distribution import (
    BalanceAccount,
    BalanceTransaction,
    DistributionRelation,
    PurchaseOrder,
    ReferralCode,
)
from internal.service.distribution_service import DistributionService


class _QueryStub:
    def __init__(self, *, one_or_none_result=None, all_result=None, count_result=0, first_result=None):
        self._one_or_none_result = one_or_none_result
        self._all_result = [] if all_result is None else all_result
        self._count_result = count_result
        self._first_result = first_result
        self.filters = []
        self.order_by_args = []
        self.deleted = []

    def filter(self, *args, **kwargs):
        self.filters.append((args, kwargs))
        return self

    def order_by(self, *args):
        self.order_by_args.append(args)
        return self

    def with_for_update(self):
        return self

    def join(self, *args, **kwargs):
        return self

    def outerjoin(self, *args, **kwargs):
        return self

    def offset(self, value):
        return self

    def limit(self, value):
        return self

    def one_or_none(self):
        return self._one_or_none_result

    def first(self):
        return self._first_result

    def all(self):
        return self._all_result

    def count(self):
        return self._count_result

    def delete(self):
        self.deleted.append(True)


class _SessionStub:
    def __init__(self, queries=None):
        self._queries = list(queries or [])
        self.added = []
        self.deleted = []

    def query(self, *_args, **_kwargs):
        if self._queries:
            return self._queries.pop(0)
        return _QueryStub()

    def add(self, value):
        self.added.append(value)

    def delete(self, value):
        self.deleted.append(value)

    def commit(self):
        self.added.append("__commit__")


class _FlagStub:
    def __init__(self, enabled=True):
        self.enabled = enabled

    def is_enabled(self, code):
        return self.enabled


class _BalanceStub:
    def __init__(self):
        self.credits = []

    def ensure_account(self, account_id):
        return BalanceAccount(account_id=account_id)

    def get_account(self, account_id):
        return None

    def credit(self, account_id, amount, *, source, source_id, amount_type, rate=None, description="", frozen_until=None):
        self.credits.append({
            "account_id": account_id,
            "amount": amount,
            "source": source,
            "source_id": source_id,
            "amount_type": amount_type,
            "rate": rate,
            "frozen_until": frozen_until,
            "description": description,
        })


def _account(status="active"):
    return Account(id=uuid4(), name="Alice", status=status)


def _membership(account_id=None, *, status="active", days=30):
    """有效会员记录桩：生效判定（membership_is_effective）按库内约定用**naive UTC**。"""
    return Membership(
        account_id=account_id or uuid4(),
        status=status,
        expires_at=datetime.now(UTC).replace(tzinfo=None) + timedelta(days=days),
    )


def _plan(plan_type="membership", price="100.00"):
    return Plan(id=uuid4(), code="pro", name="Pro", plan_type=plan_type, price=price, duration_days=30, grant_token_credits=100, status="active")


def _relation(account_id, inviter_id, source="register"):
    return DistributionRelation(invitee_account_id=account_id, inviter_account_id=inviter_id, source=source)


class TestInviteCode:
    def test_validate_new_code_should_normalize_uppercase_and_enforce_format(self):
        assert DistributionService.validate_new_code(" abcd ") == "ABCD"
        assert DistributionService.validate_new_code("a-b_c1") == "A-B_C1"
        with pytest.raises(FailException, match="长度"):
            DistributionService.validate_new_code("ab")
        with pytest.raises(FailException, match="仅支持"):
            DistributionService.validate_new_code("ab@cd")

    def test_ensure_referral_code_should_generate_when_missing(self):
        session = _SessionStub([_QueryStub(one_or_none_result=None), _QueryStub(first_result=None)])
        service = DistributionService(session=session)
        referral = service.ensure_referral_code(uuid4())
        assert len(referral.code) == 8
        assert any(isinstance(item, ReferralCode) for item in session.added)

    def test_update_referral_code_should_reject_duplicate_case_insensitively(self):
        account_id = uuid4()
        existing = ReferralCode(account_id=account_id, code="OWN12345")
        session = _SessionStub([
            _QueryStub(one_or_none_result=existing),      # own referral
            _QueryStub(first_result=uuid4()),             # code exists (case-insensitive)
        ])
        service = DistributionService(session=session)
        with pytest.raises(FailException, match="已被使用"):
            service.update_referral_code(account_id, "abcd1234")

    def test_update_referral_code_should_be_idempotent_for_own_current_code(self):
        """改回自身当前码（大小写不敏感）应幂等成功，而非报「已被使用」。"""
        account_id = uuid4()
        existing = ReferralCode(account_id=account_id, code="ABCD1234")
        session = _SessionStub([_QueryStub(one_or_none_result=existing)])
        service = DistributionService(session=session)

        referral = service.update_referral_code(account_id, "abcd1234")

        assert referral.code == "ABCD1234"
        assert "__commit__" not in session.added

    def test_resolve_inviter_by_code_should_require_active_inviter(self):
        active = _account()
        disabled = _account(status="disabled")
        code = "CODE1234"

        def _build(inviter, membership=_membership()):
            referral = ReferralCode(account_id=inviter.id, code=code)
            return DistributionService(session=_SessionStub([
                _QueryStub(one_or_none_result=referral),
                _QueryStub(one_or_none_result=inviter),
                _QueryStub(first_result=membership),
            ]))

        assert _build(active).resolve_inviter_by_code("code1234") == active
        assert _build(disabled).resolve_inviter_by_code("CODE1234") is None

    def test_resolve_inviter_by_code_should_reject_inviter_without_membership(self):
        """分销资格前提（2026-10-07）：邀请人无有效会员时邀请码不可用。"""
        inviter = _account()
        referral = ReferralCode(account_id=inviter.id, code="CODE1234")
        service = DistributionService(session=_SessionStub([
            _QueryStub(one_or_none_result=referral),
            _QueryStub(one_or_none_result=inviter),
            _QueryStub(first_result=None),  # 无有效会员
        ]))

        assert service.resolve_inviter_by_code("CODE1234") is None


class TestDistributionRelation:
    def test_bind_superior_should_reject_self_binding(self):
        account_id = uuid4()
        service = DistributionService(session=_SessionStub())
        with pytest.raises(FailException, match="不能绑定自己"):
            service.bind_superior(account_id, account_id)

    def test_bind_superior_should_create_relation(self):
        invitee_id = uuid4()
        inviter = _account()
        session = _SessionStub([
            _QueryStub(one_or_none_result=inviter),   # inviter account
            _QueryStub(first_result=_membership()),   # inviter 有效会员（分销资格前提）
            _QueryStub(one_or_none_result=None),      # reverse relation
            _QueryStub(one_or_none_result=None),      # existing relation
        ])
        service = DistributionService(session=session)
        relation = service.bind_superior(invitee_id, inviter.id, source="register")
        assert relation.inviter_account_id == inviter.id
        assert relation.source == "register"
        assert any(isinstance(item, DistributionRelation) for item in session.added)

    def test_bind_superior_should_reject_mutual_superior(self):
        invitee_id = uuid4()
        inviter_id = uuid4()
        inviter = _account()
        reverse = _relation(inviter_id, invitee_id)
        session = _SessionStub([
            _QueryStub(one_or_none_result=inviter),
            _QueryStub(first_result=_membership()),
            _QueryStub(one_or_none_result=reverse),
        ])
        service = DistributionService(session=session)
        with pytest.raises(FailException, match="互为上下级"):
            service.bind_superior(invitee_id, inviter.id)

    def test_bind_superior_should_reject_inviter_without_membership(self):
        """无有效会员的邀请人不能新增下级（已有关系保留，仅拦截新建）。"""
        invitee_id = uuid4()
        inviter = _account()
        session = _SessionStub([
            _QueryStub(one_or_none_result=inviter),
            _QueryStub(first_result=None),  # 无有效会员
        ])
        service = DistributionService(session=session)
        with pytest.raises(FailException, match="有效会员"):
            service.bind_superior(invitee_id, inviter.id)

    def test_unbind_superior_should_delete_relation(self):
        invitee_id = uuid4()
        relation = _relation(invitee_id, uuid4())
        session = _SessionStub([_QueryStub(one_or_none_result=relation)])
        service = DistributionService(session=session)
        assert service.unbind_superior(invitee_id) is True
        assert session.deleted == [relation]


class TestCommissionRate:
    def test_rate_should_be_20_percent_until_five_subordinates(self):
        account = BalanceAccount(account_id=uuid4(), high_rate_locked=False)
        service = DistributionService(session=_SessionStub())
        assert service.commission_rate(account, 4) == Decimal("0.20")
        assert account.high_rate_locked is False

    def test_rate_should_lock_30_percent_at_five_subordinates(self):
        account = BalanceAccount(account_id=uuid4(), high_rate_locked=False)
        service = DistributionService(session=_SessionStub())
        rate = service.commission_rate(account, 5)
        assert rate == Decimal("0.30")
        assert account.high_rate_locked is True
        assert service.commission_rate(account, 2) == Decimal("0.30")


class TestSettleCommission:
    def test_settle_redeem_should_credit_inviter_at_20_percent(self):
        account_id = uuid4()
        inviter_id = uuid4()
        plan = _plan()
        source_id = uuid4()
        balance_stub = _BalanceStub()
        service = DistributionService(
            session=_SessionStub([
                _QueryStub(one_or_none_result=_relation(account_id, inviter_id)),
                _QueryStub(count_result=2),
            ]),
            balance_service=balance_stub,
            feature_flag_service=_FlagStub(enabled=True),
        )
        service.settle_commission_for_redeem(account_id, plan, source_id)
        assert len(balance_stub.credits) == 1
        credit = balance_stub.credits[0]
        assert credit["account_id"] == inviter_id
        assert float(credit["amount"]) == 20.00
        assert credit["amount_type"] == "commission"
        assert credit["source"] == "redeem_code"
        assert credit["source_id"] == source_id
        assert float(credit["rate"]) == 0.20

    def test_settle_redeem_should_credit_inviter_at_30_percent_when_locked(self):
        account_id = uuid4()
        inviter_id = uuid4()
        plan = _plan()
        balance_stub = _BalanceStub()
        relation = _relation(account_id, inviter_id)
        locked_account = BalanceAccount(account_id=inviter_id, high_rate_locked=True)
        session = _SessionStub([
            _QueryStub(one_or_none_result=relation),
        ])
        balance_stub = _BalanceStub()
        balance_stub.ensure_account = lambda _aid: locked_account
        service = DistributionService(
            session=session,
            balance_service=balance_stub,
            feature_flag_service=_FlagStub(enabled=True),
        )
        service.settle_commission_for_redeem(account_id, plan, uuid4())
        assert float(balance_stub.credits[0]["amount"]) == 30.00
        assert float(balance_stub.credits[0]["rate"]) == 0.30


class TestListCommissions:
    @staticmethod
    def _tx(account_id, amount):
        return BalanceTransaction(
            id=uuid4(),
            account_id=account_id,
            amount=amount,
            balance_after=Decimal("0.00"),
            amount_type="commission",
            rate=Decimal("0.20"),
            source="order",
            source_id=uuid4(),
            description="下级购买返佣 20%",
            created_at=datetime(2026, 8, 1, 0, 0, 0),
        )

    def test_without_user_should_return_all_commissions_with_account_names(self):
        account_id = uuid4()
        tx = self._tx(account_id, Decimal("20.00"))
        account = Account(
            id=account_id,
            name="DistA",
            username="distA",
            email="",
        )
        session = _SessionStub([
            _QueryStub(count_result=1, all_result=[tx]),
            _QueryStub(all_result=[account]),
        ])
        service = DistributionService(session=session)

        result = service.list_commissions(current_page=1, page_size=20)

        assert result["paginator"]["total_record"] == 1
        assert result["list"][0]["account_name"] == "DistA"
        assert float(result["list"][0]["amount"]) == 20.00
        assert result["list"][0]["rate"] == 20.0

    def test_with_user_should_filter_by_account(self):
        account_id = uuid4()
        tx = self._tx(account_id, Decimal("12.00"))
        session = _SessionStub([
            _QueryStub(count_result=1, all_result=[tx]),
            _QueryStub(all_result=[]),
        ])
        service = DistributionService(session=session)

        result = service.list_commissions(account_id, current_page=1, page_size=20)

        assert result["list"][0]["account_id"] == str(account_id)
        assert result["list"][0]["account_name"] is None

    def test_should_include_commission_refund_rows_with_subordinate_and_order_no(self):
        """下级退款导致的佣金回退（负数）也要出现在佣金列表，标明下级与订单号。"""
        from types import SimpleNamespace

        inviter_id, buyer_id, order_id = uuid4(), uuid4(), uuid4()
        commission_tx = self._tx(inviter_id, Decimal("20.00"))
        commission_tx.source_id = order_id
        commission_tx.frozen_until = datetime(2026, 12, 26, 0, 0, 0)
        commission_tx.frozen_resolved_at = datetime(2026, 12, 20, 0, 0, 0)
        refund_tx = BalanceTransaction(
            id=uuid4(),
            account_id=inviter_id,
            amount=Decimal("-20.00"),
            balance_after=Decimal("0.00"),
            amount_type="refund",
            rate=None,
            source="order",
            source_id=order_id,
            description="退款回扣佣金（冻结期内退回）",
            created_at=datetime(2026, 12, 20, 0, 0, 0),
        )
        session = _SessionStub([
            _QueryStub(count_result=2, all_result=[commission_tx, refund_tx]),                      # 主列表
            _QueryStub(all_result=[SimpleNamespace(id=inviter_id, name="DistA", username="", email="")]),  # 账号名
            _QueryStub(all_result=[SimpleNamespace(id=order_id, account_id=buyer_id)]),              # 买家反查：订单
            _QueryStub(all_result=[SimpleNamespace(id=buyer_id, name="下级小明", username="", email="")]),  # 买家反查：账号
            _QueryStub(all_result=[SimpleNamespace(id=order_id, order_no="PO-REFUND-1")]),            # 订单号反查
            _QueryStub(all_result=[(inviter_id, order_id)]),                                          # 回扣流水
        ])
        result = DistributionService(session=session).list_commissions(inviter_id, current_page=1, page_size=20)

        commission_row = next(r for r in result["list"] if r["entry_type"] == "commission")
        refund_row = next(r for r in result["list"] if r["entry_type"] == "commission_refund")
        assert commission_row["amount"] == 20.0 and commission_row["clawed_back"] is True
        assert refund_row["amount"] == -20.0
        assert refund_row["buyer_name"] == "下级小明"
        assert refund_row["order_no"] == "PO-REFUND-1"
        assert refund_row["description"] == "下级 下级小明 退款，佣金回退"
        assert refund_row["frozen"] is False and refund_row["clawed_back"] is True

    def test_settle_should_skip_when_disabled_or_no_relation(self):
        account_id = uuid4()
        plan = _plan()
        source_id = uuid4()
        balance_stub = _BalanceStub()
        service = DistributionService(
            session=_SessionStub([_QueryStub(one_or_none_result=None)]),
            balance_service=balance_stub,
            feature_flag_service=_FlagStub(enabled=False),
        )
        service.settle_commission_for_redeem(account_id, plan, source_id)
        assert balance_stub.credits == []

    def test_settle_order_should_only_tax_direct_purchases(self):
        account_id = uuid4()
        inviter_id = uuid4()
        balance_stub = _BalanceStub()
        service = DistributionService(
            session=_SessionStub([
                _QueryStub(one_or_none_result=_relation(account_id, inviter_id)),
            ]),
            balance_service=balance_stub,
            feature_flag_service=_FlagStub(enabled=True),
        )
        membership_order = PurchaseOrder(account_id=account_id, plan_type="membership", amount="100.00", status="paid")
        balance_order = PurchaseOrder(account_id=account_id, plan_type="balance", amount="100.00", status="paid")
        service.settle_commission_for_order(account_id, membership_order)
        assert len(balance_stub.credits) == 1
        service.settle_commission_for_order(account_id, balance_order)
        assert len(balance_stub.credits) == 1
        assert balance_stub.credits[0]["frozen_until"] is None  # 未支付时间（测试桩）不冻结

    def test_settle_order_should_freeze_commission_until_refund_window_ends(self):
        """订单佣金必须冻结到 订单支付 + 7 天，窗口内下级退款可直接从冻结佣金回扣。"""
        account_id = uuid4()
        inviter_id = uuid4()
        paid_at = datetime(2026, 12, 19, 10, 0, 0)
        balance_stub = _BalanceStub()
        service = DistributionService(
            session=_SessionStub([
                _QueryStub(one_or_none_result=_relation(account_id, inviter_id)),
            ]),
            balance_service=balance_stub,
            feature_flag_service=_FlagStub(enabled=True),
        )
        order = PurchaseOrder(
            id=uuid4(),
            account_id=account_id,
            plan_type="membership",
            amount="100.00",
            status="paid",
            paid_at=paid_at,
        )
        service.settle_commission_for_order(account_id, order)
        assert len(balance_stub.credits) == 1
        assert balance_stub.credits[0]["frozen_until"] == paid_at + timedelta(days=7)
        assert "冻结" in balance_stub.credits[0]["description"]


class TestDistributionQueries:
    def test_my_distribution_summary_should_return_shape(self):
        account_id = uuid4()
        referral = ReferralCode(account_id=account_id, code="CODE1234")
        session = _SessionStub([
            _QueryStub(one_or_none_result=referral),
            _QueryStub(one_or_none_result=None),   # relation
            _QueryStub(count_result=3),            # subordinate count
        ])
        balance_stub = _BalanceStub()
        service = DistributionService(session=session, balance_service=balance_stub)
        summary = service.my_distribution_summary(account_id, base_url="http://localhost/")
        assert summary["referral_code"] == "CODE1234"
        assert summary["share_url"] == "http://localhost/auth/login?invite=CODE1234&mode=register"
        assert summary["superior"] is None
        assert summary["subordinate_count"] == 3
        assert summary["commission_rate"] == "20"

    def test_timestamp_helper(self):
        value = datetime(2030, 1, 1, 0, 0, 0)
        assert DistributionService._timestamp(value) == int(value.replace(tzinfo=UTC).timestamp())