import math
from datetime import UTC, datetime, timedelta
from uuid import UUID

from internal.core.billing.credit_lots import (
    POOL_PERMANENT,
    POOL_QUOTA,
    allocate_consumption,
    create_lot,
    replenish_lot,
)
from internal.core.billing.pricing_engine import PricingEngine
from internal.exception import FailException
from internal.extension.database_extension import db
from internal.model.billing import BillingConfig, CreditAccount, CreditTransaction, Membership
from internal.model.public_ai_feature_config import PublicAIFeatureConfig
from internal.service.membership_resolver import resolve_current_membership


class CreditService:
    """算力账本与消费。

    ⚠️ 换算口径：token → 算力**只看** `billing_config.code='credits_per_1k_tokens'`
    （见 `_credits_per_1k_tokens`），不再有硬编码的 `TOKENS_PER_COMPUTE_UNIT`。

    历史说明（2026-12-05 清理）：此前有一个
    `compute_units_from_tokens(token_count)` 类方法与 `TOKENS_PER_COMPUTE_UNIT=1000`
    常量，是「1000 token = 1 算力」的旧公式；实际计费早已改走 billing_config
    （运营可调），该方法零生产调用方。留着会让后来者误以为是现行汇率口径，
    故删除（守卫：本模块不应再出现 TOKENS_PER_COMPUTE_UNIT）。
    """

    def __init__(self, session=None, pricing_engine=None):
        self.session = session or db.session
        self.pricing_engine = pricing_engine

    @staticmethod
    def _now() -> datetime:
        return datetime.now(UTC).replace(tzinfo=None)

    def _credits_per_1k_tokens(self) -> int:
        """统一汇率：billing_config.code='credits_per_1k_tokens'（每 1k token 消耗的算力值）。

        未配置时默认为 1（即 1000 token = 1 算力）。返回值为正整数。
        保持直查 billing_config 的独立实现（供 _compute_units 兜底分支与描述复用），不经过定价引擎避免递归。
        """
        try:
            row = (
                self.session.query(BillingConfig)
                .filter(BillingConfig.code == "credits_per_1k_tokens")
                .one_or_none()
            )
        except Exception:
            row = None
        if row is not None and row.value_numeric:
            return max(int(row.value_numeric) or 1, 1)
        return 1

    def _get_pricing_engine(self) -> PricingEngine:
        if self.pricing_engine is None:
            self.pricing_engine = PricingEngine(session=self.session)
        return self.pricing_engine

    def _compute_units(
        self,
        token_count: int,
        *,
        model_id=None,
        input_tokens=None,
        output_tokens=None,
        cached_input_tokens=None,
        quantity: int | None = None,
    ) -> tuple[int, str, dict]:
        """经定价引擎计算本次消费算力（扣费结果=售价金额×credits_per_yuan）。

        有模型明细时按引擎计价：按 token 模型用 input/output/cached 单价；**按次模型**
        用 `price_per_call × quantity`（quantity 由调用方给出计量次数，缺省 1）。
        无模型明细（tiktoken 估算入口）时回退全局汇率，与旧行为 1:1 兼容。
        返回 (compute_units, billing_basis, price_detail)。
        """
        token_count = int(token_count or 0)
        if model_id:
            plan = self._get_pricing_engine().plan_usage(
                model_id,
                input_tokens=int(input_tokens or 0),
                output_tokens=int(output_tokens or 0),
                cached_input_tokens=int(cached_input_tokens or 0),
                quantity=max(int(quantity or 1), 1),
            )
            return plan.sell_credits, plan.billing_basis, {
                "cost_credits": plan.cost_credits,
                "margin_credits": plan.margin_credits,
                "quantity": plan.quantity,
                "unit": plan.unit,
            }
        credits_per_1k = self._credits_per_1k_tokens()
        units = math.ceil(token_count * credits_per_1k / 1000) if token_count > 0 else 0
        return units, "global_rate", {"credits_per_1k": credits_per_1k}

    def consume_for_message(
        self,
        account_id: UUID,
        message_id: UUID,
        *,
        token_count: int,
        model_id: str | None = None,
        input_tokens: int | None = None,
        output_tokens: int | None = None,
        cached_input_tokens: int | None = None,
        quantity: int | None = None,
        source: str = "message",
    ) -> dict:
        """按 message_id 幂等扣减算力值。

        扣减顺序：套餐额度（会员有效期内）→ 永久算力。
        两者均为 0 时不再静默放行，返回 insufficient=True（reason=credits_exhausted）；
        余额不参与任何直接计费。

        传入 model_id/input_tokens/output_tokens 时经定价引擎按模型售价精确计价
        （消除对全局汇率 1:1 预扣的依赖）；缺省时回退旧行为（token_count × 全局汇率）。
        """
        compute_units, billing_basis, price_detail = self._compute_units(
            token_count,
            model_id=model_id,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cached_input_tokens=cached_input_tokens,
            quantity=quantity,
        )
        credits_per_1k = price_detail.get("credits_per_1k") or 1
        token_count = int(token_count or 0)
        if compute_units <= 0:
            return {"skipped": True, "reason": "zero_token_usage"}

        result = self._consume_units_core(
            account_id,
            message_id,
            compute_units=compute_units,
            source=source,
            description_fn=lambda r: self._build_consume_description(
                token_count,
                compute_units,
                r,
                credits_per_1k,
                billing_basis=billing_basis,
                quantity=int(price_detail.get("quantity") or 0),
            ),
        )
        result["token_count"] = int(token_count or 0)
        result["credits_per_1k"] = credits_per_1k
        result["billing_basis"] = billing_basis
        result["cost_credits"] = price_detail.get("cost_credits")
        result["margin_credits"] = price_detail.get("margin_credits")
        return result

    def _consume_units_core(
        self,
        account_id: UUID,
        source_id: UUID,
        *,
        compute_units: int,
        source: str,
        description_fn,
    ) -> dict:
        """扣费内核（**唯一实现**）：幂等校验 → 套餐额度/永久算力扣减 → 流水写入。

        调用方负责算出 compute_units（token 计价经 `_compute_units`；按次计价经
        PricingEngine 按次分支）与描述文案（description_fn 在扣减后基于实际扣减结果生成）。
        幂等键 = (source, source_id)。
        """
        existing_transaction = self._get_existing_consume(source, source_id)
        if existing_transaction is not None:
            return {
                "id": str(existing_transaction.id),
                "amount": int(existing_transaction.amount or 0),
                "balance_after": int(existing_transaction.balance_after or 0),
                "compute_units": compute_units,
                "idempotent": True,
            }

        credit_account = self._get_credit_account_for_update(account_id)
        if credit_account is None:
            credit_account = CreditAccount(account_id=account_id, permanent_credit=0, quota_credit=0, total_granted=0, total_consumed=0)
            self.session.add(credit_account)

        membership = self._get_current_membership(account_id)
        self._refresh_quota_if_due(credit_account, membership)
        before_available = credit_account.available_tokens
        result = self._apply_consume(credit_account, membership, compute_units)
        # 批次归属：把本次真实消费按 FIFO 落到具体订单/来源批次（先 quota 池再 permanent 池）。
        allocate_consumption(
            self.session,
            account_id,
            quota_used=result["quota_used"],
            permanent_used=result["permanent_used"],
        )

        total_used = result["quota_used"] + result["permanent_used"]
        credit_account.total_consumed = int(credit_account.total_consumed or 0) + total_used
        credit_account.updated_at = self._now()
        after_available = credit_account.available_tokens
        transaction = CreditTransaction(
            account_id=account_id,
            amount=-total_used,
            balance_after=after_available,
            transaction_type="consume",
            source=source,
            source_id=source_id,
            description=description_fn(result),
        )
        self.session.add(transaction)
        self._maybe_check_auto_renew(account_id)
        # 扣费必须独立落库：`_get_credit_account_for_update()` 拿到的行锁会一直
        # 持有到事务结束，而调用方（对话 Agent、数字人工具）可能在同一 session
        # 上继续跑几十秒到几十分钟。不在此提交时，其他 worker 的预扣/结算会在
        # credit_account 行上等到 statement timeout（2026-11-13 实测：口播结算
        # 与对话扣费双双超时）。
        try:
            # 先 flush 拿到 server_default 生成的流水 id，再提交释放行锁。
            self.session.flush()
            result = {
                "id": str(transaction.id),
                "amount": -total_used,
                "balance_after": after_available,
                "compute_units": compute_units,
                "actual_compute_units": total_used,
                "quota_used": result["quota_used"],
                "permanent_used": result["permanent_used"],
                "insufficient": result["insufficient"],
                "reason": result.get("reason"),
                "before_available": before_available,
                "idempotent": False,
            }
            self.session.commit()
        except Exception:
            self.session.rollback()
            raise
        return result

    def consume_units(
        self,
        account_id: UUID,
        source_id: UUID,
        *,
        compute_units: int,
        description: str = "",
        source: str = "feature",
    ) -> dict:
        """按算力**直接**扣减（按次计价场景唯一入口：搜索、图片/视频生成等）。

        与 `consume_for_message` 的区别：不经 token 计价——调用方已通过
        PricingEngine 按次分支（`billing_basis='per_call'`）算出算力。
        幂等键 = (source, source_id)；余额不足语义与消息扣费一致（insufficient）。
        """
        compute_units = int(compute_units or 0)
        if compute_units <= 0:
            return {"skipped": True, "reason": "zero_units"}
        base_desc = description or "按次调用"

        def _desc(result: dict) -> str:
            total_used = result["quota_used"] + result["permanent_used"]
            if result["insufficient"]:
                return (
                    f"{base_desc}消耗算力值：应扣 {compute_units}，"
                    f"套餐额度与永久算力均已耗尽仅扣减 {total_used}，请充值算力"
                )
            return f"{base_desc}消耗算力值：扣减 {total_used}"

        return self._consume_units_core(
            account_id,
            source_id,
            compute_units=compute_units,
            source=source,
            description_fn=_desc,
        )

    def consume_for_feature(
        self,
        account_id: UUID,
        feature_key: str,
        *,
        token_count: int,
        idempotency_key: str | None = None,
        model_id: str | None = None,
        input_tokens: int | None = None,
        output_tokens: int | None = None,
        cached_input_tokens: int | None = None,
        message_id: UUID | None = None,
        quantity: int | None = None,
    ) -> dict:
        """扣减用户算力值，用于非消息上下文的公共 AI 功能调用。

        与 consume_for_message 不同，此方法默认不基于 message_id 做幂等去重，
        每次调用都会生成确定性/随机 id；当传入 idempotency_key 时基于其生成
        synthetic_id 复用 consume_for_message 的幂等去重逻辑。

        model_id/input_tokens/output_tokens/cached_input_tokens 透传给
        consume_for_message，使预扣即按模型售价精确计价（不再依赖 1:1 全局汇率）。

        `message_id` 传入时：流水以该消息 id 作为 source_id（source='message'），
        使「单条消息消耗 / 会话累计消耗」可按 message_id 聚合回显；
        未传入时沿用 idempotency_key 派生的合成 id（仅幂等、不可回查）。
        """
        # 按次计价没有 token 也照样扣费（quantity 是计量单位），故仅当两者都没量时跳过
        if token_count <= 0 and not int(quantity or 0):
            return {"consumed": False, "reason": "no tokens", "token_count": 0}

        try:
            feature_config = (
                self.session.query(PublicAIFeatureConfig)
                .filter(PublicAIFeatureConfig.feature_key == feature_key)
                .one_or_none()
            )
        except Exception:
            feature_config = None
        if feature_config is not None and not bool(feature_config.billable):
            return {
                "consumed": False,
                "reason": "system_borne",
                "token_count": token_count,
            }

        import uuid

        # 幂等维度 = (source, source_id, transaction_type)。
        # 同一消息内可能多次调用同一/不同公共 AI 功能：source 必须能区分调用，
        # 否则（source='message', source_id=message_id）唯一索引会把后续功能扣费
        # 当作幂等命中而静默不扣（真实冒烟：memory_* 事件 actual=0、余额少扣）。
        # - 有显式 idempotency_key（聚合器/重试场景）：source 由 feature+key 稳定派生，
        #   重试命中幂等；source_id 仍用 message_id 供会话统计聚合。
        # - 无 idempotency_key（LLM 层逐次真实调用）：source 带随机 call id，每次调用独立扣费。
        safe_feature = str(feature_key or "feature")[:40]
        if idempotency_key:
            key_hash = uuid.uuid5(
                uuid.NAMESPACE_DNS, f"{idempotency_key}:{feature_key}"
            ).hex[:12]
            source = f"f:{safe_feature}:{key_hash}"[:64]
        else:
            source = f"f:{safe_feature}:{uuid.uuid4().hex[:12]}"[:64]

        if message_id is not None:
            # 消息级计费：source_id 用真实消息 id（可回查/可聚合）
            target_id = message_id
        elif idempotency_key:
            target_id = uuid.uuid5(uuid.NAMESPACE_DNS, f"{idempotency_key}:{feature_key}")
        else:
            target_id = uuid.uuid4()
        return self.consume_for_message(
            account_id,
            target_id,
            token_count=token_count,
            model_id=model_id,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cached_input_tokens=cached_input_tokens,
            quantity=quantity,
            source=source,
        )

    def adjust_credits(
        self,
        account_id: UUID,
        *,
        diff_credits: int,
        source: str,
        source_id,
        description: str = "",
    ) -> dict:
        """对账多退少补：diff>0 补扣、diff<0 退还。幂等：同 (source, source_id) 只执行一次。

        金额 = -diff_credits（退款为正、补扣为负），与 credit_transaction 扣费符号约定一致。
        """
        diff_credits = int(diff_credits or 0)
        if diff_credits == 0:
            return {"skipped": True, "reason": "zero_diff", "amount": 0}

        tid = str(source_id)
        existing = self.session.query(CreditTransaction).filter(
            CreditTransaction.source == source,
            CreditTransaction.source_id == tid,
            CreditTransaction.transaction_type == "adjust",
        ).one_or_none()
        if existing is not None:
            return {
                "id": str(existing.id),
                "amount": int(existing.amount or 0),
                "balance_after": int(existing.balance_after or 0),
                "reconciliation": True,
                "idempotent": True,
            }

        credit_account = self._get_credit_account_for_update(account_id)
        if credit_account is None:
            raise FailException("账户算力账户不存在")

        amount = -diff_credits
        # 退还（amount>0）：永久算力优先；补扣（amount<0）：配额→永久 顺序扣
        if amount > 0:
            # 退还统一进永久算力（不区分周期包，简化并可追溯）；批次账本单列 new lot，不混回原订单批次
            credit_account.permanent_credit = int(credit_account.permanent_credit or 0) + amount
            create_lot(
                self.session,
                account_id=account_id,
                source=source,
                source_id=source_id,
                pool=POOL_PERMANENT,
                granted_credits=amount,
            )
        else:
            remaining = -amount
            membership = self._get_current_membership(account_id)
            used_quota = 0
            used_permanent = 0
            if membership is not None and membership.is_active and int(credit_account.quota_credit or 0) > 0:
                used_quota = min(int(credit_account.quota_credit), remaining)
                credit_account.quota_credit = int(credit_account.quota_credit or 0) - used_quota
                remaining -= used_quota
            if remaining > 0 and int(credit_account.permanent_credit or 0) > 0:
                used_permanent = min(int(credit_account.permanent_credit), remaining)
                credit_account.permanent_credit = int(credit_account.permanent_credit or 0) - used_permanent
                remaining -= used_permanent
            if remaining > 0:
                raise FailException("算力不足，无法完成对账补扣")
            allocate_consumption(
                self.session,
                account_id,
                quota_used=used_quota,
                permanent_used=used_permanent,
            )

        credit_account.updated_at = self._now()
        transaction = CreditTransaction(
            account_id=account_id,
            amount=amount,
            balance_after=credit_account.available_tokens,
            transaction_type="adjust",
            source=source,
            source_id=tid,
            description=description or "对账多退少补",
        )
        self.session.add(transaction)
        # 与 `_consume_units_core` 同源：对账调账也必须立即提交，释放
        # credit_account 行锁，避免其他 worker 的预扣/结算等待到 statement timeout。
        try:
            self.session.flush()
            result = {
                "id": str(transaction.id),
                "amount": amount,
                "balance_after": credit_account.available_tokens,
                "reconciliation": True,
                "idempotent": False,
            }
            self.session.commit()
        except Exception:
            self.session.rollback()
            raise
        return result

    def _maybe_check_auto_renew(self, account_id: UUID) -> None:
        """消费后触发算力包余量自动续费检测；失败静默，不阻断主链路。"""
        try:
            from internal.service.auto_renewal_service import AutoRenewalService

            AutoRenewalService(session=self.session).check_credits_threshold(account_id)
        except Exception:
            return

    def _refresh_quota_if_due(self, credit_account: CreditAccount, membership: Membership | None) -> None:
        """订购日滚动周期刷新：会员有效期内，到达周期边界时把配额池回满（不结转）。

        仅在开启「按购买周期刷新」的会员套餐授予时写入锚点（quota_granted / quota_cycle_days / quota_reset_at）。
        过期会员不刷新，剩余额度保留待到期清理。
        """
        if membership is None or not membership.is_active:
            return
        reset_at = credit_account.quota_reset_at
        granted = int(credit_account.quota_granted or 0)
        cycle_days = int(credit_account.quota_cycle_days or 0)
        if reset_at is None or granted <= 0 or cycle_days <= 0:
            return
        now = self._now()
        member_source = str(getattr(membership, "source", "") or "")
        member_source_id = getattr(membership, "source_id", None)
        while now >= reset_at:
            credit_account.quota_credit = granted
            credit_account.quota_reset_at = reset_at + timedelta(days=cycle_days)
            reset_at = credit_account.quota_reset_at
            if member_source and member_source_id is not None:
                replenish_lot(
                    self.session,
                    account_id=credit_account.account_id,
                    source=member_source,
                    source_id=member_source_id,
                    pool=POOL_QUOTA,
                    cycle_grant=granted,
                )

    def _apply_consume(self, credit_account: CreditAccount, membership: Membership | None, compute_units: int) -> dict:
        """按顺序扣减：套餐额度 → 永久算力。两者均 0 时 insufficient=True。"""
        remaining = compute_units
        quota_used = 0
        if membership is not None and membership.is_active and int(credit_account.quota_credit or 0) > 0:
            quota_used = min(int(credit_account.quota_credit), remaining)
            credit_account.quota_credit = int(credit_account.quota_credit or 0) - quota_used
            remaining -= quota_used
        permanent_used = 0
        if remaining > 0 and int(credit_account.permanent_credit or 0) > 0:
            permanent_used = min(int(credit_account.permanent_credit), remaining)
            credit_account.permanent_credit = int(credit_account.permanent_credit or 0) - permanent_used
            remaining -= permanent_used
        insufficient = remaining > 0
        return {
            "quota_used": quota_used,
            "permanent_used": permanent_used,
            "insufficient": insufficient,
            "reason": "credits_exhausted" if insufficient else None,
        }

    def _get_existing_consume(self, source: str, source_id: UUID) -> CreditTransaction | None:
        """幂等查询：同一 (source, source_id) 的 consume 流水只应存在一条。"""
        return (
            self.session.query(CreditTransaction)
            .filter(
                CreditTransaction.source == source,
                CreditTransaction.source_id == source_id,
                CreditTransaction.transaction_type == "consume",
            )
            .one_or_none()
        )

    def _get_credit_account_for_update(self, account_id: UUID) -> CreditAccount | None:
        return (
            self.session.query(CreditAccount)
            .filter(CreditAccount.account_id == account_id)
            .with_for_update()
            .one_or_none()
        )

    def _get_current_membership(self, account_id: UUID) -> Membership | None:
        """当前会员：解析规则见 membership_resolver（生效优先 + 档位优先 + 确定性）。

        为什么不能自行排序：额度可用性与周期口径都挂在这条记录上，
        解析错档位会让「免费体验卡」的周期/生效判定顶掉付费卡（2026-10-08 排查）。
        """
        return resolve_current_membership(self.session, account_id)

    @staticmethod
    def _build_consume_description(
        token_count: int,
        compute_units: int,
        result: dict,
        credits_per_1k: int = 1,
        *,
        billing_basis: str = "token",
        quantity: int = 0,
    ) -> str:
        total_used = result["quota_used"] + result["permanent_used"]
        rate_text = f"{credits_per_1k} 算力/1k token" if credits_per_1k != 1 else "1000 token=1 算力"
        # 按次计价：描述按「N 次 × 单价」写，避免账单里出现"0 token 却扣费"的歧义
        if billing_basis == "per_call":
            times = quantity or 1
            return (
                f"模型调用消耗算力值：按次计费 {times} 次，扣减 {total_used}"
                + ("（算力不足，仅部分扣减，请充值）" if result["insufficient"] else "")
            )
        if result["insufficient"]:
            return (
                f"模型调用消耗算力值：{token_count} token，应扣 {compute_units}，"
                f"套餐额度与永久算力均已耗尽仅扣减 {total_used}，请充值算力（{rate_text}）"
            )
        return f"模型调用消耗算力值：{token_count} token，扣减 {total_used}（{rate_text}）"