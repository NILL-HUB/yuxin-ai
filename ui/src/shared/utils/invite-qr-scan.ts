/**
 * 邀请码二维码解析（纯函数 + 扫码会话，便于单测）。
 *
 * 为什么需要 App 内扫一扫：面对面扫码注册若只依赖手机原生相机，
 * 有三个现实限制——开发/内网地址手机打不开、部分 Android ROM 相机不直接
 * 跳浏览器、部分 App 内置浏览器会拦截。App 内扫码不依赖域名可达，作为兜底。
 */

export type InviteScanResult = {
  /** 邀请码（大写，已校验格式） */
  code: string
  /** 二维码里是否是可识别的本站邀请链接 */
  fromUrl: boolean
}

const CODE_PATTERN = /^[A-Z0-9]{4,32}$/i

/** 从扫码文本里提取邀请码：支持纯码、邀请链接、任意带 invite 参数的 URL。 */
export const parseInviteCode = (raw: string): InviteScanResult | null => {
  const text = String(raw || '').trim()
  if (!text) return null

  // 1) 纯邀请码
  if (CODE_PATTERN.test(text)) {
    return { code: text.toUpperCase(), fromUrl: false }
  }

  // 2) 链接：取 invite / ref / code 参数
  try {
    const url = new URL(text)
    for (const key of ['invite', 'ref', 'code', 'invite_code']) {
      const value = url.searchParams.get(key)
      if (value && CODE_PATTERN.test(value.trim())) {
        return { code: value.trim().toUpperCase(), fromUrl: true }
      }
    }
  } catch {
    // 非 URL：继续尝试宽松匹配
  }

  // 3) 宽松匹配：invite=XXXX
  const match = text.match(/(?:invite|ref|code|invite_code)=([A-Za-z0-9]{4,32})/)
  if (match) {
    return { code: match[1].toUpperCase(), fromUrl: true }
  }
  return null
}

export type QrScanController = {
  stop: () => void
}

type StartQrScanOptions = {
  /** 承载 <video> 的元素 */
  video: HTMLVideoElement
  /** 解析成功后回调（只会回调一次） */
  onResult: (text: string) => void
  onError: (message: string) => void
}

/**
 * 启动后置摄像头扫码（BarcodeDetector 优先，jsQR 兜底）。
 *
 * - 优先用原生 `BarcodeDetector`（部分浏览器支持，性能好）；
 * - 不支持时用 jsQR 逐帧解码（兼容性最广）；
 * - 返回 `stop()` 必须调用（否则摄像头发热、指示灯常亮）。
 */
export const startQrScan = async (
  options: StartQrScanOptions,
): Promise<QrScanController> => {
  const { video, onResult, onError } = options
  let stream: MediaStream | null = null
  let rafId = 0
  let stopped = false

  const stop = () => {
    if (stopped) return
    stopped = true
    if (rafId) cancelAnimationFrame(rafId)
    stream?.getTracks().forEach((track) => track.stop())
    stream = null
    video.srcObject = null
  }

  try {
    stream = await navigator.mediaDevices.getUserMedia({
      video: { facingMode: { ideal: 'environment' } },
      audio: false,
    })
    video.srcObject = stream
    video.setAttribute('playsinline', 'true')
    await video.play()
  } catch (error) {
    stop()
    const name = (error as { name?: string })?.name || ''
    if (name === 'NotAllowedError') {
      onError('camera_denied')
    } else if (name === 'NotFoundError') {
      onError('camera_missing')
    } else {
      onError('camera_failed')
    }
    return { stop }
  }

  const canvas = document.createElement('canvas')
  const context = canvas.getContext('2d', { willReadFrequently: true })

  const NativeDetector = (
    window as unknown as {
      BarcodeDetector?: new (opts: { formats: string[] }) => {
        detect: (source: CanvasImageSource) => Promise<Array<{ rawValue: string }>>
      }
    }
  ).BarcodeDetector

  let nativeDetector: InstanceType<NonNullable<typeof NativeDetector>> | null = null
  if (NativeDetector) {
    try {
      nativeDetector = new NativeDetector({ formats: ['qr_code'] })
    } catch {
      nativeDetector = null
    }
  }

  // jsQR 只在原生解码不可用时加载（懒加载，避免进首屏包）
  type JsQrFn = (data: Uint8ClampedArray, w: number, h: number) => { data?: string } | null
  let jsQr: JsQrFn | null = null

  const finish = (text: string) => {
    if (stopped) return
    stop()
    onResult(text)
  }

  const tick = async () => {
    if (stopped) return
    if (!video.videoWidth || !video.videoHeight) {
      rafId = requestAnimationFrame(() => void tick())
      return
    }
    if (nativeDetector) {
      try {
        const codes = await nativeDetector.detect(video)
        const value = codes?.[0]?.rawValue
        if (value) {
          finish(value)
          return
        }
      } catch {
        /* 原生解码失败时继续用 jsQR */
      }
    }
    if (!jsQr) {
      const module = await import('jsqr')
      jsQr = (module.default || module) as unknown as JsQrFn
    }
    if (jsQr && context) {
      canvas.width = video.videoWidth
      canvas.height = video.videoHeight
      context.drawImage(video, 0, 0, canvas.width, canvas.height)
      const image = context.getImageData(0, 0, canvas.width, canvas.height)
      const result = jsQr(image.data, image.width, image.height)
      if (result?.data) {
        finish(result.data)
        return
      }
    }
    rafId = requestAnimationFrame(() => void tick())
  }

  rafId = requestAnimationFrame(() => void tick())
  return { stop }
}
