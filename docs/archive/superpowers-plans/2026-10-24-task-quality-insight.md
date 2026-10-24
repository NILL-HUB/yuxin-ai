# 任务质量看板（管理端）实施计划

- 日期：2026-10-24
- 状态：已完成（2026-10-24）
- 前置：质量信号 P0/P1 已落地（`task_episode`、`message_feedback`、纠正/重问/归因）。

## 1. 目标

把已沉淀的质量信号变成管理员可读的视图：哪类任务在变好、哪类在变坏、失败归因分布如何。
不做自动改进（P2），只做「看得见」。

## 2. 范围

### 本期

- 后端 4 个只读接口（挂在既有 `/admin/routing-quality` 命名空间下，复用 `routing_quality:read`，
  不新增权限点）：
  - `GET /admin/routing-quality/task-episodes/overview`：KPI（总量、终态分布、解决率、负反馈率、
    工具失败率、平均耗时/工具数）
  - `GET .../task-episodes/trend?bucket=day`：按天分桶的终态趋势
  - `GET .../task-episodes/distribution?dimension=outcome|attribution|task_category`：维度分布
  - `GET .../task-episodes`：分页明细（按终态/归因/分类/时间过滤）
- 前端 1 个页面 `/admin/routing-quality/task-quality`：KPI 卡 + 趋势 + 分布 + 明细表。
- 中英文 i18n、admin 菜单入口。

### 非目标

- 自动调优、提案队列、A/B（P2）。
- 用户级隐私字段展示（明细只展示归一化任务指纹，不展示原始对话正文）。

## 3. 设计

### 3.1 数据口径

- 解决率 = `resolved / total`；负反馈率 = `negative / feedback_total`；
  工具失败率 = `sum(tool_failures) / sum(tool_calls)`。
- `pending` 是「正常结束但尚未被后续信号确认」——趋势图单列，不并入成功或失败。
- 归因分布只统计非空 `attribution`。

### 3.2 隐私与容量

- 明细只返回 `task_signature`（归一化文本，截断 120 字），不返回原始 query；
- `user_reaction` 原样返回（含反馈原因/纠正词），供管理员定位问题；
- 全量聚合走 SQL，明细分页上限 100/页。

### 3.3 复用

- 权限：`/admin/routing-quality/**` 的 GET 已自动映射 `routing_quality:read`，无需改 `support.py`；
- 时间窗归一复用 `RoutingLogService._normalize_window`（单一实现，不复制）；
- 分页结构沿用 `list/paginator` 约定。

## 4. 实施步骤

| # | 内容 | 验收 |
|---|---|---|
| 1 | `QualityInsightService` + schema + 4 路由 | 单测：聚合口径、时间窗、维度白名单、分页 |
| 2 | DI 绑定 | `injector.get` 可解析 |
| 3 | 前端页面 + service + 路由 + 菜单 + i18n | `vue-tsc`、i18n parity 通过 |
| 4 | 文档同步 + 提交 | 03 模块文档补看板入口；计划归档 |

## 5. 验收

- 有 `task_episode` 数据时，overview 各率值与手工 SQL 一致。
- 无数据时返回全 0，不报错。
- 非 `routing_quality:read` 角色访问返回 403。
- 前端页面能按时间窗切换并展示 KPI/趋势/分布/明细。

## 6. 落地结果（2026-10-24）

| 提交 | 内容 |
|---|---|
| `05cefa65` | 后端 `QualityInsightService` + 5 个只读接口（overview/trend/distribution/page/message-feedback） |
| `208d5e23` | 前端 `/admin/routing-quality/task-quality`（KPI/趋势/分布/明细） |

入口：`GET /admin/routing-quality/task-episodes/overview|trend|distribution`、
`GET /admin/routing-quality/task-episodes`、`GET /admin/routing-quality/message-feedback`；
页面 `/admin/routing-quality/task-quality`（观测中心菜单）。

测试：后端 7 条聚合单测；前端 `vue-tsc`、i18n parity、AdminLayout/auth-guard 37 条通过。
