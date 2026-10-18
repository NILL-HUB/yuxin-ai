const { test } = require('node:test')
const assert = require('node:assert')
const fs = require('node:fs')
const os = require('node:os')
const path = require('node:path')
const { execFileSync, spawnSync } = require('node:child_process')

const SCRIPT = path.join(__dirname, '..', 'scripts', 'stage-render-runtime.js')
const {
  checkFfmpegCapabilities,
  _isForeignPlatformDir,
  _resolveBrowserDir,
} = require(SCRIPT)

function mkTmp(prefix) {
  return fs.mkdtempSync(path.join(os.tmpdir(), prefix))
}

// 造一个「源目录」：node_modules + Chromium 整目录 + ffmpeg/ffprobe
function makeSource({ withBrowser = true, withFfmpeg = true } = {}) {
  const src = mkTmp('stage-src-')
  const nm = path.join(src, 'node_modules')
  fs.mkdirSync(nm, { recursive: true })

  // hyperframes CLI（stage 产物自验要求 cli.js 存在；夹具给假文件）
  fs.mkdirSync(path.join(nm, 'hyperframes', 'dist'), { recursive: true })
  fs.writeFileSync(path.join(nm, 'hyperframes', 'dist', 'cli.js'), '//cli')

  // 容器来源的 linux 原生包（应被裁掉）
  fs.mkdirSync(path.join(nm, '@esbuild', 'linux-x64'), { recursive: true })
  fs.mkdirSync(path.join(nm, '@img', 'sharp-linux-x64'), { recursive: true })
  fs.mkdirSync(path.join(nm, '@img', 'sharp-libvips-linux-x64'), { recursive: true })
  // 跨平台包（无平台分段）不该被误删
  fs.mkdirSync(path.join(nm, '@img', 'colour'), { recursive: true })
  fs.writeFileSync(path.join(nm, '@img', 'colour', 'index.js'), 'c')

  const browser = path.join(src, 'browser')
  if (withBrowser) {
    fs.mkdirSync(path.join(browser, 'locales'), { recursive: true })
    fs.writeFileSync(path.join(browser, 'chrome-headless-shell.exe'), 'exe')
    fs.writeFileSync(path.join(browser, 'icudtl.dat'), 'icu')
    fs.writeFileSync(path.join(browser, 'libEGL.dll'), 'dll')
    fs.writeFileSync(path.join(browser, 'headless_lib_data.pak'), 'pak')
  }

  if (withFfmpeg) {
    fs.writeFileSync(path.join(src, 'ffmpeg.exe'), 'ff')
    fs.writeFileSync(path.join(src, 'ffprobe.exe'), 'fp')
  }
  return { src, browser }
}

function makeWin32Modules() {
  const w = mkTmp('stage-w32-')
  fs.mkdirSync(path.join(w, '@esbuild', 'win32-x64'), { recursive: true })
  fs.writeFileSync(path.join(w, '@esbuild', 'win32-x64', 'esbuild.exe'), 'e')
  fs.mkdirSync(path.join(w, '@img', 'sharp-win32-x64'), { recursive: true })
  fs.writeFileSync(path.join(w, '@img', 'sharp-win32-x64', 'sharp.node'), 's')
  return w
}

function runScript(env) {
  return execFileSync(process.execPath, [SCRIPT], {
    env: {
      ...process.env,
      // 假 exe 无法真正探测能力，测试中跳过（能力探测由单测覆盖）
      RENDER_RUNTIME_SKIP_BINARY_PROBE: '1',
      ...env,
    },
    encoding: 'utf-8',
  })
}

test('stage script exists and is runnable', () => {
  assert.ok(fs.existsSync(SCRIPT), 'stage-render-runtime.js 不存在')
})

test('stage script rejects by default when composition source is absent', () => {
  // 2026-10-16 治本：缺源默认**报错退出**——静默跳过会产出"点了渲染就失败"的
  // 安装包（历史事故：安装包 render-runtime 只有 ffmpeg/ffprobe）。
  const dir = mkTmp('stage-rr-')
  try {
    const res = spawnSync(process.execPath, [SCRIPT], {
      env: { ...process.env, RENDER_RUNTIME_SOURCE_DIR: dir, STAGE_TARGET_DIR: dir },
      encoding: 'utf-8',
    })
    assert.notStrictEqual(res.status, 0, '缺源必须阻断打包（默认）')
    assert.match(res.stdout + res.stderr + '', /源缺失|RENDER_RUNTIME_SOURCE_DIR/)
    assert.match(res.stdout + res.stderr + '', /ALLOW_MISSING_RENDER_RUNTIME/, '报错应给出显式降级开关')
  } finally {
    fs.rmSync(dir, { recursive: true, force: true })
  }
})

test('stage script skips gracefully only with explicit ALLOW_MISSING_RENDER_RUNTIME=1', () => {
  // 显式接受降级包（如只出 UI-only 测试包）时才允许跳过
  const dir = mkTmp('stage-rr-')
  try {
    const res = spawnSync(process.execPath, [SCRIPT], {
      env: {
        ...process.env,
        RENDER_RUNTIME_SOURCE_DIR: dir,
        STAGE_TARGET_DIR: dir,
        ALLOW_MISSING_RENDER_RUNTIME: '1',
      },
      encoding: 'utf-8',
    })
    assert.strictEqual(res.status, 0, '显式降级时不应阻断打包')
    assert.match(res.stdout + res.stderr + '', /skip|跳过|未找到/i)
  } finally {
    fs.rmSync(dir, { recursive: true, force: true })
  }
})

test('stage script prunes non-target onnxruntime platforms', () => {
  // 断言：onnxruntime 仅保留 win32；linux 原生包被裁；win32 原生包被 overlay
  const { src, browser } = makeSource()
  const dst = mkTmp('stage-dst-')
  const win32 = makeWin32Modules()
  try {
    const napi = path.join(src, 'node_modules', 'onnxruntime-node', 'bin', 'napi-v3')
    for (const p of ['win32', 'linux', 'darwin']) {
      fs.mkdirSync(path.join(napi, p, 'x64'), { recursive: true })
      fs.writeFileSync(path.join(napi, p, 'x64', 'onnxruntime_binding.node'), 'x')
    }

    runScript({
      RENDER_RUNTIME_SOURCE_DIR: src,
      STAGE_TARGET_DIR: dst,
      RENDER_RUNTIME_WIN32_MODULES_DIR: win32,
      RENDER_RUNTIME_BROWSER_DIR: browser,
      RENDER_RUNTIME_FFMPEG_PATH: path.join(src, 'ffmpeg.exe'),
      RENDER_RUNTIME_FFPROBE_PATH: path.join(src, 'ffprobe.exe'),
      ORT_PLATFORMS: 'win32',
    })

    const outNapi = path.join(dst, 'node_modules', 'onnxruntime-node', 'bin', 'napi-v3')
    assert.ok(fs.existsSync(path.join(outNapi, 'win32')), 'win32 应保留')
    assert.ok(!fs.existsSync(path.join(outNapi, 'linux')), 'linux 应被裁剪')
    assert.ok(!fs.existsSync(path.join(outNapi, 'darwin')), 'darwin 应被裁剪')

    const outNm = path.join(dst, 'node_modules')
    assert.ok(!fs.existsSync(path.join(outNm, '@esbuild', 'linux-x64')), 'linux esbuild 应被裁掉')
    assert.ok(
      fs.existsSync(path.join(outNm, '@img', 'colour', 'index.js')),
      '无平台分段的跨平台包不应被误删',
    )
    assert.ok(
      fs.existsSync(path.join(outNm, '@esbuild', 'win32-x64', 'esbuild.exe')),
      'win32 esbuild 必须存在',
    )
  } finally {
    for (const d of [src, dst, win32]) fs.rmSync(d, { recursive: true, force: true })
  }
})

test('stage script copies Chromium as a whole directory (not just the exe)', () => {
  // 回归实测崩溃：只拷 chrome-headless-shell.exe 会因缺 icudtl.dat/*.dll/*.pak
  // 在启动时直接崩（退出码 0x80000003），故必须整目录复制
  const { src, browser } = makeSource()
  const dst = mkTmp('stage-dst-')
  const win32 = makeWin32Modules()
  try {
    runScript({
      RENDER_RUNTIME_SOURCE_DIR: src,
      STAGE_TARGET_DIR: dst,
      RENDER_RUNTIME_WIN32_MODULES_DIR: win32,
      RENDER_RUNTIME_BROWSER_DIR: browser,
      RENDER_RUNTIME_FFMPEG_PATH: path.join(src, 'ffmpeg.exe'),
      RENDER_RUNTIME_FFPROBE_PATH: path.join(src, 'ffprobe.exe'),
    })

    for (const name of [
      'chrome-headless-shell.exe',
      'icudtl.dat',
      'libEGL.dll',
      'headless_lib_data.pak',
    ]) {
      assert.ok(fs.existsSync(path.join(dst, name)), `Chromium 旁挂文件必须一并暂存：${name}`)
    }
  } finally {
    for (const d of [src, dst, win32]) fs.rmSync(d, { recursive: true, force: true })
  }
})

test('stage script accepts the browser exe path and uses its directory', () => {
  assert.equal(_resolveBrowserDir('/a/b/chrome-headless-shell.exe'), '/a/b')
  assert.equal(_resolveBrowserDir('C:\\x\\y\\chrome-headless-shell.exe'), 'C:\\x\\y')
  assert.equal(_resolveBrowserDir('/a/b'), '/a/b')
})

test('stage script stages ffmpeg/ffprobe under fixed names', () => {
  const { src, browser } = makeSource()
  const dst = mkTmp('stage-dst-')
  const win32 = makeWin32Modules()
  try {
    runScript({
      RENDER_RUNTIME_SOURCE_DIR: src,
      STAGE_TARGET_DIR: dst,
      RENDER_RUNTIME_WIN32_MODULES_DIR: win32,
      RENDER_RUNTIME_BROWSER_DIR: browser,
      RENDER_RUNTIME_FFMPEG_PATH: path.join(src, 'ffmpeg.exe'),
      RENDER_RUNTIME_FFPROBE_PATH: path.join(src, 'ffprobe.exe'),
    })
    // render-runtime.js 按固定名解析，故目标名必须是 ffmpeg.exe / ffprobe.exe
    assert.ok(fs.existsSync(path.join(dst, 'ffmpeg.exe')), 'ffmpeg.exe 必须存在')
    assert.ok(fs.existsSync(path.join(dst, 'ffprobe.exe')), 'ffprobe.exe 必须存在')
    assert.ok(fs.existsSync(path.join(dst, 'MANIFEST.json')), '应写入 MANIFEST.json')
  } finally {
    for (const d of [src, dst, win32]) fs.rmSync(d, { recursive: true, force: true })
  }
})

test('stage script fails loudly when win32 native packages are missing', () => {
  // 只有 linux 原生包时必须报错退出，而不是静默产出一个渲染必崩的安装包
  const { src, browser } = makeSource()
  const dst = mkTmp('stage-dst-')
  try {
    const res = spawnSync(process.execPath, [SCRIPT], {
      env: {
        ...process.env,
        RENDER_RUNTIME_SOURCE_DIR: src,
        STAGE_TARGET_DIR: dst,
        RENDER_RUNTIME_BROWSER_DIR: browser,
        RENDER_RUNTIME_FFMPEG_PATH: path.join(src, 'ffmpeg.exe'),
        RENDER_RUNTIME_FFPROBE_PATH: path.join(src, 'ffprobe.exe'),
        RENDER_RUNTIME_SKIP_BINARY_PROBE: '1',
      },
      encoding: 'utf-8',
    })
    assert.notStrictEqual(res.status, 0, '缺少 win32 原生包时必须失败')
    assert.match(res.stderr + res.stdout, /win32|Windows|sharp/i)
  } finally {
    fs.rmSync(src, { recursive: true, force: true })
    fs.rmSync(dst, { recursive: true, force: true })
  }
})

test('stage script fails loudly when Chromium directory is missing', () => {
  const { src } = makeSource({ withBrowser: false })
  const dst = mkTmp('stage-dst-')
  const win32 = makeWin32Modules()
  try {
    const res = spawnSync(process.execPath, [SCRIPT], {
      env: {
        ...process.env,
        RENDER_RUNTIME_SOURCE_DIR: src,
        STAGE_TARGET_DIR: dst,
        RENDER_RUNTIME_WIN32_MODULES_DIR: win32,
        RENDER_RUNTIME_FFMPEG_PATH: path.join(src, 'ffmpeg.exe'),
        RENDER_RUNTIME_FFPROBE_PATH: path.join(src, 'ffprobe.exe'),
        RENDER_RUNTIME_SKIP_BINARY_PROBE: '1',
      },
      encoding: 'utf-8',
    })
    assert.notStrictEqual(res.status, 0, '缺少 Chromium 目录时必须失败')
    assert.match(res.stderr + res.stdout, /浏览器|Chromium|browser/i)
  } finally {
    fs.rmSync(src, { recursive: true, force: true })
    fs.rmSync(dst, { recursive: true, force: true })
    fs.rmSync(win32, { recursive: true, force: true })
  }
})

test('checkFfmpegCapabilities reports missing image2pipe / libx264', () => {
  // 实测根因：Trae 构建缺 image2pipe → `Unknown input format: 'image2pipe'`；
  // playwright 构建缺 libx264 无法编码。二者都必须被拦下。
  const noImage2pipe = (args) => {
    const key = args[args.length - 1]
    if (key === '-demuxers') return ' D  image2  image2 sequence'
    if (key === '-decoders') return ' V..... mjpeg'
    if (key === '-encoders') return ' V....D libx264264'
    return ''
  }
  const missing = checkFfmpegCapabilities('/fake/ffmpeg', { run: noImage2pipe })
  assert.strictEqual(missing.length, 1)
  assert.match(missing[0], /image2pipe/)

  const noLibx264 = (args) => {
    const key = args[args.length - 1]
    if (key === '-demuxers') return ' D  image2pipe'
    if (key === '-decoders') return ' V..... mjpeg'
    if (key === '-encoders') return ' V....D h264'
    return ''
  }
  const m2 = checkFfmpegCapabilities('/fake/ffmpeg', { run: noLibx264 })
  assert.strictEqual(m2.length, 1)
  assert.match(m2[0], /libx264/)
})

test('checkFfmpegCapabilities passes for a full build', () => {
  const full = (args) => {
    const key = args[args.length - 1]
    if (key === '-demuxers') return ' D  image2pipe'
    if (key === '-decoders') return ' V..... mjpeg'
    if (key === '-encoders') return ' V....D libx264'
    return ''
  }
  assert.deepStrictEqual(checkFfmpegCapabilities('/fake/ffmpeg', { run: full }), [])
})

test('_isForeignPlatformDir keeps target platform and platform-free packages', () => {
  assert.equal(_isForeignPlatformDir('linux-x64'), true)
  assert.equal(_isForeignPlatformDir('sharp-linux-x64'), true)
  assert.equal(_isForeignPlatformDir('sharp-libvips-linux-x64'), true)
  assert.equal(_isForeignPlatformDir('sharp-win32-x64'), false)
  assert.equal(_isForeignPlatformDir('colour'), false)
})

// ── 部分暂存（2026-10-13 实测缺陷守卫） ────────────────────────────────────
//
// 背景：此前 hyperframes 源目录缺失就整体 return，**连带跳过 ffmpeg** —— 而本机出片/
// 剪辑只依赖 ffmpeg/ffprobe，导致安装包连 ffmpeg 都没有、本机能力静默不可用。
// 现三个部件各自独立：源缺失 → 告警跳过；源存在但不合格 → 直接报错。

test('stages ffmpeg even when hyperframes source is absent', () => {
  const target = mkTmp('stage-rr-partial-')
  const src = mkTmp('stage-src-ff-')
  fs.writeFileSync(path.join(src, 'ffmpeg.exe'), 'ff')
  fs.writeFileSync(path.join(src, 'ffprobe.exe'), 'fp')
  try {
    const out = runScript({
      STAGE_TARGET_DIR: target,
      // 故意不提供 RENDER_RUNTIME_SOURCE_DIR（hyperframes 源缺失）；
      // 缺源默认报错，这里显式接受降级包以验证"ffmpeg 独立暂存"能力本身
      ALLOW_MISSING_RENDER_RUNTIME: '1',
      RENDER_RUNTIME_FFMPEG_PATH: path.join(src, 'ffmpeg.exe'),
      RENDER_RUNTIME_FFPROBE_PATH: path.join(src, 'ffprobe.exe'),
    })
    assert.ok(fs.existsSync(path.join(target, 'ffmpeg.exe')), 'ffmpeg 必须被暂存')
    assert.ok(fs.existsSync(path.join(target, 'ffprobe.exe')), 'ffprobe 必须被暂存')
    const manifest = JSON.parse(fs.readFileSync(path.join(target, 'MANIFEST.json'), 'utf-8'))
    assert.deepStrictEqual(manifest.stagedParts, ['ffmpeg'])
    assert.ok(manifest.skippedParts.includes('composition-runtime'))
    assert.match(out, /跳过/)
  } finally {
    fs.rmSync(target, { recursive: true, force: true })
    fs.rmSync(src, { recursive: true, force: true })
  }
})

// ── 复用已暂存运行时（2026-10-19 实装） ────────────────────────────────────
//
// 背景：`npm run dist` 的 stage:render 步骤此前**要求每次都提供源**，本机源目录早已
// 清掉（运行时只留在 vendor/render-runtime）→ 打包在 stage 步骤直接报错退出，明明
// 目标目录里躺着一份完整可用的运行时。现补第三种状态：源缺失但目标**已有完整部件**
// → 复用（产物照样含运行时，guard 本意不变）；半残的残留不算，仍按缺源处理。

function makeStagedRuntime(dir) {
  fs.mkdirSync(path.join(dir, 'node_modules', 'hyperframes', 'dist'), { recursive: true })
  fs.writeFileSync(path.join(dir, 'node_modules', 'hyperframes', 'dist', 'cli.js'), '//cli')
  fs.mkdirSync(path.join(dir, 'node_modules', '@esbuild', 'win32-x64'), { recursive: true })
  fs.mkdirSync(path.join(dir, 'node_modules', '@img', 'sharp-win32-x64'), { recursive: true })
  fs.writeFileSync(path.join(dir, 'chrome-headless-shell.exe'), 'exe')
  fs.writeFileSync(path.join(dir, 'icudtl.dat'), 'icu')
  fs.writeFileSync(path.join(dir, 'ffmpeg.exe'), 'ff')
  fs.writeFileSync(path.join(dir, 'ffprobe.exe'), 'fp')
}

test('reuses an already staged complete runtime when sources are absent', () => {
  const target = mkTmp('stage-rr-reuse-')
  try {
    makeStagedRuntime(target)
    const out = runScript({
      STAGE_TARGET_DIR: target,
      RENDER_RUNTIME_SOURCE_DIR: '',
      RENDER_RUNTIME_FFMPEG_PATH: '',
      RENDER_RUNTIME_FFPROBE_PATH: '',
    })
    assert.match(out, /复用/)
    const manifest = JSON.parse(fs.readFileSync(path.join(target, 'MANIFEST.json'), 'utf-8'))
    assert.deepStrictEqual(manifest.reusedParts, ['composition-runtime', 'ffmpeg'])
    assert.deepStrictEqual(manifest.stagedParts, ['composition-runtime', 'ffmpeg'])
    assert.deepStrictEqual(manifest.skippedParts, [])
    assert.ok(fs.existsSync(path.join(target, 'ffmpeg.exe')), '复用后 ffmpeg 必须仍在位')
  } finally {
    fs.rmSync(target, { recursive: true, force: true })
  }
})

test('partial residue does not count as reusable (still blocks by default)', () => {
  // 只有 ffmpeg 没有 hyperframes/Chromium 的残留目录 = 历史事故里的残废包形态，
  // 不能因为"目录非空"就放行
  const target = mkTmp('stage-rr-residue-')
  try {
    fs.writeFileSync(path.join(target, 'ffmpeg.exe'), 'ff')
    fs.writeFileSync(path.join(target, 'ffprobe.exe'), 'fp')
    const res = spawnSync(process.execPath, [SCRIPT], {
      env: {
        ...process.env,
        STAGE_TARGET_DIR: target,
        RENDER_RUNTIME_SOURCE_DIR: '',
        RENDER_RUNTIME_FFMPEG_PATH: '',
        RENDER_RUNTIME_FFPROBE_PATH: '',
      },
      encoding: 'utf-8',
    })
    assert.notStrictEqual(res.status, 0, '半残残留必须仍然阻断打包')
    assert.match(res.stdout + res.stderr + '', /源缺失|RENDER_RUNTIME_SOURCE_DIR/)
  } finally {
    fs.rmSync(target, { recursive: true, force: true })
  }
})

test('reuse carries provenance forward and a provided source overrides it', () => {
  const target = mkTmp('stage-rr-prov-')
  const src = mkTmp('stage-src-prov-')
  const win32 = makeWin32Modules()
  try {
    makeStagedRuntime(target)
    fs.writeFileSync(path.join(target, 'MANIFEST.json'), JSON.stringify({ stagedFrom: { sourceDir: 'D:/old-rr-src' } }))
    // 第一轮：无源 → 复用，来源沿袭旧清单
    runScript({ STAGE_TARGET_DIR: target, RENDER_RUNTIME_SOURCE_DIR: '' })
    let manifest = JSON.parse(fs.readFileSync(path.join(target, 'MANIFEST.json'), 'utf-8'))
    assert.strictEqual(manifest.stagedFrom.sourceDir, 'D:/old-rr-src', '复用必须沿袭旧来源')

    // 第二轮：提供源 → 以源为准重暂存，来源更新
    const { src: src2, browser } = makeSource()
    runScript({
      RENDER_RUNTIME_SOURCE_DIR: src2,
      STAGE_TARGET_DIR: target,
      RENDER_RUNTIME_WIN32_MODULES_DIR: win32,
      RENDER_RUNTIME_BROWSER_DIR: browser,
      RENDER_RUNTIME_FFMPEG_PATH: path.join(src2, 'ffmpeg.exe'),
      RENDER_RUNTIME_FFPROBE_PATH: path.join(src2, 'ffprobe.exe'),
    })
    manifest = JSON.parse(fs.readFileSync(path.join(target, 'MANIFEST.json'), 'utf-8'))
    assert.strictEqual(manifest.stagedFrom.sourceDir, src2, '提供源后不得再沿用旧来源')
    assert.deepStrictEqual(manifest.reusedParts, [], '有源时不应有复用部件')
    fs.rmSync(src2, { recursive: true, force: true })
  } finally {
    fs.rmSync(target, { recursive: true, force: true })
    fs.rmSync(src, { recursive: true, force: true })
    fs.rmSync(win32, { recursive: true, force: true })
  }
})

test('warns loudly (not silently) when ffmpeg source is absent', () => {
  const target = mkTmp('stage-rr-noff-')
  try {
    const res = spawnSync(process.execPath, [SCRIPT], {
      env: {
        ...process.env,
        STAGE_TARGET_DIR: target,
        RENDER_RUNTIME_SOURCE_DIR: '',
        RENDER_RUNTIME_FFMPEG_PATH: '',
        RENDER_RUNTIME_FFPROBE_PATH: '',
        ALLOW_MISSING_RENDER_RUNTIME: '1',
      },
      encoding: 'utf-8',
    })
    assert.strictEqual(res.status, 0, '缺 ffmpeg 源不应阻断打包（但必须告警）')
    assert.match(res.stdout + res.stderr, /本机渲染与成片精修都会不可用/)
    const manifest = JSON.parse(fs.readFileSync(path.join(target, 'MANIFEST.json'), 'utf-8'))
    assert.ok(manifest.skippedParts.includes('ffmpeg'))
  } finally {
    fs.rmSync(target, { recursive: true, force: true })
  }
})
