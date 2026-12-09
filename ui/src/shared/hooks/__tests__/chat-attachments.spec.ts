import { beforeEach, describe, expect, it, vi } from 'vitest'
import { ref } from 'vue'

import { useChatAttachments } from '@/shared/hooks/use-chat-attachments'

// 上传通道全部 mock：只验证「按类型分流到哪个通道 + 拒绝原因结构化」
const uploadImage = vi.fn()
const uploadAudio = vi.fn()
const uploadVideo = vi.fn()
const uploadDocument = vi.fn()
const uploadAttachmentChunked = vi.fn()

vi.mock('@/shared/services/upload-file', () => ({
  uploadImage: (...args: unknown[]) => uploadImage(...args),
  uploadAudio: (...args: unknown[]) => uploadAudio(...args),
  uploadVideo: (...args: unknown[]) => uploadVideo(...args),
  uploadDocument: (...args: unknown[]) => uploadDocument(...args),
}))
vi.mock('@/shared/services/chunked-upload', () => ({
  uploadAttachmentChunked: (...args: unknown[]) => uploadAttachmentChunked(...args),
}))

const file = (name: string, type = '', size = 1024) => {
  const f = new File(['x'], name, { type })
  Object.defineProperty(f, 'size', { value: size })
  return f
}

const build = (overrides: Record<string, unknown> = {}) => {
  const imageUrls = ref<string[]>([])
  const audioUrls = ref<string[]>([])
  const videoUrls = ref<string[]>([])
  const documentKeys = ref<string[]>([])
  const documentNames = ref<string[]>([])
  const api = useChatAttachments({
    imageUrls,
    audioUrls,
    videoUrls,
    documentKeys,
    documentNames,
    ...overrides,
  })
  return { api, imageUrls, audioUrls, videoUrls, documentKeys, documentNames }
}

describe('useChatAttachments', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    uploadImage.mockResolvedValue({ data: { image_url: 'https://img/1.png' } })
    uploadAudio.mockResolvedValue({ data: { audio_url: 'https://audio/1.mp3' } })
    uploadVideo.mockResolvedValue({ data: { video_url: 'https://video/1.mp4' } })
    uploadDocument.mockResolvedValue({ data: { key: 'file-key-1', name: 'a.pdf' } })
    uploadAttachmentChunked.mockResolvedValue({ key: 'chunk-key', name: 'big.pdf' })
  })

  it('routes each file type to its own upload channel', async () => {
    const { api, imageUrls, audioUrls, videoUrls, documentKeys, documentNames } = build()

    await api.handleFiles([
      file('a.png', 'image/png'),
      file('b.mp3', 'audio/mpeg'),
      file('c.mp4', 'video/mp4'),
      file('d.pdf', 'application/pdf'),
    ])

    expect(uploadImage).toHaveBeenCalledTimes(1)
    expect(uploadAudio).toHaveBeenCalledTimes(1)
    expect(uploadVideo).toHaveBeenCalledTimes(1)
    expect(uploadDocument).toHaveBeenCalledTimes(1)
    expect(imageUrls.value).toEqual(['https://img/1.png'])
    expect(audioUrls.value).toEqual(['https://audio/1.mp3'])
    expect(videoUrls.value).toEqual(['https://video/1.mp4'])
    expect(documentKeys.value).toEqual(['file-key-1'])
    expect(documentNames.value).toEqual(['a.pdf'])
  })

  it('returns structured rejections for unsupported / oversized files', async () => {
    const { api } = build()

    const result = await api.handleFiles([
      file('weird.xyz', 'application/x-weird'),
      file('huge.png', 'image/png', 11 * 1024 * 1024),
    ])

    expect(result.rejections).toEqual([
      { code: 'unsupported', extension: 'xyz', name: 'weird.xyz' },
      { code: 'too_large', kind: 'image', limitMb: 10, name: 'huge.png' },
    ])
    expect(uploadImage).not.toHaveBeenCalled()
  })

  it('enforces per-kind count limits across a batch', async () => {
    const { api } = build()
    const five = Array.from({ length: 5 }, (_, i) => file(`p${i}.png`, 'image/png'))
    // 先占满 5 张
    await api.handleFiles(five)
    expect(uploadImage).toHaveBeenCalledTimes(5)

    const result = await api.handleFiles([file('six.png', 'image/png')])
    expect(result.rejections).toEqual([
      { code: 'too_many', kind: 'image', limit: 5, name: 'six.png' },
    ])
    expect(uploadImage).toHaveBeenCalledTimes(5)
  })

  it('uses local path for documents when preferLocalDocuments is on', async () => {
    const { api, documentKeys, documentNames } = build({ preferLocalDocuments: true })
    const doc = file('deck.pptx', 'application/vnd.ms-powerpoint')
    Object.defineProperty(window, 'yujianwoDesktop', {
      configurable: true,
      value: { getPathForFile: () => Promise.resolve('C:\\docs\\deck.pptx') },
    })

    await api.handleFiles([doc])

    expect(uploadDocument).not.toHaveBeenCalled()
    expect(documentKeys.value[0]).toContain('local://')
    expect(documentNames.value).toEqual(['deck.pptx'])
  })

  it('falls back to chunked upload for large documents when enabled', async () => {
    const { api, documentKeys } = build({ chunkedLargeDocuments: true })
    Object.defineProperty(window, 'yujianwoDesktop', { configurable: true, value: undefined })

    await api.handleFiles([file('big.pdf', 'application/pdf', 100 * 1024 * 1024)])

    expect(uploadAttachmentChunked).toHaveBeenCalledTimes(1)
    expect(documentKeys.value).toEqual(['chunk-key'])
  })

  it('reports upload failures through onUploadFailed without aborting the batch', async () => {
    const onUploadFailed = vi.fn()
    uploadImage.mockRejectedValueOnce(new Error('boom'))
    const { api, imageUrls, audioUrls } = build({ onUploadFailed })

    await api.handleFiles([file('a.png', 'image/png'), file('b.mp3', 'audio/mpeg')])

    expect(onUploadFailed).toHaveBeenCalledTimes(1)
    expect(imageUrls.value).toEqual([])
    // 后续音频仍继续上传
    expect(audioUrls.value).toEqual(['https://audio/1.mp3'])
  })
})
