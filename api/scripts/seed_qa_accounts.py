"""一次性：为整晚生产测试准备账号池（走既有服务层，不裸 INSERT）。

做三件事：
1. `AccountService.create_account` + `update_password` 建号
   （与真实注册同一条密码哈希 / user_no 分配路径，只跳过邮箱验证码——测试环境不发信）；
2. `AdminBillingPlanService.create_plan` 建一个 0 元算力包套餐；
3. `AdminRedeemCodeService.generate_codes` 生成卡密 → `RedeemCodeService.redeem`
   给每个账号兑换（**顺带验证充值闭环这条真实链路**，而不是直接改库加算力）。

口令从 `QA_PASSWORD` 环境变量读取，不写死、不入库明文。

用法（api 容器内）：
    QA_PASSWORD=... PYTHONPATH=/app/api python /app/api/scripts/seed_qa_accounts.py \
        --count 6 --credits 200000
"""

from __future__ import annotations

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--count", type=int, default=6)
    parser.add_argument("--credits", type=int, default=200_000)
    parser.add_argument("--prefix", default="qa")
    parser.add_argument("--plan-code", default="qa-night-credits")
    parser.add_argument("--plan-name", default="QA 整晚测试算力包")
    args = parser.parse_args()

    password = os.environ.get("QA_PASSWORD", "")
    if not password:
        raise SystemExit("QA_PASSWORD 未配置（口令不写死、不入库）")

    from app.http.app import app

    with app.app_context():
        from internal.model.account import Account
        from internal.model.billing import Plan
        from internal.service.account_service import AccountService
        from internal.service.admin_billing_plan_service import AdminBillingPlanService
        from internal.service.admin_redeem_code_service import AdminRedeemCodeService
        from internal.service.redeem_code_service import RedeemCodeService

        from app.http import asgi_app as a

        account_service = a._get_service(AccountService)

        # ---- 1) 账号 ----
        accounts: list[Account] = []
        for index in range(1, args.count + 1):
            username = f"{args.prefix}{index}"
            email = f"{username}@yjwai.cn"
            existing = (
                account_service.db.session.query(Account)
                .filter(Account.email == email)
                .one_or_none()
            )
            if existing is not None:
                accounts.append(existing)
                print(f"exists  {username} <{email}> id={existing.id}")
                continue
            account = account_service.create_account(
                email=email,
                username=username,
                name=f"测试用户{index}",
                status="active",
            )
            account_service.update_password(password, account)
            account_service.db.session.commit()
            accounts.append(account)
            print(f"created {username} <{email}> id={account.id}")

        # ---- 2) 0 元算力包套餐 ----
        plan_service = a._get_service(AdminBillingPlanService)
        plan_row = (
            account_service.db.session.query(Plan)
            .filter(Plan.code == args.plan_code)
            .one_or_none()
        )
        if plan_row is None:
            plan_data = plan_service.create_plan(
                {
                    "code": args.plan_code,
                    "name": args.plan_name,
                    "description": "QA 整晚生产测试专用（0 元）",
                    "plan_type": "credits",
                    "duration_days": 0,
                    "grant_token_credits": args.credits,
                    "price": "0.00",
                    "status": "active",
                }
            )
            plan_id = plan_data["id"]
            print(f"plan created: {args.plan_name} ({plan_id})")
        else:
            plan_id = str(plan_row.id)
            print(f"plan exists: {args.plan_name} ({plan_id})")

        # ---- 3) 卡密 ----
        redeem_admin = a._get_service(AdminRedeemCodeService)
        generated = redeem_admin.generate_codes(
            {
                "plan_id": plan_id,
                "name": f"qa-night-{int(__import__('time').time())}",
                "description": "QA 整晚测试",
                "quantity": len(accounts),
            }
        )
        plain_codes = [item["plain_code"] for item in generated["codes"]]
        print(f"generated {len(plain_codes)} codes")

        # ---- 4) 兑换 ----
        redeem_service = a._get_service(RedeemCodeService)
        for account, code in zip(accounts, plain_codes):
            try:
                redeem_service.redeem(account.id, code)
                print(f"redeemed {account.username} += {args.credits}")
            except Exception as exc:
                print(f"redeem failed {account.username}: {str(exc)[:90]}")

        print("\n=== QA 账号清单 ===")
        for account in accounts:
            print(f"{account.username}\t{account.email}\t{account.id}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
