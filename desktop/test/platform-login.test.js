const { test } = require('node:test')
const assert = require('node:assert')

const {
  PLATFORM_PARTITION_PREFIX,
  buildLoginWindowOptions,
  buildStorageState,
  filterPlatformCookies,
  isLoggedIn,
  resolvePlatformPartition,
} = require('../platform-login')

// 2026-10-14 新增：平台登录态采集（扫码登录窗口）的纯逻辑。
// 判定条件/采集范围写错会直接导致「扫码成功却提示未登录」或「登录态不全、复用即失效」。

test('分区名必须是 persist: 前缀（否则重启后登录态丢失）', () => {
  assert.equal(resolvePlatformPartition('xhs'), `${PLATFORM_PARTITION_PREFIX}xhs`)
  assert.equal(resolvePlatformPartition(' XHS '), `${PLATFORM_PARTITION_PREFIX}xhs`)
  assert.throws(() => resolvePlatformPartition(''))
})

test('按关键 cookie 名判定登录（大小写不敏感）', () => {
  const cookies = [{ name: 'a', value: '1' }, { name: 'WEB_SESSION', value: 'x' }]
  assert.equal(isLoggedIn(cookies, ['web_session']), true)
  assert.equal(isLoggedIn(cookies, ['sessionid']), false)
  assert.equal(isLoggedIn([], ['web_session']), false)
  // 未配置关键 cookie 名时不得误判为已登录（fail-closed）
  assert.equal(isLoggedIn(cookies, []), false)
  assert.equal(isLoggedIn(cookies, ['  ']), false)
})

test('只采集目标平台域的 cookie（后缀匹配，且剔除其它站点）', () => {
  const cookies = [
    { name: 'web_session', domain: '.xiaohongshu.com' },
    { name: 'xhsTrackerId', domain: 'www.xiaohongshu.com' },
    { name: 'sessionid', domain: '.douyin.com' },
    { name: 'other', domain: '' },
  ]
  const kept = filterPlatformCookies(cookies, ['.xiaohongshu.com', 'www.xiaohongshu.com'])
  assert.deepEqual(
    kept.map((item) => item.name),
    ['web_session', 'xhsTrackerId'],
  )
  assert.deepEqual(filterPlatformCookies(cookies, []), [])
})

test('storage_state 形状与 Playwright 对齐（cookies + origins/localStorage）', () => {
  const state = buildStorageState(
    [
      {
        name: 'web_session',
        value: 'v',
        domain: '.xiaohongshu.com',
        path: '/',
        expirationDate: 1893456000,
        httpOnly: true,
        secure: true,
      },
      { name: '', value: 'skip' },
    ],
    [{ origin: 'https://www.xiaohongshu.com', items: [['k', 'v'], ['bad']] }],
  )
  assert.equal(state.cookies.length, 1)
  assert.deepEqual(state.cookies[0], {
    name: 'web_session',
    value: 'v',
    domain: '.xiaohongshu.com',
    path: '/',
    expires: 1893456000,
    httpOnly: true,
    secure: true,
    sameSite: 'Lax',
  })
  assert.deepEqual(state.origins, [
    { origin: 'https://www.xiaohongshu.com', localStorage: [{ name: 'k', value: 'v' }] },
  ])
})

test('无过期时间的 cookie 用 -1（会话级）而不是 NaN', () => {
  const state = buildStorageState([{ name: 'a', value: 'b', domain: '.x.com' }], [])
  assert.equal(state.cookies[0].expires, -1)
})

test('登录窗口为竖版小窗且不可最大化', () => {
  const options = buildLoginWindowOptions('小红书')
  assert.equal(options.title, '小红书登录')
  assert.ok(options.width < options.height)
  assert.equal(options.maximizable, false)
})

// ── 平台页面抓取（带登录态分区在用户电脑上执行） ──────────────────────────────
const works = require('../platform-works')

test('工作台 URL 只对已接入平台给出（未知平台返回空）', () => {
  const urls = works.resolveWorksUrls('xhs')
  assert.ok(urls.length >= 2, '小红书应同时给出主站主页与创作者中心两个候选')
  // 顺序口径（2026-12-10 修）：**主站个人主页优先**。
  // 扫码登录给的是主站会话；创作者中心是独立入口、需单独授权，
  // 排第一会导致「扫码成功但登录校验永远失败、状态一直 expired」。
  assert.ok(urls[0].includes('www.xiaohongshu.com'), '主站主页应排第一')
  assert.ok(
    urls.some((u) => u.includes('creator.xiaohongshu.com')),
    '创作者中心仍保留为候选（登录过创作中心的账号用它更准）',
  )
  assert.deepEqual(works.resolveWorksUrls('weibo'), [])
  assert.deepEqual(works.resolveWorksUrls(''), [])
})

test('笔记链接归一：只留 id 形态正确的 explore 链接并去重', () => {
  const extraction = {
    links: [
      'https://www.xiaohongshu.com/explore/6acdf671000000001802a5aa?xsec_token=AB',
      'https://www.xiaohongshu.com/explore/6acdf671000000001802a5aa',
      'https://www.xiaohongshu.com/discovery/item/6acdf671000000001802a5ab',
      'https://www.xiaohongshu.com/user/profile/others',
      'https://example.com/explore/6acdf671000000001802a5ac',
    ],
  }
  assert.deepEqual(works.collectNoteLinks(extraction), [
    'https://www.xiaohongshu.com/explore/6acdf671000000001802a5aa',
    'https://www.xiaohongshu.com/explore/6acdf671000000001802a5ab',
  ])
})

test('登录引导文案识别（用于判定「需要登录」而不是「没有作品」）', () => {
  assert.equal(works.looksLikeLoginRequired('请先登录后查看'), true)
  assert.equal(works.looksLikeLoginRequired('扫码登录小红书'), true)
  assert.equal(works.looksLikeLoginRequired('我的笔记 共 12 篇'), false)
  assert.equal(works.looksLikeLoginRequired(''), false)
})

test('提取脚本是可执行的 JS 片段（返回 JSON 字符串）', () => {
  const script = works.buildExtractionScript()
  assert.ok(script.startsWith('(() =>'))
  assert.ok(script.includes('__INITIAL_STATE__'))
  assert.ok(script.includes('JSON.stringify(out)'))
})

test('二维码定位脚本：按元素 rect 裁剪（取不到则回退整窗）', () => {
  const script = works.buildQrRectScript()
  assert.ok(script.includes('getBoundingClientRect'))
  assert.ok(script.includes('qrcode'))
  // 过小的元素不算二维码（避免把图标当二维码裁出来）
  assert.ok(script.includes('rect.width >= 80'))
  assert.ok(works.QR_SELECTORS.length >= 5)
})

// ── 登录判据必须是 URL 层，不能用 cookie（2026-10-14 实测缺陷） ────────────────
//
// 实测：小红书**未登录也会下发 `web_session`**（访客会话），把它当"已登录"会一进页面
// 就误判成功 → 窗口秒关、上报匿名登录态，用户没扫码却显示"登录成功"。

// ── 风控/验证码页（2026-12-10 实测缺陷） ─────────────────────────────────────
//
// 实测：反复访问 `user/profile/me` 触发小红书风控，页面被重定向到
// `www.xiaohongshu.com/website-login/captcha?verifyType=217...`（「安全验证/题库加载中」）。
// 该 URL **不含 `/login`**、页面也没有二维码/登录表单文案，旧的
// `isLoginStateResolved` 会把它判成「已离开登录页」= 登录成功 → 上传未生效的
// storage_state，随后「显示已登录但读不到作品」。
// 风控页也不能当登录页死等：用户可能正在窗口里过验证码，必须继续轮询，
// 由 `openPlatformLoginWindow` 的总超时收敛（见 main.js）。

test('风控/验证码页不能判为登录完成', () => {
  const captcha = 'https://www.xiaohongshu.com/website-login/captcha?redirectPath=x&verifyType=217'
  assert.equal(works.isLoginUrl(captcha), false, '它不含 /login，URL 登录页判据抓不到')
  assert.equal(works.isRiskControlUrl(captcha), true)
  assert.equal(
    works.isLoginStateResolved({ url: captcha, hasQr: false, hasLoginForm: false }),
    false,
    '风控页必须判为「未完成」，不能误判成功',
  )
  assert.equal(works.isRiskControlUrl('https://www.xiaohongshu.com/explore'), false)
  assert.equal(
    works.isLoginStateResolved({
      url: 'https://www.xiaohongshu.com/explore?verify=1',
      hasQr: false,
      hasLoginForm: false,
    }),
    false,
  )
})

// verifyLoggedIn 的判定方向（2026-12-10 修反向 bug）：
// 此前 main.js 写成 `if (!isLoginStateResolved(state)) return true`——作品页正常时
// 反而判失败，遍历完候选 return false，导致「扫码成功却永远显示未登录、窗口不关」。
// 语义锁定：作品页正常渲染 = 登录有效；被 302 到 /login = 无效。
test('作品页判定方向：正常页面=有效，重定向登录页=无效', () => {
  assert.equal(
    works.isLoginStateResolved({
      url: 'https://www.xiaohongshu.com/user/profile/6a1b2c',
      hasQr: false,
      hasLoginForm: false,
    }),
    true,
  )
  assert.equal(
    works.isLoginStateResolved({
      url: 'https://creator.xiaohongshu.com/new/note-manager',
      hasQr: false,
      hasLoginForm: false,
    }),
    true,
  )
  assert.equal(
    works.isLoginStateResolved({
      url: 'https://www.xiaohongshu.com/login?redirectPath=%2Fuser%2Fprofile%2Fme',
      hasQr: false,
      hasLoginForm: false,
    }),
    false,
  )
})

test('未登录的登录页必须判为「未完成」（URL 含 /login）', () => {
  assert.equal(works.isLoginUrl('https://www.xiaohongshu.com/login?redirectPath=%2Fexplore'), true)
  assert.equal(works.isLoginUrl('https://creator.xiaohongshu.com/login?redirectReason=401'), true)
  assert.equal(
    works.isLoginStateResolved({
      url: 'https://www.xiaohongshu.com/login?redirectPath=x',
      hasQr: true,
      hasLoginForm: true,
    }),
    false,
  )
})

test('离开登录页且二维码/登录表单消失才算「离开登录态」（充分性另由作品页校验）', () => {
  assert.equal(
    works.isLoginStateResolved({ url: 'https://www.xiaohongshu.com/explore', hasQr: false, hasLoginForm: false }),
    true,
  )
  // 还在登录页但二维码没了（例如二维码刷新中）→ 不算完成
  assert.equal(
    works.isLoginStateResolved({ url: 'https://www.xiaohongshu.com/login', hasQr: false, hasLoginForm: true }),
    false,
  )
  // 已离开登录页但页面还挂着登录表单（渲染未稳定）→ 不算完成
  assert.equal(
    works.isLoginStateResolved({ url: 'https://www.xiaohongshu.com/explore', hasQr: false, hasLoginForm: true }),
    false,
  )
  assert.equal(works.isLoginStateResolved(null), false)
})

test('登录态信号脚本读 URL / 二维码 / 登录表单', () => {
  const script = works.buildLoginStateScript()
  assert.ok(script.includes('location.href'))
  assert.ok(script.includes('qrcode'))
  assert.ok(script.includes('扫码登录'))
})

// ── 本地知识库根目录（产物登记的是长期路径，不能指向会被清扫的临时目录） ────────

test('本地库根目录固定在用户「文档」下（可读可整理，且便于做越界校验）', () => {
  const sep = String.fromCharCode(92)
  const win = works.resolveLocalKbRoot(['C:', 'Users', 'me', 'Documents'].join(sep))
  assert.ok(win.endsWith(sep + works.LOCAL_KB_DIR_NAME))
  assert.ok(win.startsWith('C:'))

  const posix = works.resolveLocalKbRoot('/home/me/Documents/')
  assert.equal(posix, '/home/me/Documents/' + works.LOCAL_KB_DIR_NAME)

  // 取不到 Documents 时返回空串（调用方据此拒绝，不静默落到别的目录）
  assert.equal(works.resolveLocalKbRoot(''), '')
})

// ── 发布（默认半自动：填好内容停在发布按钮前） ──────────────────────────────

test('正文追加话题：去 # 去重、保持顺序、空正文也能拼', () => {
  assert.equal(
    works.buildCaptionWithTopics('一笔一画', ['抄经', '#静心', '抄经']),
    '一笔一画' + String.fromCharCode(10) + '#抄经 #静心',
  )
  assert.equal(works.buildCaptionWithTopics('', ['抄经']), '#抄经')
  assert.equal(works.buildCaptionWithTopics('正文', []), '正文')
})

test('半自动语义：未点发布时明确告知「停在发布按钮前」', () => {
  const semi = works.describePublishResult({ submitted: false, autoSubmit: false })
  assert.equal(semi.submitted, false)
  assert.ok(semi.message.includes('停在发布按钮前'))

  const auto = works.describePublishResult({ submitted: true, url: 'https://x/1', autoSubmit: true })
  assert.equal(auto.submitted, true)
  assert.equal(auto.published_url, 'https://x/1')

  // 开了自动点却没点上：如实说明可能需要更新选择器（不假称已发布）
  const failedAuto = works.describePublishResult({ submitted: false, autoSubmit: true })
  assert.ok(failedAuto.message.includes('选择器'))
})

test('发布配置只对已接入平台给出（未知平台拒绝）', () => {
  const xhs = works.resolvePublishConfig('xhs')
  assert.ok(xhs && xhs.publishUrl.includes('creator.xiaohongshu.com'))
  assert.ok(xhs.fileInputSelectors.length >= 1)
  assert.equal(works.resolvePublishConfig('weibo'), null)
})
