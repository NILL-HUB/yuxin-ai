<template>
  <div class="ob">
    <header class="ob__head">
      <button type="button" class="ob__skip" @click="finish">{{ t('mobile.onboarding.skip') }}</button>
    </header>

    <!-- 第一步：导航形态 -->
    <section v-if="step === 1" class="ob__body">
      <h1 class="ob__title">{{ t('mobile.onboarding.welcome') }}</h1>
      <p class="ob__sub">{{ t('mobile.onboarding.welcomeHint') }}</p>
      <h2 class="ob__q">{{ t('mobile.onboarding.navQuestion') }}</h2>

      <div class="ob__row">
        <button
          type="button"
          class="ob__choice"
          :class="{ 'is-on': pickedNav === 'drawer' }"
          @click="pickedNav = 'drawer'"
        >
          <span class="ob__mini">
            <span class="ob__mini-top" />
            <span class="ob__mini-drawer" />
            <span class="ob__mini-line" />
            <span class="ob__mini-line ob__mini-line--short" />
          </span>
          <span class="ob__choice-name">
            <icon-menu />
            {{ t('mobile.onboarding.navDrawer') }}
            <icon-check class="ob__check" />
          </span>
          <span class="ob__choice-desc">{{ t('mobile.onboarding.navDrawerDesc') }}</span>
        </button>

        <button
          type="button"
          class="ob__choice"
          :class="{ 'is-on': pickedNav === 'tabs' }"
          @click="pickedNav = 'tabs'"
        >
          <span class="ob__mini">
            <span class="ob__mini-top" />
            <span class="ob__mini-line" />
            <span class="ob__mini-line ob__mini-line--short" />
            <span class="ob__mini-tabbar"><i class="is-on" /><i /><i /><i /></span>
          </span>
          <span class="ob__choice-name">
            <icon-apps />
            {{ t('mobile.onboarding.navTabs') }}
            <icon-check class="ob__check" />
          </span>
          <span class="ob__choice-desc">{{ t('mobile.onboarding.navTabsDesc') }}</span>
        </button>
      </div>

      <div class="ob__foot">
        <span class="ob__dots"><i class="is-on" /><i /></span>
        <button type="button" class="ob__primary" @click="step = 2">
          {{ t('mobile.onboarding.next') }}
        </button>
      </div>
    </section>

    <!-- 第二步：主题 -->
    <section v-else class="ob__body">
      <h2 class="ob__title">{{ t('mobile.onboarding.themeQuestion') }}</h2>
      <p class="ob__sub">{{ t('mobile.onboarding.themeHint') }}</p>

      <div class="ob__row">
        <button
          type="button"
          class="ob__choice"
          :class="{ 'is-on': pickedTheme === 'barbie' }"
          @click="pickedTheme = 'barbie'"
        >
          <span class="ob__swatch">
            <span style="background: #fff5f9" />
            <span style="background: #fffafc" />
            <span style="background: #e91e63" />
          </span>
          <span class="ob__choice-name">
            <icon-sun />
            {{ t('mobile.onboarding.themeLight') }}
            <icon-check class="ob__check" />
          </span>
          <span class="ob__choice-desc">{{ t('mobile.onboarding.themeLightDesc') }}</span>
        </button>

        <button
          type="button"
          class="ob__choice"
          :class="{ 'is-on': pickedTheme === 'barbie-dark' }"
          @click="pickedTheme = 'barbie-dark'"
        >
          <span class="ob__swatch">
            <span style="background: #1a000e" />
            <span style="background: #38001f" />
            <span style="background: #ff007f" />
          </span>
          <span class="ob__choice-name">
            <icon-moon />
            {{ t('mobile.onboarding.themeDark') }}
            <icon-check class="ob__check" />
          </span>
          <span class="ob__choice-desc">{{ t('mobile.onboarding.themeDarkDesc') }}</span>
        </button>
      </div>

      <div class="ob__more">
        <icon-star />
        {{ t('mobile.onboarding.moreSkins') }}
      </div>

      <div class="ob__foot">
        <span class="ob__dots"><i /><i class="is-on" /></span>
        <button type="button" class="ob__primary" @click="finish">
          {{ t('mobile.onboarding.start') }}
        </button>
      </div>
    </section>
  </div>
</template>

<script setup lang="ts">
/**
 * 新手引导（首次进入）：① 选导航形态 ② 选主题。
 *
 * 两件事都可在「我的」页随时改；后续新增主题皮肤同样在第二步出现
 * （与网页端同一套 `THEME_OPTIONS`）。
 */
import { onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { useI18n } from 'vue-i18n'
import { useTheme } from '@/shared/theme'
import { useMobileShell } from './use-mobile-shell'
import type { MobileNav } from './use-mobile-shell'

const { t } = useI18n()
const router = useRouter()
const { setNav, completeOnboarding, nav } = useMobileShell()
const { themeId, setTheme } = useTheme()

const step = ref(1)
const pickedNav = ref<MobileNav>(nav.value)
const pickedTheme = ref(themeId.value)

const finish = () => {
  setNav(pickedNav.value)
  setTheme(pickedTheme.value)
  completeOnboarding()
  void router.replace({ path: '/m/chat' })
}

onMounted(() => {
  // 重放引导时按当前偏好预选
  pickedNav.value = nav.value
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
.ob__title { font-size: 20px; font-weight: 500; margin: 6px 0 0; }
.ob__sub { font-size: 12.5px; color: var(--aicss-muted); margin: 0; }
.ob__q { font-size: 16px; font-weight: 500; margin: 10px 0 0; }

.ob__row { display: flex; gap: 12px; margin-top: 4px; }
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
  border-radius: var(--aicss-radius);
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

/* 导航形态小预览（纯色块） */
.ob__mini {
  position: relative;
  display: block;
  height: 88px;
  border: 1px solid var(--aicss-border);
  border-radius: 10px;
  background: var(--aicss-bg);
  overflow: hidden;
}
.ob__mini-top { position: absolute; top: 0; left: 0; right: 0; height: 13px; background: var(--aicss-surface); border-bottom: 1px solid var(--aicss-border); }
.ob__mini-drawer { position: absolute; top: 13px; bottom: 0; left: 0; width: 44%; background: var(--aicss-surface-2); border-right: 1px solid var(--aicss-border); }
.ob__mini-line { position: absolute; left: 52%; right: 8px; top: 22px; height: 6px; border-radius: 3px; background: var(--aicss-surface-3); }
.ob__mini-line--short { top: 33px; right: 32%; }
.ob__mini-tabbar {
  position: absolute; left: 0; right: 0; bottom: 0; height: 15px;
  background: var(--aicss-surface); border-top: 1px solid var(--aicss-border);
  display: flex; align-items: center; justify-content: space-around;
}
.ob__mini-tabbar i { width: 11px; height: 4px; border-radius: 2px; background: var(--aicss-surface-3); }
.ob__mini-tabbar i.is-on { background: var(--aicss-accent); }

/* 主题色卡 */
.ob__swatch { display: flex; gap: 5px; }
.ob__swatch span {
  width: 22px;
  height: 22px;
  border-radius: 7px;
  border: 1px solid var(--aicss-border-strong);
}

.ob__more {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 6px;
  margin-top: 4px;
  padding: 10px;
  border: 1px dashed var(--aicss-border-strong);
  border-radius: var(--aicss-radius);
  color: var(--aicss-subtle);
  font-size: 12px;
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
  appearance: none;
  font: inherit;
  font-size: 15px;
  padding: 11px 14px;
  border: 0;
  border-radius: 999px;
  background: var(--aicss-accent);
  color: #fff;
  cursor: pointer;
}
</style>
