#!/usr/bin/env node
/**
 * 从 mobile/release-notes.md 提取指定版本的更新说明（App 更新公告）。
 *
 * 用法：node mobile/scripts/extract-release-notes.mjs <release-notes.md> <version>
 * 输出：该版本小节正文（不含 `## x.y.z` 标题）；找不到版本时输出空串。
 *
 * 为什么单独抽出来：release.sh 要把它写进 latest.json 的 notes，App 更新弹窗
 * 直接展示。之前脚本固定写 notes=""，发版后用户永远看不到更新内容。
 */
import fs from 'node:fs'

const escapeRegExp = (value) => String(value).replace(/[.*+?^${}()|[\]\\]/g, '\\$&')

export const extractReleaseNotes = (text, version) => {
  const target = String(version || '').trim()
  if (!target) return ''
  const lines = String(text || '').split(/\r?\n/)
  const heading = new RegExp(`^##\\s+${escapeRegExp(target)}\\s*$`)
  const nextHeading = /^##\s+/
  const start = lines.findIndex((line) => heading.test(line.trim()))
  if (start < 0) return ''
  const body = []
  for (let index = start + 1; index < lines.length; index += 1) {
    if (nextHeading.test(lines[index].trim())) break
    body.push(lines[index])
  }
  return body.join('\n').trim()
}

if (process.argv[1] && process.argv[1].endsWith('extract-release-notes.mjs')) {
  const [, , file, version] = process.argv
  if (!file || !version) {
    console.error('用法: node extract-release-notes.mjs <release-notes.md> <version>')
    process.exit(1)
  }
  process.stdout.write(extractReleaseNotes(fs.readFileSync(file, 'utf-8'), version))
}
