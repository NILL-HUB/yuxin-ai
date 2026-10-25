"""账号与管理员主题的共享白名单。

与前端 `ui/src/shared/theme/index.ts` 的 `ThemeId` 一一对应；新增皮肤时两端
必须同时登记（前端注册表 + 本白名单），否则 `/account/theme` 与
`/admin/auth/theme` 会返回「不支持的主题」，跨设备同步失效。
"""

ACCOUNT_THEME_IDS = frozenset({"barbie", "barbie-dark", "business", "business-dark"})
DEFAULT_THEME = "barbie"
