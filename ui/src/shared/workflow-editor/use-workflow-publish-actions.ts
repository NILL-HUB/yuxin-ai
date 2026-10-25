import { computed, type Ref } from 'vue'
import { Message, Modal } from '@arco-design/web-vue'
import { i18n } from '@/shared/i18n'
type WorkflowRecord = Record<string, unknown>

type UseWorkflowPublishActionsOptions = {
  workflow: Ref<WorkflowRecord>
  handlePublishWorkflow: (workflowId: string) => Promise<unknown>
  loadWorkflow: (workflowId: string) => Promise<unknown>
  handleCancelPublish: (workflowId: string) => Promise<unknown> | void
}

type ConfirmPublishOptions = {
  content: string
  onConfirm: () => Promise<void>
}

const buildWorkflowId = (workflow: WorkflowRecord): string => {
  return String(workflow.id || '').trim()
}

const isDebugPassed = (workflow: WorkflowRecord): boolean => {
  return Boolean(workflow.is_debug_passed)
}

const showUnDebugPublishConfirm = (
  t: typeof i18n.global.t,
  { content, onConfirm }: ConfirmPublishOptions,
) => {
  Modal.warning({
    title: t('appStudio.shell.workflowNotDebuggedTitle'),
    content,
    hideCancel: false,
    okText: t('appStudio.shell.confirmPublish'),
    cancelText: t('common.actions.cancel'),
    onOk: async () => {
      await onConfirm()
    },
  })
}

export const useWorkflowPublishActions = (options: UseWorkflowPublishActionsOptions) => {
  const t = i18n.global.t

  const canOperatePublishedActions = computed(() => {
    return String(options.workflow.value.status || '') === 'published'
  })

  const publishWorkflow = async (successMessage: string) => {
    const workflowId = buildWorkflowId(options.workflow.value)
    if (!workflowId) return

    await options.handlePublishWorkflow(workflowId)
    await options.loadWorkflow(workflowId)
    Message.success(successMessage)
  }

  const handleUpdatePublish = async () => {
    if (isDebugPassed(options.workflow.value)) {
      await publishWorkflow(t('appStudio.shell.workflowPublished'))
      return
    }

    showUnDebugPublishConfirm(t, {
      content: t('appStudio.shell.workflowNotDebuggedContent'),
      onConfirm: async () => {
        await publishWorkflow(t('appStudio.shell.workflowPublished'))
      },
    })
  }

  const handleUpdateConfig = async () => {
    if (isDebugPassed(options.workflow.value)) {
      await publishWorkflow(t('appStudio.shell.workflowConfigUpdated'))
      return
    }

    showUnDebugPublishConfirm(t, {
      content: t('appStudio.shell.workflowNotDebuggedContentConfigOnly'),
      onConfirm: async () => {
        await publishWorkflow(t('appStudio.shell.workflowConfigUpdated'))
      },
    })
  }

  const handleCancelPublishAction = async () => {
    const workflowId = buildWorkflowId(options.workflow.value)
    if (!workflowId) return
    await options.handleCancelPublish(workflowId)
  }

  return {
    canOperatePublishedActions,
    handleUpdatePublish,
    handleUpdateConfig,
    handleCancelPublishAction,
  }
}
