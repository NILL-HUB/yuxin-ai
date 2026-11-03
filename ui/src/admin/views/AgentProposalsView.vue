<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { Message } from '@arco-design/web-vue'
import AppButton from '@/shared/components/AppButton.vue'
import AppConfirmModal from '@/shared/components/AppConfirmModal.vue'
import AppModal from '@/shared/components/AppModal.vue'
import AppPagination from '@/shared/components/AppPagination.vue'
import AppTag from '@/shared/components/AppTag.vue'
import { paginationFromState, usePagination } from '@/shared/hooks/use-pagination'
import type { AgentProposal } from '@/shared/models/admin-agent-proposals'
import {
  approveAgentProposal,
  listAgentProposals,
  rejectAgentProposal,
} from '@/shared/services/admin-agent-proposals'
import {
  getAgentEvolutionOverview,
  type AgentEvolutionOverview,
} from '@/shared/services/admin-agent-evolution'
import { getErrorMessage } from '@/shared/utils/error'
import { semanticLabel } from '@/admin/utils/semantic-labels'

const { t } = useI18n()

const loading = ref(false)
const status = ref('pending')
const proposals = ref<AgentProposal[]>([])
const paginator = ref({
  current_page: 1,
  page_size: 20,
  total_record: 0,
  total_page: 1,
})
const actionLoading = ref('')
const evolution = ref<AgentEvolutionOverview | null>(null)

const { page, pageSize } = paginationFromState(paginator)
const { onPageChange, onPageSizeChange } = usePagination({
  page,
  pageSize,
  total: computed(() => paginator.value.total_record),
  reload: () => load(),
})

const statusOptions = computed(() => [
  { key: 'pending', label: t('admin.agentProposals.filterPending') },
  { key: 'created', label: t('admin.agentProposals.filterCreated') },
  { key: 'rejected', label: t('admin.agentProposals.filterRejected') },
  { key: 'failed', label: t('admin.agentProposals.filterFailed') },
  { key: 'all', label: t('admin.agentProposals.filterAll') },
])

const load = async () => {
  loading.value = true
  try {
    const result = await listAgentProposals({
      status: status.value === 'all' ? '' : status.value,
      current_page: paginator.value.current_page,
      page_size: paginator.value.page_size,
    })
    proposals.value = result.list || []
    paginator.value = result.paginator
  } catch (error) {
    Message.error(getErrorMessage(error, t('admin.agentProposals.loadFailed')))
  } finally {
    loading.value = false
  }
}

const handleStatusChange = (key: string) => {
  status.value = key
  paginator.value.current_page = 1
  void load()
}

const statusVariant = (value: string) => {
  if (value === 'created') return 'success'
  if (value === 'rejected') return 'neutral'
  if (value === 'failed') return 'danger'
  return 'info'
}

const statusLabel = (value: string) =>
  t(`admin.agentProposals.status.${value || 'pending'}`)

const agentName = (item: AgentProposal) => String(item.draft_config?.name || '—')

const capabilities = (item: AgentProposal) => {
  const meta = (item.draft_config?.agent_metadata || {}) as Record<string, unknown>
  const list = (meta.capabilities || []) as unknown[]
  return list.filter((entry) => String(entry || '').trim()).map((entry) => String(entry))
}

const similarAgent = (item: AgentProposal) => item.similar_agents?.[0] || null

const isDuplicate = (item: AgentProposal) =>
  Boolean(item.draft_config?.suggest_improve_existing)

const formatTime = (timestamp: number) =>
  timestamp ? new Date(timestamp * 1000).toLocaleString() : '—'

const canReview = (item: AgentProposal) =>
  item.status === 'pending' || item.status === 'failed'

// ── 通过（立即创建并发布平台 Agent）──────────────────────────────
const approveTarget = ref<AgentProposal | null>(null)
const approveVisible = ref(false)

const openApprove = (item: AgentProposal) => {
  approveTarget.value = item
  approveVisible.value = true
}

const confirmApprove = async () => {
  const target = approveTarget.value
  if (!target) return
  actionLoading.value = target.id
  try {
    const result = await approveAgentProposal(target.id)
    Message.success(
      t('admin.agentProposals.approveSuccess', { appId: result.app_id || '-' }),
    )
    approveVisible.value = false
    await load()
  } catch (error) {
    Message.error(getErrorMessage(error, t('admin.agentProposals.approveFailed')))
  } finally {
    actionLoading.value = ''
  }
}

// ── 驳回 ────────────────────────────────────────────────────────
const rejectTarget = ref<AgentProposal | null>(null)
const rejectVisible = ref(false)
const rejectComment = ref('')

const openReject = (item: AgentProposal) => {
  rejectTarget.value = item
  rejectComment.value = ''
  rejectVisible.value = true
}

const confirmReject = async () => {
  const target = rejectTarget.value
  if (!target) return
  actionLoading.value = target.id
  try {
    await rejectAgentProposal(target.id, rejectComment.value)
    Message.success(t('admin.agentProposals.rejectSuccess'))
    rejectVisible.value = false
    await load()
  } catch (error) {
    Message.error(getErrorMessage(error, t('admin.agentProposals.rejectFailed')))
  } finally {
    actionLoading.value = ''
  }
}

const loadEvolution = async () => {
  try {
    const resp = await getAgentEvolutionOverview(20)
    evolution.value = resp.data
  } catch {
    evolution.value = null
  }
}

onMounted(() => {
  void load()
  void loadEvolution()
})
</script>

<template>
  <div class="flex flex-col gap-5">
    <header class="flex flex-wrap items-start justify-between gap-3">
      <div>
        <h1 class="text-xl font-semibold text-slate-900">
          {{ t('admin.agentProposals.title') }}
        </h1>
        <p class="mt-1 text-sm text-slate-500">
          {{ t('admin.agentProposals.subtitle') }}
        </p>
      </div>
      <div class="flex items-center gap-2">
        <span class="inline-flex items-center rounded-lg border border-slate-200 bg-white p-1 shadow-sm">
          <button
            v-for="option in statusOptions"
            :key="option.key"
            type="button"
            class="rounded-md px-3 py-1 text-sm font-medium transition"
            :class="
              status === option.key
                ? 'bg-slate-800 text-white'
                : 'text-slate-600 hover:bg-slate-50'
            "
            @click="handleStatusChange(option.key)"
          >
            {{ option.label }}
          </button>
        </span>
        <AppButton variant="outline" size="small" :loading="loading" @click="load">
          {{ t('admin.agentProposals.refresh') }}
        </AppButton>
      </div>
    </header>

    <section
      v-if="evolution && evolution.items.length"
      class="rounded-lg border border-slate-200 bg-white p-5 shadow-sm"
    >
      <div class="flex flex-wrap items-center justify-between gap-2">
        <h2 class="text-sm font-semibold text-slate-900">
          {{ t('admin.agentProposals.evolutionTitle') }}
        </h2>
        <span class="text-xs text-slate-400">
          {{ t('admin.agentProposals.evolutionTotals', {
            managed: evolution.totals.managed,
            published: evolution.totals.published,
          }) }}
        </span>
      </div>
      <div class="mt-3 grid gap-2 md:grid-cols-2">
        <div
          v-for="item in evolution.items.slice(0, 6)"
          :key="item.signature"
          class="rounded-md border border-slate-100 bg-slate-50/60 p-3"
        >
          <div class="flex flex-wrap items-center gap-2">
            <span class="text-sm font-medium text-slate-800">
              {{ item.app_name || item.signature }}
            </span>
            <AppTag :variant="item.status === 'published' ? 'success' : 'neutral'">
              {{ semanticLabel('app_status', item.status, '—') }}
            </AppTag>
          </div>
          <p class="mt-1 truncate text-xs text-slate-500" :title="item.signature">
            {{ item.signature }}
          </p>
          <p class="mt-1 text-xs text-slate-400">
            {{ t('admin.agentProposals.evolutionStats', {
              samples: item.sample_count,
              evolutions: item.evolution_count,
              calls: item.episodes,
              failed: item.failed,
            }) }}
          </p>
          <p v-if="item.last_error" class="mt-1 text-xs text-orange-500">
            {{ item.last_error }}
          </p>
        </div>
      </div>
    </section>

    <section class="rounded-lg border border-slate-200 bg-white p-5 shadow-sm">
      <div class="overflow-x-auto">
        <table class="w-full min-w-[1080px] text-left text-sm">
          <thead class="bg-slate-50 text-xs uppercase tracking-wide text-slate-500">
            <tr>
              <th class="px-4 py-3 font-medium">{{ t('admin.agentProposals.columns.requirement') }}</th>
              <th class="px-4 py-3 font-medium">{{ t('admin.agentProposals.columns.agent') }}</th>
              <th class="px-4 py-3 font-medium">{{ t('admin.agentProposals.columns.capabilities') }}</th>
              <th class="px-4 py-3 font-medium">{{ t('admin.agentProposals.columns.similar') }}</th>
              <th class="px-4 py-3 font-medium">{{ t('admin.agentProposals.columns.status') }}</th>
              <th class="px-4 py-3 font-medium">{{ t('admin.agentProposals.columns.createdAt') }}</th>
              <th class="px-4 py-3 font-medium">{{ t('admin.agentProposals.columns.actions') }}</th>
            </tr>
          </thead>
          <tbody class="divide-y divide-slate-100">
            <tr v-for="item in proposals" :key="item.id" class="align-top hover:bg-slate-50">
              <td class="max-w-[320px] px-4 py-3">
                <p class="line-clamp-2 text-slate-800" :title="item.requirement">
                  {{ item.requirement || '—' }}
                </p>
                <p v-if="item.status === 'failed' && item.failure_reason" class="mt-1 text-xs text-red-500">
                  {{ t('admin.agentProposals.failureReason') }}：{{ item.failure_reason }}
                </p>
              </td>
              <td class="px-4 py-3">
                <p class="text-slate-800">{{ agentName(item) }}</p>
                <p v-if="item.created_app_id" class="mt-0.5 text-xs text-slate-400">
                  {{ t('admin.agentProposals.createdApp') }}：{{ item.created_app_id.slice(0, 8) }}
                </p>
              </td>
              <td class="px-4 py-3">
                <div class="flex max-w-[180px] flex-wrap gap-1">
                  <AppTag v-for="cap in capabilities(item)" :key="cap" variant="neutral">
                    {{ cap }}
                  </AppTag>
                  <span v-if="!capabilities(item).length" class="text-xs text-slate-400">—</span>
                </div>
              </td>
              <td class="px-4 py-3 text-xs">
                <template v-if="similarAgent(item)">
                  <p class="text-slate-700">{{ similarAgent(item)?.name }}</p>
                  <p class="mt-0.5 text-slate-400">
                    {{ t('admin.agentProposals.similarScore') }} {{ similarAgent(item)?.similarity }}
                  </p>
                  <p v-if="isDuplicate(item)" class="mt-1 text-amber-600">
                    {{ t('admin.agentProposals.duplicateHint') }}
                  </p>
                </template>
                <span v-else class="text-slate-400">—</span>
              </td>
              <td class="px-4 py-3">
                <AppTag :variant="statusVariant(item.status)">
                  {{ statusLabel(item.status) }}
                </AppTag>
                <p v-if="item.review_comment" class="mt-1 max-w-[160px] truncate text-xs text-slate-400" :title="item.review_comment">
                  {{ item.review_comment }}
                </p>
              </td>
              <td class="whitespace-nowrap px-4 py-3 text-xs text-slate-500">
                {{ formatTime(item.created_at) }}
              </td>
              <td class="px-4 py-3">
                <div class="flex items-center gap-2">
                  <AppButton
                    v-if="canReview(item)"
                    variant="primary"
                    size="mini"
                    :loading="actionLoading === item.id"
                    @click="openApprove(item)"
                  >
                    {{ t('admin.agentProposals.approve') }}
                  </AppButton>
                  <AppButton
                    v-if="item.status === 'pending'"
                    variant="text"
                    status="danger"
                    size="mini"
                    :disabled="actionLoading === item.id"
                    @click="openReject(item)"
                  >
                    {{ t('admin.agentProposals.reject') }}
                  </AppButton>
                  <span
                    v-if="!canReview(item) && item.status !== 'pending'"
                    class="text-xs text-slate-400"
                  >
                    —
                  </span>
                </div>
              </td>
            </tr>
            <tr v-if="!proposals.length">
              <td colspan="7" class="px-4 py-10 text-center text-sm text-slate-400">
                {{ t('admin.agentProposals.empty') }}
              </td>
            </tr>
          </tbody>
        </table>
      </div>
      <AppPagination
        class="mt-4"
        :total="paginator.total_record"
        :current="paginator.current_page"
        :page-size="paginator.page_size"
        @change="onPageChange"
        @page-size-change="onPageSizeChange"
      />
    </section>

    <AppConfirmModal
      v-model:visible="approveVisible"
      :title="t('admin.agentProposals.approveTitle')"
      :message="t('admin.agentProposals.approveConfirm')"
      :target="approveTarget ? agentName(approveTarget) : ''"
      :confirm-text="t('admin.agentProposals.approve')"
      confirm-variant="primary"
      :loading="Boolean(approveTarget && actionLoading === approveTarget.id)"
      @confirm="confirmApprove"
    />

    <AppModal
      v-model:visible="rejectVisible"
      :title="t('admin.agentProposals.rejectTitle')"
      :confirm-text="t('admin.agentProposals.reject')"
      confirm-variant="danger"
      :loading="Boolean(rejectTarget && actionLoading === rejectTarget.id)"
      @confirm="confirmReject"
    >
      <p class="mb-2 text-sm text-slate-500">
        {{ rejectTarget ? agentName(rejectTarget) : '' }}
      </p>
      <textarea
        v-model="rejectComment"
        rows="3"
        maxlength="500"
        class="w-full resize-none rounded-lg border border-slate-200 px-3 py-2 text-sm text-slate-800 focus:outline-none"
        :placeholder="t('admin.agentProposals.rejectReasonPlaceholder')"
      />
    </AppModal>
  </div>
</template>
