"""一次性回填：把会话英文/中文哨兵名替换为用户首条消息的结构化标题。

## 背景（2026-11-19 用户反馈）

后端创建会话时写入 ``name="New Conversation"``，正常路径要在**首轮流收尾**才由
LLM 生成标题；流中断/失败/模型超时都会留下哨兵名。实测库里 183 条会话中 104 条
仍是哨兵（103 条 ``New Conversation`` + 1 条 ``新的会话``），列表里显示成
「未命名会话/新对话」，用户口头指代（「上次那个春天短文」）也无法命中标题。

命名侧已改为两级：**首条消息结构化标题**（不依赖模型，chat 入口立即写）
→ **LLM 语义标题**（流收尾覆盖）。本脚本按同一纯函数回填历史数据：
取每个会话**第一条用户消息**（``Message.query`` 非空、按 created_at 升序），
清洗截断后写回 ``conversation.name``。

## 判据与安全

- 只处理 ``name in ('', 'New Conversation', '新的会话')`` 且未删除的会话；
- 无用户消息（纯系统/空会话）跳过，不写空标题；
- 不动已有真实标题；不调用 LLM、不产生计费；
- 默认 dry-run，``--apply`` 才落库。

用法（容器内）::

    PYTHONPATH=/app/api python scripts/backfill_conversation_titles.py           # dry-run
    PYTHONPATH=/app/api python scripts/backfill_conversation_titles.py --apply   # 执行
"""

from __future__ import annotations

import argparse

from sqlalchemy import asc

from app.http.app import app
from internal.extension.database_extension import db
from internal.model import Conversation, Message
from internal.service.conversation_service import (
    CONVERSATION_NAME_SENTINELS,
    build_structured_conversation_title,
)


def _first_user_query(conversation_id) -> str:
    row = (
        db.session.query(Message.query)
        .filter(
            Message.conversation_id == conversation_id,
            Message.query != "",
            ~Message.is_deleted,
            Message.invoke_from != "sub_agent",
        )
        .order_by(asc(Message.created_at))
        .first()
    )
    if row is None:
        return ""
    return str(row[0] or "")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="真正写库（默认 dry-run）")
    parser.add_argument("--limit", type=int, default=0, help="最多处理多少条（0=全部）")
    args = parser.parse_args()

    with app.app_context():
        query = (
            db.session.query(Conversation)
            .filter(
                ~Conversation.is_deleted,
                Conversation.name.in_(sorted(CONVERSATION_NAME_SENTINELS)),
            )
            .order_by(asc(Conversation.created_at))
        )
        if args.limit > 0:
            query = query.limit(args.limit)
        conversations = query.all()

        planned: list[tuple[object, str, str]] = []
        skipped = 0
        for conversation in conversations:
            first_query = _first_user_query(conversation.id)
            title = build_structured_conversation_title(first_query)
            if not title:
                skipped += 1
                continue
            planned.append((conversation, str(conversation.name or ""), title))

        for conversation, old_name, title in planned[:10]:
            print(f"  {str(conversation.id)[:8]} {old_name!r} -> {title!r}")
        if len(planned) > 10:
            print(f"  ... 其余 {len(planned) - 10} 条省略")

        print(
            f"\n候选 {len(conversations)} 条：可回填 {len(planned)}，"
            f"无用户消息跳过 {skipped}"
        )

        if not args.apply:
            print("dry-run：未写库（加 --apply 执行）")
            return

        for conversation, _old_name, title in planned:
            conversation.name = title
        db.session.commit()
        print(f"已回填 {len(planned)} 条会话标题")


if __name__ == "__main__":
    main()
