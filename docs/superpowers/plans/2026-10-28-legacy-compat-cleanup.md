# 存量兼容补丁清理（2026-10-28）

> 状态：**执行中**。批次 1（P0 死兼容层）已完成；批次 2–8 按顺序推进。
> 规范依据：`AGENTS.md`「离线开发模式：禁止为旧数据写兼容分支」「禁止套娃式兼容补丁」「孤儿代码必须删除」。
> 排查依据：2026-10-28 全仓静态审计（旧数据兼容 48 条、旧调用方兼容 23 条、`except: pass` 154 处、导入断链 3 处）。

## 一、目标与边界

**目标**：删除业务代码中的旧数据/旧字段/旧客户端兼容分支，让同一功能只保留一条路径；同步删除因此变成孤儿的死代码、死导入、死测试。

**明确不做**（本轮）：

| 项 | 原因 |
|---|---|
| 前端文案减法（标语/说明/次要标签） | 用户明确要求暂缓，另行排期 |
| 巨型文件拆分（`assistant_agent_service` 4219 行等） | 属结构性重构，需独立计划与完整回归，风险与兼容补丁清理不同级 |
| 479 条前端未引用路由逐条判定 | 涉及外部 A2A/桌面端/移动端契约，需产品确认入口归属 |
| 第三方库形状兼容层（Flask-SQLAlchemy / flask_mail / A2A v0.3） | 属运行时协议适配，不是旧业务数据兼容，保留 |

## 二、批次与验收

| 批次 | 范围 | 关键文件 | 验收 |
|---|---|---|---|
| 1（完成） | 死导入、废弃转发函数、兼容 re-export、`get_sync_checkpointer`、BOM、根目录产物、`normalizeLegacyDigest` 过渡补丁 | `support.py`、`workflow.py`、`schedule_intent_parser.py`、`checkpointer.py`、`function_call_agent.py`、`deep_thinking_agent.py`、`MemoryView.vue` | 相关 pytest 52 passed；MemoryView vitest 6 passed |
| 2 | 计费/模型池：`pricing_mode` 旧数据推断、`max_tokens` 与 `max_input_tokens/max_output_tokens` 双字段、只传 `max_tokens` 的旧客户端 | `pricing_engine.py`、`admin_model_pool_service.py`、`model_pool_entity.py`、`language_model_manager.py`、`admin_model_pool_schema.py` | 计费/模型池测试 + 迁移 |
| 3 | 知识库双结构：`datasets` 旧字段、`{items,total}` 兼容旧前端 | `app_schema.py`、`scoped_knowledge_service.py`、`admin_system_knowledge_schema.py`、对应前端 service | 知识库测试 + 前端类型检查 |
| 4 | 记忆：schema 兼容别名、裸 UUID/`user:` 前缀双形态、`agent_curated` 半条 | `memory_schema.py`、`memory_owner_entity.py`、`ledger_writer.py` | memory 测试全绿 |
| 5 | 账号/令牌：无 `jti` 旧 token、邮箱双登录路径 | `account_service.py` | 账号测试全绿 |
| 6 | 应用导入导出：`openagent-app` 旧格式、`share_to_square` 兼容默认值、单参数旧调用方 | `app_service.py`、`app_config_service.py` | 应用测试全绿 |
| 7 | 其余兼容分支：`conductor_entity` 别名、`workflow_service` 旧 state、`agent_id` 历史兜底、`approval_token`、`model_type` 别名、`node_id` 兜底、`model_pool`/`home` 旧缓存、MCP 吞异常 | 见批次清单 | 对应模块测试 |
| 8 | 离线模式下删除纯存量数据回填迁移（保留 schema 变更） | `api/internal/migration/versions/*` | 迁移图单 head、应用可启动 |

## 三、每个批次的固定动作

1. 先查调用方（`rg` 生产代码 + 测试），确认删除后无动态引用（`getattr` / 反射 / 配置映射 / 注册表）。
2. 删除兼容分支与因此产生的死代码；需要改调用方的，一并改（含测试）。
3. 数据结构变更用迁移/`ALTER`；旧数据只定向删除，不重置库。
4. 跑该模块 pytest；前端改动跑对应 vitest 与 `vue-tsc`。
5. 一个批次一个中文 commit；批次 8 之后跑全量回归。

## 四、收尾自检（每批次回复中回答）

1. 影响面扫了哪些符号？旧契约调用方是否全部改完？
2. 是否产生孤儿代码？删了哪些？有无动态引用保留原因？
3. 是否连带断链？如何验证？
4. 是否存在新的套娃兼容层？是否收敛到单一入口？
