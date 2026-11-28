/**
 * 二维码生成（前端，data URL）：给「扫码下载 App」用。
 *
 * 为什么不在前端引第三方库：`qrcode`（node-qrcode）能直接产 data URL 且体积可控，
 * 但会进首屏包。这里按需动态 import，只在下载弹窗真正打开时加载。
 */

/** 生成二维码图片 data URL；失败返回空串（调用方隐藏图片，不显示裂图）。 */
export const getDistributionQrcodeDataUrl = async (
  text: string,
  size = 168,
): Promise<string> => {
  const value = String(text || '').trim()
  if (!value) return ''
  try {
    const module = await import('qrcode')
    const toDataURL = module.default?.toDataURL || module.toDataURL
    return await toDataURL(value, {
      width: size,
      margin: 1,
      errorCorrectionLevel: 'M',
      color: { dark: '#000000', light: '#ffffff' },
    })
  } catch {
    return ''
  }
}
