'use strict'

// 平台页面抓取（**在用户电脑上、带登录态分区执行**）的纯逻辑部分：不依赖 Electron，
// 便于 `node --test` 覆盖。
//
// 为什么浏览放在桌面端而不是服务器：① 数据中心 IP + headless 浏览器是平台风控高危特征；
// ② 登录态就在 Electron 的 `persist:` 分区里，直接复用即可，不必把 cookie 往返传递；
// ③ 打包版 worker 不含 Playwright，用 Electron 自带 Chromium 反而零额外依赖。
//
// **解析放在服务端**（本模块只负责「取原始信号」）：worker/客户端是编译产物（PyInstaller
// exe / asar），平台页面结构一变就要重新发包；把解析留在服务端可以随改随生效。

/** 小红书「我的作品」候选页（按顺序尝试）。
 *
 * 顺序口径（2026-12-10 修）：**主站个人主页优先**。
 * 扫码登录给的是主站会话（`www.xiaohongshu.com`）；创作者中心
 * (`creator.xiaohongshu.com`) 是**独立入口**，很多用户扫码后并未授权创作者中心，
 * 访问会被 302 到登录页。此前把它排第一，导致「用户明明扫码成功，登录校验却
 * 永远失败、状态一直 expired」（实测 2026-12-10）。
 * 校验口径是「任一候选页可访问即算登录」，所以顺序只是尝试偏好，不是唯一判据。
 */
const XHS_WORKS_URLS = [
  'https://www.xiaohongshu.com/user/profile/me',
  'https://creator.xiaohongshu.com/new/note-manager',
]

const PLATFORM_WORKS_URLS = {
  xhs: XHS_WORKS_URLS,
}

/** 从任意页面提取「笔记/视频」链接（服务端再按 id 归一与去重）。 */
const NOTE_LINK_PATTERN = /https?:\/\/(?:www\.)?xiaohongshu\.com\/(?:explore|discovery\/item)\/([0-9a-f]{16,32})[^"'\s<>]*/gi

function resolveWorksUrls(platform) {
  const key = String(platform || '').trim().toLowerCase()
  return PLATFORM_WORKS_URLS[key] || []
}

/** 登录页 URL 特征：未登录访问平台页面会被 302 到这些路径（实测小红书 explore /
 *  创作平台都会跳 /login?redirectPath=… 或 ?redirectReason=401）。 */
const LOGIN_URL_MARKERS = ['/login', '/signin', '/passport']

/**
 * 判断当前是否仍在登录页（URL 层面）。
 *
 * **为什么不用 cookie 判定**：实测（2026-10-14）小红书**未登录也会下发 `web_session`**
 * （访客会话），拿 cookie 名当"已登录"会一进页面就误判成功、窗口秒关、上报匿名登录态
 * ——用户明明没扫码却显示"登录成功"。URL 是否还在登录页是平台自己给出的权威信号。
 */
function isLoginUrl(url) {
  const text = String(url || '').toLowerCase()
  if (!text) return false
  return LOGIN_URL_MARKERS.some((marker) => text.includes(marker))
}

/**
 * 风控/验证码页特征（2026-12-10 实测）：反复访问 `user/profile/me` 会触发小红书风控，
 * 被重定向到 `www.xiaohongshu.com/website-login/captcha?verifyType=217...`（「安全验证」）。
 *
 * 这个页面**不含 `/login`**（是 `website-login`）、也没有二维码/登录表单文案，旧的
 * `isLoginStateResolved` 会把它判成「已离开登录页」= 登录成功 → 上传未生效的 cookie，
 * 后续「显示已登录但读不到作品」。必须显式识别为「未完成」。
 *
 * 注意它也不能当登录页死等：用户可能正在窗口里过验证码。轮询继续等 URL 变化，
 * 由 `openPlatformLoginWindow` 的总超时收敛（main.js）。
 */
const RISK_CONTROL_URL_MARKERS = ['captcha', 'website-login', 'verify']

function isRiskControlUrl(url) {
  const text = String(url || '').toLowerCase()
  if (!text) return false
  return RISK_CONTROL_URL_MARKERS.some((marker) => text.includes(marker))
}

/** 页面内执行的「登录态信号」脚本：URL / 二维码 / 登录表单（返回 JSON 字符串）。 */
function buildLoginStateScript() {
  return `(() => {
    const out = { url: location.href, hasQr: false, hasLoginForm: false };
    try {
      out.hasQr = Boolean(document.querySelector('img[src*="qrcode"], canvas[class*="qr"], [class*="qrcode"]'));
    } catch (e) {}
    try {
      const text = (document.body ? document.body.innerText : '').slice(0, 3000);
      out.hasLoginForm = /扫码登录|手机号登录|发送验证码|新用户可直接登录/.test(text);
    } catch (e) {}
    return JSON.stringify(out);
  })()`
}

/**
 * 是否已离开登录页（登录成功的**必要条件**，非充分条件）。
 *
 * 充分性由调用方再叠一层「实证校验」：用同一登录态打开作品页，确认不再被 302 到登录页
 * ——那正是后续真正要用的能力，验过才算成功（避免又出现「显示已登录但读不到作品」）。
 */
function isLoginStateResolved(state) {
  if (!state) return false
  if (isLoginUrl(state.url)) return false
  // 风控/验证码页既不是登录页也不是「已完成」：判为未完成，继续等用户在窗口里验证。
  if (isRiskControlUrl(state.url)) return false
  return !state.hasQr && !state.hasLoginForm
}

// ── 发布页自动化（默认半自动：填好内容停在发布按钮前） ────────────────────────
//
// 设计取舍：平台发布页 DOM 变动频繁，选择器**集中在这里**并允许按平台覆盖
// （服务端下发 platform_publish_config 时可覆盖），改动不必重新打包客户端。
// 默认**不点发布**：平台对自动化发布有限制，账号风险应由用户决定（半自动）。

/** 各平台发布页与选择器（xhs 为创作者中心发布页）。 */
const PUBLISH_CONFIGS = {
  xhs: {
    publishUrl: 'https://creator.xiaohongshu.com/publish/publish?source=official',
    // 上传入口：input[type=file]（小红书上传视频/图文都用它，accept 里含 video）
    fileInputSelectors: ['input[type="file"][accept*="video"]', 'input[type="file"]'],
    // 标题/正文输入（contenteditable 与 textarea 都覆盖）
    titleSelectors: ['input[placeholder*="标题"]', 'input[placeholder*="填写标题"]'],
    captionSelectors: [
      'div[contenteditable="true"]',
      'textarea[placeholder*="正文"]',
      'textarea[placeholder*="描述"]',
    ],
    // 话题：正文里以 #话题 追加（各平台通用做法，避免依赖话题联想框）
    topicPrefix: ' #',
    // 发布按钮（**默认不点**；仅 auto_submit 时使用）
    submitSelectors: ['button:has-text("发布")', 'button:has-text("提交")'],
    // 已登录判据：URL 不含 /login（与登录态判据同源）
  },
}

function resolvePublishConfig(platform) {
  const key = String(platform || '').trim().toLowerCase()
  return PUBLISH_CONFIGS[key] || null
}

/** 正文里追加话题（`#话题` 空格分隔）；去重、保持顺序。 */
function buildCaptionWithTopics(caption, topics) {
  const base = String(caption || '').trim()
  const seen = new Set()
  const tags = []
  for (const raw of topics || []) {
    const topic = String(raw || '').trim().replace(/^#+/, '')
    if (!topic || seen.has(topic)) continue
    seen.add(topic)
    tags.push(`#${topic}`)
  }
  if (tags.length === 0) return base
  return base ? `${base}
${tags.join(' ')}` : tags.join(' ')
}

/** 发布页结果 → 服务端可读结论（半自动与自动两条路径）。 */
function describePublishResult({ submitted, url, autoSubmit }) {
  if (submitted) {
    return {
      submitted: true,
      published_url: String(url || ''),
      message: '已发布（你开启了自动点发布）',
    }
  }
  return {
    submitted: false,
    message:
      '内容已填好，**停在发布按钮前**：请在你的电脑上确认后点「发布」。'
      + (autoSubmit ? '（本次自动点发布未成功，可能按钮选择器需要更新）' : ''),
  }
}

// ── 本地知识库目录（文件只存在用户电脑上的那类库） ────────────────────────────
//
// 服务端登记「本机路径」时，路径必须指向**稳定目录**：渲染 worker 的产物在 %TEMP%
// 下（24h 后清扫），登记它等于让文件一天后消失。故由桌面端给出并创建统一根目录。

/** 本地知识库根目录名（放在用户「文档」下，用户可见、可自行整理/备份）。 */
const LOCAL_KB_DIR_NAME = '钰见我本地素材'

/** 从 Documents 路径拼出本地库根目录（纯函数，便于单测）。 */
function resolveLocalKbRoot(documentsDir) {
  const base = String(documentsDir || '').trim().replace(/[\/]+$/, '')
  if (!base) return ''
  const sep = base.includes('\\') ? '\\' : '/'
  return `${base}${sep}${LOCAL_KB_DIR_NAME}`
}

/** 二维码元素候选选择器（按平台常见实现；取不到则回退整窗截图）。 */
const QR_SELECTORS = [
  'img[src*="qrcode"]',
  'img[src*="qr_code"]',
  'img[src*="qr-code"]',
  'canvas[class*="qrcode"]',
  'canvas[class*="qr"]',
  '[class*="qrcode"] canvas',
  '[class*="qr-code"] img',
  '[class*="login"] canvas',
]

/**
 * 页面内执行的「找二维码元素位置」脚本（返回 JSON：{x,y,width,height} 或 null）。
 *
 * 为什么找元素再裁剪：整窗截图里二维码只占一小块，用户隔着屏幕扫一张「图里的图」成功率低；
 * 按元素 rect 裁剪得到的是清晰的二维码本身（桌面端截屏后按该 rect 裁切）。
 */
function buildQrRectScript() {
  return `(() => {
    const selectors = ${JSON.stringify(QR_SELECTORS)};
    for (const sel of selectors) {
      const el = document.querySelector(sel);
      if (!el) continue;
      const rect = el.getBoundingClientRect();
      if (rect.width >= 80 && rect.height >= 80) {
        return JSON.stringify({ x: Math.round(rect.x), y: Math.round(rect.y), width: Math.round(rect.width), height: Math.round(rect.height) });
      }
    }
    return 'null';
  })()`
}

/** 页面内执行的提取脚本（返回 JSON 字符串，便于 IPC 传输）。 */
function buildExtractionScript() {
  return `(() => {
    const out = { links: [], titles: [], text: '', ssr: null, url: location.href };
    try {
      out.text = (document.body ? document.body.innerText : '').slice(0, 4000);
    } catch (e) {}
    try {
      const anchors = Array.from(document.querySelectorAll('a[href]'));
      out.links = anchors
        .map((a) => a.href)
        .filter((href) => /xiaohongshu\\.com\\/(explore|discovery\\/item)\\//.test(href))
        .slice(0, 200);
    } catch (e) {}
    try {
      out.titles = Array.from(document.querySelectorAll('a[href]'))
        .map((a) => (a.innerText || '').trim().split('\\n')[0])
        .filter((t) => t && t.length > 1)
        .slice(0, 100);
    } catch (e) {}
    try {
      if (window.__INITIAL_STATE__) {
        out.ssr = JSON.stringify(window.__INITIAL_STATE__).slice(0, 200000);
      }
    } catch (e) {}
    return JSON.stringify(out);
  })()`
}

/** 判定「是否需要登录」：页面出现登录引导/二维码，或关键 cookie 缺失。 */
function looksLikeLoginRequired(pageText) {
  const text = String(pageText || '')
  if (!text) return false
  return /扫码登录|登录后查看|请先登录|登录小红书|二维码登录/.test(text)
}

/** 从提取结果里收集笔记链接（去重 + 只保留 id 形态正确的）。 */
function collectNoteLinks(extraction) {
  const found = new Set()
  const links = (extraction && extraction.links) || []
  for (const href of links) {
    const match = NOTE_LINK_PATTERN.exec(String(href))
    NOTE_LINK_PATTERN.lastIndex = 0
    if (match && match[1]) {
      found.add(`https://www.xiaohongshu.com/explore/${match[1]}`)
    }
  }
  return Array.from(found)
}

module.exports = {
  PLATFORM_WORKS_URLS,
  PUBLISH_CONFIGS,
  buildCaptionWithTopics,
  describePublishResult,
  resolvePublishConfig,
  LOCAL_KB_DIR_NAME,
  resolveLocalKbRoot,
  LOGIN_URL_MARKERS,
  QR_SELECTORS,
  buildLoginStateScript,
  isLoginUrl,
  isRiskControlUrl,
  RISK_CONTROL_URL_MARKERS,
  isLoginStateResolved,
  buildQrRectScript,
  resolveWorksUrls,
  buildExtractionScript,
  looksLikeLoginRequired,
  collectNoteLinks,
}
