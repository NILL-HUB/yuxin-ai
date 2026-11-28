"""审计标签覆盖盘点：库内 distinct action/resource 是否都有显式中文映射。

用法（容器内）::

    PYTHONPATH=/app/api python scripts/audit_label_coverage.py

退出码 0 = 全覆盖；1 = 有未覆盖项（打印明细）。新增审计动作后跑一次，
把映射补进 `internal/service/audit_labels.py`，避免页面上裸奔英文。
"""

from __future__ import annotations

from app.http.app import app

from internal.service.audit_labels import (
    action_label,
    is_action_covered,
    is_resource_covered,
    resource_label,
)


def main() -> None:
    with app.app_context():
        from sqlalchemy import text

        from internal.extension.database_extension import db

        actions = [
            str(row[0])
            for row in db.session.execute(
                text("SELECT DISTINCT action FROM audit_log WHERE action IS NOT NULL")
            ).all()
        ]
        resources = [
            str(row[0])
            for row in db.session.execute(
                text(
                    "SELECT DISTINCT resource_type FROM audit_log "
                    "WHERE resource_type IS NOT NULL"
                )
            ).all()
        ]

    missing_actions = [item for item in actions if not is_action_covered(item)]
    missing_resources = [item for item in resources if not is_resource_covered(item)]

    print(f"actions: {len(actions)}  resources: {len(resources)}")
    for item in missing_actions:
        print(f"  未覆盖 action: {item} -> {action_label(item)}")
    for item in missing_resources:
        print(f"  未覆盖 resource: {item} -> {resource_label(item)}")
    print(
        "RESULT:",
        "OK" if not missing_actions and not missing_resources else "INCOMPLETE",
    )
    raise SystemExit(0 if not missing_actions and not missing_resources else 1)


if __name__ == "__main__":
    main()
