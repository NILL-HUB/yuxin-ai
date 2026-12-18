"""退款折算策略（**单一权威入口**）。

规则（2026-12-19 用户口径）：
- 购买套餐后已使用套餐的，按**当前**算力汇率锚定扣除对应比例：
  汇率 = `billing_config.code = 'credits_per_yuan'`（默认 100，即 1 元 = 100 算力）；
- 已消耗算力 = 该订单授予权益的消耗（由调用方按订单授予算力封顶后传入）；
- 扣除金额 = max(最低 0.10 元, ceil(已消耗算力 ÷ 汇率, 2 位小数))，
  哪怕只消耗 1 算力，也默认扣除 0.10 元；
- 实际退款金额 = max(0, 订单金额 − 扣除金额)；扣除金额 ≥ 订单金额时不可退；
- 无算力权益的订单（余额充值、存储扩容包）消耗为 0，全额按原路退。

所有退款入口（用户端 preview / 申请、管理端审核、人工登记）都必须经本模块计算，
禁止在调用点另写一套折算公式。
"""
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, ROUND_CEILING

DEFAULT_CREDITS_PER_YUAN = Decimal("100")
MIN_REFUND_DEDUCTION = Decimal("0.10")
MONEY_QUANTUM = Decimal("0.01")


def _money(value) -> Decimal:
    try:
        return Decimal(str(value if value is not None else 0)).quantize(MONEY_QUANTUM)
    except (InvalidOperation, ValueError, TypeError):
        return Decimal("0.00")


@dataclass(frozen=True)
class RefundQuote:
    """一笔订单的退款折算结果（已按 2 位小数规整）。"""

    order_amount: Decimal
    grant_credits: int
    consumed_credits: int
    credits_per_yuan: Decimal
    deducted_amount: Decimal
    refund_amount: Decimal

    @property
    def refundable(self) -> bool:
        return self.refund_amount > 0

    def to_dict(self) -> dict:
        return {
            "order_amount": float(self.order_amount),
            "grant_credits": int(self.grant_credits),
            "consumed_credits": int(self.consumed_credits),
            "credits_per_yuan": float(self.credits_per_yuan),
            "deducted_amount": float(self.deducted_amount),
            "refund_amount": float(self.refund_amount),
            "refundable": self.refundable,
        }


def compute_refund_quote(
    *,
    order_amount,
    grant_credits,
    consumed_credits,
    credits_per_yuan=DEFAULT_CREDITS_PER_YUAN,
) -> RefundQuote:
    """按订单授予权益与已消耗算力计算退款金额（纯函数，便于测试）。"""
    amount = max(_money(order_amount), Decimal("0.00"))
    try:
        grant = max(int(grant_credits or 0), 0)
    except (TypeError, ValueError):
        grant = 0
    try:
        consumed = max(int(consumed_credits or 0), 0)
    except (TypeError, ValueError):
        consumed = 0
    if grant > 0:
        consumed = min(consumed, grant)
    else:
        consumed = 0
    try:
        rate = Decimal(str(credits_per_yuan))
    except (InvalidOperation, ValueError, TypeError):
        rate = DEFAULT_CREDITS_PER_YUAN
    if not rate.is_finite() or rate <= 0:
        rate = DEFAULT_CREDITS_PER_YUAN

    if consumed <= 0:
        deducted = Decimal("0.00")
    else:
        raw = (Decimal(consumed) / rate).quantize(MONEY_QUANTUM, rounding=ROUND_CEILING)
        deducted = max(raw, MIN_REFUND_DEDUCTION)
    refund = (amount - deducted).quantize(MONEY_QUANTUM)
    if refund < 0:
        refund = Decimal("0.00")
    return RefundQuote(
        order_amount=amount,
        grant_credits=grant,
        consumed_credits=consumed,
        credits_per_yuan=rate,
        deducted_amount=deducted,
        refund_amount=refund,
    )


def read_credits_per_yuan(session) -> Decimal:
    """读取当前算力汇率（billing_config.credits_per_yuan），异常/缺失回落默认 100。"""
    row = None
    try:
        from internal.model.billing import BillingConfig

        row = (
            session.query(BillingConfig)
            .filter(BillingConfig.code == "credits_per_yuan")
            .one_or_none()
        )
    except Exception:
        row = None
    if row is not None and getattr(row, "value_numeric", None) is not None:
        try:
            value = Decimal(str(row.value_numeric))
            if value.is_finite() and value > 0:
                return value
        except (InvalidOperation, ValueError, TypeError):
            pass
    return DEFAULT_CREDITS_PER_YUAN
