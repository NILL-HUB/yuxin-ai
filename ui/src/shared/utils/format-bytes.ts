/** 字节格式化（1024 进制；空/负值统一 0 B）。 */
export const formatBytes = (bytes: number, fractionDigits = 1): string => {
  const value = Number(bytes)
  if (!Number.isFinite(value) || value <= 0) return '0 B'
  const units = ['B', 'KB', 'MB', 'GB', 'TB', 'PB']
  const index = Math.min(
    Math.floor(Math.log(value) / Math.log(1024)),
    units.length - 1,
  )
  const scaled = value / 1024 ** index
  const digits = index === 0 ? 0 : fractionDigits
  return `${scaled.toFixed(digits)} ${units[index]}`
}
