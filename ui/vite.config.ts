import { fileURLToPath, URL } from 'node:url'

import { defineConfig, loadEnv } from 'vite'
import vue from '@vitejs/plugin-vue'

const appTitle = (process.env.VITE_TITLE || '').trim() || '钰见我'

/**
 * mermaid 及其「仅 mermaid 可达」的依赖必须排除出 vendor（交给默认懒加载分包）。
 *
 * mermaid 通过 `await import('mermaid')` 懒加载；如果这些包落进 vendor（首屏静态
 * chunk），首屏就会白拉 1MB+。列表来自 package-lock 依赖闭包（只保留其他依赖
 * 不可达的包）；升级 mermaid 后需按同样口径重新核对。
 */
const MERMAID_ONLY_PACKAGES = [
  'mermaid',
  '@mermaid-js/',
  '@braintree/',
  '@chevrotain/',
  '@iconify/',
  '@upsetjs/',
  '@antfu/',
  'chevrotain',
  'cytoscape',
  'cytoscape-cose-bilkent',
  'cytoscape-fcose',
  'cose-base',
  'layout-base',
  'dagre-d3-es',
  'elkjs',
  'roughjs',
  'points-on-curve',
  'points-on-path',
  'path-data-parser',
  'hachure-fill',
  'khroma',
  'stylis',
  'ts-dedent',
  'es-toolkit',
  'lodash-es',
  'rw',
  'internmap',
  'delaunator',
  'robust-predicates',
  'package-manager-detector',
  'import-meta-resolve',
  // d3 主包与仅 mermaid 使用的子包；d3-drag/-interpolate/-selection/-zoom 等
  // 由 @vue-flow 静态依赖，必须留在 vendor，不能进本清单。
  'd3',
  'd3-array',
  'd3-axis',
  'd3-brush',
  'd3-chord',
  'd3-contour',
  'd3-delaunay',
  'd3-dsv',
  'd3-fetch',
  'd3-force',
  'd3-format',
  'd3-geo',
  'd3-hierarchy',
  'd3-path',
  'd3-polygon',
  'd3-quadtree',
  'd3-random',
  'd3-sankey',
  'd3-scale',
  'd3-scale-chromatic',
  'd3-shape',
  'd3-time',
  'd3-time-format',
]

const isMermaidOnlyModule = (id: string) => {
  const normalized = id.replace(/\\/g, '/')
  return MERMAID_ONLY_PACKAGES.some((name) =>
    name.endsWith('/')
      ? normalized.includes(`/node_modules/${name}`)
      : normalized.includes(`/node_modules/${name}/`),
  )
}

// 桌面端（Electron loadFile / Capacitor）以 file:// / 自定义协议加载产物，
// 绝对路径 base（'/'）会让 /assets/* 解析到磁盘根目录而全部 404 → 白屏。
// 桌面构建（--mode desktop，见 .env.desktop）使用相对 base './' + 独立 outDir，避免覆盖 Web 的 ui/dist。

// https://vitejs.dev/config/
export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), '')
  const isDesktopBuild = env.VITE_DESKTOP_BUILD === '1'
  // 移动端（Capacitor App）构建：WebView 的 origin 是 https://localhost，
  // 资源必须相对路径；且相对 API 前缀 `/api/` 会打到 https://localhost —— 手机
  // 上连不到服务端（2026-11-29 实测：装包后所有请求 ECONNREFUSED）。
  // 因此 mobile 构建要求显式 `VITE_API_ORIGIN`（如 https://yjwai.cn），
  // 由 .env.mobile 提供，构建期拼成绝对前缀。
  const isMobileBuild = env.VITE_MOBILE_BUILD === '1'

  // VITE_API_PREFIX 构建期校验（2026-11-14 白屏事故）：
  // 在 Git Bash 里 `VITE_API_PREFIX=/api/ npm run build` 会被 MSYS 转成
  // `C:/Program Files/Git/api/`（或 `/c/...`）并内联进 bundle；浏览器运行时
  // shared/config 校验失败 → 整页白屏（body 为空），而 HTTP 仍是 200。
  // 这里让构建直接失败，绝不产出「能打开但白屏」的包。
  // 值可能来自 .env（loadEnv）或 shell/Dockerfile 的 export（process.env），两者都校验。
  const apiPrefix = String(process.env.VITE_API_PREFIX || env.VITE_API_PREFIX || '').trim()
  const looksLikeWindowsPath = /^[a-zA-Z]:[\\/]/.test(apiPrefix) || /^\/[a-zA-Z]\//.test(apiPrefix)
  if (
    apiPrefix
    && !/^https?:\/\//i.test(apiPrefix)
    && (!apiPrefix.startsWith('/') || looksLikeWindowsPath)
  ) {
    throw new Error(
      `VITE_API_PREFIX 非法：${apiPrefix}。必须是 http(s) URL 或以 / 开头的路径；`
      + 'Git Bash 下请改用 api/.env / .env 文件提供该值，避免 MSYS 路径转换。',
    )
  }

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

  // mobile 构建：`VITE_API_PREFIX` 必须是**绝对地址**。
  // Capacitor WebView 的 origin 是 https://localhost，相对 `/api/` 会让所有请求
  // 打到 https://localhost/api（手机上必然连不上服务端，2026-11-29 实测）。
  // 单一事实源就是这个 env 值（.env.mobile 提供），不另设 VITE_API_ORIGIN，
  // 也不用 define 覆盖（Vite 内建的 env 替换优先，define 同名键实测不生效）。
  if (isMobileBuild) {
    const mobilePrefix = String(
      process.env.VITE_API_PREFIX || env.VITE_API_PREFIX || '',
    ).trim()
    if (!/^https?:\/\//i.test(mobilePrefix)) {
      throw new Error(
        'mobile 构建要求 VITE_API_PREFIX 为绝对地址（如 https://yjwai.cn/api）：' +
          'WebView origin 是 https://localhost，相对路径会连不上服务端。' +
          ` 当前值：${mobilePrefix || '(空)'}`,
      )
    }
  }

  return {
  base: isDesktopBuild || isMobileBuild ? './' : '/',
  plugins: [
    vue(),
    {
      name: 'inject-app-title',
      transformIndexHtml(html) {
        return html.replace(/%APP_TITLE%/g, appTitle)
      },
    },
    {
      // 构建清单：每个 chunk 真实包含的 node_modules 模块列表。
      // 首屏分包守门脚本（scripts/check-first-screen-bundles.mjs）据此判断
      // 「首屏/某页面打开时是否加载了 monaco / 文档预览 / 图表等重库」——
      // 不做内容字符串猜测（动态 import 的字符串会造成误报）。
      name: 'emit-chunk-modules',
      generateBundle(_options, bundle) {
        const report = {}
        for (const [fileName, chunk] of Object.entries(bundle)) {
          if (chunk.type !== 'chunk') continue
          const modules = Object.keys(chunk.modules || {}).filter((id) =>
            id.includes('node_modules'),
          )
          if (modules.length) report[fileName] = modules
        }
        this.emitFile({
          type: 'asset',
          fileName: '.vite/chunk-modules.json',
          source: JSON.stringify(report),
        })
      },
    },
  ],
  resolve: {
    // 数组形式保证顺序：先匹配 @/admin（桌面裁剪），再落到通用的 @ → src
    alias: [...excludeAdminAlias, { find: '@', replacement: fileURLToPath(new URL('./src', import.meta.url)) }],
  },
  build: {
    outDir: isDesktopBuild ? 'dist-desktop' : isMobileBuild ? 'dist-mobile' : 'dist',
    // 输出构建清单：首屏分包守门脚本（scripts/check-first-screen-bundles.mjs）
    // 依赖 manifest 的模块级静态/动态依赖边，避免用正则猜 chunk 内容导致误报。
    manifest: true,
    rollupOptions: {
      output: {
        manualChunks(id) {
          if (!id.includes('node_modules')) return

          // 懒加载图表库独立分包：只由 `await import('mermaid')` 触达，不进首屏 vendor。
          // 这里返回 undefined（交给默认分包）而不是命名 chunk：命名 chunk 会被 Vite 的
          // modulepreload 助手当成共享块静态依赖，反而把 mermaid 拉进首屏。
          if (isMermaidOnlyModule(id)) return undefined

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

          // Monaco 编辑器同 mermaid：**不要**命名 chunk。命名 chunk 会被 Rollup 当成共享块，
          // 把 vue 符号提升进来，首屏 chunk（theme/router）随之静态 import 它。
          // 2026-11-27 实测：命名 vendor-monaco 导致首页多下载 monaco JS 1.05MB(gzip)。
          // 返回 undefined 交给默认分包：只有真正打开编辑器（懒加载）才请求。
          if (id.includes('monaco-editor')) return undefined

          // 文档预览重库（docx/xlsx/pdf/pptx，自带 docx-preview/SheetJS/pdf.js）：
          // 只被 FilePreviewPanel（懒加载的工作台/移动端预览）引用。此前兜底进 vendor，
          // 而 vendor 同时含首屏必需库 → 整个 vendor 被迫首屏加载（含数 MB 文档预览代码）。
          // 返回 undefined 交给默认分包，随文件预览按需加载。
          if (id.includes('@vue-office/')) return undefined

          // 流程图布局引擎：只被工作流/应用编辑器（懒加载路由）使用。
          if (id.includes('/node_modules/dagre/')) return undefined

          if (id.includes('echarts') || id.includes('vue-echarts')) {
            return 'vendor-echarts'
          }

          if (id.includes('markdown-it') || id.includes('highlight.js') || id.includes('katex')) {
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
