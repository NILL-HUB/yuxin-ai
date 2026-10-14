import { onScopeDispose, ref, watch, type Ref, type WatchSource } from 'vue'

/**
 * 实时秒表：`running` 为 true 时从 0 开始按秒走表，转 false 时停表。
 *
 * 用于「任务进行中」的耗时展示——让用户直观看到 Agent 已经工作了多久，
 * 任务卡住时也有持续反馈。与完成后由服务端给出的权威耗时（message.latency）
 * 是两套读数：这里是前端墙钟，只承担进行中的即时反馈；完成后展示切回
 * 服务端口径，不由本读数接管。
 *
 * 走表基于 Date.now() 差值而非自增计数：后台标签页等场景下定时器会被节流，
 * 自增会越走越慢，差值读数恢复调度后仍与真实经过时间一致。
 */
export const useLiveElapsedSeconds = (running: WatchSource<boolean>): Ref<number> => {
  const seconds = ref(0)
  let startedAt = 0
  let timerId: ReturnType<typeof setInterval> | null = null

  const stop = () => {
    if (timerId !== null) {
      clearInterval(timerId)
      timerId = null
    }
  }

  const start = () => {
    stop()
    startedAt = Date.now()
    seconds.value = 0
    timerId = setInterval(() => {
      seconds.value = Math.floor((Date.now() - startedAt) / 1000)
    }, 1000)
  }

  watch(
    running,
    (value) => {
      if (value) {
        start()
      } else {
        stop()
      }
    },
    { immediate: true },
  )

  onScopeDispose(stop)

  return seconds
}
