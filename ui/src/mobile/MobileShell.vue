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
import { useRouter } from 'vue-router'
import { useMobileShell } from './use-mobile-shell'

const router = useRouter()
const { onboarded } = useMobileShell()

onMounted(() => {
  if (!onboarded.value) {
    void router.replace({ path: '/m/onboarding' })
  }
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
