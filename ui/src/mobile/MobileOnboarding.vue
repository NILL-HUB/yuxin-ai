<template>
  <div class="ob ios">
    <header class="ob__head">
      <button type="button" class="ob__skip" @click="finish">
        {{ t('mobile.onboarding.skip') }}
      </button>
    </header>

    <!-- 1 / 5：主题 -->
    <section v-if="step === 1" class="ob__body">
      <h1 class="ob__title">{{ t('mobile.onboarding.stepThemeTitle') }}</h1>
      <p class="ob__sub">{{ t('mobile.onboarding.stepThemeDesc') }}</p>

      <div class="ob__row ob__row--themes">
        <button
          v-for="option in themeOptions"
          :key="option.id"
          type="button"
          class="ob__choice"
          :class="{ 'is-on': pickedTheme === option.id }"
          @click="pickedTheme = option.id"
        >
          <span class="ob__swatch">
            <span :style="{ background: option.preview.bg }" />
            <span :style="{ background: option.preview.surface }" />
            <span :style="{ background: option.preview.brand }" />
          </span>
          <span class="ob__choice-name">
            <icon-moon v-if="option.dark" />
            <icon-sun v-else />
            {{ t(option.labelKey) }}
            <icon-check class="ob__check" />
          </span>
          <span class="ob__choice-desc">{{ t(option.hintKey) }}</span>
        </button>
      </div>

      <div class="ob__foot">
        <span class="ob__dots"><i class="is-on" /><i /><i /><i /><i /></span>
        <button type="button" class="ob__primary" @click="next">
          {{ t('mobile.onboarding.next') }}
        </button>
      </div>
    </section>

    <!-- 2 / 5：怎么开口 -->
    <section v-else-if="step === 2" class="ob__body">
      <div class="ob__hero">
        <span class="ob__hero-orb" />
      </div>
      <h1 class="ob__title">{{ t('mobile.onboarding.stepSpeakTitle') }}</h1>
      <p class="ob__sub">{{ t('mobile.onboarding.stepSpeakDesc') }}</p>
      <div class="ob__demo">
        <span class="ob__demo-mic">
          <svg
            viewBox="0 0 24 24"
            width="22"
            height="22"
            fill="none"
            stroke="currentColor"
            stroke-width="1.8"
            stroke-linecap="round"
            stroke-linejoin="round"
            aria-hidden="true"
          >
            <rect x="9" y="3" width="6" height="11" rx="3" />
            <path d="M5.5 11.5a6.5 6.5 0 0 0 13 0M12 18v3" />
          </svg>
        </span>
        <span class="ob__demo-hint">{{ t('mobile.onboarding.stepSpeakMicHint') }}</span>
      </div>

      <div class="ob__foot">
        <span class="ob__dots"><i /><i class="is-on" /><i /><i /><i /></span>
        <button type="button" class="ob__primary" @click="next">
          {{ t('mobile.onboarding.next') }}
        </button>
      </div>
    </section>

    <!-- 3 / 5：语音手势 -->
    <section v-else-if="step === 3" class="ob__body">
      <h1 class="ob__title">{{ t('mobile.onboarding.stepGestureTitle') }}</h1>
      <p class="ob__sub">{{ t('mobile.onboarding.stepGestureDesc') }}</p>
      <div class="ob__cards">
        <div class="ob__card">
          <span class="ob__card-title">{{ t('mobile.onboarding.stepGestureLockTitle') }}</span>
          <span class="ob__card-desc">{{ t('mobile.onboarding.stepGestureLockDesc') }}</span>
        </div>
        <div class="ob__card">
          <span class="ob__card-title">{{ t('mobile.onboarding.stepGestureLiveTitle') }}</span>
          <span class="ob__card-desc">{{ t('mobile.onboarding.stepGestureLiveDesc') }}</span>
        </div>
      </div>

      <div class="ob__foot">
        <span class="ob__dots"><i /><i /><i class="is-on" /><i /><i /></span>
        <button type="button" class="ob__primary" @click="next">
          {{ t('mobile.onboarding.next') }}
        </button>
      </div>
    </section>

    <!-- 4 / 5：会话记录 -->
    <section v-else-if="step === 4" class="ob__body">
      <h1 class="ob__title">{{ t('mobile.onboarding.stepSessionsTitle') }}</h1>
      <p class="ob__sub">{{ t('mobile.onboarding.stepSessionsDesc') }}</p>
      <div class="ob__mock">
        <span class="ob__mock-pill">{{ t('mobile.home.sessions') }}</span>
        <span class="ob__mock-arrow">↑</span>
      </div>

      <div class="ob__foot">
        <span class="ob__dots"><i /><i /><i /><i class="is-on" /><i /></span>
        <button type="button" class="ob__primary" @click="next">
          {{ t('mobile.onboarding.next') }}
        </button>
      </div>
    </section>

    <!-- 5 / 5：提醒与我的 -->
    <section v-else class="ob__body">
      <h1 class="ob__title">{{ t('mobile.onboarding.stepAlertsTitle') }}</h1>
      <p class="ob__sub">{{ t('mobile.onboarding.stepAlertsDesc') }}</p>
      <div class="ob__cards">
        <div class="ob__card">
          <span class="ob__card-title">{{ t('mobile.onboarding.stepAlertsBellTitle') }}</span>
          <span class="ob__card-desc">{{ t('mobile.onboarding.stepAlertsBellDesc') }}</span>
        </div>
        <div class="ob__card">
          <span class="ob__card-title">{{ t('mobile.onboarding.stepAlertsMineTitle') }}</span>
          <span class="ob__card-desc">{{ t('mobile.onboarding.stepAlertsMineDesc') }}</span>
        </div>
      </div>

      <div class="ob__foot">
        <span class="ob__dots"><i /><i /><i /><i /><i class="is-on" /></span>
        <button type="button" class="ob__primary" @click="finish">
          {{ t('mobile.onboarding.start') }}
        </button>
      </div>
    </section>
  </div>
</template>

<script setup lang="ts">
/**
 * 首次引导：选主题 + 4 步教程（说 / 语音手势 / 会话记录 / 提醒与我的）。
 *
 * 教程只讲「功能在哪、怎么用」，不念功能清单；「我的 → 重新播放新手教程」
 * 可随时重播（同一组件）。完成或跳过后进入极简首屏 `/m/home`。
 */
import { onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { useI18n } from 'vue-i18n'
import { THEME_OPTIONS, useTheme } from '@/shared/theme'
import { useMobileShell } from './use-mobile-shell'

const { t } = useI18n()
const router = useRouter()
const { completeOnboarding } = useMobileShell()
const { themeId, setTheme } = useTheme()
const themeOptions = THEME_OPTIONS

const step = ref(1)
const pickedTheme = ref(themeId.value)

const next = () => {
  if (step.value < 5) step.value += 1
}

const finish = () => {
  setTheme(pickedTheme.value)
  completeOnboarding()
  void router.replace({ path: '/m/home' })
}

onMounted(() => {
  // 重放引导时按当前偏好预选
  pickedTheme.value = themeId.value
})
</script>

<style scoped>
.ob {
  min-height: 100dvh;
  background: var(--aicss-bg);
  color: var(--aicss-text);
  display: flex;
  flex-direction: column;
  padding: 8px 18px calc(18px + env(safe-area-inset-bottom, 0));
}
.ob__head { display: flex; justify-content: flex-end; }
.ob__skip {
  color: var(--ios-tint, var(--aicss-accent));
  font-size: 17px;
  min-height: 44px;
  appearance: none;
  border: 0;
  background: transparent;
  color: var(--aicss-subtle);
  font: inherit;
  font-size: 13px;
  padding: 6px;
  cursor: pointer;
}
.ob__body { flex: 1; display: flex; flex-direction: column; gap: 12px; }
.ob__title { font-size: 20px; font-weight: 600; margin: 6px 0 0; }
.ob__sub { font-size: 12.5px; color: var(--aicss-muted); margin: 0; line-height: 1.65; }

.ob__row { display: flex; gap: 12px; margin-top: 4px; }
.ob__row--themes { flex-wrap: wrap; }
.ob__row--themes .ob__choice { flex: 1 1 calc(50% - 6px); }
.ob__choice {
  flex: 1;
  appearance: none;
  font: inherit;
  text-align: left;
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 10px;
  border: 1.5px solid var(--aicss-border);
  background: var(--aicss-surface);
  border-radius: 14px;
  color: var(--aicss-text-2);
  cursor: pointer;
}
.ob__choice.is-on {
  border-color: var(--aicss-accent);
  box-shadow: 0 0 0 3px var(--aicss-accent-soft);
}
.ob__choice-name {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 13.5px;
  font-weight: 500;
  color: var(--aicss-text);
}
.ob__check { margin-left: auto; color: var(--aicss-accent-text); visibility: hidden; }
.ob__choice.is-on .ob__check { visibility: visible; }
.ob__choice-desc { font-size: 11.5px; color: var(--aicss-muted); line-height: 1.5; }

/* 主题色卡 */
.ob__swatch { display: flex; gap: 5px; }
.ob__swatch span {
  width: 22px;
  height: 22px;
  border-radius: 7px;
  border: 1px solid var(--aicss-border-strong);
}

/* 第 2 步：光点 + 麦克风示意 */
.ob__hero { display: flex; justify-content: center; padding: 18px 0 4px; }
.ob__hero-orb {
  width: 54px;
  height: 54px;
  border-radius: 50%;
  background: radial-gradient(
    circle at 32% 30%,
    color-mix(in srgb, var(--aicss-accent) 55%, var(--color-white)),
    var(--aicss-accent) 72%
  );
  box-shadow:
    0 0 0 10px color-mix(in srgb, var(--aicss-accent) 10%, transparent),
    0 10px 26px color-mix(in srgb, var(--aicss-accent) 28%, transparent);
}
.ob__demo {
  margin-top: 8px;
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 12px;
  border-radius: 14px;
  border: 1px solid var(--aicss-border);
  background: var(--aicss-surface);
}
.ob__demo-mic {
  width: 44px;
  height: 44px;
  border-radius: 50%;
  flex: 0 0 auto;
  background: var(--aicss-accent);
  color: var(--color-white);
  display: inline-flex;
  align-items: center;
  justify-content: center;
}
.ob__demo-hint { font-size: 12px; color: var(--aicss-muted); line-height: 1.55; }

/* 说明卡（手势 / 提醒） */
.ob__cards { display: flex; flex-direction: column; gap: 10px; margin-top: 4px; }
.ob__card {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 13px;
  border-radius: 14px;
  border: 1px solid var(--aicss-border);
  background: var(--aicss-surface);
}
.ob__card-title { font-size: 13px; font-weight: 600; color: var(--aicss-text); }
.ob__card-desc { font-size: 11.5px; color: var(--aicss-muted); line-height: 1.6; }

/* 第 4 步：会话记录位置示意 */
.ob__mock {
  position: relative;
  margin-top: 14px;
  display: flex;
  justify-content: flex-end;
  padding: 14px;
  border-radius: 14px;
  border: 1px dashed var(--aicss-border-strong);
}
.ob__mock-pill {
  display: inline-flex;
  align-items: center;
  height: 30px;
  padding: 0 12px;
  border-radius: 999px;
  background: var(--aicss-surface);
  border: 1px solid var(--aicss-border);
  font-size: 11.5px;
  font-weight: 600;
  color: var(--aicss-text-2);
}
.ob__mock-arrow {
  position: absolute;
  right: 26px;
  top: 2px;
  font-size: 11px;
  color: var(--aicss-accent-text);
}

.ob__foot {
  margin-top: auto;
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding-top: 16px;
}
.ob__dots { display: flex; gap: 5px; justify-content: center; }
.ob__dots i { width: 6px; height: 6px; border-radius: 999px; background: var(--aicss-border-strong); }
.ob__dots i.is-on { width: 16px; border-radius: 3px; background: var(--aicss-accent); }
.ob__primary {
  border-radius: 14px;
  min-height: 50px;
  background: var(--ios-tint, var(--aicss-accent));
  font-size: 17px;
  font-weight: 600;
  appearance: none;
  font: inherit;
  font-size: 15px;
  padding: 11px 14px;
  border: 0;
  border-radius: 999px;
  background: var(--aicss-accent);
  color: var(--color-white);
  cursor: pointer;
}
</style>
