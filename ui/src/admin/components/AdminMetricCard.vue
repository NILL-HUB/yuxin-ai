<script setup lang="ts">
/**
 * 管理端指标卡基座（大数字 + 单位 + 一句人话解释）。
 *
 * 成本面板与自进化观测共用：颜色/圆角/光斑/数字字体都在这里统一，
 * 页面只负责取值与文案，避免两页各写一套指标卡样式。
 */
withDefaults(
  defineProps<{
    label: string
    value: string
    unit?: string
    hint?: string
    /** 主值是文本（如对象名）而非数字：字号收小、允许省略 */
    text?: boolean
  }>(),
  { unit: '', hint: '', text: false },
)
</script>

<template>
  <article class="amc" :class="{ 'is-text': text }">
    <p class="amc__label">{{ label }}</p>
    <p class="amc__value">
      <span :title="value">{{ value }}</span>
      <span v-if="unit" class="amc__unit">{{ unit }}</span>
    </p>
    <p v-if="hint" class="amc__hint">{{ hint }}</p>
  </article>
</template>

<style scoped>
.amc {
  position: relative;
  overflow: hidden;
  display: flex;
  flex-direction: column;
  gap: 6px;
  min-height: 118px;
  padding: 18px 20px;
  border-radius: 16px;
  border: 1px solid var(--aicss-border);
  background: var(--aicss-surface);
  box-shadow: var(--aicss-shadow-card);
}
.amc::after {
  content: '';
  position: absolute;
  right: -36px;
  bottom: -52px;
  width: 132px;
  height: 132px;
  border-radius: 50%;
  background: color-mix(in srgb, var(--aicss-accent) 7%, transparent);
  pointer-events: none;
}
.amc__label {
  margin: 0;
  font-size: 12px;
  font-weight: 600;
  color: var(--aicss-muted);
}
.amc__value {
  position: relative;
  z-index: 1;
  display: flex;
  align-items: baseline;
  gap: 6px;
  margin: 0;
  min-width: 0;
  font-size: 30px;
  line-height: 1.1;
  font-weight: 800;
  letter-spacing: -0.02em;
  color: var(--aicss-text);
  font-variant-numeric: tabular-nums;
}
.amc__value > span:first-child {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.amc.is-text .amc__value {
  font-size: 18px;
  line-height: 1.4;
  letter-spacing: 0;
}
.amc__unit {
  flex: 0 0 auto;
  font-size: 12px;
  font-weight: 600;
  color: var(--aicss-subtle);
}
.amc__hint {
  position: relative;
  z-index: 1;
  margin: 0;
  font-size: 12px;
  line-height: 1.5;
  color: var(--aicss-muted);
}
</style>
