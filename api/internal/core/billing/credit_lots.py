"""算力权益批次账本（**单一权威**，2026-12-19）。

背景：会员套餐额度（quota 池）、单独购买的永久算力包/加油包（permanent 池）在
`credit_account` 里只是两个汇总余额，消费流水也不区分来自哪一张订单。退款「仅扣除
该订单授予权益的消耗」必须能区分每个订单各自的权益，否则一张订单被用掉算力，
另一张没用的订单退款时也会被误扣（或相反）。

规则：
- 每笔算力发放（订单 order / 卡密 redeem_code / 运营调整 / 结算退回）建一条批次；
- 消费归属（`allocate_consumption`）：quota / permanent 两池各自按批次创建时间 FIFO 扣减，
  同时减少 `remaining_credits` 并增加 `consumed_credits`；池内批次总额小于实际扣减时，
  差额属于无批次来源（历史存量余额等），不强行摊派到订单批次；
- 非消费性扣减（运营追缴、会员到期/周期作废）：`reduce_remaining` / `expire_lots`
  只减少 `remaining_credits`，不增加 `consumed_credits`（不算“用户使用了套餐”）；
- 周期额度刷新（`replenish_lot`）：同一来源批次累计 `granted_credits += cycle_grant`，
  `remaining_credits` 重置为本周期额度（上周期未用完不结转）；
- 退款回收（`reclaim_lot`）：取回该订单批次的剩余额度并置 `reclaimed`；
  退款折算（`RefundService` 经 `refund_policy`）只看该订单批次的 `consumed_credits`。
"""
from datetime import UTC, datetime
from uuid import UUID

from internal.model.billing import CreditEntitlementLot

POOL_QUOTA = "quota"
POOL_PERMANENT = "permanent"

STATUS_ACTIVE = "active"
STATUS_DEPLETED = "depleted"
STATUS_RECLAIMED = "reclaimed"
STATUS_EXPIRED = "expired"

SOURCE_ORDER = "order"


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _uuid_or_none(value) -> UUID | None:
    if value is None:
        return None
    try:
        return UUID(str(value))
    except (ValueError, TypeError, AttributeError):
        return None


def create_lot(
    session,
    *,
    account_id,
    source: str,
    source_id,
    pool: str,
    granted_credits: int,
) -> CreditEntitlementLot | None:
    """登记一笔算力发放批次；授予量为 0 时不建批次。"""
    amount = int(granted_credits or 0)
    if amount <= 0:
        return None
    now = _now()
    lot = CreditEntitlementLot(
        account_id=account_id,
        source=str(source or "")[:64],
        source_id=_uuid_or_none(source_id),
        pool=pool,
        granted_credits=amount,
        consumed_credits=0,
        remaining_credits=amount,
        status=STATUS_ACTIVE,
        # 显式写微秒级时间：DB server_default 是 CURRENT_TIMESTAMP(0)（秒级），
        # 同秒内连续下单的两个批次会撞时间 → FIFO 归属顺序随机（2026-12-19 实测踩坑）。
        created_at=now,
        updated_at=now,
    )
    session.add(lot)
    return lot


def find_lot_by_source(
    session,
    *,
    source: str,
    source_id,
    pool: str | None = None,
    account_id=None,
) -> CreditEntitlementLot | None:
    """按来源定位批次（订单退款核对应传 account_id 防跨账号误查）。"""
    query = session.query(CreditEntitlementLot).filter(
        CreditEntitlementLot.source == source,
        CreditEntitlementLot.source_id == _uuid_or_none(source_id),
    )
    if pool:
        query = query.filter(CreditEntitlementLot.pool == pool)
    if account_id is not None:
        query = query.filter(CreditEntitlementLot.account_id == account_id)
    return query.order_by(CreditEntitlementLot.created_at.desc()).first()


def find_order_lot(session, *, order_id, account_id=None, pool: str | None = None) -> CreditEntitlementLot | None:
    return find_lot_by_source(
        session,
        source=SOURCE_ORDER,
        source_id=order_id,
        pool=pool,
        account_id=account_id,
    )


def active_lots(session, *, account_id, pool: str) -> list[CreditEntitlementLot]:
    return (
        session.query(CreditEntitlementLot)
        .filter(
            CreditEntitlementLot.account_id == account_id,
            CreditEntitlementLot.pool == pool,
            CreditEntitlementLot.status == STATUS_ACTIVE,
        )
        .order_by(CreditEntitlementLot.created_at.asc(), CreditEntitlementLot.id.asc())
        .all()
    )


def _deduct_pool(
    session,
    *,
    account_id,
    pool: str,
    credits: int,
    as_consumption: bool,
) -> int:
    left = max(int(credits or 0), 0)
    if left <= 0:
        return 0
    allocated = 0
    now = _now()
    for lot in active_lots(session, account_id=account_id, pool=pool):
        if left <= 0:
            break
        available = max(int(lot.remaining_credits or 0), 0)
        if available <= 0:
            lot.remaining_credits = 0
            lot.status = STATUS_DEPLETED
            lot.updated_at = now
            continue
        take = min(available, left)
        lot.remaining_credits = available - take
        if as_consumption:
            lot.consumed_credits = int(lot.consumed_credits or 0) + take
        if lot.remaining_credits <= 0:
            lot.status = STATUS_DEPLETED
        lot.updated_at = now
        allocated += take
        left -= take
    return allocated


def allocate_consumption(
    session,
    account_id,
    *,
    quota_used: int = 0,
    permanent_used: int = 0,
) -> dict:
    """把一次真实消费按 FIFO 归属到具体订单/来源批次。"""
    return {
        POOL_QUOTA: _deduct_pool(
            session, account_id=account_id, pool=POOL_QUOTA, credits=quota_used, as_consumption=True
        ),
        POOL_PERMANENT: _deduct_pool(
            session, account_id=account_id, pool=POOL_PERMANENT, credits=permanent_used, as_consumption=True
        ),
    }


def reduce_remaining(session, account_id, *, pool: str, credits: int) -> int:
    """非消费性扣减（运营追缴/作废）：只减少批次剩余，不计入 consumed。"""
    return _deduct_pool(session, account_id=account_id, pool=pool, credits=credits, as_consumption=False)


def reclaim_lot(session, lot: CreditEntitlementLot | None) -> int:
    """退款回收：取回该批次剩余额度并置 reclaimed，返回回收数量。"""
    if lot is None:
        return 0
    reclaimed = max(int(lot.remaining_credits or 0), 0)
    lot.remaining_credits = 0
    lot.status = STATUS_RECLAIMED
    lot.updated_at = _now()
    return reclaimed


def expire_lots(session, account_id, *, pool: str = POOL_QUOTA) -> int:
    """会员到期清理：指定池全部 active 批次剩余清零并置 expired。"""
    total = 0
    now = _now()
    for lot in active_lots(session, account_id=account_id, pool=pool):
        total += max(int(lot.remaining_credits or 0), 0)
        lot.remaining_credits = 0
        lot.status = STATUS_EXPIRED
        lot.updated_at = now
    return total


def replenish_lot(
    session,
    *,
    account_id,
    source: str,
    source_id,
    pool: str = POOL_QUOTA,
    cycle_grant: int,
) -> CreditEntitlementLot | None:
    """周期刷新：同来源批次累计授予 += cycle_grant，剩余重置为本周期额度。"""
    amount = int(cycle_grant or 0)
    if amount <= 0:
        return None
    lot = find_lot_by_source(session, source=source, source_id=source_id, pool=pool, account_id=account_id)
    if lot is None:
        return None
    lot.granted_credits = int(lot.granted_credits or 0) + amount
    lot.remaining_credits = amount
    lot.status = STATUS_ACTIVE
    lot.updated_at = _now()
    return lot
