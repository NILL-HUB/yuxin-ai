import pluginVue from 'eslint-plugin-vue'
import vueTsEslintConfig from '@vue/eslint-config-typescript'
import skipFormatting from '@vue/eslint-config-prettier/skip-formatting'

export default [
  {
    name: 'app/files-to-lint',
    files: ['**/*.{ts,mts,tsx,vue}'],
  },
  {
    name: 'app/files-to-ignore',
    // .d.ts 是类型声明文件，使用 any 做 shim 是标准做法；tmp_* 是临时构建产物
    ignores: ['**/dist/**', '**/coverage/**', '**/node_modules/**', '**/*.d.ts', '**/tmp_*'],
  },
  ...pluginVue.configs['flat/essential'],
  ...vueTsEslintConfig(),
  skipFormatting,
  {
    name: 'app/no-unused-vars-settings',
    rules: {
      // _ 前缀参数/变量是刻意保留的占位符（如 rest 解构排除项、未用回调参数）
      '@typescript-eslint/no-unused-vars': [
        'error',
        { argsIgnorePattern: '^_', varsIgnorePattern: '^_', ignoreRestSiblings: true },
      ],
    },
  },
  {
    name: 'app/scripts-node-env',
    files: ['scripts/*.mjs'],
    languageOptions: {
      globals: {
        process: 'readonly',
        console: 'readonly',
        __dirname: 'readonly',
      },
    },
  },

  // ---------------------------------------------------------------------------
  // 分层边界（见 docs/prd/frontend-source-layout.md）
  //
  // user / admin / mobile 三端互斥；shared 单向被依赖；router 是唯一跨端聚合点。
  // 这四条规则是本目录规范的强制执行入口——没有它们，端专属代码会重新渗回
  // 共享层或别的端，目录分区会在几个月内退化成改造前的样子。
  // ---------------------------------------------------------------------------
  {
    name: 'app/layer-boundaries-user',
    files: ['src/user/**/*.{ts,vue}'],
    rules: {
      'no-restricted-imports': [
        'error',
        {
          patterns: [
            {
              group: ['@/admin', '@/admin/**'],
              message: '分层约束：user 端不得引用 admin 端。共享代码请放 shared/。',
            },
            {
              group: ['@/mobile', '@/mobile/**'],
              message: '分层约束：user 端不得引用 mobile 端。共享代码请放 shared/。',
            },
          ],
        },
      ],
    },
  },
  {
    name: 'app/layer-boundaries-admin',
    files: ['src/admin/**/*.{ts,vue}'],
    rules: {
      'no-restricted-imports': [
        'error',
        {
          patterns: [
            {
              group: ['@/user', '@/user/**'],
              message: '分层约束：admin 端不得引用 user 端。共享代码请放 shared/。',
            },
            {
              group: ['@/mobile', '@/mobile/**'],
              message: '分层约束：admin 端不得引用 mobile 端。共享代码请放 shared/。',
            },
          ],
        },
      ],
    },
  },
  {
    name: 'app/layer-boundaries-mobile',
    files: ['src/mobile/**/*.{ts,vue}'],
    rules: {
      'no-restricted-imports': [
        'error',
        {
          patterns: [
            {
              group: ['@/admin', '@/admin/**'],
              message: '分层约束：mobile 端不得引用 admin 端。共享代码请放 shared/。',
            },
            {
              group: ['@/user', '@/user/**'],
              message: '分层约束：mobile 端不得引用 user 端。共享代码请放 shared/。',
            },
          ],
        },
      ],
    },
  },
  {
    name: 'app/layer-boundaries-shared',
    files: ['src/shared/**/*.{ts,vue}'],
    rules: {
      'no-restricted-imports': [
        'error',
        {
          patterns: [
            {
              group: [
                '@/user',
                '@/user/**',
                '@/admin',
                '@/admin/**',
                '@/mobile',
                '@/mobile/**',
              ],
              message: '分层约束：shared 不得反向依赖端目录。端相关逻辑请下移到对应端。',
            },
          ],
        },
      ],
    },
  },
]
