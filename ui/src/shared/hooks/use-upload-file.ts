import { ref } from 'vue'
import { uploadImage } from '@/shared/services/upload-file'

export const useUploadImage = () => {
  // 1.定义hooks所需数据
  const loading = ref(false)
  const image_url = ref<string>('')

  // 2.定义上传图片处理器
  const handleUploadImage = async (image: File) => {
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
