# 公共 AI 计费覆盖：把记账上移到 LLM 层（配置驱动，零硬编码）

- 状态：**已落地（2026-12-14，提交 `73912e73`）**
- 落地结果：`_feature_key` 打标（get_feature_model + from_model/_with_transform 继承）；
  proxy 出口统一记账（invoke 从 AIMessage、stream/astream 旁路末 chunk usage）；
  `chat()` 注入 model_failover_context（account+message）；`feature_billable` 60s 缓存；
  排除清单防重复扣费；conductor 走统一记账。
- 动态验收：conductor billable=true → 事件+扣 1 算力（账单一致）；改 false → 不记不扣；
  改回 true → 立即恢复；thought_summary 流式记账生效；排除清单三 feature 零重复事件。
- 遗留（非本计划范围）：`tag_assignment`/`rerank_fallback`（admin 建档/检索链路）
  仍靠显式记账，调用方未传 account_id 时漏账 → 属接线死链，后续单独修。
- 背景：用户口径「不要硬编码当前计费条目，要动态——配置里改成系统承担就不进计费列表，
  改成用户承担就进」。当前 `billing_usage_event` 只覆盖**主动调用 `charge_for_feature`
  的 feature**，其余 `billable=true` 的 feature（`thought_summary` / `tag_assignment` /
  `rerank_fallback` / `conductor`）**调用点没调扣费**，配置改了也不生效。

## 1. 现状（代码核实）

| 环节 | 事实 |
|---|---|
| 扣费入口 | `internal/core/agent/usage_utils.py::charge_for_feature`（已具备**动态闸门**：查 `feature_billable`，billable=false 不扣不记；扣费成功同步写 `billing_usage_event`，见 `bd08b1aa`） |
| 是否被调用 | **由各调用点决定**：`vision_analyze`（`vision_invoke.py`）、`conversation_summary`（`conversation_service.py`）、`prompt_optimization`（`ai_service.py`）**有调**；`thought_summary` / `tag_assignment` / `rerank_fallback` / `conductor` **没调** |
| LLM 实例 | `LanguageModelService.get_feature_model(feature_key)` 返回 llm，**未携带 feature_key** |
| usage 采集 | `LanguageModelService.stream()` 内部有 token 统计与 failover 上报；`LLMActivityProbe.invoke_structured_with_probe` 也拿得到 `usage_metadata` |
| 账户上下文 | `model_failover_context.model_failover_scope(account_id=…)` 已是现成的 ContextVar |

## 2. 目标形态（单一权威）

```
get_feature_model(feature_key)  →  object.__setattr__(llm, "_feature_key", feature_key)
LanguageModelService.stream() 的 usage 采集处（所有 LLM 调用的必经点）
    feature_key = getattr(llm, "_feature_key", "")
    account_id  = model_failover_context 的 ContextVar
    charge_for_feature(credit_service, account_id, feature_key, total_tokens,
                       model_id=…, input_tokens=…, output_tokens=…)
       └─ 内部动态闸门：billable=false → 不扣不记；true → 扣费 + 写 billing_usage_event
```

- **feature 名单零硬编码**：是否计费只看 `public_ai_feature_config.billable`；
- **不重复扣费**：已在调用点显式扣过的 feature（如 `direct_answer`/`single_agent` 走
  `BillingUsageAggregator`）必须排除，避免 LLM 层再扣一次 → 用 `_feature_key` 白名单
  **排除「已由 aggregator 结算」的 entry 级 feature**（`assistant_agent` / `direct_answer`）；
- `conductor` 的 `billable` 由管理员配（用户要求「应计入」→ 设 true），**代码不改名单**。

## 3. 实施步骤

| # | 任务 | 验收 |
|---|---|---|
| 1 | `get_feature_model` 三处 return 前附加 `_feature_key`（`object.__setattr__`，无侵入） | 单测：`getattr(llm, "_feature_key") == feature_key` |
| 2 | `stream()` 的 usage 采集处调用 `charge_for_feature`（排除 aggregator 已结算的 feature） | 跑一轮对话：`billing_usage_event` 里同时出现 `single_agent` 与 `conductor`（billable=true 时） |
| 3 | 管理员把 `conductor.billable` 改 false → 再跑一轮 | `conductor` 事件消失、credit 不再扣；改回 true 立即恢复（**动态**验收） |
| 4 | 对 `thought_summary` / `tag_assignment` / `rerank_fallback` 各跑一次真实触发 | 三者按配置出现/消失 |
| 5 | 回归：`vision_analyze` / `conversation_summary` / `prompt_optimization` 不重复扣费 | `billing_usage_event` 每 feature 单条、`actual_credits` 与扣费一致 |

## 4. 风险

- **重复扣费**：entry 级 feature 已由 `BillingUsageAggregator.final()` 结算 → 步骤 2 必须
  显式排除，并在单测里锁定「同一 run 同一 model 只结算一次」。
- **上下文缺失**：后台任务（记忆抽取/摘要）不在 `model_failover_scope` 内 → `account_id`
  为空时按「系统承担」处理（不扣、可选记录成本），不要报错。
- **性能**：每次 LLM 调用多一次 `feature_billable` 查询 → 加进程内 60s TTL 缓存
  （admin 改配置后最多 1 分钟生效，可接受；缓存 key 含 feature_key）。

## 5. 与「指挥官换强模型」的关系

步骤 2 落地后，「指挥官 vs 执行」的 token 占比可直接按 `source_type` 聚合：

```sql
select source_type, sum(input_tokens+output_tokens) as tokens, sum(actual_credits) as credits
from billing_usage_event
where created_at > now() - interval '7 days'
group by 1 order by 2 desc;
```

在此之前，**只有**已在调用点显式扣费的 feature 有数据，`conductor` 完全缺失——换模型
决策必须等这一步完成后再用真实占比，不要用估算。
