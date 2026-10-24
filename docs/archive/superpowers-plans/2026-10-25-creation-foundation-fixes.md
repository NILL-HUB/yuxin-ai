# 创建能力地基修复（阶段 0）实施计划

- 日期：2026-10-25
- 状态：已完成（2026-10-25）
- 依据：`docs/research/2026-10-24-agent-self-creation-feasibility.md` 阶段 0

## 1. 目标

在给指挥官任何"创建"能力之前，先修掉会让创建物不可用/不可控的地基问题。
本期只做纯修复，不引入创建权限。

## 2. 范围

| # | 修复 | 验收 |
|---|---|---|
| A | 管理端应用发布接口 `POST /admin/apps/<id>/publish` | 能真正创建 `AppConfig`、写 `app_config_id`、状态 published；默认不公开；写审计 |
| B | 禁止 `PATCH /admin/apps/<id>` 直接改 `status=published` | 伪发布被拒并提示走发布接口 |
| C | 工作流草稿校验对齐 `WorkflowConfig`；发布要求 `is_debug_passed` | 坏图不能保存/发布；未 debug 不能发布 |
| D | `tool_call_name` 创建时自动生成 + 校验；工作流工具按账号过滤 | 空名不再入库；跨账号同名不互相加载 |

### 非目标

- 平台级应用（`account_id=NULL`）的完整编辑链（单独修复）。
- fork 复制完整性、`is_system` 保护缺口、`offline` 越界状态。
- 指挥官创建/提案/自动发布。

## 3. 设计

### A. 管理端发布

`AppService.publish_draft_app_config_for_admin(app_id, *, share_to_square=False, admin_user_id=None)`：

1. `_get_app_for_admin` 取应用；
2. `account_id` 为空 → `FailException("平台级应用缺少归属账号，暂不支持发布")`（平台级修复前明确拒绝，而不是 500）；
3. 复用 `publish_draft_app_config(app_id, owner_account, share_to_square)`（唯一发布实现）；
4. 写审计 `action=app_publish`（失败不阻断）；
5. 默认 `share_to_square=False`——管理端发布不应自动进广场。

路由挂 `app:update`（POST 子路径默认映射），`_resolve_admin_operator` 鉴权。

### B. 禁止伪发布

`AdminAppService.update_app` 在 `status == "published"` 且当前不是 published 时抛
`FailException`，提示走发布接口。已是 published 的幂等更新放行。

### C. 工作流校验与 debug 门禁

> 落地时调整：草稿保存**保持宽松**（允许半成品），全量校验只放在发布门禁上，
> 避免「画到一半不能保存」破坏编辑体验。

- `publish_workflow`：`is_debug_passed` 不为 True → 拒绝，提示先调试；
  `debug_workflow` 本身会跑 `WorkflowConfig` 全量校验（唯一 start/end、可达、无环、引用前置）。
  发布成功后保留 `is_debug_passed=True`（不再重置为 False，否则每次发布都要重新 debug）。
- `_validate_graph` 的节点映射补齐 `iteration` / `sub_workflow` / `intent_classifier`
  （此前保存这三类节点直接报「不支持」）。
- `rollback_workflow_version`：保持原有「回滚后置 `is_debug_passed=False`」（历史图未在当前环境调过）。

### D. 工具名

- `create_workflow`：`tool_call_name` 为空时由工作流名生成（保留合法字符、
  截断 40、同账号冲突加 4 位后缀、无可用字符回退 `wf_<8hex>`）；显式名做正则校验。
- `update_workflow`：空值不覆盖已有名；非空校验格式与同账号唯一。
- `get_langchain_tools_by_workflow_ids(..., account_id=None)`：传 account 时只加载
  「该账号 + 平台级 `NULL`」的工作流。调用方 `build_runtime_tools_for_config` 传入 `account.id`。

## 4. 实施顺序

A → B → C → D，每项独立提交；每项先写失败测试再实现。

## 5. 验收

- `POST /admin/apps/<id>/publish` 后 `app.status=published`、`app_config_id` 非空、
  默认 `is_public=false`；审计有 `app_publish` 行。
- `PATCH status=published` 被拒绝并提示接口。
- 未 debug 发布失败；debug 后发布成功且 `is_debug_passed` 保持 True。
- 创建空 `tool_call_name` 自动生成合法名；跨账号同名工作流不会同时出现在子代理工具里。

## 6. 落地结果（2026-10-25）

| 提交 | 内容 |
|---|---|
| `228435e9` | 应用发布唯一入口 + 禁止伪发布 |
| `faa3bee0` | 工作流发布调试门禁、节点映射补齐、工具名生成与校验、账号隔离 |

测试：应用发布 6 条、工具名 6 条、发布门禁 1 条；创建地基相关回归 151 条通过。
两个历史测试名与断言矛盾（`should_raise_when_not_debug_passed` 实际断言不 raise）已对齐。

未做（后续）：平台级应用编辑链、fork 复制完整性、`is_system` 保护缺口、
工作流 `offline` 越界状态、指挥官创建/提案/自动发布。
