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

/** 小红书「我的作品」候选页（按顺序尝试；创作者中心笔记管理页最稳，其次个人主页）。 */
const XHS_WORKS_URLS = [
  'https://creator.xiaohongshu.com/new/note-manager',
  'https://www.xiaohongshu.com/user/profile/me',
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
  QR_SELECTORS,
  buildQrRectScript,
  resolveWorksUrls,
  buildExtractionScript,
  looksLikeLoginRequired,
  collectNoteLinks,
}
