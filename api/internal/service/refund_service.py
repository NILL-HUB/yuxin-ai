from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from uuid import UUID

from sqlalchemy.exc import IntegrityError

from internal.core.billing.credit_lots import (
    POOL_PERMANENT,
    POOL_QUOTA,
    find_order_lot,
    reclaim_lot,
)
from internal.core.billing.refund_policy import (
    RefundQuote,
    compute_refund_quote,
    is_refund_window_open,
    read_credits_per_yuan,
    refund_window_deadline,
)
from internal.exception import FailException, NotFoundException
from internal.extension.database_extension import db
from internal.model.account import Account
from internal.model.billing import CreditAccount, Plan
from internal.model.distribution import BalanceTransaction, PurchaseOrder, ReturnRequest
from internal.service.membership_resolver import find_membership_by_source

ONLINE_METHODS = ("wechat", "alipay")
BALANCE_METHOD = "balance"


def _money(value) -> Decimal:
    try:
        return Decimal(str(value or 0)).quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError, TypeError):
        return Decimal("0.00")


class RefundService:
    """售后退款：申请 → 审核 → 按原付款账户返还 + 权益回收 + 佣金回扣。

    - 折算（单一权威 `internal.core.billing.refund_policy`）：购买套餐后已使用套餐的，
      按当前 `credits_per_yuan` 汇率把「该订单授予权益的消耗」折算成金额扣除，
      最低扣 0.10 元；无消耗全额退；
    - 原路返还：
      * 余额支付直购（membership/credits/storage_addon）→ 退回余额；
      * 微信/支付宝支付直购 → 自动调用渠道退款接口退回原支付平台，
        渠道未配置/退款失败 → 转 `manual_pending` 待管理员人工退款并登记；
      * 余额充值订单（在线充值到余额）→ 先从余额扣回充值金额，再退回原支付渠道；
    - 权益回收：会员终止并清套餐额度；永久算力按「订单授予 - 已消耗」回收剩余部分；
      存储扩容包退款后配额自动减少（退款前校验已用容量不超退款后配额）；
    - 上级佣金回扣；余额不足 → 订单转 refund_hold 人工处理。
    """

    def __init__(self, session=None, balance_service=None, payment_config_service=None):
        self.session = session or db.session
        self._balance_service = balance_service
        self._payment_config_service = payment_config_service

    def _get_balance_service(self):
        if self._balance_service is None:
            from internal.service.balance_service import BalanceService

            self._balance_service = BalanceService(session=self.session)
        return self._balance_service

    def _get_payment_config_service(self):
        if self._payment_config_service is None:
            from internal.service.payment_config_service import PaymentConfigService

            self._payment_config_service = PaymentConfigService(session=self.session)
        return self._payment_config_service

    # ------------------------------------------------------------------
    # 预估 / 申请
    # ------------------------------------------------------------------
    def preview(self, account_id: UUID, order_no: str) -> dict:
        """退款折算预览（用户端申请前展示预计退款金额与扣除明细）。"""
        order = self._get_order(order_no, account_id)
        if order.status != "paid":
            raise FailException("仅已支付订单可申请退款")
        deadline = refund_window_deadline(order.paid_at)
        deadline_ts = self._timestamp(deadline)
        if not is_refund_window_open(order.paid_at):
            return {
                "order_no": order.order_no,
                "order_amount": float(order.amount),
                "plan_type": order.plan_type,
                "pay_method": order.pay_method,
                "grant_credits": 0,
                "consumed_credits": 0,
                "credits_per_yuan": float(read_credits_per_yuan(self.session)),
                "deducted_amount": 0.0,
                "refund_amount": 0.0,
                "refundable": False,
                "not_refundable_reason": "refund_window_expired",
                "refund_deadline": deadline_ts,
            }
        quote = self._build_quote(order)
        return {
            "order_no": order.order_no,
            "order_amount": float(quote.order_amount),
            "plan_type": order.plan_type,
            "pay_method": order.pay_method,
            "grant_credits": quote.grant_credits,
            "consumed_credits": quote.consumed_credits,
            "credits_per_yuan": float(quote.credits_per_yuan),
            "deducted_amount": float(quote.deducted_amount),
            "refund_amount": float(quote.refund_amount),
            "refundable": quote.refundable,
            "not_refundable_reason": None if quote.refundable else "consumption_exceeded",
            "refund_deadline": deadline_ts,
        }

    def create(self, account_id: UUID, order_no: str, reason: str = "") -> ReturnRequest:
        order = self._get_order(order_no, account_id)
        if order.status != "paid":
            raise FailException("仅已支付订单可申请退款")
        if not is_refund_window_open(order.paid_at):
            raise FailException("订单支付已超过 7 天，无法退款")
        existing = (
            self.session.query(ReturnRequest)
            .filter(ReturnRequest.order_id == order.id)
            .order_by(ReturnRequest.created_at.desc())
            .first()
        )
        if existing is not None:
            if existing.status in ("pending", "manual_pending"):
                raise FailException("该订单已有待处理的退款申请")
            if existing.status == "rejected":
                raise FailException("该订单的退款申请已被驳回，不能重复提交")
            raise FailException("该订单已完成退款")
        quote = self._build_quote(order)
        if not quote.refundable:
            raise FailException("订单权益消耗已超过可退金额，无法退款")
        if order.plan_type == "storage_addon":
            self._ensure_storage_addon_refundable(order, self._plan_for(order))
        refund = ReturnRequest(
            account_id=account_id,
            order_id=order.id,
            amount=order.amount,
            reason=(reason or "")[:1024],
            status="pending",
            consumed_credits=quote.consumed_credits,
            deducted_amount=quote.deducted_amount,
            refund_amount=quote.refund_amount,
        )
        self.session.add(refund)
        try:
            self.session.commit()
        except IntegrityError as error:
            # 并发双提交竞态：两请求都查不到已有申请，第二条 INSERT 撞 order_id 唯一约束。
            # 转成业务错误而不是 500（防重复申请，同时保留先成功那一条）。
            self.session.rollback()
            raise FailException("该订单已有退款申请，请刷新后查看") from error
        return refund

    def list_mine(self, account_id: UUID, current_page: int = 1, page_size: int = 20) -> dict:
        current_page = max(int(current_page or 1), 1)
        page_size = max(min(int(page_size or 20), 50), 1)
        query = (
            self.session.query(ReturnRequest, PurchaseOrder)
            .join(PurchaseOrder, PurchaseOrder.id == ReturnRequest.order_id)
            .filter(ReturnRequest.account_id == account_id)
            .order_by(ReturnRequest.created_at.desc())
        )
        total = query.count()
        rows = query.offset((current_page - 1) * page_size).limit(page_size).all()
        return {"list": [self._serialize(refund, order) for refund, order in rows], "paginator": self._paginator(total, current_page, page_size)}

    def list_all(self, status: str = "", current_page: int = 1, page_size: int = 20) -> dict:
        current_page = max(int(current_page or 1), 1)
        page_size = max(min(int(page_size or 20), 50), 1)
        query = (
            self.session.query(ReturnRequest, PurchaseOrder, Account)
            .join(PurchaseOrder, PurchaseOrder.id == ReturnRequest.order_id)
            .join(Account, Account.id == ReturnRequest.account_id)
        )
        if status:
            query = query.filter(ReturnRequest.status == status)
        query = query.order_by(ReturnRequest.created_at.desc())
        total = query.count()
        rows = query.offset((current_page - 1) * page_size).limit(page_size).all()
        return {"list": [self._serialize(refund, order, account) for refund, order, account in rows], "paginator": self._paginator(total, current_page, page_size)}

    # ------------------------------------------------------------------
    # 审核
    # ------------------------------------------------------------------
    def approve(self, request_id: UUID, reviewer_id: UUID | None = None, review_note: str = "") -> ReturnRequest:
        """审核通过：按原付款账户返还（自动优先），失败转人工（manual_pending）。"""
        refund = self._find(request_id)
        if refund.status == "manual_pending":
            raise FailException("该退款申请已转人工处理，请登记人工退款结果")
        if refund.status != "pending":
            raise FailException("该退款申请已处理")
        order = self.session.query(PurchaseOrder).filter(PurchaseOrder.id == refund.order_id).one_or_none()
        if order is None or order.status != "paid":
            raise FailException("订单状态异常，无法退款")
        if not is_refund_window_open(order.paid_at):
            raise FailException("订单支付已超过 7 天，无法退款")

        quote = self._build_quote(order)
        if not quote.refundable:
            raise FailException("订单权益消耗已超过可退金额，无法退款")
        if order.plan_type == "storage_addon":
            self._ensure_storage_addon_refundable(order, self._plan_for(order))

        if order.plan_type == "balance":
            # 在线充值订单：余额扣回 + 原支付渠道退回
            self._ensure_balance_can_clawback(order)
            if order.pay_method in ONLINE_METHODS:
                channel = self._try_channel_refund(order, quote.refund_amount)
                if not channel["success"]:
                    self._mark_manual_pending(refund, order, quote, order.pay_method, channel["message"])
                    return refund
                try:
                    self._clawback_recharge_to_balance(order)
                except ValueError as exc:
                    raise FailException(f"余额不足，无法扣回在线充值金额：{exc}") from exc
                self._finalize_refund(
                    order, refund, quote,
                    reviewer_id=reviewer_id, review_note=review_note,
                    channel=order.pay_method, refund_no=channel["refund_no"],
                    channel_status=channel["channel_status"],
                )
            else:
                self._mark_manual_pending(refund, order, quote, order.pay_method or "manual", "该充值订单不支持自动原路退款，请人工处理")
            return refund

        if order.pay_method == BALANCE_METHOD:
            # 余额购买直购：折算后退回余额
            self._refund_to_balance(order, quote)
            self._finalize_refund(
                order, refund, quote,
                reviewer_id=reviewer_id, review_note=review_note,
                channel="balance", refund_no="", channel_status="success",
            )
            return refund

        if order.pay_method in ONLINE_METHODS:
            channel = self._try_channel_refund(order, quote.refund_amount)
            if not channel["success"]:
                self._mark_manual_pending(refund, order, quote, order.pay_method, channel["message"])
                return refund
            self._finalize_refund(
                order, refund, quote,
                reviewer_id=reviewer_id, review_note=review_note,
                channel=order.pay_method, refund_no=channel["refund_no"],
                channel_status=channel["channel_status"],
            )
            return refund

        self._mark_manual_pending(refund, order, quote, order.pay_method or "manual", "不支持的支付方式，请人工处理退款")
        return refund

    def reject(self, request_id: UUID, reviewer_id: UUID | None = None, review_note: str = "") -> ReturnRequest:
        refund = self._find(request_id)
        if refund.status != "pending":
            raise FailException("该退款申请已处理")
        refund.status = "rejected"
        refund.reviewed_by = reviewer_id
        refund.reviewed_at = self._now()
        refund.review_note = review_note or ""
        self.commit()
        return refund

    def manual_complete(self, request_id: UUID, reviewer_id: UUID | None = None, review_note: str = "") -> ReturnRequest:
        """管理员人工退款后登记完成（`manual_pending` → `approved`）。

        使用审核通过时锁定的退款金额快照：回收权益（充值订单先从余额扣回充值额）、
        回扣佣金，订单置 refunded（或 refund_hold）。
        """
        refund = self._find(request_id)
        if refund.status != "manual_pending":
            raise FailException("仅待人工处理的退款申请可登记完成")
        order = self.session.query(PurchaseOrder).filter(PurchaseOrder.id == refund.order_id).one_or_none()
        if order is None or order.status != "paid":
            raise FailException("订单状态异常，无法登记人工退款")
        quote = RefundQuote(
            order_amount=_money(order.amount),
            grant_credits=0,
            consumed_credits=int(refund.consumed_credits or 0),
            credits_per_yuan=Decimal("100"),
            deducted_amount=_money(refund.deducted_amount),
            refund_amount=_money(refund.refund_amount) if refund.refund_amount else _money(order.amount),
        )
        if order.plan_type == "balance":
            try:
                self._clawback_recharge_to_balance(order)
            except ValueError as exc:
                raise FailException(f"余额不足，无法扣回在线充值金额：{exc}") from exc
            hold = False
        else:
            self._reclaim_rights(order)
            hold = self._clawback_commission(order)

        now = self._now()
        if hold:
            order.status = "refund_hold"
            order.refund_at = now
            refund.review_note = "佣金回扣余额不足，订单转人工处理：" + (review_note or "")
        else:
            order.status = "refunded"
            order.refund_at = now
            refund.review_note = review_note or ""
        refund.status = "approved"
        refund.reviewed_by = reviewer_id
        refund.reviewed_at = now
        refund.refund_channel = refund.refund_channel or "manual"
        refund.refund_no = refund.refund_no or f"MANUAL-{str(refund.id)[:8]}"
        refund.channel_status = "manual"
        self.commit()
        return refund

    # ------------------------------------------------------------------
    # 内部：折算
    # ------------------------------------------------------------------
    def _plan_for(self, order: PurchaseOrder) -> Plan | None:
        return self.session.query(Plan).filter(Plan.id == order.plan_id).one_or_none()

    def _order_lot(self, order: PurchaseOrder):
        """该订单对应的算力权益批次（会员=quota 池 / 算力包=permanent 池）。"""
        if order.plan_type == "membership":
            pool = POOL_QUOTA
        elif order.plan_type == "credits":
            pool = POOL_PERMANENT
        else:
            return None
        return find_order_lot(
            self.session,
            order_id=order.id,
            account_id=order.account_id,
            pool=pool,
        )

    def _build_quote(self, order: PurchaseOrder) -> RefundQuote:
        """按**本订单批次**的已消耗算力折算；不再混算账户其它订单/卡密/加油包的消耗。"""
        lot = self._order_lot(order)
        if lot is not None:
            grant = int(lot.granted_credits or 0)
            consumed = int(lot.consumed_credits or 0)
        else:
            grant = 0
            consumed = 0
            if order.plan_type in ("membership", "credits"):
                plan = self._plan_for(order)
                plan_grant = int((getattr(plan, "grant_token_credits", 0) if plan is not None else 0) or 0)
                if plan_grant > 0:
                    # 新订单支付时必建批次；缺失批次且套餐本应有授予 → 历史存量订单或异常数据。
                    # 不回退旧的时间窗口估算，直接拒绝并交人工核对，避免按 0 消耗全额退款。
                    raise FailException("该订单缺少算力权益批次记录，无法按订单折算退款，请联系管理员")
        rate = read_credits_per_yuan(self.session)
        return compute_refund_quote(
            order_amount=order.amount,
            grant_credits=grant,
            consumed_credits=consumed,
            credits_per_yuan=rate,
        )

    # ------------------------------------------------------------------
    # 内部：资金返还
    # ------------------------------------------------------------------
    def _refund_to_balance(self, order: PurchaseOrder, quote: RefundQuote) -> None:
        self._get_balance_service().credit(
            order.account_id,
            quote.refund_amount,
            source="order",
            source_id=order.id,
            amount_type="refund",
            description="退款回补余额",
        )

    def _ensure_balance_can_clawback(self, order: PurchaseOrder) -> None:
        available = self._get_balance_service().get_balance(order.account_id)
        if available < _money(order.amount):
            raise FailException(f"余额不足，无法退回该笔充值（当前余额 {available} 元，充值金额 {_money(order.amount)} 元）")

    def _clawback_recharge_to_balance(self, order: PurchaseOrder) -> None:
        self._get_balance_service().debit(
            order.account_id,
            order.amount,
            source="order",
            source_id=order.id,
            amount_type="refund",
            description="退款扣回在线充值金额",
        )

    def _try_channel_refund(self, order: PurchaseOrder, refund_amount: Decimal) -> dict:
        """调用支付渠道退款（自动优先）；任何失败都返回 success=False 交人工处理。"""
        from internal.service.payment.gateway_base import get_payment_adapter, normalize_provider
        from internal.service.payment.protocol import PaymentChannelNotConfigured, PaymentRefundError

        provider = normalize_provider(order.pay_method)
        refund_no = f"RF{order.order_no}"
        try:
            service = self._get_payment_config_service()
            if not service.is_enabled(provider):
                raise PaymentChannelNotConfigured("支付渠道未启用")
            config = service.get(provider)
            payload = service.decrypt_payload(config) if config is not None else {}
            adapter = get_payment_adapter(provider, payload)
            result = adapter.refund(
                order,
                amount=float(refund_amount),
                refund_no=refund_no,
                reason="用户售后退款",
            )
        except PaymentChannelNotConfigured as exc:
            return {"success": False, "message": f"支付渠道未配置或未启用：{exc}"}
        except PaymentRefundError as exc:
            return {"success": False, "message": f"渠道退款失败：{exc}"}
        except FailException as exc:
            return {"success": False, "message": f"渠道退款失败：{getattr(exc, 'message', exc)}"}
        except Exception as exc:
            return {"success": False, "message": f"渠道退款失败：{exc}"}
        status = str((result or {}).get("status") or "success")
        if status.upper() in {"FAILED", "CLOSED", "ABNORMAL"}:
            return {"success": False, "message": f"渠道退款状态异常：{status}"}
        return {
            "success": True,
            "refund_no": str((result or {}).get("refund_no") or refund_no),
            "channel_status": status.lower() or "success",
        }

    def _mark_manual_pending(self, refund: ReturnRequest, order: PurchaseOrder, quote: RefundQuote, channel: str, message: str) -> None:
        refund.consumed_credits = quote.consumed_credits
        refund.deducted_amount = quote.deducted_amount
        refund.refund_amount = quote.refund_amount
        refund.refund_channel = (channel or "manual")[:32]
        refund.channel_status = "failed"
        refund.channel_message = (message or "")[:1024]
        refund.status = "manual_pending"
        self.commit()

    def _finalize_refund(
        self,
        order: PurchaseOrder,
        refund: ReturnRequest,
        quote: RefundQuote,
        *,
        reviewer_id: UUID | None,
        review_note: str,
        channel: str,
        refund_no: str,
        channel_status: str,
    ) -> None:
        """退款成功后的落库：权益回收 + 佣金回扣 + 订单/退款终态。"""
        if order.plan_type != "balance":
            self._reclaim_rights(order)
            hold = self._clawback_commission(order)
        else:
            hold = False

        now = self._now()
        if hold:
            order.status = "refund_hold"
            order.refund_at = now
            refund.review_note = "佣金回扣余额不足，订单转人工处理：" + (review_note or "")
        else:
            order.status = "refunded"
            order.refund_at = now
            refund.review_note = review_note or ""

        refund.consumed_credits = quote.consumed_credits
        refund.deducted_amount = quote.deducted_amount
        refund.refund_amount = quote.refund_amount
        refund.refund_channel = (channel or "")[:32]
        refund.refund_no = (refund_no or "")[:64]
        refund.channel_status = (channel_status or "")[:32]
        refund.channel_message = ""
        refund.status = "approved"
        refund.reviewed_by = reviewer_id
        refund.reviewed_at = now
        self.commit()

    # ------------------------------------------------------------------
    # 内部：权益回收 / 佣金 / 存储扩容包校验
    # ------------------------------------------------------------------
    def _reclaim_rights(self, order: PurchaseOrder) -> None:
        if order.plan_type == "membership":
            # 按来源精确定位本订单开通的那条会员：多会员并存时「取到期时间最大的一条」
            # 可能命中另一张卡（该退的没退、不该退的被退），2026-10-08 收敛到解析器。
            membership = find_membership_by_source(
                self.session,
                order.account_id,
                source="order",
                source_id=order.id,
            )
            if membership is not None and membership.status == "active":
                membership.status = "expired"
                membership.updated_at = self._now()
            self._reclaim_order_lot(order, POOL_QUOTA)
        elif order.plan_type == "credits":
            self._reclaim_order_lot(order, POOL_PERMANENT)
        # storage_addon 的配额由已支付订单派生（storage_quota_service），订单置 refunded 即自动回收。

    def _reclaim_order_lot(self, order: PurchaseOrder, pool: str) -> None:
        """只回收**本订单批次**的剩余未消耗额度，保留同账户其它订单/卡密的额度。"""
        lot = find_order_lot(
            self.session,
            order_id=order.id,
            account_id=order.account_id,
            pool=pool,
        )
        if lot is None:
            return
        reclaimed = reclaim_lot(self.session, lot)
        if reclaimed <= 0:
            return
        credit_account = (
            self.session.query(CreditAccount)
            .filter(CreditAccount.account_id == order.account_id)
            .with_for_update()
            .one_or_none()
        )
        if credit_account is None:
            return
        if pool == POOL_QUOTA:
            credit_account.quota_credit = max(int(credit_account.quota_credit or 0) - reclaimed, 0)
        else:
            credit_account.permanent_credit = max(int(credit_account.permanent_credit or 0) - reclaimed, 0)
        credit_account.updated_at = self._now()

    def _clawback_commission(self, order: PurchaseOrder) -> bool:
        """上级佣金回扣；余额/冻结不足返回 True（标记 refund_hold，交人工处理）。

        2026-12-19：订单佣金在 7 天退款窗口内处于冻结态（`frozen_until` 非空且未
        `frozen_resolved_at`），回扣直接扣 `frozen_balance`，不影响上级可用余额、不会扣成负数；
        仅在佣金已解冻/非冻结（历史数据兜底）时才退回从可用余额扣，不足转人工。
        """
        commission_tx = (
            self.session.query(BalanceTransaction)
            .filter(
                BalanceTransaction.source == "order",
                BalanceTransaction.source_id == order.id,
                BalanceTransaction.amount_type == "commission",
            )
            .one_or_none()
        )
        if commission_tx is None:
            return False
        is_frozen = getattr(commission_tx, "frozen_until", None) is not None and getattr(commission_tx, "frozen_resolved_at", None) is None
        try:
            if is_frozen:
                self._get_balance_service().debit_frozen_commission(
                    commission_tx.account_id,
                    commission_tx.amount,
                    source="order",
                    source_id=order.id,
                    amount_type="refund",
                    description="退款回扣佣金（冻结期内退回）",
                )
                commission_tx.frozen_resolved_at = self._now()
                return False
            self._get_balance_service().debit(
                commission_tx.account_id,
                commission_tx.amount,
                source="order",
                source_id=order.id,
                amount_type="refund",
                description="退款回扣佣金",
            )
            return False
        except ValueError:
            return True

    def _plan_addon_gb(self, plan: Plan | None) -> int:
        """读取套餐的存储扩容容量（storage_quota_gb 权益，单位 GB）。"""
        if plan is None:
            return 0
        from internal.entity.storage_quota_entity import STORAGE_QUOTA_FEATURE_KEY
        from internal.model.billing import PlanEntitlement

        entitlement = (
            self.session.query(PlanEntitlement)
            .filter(
                PlanEntitlement.plan_id == plan.id,
                PlanEntitlement.feature_key == STORAGE_QUOTA_FEATURE_KEY,
            )
            .one_or_none()
        )
        if entitlement is None:
            return 0
        try:
            return max(int(entitlement.parsed_value), 0)
        except (TypeError, ValueError, ArithmeticError):
            return 0

    def _storage_addon_quota_snapshot(self, order: PurchaseOrder) -> tuple[int, int]:
        """(当前总配额字节, 已用字节)，供退款前容量校验使用。"""
        from internal.service.storage_quota_service import StorageQuotaService

        quota_service = StorageQuotaService(db=db)
        return (
            int(quota_service.resolve_total_quota_bytes(order.account_id)),
            int(quota_service.get_used_bytes(order.account_id)),
        )

    def _ensure_storage_addon_refundable(self, order: PurchaseOrder, plan: Plan | None) -> None:
        """退款回收存储扩容包前校验：退款后剩余配额必须仍覆盖已用容量。"""
        addon_gb = self._plan_addon_gb(plan)
        if addon_gb <= 0:
            return
        from internal.entity.storage_quota_entity import BYTES_PER_GB

        total_bytes, used_bytes = self._storage_addon_quota_snapshot(order)
        remaining_bytes = max(total_bytes - addon_gb * BYTES_PER_GB, 0)
        if used_bytes > remaining_bytes:
            raise FailException(
                "当前已用存储超过退款后可用容量，请先清理知识库、文件中心或回收站文件后再申请退款"
            )

    # ------------------------------------------------------------------
    # 内部：查询与序列化
    # ------------------------------------------------------------------
    def _get_order(self, order_no: str, account_id: UUID) -> PurchaseOrder:
        order = (
            self.session.query(PurchaseOrder)
            .filter(PurchaseOrder.order_no == order_no, PurchaseOrder.account_id == account_id)
            .one_or_none()
        )
        if order is None:
            raise NotFoundException("订单不存在")
        return order

    def _find(self, request_id: UUID) -> ReturnRequest:
        refund = self.session.query(ReturnRequest).filter(ReturnRequest.id == request_id).one_or_none()
        if refund is None:
            raise NotFoundException("退款申请不存在")
        return refund

    def commit(self) -> None:
        try:
            self.session.commit()
        except Exception:
            self.session.rollback()
            raise

    @staticmethod
    def _serialize(refund: ReturnRequest, order: PurchaseOrder, account=None) -> dict:
        return {
            "id": str(refund.id),
            "account_id": str(refund.account_id),
            "user_name": (account.name or account.username or "") if account else "",
            "user_email": (account.email or "") if account else "",
            "order_no": order.order_no,
            "plan_type": order.plan_type,
            "pay_method": order.pay_method,
            "order_status": order.status,
            "amount": float(refund.amount),
            "order_amount": float(order.amount),
            "reason": refund.reason,
            "status": refund.status,
            "review_note": refund.review_note,
            "consumed_credits": int(refund.consumed_credits or 0),
            "deducted_amount": float(refund.deducted_amount or 0),
            "refund_amount": float(refund.refund_amount or 0),
            "refund_channel": refund.refund_channel or "",
            "refund_no": refund.refund_no or "",
            "channel_status": refund.channel_status or "",
            "channel_message": refund.channel_message or "",
            "created_at": int(refund.created_at.replace(tzinfo=UTC).timestamp()) if refund.created_at else None,
        }

    @staticmethod
    def _now() -> datetime:
        return datetime.now(UTC).replace(tzinfo=None)

    @staticmethod
    def _timestamp(value) -> int | None:
        if value is None:
            return None
        return int(value.replace(tzinfo=UTC).timestamp())

    @staticmethod
    def _paginator(total: int, current_page: int, page_size: int) -> dict:
        import math

        return {
            "total_record": total,
            "total_page": math.ceil(total / page_size) if total else 0,
            "current_page": current_page,
            "page_size": page_size,
        }
