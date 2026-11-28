<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { Message } from '@arco-design/web-vue'
import { useI18n } from 'vue-i18n'
import { useRoute, useRouter } from 'vue-router'
import AppButton from '@/shared/components/AppButton.vue'
import AppTag from '@/shared/components/AppTag.vue'
import AppPageScroll from '@/shared/components/AppPageScroll.vue'
import AppConfirmModal from '@/shared/components/AppConfirmModal.vue'
import {
  listMyPersonas,
  listPersonaSkills,
  submitPersona,
  offlinePersona,
} from '@/shared/services/persona'
import type { PersonaSkill, PersonaSummary } from '@/shared/models/persona'
import { getErrorMessage } from '@/shared/utils/error'

const { t } = useI18n()
const router = useRouter()
const route = useRoute()

const loading = ref(false)
const personas = ref<PersonaSummary[]>([])
const skills = ref<PersonaSkill[]>([])
const creatingSkillId = ref('')
const offlineTarget = ref<PersonaSummary | null>(null)
const offlineLoading = ref(false)
const submittingId = ref('')

const statusVariant = (status: PersonaSummary['status']) => {
  switch (status) {
    case 'published':
      return 'success'
    case 'pending_review':
      return 'warning'
    case 'rejected':
      return 'danger'
    default:
      return 'neutral'
  }
}

const statusLabel = (status: PersonaSummary['status']) => t(`persona.status.${status}`)

const firstChar = (name: string) => (name || '?').trim().charAt(0).toUpperCase()

const priceLabel = (item: PersonaSummary) =>
  item.price_credits > 0
    ? t('persona.price', { price: item.price_credits })
    : t('persona.free')

const canSubmit = (item: PersonaSummary) =>
  item.status === 'draft' || item.status === 'rejected'

const load = async () => {
  loading.value = true
  try {
    const [personaResp, skillResp] = await Promise.all([
      listMyPersonas(),
      listPersonaSkills().catch(() => ({ data: { list: [] } })),
    ])
    personas.value = personaResp.data?.list || []
    skills.value = skillResp.data?.list || []
    const openAppId = String(route.query.open_app_id || '').trim()
    if (openAppId) {
      const matched = personas.value.find((item) => item.app_id === openAppId)
      if (matched) {
        await router.replace(`/personas/${matched.id}`)
      }
    }
  } catch (error) {
    Message.error(getErrorMessage(error, t('persona.messages.loadFailed')))
  } finally {
    loading.value = false
  }
}

const goCreate = () => router.push('/personas/new')
const goGuide = () => router.push('/personas/guide')
const goMarket = () => router.push('/personas/market')
const goEdit = (item: PersonaSummary) => router.push(`/personas/${item.id}`)

const createFromSkill = async (skill: PersonaSkill) => {
  if (creatingSkillId.value) return
  creatingSkillId.value = skill.skill_id
  try {
    const { createPersona } = await import('@/shared/services/persona')
    const resp = await createPersona({
      name: skill.name,
      description: skill.description,
      methodology: {
        goal: skill.description || skill.name,
        scenarios: skill.description ? [skill.description] : [],
        not_scenarios: [],
        steps: [],
        rules: [],
        inputs: '',
        outputs: '',
        examples: [],
      },
      capability_keys: skill.suggested_capability_keys,
      knowledge_base_ids: [],
      price_credits: 1,
      source_skill_id: skill.skill_id,
    })
    const created = resp.data
    if (created?.id) {
      await router.push(`/personas/${created.id}`)
    }
  } catch (error) {
    Message.error(getErrorMessage(error, t('persona.messages.createFailed')))
  } finally {
    creatingSkillId.value = ''
  }
}

const submit = async (item: PersonaSummary) => {
  if (submittingId.value) return
  submittingId.value = item.id
  try {
    await submitPersona(item.id)
    Message.success(t('persona.messages.submitSuccess'))
    await load()
  } catch (error) {
    Message.error(getErrorMessage(error, t('persona.messages.submitFailed')))
  } finally {
    submittingId.value = ''
  }
}

const openOffline = (item: PersonaSummary) => {
  offlineTarget.value = item
}

const confirmOffline = async () => {
  if (!offlineTarget.value) return
  offlineLoading.value = true
  try {
    await offlinePersona(offlineTarget.value.id)
    Message.success(t('persona.messages.offlineSuccess'))
    offlineTarget.value = null
    await load()
  } catch (error) {
    Message.error(getErrorMessage(error, t('persona.messages.offlineFailed')))
  } finally {
    offlineLoading.value = false
  }
}

onMounted(load)
</script>

<template>
  <AppPageScroll padding="none">
    <div class="mx-auto w-full max-w-6xl px-4 py-8 sm:px-6 lg:px-10 lg:py-10">
      <header class="flex flex-col gap-5 sm:flex-row sm:items-end sm:justify-between">
        <div class="min-w-0">
          <p class="text-xs font-medium uppercase tracking-widest text-brand">Persona</p>
          <h1 class="mt-2 text-3xl font-semibold sm:text-4xl">{{ t('persona.title') }}</h1>
          <p class="mt-3 max-w-2xl text-[15px] leading-relaxed text-muted">
            {{ t('persona.description') }}
          </p>
        </div>
        <div class="flex shrink-0 items-center gap-2">
          <AppButton variant="outline" @click="goMarket">{{ t('persona.marketLabel') }}</AppButton>
          <AppButton variant="outline" @click="goGuide">{{ t('persona.guide.title') }}</AppButton>
          <AppButton variant="primary" @click="goCreate">{{ t('persona.create') }}</AppButton>
        </div>
      </header>

      <section v-if="skills.length" class="mt-8">
        <div class="flex items-baseline justify-between gap-3">
          <h2 class="text-lg font-semibold">{{ t('persona.skillsTitle') }}</h2>
          <p class="text-xs text-muted">{{ t('persona.skillsHint') }}</p>
        </div>
        <div class="mt-3 grid grid-cols-1 gap-3 md:grid-cols-2">
          <div
            v-for="skill in skills"
            :key="skill.skill_id"
            class="rounded-[var(--aicss-radius)] border border-border-c bg-card p-4"
          >
            <div class="flex items-start justify-between gap-3">
              <div class="min-w-0">
                <p class="truncate text-sm font-medium">{{ skill.name }}</p>
                <p class="mt-1 line-clamp-2 text-xs text-muted">
                  {{ skill.description || t('persona.skillsTitle') }}
                </p>
                <p class="mt-2 text-[11px] text-subtle">
                  {{ t('persona.skillUseCount', { count: skill.use_count }) }} ·
                  {{ t('persona.skillMaturity', { value: skill.maturity.toFixed(2) }) }}
                </p>
              </div>
              <AppButton
                variant="outline"
                size="mini"
                :loading="creatingSkillId === skill.skill_id"
                @click="createFromSkill(skill)"
              >
                {{ t('persona.createFromSkill') }}
              </AppButton>
            </div>
          </div>
        </div>
      </section>

      <section class="mt-10">
        <div class="flex items-baseline justify-between gap-3">
          <h2 class="text-lg font-semibold">{{ t('persona.myList') }}</h2>
          <span class="text-xs text-muted">{{ t('persona.count', { count: personas.length }) }}</span>
        </div>

        <div v-if="loading" class="mt-4 grid grid-cols-1 gap-4 md:grid-cols-2">
          <div
            v-for="i in 4"
            :key="`skeleton-${i}`"
            class="h-36 animate-pulse rounded-[var(--aicss-radius)] border border-border-c bg-card"
          ></div>
        </div>

        <div v-else-if="personas.length === 0" class="mt-4 rounded-[var(--aicss-radius)] border-2 border-dashed border-brand-soft bg-surface-2/40 px-6 py-14 text-center">
          <p class="text-sm font-medium">{{ t('persona.emptyTitle') }}</p>
          <p class="mt-2 text-xs text-muted">{{ t('persona.emptyHint') }}</p>
          <div class="mt-4 flex justify-center gap-2">
            <AppButton variant="primary" @click="goCreate">{{ t('persona.create') }}</AppButton>
            <AppButton variant="outline" @click="goMarket">{{ t('persona.marketLabel') }}</AppButton>
          </div>
        </div>

        <div v-else class="mt-4 grid grid-cols-1 gap-4 md:grid-cols-2">
          <article
            v-for="item in personas"
            :key="item.id"
            class="flex flex-col rounded-[var(--aicss-radius)] border border-border-c bg-card p-5 shadow-[var(--aicss-shadow-card)]"
          >
            <div class="flex items-start gap-3">
              <div class="flex h-11 w-11 shrink-0 items-center justify-center overflow-hidden rounded-[var(--aicss-radius)] bg-brand-soft text-base font-semibold text-brand-text">
                <img v-if="item.icon" :src="item.icon" :alt="item.name" class="h-full w-full object-cover" />
                <span v-else>{{ firstChar(item.name) }}</span>
              </div>
              <div class="min-w-0 flex-1">
                <div class="flex items-center gap-2">
                  <h3 class="truncate text-base font-semibold">{{ item.name }}</h3>
                  <AppTag :variant="statusVariant(item.status)" size="small">
                    {{ statusLabel(item.status) }}
                  </AppTag>
                </div>
                <p class="mt-1 line-clamp-2 text-xs text-muted">{{ item.description }}</p>
              </div>
            </div>

            <div class="mt-4 flex flex-wrap items-center gap-x-4 gap-y-1 text-[11px] text-subtle">
              <span>{{ priceLabel(item) }}</span>
              <span>{{ t('persona.calls', { count: item.total_calls }) }}</span>
              <span>{{ t('persona.revenueLabel', { credits: item.total_revenue_credits }) }}</span>
              <span>{{ t('persona.quality', { score: item.quality_score.toFixed(1) }) }}</span>
            </div>

            <p v-if="item.review_note && item.status === 'rejected'" class="mt-2 text-[11px] text-danger">
              {{ t('persona.reviewNote', { note: item.review_note }) }}
            </p>

            <div class="mt-auto flex flex-wrap items-center gap-2 pt-4">
              <AppButton variant="outline" size="mini" @click="goEdit(item)">
                {{ t('persona.actions.edit') }}
              </AppButton>
              <AppButton
                v-if="canSubmit(item)"
                variant="primary"
                size="mini"
                :loading="submittingId === item.id"
                @click="submit(item)"
              >
                {{ t('persona.actions.submit') }}
              </AppButton>
              <AppButton
                v-if="item.status === 'published'"
                variant="text"
                status="danger"
                size="mini"
                @click="openOffline(item)"
              >
                {{ t('persona.actions.offline') }}
              </AppButton>
            </div>
          </article>
        </div>
      </section>

      <AppConfirmModal
        :visible="offlineTarget !== null"
        :title="t('persona.actions.offline')"
        :message="offlineTarget?.name"
        :confirm-text="t('persona.actions.offline')"
        :loading="offlineLoading"
        @update:visible="(v) => !v && (offlineTarget = null)"
        @confirm="confirmOffline"
      />
    </div>
  </AppPageScroll>
</template>
