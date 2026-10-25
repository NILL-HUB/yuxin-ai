<script setup lang="ts">
import { useI18n } from 'vue-i18n'

import { useTheme, type ThemeId, type ThemeScope } from '@/shared/theme'

/**
 * 统一主题选择器：四套皮肤（粉白/粉暗/蓝白/蓝暗）共用同一入口。
 *
 * - `variant="grid"`：设置页内嵌的完整卡片列表（用户端设置、移动端设置、新手引导）
 * - `variant="popover"`：侧边栏/顶栏的紧凑入口（管理端布局）
 *
 * 作用域由 `scope` 决定：user 与 admin 的主题**各自独立持久化**，
 * admin 不跟随用户端、也不写用户账号。
 */
const props = withDefaults(
  defineProps<{
    scope?: ThemeScope
    variant?: 'grid' | 'popover'
  }>(),
  { scope: 'user', variant: 'grid' },
)

const { t } = useI18n()
const { themeId, options, setTheme } = useTheme(props.scope)

const pick = (id: ThemeId) => {
  if (themeId.value === id) return
  setTheme(id)
}
</script>

<template>
  <!-- 紧凑入口：按钮 + 弹出面板 -->
  <a-popover v-if="props.variant === 'popover'" position="top" trigger="click">
    <template #content>
      <div class="tp-panel">
        <button
          v-for="option in options"
          :key="option.id"
          type="button"
          class="tp-panel__item"
          :class="{ 'is-active': themeId === option.id }"
          @click="pick(option.id)"
        >
          <span class="tp-swatches" aria-hidden="true">
            <span class="tp-swatches__dot" :style="{ background: option.preview.bg }" />
            <span class="tp-swatches__dot" :style="{ background: option.preview.surface }" />
            <span class="tp-swatches__dot" :style="{ background: option.preview.brand }" />
          </span>
          <span class="tp-panel__name">{{ t(option.labelKey) }}</span>
          <icon-check v-if="themeId === option.id" class="tp-panel__check" />
        </button>
      </div>
    </template>
    <button type="button" class="tp-trigger" :title="t('settings.appearance.title')">
      <span class="tp-swatches tp-swatches--sm" aria-hidden="true">
        <span
          class="tp-swatches__dot"
          :style="{ background: options.find((o) => o.id === themeId)?.preview.brand || 'currentColor' }"
        />
      </span>
      <span class="tp-trigger__label">{{ t(options.find((o) => o.id === themeId)?.labelKey || '') }}</span>
      <icon-down class="tp-trigger__caret" />
    </button>
  </a-popover>

  <!-- 完整列表：设置页内嵌 -->
  <div v-else class="tp-grid">
    <button
      v-for="option in options"
      :key="option.id"
      type="button"
      class="tp-card"
      :class="{ 'is-active': themeId === option.id }"
      @click="pick(option.id)"
    >
      <span class="tp-card__preview" :style="{ background: option.preview.bg }">
        <span class="tp-card__surface" :style="{ background: option.preview.surface }">
          <span class="tp-card__bar" :style="{ background: option.preview.brand }" />
          <span class="tp-card__line" :style="{ background: option.preview.text, opacity: 0.55 }" />
          <span class="tp-card__line tp-card__line--short" :style="{ background: option.preview.text, opacity: 0.3 }" />
        </span>
        <icon-moon-fill v-if="option.dark" class="tp-card__mode" />
        <icon-sun-fill v-else class="tp-card__mode" />
      </span>
      <span class="tp-card__meta">
        <span class="tp-card__title">
          {{ t(option.labelKey) }}
          <icon-check v-if="themeId === option.id" class="tp-card__check" />
        </span>
        <span class="tp-card__hint">{{ t(option.hintKey) }}</span>
      </span>
    </button>
  </div>
</template>

<style scoped>
.tp-grid {
  display: grid;
  grid-template-columns: repeat(1, minmax(0, 1fr));
  gap: 14px;
}
@media (min-width: 768px) {
  .tp-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}
.tp-card {
  display: flex;
  gap: 12px;
  padding: 12px;
  text-align: left;
  border: 1px solid var(--aicss-border);
  border-radius: var(--aicss-radius);
  background: var(--aicss-surface);
  color: var(--aicss-text);
  cursor: pointer;
  transition:
    border-color 0.15s ease,
    background 0.15s ease;
}
.tp-card:hover {
  border-color: var(--aicss-border-strong);
  background: var(--aicss-surface-2);
}
.tp-card.is-active {
  border-color: var(--aicss-accent);
  box-shadow: var(--aicss-shadow-card);
}
.tp-card__preview {
  position: relative;
  display: flex;
  align-items: center;
  justify-content: center;
  width: 84px;
  height: 64px;
  border-radius: var(--aicss-radius-sm);
  border: 1px solid var(--aicss-border);
  overflow: hidden;
  flex-shrink: 0;
}
.tp-card__surface {
  display: flex;
  flex-direction: column;
  gap: 4px;
  width: 60px;
  padding: 8px;
  border-radius: 6px;
  box-shadow: 0 1px 4px rgba(0, 0, 0, 0.08);
}
.tp-card__bar {
  height: 8px;
  border-radius: 3px;
}
.tp-card__line {
  height: 4px;
  border-radius: 2px;
}
.tp-card__line--short {
  width: 60%;
}
.tp-card__mode {
  position: absolute;
  right: 5px;
  top: 5px;
  font-size: 11px;
  color: var(--aicss-muted);
}
.tp-card__meta {
  display: flex;
  flex-direction: column;
  gap: 4px;
  min-width: 0;
}
.tp-card__title {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 14px;
  font-weight: 600;
}
.tp-card__check {
  color: var(--aicss-accent);
  font-size: 13px;
}
.tp-card__hint {
  font-size: 12px;
  color: var(--aicss-muted);
  line-height: 1.45;
}

.tp-trigger {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  height: 32px;
  padding: 0 10px;
  border: 1px solid var(--aicss-border);
  border-radius: var(--aicss-radius-sm);
  background: var(--aicss-surface);
  color: var(--aicss-text-2);
  cursor: pointer;
  transition: border-color 0.15s ease;
}
.tp-trigger:hover {
  border-color: var(--aicss-border-strong);
}
.tp-trigger__label {
  font-size: 12px;
  white-space: nowrap;
}
.tp-trigger__caret {
  font-size: 11px;
  color: var(--aicss-subtle);
}

.tp-swatches {
  display: inline-flex;
  gap: 3px;
}
.tp-swatches--sm .tp-swatches__dot {
  width: 12px;
  height: 12px;
}
.tp-swatches__dot {
  width: 10px;
  height: 10px;
  border-radius: 3px;
  border: 1px solid rgba(0, 0, 0, 0.12);
}

.tp-panel {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 190px;
  padding: 4px;
}
.tp-panel__item {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 7px 8px;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: var(--aicss-text-2);
  cursor: pointer;
  text-align: left;
}
.tp-panel__item:hover {
  background: var(--aicss-surface-2);
}
.tp-panel__item.is-active {
  color: var(--aicss-accent-text);
  background: var(--aicss-accent-soft);
}
.tp-panel__name {
  flex: 1;
  font-size: 12.5px;
}
.tp-panel__check {
  font-size: 12px;
  color: var(--aicss-accent);
}
</style>
