"""技能能力指纹批量回填（2026-12-03）。

## 用途

把 156 个技能包的技术手册（skill.md）翻译成**用户视角的能力指纹**，
供工具选择器做语义召回。解决用户反馈的问题：

> 「本质就是在和用户玩打地鼠的游戏，用户换个词汇但是意思相同就无法命中了，
>  这在中文语义中尤为严重」

## 用法

```bash
# 预览前 10 个（不落库）——上线前核对质量用这个
python api/scripts/skill_fingerprint_bootstrap.py --dry-run --limit 10

# 全量回填（跳过已有指纹的）
python api/scripts/skill_fingerprint_bootstrap.py

# 强制重跑全部（手册更新后）
python api/scripts/skill_fingerprint_bootstrap.py --force

# 只跑指定的几个
python api/scripts/skill_fingerprint_bootstrap.py --only notion,p5js
```

## 设计

- **幂等**：默认跳过已有指纹的技能（`--force` 才重跑）
- **失败不阻断**：单个失败只统计，最后汇总（退出码仅在「全部失败」时非 0）
- **可中断**：每完成一个立即落库，中断后重跑会跳过已完成的
"""

from __future__ import annotations

import argparse
import logging
import sys

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("skill_fingerprint_bootstrap")


def main() -> int:
    parser = argparse.ArgumentParser(description="技能能力指纹批量回填")
    parser.add_argument(
        "--dry-run", action="store_true", help="只生成不落库（核对质量用）"
    )
    parser.add_argument("--force", action="store_true", help="已有指纹也重跑")
    parser.add_argument(
        "--limit", type=int, default=0, help="最多处理多少个（0=全部）"
    )
    parser.add_argument(
        "--only", default="", help="只处理这些 source_key（逗号分隔）"
    )
    args = parser.parse_args()

    from app.http.app import app

    with app.app_context():
        from internal.extension.database_extension import db
        from internal.model import SkillPackage
        from internal.service.skill_fingerprint_service import (
            SkillFingerprintService,
        )

        query = db.session.query(SkillPackage).filter(SkillPackage.enabled.is_(True))
        only_keys = [key.strip() for key in args.only.split(",") if key.strip()]
        if only_keys:
            query = query.filter(SkillPackage.source_key.in_(only_keys))
        rows = query.order_by(SkillPackage.source_key.asc()).all()

        if args.limit and args.limit > 0:
            rows = rows[: args.limit]

        # **先把 ORM 对象拍平成普通 dict**：LLM 单次调用 10-60 秒，期间 SQLAlchemy
        # 会话会过期，循环里再访问 `package.source_key` 直接 DetachedInstanceError
        # （2026-12-03 实测：第 2 个技能就崩）。
        packages = [
            {
                "id": row.id,
                "source_key": str(row.source_key or row.name or ""),
                "has_fingerprint": bool(getattr(row, "fingerprint", None)),
            }
            for row in rows
        ]

        total = len(packages)
        if total == 0:
            print("[bootstrap] 没有匹配的技能包（检查 --only / 启用状态）", flush=True)
            return 0

        # 用 print 而不是 logger：app 初始化会重配 logging，脚本级 INFO 会被吞掉
        # （实测：basicConfig 之后再 import app，进度日志全部不可见）。
        print(
            f"[bootstrap] 开始处理 {total} 个技能包"
            f"（dry_run={args.dry_run} force={args.force}）",
            flush=True,
        )

        service = SkillFingerprintService()
        ok_count = 0
        skip_count = 0
        fail_details: list[tuple[str, str]] = []

        for index, item in enumerate(packages, start=1):
            source_key = item["source_key"]
            if item["has_fingerprint"] and not args.force:
                skip_count += 1
                continue

            result = service.backfill_package(
                item["id"], force=args.force, dry_run=args.dry_run
            )
            if result.ok:
                ok_count += 1
                cap_count = (
                    len(result.fingerprint.capabilities or [])
                    if result.fingerprint
                    else 0
                )
                required = (
                    (result.fingerprint.required_capabilities or [])
                    if result.fingerprint
                    else []
                )
                print(
                    f"[{index}/{total}] {source_key} OK cap={cap_count} req={required}",
                    flush=True,
                )
            else:
                fail_details.append((source_key, result.error))
                print(
                    f"[{index}/{total}] {source_key} FAIL {result.error}",
                    flush=True,
                )

        print("=" * 60, flush=True)
        print(
            f"[bootstrap] 完成：成功 {ok_count} / 跳过 {skip_count} / "
            f"失败 {len(fail_details)}（总计 {total}）",
            flush=True,
        )
        if fail_details:
            print("[bootstrap] 失败明细：", flush=True)
            for key, error in fail_details:
                print(f"  - {key}: {error}", flush=True)

        # 只有「全失败」才算脚本失败（个别技能手册本身为空属预期）
        return 1 if (ok_count == 0 and fail_details) else 0


if __name__ == "__main__":
    sys.exit(main())
