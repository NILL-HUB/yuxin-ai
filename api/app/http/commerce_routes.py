"""用户侧商务路由（Quart）：分销、余额、订单、提现、售后、自动续费、支付。

通过 ``register_routes(quart_app)`` 注册；模块级 ``_registered`` 保证幂等。
本文件按里程碑分批扩充（P3/P4 分销 → P5 订单/支付 → P6 自动续费 → P7 提现/售后）。
"""

import time
from decimal import Decimal, InvalidOperation
from uuid import UUID

from quart import Response, request

_registered = False


def parse_uuid_param(value, field: str = "id") -> UUID:
    """商业化路由（用户端 + 管理端）统一的 UUID 入参解析入口。

    非法 UUID 抛 ``InvalidParamException``（HTTP 400 / code=invalid_param），
    由 asgi_app 的统一 errorhandler 映射；禁止各路由自行 try/except 复制一份。
    """
    from internal.service.agent_undo_service import InvalidParamException

    try:
        return UUID(str(value))
    except (ValueError, TypeError, AttributeError):
        raise InvalidParamException(f"{field} 参数无效") from None


def _money_str(value) -> str:
    """金额统一序列化为两位小数字符串（前端 CommercePlan.price 契约为 string）。"""
    try:
        return f"{Decimal(str(value or 0)).quantize(Decimal('0.01')):.2f}"
    except (InvalidOperation, ValueError, TypeError):
        return "0.00"


def _paginator(total: int, current_page: int, page_size: int) -> dict:
    return {
        "total_record": total,
        "total_page": (total + page_size - 1) // page_size if total else 0,
        "current_page": current_page,
        "page_size": page_size,
    }


def _timestamp(value) -> int | None:
    if value is None:
        return None
    from datetime import UTC

    return int(value.replace(tzinfo=UTC).timestamp())


def _serialize_balance_transaction(row) -> dict:
    """余额流水单行序列化（与前端金额字段习惯一致：两位小数 number）。"""
    return {
        "id": str(row.id),
        "account_id": str(row.account_id),
        "amount": float(row.amount or 0),
        "balance_after": float(row.balance_after or 0),
        "amount_type": row.amount_type,
        "rate": float(row.rate) if row.rate is not None else None,
        "source": row.source or "",
        "source_id": str(row.source_id) if row.source_id else "",
        "description": row.description or "",
        "created_at": _timestamp(row.created_at),
    }


def _int_arg(name, default):
    raw = request.args.get(name)
    try:
        return int(raw) if raw is not None else default
    except (TypeError, ValueError):
        return default


def register_routes(quart_app):
    global _registered
    if _registered:
        return
    _registered = True

    # =====================================================
    # 可购套餐列表（用户侧，仅 active）
    # =====================================================
    @quart_app.get("/plans")
    async def commerce_plans():
        from app.http import asgi_app as a
        from internal.model.billing import Plan
        from internal.service.balance_service import BalanceService

        current_page = max(_int_arg("current_page", 1), 1)
        page_size = max(min(_int_arg("page_size", 20), 50), 1)

        def _load():
            from internal.entity.storage_quota_entity import STORAGE_QUOTA_FEATURE_KEY
            from internal.model.billing import PlanEntitlement

            session = a._get_service(BalanceService).session
            query = (
                session.query(Plan)
                .filter(Plan.status == "active", Plan.deleted_at.is_(None))
                .order_by(Plan.sort_order.asc(), Plan.created_at.asc())
            )
            total = query.count()
            rows = query.offset((current_page - 1) * page_size).limit(page_size).all()
            quota_map: dict[str, int] = {}
            plan_ids = [plan.id for plan in rows]
            if plan_ids:
                entitlements = (
                    session.query(PlanEntitlement)
                    .filter(
                        PlanEntitlement.plan_id.in_(plan_ids),
                        PlanEntitlement.feature_key == STORAGE_QUOTA_FEATURE_KEY,
                    )
                    .all()
                )
                for entitlement in entitlements:
                    try:
                        quota_map[str(entitlement.plan_id)] = max(int(entitlement.parsed_value), 0)
                    except (TypeError, ValueError, ArithmeticError):
                        continue
            return {
                "list": [
                    {
                        "id": str(plan.id),
                        "code": plan.code,
                        "name": plan.name,
                        "description": plan.description or "",
                        "plan_type": plan.plan_type or "membership",
                        "duration_days": int(plan.duration_days or 0),
                        "grant_token_credits": int(plan.grant_token_credits or 0),
                        # 契约（ui/src/shared/models/commerce.ts: CommercePlan.price）为 string，
                        # 统一输出两位小数文本，避免 number/string 两种形态并存。
                        "price": _money_str(plan.price),
                        "storage_quota_gb": quota_map.get(str(plan.id), 0),
                        "auto_renew_threshold_percent": int(plan.auto_renew_threshold_percent or 5),
                        "auto_renew_threshold_days": int(plan.auto_renew_threshold_days or 1),
                        "purchase_limit": int(plan.purchase_limit or 0),
                        "purchase_limit_period": (plan.purchase_limit_period or "none").strip().lower(),
                        "quota_refresh_period": (plan.quota_refresh_period or "none").strip().lower(),
                        "auto_renew_default": bool(plan.auto_renew_default),
                        "sort_order": int(plan.sort_order or 0),
                        "status": plan.status or "active",
                    }
                    for plan in rows
                ],
                "paginator": _paginator(total, current_page, page_size),
            }

        result = await a._to_thread(_load)
        return a._ok(result)

    # =====================================================
    # 可用支付方式（用户侧只读）：余额始终可用，在线渠道按后台开关同步
    # =====================================================
    @quart_app.get("/payment-methods")
    async def payment_methods():
        from app.http import asgi_app as a
        from internal.service.payment_config_service import PaymentConfigService

        def _load():
            service = a._get_service(PaymentConfigService)
            online = service.list_enabled_providers()
            methods = [{"provider": "balance", "name": "余额", "online": False}]
            methods.extend(
                {"provider": item["provider"], "name": item["name"], "online": True}
                for item in online
            )
            return {"list": methods}

        result = await a._to_thread(_load)
        return a._ok(result)

    # =====================================================
    # 分销中心
    # =====================================================
    @quart_app.get("/distribution/me")
    async def distribution_me():
        from app.http import asgi_app as a
        from internal.schema.distribution_schema import MyDistributionResp
        from internal.service.distribution_service import DistributionService

        account, err = await a._resolve_account()
        if err is not None:
            return err
        base_url = request.host_url
        result = await a._to_thread(
            a._get_service(DistributionService).my_distribution_summary,
            account.id,
            base_url,
        )
        return a._ok(MyDistributionResp().dump(result))

    @quart_app.get("/distribution/subordinates")
    async def distribution_subordinates():
        from app.http import asgi_app as a
        from internal.schema.distribution_schema import SubordinateListResp
        from internal.service.distribution_service import DistributionService

        account, err = await a._resolve_account()
        if err is not None:
            return err
        result = await a._to_thread(
            a._get_service(DistributionService).list_subordinates,
            account.id,
            _int_arg("current_page", 1),
            _int_arg("page_size", 20),
        )
        return a._ok(SubordinateListResp().dump(result))

    @quart_app.get("/distribution/commissions")
    async def distribution_commissions():
        from app.http import asgi_app as a
        from internal.schema.distribution_schema import CommissionListResp
        from internal.service.distribution_service import DistributionService

        account, err = await a._resolve_account()
        if err is not None:
            return err
        result = await a._to_thread(
            a._get_service(DistributionService).list_commissions,
            account.id,
            _int_arg("current_page", 1),
            _int_arg("page_size", 20),
        )
        return a._ok(CommissionListResp().dump(result))

    @quart_app.put("/distribution/referral-code")
    async def distribution_update_referral_code():
        from app.http import asgi_app as a
        from internal.schema.distribution_schema import MyDistributionResp
        from internal.service.distribution_service import DistributionService

        account, err = await a._resolve_account()
        if err is not None:
            return err
        payload = await request.get_json(force=True, silent=True) or {}
        code = str(payload.get("code") or "").strip()
        if not code:
            return a._json_resp(
                code="validate_error",
                message="邀请码不能为空",
                data={"code": ["邀请码不能为空"]},
                status=400,
            )
        result = await a._to_thread(
            a._get_service(DistributionService).update_referral_code,
            account.id,
            code,
        )
        base_url = request.host_url
        summary = await a._to_thread(
            a._get_service(DistributionService).my_distribution_summary,
            account.id,
            base_url,
        )
        return a._ok(MyDistributionResp().dump(summary))

    @quart_app.get("/distribution/qrcode")
    async def distribution_qrcode():
        """返回分享二维码 PNG；qrcode 库未安装时返回分享链接文本。"""
        from app.http import asgi_app as a
        from internal.service.distribution_service import DistributionService

        account, err = await a._resolve_account()
        if err is not None:
            return err
        base_url = request.host_url
        summary = await a._to_thread(
            a._get_service(DistributionService).my_distribution_summary,
            account.id,
            base_url,
        )
        try:
            import io

            import qrcode

            image = qrcode.make(summary["share_url"], box_size=6, border=2)
            buffer = io.BytesIO()
            image.save(buffer, format="PNG")
            return a.Response(
                buffer.getvalue(),
                mimetype="image/png",
                headers={"Cache-Control": "no-store"},
            )
        except Exception:
            return a._ok({"share_url": summary["share_url"]})

    # =====================================================
    # 余额概览
    # =====================================================
    @quart_app.get("/account/balance")
    async def account_balance():
        from app.http import asgi_app as a
        from internal.model.billing import CreditAccount
        from internal.service.balance_service import BalanceService

        account, err = await a._resolve_account()
        if err is not None:
            return err

        def _load():
            profile = a._get_service(BalanceService).profile(account.id)
            credit = (
                a._get_service(BalanceService).session.query(CreditAccount)
                .filter(CreditAccount.account_id == account.id)
                .one_or_none()
            )
            profile["quota_credit"] = int(credit.quota_credit or 0) if credit else 0
            profile["permanent_credit"] = int(credit.permanent_credit or 0) if credit else 0
            return profile

        result = await a._to_thread(_load)
        return a._ok(result)

    # =====================================================
    # 余额流水
    # =====================================================
    @quart_app.get("/balance/transactions")
    async def balance_transactions():
        """当前账号的余额流水（分页，倒序）。

        能力接口：用户端 UI 暂无调用入口，数据由 balance_service 的
        credit / debit 全量写入，此处补齐唯一读取路径（原模型只写不读）。
        """
        from app.http import asgi_app as a
        from internal.model.distribution import BalanceTransaction
        from internal.service.balance_service import BalanceService

        account, err = await a._resolve_account()
        if err is not None:
            return err
        current_page = max(_int_arg("current_page", 1), 1)
        page_size = max(min(_int_arg("page_size", 20), 50), 1)

        def _load():
            session = a._get_service(BalanceService).session
            query = (
                session.query(BalanceTransaction)
                .filter(BalanceTransaction.account_id == account.id)
                .order_by(BalanceTransaction.created_at.desc())
            )
            total = query.count()
            rows = query.offset((current_page - 1) * page_size).limit(page_size).all()
            return {
                "list": [_serialize_balance_transaction(row) for row in rows],
                "paginator": _paginator(total, current_page, page_size),
            }

        result = await a._to_thread(_load)
        return a._ok(result)

    # =====================================================
    # 提现
    # =====================================================
    @quart_app.post("/balance/withdraw")
    async def balance_withdraw():
        from app.http import asgi_app as a
        from internal.exception import FailException
        from internal.schema.withdraw_schema import WithdrawResp
        from internal.service.withdrawal_service import WithdrawalService

        account, err = await a._resolve_account()
        if err is not None:
            return err
        payload = await request.get_json(force=True, silent=True) or {}
        raw_amount = payload.get("amount")
        amount = "" if raw_amount is None else str(raw_amount).strip()
        if not amount:
            return a._json_resp(code="validate_error", message="提现金额不能为空", data={"amount": ["提现金额不能为空"]}, status=400)
        # 与 service 共用同一校验入口：NaN / Infinity / 超大数在进入业务前即被拒绝。
        try:
            WithdrawalService.normalize_amount(amount)
        except FailException as exc:
            return a._json_resp(code="validate_error", message=exc.message, data={"amount": [exc.message]}, status=400)
        # 提现必须填写收款信息（持卡人姓名/手机号/开户行/银行卡号），校验同一入口。
        try:
            payout = WithdrawalService.normalize_payout_info(
                payload.get("account_name"),
                payload.get("bank_card_no"),
                payload.get("bank_name"),
                payload.get("phone"),
            )
        except FailException as exc:
            return a._json_resp(code="validate_error", message=exc.message, data={"payout": [exc.message]}, status=400)
        row = await a._to_thread(a._get_service(WithdrawalService).create, account.id, amount, **payout)
        return a._ok(WithdrawResp().dump({
            "id": str(row.id),
            "account_id": str(row.account_id),
            "amount": float(row.amount),
            "status": row.status,
            "review_note": row.review_note,
            "payout_note": row.payout_note or "",
            "account_name": row.account_name or "",
            "bank_name": row.bank_name or "",
            "bank_card_masked": WithdrawalService.mask_bank_card(row.bank_card_no),
            "phone_masked": WithdrawalService.mask_phone(row.phone),
            "created_at": None,
        }))

    @quart_app.get("/balance/withdrawals")
    async def balance_withdrawals():
        from app.http import asgi_app as a
        from internal.schema.withdraw_schema import WithdrawListResp
        from internal.service.withdrawal_service import WithdrawalService

        account, err = await a._resolve_account()
        if err is not None:
            return err
        result = await a._to_thread(
            a._get_service(WithdrawalService).list_mine,
            account.id,
            _int_arg("current_page", 1),
            _int_arg("page_size", 20),
        )
        return a._ok(WithdrawListResp().dump(result))

    @quart_app.post("/balance/withdrawals/<withdraw_id>/cancel")
    async def balance_withdraw_cancel(withdraw_id: str):
        from app.http import asgi_app as a
        from internal.schema.withdraw_schema import WithdrawResp
        from internal.service.withdrawal_service import WithdrawalService

        account, err = await a._resolve_account()
        if err is not None:
            return err
        request_id = parse_uuid_param(withdraw_id, "withdraw_id")
        row = await a._to_thread(a._get_service(WithdrawalService).cancel, account.id, request_id)
        return a._ok(WithdrawResp().dump({
            "id": str(row.id),
            "account_id": str(row.account_id),
            "amount": float(row.amount),
            "status": row.status,
            "review_note": row.review_note,
            "payout_note": row.payout_note or "",
            "account_name": row.account_name or "",
            "bank_name": row.bank_name or "",
            "bank_card_masked": WithdrawalService.mask_bank_card(row.bank_card_no),
            "phone_masked": WithdrawalService.mask_phone(row.phone),
            "created_at": None,
        }))

    # =====================================================
    # 售后退款
    # =====================================================
    @quart_app.get("/refunds/preview")
    async def refund_preview():
        """退款折算预览：按当前算力汇率给出消耗扣除与实际退款金额。"""
        from app.http import asgi_app as a
        from internal.service.refund_service import RefundService

        account, err = await a._resolve_account()
        if err is not None:
            return err
        order_no = str(request.args.get("order_no") or "").strip()
        if not order_no:
            return a._json_resp(code="validate_error", message="订单号不能为空", data={"order_no": ["订单号不能为空"]}, status=400)
        result = await a._to_thread(a._get_service(RefundService).preview, account.id, order_no)
        return a._ok(result)

    @quart_app.post("/refunds")
    async def refund_create():
        from app.http import asgi_app as a
        from internal.service.refund_service import RefundService

        account, err = await a._resolve_account()
        if err is not None:
            return err
        payload = await request.get_json(force=True, silent=True) or {}
        order_no = str(payload.get("order_no") or "").strip()
        if not order_no:
            return a._json_resp(code="validate_error", message="订单号不能为空", data={"order_no": ["订单号不能为空"]}, status=400)
        refund = await a._to_thread(
            a._get_service(RefundService).create,
            account.id,
            order_no,
            str(payload.get("reason") or "").strip(),
        )
        return a._ok({
            "id": str(refund.id),
            "order_no": order_no,
            "status": refund.status,
            "refund_amount": float(refund.refund_amount or 0),
            "deducted_amount": float(refund.deducted_amount or 0),
            "consumed_credits": int(refund.consumed_credits or 0),
        })

    @quart_app.get("/refunds")
    async def refund_list():
        from app.http import asgi_app as a
        from internal.schema.order_schema import RefundListResp
        from internal.service.refund_service import RefundService

        account, err = await a._resolve_account()
        if err is not None:
            return err
        result = await a._to_thread(
            a._get_service(RefundService).list_mine,
            account.id,
            _int_arg("current_page", 1),
            _int_arg("page_size", 20),
        )
        return a._ok(RefundListResp().dump(result))

    # =====================================================
    # 自动续费 / 连续包月
    # =====================================================
    @quart_app.post("/auto-renewals")
    async def auto_renewal_create():
        from app.http import asgi_app as a
        from internal.service.auto_renewal_service import AutoRenewalService

        account, err = await a._resolve_account()
        if err is not None:
            return err
        payload = await request.get_json(force=True, silent=True) or {}
        plan_id = str(payload.get("plan_id") or "").strip()
        pay_method = str(payload.get("pay_method") or "balance").strip()
        if not plan_id:
            return a._json_resp(code="validate_error", message="套餐不能为空", data={"plan_id": ["套餐不能为空"]}, status=400)
        parsed_plan_id = parse_uuid_param(plan_id, "plan_id")
        renewal = await a._to_thread(
            a._get_service(AutoRenewalService).create,
            account.id,
            parsed_plan_id,
            pay_method,
        )
        return a._ok({
            "id": str(renewal.id),
            "plan_id": str(renewal.plan_id),
            "plan_type": renewal.plan_type,
            "pay_method": renewal.pay_method,
            "status": renewal.status,
        })

    @quart_app.get("/auto-renewals")
    async def auto_renewal_list():
        from app.http import asgi_app as a
        from internal.schema.auto_renewal_schema import AutoRenewalListResp
        from internal.service.auto_renewal_service import AutoRenewalService

        account, err = await a._resolve_account()
        if err is not None:
            return err
        rows = await a._to_thread(a._get_service(AutoRenewalService).list_mine, account.id)
        return a._ok(AutoRenewalListResp().dump({"list": rows}))

    @quart_app.post("/auto-renewals/<renewal_id>/<action>")
    async def auto_renewal_action(renewal_id: str, action: str):
        from app.http import asgi_app as a
        from internal.service.auto_renewal_service import AutoRenewalService

        account, err = await a._resolve_account()
        if err is not None:
            return err
        if action not in ("pause", "resume", "cancel"):
            return a._json_resp(code="validate_error", message="不支持的操作", status=400)
        parsed_renewal_id = parse_uuid_param(renewal_id, "renewal_id")
        renewal = await a._to_thread(
            a._get_service(AutoRenewalService).set_status,
            account.id,
            parsed_renewal_id,
            action,
        )
        return a._ok({"id": str(renewal.id), "status": renewal.status})

    # =====================================================
    # 统一订单 + 在线支付（预留）
    # =====================================================
    @quart_app.post("/orders")
    async def order_create():
        from app.http import asgi_app as a
        from internal.schema.order_schema import OrderCreateResultResp, OrderResp
        from internal.service.order_service import OrderService

        account, err = await a._resolve_account()
        if err is not None:
            return err
        payload = await request.get_json(force=True, silent=True) or {}
        plan_id = str(payload.get("plan_id") or "").strip()
        pay_method = str(payload.get("pay_method") or "").strip()
        # 客户端形态：web（桌面浏览器）/ h5（手机浏览器、App 内系统浏览器）。
        # 决定支付形态（支付宝 page↔wap、微信 native↔h5）——手机端用错形态会直接付不了款。
        client_channel = str(payload.get("client_channel") or "").strip().lower()
        if client_channel not in ("web", "h5"):
            # 未显式传时按 UA 推断，兜底给 web（桌面跳转最通用）
            ua = str(request.headers.get("User-Agent") or "").lower()
            client_channel = (
                "h5"
                if any(token in ua for token in ("android", "iphone", "ipad", "mobile"))
                else "web"
            )
        if not plan_id or not pay_method:
            return a._json_resp(
                code="validate_error",
                message="套餐与支付方式不能为空",
                data={"plan_id": ["套餐与支付方式不能为空"]},
                status=400,
            )
        parsed_plan_id = parse_uuid_param(plan_id, "plan_id")
        order_service = a._get_service(OrderService)
        # 真实客户端 IP 优先取代理头（微信 H5 风控必须真实 IP）
        client_ip = (
            str(request.headers.get("X-Forwarded-For") or "").split(",")[0].strip()
            or str(request.headers.get("X-Real-IP") or "").strip()
            or str(request.remote_addr or "")
        )
        order, payment_params = await a._to_thread(
            order_service.create_and_handle,
            account.id,
            parsed_plan_id,
            pay_method,
            "normal",
            client_ip,
            client_channel,
        )
        return a._ok(OrderCreateResultResp().dump({
            "order": OrderResp().dump(order_service.serialize(order)),
            "payment_params": payment_params if isinstance(payment_params, dict) else None,
        }))

    @quart_app.get("/orders")
    async def order_list():
        from app.http import asgi_app as a
        from internal.schema.order_schema import OrderListResp
        from internal.service.order_service import OrderService

        account, err = await a._resolve_account()
        if err is not None:
            return err
        result = await a._to_thread(
            a._get_service(OrderService).list_orders,
            account.id,
            _int_arg("current_page", 1),
            _int_arg("page_size", 20),
        )
        return a._ok(OrderListResp().dump(result))

    @quart_app.get("/orders/<order_no>")
    async def order_detail(order_no: str):
        from app.http import asgi_app as a
        from internal.schema.order_schema import OrderResp
        from internal.service.order_service import OrderService

        account, err = await a._resolve_account()
        if err is not None:
            return err
        order = await a._to_thread(a._get_service(OrderService).get_order, order_no, account.id)
        return a._ok(OrderResp().dump(a._get_service(OrderService).serialize(order)))

    @quart_app.post("/orders/<order_no>/cancel")
    async def order_cancel(order_no: str):
        from app.http import asgi_app as a
        from internal.schema.order_schema import OrderResp
        from internal.service.order_service import OrderService

        account, err = await a._resolve_account()
        if err is not None:
            return err
        order = await a._to_thread(a._get_service(OrderService).cancel, order_no, account.id)
        return a._ok(OrderResp().dump(a._get_service(OrderService).serialize(order)))

    @quart_app.post("/orders/<order_no>/sync")
    async def order_sync(order_no: str):
        """主动向渠道查单并同步状态（支付回调丢失时的兜底）。

        前端在支付页返回后轮询本接口：用户已经付过钱，就不该因为回调丢了
        而停在 pending。`confirm_paid` 幂等，重复调用不会重复发放权益。
        """
        from app.http import asgi_app as a
        from internal.schema.order_schema import OrderResp
        from internal.service.order_service import OrderService

        account, err = await a._resolve_account()
        if err is not None:
            return err
        order_service = a._get_service(OrderService)
        order = await a._to_thread(
            order_service.sync_paid_status, order_no, account.id
        )
        return a._ok(OrderResp().dump(order_service.serialize(order)))

    @quart_app.post("/orders/<order_no>/mock-paid")
    async def order_mock_paid(order_no: str):
        """本地联调：模拟在线支付成功（仅 ALLOW_MOCK_PAYMENT 开启时生效）。"""
        from app.http import asgi_app as a
        from config.config import Config
        from internal.schema.order_schema import OrderResp
        from internal.service.order_service import OrderService

        if not Config().ALLOW_MOCK_PAYMENT:
            return a._json_resp(code="forbidden", message="模拟支付未开放", status=403)
        order = await a._to_thread(a._get_service(OrderService).mock_paid, order_no)
        return a._ok(OrderResp().dump(a._get_service(OrderService).serialize(order)))

    @quart_app.post("/payments/notify/<provider>")
    async def payment_notify(provider: str):
        """支付网关异步回调：微信（JSON body + Wechatpay-* 头）与支付宝（表单）走真实验签。

        验签通过后幂等确认订单（confirm_paid 处理权益/余额/佣金）。
        """
        from app.http import asgi_app as a
        from internal.service.order_service import OrderService
        from internal.service.payment.gateway_base import normalize_provider

        provider = normalize_provider(provider)
        headers = {str(k): str(v) for k, v in request.headers.items()}
        raw_body = await request.get_data()
        form_data = {}
        if request.mimetype == "application/x-www-form-urlencoded":
            form = await request.form
            form_data = {str(k): str(v) for k, v in form.items()}
        elif request.is_json:
            try:
                form_data = await request.get_json(force=True, silent=True) or {}
            except Exception:
                form_data = {}
        payload = form_data if form_data else raw_body
        try:
            result = await a._to_thread(
                a._get_service(OrderService).handle_notify,
                provider,
                payload,
                headers,
            )
        except Exception as exc:
            import logging

            logging.getLogger("payment.notify").warning("支付回调处理失败 provider=%s err=%s", provider, exc)
            if provider == "alipay":
                return Response(f"failure:{exc}", content_type="text/plain", status=400)
            return {"code": "FAIL", "message": str(exc)}
        if provider == "alipay":
            return Response("success", content_type="text/plain")
        return {"code": "SUCCESS", "message": "成功"}