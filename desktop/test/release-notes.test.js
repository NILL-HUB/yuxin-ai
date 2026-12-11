const { test } = require('node:test')
const assert = require('node:assert')
const fs = require('node:fs')
const path = require('node:path')

// 发版说明会被 electron-builder 原样写进 latest.yml 的 releaseNotes，
// 客户端「发现新版本」弹窗直接展示。2026-12-11 0.1.56 实测：文件头部的
// 维护说明（electron-builder 用法 / 每次发版前更新）整段泄露给了用户。
// 这里既守住当前文件内容，也守住打包配置仍然指向它。
const root = path.join(__dirname, '..')
const pkg = require(path.join(root, 'package.json'))
const relative = pkg.build && pkg.build.releaseInfo && pkg.build.releaseInfo.releaseNotesFile

test('发版说明文件存在且由 build.releaseInfo 指向', () => {
  assert.ok(relative, 'package.json 缺少 build.releaseInfo.releaseNotesFile')
  assert.ok(fs.existsSync(path.join(root, relative)), `发版说明文件不存在：${relative}`)
})

test('发版说明只保留用户可见内容，不含内部维护标记', () => {
  const notes = fs.readFileSync(path.join(root, relative), 'utf-8')
  for (const marker of [
    'electron-builder',
    'releaseNotesFile',
    'npm run dist',
    '每次发版前更新',
  ]) {
    assert.ok(!notes.includes(marker), `发版说明包含内部维护说明：${marker}`)
  }
  assert.match(notes, /^#{2,3}\s*\d+\.\d+\.\d+/m, '发版说明缺少版本小节（如 ## 0.1.56）')
  const latestVersion = notes.match(/^#{2,3}\s*(\d+\.\d+\.\d+)/m)
  assert.equal(
    latestVersion && latestVersion[1],
    pkg.version,
    `发版说明首个版本应与 package.json 的 ${pkg.version} 一致`
  )
})
