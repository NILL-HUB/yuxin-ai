<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import AppCard from '@/shared/components/AppCard.vue'
import AppEmpty from '@/shared/components/AppEmpty.vue'
import AppPageScroll from '@/shared/components/AppPageScroll.vue'
import AppTag from '@/shared/components/AppTag.vue'
import { Message } from '@arco-design/web-vue'
import AppButton from '@/shared/components/AppButton.vue'
import { semanticLabel } from '@/admin/utils/semantic-labels'
import {
  approveWorkflowVersion,
  listWorkflowComponents,
  rejectWorkflowVersion,
  type WorkflowComponentCatalog,
  type WorkflowComponentItem,
} from '@/shared/services/admin-workflow-components'

const { t } = useI18n()
const loading = ref(false)
const acting = ref('')
const catalog = ref<WorkflowComponentCatalog | null>(null)

const items = computed<WorkflowComponentItem[]>(() => catalog.value?.items || [])

const load = async () => {
  loading.value = true
  try {
    const resp = await listWorkflowComponents(30)
    catalog.value = resp.data
  } catch {
    catalog.value = null
  } finally {
    loading.value = false
  }
}

const reviewVersion = async (
  workflowId: string,
  versionId: string,
  action: 'approve' | 'reject',
) => {
  acting.value = `${action}:${versionId}`
  try {
    if (action === 'approve') {
      await approveWorkflowVersion(workflowId, versionId)
      Message.success(t('admin.workflowComponents.approved'))
    } else {
      await rejectWorkflowVersion(workflowId, versionId)
      Message.success(t('admin.workflowComponents.rejected'))
    }
    await load()
  } catch {
    Message.error(t('admin.workflowComponents.actionFailed'))
  } finally {
    acting.value = ''
  }
}

onMounted(load)
</script>

<template>
  <AppPageScroll>
    <div class="flex flex-col gap-4 p-4">
      <header class="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 class="text-lg font-semibold text-text">{{ t('admin.workflowComponents.title') }}</h1>
          <p class="mt-1 text-sm text-muted">{{ t('admin.workflowComponents.description') }}</p>
        </div>
        <div class="flex flex-wrap gap-2 text-xs text-subtle">
          <AppTag variant="neutral">
            {{ t('admin.workflowComponents.totals', {
              components: catalog?.totals.components ?? 0,
              published: catalog?.totals.published ?? 0,
              calls: catalog?.totals.calls ?? 0,
            }) }}
          </AppTag>
        </div>
      </header>

      <a-spin :loading="loading" class="block">
        <AppEmpty
          v-if="!loading && !items.length"
          :title="t('admin.workflowComponents.emptyTitle')"
          :hint="t('admin.workflowComponents.emptyHint')"
        />
        <div v-else class="flex flex-col gap-3">
          <AppCard
            v-for="item in items"
            :key="item.id"
            variant="outline"
            padding="medium"
          >
            <template #title>
              <div class="flex flex-wrap items-center gap-2">
                <span class="font-medium text-text">{{ item.name }}</span>
                <AppTag :variant="item.status === 'published' ? 'success' : 'neutral'">
                  {{ semanticLabel('workflow_status', item.status, '—') }}
                </AppTag>
                <AppTag v-if="item.is_system" variant="warning">
                  {{ t('admin.workflowComponents.systemTag') }}
                </AppTag>
                <code class="rounded bg-surface-2 px-1.5 py-0.5 text-xs text-subtle">
                  {{ item.tool_name }}
                </code>
              </div>
            </template>

            <p v-if="item.description" class="text-sm text-muted">{{ item.description }}</p>

            <div class="mt-2 grid gap-2 text-xs sm:grid-cols-2">
              <div>
                <div class="mb-1 text-subtle">{{ t('admin.workflowComponents.inputs') }}</div>
                <div class="flex flex-wrap gap-1">
                  <AppTag
                    v-for="field in item.contract.inputs"
                    :key="`in-${field.name}`"
                    variant="info"
                  >
                    {{ field.name }}:{{ field.type }}{{ field.required ? '*' : '' }}
                  </AppTag>
                  <span v-if="!item.contract.inputs.length" class="text-subtle">
                    {{ t('admin.workflowComponents.noInputs') }}
                  </span>
                </div>
              </div>
              <div>
                <div class="mb-1 text-subtle">{{ t('admin.workflowComponents.outputs') }}</div>
                <div class="flex flex-wrap gap-1">
                  <AppTag
                    v-for="field in item.contract.outputs"
                    :key="`out-${field.name}`"
                    variant="neutral"
                  >
                    {{ field.name }}:{{ field.type }}
                  </AppTag>
                  <span v-if="!item.contract.outputs.length" class="text-subtle">
                    {{ t('admin.workflowComponents.noOutputs') }}
                  </span>
                </div>
              </div>
            </div>

            <div
              v-if="item.pending_versions.length"
              class="mt-3 rounded-md border border-orange-200 bg-orange-50/50 p-2"
            >
              <div class="text-xs font-medium text-orange-700">
                {{ t('admin.workflowComponents.pendingTitle') }}
              </div>
              <div
                v-for="version in item.pending_versions"
                :key="version.id"
                class="mt-1 flex flex-wrap items-center gap-2 text-xs"
              >
                <span class="text-text-2">v{{ version.version }}</span>
                <span class="truncate text-subtle">{{ version.summary || '—' }}</span>
                <AppButton
                  size="mini"
                  :loading="acting === `approve:${version.id}`"
                  @click="reviewVersion(item.id, version.id, 'approve')"
                >
                  {{ t('admin.workflowComponents.approve') }}
                </AppButton>
                <AppButton
                  size="mini"
                  variant="text"
                  status="danger"
                  :loading="acting === `reject:${version.id}`"
                  @click="reviewVersion(item.id, version.id, 'reject')"
                >
                  {{ t('admin.workflowComponents.reject') }}
                </AppButton>
              </div>
            </div>

            <div class="mt-2 flex flex-wrap gap-x-4 gap-y-1 text-xs text-subtle">
              <span>{{ t('admin.workflowComponents.calls', { count: item.calls }) }}</span>
              <span>
                {{ t('admin.workflowComponents.successRate', {
                  rate: Math.round(item.success_rate * 100),
                }) }}
              </span>
              <span>{{ t('admin.workflowComponents.avgLatency', { ms: item.avg_latency_ms }) }}</span>
              <span>{{ t('admin.workflowComponents.errorCodes') }}:
                {{ item.contract.error_codes.join(', ') }}
              </span>
            </div>
          </AppCard>
        </div>
      </a-spin>
    </div>
  </AppPageScroll>
</template>
