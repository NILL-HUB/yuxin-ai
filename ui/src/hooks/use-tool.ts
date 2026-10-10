import { ref } from 'vue'
import { getApiTool, getApiToolProvider, getApiToolProvidersWithPage } from '@/services/api-tool'
import { Message, Modal } from '@arco-design/web-vue'
import type {
  GetApiToolProviderResponse,
  GetApiToolProvidersWithPageResponse,
  GetApiToolResponse,
} from '@/models/api-tool'
import { getErrorMessage } from '@/utils/error'

export const useGetApiToolProvider = () => {
  // 1.定义hooks所需数据
  const loading = ref(false)
  const api_tool_provider = ref<GetApiToolProviderResponse['data']>({} as GetApiToolProviderResponse['data'])

  // 2.定义加载数据函数
  const loadApiToolProvider = async (provider_id: string) => {
    try {
      loading.value = true
      const resp = await getApiToolProvider(provider_id)
      api_tool_provider.value = resp.data
    } finally {
      loading.value = false
    }
  }

  return { loading, api_tool_provider, loadApiToolProvider }
}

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

export const useGetApiToolProvidersWithPage = () => {
  // 1.定义hooks所需数据
  const loading = ref(false)
  const api_tool_providers = ref<GetApiToolProvidersWithPageResponse['data']['list']>([])
  const defaultPaginator = {
    current_page: 1,
    page_size: 20,
    total_page: 0,
    total_record: 0,
  }
  const paginator = ref(defaultPaginator)

  // 2.定义加载数据函数
  const loadApiToolProviders = async (init: boolean = false, search_word: string = '') => {
    // 2.1 判断是否是初始化，如果是的话则先初始化分页器
    if (init) {
      paginator.value = defaultPaginator
      Object.assign(paginator, { ...defaultPaginator })
    } else if (paginator.value.current_page > paginator.value.total_page) {
      return
    }

    // 2.2 加载更多数据并更新数据状态
    try {
      // 2.3 调用接口获取响应数据
      loading.value = true
      const resp = await getApiToolProvidersWithPage(
        paginator.value.current_page,
        paginator.value.page_size,
        search_word,
      )
      const data = resp.data

      // 2.4 更新分页器
      paginator.value = data.paginator

      // 2.5 判断是否存在更多数据
      if (paginator.value.current_page <= paginator.value.total_page) {
        paginator.value.current_page += 1
      }

      // 2.6 追加或者是覆盖数据
      if (init) {
        api_tool_providers.value = data.list
      } else {
        api_tool_providers.value.push(...data.list)
      }
    } finally {
      loading.value = false
    }
  }

  return { loading, api_tool_providers, paginator, loadApiToolProviders }
}

