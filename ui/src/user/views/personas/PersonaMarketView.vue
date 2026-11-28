<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { Message } from '@arco-design/web-vue'
import { useI18n } from 'vue-i18n'
import { useRoute, useRouter } from 'vue-router'
import AppButton from '@/shared/components/AppButton.vue'
import AppTag from '@/shared/components/AppTag.vue'
import AppPageScroll from '@/shared/components/AppPageScroll.vue'
import {
  chatWithPersona,
  listPersonaMarket,
  ratePersona,
} from '@/shared/services/persona'
import type { PersonaSummary } from '@/shared/models/persona'
import { getErrorMessage } from '@/shared/utils/error'

const { t } = useI18n()
const router = useRouter()
const route = useRoute()

const loading = ref(false)
const search = ref('')
const personas = ref<PersonaSummary[]>([])
const active = ref<PersonaSummary | null>(null)
const question = ref('')
const sending = ref(false)
const messages = ref<Array<{ role: 'user' | 'assistant'; text: string }>>([])
const lastCallId = ref('')
const lastCharged = ref(0)
const ratingLoading = ref(false)
const rated = ref(false)

const firstChar = (name: string) => (name || '?').trim().charAt(0).toUpperCase()

const priceLabel = (item: PersonaSummary) =>
  item.price_credits > 0
    ? t('persona.price', { price: item.price_credits })
    : t('persona.free')

const load = async () => {
  loading.value = true
  try {
    const resp = await listPersonaMarket(search.value.trim(), 50)
    personas.value = resp.data?.list || []
    const targetId = String(route.query.persona_id || '').trim()
    if (targetId) {
      const matched = personas.value.find((item) => item.id === targetId)
      if (matched) openPersona(matched)
    }
  } catch (error) {
    Message.error(getErrorMessage(error, t('persona.messages.loadFailed')))
  } finally {
    loading.value = false
  }
}

const openPersona = (item: PersonaSummary) => {
  active.value = item
  messages.value = []
  lastCallId.value = ''
  lastCharged.value = 0
  rated.value = false
  question.value = ''
}

const closePersona = () => {
  active.value = null
  messages.value = []
  lastCallId.value = ''
}

const send = async () => {
  if (!active.value || !question.value.trim() || sending.value) return
  const text = question.value.trim()
  question.value = ''
  messages.value.push({ role: 'user', text })
  sending.value = true
  try {
    const resp = await chatWithPersona(active.value.id, text)
    const result = resp.data
    messages.value.push({ role: 'assistant', text: result?.answer || '' })
    lastCallId.value = result?.call_id || ''
    lastCharged.value = Number(result?.credits_charged || 0)
    rated.value = false
  } catch (error) {
    Message.error(getErrorMessage(error, t('persona.messages.chatFailed')))
  } finally {
    sending.value = false
  }
}

const rate = async (value: number) => {
  if (!active.value || !lastCallId.value || ratingLoading.value) return
  ratingLoading.value = true
  try {
    await ratePersona(active.value.id, lastCallId.value, value)
    rated.value = true
    Message.success(t('persona.market.rated'))
  } catch (error) {
    Message.error(getErrorMessage(error, t('persona.messages.rateFailed')))
  } finally {
    ratingLoading.value = false
  }
}

const activeMessages = computed(() => messages.value)

onMounted(load)
</script>

<template>
  <AppPageScroll padding="none">
    <div class="mx-auto w-full max-w-6xl px-4 py-8 sm:px-6 lg:px-10 lg:py-10">
      <header class="flex flex-col gap-4 sm:flex-row sm:items-end sm:justify-between">
        <div class="min-w-0">
          <button
            type="button"
            class="text-xs text-muted hover:text-text"
            @click="router.push('/personas')"
          >
            ← {{ t('persona.backToMine') }}
          </button>
          <h1 class="mt-2 text-3xl font-semibold sm:text-4xl">{{ t('persona.market.title') }}</h1>
          <p class="mt-3 max-w-2xl text-[15px] leading-relaxed text-muted">
            {{ t('persona.market.description') }}
          </p>
        </div>
        <div class="relative w-full shrink-0 sm:w-72">
          <icon-search class="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-muted" />
          <input
            v-model="search"
            type="search"
            :placeholder="t('persona.market.searchPlaceholder')"
            class="w-full rounded-[var(--aicss-radius)] border border-border-strong bg-card py-2.5 pl-10 pr-3 text-sm outline-hidden focus:border-brand"
            @keydown.enter="load"
          />
        </div>
      </header>

      <div v-if="loading" class="mt-8 grid grid-cols-1 gap-4 md:grid-cols-2 lg:grid-cols-3">
        <div
          v-for="i in 6"
          :key="`skeleton-${i}`"
          class="h-40 animate-pulse rounded-[var(--aicss-radius)] border border-border-c bg-card"
        ></div>
      </div>

      <div
        v-else-if="personas.length === 0"
        class="mt-8 rounded-[var(--aicss-radius)] border-2 border-dashed border-brand-soft bg-surface-2/40 px-6 py-14 text-center"
      >
        <p class="text-sm font-medium">{{ t('persona.market.empty') }}</p>
      </div>

      <div v-else class="mt-8 grid grid-cols-1 gap-4 md:grid-cols-2 lg:grid-cols-3">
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
                <h2 class="truncate text-base font-semibold">{{ item.name }}</h2>
                <AppTag v-if="item.visibility === 'cold'" variant="warning" size="small">
                  {{ t('persona.visibility.cold') }}
                </AppTag>
              </div>
              <p class="mt-1 text-[11px] text-subtle">
                {{ t('persona.market.creator', { name: item.creator_name || '—' }) }}
              </p>
            </div>
          </div>
          <p class="mt-3 line-clamp-3 text-xs leading-relaxed text-muted">{{ item.description }}</p>
          <div class="mt-3 flex flex-wrap items-center gap-x-3 gap-y-1 text-[11px] text-subtle">
            <span class="font-medium text-brand-text">{{ priceLabel(item) }}</span>
            <span>{{ t('persona.calls', { count: item.total_calls }) }}</span>
            <span>{{ t('persona.quality', { score: item.quality_score.toFixed(1) }) }}</span>
          </div>
          <div class="mt-auto pt-4">
            <AppButton variant="primary" size="small" class="w-full" @click="openPersona(item)">
              {{ t('persona.market.use') }}
            </AppButton>
          </div>
        </article>
      </div>

      <div
        v-if="active"
        class="mt-8 rounded-[var(--aicss-radius)] border border-border-c bg-card p-5 shadow-[var(--aicss-shadow-card)]"
      >
        <div class="flex items-start justify-between gap-3">
          <div class="min-w-0">
            <h2 class="text-lg font-semibold">{{ active.name }}</h2>
            <p class="mt-1 text-xs text-muted">
              {{ priceLabel(active) }} · {{ t('persona.market.hint') }}
            </p>
          </div>
          <AppButton variant="text" size="mini" @click="closePersona">
            {{ t('persona.actions.back') }}
          </AppButton>
        </div>

        <div class="mt-4 max-h-96 space-y-2 overflow-y-auto">
          <p v-if="activeMessages.length === 0" class="text-xs text-subtle">
            {{ t('persona.market.placeholder') }}
          </p>
          <div
            v-for="(message, index) in activeMessages"
            :key="`${message.role}-${index}`"
            :class="[
              'rounded-[var(--aicss-radius)] px-3 py-2 text-sm leading-relaxed',
              message.role === 'user' ? 'bg-brand-soft text-brand-text' : 'bg-surface-2 text-text-2',
            ]"
          >
            <p class="whitespace-pre-wrap break-words">{{ message.text }}</p>
          </div>
        </div>

        <div v-if="lastCallId" class="mt-3 flex flex-wrap items-center gap-3 text-[11px] text-subtle">
          <span>
            {{
              lastCharged > 0
                ? t('persona.market.charged', { credits: lastCharged })
                : t('persona.market.freeCall')
            }}
          </span>
          <template v-if="!rated">
            <span>{{ t('persona.market.rateTip') }}</span>
            <AppButton variant="text" size="mini" :loading="ratingLoading" @click="rate(1)">
              👍 {{ t('persona.actions.rateUp') }}
            </AppButton>
            <AppButton variant="text" size="mini" :loading="ratingLoading" @click="rate(-1)">
              👎 {{ t('persona.actions.rateDown') }}
            </AppButton>
          </template>
        </div>

        <div class="mt-4 flex items-end gap-2">
          <textarea
            v-model="question"
            rows="2"
            :placeholder="t('persona.market.placeholder')"
            class="min-w-0 flex-1 rounded-[var(--aicss-radius)] border border-border-strong bg-surface px-3 py-2 text-sm outline-hidden focus:border-brand"
            @keydown.enter.exact.prevent="send"
          ></textarea>
          <AppButton
            variant="primary"
            :loading="sending"
            :disabled="!question.trim()"
            @click="send"
          >
            {{ t('persona.market.send') }}
          </AppButton>
        </div>
      </div>
    </div>
  </AppPageScroll>
</template>
