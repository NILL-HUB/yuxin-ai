'use strict'

/**
 * 桌面端本机文件服务（纯函数，便于 node:test 覆盖）。
 *
 * 本机文件只在用户电脑上：文件中心/本机知识库的目录浏览、复制、stat、删除
 * 都由桌面端处理，服务端不接收字节。所有路径必须落在明确 root 内，
 * 越界统一返回 path_outside_local_kb_root。
 */

const fs = require('node:fs')
const path = require('node:path')

const { resolveLocalKbRoot } = require('./platform-works')

const FILE_CENTER_DIR_NAME = '文件中心'

function resolveFileCenterRoot(documentsDir) {
  const kbRoot = resolveLocalKbRoot(documentsDir)
  return kbRoot ? path.join(kbRoot, FILE_CENTER_DIR_NAME) : ''
}

function _normalize(value) {
  const resolved = path.resolve(String(value || ''))
  return process.platform === 'win32' ? resolved.toLowerCase() : resolved
}

function isInsideRoot(root, target) {
  if (!root || !target) return false
  const normalizedRoot = _normalize(root)
  const normalizedTarget = _normalize(target)
  if (normalizedTarget === normalizedRoot) return true
  const prefix = normalizedRoot.endsWith(path.sep) ? normalizedRoot : normalizedRoot + path.sep
  return normalizedTarget.startsWith(prefix)
}

function ensureDir(directory) {
  fs.mkdirSync(directory, { recursive: true })
  return directory
}

function statPath(root, target) {
  if (!isInsideRoot(root, target)) {
    return { ok: false, error: 'path_outside_local_kb_root' }
  }
  const resolved = path.resolve(String(target))
  if (!fs.existsSync(resolved)) {
    return { ok: true, exists: false, path: resolved }
  }
  const stat = fs.statSync(resolved)
  return {
    ok: true,
    exists: true,
    path: resolved,
    size: stat.size,
    mtime: stat.mtimeMs,
    is_dir: stat.isDirectory(),
  }
}

function listEntries(root, directory) {
  const dir = path.resolve(String(directory || root || ''))
  if (!isInsideRoot(root, dir)) {
    return { ok: false, error: 'path_outside_local_kb_root' }
  }
  ensureDir(dir)
  const entries = fs
    .readdirSync(dir, { withFileTypes: true })
    .map((dirent) => {
      const fullPath = path.join(dir, dirent.name)
      let stat = null
      try {
        stat = fs.statSync(fullPath)
      } catch {
        // 文件在列目录与 stat 之间被移动/删除：跳过，不打断整个列表
        return null
      }
      return {
        name: dirent.name,
        path: fullPath,
        size: stat.size,
        mtime: stat.mtimeMs,
        is_dir: dirent.isDirectory(),
      }
    })
    .filter(Boolean)
    .sort((a, b) => Number(b.is_dir) - Number(a.is_dir) || a.name.localeCompare(b.name))
  return { ok: true, directory: dir, entries }
}

function uniquePath(directory, filename) {
  const ext = path.extname(filename)
  const stem = filename.slice(0, filename.length - ext.length)
  let candidate = path.join(directory, filename)
  let index = 1
  while (fs.existsSync(candidate)) {
    candidate = path.join(directory, `${stem}(${index})${ext}`)
    index += 1
  }
  return candidate
}

function copyInto(root, sourcePath, targetDir) {
  const source = path.resolve(String(sourcePath || ''))
  if (!fs.existsSync(source) || !fs.statSync(source).isFile()) {
    return { ok: false, error: 'source_missing' }
  }
  const dir = path.resolve(String(targetDir || root || ''))
  if (!isInsideRoot(root, dir)) {
    return { ok: false, error: 'path_outside_local_kb_root' }
  }
  ensureDir(dir)
  const target = uniquePath(dir, path.basename(source))
  fs.copyFileSync(source, target)
  const stat = fs.statSync(target)
  return { ok: true, path: target, name: path.basename(target), size: stat.size }
}

module.exports = {
  FILE_CENTER_DIR_NAME,
  resolveFileCenterRoot,
  isInsideRoot,
  ensureDir,
  statPath,
  listEntries,
  copyInto,
}
