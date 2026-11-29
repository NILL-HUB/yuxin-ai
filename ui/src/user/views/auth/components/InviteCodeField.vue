<script setup lang="ts">
/**
 * 邀请码输入（注册三种方式共用：账号密码 / 邮箱验证码 / 手机号）。
 *
 * 为什么抽成组件：此前「扫一扫」只挂在账号密码注册上，邮箱/手机号注册没有；
 * 面对面扫码注册的核心价值就是免手填，必须三种方式都能扫。
 *
 * 行为：
 * - 未锁定时右侧显示「扫一扫」，识别成功回填并锁定；
 * - 已锁定（分享链接预填 / 扫码成功）时输入框禁用并展示邀请人提示。
 */
import { ref } from 'vue'
import { Message } from '@arco-design/web-vue'
import { useI18n } from 'vue-i18n'
import { nextTick } from 'vue'

import { parseInviteCode, startQrScan } from '@/shared/utils/invite-qr-scan'
import { isNativeApp, scanQrNative } from '@/shared/utils/native-bridge'

const props = withDefaults(
  defineProps<{
    modelValue: string
    locked?: boolean
    placeholder: string
    /** 锁定后的说明（如「已为你预填邀请码…」）；为空只禁用输入 */
    lockedHint?: string
    /** 邀请人名称（有则追加展示） */
    inviterName?: string
    loading?: boolean
    /** 扫码/回填成功后的回调（宿主用于查询邀请人信息） */
    onCode?: (code: string) => void
  }>(),
  { locked: false, lockedHint: '', inviterName: '', loading: false },
)

const emit = defineEmits<{
  (event: 'update:modelValue', value: string): void
  (event: 'locked', value: string): void
}>()

const { t } = useI18n()

const scannerVisible = ref(false)
const scannerVideo = ref<HTMLVideoElement | null>(null)
let scannerController: { stop: () => void } | null = null

const closeScanner = () => {
  scannerController?.stop()
  scannerController = null
  scannerVisible.value = false
}

const applyCode = (raw: string) => {
  const parsed = parseInviteCode(raw)
  if (!parsed) {
    Message.error(t('login.scanInviteInvalid'))
    return
  }
  closeScanner()
  emit('update:modelValue', parsed.code)
  emit('locked', parsed.code)
  props.onCode?.(parsed.code)
  Message.success(t('login.inviteCodeLockedHint'))
}

const openScanner = async () => {
  // App 内优先原生 MLKit（WebView 相机在低版本/非 https 下会失败）
  if (isNativeApp()) {
    const scanned = await scanQrNative()
    if (scanned) {
      applyCode(scanned)
      return
    }
  }
  scannerVisible.value = true
  await nextTick()
  const video = scannerVideo.value
  if (!video) return
  scannerController = await startQrScan({
    video,
    onResult: applyCode,
    onError: (code) => {
      closeScanner()
      const key =
        code === 'camera_denied'
          ? 'login.scanInviteDenied'
          : code === 'camera_missing'
            ? 'login.scanInviteMissing'
            : 'login.scanInviteFailed'
      Message.error(t(key))
    },
  })
}
</script>

<template>
  <a-form-item hide-label class="login-input !mb-4">
    <div class="invite-input-row">
      <a-input
        :model-value="modelValue"
        size="large"
        :disabled="locked"
        :placeholder="placeholder"
        data-test="register-invite-input"
        @update:model-value="(value: string) => emit('update:modelValue', value)"
      />
      <a-button
        v-if="!locked"
        size="large"
        class="invite-scan-btn"
        data-test="register-invite-scan"
        @click="openScanner"
      >
        <template #icon><icon-qrcode /></template>
        {{ t('login.scanInvite') }}
      </a-button>
    </div>
    <div v-if="locked && (lockedHint || inviterName || loading)" class="mt-1 text-xs text-brand-text">
      <span v-if="loading">{{ t('common.loading') }}</span>
      <template v-else>
        <span v-if="lockedHint">{{ lockedHint }}</span>
        <span v-if="inviterName"> · {{ t('login.inviterName', { name: inviterName }) }}</span>
      </template>
    </div>

    <!-- 摄像头弹层：三种注册方式共用同一套 UI -->
    <div
      v-if="scannerVisible"
      class="invite-scanner"
      data-test="invite-scanner"
      role="dialog"
      aria-modal="true"
    >
      <div class="invite-scanner__panel">
        <p class="invite-scanner__title">{{ t('login.scanInviteTitle') }}</p>
        <p class="invite-scanner__hint">{{ t('login.scanInviteHint') }}</p>
        <div class="invite-scanner__viewport">
          <video ref="scannerVideo" class="invite-scanner__video" muted playsinline />
          <span class="invite-scanner__frame" />
        </div>
        <a-button long size="large" @click="closeScanner">
          {{ t('login.scanInviteClose') }}
        </a-button>
      </div>
    </div>
  </a-form-item>
</template>

<style scoped>
.invite-input-row {
  display: flex;
  gap: 8px;
  align-items: stretch;
}

.invite-input-row > :first-child {
  flex: 1;
  min-width: 0;
}

.invite-scan-btn {
  flex: 0 0 auto;
}

.invite-scanner {
  position: fixed;
  inset: 0;
  z-index: 2000;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 20px;
  background: rgb(0 0 0 / 70%);
}

.invite-scanner__panel {
  width: 100%;
  max-width: 360px;
  padding: 16px;
  border-radius: var(--aicss-radius);
  background: var(--aicss-surface);
  color: var(--aicss-text);
  text-align: center;
}

.invite-scanner__title {
  margin: 0 0 4px;
  font-size: 15px;
  font-weight: 600;
}

.invite-scanner__hint {
  margin: 0 0 12px;
  font-size: 12px;
  line-height: 1.5;
  color: var(--aicss-muted);
}

.invite-scanner__viewport {
  position: relative;
  margin-bottom: 12px;
  border-radius: var(--aicss-radius-sm, 8px);
  overflow: hidden;
  background: #000;
  aspect-ratio: 1;
}

.invite-scanner__video {
  width: 100%;
  height: 100%;
  object-fit: cover;
}

.invite-scanner__frame {
  position: absolute;
  inset: 18%;
  border: 2px solid var(--aicss-accent);
  border-radius: 8px;
  pointer-events: none;
}
</style>
