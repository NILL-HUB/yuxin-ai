import type { CapacitorConfig } from '@capacitor/cli'

/**
 * 钰见我 手机 App（Capacitor 封装 Web UI + 原生插件）。
 *
 * 关键约定
 * --------
 * - `webDir` 指向 `ui/dist`：App 内直接加载打包好的 Web 资源（离线可开）；
 * - `androidScheme: 'https'`：WebView 内页面走 https origin，否则
 *   `getUserMedia`（相机）/`navigator.clipboard` 等安全上下文 API 不可用；
 * - 未配置 `server.url`：生产包不依赖远端热更新地址，避免白屏/被劫持。
 */
const config: CapacitorConfig = {
  appId: 'ai.yujianwo.mobile',
  appName: '钰见我',
  // App 用的是 mobile 模式产物（相对资源 + 绝对 API 前缀），不是 Web 的 dist
  webDir: '../ui/dist-mobile',
  android: {
    // WebView 内混合内容（用户上传的 http 图片）允许加载，否则头像/素材裂图
    allowMixedContent: true,
  },
  server: {
    androidScheme: 'https',
  },
  plugins: {
    SplashScreen: {
      // 首屏由 Web 自己渲染，原生启动图仅做品牌过渡（避免长白屏）
      launchShowDuration: 800,
      launchAutoHide: true,
      backgroundColor: '#ffffff',
      androidScaleType: 'CENTER_CROP',
      showSpinner: false,
    },
    PushNotifications: {
      presentationOptions: ['badge', 'sound', 'alert'],
    },
  },
}

export default config
