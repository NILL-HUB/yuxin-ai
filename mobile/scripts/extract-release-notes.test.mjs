import { test } from 'node:test'
import assert from 'node:assert/strict'

import { extractReleaseNotes } from './extract-release-notes.mjs'

const NOTES = `## 0.1.7

- 新版本内容 A
- 新版本内容 B

## 0.1.6

- 旧版本内容 C
`

test('extracts the exact version section', () => {
  assert.equal(
    extractReleaseNotes(NOTES, '0.1.7'),
    '- 新版本内容 A\n- 新版本内容 B',
  )
})

test('stops at the next version heading', () => {
  assert.equal(extractReleaseNotes(NOTES, '0.1.6'), '- 旧版本内容 C')
})

test('returns empty for an unknown version', () => {
  assert.equal(extractReleaseNotes(NOTES, '9.9.9'), '')
})

test('does not treat a version prefix as a match', () => {
  assert.equal(extractReleaseNotes(NOTES, '0.1'), '')
})

test('returns empty for empty input', () => {
  assert.equal(extractReleaseNotes('', '0.1.7'), '')
  assert.equal(extractReleaseNotes(NOTES, ''), '')
})
