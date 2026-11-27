<script setup lang="ts">
/** 管理端指标卡网格（4 列；窄屏 2 列 / 1 列），与 AdminMetricCard 配套。 */
</script>

<template>
  <div class="amg">
    <slot />
  </div>
</template>

<style scoped>
.amg {
  display: grid;
  gap: 14px;
  grid-template-columns: repeat(4, minmax(0, 1fr));
}
@media (max-width: 1180px) {
  .amg {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}
@media (max-width: 720px) {
  .amg {
    grid-template-columns: minmax(0, 1fr);
  }
}
</style>
