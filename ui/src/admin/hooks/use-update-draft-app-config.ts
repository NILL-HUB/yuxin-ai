import { ref } from 'vue'
import { Message } from '@arco-design/web-vue'

import { updateAdminAppDraftConfig } from '@/shared/services/admin-apps'
import type { UpdateDraftAppConfigRequest } from '@/shared/models/app'
import { getErrorMessage } from '@/shared/utils/error'
import { i18n } from '@/shared/i18n'

const t = (key: string, params?: Record<string, unknown>) =>
  params ? i18n.global.t(key, params) : i18n.global.t(key)

/**
 * 更新应用草稿配置（管理端端点）。
 *
 * 这个 hook 原先在 `shared/hooks/use-app.ts` 里靠 `route.path.startsWith('/admin/')`
 * 分流 admin/space 两个端点。但应用编辑器只被管理端使用（`admin/app-editor`），
 * 用户端没有编辑入口，space 分支是不可达的；保留路由判断会让共享层反向依赖
 * admin 服务。因此收敛为管理端专用 hook，端点固定。
 */
export const useUpdateDraftAppConfig = () => {
  const loading = ref(false)

  const handleUpdateDraftAppConfig = async (
    app_id: string,
    draft_app_config: UpdateDraftAppConfigRequest,
  ) => {
    try {
      loading.value = true
      await updateAdminAppDraftConfig(app_id, draft_app_config)
    } catch (error: unknown) {
      Message.error(getErrorMessage(error, t('appStudio.shell.updateDraftFailed')))
      throw error
    } finally {
      loading.value = false
    }
  }

  return { loading, handleUpdateDraftAppConfig }
}
