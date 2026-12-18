import re
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from uuid import UUID

from internal.exception import FailException, NotFoundException
from internal.extension.database_extension import db
from internal.model.distribution import WithdrawalRequest

MIN_WITHDRAW_AMOUNT = Decimal("1.00")
# 单笔上限：与运营口径一致，同时保证金额落在 withdrawal_request.amount(Numeric(12,2)) 内。
MAX_WITHDRAW_AMOUNT = Decimal("50000.00")
MONEY_QUANTUM = Decimal("0.01")


class WithdrawalService:
    """提现申请与审核。申请即扣余额挂起；审核通过=线下打款（记录打款备注），驳回/取消=金额回余额。

    提现必须填写收款信息（持卡人姓名、手机号、开户行、银行卡号）：校验统一走
    `normalize_payout_info`（service 与路由共用），用户端序列化只输出脱敏信息，
    仅管理端审核视图返回完整收款信息用于线下打款。
    """

    _PHONE_PATTERN = re.compile(r"^1[3-9]\d{9}$")
    _CARD_PATTERN = re.compile(r"^\d{16,19}$")

    def __init__(self, session=None, balance_service=None):
        self.session = session or db.session
        self._balance_service = balance_service

    def _get_balance_service(self):
        if self._balance_service is None:
            from internal.service.balance_service import BalanceService

            self._balance_service = BalanceService(session=self.session)
        return self._balance_service

    def create(
        self,
        account_id: UUID,
        amount,
        *,
        account_name="",
        bank_card_no="",
        bank_name="",
        phone="",
    ) -> WithdrawalRequest:
        money = self.normalize_amount(amount)
        payout = self.normalize_payout_info(account_name, bank_card_no, bank_name, phone)
        balance_service = self._get_balance_service()
        # 到期冻结佣金先转可用，再校验可提现金额（冻结部分不可提现）
        balance_service.release_matured_frozen(account_id)
        available = balance_service.get_balance(account_id)
        if available < money:
            raise FailException(f"提现金额超过可用余额 {available} 元")
        request = WithdrawalRequest(
            account_id=account_id,
            amount=money,
            status="pending",
            account_name=payout["account_name"],
            bank_card_no=payout["bank_card_no"],
            bank_name=payout["bank_name"],
            phone=payout["phone"],
        )
        self.session.add(request)
        self.session.flush()
        try:
            # debit 内部再按 with_for_update 校验一次余额，覆盖并发申请。
            balance_service.debit(
                account_id,
                money,
                source="withdrawal_request",
                source_id=request.id,
                amount_type="withdraw",
                description="提现申请挂起",
            )
        except ValueError as exc:
            self.session.rollback()
            raise FailException("提现金额无效或余额不足") from exc
        self.session.commit()
        return request

    def list_mine(self, account_id: UUID, current_page: int = 1, page_size: int = 20) -> dict:
        current_page = max(int(current_page or 1), 1)
        page_size = max(min(int(page_size or 20), 50), 1)
        query = (
            self.session.query(WithdrawalRequest)
            .filter(WithdrawalRequest.account_id == account_id)
            .order_by(WithdrawalRequest.created_at.desc())
        )
        total = query.count()
        rows = query.offset((current_page - 1) * page_size).limit(page_size).all()
        return {"list": [self._serialize(row) for row in rows], "paginator": self._paginator(total, current_page, page_size)}

    def cancel(self, account_id: UUID, request_id: UUID) -> WithdrawalRequest:
        row = self._get_mine(account_id, request_id)
        if row.status != "pending":
            raise FailException("仅待审核的提现申请可取消")
        row.status = "cancelled"
        self._get_balance_service().credit(
            account_id,
            row.amount,
            source="withdrawal_request",
            source_id=row.id,
            amount_type="refund",
            description="提现申请取消退款",
        )
        self.session.commit()
        return row

    def approve(
        self,
        request_id: UUID,
        reviewer_id: UUID | None = None,
        review_note: str = "",
        payout_note: str = "",
    ) -> WithdrawalRequest:
        row = self._find(request_id)
        if row.status != "pending":
            raise FailException("该提现申请已处理")
        row.status = "approved"
        row.reviewed_by = reviewer_id
        row.reviewed_at = self._now()
        row.review_note = (review_note or "")[:1024]
        row.payout_note = (payout_note or "").strip()[:256]
        try:
            self.session.commit()
        except Exception:
            self.session.rollback()
            raise
        return row

    def reject(self, request_id: UUID, reviewer_id: UUID | None = None, review_note: str = "") -> WithdrawalRequest:
        row = self._find(request_id)
        if row.status != "pending":
            raise FailException("该提现申请已处理")
        self._get_balance_service().credit(
            row.account_id,
            row.amount,
            source="withdrawal_request",
            source_id=row.id,
            amount_type="refund",
            description="提现驳回退款",
        )
        row.status = "rejected"
        row.reviewed_by = reviewer_id
        row.reviewed_at = self._now()
        row.review_note = review_note
        try:
            self.session.commit()
        except Exception:
            self.session.rollback()
            raise
        return row

    def list_all(self, status: str = "", current_page: int = 1, page_size: int = 20) -> dict:
        current_page = max(int(current_page or 1), 1)
        page_size = max(min(int(page_size or 20), 50), 1)
        query = self.session.query(WithdrawalRequest).order_by(WithdrawalRequest.created_at.desc())
        if status:
            query = query.filter(WithdrawalRequest.status == status)
        total = query.count()
        rows = query.offset((current_page - 1) * page_size).limit(page_size).all()
        accounts = self._account_map([row.account_id for row in rows])
        return {
            "list": [self._serialize(row, accounts, admin=True) for row in rows],
            "paginator": self._paginator(total, current_page, page_size),
        }

    def _get_mine(self, account_id: UUID, request_id: UUID) -> WithdrawalRequest:
        row = (
            self.session.query(WithdrawalRequest)
            .filter(WithdrawalRequest.id == request_id, WithdrawalRequest.account_id == account_id)
            .one_or_none()
        )
        if row is None:
            raise NotFoundException("提现申请不存在")
        return row

    def _find(self, request_id: UUID) -> WithdrawalRequest:
        row = self.session.query(WithdrawalRequest).filter(WithdrawalRequest.id == request_id).one_or_none()
        if row is None:
            raise NotFoundException("提现申请不存在")
        return row

    @staticmethod
    def normalize_amount(amount) -> Decimal:
        """提现金额的唯一校验入口（service 与路由共用）。

        规则：必须是可解析的 Decimal 有限值、> 0、≥ 最低金额、≤ 单笔上限。
        NaN / Infinity / 超大数一律在此转为业务错误，绝不流入 Numeric(12,2)。
        """
        if isinstance(amount, bool):
            raise FailException("提现金额无效")
        raw = "" if amount is None else str(amount).strip()
        if not raw:
            raise FailException("提现金额不能为空")
        try:
            money = Decimal(raw)
        except (InvalidOperation, ValueError, TypeError):
            raise FailException("提现金额无效") from None
        if not money.is_finite():
            raise FailException("提现金额无效")
        if money <= 0:
            raise FailException("提现金额必须大于 0")
        if money < MIN_WITHDRAW_AMOUNT:
            raise FailException(f"最低提现金额 {MIN_WITHDRAW_AMOUNT} 元")
        if money > MAX_WITHDRAW_AMOUNT:
            raise FailException(f"单笔提现上限 {MAX_WITHDRAW_AMOUNT} 元")
        try:
            return money.quantize(MONEY_QUANTUM)
        except InvalidOperation:
            raise FailException("提现金额无效") from None

    @staticmethod
    def _now() -> datetime:
        return datetime.now(UTC).replace(tzinfo=None)

    @staticmethod
    def normalize_payout_info(account_name, bank_card_no, bank_name, phone) -> dict:
        """提现收款信息的唯一校验入口（service 与路由共用）。

        校验：持卡人姓名 2-32 字符；手机号 11 位（归一化空格/横线/+86）；
        银行卡号 16-19 位数字且通过 Luhn 校验；开户行 2-64 字符。
        返回归一化后的字段 dict，校验失败抛 FailException。
        """
        name = str(account_name or "").strip()
        if not name:
            raise FailException("请填写持卡人姓名")
        if len(name) < 2 or len(name) > 32:
            raise FailException("持卡人姓名长度需为 2-32 个字符")

        phone_raw = str(phone or "").strip()
        phone_norm = re.sub(r"[\s-]", "", phone_raw)
        if phone_norm.startswith("+86"):
            phone_norm = phone_norm[3:]
        if not WithdrawalService._PHONE_PATTERN.match(phone_norm):
            raise FailException("请填写正确的 11 位手机号")

        card_raw = str(bank_card_no or "").strip()
        card = re.sub(r"[\s-]", "", card_raw)
        if not WithdrawalService._CARD_PATTERN.match(card):
            raise FailException("请填写正确的 16-19 位银行卡号")
        if not WithdrawalService._luhn_valid(card):
            raise FailException("银行卡号校验未通过，请检查后重新填写")

        bank = str(bank_name or "").strip()
        if not bank:
            raise FailException("请填写开户行")
        if len(bank) < 2 or len(bank) > 64:
            raise FailException("开户行名称长度需为 2-64 个字符")

        return {
            "account_name": name,
            "bank_card_no": card,
            "bank_name": bank,
            "phone": phone_norm,
        }

    @staticmethod
    def _luhn_valid(card: str) -> bool:
        digits = [int(ch) for ch in card]
        checksum = 0
        parity = len(digits) % 2
        for idx, digit in enumerate(digits):
            if idx % 2 == parity:
                doubled = digit * 2
                checksum += doubled - 9 if doubled > 9 else doubled
            else:
                checksum += digit
        return checksum % 10 == 0

    @staticmethod
    def mask_bank_card(card: str) -> str:
        value = str(card or "").strip()
        if len(value) >= 8:
            return f"{value[:4]} **** **** {value[-4:]}"
        return "****" if value else ""

    @staticmethod
    def mask_phone(phone: str) -> str:
        value = str(phone or "").strip()
        if len(value) >= 7:
            return f"{value[:3]}****{value[-4:]}"
        return "****" if value else ""

    @staticmethod
    def _serialize(row: WithdrawalRequest, accounts: dict | None = None, *, admin: bool = False) -> dict:
        account = (accounts or {}).get(str(row.account_id))
        payload = {
            "id": str(row.id),
            "account_id": str(row.account_id),
            "user_name": (account.name or account.username or "") if account else "",
            "user_email": (account.email or "") if account else "",
            "amount": float(row.amount),
            "status": row.status,
            "review_note": row.review_note,
            "payout_note": row.payout_note or "",
            "account_name": row.account_name or "",
            "bank_name": row.bank_name or "",
            "bank_card_masked": WithdrawalService.mask_bank_card(row.bank_card_no),
            "phone_masked": WithdrawalService.mask_phone(row.phone),
            "created_at": int(row.created_at.replace(tzinfo=UTC).timestamp()) if row.created_at else None,
        }
        if admin:
            # 完整收款信息仅管理端审核视图可见（线下打款需要）
            payload["bank_card_no"] = row.bank_card_no or ""
            payload["phone"] = row.phone or ""
        return payload

    def _account_map(self, account_ids) -> dict:
        from internal.model.account import Account

        ids = {UUID(str(aid)) for aid in account_ids if aid}
        if not ids:
            return {}
        rows = self.session.query(Account).filter(Account.id.in_(ids)).all()
        return {str(row.id): row for row in rows}

    @staticmethod
    def _paginator(total: int, current_page: int, page_size: int) -> dict:
        import math

        return {
            "total_record": total,
            "total_page": math.ceil(total / page_size) if total else 0,
            "current_page": current_page,
            "page_size": page_size,
        }