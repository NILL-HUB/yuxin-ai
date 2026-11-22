"""把「视频创作」工作流封装成应用（C3，可重复执行）。

用法（容器内）：
    PYTHONPATH=/app/api python scripts/create_video_creator_app.py --account NILL

行为：
1. 找到账号下已发布的 `video_studio` 工作流（没有则提示先跑 create_video_studio_workflow.py）；
2. 按名称「视频创作」查重；不存在则创建 agent App；
3. 写入草稿配置：绑定工作流 + 视频创作人设 prompt + 对话轮数；
4. 发布草稿配置（用户「我的应用」可见、可对话）。

幂等：重复执行会更新草稿配置并重新发布（版本号自增）。
"""

from __future__ import annotations

import argparse
import sys

from werkzeug.datastructures import MultiDict


APP_NAME = "视频创作"
APP_ICON = "https://openllm.cloud/favicon.ico"
PRESET_PROMPT = (
    "你是「视频创作」助手，帮用户把知识库里的素材剪成可发布的短视频。\n"
    "用户提出剪视频需求时，**优先调用 `wf_video_studio`**（一次完成：检索素材 → 批量分析 → "
    "生成剪辑方案 → 精修出片），不要自己一步步拼工具。\n"
    "调用参数：`kb_name` 必填（素材库名称，用户没说就问一句）；`topic`、`duration`（默认 30 秒）、"
    "`aspect`（默认 9:16 竖屏）、`requirements`（字幕/BGM/节奏等）按用户原话填写。\n"
    "出片完成后把成品名称/播放地址告诉用户；失败时如实说明卡在哪一步（素材不足/设备离线/渲染失败），"
    "不要假装完成。"
)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--account", default="NILL")
    parser.add_argument("--name", default=APP_NAME)
    args = parser.parse_args()

    from app.http.asgi_app import app  # noqa: F401 - 触发装配
    from app.http.module import injector
    from internal.model import Account, App, Workflow
    from internal.service.app_service import AppService
    from internal.schema.app_schema import CreateAppReq
    from pkg.sqlalchemy import SQLAlchemy

    db = injector.get(SQLAlchemy)
    account = db.session.query(Account).filter(Account.name == args.account).one_or_none()
    if account is None:
        print(f"账号不存在：{args.account}")
        return 1

    workflow = (
        db.session.query(Workflow)
        .filter(
            Workflow.account_id == account.id,
            Workflow.tool_call_name == "video_studio",
            Workflow.status == "published",
        )
        .order_by(Workflow.created_at.desc())
        .first()
    )
    if workflow is None:
        print("未找到已发布的 video_studio 工作流，请先执行 create_video_studio_workflow.py")
        return 1

    app_service = injector.get(AppService)
    existing = (
        db.session.query(App)
        .filter(App.account_id == account.id, App.name == args.name)
        .order_by(App.created_at.desc())
        .first()
    )
    if existing is None:
        req = CreateAppReq(
            MultiDict(
                {
                    "name": args.name,
                    "icon": APP_ICON,
                    "description": "把知识库里的视频素材剪成可发布的短视频（检索→分析→方案→出片一次完成）",
                }
            )
        )
        app_record = app_service.create_app(req, account)
        print(f"创建应用：{app_record.id}")
    else:
        app_record = existing
        print(f"复用应用：{app_record.id}")

    draft = app_record.draft_app_config
    app_service.update(
        draft,
        preset_prompt=PRESET_PROMPT,
        dialog_round=6,
        workflows=[str(workflow.id)],
    )
    published = app_service.publish_draft_app_config(
        app_record.id, account, share_to_square=False
    )
    # 只给指挥官调度，不在应用广场展示（is_public 同时控制广场与路由，
    # 这里改用 is_routable：可被 route_public_agents 检索，但商店不出现）。
    app_service.update(published, is_public=False, is_routable=True)
    print(
        "发布完成：app=%s name=%s status=%s workflows=%s"
        % (
            published.id,
            published.name,
            getattr(published, "status", ""),
            [str(workflow.id)],
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
