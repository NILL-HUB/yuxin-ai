import { fileURLToPath } from 'node:url'
import type { UserConfigFnObject } from 'vite'
import { mergeConfig, defineConfig, configDefaults } from 'vitest/config'
import viteConfig from './vite.config'

// vite.config.ts 导出函数式配置（入参是 { command, mode } 环境对象，内部据此 loadEnv）。
// vitest 以 test mode 调用它取得基础配置，再叠加测试专用配置。
const baseViteConfig = (viteConfig as UserConfigFnObject)({
  command: 'serve',
  mode: 'test',
})

export default mergeConfig(
  baseViteConfig,
  defineConfig({
    test: {
      environment: 'jsdom',
      exclude: [...configDefaults.exclude, 'e2e/**'],
      include: ['src/**/__tests__/**/*.spec.ts'],
      setupFiles: ['src/shared/test/setup.ts'],
      root: fileURLToPath(new URL('./', import.meta.url)),
      clearMocks: true,
      restoreMocks: true,
    }
  })
)
