"""创建/更新「视频创作」工作流并发布（一次性 seed / 可重复执行）。

用法（容器内）：
    PYTHONPATH=/app/api python scripts/create_video_studio_workflow.py --account NILL

行为：
1. 按 tool_call_name=`video_studio` 查找账号下的工作流；不存在则创建；
2. 写入模板 graph（`build_video_studio_workflow`）并标记调试通过；
3. 发布为线上版本（管理员动作 = 审批，立即生效）。

幂等：重复执行会更新草稿图并发布新版本（版本号自增）。
"""

from __future__ import annotations

import argparse
import sys
from uuid import UUID

from werkzeug.datastructures import MultiDict


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--account", default="NILL", help="账号用户名（默认 NILL）")
    parser.add_argument(
        "--model-config-json",
        default='{"provider":"","model":"","parameters":{}}',
        help="LLM 节点模型配置（JSON；为空时使用公共 AI 配置的 conductor 绑定）",
    )
    args = parser.parse_args()

    from app.http.asgi_app import app  # noqa: F401 - 触发配置/DI 装配
    from app.http.module import injector
    from internal.model import Account, Workflow
    from internal.service.workflow_service import WorkflowService
    from pkg.sqlalchemy import SQLAlchemy
    from internal.core.workflow.templates.video_studio import build_video_studio_workflow, workflow_graph
    from internal.schema.workflow_schema import CreateWorkflowReq

    db = injector.get(SQLAlchemy)
    account = (
        db.session.query(Account).filter(Account.name == args.account).one_or_none()
    )
    if account is None:
        print(f"账号不存在：{args.account}")
        return 1

    model_config = {}
    try:
        import json

        model_config = json.loads(args.model_config_json or "{}")
    except Exception:  # noqa: BLE001
        model_config = {}

    if not (model_config.get("provider") and model_config.get("model")):
        # 回退：使用公共 AI 配置里 conductor 的模型绑定（单一权威）
        try:
            from internal.service.public_ai_feature_service import PublicAIFeatureService

            resolved = injector.get(PublicAIFeatureService).get_feature_model("conductor")
            if resolved:
                model_config = {
                    "provider": str(resolved.get("provider") or ""),
                    "model": str(resolved.get("model") or ""),
                    "parameters": resolved.get("parameters") or {},
                }
        except Exception as exc:  # noqa: BLE001
            print(f"读取 conductor 模型绑定失败（继续用空配置）：{exc}")

    workflow_service = injector.get(WorkflowService)
    template = build_video_studio_workflow(
        account_id=account.id,
        model_config=model_config or {},
        name="video_studio",
    )
    graph = workflow_graph(template)

    existing = (
        db.session.query(Workflow)
        .filter(
            Workflow.account_id == account.id,
            Workflow.tool_call_name == "video_studio",
        )
        .order_by(Workflow.created_at.desc())
        .first()
    )
    if existing is None:
        req = CreateWorkflowReq(
            MultiDict(
                {
                    "name": "视频创作",
                    "tool_call_name": "video_studio",
                    "icon": "https://openllm.cloud/favicon.ico",
                    "description": template.description,
                    "task_keywords": [
                        "视频创作",
                        "剪视频",
                        "精剪",
                        "短视频",
                        "加字幕",
                        "配乐",
                        "竖屏",
                    ],
                }
            )
        )
        workflow = workflow_service.create_workflow(req, account)
        print(f"创建工作流：{workflow.id}")
    else:
        workflow = existing
        print(f"复用工作流：{workflow.id}")

    workflow_service.update(
        workflow,
        draft_graph=graph,
        is_debug_passed=True,
    )
    published = workflow_service.publish_workflow(
        workflow.id, account, summary="视频创作模板发布", auto_approve=True
    )
    print(
        "发布完成：id=%s tool_call_name=%s status=%s"
        % (published.id, published.tool_call_name, published.status)
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
