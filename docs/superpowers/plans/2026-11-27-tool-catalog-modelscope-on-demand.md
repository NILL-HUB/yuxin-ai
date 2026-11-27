# 工具目录：下线官方全量源，改为魔搭按需检索收录（MCP + Skills）

日期：2026-11-27　状态：已落地（2026-11-27）

## 1. 背景与目标

当前工具目录同步了官方 MCP Registry 全量条目（本机实测 26,207 条，全部 `source=mcp_registry / status=discovered`），几乎全是英文，无法人工评估，也不符合国内使用场景。

目标改为「按需收录」，且**同时覆盖 MCP 与 Skills**：

1. 清空官方全量索引，官方/Smithery 源默认关闭；
2. 需要时从**魔搭**检索 MCP 或 Skills（中文名 + 中文描述），人工确认后收录；
3. 收录后走现有「工具获取提案」审批，审批通过才真正装配（MCP → McpProvider；Skill → SkillPackage）；
4. 运行时**模型报缺工具**时，自动去魔搭同时检索 MCP 与 Skills，生成提案供审批——这是核心难点。

## 2. 现状（已核实）

| 环节 | 现状 |
|---|---|
| 目录数据 | `tool_source_catalog` 26,207 条，全为官方 Registry；`tool_catalog_source_state` 记录同步游标 |
| 实时缺口入口 | `assistant_agent_service` 的 `request_more_tools` 未命中 → `ToolAcquisitionService.record_gap(auto_probe=True)` → 立即 `create_proposal` |
| 每日兜底 | Celery `sweep_tool_acquisitions`（02:40）聚合 14 天缺口簇 → `create_proposal` |
| 候选检索 | `_search_candidates`：L0 本地已装未启用 → L1 目录（`discovered/approved`）→ L1.5 开源包探测 → L2 自建建议 |
| 定档 | `assess_tier`：A 远程无凭证 / B 本地执行 / C 需凭证或参考型 / D 拒绝 |
| 安装 | `apply` → `_install_mcp` **强依赖 `candidate.catalog_id`**（目录行必须存在） |
| Skills 体系 | `SkillPackage.executor_type` 支持 `scf`（代码）与 `prompt`（提示词）；`SkillImportService` 支持 zip / **仅 github.com** URL / JSON；`skill_catalog_sync` 默认关闭 |
| 魔搭 MCP | `PUT https://modelscope.cn/api/v1/dolphin/mcpServers`，body `{PageSize, PageNumber, Query, Criterion}`，匿名可读；13,011 条，含 `ChineseName` / `AbstractCN` / `Hosted` / `DeployedUrl` / `EnvSchema` / `License` |
| 魔搭 Skills | 列表 `PUT https://modelscope.cn/api/v1/dolphin/skills`，body `{PageSize, PageNumber, Query, Sort, Criterion, WithTopCollection}`，匿名可读；详情 `GET /api/v1/skills/{path}/{name}` 返回 `ReadMeContent`（SKILL.md 全文）；仓库 `git clone https://www.modelscope.cn/skills/{path}/{name}.git` 可拉取，仓库内为 `SKILL.md` + 可能的 `*.py` 脚本 |

## 3. 目标流程

```
管理端主动：搜索魔搭(关键词, 类型=MCP/Skill) → 预览中文条目 → 勾选收录(status=approved)
                                              ↓
                                    发起获取提案（可自动/可手动）
                                              ↓
                     审批（MCP: A/B/C；Skill: C 人工）→ 装配 → status=installed

运行时被动：模型报缺工具 → record_gap(auto_probe) → 提案
                                              ↓
              目录已收录命中 → 直接用目录项
              目录无命中 → 魔搭按需检索(MCP + Skills, 限流/缓存) → 收录(discovered) → 作为候选
                                              ↓
                                    审批 → 装配 → status=installed
```

## 4. 关键设计

### 4.1 数据清理（一次性迁移）

- `DELETE FROM tool_source_catalog WHERE source IN ('mcp_registry','smithery')`；
- `DELETE FROM tool_catalog_source_state WHERE source IN ('mcp_registry','smithery')`；
- 默认配置改为 `mcp_registry_enabled=false`、`smithery_enabled=false`；
- 适配器代码保留（可配置重新启用），不删代码；定时任务保留（启用源为空时为空跑）。

### 4.2 统一检索层（MCP + Skills）

新增 `ExternalToolSearchService`（只读、按需）：

- `search(kind='mcp'|'skill', query, page, page_size)`，分别调用魔搭两个列表接口；
- 统一结果结构：`{kind, external_id, name, title, description, category, license, source_url, install_spec, risk_hints, popularity, has_scripts}`；
- 各 8s 超时、PageSize≤10、失败降级为空并记日志；
- **MCP 归一化**：`external_id="modelscope:mcp:{Id}"`；`title=ChineseName||Name`，`description=AbstractCN||Abstract`；`Hosted && DeployedUrl` → `remotes=[{type: 映射(DeployedUrlTransportType)||"streamable_http", url}]`、`transport_kind="remote"`；未托管 → `reference`；`requires_credentials = EnvSchema.required 非空`；
- **Skill 归一化**：`external_id="modelscope:skill:{Path}/{Name}"`；`title=DisplayName||Name`，`description=Description`（魔搭本身就是中文）；`install_spec={git_url, path, name, readme, has_scripts}`；`has_scripts` 由仓库文件列表推断（`.py/.sh/.js` 等，首版可仅按 `ReadMeContent` 无法判断时标 `unknown`，详情按需 clone）；
- **Skill 装配格式差异**：魔搭是 `SKILL.md`（Claude Skills 格式），我们的技能包是 `manifest.yaml + skill.md`（`executor_type=prompt/scf`）。首版**只自动装配 prompt 型**（取 `SKILL.md` frontmatter 的 name/description + 正文），含脚本的 Skill 标记 `has_scripts=true`、**不自动执行**。

### 4.3 目录表扩展

`tool_source_catalog` 增加 `kind` 列（`mcp` / `skill`，默认 `mcp`，建索引）：

- MCP：沿用 `transport_kind/transport_spec`；
- Skill：`transport_kind = "skill"`，`transport_spec = {git_url, path, name, has_scripts, readme_excerpt}`；
- 唯一约束 `(source, external_id)` 不变，`external_id` 已带类型前缀，互不冲突。

### 4.4 运行时自动检索（核心难点）

触发点复用现有链路：`record_gap(auto_probe=True)` → `create_proposal` → `_search_candidates`。

在 L1（目录）与 L1.5（开源探测）之间插入 **L1.2 魔搭按需检索**：

1. **只在目录无命中时调用**；
2. **同时检索 MCP 与 Skills**（两个请求可并行；任一失败不影响另一个）；
3. **关键词**：复用 `extract_keywords`，最多 3 个词拼成一个 `Query`；
4. **限流与缓存**：Redis `tool_catalog:modelscope:{kind}:{sha1(query)}`，TTL 30 分钟；无 Redis 时进程内 LRU 兜底；
5. **超时与降级**：各 8s，异常返回空，不阻断缺口记录与提案；
6. **收录时机**：命中后 upsert 目录（`source="modelscope"`、`kind` 对应、`status=discovered`），`on_conflict` 不覆盖人工状态；
7. **防重**：每个类型每次提案最多收录 2 条（MCP 2 + Skill 2），同一 query 缓存期内不重复请求；
8. **候选构造**：MCP → `{source:"catalog", action:"install_mcp", catalog_id}`；Skill → `{source:"catalog", action:"install_skill", catalog_id}`；复用现有定档：
   - MCP 远程无凭证 → A；需凭证/未托管 → C；
   - **Skill 一律 C（人工审批）**，含脚本的标 `has_scripts=true` 并在提案理由里点明。

### 4.5 装配链路

- `apply` 增加 `install_skill` 分支 → `_install_skill`：
  - 从目录项取 `git_url`（`https://www.modelscope.cn/skills/{path}/{name}.git`）；
  - 用 `process_runner` 浅 clone（`--depth 1`，超时/杀树）→ 读取 `SKILL.md`；
  - 解析 frontmatter（name/description）→ 以 `executor_type=prompt` 创建/覆盖 `SkillPackage`（正文为 skill 内容）；
  - **含脚本的 Skill**：首版不执行脚本；装配后仅作为提示词/参考资料，提案里标注「含脚本，已按只读参考装配」；后续如需沙箱执行，另开一期（scf 适配 + 信任审核）；
  - 回填目录 `installed_provider_id = skill_package.id`、`status=installed`。
- `_install_mcp` 不变（依赖目录行 `transport_spec`），魔搭 remote 走 `McpSourceResolver.resolve_spec` 的 remote 分支；未托管条目定档 C。

### 4.6 管理端搜索收录

新增路由（`admin_tool_market_routes.py`）：

- `POST /admin/tool-catalog/modelscope/search`：`{kind, query, page, page_size}`，返回预览（不落库）；
- `POST /admin/tool-catalog/modelscope/import`：`{items:[{kind, external_id, ...}]}` 收录，`status=approved`；`auto_propose=true` 时立即 `create_proposal`。

前端（`ToolCatalogPanel.vue`）：

- 工具栏「从魔搭搜索」→ 弹窗：搜索框 + **类型筛选（全部 / MCP / Skill）** + 结果列表（类型标签、中文名、描述、分类、下载量、许可证、`含脚本` 风险标记）+ 多选 + 「收录」；
- 可选「收录并发起安装」；收录成功后刷新列表；
- 目录列表增加 `kind` 标签与筛选（沿用状态筛选样式）。

### 4.7 配置与文案

- `GlobalControlConfigService.DEFAULT_CONFIGS["tool_catalog"]`：`mcp_registry_enabled=false`；
- admin「外部工具目录源」文案更新：官方源默认关闭、魔搭按需检索（MCP + Skills）说明；
- 工具目录页副标题改为「需要时从魔搭搜索收录 MCP / Skills，审批后装配」。

### 4.8 可观测性

- 日志：`modelscope_search kind=... query=... hits=... took_ms=... cached=... fallback=...`；
- 提案 `evidence` 增加 `modelscope_query` / `modelscope_hits` / `imported_ids` / `skill_has_scripts`。

## 5. 改动清单

| 层 | 文件 | 改动 |
|---|---|---|
| 迁移 | `api/internal/migration/versions/<new>_purge_official_tool_catalog.py` | 定向删除官方/Smithery 目录与游标；`tool_source_catalog` 加 `kind` 列 |
| 服务 | `api/internal/service/external_tool_search_service.py`（新） | 魔搭 MCP / Skill 搜索 + 归一化 + 缓存/限流 |
| 服务 | `api/internal/service/tool_acquisition_service.py` | `_search_candidates` 插入 L1.2（MCP+Skill）；`install_skill` 分支与定档 |
| 服务 | `api/internal/service/global_control_config_service.py` | 默认关闭官方源 |
| 路由 | `api/app/http/admin_tool_market_routes.py` | search / import 两个路由 |
| 前端 | `ui/src/admin/components/ToolCatalogPanel.vue` + service/i18n | 搜索弹窗（类型筛选）、收录、kind 标签 |
| 文档 | `docs/prd/modules/01-agent-tool-pool.md` | 更新外部工具目录章节（双类型、按需检索） |
| 契约 | `docs/api/*` | 跑 `api_contract.py generate` + `check` |

## 6. 测试与验收

- 单测：魔搭 MCP/Skill 归一化（托管/未托管/需凭证/含脚本）；`_search_candidates` 目录无命中 → 魔搭命中 → 返回 catalog 候选；定档（MCP 远程 A、需凭证 C、Skill C）；
- 路由测试：search 匿名可用、import 幂等（重复收录不重复行）；
- 真实链路验收：
  1. 目录清空后搜索「钉钉」→ 出现中文 MCP 条目 → 收录 → 目录可见；
  2. 搜索「音频降噪」→ 出现 Skill 条目（含脚本标记）→ 收录 → 审批 → 装配出 prompt 型 SkillPackage；
  3. 模拟 `record_gap("需要查询钉钉审批状态", auto_probe=True)` → 生成提案 → MCP/Skill 候选各就位 → 档位正确 → 审批 → 装配成功；
  4. 魔搭超时/断网 → 缺口仍记录、提案降级为自建建议，不报错；
- 迁移：`alembic heads` 单 head；迁移图守卫测试通过。

## 7. 回滚

- 数据可重建：重新开启官方源并手动触发 `POST /admin/tool-catalog/sync`；
- Skill 装配失败可回滚：删除对应 `SkillPackage` 并把目录项恢复 `approved`/`discovered`。

## 8. 待确认的决策点

1. **自动检索命中后是否立即落目录**：推荐「是」（status=discovered），安装链路强依赖 `catalog_id`，目录可审计/可拒绝。
2. **官方/Smithery 适配器代码**：推荐保留但默认关闭；备选彻底删除。
3. **管理端收录后是否提供「立即发起安装提案」**：推荐提供（`auto_propose=true`）。
4. **含脚本的魔搭 Skill 如何处理**：推荐首版只装配 prompt 内容（脚本不执行，标 `has_scripts` 供人工判断）；备选是直接拒绝收录/需先做 scf 沙箱适配。

## 9. 落地结果（2026-11-27）

- 迁移 `u1f2a3b4c5d6` 已执行：`tool_source_catalog.kind` 已加，官方/Smithery 目录与游标已定向清空（本机 26,207 条 → 0）；
- `ExternalToolSearchService` 已上线（MCP `Data.McpServer.McpServers`、Skills `Data.SkillList`，8s 超时 + 30 分钟进程内缓存 + 失败降级）；
- 管理端 `POST /admin/tool-catalog/modelscope/search|import` 已注册，前端「从魔搭搜索」弹窗（类型筛选/勾选/含脚本标记/auto_propose）已实测渲染与检索；
- 运行时 `_search_candidates` L1.2 已接入，真实链路验证：目录无命中 → 魔搭收录 → `install_mcp` 候选命中；
- Skill 装配**改为详情接口 `ReadMeContent` 优先**（API 容器无 git，clone 仅作兜底），实测装配出 prompt 型 SkillPackage 并回填 `installed_provider_id`；定档 C；
- 单测：`test_external_tool_search_service.py`（5）、`test_tool_acquisition_modelscope.py`（4）全通过。
- **全链路回归（2026-11-28）**：管理端 HTTP 16 项断言全通过（检索/参数校验/收录/幂等/提案/审批/装配落库/失败回滚/防重），前端真实 token「从魔搭搜索→勾选→收录」通过，运行时缺工具自动检索收录通过；期间修复 3 个真实 bug（人工收录被探测候选顶掉、安装后 session detached 导致落库丢失、approve 失败停在已通过），单测增至 11。
