# 口播视频（数字人）能力：选型评估与落地（2026-10-20）

> **定位**：内部调研快照 + 落地记录（**非权威**，见 [docs/README.md](../README.md) 对 `research/` 的说明）。
> **触发需求**：小钰要能「制作口播视频」，而不是素材拼接；商业 SaaS 系统，明确要求 API 直调（本地渲染不现实），
> 并追问「GPU 租赁是否比 API 直调划算」。

---

## 一、结论

1. **现阶段用 API 直调，不自建 GPU**。自建（MuseTalk + 0.3 FTE 运维 + 一次性集成按 12 月摊销）固定成本约
   ¥0.7–1.4 万/月，对 API ¥3/条口径的**盈亏平衡 ≈ 4,700 条/月（158 条/天）**；月产稳定 >5,000 条后，
   「第三方 RTX 4090（AutoDL ≈¥1.88/小时）+ MuseTalk」单条可降到 **¥0.05–0.09（30s）**，才有 10–100 倍空间。
   云厂商 GPU（A10/T4 约 ¥8.7–9.5/小时）比第三方 4090 贵 4–5 倍，低利用率下更不划算。
2. **主链路 = 阿里云百炼（已有 DashScope 凭证）**：`bl video ref`（模型 `wan3.0-video`）原生支持
   **「用户视频 + 音频 → 口型驱动」**与「照片 + 音频」，按秒计费、无需训练形象、无需额外企业资质。
   这与现有 `bailian_video_service` 同源，接入成本最低。
3. **备选**：腾讯云 2D 照片数字人（≈¥3.3/分钟，量产降本，需开通数智人/形象包/审核）；
   火山即梦 OmniHuman 1.5（1 元/秒，效果最好、≤60s，需新账号）。
4. **TTS 复用现有 SiliconFlow（CosyVoice2 / MOSS）**；音色白名单已收敛到实际支持集合
   （`alex/anna/bella/benjamin/charles/claire/david/diana`），任何不支持音色自动回退 `alex`。

## 二、API 对比（60 秒口播、单条成本）

| 方案 | 单条成本 | 门槛 | 关键限制 |
|---|---|---|---|
| **百炼 `bl video ref`（主链路）** | 按秒计费（参考 Wan S2V 720P 0.9 元/s ≈ ¥54；以账单为准） | 实名 + 内容合规 | 单次时长有限（实测 5s 档）→ 长文稿分段拼接 |
| 腾讯云 TCADH 照片数字人 | ≈ ¥3.3/分钟（10h 包 ¥2000；形象 19.9 元/个） | 需开通数智人、形象包、内容审核 | 单次 2–60s；跨视频形象可复用 |
| 火山即梦 OmniHuman 1.5 | ≈ ¥60（1 元/秒） | 需火山账号与开通 | ≤60s，效果最好，支持多人 |
| 阿里云 IMS 数字人 | ≈ ¥9.9/分钟（定制 6999 元/次） | 企业订阅 | 固定形象、返回字幕时间戳 |
| GPU 自建（MuseTalk + 4090） | ¥0.05–0.09/条（30s） | 月产 >5000 条 | 运维 + 质量风险；API 兜底 |
| 硅基智能 Duix | 订阅制（国内价格未公开） | 商务签约 | 实时交互向 |

> 其它 GPU 成本口径：自建包月 30% 利用率 30s 单条约 ¥0.10；云厂商 T4 包月 30% 约 ¥0.25/条（贵 4–5 倍）。

## 三、实机实测（2026-10-20）

| 项 | 结果 |
|---|---|
| 照片驱动（`--image` + `--image-voice`） | 1080×1920 / 30fps / 5.04s / 带音轨 / 25MB / **约 2 分钟出片**；抽帧确认嘴部在说话 |
| 视频驱动（`--ref-video` + `--video-voice`） | 1080×1920 / 30fps / 5.04s / 18MB；口型正常（用上一轮成片作素材） |
| 水印开关 | `--watermark false` 下平台水印消失（用**干净素材**验证）；若 ref-video 素材本身带水印会被继承 |
| 工具级端到端（`TalkingVideoService`） | 720×1280 / 3.67s / **458KB**（转码后）；ASS 字幕正确渲染、右下角应用层「AI 生成」标识；成品入成品库 |
| 真实对话链路 | 小钰自动用 `file_center` 找到素材 entry_id → 调 `create_talking_video` 派发异步任务（参数完整、名称自拟） |
| **额度边界** | 实测约 4 次后百炼返回 `AllocationQuota.FreeTierOnly`（**免费额度耗尽**，账号开启「仅用免费额度」）→ 继续验证与上线需在百炼控制台**关闭该模式或充值**（用户侧操作） |

## 四、落地实现（已提交）

- **服务** `api/internal/service/talking_video_service.py`：
  文稿按句切段（18 字/段）→ 逐段 TTS（mp3 + ffprobe 时长）→ 逐段 `bl video ref`
  （**并发提交**，`--duration 5 --watermark false`）→ 轮询 → 下载 → 每段裁到音频时长（口型与音轨严格对齐）
  → 拼接视频/音轨 → ASS 字幕（按段精确时间轴，复用 `render_ass`）→ 可选 BGM（循环 + 压低混音）
  → 应用层「AI 生成」标识（drawtext，默认开启，符合深度合成标识要求）→ 转码（CRF 24）→ 成品库。
- **工具** `create_talking_video`（异步，完成后回填对话成片）+ Celery 任务
  `internal.task.talking_video_tasks.talking_video_generate_task`（四件套登记 + `assistant_agent_service` 挂载）。
- **基础设施**：api 镜像补装 `ffmpeg`（字幕烧录/裁剪/拼接/探测；此前镜像只有字体没有 ffmpeg）。
- **口径收敛**：`audio_service.SUPPORTED_TTS_VOICES` 成为音色唯一权威（修正此前混入 OpenAI 名
  `alloy/nova` 导致 SiliconFlow 400 的隐患）；400 错误透出服务端原因。

## 五、已知限制与后续

- **分段拼接**：单段 5 秒（`--duration 5`），长文稿按 18 字/段切分；段间可能有轻微动作跳变
  （同素材、同音色、同构图可缓解）。素材建议 5–15 秒、正面半身、光线稳定、人物位移小。
- **计费**：口播尚未接入用户侧计费（按次计价能力已存在，待运营定价后挂 feature_key 并记录实际秒数）。
- **形象一致性**：主链路是「每次用用户给的视频/照片」，跨视频同一形象需用户复用同一素材；
  若要求训练型固定形象，走腾讯云 2D 照片数字人（19.9 元/个 + 审核）或阿里云 IMS 定制（6999 元/次）。
- **效果优先**：可切火山 OmniHuman（1 元/秒，≤60s）；**降本优先**：腾讯 TCADH（3.3 元/分钟）。
- **合规**：用户肖像需书面授权；生成内容按深度合成规定显著标识（应用层默认「AI 生成」角标）。

## 六、主要来源

- 阿里云百炼计费与 Wan S2V API：`help.aliyun.com/zh/model-studio/billing-for-model-studio`、
  `help.aliyun.com/zh/model-studio/wan-s2v-api`
- 腾讯云数智人价格与照片免训练 API：`cloud.tencent.com/document/product/1240/101944`、`.../1240/118475`
- 火山即梦 OmniHuman 产品与计费：`docs.volcengine.com/docs/JimengAI/...`
- 阿里云 IMS 数字人计费：`help.aliyun.com/zh/ims/digital-human-and-voice-cloning-1`
- 开源参考（MuseTalk/LivePortrait/Wav2Lip/SadTalker/EchoMimic）：GitHub 仓库（许可与硬件要求见调研记录）


---

## 2026-10-21 补充：小狐狸（WorkAI）数字人接入

- **文档**：https://apidoc.workai.cc （视频对口型 / 声音克隆 / 语音合成 / 任务查询 / 余额）。
- **实际服务地址**：`https://api.workai.cc`，鉴权头 `Authorization: <小狐狸接口key>`（无 key 返回 `Authentication failed`）。
- **采用链路**：`POST /api/v1/tts`（系统音色，异步）→ 轮询 `POST /api/v1/getTaskDetail`（`type=tts`）拿 `audio_url` + `srt_url` → `POST /api/v1/lipsync`（`video_url` + `audio_url`）→ 轮询 `type=lipsync` → 下载并转存。
- **与百炼的差异**：小狐狸单次对口型覆盖整段音频，不需要分段；输出画面跟随素材（不能指定比例/分辨率）。百炼按段生成、可控制比例/分辨率，但单段时长受限。
- **计费**：账户点数（实测余额 1000 点）；单价与扣点规则以服务商控制台为准（文档未公开）。
- **接入位置**：`api/internal/service/workai_service.py` + `TalkingVideoService` 的 `workai` 通道；凭证 `WORKAI_API_KEY` 存 admin「内置工具-凭证」。
- **真实链路实测**：7.38s 成片、1080×1920、2.33MB、耗时 279s，SRT 字幕与「AI 生成」标识正常，成品入成品库。
