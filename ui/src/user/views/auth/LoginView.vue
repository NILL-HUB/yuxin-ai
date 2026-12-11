<script setup lang="ts">
import { useI18n } from 'vue-i18n'

import LoginBanner from './components/LoginBanner.vue'
import LoginForm from './components/LoginForm.vue'
import ClientDownloadButton from '@/shared/components/ClientDownloadButton.vue'
import SiteFilingFooter from '@/shared/components/SiteFilingFooter.vue'
import { getDesktopApiOrigin } from '@/shared/config'

const { t } = useI18n()

/** 桌面端当前连接的 API 源；Web/移动端为空（不渲染该行） */
const desktopApiOrigin = getDesktopApiOrigin()
</script>

<template>
  <!--
    页面容器：桌面端铺满一屏、内容居中；移动端改为**正常文档流**（可滚动），
    页脚与下载入口不再用 position: fixed —— 手机键盘弹起时视口变矮，fixed
    元素会贴到新底部压住表单与按钮（2026-11-29 实测：备案号直接叠在「注册」上）。
  -->
  <div class="login-page">
    <!-- 全屏粒子动画背景层 -->
    <login-banner />
    <!-- 登录/注册表单 -->
    <div class="login-panel">
      <login-form />
    </div>
    <!-- 底部区（下载入口 + 备案）：移动端跟随文档流，桌面端绝对定位到右下/底部 -->
    <footer class="login-foot">
      <!-- 桌面端：明确显示连的是云端还是本机（同机双客户端时，登错版本会表现为
           「账号不存在」——账号在另一套后端注册） -->
      <div v-if="desktopApiOrigin" class="login-connection">
        {{ t('login.connectionTarget', { target: desktopApiOrigin }) }}
      </div>
      <!-- 客户端下载入口（后台未配置安装包时组件自身不渲染） -->
      <div class="login-download">
        <client-download-button variant="block" />
      </div>
      <!-- 站点备案（ICP + 公安备案）：合规展示要求在首屏可见，不藏在二级页 -->
      <div class="login-filing">
        <site-filing-footer variant="block" />
      </div>
    </footer>
  </div>
</template>

<style scoped>
.login-page {
  position: relative;
  display: flex;
  flex-direction: column;
  min-height: 100dvh;
  color: var(--aicss-text);
  background:
    radial-gradient(
      1100px 700px at 88% 12%,
      var(--aicss-accent-soft) 0%,
      transparent 60%
    ),
    radial-gradient(
      980px 680px at 10% 88%,
      var(--aicss-violet-soft) 0%,
      transparent 62%
    ),
    linear-gradient(
      145deg,
      var(--aicss-bg) 0%,
      var(--aicss-surface-3) 52%,
      var(--aicss-bg-subtle) 100%
    );
}

.login-panel {
  position: relative;
  z-index: 1;
  display: flex;
  flex: 1;
  align-items: center;
  justify-content: center;
  width: 100%;
  padding: 32px 0;
}

/* 底部区：桌面端固定在右侧底部；移动端作为文档流最后一段 */
.login-connection {
  margin-bottom: 8px;
  font-size: 11px;
  text-align: center;
  color: var(--aicss-muted);
  word-break: break-all;
}

.login-foot {
  position: absolute;
  right: 0;
  bottom: 0;
  left: 0;
  z-index: 2;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 0 24px 12px;
  pointer-events: none;
}

.login-foot > * {
  pointer-events: auto;
}

.login-download {
  order: 2;
}

.login-filing {
  order: 1;
  display: flex;
  justify-content: center;
  flex: 1;
  min-width: 0;
}

@media (max-width: 768px) {
  /* 移动端：底部区回到文档流，键盘弹起时随内容滚动，不覆盖表单 */
  .login-page {
    min-height: 100dvh;
  }

  .login-panel {
    align-items: flex-start;
    padding: max(16px, env(safe-area-inset-top)) 16px 12px;
  }

  .login-foot {
    position: static;
    flex-direction: column;
    gap: 10px;
    /* 底部安全区：iPhone home indicator 不压住备案号 */
    padding: 4px 16px calc(10px + env(safe-area-inset-bottom));
  }

  .login-download {
    order: 1;
    width: 100%;
  }

  .login-filing {
    order: 2;
    width: 100%;
  }
}
</style>
