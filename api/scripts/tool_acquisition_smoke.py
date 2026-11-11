"""工具自动进化链路冒烟（可重复、无外部依赖）。

覆盖完整状态机：
  缺工具信号 → 提案（A 档自动通过）→ 启用本地已有工具 → 观察期数据
  → 到期转正 → 淘汰扫描 dry-run → 清理

为什么不用 MCP 目录项做冒烟：安装要出网 + 引入第三方依赖，不适合作为
可重复的回归测试；`enable_existing` 路径同样会走「分级 → 自动审批 → apply
→ 观察期 → 转正」全链路，只是安装动作是「启用已有工具」。

用法（容器内）：
  docker exec llmops-api bash -lc "cd /app/api && PYTHONPATH=/app/api python scripts/tool_acquisition_smoke.py"
  docker exec llmops-api bash -lc "cd /app/api && PYTHONPATH=/app/api python scripts/tool_acquisition_smoke.py --keep"

退出码：0 通过；1 断言失败（打印失败步骤）。
"""

import argparse
import sys
from datetime import UTC, date, datetime, timedelta

from sqlalchemy import func
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.http.app import app as flask_app
from internal.extension.database_extension import db
from internal.model import (
    CapabilityGapEvent,
    SkillPackage,
    ToolAcquisitionProposal,
    ToolUsageDaily,
)
from internal.service.tool_acquisition_service import ToolAcquisitionService
from internal.service.tool_lifecycle_service import ToolLifecycleService

SMOKE_PREFIX = "smoke:"
SMOKE_RUNTIME = "smoke"


def _utcnow_naive() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _cleanup() -> dict:
    """定向清理本脚本上次留下的数据（不碰任何非 smoke 数据）。

    按 `evidence.marker` 而不是 `gap_key` 前缀：`normalize_gap_key` 会把冒号 /
    下划线替换成空格，前缀匹配不可靠。
    """
    proposals = (
        db.session.query(ToolAcquisitionProposal)
        .filter(ToolAcquisitionProposal.evidence["marker"].astext == SMOKE_RUNTIME)
        .delete(synchronize_session=False)
    )
    gaps = (
        db.session.query(CapabilityGapEvent)
        .filter(CapabilityGapEvent.evidence["marker"].astext == SMOKE_RUNTIME)
        .delete(synchronize_session=False)
    )
    usage = (
        db.session.query(ToolUsageDaily)
        .filter(ToolUsageDaily.runtime_name == SMOKE_RUNTIME)
        .delete(synchronize_session=False)
    )
    db.session.commit()
    return {"proposals": int(proposals or 0), "gaps": int(gaps or 0), "usage": int(usage or 0)}


def _pick_skill() -> SkillPackage:
    """选一个 prompt 型技能（无需部署，启用即可用）。"""
    row = (
        db.session.query(SkillPackage)
        .filter(SkillPackage.executor_type == "prompt")
        .order_by(SkillPackage.created_at.asc())
        .first()
    )
    if row is None:
        raise RuntimeError("没有可用的 prompt 型技能，无法运行冒烟")
    return row


def _write_usage(tool_id: str) -> None:
    """造一天真实形态的统计（9/10 成功、平均 120ms），供观察期判定读取。"""
    values = {
        "tool_id": tool_id,
        "source_type": "skill",
        "tool_name": tool_id.rsplit(":", 1)[-1],
        "runtime_name": SMOKE_RUNTIME,
        "stat_date": date.today(),
        "call_count": 10,
        "success_count": 9,
        "failure_count": 1,
        "blocked_count": 0,
        "avg_latency_ms": 120,
        "max_latency_ms": 300,
        "distinct_accounts": 1,
        "last_called_at": _utcnow_naive(),
    }
    statement = pg_insert(ToolUsageDaily).values(**values)
    statement = statement.on_conflict_do_update(
        constraint="uq_tool_usage_daily_tool_date",
        set_={
            "call_count": statement.excluded.call_count,
            "success_count": statement.excluded.success_count,
            "failure_count": statement.excluded.failure_count,
            "avg_latency_ms": statement.excluded.avg_latency_ms,
            "runtime_name": statement.excluded.runtime_name,
            "last_called_at": statement.excluded.last_called_at,
        },
    )
    db.session.execute(statement)
    db.session.commit()


def _assert(condition: bool, step: str, detail: str = "") -> None:
    if not condition:
        raise AssertionError(f"[{step}] {detail or '断言失败'}")


def run() -> dict:
    steps: dict = {}
    service = ToolAcquisitionService()

    cleanup = _cleanup()
    steps["cleanup_before"] = cleanup

    skill = _pick_skill()
    original_enabled = bool(skill.enabled)
    original_tool_id = f"skill:{skill.id}"
    steps["skill"] = {"id": str(skill.id), "name": skill.name, "original_enabled": original_enabled}

    try:
        # 1) 制造「本地已有但不可用」的缺口前提
        skill.enabled = False
        db.session.commit()

        # 2) 缺工具信号落库
        gap = service.record_gap(
            capability_descriptor=skill.name,
            source="smoke_test",
            reason="冒烟：模拟 request_more_tools 未命中",
            evidence={"marker": SMOKE_RUNTIME},
        )
        _assert(gap is not None, "record_gap", "缺口事件未写入")
        steps["gap_event"] = {"id": str(gap.id), "gap_key": gap.gap_key}

        # 3) 生成提案：关键词命中本地已禁用技能 → enable_existing → A 档自动通过并 apply
        proposal = service.create_proposal(
            gap_key=f"{SMOKE_PREFIX}{skill.name}",
            gap_descriptor=skill.name,
            evidence={"marker": SMOKE_RUNTIME},
        )
        _assert(proposal.get("status") == "applied", "auto_apply", f"实际状态 {proposal.get('status')}：{proposal.get('review_comment')}")
        _assert(proposal.get("approval_tier") == "A", "tier_a", f"实际档位 {proposal.get('approval_tier')}")
        _assert(proposal.get("recommended_action") == "enable_existing", "candidate_local", f"实际动作 {proposal.get('recommended_action')}")
        steps["proposal"] = {
            "id": proposal["id"],
            "tier": proposal["approval_tier"],
            "status": proposal["status"],
            "installed_tool_id": proposal.get("installed_tool_id"),
        }

        # 4) 安装效果：技能已恢复启用 + 安装标识已回填（观察期的前提）
        db.session.refresh(skill)
        _assert(bool(skill.enabled) is True, "install_enabled", "技能未被启用")
        _assert(
            proposal.get("installed_tool_id") == original_tool_id,
            "install_tool_id",
            f"installed_tool_id={proposal.get('installed_tool_id')}",
        )

        # 5) 观察期：造 10 次调用 9 次成功 → 到期应转正
        _write_usage(original_tool_id)
        row = (
            db.session.query(ToolAcquisitionProposal)
            .filter(ToolAcquisitionProposal.id == proposal["id"])
            .one()
        )
        _assert(row.observation_until is not None, "observation_window", "A 档没有观察期")
        row.observation_until = _utcnow_naive() - timedelta(minutes=1)
        db.session.commit()

        finalized = service.finalize_observations()
        _assert(
            proposal["id"] in finalized["promoted"],
            "finalize_promoted",
            f"实际 promoted={finalized['promoted']} rolled_back={finalized['rolled_back']}",
        )
        steps["finalize"] = finalized

        # 6) 淘汰扫描：dry-run 必须不落库、且能跑完三层
        sweep = ToolLifecycleService().sweep(dry_run=True)
        _assert(sweep.get("dry_run") is True, "sweep_dry_run", "dry-run 标记缺失")
        for key in ("catalog_stale", "instances_disabled", "usage_warned", "usage_retired", "success_rate_flagged"):
            _assert(key in sweep, "sweep_shape", f"缺少 {key}")
        steps["sweep_dry_run"] = sweep

        steps["result"] = "PASS"
        return steps
    finally:
        # 恢复技能原状态（测试不得改变生产可用性）
        try:
            db.session.refresh(skill)
            skill.enabled = original_enabled
            db.session.commit()
        except Exception:
            db.session.rollback()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="工具自动进化链路冒烟")
    parser.add_argument("--keep", action="store_true", help="保留本次测试数据（排查用）")
    args = parser.parse_args(argv)

    with flask_app.app_context():
        try:
            steps = run()
        except AssertionError as exc:
            print(f"FAIL {exc}")
            return 1
        except Exception as exc:  # noqa: BLE001
            print(f"ERROR {type(exc).__name__}: {exc}")
            return 1
        finally:
            if not args.keep:
                print(f"cleanup_after={_cleanup()}")
        print("STEPS", steps)
        print("SMOKE PASS")
        return 0


if __name__ == "__main__":
    sys.exit(main())
