/* Web Push Service Worker（只负责通知展示与点击跳转，不做资源缓存）。
 *
 * 为什么独立文件而不走 vite-plugin-pwa：项目当前没有 PWA 插件，引入会改变构建与
 * 缓存策略（风险大）；这里只注册一个极简 SW，作用域 /，仅处理 push/notificationclick。
 *
 * 兼容：
 * - iOS 16.4+ Safari：必须"添加到主屏幕"后才会触发 push；
 * - Chrome/Edge：走各自推送服务（国内 Chrome 的 FCM 通常不可达）；
 * - Firefox：Mozilla autopush。
 */

self.addEventListener('install', (event) => {
  self.skipWaiting()
})

self.addEventListener('activate', (event) => {
  event.waitUntil(self.clients.claim())
})

self.addEventListener('push', (event) => {
  let payload = {}
  try {
    payload = event.data ? event.data.json() : {}
  } catch (error) {
    payload = { body: event.data ? event.data.text() : '' }
  }
  const title = payload.title || '钰见我'
  const data = payload.data && typeof payload.data === 'object' ? payload.data : {}
  const options = {
    body: payload.body || '',
    icon: '/apple-touch-icon.png',
    badge: '/favicon.ico',
    tag: data.tag || payload.tag || undefined,
    renotify: false,
    data: { url: payload.url || '/', ...data },
  }
  event.waitUntil(self.registration.showNotification(title, options))
})

self.addEventListener('notificationclick', (event) => {
  event.notification.close()
  const target = (event.notification.data && event.notification.data.url) || '/'
  event.waitUntil(
    (async () => {
      const windows = await self.clients.matchAll({ type: 'window', includeUncontrolled: true })
      for (const client of windows) {
        if ('focus' in client) {
          try {
            if ('navigate' in client) await client.navigate(target)
          } catch (error) {
            /* 跨域或不可导航时只聚焦 */
          }
          return client.focus()
        }
      }
      if (self.clients.openWindow) return self.clients.openWindow(target)
      return undefined
    })(),
  )
})
