'use strict'

const assert = require('node:assert/strict')
const fs = require('node:fs')
const os = require('node:os')
const path = require('node:path')
const test = require('node:test')

const localFile = require('../local-file-service')

function _tempDir() {
  return fs.mkdtempSync(path.join(os.tmpdir(), 'local-file-service-'))
}

test('resolveFileCenterRoot puts 文件中心 under 钰见我本地素材', () => {
  const docs = _tempDir()
  const root = localFile.resolveFileCenterRoot(docs)
  assert.equal(root, path.join(docs, '钰见我本地素材', '文件中心'))
  assert.equal(localFile.resolveFileCenterRoot(''), '')
})

test('listEntries returns files/dirs with size and rejects outside root', () => {
  const root = _tempDir()
  const dir = path.join(root, '文件中心')
  fs.mkdirSync(dir, { recursive: true })
  fs.writeFileSync(path.join(dir, 'a.txt'), 'hello')
  fs.mkdirSync(path.join(dir, 'sub'))

  const result = localFile.listEntries(root, dir)
  assert.equal(result.ok, true)
  assert.equal(result.directory, dir)
  assert.deepEqual(
    result.entries.map((entry) => entry.name),
    ['sub', 'a.txt'],
  )
  assert.equal(result.entries.find((entry) => entry.name === 'a.txt').size, 5)

  const outside = localFile.listEntries(root, path.join(root, '..'))
  assert.equal(outside.ok, false)
  assert.equal(outside.error, 'path_outside_local_kb_root')
})

test('statPath reports missing/existing and blocks traversal', () => {
  const root = _tempDir()
  const target = path.join(root, 'demo.txt')
  assert.deepEqual(localFile.statPath(root, target), {
    ok: true,
    exists: false,
    path: target,
  })

  fs.writeFileSync(target, 'x')
  const stat = localFile.statPath(root, target)
  assert.equal(stat.ok, true)
  assert.equal(stat.exists, true)
  assert.equal(stat.size, 1)
  assert.equal(stat.is_dir, false)

  const outside = localFile.statPath(root, path.join(root, '..', 'escape.txt'))
  assert.equal(outside.ok, false)
})

test('copyInto copies locally and de-duplicates names', () => {
  const root = _tempDir()
  const dir = path.join(root, '文件中心')
  const source = path.join(_tempDir(), 'clip.mp4')
  fs.writeFileSync(source, 'video-bytes')

  const first = localFile.copyInto(root, source, dir)
  assert.equal(first.ok, true)
  assert.equal(first.name, 'clip.mp4')
  assert.equal(first.size, 11)

  const second = localFile.copyInto(root, source, dir)
  assert.equal(second.ok, true)
  assert.equal(second.name, 'clip(1).mp4')

  const outside = localFile.copyInto(root, source, path.join(_tempDir(), 'elsewhere'))
  assert.equal(outside.ok, false)
  assert.equal(outside.error, 'path_outside_local_kb_root')

  const missing = localFile.copyInto(root, path.join(root, 'missing.mp4'), dir)
  assert.equal(missing.ok, false)
  assert.equal(missing.error, 'source_missing')
})
