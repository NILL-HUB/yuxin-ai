const { test, afterEach } = require('node:test')
const assert = require('node:assert')
const {
  configureUpdater,
  normalizeReleaseNotes,
  fetchUpdateManifest,
} = require('../updater')
const updater = require('../updater')

const originalFetch = globalThis.fetch

function stubFetch(handler) {
  globalThis.fetch = async (url, options) => handler(url, options)
}

function stubAutoUpdater(overrides = {}) {
  const stub = {
    autoDownload: false,
    autoInstallOnAppQuit: false,
    on() {},
    setFeedURL() {},
    checkForUpdatesAndNotify: async () => ({}),
    ...overrides,
  }
  updater.__setAutoUpdater(stub)
  return stub
}

afterEach(() => {
  globalThis.fetch = originalFetch
  configureUpdater({ getApiBase: null })
  updater.__setAutoUpdater(null)
  updater.__setManualCheckTimeoutMs(20 * 1000)
})

test('normalizeReleaseNotes keeps strings and trims them', () => {
  assert.equal(normalizeReleaseNotes('  a\nb  '), 'a\nb')
})

test('normalizeReleaseNotes drops maintenance preamble before the first version', () => {
  const raw = [
    '# 更新历程',
    '',
    '> 本文件由 electron-builder 在 npm run dist 时读取',
    '> 每次发版前更新本文件',
    '',
    '## 0.1.56',
    '',
    '- 修复 A',
    '',
    '## 0.1.55',
    '',
    '- 新增 B',
  ].join('\n')
  assert.equal(
    normalizeReleaseNotes(raw),
    '## 0.1.56\n\n- 修复 A\n\n## 0.1.55\n\n- 新增 B',
  )
})

test('normalizeReleaseNotes joins version notes into lines', () => {
  assert.equal(
    normalizeReleaseNotes([
      { version: '0.1.1', note: 'A' },
      { version: '0.1.0', note: 'B' },
    ]),
    'A\nB',
  )
})

test('normalizeReleaseNotes returns empty for null and undefined', () => {
  assert.equal(normalizeReleaseNotes(null), '')
  assert.equal(normalizeReleaseNotes(undefined), '')
})

test('fetchUpdateManifest returns null without an api base resolver', async () => {
  configureUpdater({})
  assert.equal(await fetchUpdateManifest(), null)
})

test('fetchUpdateManifest reads the gate manifest and trims the feed url', async () => {
  configureUpdater({ getApiBase: () => 'https://openllm.cloud/api' })
  let requested = ''
  stubFetch((url) => {
    requested = url
    return {
      ok: true,
      json: async () => ({
        code: 'success',
        data: { enabled: true, feed_url: 'https://openllm.cloud/desktop-updates/' },
      }),
    }
  })

  const manifest = await fetchUpdateManifest()

  assert.equal(requested, 'https://openllm.cloud/api/desktop/update-manifest')
  assert.deepEqual(manifest, {
    enabled: true,
    feed_url: 'https://openllm.cloud/desktop-updates',
  })
})

test('fetchUpdateManifest reports disabled when the admin turns pushing off', async () => {
  configureUpdater({ getApiBase: () => 'https://openllm.cloud/api' })
  stubFetch(() => ({
    ok: true,
    json: async () => ({ code: 'success', data: { enabled: false, feed_url: '' } }),
  }))

  assert.deepEqual(await fetchUpdateManifest(), { enabled: false, feed_url: '' })
})

test('fetchUpdateManifest falls back to null when the endpoint is unreachable', async () => {
  configureUpdater({ getApiBase: () => 'https://openllm.cloud/api' })
  stubFetch(() => {
    throw new Error('network down')
  })

  assert.equal(await fetchUpdateManifest(), null)
})

test('fetchUpdateManifest falls back to null on a non-ok response', async () => {
  configureUpdater({ getApiBase: () => 'https://openllm.cloud/api' })
  stubFetch(() => ({ ok: false, status: 503, json: async () => ({}) }))

  assert.equal(await fetchUpdateManifest(), null)
})

test('manual check reports disabled instead of hanging when pushing is off', async () => {
  // 2026-10-13 实测缺陷回归：update_enabled=false（默认）时手动检查被静默跳过，
  // 前端等不到 desktop:update-status → 按钮永久停在「正在检查更新」。
  const statuses = []
  stubAutoUpdater()
  updater.setupUpdater({ onStatus: (status, payload) => statuses.push({ status, payload }) })
  configureUpdater({ getApiBase: () => 'https://openllm.cloud/api' })
  stubFetch(() => ({
    ok: true,
    json: async () => ({ code: 'success', data: { enabled: false, feed_url: '' } }),
  }))

  await updater.checkForUpdates({ manual: true })

  assert.deepEqual(statuses, [{ status: 'disabled', payload: { manual: true } }])
})

test('automatic check stays silent when pushing is off', async () => {
  // 自动巡检无 UI 消费方且每天触发：disabled 不回推，避免噪音
  const statuses = []
  stubAutoUpdater()
  updater.setupUpdater({ onStatus: (status) => statuses.push(status) })
  configureUpdater({ getApiBase: () => 'https://openllm.cloud/api' })
  stubFetch(() => ({
    ok: true,
    json: async () => ({ code: 'success', data: { enabled: false, feed_url: '' } }),
  }))

  await updater.checkForUpdates({ manual: false })

  assert.deepEqual(statuses, [])
})

test('manual check applies the admin feed url before checking', async () => {
  const calls = []
  stubAutoUpdater({
    setFeedURL: (options) => calls.push(options),
    checkForUpdatesAndNotify: async () => {
      calls.push('check')
    },
  })
  updater.setupUpdater({ onStatus: () => {} })
  configureUpdater({ getApiBase: () => 'https://openllm.cloud/api' })
  stubFetch(() => ({
    ok: true,
    json: async () => ({ code: 'success', data: { enabled: true, feed_url: 'https://cdn.example.com/updates/' } }),
  }))

  await updater.checkForUpdates({ manual: true })

  assert.deepEqual(calls[0], { provider: 'generic', url: 'https://cdn.example.com/updates' })
  assert.equal(calls[1], 'check')
})

test('manual check watchdog reports timeout when no terminal status arrives', async () => {
  // 网络挂起场景：electron-updater 长时间无任何事件，看门狗必须兜底回推失败
  const statuses = []
  stubAutoUpdater({ checkForUpdatesAndNotify: () => new Promise(() => {}) })
  updater.__setManualCheckTimeoutMs(30)
  updater.setupUpdater({ onStatus: (status, payload) => statuses.push({ status, payload }) })
  configureUpdater({ getApiBase: () => 'https://openllm.cloud/api' })
  stubFetch(() => ({
    ok: true,
    json: async () => ({ code: 'success', data: { enabled: true, feed_url: '' } }),
  }))

  await updater.checkForUpdates({ manual: true })
  await new Promise((resolve) => setTimeout(resolve, 80))

  assert.deepEqual(statuses, [{ status: 'error', payload: { manual: true, reason: 'timeout' } }])
})

test('manual check returns error status when the updater binary is unavailable', async () => {
  const statuses = []
  updater.__setAutoUpdater(null)
  updater.setupUpdater({ onStatus: (status, payload) => statuses.push({ status, payload }) })

  await updater.checkForUpdates({ manual: true })

  assert.deepEqual(statuses, [{ status: 'error', payload: { manual: true, reason: 'updater_disabled' } }])
})
