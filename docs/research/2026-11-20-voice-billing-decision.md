# 实时语音计费接入方案（待决策）

> 非权威区（`docs/research/`）：本文是**方案选项**，不代表已实现。当前状态：用量已落库、**未计价**。

## 1. 现状

| 项 | 状态 |
|---|---|
| 用量采集 | ✅ 豆包每轮返回 `UsageResponse`（input/output/cached text+audio tokens），归一写入 `billing_usage_event`（`source_type=voice_s2s`、`model_id=doubao-realtime`、`quantity`=三类 token 之和、`cost_credits=0`） |
| 计价 | ❌ 未接入。`billing_unit` 现有枚举是 `call` / `second` / `image`，没有 token 单位 |
| 扣费 | ❌ 不扣用户算力（语音成本由平台承担） |
| 可见性 | 管理员可在 DB/报表查 `billing_usage_event`；**无 admin 页面** |

## 2. 为什么不能直接复用现有计价

统一计费内核（`charge_resource`）按「资源行 + billing_unit」计价：

- `call`：每次调用固定价（如搜索 0.02 元/次）
- `second`：按时长（数字人按秒）
- `image`：按张

豆包语音是 **token 计价**（输入音频 token / 输出音频 token / 文本 token 单价不同），且供应商按人民币计费，平台算力是 credits——中间需要一次「人民币 → credits」的定价。

## 3. 方案选项

### 方案 A：按次计费（最简单）

- 每轮语音会话（`StartSession` 到 `TTSEnded`）计 1 次
- 资源行 `billing_unit=call`，单价由 admin 配置（如 0.05 元/轮）
- 优点：无需 token 换算、与搜索计费同构
- 缺点：长回答/长对话与短问答同价，成本覆盖不均（用户说 10 分钟与 10 秒同价）

### 方案 B：按 token 折算（最贴近成本）

- 新增 `billing_unit=voice_token`（或复用 token 计费路径）
- admin 配置输入/输出 token 单价（元/千 token），平台按「人民币成本 × 加价率」换算 credits
- 优点：成本精确、与模型计费口径一致
- 缺点：需要新增单位、定价表与换算逻辑；用户看到的是「按 token」不直观

### 方案 C：按分钟（体验友好）

- 每轮按音频时长（秒）折算，`billing_unit=second`
- 优点：用户可理解（「每分钟多少钱」）、复用数字人按秒链路
- 缺点：与供应商 token 成本不完全线性（长静音/短回答时偏差大）

## 4. 建议

**短期（本次不做，待决策）**：保持「只记录不扣费」，在 admin 增加只读用量看板（按天/账号聚合 `billing_usage_event` 的 tokens 与预估成本），先让运营看清消耗。

**中期**：方案 B（按 token 折算），因为：
1. 成本口径与供应商账单一致，不会因对话长度失真；
2. 现有 `billing_usage_event` 已按 token 记录，换算只差一张单价表；
3. 计价内核可扩展 `billing_unit=voice_token`（与 `call/second/image` 并列），不需要平行计费链路。

**落地步骤（方案 B）**：

1. 迁移：`billing_unit` 枚举加 `voice_token`；`billing_resource` 加语音资源行（或复用 `realtime_voice` 配置 section 存单价）。
2. admin：`realtime_voice` section 增 `price_per_1k_input_tokens_yuan` / `price_per_1k_output_tokens_yuan` / `credit_markup_ratio`。
3. 运行时：`RealtimeVoiceService._record_voice_usage` 计算 `cost_credits`（人民币 × 加价率 → credits）并调用 `charge_resource`（`billing_unit=voice_token`，`quantity=tokens`）。
4. 前端：计费中心显示语音条目（`source_type=voice_s2s`）。
5. 兜底：扣费失败不影响语音会话（与现有计费一致）。

## 5. 当前需要用户提供的信息

- 是否对用户收费（还是平台承担）？
- 若收费：按 token（方案 B）还是按次/按分钟（A/C）？加价率多少？
- 免费额度：每账号每日/每月赠送多少语音 token？

在上述信息确认前，建议保持「记录不扣费」。
