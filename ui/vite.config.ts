import { fileURLToPath, URL } from 'node:url'

import { defineConfig, loadEnv } from 'vite'
import vue from '@vitejs/plugin-vue'

const appTitle = (process.env.VITE_TITLE || '').trim() || '钰见我'

// 桌面端（Electron loadFile / Capacitor）以 file:// / 自定义协议加载产物，
// 绝对路径 base（'/'）会让 /assets/* 解析到磁盘根目录而全部 404 → 白屏。
// 桌面构建（--mode desktop，见 .env.desktop）使用相对 base './' + 独立 outDir，避免覆盖 Web 的 ui/dist。

// https://vitejs.dev/config/
export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), '')
  const isDesktopBuild = env.VITE_DESKTOP_BUILD === '1'

  // 桌面构建不携带管理端代码：桌面安装包面向普通用户分发，把 /admin 的页面、
  // 表单与配置界面一起打进去只会扩大攻击面（后端 JWT 鉴权仍然生效，但页面代码
  // 可被逆向）。用 alias 正则把整棵 `@/admin/**` 指向占位模块，路由入口切断后
  // admin 子树不可达，构建器不会为它产出 chunk。
  //
  // 需要保留管理端时：设 VITE_DESKTOP_KEEP_ADMIN=1 再构建。
  const keepAdmin = env.VITE_DESKTOP_KEEP_ADMIN === '1'
  const excludeAdminAlias =
    isDesktopBuild && !keepAdmin
      ? [
          {
            find: /^@\/admin(\/.*)?$/,
            replacement: fileURLToPath(new URL('./scripts/desktop-empty-admin.ts', import.meta.url)),
          },
        ]
      : []

  return {
  base: isDesktopBuild ? './' : '/',
  plugins: [
    vue(),
    {
      name: 'inject-app-title',
      transformIndexHtml(html) {
        return html.replace(/%APP_TITLE%/g, appTitle)
      },
    },
  ],
  resolve: {
    // 数组形式保证顺序：先匹配 @/admin（桌面裁剪），再落到通用的 @ → src
    alias: [...excludeAdminAlias, { find: '@', replacement: fileURLToPath(new URL('./src', import.meta.url)) }],
  },
  build: {
    outDir: isDesktopBuild ? 'dist-desktop' : 'dist',
    modulePreload: {
      resolveDependencies(_filename, dependencies) {
        return dependencies.filter((dependency) => !dependency.includes('vendor-monaco'))
      },
    },
    rollupOptions: {
      output: {
        manualChunks(id) {
          if (!id.includes('node_modules')) return

          if (
            id.includes('/node_modules/vue/') ||
            id.includes('/node_modules/@vue/') ||
            id.includes('/node_modules/vue-router/') ||
            id.includes('/node_modules/pinia/')
          ) {
            return 'vendor-vue'
          }

          if (id.includes('@arco-design/web-vue')) {
            return 'vendor-arco'
          }

          if (id.includes('/node_modules/lodash/')) {
            return 'vendor-lodash'
          }

          if (id.includes('/node_modules/moment/')) {
            return 'vendor-moment'
          }

          if (id.includes('@vue-flow/')) {
            return 'vendor-vueflow'
          }

          if (id.includes('monaco-editor') || id.includes('@guolao/vue-monaco-editor')) {
            return 'vendor-monaco'
          }

          if (id.includes('echarts') || id.includes('vue-echarts')) {
            return 'vendor-echarts'
          }

          if (
            id.includes('markdown-it') ||
            id.includes('highlight.js') ||
            id.includes('github-markdown-css')
          ) {
            return 'vendor-markdown'
          }

          return 'vendor'
        },
      },
    },
  },
  server: {
    port: 5173,
    host: '0.0.0.0',
    watch: {
      // Docker Desktop / WSL2 等绑定挂载下 inotify 事件可能不传播，
      // 通过 VITE_POLL_WATCH=true 开启轮询监听，保证 HMR 可靠（见 docker/docker-compose.ui-dev.yaml）
      usePolling: process.env.VITE_POLL_WATCH === 'true',
      interval: 300,
    },
    proxy: {
      // 开发环境代理 API 请求到后端
      '/api': {
        target: process.env.VITE_PROXY_TARGET || 'http://localhost:5001',
        changeOrigin: true,
        ws: true,
        rewrite: (path) => path.replace(/^\/api/, ''),
      },
    },
  },
  }
})
