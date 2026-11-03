export default {
  title: '运行中的任务',
  empty: '当前没有运行中的任务',
  loading: '加载中…',
  refresh: '刷新',
  kinds: {
    chat_run: '主任务',
    subtask: '子代理',
    terminal: '终端',
    confirmation: '待审批',
  },
  status: {
    queued: '排队中',
    running: '运行中',
    suspended: '已挂起',
    waiting_person: '等待处理',
    killing: '正在终止',
  },
  actions: {
    suspend: '挂起',
    resume: '恢复',
    cancel: '终止',
    goReview: '去处理',
  },
  hints: {
    suspend: '在下一个检查点生效，正在执行的步骤会先跑完',
    resume: '从挂起处继续',
    cancel: '终止后不可恢复',
    terminalSuspendUnsupported: '当前设备不支持挂起终端进程',
  },
  actionFailed: '操作失败',
  actionDone: '操作已提交',
  offline: '设备离线，显示最后一次已知状态',
}
