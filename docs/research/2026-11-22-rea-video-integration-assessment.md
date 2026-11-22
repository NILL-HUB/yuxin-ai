# rea-video 接入评估与实施方案（2026-11-22）

> 对象：[JuneYaooo/rea-video](https://github.com/JuneYaooo/rea-video)（Apache-2.0，Trendshift 上榜）
> 结论：**值得接入，定位为「对标视频拆解」能力**，放用户设备执行；不替代现有 `video_analyze` / `video_style_learn`，而是补齐「逐镜头制作方式反解 + 复刻方案」。

## 1. 它能做什么

对一条参考视频做**逐镜头逆向**，回答「这条视频是怎么做出来的、怎么复刻」：

- 逐镜头判定底层画面来源（11 类：实拍 / 影视片段 / AI 视频 / 数字人 / 3D / 2D 动画 / 定格 / 代码模板渲染 / 录屏 / 静态图推拉 / 静帧），并判断实拍是否经 AI 加工（换脸/对口型/风格化）；
- 剪辑包装：逐句字幕时间轴与样式（导出 SRT/ASS）、花字/标题/贴纸/画中画、音效落点；
- 声音：人声（TTS/真人）、BGM（风格/BPM/调性）、音效，切镜是否卡拍；
- 实拍参数：景别/机位/打光/调色/剪辑节奏，给拍摄方案与器材清单；
- 复刻方案：按目标视频模型能力（单次时长、参考图数量、多镜头支持）分镜成生成单元，输出复刻 prompt；
- 特殊时刻：魔术揭秘/反转/高潮/穿帮的逐帧图解与慢放。

输出：`breakdown.json`（Video IR）+ `report.html/md`（人看）+ **`VIDEO.md`（Agent 分层读，约 2k token 起）** + `packaging/`（SRT/ASS）+ `stems/`（人声/音乐/音效分离）。

准确率（README 自报）：实拍/AI 判定 98–100%（工具+视觉模型+agent 复核）；切点 recall 95% / precision 94%；实拍素材识别 97–99%。

## 2. 与现有能力的差异

| 能力 | 现状 | rea-video 增量 |
| --- | --- | --- |
| 视觉理解 | `video_analyze` / `video_batch_analyze`（多帧描述） | **镜头切分 + 逐镜制作方式判定 + 证据链** |
| 音频 | 无 | **人声/音乐/音效分离、BPM、卡拍** |
| 包装 | 无 | **字幕时间轴/样式、花字/贴纸/画中画定位** |
| 复刻 | `video_finish` 自行设计 plan | **按目标模型能力排的分镜与复刻 prompt** |
| 对标账号学习 | `video_style_learn`（切点/风格探测） | 拆解报告可直接作为风格画像的原始证据 |

## 3. 接入方案（三层）

### P1 工具层：`video_deconstruct`（本轮已封装）

- 位置：`host_os` provider（设备执行），新增 `video_deconstruct` 工具；
- 入参：`video`（http URL 或设备本地路径）、`lang`（zh/en）、`timeout_seconds`；
- 执行（设备端 gitbash）：
  1. 检查 `rea-video` 是否安装（未装返回可读错误 + 安装命令）；
  2. URL 素材先 `curl -L` 落到设备 `~/yujianwo-rea/<uuid>/input.mp4`；
  3. `rea-video decompose <input> -o <dir> --lang zh`；
  4. 返回 `VIDEO.md` 前 4k 字符 + 输出目录（报告/分镜图/字幕包都在该目录）。
- 为什么放设备：核心依赖 `onnxruntime` + 216MB 分离模型 + ffmpeg，服务端容器装会显著增重并抢 CPU；用户电脑本就承担渲染类重任务（与 `video_finish` 同一策略）。

### P2 工作流层：video_studio 增加「参考视频」输入

- 可选输入 `reference_video`：有值时先 `video_deconstruct`，把 `VIDEO.md` 的节奏/包装/声音/复刻方案作为 LLM 生成 plan 的约束（「照这条的节奏与运镜换我们的素材」）；无值时走现有从零设计路径。
- 复刻产物仍由 `video_finish` 出片；AI 镜头生成可后续接 `bailian_video_generate` / capsule-cinema。

### P3 主动性：对标账号周期性拆解

- 定时任务：输入对标账号主页/关键词 → 抓取新视频（browser/平台工具）→ 下载 → `video_deconstruct` → 把「节奏、包装、声音、复刻方案」写入风格画像（复用 `video_style_learn` 的输出契约）或知识库；
- 价值：小钰每日/每周主动更新「对标账号风格」并在创作时引用，而不是每次临时分析。

## 4. 风险与约束

| 项 | 说明 |
| --- | --- |
| 许可 | Apache-2.0，可商用集成；需保留 LICENSE/NOTICE |
| 依赖 | Python ≥3.10 + ffmpeg；首次运行下载 67MB+149MB 分离模型（存 `~/.cache/rea-video/models`） |
| 耗时 | 30 秒视频约 1 分钟（无 VLM）；长视频需放后台任务 |
| VLM | 可选；可用平台多模态模型（OpenAI 兼容）提升判定，未配置时由 Agent 自己看图复核 |
| 版权 | 仅用于学习结构与节奏、用自有素材复刻；不得直接搬运他人素材/音乐/肖像 |
| 路径 | 设备端安装路径与 `~/.rea-video` 偏好需在换机时重建 |

## 5. 落地状态（2026-11-22）

- ✅ `video_deconstruct` 工具已封装（`host_os` 四件套注册，设备端执行；未安装时返回可读安装指引）；
- ⏳ 设备端安装验证：需在用户电脑执行一次 `pip install` + 跑真实对标视频（待用户确认后执行）；
- ⏳ P2 工作流「参考视频」输入与 P3 主动性定时拆解，待 P1 验证通过后接入。
