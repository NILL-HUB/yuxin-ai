import { type Ref } from 'vue'
import { i18n } from '@/shared/i18n'
import { getErrorMessage } from '@/shared/utils/error'

/** 每轮最多 3 段音频（与后端 MAX_AUDIO_ITEMS 对齐） */
export const CHAT_AUDIO_UPLOAD_LIMIT = 3
export const CHAT_AUDIO_MAX_BYTES = 20 * 1024 * 1024

const AUDIO_EXTENSIONS = ['mp3', 'wav', 'm4a', 'ogg', 'webm', 'amr']

export type UploadAudioResponse = {
  data: {
    audio_url?: string
    file_url?: string
    url?: string
  }
}

type UseChatAudioUploadOptions = {
  audioUrls: Ref<string[]>
  uploadFileLoading: Ref<boolean>
  fileInput: Ref<HTMLInputElement | null>
  uploadAudio: (file: File) => Promise<UploadAudioResponse>
  onError: (message: string) => void
  onSuccess: (message: string) => void
  limit?: number
}

/** 音频附件校验：类型/大小即时提示，不发请求（后端仍会二次拒绝）。 */
export const validateAudioFile = (file: File): string => {
  const name = String(file.name || '').toLowerCase()
  const ext = name.includes('.') ? name.split('.').pop() || '' : ''
  const typeOk = String(file.type || '').startsWith('audio/') || AUDIO_EXTENSIONS.includes(ext)
  if (!typeOk) {
    return i18n.global.t('chat.composer.audioTypeInvalid') as string
  }
  if (file.size > CHAT_AUDIO_MAX_BYTES) {
    return i18n.global.t('chat.composer.audioTooLarge') as string
  }
  return ''
}

export const useChatAudioUpload = (options: UseChatAudioUploadOptions) => {
  const limit = options.limit ?? CHAT_AUDIO_UPLOAD_LIMIT

  const triggerAudioInput = () => {
    if (options.audioUrls.value.length >= limit) {
      options.onError(
        i18n.global.t('chat.composer.audioLimit', { count: limit }) as string,
      )
      return false
    }
    options.fileInput.value?.click()
    return true
  }

  const handleAudioFileChange = async (event: Event) => {
    if (options.uploadFileLoading.value) return

    const input = event.target as HTMLInputElement
    const selectedFile = input.files?.[0]
    // 允许同一文件再次选择
    input.value = ''
    if (!selectedFile) return

    const invalidReason = validateAudioFile(selectedFile)
    if (invalidReason) {
      options.onError(invalidReason)
      return
    }

    options.uploadFileLoading.value = true
    try {
      const response = await options.uploadAudio(selectedFile)
      const url = String(
        response?.data?.audio_url || response?.data?.file_url || response?.data?.url || '',
      )
      if (!url) {
        options.onError(i18n.global.t('chat.composer.audioUploadFailed') as string)
        return
      }
      options.audioUrls.value = [...options.audioUrls.value, url]
      options.onSuccess(i18n.global.t('chat.composer.audioUploadSuccess') as string)
    } catch (error) {
      options.onError(
        getErrorMessage(error, i18n.global.t('chat.composer.audioUploadFailed') as string),
      )
    } finally {
      options.uploadFileLoading.value = false
    }
  }

  return { triggerAudioInput, handleAudioFileChange }
}
