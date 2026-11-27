<script setup lang="ts">
/**
 * 管理端页面统一页头（kicker + 标题 + 说明 + 右侧操作区）。
 *
 * 为什么抽组件（2026-11-26）：成本面板与自进化观测重做后是同一套「主题色薄纱 +
 * 圆角 + 装饰光斑」页头；两页各写一份会导致圆角/间距/明暗主题各处分叉。
 * 需要筛选项/刷新按钮时用 actions 插槽传入，页面只保留自己的控件样式。
 */
withDefaults(
  defineProps<{
    kicker?: string
    title: string
    description?: string
  }>(),
  { kicker: '', description: '' },
)
</script>

<template>
  <header class="aph">
    <div class="aph__main">
      <p v-if="kicker" class="aph__kicker">{{ kicker }}</p>
      <h2 class="aph__title">{{ title }}</h2>
      <p v-if="description" class="aph__desc">{{ description }}</p>
    </div>
    <div v-if="$slots.actions" class="aph__actions">
      <slot name="actions" />
    </div>
  </header>
</template>

<style scoped>
.aph {
  position: relative;
  overflow: hidden;
  display: flex;
  flex-wrap: wrap;
  align-items: flex-end;
  justify-content: space-between;
  gap: 18px;
  padding: 24px 26px;
  border-radius: 20px;
  border: 1px solid var(--aicss-border);
  background:
    radial-gradient(
      120% 150% at 0% 0%,
      color-mix(in srgb, var(--aicss-accent) 14%, transparent),
      transparent 62%
    ),
    var(--aicss-surface);
  box-shadow: var(--aicss-shadow-card);
}
.aph::after {
  content: '';
  position: absolute;
  right: -46px;
  top: -70px;
  width: 220px;
  height: 220px;
  border-radius: 50%;
  background: color-mix(in srgb, var(--aicss-accent) 8%, transparent);
  pointer-events: none;
}
.aph__main {
  position: relative;
  z-index: 1;
}
.aph__kicker {
  margin: 0 0 6px;
  font-size: 11px;
  font-weight: 700;
  letter-spacing: 0.12em;
  text-transform: uppercase;
  color: var(--aicss-accent-text);
}
.aph__title {
  margin: 0;
  font-size: 26px;
  font-weight: 800;
  letter-spacing: -0.02em;
  color: var(--aicss-text);
}
.aph__desc {
  max-width: 680px;
  margin: 8px 0 0;
  font-size: 13px;
  line-height: 1.7;
  color: var(--aicss-muted);
}
.aph__actions {
  position: relative;
  z-index: 1;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px;
}

@media (max-width: 720px) {
  .aph {
    padding: 20px;
  }
  .aph__actions {
    width: 100%;
  }
}
</style>
