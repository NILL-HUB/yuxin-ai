const { test } = require('node:test')
const assert = require('node:assert')
const path = require('node:path')
const os = require('node:os')
const fs = require('node:fs')
const { loadServerConfig } = require('../server-config')

const ENTRY_ORIGIN = 'https://entry.example.com'

test('loads remote config and caches it', async () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'scfg-ok-'))
  const cachePath = path.join(dir, 'server-config.json')
  const cfg = await loadServerConfig({
    entryOrigin: ENTRY_ORIGIN,
    cachePath,
    fetchImpl: async () => ({
      ok: true,
      json: async () => ({
        code: 'success',
        data: { app_name: '钰见我', api_origin: 'https://cloud.example.com', api_prefix: '/api' },
      }),
    }),
  })
  assert.equal(cfg.api_origin, 'https://cloud.example.com')
  assert.equal(cfg.api_prefix, '/api')
  assert.equal(cfg.app_name, '钰见我')
  assert.ok(fs.existsSync(cachePath))
})

test('uses cache when fetch fails', async () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'scfg-cache-'))
  const cachePath = path.join(dir, 'server-config.json')
  fs.writeFileSync(
    cachePath,
    JSON.stringify({ api_origin: 'https://cached.example.com', api_prefix: '/api', app_name: 'X' }),
  )
  const cfg = await loadServerConfig({
    entryOrigin: ENTRY_ORIGIN,
    cachePath,
    fetchImpl: async () => {
      throw new Error('offline')
    },
  })
  assert.equal(cfg.api_origin, 'https://cached.example.com')
})

test('falls back to entry origin when no cache and fetch fails', async () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'scfg-fb-'))
  const cfg = await loadServerConfig({
    entryOrigin: ENTRY_ORIGIN,
    cachePath: path.join(dir, 'none.json'),
    fetchImpl: async () => {
      throw new Error('offline')
    },
  })
  assert.equal(cfg.api_origin, ENTRY_ORIGIN)
  assert.equal(cfg.api_prefix, '/api')
})

test('resolveDefaultEntryOrigin: packaged dev build points to local backend', () => {
  const { resolveDefaultEntryOrigin, PRODUCTION_ENTRY_ORIGIN } = require('../server-config')
  const pkg = { packaged: true, env: {} }
  assert.equal(resolveDefaultEntryOrigin({ appName: '钰见我 Dev', ...pkg }), 'http://127.0.0.1')
  assert.equal(
    resolveDefaultEntryOrigin({ appName: 'yujianwo-desktop-dev', ...pkg }),
    'http://127.0.0.1',
  )
  assert.equal(resolveDefaultEntryOrigin({ appName: '钰见我', ...pkg }), PRODUCTION_ENTRY_ORIGIN)
  assert.equal(
    resolveDefaultEntryOrigin({ appName: 'yujianwo-desktop', ...pkg }),
    PRODUCTION_ENTRY_ORIGIN,
  )
})

test('resolveDefaultEntryOrigin: packaged builds ignore env override', () => {
  const { resolveDefaultEntryOrigin, PRODUCTION_ENTRY_ORIGIN } = require('../server-config')
  // 安装包不受残留环境变量影响（explorer 旧环境块问题）
  assert.equal(
    resolveDefaultEntryOrigin({
      appName: 'yujianwo-desktop',
      packaged: true,
      env: { DESKTOP_ENTRY_ORIGIN: 'http://127.0.0.1' },
    }),
    PRODUCTION_ENTRY_ORIGIN,
  )
  assert.equal(
    resolveDefaultEntryOrigin({
      appName: 'yujianwo-desktop-dev',
      packaged: true,
      env: { DESKTOP_ENTRY_ORIGIN: 'https://yjwai.cn' },
    }),
    'http://127.0.0.1',
  )
})

test('resolveDefaultEntryOrigin: dev mode (not packaged) honors env override', () => {
  const { resolveDefaultEntryOrigin } = require('../server-config')
  assert.equal(
    resolveDefaultEntryOrigin({
      appName: 'yujianwo-desktop',
      packaged: false,
      env: { DESKTOP_ENTRY_ORIGIN: 'http://10.0.0.2:8080' },
    }),
    'http://10.0.0.2:8080',
  )
  assert.equal(
    resolveDefaultEntryOrigin({ appName: 'yujianwo-desktop', packaged: false, env: {} }),
    'https://yjwai.cn',
  )
})
