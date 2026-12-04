# 技能知识层重构：能力指纹 + 并列召回 + 自融合

> 状态：实施中 ｜ 2026-12-03 ｜ 用户决策已确认（并列注入、技能跟分身走）

## 1. 要解决的问题（用户原话）

1. **命中率靠字面，中文换个说法就废**：「本质是在和用户玩打地鼠的游戏」
2. **手册与执行器被当成两个独立工具**：131 个 prompt skill 与 45 个 mcp 在同一个池里
   抢 5 个名额，手册赢了就挤掉能执行的东西
3. **涌现技能完全没进对话链路**：只在自进化里用，用户对话时看不到自己的经验
4. **技能该与系统技能并列、由 Agent 自己融合**：
   > 「用户自己有一份 A-B-C 的涌现技能，系统 Skills 是 A-C-B-D，
   > Agent 实际应该按 A-B-C-D 做，补全用户缺少的 D，同时按用户的偏好做」

## 2. 实测基线（2026-12-03）

| 项 | 数值 |
|---|---|
| 工具候选总量（真实账号） | **184** |
| 其中 skill | **135（73%）** |
| 其中 mcp | 45（24%） |
| 实操时 max_tool_count | 5 |
| catalog 目录数 | 123 |
| 库内 skill 总数 | 156（prompt 131 / scf 25） |
| prompt skill 的 `manifest.tools` | **全部为 `[]`** |
| `skill_package.owner_account_id IS NULL` | 156（100% 公开） |
| 涌现技能存储 | Neo4j（按 `user_id` 天然隔离） |

结论：**73% 的候选是无法执行的纯手册**，且手册不声明自己需要什么执行器。

## 3. 核心设计

### 3.1 概念：能力指纹（capability fingerprint）

不是"给用户看的说明书"，是**给召回与判断用的内部索引**。用户不可见。

```python
SkillFingerprint(BaseModel):
    positioning: str            # 一句话：解决什么用户问题（用户视角）
    capabilities: list[str]     # 6-8 条用户会说的白话能力（中英双语）
    boundaries: list[str]       # 明确做不了什么（防误命中）
    required_capabilities: list[str]   # 需要哪些执行器（tool_id 或能力名）
```

**生成方式**：离线 LLM 读 `skill.md` 全文 → 输出指纹。
中英双语是硬要求（中文同义变体覆盖）。

### 3.2 两种技能并列，Agent 自融合

```
用户请求
  ↓
双通道并列召回（**不排序、不合并**）
  ├─ A. 系统 catalog skill（owner IS NULL，全体可见）
  └─ B. 该用户的涌现技能（Neo4j user_id = 本人；或已随分身公开）
  ↓
两份指纹共同参与 LLM 选择
  ↓
选中后**并列注入**：两份手册都进上下文
  ↓
Agent 自己融合：
   "用户习惯 A→B→C，系统提到 D（我漏了），按 A→B→C→D 做，并沿用用户偏好"
```

**关键：系统不做优先级裁决**。谁先用、怎么合并，由 Agent 判断。

### 3.3 私有性边界（硬约束）

| 来源 | 可见范围 | 实现 |
|---|---|---|
| catalog skill | 所有用户 | `owner_account_id IS NULL` |
| 用户导入 skill | 仅导入者 | `owner_account_id = 该用户` |
| 涌现技能 | **仅本人** | Neo4j `user_id` 过滤 |
| **随分身公开的涌现技能** | 该分身的使用者 | 分身审批公开后，按 `app_id` 反查 |

**技能跟着分身走**（用户明确决策）：
分身是"能力打包"，别人用你的分身时，会用你的技能，但看到的技能归属是分身。

### 3.4 名额不再被手册吃掉

```
改造前：184 候选（135 手册 + 45 执行器）抢 5 个名额
改造后：
  - 手册不单独占名额：命中 skill → 手册 + requires 的执行器 = 一整套
  - 纯方法论 skill（requires 为空）→ 不占名额，按需注入
```

## 4. 实施分五阶段

### Phase 1：能力指纹生成（离线）

- `manifest.yaml` 新增 `fingerprint` 块（可选，缺失则回退现状）
- 新脚本 `api/scripts/skill_fingerprint_bootstrap.py`
  - `--dry-run` 只打印不落库
  - `--only <key>` 单个重跑
  - 复用现有的模型档位（便宜档）
- 回填 156 个 skill

### Phase 2：涌现技能指纹

- `SkillEmergence` 在状态转 `ACTIVE` 时生成指纹（此时已有使用验证）
- Neo4j 节点新增 `fingerprint` 属性（JSON 字符串）
- template 解析出 `required_capabilities`

### Phase 3：选择器并列召回

- `ToolCandidateCollector._collect_skill_tools`：skill 候选带上指纹
- 新增 `_collect_emerged_skills(account_id)`：从 Neo4j 拉该用户的 ACTIVE 技能
- `ToolSelectorService`：
  - 召回用指纹的 `capabilities`（语义短语），不是 skill 名
  - LLM 候选表里带完整指纹，不是一句话描述
  - **不排序**：两份来源同表，由 LLM 判断

### Phase 4：执行器装载

- skill 命中后，按 `required_capabilities` 解析为 tool_id 集合
- 这些执行器与手册**一起**进工具池（占 1 个逻辑名额）
- 解析不到执行器时降级：只装载手册（不报错）

### Phase 5：私有性守卫

- 所有召回路径强制 owner 过滤（单一入口 `_skill_visibility_filter(account_id)`）
- 分身公开的例外：`app_config.skills` 引用的 skill 即使 owner 不是本人也可见
- 测试：构造两个账号，验证 A 的技能不出现在 B 的候选池

## 5. 测试矩阵

| # | 场景 | 断言 |
|---|---|---|
| 1 | 同名语义变体命中 | 「帮我记笔记」/「存到 notion」/「归档想法」都命中 notion |
| 2 | 私有性隔离 | 账号 B 的候选池不含账号 A 的涌现技能 |
| 3 | 分身公开可见 | A 的技能随分身公开后，B 用该分身时可见 |
| 4 | 并列注入 | 用户涌现 A-B-C + 系统 A-C-B-D → 两者都在上下文，不合并 |
| 5 | 名额不被吃 | 选中 1 个 skill 时，其 requires 执行器 + 手册 ≠ 占满名额 |
| 6 | 指纹缺失回退 | 旧 skill 无 fingerprint 时，行为与改造前一致 |
| 7 | 方法论技能 | requires 为空 → 不占名额，按需注入 |
| 8 | 回归 | 现有 36+15 条 dialects/image 测试不破 |

## 6. 不做什么（明确边界）

- 不做技能 marketplace / 技能间依赖图
- 不做跨用户的技能推荐
- 不改 `scf` 技能的现有执行链路（只加指纹字段）
- 不为旧数据写兼容分支（离线开发模式）：无 fingerprint 的 skill 走回退，
  回填脚本会把它们补上

## 9. 涌现技能指纹：同批产出 + **平台承担成本**（2026-12-04 修订）

### ⚠️ 本节已修订：升级**不再扣用户算力**

原方案（2026-12-03）是「升级时扣用户算力」。用户在 2026-12-04 指出两个设计错误：

> 「正常来说涌现和升级不应该都是发生在用户正在工作时吗？哪这部分计费自然就融入到
>  会话的计费流程里面了……不存在不工作的时候后台自动扣算力的情况吧」
>
> 「如果用户的技能是一个独属于自己的 Skills，升级不应该是拿到平时工作时候的语料
>  来升级它吗，为什么还会要管理员审批？」

核实结果（两个都是真的错）：

| 问题 | 实证 |
|---|---|
| 涌现跑在用户不活跃时 | `config.py` beat_schedule：`daily-consolidation` = **crontab 每日 03:00**，且遍历**所有 30 天活跃用户** |
| 升级挂在管理员审批上 | `refresh_skill_for_tools` 唯一调用方是 `tool_acquisition_service.apply()`（`/admin/tool-proposals/<id>/approve` 之后），与用户日常使用无关 |

用户决策：
> 「直接把整个记忆巩固设定成平台承担成本就可以了，这样用户完全无感知，
>  而且纯文本处理没多少成本」

### 最终方案

1. **记忆巩固全链路平台承担**：`memory_skill_emergence.billable = False`
   （与其余所有 `memory_*` feature 一致）；删除 `_charge_skill_upgrade`
   及其全部调用；迁移 `7c4d5e6f8a9b` 回退 `582c309bdee5` 的 billable=true。
2. **升级改由语料驱动**：`scan_and_emerge` 的 `existing` 分支在
   **语料积累到阶梯点时**调 `refresh_skill_for_tools` 重提模板
   （`_should_refresh_template`：3 → 9 → 27 → 81 → 243，×3 递增）。
   管理员审批那条路径保留，但只刷新模板、不扣费。

### 真机验证（2026-12-04）

| 项 | 结果 |
|---|---|
| 迁移 | `f1a2b3c4d5e8 → 7c4d5e6f8a9b`，单 head |
| DB billable | 所有 `memory_*` 均为 `f` |
| 触发升级 | 成功，`template_refreshed_at_frequency=23` 已记录 |
| **余额** | **99303 → 99303（不扣）** |
| **计费事件** | **0 条 `skill_upgrade`** |

### 原始设计（已被上述方案取代，保留供追溯）

## 9b. 涌现技能指纹：同批产出 + 升级扣费（2026-12-03 追加）

用户决策：
> 「实际上这个问题直接在升级的时候扣用户的算力升级就完事了，
>  不管在升级的同一次调用里顺带产出确实可行」

### 关键事实：自升级会重写 template

| 触发点 | 位置 | 改 template |
|---|---|---|
| 新建（首次涌现） | `scan_and_emerge` → `_extract_template` | 是 |
| **自升级**（工具装好后重提） | `refresh_skill_for_tools` | **是**（重写 template/description/required_*） |
| 证据累积 | `_update_skill` | 否（只刷 frequency/maturity） |

**若指纹只在新建时生成，自升级后它就是过期的**——会把用户导向旧流程。

### 实现

1. **创建时**：`memory_skill_extraction_prompt` 的输出 JSON 增加 `fingerprint` 块，
   `_extract_template` 在同一次 LLM 调用里解析（**零额外成本**）。
2. **自升级时**：`refresh_skill_for_tools` 用新模板的指纹覆盖旧指纹
   （同一批 JSON 已含 fingerprint，同样不额外请求）。
3. **扣费**：`_charge_skill_upgrade()` 在 `refresh_skill_for_tools` 末尾调用
   - `fixed_sell_credits=SKILL_UPGRADE_CREDITS`（默认 1 算力/次）
   - 幂等键 `skill_upgrade:{skill_id}`：重试不重复扣
   - **失败静默**：计费异常不回滚已完成的升级（钱可对账补扣，技能丢了要重跑 LLM）
   - admin/agent 主体跳过（没有 credit_account）
4. `public_ai_feature_config.memory_skill_emergence.billable` 改为 **True**。

### 未做

- 逐 token 计费：当前按次固定。要按 token 需给该 feature 建模型资源行，
  属定价策略调整，不是链路问题。

## 10. 入口（已完成）

| 能力 | 入口 |
|---|---|
| 指纹生成（离线） | `python api/scripts/skill_fingerprint_bootstrap.py [--dry-run] [--force] [--only k1,k2]` |
| 指纹服务 | `internal.service.skill_fingerprint_service.SkillFingerprintService` |
| 指纹落库字段 | `skill_package.fingerprint`（JSONB，迁移 `96a16bac7da4`） |
| catalog 候选带指纹 | `ToolCandidateCollector._collect_skill_tools()` |
| **涌现技能候选** | `ToolCandidateCollector._collect_emerged_skills()`（新增） |
| 选择器披露指纹 | `ToolSelectorService._format_tools_for_llm()`（positioning/can/cannot） |
| 关键词并入指纹 | `SkillService._derive_local_task_keywords()` + `_merge_task_keywords()` |
| 涌现技能装载 | `AssistantAgentService._load_emerged_skill_tool()`（新增） |
| 分身共享技能 | `ToolCandidateCollector._skill_ids_shared_by_published_apps()`（新增） |
| 设计文档 | 本文件 |

## 8. 实施状态（2026-12-03）

| Phase | 状态 |
|---|---|
| 1 能力指纹（字段+迁移+服务+脚本+回填） | ✅ 完成（156 个技能已回填） |
| 2 涌现技能指纹字段 | ✅ 完成（Neo4j 节点属性 + 解析） |
| 3 选择器并列召回 | ✅ 完成（涌现通道与 catalog 同表同权重） |
| 4 涌现技能装载 | ✅ 完成（与 prompt-only 同构的 loader） |
| 5 私有性守卫 | ✅ 完成（owner 过滤 + 分身共享例外） |
| 测试 | ✅ 22 条新测试 + 107 条相关测试全绿 |

## 9. 已知未做（明确边界）

### 9.1 已完成（2026-12-04 端到端真实数据验证）

真机造数据（`task_episode` 高频签名）触发 `scan_and_emerge`：

| 环节 | 结果 |
|---|---|
| 涌现产出 | 20 个技能，**全部 has_fp=True** |
| 指纹落库 Neo4j | `MATCH (n:Skill)` → total=20, with_fp=**20** |
| 本人召回 | `_collect_emerged_skills` → **20 个**（带完整指纹） |
| 他人召回 | **0**（私有性隔离生效） |
| 装载 | `_load_emerged_skill_tool` → 1 个 loader；他人装载 **0** |
| 扣费 | `charged_credits=1`，`billing_usage_event` 落库，余额 99304→99303 |

### 9.2 端到端验证中修掉的 4 个真实缺陷

1. **指纹生成即丢弃**：`_persist_skill` 的 Cypher `SET` 没有 fingerprint 字段
   → 生成后从未写入 Neo4j（提交 `21a4dc70`）
2. **涌现技能永远升不到 ACTIVE（死锁）**：只取 `active` 进候选池，但
   maturity 只由真实使用抬升 → 进池才能被用、被用才涨成熟度、涨了才进池。
   实测 20 个全卡在 `emerging`。改为 `active + emerging` 同口径
   （召回与装载两侧）
3. **固定算力扣费静默失效**：`charge_resource` 的 `resource_id` 空检查发生在
   `fixed_sell_credits` 分支**之前** → 传空串直接
   `{'skipped': True, 'reason': 'no_resource_pricing'}`。
   改用 `feature:{feature_key}` 作稳定标识
4. **billable 改动对存量库无效**：`ensure_builtin_features()` 只补不覆盖，
   代码改 `billable=True` 在已有记录的库上不生效 → 必须写数据迁移
   （`582c309bdee5`）

### 9.3 仍未做

- **向量召回通道的指纹已接入**（`_candidate_embedding_text` 纳入
  positioning + capabilities，boundaries 刻意排除）——已完成。
- **逐 token 计费**：`PricingEngine` 支持，但**全仓无一处传入真实 token 数**
  （所有 `charge_resource` 调用都传 `input_tokens=0/output_tokens=0`，
  统一走 quantity / fixed 口径）。要落地需给 `LLMActivityProbe` 加 usage
  采集并透传到计费，属计费系统级改造，不作为技能重构的收尾项。
  当前技能升级按**次**计费（1 算力/次），与成本量级匹配。
- 跨用户技能推荐、技能依赖图。

- **涌现技能指纹的实际生成**：`Skill` 模型加了 `fingerprint` 字段与解析，
  但「状态转 ACTIVE 时自动生成」还没接线——当前涌现技能走
  `description` 兜底（与老 catalog 技能同口径）。下一步在
  `SkillEmergence` 的状态转移处调用 `SkillFingerprintService.generate()`。
- **向量召回通道读指纹**：`_narrow_candidates_by_vector` 仍用旧文本，
  未把指纹的能力短语纳入向量索引。
- 跨用户技能推荐、技能依赖图。

