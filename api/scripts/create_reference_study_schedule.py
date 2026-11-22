"""为「对标账号学习」创建周期性拆解 + 风格画像更新任务。

用法（容器内）：
    PYTHONPATH=/app/api python scripts/create_reference_study_schedule.py \
        --account NILL --target "https://www.xiaohongshu.com/user/profile/xxx" \
        --cron "0 0 9 * * 1"

默认每周一 09:00（6 段 cron：秒 分 时 日 月 周）。
--dry-run 只打印将要创建的提示词，不落库。
"""

from __future__ import annotations

import argparse
import json
import sys


PROMPT_TEMPLATE = (
    "学习对标账号 {target} 的最新视频，用于提升我们的创作水准：\n"
    "1) 先打开该账号主页（browser_action），拿到最新 3 条**视频**的直链或本地文件；"
    "如果未登录/被拦截/拿不到视频直链，记录原因并停止本条，不要编造；\n"
    "2) 对每条视频用 wf_reference_study 拆解（逐镜头制作方式、运镜/打光、"
    "节奏、字幕包装、声音与卡拍）；\n"
    "3) 用 video_style_learn 更新「风格画像」库（节奏/画幅/响度/参考素材）；\n"
    "4) 把本次拆解的「可复用的 3 条做法」写进风格画像文档，供之后按用户主题创作时引用；\n"
    "5) 如果拆解工具未安装（设备 worker 不可用）、账号无法访问或拿不到视频，"
    "如实记录原因并跳过，不要编造拆解结论；下次触发再重试。"
)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--account", default="NILL")
    parser.add_argument("--target", required=True, help="对标账号主页或作品页链接")
    parser.add_argument("--cron", default="0 0 9 * * 1", help="6 段 cron（默认每周一 09:00）")
    parser.add_argument("--name", default="对标账号风格学习")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    prompt = PROMPT_TEMPLATE.format(target=args.target.strip())

    if args.dry_run:
        print(json.dumps(
            {"name": args.name, "cron": args.cron, "prompt": prompt},
            ensure_ascii=False, indent=2,
        ))
        return 0

    from app.http.asgi_app import app  # noqa: F401 - 触发装配
    from app.http.module import injector
    from internal.model import Account
    from internal.core.tools.builtin_tools.providers.schedule_tool.schedule_task import (
        CreateScheduledTaskTool,
    )
    from pkg.sqlalchemy import SQLAlchemy

    db = injector.get(SQLAlchemy)
    account = db.session.query(Account).filter(Account.name == args.account).one_or_none()
    if account is None:
        print(f"账号不存在：{args.account}")
        return 1

    tool = CreateScheduledTaskTool(account_id=str(account.id))
    result = json.loads(
        tool._run(
            name=args.name,
            prompt=prompt,
            trigger_type="cron",
            cron_expression=args.cron,
            description="周期性拆解对标账号并更新风格画像（rea-video + 风格画像）",
        )
    )
    if not result.get("ok"):
        print("创建失败：", result.get("error"))
        return 1
    print("创建成功：", json.dumps(result.get("task") or result, ensure_ascii=False)[:400])
    return 0


if __name__ == "__main__":
    sys.exit(main())
