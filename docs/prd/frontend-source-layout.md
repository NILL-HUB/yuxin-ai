# 前端源码三端分区规范

> 状态：**阶段 1 已落地（2026-10-25）**。本文档是 `ui/src` 目录归属与依赖方向的唯一权威来源；新增文件前先按本文档判定归属。
>
> 背景：改造前 108 个用户端视图与 91 个 admin 视图混在同一个 `views/` 下，共享层（services/models/hooks）与端专属代码平铺，难以判断某个文件属于哪一端。2026-10-25 完成物理分区。

## 一、分层定义

`ui/src` 由四块业务分区 + 三个入口文件组成：

| 目录 | 归属 | 内容 |
|---|---|---|
| `shared/` | 三端共用 | `components/` `services/` `models/` `hooks/` `stores/` `utils/` `composables/` `config/` `theme/` `i18n/` `types/` `views/` `assets/` `plugins/` `test/`，以及**被两端复用的编辑器**：`workflow-editor/`（工作流画布节点/Info/交互 hook）、`app-editor/`（应用编辑面板与能力项）、`store-views/`（商店列表，`adminMode` prop 区分管理视角） |
| `user/` | 用户端（Web；桌面端复用同一份构建） | `views/`（space/store/pages/auth/openapi/membership/web-apps/home/errors/settings/studio）、`layouts/`（DefaultLayout、BlankLayout） |
| `admin/` | 管理端 | `views/`、`layouts/`（AdminLayout）、`components/` |
| `mobile/` | 移动端壳 | 移动端专属页面与 `use-mobile-shell` |
| `router/` | 端路由聚合 | 唯一允许同时 import 三端的模块 |
| `main.ts` / `App.vue` / `shims-vue.d.ts` | 应用入口 | 不承载业务归属 |

当前规模（2026-10-25 分区后）：`shared/` 666 个文件、`user/` 92 个、`admin/` 103 个、`mobile/` 11 个、`router/` 2 个。

## 二、依赖方向（强制）

```
user   ──┐
admin  ──┼──▶ shared
mobile ──┘

user  ⇎  admin  ⇎  mobile        （端之间禁止互相 import）
shared ⇏  user / admin / mobile  （共享层禁止反向依赖端）
```

唯一例外：

- `router/index.ts` 作为端路由聚合点，允许 import `user/**`、`admin/**`、`mobile/**`。
- `shared/**` 允许 import `@/router`（`request.ts` 的 401 跳转、通知组件的导航都需要全局 router 单例）；`router` 是应用级基础设施，不属于任何一端。

**违反依赖方向会被 ESLint 拦截**，规则见 `ui/eslint.config.js` 的 `app/layer-boundaries-*` 四段。

## 三、新文件归属判定

按顺序判断，命中即停：

| 问题 | 是 | 否 |
|---|---|---|
| 只在管理后台出现？ | `admin/` | 继续 |
| 只在移动端壳出现？ | `mobile/` | 继续 |
| 只在用户端页面出现？ | `user/` | 继续 |
| 被两端及以上引用？ | `shared/` | 继续 |
| 无法确定未来是否被两端使用？ | **`shared/`**（宁可共享，不可让端互相依赖） | — |

子目录对应关系：

| 文件类型 | shared | user/admin 专属 |
|---|---|---|
| 页面 | `shared/views/`（仅共享视图辅助函数，不含页面组件） | `<端>/views/` |
| 布局 | — | `<端>/layouts/` |
| 组件 | `shared/components/` | `admin/components/`（user/mobile 暂无专属组件目录） |
| 接口封装 | `shared/services/` | `<端>/services/`（阶段 2 迁入） |
| 数据模型 | `shared/models/` | `<端>/models/`（阶段 2 迁入） |
| 组合式函数 | `shared/hooks/` | `<端>/hooks/`（阶段 2 迁入） |

## 四、命名约定

- `admin-*` / `use-admin-*` 前缀（`services/admin-*.ts` 等）表示**管理端维护的资源接口**，不代表「仅管理端可引用」。实测用户端有 26 处合法只读消费：应用编辑器的资源池选择器（`listAdminApps` / `listAdminMcpProviders` / `listAdminSkills` / `listAdminWorkflows` / `listAdminApiTools`）、工作流节点（`listSystemKnowledge`）、定时任务 Agent 选择（`listAgents`）、用户端登录与 OpenAPI 页的 `admin-auth` 工具。**不要按前缀做隔离或批量搬迁**；阶段 2 若要整理，需按「写操作」与「只读消费」分别判断。
- 端专属组件不得放在 `shared/components/` 根下。历史案例：`GovernanceModeBanner.vue` 只在 admin 两个页面使用，却放在共享层（待迁 `admin/components/`）。
- 共享层文件不得出现「根据路由路径判断当前是哪一端」的分支。历史案例：`shared/hooks/use-app.ts` 用 `route.path.startsWith('/admin/')` 分流 admin/space 端点，属于应被消除的耦合，阶段 2 改为调用方注入 API 适配器。
- 被两端复用的编辑器组件，放 `shared/{workflow-editor,app-editor,store-views}/`，用 props（如 `adminMode`）表达视角差异，不要复制两份。

## 五、强制执行

`ui/eslint.config.js` 新增四段规则（`app/layer-boundaries-user|admin|mobile|shared`）：

- **端互斥**：`user/**` 禁止 import `@/admin/**`、`@/mobile/**`；`admin/**` 禁止 import `@/user/**`、`@/mobile/**`；`mobile/**` 禁止 import `@/admin/**`、`@/user/**`。
- **共享层单向**：`shared/**` 禁止 import `@/user/**`、`@/admin/**`、`@/mobile/**`（`@/router` 除外）。

`router/index.ts` 不在任何端的 files glob 内，天然豁免。

提交前必须通过：

```bash
cd ui
npm run type-check     # vue-tsc --build --force，必须零错误
npm run test:unit      # vitest run（含 i18n parity），必须全绿
npm run build-only     # vite build，必须成功
npx eslint src         # 其中 no-restricted-imports 违规必须为 0
```

`test:unit` 中的 `src/shared/i18n/__tests__/parity.spec.ts` 会递归扫描 `src/` 下全部 `t('...')` 字面量，分区后仍然有效，无需改扫描根。

**已知存量 lint 问题（不属于分层规则）**：`npx eslint src` 仍有 44 个 `no-unused-vars` / `vue/no-side-effects-in-computed-properties`，均为分区前既有（已抽查 HEAD 版本确认），不在本规范的拦截范围。清理它们应作为独立任务，避免与目录迁移混在同一提交。

## 六、阶段状态

| 阶段 | 内容 | 状态 |
|---|---|---|
| 阶段 1 | 四块物理分区（943 个文件）、共享编辑器上移、ESLint 分层守卫、测试硬编码路径与 setup 路径同步 | **已完成（2026-10-25）** |
| 阶段 2 | `shared/hooks/use-app.ts` 路径判断改为注入式；`GovernanceModeBanner` 迁入 `admin/components/`；`shared/` 内部按域整理；评估 `admin-*` 前缀模块的读写拆分 | 未开始 |
| 阶段 3 | 桌面端构建裁剪（`--mode desktop` 排除 `admin/`）；nginx `/admin` 与 `/api/admin/` 网络白名单 | 未开始 |

阶段 1 验证结果：`vue-tsc --build --force` 通过、`vitest run` 187 文件 / 974 用例全绿、`vite build` 成功、`eslint src` 分层违规 0。

阶段 2 的准入条件：阶段 1 稳定运行，且 `git log` 中分区相关改动已沉淀（避免与功能改动混在同一提交里）。阶段 2 只做纯机械迁移，不夹带逻辑修改。

## 七、阶段 1 迁移映射

| 原路径 | 新路径 |
|---|---|
| `views/admin/` | `admin/views/` |
| `views/shared/` | `shared/views/` |
| `views/layouts/` | `user/layouts/` |
| `views/{space,store,pages,auth,openapi,membership,web-apps,home,errors,settings,studio}/` | `user/views/<同名>/` |
| `layouts/AdminLayout.vue` + `layouts/__tests__/` | `admin/layouts/` |
| `components/admin/` + `components/__tests__/AdminLoginBackground.spec.ts` | `admin/components/` |
| `components/`（其余） | `shared/components/` |
| `services/` `models/` `hooks/` `stores/` `utils/` `composables/` `config/` `theme/` `i18n/` `types/` `assets/` `plugins/` `test/` | `shared/<同名>/` |
| `views/space/workflows/`（纯编辑器组件库，33 文件） | `shared/workflow-editor/` |
| `views/space/apps/`（纯编辑器组件库，39 文件） | `shared/app-editor/` |
| `views/store/{tools,skills,mcp}/`（admin 以 `adminMode` 复用） | `shared/store-views/<同名>/` |
| `mobile/` | 不变（已是端目录） |
| `router/` `main.ts` `App.vue` `shims-vue.d.ts` | 不变（入口/聚合点） |

第二次上移的依据：ESLint 分层规则上线后立刻报出 admin → user 39 处引用，传递闭包 40 个文件且零外部引用者；`space/apps`、`space/workflows` 本身是无页面的纯组件库，`store` 列表页已有 `adminMode` prop。它们本来就是共享编辑器，留在 `user/` 属于错放，上移后跨界引用归零。

除路径改写外，还需同步的两处非源码配置：`ui/vitest.config.ts` 的 `setupFiles` 指向 `src/shared/test/setup.ts`；`ui/src/main.ts` 的 `@/plugins/arco` 改为 `@/shared/plugins/arco`。

## 八、已知遗留（阶段 2 清单）

| 项 | 位置 | 说明 |
|---|---|---|
| `use-app.ts` 路径分流 | `shared/hooks/use-app.ts` | `route.path.startsWith('/admin/')` 决定 admin/space 端点，应改为调用方注入 |
| `GovernanceModeBanner` 放错层 | `shared/components/GovernanceModeBanner.vue` | 仅被 `admin/views/PoolGovernanceView.vue`、`admin/views/ToolGovernanceView.vue` 使用，应迁 `admin/components/` |
| `admin-*` 前缀模块未拆分 | `shared/services/admin-*.ts`（30 个）、`shared/models/admin-*.ts`（13 个）、`shared/hooks/use-admin-*.ts`（6 个）、`shared/utils/admin-*.ts`（6 个） | 其中既有管理端写操作、也有用户端只读消费（实测 26 处），不能整批搬迁；阶段 2 按读写拆分 |
| 桌面端携带 admin 代码 | `ui/dist-desktop` | `build:desktop` 未排除 `admin/`，安装包含 25 个 admin chunk；阶段 3 处理 |

另：`ui/vitest.config.ts` 的 `setupFiles` 已随 `test/` 上移到 `src/shared/test/setup.ts`，后续调整测试基建时不要改回旧路径。
