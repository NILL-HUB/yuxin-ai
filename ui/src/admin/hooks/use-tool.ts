import { ref } from 'vue'
import { getApiTool, getApiToolProvidersWithPage } from '@/shared/services/api-tool'
import { Message, Modal } from '@arco-design/web-vue'
import type {
  GetApiToolProvidersWithPageResponse,
  GetApiToolResponse,
} from '@/shared/models/api-tool'
import { getErrorMessage } from '@/shared/utils/error'

export const useGetApiTool = () => {
  // 1.定义hooks所需数据
  const loading = ref(false)
  const api_tool = ref<GetApiToolResponse['data']>({} as GetApiToolResponse['data'])

  // 2.定义加载函数
  const loadApiTool = async (provider_id: string, tool_name: string) => {
    try {
      loading.value = true
      const resp = await getApiTool(provider_id, tool_name)
      api_tool.value = resp.data
    } finally {
      loading.value = false
    }
  }

  return { loading, api_tool, loadApiTool }
}

