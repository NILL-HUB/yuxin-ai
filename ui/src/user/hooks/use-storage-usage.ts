import { ref } from 'vue'

import { getStorageUsage } from '@/shared/services/storage-usage'
import type { StorageUsage } from '@/shared/models/storage-usage'

/**
 * 存储用量请求状态收口：文件中心与知识库详情共用。
 *
 * 组件只负责展示；请求/刷新/失败状态集中在这里，避免各页面重复写
 * getStorageUsage + try/catch + loading。
 */
export const useStorageUsage = () => {
  const usage = ref<StorageUsage | null>(null)
  const loading = ref(false)
  const failed = ref(false)

  const refresh = async () => {
    loading.value = true
    failed.value = false
    try {
      const response = await getStorageUsage()
      usage.value = response.data
    } catch {
      failed.value = true
      usage.value = null
    } finally {
      loading.value = false
    }
  }

  return { usage, loading, failed, refresh }
}
