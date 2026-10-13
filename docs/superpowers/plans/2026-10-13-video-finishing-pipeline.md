# 小钰自主短视频创作（2026-10-13）

## 一、需求核心（用户原话要点）

> 「提示小钰的自主性：缺 BGM 它会自己上网找匹配的音乐/素材、画中画表情包，或自己生成过程动画；
> 网上找的素材要去水印、提升清晰度；音频要按视频长度选片段裁剪使用；素材是用户自己取来个人使用
> （非平台收录售卖，不构成商业版权风险）；用户给分享链接时，小钰能自己学习目标账号的剪辑风格与
> 内容风格，再按用户主题主动完成创作——这才是需求核心。」

拆成四条能力：

| # | 能力 | 本质 |
|---|---|---|
| A | **自主找素材** | 缺什么自己去找（BGM/贴纸/表情包/空镜），或自己生成（AI 视频 / 程序化动画卡） |
| B | **素材处理** | 去水印、提升清晰度、音频按成片长度裁剪/循环/淡入淡出 |
| C | **风格学习** | 用户给分享链接 → 抓取目标账号作品 → 产出「风格画像」→ 后续按画像创作 |
| D | **主动创作** | 按主题 + 风格画像 + 素材库，自主产出成片（不是等指令的傻瓜） |

现状（本轮实测）只能做到「原样拼接 + 烧字幕」，因此交付的片子不可发布：
首帧虚焦、尾帧无收束、段间响度差 30dB、字幕两侧被裁、无 BGM/调色/变速/防抖（逐项证据见 §附录）。

## 二、架构：小钰出计划，引擎确定性执行（沿用既有哲学）

```
用户主题 / 分享链接
   │
   ├─(C 风格学习)── video_style_learn(link) ─→ 抓参考作品 → 拆解 → style_profile（存用户库，可复用）
   │
   ├─(A 自主找素材)─ 既有：web_search / browser_action / media_fetch / bailian_video_generate / render_video
   │                新增：video_asset_clean（去水印 + 提升清晰度 + 抽音频）
   │
   └─(D 主动创作)── 小钰写「编辑计划 JSON」→ video_finish（一次编码出片）→ 成品库
```

**统一约定**：模型只写结构化计划（`style_profile` / `edit_plan`），执行全部交给确定性引擎
（与 `render_video` 的 composition 同源），避免模型直接拼 ffmpeg 命令。

## 三、工具清单（新增三件，全部归 `video_edit_tools` provider，复用 `_refs` 解析与成品库落库）

### P0 `video_finish`（成片精修，一次 re-encode）

```json
{
  "clips": [{"document_id": "…", "in_sec": 0.8, "out_sec": 4.6, "speed": 1.0,
             "stabilize": false, "denoise": true, "grade": "warm_soft"}],
  "transitions": {"type": "fade", "duration_sec": 0.35},
  "audio": {"loudness_lufs": -14, "denoise": true, "highpass_hz": 80,
            "bgm": {"document_id": "…", "gain_db": -18, "duck": true, "loop": true,
                    "in_sec": 12.0, "fade_out_sec": 2.0}},   // ← 音频按成片长度裁片段/循环
  "subtitles": {"cues": [{"start": 0, "end": 5, "text": "…"}], "safe_area": true},
  "output": {"width": 1080, "height": 1920, "fps": 30, "name": "…"}
}
```

处理链（**两阶段 + 本机执行**，2026-10-13 实测后定稿）：

1. **逐段归一**（本机一遍/段）：防抖探测（`vidstabdetect`）→ 防抖变换 + `unsharp` → trim 掐头去尾
   → 变速（`setpts`+`atempo`）→ 统一分辨率/帧率/像素格式 → 调色预设 → 音频 atrim/高通 80Hz/`afftdn`
   降噪/段间响度对齐增益
2. **装配**（本机一遍）：`xfade` 转场 + 首尾 `fade` → 安全区字幕（显式 ASS，PlayRes=输出尺寸）
   → `acrossfade` 音频拼接 → BGM 取片段/循环 + `sidechaincompress` 侧链压低 + `amix` → 真峰护栏 `alimiter`
3. **成片级响度归一**（本机一遍，音频专用）：实测 I/TP → **确定性线性增益** `volume` + `alimiter`
   → `-ar 48000`；视频流 `-c:v copy`，零画质损失

**为什么分两阶段**：5 路 1440×2560 素材塞进单个 filtergraph 会把 5.8G 宿主打到 SIGKILL（实测退出码 -9）；
拆成「逐段归一 + 装配」后内存峰值显著下降（同时把防抖并入归一遍，不多做一次重编码）。

**为什么在本机执行**（架构要求，非优化项）：精修是重任务（多路解码 + 两次编码 + 防抖），
云端常驻只做轻量编排——服务端只负责解析引用、签名素材直链、渲染 ASS 字幕；解码/编码/混音全部
在用户设备（桌面 bridge → `scripts/render_worker.py`）。通道不可用时**明确报错并提示打开桌面端**，
不静默回退云端（用户明确要求：重任务不得占满服务器）。

### P1 `video_asset_clean`（素材处理：去水印 + 提清晰度 + 抽音频）

- 去水印：`delogo`（指定区域插值）+ `crop`（边缘裁切）双通道；区域可由小钰按画面描述/抽帧确定
- 提清晰度：`scale=lanczos` + `unsharp`（基础）；若接入 AI 超分模型则升级为 AI 路径（待评估）
- 抽音频：`-vn -acodec copy/aac`，产出可作 BGM 的音频素材（进用户素材库）

### P2 `video_style_learn`（风格学习，需求核心）

输入：分享链接（自己账号 / 对标账号，如抖音/小红书/视频号主页或单条作品）
输出：`style_profile` JSON（存用户知识库，可复用）：

```json
{
  "source": "https://…",
  "rhythm": {"avg_shot_sec": 2.4, "cut_density": "高", "hook": "前 3 秒大字标题+特写"},
  "transitions": ["硬切", "淡入淡出"],
  "subtitle": {"position": "下部居中", "lines": 1, "font_size": "大", "style": "白字黑描边"},
  "audio": {"bgm": "轻音乐/禅乐", "voice": "女声旁白", "loudness": "-14 LUFS"},
  "color": {"tone": "暖", "contrast": "中", "saturation": "略高"},
  "content": {"structure": ["钩子", "场景展示", "价值点", "CTA"], "copy_style": "短句+情绪词"}
}
```

实现路径（复用既有能力，不新建平行机制）：
1. 抓取：`browser_action` 打开分享页 → 解析作品列表/直链 → `media_fetch` 下载 3–5 条代表作
2. 拆解：视频 L2 解析（已有 ASR 转写 + 视觉时间线 + 关键帧）→ 切点检测（ffmpeg `scdet`/帧差）→ 字幕样式（抽帧 + `vision_analyze`）→ 音频特征（BPM/响度）
3. 归纳：LLM 汇总为 `style_profile`（单一权威 schema），落用户知识库 + 记忆
4. 复用：小钰创作时读 `style_profile` → 写 `video_finish` 计划 → 出片

## 四、小钰的「导演自主性」（提示词层，admin 可管理）

新增系统提示词 `short_video_director`（`system_prompts.yaml`），要点：

- **自主补齐**：缺 BGM/贴纸/空镜时自己去找（web_search → media_fetch → video_asset_clean），
  或自己生成（bailian_video_generate / render_video 程序化动画卡）；找不到就换等价方案，不空等用户
- **成片规范**（写进 `video_finish` 工具描述，模型必读）：掐头去尾（首帧不虚焦、尾帧有收束）、
  每段 2–5s、转场 0.3–0.5s、字幕 ≤14 字/行且在安全区、整轨 -14 LUFS、BGM -18dB 且 ducking、
  钩子在前 3 秒、CTA 收尾
- **风格纪律**：有 `style_profile` 时按其节奏/字幕样式/色调出片；无画像时用平台默认规范
- **版权口径**（用户立场，写入文档与提示词）：素材为用户**个人使用**自行取用，平台不收录、不售卖；
  小钰可代为查找/处理，用户对最终使用负责

## 五、阶段与验收

| 阶段 | 内容 | 验收（量化） |
|---|---|---|
| **P0（已完成 2026-10-13）** | `video_finish`（本机执行）+ 安全区字幕 + 降噪/响度/调色/转场/防抖/变速 + BGM 长度匹配 + 单测 + 真机出片 | **实测**：1080×1920/30fps、21.8s；整轨 **-14.21 LUFS**、真峰 **-1.51 dBTP**、音轨 48kHz；字幕全部在安全区且按标点断行；防抖探测+变换真实执行（trf 901KB）；端到端本机耗时 84s |
| **P1（已完成 2026-10-13）** | `video_asset_clean`（去水印/提清晰度/抽音频，本机执行）+ 工具四件套 + 单测 | **实测**：crop 去边水印 + 1080×1920 放大 + 锐化，27.5s 出片入库；抽音频同作业产出（多产物取回语义已修） |
| **P2（已完成 2026-10-13）** | `video_style_learn`（分享链接/在库素材 → 风格画像）+ 导演提示词 `short_video_director`（按需注入） | 画像 = 实测节奏/画幅/响度/参考素材清单（中位数聚合）+ 参考素材入库走 L2 解析；导演规范在本轮涉及视频工具时注入 |

## 六、落地记录：本轮实测暴露并修复的缺陷（2026-10-13）

全部为**真机实测**发现，每项附证据与守卫（单测或行为验证）：

| # | 缺陷 | 证据 | 修复 | 守卫 |
|---|---|---|---|---|
| 1 | **防抖在本机静默失效** | `vidstabdetect=...:result=C:/Users/...` 报 `No option name near '/Users/...'`（滤镜里 `:` 是选项分隔符，Windows 盘符路径裸写必解析失败）；worker 捕获异常后跳过 → 成片看不出防抖也无报错 | 新增 `_filter_path()` 统一转义（反斜杠转正斜杠 + 转义 `:`/`'` + 引号包裹），detect/transform/subtitles 三处共用 | `test_filter_path_escapes_windows_drive_colon` 等 4 例 + 真机 trf 901KB |
| 2 | **音轨被写成 96kHz** | `ffprobe` 成片音频 `sample_rate=96000`（loudnorm 内部以 192k 处理，链路未回落） | 装配与归一两条命令都显式 `-ar 48000` + `aresample=48000` | 单测断言 `-ar 48000`；成片实测 48000 |
| 3 | **响度不达标** | 单遍 loudnorm 实测 -12.19 LUFS（目标 -14）；改用两遍 measured_* 后 loudnorm 落 **Dynamic 模式并拒绝衰减**，二次应用仍 -11.85 | 改为**确定性线性增益**：`gain = min(target_LUFS − measured_I, target_TP − measured_TP)` + 样本峰限幅，去掉 loudnorm 的模式自适应 | 3 例单测（响度优先/峰值优先/静音素材）；成片实测 -14.21 |
| 4 | **变速片段被截断** | `_clip_duration` 对「归一后已变速」的实测时长**再除一次 speed**，xfade offset 与 `-t` 都按更短时长计算 | 直接采用归一后实测时长（函数注释写明不可再除） | `test_clip_duration_is_post_speed_probe`；自检 speed=1.5 段实测 2.406s（≈4.4-0.8)/1.5） |
| 5 | **字幕把词切断** | 14 字硬换行把「…在修行里遇见自己」断成「…在修行里遇 / 见自己」 | 换行改为**标点优先、字数兜底**（先按 `，。、！？；：` 切语义片段再贪心装行） | `test_breaks_at_punctuation_not_mid_word` 等 3 例 |
| 6 | **成片取回被拒** | `/artifact` 路径校验只认渲染前缀，精修产物目录是 `hf-local-finish-*` → 「产物路径不在允许范围内」 | 前缀收敛为单一权威 `_WORK_DIR_PREFIXES`（渲染/精修），清扫与取回共用 | 4 例单测（两类前缀放行、外来目录拒绝、精修残留清扫） |
| 7 | 孤儿 worker 占端口（**安装版**） | 安装版随包 worker（10-11 构建）**不含宿主看门狗**（`host watchdog armed` 0 处命中），宿主被杀后 4 个 worker 残留占用 8765-8768，后续实例被迫漂移到 8769+ | 仓库侧看门狗已存在且实测有效；**需重建随包 worker 与安装包**（见 §七） | 真机：杀掉宿主后 worker 3s 内自退、端口全释放 |

## 七、交付前置条件与已知缺口（发布前必须处理）

| 项 | 现状 | 需要做的事 |
|---|---|---|
| 本机 ffmpeg/ffprobe | `desktop/vendor/render-runtime/` 已放置 ffmpeg 9.0.2 essentials（自包含，含 libass/libx264/libvidstab/afftdn）；dev 模式经 `HYPERFRAMES_FFMPEG_PATH` / `HYPERFRAMES_FFPROBE_PATH` 注入 | 打包前用 `npm run stage:render`（需 `RENDER_RUNTIME_*` 环境变量）把运行时暂存进安装包 |
| 安装版随包 worker | 10-11 构建，**不含 `finish` 作业**（无 `hf-local-finish` 字样），也不含看门狗 | `npm run pack` / `dist` 重建 `yujianwo-worker.exe` 后再出安装包；否则用户在安装版上调用 `video_finish` 会拿到误导性报错 |
| 本机出片的完整依赖 | 桌面端在线（bridge 9876 + render worker）+ 本机 ffmpeg | 桌面端未在线时工具返回可读提示（不静默回退云端） |

## 附录：本轮交付片的问题实测（证据）

| 问题 | 实测 |
|---|---|
| 首帧虚焦 | t=0.1s 帧为虚焦兰花（相机仍在合焦） |
| 尾帧无收束 | t=28.4s 停在宽景，无 fade/CTA 卡 |
| 段间响度差 | 各段 mean：-53.9 / -49.6 / -39.0 / -41.5 / -23.4 dB（**差 30dB**）；整轨 -22.9dB |
| 字幕出框 | 末条 20 字在 1440 宽画面被裁两侧（抽帧确认） |
| 无 BGM/调色/变速/防抖 | 全片 1.0x、无音乐轨、各段白平衡不一致、手持抖动未处理 |

引擎能力已具备（worker 内 ffmpeg 5.1.9：`vidstab*`/`afftdn`/`loudnorm`/`amix`/`sidechaincompress`/
`eq`/`curves`/`xfade`/`setpts`/`atempo`/`subtitles` 全部可用）——缺的是工具层与规范。

## 八、P1/P2 落地记录（2026-10-13）

| 能力 | 入口 | 执行位置 | 关键设计 |
| --- | --- | --- | --- |
| 素材加工 | `video_asset_clean` | 本机（`job: "clean"`） | delogo 不能贴边 → 校验层直接给「改用 crop」；不放大则只锐化；抽音频 48kHz 供 BGM |
| 风格学习 | `video_style_learn` | 节奏探测本机（`job: "style_probe"`），抓取/入库在服务端 | 「能测的机器测、要理解的交模型」；画像存系统预置「风格画像」库（mixed） |
| 导演自主性 | 提示词 `short_video_director` | — | YAML seed（admin 可改）；本轮工具池出现视频工具时才注入（省 token） |

**发布前置条件更新**：安装包 0.1.2 已包含（随包 worker 含 finish/clean/style_probe 三作业 + ffmpeg/ffprobe
渲染运行时 + 冷启动凭证竞态修复 + 看门狗 PID 复用加固）。合成渲染运行时（hyperframes + Chromium）
仍缺源未打包 → `render_video` 的 composition 渲染在安装版不可用（本机出片/剪辑/加工不受影响），
需要时按 `RENDER_RUNTIME_SOURCE_DIR` / `RENDER_RUNTIME_BROWSER_DIR` 提供源后重跑 `npm run dist`。

## 九、执行位置复核（2026-10-13 追问「线程阻塞的重型任务是否都下放」）

逐项实测后的划分与理由见 [工具池 §11D.0](../../prd/modules/01-agent-tool-pool.md)。要点：

- **本机**：成片精修 / 素材加工 / 字幕烧录（本轮新下放）/ 风格探测 / composition 渲染。
- **服务端**：裁剪·拼接·时间线重建（**流拷贝**，非重编码——下放反而更贵）、ASR 与视觉解析
  （模型只在服务端）。
- **默认关闭**：composition 渲染的云端回退（`RENDER_CLOUD_FALLBACK_ENABLED` 默认 false），
  避免桌面端离线时把 Node + Chromium + ffmpeg 静默压到常驻服务器。
- **已知边界（未改）**：`bailian_video_generate` 用 CLI 子进程同步等待（超时上限 3300s），
  会占用一个 API 线程；算力在阿里云侧、本机无法替代，若要彻底消除需把该工具改成
  「提交任务 + 轮询/回填」的异步形态（待排期）。

## 十、第三方调用异步化（2026-10-13 追问「别阻塞线程」）

- **AI 视频生成**：`bl video generate --download` 同步轮询（一个 Celery worker 被绑 25~55 分钟）
  → 改为「`--async` 提交（0.6~0.8s）+ beat 每分钟轮询（0.8s/次）+ 成功才下载入库回填」；
  新增 `ai_video_job` 表（状态机 / 重试计数 / 回填目标）与 beat 任务 `poll_ai_video_jobs`。
- 实测教训三条（详见 [工具池 §11F.2](../../prd/modules/01-agent-tool-pool.md)）：
  ① 下载参数是 `--out` 而非 `--output`（接口臆造只能真机发现）；
  ② CLI 输出是多行/嵌套 JSON，必须括号深度扫描（否则状态永远 unknown → 永不下载）；
  ③ 改状态前必须重新查询作业（`store_render_output` 会 remove scoped session → detached 对象
  的 commit 静默失效 → 重复下载重复入库，实测产生 9 份重复成品）。
- 真机验收：提交 0.6~0.8s、轮询 0.8s/次、失败分支（百炼真实报错「时长需 2–15 秒」）与成功分支
  （下载 → 入成品库 → 回填消息 → 状态持久化）均跑通。
