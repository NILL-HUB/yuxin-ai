<script setup lang="ts">
/**
 * 任务完成后评价卡片：1-5 星 + 可选文字评价。
 *
 * 任意分数都能提交；3 星是中评（后端只记录，不改变任务终态）。
 * 已评价后展示结果，点击星星可修改（同一用户改评覆盖）。
 */
import { computed, ref } from 'vue'
import { Message } from '@arco-design/web-vue'
import { useI18n } from 'vue-i18n'
import AppButton from '@/shared/components/AppButton.vue'
import { submitMessageFeedback } from '@/shared/services/conversation'

const props = withDefaults(
  defineProps<{
    conversationId: string
    messageId: string
    initialScore?: number | null
    initialComment?: string
  }>(),
  { initialScore: null, initialComment: '' },
)

const emit = defineEmits<{
  (e: 'submitted', payload: { score: number; comment: string }): void
}>()

const { t } = useI18n()
const stars = [1, 2, 3, 4, 5]
const score = ref<number>(props.initialScore ?? 0)
const comment = ref<string>(props.initialComment || '')
const submitting = ref(false)
const submitted = ref(props.initialScore != null)
const savedScore = ref<number>(props.initialScore ?? 0)
// 默认收起为一行（标题 + 星级），点星后再展开评价输入，避免每条历史消息都占一大块
const expanded = ref(false)

const displayedScore = computed(() => (submitted.value ? savedScore.value : score.value))
const canSubmit = computed(() => score.value >= 1 && score.value <= 5 && !submitting.value)

const pickScore = (value: number) => {
  score.value = value
  expanded.value = true
}

const submit = async () => {
  if (!canSubmit.value) return
  submitting.value = true
  try {
    await submitMessageFeedback(props.conversationId, props.messageId, {
      score: score.value,
      comment: comment.value,
    })
    savedScore.value = score.value
    submitted.value = true
    expanded.value = false
    emit('submitted', { score: score.value, comment: comment.value })
    Message.success(t('chat.messages.ratingThanks'))
  } catch {
    Message.error(t('chat.messages.ratingFailed'))
  } finally {
    submitting.value = false
  }
}
</script>

<template>
  <div
    class="mt-2 flex flex-col gap-2 rounded-xl border border-border-c bg-surface p-3 shadow-sm"
  >
    <div class="flex flex-wrap items-center gap-2">
      <span class="text-xs font-medium text-muted">{{ t('chat.messages.ratingTitle') }}</span>
      <button
        v-for="star in stars"
        :key="star"
        type="button"
        class="text-lg leading-none transition-transform hover:scale-110"
        :class="star <= displayedScore ? 'text-brand-text' : 'text-subtle'"
        :title="t('chat.messages.ratingStar', { star })"
        :aria-label="t('chat.messages.ratingStar', { star })"
        @click="pickScore(star)"
      >
        {{ star <= displayedScore ? '★' : '☆' }}
      </button>
      <span v-if="submitted" class="text-[11px] text-subtle">
        {{ t('chat.messages.ratingSubmitted', { score: savedScore }) }}
      </span>
      <button
        v-if="submitted && !expanded"
        type="button"
        class="text-[11px] text-subtle underline-offset-2 hover:text-muted hover:underline"
        @click="expanded = true"
      >
        {{ t('chat.messages.ratingUpdate') }}
      </button>
    </div>

    <p
      v-if="submitted && !expanded && comment"
      class="line-clamp-2 text-[11px] leading-5 text-subtle"
    >
      {{ comment }}
    </p>

    <template v-if="expanded">
      <textarea
        v-model="comment"
        rows="2"
        maxlength="500"
        class="w-full resize-none rounded-lg border border-border-c bg-surface-2 px-2.5 py-2 text-xs text-text placeholder:text-subtle focus:outline-none"
        :placeholder="t('chat.messages.ratingCommentPlaceholder')"
      />
      <div class="flex items-center justify-between gap-2">
        <span class="text-[11px] text-subtle">{{ t('chat.messages.ratingHint') }}</span>
        <AppButton
          variant="primary"
          size="small"
          :disabled="!canSubmit"
          :loading="submitting"
          @click="submit"
        >
          {{ t('chat.messages.ratingSubmit') }}
        </AppButton>
      </div>
    </template>
  </div>
</template>
