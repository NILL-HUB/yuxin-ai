import { type Ref } from 'vue'
import { i18n } from '@/shared/i18n'
import { getErrorMessage } from '@/shared/utils/error'

/** 每轮最多 2 段视频（与后端 MAX_VIDEO_ITEMS 对齐） */
export const CHAT_VIDEO_UPLOAD_LIMIT = 2
export const CHAT_VIDEO_MAX_BYTES = 50 * 1024 * 1024

const VIDEO_EXTENSIONS = ['mp4', 'mov', 'webm', 'mkv', 'avi']

export type UploadVideoResponse = {
  data: {
    video_url?: string
  }
}

type UseChatVideoUploadOptions = {
  videoUrls: Ref<string[]>
  uploadFileLoading: Ref<boolean>
  fileInput: Ref<HTMLInputElement | null>
  uploadVideo: (file: File) => Promise<UploadVideoResponse>
  onError: (message: string) => void
  onSuccess: (message: string) => void
  limit?: number
}

export const validateVideoFile = (file: File): string => {
  const name = String(file.name || '').toLowerCase()
  const ext = name.includes('.') ? name.split('.').pop() || '' : ''
  const typeOk = String(file.type || '').startsWith('video/') || VIDEO_EXTENSIONS.includes(ext)
  if (!typeOk) {
    return i18n.global.t('chat.composer.videoTypeInvalid') as string
  }
  if (file.size > CHAT_VIDEO_MAX_BYTES) {
    return i18n.global.t('chat.composer.videoTooLarge') as string
  }
  return ''
}

export const useChatVideoUpload = (options: UseChatVideoUploadOptions) => {
  const limit = options.limit ?? CHAT_VIDEO_UPLOAD_LIMIT

  const triggerVideoInput = () => {
    if (options.videoUrls.value.length >= limit) {
      options.onError(
        i18n.global.t('chat.composer.videoLimit', { count: limit }) as string,
      )
      return false
    }
    options.fileInput.value?.click()
    return true
  }

  const handleVideoFileChange = async (event: Event) => {
    if (options.uploadFileLoading.value) return

    const input = event.target as HTMLInputElement
    const selectedFile = input.files?.[0]
    input.value = ''
    if (!selectedFile) return

    const invalidReason = validateVideoFile(selectedFile)
    if (invalidReason) {
      options.onError(invalidReason)
      return
    }

    options.uploadFileLoading.value = true
    try {
      const response = await options.uploadVideo(selectedFile)
      const url = String(response?.data?.video_url || '')
      if (!url) {
        options.onError(i18n.global.t('chat.composer.videoUploadFailed') as string)
        return
      }
      options.videoUrls.value = [...options.videoUrls.value, url]
      options.onSuccess(i18n.global.t('chat.composer.videoUploadSuccess') as string)
    } catch (error) {
      options.onError(
        getErrorMessage(error, i18n.global.t('chat.composer.videoUploadFailed') as string),
      )
    } finally {
      options.uploadFileLoading.value = false
    }
  }

  return { triggerVideoInput, handleVideoFileChange }
}
