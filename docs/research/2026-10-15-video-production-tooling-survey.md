# 视频生产链路外部工具调研（GitHub，2026-10-15）

> **性质**：外部项目调研（[docs/research 非权威区](../README.md)）。结论供选型参考，不代表当前实现。
> **动机**：为现有视频生产链路（素材 → 理解 → 导演决策 → 出片引擎 → 渲染 → 发布）寻找可复用的开源能力与设计。
> **检索口径**：GitHub 搜索 + 仓库元数据（stars/license/活跃度）复核；已按「形态匹配、license 可商用、与单机 4C4G/无 GPU 约束相容」三项过滤。

---

## 1. 现有链路盘点（对照基线）

| 环节 | 现有能力 | 代码位置 |
|---|---|---|
| 素材 | 用户上传（知识库素材库）+ AI 生成（qwen/atlascloud/siliconflow/stability）+ 网络抓取（media_fetch/web_search） | `builtin_tools/providers/{knowledge_base_tools,media_fetch_tools,...}` |
| 理解 | L1/L2 解析（ASR 转写 + 视觉时间线 `vision_timeline`）、`vision_analyze`、`video_style_learn`（切点/节奏/画幅/响度 → 风格画像） | `internal/core/video/ffmpeg_style.py`、`internal/service/...` |
| 导演决策 | `short_video_director` 提示词（七条纪律；按需注入） | `internal/core/prompts/system_prompts.yaml` |
| 出片引擎 | `video_trim/concat/subtitle/reassemble`（流拷贝）+ `video_finish`（计划驱动精修：逐段归一/转场/大标题/画中画/BGM/响度归一）+ `video_asset_clean`（delogo/crop 去水印、抽音频） | `internal/core/video/ffmpeg_finish.py`、`ffmpeg_asset.py` |
| 渲染 | `render_video`（composition，本机 Node+Chromium） | `internal/core/video/hyperframes_renderer.py` |
| 发布 | `platform_tools`（**仅小红书**：登录态/作品/草稿/发布，半自动） | `builtin_tools/providers/platform_tools/` |
| 执行位置 | 重编码在用户电脑（桌面 worker），流拷贝在服务端 Celery | 见 modules/01 §11D.0 |

**对照结论**：链路完整度高于同类开源项目（尤其"计划驱动出片 + 本机重活分工 + 风格学习"三项），主要缺口集中在**素材来源、发布平台覆盖、声音/旁白编排、交付 QC、去水印质量**五处。

---

## 2. 高相关项目清单

| 项目 | Stars | License | 形态 | 与我们的关系 |
|---|---|---|---|---|
| [harry0703/MoneyPrinterTurbo](https://github.com/harry0703/MoneyPrinterTurbo) | 131k | MIT | Python 端到端（WebUI/API/CLI/**官方 SKILL.md**） | 流水线对照物；素材源/配音源/batch 可直接借鉴 |
| [YaoFANGUK/video-subtitle-remover](https://github.com/YaoFANGUK/video-subtitle-remover) | 13.3k | Apache-2.0 | 本地 CLI/GUI（Paddle+Torch，STTN/LAMA/ProPainter/opencv） | `video_asset_clean` 去水印的模型级升级 |
| [dreammis/social-auto-upload](https://github.com/dreammis/social-auto-upload) | 15.5k | MIT | Python（playwright） | 平台覆盖扩展：抖音/视频号/bilibili |
| [GuanYixuan/pyJianYingDraft](https://github.com/GuanYixuan/pyJianYingDraft) | 4.6k | Apache-2.0 | Python 库（剪映草稿生成/导出） | "成片 → 可继续编辑的剪映草稿" |
| [zenstory-ai/video-recap-skills](https://github.com/zenstory-ai/video-recap-skills) | 575 | MIT | Agent Skills 包（7 技能，纯 ffmpeg + 一个 API key，无 GPU） | 设计借鉴：声音分工/先剪后配/QC 量化/字幕区域检测 |
| [YILS-LIN/short-video-factory](https://github.com/YILS-LIN/short-video-factory) | 新项目（活跃） | — | 跨平台桌面端（一键批量营销短视频） | 桌面端产品形态对照 |
| [Breakthrough/PySceneDetect](https://github.com/Breakthrough/PySceneDetect) | 3k+ | BSD-3 | Python/OpenCV 库+CLI | 场景切分（我们 `ffmpeg_style` 切点检测的对照/可能升级） |
| [m-bain/whisperX](https://github.com/m-bain/whisperX) | 13k+ | BSD-2 | Python（word-level 时间戳 + 说话人分离） | 字幕时间轴精度升级候选 |
| [Wan-Video/Wan2.2](https://github.com/Wan-Video/Wan2.2) / [Tencent-Hunyuan/HunyuanVideo-1.5](https://github.com/Tencent-Hunyuan/HunyuanVideo-1.5) | 10k+/3k+ | Apache-2.0 | 开源视频生成模型 | **不引入本地部署**（GPU 约束），继续走现有 API 通道 |

---

## 3. 第一档：可直接接入（本期可落地）

### 3.1 免费商用库存素材源（Pexels / Pixabay / Coverr）

- **现状缺口**：素材来源没有"免费商用库存"一类；`providers.yaml` 中确认无 pexels/pixabay/coverr。
- **为什么重要**：AI 生成素材成本高且一致性差；库存实拍素材是短视频二创的主力；Pexels/Pixabay 授权免费商用（合规）。
- **接入方式**：API 型（`providers.yaml` 新增 provider + 简单 HTTP 工具；凭证走 `builtin_tool_provider.credentials` 加密链）。
- **成本**：半天级。产出工具建议：`stock_video_search` / `stock_image_search`（进按需挂载集，不占核心集）。

### 3.2 多平台发布扩展（抖音 / 视频号）

- **现状**：`platform_tools` 仅覆盖小红书（登录态 + 半自动发布）。
- **参考**：social-auto-upload（MIT，15.5k）覆盖抖音/小红书/视频号/bilibili/tiktok/youtube，同为 playwright/浏览器自动化驱动，与我们桌面端 platform 链路（CDP 塞文件 + 填表 + 停在发布按钮前）同构。
- **落点**：扩展 `desktop/platform-works.js::PUBLISH_CONFIGS`（选择器集中一处）+ `platform_tools` 的平台枚举。**保持"默认停在发布按钮前"的半自动模式**（平台风控下全自动封号风险高）。

### 3.3 剪映草稿导出（成片 → 可继续编辑）

- **现状**：成片即终点；用户想改只能让小钰重跑整条链路。
- **参考**：pyJianYingDraft（Apache-2.0，4.6k，活跃维护；video-recap-skills 已用它实现 timeline.json → 多轨草稿：原片/解说/BGM/字幕/图片叠层各占一轨，素材打包进 Resources）。
- **价值**：把"AI 出片"与"人工精修"接起来——创作者的真实工作流是"AI 出草稿 → 剪映里调几刀"。这是目前链路最直接的产品级增益。
- **风险与设计**：剪映草稿格式非公开（逆向互操作），**版本升级可能失效**；草稿生成必须作为**附加产物**（失败不影响成片交付），并在文档标注兼容的剪映版本。

---

## 4. 第二档：值得借鉴的设计（改我们引擎）

### 4.1 声音分工契约 + "先剪后配"（video-recap-skills）

- **它的做法**：每一拍显式声明 `audio_owner`（`original_dialogue` / `narration` / `silence`）与 `playback_speed` 锁定——强对白/动作声/沉默可以整拍主导，旁白只在留白处"让位"。且**剪辑模式先剪成片，再对成片时间轴写旁白/配音**，天然规避 TTS 时长与画面错位。
- **我们的差距**：`video_finish` 计划里 audio 只有 `bgm`（增益/ducking），没有"原声 vs 旁白"的逐拍归属；`tts_speak` 与出片引擎没有编排成"旁白驱动"链路——**"解说/口播成片"品类当前不可达**（只能纯原声裁剪 + BGM）。
- **建议**：`ffmpeg_finish` 计划 schema 增加 `audio_owner` 字段（默认 `original_dialogue` 保持现行为），并规划"旁白块 → TTS → 按成片时间轴混音"的第二个入口。

### 4.2 交付 QC 量化（video-recap-skills 的 delivery-qc）

- **它的做法**：交付前机械检查 `full_decode` / `audio_stream_matches_master` / `VMAF mean` / `SSIM` / `PSNR`，写机器可读报告。
- **我们的差距**：已有响度实测（-14 LUFS/真峰 -1.5 dBTP），缺画质与完整性量化。
- **建议**：`video_finish` 收尾加 QC 块：`ffmpeg` 原生可算 PSNR/SSIM 与 full decode；VMAF 需镜像带 libvmaf（可选）。报告并入工具返回信封，便于"合格化"验收。

### 4.3 原片字幕区域检测 + 同区域贴合

- **它的做法**：检测原片硬字幕位置（`.subtitle_measure/`，OCR 定位）→ 解说字幕贴到同一区域。
- **我们的差距**：`video_subtitle` 只会烧字幕到固定样式，没有"检测原片字幕位置"。做二创/解说时字幕位置对齐是硬需求。
- **建议**：可复用 `vision_analyze`（对抽帧做视觉分析定位字幕带）先做轻量版，无需引 OCR 依赖。

### 4.4 批量出片（batch）

- **它的做法**：`--batch-file` JSON 清单（≤100 任务），同一主题批量产出多条变体，统一汇总。
- **我们的差距**：定时任务/多会话可重复执行，但"同一计划 × N 个标题/风格/素材变体"的一键批量没有。
- **建议**：**低优先级**。若做，放编排层（对 `video_finish` 计划做字段置换后循环派发），不改进出片引擎。

### 4.5 去水印质量升级（video-subtitle-remover）

- **它的做法**：STTN（真人视频，快）/ LAMA（图片/动画最好）/ ProPainter（剧烈运动，吃显存）/ opencv 四算法可切换；PP-OCR 检测字幕区域；**无损分辨率**。
- **我们的差距**：`video_asset_clean` 用 ffmpeg `delogo`（插值，贴边不可用）与 `crop`（裁边）。
- **约束**：依赖 Torch/Paddle，CPU 模式可跑但长视频不现实（需 GPU）。与"服务端无 GPU"冲突。
- **建议**：**作为桌面端可选能力**（本机 worker 形态，用户有 GPU 才启用），或评估第三方去水印 API；服务端不装。先记入 roadmap，不做本期承诺。

---

## 5. 第三档：零集成成本试用（作为 skill 导入）

平台的 GitHub skill 导入能力（`skill_import_service`）可直接导入以下仓库评测：

- **MoneyPrinterTurbo**：官方 `docs/skill/SKILL.md`（Agent 安装 CLI 后生成视频）——作为"主题→成片"流水线质量的对照组。
- **video-recap-skills**：7 技能包（理解/导演/剪辑/配音/组装/参考）——其 JSON 产物契约（story_plan / visual_audio_board / clip_plan / narration / timeline + QC）是现成的 schema 参考。

**试用注意**：两者都依赖外部 API key（MoneyPrinterTurbo 支持 Kimi/MiMo/SiliconFlow 等；video-recap 需 MiMo key，实测一条完整视频约 1.3 元），成本可控；导入后走平台技能池，不影响现有链路。

---

## 6. 明确不建议引入

| 项目 | 原因 |
|---|---|
| Wan2.2 / HunyuanVideo-1.5 等本地视频生成模型 | 需大显存 GPU，与单机 4C4G 无 GPU 约束冲突；现有百炼/atlascloud API 通道已覆盖文生视频 |
| Remotion / Revideo | 程序化渲染已有自研 HyperFrames（Node+Chromium）链路，引入即双引擎（违反既有"不拉入竞争框架"决策） |
| MoneyPrinterTurbo 整体 | 定位是端到端工具 + 自有 WebUI，与平台引擎竞争；只借能力点（素材源/batch/配音源清单），不引框架 |
| Duix-Avatar / HunyuanVideo-Avatar（数字人） | 需求未到，且均为 GPU 重载；仅登记备查 |

---

## 7. 合规提示

- 上述推荐项目 license 均为 **MIT / Apache-2.0 / BSD**，商用（闭源 SaaS 集成）无障碍。
- **剪映草稿导出**属格式逆向互操作：法律风险低，但**稳定性风险高**（剪映版本升级可能失效）→ 必须设计降级路径（详见 3.3）。
- **平台自动发布**（抖音/视频号）存在账号风控风险（同类开源工具普遍被平台限流/封禁）→ 沿用现有"半自动 + 用户确认"模式，不做全自动。
- 库存素材（Pexels/Pixabay）须在交付侧保留授权说明（工具返回中带来源与 license 字段）。

---

## 8. 建议的落地顺序（决策用）

| 优先级 | 事项 | 预估 | 理由 |
|---|---|---|---|
| P1 | 免费素材源（Pexels/Pixabay） | 0.5 天 | 纯增量、合规增益、无结构改动 |
| P1 | 剪映草稿导出（成片附产物） | 2-3 天 | 产品级增益：AI 出片 → 人工精修的闭环 |
| P2 | 多平台发布（抖音/视频号） | 1-2 天 | 复用既有 platform 链路，选择器集中在 PUBLISH_CONFIGS |
| P2 | 声音分工 + 旁白驱动出片（解说品类） | 3-5 天 | 补"解说/口播成片"能力缺口；改动集中在 ffmpeg_finish 计划 schema |
| P3 | 交付 QC 量化（PSNR/SSIM/full-decode） | 1 天 | 提升"合格化"验收可自动化程度 |
| P3 | 字幕区域检测（轻量版，复用 vision_analyze） | 1 天 | 二创/解说场景体验 |
| 待评估 | 去水印模型升级（桌面端可选） | 需先定 GPU 前置 | 效果显著优于 delogo，但受硬件约束 |

---

## 9. 来源

- GitHub 搜索与仓库元数据（stars/license/最近提交）于 2026-10-15 采集；
- 各项目 README（MoneyPrinterTurbo 官方仓库 README、video-recap-skills README、video-subtitle-remover README）关键段落已核对；
- 本仓库现状以代码为准：`api/internal/core/video/`、`builtin_tools/providers/providers.yaml`、`desktop/platform-works.js`。
