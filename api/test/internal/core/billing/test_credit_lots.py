"""算力权益批次账本单元测试（按订单拆分权益的核心不变量）。"""
from datetime import datetime, timedelta
from uuid import uuid4

from internal.core.billing import credit_lots
from internal.core.billing.credit_lots import (
    POOL_PERMANENT,
    POOL_QUOTA,
    STATUS_ACTIVE,
    STATUS_DEPLETED,
    STATUS_EXPIRED,
    STATUS_RECLAIMED,
    allocate_consumption,
    create_lot,
    expire_lots,
    find_order_lot,
    reclaim_lot,
    reduce_remaining,
    replenish_lot,
)
from internal.model.billing import CreditEntitlementLot


def _match(lot, expr):
    try:
        key = expr.left.key
        value = expr.right.value
    except Exception:
        return True
    return getattr(lot, key) == value


class _FakeQuery:
    def __init__(self, items):
        self._items = list(items)

    def filter(self, *exprs):
        self._items = [item for item in self._items if all(_match(item, e) for e in exprs)]
        return self

    def order_by(self, *_clauses):
        self._items.sort(key=lambda x: (x.created_at or datetime.min, str(x.id)))
        return self

    def all(self):
        return list(self._items)

    def first(self):
        return self._items[0] if self._items else None


class _FakeSession:
    def __init__(self):
        self.lots = []
        self.added = []
        self._tick = 0

    def add(self, obj):
        if isinstance(obj, CreditEntitlementLot):
            self._tick += 1
            obj.id = obj.id or uuid4()
            obj.created_at = datetime(2026, 1, 1) + timedelta(seconds=self._tick)
            self.lots.append(obj)
        self.added.append(obj)

    def query(self, model):
        assert model is CreditEntitlementLot
        return _FakeQuery(self.lots)


def test_create_lot_ignores_zero_grant():
    session = _FakeSession()
    assert create_lot(session, account_id=uuid4(), source="order", source_id=uuid4(), pool=POOL_QUOTA, granted_credits=0) is None
    assert session.lots == []


def test_allocate_consumption_is_fifo_per_pool_and_does_not_cross_pools():
    session = _FakeSession()
    acc = uuid4()
    o1, o2 = uuid4(), uuid4()
    lot1 = credit_lots.create_lot(session, account_id=acc, source="order", source_id=o1, pool=POOL_QUOTA, granted_credits=100)
    lot2 = credit_lots.create_lot(session, account_id=acc, source="order", source_id=o2, pool=POOL_QUOTA, granted_credits=50)
    perm = credit_lots.create_lot(session, account_id=acc, source="order", source_id=uuid4(), pool=POOL_PERMANENT, granted_credits=500)

    # 先消耗 120 quota（lot1 用尽 100 + lot2 用 20），永久池不动
    allocated = credit_lots.allocate_consumption(session, acc, quota_used=120, permanent_used=0)
    assert allocated[POOL_QUOTA] == 120 and allocated[POOL_PERMANENT] == 0
    assert lot1.consumed_credits == 100 and lot1.remaining_credits == 0 and lot1.status == STATUS_DEPLETED
    assert lot2.consumed_credits == 20 and lot2.remaining_credits == 30 and lot2.status == STATUS_ACTIVE
    assert perm.consumed_credits == 0 and perm.remaining_credits == 500

    # 再消耗 quota 40（超出可用 30）+ permanent 200：quota 只归属可用的 30，permanent 归 perm
    allocated = credit_lots.allocate_consumption(session, acc, quota_used=40, permanent_used=200)
    assert allocated[POOL_QUOTA] == 30 and allocated[POOL_PERMANENT] == 200
    assert lot2.consumed_credits == 50 and lot2.remaining_credits == 0 and lot2.status == STATUS_DEPLETED
    assert perm.consumed_credits == 200 and perm.remaining_credits == 300


def test_allocate_consumption_attributes_to_new_order_lot_even_with_existing_other_lot():
    """另一订单还有剩余时，新订单购买后的消费按批次顺序归属，不会把别的订单消耗算到新订单上。"""
    session = _FakeSession()
    acc = uuid4()
    old_lot = credit_lots.create_lot(session, account_id=acc, source="order", source_id=uuid4(), pool=POOL_PERMANENT, granted_credits=500)
    new_order = uuid4()
    new_lot = credit_lots.create_lot(session, account_id=acc, source="order", source_id=new_order, pool=POOL_PERMANENT, granted_credits=500)

    credit_lots.allocate_consumption(session, acc, permanent_used=600)
    # FIFO：旧批次先消耗完 500，新批次消耗 100
    assert old_lot.consumed_credits == 500 and old_lot.status == STATUS_DEPLETED
    assert new_lot.consumed_credits == 100 and new_lot.remaining_credits == 400


def test_reduce_remaining_and_expire_do_not_count_as_consumption():
    session = _FakeSession()
    acc = uuid4()
    lot = credit_lots.create_lot(session, account_id=acc, source="order", source_id=uuid4(), pool=POOL_PERMANENT, granted_credits=300)
    used = credit_lots.reduce_remaining(session, acc, pool=POOL_PERMANENT, credits=120)
    assert used == 120
    assert lot.consumed_credits == 0 and lot.remaining_credits == 180

    qlot = credit_lots.create_lot(session, account_id=acc, source="order", source_id=uuid4(), pool=POOL_QUOTA, granted_credits=80)
    expired = credit_lots.expire_lots(session, acc, pool=POOL_QUOTA)
    assert expired == 80
    assert qlot.consumed_credits == 0 and qlot.remaining_credits == 0 and qlot.status == STATUS_EXPIRED


def test_reclaim_lot_returns_remaining_and_keeps_consumed_history():
    session = _FakeSession()
    acc = uuid4()
    order_id = uuid4()
    lot = credit_lots.create_lot(session, account_id=acc, source="order", source_id=order_id, pool=POOL_QUOTA, granted_credits=1000)
    credit_lots.allocate_consumption(session, acc, quota_used=300, permanent_used=0)
    assert lot.consumed_credits == 300 and lot.remaining_credits == 700

    reclaimed = credit_lots.reclaim_lot(session, lot)
    assert reclaimed == 700
    assert lot.status == STATUS_RECLAIMED and lot.remaining_credits == 0 and lot.consumed_credits == 300

    found = find_order_lot(session, order_id=order_id, account_id=acc, pool=POOL_QUOTA)
    assert found is lot


def test_replenish_lot_accumulates_grant_and_resets_remaining_without_erasing_consumed():
    session = _FakeSession()
    acc = uuid4()
    source_id = uuid4()
    lot = credit_lots.create_lot(session, account_id=acc, source="order", source_id=source_id, pool=POOL_QUOTA, granted_credits=1000)
    credit_lots.allocate_consumption(session, acc, quota_used=400)
    assert lot.granted_credits == 1000 and lot.consumed_credits == 400 and lot.remaining_credits == 600

    credit_lots.replenish_lot(session, account_id=acc, source="order", source_id=source_id, pool=POOL_QUOTA, cycle_grant=1000)
    # 累计授予 2000、累计消费仍 400、本周期剩余重置为 1000（上周期未用完的 600 不结转）
    assert lot.granted_credits == 2000 and lot.consumed_credits == 400 and lot.remaining_credits == 1000 and lot.status == STATUS_ACTIVE


def test_find_order_lot_scopes_account_and_pool():
    session = _FakeSession()
    acc, other = uuid4(), uuid4()
    order_id = uuid4()
    lot = credit_lots.create_lot(session, account_id=acc, source="order", source_id=order_id, pool=POOL_PERMANENT, granted_credits=10)
    assert find_order_lot(session, order_id=order_id, account_id=acc, pool=POOL_PERMANENT) is lot
    assert find_order_lot(session, order_id=order_id, account_id=other, pool=POOL_PERMANENT) is None
    assert find_order_lot(session, order_id=order_id, account_id=acc, pool=POOL_QUOTA) is None
