const fs = require('node:fs')
const path = require('node:path')

function createCredentialStore({ filePath, safeStorage } = {}) {
  const storage = safeStorage || null
  const target = filePath || ''

  function save(accessToken) {
    if (!accessToken || !storage || !target) return false
    try {
      const encrypted = storage.encryptString(String(accessToken))
      fs.mkdirSync(path.dirname(target), { recursive: true })
      fs.writeFileSync(target, encrypted)
      return true
    } catch {
      return false
    }
  }

  function load() {
    if (!storage || !target || !fs.existsSync(target)) return null
    try {
      const buf = fs.readFileSync(target)
      return storage.decryptString(buf)
    } catch (err) {
      // 静默返回 null 会让「桌面端明明登录了却一直说未连接」无从排查
      // （2026-10-14 实测：注册被 no_credential 跳过，日志里一行线索都没有）。
      console.warn(`[desktop] 读取本机凭证失败（按未登录处理）: ${err && err.message ? err.message : err}`)
      return null
    }
  }

  function clear() {
    if (target && fs.existsSync(target)) {
      try {
        fs.unlinkSync(target)
      } catch {
        /* ignore */
      }
    }
  }

  return { save, load, clear }
}

module.exports = { createCredentialStore }
