# 对话附件（图片 / 音频 / 视频 / 文档）

> 对应实现：`api/internal/core/agent/attachment_digest.py`、`api/internal/core/agent/digesters/`、
> `ui/src/shared/components/ChatComposer.vue`、`ui/src/shared/hooks/use-chat-attachment-upload.ts`
> 最后核对：2026-12-04（代码为准）

## 一、产品形态：一个 `+` 号传所有文件

对话框工具行只有一个「添加附件」入口（`data-test="chat-composer-file-input"`），
`accept` **不设限制**、支持多选。选中的文件按类型自动分流——用户不需要先判断
「这是什么类型、该点哪个按钮」。

> 历史：此前有三个按钮（`+` 只收图片 / 麦克风只收音频 / 摄像机只收视频），
> 用户传 PDF 根本做不到。2026-12-04 合并为单一入口。

## 二、附件如何进入本轮对话

核心原则（用户定调）：**媒体交给视觉模型"看完"写成文字，主 LLM 只吃精炼文本 + 少量关键帧。**

```
图片  ────────────────────────────→ 原生多模态（现状）
PDF   → pypdfium2 逐页渲染 + 压缩  → 文字层 + 视觉描述图表
PPT   → python-pptx 文字框 + 内嵌图 → 每页文字全文 + 图片描述
音频  → ASR（带时间戳分段）        ─┐
视频  → 抽音轨 ASR + 每 10s 抽帧   ─┴→ 时间轴描述 + 关键帧
                                        ↓
                          拼进本轮 user 消息（先资料后问题）
```

**不截断内容**：几百页文档也会全部处理，输出的是「每页一段描述」而非原文，
总量天然远小于原文。超预算时走分层摘要并在界面告知用户，绝不砍掉后半部分。

### 各类型处理细节

| 类型 | 处理 | 输出 |
|---|---|---|
| 图片 | 原生多模态注入 | —（模型直接看图） |
| PDF | **文字层优先**（准确率 100%、零成本）；同时渲图交视觉模型补图表/版式 | 每页「文字层」+「图表/版式补充」两段 |
| PPT/PPTX | `python-pptx` 取每页文字框全文（含表格、备注）+ 内嵌图片描述 | 每页文字全文 + 图片描述 |
| 音频 | `AudioService.audio_to_text_with_segments` | 带时间戳转写 |
| 视频 | `MediaCaptionService.describe_videos_detailed` | ASR 全文 + 时间轴（每 10s 一帧）+ 摘要 + 关键帧 |
| Word/Excel/CSV/文本 | `FileExtractor.load(return_text=True)` | 全文 |

> **PDF 文字层优先是硬要求**（2026-12-04 E2E 复现的缺陷）：曾按「文字 ≥200 字才算
> 有文字层」判断，导致一页几十字的标题页被误判为扫描件转去视觉识别，视觉模型把
> 文字读成「无法辨识的方块条」，把 100% 准确的文字丢了。现在只要文字层非空就直接用。

## 三、文件从哪来：三条路由

| 路由 | 触发条件 | 原文件是否上传 |
|---|---|---|
| **桌面本地** | 桌面客户端（Electron）选中文件，`yujianwoDesktop.getPathForFile()` 拿到真实路径 | **否**。前端发 `local://<路径>`，服务端经本机 HTTP bridge 按需分段读字节（用完即弃） |
| **手机本地** | 手机 App（Capacitor Android）选中 `file://` 文件、`LocalFile` 插件能解析出真实路径 | **否**。同上，但走**设备网关**（手机无本地 HTTP 服务） |
| **手机 content://** | 手机选中的文件只有 `content://` URI（Android 10+ Scoped Storage 常见） | 是，但走**分片上传**（≥64MB），或小文件走单次上传 |
| **浏览器上传** | Web 端（浏览器安全模型拿不到真实路径） | 是，落 `upload_file` 记录（走 `/upload-files/*`，大文件走分片） |
| **知识库存档** | 用户显式要求加入知识库 | 是，走既有 `/space/knowledge-bases/<id>/documents/upload`，**不设人为容量上限** |

> **手机上为什么不能一律「不上传」**：Android 10+ 的 Scoped Storage 下，相册/下载等文件
> 只有 `content://` URI，**没有稳定文件路径**可给服务端引用，只能由 App 读字节上传。
> 这是平台限制，不是实现取舍。因此手机端会按实际能力选路，并对大文件自动改用分片。

### 设备本地读取的安全模型

- 路径来自**用户主动选择**（不是模型/前端任意拼的）；
- 读取前把该文件的**所在目录**登记为会话级授权根（`SessionScopeService`，带 TTL、只对本会话有效）；
- worker 侧按「安全根 ∪ 会话授权根」校验，超出即拒绝；
- **只读**，不提供写/删（写删仍走 `os_file_task` 的既有通道）；
- 分段读取（`op=read_chunk`，单块 8MB），GB 级文件不爆内存。

### 云端如何访问到设备（两条通道）

| 设备 | 通道 | 说明 |
|---|---|---|
| 桌面端 | **直连 bridge** | 本机 `127.0.0.1:9876` 的 HTTP 服务，服务端直接 POST `/localfile` |
| 手机 App | **设备网关** | 手机无本地 HTTP 服务，只能主动外连 Socket.IO `/device`；服务端经 `device_dispatch` 下发，设备执行后 `POST /desktop/gateway/result` 回传 |

`local_kb_storage_service._call_local_file` 是这条分流的**单一入口**：先尝试直连 bridge，
解析不到就回退网关（手机必然落到这条）。两条通道返回同构 JSON，上层无感知。

**手机设备的注册**：`bridge_origin` 存占位值 `gateway://device`
（`desktop_device_service.is_gateway_origin()` 识别），`resolve_bridge*` 遇到占位即返回 None
→ 自动走网关。设备记录照常参与在线判定、默认设备、会话绑定。

## 四、上传端点与限制（单一事实源）

前端限制：`ui/src/shared/hooks/use-chat-attachment-upload.ts` 的
`ATTACHMENT_LIMITS` / `ATTACHMENT_MAX_BYTES`；后端白名单：`api/internal/entity/upload_file_entity.py`。

| 类型 | 每轮上限 | 单文件上限 | 端点 |
|---|---|---|---|
| 图片 | 5 | 10MB | `POST /upload-files/image` → `{image_url}` |
| 音频 | 3 | 20MB | `POST /upload-files/audio` → `{audio_url}` |
| 视频 | 2 | 50MB | `POST /upload-files/video` → `{video_url}` |
| 文档 | 5 | 200MB | `POST /upload-files/file` → `{key,...}`（**返回 key，不是 URL**） |

> `/upload-files/file` 自 2026-12-04 起对普通用户开放（此前在用户端黑名单里，用户传 PDF 直接 403）。
> 安全边界由「白名单扩展名 + 体积上限 + upload_file 归属校验」保证。

## 五、请求契约

`POST /assistant-agent/chat` 与 `/app/chat`、Web App 调试接口都接受：

```json
{
  "query": "这几个附件分别讲什么",
  "image_urls": ["https://.../a.png"],
  "audio_urls": ["https://.../a.mp3"],
  "video_urls": ["https://.../a.mp4"],
  "file_urls": ["2026/12/04/uuid.pdf", "local://D:/素材/大报告.pptx"]
}
```

- `image_urls` / `audio_urls` / `video_urls`：可访问 URL；
- `file_urls`：**对象存储 key** 或 `local://<本机路径>`（二者都支持）；
- 数量与体积上限见上表；越界时后端拒绝并返回可读原因。

响应流中会下发 `attachment_notes` 事件（`{notes: string[]}`），
用于告知「已做分层摘要 / 某页图像识别失败 / 附件路径不可读」等处理结果——
**不允许静默跳过**。

## 六、排障

| 现象 | 先查 |
|---|---|
| 附件在上传但 Agent 答不出内容 | `assistant_agent_service.py` 的日志「附件预处理完成：audio=? video=? file=? text=?字」；text=0 说明解析阶段失败 |
| 文档上传 403 | `/upload-files/file` 是否又被加回 `support._USER_API_BLOCKED_PREFIXES` |
| `local://` 读取被拒 | worker 日志 `path_outside_local_kb_root` → 检查 `SessionScopeService` 授权是否登记（`granted_via=attachment_picker`） |
| 手机选完文件仍在上传 | 正常：`content://` 文件没有稳定路径，只能由 App 读字节上传；大文件自动走分片 |
| 手机端「设备不在线」 | 查 App 是否启动成功（`App.vue` 里的 `registerMobileDevice` + `startDeviceGateway`）；服务端链路标记 `device-link:<device_id>` 是否在 Redis |
| 手机网关连不上 | 查 `/device` 命名空间鉴权（`device_id + bridge_token`）；手机 token 是 `gateway-<deviceId>`，注册时已加密落库 |
| 扫描件内容缺失 | 正常降级：`attachment_notes` 会说明「图像识别未成功」 |
| PDF 只拿到图像描述、没有原文 | 检查 `pdf_digester` 的 `_extract_page_texts` 是否返回了文字（文字层优先是硬要求） |
