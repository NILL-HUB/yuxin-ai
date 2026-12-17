# 前端源码三端分区规范

> 状态：**阶段 1–3 已落地（2026-10-25）**。本文档是 `ui/src` 目录归属与依赖方向的唯一权威来源；新增文件前先按本文档判定归属。
>
> 背景：改造前 108 个用户端视图与 91 个 admin 视图混在同一个 `views/` 下，共享层（services/models/hooks）与端专属代码平铺，难以判断某个文件属于哪一端。

## 一、分层定义

`ui/src` 由四块业务分区 + 入口文件组成：

| 目录 | 归属 | 内容 | 文件数 |
|---|---|---|---|
| `shared/` | 多端共用 | `components/` `services/` `models/` `hooks/` `stores/` `utils/` `composables/` `config/` `theme/` `i18n/` `types/` `views/` `assets/` `plugins/` `test/`（`workflow-editor/` 工作流画布已于 2026-12-04 随图编辑器下线删除） | 488 |
| `admin/` | 管理端 | `views/` `layouts/` `components/` `hooks/` `models/` `services/` `composables/` `app-editor/` `store-views/` | 251 |
| `user/` | 用户端（Web；桌面端复用同一份构建） | `views/`（space/store/pages/auth/openapi/membership/web-apps/home/errors/settings/studio）、`layouts/`，以及 user 专属的 `components/` `hooks/` `services/` `stores/` | 123 |
| `mobile/` | 移动端壳 | 移动端专属页面与 `use-mobile-shell` | 11 |
| `router/` | 端路由聚合 | 唯一允许同时 import 三端的模块 | 2 |
| `main.ts` / `App.vue` / `shims-vue.d.ts` | 应用入口 | 不承载业务归属 | 3 |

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
- `shared/**` 允许 import `@/router`（`request.ts` 的 401 跳转、通知组件导航需要全局 router 单例）；`router` 是应用级基础设施，不属于任何一端。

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

| 文件类型 | shared | admin 专属 | user 专属 |
|---|---|---|---|
| 页面 | `shared/views/`（仅共享视图辅助函数） | `admin/views/` | `user/views/` |
| 布局 | — | `admin/layouts/` | `user/layouts/` |
| 组件 | `shared/components/` | `admin/components/` | `user/components/` |
| 接口封装 | `shared/services/` | `admin/services/` | `user/services/` |
| 数据模型 | `shared/models/` | `admin/models/` | 暂无 |
| 组合式函数 | `shared/hooks/` | `admin/hooks/` | `user/hooks/` |
| 状态 | `shared/stores/` | 暂无 | `user/stores/` |
| 编辑器组件库 | ~~`shared/workflow-editor/`~~（已下线） | `admin/{app-editor,store-views}/` | — |

## 四、命名约定

- `admin-*` / `use-admin-*` 前缀（`services/admin-*.ts` 等）表示**管理端维护的资源接口**，不代表「仅管理端可引用」。实测用户端有 26 处合法只读消费：应用编辑器的资源池选择器（`listAdminApps` / `listAdminMcpProviders` / `listAdminSkills` / `listAdminWorkflows` / `listAdminApiTools`）、工作流节点（`listSystemKnowledge`）、定时任务 Agent 选择（`listAgents`）、用户端登录与 OpenAPI 页的 `admin-auth` 工具。**不要按前缀做隔离或批量搬迁**。
- 端专属组件不得放在 `shared/components/` 根下。阶段 2 已把 `GovernanceModeBanner` 迁入 `admin/components/`。
- 共享层文件不得出现「根据路由路径判断当前是哪一端」的分支。阶段 2 已删除 `shared/hooks/use-app.ts` 的 `route.path.startsWith('/admin/')`：`useUpdateDraftAppConfig` 拆到 `admin/hooks/use-update-draft-app-config.ts`，端点固定为管理端（用户端没有应用编辑入口）。
- 被两端复用的编辑器组件，放 `shared/`，用 props（如 `adminMode`）表达视角差异，不要复制两份。

## 五、强制执行

`ui/eslint.config.js` 四段规则（`app/layer-boundaries-user|admin|mobile|shared`）：

- **端互斥**：`user/**` 禁止 import `@/admin/**`、`@/mobile/**`；`admin/**` 禁止 import `@/user/**`、`@/mobile/**`；`mobile/**` 禁止 import `@/admin/**`、`@/user/**`。
- **共享层单向**：`shared/**` 禁止 import `@/user/**`、`@/admin/**`、`@/mobile/**`（`@/router` 除外）。

`router/index.ts` 不在任何端的 files glob 内，天然豁免。

提交前必须通过：

```bash
cd ui
npm run type-check     # vue-tsc --build --force，必须零错误
npm run test:unit      # vitest run（含 i18n parity），必须全绿
npm run build-only     # vite build，必须成功
npx eslint src         # no-restricted-imports 违规必须为 0
```

**注意 `.vue` 路径不存在的类型盲区**：`shims-vue.d.ts` 的 `*.vue` 通配声明让 `vue-tsc` 不校验 `.vue` 导入是否真实存在，迁移或重命名后**必须跑一次 `build`**，不能只看类型检查（2026-10-25 实测：`@/shared/app-editor` 的 8 处残留 type-check 全过、build 才报错）。

**已知存量 lint 问题（不属于分层规则）**：`npx eslint src` 仍有 44 个 `no-unused-vars` / `vue/no-side-effects-in-computed-properties`，均为分区前既有，不在本规范的拦截范围。清理它们应作为独立任务，避免与目录迁移混在同一提交。

## 六、阶段状态

| 阶段 | 内容 | 状态 |
|---|---|---|
| 阶段 1 | 四块物理分区（943 文件）、共享编辑器上移、ESLint 分层守卫、测试硬编码路径与 setup 路径同步 | **已完成（2026-10-25）** |
| 阶段 2 | `app-editor` 与 11 个 admin 专属模块归位 `admin/`；27 个 user 专属业务模块归位 `user/`；`useUpdateDraftAppConfig` 拆分并删除路由判断；`GovernanceModeBanner` 迁入 admin；`store-views` 随用户端商店下线归入 admin；admin 上下文判断收敛到 `shared/utils/realm.ts`；lint 存量清零；复核时按固定点迭代把 77 个「只被 admin 可达」的模块二次归入 admin（含 admin-* services/models、config-editors、use-app 等） | **已完成（2026-10-25）** |
| 阶段 3 | 桌面构建排除 `admin/`（25 个 chunk → 0）；nginx `/admin` 与 `/api/admin/` 网络白名单 | **已完成（2026-10-25）** |

阶段 1–3 验证结果：`vue-tsc --build --force` 通过、`vitest run` 187 文件 / 974 用例全绿、`vite build` 成功、桌面构建 0 个 Admin chunk、`eslint src` 分层违规 0。

## 七、迁移映射

### 阶段 1：四块分区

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
| ~~`views/space/workflows/`（纯编辑器组件库）~~ | ~~`shared/workflow-editor/`~~（两者均已于 2026-12-04 下线） |
| `views/store/{tools,skills,mcp}/`（admin 以 `adminMode` 复用） | `shared/store-views/<同名>/` |
| `mobile/` | 不变（已是端目录） |
| `router/` `main.ts` `App.vue` `shims-vue.d.ts` | 不变（入口/聚合点） |

### 阶段 2：按引用面归位

| 原路径 | 新路径 | 依据 |
|---|---|---|
| `shared/app-editor/`（39 文件） | `admin/app-editor/` | user/mobile/router 0 引用、admin 8 处；应用编辑器只有管理端入口 |
| `shared/components/GovernanceModeBanner.vue` | `admin/components/` | 仅被 admin 两个治理页使用 |
| `shared/components/RoutingDecisionCard.vue` | `admin/components/` | 仅被 admin 的应用编辑预览使用 |
| `shared/components/ScrollNavigation/`（3 文件） | `admin/components/ScrollNavigation/` | 仅被上面的预览组件使用 |
| `shared/composables/useScrollNavigation.ts` | `admin/composables/` | 同上 |
| `shared/hooks/use-conversation-variable.ts` + model + service | `admin/{hooks,models,services}/` | 仅被 admin 应用编辑器使用 |
| `shared/hooks/use-tool.ts` | `admin/hooks/` | 仅被 admin 工具能力项使用 |
| ~~`shared/hooks/use-workflow-run.ts` + model + service~~ | ~~`admin/{hooks,models,services}/`~~ | 执行回放面板已于 2026-12-04 下线，文件删除 |
| `shared/hooks/use-app.ts` 的 `useUpdateDraftAppConfig` | `admin/hooks/use-update-draft-app-config.ts` | 删除 `route.path.startsWith('/admin/')` 分流；space 分支不可达 |
| `shared/store-views/` | `admin/store-views/` | 用户端商店路由删除后仅 admin 预览使用 |
| 各处手写 `route.path.startsWith('/admin')` | `shared/utils/realm.ts` + `useRealm()` | 统一判据；修正 `/admin` 精确路径匹配不到 `/admin/` 的边界 |

**仍留 shared 的边界模块**（有 user / App.vue 引用）：
`use-language-model`(+model/service)、`use-realm`（`App.vue` 使用）、`utils/model-parameter-display`（工作流节点参数展示使用）。

**user 专属模块归位**（判据：user 引用、且 admin/mobile/router/shared 引用集全为空）：

| 目录 | 迁入模块 |
|---|---|
| `user/components/` | BillingUsageIndicator、DesktopClientPanel（桌面客户端设置）、RealtimeVoiceDock、ScheduleSuggestionCard、StorageUsageCard、`memory/`（图谱与节点详情）、`recycle-bin/UserRecycleBinDeleteModal` |
| `user/hooks/` | use-home、use-knowledge-base、use-api-key、use-web-app、use-proactive-feed-websocket、use-proactive-unread、use-storage-usage |
| `user/services/` | action-grants、balance、commerce、distribution、conversation-search、external-data-source、goals、memory-confirmation、memory-graph、my-apps、user-recycle-bin |
| `user/stores/` | workbench-compose |

**有意留在 shared 的**：`AppConfirmModal` / `AppEmpty` / `AppPageScroll`（AGENTS.md 定义的基础抽象基座，未来 admin 也会用）、`CodeHighLight` / `chat/ChatMessageTimeline`（通用展示组件）、`workbench/`（通用工作台容器）、`use-account` / `use-auth` / `use-oauth`（认证类跨端语义）。测试文件随源文件迁移（`shared/**/__tests__/` 中引用已迁模块的 spec 一并移到 `user/**/__tests__/`）。

### 阶段 3：构建与网络隔离

| 位置 | 改动 |
|---|---|
| `ui/vite.config.ts` | `--mode desktop` 时用 alias 正则 `/^@\/admin(\/.*)?$/` 指向 `ui/scripts/desktop-empty-admin.ts`；设 `VITE_DESKTOP_KEEP_ADMIN=1` 可保留管理端（占位文件放 `scripts/` 而非 `build/`，后者被 `.gitignore` 忽略） |
| `ui/src/router/index.ts` | `AdminLayout` 改懒加载；桌面构建（`VITE_DESKTOP_BUILD=1`）下 `/admin*` 守卫重定向到 `/home` |
| `desktop/scripts/check-packaging.js` | 校验 `ui/dist-desktop/assets` 不得出现 ≥2 KB 的 admin chunk；router 守卫所需的 admin-auth 与共享商店的只读接口（< 1 KB）放行 |
| `docker/nginx/entrypoint.sh` | 两套 server 模板均新增 `location ^~ /api/admin/`、`location = /admin`、`location ^~ /admin/`；规则由 `ADMIN_ALLOW_CIDRS` 生成，留空不限制 |
| `api/.env.example` | 新增 `ADMIN_ALLOW_CIDRS` 说明 |

桌面构建实测：Admin chunk 25 → 0，产物 31 MB → 29 MB；Web 构建不受影响（仍 25 个）。

## 八、已知遗留（可选后续）

| 项 | 说明 |
|---|---|
| `admin-*` 前缀服务未拆分读写 | 26 处用户端只读消费与大量管理端写操作共存于同一文件；拆成两份会产生平行机制，暂不处理 |
| 约 215 个「静态不可达」文件 | 多为 i18n 通过相对路径 `import './messages/...'` 聚合，脚本无法跟随；需用真实工具复核，不等于死代码 |
| 用户端工具/技能/MCP 商店已下线 | 后端将这些读接口列入“用户端已收敛”清单（403），侧边栏入口早已移除；本轮删除残留路由并把 `store-views` 归入 `admin/`。用户端仅保留应用商店（`/store/public-apps`） |

## 九、用户端回显与格式规范（强制）

用户在页面上看到的**任何文本**都必须按语义选择渲染方式，禁止把 Markdown 源码、JSON 原文或换行塌陷的文本直接展示。

| 内容类型 | 统一入口 | 规则 |
| --- | --- | --- |
| 模型生成内容、文档正文、摘要、描述、理由、通知正文 | `@/shared/components/markdown/MarkdownContent.vue` | 默认 `variant="full"`；卡片内用 `variant="compact"`；禁止再手写 `v-html` 或各自 `new MarkdownIt()` |
| 用户输入、系统错误、日志、需要保留换行的纯文本 | `@/shared/components/markdown/PlainTextBlock.vue` | `white-space: pre-wrap; overflow-wrap: anywhere`；用户输入**不得**当 Markdown 渲染 |
| 结构化 JSON、工具参数/结果、终端输出 | `<pre>` 等宽块（`ChatTerminalCard` / `ChatToolCallCard` technical） | JSON 用 2 空格缩进；不把 JSON 塞进 Markdown 段落 |
| Markdown 文件预览 | `FilePreviewPanel` → `MarkdownContent` | 与对话同源渲染与代码复制 |
| 流式回答 | `AiMessage` → `MarkdownContent` | rAF 节流；禁止每个 token 同步全量重渲染 |

安全与能力基线（`useMarkdownRenderer`）：`html:false`；链接仅允许 `http/https/mailto/#/站内相对路径`，外链 `target="_blank" rel="noopener noreferrer"`；图片 `loading="lazy"` + `referrerpolicy="no-referrer"`；代码块统一语言标签/高亮/复制按钮；JSON fence 自动美化。禁止绕过 `safe-url` 直接绑定 `:href`。

扩展能力（2026-10-28 补齐）：

- 任务列表（`- [ ]` / `- [x]`）、脚注、定义列表：markdown-it 插件接入，样式统一在全局 `markdown.css`。
- 数学公式：行内 `$...$` 与块级 `$$...$$`，由 `useMarkdownRenderer` 内置规则直接调用顶层 `katex`。**禁止再引入依赖其它 katex 版本的 markdown-it 插件**——多版本并存时浏览器构建会把 `\int` 解析成 `\i`+`nt`，块级公式不可用（历史事故）。
- Mermaid：````mermaid` 代码块由 `MarkdownContent` 动态 `import('mermaid')` 渲染为 SVG（`securityLevel:'strict'`）；失败保留源码并显示可读错误；mermaid 必须保持独立动态 chunk，不得进入首屏 vendor。
- 相对路径：Markdown 链接/图片允许站内相对路径（`/`、`./`、`../`、普通相对名），仍拒绝 `javascript:/data:/vbscript:/file:`、`//host` 与控制字符。
- 暗色：`[data-theme$="-dark"] .markdown-body .hljs` 覆盖代码高亮配色（GitHub Dark），浅色主题保持原样。
- 依赖：`markdown-it-task-lists` / `markdown-it-footnote` / `markdown-it-deflist` / `katex` / `mermaid`；`github-markdown-css` 已移除，全局 `markdown.css` 是唯一样式来源。

验收要求：Markdown 能力不能只靠 jsdom 单测——浏览器构建存在 CJS/ESM interop 差异（历史 P0：`@vscode/markdown-it-katex` 在浏览器里拿到模块对象，`md.use` 抛错导致全站 Markdown 空白，而 Node 单测全绿）。新增/升级插件后必须用真实浏览器验证：任务列表 checkbox、脚注、定义列表、`$E=mc^2$`/`$$...$$`、Mermaid SVG、相对图片、代码块复制、暗色 `.hljs`。

新增回显点时按此表选组件；新增 Markdown 能力必须收敛到 `useMarkdownRenderer` 单一入口并补能力测试与真实浏览器验收，不得在页面内各写一套。

## 十、首屏分包与按需加载（强制）

**规则**：

1. **懒加载大库不得命名 manualChunks**：`manualChunks` 返回命名 chunk 会让 Rollup 把它当共享块，把公共符号（vue 等）提升进去，首屏 chunk 反而静态 import 它。monaco、mermaid 等必须 `return undefined` 交给默认分包（`ui/vite.config.ts` 内有注释与事故记录）。
2. **只被懒加载页面/交互使用的重库不得进入兜底 `vendor`**：兜底 vendor 同时含首屏必需库，任何被打进 vendor 的懒加载库都会被首屏一并下载（2026-11-27 实测：`@vue-office/*` 把 vendor 撑到 1.9MB(gzip)）。重库列在 `manualChunks` 里显式 `return undefined`。
3. **交互触发的重组件必须异步**：文件预览（docx/xlsx/pdf/pptx）、代码编辑器（monaco）、流程图布局（elk/dagre）、mermaid 等，页面通过 `defineAsyncComponent` / `await import()` 延后到真正使用时加载；四个文档渲染库还要按扩展名分别异步（预览 docx 不下载 pdf/xlsx/pptx）。
4. **首屏预算**：首屏（entry + 静态 imports）JS ≤ **1200KB(gzip)**，且不得含上述重库。

**守门（构建即拦截）**：`ui/scripts/check-first-screen-bundles.mjs`

- 数据来源：`vite.config.ts` 的 `emit-chunk-modules` 插件输出每个 chunk 真实包含的 node_modules 模块 + Rollup manifest 的静态/动态依赖边（**不做内容字符串猜测**，避免动态 import 字符串误报）。
- 检查项：首屏静态闭包无重库、首屏 gzip 体积、所有动态入口（页面/懒加载组件）的静态闭包不得含「只应按需」的重库；monaco 仅允许脚本内白名单的编辑器页面，echarts/cytoscape 作为图表/图谱页面预期项只提示不失败。
- 接入：`npm run build` 的 `postbuild`、`npm run build:desktop` 的 `postbuild:desktop` 自动执行；也可手动 `npm run check:bundles`。失败时按输出修复，**不得调高阈值或删除规则来放行**。
- 2026-11-27 修复后实测：Web 首屏 **851KB(gzip)** / 22 chunks（修复前 3.7MB）；桌面构建首屏 815KB(gzip)。

## 十一、路由跳转引用（强制）

- **`name` 必须已定义**：所有 `router-link :to`、`router.push/replace/resolve` 的 `name` 必须在 `src/router/index.ts` 定义。指向不存在的路由名会在**渲染期**抛 `No match for ...`，直接中断整棵组件树——表现为「内容区白屏、侧边菜单还在」。2026-11-27 事故：管理端应用详情页的 `PresetPromptTextarea` 写死 `space-apps-prompt-compare`（该路由名从未定义），点开应用详情即白屏。
- **跨端组件用对 realm 的 name**：管理端组件禁止引用 `space-*`（用户端）路由；共享组件（`shared/`）如确需跨端跳转，必须按 `isAdminRoute(route.path, route.meta)` 分支到对应 realm 的路由名。工作流编辑器仅在管理端可用，其「创建工具」统一指向 `admin-tools`。
- **守卫**：`src/router/__tests__/route-names.spec.ts` 静态扫描全仓 `name: 'kebab-case'` 引用，未定义或管理端引用 `space-*` 直接失败；非路由的 kebab 值（如技能 `source_key` 示例 `my-skill-v1`）集中在测试的 `NON_ROUTE_NAMES` 白名单维护。新增/重命名路由时必须同步跑该测试。

## 十二、窗口大小适配（响应式与常驻横向滚动，强制）

小窗口（1024×700、800×600、390×844）下不得出现「内容被裁掉、必须把长页面滚到底才能拖横向滚动条、固定宽弹层溢出屏幕」三类问题。2026-12-17 全站路由浏览器审计后的落地约定如下。

### 1. 布局基座（`admin/layouts/AdminLayout.vue`）

- 视口宽度 ≤ **1180px**：管理端侧栏自动收起为 72px 图标栏（可点收起按钮临时展开），内容区获得完整宽度；≤ **1023px** 收紧顶栏与内容区 padding；≤ **768px**（`is-mobile`）侧栏改为左侧抽屉（顶栏出现菜单按钮、遮罩点击关闭），主区单列。
- 顶栏允许换行（`flex-wrap`），账号信息文字 `min-width: 0` 省略；页面内容区 `.admin-content` 保持唯一纵向滚动容器。
- 任何页面根容器若是 `display: grid` 且内部有宽表格/长内容，必须写 `grid-template-columns: minmax(0, 1fr)`（否则隐式 `auto` 轨道会被子项 min-content 撑宽，导致整页出现横向滚动条）。
- 用户端页面级滚动继续统一走 `AppPageScroll`；页面自带的列表内滚动区（如商店列表）用 `scrollbar-thin` 显示可见细滚动条，**禁止 `scrollbar-w-none` / `scrollbar-hide` 隐藏。**

### 2. 宽表格横向滚动壳（`shared/components/AppTableScroll.vue`）

- **用途**：解决「长表格的横向滚动条被压在表格最底部，不滚到页面底部就拖不到」。把宽表格（普通 `<table>` 的 `overflow-x-auto` 包装，或 Arco `<a-table :scroll="{ x }">`）包进 `<AppTableScroll>`，组件会自动识别内部真正的横向滚动容器，隐藏其原生横向滚动条，并在下方渲染一条 `position: sticky; bottom: 0` 的常驻滚动条，与内容区滚动位置双向同步；滚动到表格任意位置都能直接拖动。
- **必须接到 `AppTableScroll`**：凡是列宽在窄窗口会超出容器的表格都应收敛到该组件（现有页面：用户/客户管理、审计日志、路由日志、任务质量、模型池、OpenAPI 契约、套餐/订单/退款/对账、回收站/存储、工具凭证/计费、路由建议、模型供应商、子池定义/Agent 路由/工具治理、知识库文档列表、定时任务、会员中心、公开应用 API Key 列表等）。
- **祖先不能截断 sticky**：包裹层若需要裁剪越界内容，使用 Tailwind `overflow-clip`（`overflow: clip` 不建立滚动容器）替代 `overflow-hidden`；Arco Tabs 内容区在 `main.css` 已全局改为 `overflow: clip` 且激活 pane `overflow: visible`，放在 Tab 内的表格同样生效。
- **表格列宽不能被挤成一字一行**：Arco 表格要给短列显式 `width` 并把 `:scroll.x` 设为列宽合计；原生表格给 `min-w-[...]` 与必要列的 `whitespace-nowrap`（长文本列保留换行/截断）。`arco-spin` 上写 `class="block"` 会因 Arco 未分层样式压过 Tailwind 工具类而保持 `inline-block`，已在 `main.css` 统一纠正，不要在页面另写补丁。

### 3. 弹层 / 抽屉视口钳制（`shared/assets/styles/main.css`）

- 全局兜底：`.arco-modal { max-width: calc(100vw - 32px) }`、`.arco-modal-body { max-height: calc(100vh - 220px) }`、`.arco-drawer { max-width: calc(100vw - 24px) }`；≤640px 进一步收紧（弹窗左右 16px、抽屉满宽、body `calc(100vh - 140px)`）。
- 页面自建 `fixed inset-0` 弹层（如公共 AI 配置、提示词对比/模型配置、优化建议浮层）必须在面板 class 上写 `max-w-[calc(100vw-32px)]` 并限制 `max-h` 内部滚动；不得只给固定 `w-[480px]` / `w-[620px]`。
- 窄屏下多栏页面按断点堆叠并保留块级滚动（应用详情编辑页 ≤1180 堆叠；数据集详情 ≤1024 分区导航置顶可滚动；应用发布页 `table-fixed` + 列宽百分比 + 操作区 `flex-wrap`；应用商店/登录页等表单与卡片工具栏 `flex-wrap`）。

### 4. 审计与回归

- 改动布局/表格/弹层后，用浏览器在 1024×700、800×600、390×844 覆盖用户端、管理端、移动端主路由，检查：页面根 `scrollWidth` 是否超出视口、`overflow-x: hidden` 是否裁切真实内容、原生横向滚动是否仅出现在 `AppTableScroll` 常驻条处理不到的短条（可改为 `flex-wrap`），以及 `.app-table-scroll` 的滚动条在滚动到表格时是否吸附在视口底部并与内容同步。
- 新增共享组件/工具：`shared/utils/horizontal-scroll.ts`（滚动容器探测纯逻辑）、`shared/components/AppTableScroll.vue`；单测在 `shared/utils/__tests__/horizontal-scroll.spec.ts`、`shared/components/__tests__/AppTableScroll.spec.ts`。
