"""创建/发布视频能力工作流（video_studio / reference_study），可重复执行。

用法（容器内）：
    PYTHONPATH=/app/api python scripts/create_video_workflows.py --account NILL
    PYTHONPATH=/app/api python scripts/create_video_workflows.py --account NILL --template reference_study

行为：按 tool_call_name 幂等创建/更新 graph，标记调试通过并发布（版本自增）。
"""

from __future__ import annotations

import argparse
import sys

from werkzeug.datastructures import MultiDict


TEMPLATES = {
    "video_studio": {
        "label": "视频创作",
        "task_keywords": ["视频创作", "剪视频", "精剪", "短视频", "加字幕", "配乐", "竖屏"],
        "builder": "build_video_studio_workflow",
        "needs_model": True,
    },
    "reference_study": {
        "label": "参考视频拆解",
        "task_keywords": ["参考视频", "对标视频", "拆解视频", "复刻", "二创", "同款", "是不是AI"],
        "builder": "build_reference_study_workflow",
        "needs_model": False,
    },
}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--account", default="NILL")
    parser.add_argument("--template", default="all", choices=["all", *TEMPLATES.keys()])
    args = parser.parse_args()

    from app.http.asgi_app import app  # noqa: F401 - 触发装配
    from app.http.module import injector
    from internal.model import Account, Workflow
    from internal.service.workflow_service import WorkflowService
    from internal.schema.workflow_schema import CreateWorkflowReq
    from pkg.sqlalchemy import SQLAlchemy
    from internal.core.workflow.templates import video_studio as vs
    from internal.core.workflow.templates import reference_study as rs

    db = injector.get(SQLAlchemy)
    account = db.session.query(Account).filter(Account.name == args.account).one_or_none()
    if account is None:
        print(f"账号不存在：{args.account}")
        return 1

    model_config: dict = {}
    try:
        from internal.service.public_ai_feature_service import PublicAIFeatureService

        resolved = injector.get(PublicAIFeatureService).get_feature_model_config("conductor")
        if resolved is not None:
            model_config = {
                "provider": str(getattr(resolved, "provider", "") or ""),
                "model": str(getattr(resolved, "model", "") or ""),
                "parameters": getattr(resolved, "parameters", {}) or {},
            }
    except Exception as exc:  # noqa: BLE001
        print(f"读取 conductor 模型绑定失败（继续用默认模型）：{exc}")

    service = injector.get(WorkflowService)
    selected = list(TEMPLATES) if args.template == "all" else [args.template]

    for tool_name in selected:
        spec = TEMPLATES[tool_name]
        if tool_name == "video_studio":
            template = vs.build_video_studio_workflow(
                account_id=account.id, model_config=model_config or {}, name=tool_name
            )
            graph = vs.workflow_graph(template)
        else:
            template = rs.build_reference_study_workflow(
                account_id=account.id, name=tool_name
            )
            graph = rs.workflow_graph(template)

        existing = (
            db.session.query(Workflow)
            .filter(Workflow.account_id == account.id, Workflow.tool_call_name == tool_name)
            .order_by(Workflow.created_at.desc())
            .first()
        )
        if existing is None:
            req = CreateWorkflowReq(
                MultiDict(
                    {
                        "name": spec["label"],
                        "tool_call_name": tool_name,
                        "icon": "https://openllm.cloud/favicon.ico",
                        "description": template.description,
                        "task_keywords": spec["task_keywords"],
                    }
                )
            )
            workflow = service.create_workflow(req, account)
            print(f"创建 {tool_name}: {workflow.id}")
        else:
            workflow = existing
            print(f"复用 {tool_name}: {workflow.id}")

        service.update(workflow, draft_graph=graph, is_debug_passed=True)
        published = service.publish_workflow(
            workflow.id, account, summary=f"{spec['label']}模板发布", auto_approve=True
        )
        print(f"发布 {tool_name}: status={published.status}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
