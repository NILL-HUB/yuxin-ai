# 多模态记忆改造：媒体资产保真 + 分层检索（2026-11-28）

## 问题

现方案只把媒体压成 1–2 句摘要写进记忆，**原始内容（图片细节、语音全文、视频时间轴）全部丢失**。
用户追问「视频里第 3 分钟讲了什么」时，记忆里没有真实内容，模型只能编。
摘要适合浅检索，不能承担细节回答。

## 目标

1. **媒体资产独立保真存储**：图片存完整文字描绘；音频存全文转写 + 核心要点；视频存时间轴 + 整体摘要。
2. **记忆正文只放摘要**（参与召回），资产 id 挂在 metadata。
3. **分层检索**：
   - 浅检索：正常记忆召回命中摘要；
   - 深检索：新增工具 `media_memory_read`，按 media_id / 时间段 / 语义问题读取资产的时间轴或全文。

## 数据模型

新表 `memory_media_asset`：

| 列 | 类型 | 说明 |
|---|---|---|
| id | uuid PK | 资产 id |
| owner_account_id / owner_type / owner_admin_user_id / owner_agent_id | 同 user_memory 主体列 | 多主体一致 |
| memory_id | uuid nullable | 关联的 user_memory.id（同类一次写入一条） |
| kind | varchar(16) | image / audio / video |
| url | text | 原媒体 URL（可回显） |
| duration_sec | float | 音视频时长 |
| summary | text | 核心要点（进记忆正文，≤300 字） |
| detail_text | text | 图片完整描述（≤1200 字）或音视频概览 |
| transcript | text | 音频全文转写（视频为音轨全文） |
| timeline | jsonb | 视频时间轴：`[{start,end,caption,transcript}]`；音频可为分段转写 |
| created_at | timestamptz | |

记忆侧：`user_memory.metadata.media_asset_ids = [...]`（三路径透传白名单加入）。

## 处理

| 媒体 | 处理 | 正文（记忆） |
|---|---|---|
| 图片 | 结构化完整描述（主体/动作/环境/文字/构图/颜色/细节，≤1200 字） | 完整描述（截断 600 字） |
| 音频 | ASR 全文转写（`audio_to_text_with_segments`，可带时间戳）+ LLM 提炼要点（≤300 字） | 要点摘要 + `（全文见媒体资产）` |
| 视频 | 每 5–10 秒抽帧描述 + 音轨分段转写，按时间窗合并成时间轴；LLM 从时间轴提炼整体摘要（≤300 字） | 整体摘要 + 时间轴段数 |

视频时间轴粒度：≤60s 视频按 10s 一段（约 6 段），每段同时给画面 caption 与音轨文本。

## 检索

新增 builtin 工具 `media_memory_read`：

```
media_memory_read(query: str, media_id: str = "", start_sec: float | None, end_sec: float | None)
```

- 无 media_id：按 query 匹配当前主体最近媒体资产（summary/detail 关键词 + embedding 相似度），返回 id + summary + 时间轴目录（每段起止与一句话）；
- 有 media_id + 时间段：返回该段完整 caption + transcript；
- 有 media_id + query：对时间轴段做相似度排序，返回 top3 段原文。

工具挂载：`internal/core/tools/builtin_tools/providers/memory_tools/`（py + yaml + providers.yaml 登记），助手默认工具池自动可用。

## 任务（已全部完成，2026-11-28）

| # | 任务 | 验收 |
|---|---|---|
| M1 | 迁移 + `MemoryMediaAsset` model | 迁移单 head、表可写入 |
| M2 | `MediaCaptionService`：图片详细描述 / 音频全文+要点 / 视频时间轴+摘要 | 单测（mock 模型与 ffmpeg）：结构、上限、失败降级 |
| M3 | `MediaMemoryService`：落资产、关联记忆、按时间段/语义读取 | 单测：写入后可按 id/时间/query 读回 |
| M4 | `write_from_conversation` 接资产；正文/摘要分离；metadata 透传 asset ids | 端到端：真实图片/音频/视频写入后，DB 有资产与摘要 |
| M5 | `media_memory_read` 工具 + providers 登记 + 挂载验证 | 工具可被助手调用（audit_tool_execution 通过） |
| M6 | 文档 + 契约 + 提交 | `api_contract check` 0 硬失败 |

## 边界

- 不做多模态向量库；资产全文按需读取，不参与每轮召回（避免上下文膨胀）；
- 视频 >60s / 音频 >5 分钟只处理前半段并在 summary 标注「已截断」；
- 旧数据不兼容（离线开发模式）。
