/**
 * 等待「当前轮次收口」，带超时（防呆）：用于「立即发送（打断）」——停止请求已发出后，
 * 最多等待 timeoutMs，超时也继续发送，避免用户卡在「正在切换任务」。
 *
 * 不直接 sleep 固定时长：多数停止会在几百毫秒内收口，轮询让常规路径更快。
 */
export const waitForIdleOrTimeout = async (
  isBusy: () => boolean,
  timeoutMs = 8000,
  intervalMs = 200,
): Promise<boolean> => {
  const deadline = Date.now() + timeoutMs
  while (isBusy() && Date.now() < deadline) {
    await new Promise((resolve) => setTimeout(resolve, intervalMs))
  }
  return !isBusy()
}
