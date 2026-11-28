# 音频/视频记忆接入实施计划（2026-11-28）

## 背景

记忆系统已支持图片：`MediaCaptionService` 把图片转成 1–2 句文本描述拼进记忆正文，
原图 URL 留 `metadata.image_urls`，检索仍走文本 embedding。音频/视频目前没有对话入口：
语音消息只把转写文本当 query（音频 URL 不落记忆），音频/视频文件只能进知识库素材中心。

## 目标

**一切媒体 → 文本 → 文本记忆**，不新建多模态向量库、不改检索架构。

| 阶段 | 范围 | 状态 |
|---|---|---|
| P0 | 音频文件：上传 → ASR 转写 → 正文 `[语音] …` + metadata `audio_urls/audio_transcripts` | 本次实施 |
| P1 | 视频文件：抽音轨 ASR + 抽 3 帧视觉描述 → 正文 `[视频] 语音：…；画面：…` | 愿景设计、未实现 |
| P2 | 语音消息把音频 URL 一并提交（可回听） | 愿景设计、未实现 |

## 设计

### 数据契约

- `AssistantAgentChat` 新增 `audio_urls = ListField`（与 `image_urls` 对称，全部对话入口共用）。
- `MemoryWriteDispatcher.enqueue_user(..., audio_urls=[])` → Celery 任务
  `_write_memory_impl(..., audio_urls=[])` → `MemoryWriteService.write_from_conversation(..., audio_urls=[])`。
- `MemoryEvent.metadata` 新增 `audio_urls` / `audio_transcripts`；正文由
  `MediaCaptionService.build_content(query, answer, captions, image_count, transcripts)` 拼接：
  `User: <query>\n[图片] …\n[语音] <转写>\nAssistant: <answer>`。

### 处理流程（复用既有组件，不新建平行机制）

1. 下载音频（沿用 `_resolve_image_data_uri` 的同源校验/大小上限思路）；
2. 构造 `FileStorage(BytesIO, filename)` → `AudioService.audio_to_text`（既有 ASR 入口）；
3. 转写文本截断 300 字、最多 3 条；失败降级为不写该条（不阻断其他媒体/记忆）；
4. 全部失败时正文写 `[语音] 用户发送了 N 段语音（未能转写）`。

### 预算与限制

- 每轮媒体总数 ≤ 3（与图片共用预算）；
- 单条音频 ≤ 5 分钟 / 20MB；超限不转写，只记「用户发送了一段录音」；
- ASR 不计入视觉模型预算（成本远低于视觉/omni）。

### 降级

| 情况 | 行为 |
|---|---|
| ASR 未配置/失败 | 该条跳过；全部失败时写「N 段语音（未能转写）」 |
| 下载失败/超限 | 同上，记 warning，不影响图片与文本记忆 |
| 无 `audio_urls` | 行为与现状完全一致 |

## 任务分解（TDD）

| # | 任务 | 验收 |
|---|---|---|
| T1 | `MediaCaptionService.transcribe(audio_urls)` + 正文拼接扩展 + 单测 | mock 下载与 ASR：成功/失败/超限/最多 3 条 |
| T2 | schema `audio_urls` + chat 服务透传到 dispatcher | 单测：字段进入 dispatcher 调用参数 |
| T3 | Celery 任务签名 + `write_from_conversation` + metadata 透传（含任务层单测） | 任务层测试：`audio_urls` 透传，缺省不报错 |
| T4 | 前端 `ChatComposer` accept 扩 `audio/*`、上传后随消息提交 `audio_urls`；5 个入口透传 | **组件层已完成**：`ChatComposer` 音频按钮/附件条/隐藏 input、`use-chat-audio-upload`（3 条/20MB 校验）、`uploadAudio` 服务、i18n 双侧、hook 测试；**入口接线未做**：HomeView / MobileChat / MyAppChatPanel / PreviewDebugChat 的提交载荷与队列 `entry_payload` 尚未加 `audio_urls`（当前音频附件只在组件层可用，页面还传不出去） |
| T5 | 端到端：真实对话带音频 → 查 `user_memory` 正文含 `[语音]`、metadata 含 `audio_urls/audio_transcripts` | 数据库记录截图/输出 |
| T6 | 文档：`docs/prd/memory-system/01-data-models-and-write-path.md` 多模态小节补音频；API 契约重生成 | `api_contract.py check` 0 硬失败 |

## 不在本次范围

- 视频（P1）与语音消息 URL 元数据（P2）；
- 多模态向量库、全片视频理解、说话人分离/音频情感；
- 旧数据兼容（离线开发模式，本地无需保留旧格式）。
