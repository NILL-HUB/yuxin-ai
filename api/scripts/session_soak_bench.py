#!/usr/bin/env python3
"""单会话 soak 压测：验证「长期只用一个会话」时上下文与查询不随轮数增长。

只压测上下文治理与查询退化，不调用真实摘要模型（默认用确定性替身）：

- 每轮插入一条 Message，并在轮后调用 ``maybe_close_after_turn``（走 admin 配置触发）；
- 每 N 轮采样 ``context_text`` 的字符/token 估算、段数、边界后消息数；
- 采样会话算力汇总耗时（长会话先崩接口之一）。

用法（容器内，开发/本地库）：
  docker exec -it llmops-api sh -c "cd /app/api && python scripts/session_soak_bench.py --turns 1000"

默认在结束时删除本次合成的会话/消息/段；--keep 保留用于排查。
"""
from __future__ import annotations

import argparse
import json
import random
import statistics
import sys
import time
from pathlib import Path
from uuid import UUID

API_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(API_ROOT))


def _load_runtime():
    from pkg.env_loader import load_project_env

    load_project_env()
    from app.http.app import app
    from internal.extension.database_extension import db

    return app, db


def _fake_summary(previous_summary: str, messages: list) -> str:
    """确定性摘要替身：不调 LLM，但保留可检索关键词与有界长度。"""
    parts = [previous_summary] if previous_summary else []
    for message in messages:
        query = str(getattr(message, "query", "") or "")[:24]
        answer = str(getattr(message, "answer", "") or "")[:24]
        parts.append(f"{query}→{answer}")
    return "；".join(parts)[-1600:]


def _percentile(values: list[float], ratio: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = min(int(len(ordered) * ratio), len(ordered) - 1)
    return ordered[index]


def run(args) -> int:
    random.seed(args.seed)
    app, db = _load_runtime()

    from internal.model import Account, Conversation, ConversationSegment, Message
    from internal.service.assistant_agent_resolver import resolve_assistant_agent_app_id
    from internal.service.context_segment_service import ContextSegmentService
    from internal.service.conversation_service import ConversationService

    with app.app_context():
        account = (
            db.session.query(Account).filter(Account.id == UUID(args.account_id)).first()
            if args.account_id
            else db.session.query(Account).first()
        )
        if account is None:
            print("找不到可用账号；请用 --account-id 指定", file=sys.stderr)
            return 2

        app_id = resolve_assistant_agent_app_id(db)
        conversation = Conversation(
            app_id=app_id,
            name=f"SOAK-{int(time.time())}",
            invoke_from="assistant_agent",
            created_by=account.id,
        )
        db.session.add(conversation)
        db.session.commit()
        conversation_id = conversation.id
        print(f"soak conversation={conversation_id} turns={args.turns} account={account.id}")

        segment_service = ContextSegmentService(db=db)
        if not args.with_llm:
            segment_service._summarize_batch = (  # type: ignore[assignment]
                lambda previous, messages, **_kw: _fake_summary(previous, messages)
            )
            segment_service._extract_facts = (  # type: ignore[assignment]
                lambda messages, **_kw: [
                    {"key": "压测事实", "value": f"{len(messages)} 条消息"}
                ]
            )

        conversation_service = ConversationService(db=db)
        samples: list[dict] = []
        credits_ms: list[float] = []
        closed_messages = 0
        started = time.perf_counter()

        for turn in range(1, args.turns + 1):
            query = f"第{turn}轮：请处理事项" + "问" * random.randint(10, 120)
            answer = f"第{turn}轮回答：已完成" + "答" * random.randint(20, 260)
            db.session.add(
                Message(
                    app_id=app_id,
                    conversation_id=conversation_id,
                    invoke_from="assistant_agent",
                    created_by=account.id,
                    query=query,
                    answer=answer,
                    status="normal",
                )
            )
            db.session.commit()
            conversation_service.bump_message_seq(conversation_id)
            # 走真实触发路径（admin 配置：默认 60 条 / 8000 token / 24h）
            close_result = segment_service.maybe_close_after_turn(
                conversation_id, account_id=account.id
            )
            if close_result:
                closed_messages += int(close_result.get("summarized_messages") or 0)

            if turn % args.sample_every == 0 or turn == args.turns:
                t0 = time.perf_counter()
                context = segment_service.context_text(
                    conversation_id, query=f"第{turn}轮：请处理事项"
                )
                context_ms = (time.perf_counter() - t0) * 1000
                recent_count = max(turn - closed_messages, 0)
                segment_count = (
                    db.session.query(ConversationSegment)
                    .filter(ConversationSegment.conversation_id == conversation_id)
                    .count()
                )
                t1 = time.perf_counter()
                conversation_service.summarize_conversation_credits(
                    conversation_id, account
                )
                credits_ms.append((time.perf_counter() - t1) * 1000)
                samples.append(
                    {
                        "turn": turn,
                        "segments": segment_count,
                        "recent_messages": recent_count,
                        "context_chars": len(context),
                        "context_tokens_est": max(len(context) // 3, 0),
                        "context_ms": round(context_ms, 2),
                        "credits_ms": round(credits_ms[-1], 2),
                    }
                )
                print(
                    f"turn={turn} segments={segment_count} recent={recent_count} "
                    f"ctx_chars={len(context)} ctx_ms={context_ms:.1f} credits_ms={credits_ms[-1]:.1f}"
                )

        elapsed = time.perf_counter() - started
        summary = {
            "conversation_id": str(conversation_id),
            "turns": args.turns,
            "elapsed_seconds": round(elapsed, 2),
            "samples": samples,
            "context_chars_first_nonzero": next(
                (item["context_chars"] for item in samples if item["context_chars"]), 0
            ),
            "context_chars_last": samples[-1]["context_chars"] if samples else 0,
            "context_chars_growth_ratio": round(
                (
                    samples[-1]["context_chars"]
                    / next(
                        (
                            item["context_chars"]
                            for item in samples
                            if item["context_chars"]
                        ),
                        1,
                    )
                ),
                3,
            )
            if samples
            else 0,
            "credits_ms_p50": round(_percentile(credits_ms, 0.5), 2),
            "credits_ms_p95": round(_percentile(credits_ms, 0.95), 2),
            "segments_total": samples[-1]["segments"] if samples else 0,
        }
        print(json.dumps(summary, ensure_ascii=False, indent=2))

        if not args.keep:
            # conversation_segment 没有外键级联（既有缺口），必须显式清理。
            db.session.query(ConversationSegment).filter(
                ConversationSegment.conversation_id == conversation_id
            ).delete(synchronize_session=False)
            db.session.query(Message).filter(
                Message.conversation_id == conversation_id
            ).delete(synchronize_session=False)
            db.session.query(Conversation).filter(
                Conversation.id == conversation_id
            ).delete(synchronize_session=False)
            db.session.commit()
            print("合成数据已清理（--keep 可保留）")
        else:
            print("已保留合成数据（--keep）")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="单会话 soak 压测")
    parser.add_argument("--turns", type=int, default=1000, help="合成轮数（默认 1000）")
    parser.add_argument("--sample-every", type=int, default=100, help="采样间隔（默认 100）")
    parser.add_argument("--account-id", default="", help="指定账号 UUID（默认取第一个账号）")
    parser.add_argument("--seed", type=int, default=42, help="随机种子（默认 42）")
    parser.add_argument(
        "--with-llm", action="store_true", help="使用真实摘要模型（有成本，默认关闭）"
    )
    parser.add_argument("--keep", action="store_true", help="保留合成数据")
    return run(parser.parse_args())


if __name__ == "__main__":
    raise SystemExit(main())
