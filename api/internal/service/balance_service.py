from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from internal.extension.database_extension import db
from internal.model.distribution import BalanceAccount, BalanceTransaction, ReturnRequest

MONEY_QUANTUM = Decimal("0.01")


def _money(value: Any) -> Decimal:
    """标准化金额为两位小数的 Decimal。"""
    try:
        return Decimal(str(value or 0)).quantize(MONEY_QUANTUM)
    except Exception:
        return Decimal("0.00")


class BalanceService:
    """共享余额钱包记账服务。

    余额 = 充值(recharge) + 已解冻佣金(commission) - 购买(purchase) - 提现(withdraw)
    ± 退款(refund) ± 调整(adjust)，全部以流水（balance_transaction）落账。

    冻结佣金（2026-12-19）：下级订单支付产生的佣金先进入 `frozen_balance`（不计入可消费的
    `balance`），冻结至订单支付 + 7 天退款窗口结束；期间下级退款直接从冻结佣金回扣，
    不占用/不扣成负数到上级可用余额；期满由 `release_matured_frozen` 转入可用余额。
    """

    def __init__(self, session=None):
        self.session = session or db.session

    def ensure_account(self, account_id: UUID) -> BalanceAccount:
        account = (
            self.session.query(BalanceAccount)
            .filter(BalanceAccount.account_id == account_id)
            .with_for_update()
            .one_or_none()
        )
        if account is None:
            account = BalanceAccount(
                account_id=account_id,
                balance=Decimal("0.00"),
                frozen_balance=Decimal("0.00"),
                high_rate_locked=False,
            )
            self.session.add(account)
        return account

    def get_account(self, account_id) -> BalanceAccount | None:
        return (
            self.session.query(BalanceAccount)
            .filter(BalanceAccount.account_id == account_id)
            .one_or_none()
        )

    def find_transaction(self, account_id, source: str, source_id, amount_type: str) -> BalanceTransaction | None:
        return (
            self.session.query(BalanceTransaction)
            .filter(
                BalanceTransaction.account_id == account_id,
                BalanceTransaction.source == source,
                BalanceTransaction.source_id == source_id,
                BalanceTransaction.amount_type == amount_type,
            )
            .one_or_none()
        )

    def get_balance(self, account_id) -> Decimal:
        """可用余额（不含冻结佣金）。"""
        account = self.get_account(account_id)
        return _money(account.balance) if account else Decimal("0.00")

    def get_frozen_balance(self, account_id) -> Decimal:
        account = self.get_account(account_id)
        return _money(account.frozen_balance) if account else Decimal("0.00")

    def credit(
        self,
        account_id: UUID,
        amount: Any,
        *,
        source: str,
        source_id,
        amount_type: str,
        rate: Any = None,
        description: str = "",
        frozen_until=None,
    ) -> BalanceTransaction:
        """余额入账（充值/佣金/退款回补等）。幂等：同 (source, source_id, amount_type) 只记一笔。

        `frozen_until` 非空时入账进入 `frozen_balance`（冻结佣金），不计入可用 `balance`；
        解冻前不可消费/提现，退款回扣直接从冻结部分扣除。
        """
        money = _money(amount)
        if money <= 0:
            raise ValueError("credit 金额必须为正")
        existing = self.find_transaction(account_id, source, source_id, amount_type)
        if existing is not None:
            return existing

        account = self.ensure_account(account_id)
        if frozen_until is not None:
            account.frozen_balance = _money(account.frozen_balance) + money
        else:
            account.balance = _money(account.balance) + money
        account.updated_at = _now()
        if amount_type == "recharge":
            account.total_recharged = _money(account.total_recharged) + money
        elif amount_type == "commission":
            account.total_commission = _money(account.total_commission) + money

        transaction = BalanceTransaction(
            account_id=account_id,
            amount=money,
            balance_after=_money(account.balance),
            amount_type=amount_type,
            rate=_money(rate) if rate is not None else None,
            source=source,
            source_id=source_id,
            description=description or "",
            frozen_until=frozen_until,
        )
        self.session.add(transaction)
        return transaction

    def debit(
        self,
        account_id: UUID,
        amount: Any,
        *,
        source: str,
        source_id,
        amount_type: str,
        description: str = "",
    ) -> BalanceTransaction:
        """可用余额扣款（购买/提现挂起/退款扣回）。余额不足抛 ValueError；冻结佣金不可动用。"""
        money = _money(amount)
        if money <= 0:
            raise ValueError("debit 金额必须为正")
        account = self.ensure_account(account_id)
        if _money(account.balance) < money:
            raise ValueError("余额不足")
        account.balance = _money(account.balance) - money
        account.updated_at = _now()
        if amount_type == "purchase":
            account.total_purchased = _money(account.total_purchased) + money
        elif amount_type == "withdraw":
            account.total_withdrawn = _money(account.total_withdrawn) + money
        transaction = BalanceTransaction(
            account_id=account_id,
            amount=-money,
            balance_after=account.balance,
            amount_type=amount_type,
            source=source,
            source_id=source_id,
            description=description or "",
        )
        self.session.add(transaction)
        return transaction

    def debit_frozen_commission(
        self,
        account_id: UUID,
        amount: Any,
        *,
        source: str,
        source_id,
        amount_type: str = "refund",
        description: str = "",
    ) -> BalanceTransaction:
        """从冻结佣金中扣回（退款回扣专用）。冻结不足抛 ValueError；不影响可用余额。"""
        money = _money(amount)
        if money <= 0:
            raise ValueError("debit 金额必须为正")
        existing = self.find_transaction(account_id, source, source_id, amount_type)
        if existing is not None:
            return existing
        account = self.ensure_account(account_id)
        if _money(account.frozen_balance) < money:
            raise ValueError("冻结佣金不足")
        account.frozen_balance = _money(account.frozen_balance) - money
        account.updated_at = _now()
        transaction = BalanceTransaction(
            account_id=account_id,
            amount=-money,
            balance_after=_money(account.balance),
            amount_type=amount_type,
            source=source,
            source_id=source_id,
            description=description or "",
        )
        self.session.add(transaction)
        return transaction

    def release_matured_frozen(self, account_id=None, *, now=None) -> int:
        """把冻满 7 天且无待人工退款（manual_pending）的佣金转入可用余额。

        返回本次解冻的佣金笔数；不自行 commit，由调用方在当前事务/请求中提交。
        """
        now = now or _now()
        query = self.session.query(BalanceTransaction).filter(
            BalanceTransaction.amount_type == "commission",
            BalanceTransaction.frozen_until.isnot(None),
            BalanceTransaction.frozen_resolved_at.is_(None),
            BalanceTransaction.frozen_until <= now,
        )
        if account_id is not None:
            query = query.filter(BalanceTransaction.account_id == account_id)
        candidates = query.all()
        released = 0
        for tx in candidates:
            if tx.source == "order" and tx.source_id is not None:
                # 退款审核已在窗口内通过、只是等待管理员人工退款的订单：佣金继续冻结到人工完成
                open_manual = (
                    self.session.query(ReturnRequest.id)
                    .filter(
                        ReturnRequest.order_id == tx.source_id,
                        ReturnRequest.status == "manual_pending",
                    )
                    .first()
                )
                if open_manual is not None:
                    continue
            account = self.ensure_account(tx.account_id)
            amount = _money(tx.amount)
            frozen = _money(account.frozen_balance)
            if frozen < amount:
                # 数据不一致时只解冻仍存在的冻结部分，绝不把 frozen_balance 解成负数
                amount = frozen
            if amount > 0:
                account.frozen_balance = frozen - amount
                account.balance = _money(account.balance) + amount
                account.updated_at = now
            tx.frozen_resolved_at = now
            released += 1
        return released

    def profile(self, account_id) -> dict:
        """钱包概览：`balance`/`available_balance` 为可用余额，`frozen_balance` 为冻结佣金。"""
        # 打开钱包即触发到期解冻并落库，避免冻结佣金过了 7 天仍显示冻结
        try:
            if self.release_matured_frozen(account_id) > 0:
                self.session.commit()
        except Exception:
            try:
                self.session.rollback()
            except Exception:
                pass
        account = self.get_account(account_id)
        available = _money(account.balance) if account else Decimal("0.00")
        frozen = _money(account.frozen_balance) if account else Decimal("0.00")
        return {
            "account_id": str(account_id),
            "balance": float(available),
            "available_balance": float(available),
            "frozen_balance": float(frozen),
            "recharge_balance": float(_money(account.total_recharged)) if account else 0.0,
            "commission_balance": float(_money(account.total_commission)) if account else 0.0,
            "total_withdrawn": float(_money(account.total_withdrawn)) if account else 0.0,
            "total_purchased": float(_money(account.total_purchased)) if account else 0.0,
            "high_rate_locked": bool(account.high_rate_locked) if account else False,
        }


def _now():
    return datetime.now(UTC).replace(tzinfo=None)
