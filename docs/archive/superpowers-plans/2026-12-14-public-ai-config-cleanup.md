# 公共 AI 配置清理：工具相关条目移出模型绑定目录

> 状态：**已落地**（2026-12-14，提交 `63d3e130` + `e381f12b`）｜ 用户决策已确认
> （工具不应出现在公共 AI 配置；计费开关只用工具管理里那套实现）

## 1. 问题（已核实）

公共 AI 配置页出现 4 张“工具”卡片：`builtin_tool` / `mcp_tool` / `skill_run` / `api_tool`。

- 它们不是 AI 功能：全仓 `get_feature_model(<这4个key>)` 调用数为 0；
- 它们只在计费链路被读取：`tool_billing_wrapper` / `api_tool_billing_service` 把 key 传给
  `charge_resource` → `feature_billable()` 只读 `billable`；
- `model_config_id` / `enabled` / `fallback_tier` 对它们是死字段；
- 2026-12-03 为修复“工具从未扣费”补登记，`model_type=chat` 复用页面筛选，
  12-14 一键配置把 chat 类型批量绑定后，3 行被误绑 `deepseek-v4.1-flash`（`last_called_at` 全空）。

结论：应保留计费开关能力，但移出公共 AI 功能目录/页面/一键配置/模型绑定语义。

## 2. 方案（不新建计费存储，复用同一张表与同一个动态闸门）

1. 用**现有字段**区分，不加列：
   - AI 功能：`_BUILTIN_FEATURES`，由 `get_feature_model` 消费模型绑定；
   - 工具计费开关：`TOOL_BILLING_SWITCHES`，`feature_category='tool'`、
     `model_type='billing'`，只被 `feature_billable` 读取。
2. 迁移：4 个工具 key 置 `model_type='billing'`、定向清空历史误绑的
   `model_config_id`；保留 `billable`，计费闸门不变。
3. 后端：
   - `_BUILTIN_FEATURES` 只保留 AI 功能（50 → 46），新增 `TOOL_BILLING_SWITCHES`；
   - `list_all_features()` 只返回 AI；新增 `list_tool_billing_switches()`；
   - 一键配置（预览/执行）排除 `feature_category='tool'`；
   - 公共 AI 单行更新对工具行拒绝模型/档位写入，只允许 `billable`
     （工具管理页复用同一个更新入口，不造第二套开关实现）；
   - `get_feature_model()` 显式拒绝工具 key；billable 写入后清
     `feature_billable` 缓存（该函数此前零调用）。
4. API：新增只读 `GET /admin/tool-billing-switches`（供工具计费页取 4 个开关）；
   写入复用 `PATCH /admin/public-ai-features/<key>`，不新增平行写入口。
5. 前端：
   - 公共 AI 页移除“工具”分类与相关卡片；一键配置预览不再包含它们；
   - 工具管理 → 凭证与计费 → “谁来付钱”由原来的 API 工具单开关扩展为 4 类
     （API 工具/联网搜索、内置工具、MCP、技能/CLI），仍是同一套 UI/接口。
6. 文档：
   - `docs/prd/modules/07-public-ai-config.md`：计数 50→46、billable 17→13、
     工具章节改为“不属于公共 AI 配置”的计费开关；
   - `docs/prd/architecture-design.md` 相关计数与口径同步。

## 3. 明确不做

- 不新建 `tool_billing_switch` 表或第二套 billable 读取逻辑：`feature_billable` 仍是唯一动态闸门。
- 本轮不动生成类（`image_generation`/`video_generation`/`tts`/`asr`/`ocr`）与 `digital_human`：
  它们同样没有 `get_feature_model` 消费点，但计费归属页面归属需单独决策，另立计划。

## 4. 验收（已通过）

- 迁移后：4 行 `feature_category=tool`、`model_type=billing`、`model_config_id IS NULL`；
  公共 AI 目录 46 条（DB 实测分类不含 tool）。
- 公共 AI 列表/一键配置 API 不再返回或影响 4 个工具 key；实测预览 `updated=38/skipped=8`、
  工具行 0 条。
- 工具计费页可独立切换 4 类开关；写入走同一 PATCH，改后清 `feature_billable` 缓存。
- 测试：公共 AI/工具计费/迁移图/管理端路由 51+8 项通过；前端全量 267 文件 / 1446 用例通过；
  `npm run build` 首屏守门通过；API 契约 `generate` + `check` OK；迁移图单 head。
