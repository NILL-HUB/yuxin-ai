/**
 * 对话附件上传：一个「+」号选中的任意文件，按类型分流并逐个上传。
 *
 * ## 为什么要有这一层（2026-12-10 收敛）
 *
 * 2026-12-04 起主对话页（HomeView）与移动端（MobileChat）已把入口合并成
 * 单个「+」，但**上传执行逻辑在两处各抄了一份**（~120 行/处），而桌面组件
 * 对话（WidgetChatView）仍只收图片、应用内对话（MyAppChatPanel /
 * PreviewDebugChat）仍是「图片 / 音频 / 视频」三个独立入口。
 *
 * 本 composable 是**上传执行的唯一实现**：分类、校验、串行上传、失败提示
 * 全部在这里；宿主页面只持有附件列表 refs 与隐藏 input。
 *
 * 类型判定与限流规则见 `use-chat-attachment-upload.ts`（单一事实源），
 * 这里只负责「按分好的组走对应上传通道」。
 */
import { ref, type Ref } from 'vue'

import {
  ATTACHMENT_MAX_BYTES,
  ATTACHMENT_CHUNKED_THRESHOLD,
  checkAttachment,
  classifyFiles,
  resolveLocalFilePath,
  toLocalFileRef,
  type AttachmentKind,
} from '@/shared/hooks/use-chat-attachment-upload'
import { uploadAttachmentChunked } from '@/shared/services/chunked-upload'
import { uploadAudio, uploadDocument, uploadImage, uploadVideo } from '@/shared/services/upload-file'

export type AttachmentBucket = Exclude<AttachmentKind, 'unsupported'>

export type AttachmentUploadOptions = {
  imageUrls: Ref<string[]>
  audioUrls: Ref<string[]>
  videoUrls: Ref<string[]>
  documentKeys: Ref<string[]>
  documentNames: Ref<string[]>
  /**
   * 文档附件是否优先「就本地解析」（`local://` 真实路径）。
   * 桌面端 / 手机 App 为 true：几个 G 的 PPT/PDF 不必上传，服务端按需读字节。
   */
  preferLocalDocuments?: boolean
  /** 拿不到本地路径时，超过阈值的文档是否走分片上传（移动端/桌面端为 true） */
  chunkedLargeDocuments?: boolean
  /** 上传失败提示（宿主注入 i18n，hook 内不硬编码文案） */
  onUploadFailed?: (file: File, error: unknown) => void
}

export const useChatAttachments = (options: AttachmentUploadOptions) => {
  const { imageUrls, audioUrls, videoUrls, documentKeys, documentNames } = options

  const imageUploadLoading = ref(false)
  const audioUploadLoading = ref(false)
  const videoUploadLoading = ref(false)
  const documentUploadLoading = ref(false)
  /** 兼容既有宿主命名的聚合 loading（任一类型在上传即为 true） */
  const uploadLoading = ref(false)

  const clearLoading = () => {
    imageUploadLoading.value = false
    audioUploadLoading.value = false
    videoUploadLoading.value = false
    documentUploadLoading.value = false
    uploadLoading.value = false
  }

  const countOf = (kind: AttachmentBucket): number => {
    if (kind === 'image') return imageUrls.value.length
    if (kind === 'audio') return audioUrls.value.length
    if (kind === 'video') return videoUrls.value.length
    return documentKeys.value.length
  }

  /**
   * 上传单个文件到对应通道。
   *
   * 文档类型有两条额外分支：
   * - 能拿到本机真实路径且 `preferLocalDocuments` → 发 `local://` 引用（不上传）；
   * - 否则超过阈值且 `chunkedLargeDocuments` → 分片上传（避免单次 multipart 超限）。
   */
  const uploadOne = async (kind: AttachmentBucket, file: File) => {
    if (kind === 'image') {
      imageUploadLoading.value = true
      uploadLoading.value = true
      const resp = await uploadImage(file)
      const url = String(resp?.data?.image_url || '')
      if (url) imageUrls.value.push(url)
      return
    }
    if (kind === 'audio') {
      audioUploadLoading.value = true
      uploadLoading.value = true
      const resp = await uploadAudio(file)
      const url = String(resp?.data?.audio_url || '')
      if (url) audioUrls.value.push(url)
      return
    }
    if (kind === 'video') {
      videoUploadLoading.value = true
      uploadLoading.value = true
      const resp = await uploadVideo(file)
      const url = String(resp?.data?.video_url || '')
      if (url) videoUrls.value.push(url)
      return
    }

    // document
    documentUploadLoading.value = true
    uploadLoading.value = true
    const localPath = options.preferLocalDocuments ? await resolveLocalFilePath(file) : ''
    if (localPath) {
      documentKeys.value.push(toLocalFileRef(localPath))
      documentNames.value.push(file.name)
      return
    }
    if (options.chunkedLargeDocuments && file.size > ATTACHMENT_CHUNKED_THRESHOLD) {
      const result = await uploadAttachmentChunked(file, file.name)
      documentKeys.value.push(result.key)
      documentNames.value.push(result.name || file.name)
      return
    }
    const resp = await uploadDocument(file)
    const key = String(resp?.data?.key || '')
    if (key) {
      documentKeys.value.push(key)
      documentNames.value.push(String(resp?.data?.name || file.name))
    }
  }

  /**
   * 处理一次选择（或拖入）的全部文件。
   *
   * 返回结构化拒绝原因，宿主负责渲染文案（避免 hook 里拼中文）。
   * 串行上传：多文件并发会同时打满带宽，串行更容易给出准确的失败定位。
   */
  const handleFiles = async (files: File[]) => {
    const grouped = classifyFiles(files)
    const rejections: Array<
      | { code: 'unsupported'; extension: string; name: string }
      | { code: 'too_large'; kind: AttachmentKind; limitMb: number; name: string }
      | { code: 'too_many'; kind: AttachmentKind; limit: number; name: string }
    > = []

    for (const file of grouped.unsupported) {
      rejections.push({
        code: 'unsupported',
        extension: file.name.includes('.') ? file.name.split('.').pop() || '' : '',
        name: file.name,
      })
    }

    const buckets: AttachmentBucket[] = ['image', 'audio', 'video', 'document']
    for (const kind of buckets) {
      for (const file of grouped[kind]) {
        const reason = checkAttachment(file, countOf(kind))
        if (reason) {
          rejections.push({ ...reason, name: file.name })
          continue
        }
        try {
          await uploadOne(kind, file)
        } catch (error) {
          options.onUploadFailed?.(file, error)
        } finally {
          clearLoading()
        }
      }
    }

    return { rejections, maxBytes: ATTACHMENT_MAX_BYTES }
  }

  /** input[type=file] 的 change 处理器：取文件后清空 input（同一文件可再选） */
  const handleFileInputChange = async (event: Event): Promise<void> => {
    const input = event.target as HTMLInputElement
    const files = Array.from(input.files || [])
    input.value = ''
    if (!files.length) return
    await handleFiles(files)
  }

  return {
    imageUploadLoading,
    audioUploadLoading,
    videoUploadLoading,
    documentUploadLoading,
    uploadLoading,
    handleFiles,
    handleFileInputChange,
    clearLoading,
  }
}
