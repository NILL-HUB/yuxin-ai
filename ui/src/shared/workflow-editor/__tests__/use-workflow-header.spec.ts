import { ref } from 'vue'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { useWorkflowHeader } from '@/shared/workflow-editor/use-workflow-header'

describe('use-workflow-header', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('builds header route and tag states by preview mode', () => {
    const isPreviewMode = ref(true)
    const workflow = ref<Record<string, unknown>>({
      status: 'draft',
      is_debug_passed: false,
      updated_at: 1700000000,
    })
    const header = useWorkflowHeader({ isPreviewMode, workflow })

    expect(header.headerBackRoute.value).toEqual({ name: 'admin-workflows' })
    expect(header.workflowStatusText.value).toBe('草稿')
    expect(header.showPreviewReadonlyTag.value).toBe(true)
    expect(header.showDebugPassedTag.value).toBe(false)
    expect(header.showDebugPendingTag.value).toBe(false)
    expect(header.autoSavedTimeText.value).toMatch(/^\d{2}:\d{2}:\d{2}$/)

    isPreviewMode.value = false
    workflow.value = {
      ...workflow.value,
      status: 'published',
      is_debug_passed: true,
    }

    expect(header.headerBackRoute.value).toEqual({ name: 'admin-workflows' })
    expect(header.workflowStatusText.value).toBe('已发布')
    expect(header.showPreviewReadonlyTag.value).toBe(false)
    expect(header.showDebugPassedTag.value).toBe(true)
    expect(header.showDebugPendingTag.value).toBe(false)
  })
})
