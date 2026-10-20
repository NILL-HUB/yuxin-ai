# 列表分页与滚动条统一：实施计划

- **状态**：已落地（2026-10-21）。触发：用户反馈「用户端和 admin 端很多地方缺少滑动条和分页逻辑，需要全部抽象成统一组件复用」。
- **范围**：前端 `ui/`（admin + 用户端列表页），以及为补齐审批历史分页所需的 `tool-confirmations` 后端分页参数。

---

## 一、现状量化（实测）

| 测量项 | 实测结果 | 判读 |
|---|---|---|
| admin 端分页条 | 24 个视图手写 `<a-pagination>` | 同一逻辑重复 24 份 |
| admin 端分页 handler | 38 处 `onPageChange` / `handlePageChange`；14 处 page-size handler | 命名两套、参数不一致（部分缺 `show-page-size` / `page-size-options`） |
| 用户端有分页 | `space/files`、`space/recycle-bin`、`space/schedules`、`membership`、`openapi/api-keys` | 各自维护 `page`/`pageSize`/`total` |
| 用户端无分页 | `space/approvals`（后端全量返回）、`space/my-apps`（全量 + 前端过滤）、`home/ConversationSearchView`（limit 50）、`space/devices`（全量） | 列表增长后无法翻页 |
| 页面滚动容器 | 用户端 15+ 页各自写 `overflow-y-auto`；根容器 class 三种写法混用 | 无统一滚动条样式与滚动条留白 |
| 隐藏滚动条 | 全仓 73 处 `scrollbar-w-none` / `scrollbar-hide` | 「缺少滑动条」的直接原因 |
| 表格横向滚动 | `a-table` 仅 3 处设置 `:scroll="{ x }"` | 宽表在窄容器内被压缩换行 |

**判定**：分页属于「轮胎 + 大量补丁」——`a-pagination` 是唯一底层能力，但状态机与 handler 在每个页面重复实现；滚动条则是「补丁组成的轮胎」——没有任何权威页面壳，各页自写 `overflow-y-auto` 与隐藏滚动条。处置为**收敛到单一入口**，不新建平行机制。

## 二、统一组件（单一权威）

| 产物 | 位置 | 职责 |
|---|---|---|
| `usePagination` | `ui/src/hooks/use-pagination.ts` | 统一 `current_page` / `page_size` / `total` 状态机；翻页、改页大小（自动回第 1 页）、越界回退；本地分页切片 |
| `paginationFromFilters` | 同上 | 把既有 `filters` / `paginator` ref 适配成 `page` / `pageSize` ref，迁移期零结构改动 |
| `AppPagination` | `ui/src/components/AppPagination.vue` | 基于 `a-pagination` 的分页条基座：统一 `show-total` / `show-page-size` / 页大小选项 / 对齐 / 跳页 |
| `AppPageScroll` | `ui/src/components/AppPageScroll.vue` | 页面滚动壳：统一根容器（`h-full min-h-0 overflow-y-auto`）、最大宽度、内边距、**可见细滚动条** |
| `.scrollbar-thin` | `ui/src/assets/styles/main.css` | 全局可见细滚动条工具类；`.admin-content` 应用，替代原生粗滚动条 |

约定：

- 新增列表页必须使用 `AppPagination` + `usePagination`，禁止再手写 `<a-pagination>` 与页内 `onPageChange`。
- 页面级滚动必须使用 `AppPageScroll`（用户端）或沿用 `.admin-content`（admin 端）；禁止再用 `scrollbar-w-none` 隐藏列表页滚动条。
- 后端不返回分页信息的列表（审批、我的应用、搜索）走 `usePagination` 的本地分页模式；数据量会持续增长的审批列表同时补后端 `current_page` / `page_size`。

## 三、实施步骤

1. 基础设施：`usePagination` + `AppPagination` + `AppPageScroll` + `.scrollbar-thin`。
2. admin 端 24 个视图迁移：模板换 `AppPagination`，脚本用 `usePagination`（保留各页 `load` 函数）。
3. 用户端：`approvals` 补后端分页；`my-apps`、`ConversationSearchView` 补本地分页；主要列表页换 `AppPageScroll`。
4. 宽表格补横向滚动（列数 ≥ 8 或显式列宽的表格）。
5. 校验：`npx vitest run src/i18n/__tests__/parity.spec.ts`、相关视图单测、`npm run build`。
6. 文档：`docs/README.md` 不改导航（无新文档），更新 `AGENTS.md` 前端组件抽象清单与 `docs/prd/architecture-design.md` 前端约定（如已有对应章节）。
