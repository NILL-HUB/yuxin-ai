<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import { Message } from '@arco-design/web-vue'
import { useI18n } from 'vue-i18n'
import { useRoute, useRouter } from 'vue-router'
import AppButton from '@/shared/components/AppButton.vue'
import AppTag from '@/shared/components/AppTag.vue'
import AppPageScroll from '@/shared/components/AppPageScroll.vue'
import AppConfirmModal from '@/shared/components/AppConfirmModal.vue'
import {
  createPersona,
  getPersona,
  getPersonaConfig,
  getPersonaRevenue,
  listPersonaCapabilities,
  listPersonaSkillPackages,
  listPersonaWorkflows,
  listPersonaVersions,
  previewPersona,
  rollbackPersona,
  submitPersona,
  updatePersona,
  offlinePersona,
} from '@/shared/services/persona'
import { getKnowledgeBasesWithPage } from '@/shared/services/knowledge-base'
import type {
  PersonaCapabilityCatalogItem,
  PersonaConfig,
  PersonaDetail,
  PersonaRevenue,
  PersonaVersionSummary,
} from '@/shared/models/persona'
import { getErrorMessage } from '@/shared/utils/error'

const { t } = useI18n()
const route = useRoute()
const router = useRouter()

const personaId = computed(() => String(route.params.persona_id || '').trim())
const isNew = computed(() => !personaId.value)

const loading = ref(false)
const saving = ref(false)
const submitting = ref(false)
const offlineLoading = ref(false)
const offlineVisible = ref(false)
const detail = ref<PersonaDetail | null>(null)
const config = ref<PersonaConfig>({
  enabled: true,
  min_price_credits: 1,
  max_price_credits: 50,
  platform_fee_percent: 20,
  auto_publish_safe: true,
  cold_start_calls: 10,
  max_calls_per_day: 100,
})
const capabilities = ref<PersonaCapabilityCatalogItem[]>([])
const knowledgeBases = ref<Array<{ id: string; name: string }>>([])
const skills = ref<Array<{ id: string; name: string; description: string }>>([])
const revenue = ref<PersonaRevenue | null>(null)
const versions = ref<PersonaVersionSummary[]>([])
const rollbackTarget = ref<PersonaVersionSummary | null>(null)
const rollbackLoading = ref(false)
const previewQuestion = ref('')
const previewLoading = ref(false)
const previewMessages = ref<Array<{ role: 'user' | 'assistant'; text: string }>>([])

const form = reactive({
  name: '',
  description: '',
  goal: '',
  scenariosText: '',
  notScenariosText: '',
  stepsText: '',
  rulesText: '',
  inputs: '',
  outputs: '',
  opening: '',
  price: 1,
})
const capabilityKeys = ref<string[]>([])
const knowledgeBaseIds = ref<string[]>([])
const skillIds = ref<string[]>([])
const workflowIds = ref<string[]>([])
const workflows = ref<Array<{ id: string; name: string; description: string }>>([])
const promptAppend = ref('')
const flowItems = ref<Array<{ step: string; capability: string; output: string }>>([])
const advancedVisible = ref(false)
const advancedJson = ref('')
const advancedError = ref('')
const flowTouched = ref(false)

const statusVariant = (status?: string) => {
  if (status === 'published') return 'success'
  if (status === 'pending_review') return 'warning'
  if (status === 'rejected') return 'danger'
  return 'neutral'
}

const riskVariant = (risk: string) => {
  if (risk === 'high') return 'danger'
  if (risk === 'medium') return 'warning'
  return 'neutral'
}

const riskLabel = (risk: string) => {
  if (risk === 'high') return t('persona.form.riskHigh')
  if (risk === 'medium') return t('persona.form.riskMedium')
  return t('persona.form.riskSafe')
}

const linesToArray = (value: string) =>
  value
    .split('\n')
    .map((line) => line.trim())
    .filter(Boolean)

const arrayToLines = (value?: string[]) => (value || []).join('\n')

const fillForm = (data: PersonaDetail) => {
  form.name = data.name || ''
  form.description = data.description || ''
  form.goal = data.methodology?.goal || ''
  form.scenariosText = arrayToLines(data.methodology?.scenarios)
  form.notScenariosText = arrayToLines(data.methodology?.not_scenarios)
  form.stepsText = arrayToLines(data.methodology?.steps)
  form.rulesText = arrayToLines(data.methodology?.rules)
  form.inputs = data.methodology?.inputs || ''
  form.outputs = data.methodology?.outputs || ''
  form.opening = data.opening_statement || ''
  promptAppend.value = data.methodology?.prompt_append || ''
  flowItems.value = (data.methodology?.flow || []).map((item) => ({
    step: item.step || '',
    capability: item.capability || '',
    output: item.output || '',
  }))
  if (flowItems.value.length === 0) {
    flowItems.value = (data.methodology?.steps || []).map((step) => ({ step, capability: '', output: '' }))
  }
  flowTouched.value = false
  advancedJson.value = JSON.stringify(
    {
      methodology: data.methodology,
      capability_keys: data.capability_keys || [],
      skill_ids: data.skill_ids || [],
      workflow_ids: data.workflow_ids || [],
      knowledge_base_ids: data.knowledge_base_ids || [],
      price_credits: data.price_credits,
    },
    null,
    2,
  )
  form.price = data.price_credits || config.value.min_price_credits
  capabilityKeys.value = [...(data.capability_keys || [])]
  knowledgeBaseIds.value = [...(data.knowledge_base_ids || [])]
  skillIds.value = [...(data.skill_ids || [])]
  workflowIds.value = [...(data.workflow_ids || [])]
}

const load = async () => {
  loading.value = true
  try {
    const [configResp, capabilityResp, kbResp, skillResp, workflowResp] = await Promise.all([
      getPersonaConfig(),
      listPersonaCapabilities(),
      getKnowledgeBasesWithPage(1, 100).catch(() => ({ data: { list: [] } })),
      listPersonaSkillPackages().catch(() => ({ data: { list: [] } })),
      listPersonaWorkflows().catch(() => ({ data: { list: [] } })),
    ])
    config.value = configResp.data
    capabilities.value = capabilityResp.data?.list || []
    knowledgeBases.value = (kbResp.data?.list || []).map((item) => ({
      id: item.id,
      name: item.name,
    }))
    skills.value = (skillResp.data?.list || []).map((item) => ({
      id: item.id,
      name: item.label || item.name,
      description: item.description || '',
    }))
    workflows.value = (workflowResp.data?.list || []).map((item) => ({
      id: item.id,
      name: item.name,
      description: item.description || '',
    }))
    if (!isNew.value) {
      const resp = await getPersona(personaId.value)
      detail.value = resp.data
      fillForm(resp.data)
      const [revenueResp, versionResp] = await Promise.all([
        getPersonaRevenue(personaId.value).catch(() => null),
        listPersonaVersions(personaId.value).catch(() => null),
      ])
      revenue.value = revenueResp?.data || null
      versions.value = versionResp?.data?.list || []
    } else {
      form.price = config.value.min_price_credits
    }
  } catch (error) {
    Message.error(getErrorMessage(error, t('persona.messages.loadFailed')))
  } finally {
    loading.value = false
  }
}

const payload = () => ({
  name: form.name.trim(),
  description: form.description.trim(),
  methodology: {
    goal: form.goal.trim(),
    scenarios: linesToArray(form.scenariosText),
    not_scenarios: linesToArray(form.notScenariosText),
    steps: flowTouched.value && flowItems.value.some((item) => item.step.trim())
      ? flowItems.value.filter((item) => item.step.trim()).map((item) => item.step.trim())
      : linesToArray(form.stepsText),
    flow: flowTouched.value
      ? flowItems.value
          .filter((item) => item.step.trim())
          .map((item) => ({ step: item.step.trim(), capability: item.capability, output: item.output.trim() }))
      : [],
    rules: linesToArray(form.rulesText),
    inputs: form.inputs.trim(),
    outputs: form.outputs.trim(),
    prompt_append: promptAppend.value.trim(),
    examples: [],
  },
  capability_keys: capabilityKeys.value,
  knowledge_base_ids: knowledgeBaseIds.value,
  skill_ids: skillIds.value,
  workflow_ids: workflowIds.value,
  price_credits: Number(form.price || config.value.min_price_credits),
  opening_statement: form.opening.trim(),
  opening_questions: [],
})

const save = async (): Promise<string> => {
  if (!form.name.trim()) {
    Message.warning(t('persona.form.namePlaceholder'))
    return ''
  }
  saving.value = true
  try {
    if (isNew.value) {
      const resp = await createPersona(payload())
      Message.success(t('persona.messages.saveSuccess'))
      const created = resp.data
      const id = created?.id || ''
      if (created) {
        detail.value = created
        fillForm(created)
      }
      if (id) {
        await router.replace(`/personas/${id}`)
      }
      return id
    }
    const resp = await updatePersona(personaId.value, payload())
    detail.value = resp.data
    fillForm(resp.data)
    Message.success(t('persona.messages.saveSuccess'))
    return personaId.value
  } catch (error) {
    Message.error(getErrorMessage(error, t('persona.messages.saveFailed')))
    return ''
  } finally {
    saving.value = false
  }
}

const saveAndSubmit = async () => {
  const id = await save()
  if (!id) return
  submitting.value = true
  try {
    const resp = await submitPersona(id)
    detail.value = resp.data?.persona || detail.value
    if (detail.value) fillForm(detail.value)
    Message.success(t('persona.messages.submitSuccess'))
    const revenueResp = await getPersonaRevenue(id).catch(() => null)
    revenue.value = revenueResp?.data || null
  } catch (error) {
    Message.error(getErrorMessage(error, t('persona.messages.submitFailed')))
  } finally {
    submitting.value = false
  }
}

const runPreview = async () => {
  if (!personaId.value || !previewQuestion.value.trim()) return
  const question = previewQuestion.value.trim()
  previewMessages.value.push({ role: 'user', text: question })
  previewQuestion.value = ''
  previewLoading.value = true
  try {
    const resp = await previewPersona(personaId.value, question)
    previewMessages.value.push({
      role: 'assistant',
      text: resp.data?.answer || '',
    })
  } catch (error) {
    Message.error(getErrorMessage(error, t('persona.messages.previewFailed')))
  } finally {
    previewLoading.value = false
  }
}

const openRollback = (item: PersonaVersionSummary) => {
  rollbackTarget.value = item
}

const confirmRollback = async () => {
  if (!personaId.value || !rollbackTarget.value) return
  rollbackLoading.value = true
  try {
    const resp = await rollbackPersona(personaId.value, rollbackTarget.value.version)
    detail.value = resp.data
    fillForm(resp.data)
    const versionResp = await listPersonaVersions(personaId.value).catch(() => null)
    versions.value = versionResp?.data?.list || []
    rollbackTarget.value = null
    Message.success(t('persona.messages.rollbackSuccess', { version: resp.data.current_version }))
  } catch (error) {
    Message.error(getErrorMessage(error, t('persona.messages.rollbackFailed')))
  } finally {
    rollbackLoading.value = false
  }
}

const confirmOffline = async () => {
  if (!personaId.value) return
  offlineLoading.value = true
  try {
    const resp = await offlinePersona(personaId.value)
    detail.value = resp.data
    fillForm(resp.data)
    offlineVisible.value = false
    Message.success(t('persona.messages.offlineSuccess'))
  } catch (error) {
    Message.error(getErrorMessage(error, t('persona.messages.offlineFailed')))
  } finally {
    offlineLoading.value = false
  }
}

const toggleCapability = (key: string) => {
  const next = new Set(capabilityKeys.value)
  if (next.has(key)) next.delete(key)
  else next.add(key)
  capabilityKeys.value = [...next]
}

const toggleKnowledgeBase = (id: string) => {
  const next = new Set(knowledgeBaseIds.value)
  if (next.has(id)) next.delete(id)
  else next.add(id)
  knowledgeBaseIds.value = [...next]
}

const toggleSkill = (id: string) => {
  const next = new Set(skillIds.value)
  if (next.has(id)) next.delete(id)
  else next.add(id)
  skillIds.value = [...next]
}

const toggleWorkflow = (id: string) => {
  const next = new Set(workflowIds.value)
  if (next.has(id)) next.delete(id)
  else next.add(id)
  workflowIds.value = [...next]
}

const addFlowItem = () => {
  flowTouched.value = true
  flowItems.value.push({ step: '', capability: '', output: '' })
}

const removeFlowItem = (index: number) => {
  flowTouched.value = true
  flowItems.value.splice(index, 1)
}

const moveFlowItem = (index: number, direction: -1 | 1) => {
  flowTouched.value = true
  const target = index + direction
  if (target < 0 || target >= flowItems.value.length) return
  const [item] = flowItems.value.splice(index, 1)
  flowItems.value.splice(target, 0, item)
}

const applyAdvanced = () => {
  advancedError.value = ''
  try {
    const parsed = JSON.parse(advancedJson.value)
    const methodology = parsed.methodology || {}
    form.goal = methodology.goal || form.goal
    form.scenariosText = arrayToLines(methodology.scenarios)
    form.notScenariosText = arrayToLines(methodology.not_scenarios)
    form.stepsText = arrayToLines(methodology.steps)
    form.rulesText = arrayToLines(methodology.rules)
    form.inputs = methodology.inputs || ''
    form.outputs = methodology.outputs || ''
    promptAppend.value = methodology.prompt_append || ''
    flowItems.value = (methodology.flow || []).map((item: { step?: string; capability?: string; output?: string }) => ({
      step: item.step || '',
      capability: item.capability || '',
      output: item.output || '',
    }))
    capabilityKeys.value = (parsed.capability_keys || []).filter((key: string) =>
      capabilities.value.some((item) => item.key === key),
    )
    skillIds.value = parsed.skill_ids || []
    workflowIds.value = parsed.workflow_ids || []
    knowledgeBaseIds.value = parsed.knowledge_base_ids || []
    flowTouched.value = flowItems.value.length > 0
    if (typeof parsed.price_credits === 'number') form.price = parsed.price_credits
    Message.success(t('persona.messages.jsonApplied'))
  } catch (error) {
    advancedError.value = String(error)
  }
}

onMounted(load)
</script>

<template>
  <AppPageScroll padding="none">
    <div class="mx-auto w-full max-w-6xl px-4 py-8 sm:px-6 lg:px-10 lg:py-10">
      <header class="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
        <div class="min-w-0">
          <button
            type="button"
            class="text-xs text-muted hover:text-text"
            @click="router.push('/personas')"
          >
            ← {{ t('persona.backToMine') }}
          </button>
          <div class="mt-2 flex items-center gap-3">
            <h1 class="truncate text-2xl font-semibold sm:text-3xl">
              {{ isNew ? t('persona.create') : form.name || t('persona.title') }}
            </h1>
            <AppTag
              v-if="detail"
              :variant="statusVariant(detail.status)"
              size="small"
            >
              {{ t(`persona.status.${detail.status}`) }}
            </AppTag>
            <AppTag v-if="detail?.has_draft" variant="warning" size="small">
              {{ t('persona.status.draft') }}
            </AppTag>
          </div>
        </div>
        <div class="flex shrink-0 items-center gap-2">
          <AppButton variant="outline" :loading="saving" @click="save">
            {{ t('persona.actions.save') }}
          </AppButton>
          <AppButton variant="primary" :loading="submitting" @click="saveAndSubmit">
            {{ t('persona.actions.submit') }}
          </AppButton>
        </div>
      </header>

      <div
        v-if="detail?.status === 'rejected' && detail.review_note"
        class="mt-4 rounded-[var(--aicss-radius)] border border-red-200 bg-red-50 px-4 py-3 text-xs text-red-700"
      >
        {{ t('persona.reviewNote', { note: detail.review_note }) }}
      </div>

      <div v-if="loading" class="mt-8 h-64 animate-pulse rounded-[var(--aicss-radius)] border border-border-c bg-card"></div>

      <div v-else class="mt-6 grid grid-cols-1 gap-6 lg:grid-cols-[minmax(0,1fr)_360px]">
        <div class="space-y-6">
          <section class="rounded-[var(--aicss-radius)] border border-border-c bg-card p-5">
            <h2 class="text-sm font-semibold">{{ t('persona.form.basic') }}</h2>
            <div class="mt-4 space-y-4">
              <label class="block">
                <span class="text-xs text-muted">{{ t('persona.form.name') }}</span>
                <input
                  v-model="form.name"
                  type="text"
                  maxlength="50"
                  :placeholder="t('persona.form.namePlaceholder')"
                  class="mt-1 w-full rounded-[var(--aicss-radius)] border border-border-strong bg-surface px-3 py-2 text-sm outline-hidden focus:border-brand"
                />
              </label>
              <label class="block">
                <span class="text-xs text-muted">{{ t('persona.form.description') }}</span>
                <textarea
                  v-model="form.description"
                  rows="2"
                  maxlength="1024"
                  :placeholder="t('persona.form.descriptionPlaceholder')"
                  class="mt-1 w-full rounded-[var(--aicss-radius)] border border-border-strong bg-surface px-3 py-2 text-sm outline-hidden focus:border-brand"
                ></textarea>
              </label>
            </div>
          </section>

          <section class="rounded-[var(--aicss-radius)] border border-border-c bg-card p-5">
            <h2 class="text-sm font-semibold">{{ t('persona.form.methodology') }}</h2>
            <div class="mt-4 space-y-4">
              <label class="block">
                <span class="text-xs text-muted">{{ t('persona.form.goal') }}</span>
                <textarea
                  v-model="form.goal"
                  rows="2"
                  :placeholder="t('persona.form.goalPlaceholder')"
                  class="mt-1 w-full rounded-[var(--aicss-radius)] border border-border-strong bg-surface px-3 py-2 text-sm outline-hidden focus:border-brand"
                ></textarea>
              </label>
              <label class="block">
                <span class="text-xs text-muted">{{ t('persona.form.scenarios') }}</span>
                <textarea
                  v-model="form.scenariosText"
                  rows="3"
                  :placeholder="t('persona.form.scenariosPlaceholder')"
                  class="mt-1 w-full rounded-[var(--aicss-radius)] border border-border-strong bg-surface px-3 py-2 text-sm outline-hidden focus:border-brand"
                ></textarea>
              </label>
              <label class="block">
                <span class="text-xs text-muted">{{ t('persona.form.notScenarios') }}</span>
                <textarea
                  v-model="form.notScenariosText"
                  rows="3"
                  :placeholder="t('persona.form.notScenariosPlaceholder')"
                  class="mt-1 w-full rounded-[var(--aicss-radius)] border border-border-strong bg-surface px-3 py-2 text-sm outline-hidden focus:border-brand"
                ></textarea>
              </label>
              <label class="block">
                <span class="text-xs text-muted">{{ t('persona.form.steps') }}</span>
                <textarea
                  v-model="form.stepsText"
                  rows="4"
                  :placeholder="t('persona.form.stepsPlaceholder')"
                  class="mt-1 w-full rounded-[var(--aicss-radius)] border border-border-strong bg-surface px-3 py-2 text-sm outline-hidden focus:border-brand"
                ></textarea>
              </label>
              <label class="block">
                <span class="text-xs text-muted">{{ t('persona.form.rules') }}</span>
                <textarea
                  v-model="form.rulesText"
                  rows="4"
                  :placeholder="t('persona.form.rulesPlaceholder')"
                  class="mt-1 w-full rounded-[var(--aicss-radius)] border border-border-strong bg-surface px-3 py-2 text-sm outline-hidden focus:border-brand"
                ></textarea>
              </label>
              <div class="grid grid-cols-1 gap-3 sm:grid-cols-2">
                <label class="block">
                  <span class="text-xs text-muted">{{ t('persona.form.inputs') }}</span>
                  <textarea
                    v-model="form.inputs"
                    rows="2"
                    :placeholder="t('persona.form.inputsPlaceholder')"
                    class="mt-1 w-full rounded-[var(--aicss-radius)] border border-border-strong bg-surface px-3 py-2 text-sm outline-hidden focus:border-brand"
                  ></textarea>
                </label>
                <label class="block">
                  <span class="text-xs text-muted">{{ t('persona.form.outputs') }}</span>
                  <textarea
                    v-model="form.outputs"
                    rows="2"
                    :placeholder="t('persona.form.outputsPlaceholder')"
                    class="mt-1 w-full rounded-[var(--aicss-radius)] border border-border-strong bg-surface px-3 py-2 text-sm outline-hidden focus:border-brand"
                  ></textarea>
                </label>
              </div>
            </div>
          </section>

          <section class="rounded-[var(--aicss-radius)] border border-border-c bg-card p-5">
            <div class="flex items-baseline justify-between gap-3">
              <h2 class="text-sm font-semibold">{{ t('persona.form.flowTitle') }}</h2>
              <p class="text-[11px] text-subtle">{{ t('persona.form.flowHint') }}</p>
            </div>
            <div class="mt-3 space-y-2">
              <div
                v-for="(item, index) in flowItems"
                :key="index"
                class="rounded-[var(--aicss-radius)] border border-border-c bg-surface p-3"
              >
                <div class="flex items-center gap-2">
                  <span class="grid h-6 w-6 shrink-0 place-items-center rounded-full bg-brand-soft text-[11px] font-semibold text-brand-text">
                    {{ index + 1 }}
                  </span>
                  <input
                    v-model="item.step"
                    :placeholder="t('persona.form.flowStepPlaceholder')"
                    @input="flowTouched = true"
                    class="min-w-0 flex-1 rounded border border-border-strong bg-surface px-2 py-1.5 text-xs outline-hidden focus:border-brand"
                  />
                  <select
                    v-model="item.capability"
                    class="w-36 shrink-0 rounded border border-border-strong bg-surface px-2 py-1.5 text-xs"
                    @change="flowTouched = true"
                  >
                    <option value="">{{ t('persona.form.flowNoCapability') }}</option>
                    <option v-for="capability in capabilities" :key="capability.key" :value="capability.key">
                      {{ capability.name }}
                    </option>
                  </select>
                  <button type="button" class="text-xs text-muted hover:text-text" @click="moveFlowItem(index, -1)">↑</button>
                  <button type="button" class="text-xs text-muted hover:text-text" @click="moveFlowItem(index, 1)">↓</button>
                  <button type="button" class="text-xs text-red-600 hover:text-red-700" @click="removeFlowItem(index)">×</button>
                </div>
                <input
                  v-model="item.output"
                  :placeholder="t('persona.form.flowOutputPlaceholder')"
                  @input="flowTouched = true"
                  class="mt-2 w-full rounded border border-border-strong bg-surface px-2 py-1.5 text-[11px] outline-hidden focus:border-brand"
                />
              </div>
              <AppButton variant="outline" size="mini" @click="addFlowItem">
                {{ t('persona.form.flowAdd') }}
              </AppButton>
              <p v-if="flowItems.some((item) => item.capability)" class="text-[11px] text-subtle">
                {{ t('persona.form.flowCapabilityHint') }}
              </p>
            </div>
          </section>

          <section class="rounded-[var(--aicss-radius)] border border-border-c bg-card p-5">
            <div class="flex items-baseline justify-between gap-3">
              <h2 class="text-sm font-semibold">{{ t('persona.form.capabilities') }}</h2>
              <p class="text-[11px] text-subtle">{{ t('persona.form.capabilitiesHint') }}</p>
            </div>
            <p v-if="capabilities.length === 0" class="mt-3 text-xs text-muted">
              {{ t('persona.form.noCapabilities') }}
            </p>
            <div v-else class="mt-3 grid grid-cols-1 gap-2 sm:grid-cols-2">
              <button
                v-for="capability in capabilities"
                :key="capability.key"
                type="button"
                :class="[
                  'flex items-start gap-2 rounded-[var(--aicss-radius)] border p-3 text-left transition',
                  capabilityKeys.includes(capability.key)
                    ? 'border-brand bg-brand-soft'
                    : 'border-border-c bg-surface hover:border-brand-soft',
                ]"
                @click="toggleCapability(capability.key)"
              >
                <span
                  :class="[
                    'mt-0.5 h-4 w-4 shrink-0 rounded border',
                    capabilityKeys.includes(capability.key)
                      ? 'border-brand bg-brand'
                      : 'border-border-strong',
                  ]"
                ></span>
                <span class="min-w-0">
                  <span class="flex items-center gap-2">
                    <span class="truncate text-sm font-medium">{{ capability.name }}</span>
                    <AppTag :variant="riskVariant(capability.risk_level)" size="small">
                      {{ riskLabel(capability.risk_level) }}
                    </AppTag>
                  </span>
                  <span class="mt-1 block text-[11px] text-muted">{{ capability.description }}</span>
                </span>
              </button>
            </div>
          </section>

          <section class="rounded-[var(--aicss-radius)] border border-border-c bg-card p-5">
            <div class="flex items-baseline justify-between gap-3">
              <h2 class="text-sm font-semibold">{{ t('persona.form.knowledgeBases') }}</h2>
              <p class="text-[11px] text-subtle">{{ t('persona.form.knowledgeBasesHint') }}</p>
            </div>
            <p v-if="knowledgeBases.length === 0" class="mt-3 text-xs text-muted">
              {{ t('persona.form.noKnowledgeBases') }}
            </p>
            <div v-else class="mt-3 flex flex-wrap gap-2">
              <button
                v-for="kb in knowledgeBases"
                :key="kb.id"
                type="button"
                :class="[
                  'rounded-full border px-3 py-1 text-xs transition',
                  knowledgeBaseIds.includes(kb.id)
                    ? 'border-brand bg-brand-soft text-brand-text'
                    : 'border-border-c text-muted hover:border-brand-soft',
                ]"
                @click="toggleKnowledgeBase(kb.id)"
              >
                {{ kb.name }}
              </button>
            </div>
          </section>

          <section class="rounded-[var(--aicss-radius)] border border-border-c bg-card p-5">
            <div class="flex items-baseline justify-between gap-3">
              <h2 class="text-sm font-semibold">{{ t('persona.form.skills') }}</h2>
              <p class="text-[11px] text-subtle">{{ t('persona.form.skillsHint') }}</p>
            </div>
            <p v-if="skills.length === 0" class="mt-3 text-xs text-muted">
              {{ t('persona.form.noSkills') }}
            </p>
            <div v-else class="mt-3 grid grid-cols-1 gap-2 sm:grid-cols-2">
              <button
                v-for="skill in skills"
                :key="skill.id"
                type="button"
                :class="[
                  'rounded-[var(--aicss-radius)] border p-3 text-left transition',
                  skillIds.includes(skill.id)
                    ? 'border-brand bg-brand-soft'
                    : 'border-border-c bg-surface hover:border-brand-soft',
                ]"
                @click="toggleSkill(skill.id)"
              >
                <span class="block truncate text-sm font-medium">{{ skill.name }}</span>
                <span class="mt-1 line-clamp-2 block text-[11px] text-muted">{{ skill.description }}</span>
              </button>
            </div>
          </section>

          <section class="rounded-[var(--aicss-radius)] border border-border-c bg-card p-5">
            <button type="button" class="flex w-full items-center justify-between gap-2 text-left" @click="advancedVisible = !advancedVisible">
              <h2 class="text-sm font-semibold">{{ t('persona.form.advancedTitle') }}</h2>
              <span class="text-xs text-muted">{{ advancedVisible ? '收起' : '展开' }}</span>
            </button>
            <p class="mt-1 text-[11px] text-subtle">{{ t('persona.form.advancedHint') }}</p>
            <div v-if="advancedVisible" class="mt-3 space-y-2">
              <textarea
                v-model="advancedJson"
                rows="12"
                class="w-full rounded-[var(--aicss-radius)] border border-border-strong bg-surface px-3 py-2 font-mono text-[11px] outline-hidden focus:border-brand"
                spellcheck="false"
              ></textarea>
              <p v-if="advancedError" class="text-[11px] text-red-700">{{ advancedError }}</p>
              <AppButton variant="outline" size="mini" @click="applyAdvanced">
                {{ t('persona.form.advancedApply') }}
              </AppButton>
            </div>
          </section>

          <section class="rounded-[var(--aicss-radius)] border border-border-c bg-card p-5">
            <div class="flex items-baseline justify-between gap-3">
              <h2 class="text-sm font-semibold">{{ t('persona.form.workflows') }}</h2>
              <p class="text-[11px] text-subtle">{{ t('persona.form.workflowsHint') }}</p>
            </div>
            <p v-if="workflows.length === 0" class="mt-3 text-xs text-muted">
              {{ t('persona.form.noWorkflows') }}
            </p>
            <div v-else class="mt-3 grid grid-cols-1 gap-2 sm:grid-cols-2">
              <button
                v-for="workflow in workflows"
                :key="workflow.id"
                type="button"
                :class="[
                  'rounded-[var(--aicss-radius)] border p-3 text-left transition',
                  workflowIds.includes(workflow.id)
                    ? 'border-brand bg-brand-soft'
                    : 'border-border-c bg-surface hover:border-brand-soft',
                ]"
                @click="toggleWorkflow(workflow.id)"
              >
                <span class="block truncate text-sm font-medium">{{ workflow.name }}</span>
                <span class="mt-1 line-clamp-2 block text-[11px] text-muted">{{ workflow.description }}</span>
              </button>
            </div>
          </section>

          <section class="rounded-[var(--aicss-radius)] border border-border-c bg-card p-5">
            <h2 class="text-sm font-semibold">{{ t('persona.form.price') }}</h2>
            <div class="mt-3 flex items-center gap-3">
              <input
                v-model.number="form.price"
                type="number"
                :min="config.min_price_credits"
                :max="config.max_price_credits"
                class="w-28 rounded-[var(--aicss-radius)] border border-border-strong bg-surface px-3 py-2 text-sm outline-hidden focus:border-brand"
              />
              <span class="text-[11px] text-subtle">
                {{
                  t('persona.form.priceHint', {
                    min: config.min_price_credits,
                    max: config.max_price_credits,
                    fee: config.platform_fee_percent,
                  })
                }}
              </span>
            </div>
          </section>
        </div>

        <aside class="space-y-4">
          <section
            v-if="detail"
            class="rounded-[var(--aicss-radius)] border border-border-c bg-card p-4"
          >
            <div class="flex items-center justify-between gap-2">
              <h2 class="text-sm font-semibold">{{ t('persona.revenue.title') }}</h2>
              <AppTag
                v-if="detail.status === 'published'"
                :variant="detail.visibility === 'cold' ? 'warning' : 'success'"
                size="small"
              >
                {{ t(`persona.visibility.${detail.visibility}`) }}
              </AppTag>
            </div>
            <div class="mt-3 grid grid-cols-2 gap-3 text-xs">
              <div class="rounded-[var(--aicss-radius)] bg-surface-2 px-3 py-2">
                <p class="text-subtle">{{ t('persona.revenue.totalCalls') }}</p>
                <p class="mt-1 text-base font-semibold">{{ detail.total_calls }}</p>
              </div>
              <div class="rounded-[var(--aicss-radius)] bg-surface-2 px-3 py-2">
                <p class="text-subtle">{{ t('persona.revenue.totalRevenue') }}</p>
                <p class="mt-1 text-base font-semibold">{{ detail.total_revenue_credits }}</p>
              </div>
            </div>
            <p class="mt-3 text-[11px] text-subtle">
              {{ t('persona.revenue.last30d') }} ·
              {{ t('persona.revenue.last30dCalls', { count: revenue?.last_30d_calls || 0 }) }} ·
              {{ t('persona.revenue.last30dRevenue', { credits: revenue?.last_30d_revenue_credits || 0 }) }}
              · {{ t('persona.revenue.upRatio', { value: Math.round((revenue?.last_30d_rating_up_ratio || 0) * 100) }) }}
            </p>
            <AppButton
              v-if="detail.status === 'published'"
              variant="text"
              status="danger"
              size="mini"
              class="mt-3"
              @click="offlineVisible = true"
            >
              {{ t('persona.actions.offline') }}
            </AppButton>
          </section>

          <section
            v-if="detail && versions.length"
            class="rounded-[var(--aicss-radius)] border border-border-c bg-card p-4"
          >
            <h2 class="text-sm font-semibold">{{ t('persona.versions.title') }}</h2>
            <div class="mt-3 space-y-2">
              <div
                v-for="item in versions"
                :key="item.version"
                class="flex items-center justify-between gap-2 rounded-[var(--aicss-radius)] bg-surface-2 px-3 py-2 text-[11px]"
              >
                <div class="min-w-0">
                  <p class="font-medium">
                    v{{ item.version }} · {{ t(`persona.versions.status.${item.status}`) }}
                  </p>
                  <p class="text-subtle">
                    {{ item.price_credits }} 算力 · {{ item.created_at ? new Date(item.created_at * 1000).toLocaleString() : '' }}
                  </p>
                  <p v-if="item.changelog" class="mt-0.5 text-subtle">{{ item.changelog }}</p>
                </div>
                <AppButton
                  v-if="item.version !== detail.current_version && item.status !== 'draft' && item.status !== 'pending_review'"
                  variant="outline"
                  size="mini"
                  @click="openRollback(item)"
                >
                  {{ t('persona.versions.rollback') }}
                </AppButton>
              </div>
            </div>
          </section>

          <section class="rounded-[var(--aicss-radius)] border border-border-c bg-card p-4">
            <div class="flex items-baseline justify-between gap-2">
              <h2 class="text-sm font-semibold">{{ t('persona.preview.title') }}</h2>
              <span class="text-[11px] text-subtle">{{ t('persona.preview.free') }}</span>
            </div>
            <p class="mt-1 text-[11px] text-muted">{{ t('persona.preview.hint') }}</p>
            <div class="mt-3 max-h-80 space-y-2 overflow-y-auto">
              <p v-if="previewMessages.length === 0" class="text-xs text-subtle">
                {{ t('persona.preview.empty') }}
              </p>
              <div
                v-for="(message, index) in previewMessages"
                :key="`${message.role}-${index}`"
                :class="[
                  'rounded-[var(--aicss-radius)] px-3 py-2 text-xs leading-relaxed',
                  message.role === 'user' ? 'bg-brand-soft text-brand-text' : 'bg-surface-2 text-text-2',
                ]"
              >
                <p class="mb-1 text-[10px] font-medium text-subtle">
                  {{ message.role === 'user' ? t('persona.preview.you') : t('persona.preview.persona') }}
                </p>
                <p class="whitespace-pre-wrap break-words">{{ message.text }}</p>
              </div>
            </div>
            <div class="mt-3 flex items-end gap-2">
              <textarea
                v-model="previewQuestion"
                rows="2"
                :placeholder="t('persona.preview.placeholder')"
                class="min-w-0 flex-1 rounded-[var(--aicss-radius)] border border-border-strong bg-surface px-3 py-2 text-xs outline-hidden focus:border-brand"
                @keydown.enter.exact.prevent="runPreview"
              ></textarea>
              <AppButton
                variant="primary"
                size="small"
                :loading="previewLoading"
                :disabled="isNew"
                @click="runPreview"
              >
                {{ t('persona.preview.send') }}
              </AppButton>
            </div>
            <p v-if="isNew" class="mt-2 text-[11px] text-subtle">
              {{ t('persona.messages.needSaveFirst') }}
            </p>
          </section>
        </aside>
      </div>

      <AppConfirmModal
        :visible="rollbackTarget !== null"
        :title="t('persona.versions.rollbackTitle')"
        :message="t('persona.versions.rollbackMessage', { version: rollbackTarget?.version })"
        :confirm-text="t('persona.versions.rollback')"
        :loading="rollbackLoading"
        @update:visible="(v) => !v && (rollbackTarget = null)"
        @confirm="confirmRollback"
      />
      <AppConfirmModal
        :visible="offlineVisible"
        :title="t('persona.actions.offline')"
        :message="form.name"
        :confirm-text="t('persona.actions.offline')"
        :loading="offlineLoading"
        @update:visible="(v) => !v && (offlineVisible = false)"
        @confirm="confirmOffline"
      />
    </div>
  </AppPageScroll>
</template>
