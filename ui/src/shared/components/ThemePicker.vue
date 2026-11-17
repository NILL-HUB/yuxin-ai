<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'

import { useTheme, type ThemeScheme, type ThemeScope } from '@/shared/theme'

/**
 * 统一主题选择器：拆成「色系」与「明暗」两个独立开关。
 *
 * - 色系：粉白（barbie）/ 商务蓝（business）
 * - 明暗：浅色 / 深色
 * 两者正交组合即四套皮肤；切换任一维度都保留另一维度。
 *
 * - `variant="grid"`：设置页/新手引导内嵌
 * - `variant="popover"`：管理端侧边栏紧凑入口（依赖已注册的 a-popover）
 *
 * 作用域由 `scope` 决定：user 与 admin 各自持久化，admin 不跟随用户端。
 */
const props = withDefaults(
  defineProps<{
    scope?: ThemeScope
    variant?: 'grid' | 'popover'
  }>(),
  { scope: 'user', variant: 'grid' },
)

const { t } = useI18n()
const { current, isDark, schemes, setScheme, setDark } = useTheme(props.scope)

const currentScheme = computed(() => current.value?.scheme || 'barbie')
const schemeLabel = computed(() => {
  const hit = schemes.find((s) => s.id === currentScheme.value)
  return hit ? t(hit.labelKey) : ''
})
const modeLabel = computed(() =>
  isDark.value ? t('settings.appearance.modes.dark') : t('settings.appearance.modes.light'),
)

const pickScheme = (id: ThemeScheme) => {
  if (currentScheme.value === id) return
  setScheme(id)
}
const pickMode = (dark: boolean) => {
  if (isDark.value === dark) return
  setDark(dark)
}
</script>

<template>
  <!-- 紧凑入口：按钮 + 弹出面板（色系 / 明暗 两组） -->
  <a-popover v-if="props.variant === 'popover'" position="top" trigger="click">
    <template #content>
      <div class="tp-panel">
        <div class="tp-group">
          <span class="tp-group__label">{{ t('settings.appearance.scheme') }}</span>
          <div class="tp-group__row">
            <button
              v-for="option in schemes"
              :key="option.id"
              type="button"
              class="tp-chip"
              :class="{ 'is-active': currentScheme === option.id }"
              @click="pickScheme(option.id)"
            >
              <span
                class="tp-chip__dot"
                :style="{ background: option.preview.brand }"
              />
              {{ t(option.labelKey) }}
            </button>
          </div>
        </div>

        <div class="tp-group">
          <span class="tp-group__label">{{ t('settings.appearance.mode') }}</span>
          <div class="tp-group__row">
            <button
              type="button"
              class="tp-chip"
              :class="{ 'is-active': !isDark }"
              @click="pickMode(false)"
            >
              <icon-sun-fill class="tp-chip__icon" />
              {{ t('settings.appearance.modes.light') }}
            </button>
            <button
              type="button"
              class="tp-chip"
              :class="{ 'is-active': isDark }"
              @click="pickMode(true)"
            >
              <icon-moon-fill class="tp-chip__icon" />
              {{ t('settings.appearance.modes.dark') }}
            </button>
          </div>
        </div>
      </div>
    </template>
    <button type="button" class="tp-trigger" :title="t('settings.appearance.title')">
      <span class="tp-trigger__dots" aria-hidden="true">
        <span
          class="tp-chip__dot"
          :style="{
            background: schemes.find((s) => s.id === currentScheme)?.preview.brand,

          }"
        />
      </span>
      <span class="tp-trigger__label">{{ schemeLabel }} · {{ modeLabel }}</span>
      <icon-down class="tp-trigger__caret" />
    </button>
  </a-popover>

  <!-- 完整形态：两个分组各一排可点选卡片 -->
  <div v-else class="tp-groups">
    <section class="tp-group">
      <h4 class="tp-group__label">{{ t('settings.appearance.scheme') }}</h4>
      <div class="tp-cards">
        <button
          v-for="option in schemes"
          :key="option.id"
          type="button"
          class="tp-card"
          :class="{ 'is-active': currentScheme === option.id }"
          @click="pickScheme(option.id)"
        >
          <span class="tp-card__preview" :style="{ background: option.preview.bg }">
            <span class="tp-card__surface" :style="{ background: option.preview.surface }">
              <span class="tp-card__bar" :style="{ background: option.preview.brand }" />
              <span
                class="tp-card__line"
                :style="{ background: option.preview.text, opacity: 0.55 }"
              />
              <span
                class="tp-card__line tp-card__line--short"
                :style="{ background: option.preview.text, opacity: 0.3 }"
              />
            </span>
          </span>
          <span class="tp-card__meta">
            <span class="tp-card__title">
              {{ t(option.labelKey) }}
              <icon-check v-if="currentScheme === option.id" class="tp-card__check" />
            </span>
          </span>
        </button>
      </div>
    </section>

    <section class="tp-group">
      <h4 class="tp-group__label">{{ t('settings.appearance.mode') }}</h4>
      <div class="tp-cards">
        <button
          type="button"
          class="tp-card tp-card--mode"
          :class="{ 'is-active': !isDark }"
          @click="pickMode(false)"
        >
          <span class="tp-card__mode">
            <icon-sun-fill />
          </span>
          <span class="tp-card__title">
            {{ t('settings.appearance.modes.light') }}
            <icon-check v-if="!isDark" class="tp-card__check" />
          </span>
        </button>
        <button
          type="button"
          class="tp-card tp-card--mode"
          :class="{ 'is-active': isDark }"
          @click="pickMode(true)"
        >
          <span class="tp-card__mode">
            <icon-moon-fill />
          </span>
          <span class="tp-card__title">
            {{ t('settings.appearance.modes.dark') }}
            <icon-check v-if="isDark" class="tp-card__check" />
          </span>
        </button>
      </div>
    </section>
  </div>
</template>

<style scoped>
.tp-groups {
  display: flex;
  flex-direction: column;
  gap: 20px;
}
.tp-group {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.tp-group__label {
  font-size: 11px;
  font-weight: 500;
  color: var(--aicss-subtle);
  letter-spacing: 0.02em;
}
.tp-group__row {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.tp-cards {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 12px;
}
.tp-card {
  display: flex;
  gap: 10px;
  padding: 8px;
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
.tp-card--mode {
  align-items: center;
}
.tp-card__preview {
  display: flex;
  align-items: center;
  justify-content: center;
  width: 64px;
  height: 48px;
  border-radius: var(--aicss-radius-sm);
  border: 1px solid var(--aicss-border);
  overflow: hidden;
  flex-shrink: 0;
}
.tp-card__surface {
  display: flex;
  flex-direction: column;
  gap: 4px;
  width: 54px;
  padding: 7px;
  border-radius: 6px;
  box-shadow: 0 1px 4px rgba(0, 0, 0, 0.08);
}
.tp-card__bar {
  height: 7px;
  border-radius: 3px;
}
.tp-card__line {
  height: 4px;
  border-radius: 2px;
}
.tp-card__line--short {
  width: 60%;
}
.tp-card__meta {
  display: flex;
  flex-direction: column;
  gap: 4px;
  min-width: 0;
  justify-content: center;
}
.tp-card__title {
  display: flex;
  align-items: center;
  gap: 4px;
  font-size: 13px;
  font-weight: 600;
  white-space: nowrap;
}
.tp-card__check {
  color: var(--aicss-accent);
  font-size: 13px;
}
.tp-card__mode {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 34px;
  height: 34px;
  border-radius: var(--aicss-radius-sm);
  background: var(--aicss-surface-2);
  color: var(--aicss-muted);
  font-size: 16px;
  flex-shrink: 0;
}

.tp-trigger {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  height: 32px;
  padding: 0 9px;
  border: 1px solid rgba(255, 255, 255, 0.16);
  border-radius: var(--aicss-radius-sm);
  background: rgba(255, 255, 255, 0.06);
  color: inherit;
  cursor: pointer;
  transition: background 0.15s ease;
}
.tp-trigger:hover {
  background: rgba(255, 255, 255, 0.12);
}
.tp-trigger__label {
  font-size: 12px;
  white-space: nowrap;
}
.tp-trigger__caret {
  font-size: 11px;
  opacity: 0.7;
}
.tp-trigger__dots {
  display: inline-flex;
}

.tp-panel {
  display: flex;
  flex-direction: column;
  gap: 12px;
  min-width: 220px;
  padding: 6px;
}
.tp-chip {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 6px 10px;
  border: 1px solid var(--aicss-border);
  border-radius: 999px;
  background: var(--aicss-surface);
  color: var(--aicss-text-2);
  font-size: 12px;
  cursor: pointer;
  transition:
    border-color 0.15s ease,
    background 0.15s ease;
}
.tp-chip:hover {
  border-color: var(--aicss-border-strong);
}
.tp-chip.is-active {
  border-color: var(--aicss-accent);
  background: var(--aicss-accent-soft);
  color: var(--aicss-accent-text);
}
.tp-chip__dot {
  width: 12px;
  height: 12px;
  border-radius: 50%;
  border: 1px solid transparent;
}
.tp-chip__icon {
  font-size: 12px;
}
</style>
