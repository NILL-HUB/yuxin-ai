<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { Message } from '@arco-design/web-vue'
import { useI18n } from 'vue-i18n'
import AppButton from '@/shared/components/AppButton.vue'
import AppTag from '@/shared/components/AppTag.vue'
import {
  createAdminPersonaCapability,
  deleteAdminPersonaCapability,
  getAdminPersona,
  getAdminPersonaConfig,
  listAdminPersonaCapabilities,
  updateAdminPersonaConfig,
  listAdminPersonas,
  offlineAdminPersona,
  reviewAdminPersona,
  updateAdminPersonaCapability,
} from '@/shared/services/persona'
import type {
  PersonaAdminCapability,
  PersonaConfig,
  PersonaDetail,
  PersonaSummary,
} from '@/shared/models/persona'
import { getErrorMessage } from '@/shared/utils/error'

const { t } = useI18n()

type Tab = 'review' | 'all' | 'capabilities' | 'settings'
const tab = ref<Tab>('review')
const isCapabilitiesTab = computed(() => tab.value === 'capabilities')
const isSettingsTab = computed(() => tab.value === 'settings')
const loading = ref(false)
const personas = ref<PersonaSummary[]>([])
const search = ref('')
const statusFilter = ref('all')
const active = ref<PersonaDetail | null>(null)
const activeLoading = ref(false)
const reviewNote = ref('')
const reviewing = ref(false)

const capabilities = ref<PersonaAdminCapability[]>([])
const capabilityDrafts = ref<Record<string, string>>({})
const capabilitySaving = ref('')
const personaConfig = ref<PersonaConfig>({
  enabled: true,
  auto_publish_safe: true,
  min_price_credits: 1,
  max_price_credits: 50,
  platform_fee_percent: 20,
  cold_start_calls: 10,
  max_calls_per_day: 100,
})
const configSaving = ref(false)

const newCapability = ref({
  key: '',
  name: '',
  description: '',
  risk_level: 'safe',
  allowed_for_persona: true,
  enabled: true,
  toolsText: '[]',
})

const statusVariant = (status: string) => {
  if (status === 'published') return 'success'
  if (status === 'pending_review') return 'warning'
  if (status === 'rejected') return 'danger'
  return 'neutral'
}

const loadPersonas = async () => {
  loading.value = true
  try {
    const status = tab.value === 'review' ? 'pending_review' : statusFilter.value
    const resp = await listAdminPersonas(search.value.trim(), status)
    personas.value = resp.data?.list || []
  } catch (error) {
    Message.error(getErrorMessage(error, t('persona.messages.loadFailed')))
  } finally {
    loading.value = false
  }
}

const loadCapabilities = async () => {
  try {
    const resp = await listAdminPersonaCapabilities()
    capabilities.value = resp.data?.list || []
    capabilityDrafts.value = Object.fromEntries(
      capabilities.value.map((item) => [item.key, JSON.stringify(item.tools || [], null, 2)]),
    )
  } catch (error) {
    Message.error(getErrorMessage(error, t('persona.messages.loadFailed')))
  }
}

const loadConfig = async () => {
  try {
    const resp = await getAdminPersonaConfig()
    personaConfig.value = resp.data
  } catch (error) {
    Message.error(getErrorMessage(error, t('persona.messages.loadFailed')))
  }
}

const saveConfig = async () => {
  configSaving.value = true
  try {
    const resp = await updateAdminPersonaConfig(personaConfig.value)
    personaConfig.value = resp.data
    Message.success(t('persona.messages.saveSuccess'))
  } catch (error) {
    Message.error(getErrorMessage(error, t('persona.messages.saveFailed')))
  } finally {
    configSaving.value = false
  }
}

const refresh = async () => {
  if (tab.value === 'capabilities') {
    await loadCapabilities()
  } else if (tab.value === 'settings') {
    await loadConfig()
  } else {
    await loadPersonas()
  }
}

const switchTab = async (next: Tab) => {
  tab.value = next
  active.value = null
  await refresh()
}

const openDetail = async (item: PersonaSummary) => {
  activeLoading.value = true
  reviewNote.value = ''
  try {
    const resp = await getAdminPersona(item.id)
    active.value = resp.data
  } catch (error) {
    Message.error(getErrorMessage(error, t('persona.messages.loadFailed')))
  } finally {
    activeLoading.value = false
  }
}

const review = async (decision: 'approve' | 'reject') => {
  if (!active.value) return
  if (decision === 'reject' && !reviewNote.value.trim()) {
    Message.warning(t('persona.admin.reviewNotePlaceholder'))
    return
  }
  reviewing.value = true
  try {
    const resp = await reviewAdminPersona(active.value.id, decision, reviewNote.value.trim())
    active.value = resp.data
    Message.success(
      decision === 'approve' ? t('persona.admin.approve') : t('persona.admin.reject'),
    )
    await loadPersonas()
  } catch (error) {
    Message.error(getErrorMessage(error, t('persona.admin.reviewFailed')))
  } finally {
    reviewing.value = false
  }
}

const forceOffline = async () => {
  if (!active.value) return
  try {
    const resp = await offlineAdminPersona(active.value.id, reviewNote.value.trim())
    active.value = resp.data
    Message.success(t('persona.messages.offlineSuccess'))
    await loadPersonas()
  } catch (error) {
    Message.error(getErrorMessage(error, t('persona.messages.offlineFailed')))
  }
}

const saveCapability = async (item: PersonaAdminCapability) => {
  capabilitySaving.value = item.key
  try {
    const raw = capabilityDrafts.value[item.key] || '[]'
    let tools: Array<Record<string, unknown>> = []
    try {
      tools = JSON.parse(raw)
    } catch {
      Message.error('tools JSON 格式不正确')
      return
    }
    await updateAdminPersonaCapability(item.key, {
      name: item.name,
      description: item.description,
      risk_level: item.risk_level,
      allowed_for_persona: item.allowed_for_persona,
      enabled: item.enabled,
      tools,
    })
    Message.success(t('persona.messages.saveSuccess'))
    await loadCapabilities()
  } catch (error) {
    Message.error(getErrorMessage(error, t('persona.admin.capabilitySaveFailed')))
  } finally {
    capabilitySaving.value = ''
  }
}

const createCapability = async () => {
  try {
    let tools: Array<Record<string, unknown>> = []
    try {
      tools = JSON.parse(newCapability.value.toolsText || '[]')
    } catch {
      Message.error('tools JSON 格式不正确')
      return
    }
    await createAdminPersonaCapability({
      key: newCapability.value.key.trim(),
      name: newCapability.value.name.trim(),
      description: newCapability.value.description.trim(),
      risk_level: newCapability.value.risk_level as 'safe' | 'medium' | 'high',
      allowed_for_persona: newCapability.value.allowed_for_persona,
      enabled: newCapability.value.enabled,
      tools,
    })
    Message.success(t('persona.messages.saveSuccess'))
    newCapability.value = {
      key: '',
      name: '',
      description: '',
      risk_level: 'safe',
      allowed_for_persona: true,
      enabled: true,
      toolsText: '[]',
    }
    await loadCapabilities()
  } catch (error) {
    Message.error(getErrorMessage(error, t('persona.admin.capabilitySaveFailed')))
  }
}

const removeCapability = async (item: PersonaAdminCapability) => {
  if (!window.confirm(t('persona.admin.capabilityDeleteConfirm'))) return
  try {
    await deleteAdminPersonaCapability(item.key)
    await loadCapabilities()
  } catch (error) {
    Message.error(getErrorMessage(error, t('persona.admin.capabilitySaveFailed')))
  }
}

const methodologyLines = (detail: PersonaDetail | null, field: 'scenarios' | 'not_scenarios' | 'steps' | 'rules') =>
  (detail?.methodology?.[field] || []).join('\n')

onMounted(loadPersonas)
</script>

<template>
  <div class="mx-auto w-full max-w-7xl px-4 py-6 sm:px-6 lg:px-8">
    <header class="flex flex-col gap-3 sm:flex-row sm:items-end sm:justify-between">
      <div>
        <h1 class="text-2xl font-semibold">{{ t('persona.admin.title') }}</h1>
        <p class="mt-2 text-sm text-muted">{{ t('persona.admin.description') }}</p>
      </div>
      <div class="flex items-center gap-2">
        <input
          v-if="tab !== 'capabilities'"
          v-model="search"
          type="search"
          :placeholder="t('persona.admin.searchPlaceholder')"
          class="w-56 rounded-[var(--aicss-radius)] border border-border-strong bg-surface px-3 py-2 text-sm outline-hidden focus:border-brand"
          @keydown.enter="loadPersonas"
        />
        <select
          v-if="tab === 'all'"
          v-model="statusFilter"
          class="rounded-[var(--aicss-radius)] border border-border-strong bg-surface px-3 py-2 text-sm"
          @change="loadPersonas"
        >
          <option value="all">{{ t('persona.admin.statusAll') }}</option>
          <option value="draft">draft</option>
          <option value="pending_review">pending_review</option>
          <option value="published">published</option>
          <option value="rejected">rejected</option>
          <option value="offline">offline</option>
        </select>
        <AppButton variant="outline" size="small" @click="refresh">
          {{ t('common.actions.refresh') }}
        </AppButton>
      </div>
    </header>

    <div class="mt-6 flex items-center gap-2 border-b border-border-c">
      <button
        v-for="item in [
          { key: 'review', label: t('persona.admin.tabs.review') },
          { key: 'all', label: t('persona.admin.tabs.all') },
          { key: 'capabilities', label: t('persona.admin.tabs.capabilities') },
          { key: 'settings', label: t('persona.admin.tabs.settings') },
        ]"
        :key="item.key"
        type="button"
        :class="[
          'px-3 py-2 text-sm transition',
          tab === item.key
            ? 'border-b-2 border-brand font-medium text-brand-text'
            : 'text-muted hover:text-text',
        ]"
        @click="switchTab(item.key as Tab)"
      >
        {{ item.label }}
      </button>
    </div>

    <!-- 审核 / 全部 -->
    <div v-if="tab === 'review' || tab === 'all'" class="mt-5 grid grid-cols-1 gap-5 lg:grid-cols-[minmax(0,1fr)_420px]">
      <div class="space-y-3">
        <p v-if="loading" class="text-sm text-muted">{{ t('common.loading') }}</p>
        <p v-else-if="personas.length === 0" class="text-sm text-muted">{{ t('persona.admin.empty') }}</p>
        <button
          v-for="item in personas"
          :key="item.id"
          type="button"
          :class="[
            'w-full rounded-[var(--aicss-radius)] border p-4 text-left transition',
            active?.id === item.id ? 'border-brand bg-brand-soft' : 'border-border-c bg-card hover:border-brand-soft',
          ]"
          @click="openDetail(item)"
        >
          <div class="flex items-start justify-between gap-3">
            <div class="min-w-0">
              <div class="flex items-center gap-2">
                <span class="truncate text-sm font-semibold">{{ item.name }}</span>
                <AppTag :variant="statusVariant(item.status)" size="small">
                  {{ t(`persona.status.${item.status}`) }}
                </AppTag>
              </div>
              <p class="mt-1 line-clamp-2 text-xs text-muted">{{ item.description }}</p>
              <p class="mt-2 text-[11px] text-subtle">
                {{ t('persona.admin.creator') }}: {{ item.creator_name || '—' }} ·
                {{ t('persona.admin.price') }}: {{ item.price_credits }} ·
                {{ t('persona.calls', { count: item.total_calls }) }}
              </p>
            </div>
          </div>
        </button>
      </div>

      <aside class="rounded-[var(--aicss-radius)] border border-border-c bg-card p-5">
        <p v-if="activeLoading" class="text-sm text-muted">{{ t('common.loading') }}</p>
        <p v-else-if="!active" class="text-sm text-muted">{{ t('persona.admin.empty') }}</p>
        <div v-else class="space-y-4">
          <div>
            <div class="flex items-center gap-2">
              <h2 class="text-base font-semibold">{{ active.name }}</h2>
              <AppTag :variant="statusVariant(active.status)" size="small">
                {{ t(`persona.status.${active.status}`) }}
              </AppTag>
            </div>
            <p class="mt-1 text-xs text-muted">{{ active.description }}</p>
            <p class="mt-2 text-[11px] text-subtle">
              {{ t('persona.admin.version') }}: {{ active.draft_version }} ·
              {{ t('persona.admin.price') }}: {{ active.price_credits }} ·
              {{ active.creator_name }}
            </p>
          </div>

          <div>
            <p class="text-xs font-medium">{{ t('persona.form.goal') }}</p>
            <p class="mt-1 text-xs text-muted">{{ active.methodology?.goal }}</p>
          </div>
          <div>
            <p class="text-xs font-medium">{{ t('persona.form.scenarios') }}</p>
            <pre class="mt-1 whitespace-pre-wrap text-[11px] text-muted">{{ methodologyLines(active, 'scenarios') }}</pre>
          </div>
          <div>
            <p class="text-xs font-medium">{{ t('persona.form.notScenarios') }}</p>
            <pre class="mt-1 whitespace-pre-wrap text-[11px] text-muted">{{ methodologyLines(active, 'not_scenarios') }}</pre>
          </div>
          <div>
            <p class="text-xs font-medium">{{ t('persona.form.steps') }}</p>
            <pre class="mt-1 whitespace-pre-wrap text-[11px] text-muted">{{ methodologyLines(active, 'steps') }}</pre>
          </div>
          <div>
            <p class="text-xs font-medium">{{ t('persona.form.rules') }}</p>
            <pre class="mt-1 whitespace-pre-wrap text-[11px] text-muted">{{ methodologyLines(active, 'rules') }}</pre>
          </div>
          <div>
            <p class="text-xs font-medium">{{ t('persona.form.capabilities') }}</p>
            <div class="mt-1 flex flex-wrap gap-1">
              <AppTag v-for="cap in active.capabilities" :key="cap.key" variant="neutral" size="small">
                {{ cap.name }}
              </AppTag>
            </div>
          </div>

          <textarea
            v-model="reviewNote"
            rows="3"
            :placeholder="t('persona.admin.reviewNotePlaceholder')"
            class="w-full rounded-[var(--aicss-radius)] border border-border-strong bg-surface px-3 py-2 text-xs outline-hidden focus:border-brand"
          ></textarea>

          <div class="flex flex-wrap gap-2">
            <template v-if="active.status === 'pending_review'">
              <AppButton variant="primary" size="small" :loading="reviewing" @click="review('approve')">
                {{ t('persona.admin.approve') }}
              </AppButton>
              <AppButton variant="danger" size="small" :loading="reviewing" @click="review('reject')">
                {{ t('persona.admin.reject') }}
              </AppButton>
            </template>
            <AppButton
              v-if="active.status === 'published'"
              variant="text"
              status="danger"
              size="small"
              @click="forceOffline"
            >
              {{ t('persona.admin.offline') }}
            </AppButton>
          </div>
        </div>
      </aside>
    </div>

    <div v-if="isCapabilitiesTab" class="mt-5 space-y-4">
      <div class="rounded-[var(--aicss-radius)] border border-border-c bg-card p-4">
        <h2 class="text-sm font-semibold">{{ t('persona.admin.capabilityCreate') }}</h2>
        <div class="mt-3 grid grid-cols-1 gap-2 sm:grid-cols-2 lg:grid-cols-4">
          <input v-model="newCapability.key" :placeholder="t('persona.admin.capabilityKey')" class="rounded border border-border-strong bg-surface px-3 py-2 text-xs" />
          <input v-model="newCapability.name" :placeholder="t('persona.admin.capabilityName')" class="rounded border border-border-strong bg-surface px-3 py-2 text-xs" />
          <input v-model="newCapability.description" :placeholder="t('persona.admin.capabilityDescription')" class="rounded border border-border-strong bg-surface px-3 py-2 text-xs" />
          <select v-model="newCapability.risk_level" class="rounded border border-border-strong bg-surface px-3 py-2 text-xs">
            <option value="safe">safe</option>
            <option value="medium">medium</option>
            <option value="high">high</option>
          </select>
        </div>
        <textarea
          v-model="newCapability.toolsText"
          rows="3"
          class="mt-2 w-full rounded border border-border-strong bg-surface px-3 py-2 font-mono text-[11px]"
          placeholder='[{"type":"builtin_tool","provider_id":"web_tools","tool_id":"web_search","params":{}}]'
        ></textarea>
        <div class="mt-2 flex items-center gap-3">
          <label class="flex items-center gap-1 text-xs text-muted">
            <input v-model="newCapability.enabled" type="checkbox" />
            {{ t('persona.admin.capabilityEnabled') }}
          </label>
          <label class="flex items-center gap-1 text-xs text-muted">
            <input v-model="newCapability.allowed_for_persona" type="checkbox" />
            {{ t('persona.admin.capabilityAllowed') }}
          </label>
          <AppButton variant="primary" size="small" @click="createCapability">
            {{ t('persona.admin.capabilityCreate') }}
          </AppButton>
        </div>
      </div>

      <div class="space-y-3">
        <div
          v-for="item in capabilities"
          :key="item.key"
          class="rounded-[var(--aicss-radius)] border border-border-c bg-card p-4"
        >
          <div class="grid grid-cols-1 gap-2 lg:grid-cols-[140px_180px_minmax(0,1fr)_120px]">
            <input v-model="item.key" disabled class="rounded border border-border-c bg-surface-2 px-3 py-2 text-xs text-muted" />
            <input v-model="item.name" class="rounded border border-border-strong bg-surface px-3 py-2 text-xs" />
            <input v-model="item.description" class="rounded border border-border-strong bg-surface px-3 py-2 text-xs" />
            <select v-model="item.risk_level" class="rounded border border-border-strong bg-surface px-3 py-2 text-xs">
              <option value="safe">safe</option>
              <option value="medium">medium</option>
              <option value="high">high</option>
            </select>
          </div>
          <textarea
            v-model="capabilityDrafts[item.key]"
            rows="3"
            class="mt-2 w-full rounded border border-border-strong bg-surface px-3 py-2 font-mono text-[11px]"
          ></textarea>
          <div class="mt-2 flex flex-wrap items-center gap-3">
            <label class="flex items-center gap-1 text-xs text-muted">
              <input v-model="item.enabled" type="checkbox" />
              {{ t('persona.admin.capabilityEnabled') }}
            </label>
            <label class="flex items-center gap-1 text-xs text-muted">
              <input v-model="item.allowed_for_persona" type="checkbox" />
              {{ t('persona.admin.capabilityAllowed') }}
            </label>
            <AppButton
              variant="outline"
              size="mini"
              :loading="capabilitySaving === item.key"
              @click="saveCapability(item)"
            >
              {{ t('persona.admin.capabilitySave') }}
            </AppButton>
            <AppButton variant="text" status="danger" size="mini" @click="removeCapability(item)">
              {{ t('persona.admin.capabilityDelete') }}
            </AppButton>
          </div>
        </div>
      </div>
    </div>

    <div v-if="isSettingsTab" class="mt-5 max-w-3xl space-y-4 rounded-[var(--aicss-radius)] border border-border-c bg-card p-5">
      <h2 class="text-sm font-semibold">{{ t('persona.admin.settingsTitle') }}</h2>
      <p class="text-xs text-muted">{{ t('persona.admin.settingsHint') }}</p>
      <div class="mt-4 grid grid-cols-1 gap-4 sm:grid-cols-2">
        <label class="flex items-center justify-between gap-3 rounded border border-border-c px-3 py-2 text-xs">
          <span>{{ t('persona.admin.enabled') }}</span>
          <input v-model="personaConfig.enabled" type="checkbox" />
        </label>
        <label class="flex items-center justify-between gap-3 rounded border border-border-c px-3 py-2 text-xs">
          <span>{{ t('persona.admin.autoPublishSafe') }}</span>
          <input v-model="personaConfig.auto_publish_safe" type="checkbox" />
        </label>
        <label class="block">
          <span class="text-xs text-muted">{{ t('persona.admin.platformFee') }}</span>
          <input v-model.number="personaConfig.platform_fee_percent" type="number" min="0" max="100" class="mt-1 w-full rounded border border-border-strong bg-surface px-3 py-2 text-xs" />
        </label>
        <label class="block">
          <span class="text-xs text-muted">{{ t('persona.admin.coldStartCalls') }}</span>
          <input v-model.number="personaConfig.cold_start_calls" type="number" min="0" class="mt-1 w-full rounded border border-border-strong bg-surface px-3 py-2 text-xs" />
        </label>
        <label class="block">
          <span class="text-xs text-muted">{{ t('persona.admin.minPrice') }}</span>
          <input v-model.number="personaConfig.min_price_credits" type="number" min="0" class="mt-1 w-full rounded border border-border-strong bg-surface px-3 py-2 text-xs" />
        </label>
        <label class="block">
          <span class="text-xs text-muted">{{ t('persona.admin.maxPrice') }}</span>
          <input v-model.number="personaConfig.max_price_credits" type="number" min="1" class="mt-1 w-full rounded border border-border-strong bg-surface px-3 py-2 text-xs" />
        </label>
        <label class="block">
          <span class="text-xs text-muted">{{ t('persona.admin.maxCallsPerDay') }}</span>
          <input v-model.number="personaConfig.max_calls_per_day" type="number" min="0" class="mt-1 w-full rounded border border-border-strong bg-surface px-3 py-2 text-xs" />
        </label>
      </div>
      <AppButton variant="primary" size="small" :loading="configSaving" @click="saveConfig">
        {{ t('persona.admin.capabilitySave') }}
      </AppButton>
    </div>
  </div>
</template>
