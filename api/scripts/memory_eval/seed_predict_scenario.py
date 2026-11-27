"""用正常用户链路造一批对话数据，供预测记忆评测使用。

为什么走正常链路
----------------
`eval_user_model_predict.py` 需要「历史对话 → 下一轮实际需求」的真实样本。
直接 INSERT TaskEpisode 会绕开记忆写入、会话上下文与预测器输入，测出来不代表产品。
本脚本用 `AssistantAgentService.chat`（与首页助手同一条链路）逐轮对话：
消息落库 → 记忆异步写入 → 预测器读画像/近 7 天流水。

用法（容器内，生产模式；会真实调用模型并计费）::

    PYTHONPATH=/app/api python scripts/memory_eval/seed_predict_scenario.py \
        --email nill.accept@example.com --rounds 20 --confirm

注意
----
- 需要 Celery `memory` worker 在线（记忆写入是异步任务）；
- 默认只打印计划，不执行；必须显式 `--confirm`；
- 轮次间隔默认 3s，避免同一秒写入导致时间切片无区分度；
- 完成后建议等待 `--wait-seconds`（默认 60s）再跑预测评测。
"""

from __future__ import annotations

import argparse
import time

from app.http.app import app

# 覆盖多种真实需求类型（偏好 / 日程 / 购物 / 工作 / 健康 / 家庭 / 学习 / 娱乐）
SCENARIO_MESSAGES = [
    "我最近想换一台轻薄本，主要用来写代码和看文档，预算 8000 左右，有什么推荐？",
    "帮我记一下：我更喜欢安静的咖啡馆，最好有插座。",
    "这周六下午我要带孩子去动物园，帮我看看天气和需要准备什么。",
    "我最近睡眠不太好，晚上总是醒，有什么改善建议？",
    "下周一到周三我要去上海出差，帮我规划一下行程和要带的东西。",
    "我平时喝美式不加糖，如果去咖啡店别给我推荐甜的。",
    "帮我把这个月的固定支出整理一下，房租 4500、水电大概 300。",
    "我想开始每周跑三次步，每次 30 分钟，帮我排个容易坚持的计划。",
    "我女儿今年 6 岁，喜欢画画，周末有什么适合的亲子活动？",
    "最近工作压力有点大，有没有什么快速放松的方法？",
    "帮我记住：我的车是白色的，车牌尾号 8，限行日提醒我。",
    "我想学做几道快手菜，最好 20 分钟内能搞定，工作日晚上吃。",
    "下个月我打算把家里的旧沙发换掉，预算 3000，有什么选购要点？",
    "我经常忘记喝水，能不能每天下午提醒我一次？",
    "帮我看看最近有什么值得看的科幻电影，我偏好硬科幻。",
    "我妈妈血压有点高，平时饮食上要注意什么？",
    "我准备考一个项目管理证书，每天能抽 1 小时学习，帮我排个 3 个月计划。",
    "周末想和朋友去露营，需要准备哪些基础装备？",
    "我平时用 Mac，办公软件主要是飞书和 Notion。",
    "帮我想三个适合周五晚上放松的活动，不要喝酒。",
    "我最近在控制体重，晚饭尽量少碳水，有什么简单搭配？",
    "下周三是我和爱人的结婚纪念日，帮我准备一个不落俗套的安排。",
    "我出差经常住高铁站附近，帮我记住这个偏好。",
    "我想把每天的通勤时间利用起来听点东西，有什么推荐？",
    "家里网络最近总断，帮我排查一下可能的原因。",
    "我想给父母买个扫地机器人，预算 2000，操作要简单。",
    "帮我整理一下这周要做的三件最重要的事。",
    "我比较怕冷，空调一般开 26 度，别建议我开太低。",
    "最近想重新开始写日记，有什么容易坚持的方式？",
    "帮我规划一下国庆假期，不想去人太多的景点。",
]


# 纯个人陈述/记录/计划类消息：不依赖外部信息，避免触发搜索/浏览器工具。
# 用于工具供应商不可用（MCP 410、搜索 403）时仍能走正常对话链路造数据。
PROFILE_MESSAGES = [
    "帮我记一下：我更喜欢安静的咖啡馆，最好有插座。",
    "我平时喝美式不加糖，去咖啡店别推荐甜的。",
    "帮我记住：我的车是白色的，车牌尾号 8，限行日提醒我。",
    "我比较怕冷，夏天空调一般开 26 度。",
    "我出差经常住高铁站附近，帮我记住这个偏好。",
    "我平时用 Mac，办公软件主要是飞书和 Notion。",
    "我女儿今年 6 岁，最喜欢画画。",
    "我妈妈血压有点高，平时饮食上我得多留意。",
    "我最近在控制体重，晚饭尽量少碳水。",
    "我想开始每周跑三次步，每次 30 分钟，帮我排个容易坚持的计划。",
    "我准备考一个项目管理证书，每天能抽 1 小时学习，帮我排个 3 个月计划。",
    "帮我把这个月的固定支出整理一下，房租 4500、水电大概 300。",
    "帮我记住：我每周三晚上有固定的部门需求会。",
    "我习惯周日晚上列下周的待办。",
    "我喜欢硬科幻电影，不太看爱情片。",
    "我最近睡眠不太好，晚上总是醒。",
    "我每天通勤大概 40 分钟，一般听播客。",
    "下个月我打算把家里的旧沙发换掉，预算 3000。",
    "帮我记住：我和爱人的结婚纪念日在下周三。",
    "我不喝酒，应酬时一般喝茶。",
]


def _load_account(email: str):
    from internal.extension.database_extension import db
    from internal.model import Account

    account = db.session.query(Account).filter(Account.email == email).one_or_none()
    if account is None:
        raise SystemExit(f"账号不存在：{email}")
    return account


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--email", required=True, help="测试账号邮箱（必须是已有账号）")
    ap.add_argument("--rounds", type=int, default=20, help="对话轮数上限")
    ap.add_argument(
        "--set",
        choices=["mixed", "profile"],
        default="mixed",
        help="消息集：mixed=多场景（可能触发搜索）；profile=纯个人陈述（不触发外部工具）",
    )
    ap.add_argument("--interval", type=float, default=3.0, help="轮次间隔秒数")
    ap.add_argument("--wait-seconds", type=int, default=60, help="结束后等待记忆写入秒数")
    ap.add_argument("--confirm", action="store_true", help="确认执行（会真实调用模型计费）")
    args = ap.parse_args()

    source = PROFILE_MESSAGES if args.set == "profile" else SCENARIO_MESSAGES
    messages = source[: max(1, int(args.rounds))]
    print(
        f"账号：{args.email}  消息集：{args.set}  轮数：{len(messages)}  间隔：{args.interval}s"
    )
    for index, text in enumerate(messages, 1):
        print(f"  {index:02d}. {text}")
    if not args.confirm:
        print("\n[dry-run] 未执行。确认计费后加 --confirm 重新运行。")
        return

    with app.app_context():
        from app.http.module import injector
        from internal.extension.database_extension import db
        from internal.schema.assistant_agent_schema import AssistantAgentChat
        from internal.service.assistant_agent_service import AssistantAgentService

        service = injector.get(AssistantAgentService)
        account = _load_account(args.email)
        conversation_id = ""

        for index, text in enumerate(messages, 1):
            req = AssistantAgentChat()
            req.query.data = text
            req.conversation_id.data = conversation_id
            req.image_urls.data = []
            req.device_id.data = None
            req.reasoning_effort.data = ""
            req.new_conversation.data = not bool(conversation_id)
            answer = ""
            try:
                for frame in service.chat(
                    req, account, invoke_from="assistant_agent"
                ):
                    if "event: agent_message" in frame and '"answer"' in frame:
                        import json as _json

                        for line in str(frame).splitlines():
                            if line.startswith("data:"):
                                try:
                                    answer = str(
                                        _json.loads(line[5:].strip()).get("answer") or ""
                                    )
                                except Exception:
                                    pass
            except Exception as exc:
                print(f"  [{index:02d}] 失败：{exc}")
                continue

            db.session.expire_all()
            refreshed = _load_account(args.email)
            conversation_id = str(
                getattr(refreshed, "assistant_agent_conversation_id", "") or conversation_id
            )
            print(f"  [{index:02d}] ok  answer={answer[:40]!r}")
            if index < len(messages):
                time.sleep(max(0.0, float(args.interval)))

        if args.wait_seconds > 0:
            print(f"等待 {args.wait_seconds}s 让记忆写入任务完成…")
            time.sleep(args.wait_seconds)
        print("完成。现在运行：")
        print(
            "  python scripts/memory_eval/eval_user_model_predict.py "
            f"--email {args.email} --rounds {len(messages)}"
        )


if __name__ == "__main__":
    main()
