# 对话附件统一入口：一个 `+` 号支持所有文件类型

> 状态：**已实现**（2026-12-04）。实现文档见 [对话附件 API](../../api/conversation-attachments-api.md)。
> 本文件保留设计过程与取舍记录（含三次按用户反馈重定的方案）。
>
> 原始状态：待审核（2026-12-04，v4 — 按用户第三轮定调重写）
> 用户定调（原话）：
> 1. 「附件上传按钮有多余的，一个 + 号可以选择上传类型」
> 2. 「大 PPT 不可能是文字多，而是图片或视频太大，**不能截断**，几个 G 的 PDF 也正常，需要压缩」
> 3. 「**全部都直接让视觉模型把内容用文字描述出来**，让模型看完之后提炼内容来工作，
>    而不是塞给 LLM 一堆难以处理的语料和图片」
> 4. 「视频一样，给视觉模型看完然后用**文字时间轴**把内容描述完整出来，再抽一些关键帧一起给」
> 5. 「**大视频一样交给视觉模型处理就行了，转码干什么**。缓存到本地让模型读，或者干脆
>    直接让模型读上传路径的本地视频文件，**不用真的上传到服务器端**。云端处理可以缓存到
>    本地；**桌面客户端或手机直接读本地大文件**处理，省事。PPT 和 PDF 都可以这样处理。
>    除非用户要求上传到知识库——那是另一条链路，**也用不着设容量上限**，用户想存就存，
>    容量是自己的」

## 一、最终设计：三条路由，按「文件在哪」决定

```
用户选了一个文件
      │
      ├─【A】文件在设备本地（桌面端 / 手机 App）
      │     → 不上云。设备侧读本地路径 → 视觉/ASR 预处理 → 只回传文字+关键帧
      │
      ├─【B】文件在浏览器本地（Web 端，无设备）
      │     → 上传到服务端临时缓存（不落知识库）→ 服务端预处理 → 用完即弃
      │
      └─【C】用户明确要"存到知识库"
            → 走知识库上传链路（已有），无容量上限，按账号存储配额
```

关键点：**A 和 B 都不把原始文件长期存在服务端**，只把「视觉模型看完写的文字 + 少量关键帧」留给主 LLM。
C 是用户主动要求存档，才真正入库，且**不设人为容量上限**（用户自己的配额，想存就存）。

## 二、现状核查（代码实测，含子代理独立复核）

### 2.1 前端：三个按钮 + 两处断链

`ChatComposer.vue` 三个上传按钮：`+`（image）、麦克风（audio）、摄像机（video）。

**断链 1**：`assistant-agent.ts:26-32` 请求体只有 `image_urls`，`audio_urls`/`video_urls`
从未发出（`HomeView.vue:1843-1851` 只传 `humanImageUrls`）。
**断链 2**：`MyAppChatPanel.vue:257` 传了音视频，但 `my-apps.ts:14-20` 的请求体又只取 `query/image_urls/conversation_id`。

### 2.2 后端：只有图片进本轮上下文

| 类型 | 进本轮对话 | 写记忆 | 说明 |
|---|---|---|---|
| 图片 | ✅ 多模态 | ✅ | 唯一完整类型 |
| 音频 | ❌ | ✅ ASR | 发语音问问题，本轮答不出来 |
| 视频 | ❌ | ✅ 抽帧+ASR | 同上，且 `MAX_VIDEO_SECONDS=60` |
| 文档 | ❌ 无字段 | ❌ | `AssistantAgentChat` 无 `file_urls` |

补充事实（子代理复核）：这些 WTForms schema 的 `.validate()` **在聊天路径从未被调用**
（`assistant_agent_tasks.py:675` 直接赋值），所以 schema 里的数量上限在生产上**未生效**。

### 2.3 已有可复用能力（全部实测）

| 能力 | 实现 | 复用点 |
|---|---|---|
| 视觉模型（单图） | `vision_invoke.invoke_vision_model(data_uri, prompt)` | A/B 的页面/帧描述 |
| 视觉模型（**多图一次**） | `invoke_vision_model_multi(uris, prompt)` | 批量描述省调用 |
| 图片压缩 | `model_entity._compress_image_for_llm`（1280px JPEG q85） | 提为公共工具 |
| ASR（全文+分段时间戳） | `AudioService.audio_to_text_with_segments()` | 音频/视频音轨 |
| **视频时间轴描述** | `MediaCaptionService.describe_videos_detailed()`（已实现「ASR 全文 + 每 10s 一帧 + 时间轴 + 摘要 + 关键帧」） | 视频核心 |
| PDF 文本抽取 | `FileExtractor`（pypdf） | 文字层 |
| **PDF 逐页渲染** | `pypdfium2==5.5.0`（已装，零使用，惰性 `get_page(i)`） | 页面视觉 |
| **PPT 文字+内嵌图** | `python-pptx 1.0.2`（`shape.image.blob`） | PPT 核心 |
| **设备侧读本地文件** | `local_kb_storage_service.read_local_kb_file()` + bridge `/localfile` + gateway `/file` `/localfile` | **路线 A 的基础** |
| 分片上传 | `ChunkedUploadService`（上限按套餐 `max_single_file_gb`） | 路线 B 大文件 |
| 流式上传/下载 | `upload_local_file` / `download_file`（不进内存） | 路线 B/C |
| ffmpeg | 容器内 5.1.9 | 抽帧/抽音轨 |
| LibreOffice | **容器内不存在** | 所以 PPT 不渲染整页 |

**`read_local_kb_file` 现状限制（需扩展）**：
- 读取时整个文件 base64 进内存（`_MAX_READ_BYTES=2GB`）——G 级文件会爆内存
- 路径被限制在「本地知识库根目录」内（`local-file-service.js` 的 `isInsideRoot`）
- 已有注释明确「按需读取字节用于解析（ASR/视觉），用完即弃，原文件不上云」——**正是本次要的语义**

## 三、方案

### 3.1 路线 A：设备本地处理（首选，最省事）

**新增设备端点** `POST /localfile/analyze`（bridge → worker 侧执行）：

```json
// 请求
{ "op": "analyze", "path": "D:/videos/big.mp4", "kind": "auto",
  "max_pages": 0, "prompt_profile": "document|video|audio" }
// 响应（只回文字 + 关键帧，不回原文件）
{ "ok": true, "kind": "video", "text": "...时间轴描述...",
  "timeline": [...], "keyframes": ["data:image/jpeg;base64,..."],
  "meta": { "duration": 754.2, "frames": 12, "size": 3865470566 } }
```

**执行位置**：优先在**设备侧**做（省带宽、不占云端 CPU）。但视觉模型在云端，
所以实际是「设备抽帧/转码片段 → 上传少量帧/音频片段 → 云端视觉模型描述」。
这一步必须明确：**设备上不可能跑视觉模型**（模型在云端/API），
所以「不上传原文件」≠「完全不出网」，而是**只上传抽出来的少量帧与音轨片段**。

**`isInsideRoot` 扩展**：新增「用户显式选择的文件」授权通道。
用户通过文件选择器主动挑的文件，路径经一次确认后加入该会话的临时授权集
（复用既有 `SessionScopeService` 授权目录机制），而非放宽全局根目录限制。

**流式读取**：`read_local_kb_file` 增加 `op=stat` 与**分段读**（`offset/length`），
避免 G 级文件 base64 全量进内存。预处理本身在设备侧完成，服务端只需接收结果。

### 3.2 路线 B：Web 端临时缓存

浏览器选的文件没有本地路径可用，必须上传。但：

- **不落知识库**，落「会话临时区」，`expires_at` 后自动清理（建议 24h）
- 大文件走分片上传（`/space/chunked-uploads/*`，上限按套餐）
- 服务端预处理后**原始文件即可标记待清理**（保留一段时间供用户回看关键帧/重解析）
- **不设额外容量上限**：跟随账号存储配额（用户自己的容量）

### 3.3 路线 C：用户要求存知识库

直接复用 `POST /space/knowledge-bases/<id>/documents/upload`，**无改动**。
**不设人为容量上限**，只受账号存储配额约束（用户原话：「用户想存就存，容量是自己的」）。

### 3.4 统一 digest 层（A/B 共用）

`api/internal/core/agent/attachment_digest.py`：

```python
@dataclass
class AttachmentDigest:
    text: str              # 注入主 LLM 的结构化文本
    keyframes: list[str]   # 关键帧（少量，已压缩）
    notes: list[str]       # 给用户的处理说明

def digest_attachments(*, image_urls, audio_urls, video_urls, file_urls,
                       account_id, device_id="", progress=None) -> AttachmentDigest
```

| 类型 | 处理 | 输出 |
|---|---|---|
| 图片 | 直传多模态（现状不变） | — |
| **PDF** | `pypdfium2` 惰性逐页渲染 → 压 1280px → 视觉模型描述（每批 10 页合并调用） | 逐页文字描述（含图表/版式/关键数字） |
| **PPT** | `python-pptx` 逐页取**文字框全文** + **内嵌图片**（压缩）→ 视觉描述图片 | 每页「文字全文 + 图片描述」 |
| **音频** | `audio_to_text_with_segments()` | 带时间戳转写 |
| **视频** | `describe_videos_detailed()` | **时间轴** + ASR 全文 + 摘要 + 关键帧 |
| Word/Excel/其他 | `FileExtractor.load(return_text=True)` | 全文 |

**「不截断」的实现**：全部页都处理，输出是「每页一句描述」而非原文，
总量天然远小于原文。若最终文本仍超预算，做**分层摘要**并告知用户，绝不砍后半部分。

**注入位置**：`DirectAnswerExecutor._build_user_message_content()`；
关键帧走既有 `image_urls` 多模态链路。必须覆盖 `AssistantAgentService` 的
**5 处执行路径**（直答 1092/1426/1726、单智能体 1600/1835）。

### 3.5 前端：单按钮 + 三路分流

`ChatComposer.vue`：删麦克风/摄像机按钮（含 ref/props/事件），`+` 改 `accept="*/*"` + `multiple`。

`ui/src/shared/hooks/use-chat-attachment-upload.ts`（新建）：

```ts
export const classifyAttachment = (file: File): 'image'|'audio'|'video'|'document'|'unsupported'
export const resolveAttachmentRoute = (file: File, ctx: {
  hasLocalPath: boolean   // 桌面端由 Electron 提供真实路径
  wantKnowledgeBase: boolean
}): 'device-local' | 'upload-temp' | 'knowledge-base'
```

**关键**：桌面端（Electron）选中文件后能拿到**真实本地路径**，
此时走路线 A，**完全不上传**；浏览器 Web 端拿不到真实路径（安全限制），只能走路线 B。

服务层修断链：`assistant-agent.ts` 请求体补 `audio_urls`/`video_urls`/`file_urls`；
`useAssistantAgent.ts` 的 7 个位置参数改 options 对象。

### 3.6 容量与数量上限（单一事实源）

| 项 | 值 | 说明 |
|---|---|---|
| 每轮附件数 | image 5 / audio 3 / video 2 / document 5 | 与既有常量对齐；**在 schema 里真正生效**（补 `.validate()` 调用或路由层校验） |
| 单文件大小 | **不设人为上限** | 路线 A 不上传；路线 B/C 受账号存储配额约束 |
| 会话临时缓存保留 | 24h | 到期清理，避免占满磁盘 |
| 知识库存档 | 无上限 | 用户自己的配额 |

## 四、改动清单

### 后端
1. `schema/assistant_agent_schema.py`、`app_schema.py`、`web_app_schema.py` — `file_urls` + 校验；**补 `.validate()` 调用点**（当前聊天路径未调用，上限形同虚设）
2. `core/agent/attachment_digest.py`（新建）— 统一 digest 入口
3. `core/agent/digesters/pdf_digester.py`（新建）— pypdfium2 逐页 + 压缩 + 批量视觉
4. `core/agent/digesters/pptx_digester.py`（新建）— python-pptx 文字 + 内嵌图
5. `lib/image_compress.py`（新建）— 从 `model_entity` 提取公共压缩函数
6. `service/local_kb_storage_service.py` — 新增 `op=stat` / 分段读；授权根扩展到「用户显式选择的文件」
7. `service/executors/direct_answer_executor.py` — 注入 digest 文本 + 关键帧
8. `service/assistant_agent_service.py` — 5 处路径传 digest；记忆写入加 `file_urls`
9. `service/chat_run_dispatch_service.py`、`chat_queue_service.py` — 透传 `file_urls`
10. `app/http/account_auth_routes.py` — `/upload-files/file` 从 `_USER_API_BLOCKED_PREFIXES` 移除（当前普通用户 403，是隐藏阻断）；或改走 `/space/files/upload`

### 桌面端 / 设备
11. `desktop/main.js`、`desktop/local-file-service.js` — `/localfile` 支持 `analyze` op（本地抽帧/抽音轨，只回结果）
12. `desktop/bridge.js` — 路由表加 `/localfile/analyze`

### 前端
13. `ChatComposer.vue` — 三按钮合一
14. `hooks/use-chat-attachment-upload.ts`（新建）— 分流 + 三路路由
15. `services/upload-file.ts` — `uploadDocument`、`uploadTemp`（会话临时区）
16. `services/assistant-agent.ts` — 补三个字段
17. `hooks/use-assistant-agent.ts` — options 传参
18. `views/pages/HomeView.vue` — 接入 + 文档预览 + 提交透传
19. `mobile/MobileChat.vue`、`widget/WidgetChatView.vue`、`web-apps/IndexView.vue` — 同步
20. i18n 双侧

### 测试
21. `hooks/__tests__/chat-attachment-upload.spec.ts` — 分流矩阵 + 三路路由
22. `components/__tests__/ChatComposer.spec.ts` — 只剩一个上传按钮
23. `api/test/internal/core/agent/test_attachment_digest.py` — 四类 + 失败隔离 + 关键帧
24. `api/test/internal/core/agent/test_pdf_digester.py` — 逐页、压缩、批量
25. `api/test/internal/core/agent/test_pptx_digester.py` — 文字 + 内嵌图
26. `api/test/internal/service/test_local_kb_storage_service.py` — 分段读、授权扩展
27. schema 校验（含 `.validate()` 真正被调用）

## 五、验证方式

1. 单测：分流矩阵、三路路由、digest 四类、压缩生效、失败隔离
2. **不截断验证**：构造 50 页 PDF，断言输出含全部 50 页描述
3. **不上传验证**（路线 A）：桌面端选本地大文件，断言服务端**没有收到原文件**（抓包/日志），只有文字+关键帧
4. 真机：一个 `+` 上传 pdf/docx/pptx/png/mp3/mp4，四类都进待发列表
5. 端到端：上传含图 PPT 提问，断言回答引用幻灯片文字
6. 断链验证：抓请求体确认 `audio_urls`/`video_urls`/`file_urls` 真实发出

## 六、必须先说清的边界（不能糊过去）

| 边界 | 说明 |
|---|---|
| **设备上跑不了视觉模型** | 模型是云端 API。路线 A「不上传原文件」成立，但**抽出的帧/音轨片段仍要出网**（几 MB 而非几 GB）。这是物理限制，不是实现偷懒 |
| **PPT 无 LibreOffice** | 不能整页渲染。走「文字框全文 + 内嵌图逐张描述」，版式位置关系用「第 N 页第 M 张图」近似 |
| **手机端限制** | 手机 App 能读本地路径，但大文件抽帧耗电耗时；建议超过阈值提示用户改用桌面端 |
| **GB 级 PDF 逐页视觉成本** | 全部页都看图 = 大量视觉调用。50 页 ≈ 5-10 次批量调用。这是「不截断」的必然代价，已确认接受 |
| **路线 A 需要桌面端配合改动** | 要改 `desktop/main.js` + `local-file-service.js` + 重新打包桌面端。这是本次最大的工程项，需要单独排期 |
| **`/upload-files/file` 对用户 403** | 已确认 `support.py:928` 把它列入用户禁用前缀。当前用户端真正可用的是 `/space/files/upload`，需明确走哪条 |

## 七、建议的实施顺序（降风险）

1. **第一步（立刻可用，不依赖桌面端）**：单按钮 UI + 修音视频断链 + Web 端上传临时缓存 + 服务端 digest（PDF/PPT/音频/视频全部走视觉预处理）。这一步就能让 Web 端「一个 + 号支持所有文件」。
2. **第二步（设备侧优化）**：桌面端 `/localfile/analyze`，让本地大文件不上传。需要改桌面端并重新打包。
3. **第三步（可选）**：手机端本地读取。

## 八、待确认

1. **路线 A 需要改桌面端并重新打包发版**，是否本轮就做？还是先做第一步（Web 端完全可用），桌面端本地读文件单独排期？
2. **会话临时缓存 24h** 是否合适？（到期自动清理，避免磁盘占满）
