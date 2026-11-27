# 技能涌现 → App 自进化最小闭环（P0+P1）

> 状态：**P0 + P1 + P2 已落地（2026-11-28）**——技能涌现、App 证据、Skill→Tool 缺口/刷新均接通。
> 关联：`docs/prd/memory-system/03-consolidation-skill-policy-api.md`、
> `docs/prd/app-agent-boundary.md` §9、`docs/superpowers/plans/2026-11-26-tool-scheduling-with-routing.md`。

## 一、目标

把「技能涌现（程序性记忆）」接到已有 **App 自进化**链路上，形成：

```
重复任务 TaskEpisode
  → SkillEmergence 提取技能（source_signature 关联任务签名）
  → 真实使用计数（get_skill_detail / App 执行）
  → ACTIVE 技能作为 AgentEvolutionService 草稿证据
  → App 提案（管理员审批）→ 发布 → 执行回写技能使用
```

不新建第四条独立管线；Skill 只做「过程知识」，App 做「固化产品」。

## 二、P0：修复技能涌现本身（已落地）

| 问题（2026-11-27 实测） | 修复 |
|---|---|
| 扫描按 `Episode.content` 完全相等，自然语言几乎不重复 → 永远 0 技能 | `_scan_high_frequency_patterns` 改为按 `TaskEpisode.task_signature` 的重复簇（与 App 自进化同源）；取任务片段作为模板输入 |
| 技能无任务签名，无法与 TaskEpisode/App 关联 | `Skill.source_signature` 入库；`_find_existing_skill` 按签名去重；即时涌现也回填 |
| 技能参数是 `list[map]`，Neo4j 属性不支持 → 持久化静默失败（22N01） | `parameters` 以 JSON 字符串落库，读取时还原 |
| Neo4j `DateTime` 直接塞 Pydantic → `_node_to_skill` 校验失败 | 统一 `to_native()` 转 Python datetime |
| EMERGING 永远无法升 ACTIVE（curate 只扫 active/stale；Digest 只注入 active） | `curate_skills` 覆盖 candidate/emerging/active/stale；Digest Tier0 注入 active+emerging（active 优先） |
| `bump_use` 只在“再次涌现”时调用；`get_skill_detail` 不计使用 | Agent 真正加载技能详情时 `bump_use`；App 执行时按 App 的 `source_skill_ids` 回传使用 |
| `/memory/skills` 与 Digest 共用 `skill:pool:*` 文本缓存，整行当技能名 | 技能列表直接读 Neo4j；`skill:pool:*` 只归 Digest 使用 |
| 巩固顺序 AGENT_GAP 在 SKILL 之前 | SKILL 提前到 AGENT_GAP 之前，App 草稿可消费本轮技能 |

实测（容器内，测试账号，已清理测试节点）：12 次重复任务 → `系统状态检查汇报`（emerging，frequency=12）→ 两次真实使用 → `curate_skills` 转 ACTIVE。

## 三、P1：Skill → App（已落地）

| 改动 | 位置 |
|---|---|
| 按任务签名读取 ACTIVE 技能证据 | `SkillEmergence.find_active_skill_by_signature` |
| 草稿注入“已验证流程”并写入 `skill_refs` / `agent_metadata.source_skill_ids` | `AgentEvolutionService.build_draft` / `_llm_draft` / `_fallback_draft` / `_validate_draft` |
| 提示词增加 `skill_evidence` 变量与“不得泄露样例/PII”约束 | `api/internal/core/prompts/agent_evolution/vertical_agent_draft.yaml` |
| App 元数据保留来源技能 | `DEFAULT_AGENT_METADATA.source_skill_ids` + `normalize_agent_metadata` |
| 审批页展示来源技能 | `EvolutionApprovalsView.vue`（技能来源列表） |
| App 执行回写技能使用 | `TaskEpisodeService._bump_source_skill_usage`（按 `App.agent_metadata.source_skill_ids` → `bump_use`） |

实测（容器内，已清理）：`_skill_evidence` 返回 ACTIVE 技能；`build_draft` 返回 `source_skill_ids=['...']`、`skill_refs=[技能]`，`preset_prompt` 含「已验证流程」。

## 四、明确边界

1. **单用户技能不等于平台 App**：当前只对“同一账号重复任务 + ACTIVE 技能”生成草稿，仍必须管理员审批；P2 已补 `cross_owner_stats` 并在审批页展示来源账号数，但**不自动跨用户公开**。
2. **App prompt 是技能快照**：不直接把 Neo4j Skill 绑定到 `App.skills`（该字段属于 `SkillPackage` 域）；后续技能更新靠 App 持续进化生成新版本，不做运行时热绑定。
3. **使用计数口径**：`get_skill_detail`（Agent 主动加载）与 App 执行计入使用；Digest Tier0 曝光不计使用。
4. **TaskEpisode 不新增 skill_ids 列**：App 来源技能走 `agent_metadata.source_skill_ids`，避免与并行迁移/旧数据耦合；若要按任务统计技能命中，P2 再加列/关联表。
5. **P2（Skill → Tool）已落地**：技能提取 `required_capabilities/required_tools`；任务片段能力缺口与 `request_more_tools` 缺口都附带 `skill_refs`；`ToolAcquisitionService.apply` 成功后派发 `refresh_skills_for_capability` 异步刷新关联技能模板；跨账号统计进入审批证据（仍必须管理员审批）。

## 五、验收与回归

- 单元：技能扫描/签名去重/参数序列化/Neo4j 时间转换/curate 覆盖/使用计数/App 草稿证据/元数据保留/来源展示。
- 实测：真实 TaskEpisode → Skill → bump_use → curate ACTIVE → App 草稿证据（脚本输出已记录；测试节点已清理）。
- P2：Skill 依赖缺失 → `capability_gap_event(skill_id)` → 工具提案/安装 → `refresh_skills_for_capability` 刷新技能模板（已落地）。
