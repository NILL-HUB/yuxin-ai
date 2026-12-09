const assert = require('node:assert/strict')
const fs = require('node:fs')
const os = require('node:os')
const path = require('node:path')
const test = require('node:test')

const {
  DEFAULT_MODE,
  WIDGET,
  defaultWidgetPosition,
  WIDGET_STATUS_PEEK_MAX,
  loadAppMode,
  normalizeMode,
  sanitizeStatusPeek,
  sanitizeWidgetBackground,
  sanitizeWidgetPosition,
  saveAppMode,
} = require('../app-mode')

const primary = { workArea: { x: 0, y: 0, width: 1920, height: 1040 } }
const secondary = { workArea: { x: 1920, y: 0, width: 1280, height: 900 } }

test('normalizeMode：未知值回落默认（widget）', () => {
  assert.equal(normalizeMode('full'), 'full')
  assert.equal(normalizeMode('widget'), 'widget')
  assert.equal(normalizeMode('nope'), DEFAULT_MODE)
  assert.equal(normalizeMode(undefined), DEFAULT_MODE)
})

test('defaultWidgetPosition：主屏顶部居中', () => {
  const position = defaultWidgetPosition(primary)
  assert.equal(position.y, 12)
  assert.equal(position.x, Math.round((1920 - WIDGET.width) / 2))
})

test('sanitizeWidgetPosition：保留可见位置，越界回落默认', () => {
  const kept = sanitizeWidgetPosition({ x: 100, y: 200 }, [primary])
  assert.deepEqual(kept, { x: 100, y: 200 })

  const offscreen = sanitizeWidgetPosition({ x: 9000, y: 9000 }, [primary])
  assert.deepEqual(offscreen, defaultWidgetPosition(primary))

  const noDisplays = sanitizeWidgetPosition({ x: 3, y: 4 }, null)
  assert.deepEqual(noDisplays, defaultWidgetPosition(null))
})

test('sanitizeWidgetPosition：跨屏（第二块屏）仍算可见', () => {
  const kept = sanitizeWidgetPosition({ x: 2000, y: 40 }, [primary, secondary])
  assert.deepEqual(kept, { x: 2000, y: 40 })
})

test('loadAppMode：缺失/损坏文件按默认（widget、未选择、未完成教程）', () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'app-mode-'))
  const missing = loadAppMode(path.join(dir, 'missing.json'))
  assert.deepEqual(missing, {
    mode: 'widget',
    chosen: false,
    tutorialDone: false,
    widgetPinned: true,
    widgetPosition: null,
    widgetSize: { width: 560, height: 780 },
    // 2026-12-03 新增：展开态与面板透明度（缺省收起 + 不透明）
    widgetExpanded: false,
    widgetBackground: 1,
    // 2026-12-10 新增：语音唤醒（默认关闭 + 默认唤醒词「小钰小钰」）
    wakeEnabled: false,
    wakeKeyword: '小钰小钰',
  })

  const brokenPath = path.join(dir, 'broken.json')
  fs.writeFileSync(brokenPath, '{oops', 'utf-8')
  assert.equal(loadAppMode(brokenPath).mode, 'widget')
})

test('saveAppMode / loadAppMode：往返一致且规范化坐标', () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'app-mode-'))
  const filePath = path.join(dir, 'app-mode.json')
  assert.equal(
    saveAppMode(filePath, {
      mode: 'full',
      chosen: true,
      tutorialDone: true,
      widgetPosition: { x: 12.6, y: -3.2 },
    }),
    true,
  )
  assert.deepEqual(loadAppMode(filePath), {
    mode: 'full',
    chosen: true,
    tutorialDone: true,
    widgetPinned: true,
    widgetPosition: { x: 13, y: -3 },
    widgetSize: { width: 560, height: 780 },
    // 2026-12-03 新增：展开态与面板透明度（缺省收起 + 不透明）
    widgetExpanded: false,
    widgetBackground: 1,
    // 2026-12-10 新增：语音唤醒（默认关闭 + 默认唤醒词「小钰小钰」）
    wakeEnabled: false,
    wakeKeyword: '小钰小钰',
  })
})

test('widgetPinned：默认置顶，显式关闭才取消', () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'app-mode-'))
  const pinnedPath = path.join(dir, 'pinned.json')
  saveAppMode(pinnedPath, { mode: 'widget', widgetPinned: true })
  assert.equal(loadAppMode(pinnedPath).widgetPinned, true)

  const unpinnedPath = path.join(dir, 'unpinned.json')
  saveAppMode(unpinnedPath, { mode: 'widget', widgetPinned: false })
  assert.equal(loadAppMode(unpinnedPath).widgetPinned, false)

  // 非布尔值（脏数据）按默认置顶处理
  const dirtyPath = path.join(dir, 'dirty.json')
  saveAppMode(dirtyPath, { mode: 'widget', widgetPinned: 'nope' })
  assert.equal(loadAppMode(dirtyPath).widgetPinned, true)
})

test('sanitizeWidgetSize：记忆尺寸并夹在允许范围内', () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'app-mode-'))
  const filePath = path.join(dir, 'app-mode.json')
  saveAppMode(filePath, {
    mode: 'widget',
    chosen: true,
    tutorialDone: true,
    widgetPosition: { x: 100, y: 100 },
    widgetSize: { width: 720, height: 860 },
  })
  assert.deepEqual(loadAppMode(filePath).widgetSize, { width: 720, height: 860 })

  const clampedPath = path.join(dir, 'clamped.json')
  saveAppMode(clampedPath, { widgetSize: { width: 9999, height: 100 } })
  assert.deepEqual(loadAppMode(clampedPath).widgetSize, { width: 900, height: 540 })
})


test('sanitizeStatusPeek：负值归零、上限夹紧（悬停列表高度）', () => {
  assert.equal(sanitizeStatusPeek(0), 0)
  assert.equal(sanitizeStatusPeek(-40), 0)
  assert.equal(sanitizeStatusPeek('nope'), 0)
  assert.equal(sanitizeStatusPeek(58.6), 59)
  assert.equal(sanitizeStatusPeek(9999), WIDGET_STATUS_PEEK_MAX)
})

test('sanitizeWidgetBackground：钳在 0–1（0 = 纯毛玻璃，文字仍可读）', () => {
  // 缺省/非法值 → 完整主题底色
  assert.equal(sanitizeWidgetBackground(undefined), 1)
  assert.equal(sanitizeWidgetBackground(null), 1)
  assert.equal(sanitizeWidgetBackground('nope'), 1)
  assert.equal(sanitizeWidgetBackground(NaN), 1)
  // 正常区间原样保留（保留两位小数）
  assert.equal(sanitizeWidgetBackground(0.5), 0.5)
  assert.equal(sanitizeWidgetBackground(0.555), 0.56)
  assert.equal(sanitizeWidgetBackground(1), 1)
  // 下限 0：背景填充完全消失（只留模糊+边框+高光），文字不受影响所以允许
  assert.equal(sanitizeWidgetBackground(0), 0)
  assert.equal(sanitizeWidgetBackground(-1), 0)
  // 上限钳位
  assert.equal(sanitizeWidgetBackground(2), 1)
})

test('展开态与背景填充随 app-mode 落盘并可读回', () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'app-mode-'))
  const filePath = path.join(dir, 'app-mode.json')
  saveAppMode(filePath, {
    mode: 'widget',
    chosen: true,
    tutorialDone: true,
    widgetExpanded: true,
    widgetBackground: 0.4,
  })
  const loaded = loadAppMode(filePath)
  assert.equal(loaded.widgetExpanded, true)
  assert.equal(loaded.widgetBackground, 0.4)

  // 老配置没有这两个字段时回到默认（收起、不透明）
  const legacyPath = path.join(dir, 'legacy.json')
  saveAppMode(legacyPath, { mode: 'widget', chosen: true })
  const legacy = loadAppMode(legacyPath)
  assert.equal(legacy.widgetExpanded, false)
  assert.equal(legacy.widgetBackground, 1)
})
