import { computed, type Ref } from 'vue'
import type { RouteLocationRaw } from 'vue-router'
import moment from 'moment/moment'
import { i18n } from '@/shared/i18n'

type WorkflowRecord = Record<string, unknown> | null | undefined
type ReadonlyRef<T> = Readonly<Ref<T>>

type UseWorkflowHeaderOptions = {
  isPreviewMode: ReadonlyRef<boolean>
  workflow: ReadonlyRef<WorkflowRecord>
}

const getWorkflowStatus = (workflow: WorkflowRecord): string => {
  return String(workflow?.status || '')
}

const isDebugPassed = (workflow: WorkflowRecord): boolean => {
  return Boolean(workflow?.is_debug_passed)
}

const formatAutoSavedTime = (updatedAt: unknown): string => {
  const timestamp = Number(updatedAt || 0)
  if (!Number.isFinite(timestamp) || timestamp <= 0) return '--:--:--'
  return moment(timestamp * 1000).format('HH:mm:ss')
}

export const useWorkflowHeader = (options: UseWorkflowHeaderOptions) => {
  const t = i18n.global.t
  const locale = i18n.global.locale as unknown as Ref<string>

  const headerBackRoute = computed<RouteLocationRaw>(() => {
    // 用户端工作流商店已下线，预览与编辑统一回退到后台工作流列表
    return { name: 'admin-workflows' }
  })

  const workflowStatusText = computed(() => {
    void locale.value
    return getWorkflowStatus(options.workflow.value) === 'published'
      ? t('appStudio.shell.published')
      : t('appStudio.shell.draft')
  })

  const showPreviewReadonlyTag = computed(() => options.isPreviewMode.value)

  const showDebugPassedTag = computed(() => {
    return !options.isPreviewMode.value && isDebugPassed(options.workflow.value)
  })

  const showDebugPendingTag = computed(() => {
    return !options.isPreviewMode.value && !isDebugPassed(options.workflow.value)
  })

  const autoSavedTimeText = computed(() => {
    return formatAutoSavedTime(options.workflow.value?.updated_at)
  })

  return {
    headerBackRoute,
    workflowStatusText,
    showPreviewReadonlyTag,
    showDebugPassedTag,
    showDebugPendingTag,
    autoSavedTimeText,
  }
}
