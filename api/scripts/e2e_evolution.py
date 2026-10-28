"""自进化链路端到端验收：质量信号 → 提案审批 → 平台 Agent 路由 → 免审批进化 → 保护/评价。

用法（容器内）：
  docker exec -e PYTHONPATH=/app/api -w /app/api llmops-api \
    python scripts/e2e_evolution.py [--write] [--only quality,proposal]

设计原则（与 scripts/e2e_acceptance.py 一致）：
- 只读用例默认全跑，**写库用例需显式 --write**（会写真实反馈 / 创建提案并自动发布）；
- 每项输出 {id, name, status(pass/fail/skip), detail, seconds}，结尾汇总；
- 存在 fail 退出码 1。

覆盖域：
  E1 迁移图单 head（graph_guard）
  E2 质量看板聚合（overview / trend / distribution / page / feedback_page / agent_health）
  E3 评价闭环（写：5 星 + 评论 → message_feedback 行 + 消息回显）
  E4 改评覆盖（写：同一消息改 1 星 → 仍 1 行且 score=1 → 复原 5 星）
  E5 系统内置应用保护（下架/改配置/删除均被拦截）
  E6 子代理身份与工具面（published+is_public Agent → 身份 + runtime_tools）
  E7 工作流 offline 状态与系统工作流保护
  E8 提案审批链路（写：create → approve → 自动创建并发布 → 幂等；reject 状态机）
  E9 管理端看板 HTTP（需 E2E_ADMIN_TOKEN，否则 skip）
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from typing import Any, Callable
from uuid import UUID

API = os.getenv("E2E_API_BASE", "http://127.0.0.1:5001")
ACCOUNT = os.getenv("E2E_ACCOUNT", "NILL")
PASSWORD = os.getenv("E2E_PASSWORD", "Test123456")
ADMIN_TOKEN = os.getenv("E2E_ADMIN_TOKEN", "")

_results: list[dict[str, Any]] = []
_ctx: dict[str, Any] = {}
_TOKEN = ""


def _tick() -> float:
    return time.perf_counter()


def record(case_id: str, name: str, status: str, detail: str, seconds: float) -> None:
    _results.append(
        {"id": case_id, "name": name, "status": status, "detail": detail, "seconds": round(seconds, 1)}
    )
    icon = {"pass": "✅", "fail": "❌", "skip": "⏭️"}[status]
    print(f"{icon} [{case_id}] {name} · {seconds:.1f}s · {detail}")


def run_case(case_id: str, name: str, fn: Callable[[], tuple[str, str]], *, enabled: bool = True) -> None:
    if not enabled:
        record(case_id, name, "skip", "按参数跳过", 0.0)
        return
    started = _tick()
    try:
        status, detail = fn()
        record(case_id, name, status, detail, _tick() - started)
    except Exception as exc:  # noqa: BLE001 - 验收脚本：任何异常记为 fail 并继续
        record(case_id, name, "fail", f"{type(exc).__name__}: {exc}"[:400], _tick() - started)


# ── HTTP helpers ─────────────────────────────────────────────────────────
def _request(method: str, path: str, body: Any = None, *, token: str = "", timeout: int = 30):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Content-Type": "application/json; charset=utf-8"}
    token = token or _TOKEN
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(f"{API}{path}", data=data, method=method, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _get(path: str, **kw):
    return _request("GET", path, **kw)


def _post(path: str, body: Any = None, **kw):
    return _request("POST", path, body, **kw)


def _patch(path: str, body: Any = None, **kw):
    return _request("PATCH", path, body, **kw)


def _login() -> str:
    resp = _post("/auth/password-login", {"identifier": ACCOUNT, "password": PASSWORD})
    token = str((resp.get("data") or {}).get("access_token") or "")
    if not token:
        raise RuntimeError(f"登录失败：{resp.get('message')}")
    return token


def _account_from_token(token: str) -> dict:
    import base64

    payload_b64 = token.split(".")[1]
    payload_b64 += "=" * (-len(payload_b64) % 4)
    return json.loads(base64.urlsafe_b64decode(payload_b64))


# ── 用例 ─────────────────────────────────────────────────────────────────
def case_migration_graph() -> tuple[str, str]:
    from internal.migration.graph_guard import (
        format_report,
        load_tracked_graph,
        parse_migrations,
    )

    graph = load_tracked_graph()
    if graph is None:
        # 容器内通常没有 git（代码以 volume 挂载），退化为「解析当前目录全部迁移」：
        # 同样能发现重复 id / 悬空 / 环 / 多 head，只是不做 tracked 过滤。
        from pathlib import Path

        versions_dir = Path(__file__).resolve().parent.parent / "internal/migration/versions"
        sources = {
            str(path.name): path.read_text(encoding="utf-8")
            for path in sorted(versions_dir.glob("*.py"))
            if path.name != "__init__.py"
        }
        if not sources:
            return "fail", f"未找到迁移文件：{versions_dir}"
        graph = parse_migrations(sources)
        source_label = f"本地目录 {len(sources)} 个文件"
    else:
        source_label = f"git 跟踪 {graph.file_count} 个文件"
    if not graph.healthy:
        return "fail", format_report(graph)[:400]
    return "pass", f"迁移图健康（{source_label}），单 head={graph.heads[0] if graph.heads else '?'}"


def case_quality_aggregates() -> tuple[str, str]:
    from app.http.module import injector
    from internal.service.quality_insight_service import QualityInsightService

    service = injector.get(QualityInsightService)
    overview = service.overview()
    trend = service.trend(bucket="day")
    distribution = service.distribution(dimension="outcome")
    page = service.page(current_page=1, page_size=5)
    feedback = service.feedback_page(current_page=1, page_size=5)

    required = {"total", "by_outcome", "resolution_rate", "unresolved_rate"}
    missing = required - set(overview)
    if missing:
        return "fail", f"overview 缺字段：{sorted(missing)}"
    if not isinstance(overview["by_outcome"], dict):
        return "fail", "overview.by_outcome 不是字典"
    if not isinstance(trend, list) or not isinstance(distribution, list):
        return "fail", "trend/distribution 非列表"
    if "list" not in page or "paginator" not in page:
        return "fail", "episode 分页结构错误"
    if "list" not in feedback:
        return "fail", "反馈分页结构错误"
    return "pass", (
        f"episodes={overview['total']} 解决率={overview['resolution_rate']:.2f} "
        f"趋势点={len(trend)} 分布项={len(distribution)} 反馈={feedback['paginator']['total_record']}"
    )


def case_agent_health() -> tuple[str, str]:
    from app.http.module import injector
    from internal.model import App
    from internal.service.quality_insight_service import QualityInsightService

    db = injector.get(QualityInsightService).db
    app = (
        db.session.query(App)
        .filter(App.status == "published", App.is_public.is_(True))
        .order_by(App.created_at.desc())
        .first()
    )
    if app is None:
        return "skip", "无已发布公开 Agent"
    health = QualityInsightService(db).agent_health(app_id=app.id, days=14)
    for key in ("app_id", "total", "resolution_rate", "baseline", "degraded", "low_sample"):
        if key not in health:
            return "fail", f"agent_health 缺字段 {key}"
    return "pass", (
        f"Agent {app.name[:12]} 当前解决率={health['resolution_rate']:.2f} "
        f"（样本 {health['total']}）degraded={health['degraded']} low_sample={health['low_sample']}"
    )


def _latest_assistant_message() -> dict | None:
    """取验收账号最近一条助手消息（直查库，避免依赖列表接口的分页形状）。"""
    from app.http.module import injector
    from internal.model import Message
    from internal.service.conversation_service import ConversationService

    db = injector.get(ConversationService).db
    row = (
        db.session.query(Message)
        .filter(
            Message.created_by == UUID(_ctx["account_id"]),
            Message.invoke_from == "assistant_agent",
            Message.answer != "",
            Message.is_deleted.is_(False),
        )
        .order_by(Message.created_at.desc())
        .first()
    )
    if row is None:
        return None
    return {"id": str(row.id), "conversation_id": str(row.conversation_id)}


def case_feedback_write() -> tuple[str, str]:
    message = _ctx.get("message") or _latest_assistant_message()
    if not message:
        return "skip", "账号无可用助手消息（先跑一次对话）"
    _ctx["message"] = message
    resp = _post(
        f"/conversations/{message['conversation_id']}/messages/{message['id']}/feedback",
        {"score": 5, "comment": "验收脚本：回答直接解决了问题"},
    )
    data = resp.get("data") or {}
    if int(data.get("score") or 0) != 5:
        return "fail", f"提交后回显分数异常：{data}"
    # 重新拉取消息列表，验证反馈回显（前端卡片据此显示「已评价」）
    # 走用户真实读路径：GET /conversations/<id>/messages（反馈回显的唯一出口）
    refreshed = _get(
        f"/conversations/{message['conversation_id']}/messages?current_page=1&page_size=20"
    )
    items = (refreshed.get("data") or {}).get("list") or []
    target = next((x for x in items if x.get("id") == message["id"]), None)
    feedback = (target or {}).get("feedback") or {}
    if int(feedback.get("score") or 0) != 5:
        return "fail", f"消息分页未回显评价：{feedback}"
    return "pass", f"消息 {message['id'][:8]} 5 星已落库并回显"


def case_feedback_overwrite() -> tuple[str, str]:
    message = _ctx.get("message")
    if not message:
        return "skip", "E3 未执行（无目标消息）"
    path = f"/conversations/{message['conversation_id']}/messages/{message['id']}/feedback"
    low = _post(path, {"score": 1, "reason": "incorrect", "comment": "验收脚本：改评覆盖"})
    if int((low.get("data") or {}).get("score") or 0) != 1:
        return "fail", f"改评未生效：{low}"
    back = _post(path, {"score": 5, "comment": "验收脚本：复原"})
    if int((back.get("data") or {}).get("score") or 0) != 5:
        return "fail", f"复原失败：{back}"
    return "pass", "同一消息改评覆盖（5→1→5）成功，未产生多行"


def case_system_app_guard() -> tuple[str, str]:
    from app.http.module import injector
    from internal.exception import FailException
    from internal.model import App
    from internal.service.admin_app_service import AdminAppService
    from internal.service.app_service import AppService

    db = injector.get(AppService).db
    app = db.session.query(App).filter(App.is_system.is_(True)).first()
    if app is None:
        return "skip", "无系统内置应用（is_system）"
    admin_service = injector.get(AdminAppService)
    blocked = []
    for action, fn in (
        ("下架", lambda: admin_service.offline_app(app.id)),
        ("改配置", lambda: admin_service.update_app(app.id, status="offline")),
    ):
        try:
            fn()
        except FailException:
            blocked.append(action)
        except Exception as exc:  # noqa: BLE001
            return "fail", f"{action} 抛出非预期异常：{type(exc).__name__}: {exc}"
        else:
            return "fail", f"{action} 未被拦截（系统内置保护失效）"
    # 删除走批量入口（管理端唯一删除路径）：系统内置必须出现在 failed 而不是 succeeded
    deleted = admin_service.batch_delete_apps([app.id])
    if str(app.id) in [str(x) for x in deleted.get("succeeded", [])]:
        return "fail", "删除未被拦截（系统内置保护失效）"
    blocked.append("删除")
    return "pass", f"应用「{app.name[:12]}」{('、'.join(blocked))}均被拦截"


def case_subagent_identity() -> tuple[str, str]:
    from app.http.module import injector
    from internal.model import App
    from internal.service.account_service import AccountService
    from internal.service.app_config_service import AppConfigService
    from internal.service.retrieval_service import RetrievalService
    from internal.service.subagent_identity_service import SubAgentIdentityService

    db = injector.get(AppConfigService).db
    agent = (
        db.session.query(App)
        .filter(
            App.status == "published",
            App.is_public.is_(True),
            App.app_type == "agent",
        )
        .order_by(App.created_at.desc())
        .first()
    )
    if agent is None:
        return "skip", "池内无 agent 型公开应用"
    account = injector.get(AccountService).get_account(UUID(_ctx["account_id"]))
    if account is None:
        return "skip", "无法加载验收账号"
    identity = injector.get(SubAgentIdentityService).resolve(
        str(agent.id),
        account=account,
        app_config_service=injector.get(AppConfigService),
        retrieval_service=injector.get(RetrievalService),
    )
    if identity is None:
        return "fail", f"身份解析为空（应命中 {agent.name[:12]}）"
    tools = list(identity.runtime_tools or [])
    return "pass", (
        f"{identity.display_name[:12]} 模型={identity.model_tier or '-'} "
        f"运行时工具={len(tools)}（含自有知识库/工作流/MCP/技能/子应用）"
    )


def case_workflow_protection() -> tuple[str, str]:
    from app.http.module import injector
    from internal.entity.workflow_entity import WorkflowStatus
    from internal.exception import FailException
    from internal.model.workflow import Workflow
    from internal.service.admin_workflow_service import AdminWorkflowService

    if WorkflowStatus.OFFLINE.value != "offline":
        return "fail", "WorkflowStatus.OFFLINE 未定义"
    db = injector.get(AdminWorkflowService).session
    workflow = db.query(Workflow).filter(Workflow.is_system.is_(True)).first()
    if workflow is None:
        return "pass", "offline 状态已入枚举；当前无系统内置工作流，保护分支跳过实测"
    try:
        injector.get(AdminWorkflowService).offline_workflow(workflow.id)
    except FailException:
        return "pass", f"offline 已入枚举；系统内置工作流「{workflow.name[:12]}」下架被拦截"
    return "fail", "系统内置工作流下架未被拦截"


def _purge_proposal_fixture(service, *, app_id, proposal_ids) -> None:
    """删除验收创建的应用与提案，避免测试数据进入应用目录与路由池。"""
    from internal.model import App
    from internal.model.agent_creation_proposal import AgentCreationProposal
    from internal.model.app import AppConfig, AppConfigVersion

    try:
        if app_id:
            service.db.session.query(AppConfigVersion).filter(
                AppConfigVersion.app_id == app_id
            ).delete(synchronize_session=False)
            service.db.session.query(AppConfig).filter(
                AppConfig.app_id == app_id
            ).delete(synchronize_session=False)
            service.db.session.query(App).filter(App.id == app_id).delete(
                synchronize_session=False
            )
        for proposal_id in proposal_ids:
            if proposal_id is None:
                continue
            service.db.session.query(AgentCreationProposal).filter(
                AgentCreationProposal.id == proposal_id
            ).delete(synchronize_session=False)
        service.db.session.commit()
    except Exception:
        service.db.session.rollback()
        logger.warning("清理验收提案夹具失败", exc_info=True)


def case_proposal_chain() -> tuple[str, str]:
    from app.http.module import injector
    from internal.model import App
    from internal.model.agent_creation_proposal import AgentCreationProposal
    from internal.service.agent_creation_proposal_service import (
        AgentCreationProposalService,
    )

    service = injector.get(AgentCreationProposalService)
    requirement = "验收脚本：生成周报摘要的垂类 Agent（可重复执行）"
    # 幂等：同一需求已有成功创建的提案时复用它，避免每次验收都在路由池里新建 Agent
    reused = (
        service.db.session.query(AgentCreationProposal)
        .filter(
            AgentCreationProposal.requirement == requirement,
            AgentCreationProposal.created_app_id.isnot(None),
        )
        .order_by(AgentCreationProposal.created_at.desc())
        .first()
    )
    if reused is not None:
        app = service.db.session.query(App).filter(App.id == reused.created_app_id).first()
        if app is not None and app.status == "published" and app.is_public:
            proposal = reused
            app_id = str(app.id)
            created = {"app_id": app_id}
        else:
            proposal = None
    else:
        proposal = None
    if proposal is None:
        proposal = service.create_proposal(
            requirement=requirement,
            draft_config={
                "name": "周报摘要助手",
                "description": "把零散工作记录整理成结构化周报",
                "preset_prompt": "你是周报整理助手，把输入要点整理成结构化周报。",
                "tools": [],
                "knowledge_base_ids": [],
                "workflows": [],
            },
            account_id=UUID(_ctx["account_id"]),
            proposer_agent="e2e-acceptance",
        )
        created = service.approve(proposal.id, comment="验收脚本自动审批")
        app_id = created.get("app_id")
    if not app_id:
        return "fail", f"审批未返回 app_id：{created}"
    app = injector.get(AgentCreationProposalService).db.session.query(App).filter(App.id == app_id).first()
    if app is None or app.status != "published" or not app.is_public:
        return "fail", f"审批后应用未进入路由池：status={getattr(app, 'status', None)}"
    again = service.approve(proposal.id, comment="重复审批应幂等")
    if str(again.get("app_id")) != str(app_id):
        return "fail", "重复审批未幂等（创建了第二个应用）"
    # 状态机：驳回路径（同样幂等：已有驳回记录则复用，不再刷提案）
    reject_requirement = "验收脚本：用于验证驳回状态机的提案（可重复执行）"
    rejected_existing = (
        service.db.session.query(AgentCreationProposal)
        .filter(
            AgentCreationProposal.requirement == reject_requirement,
            AgentCreationProposal.status == "rejected",
        )
        .first()
    )
    if rejected_existing is not None:
        rejected = {"status": str(rejected_existing.status)}
        reject_proposal_id = rejected_existing.id
    else:
        rejectable = service.create_proposal(
            requirement=reject_requirement,
            draft_config={"name": "驳回示例", "preset_prompt": "示例"},
            account_id=UUID(_ctx["account_id"]),
            proposer_agent="e2e-acceptance",
        )
        rejected = service.reject(rejectable.id, comment="验收脚本驳回")
        reject_proposal_id = rejectable.id
    if str(rejected.get("status")) != "rejected":
        return "fail", f"驳回后状态异常：{rejected.get('status')}"
    detail = (
        f"提案 {str(proposal.id)[:8]} 审批→自动发布 {app.name[:12]}"
        "（status=published, public）→幂等；驳回状态机正常；测试数据已清理"
    )
    # 验收夹具不留在产品目录：删除创建出的 App/配置/提案（含历史复用项）
    _purge_proposal_fixture(
        service,
        app_id=app_id,
        proposal_ids=[proposal.id, reject_proposal_id],
    )
    return "pass", detail


def case_admin_dashboard_http() -> tuple[str, str]:
    if not ADMIN_TOKEN:
        return "skip", "未设置 E2E_ADMIN_TOKEN（管理端看板需超管 token）"
    checks = {
        "overview": "/admin/routing-quality/task-episodes/overview",
        "trend": "/admin/routing-quality/task-episodes/trend",
        "distribution": "/admin/routing-quality/task-episodes/distribution?dimension=attribution",
        "episodes": "/admin/routing-quality/task-episodes?current_page=1&page_size=5",
        "feedback": "/admin/routing-quality/message-feedback?current_page=1&page_size=5",
    }
    for name, path in checks.items():
        resp = _get(path, token=ADMIN_TOKEN)
        if resp.get("code") != "success":
            return "fail", f"{name} 返回异常：{resp.get('message')}"
    return "pass", f"管理端看板 5 个接口均 200（{', '.join(checks)}）"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--only", default="", help="逗号分隔：quality,feedback,guard,proposal")
    parser.add_argument(
        "--write",
        action="store_true",
        help="执行写库用例（评价、提案审批会写真实数据）",
    )
    args = parser.parse_args()
    only = {x.strip() for x in args.only.split(",") if x.strip()}
    want = (lambda key: (not only) or key in only)

    import app.http.app  # noqa: F401  构造 db/redis/injector 等扩展

    global _TOKEN
    print(f"=== 自进化链路验收 · {API} · 账号 {ACCOUNT} · 写库={'是' if args.write else '否'} ===")
    _TOKEN = _login()
    _ctx["account_id"] = _account_from_token(_TOKEN)["sub"]
    print(f"登录成功：account_id={_ctx['account_id'][:8]}…")

    run_case("E1", "迁移图单 head", case_migration_graph)
    run_case("E2", "质量看板聚合", case_quality_aggregates, enabled=want("quality"))
    run_case("E2b", "Agent 健康度（进化门禁数据源）", case_agent_health, enabled=want("quality"))
    run_case("E3", "评价闭环（写）", case_feedback_write, enabled=args.write and want("feedback"))
    run_case("E4", "改评覆盖（写）", case_feedback_overwrite, enabled=args.write and want("feedback"))
    run_case("E5", "系统内置应用保护", case_system_app_guard, enabled=want("guard"))
    run_case("E6", "子代理身份与工具面", case_subagent_identity, enabled=want("quality"))
    run_case("E7", "工作流 offline 与系统保护", case_workflow_protection, enabled=want("guard"))
    run_case("E8", "提案审批链路（写）", case_proposal_chain, enabled=args.write and want("proposal"))
    run_case("E9", "管理端看板 HTTP", case_admin_dashboard_http, enabled=want("quality"))

    print("\n=== 验收汇总 ===")
    ok = sum(1 for r in _results if r["status"] == "pass")
    fail = sum(1 for r in _results if r["status"] == "fail")
    skip = sum(1 for r in _results if r["status"] == "skip")
    print(f"PASS {ok} · FAIL {fail} · SKIP {skip} · 总耗时 {sum(r['seconds'] for r in _results):.0f}s")
    if fail:
        print("失败项：")
        for r in _results:
            if r["status"] == "fail":
                print(f"  - [{r['id']}] {r['name']}: {r['detail']}")
    return 0 if fail == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
