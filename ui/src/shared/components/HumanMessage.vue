<script setup lang="ts">
import { Message } from '@arco-design/web-vue'
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { copyTextToClipboard } from '@/shared/utils/clipboard'
import { getUserAvatarUrl } from '@/shared/utils/helper'
import { containsSensitiveText, maskSensitiveText } from '@/shared/utils/sensitive-text'
import { privacyEnabled } from '@/shared/stores/privacy'
import PrivacyPinDialog from '@/shared/components/PrivacyPinDialog.vue'
import PlainTextBlock from '@/shared/components/markdown/PlainTextBlock.vue'

// 1.定义自定义组件所需数据
const props = defineProps({
  account: {
    type: Object,
    default: () => {
      return {}
    },
    required: true,
  },
  query: { type: String, default: '', required: true },
  image_urls: { type: Array, default: () => [] },
  invoke_from: { type: String, default: '', required: false },
})
const { t } = useI18n()

const revealed = ref(false)
const showPrivacyDialog = ref(false)
const hasSensitiveContent = computed(
  () => privacyEnabled.value && containsSensitiveText(props.query),
)
const displayQuery = computed(() =>
  hasSensitiveContent.value && !revealed.value ? maskSensitiveText(props.query) : props.query,
)

const handleCopyHumanMessage = async () => {
  const imageUrls = props.image_urls.map((image_url) => String(image_url))
  const humanMessage = [...imageUrls, props.query].filter((item) => item.trim() !== '').join('\n')
  if (!humanMessage) return

  const ok = await copyTextToClipboard(humanMessage)
  if (ok) {
    Message.success(t('chat.messages.humanCopied'))
  } else {
    Message.error(t('chat.messages.copyFailed'))
  }
}
</script>

<template>
  <div class="flex max-w-full min-w-0 justify-end">
    <div class="flex max-w-full min-w-0 items-start gap-2 group">
      <!-- 左侧昵称与消息 -->
      <div class="flex min-w-0 max-w-full flex-col items-end gap-2">
        <!-- 账号昵称（小字 muted，与助手身份行同一密度） -->
        <div class="chat-user-message__identity">
          <a-tag
            v-if="props.invoke_from === 'schedule'"
            size="small"
            color="orange"
            class="!mr-0"
          >
            {{ t('chat.schedules.task') }}
          </a-tag>
          <div class="chat-user-message__name">{{ props.account?.name }}</div>
        </div>
        <!-- 用户消息：中性色气泡（token 化，对齐 ZCode 的克制视觉） -->
        <div class="flex max-w-full min-w-0 flex-col items-end gap-1">
          <div class="chat-user-message__bubble">
            <a-image v-for="(image_url, idx) in props.image_urls" :key="idx" :src="String(image_url)" />
            <!-- 用户输入不是 Markdown：原样保留换行/缩进，禁止把 `#`、`*`、代码围栏解析成格式 -->
            <PlainTextBlock :content="displayQuery" class="chat-user-message__text" />
          </div>
          <button
            v-if="hasSensitiveContent && !revealed"
            type="button"
            class="chat-user-message__reveal"
            @click="showPrivacyDialog = true"
          >
            {{ t('chat.messages.revealSensitive') }}
          </button>
          <div class="flex items-center justify-end pr-1">
            <icon-copy
              class="text-subtle cursor-pointer hover:text-muted opacity-0 group-hover:opacity-100 transition-opacity pointer-events-none group-hover:pointer-events-auto"
              @click="handleCopyHumanMessage"
            />
          </div>
        </div>
      </div>
      <!-- 右侧头像 -->
      <a-avatar :size="28" shape="circle" class="shrink-0" :image-url="getUserAvatarUrl(props.account?.avatar, props.account?.name)" />
    </div>
    <PrivacyPinDialog
      v-model:visible="showPrivacyDialog"
      scope="secret_reveal"
      @unlocked="revealed = true"
    />
  </div>
</template>

<style scoped>
.chat-user-message__identity {
  display: flex;
  align-items: center;
  gap: 8px;
}

.chat-user-message__name {
  color: var(--aicss-muted);
  font-size: 12px;
  font-weight: 600;
  line-height: 16px;
  text-align: right;
}

/* 用户消息气泡：中性次级底色 + 1px 描边，无渐变/玻璃/重阴影（对齐 ZCode） */
.chat-user-message__bubble {
  width: fit-content;
  max-width: min(600px, 100%);
  min-width: 0;
  padding: 10px 14px;
  border: 1px solid var(--aicss-border);
  border-radius: var(--aicss-radius-sm, 8px);
  background: var(--aicss-surface-2);
  color: var(--aicss-text);
  font-size: 14px;
  line-height: 1.66;
  overflow-wrap: anywhere;
  word-break: break-word;
}
.chat-user-message__reveal {
  border: 0;
  background: transparent;
  color: var(--aicss-accent-text);
  font-size: 11px;
  cursor: pointer;
  padding: 0;
}
</style>
