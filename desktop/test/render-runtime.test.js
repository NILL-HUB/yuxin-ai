const { test } = require('node:test')
const assert = require('node:assert')
const fs = require('node:fs')
const os = require('node:os')
const path = require('node:path')

const {
  resolveRuntimePaths,
  ensureCliShim,
  withRuntimeOnPath,
  _shimFileName,
} = require('../render-runtime')

test('shim file name is platform specific', () => {
  const name = _shimFileName()
  if (process.platform === 'win32') {
    assert.match(name, /\.cmd$/)
  } else {
    assert.match(name, /hyperframes$/)
  }
})

test('ensureCliShim writes a shim that runs electron as node', () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'shim-test-'))
  try {
    const shimPath = ensureCliShim({
      electronPath: 'C:/app/electron.exe',
      cliJsPath: 'C:/app/resources/render-runtime/cli.js',
      targetDir: dir,
    })
    assert.ok(fs.existsSync(shimPath), 'shim 未生成')
    const content = fs.readFileSync(shimPath, 'utf-8')
    assert.match(content, /ELECTRON_RUN_AS_NODE/)
    assert.match(content, /render-runtime/)
  } finally {
    fs.rmSync(dir, { recursive: true, force: true })
  }
})

test('resolveRuntimePaths points at bundled runtime dir', () => {
  const paths = resolveRuntimePaths({
    env: {},
    resourcesDir: '/res',
  })
  assert.equal(paths.runtimeDir, path.join('/res', 'render-runtime'))
  assert.match(paths.cliJsPath, /render-runtime.*hyperframes.*cli\.js$/)
  assert.match(paths.browserPath, /render-runtime/)
  assert.match(paths.ffmpegPath, /render-runtime/)
  assert.match(paths.ffprobePath, /render-runtime/)
})

test('resolveRuntimePaths lets explicit env override bundled defaults', () => {
  const paths = resolveRuntimePaths({
    env: {
      HYPERFRAMES_BROWSER_PATH: '/custom/chrome',
      HYPERFRAMES_FFMPEG_PATH: '/custom/ffmpeg',
      HYPERFRAMES_FFPROBE_PATH: '/custom/ffprobe',
    },
    resourcesDir: '/res',
  })
  assert.equal(paths.browserPath, '/custom/chrome')
  assert.equal(paths.ffmpegPath, '/custom/ffmpeg')
  assert.equal(paths.ffprobePath, '/custom/ffprobe')
})

test('resolveRuntimePaths honors HYPERFRAMES_RUNTIME_DIR (dev 与打包共用同一份运行时)', () => {
  const override = path.resolve('/dev/vendor/render-runtime')
  const paths = resolveRuntimePaths({
    env: { HYPERFRAMES_RUNTIME_DIR: '/dev/vendor/render-runtime' },
    resourcesDir: '/res',
  })
  assert.equal(paths.runtimeDir, override, 'runtimeDir 应被覆盖')
  assert.equal(
    paths.cliJsPath,
    path.join(override, 'node_modules', 'hyperframes', 'dist', 'cli.js'),
    'cliJsPath 应随 runtimeDir 覆盖',
  )
  assert.ok(
    paths.browserPath.startsWith(override),
    '未显式覆盖的 browserPath 应落在被覆盖的 runtimeDir 内',
  )
})

test('resolveRuntimePaths keeps per-binary env overrides above runtime dir', () => {
  const paths = resolveRuntimePaths({
    env: {
      HYPERFRAMES_RUNTIME_DIR: '/dev/vendor/render-runtime',
      HYPERFRAMES_FFMPEG_PATH: '/custom/ffmpeg',
    },
    resourcesDir: '/res',
  })
  assert.equal(paths.ffmpegPath, '/custom/ffmpeg', '单文件覆盖优先于目录覆盖')
})

// ── 随包工具链进 PATH（2026-10-19 实测缺陷守卫） ──────────────────────────
//
// 背景：ffmpeg/ffprobe 随包分发，但本机终端（os_terminal）的 PATH 里没有它们。
// 小钰出片后想用 ffprobe 自检成片，连续 18 次找不到命令 → 撞工具迭代上限中断，
// 自检未完成。修法：运行时目录（唯一权威来源）接进 os worker 的 PATH。

test('withRuntimeOnPath prepends the bundled runtime dir', () => {
  const runtimeDir = process.platform === 'win32' ? 'D:\\app\\resources\\render-runtime' : '/app/rr'
  const env = { PATH: ['/usr/bin', '/bin'].join(path.delimiter) }
  const out = withRuntimeOnPath({ env, runtimeDir })
  const parts = out.PATH.split(path.delimiter)
  assert.equal(parts[0], runtimeDir, '运行时目录必须在 PATH 最前（用户已有同名工具时以随包版本为准）')
  assert.equal(parts.length, 3, '原有 PATH 条目必须全部保留')
})

test('withRuntimeOnPath is idempotent and tolerant of empty inputs', () => {
  const runtimeDir = process.platform === 'win32' ? 'D:\\rr' : '/rr'
  const once = withRuntimeOnPath({ env: { PATH: '/usr/bin' }, runtimeDir })
  const twice = withRuntimeOnPath({ env: { PATH: once.PATH }, runtimeDir })
  assert.equal(twice.PATH, once.PATH, '重复调用不得叠加同一目录')
  assert.equal(withRuntimeOnPath({ env: {}, runtimeDir: '' }).PATH, '', '无运行时目录时不改动 PATH')
  assert.equal(withRuntimeOnPath({ env: { PATH: '/usr/bin' }, runtimeDir: '' }).PATH, '/usr/bin')
})
