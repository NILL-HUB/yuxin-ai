import { ref } from 'vue'
import { uploadImage } from '@/shared/services/upload-file'
import { validateImageFile } from '@/shared/utils/image-upload'
import { getErrorMessage } from '@/shared/utils/error'
import { Message } from '@arco-design/web-vue'

export const useUploadImage = () => {
  // 1.定义hooks所需数据
  const loading = ref(false)
  const image_url = ref<string>('')

  // 2.定义上传图片处理器
  const handleUploadImage = async (image: File) => {
    const invalidReason = validateImageFile(image)
    if (invalidReason) {
      // 统一提示：头像/知识库封面/MCP 图标等入口共用本 hook，无需逐页改。
      Message.warning(invalidReason)
      throw new Error(invalidReason)
    }
    try {
      loading.value = true
      const resp = await uploadImage(image)
      image_url.value = resp.data.image_url
      return resp
    } finally {
      loading.value = false
    }
  }

  return { loading, image_url, handleUploadImage }
}
