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

## 8. 第二轮深挖：细分领域与小项目（2026-10-15 同日补调）

**策略修正**：首轮按 stars 排序易命中"通用型大工具"；细分赛道（切片/图文运营/口播）的社区小项目垂直度更高。本轮降星数门槛（>20）、按领域关键词深搜，并**逐个复核 license**——发现一个关键规律：**垂直小项目 AGPL / 无 license 比例显著偏高，可"借设计"不可"引代码"**。

### 8.1 长转短 / 切片 / 混剪（真人内容加工）

| 项目 | Stars | License | 借鉴点 |
|---|---|---|---|
| [zhouxiaoka/autoclip](https://github.com/zhouxiaoka/autoclip) | 9.4k | **MIT** | 长视频（播客/访谈/课程）→ 短视频 + 字幕 + **封面 + 发布文案**；适配抖音/小红书/TikTok/Reels/YT Shorts——"一个链接一键出片"的完整产品闭环，可引代码 |
| [xixihhhh/hotclip](https://github.com/xixihhhh/hotclip) | 331 | **AGPL-3.0** | 开源 Opus Clip 替代：**AI 高光金句 + 弹幕热度进爆点判断** + 横屏转竖屏；直播切片的关键信号"弹幕密度"我们没有——只借设计 |
| [Geniusay/ChopperBot](https://github.com/Geniusay/ChopperBot) | — | — | 多平台直播（虎牙/斗鱼/抖音/B站/Twitch）智能切片 + 自动发布 + **切片标题/封面生成** |
| [suifengqjn/videoWater](https://github.com/suifengqjn/videoWater) | — | — | 批量处理字段全景：码率/格式/字幕/水印/跑马灯/去水印/分辨率/倍速/分段/合成/镜像/BGM/画中画——**可作 `video_asset_clean` 的能力核对清单** |
| [juneSir1/cxlaike-module-cxlaike](https://github.com/juneSir1/cxlaike-module-cxlaike) | — | — | 矩阵混剪：分钟级上千条**不重复**视频（防平台查重）+ 多账号分发——矩阵号场景的"消重"算法思路 |
| [cacity/VideoHub](https://github.com/cacity/VideoHub) | — | — | 多平台下载 + Whisper 转写 + 字幕翻译润色 + 多模型配音 + 剧集批量 + **音乐卡点** |
| [JollyToday/GhostCut](https://github.com/JollyToday/GhostCut-auto_video_translation) | — | — | 视频翻译配音：硬字幕翻译 + **回填样式**（跨境内容） |
| [Agions/dramaxis 剧枢](https://github.com/Agions/dramaxis) | — | — | 多智能体影视叙事：素材拆条 + 6 智能体编导 + **剪映草稿导出** + 8 平台消重矩阵（印证剪映草稿与消重是行业标配） |

### 8.2 口播 / 数字人

| 项目 | 借鉴点 |
|---|---|
| [LuoGen-AI/LuoGen-agent](https://github.com/LuoGen-AI/LuoGen-agent) | **9 步爆款流水线**：对标文案提取 → 仿写 → 声音克隆 → 数字人口播 → 字幕 → BGM → 标题 → 封面 → 多平台发布——"对标复刻"的完整链路，与我们"风格学习"思路同构但覆盖到文案与声音 |
| [xhongc/ai_story](https://github.com/xhongc/ai_story) | AI 短剧 / 漫剧自动化生成 |

### 8.3 视频理解 / 二创辅助

| 项目 | 借鉴点 |
|---|---|
| [JefferyHcool/BiliNote](https://github.com/JefferyHcool/BiliNote) | AI 视频笔记生成（视频 → 结构化笔记）——"看视频产出图文"的轻量入口 |
| [songguoxs/seedance-prompt-skill](https://github.com/songguoxs/seedance-prompt-skill) | Seedance 2.0 视频提示词工程 skill——我们已有 atlascloud video 通道，提示词层可参考 |
| [helloianneo/ian-xiaohei-illustrations](https://github.com/helloianneo/ian-xiaohei-illustrations) / [ian-handdrawn-ppt](https://github.com/helloianneo/ian-handdrawn-ppt) | 中文手绘配图 / PPT 图像生成 skill——**图文配图风格化**的 prompt 资产 |

---

## 9. 小红书图文创作专题（用户新增方向）

> 目标：为"小红书图文笔记创作"找现成实现。结论：**它不是新链路，而是现有渲染能力的复用 + 一层版式模板与内容工作流**。

### 9.1 参考实现盘点

| 项目 | Stars | License | 可借鉴内容 |
|---|---|---|---|
| [op7418/guizang-social-card-skill](https://github.com/op7418/guizang-social-card-skill) | 7.5k | **AGPL-3.0**（网络服务也须开源） | **业界最完整的图文卡片方案**：28 版式骨架（Editorial 16 + Swiss 12）/ 10 主题预设（禁自定义 hex）/ 3 画板尺寸（3:4 1080×1440、21:9、1:1）/ Playwright 渲染 + **9 条版式校验规则**（溢出/碰撞/字号/密度/行数/边距/视觉边界/标题间距）/ 7 步工作流（Intake→Style→Layout→Asset→Compose&Render→Deliver→Iterate）/ 11 个品类路由（明确"哪些接、哪些不接"）——**设计全可借鉴，代码不可引用** |
| [hl897tech/xhs_content_agent](https://github.com/hl897tech/xhs_content_agent) | 317 | **无 license** | 内容运营全流程**方法论**：Playwright 采集热门 → 爆款规律分析（关键词/标签/标题结构）→ 自动选题 → LLM 生成完整文案（标题/正文/标签/互动语）→ 配图 → 发布 |
| [vivy-yi/xiaohongshu-skills](https://github.com/vivy-yi/xiaohongshu-skills) | — | — | 139 个运营技能（内容创作/账号运营/互动/数据/电商/规则/营销/增长 9 分类）——**技能内容库**，可作提示词资产参考 |
| [Xiangyu-CAS/xiaohongshu-ops-skill](https://github.com/Xiangyu-CAS/xiaohongshu-ops-skill) | — | — | 运营助手：分析/选题/创作/复盘/复刻——"复刻"即对标笔记模仿 |
| [white0dew/XiaohongshuSkills](https://github.com/white0dew/XiaohongshuSkills) | — | — | 发布/评论/检索 skill（形态与我们 skill 体系同构） |
| [BetaStreetOmnis/xhs_ai_publisher](https://github.com/BetaStreetOmnis/xhs_ai_publisher) | — | — | 发布链路：登录态复用 + 预览发布 + 自动化浏览器 |
| [xpzouying/xiaohongshu-mcp](https://github.com/xpzouying/xiaohongshu-mcp) | — | — | 小红书 MCP server（若需 MCP 形态的读写能力） |
| [ziguishian/MxPage](https://github.com/ziguishian/MxPage) | — | — | 长图/详情页生成（商品主图 + 详情长图 + 小红书图文 + 批量生图） |
| [palxiao/poster-design 迅排设计](https://github.com/palxiao/poster-design) | — | — | 在线图片编辑器（海报/长图/封面）——若做可视化微调可参考 |

### 9.2 我们已有的底子（为什么说"只差一层模板与流程"）

| 能力 | 现状 | 与图文的关系 |
|---|---|---|
| HTML → PNG 渲染 | `render_video` 的 HyperFrames（Node + Chromium，**本机渲染 worker 已就绪**） | 图文卡片 = 同一渲染链路的另一个出口（截图而非录帧）；**无需新引擎** |
| 图片素材 | AI 生图（qwen/atlascloud/siliconflow/stability）+ 素材库 + 文件中心产物 | 配图来源齐备；**缺免费图源（Pexels/Unsplash，见 §3.1）** |
| 发布通道 | `platform_tools` 小红书链路（登录态/草稿/发布，半自动） | 需确认图文笔记发布（多图 + 标题 + 正文 + 话题）的表单支持 |
| 创作决策 | `short_video_director` 提示词 + 导演规范按需注入机制 | 可同构扩展"图文导演"（拆页/钩子/文案压缩——参考 guizang 的 content-planning.md 思路） |
| 风格学习 | `video_style_learn`（对标账号 → 风格画像） | **扩展为"对标笔记风格学习"**（标题结构/标签/正文节奏）即得"复刻"能力 |

### 9.3 建议的落地形态

1. **模板层（自研）**：一套图文版式系统——种子 HTML 模板 + 主题变量 + 若干版式骨架（3:4 为主画板）。**不引 AGPL 代码**：布局思想（网格/字号对比/锚点色/文字压图避让）不受版权保护，样式与模板自研。
2. **渲染层（复用）**：扩展现有本机渲染 worker，支持"HTML → 多张 PNG"出口；校验可借鉴 guizang 的 Playwright 真实 DOM 测量思路（溢出/字号下限/密度），与 §4.2 的交付 QC 同一哲学。
3. **内容层（提示词 + 工作流）**：新增"图文导演"提示词（拆页结构、钩子、标题 ≤N 字、话题标签）；素材取用顺序沿用"用户图 → AI 生图 → 网络图源"；可选"对标笔记学习"（复用风格画像库）。
4. **发布层（评估）**：确认 `platform_publish` 的图文能力（多图上传、标题/正文/话题字段），沿用"停在发布按钮前"的半自动确认。

**明确不做**：不做可视化编辑器（迅排/MxPage 类）——与本平台"对话即创作"形态不符；排版自由交由模板收敛（guizang 的"不允许自定义 hex"哲学值得照抄）。

---

## 10. 建议的落地顺序（决策用，已并入图文方向）

| 优先级 | 事项 | 预估 | 理由 |
|---|---|---|---|
| P1 | 免费素材源（Pexels/Pixabay/Unsplash） | 0.5 天 | 视频与图文的共同缺口；合规增益、无结构改动 |
| P1 | **小红书图文创作（模板 + 渲染出口 + 图文导演）** | 3-5 天 | 复用本机渲染链路；补齐"图文笔记"品类；发布侧确认多图表单 |
| P1 | 剪映草稿导出（**层次①**：只写草稿文件，成片附产物） | 2-3 天 | 产品级增益：AI 出片 → 人工精修的闭环；行业标配（剧枢/video-recap 均已做）；低耦合跨平台 |
| P2 | 多平台发布（抖音/视频号） | 1-2 天 | 复用既有 platform 链路，选择器集中在 PUBLISH_CONFIGS |
| P2 | 声音分工 + 旁白驱动出片（解说品类） | 3-5 天 | 补"解说/口播成片"能力缺口；改动集中在 ffmpeg_finish 计划 schema |
| P3 | 长转短/切片（高光检测；弹幕热度信号） | 3-5 天 | 参考 autoclip（MIT 可引）；直播切片需先定"素材来源"（回放下载） |
| P3 | 交付 QC 量化（PSNR/SSIM/full-decode） | 1 天 | 提升"合格化"验收可自动化程度；与图文版面校验同一哲学 |
| P3 | 字幕区域检测（轻量版，复用 vision_analyze） | 1 天 | 二创/解说场景体验 |
| **拓展项（收录备查）** | 剪映生态工具矩阵（层次② 原生引擎导出 / 层次③ API·skill 化：jianying-headless / capcut-mate / jianying-editor-skill 等） | 见 §11.5 | 收录不排期：一站式出片为主；第三方工具操控仅面向有剪映习惯的进阶用户（非主路径） |
| 待评估 | 去水印模型升级（桌面端可选） | 需先定 GPU 前置 | 效果显著优于 delogo，但受硬件约束 |
| 拓展项启用条件 | 「操控剪映」（层次②）若启用需同时满足 | — | ① 用户自备匹配版本剪映（≠我们的运行前置）；② 仅面向进阶用户的显式入口；③ 许可问题处理（不可引代码，只照思路自研）；④ 剪映升级失效时的降级路径（回落到草稿导出/平台内出片） |

---

## 11. 源码级实现蓝图（读源码 → 我们自己重写）

> 定位：以下不是"引哪个库"，而是**逐项目读源码后提炼的实现思路**，供我们用自己的代码实现同等功能。所有方案均为独立实现（不复制任何项目代码），因此 license 仅影响"能否直接抄文件"，不影响本节方案。

### 11.1 长转短 / 直播切片（读 hotclip `src/core` + autoclip `backend/`）

**先看它的模块骨架**（hotclip `src/core` 约 60 个模块，是一份"专业切片工具需要什么"的完整清单）：

| 层 | 它的模块 | 实现的本质 |
|---|---|---|
| 信号 | `signals.ts` / `danmaku.ts` / `emotion.ts` / `voice-emotion.ts` / `speech-activity.ts` / `audio-peaks.ts` | 把"哪段好看"变成可计算信号（多路加权） |
| 镜头 | `shots.ts` / `reframe/` / `autozoom.ts` / `contact-sheet.ts` | 镜头切分、横转竖画幅重构、自动缩放、稀疏抽帧预览 |
| 剪辑 | `cut.ts` / `edl.ts` / `gaps.ts` / `retakes.ts` / `fillers.ts` / `variants.ts` | **EDL（编辑决策表）**为中枢：去空隙/去口误/去口头禅/出多版本 |
| 字幕 | `subtitle.ts` / `transcribe/` / `transcript-alignment.ts` / `subtitle-quality.ts` / `translate.ts` | 转写→对齐→质检→翻译 |
| 包装 | `cover.ts` / `cover-ai.ts` / `cover-quality.ts` / `copy-templates.ts` / `content-lint.ts` | 封面生成**+封面质量评分**、标题文案模板+内容检查 |
| 音频 | `bgm-ai.ts` / `sound-design.ts` / `speech-enhancement.ts` | BGM 匹配、音效设计、语音增强 |
| 交付 | `export.ts` / `qa.ts` / `publish-pack.ts` / `jianying.ts` / `webhook.ts` | 导出中枢（91KB 巨型模块）、交付质检、**发布包**、剪映导出、回调 |
| 工程 | `pipeline.ts` / `project-workspace.ts` / `session-checkpoint.ts` / `render-cache.ts` / `doctor.ts` | 流水线、工作区、断点续跑、渲染缓存、环境自检 |

**关键洞察（与我们的同构性）**：hotclip 的架构 = **"信号（纯函数）→ 决策（EDL）→ 执行（ffmpeg）"**，与我们"模型只写计划（plan）→ 确定性引擎执行"完全同构。落地方式不是新引擎，而是：

1. **信号层做成新工具**（如 `video_highlight_scan`）：输入素材 id，输出候选片段 + 分数 + 依据。写入我们已有的知识库元数据（类比 `vision_timeline`），供导演 Agent 选段。
2. **plan schema 加 `clips` 字段**：`[{source_id, start, end, score, reason}]`，复用 `video_finish` 的现有执行引擎（它已经会做"计划→确定性 ffmpeg"）。
3. **弹幕信号是一期做不了的差异化能力、二期做**：我们素材来自用户上传，多数无弹幕文件；B站录播/抖音录播场景才有。

**弹幕热度算法——直接照着重写的核心设计**（hotclip `danmaku.ts`，13KB，纯函数可单测）：

- **单条权重**：高能词表命中翻倍（哈哈/233/666/awsl/泪目/笑死/卧槽/连续问号感叹号…）；付费事件按档：SC=6、舰长=6、关注=2、礼物=1、点赞=1。
- **滑窗统计**：10s 窗 / 5s 步长。
- **三条防伪（这是我们自己写时务必照搬的三条思想）**：
  1. **反刷屏**：同一发送者单窗贡献封顶（4，约两条高能弹幕量）——"一个人刷一百条不算全场沸腾"；无 uid 的旧格式 fail-open 不误伤。
  2. **突发加成**：相对前一窗的热度跳升 ×0.5 计入得分——"爆点是突然炸"；全场持续温热时跳升为零、阈值又随基线抬高，不会被误圈。
  3. **阈值自适应**：`max(全场中位数×2.5, 最小峰值量8)`——大主播弹幕海与小主播弹幕溪都能圈出各自的峰，无需按主播调参。
- **并段与截断**：间隔 <12s 并段，按权重取前 12 段（"提示词别塞爆"），再按时间序输出。
- **配套产物**：热度曲线（按全场最大值归一到 0..1，供工作台时间轴画图）；任何解析失败返回 null，**绝不拖垮检测**。
- **数据源零配置发现**：视频旁同名 `.xml`（B站/录播姬格式，p 属性第 7 字段是 uid）→ 同名 `.jsonl`（抖音录制工具，`recvTimeSec` 字段）→ `{房间号}_danmaku.jsonl`；时间戳超出 48h 合理范围的一律丢弃（防纪元时间戳污染第 0 秒）。

**我们可先做的轻量版**（无弹幕场景）：`audio-peaks`（音频能量峰）+ `speech-activity`（语音活动段）+ LLM 文本打分（把转写分块评分，autoclip 的"评分列表"）三路信号，其中"突发加成+自适应阈值"的算法思想同样适用（能量相对前窗跳升）。

### 11.2 小红书图文（读 guizang-social-card-skill + xhs_content_agent）

**guizang 的目录就是实现清单**（我们逐件重写）：

| 它有什么 | 我们怎么写 |
|---|---|
| `assets/template-editorial-card.html` / `template-swiss-card.html`（各 28-30KB 单文件种子模板，CSS 变量 + `[data-theme]` + 3 种画板尺寸） | 自研同形态种子模板：1 个 HTML 骨架 + CSS 变量主题 + 版式 section 块；**画板尺寸**：小红书 3:4（1080×1440）为主，公众号 21:9 与 1:1 备用 |
| 28 个版式骨架（Editorial 16 + Swiss 12）+ 10 套主题（**禁自定义 hex**） | 自研先做 6-8 个高频版式（封面/金句/清单/对比/数据/步骤）+ 3-5 套主题；同样禁止自由选色（收敛换稳定） |
| `validate-social-deck.mjs`（Playwright 真实 DOM 测量 9 条规则：溢出/底部碰撞/字号下限/4 横带密度/行数上限/边距/视觉边界/标题间距） | 自研校验脚本：同一思路（用渲染器真实测量而非静态扫描）；可与我们 QC 量化（§4.2）共用一套 report 契约 |
| `scripts/make-video-contact-sheet.py`（长视频稀疏抽帧拼图） | 我们已有抽帧能力，可直接写同功能脚本（供"选段预览"） |
| 取图协议：用户图 → AI 生图 → 网络图源（Unsplash/Pexels/…），落本地 + 写 `SOURCES.md` | 我们已有 AI 生图；**补 Pexels/Unsplash 工具 + 来源登记**（授权可溯） |
| 7 步工作流（Intake→Style→Layout→Asset→Compose&Render→Deliver→Iterate） | 我们的形态是"对话即创作"：把前 5 步做成**图文导演提示词 + 模板工具**，后 2 步是对话迭代循环 |

**xhs_content_agent 的服务划分**（一个可参照的最小完备划分）：
`local_site_crawler_service`（采集热门）→ `analysis_service`（爆款规律：关键词/标签/标题结构）→ `topic_service`（选题）→ `content_service`（文案：标题/正文/标签/互动语）→ `image_service`（配图）→ `publish_service`（发布，经 `mcp_client_service` 调 MCP）→ `feishu_service`（协作表格）。
**映射到我们**：采集→复用 `media_fetch`/`platform_my_works`；分析→扩展现有"风格学习"到图文（标题结构/标签/正文节奏统计）；生成→图文导演提示词；配图→已有生图工具；发布→现有 `platform_tools` 小红书链路。

### 11.3 剪映草稿导出（读 pyJianYingDraft 协议）

- 它的核心是**草稿 JSON 协议**（`draft_content.json` / `draft_info.json`：轨道（track）→ 片段（segment）→ 素材（material）三层映射），库只是协议构造器。
- 我们重写要点：**先定义一个中间时间线格式**（`timeline.json`：轨道 = 原片/旁白/BGM/字幕/叠层，片段含源时间+输出时间+参数），一次生成、多出口渲染（ffmpeg 是我们的第一出口，剪映草稿是第二出口）。video-recap-skills 正是这个结构（它的 `timeline.json` 直接就是剪映导出的来源）。
- **风险自查**：剪映协议非公开且随版本变化——草稿生成必须是"附加产物"（失败不影响成片交付），并记录兼容版本。

### 11.4 多平台发布（读 social-auto-upload 的选择器组织）

- 它的本质是**每平台一个配置块**（上传入口/表单选择器/提交按钮/特殊处理），与我们已经有的 `desktop/platform-works.js::PUBLISH_CONFIGS` 同构。
- 我们重写要点：为抖音/视频号各写一个 `PUBLISH_CONFIG`（打开发布页 → 塞文件（CDP `DOM.setFileInputFiles`）→ 填标题/正文/话题 → **停在发布按钮前**）；平台改版只改一处配置。
- 保留半自动（用户点发布）：平台风控下全自动封号风险高，且与我们既有审批模式一致。

### 11.5 剪映生态工具矩阵与产品定位（拓展项，2026-10-15 补充）

**产品定位（决策，用户口径）**：**以一站式出片为主**——用户在平台内对话完成从素材到成片，不要求安装/打开任何第三方软件。**"操控剪映"类能力只作为拓展项**收录：调用第三方工具编辑不符合非技术用户的使用习惯，只能服务于有精修习惯的进阶用户。

**先厘清三层（能力耦合度递增，越往下越脆）：**

| 层次 | 代表项目 | 做什么 | 耦合与风险 |
|---|---|---|---|
| ① 草稿文件生成 | [pyJianYingDraft](https://github.com/GuanYixuan/pyJianYingDraft)（Apache-2.0, 4.6k）、[capcut-cli](https://github.com/renezander030/capcut-cli)（直接读写 `draft_content.json`）、[JianyingDraft.PY](https://github.com/notinmood/JianyingDraft.PY) | 只写**文件**（草稿 JSON），由用户在剪映里打开 | **低**：跨平台、无进程依赖；仅受剪映草稿格式版本影响 |
| ② 草稿 + 原生引擎导出 | [**mcncarl/jianying-headless**](https://github.com/mcncarl/jianying-headless) | 结构化剪辑计划 → 可编辑草稿 → **调用本机剪映引擎导出 MP4**（隔离副本、不覆盖原工程） | **高**：仅 macOS（Apple Silicon）+ 剪映专业版 **11.5.0**（严格版本校验，未知版本拒绝运行）；需 Xcode 工具链编译桥接、校验固定哈希；**许可=个人学习/非商业，商用需作者书面授权** |
| ③ 剪映 API 服务 / Agent skill | [capcut-mate](https://github.com/Hommy-master/capcut-mate)（剪映 API + 扣子插件 + skills）、[jianying-editor-skill](https://github.com/luoluoluo22/jianying-editor-skill)（Agent 驱动剪映编辑）、[JianYingApi](https://github.com/JianYing-Automation/JianYingApi)（2024-05 停更的老项目） | 把剪映能力服务化/技能化供 Agent 调用 | 中高：依赖剪映安装与版本，风控与维护存续风险 |

**jianying-headless 值得注意的实现思路（即便不引入）**：
- 核心流程 = **"结构化剪辑计划 → 可编辑草稿 → 原生引擎导出"**，与我们"plan 驱动"同构；它的"隔离副本中修改、不覆盖原工程"与"严格版本校验、不匹配即拒绝"两条工程纪律值得我们自己的草稿/渲染链路借鉴。
- 它的验收方式（保存 → 完全退出 → 冷重开 → 结构回读 → 逐帧检查 1507/1507 + 完整解码）与我们 video_finish 的"合格化"验收同一哲学，可直接纳入我们 QC 清单（§4.2）。

**结论（给我们自己的路线）**：
1. **主路径不变**：一站式出片（平台内完成），草稿/剪映相关能力只做**附产物**。
2. **拓展项按 ①→② 顺序消化**：先做**草稿文件导出**（层次①，低耦合、跨平台、我们已有中间时间线设计 §11.3）；层次②（操控剪映）**收录为拓展项、暂不排期**——能力上"值得收录"（生成草稿 + 原生引擎导出确有价值），但耦合与风险高于主路径定位，是否启用见下方条件。
3. 层次② 的启用条件（四项同时满足）：① 用户自备匹配版本剪映（作为**可选前置**而非我们的运行依赖）；② 仅面向有剪映习惯的进阶用户的显式入口，不进主流程；③ 许可问题处理（jianying-headless 为非商业许可，只能照思路自研，不能引代码）；④ 剪映升级失效时的降级路径（回落到草稿导出或平台内出片）。

### 11.6 源码阅读清单（后续深挖用）

| 想学什么 | 去看 |
|---|---|
| 弹幕/能量信号算法 | hotclip `src/core/danmaku.ts`、`audio-peaks.ts`、`speech-activity.ts` |
| EDL（编辑决策表）与剪辑执行 | hotclip `src/core/edl.ts`、`cut.ts`、`gaps.ts` |
| 横转竖画幅重构 | hotclip `src/core/reframe/`、`autozoom.ts` |
| 切片流水线编排 | hotclip `src/core/pipeline.ts`、`project-workspace.ts`；autoclip `backend/pipeline/`、`backend/core/` |
| 长视频选段打分 | autoclip `backend/prompt/`、`backend/services/`、`skills/` |
| 图文卡片模板与校验 | guizang `assets/template-*.html`、`validate-social-deck.mjs`、`references/layout-recipes.md`、`content-planning.md` |
| 图文运营全流程 | xhs_content_agent `app/services/*.py`、`app/prompts/*.txt`、`mcp_server.py` |
| 剪映草稿协议 | pyJianYingDraft（`src/` 下轨道/片段/素材构造） |
| 剪映原生引擎导出/子进程桥接 | jianying-headless `engine/`、`bridge/`、`skills/yichen-jianying-edit/`（**仅读思路，非商业许可不可引代码**） |
| 多平台发布选择器 | social-auto-upload 各平台上传脚本 |

---

## 12. 来源

- GitHub 搜索与仓库元数据（stars/license/最近提交）于 2026-10-15 采集（两轮：通用型 + 细分领域深挖）；
- 已核对 README 关键段落：MoneyPrinterTurbo、video-recap-skills、video-subtitle-remover、guizang-social-card-skill；
- **已在源码级核对**：hotclip `src/core/`（模块清单 + `danmaku.ts` 全文）、autoclip `backend/` 与 `DESIGN.md`、xhs_content_agent `app/{services,prompts}/`、guizang `assets/` 与 `scripts/`、pyJianYingDraft 协议定位；
- license 结论按仓库 API 的 `license.spdx_id` 复核；**§11 的实现蓝图均为独立重写方案，不复制任何项目代码**；
- 本仓库现状以代码为准：`api/internal/core/video/`、`builtin_tools/providers/providers.yaml`、`desktop/platform-works.js`。
