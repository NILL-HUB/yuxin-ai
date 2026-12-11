import { createApp } from 'vue'
import { isAdminPath } from '@/shared/utils/realm'
import { createPinia } from 'pinia'

import App from '@/App.vue'
import { i18n } from '@/shared/i18n'
import router from '@/router'
import { installArco } from '@/shared/plugins/arco'
import { AUTH_REQUIRED_EVENT } from '@/shared/utils/request'
import { redirectToLogin } from '@/shared/utils/login-redirect'
import { restoreCredentialFromDesktop } from '@/shared/utils/desktop-credential-sync'

import '@arco-design/web-vue/dist/arco.css'
import '@/shared/assets/styles/main.css'
import '@/shared/assets/styles/ai-chat-ui.css'
import '@/shared/theme/theme.css'
import '@/mobile/ui.css'

// 初始化主题（挂载前设置 data-theme/arco-theme，避免首屏闪烁）
// 直接打开 /admin 时先应用 admin 主题，避免先闪一下用户端主题
import { applyThemeToDom } from '@/shared/theme'
applyThemeToDom(isAdminPath(window.location.pathname) ? 'admin' : 'user')

// 桌面客户端标记：用于让桌面端豁免「移动端窄屏」样式。
// 桌面窗口最小 940，若套用 1279 断点，小窗口会把内容卡片与右侧工作台降级成
// 移动端覆盖抽屉（无圆角/无让位/不可拖拽），表现为「样式丢失」（2026-12-12 实测）。
if ((window as unknown as { __DESKTOP_CONFIG__?: unknown }).__DESKTOP_CONFIG__) {
  document.documentElement.classList.add('is-desktop')
}

const app = createApp(App)

app.use(createPinia())
app.use(i18n)
app.use(router)
installArco(app)

// 全局登录态失效处理：任一接口返回 401（token 过期/被清）时统一跳登录页，
// 不再由各布局弹登录弹窗。redirectToLogin 内部会过滤已在登录页/已登录场景，
// 并按 realm 分流（管理端回 /admin/login，用户端回 /auth/login）。
if (typeof window !== 'undefined') {
  window.addEventListener(AUTH_REQUIRED_EVENT, (event) => {
    // PC 客户端组件窗口：不跳整页登录（会把登录页塞进 470×54 的组件窗），
    // 由 WidgetShell 监听同一事件、清登录态并就地显示组件内登录框。
    if (window.location.hash.startsWith('#/widget')) return
    const detail = (event as CustomEvent<{ redirect?: string; realm?: 'admin' | 'user' }>)
      .detail
    redirectToLogin(detail?.redirect, detail?.realm)
  })
}

// 桌面端：**先把主进程 safeStorage 里的凭证回填进 localStorage，再挂载应用**。
// 否则首批页面请求会带空 token 发出 → 401 → 触发登出逻辑把主进程里**有效的**凭证
// 一并清除并吊销本机设备（2026-10-13 实测：冷启动后 credential.bin 被删、设备变
// revoked，用户表现为「桌面端一直未登录 / 本机能力不可用」）。
// 网页端 resolveDesktopBridge() 返回 null，此处为空操作。
await restoreCredentialFromDesktop()

app.mount('#app')
