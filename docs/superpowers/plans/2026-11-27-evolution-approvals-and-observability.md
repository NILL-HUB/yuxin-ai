# 自进化治理收口：审批独立页 + 观测整合页

- 日期：2026-11-27
- 状态：已完成（2026-11-27）
- 背景：当前 App 提案审批只有移动端收件箱（桌面 `/admin/agent-proposals` 仅 redirect），工具提案审批同样在移动收件箱；自进化观测页只覆盖 App，工具观测散落在工具目录三个页签里。用户要求：App 审批 PC 也做一份、工具审批合并到一起、两种观测整合到一起。

## 1. 目标信息架构（已确认）

- **拆成两个独立 PC 页面**（用户选择）：
  1. `/admin/evolution/approvals` 自进化审批：App 提案 + 工具提案统一列表与审批
  2. `/admin/observability/agent-evolution` 自进化观测：App + 工具双页签 + 总览
- 工具目录的「获取提案」页签**保留**（只读 + 回滚 + 「去审批」跳转）。
- 移动端收件箱 `/admin/m/inbox` **保留**（还有其他待办类型）。

## 2. 后端

**无新增接口**，复用：

- App 提案：`GET /admin/agent-proposals`（`app:read`）、`POST .../<id>/approve|reject`（`app:update`）
- 工具提案：`GET /admin/tool-proposals`、`GET .../stats`、`POST .../<id>/approve|reject|rollback`（`tool_governance:read|manage`）
- 工具缺口：`GET /admin/capability-gaps`
- 工具生命周期：`GET /admin/tool-lifecycle/records`、`GET /admin/tool-lifecycle/config`
- App 观测：`GET /admin/agent-evolution`

审批页统一列表由前端并发拉取两类提案（各 100 条上限）后合并、排序、分页；数据量小，无需新增聚合接口。

## 3. 审批页（`EvolutionApprovalsView.vue`）

- 顶部指标：待审批 App 提案 / 待审批工具提案
- 筛选：类型（全部 / App / 工具）、状态（待审批默认 / 已通过 / 已驳回 / 全部）、关键词
- 统一列表行：类型标签 / 标题 / 来源 / 档位与风险（工具）/ 创建时间 / 状态 / 操作
- 详情弹窗：
  - App：requirement、草稿配置（名称/描述/工具与知识库数量）、相似 Agent
  - 工具：缺口描述、档位、风险、候选与安装源、观察期
- 操作：批准 / 驳回（App 带意见、工具带原因），按权限显示（`app:update` / `tool_governance:manage`）
- 状态语义：App `pending/created/failed/rejected`；工具 `pending/auto_approved/approved/applied/rejected/rolled_back/denied_duplicate`

## 4. 观测页改造（`AgentEvolutionView.vue`）

- 顶部总览：App 4 卡（已沉淀/发布/进化次数/解决率）+ 工具 4 卡（能力缺口簇、提案总数、观察中、已淘汰）
- 子页签：
  - **App 进化档案**：现有列表（不改逻辑）
  - **工具进化档案**：能力缺口列表、提案分布 + 最近提案、生命周期淘汰记录 + 阈值摘要
- 加载用 `Promise.allSettled`，工具区块失败只影响局部并提示重试。

## 5. 路由 / 导航

- 新增路由 `evolution/approvals`（name `admin-evolution-approvals`）
- `agent-proposals` → `/admin/evolution/approvals?type=agent_proposal`
- `tool-proposals` → `/admin/evolution/approvals?type=tool_proposal`
- 侧边栏「观测中心」新增「自进化审批」（`anyPermissions: ['app:update','tool_governance:manage']`），保留「自进化观测」
- 工具目录提案页签链接从 `/admin/m/inbox?type=tool_proposal` 改为新审批页

## 6. 测试与文档

- 组件测试：审批页列表合并/筛选/批准调用；观测页工具区块渲染
- `route-names.spec.ts`、i18n parity、`vue-tsc`
- 文档：`docs/prd/modules/01-agent-tool-pool.md` 补审批/观测入口说明
