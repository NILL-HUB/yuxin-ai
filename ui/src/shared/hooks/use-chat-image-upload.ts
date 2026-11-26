import { type Ref } from 'vue'
import { i18n } from '@/shared/i18n'
import { getErrorMessage } from '@/shared/utils/error'
import { validateImageFile } from '@/shared/utils/image-upload'

export const CHAT_IMAGE_UPLOAD_LIMIT = 5

export type UploadImageResponse = {
  data: {
    image_url: string
  }
}

type UseChatImageUploadOptions = {
  imageUrls: Ref<string[]>
  uploadFileLoading: Ref<boolean>
  fileInput: Ref<HTMLInputElement | null>
  uploadImage: (file: File) => Promise<UploadImageResponse>
  onError: (message: string) => void
  onSuccess: (message: string) => void
  limit?: number
  limitMessage?: string
  successMessage?: string
}

export const canUploadMoreImages = (
  currentCount: number,
  limit: number = CHAT_IMAGE_UPLOAD_LIMIT,
): boolean => {
  return currentCount < limit
}

export const useChatImageUpload = (options: UseChatImageUploadOptions) => {
  const imageLimit = options.limit ?? CHAT_IMAGE_UPLOAD_LIMIT
  const limitMessage =
    options.limitMessage ?? (i18n.global.t('chat.composer.imageLimit', { count: imageLimit }) as string)
  const successMessage =
    options.successMessage ?? (i18n.global.t('chat.composer.uploadSuccess') as string)

  const triggerFileInput = () => {
    if (!canUploadMoreImages(options.imageUrls.value.length, imageLimit)) {
      options.onError(limitMessage)
      return false
    }

    options.fileInput.value?.click()
    return true
  }

  const handleFileChange = async (event: Event) => {
    if (options.uploadFileLoading.value) return

    const input = event.target as HTMLInputElement
    const selectedFile = input.files?.[0]
    if (!selectedFile) return

    // 大小/格式即时提示：不发请求就能告诉用户原因（后端仍会二次拒绝）。
    const invalidReason = validateImageFile(selectedFile)
    if (invalidReason) {
      options.onError(invalidReason)
      input.value = ''
      return
    }

    try {
      options.uploadFileLoading.value = true
      const resp = await options.uploadImage(selectedFile)
      const imageUrl = String(resp?.data?.image_url || '')
      if (!imageUrl) {
        options.onError(i18n.global.t('chat.composer.uploadFailed') as string)
        return
      }

      options.imageUrls.value.push(imageUrl)
      options.onSuccess(successMessage)
    } catch (error: unknown) {
      options.onError(getErrorMessage(error, i18n.global.t('chat.composer.uploadFailed') as string))
    } finally {
      options.uploadFileLoading.value = false
      input.value = ''
    }
  }

  return {
    triggerFileInput,
    handleFileChange,
  }
}
