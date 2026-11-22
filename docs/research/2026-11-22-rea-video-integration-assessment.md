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
- 入参：`video`（http URL 或设备本地路径）、`lang`（zh/en）、`use_vlm`（**默认 false**；确认 `vision_analyze` 已绑定快速视觉模型后再开，开启后从模型池解密 key）、`max_vlm_shots`（默认 4）、`moments`（默认 false）、`packaging`（默认 false，OCR 慢）、`timeout_seconds`；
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
| 耗时 | 52.9 秒视频实测 **103.2s**（无 VLM / 关包装层），加下载约 2 分钟；开包装层 +100s 量级、开 VLM 每镜头 +10–60s。设备 `/exec` 上限 300s，长视频必须放后台任务（`/exec_background`） |
| VLM | 可选；可用平台多模态模型（OpenAI 兼容）提升判定，未配置时由 Agent 自己看图复核 |
| 版权 | 仅用于学习结构与节奏、用自有素材复刻；不得直接搬运他人素材/音乐/肖像 |
| 路径 | 设备端安装路径与 `~/.rea-video` 偏好需在换机时重建 |

## 5. 落地状态（2026-11-22）

| 阶段 | 状态 | 说明 |
| --- | --- | --- |
| P1 工具 | ✅ 已交付 | `video_deconstruct`（`host_os` 四件套注册；设备端执行；未安装返回安装指引；参数转义防注入；单测 7 passed；工具池检索命中） |
| P1 设备安装验证 | ✅ 端到端通过 | 代理就绪后源码安装成功（`rea-video 0.1.0` + onnxruntime + rapidocr）；`decompose` 实测 4.4 秒视频 **15.1 秒**完成；**工具端到端**实测返回 `{"ok": true, "out_dir": "$HOME/yujianwo-rea/1e2275a85491", "video_md": ...}`（服务端工具 → 设备 worker → curl → decompose → VIDEO.md）。途中修复：安装包缺 `yujianwo-worker.exe`（8765 未监听）→ `npm run dist` 重打包 0.1.35 并重装，8765/8766/8767/8768 全部恢复 |
| P1 模型的网络坑 | ✅ 已解决 | rea-video 自带下载在代理环境下会卡在 30MB；手动用 `curl -x 代理` 下载 UVR（67MB）+ BandIt（149MB）到 `~/.cache/rea-video/models` 并校验 SHA256 后，decompose 正常 |
| P1 判定质量 | ⚠️ 需 VLM | 未开 VLM 时，4 秒实拍抄经素材被判「AI 100%（置信度 0.609）」，工具自身在 `open_questions` 标注「AI 还是实拍待确认」——未开 VLM 的结论不可直接采信；建议配平台视觉模型（OpenAI 兼容）或让 Agent 走 `review` 逐镜看图复核 |
| P2 参考视频拆解工作流 | ✅ 已交付 | `templates/reference_study.py`（start → `video_deconstruct` → end）；脚本 `create_video_workflows.py` 已发布 `reference_study`（id `19ae280c`），`wf_reference_study` 可加载（参数 `reference_video` 必填 / `lang` 可选）；单测 4 passed |
| P3 主动性入口 | ✅ 脚本就绪 | `scripts/create_reference_study_schedule.py`：按对标账号链接创建周期性「拆解 → 更新风格画像」任务（默认每周一 09:00，6 段 cron）；`--dry-run` 已验证；真实任务待用户提供账号链接 |
| P1 真实视频端到端 | ✅ 通过（52.9 秒 / 7 镜头） | 单条小红书笔记链接 → `platform_note_video` 拿 CDN 直链 → `video_deconstruct`。**默认参数**（关 VLM / 关包装层）实测：笔记解析 **6.6s** + 拆解 **129.8s**，总约 2 分半，产出 `VIDEO.md` / `report.html` / `breakdown.json`；判定「AI 生成 61% + 实拍 39%」+ 复刻方案（4 个 AI 生成单元 + 1 个实拍机位） |
| P1 精准模式（VLM + 包装层） | ✅ 通过（同一素材，**873s / 14 分 33 秒**） | 7 镜头全开 VLM 关键帧判定 + 字幕 OCR + 音轨分离。结论显著更细：**实拍 56% + AI 44%**（与无 VLM 的 61/39 不同）、字幕 **38 句**、文字标注 15 处、BGM **143.6 BPM**、音效 4 处卡点、7 段叙事线（抓注意→补信息→转折→给证据→给结论→补信息→引导行动）；并对「工具判 AI、VLM 判实拍」的 3 个冲突镜头**显式标注待核实**（暴露不确定而不是假装确定）。整片判定（`whole`）因 qwen 对视频片段返回 400 已默认关闭 |
| 耗时与参数边界 | ✅ 已收口为默认值 | ① **包装层（`packaging`）默认关**：OCR 逐句字幕在长视频上多花约 100s，首版因此超时被杀，需要字幕样式时再开；② `max_vlm_shots` 默认 **4**（原 12），VLM 每次 10–60s，是长尾耗时主因；③ 设备 `/exec` 硬上限 300s → 工具内层 `timeout 280` 并回传可读超时标记（`__REA_TIMEOUT__`），不会被 worker 静默杀掉 |
| 笔记直链解析 | ✅ 新增 `platform_note_video` | 单条笔记链接（xhslink 短链）在桌面端 `persist:platform-xhs` 分区**带登录态**打开，解析 `<video>.currentSrc` → `__INITIAL_STATE__.noteDetailMap[].note.video.media.stream.h264/h265/av1[].masterUrl` → og:video 逐级兜底（过滤 `blob:`）；返回 `video_url/title/page_text`。实测直链可直接 `curl` 下载——**首次访问笔记页需登录态，拿到 CDN 直链后下载不再需要登录** |
| VLM 模型来源 | ✅ 从模型池取 | `_resolve_vlm_env()` 走 `LanguageModelService.get_feature_model("vision_analyze")` 取 base/model，再按模型名查 `model_pool_config` 经 `RuntimeModelPoolService.select_key()` + `decrypt_key_value()` 解密真实 key；key 以 base64 写临时 `.rea_env`（`trap` 退出即删），不出现在命令行明文。未配置时自动降级为无 VLM，不中断拆解 |
| VLM 实测边界 | ✅ 已修复（2026-11-22 晚） | 原报「read timeout >4 分钟」，实际根因是 **rea-video 默认把视频片段当 `image_url` 发送**，qwen 兼容模式返回 `HTTP 400 The image format is illegal and cannot be opened`。修复：显式 `REA_VLM_VIDEO_PART=video_url`（模型不支持时 rea-video 自带「只发关键帧」回退）+ `REA_VLM_TIMEOUT=240`。直连实测 qwen3.8-omni-flash 单次判定 **33–37 秒**返回合法 JSON；配合任务上限 4h，7 镜头整片拆解在后台任务里可完整跑完 |

### 工作流组合（已可用）

```
用户: 拆解这条对标视频 → 指挥官调 wf_reference_study → VIDEO.md 摘要 + 报告目录
用户: 照这条节奏做个同款 → 先 wf_reference_study 拿摘要 → 再把摘要作为
      wf_video_studio 的 topic/requirements → 出片
主动: 每周一 → create_reference_study_schedule 创建的任务 → 拆解最新 3 条 →
      video_style_learn 更新风格画像
```

## 6. 离线安装步骤（设备网络恢复后执行）

```bash
# 1) 在能访问 GitHub 的机器下载源码 zip，拷贝到设备后解压
git clone https://github.com/JuneYaooo/rea-video && cd rea-video
# 2) 安装（Python ≥3.10；ffmpeg 已在 PATH，见下）
pip install -e ".[ocr]"
# 3) 验证
rea-video --help
rea-video decompose /path/to/ref.mp4 -o out/ref --lang zh
# 4) 在「小钰」里直接说：拆解这条对标视频 <链接或路径>
```

ffmpeg 说明：本机原 PATH 无 ffmpeg，已把项目自带静态 ffmpeg/ffprobe 复制到
`%APPDATA%\Python\Python313\Scripts`（需该目录进 PATH，或设备 worker 启动时注入）。
首次运行会下载约 216MB 音轨分离模型到 `~/.cache/rea-video/models`。
