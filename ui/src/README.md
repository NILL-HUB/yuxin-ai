# ui/src 目录约定（速查）

完整规则见 [前端源码三端分区规范](../../docs/prd/frontend-source-layout.md)。

## 四块分区

| 目录 | 放什么 |
|---|---|
| `shared/` | 多端共用：components / services / models / hooks / stores / utils / i18n / views / assets / workflow-editor |
| `user/` | 用户端页面与布局（`views/`、`layouts/`）+ user 专属 `components/` `hooks/` `services/` `stores/`；桌面端复用同一份构建 |
| `admin/` | 管理端页面、布局、组件、hooks/models/services，以及 `app-editor/` 应用编辑器与 `store-views/` 商店视图 |
| `mobile/` | 移动端壳页面与 hooks |
| `router/` | 路由聚合，唯一允许同时 import 三端的模块 |

桌面构建（`--mode desktop`）会把 `@/admin/**` 指向占位模块，安装包不含管理端代码。

## 依赖方向

```
user / admin / mobile  ──▶  shared
user ⇎ admin ⇎ mobile
shared ⇏ user / admin / mobile
```

新文件不确定归属时，**放 `shared/`**。宁可共享，不可让端互相依赖。

## 提交前验证

```bash
npm run type-check && npm run test:unit && npm run build-only
# 再确认分层规则零违规：
npx eslint src --format json | grep -c no-restricted-imports   # 期望 0
```
