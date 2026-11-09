"""废记忆定向清理（可恢复的软删，不做整库重置）。

背景（2026-11-08 实测）：真实账号评估集里 35 条未命中，其中 8 条来自**同一条**任务配置
记忆（「请帮我规划一个包含知识库检索和定时提醒的AI应用」）、3 条来自同一条偏好记忆。
这类内容不是「用户告诉我的事」，而是任务指令/文档正文/助手元话语，任何自然问法都召不回，
留着只会稀释召回与 Digest。

清理口径（保守，只清三类明确无价值的）：
- ``task_config``：命中 ``EncodingPolicy._TASK_CONFIG_RE``（与写入侧**同一判据**，单一权威）；
- ``doc_content``：文档/制度正文（公司年假、报销流程、操作步骤…）——至少命中 2 个特征词；
- ``meta_discourse``：助手元话语（「好的，已为您…」「以下是…」）——开头命中即算。

安全措施：
- **软删**（走 ``MemoryGovernor.soft_delete_memory``：进回收站、可恢复、有审计日志）；
- 只处理真实账号（排除 ``@synth.local`` 合成语料与 ``@local.invalid`` 手工测试账号）；
- 先 dry-run 输出清单与样本，``--apply`` 才执行；执行结果落 JSON 报告。

用法（容器内）::

    PYTHONPATH=/app/api python scripts/memory_eval/cleanup_noise_memories.py
    PYTHONPATH=/app/api python scripts/memory_eval/cleanup_noise_memories.py --apply
"""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

from app.http.app import app

OUT_DIR = Path("/app/api/tmp/memory_eval")

# 文档/制度正文特征（≥2 个才判定，避免误杀「我在公司做财务」这类正常身份记忆）
_DOC_MARKERS = ("制度", "规定", "流程", "教程", "年假", "报销", "岗位职责", "操作步骤", "申请单", "审批流")
_META_PREFIX = re.compile(r"^(好的|已为您|以下是|根据您|总结[:：]|作为(一个)?AI|明白了)")
_TYPES = ("episode", "diary", "preference", "identity", "habit", "goal")


def _classify(content: str) -> str | None:
    from internal.service.memory.encoding_policy import _TASK_CONFIG_RE

    text = str(content or "").strip()
    if not text:
        return None
    if _TASK_CONFIG_RE.search(text):
        return "task_config"
    if sum(1 for m in _DOC_MARKERS if m in text) >= 2:
        return "doc_content"
    if _META_PREFIX.match(text):
        return "meta_discourse"
    return None


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="真正执行软删（默认只 dry-run）")
    ap.add_argument("--classes", default="task_config,doc_content,meta_discourse")
    ap.add_argument("--limit", type=int, default=0, help="每类最多处理条数（0=不限）")
    ap.add_argument("--out", default=str(OUT_DIR / "cleanup_report.json"))
    args = ap.parse_args()

    wanted = {c.strip() for c in args.classes.split(",") if c.strip()}

    with app.app_context():
        from internal.extension.database_extension import db
        from internal.service.memory.memory_governor import MemoryGovernor
        from sqlalchemy import text

        rows = db.session.execute(
            text(
                """
                SELECT um.id::text AS id,
                       COALESCE(um.embedding_node_id, um.id::text) AS node_id,
                       um.owner_account_id::text AS owner_id,
                       um.memory_type,
                       um.content,
                       a.email
                FROM user_memory um
                JOIN account a ON a.id = um.owner_account_id
                WHERE um.owner_type = 'user'
                  AND um.status = 'active'
                  AND a.email NOT LIKE '%@synth.local'
                  AND a.email NOT LIKE '%@local.invalid'
                  AND um.memory_type = ANY(:types)
                ORDER BY um.created_at DESC
                """
            ),
            {"types": list(_TYPES)},
        ).fetchall()

        buckets: dict[str, list[dict]] = {}
        for row in rows:
            klass = _classify(row.content)
            if klass is None or klass not in wanted:
                continue
            buckets.setdefault(klass, []).append(
                {
                    "id": row.id,
                    "node_id": row.node_id,
                    "owner_id": row.owner_id,
                    "memory_type": row.memory_type,
                    "content": str(row.content)[:120],
                    "email": row.email,
                }
            )

        print(f"candidates scanned: {len(rows)}")
        for klass, items in sorted(buckets.items()):
            print(f"\n[{klass}] {len(items)} 条")
            for item in items[:5]:
                print("  -", item["memory_type"], "|", item["content"][:70].replace("\n", " "))

        if not args.apply:
            Path(args.out).write_text(
                json.dumps(
                    {
                        "applied": False,
                        "scanned": len(rows),
                        "buckets": {k: len(v) for k, v in buckets.items()},
                        "items": buckets,
                    },
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )
            print(f"\ndry-run：未删除任何数据，清单写入 {args.out}（加 --apply 执行）")
            return

        governor = MemoryGovernor(db=db)
        report: dict[str, list] = {}
        ok = fail = 0
        for klass, items in buckets.items():
            selected = items[: args.limit] if args.limit else items
            report[klass] = []
            for item in selected:
                try:
                    done = governor.soft_delete_memory(
                        item["node_id"], item["owner_id"], retention_days=30
                    )
                except Exception as exc:  # 回收站写入失败等
                    done = False
                    item["error"] = str(exc)[:120]
                report[klass].append({**item, "deleted": bool(done)})
                ok += int(bool(done))
                fail += int(not done)
                print(("  ok  " if done else "  fail") , item["memory_type"], item["content"][:50])

        Path(args.out).write_text(
            json.dumps(
                {
                    "applied": True,
                    "scanned": len(rows),
                    "deleted": ok,
                    "failed": fail,
                    "report": report,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        print(f"\n软删完成：成功 {ok}、失败 {fail}；报告 {args.out}")
        print("恢复方式：平台回收站（保留 30 天）")


if __name__ == "__main__":
    main()
