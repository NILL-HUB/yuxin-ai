<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { Message } from '@arco-design/web-vue'
import { useI18n } from 'vue-i18n'
import { useRouter } from 'vue-router'
import AppButton from '@/shared/components/AppButton.vue'
import AppPageScroll from '@/shared/components/AppPageScroll.vue'
import { guidePersona } from '@/shared/services/persona'
import { getErrorMessage } from '@/shared/utils/error'

const { t } = useI18n()
const router = useRouter()

type MessageItem = { role: 'user' | 'assistant'; content: string }

const questions = computed(() => [
  t('persona.guide.q1'),
  t('persona.guide.q2'),
  t('persona.guide.q3'),
  t('persona.guide.q4'),
])
const messages = ref<MessageItem[]>([])
const step = ref(0)
const answer = ref('')
const generating = ref(false)
const failed = ref(false)

const finish = computed(() => step.value >= questions.value.length)
const currentQuestion = computed(() => questions.value[step.value] || '')

onMounted(() => {
  messages.value.push({ role: 'assistant', content: questions.value[0] })
})

const generate = async () => {
  if (generating.value) return
  generating.value = true
  failed.value = false
  try {
    const resp = await guidePersona(messages.value)
    const created = resp.data
    if (created?.id) {
      await router.replace(`/personas/${created.id}`)
    }
  } catch (error) {
    failed.value = true
    Message.error(getErrorMessage(error, t('persona.guide.failed')))
  } finally {
    generating.value = false
  }
}

const submit = async () => {
  if (!answer.value.trim() || generating.value) return
  const text = answer.value.trim()
  answer.value = ''
  messages.value.push({ role: 'user', content: text })
  step.value += 1
  failed.value = false
  if (step.value < questions.value.length) {
    messages.value.push({ role: 'assistant', content: questions.value[step.value] })
    return
  }
  await generate()
}
</script>

<template>
  <AppPageScroll padding="none">
    <div class="mx-auto w-full max-w-3xl px-4 py-8 sm:px-6 lg:py-10">
      <header class="flex items-start justify-between gap-3">
        <div>
          <button type="button" class="text-xs text-muted hover:text-text" @click="router.push('/personas')">
            ← {{ t('persona.backToMine') }}
          </button>
          <h1 class="mt-2 text-2xl font-semibold sm:text-3xl">{{ t('persona.guide.title') }}</h1>
          <p class="mt-2 text-sm leading-relaxed text-muted">{{ t('persona.guide.description') }}</p>
        </div>
        <AppButton variant="outline" size="small" @click="router.push('/personas/new')">
          {{ t('persona.create') }}
        </AppButton>
      </header>

      <div class="mt-6 space-y-3">
        <div
          v-for="(message, index) in messages"
          :key="`${message.role}-${index}`"
          :class="[
            'rounded-[var(--aicss-radius)] px-4 py-3 text-sm leading-relaxed',
            message.role === 'user'
              ? 'ml-10 bg-brand-soft text-brand-text'
              : 'mr-10 bg-card text-text-2 shadow-[var(--aicss-shadow-card)]',
          ]"
        >
          <p class="mb-1 text-[10px] font-medium text-subtle">
            {{ message.role === 'user' ? t('persona.guide.you') : t('persona.guide.mentor') }}
          </p>
          <p class="whitespace-pre-wrap break-words">{{ message.content }}</p>
        </div>
      </div>

      <div v-if="!finish" class="mt-5 rounded-[var(--aicss-radius)] border border-border-c bg-card p-4">
        <p class="text-xs font-medium text-muted">{{ currentQuestion }}</p>
        <textarea
          v-model="answer"
          rows="4"
          :placeholder="t('persona.guide.placeholder')"
          class="mt-2 w-full rounded-[var(--aicss-radius)] border border-border-strong bg-surface px-3 py-2 text-sm outline-hidden focus:border-brand"
          @keydown.enter.exact.prevent="submit"
        ></textarea>
        <div class="mt-3 flex items-center justify-between gap-3">
          <span class="text-[11px] text-subtle">
            {{ t('persona.guide.progress', { current: step + 1, total: questions.length }) }}
          </span>
          <AppButton variant="primary" :disabled="!answer.trim()" @click="submit">
            {{ step + 1 === questions.length ? t('persona.guide.generate') : t('persona.guide.next') }}
          </AppButton>
        </div>
      </div>

      <div v-else class="mt-5 rounded-[var(--aicss-radius)] border border-border-c bg-card p-5 text-center">
        <p class="text-sm font-medium">
          {{ generating ? t('persona.guide.generating') : t('persona.guide.ready') }}
        </p>
        <p v-if="failed" class="mt-2 text-xs text-red-700">{{ t('persona.guide.retryHint') }}</p>
        <AppButton v-if="failed" variant="primary" class="mt-3" :loading="generating" @click="generate">
          {{ t('persona.guide.retry') }}
        </AppButton>
      </div>
    </div>
  </AppPageScroll>
</template>
