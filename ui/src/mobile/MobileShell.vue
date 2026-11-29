<template>
  <div class="m-shell">
    <main class="m-shell__content">
      <router-view />
    </main>
  </div>
</template>

<script setup lang="ts">
/**
 * 移动端布局壳（2026-11-17 收敛）：
 * - 不再有底部标签 / 抽屉两套导航：首屏是唯一入口，二级页统一返回；
 * - 本壳只负责高度与滚动容器，以及首次进入跳引导。
 */
import { onMounted } from 'vue'
import { Modal } from '@arco-design/web-vue'
import { useI18n } from 'vue-i18n'
import { useRouter } from 'vue-router'
import { useMobileShell } from './use-mobile-shell'
import { checkAppUpdate, formatBytes, openUpdateUrl } from '@/shared/utils/app-update'

const router = useRouter()
const { t } = useI18n()
const { onboarded } = useMobileShell()

/**
 * App 内检查更新：只有安装包需要更新（Web 永远是最新构建）。
 * admin 可单独关停（`app_update_enabled`），关掉后这里静默跳过。
 */
/**
 * 组装更新提示正文：版本变化 + 包大小 + 发布说明。
 * 可核对信息（大小/校验前缀）写进提示，便于用户确认包没被替换。
 */
const buildUpdateContent = (
  decision: Awaited<ReturnType<typeof checkAppUpdate>>,
  manifest: NonNullable<Awaited<ReturnType<typeof checkAppUpdate>>['manifest']>,
): string => {
  const lines = [
    t('mobile.update.version', {
      from: decision.currentVersion || t('mobile.update.unknownVersion'),
      to: manifest.version,
    }),
  ]
  const size = formatBytes(manifest.size)
  if (size) lines.push(t('mobile.update.size', { size }))
  if (manifest.notes) lines.push('', manifest.notes)
  return lines.join('\n')
}

const checkUpdate = async () => {
  const decision = await checkAppUpdate()
  if (!decision.hasUpdate || !decision.manifest?.url) return
  const manifest = decision.manifest
  Modal.confirm({
    title: t('mobile.update.title'),
    content: buildUpdateContent(decision, manifest),
    okText: t('mobile.update.download'),
    cancelText: t('mobile.update.later'),
    hideCancel: Boolean(manifest.mandatory),
    closable: !manifest.mandatory,
    maskClosable: !manifest.mandatory,
    onOk: () => void openUpdateUrl(manifest.url),
  })
}

onMounted(() => {
  if (!onboarded.value) {
    void router.replace({ path: '/m/onboarding' })
  }
  // 不阻塞首屏：晚一点再检查，避免和首屏请求抢带宽
  window.setTimeout(() => void checkUpdate(), 2500)
})
</script>

<style scoped>
.m-shell {
  display: flex;
  flex-direction: column;
  height: 100dvh;
  background: var(--aicss-bg);
  color: var(--aicss-text);
}

.m-shell__content {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  -webkit-overflow-scrolling: touch;
}
</style>
