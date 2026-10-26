"""dedupe admin permissions and drop orphan app_assignment permissions

Revision ID: z9d0e1f2a3b4
Revises: z4d5e6f7a8b9
Create Date: 2026-10-27 09:30:00.000000

背景（为什么必须写这条迁移）：

- ``permission`` 表在 5 个 code 上存在重复行（``app:read`` / ``app:create`` /
  ``app:delete`` / ``app_assignment:read`` / ``app_assignment:update``）。
  ``uq_permission_code`` 唯一索引当前有效、且能正常拒绝新的重复插入，
  说明重复行是历史写入残留（索引曾处于未就绪/重建期时写入），不是索引缺失。
- ``app_assignment`` 表已被 ``n8c9d0e1f2a3_drop_app_assignment`` 删除，
  但 ``permission`` / ``role_permission`` 中的权限点未同步清理，形成孤儿权限
  （``AdminRbacService.initialize_defaults()`` 只增不删，不会自动收敛）。
- 重复的 permission 行会让同一角色对同一 code 出现多条绑定
  （``role_permission`` 主键是 (role_id, permission_id)，不同 id 即可重复）。

本迁移按下面顺序收敛，保证不丢失任何角色授权：

1. 每个重复 code 保留 ``created_at`` 最早的一行（并列时按 id 稳定排序）为 canonical；
2. 把指向重复行的角色绑定改挂到 canonical（``ON CONFLICT DO NOTHING``）；
3. 删除重复 permission 行（先删其绑定，避免 FK 约束失败）；
4. 删除 ``app_assignment:*`` 孤儿权限点及其绑定；
5. 兜底补建 ``uq_permission_code`` 唯一索引（``IF NOT EXISTS``），确保后续写入
   不可能再产生重复 code。

downgrade 只重建孤儿权限点并恢复系统角色绑定；重复行合并不可逆（合并只删除
冗余行，不丢失任何角色授权）。
"""
from alembic import op
from sqlalchemy import text

revision = "z9d0e1f2a3b4"
down_revision = "z4d5e6f7a8b9"
branch_labels = None
depends_on = None

_ORPHAN_PERMISSIONS = [
    ("app_assignment:read", "app_assignment", "read", "查看应用分配"),
    ("app_assignment:update", "app_assignment", "update", "管理应用分配"),
]
# 历史上 app_assignment 权限授予过的系统角色（drop 前的默认角色授权）
_ORPHAN_GRANTED_ROLES = ("super_admin", "operator", "viewer")


def upgrade():
    conn = op.get_bind()

    # 1) 生成「重复行 → canonical」映射（canonical 取 created_at 最早，id 次序稳定）
    conn.execute(text("DROP TABLE IF EXISTS _tmp_admin_perm_dedupe_z9d0"))
    conn.execute(
        text(
            "CREATE TEMP TABLE _tmp_admin_perm_dedupe_z9d0 AS "
            "SELECT id AS dup_id, "
            "       first_value(id) OVER ("
            "           PARTITION BY code ORDER BY created_at ASC, id ASC"
            "       ) AS canonical_id "
            "FROM permission"
        )
    )
    conn.execute(text("DELETE FROM _tmp_admin_perm_dedupe_z9d0 WHERE dup_id = canonical_id"))

    # 2) 先把绑定改挂 canonical（已存在则忽略），再删除重复行的绑定
    migrated_bindings = conn.execute(
        text(
            "INSERT INTO role_permission (role_id, permission_id, created_at) "
            "SELECT DISTINCT rp.role_id, m.canonical_id, COALESCE(rp.created_at, NOW()) "
            "FROM role_permission rp "
            "JOIN _tmp_admin_perm_dedupe_z9d0 m ON m.dup_id = rp.permission_id "
            "ON CONFLICT (role_id, permission_id) DO NOTHING"
        )
    ).rowcount
    removed_dup_bindings = conn.execute(
        text(
            "DELETE FROM role_permission rp "
            "USING _tmp_admin_perm_dedupe_z9d0 m "
            "WHERE rp.permission_id = m.dup_id"
        )
    ).rowcount
    removed_dup_permissions = conn.execute(
        text(
            "DELETE FROM permission p USING _tmp_admin_perm_dedupe_z9d0 m "
            "WHERE p.id = m.dup_id"
        )
    ).rowcount
    conn.execute(text("DROP TABLE IF EXISTS _tmp_admin_perm_dedupe_z9d0"))

    # 3) 清理已下线能力的孤儿权限点（表已 drop；权限点与绑定残留）
    orphan_codes = [code for code, _res, _act, _name in _ORPHAN_PERMISSIONS]
    removed_orphan_bindings = conn.execute(
        text(
            "DELETE FROM role_permission WHERE permission_id IN "
            "(SELECT id FROM permission WHERE code = ANY(:codes))"
        ),
        {"codes": orphan_codes},
    ).rowcount
    removed_orphan_permissions = conn.execute(
        text("DELETE FROM permission WHERE code = ANY(:codes)"),
        {"codes": orphan_codes},
    ).rowcount

    # 4) 兜底：唯一索引必须存在（fresh DB 由 a2b3c4d5e6f7 创建，这里防御历史环境）
    conn.execute(
        text("CREATE UNIQUE INDEX IF NOT EXISTS uq_permission_code ON permission (code)")
    )

    print(
        f"[migration] 权限去重：删除 {removed_dup_permissions} 个重复权限点、"
        f"{removed_dup_bindings} 条重复绑定、迁移 {migrated_bindings} 条绑定到 canonical；"
        f"清理 app_assignment 孤儿权限 {removed_orphan_permissions} 个、"
        f"绑定 {removed_orphan_bindings} 条"
    )


def downgrade():
    conn = op.get_bind()

    # 1) 重建孤儿权限点（幂等）
    for code, resource, action, name in _ORPHAN_PERMISSIONS:
        conn.execute(
            text(
                "INSERT INTO permission (id, code, name, resource, action, description, "
                "updated_at, created_at) "
                "VALUES (uuid_generate_v4(), :code, :name, :resource, :action, :description, "
                "NOW(), NOW()) "
                "ON CONFLICT (code) DO NOTHING"
            ),
            {
                "code": code,
                "name": name,
                "resource": resource,
                "action": action,
                "description": name,
            },
        )

    # 2) 恢复历史上被授予过的系统角色绑定
    conn.execute(
        text(
            "INSERT INTO role_permission (role_id, permission_id, created_at) "
            "SELECT r.id, p.id, NOW() FROM role r CROSS JOIN permission p "
            "WHERE r.code = ANY(:roles) AND p.code = ANY(:codes) "
            "ON CONFLICT (role_id, permission_id) DO NOTHING"
        ),
        {
            "roles": list(_ORPHAN_GRANTED_ROLES),
            "codes": [code for code, _res, _act, _name in _ORPHAN_PERMISSIONS],
        },
    )

    print("[migration] 已恢复 app_assignment 权限点与系统角色授权（重复权限合并不可逆）")
