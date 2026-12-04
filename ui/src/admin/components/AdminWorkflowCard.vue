<script setup lang="ts">
import { useI18n } from 'vue-i18n'
import type { AdminWorkflowRecord } from '@/shared/models/admin-workflow'
import { semanticLabel } from '@/admin/utils/semantic-labels'

/**
 * 后台工作流卡片，展示单条工作流摘要和可执行动作。
 */
withDefaults(
  defineProps<{
    workflow: AdminWorkflowRecord
    canUpdate: boolean
    canDelete?: boolean
  }>(),
  {
    canDelete: undefined,
  },
)

const emit = defineEmits<{
  (event: 'offline', workflow: AdminWorkflowRecord): void
  (event: 'delete', workflow: AdminWorkflowRecord): void
  (event: 'export', workflow: AdminWorkflowRecord): void
}>()

const { t } = useI18n()
</script>

<template>
  <article class="rounded-xl border border-slate-200 bg-white p-5 shadow-sm">
    <div class="flex items-start justify-between gap-4">
      <div class="min-w-0">
        <h3 class="truncate text-lg font-semibold text-slate-900">{{ workflow.name }}</h3>
        <p class="mt-1 text-sm text-slate-500">{{ workflow.tool_call_name }}</p>
        <p class="mt-3 line-clamp-2 text-sm text-slate-600">
          {{ workflow.description || t('admin.workflowsAdmin.noDescription') }}
        </p>
        <p class="mt-2 text-xs text-slate-400">
          {{ t('admin.workflowsAdmin.creator') }}: {{ workflow.creator_name || '-' }}
        </p>
      </div>
      <div class="flex shrink-0 flex-col items-end gap-2 text-xs text-slate-500">
        <span class="rounded-full bg-slate-100 px-2 py-1">{{ semanticLabel('workflow_status', workflow.status, '—') }}</span>
        <a-tag v-if="workflow.is_system" color="red" size="small">
          {{ t('admin.workflowsAdmin.systemTag') }}
        </a-tag>
      </div>
    </div>

    <!-- 调用方补充的摘要信息（如组件调用统计） -->
    <div v-if="$slots.meta" class="mt-3 border-t border-slate-100 pt-3">
      <slot name="meta" />
    </div>

    <div class="mt-4 flex flex-wrap gap-2">
      <a-button
        :data-testid="`workflow-export-${workflow.id}`"
        @click="emit('export', workflow)"
      >
        {{ t('admin.workflowsAdmin.actions.export') }}
      </a-button>
      <a-button
        v-if="canUpdate"
        status="danger"
        :disabled="workflow.is_system"
        :title="workflow.is_system ? t('admin.workflowsAdmin.systemLockHint') : undefined"
        :data-testid="`workflow-offline-${workflow.id}`"
        @click="emit('offline', workflow)"
      >
        {{ t('admin.workflowsAdmin.actions.offline') }}
      </a-button>
      <a-button
        v-if="canDelete ?? canUpdate"
        status="danger"
        type="outline"
        :disabled="workflow.is_system"
        :title="workflow.is_system ? t('admin.workflowsAdmin.systemLockHint') : undefined"
        :data-testid="`workflow-delete-${workflow.id}`"
        @click="emit('delete', workflow)"
      >
        {{ t('admin.workflowsAdmin.actions.delete') }}
      </a-button>
    </div>
  </article>
</template>
