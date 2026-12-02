# 生成类工具统一重构（通用工具 + 动态 schema）

**状态：阶段 1–2 已完成（2026-12-02）｜方案 C｜视频异步化已落地**

## 视频侧落地补充（2026-12-02 晚）

| 事项 | 落地 |
|---|---|
| `video_generate` 执行模型 | **异步两段式**：工具只提交（秒级）→ `ai_video_job` 落库 → beat 每分钟轮询推进 → 成功下载入库并回填对话。同步等待必然被 120s 内联超时打断（视频要几分钟）。 |
| 多通道支持 | `internal/service/video_job_channel.py`：`ark`（方舟 `contents/generations/tasks`）/ `siliconflow`（`video/submit`）走 HTTP；`bailian` 保持 CLI。**作业表与轮询器唯一**（`ai_video_job` + `poll_ai_video_jobs`）。 |
| 新增提交任务 | `submit_video_job_task`（`bailian_video_tasks` 内，按 channel 分派，复用 acks_late + 同消息幂等 + outbox） |
| 方舟 Seedance 2.5 | 模型池已注册 `doubao-seedance-2-5-260628`（售价 ¥3.02/秒、成本 1.51）与 `doubao-seedance-2-5-flash-261115`（¥1.98 / 0.99），覆盖 `text_to_video` / `image_to_video` / `video_reference`。**待方舟控制台开通**（否则 `ModelNotOpen`）。 |
| 修掉的断链 | ① 工具用 `Tool(...)` 构造 → `invoke({...})` 抛 `Too many arguments`（`image_generate` 与 `video_generate` 双双不可用），改 `StructuredTool.from_function`；② 上下文从 `_run(**inner)` 取 `account_id` 恒为空（工厂期注入才有效），产物落不到用户文件中心；③ `neutral_asset_source` 未清洗路径分隔符 → 文件中心记录建不出来（`id` 为空）；④ `_decimal` 丢了 `@staticmethod` → admin 创建模型报 `conversion from NoneType`。 |

## 最终采用方案（用户 2026-12-02 决策）

> 「行，按 C 方案执行，内置的底层通用工具要有，复杂性工具独立创建给模型选择性使用即可」

| 层 | 落地 |
|---|---|
| 通用工具（默认入口） | `image_generate` / `video_generate`（`audio_generate` 待建） |
| 专用工具（模型选择性使用） | 15 个 AtlasCloud 工具**保留**，但移除重叠关键词 + 描述标注用途边界 |
| 方言适配 | `generation/dialects.py` 单一权威（openai/ark/siliconflow/atlascloud/stability + 视频异步状态机） |
| 场景路由 | `generation/scene_router.py`（复用模型池 `scene:*` 标签） |
| 视频作业通道 | `internal/service/video_job_channel.py`（HTTP 通道提交/查询/下载分派） |
| 模型可见性 | 修 `_build_model_summary`：按 model_type 分组配额（12 → 19 个可见） |

## 用户需求（原话）

> 「工具里有多个 API，对应模型的多种调用场景，例如生图，图片编辑，PSD 源文件生成，
> 很多不同的使用场景都是需要根据模型功能来适配的，还有不同的档位价格也需要工具适配」
>
> 「重点处理常用工具，然后这个 qwen 前缀的文件是 qwen 独有的还是全图模型都在用，
> 需要抽唯一通用，其他所有的工具都需要全部翻新一遍，需要根据系统的架构设计来
> 重新设计，例如 agent 找工具，工具怎么被消费，是给不同的模型做不同的专用工具，
> 还是给通用工具适配多种模型的接入，这是很重要的核心问题」

**决策**（用户明确选择）：全部重新设计 / 立即删除旧工具 / 动态 schema。

## 现状盘点（实测 2026-12-02）

当前内置工具 **120 个**，按架构角色分三类：

| 类 | 数量 | 特征 | 典型工具 |
|---|---|---|---|
| **A 模型绑定型** | 25 | 同一能力对应多个模型，各自一个工具 | `atlascloud_seedance_2_0_text_to_video`、`qwen_image_edit_2509` |
| **B 能力固定型** | 66 | 工具即能力，与模型无关 | `os_disk_cleanup`、`video_trim`、`search_knowledge_base` |
| **C 外部 API 型** | 33 | 一供应商一工具 | `google_search`、`tavily_search`、`gaode_poi_search` |

### A 类 25 个工具清单

| 能力域 | 工具 | 硬编码模型 |
|---|---|---|
| 文生图 | `qwen_image_text_to_image` | 走模型池（唯一池驱动） |
| 文生图 | `siliconflow_kolors_text_to_image` | Kolors |
| 文生图 | `stability_text_to_image` | Stability |
| 文生图 | `atlascloud_gpt_image_2_text_to_image` | `openai/gpt-image-2/text-to-image` |
| 图片编辑 | `qwen_image_edit` | Qwen-Image-Edit |
| 图片编辑 | `qwen_image_edit_2509` | Qwen-Image-Edit-2509 |
| 图片编辑 | `atlascloud_gpt_image_2_edit` | `openai/gpt-image-2/edit` |
| 视频生成 | `atlascloud_seedance_2_0_{text,image,reference}_to_video` | Seedance 2.0 |
| 视频生成 | `atlascloud_seedance_2_0_fast_{text,image,reference}_to_video` | Seedance 2.0 fast |
| 视频生成 | `atlascloud_hailuo_2_3_{t2v,i2v}_{pro,standard}` + fast | Hailuo 2.3 |
| 视频生成 | `atlascloud_kling_video_o3_std_text_to_video` | Kling O3 |
| 视频生成 | `atlascloud_vidu_q3_turbo_text_to_video` | Vidu Q3 |
| 视频生成 | `bailian_video_generate` | 百炼 |

**问题**：加一个模型要新写一个工具（py + yaml + positions + providers 四件套）；
Agent 面对 18 个同质工具时按 `task_keywords` 自然语言匹配，**选错概率高**。

## 目标架构

```
┌─ Agent 可见工具（3 个）────────────────────────┐
│  image_generate(scene, prompt, extra_params)   │  生图/编辑/PSD/透明背景
│  video_generate(scene, prompt, extra_params)   │  文生/图生/参考生
│  audio_generate(scene, text, extra_params)     │  文生音频/翻配/分轨
└────────────────────────────────────────────────┘
           ↓ 按 scene 从模型池选（已有权威入口）
┌─ 模型能力层（2026-12-02 已补）──────────────────┐
│  list_provider_credentials(mt, scenes=[...])   │
│  capabilities 含 scene:* 结构化标识             │
└────────────────────────────────────────────────┘
           ↓ 按 provider 方言适配（新增）
┌─ 方言适配层 ────────────────────────────────────┐
│  openai / ark / siliconflow / atlascloud       │
│  各家参数名、响应结构、错误语义                   │
└────────────────────────────────────────────────┘
           ↓ 动态 schema
┌─ 参数层 ───────────────────────────────────────┐
│  YAML 声明各 provider 的专有参数                │
│  运行时合并为统一 schema + extra_params 兜底     │
└────────────────────────────────────────────────┘
```

### 动态 schema 设计

用户选择「动态 schema」，即按 provider 暴露各自的专有参数：

```yaml
# 通用参数（所有 provider 共有）
scene: text_to_image | image_edit | layer_split | transparent
prompt: string
image_urls: string[]        # 编辑/图生图必填
size: string

# provider 专有参数（动态注入）
atlascloud:
  quality: {enum: [low, medium, high], default: medium}
  input_fidelity: {type: boolean, default: false}
ark:
  response_format: {enum: [url, b64_json], default: url}
  watermark: {type: boolean, default: false}
siliconflow:
  num_inference_steps: {int, default: 50}
  cfg: {float, default: 4.0}
  negative_prompt: {string}
```

实现：工具 `args_schema` 在运行时按「本次选中的 provider」动态生成
（Pydantic `create_model`），并在描述里列出该模型的专有能力。

**风险**：动态 schema 对 Agent 不友好（工具描述每轮可能不同，缓存失效）。
**折中**：schema 保持稳定（取所有 provider 参数的并集），但**描述里标注
哪些参数对当前模型有效**；参数按 provider 过滤后再发请求。

## 实施步骤

### 阶段 1：方言适配层（基础，无行为变更）

新建 `internal/core/tools/builtin_tools/providers/generation/` 包：

- `dialects.py`：各 provider 的请求/响应适配
  - `build_request(provider, scene, params) -> dict`
  - `parse_response(provider, payload) -> assets`
  - `provider_of(base_url) -> str`（域名判定，替代当前 `is_ark` 硬编码）
- `scene_router.py`：`resolve_scene_model(model_type, scene) -> creds`
  包装已有的 `list_provider_credentials(scenes=...)`

### 阶段 2：三个通用工具（替代 A 类 25 个）

- `image_generate.py/.yaml`：scene ∈ {text_to_image, image_edit, image_to_image, layer_split, transparent}
- `video_generate.py/.yaml`：scene ∈ {text_to_video, image_to_video, video_reference}
- `audio_generate.py/.yaml`：scene ∈ {text_to_audio, voice_reference, video_dub, audio_track_split}

### 阶段 3：删除旧工具 + 清理引用【已完成 2026-12-02】

实际执行（20 个工具 + 1 个死模块）：

| 批次 | 内容 | 迁移 |
|---|---|---|
| 1 | `atlascloud_image`（2）+ `atlascloud_video`（13）+ `atlascloud_shared.py` | `c2d3e4f5a6b7` |
| 2 | `qwen`（3）+ `siliconflow`（1）+ `stability`（1） | `d3e4f5a6b7c8` |

同步清理的接线点（与计划预估一致，另多出两项）：
- ✅ `providers/<pkg>/__init__.py`、`positions.yaml`、`providers.yaml`
- ✅ `tool_policy_entity._DEFAULT_HARD_FAIL_TOOL_NAMES` → `("image_generate",)`
- ✅ `system_prompts.yaml`（3 处：改图规则 / 文字排版规则 / JSON 示例）
- ✅ `assistant_agent_service` 预挂载表 → `("generation", "image_generate")`
- ✅ **计划外**：`tool_runtime._WORKER_MODULE_HINTS` 与 `tool_scheduling`（`_MEDIA_TOOL_PREFIXES`
  与 media_write 判定）中的 provider/工具名前缀，全部收敛到 `providers.generation` /
  `image_generate` / `video_generate`
- ⚠️ `app_service.py` 默认应用：实测无 `qwen_image_*` / `atlascloud_*` 绑定（`app_config.tools` 两环境均 0 条）

**测试语义迁移**（删除的测试不能只是删掉，要搬到新入口）：
- `test_image_provider_fallback.py`（候选降级）→ `test_image_generate_tool.py::TestCandidateFallback`
- `test_image_result.py` 的 kolors 信封断言 + qwen 持久化断言 → `TestArtifactEnvelope`
- `test_tooling_core.py` 的 atlascloud provider 断言 → `generation` provider 断言
- `test_image_tool_provider_dialect.py`：测的是已删除工具的旧方言实现，能力已由
  `test_generation_dialects.py` 覆盖 → 直接删除

### 阶段 4：验证【已完成】

- ✅ 单测：`test_generation_dialects.py`(34) + `test_generation_video_dialects.py` +
  `test_image_generate_tool.py` + `test_video_generate_tool.py` +
  `test_video_job_channel.py` + `test_video_job_multichannel.py` +
  `test_builtin_tool_construction_guard.py`
- ✅ 工具层全量：549 passed（1 个既有失败 `ledger_tool`）
- ✅ 工具审计：`python scripts/audit_tool_execution.py` 通过；`test_tool_execution_policy_audit.py` 通过
- ✅ 真实链路：场景路由三场景全通；提交命中方舟 `ModelNotOpen` 并给出可读报错；
  `image_generate` 经 `invoke_tool` 真实出图且 `artifact.id` 非空（本地 + 生产）
- ✅ 迁移图：单 head，`assert_graph_healthy` 通过
- ⚠️ 未做：`audio_generate`（tts 场景已可路由，但无工具消费者）

## 不在本次范围（明确不做）

| 项 | 原因 |
|---|---|
| B 类 66 个能力固定型工具 | 与模型无关，改造无用户收益，风险高 |
| C 类 33 个外部 API 工具 | 供应商收敛是独立议题（涉及 KEY 池与计费），需单独立项 |
| PSD 源文件工具 | Seedream-5.5 的 `layer_split` 能力已可路由，但方舟需先开通模型 |
| AtlasCloud 视频专有参数（duration/resolution） | 沿用 `extra_params` 透传，不新增独立字段 |
