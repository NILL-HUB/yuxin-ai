"""运营手动调整用户算力（补偿 / 追缴）。

## 背景（2026-11-30 用户明确要求）

> 「运营给用户后台加减算力确实需要做，不然补偿和盗刷代扣没法做……减的话可以
> 允许负数，负数了需要充值补足才能继续用，类似追缴的机制。」

此前 admin 侧**零接口**：出问题只能生成兑换码让用户自己兑，无法止损、无法补偿。

## 两种语义（必须区分，不可混用）

| 语义 | transaction_type | 用途 |
|---|---|---|
| **赠送 / 补偿** | `admin_grant` | 服务故障补偿、活动赠送、客服挽留 |
| **追缴 / 扣回** | `admin_clawback` | 盗刷代扣、误发放回收、违规扣减 |

**允许扣成负数**：余额 -500 时，用户下次使用会被余额门槛拦住（默认门槛 1），
充值后先补足负数再能正常用——这正是「追缴」的表达方式。
不禁止负数，是因为禁止会导致「扣不干净」，运营失去止损手段。

## 安全约束

1. **`reason` 必填**：无理由的加减算力无法审计，出问题查不清。
2. **单次上限**（默认 100 万）：防误操作按错零。
3. **幂等键**：调用方可传 `request_id`，重复提交同一 request_id 只执行一次
   （网络重试/用户连点不会重复扣）。
4. **写 audit_log**：admin 操作必须留痕（谁、给谁、多少、为什么）。
5. **不碰配额**：只调 `permanent_credit`。周期配额由会员体系管理，
   运营手动改会和续费/重置逻辑打架。
"""
from __future__ import annotations

import logging
from typing import Any
from uuid import UUID, uuid4

from internal.exception import FailException, ValidateErrorException

logger = logging.getLogger(__name__)

# 单次调整上限（绝对值）：100 万算力
DEFAULT_MAX_ADJUST = 1_000_000

TRANSACTION_GRANT = "admin_grant"
TRANSACTION_CLAWBACK = "admin_clawback"
# 交易记录 source：便于按「运营手动调整」筛选与对账
SOURCE_ADMIN_ADJUST = "admin_manual_adjust"


class AdminCreditAdjustService:
    """运营手动调整算力（唯一入口）。"""

    def __init__(self, db, audit_log_service=None):
        self.db = db
        self.audit_log_service = audit_log_service

    # ------------------------------------------------------------------
    # 主入口
    # ------------------------------------------------------------------
    def adjust_credits(
        self,
        account_id: UUID,
        amount: int,
        *,
        reason: str,
        operator_admin_id: UUID,
        request_id: str = "",
        max_adjust: int = DEFAULT_MAX_ADJUST,
    ) -> dict[str, Any]:
        """调整用户算力。

        Args:
            account_id: 目标账号
            amount: 正数=加（赠送/补偿），负数=减（追缴/扣回）。不能为 0。
            reason: 必填，写入审计与交易记录
            operator_admin_id: 操作管理员
            request_id: 幂等键（可选）；同一 key 重复调用只执行一次
            max_adjust: 单次绝对值上限

        Returns:
            ``{account_id, amount, balance_before, balance_after, transaction_id, idempotent}``

        Raises:
            ValidateErrorException: 参数非法（amount=0 / 超限 / reason 为空）
            FailException: 账号或信用账户不存在
        """
        from internal.model.account import Account
        from internal.model.billing import CreditAccount, CreditTransaction

        normalized_reason = str(reason or "").strip()
        if not normalized_reason:
            raise ValidateErrorException("必须填写调整原因：无理由的算力变动无法审计")
        try:
            delta = int(amount)
        except (TypeError, ValueError):
            raise ValidateErrorException("调整数量必须是整数")
        if delta == 0:
            raise ValidateErrorException("调整数量不能为 0")
        if abs(delta) > int(max_adjust):
            raise ValidateErrorException(
                f"单次调整不能超过 {max_adjust} 算力（绝对值）；"
                "大额调整请分多次或走商务流程"
            )

        account = (
            self.db.session.query(Account).filter(Account.id == account_id).one_or_none()
        )
        if account is None:
            raise FailException("账号不存在")

        transaction_type = TRANSACTION_GRANT if delta > 0 else TRANSACTION_CLAWBACK

        # 幂等：同一 (source, request_id, transaction_type) 已执行则直接返回上次结果
        dedup_id: UUID | None = None
        if request_id:
            try:
                dedup_id = UUID(str(request_id))
            except (TypeError, ValueError):
                dedup_id = uuid4()  # 非 UUID 的 request_id 退化为随机（不做幂等）
                logger.warning(
                    "admin 调算力的 request_id 不是 UUID，幂等失效: %r", request_id
                )
            if dedup_id is not None and str(request_id) == str(dedup_id):
                existing = (
                    self.db.session.query(CreditTransaction)
                    .filter(
                        CreditTransaction.source == SOURCE_ADMIN_ADJUST,
                        CreditTransaction.source_id == dedup_id,
                        CreditTransaction.transaction_type == transaction_type,
                    )
                    .one_or_none()
                )
                if existing is not None:
                    return {
                        "account_id": str(account_id),
                        "amount": int(existing.amount or 0),
                        "balance_before": int(existing.balance_after or 0)
                        - int(existing.amount or 0),
                        "balance_after": int(existing.balance_after or 0),
                        "transaction_id": str(existing.id),
                        "idempotent": True,
                    }

        credit_account = (
            self.db.session.query(CreditAccount)
            .filter(CreditAccount.account_id == account_id)
            .with_for_update()
            .one_or_none()
        )
        if credit_account is None:
            raise FailException("该账号没有算力账户（可能尚未初始化）")

        balance_before = int(credit_account.permanent_credit or 0)
        balance_after = balance_before + delta
        # 允许负数（追缴语义）：不 clamp 到 0，否则运营无法扣净。
        # 余额门槛（默认 1）会在下次使用时拦住负数账户。
        credit_account.permanent_credit = balance_after
        if delta > 0:
            credit_account.total_granted = int(credit_account.total_granted or 0) + delta

        transaction_type_label = "赠送/补偿" if delta > 0 else "追缴/扣回"
        tx = CreditTransaction(
            id=uuid4(),
            account_id=account_id,
            amount=delta,
            balance_after=balance_after,
            transaction_type=transaction_type,
            source=SOURCE_ADMIN_ADJUST,
            source_id=dedup_id,
            description=f"运营调整（{transaction_type_label}）：{normalized_reason}"[:1024],
        )
        self.db.session.add(tx)
        self.db.session.flush()

        # 批次账本同步：加算力建 permanent 批次；追缴只减少批次 remaining，不计入用户消费。
        from internal.core.billing.credit_lots import POOL_PERMANENT, create_lot, reduce_remaining

        if delta > 0:
            create_lot(
                self.db.session,
                account_id=account_id,
                source=SOURCE_ADMIN_ADJUST,
                source_id=dedup_id or tx.id,
                pool=POOL_PERMANENT,
                granted_credits=delta,
            )
        else:
            reduce_remaining(
                self.db.session,
                account_id,
                pool=POOL_PERMANENT,
                credits=-delta,
            )

        # 审计留痕（失败不阻断业务，但要记 warning）
        try:
            if self.audit_log_service is not None:
                self.audit_log_service.record(
                    admin_user_id=operator_admin_id,
                    action=f"account.credit.{'grant' if delta > 0 else 'clawback'}",
                    resource_type="account",
                    resource_id=str(account_id),
                    resource_name=str(getattr(account, "name", "") or account.email or ""),
                    before_data={"permanent_credit": balance_before},
                    after_data={
                        "permanent_credit": balance_after,
                        "amount": delta,
                        "reason": normalized_reason,
                    },
                )
        except Exception:
            logger.warning("记录算力调整审计失败（不影响调整结果）", exc_info=True)

        return {
            "account_id": str(account_id),
            "amount": delta,
            "balance_before": balance_before,
            "balance_after": balance_after,
            "transaction_id": str(tx.id),
            "idempotent": False,
        }
