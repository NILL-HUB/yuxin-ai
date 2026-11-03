export default {
  title: 'Running tasks',
  empty: 'No running tasks',
  loading: 'Loading…',
  refresh: 'Refresh',
  kinds: {
    chat_run: 'Main task',
    subtask: 'Sub-agent',
    terminal: 'Terminal',
    confirmation: 'Approval',
  },
  status: {
    queued: 'Queued',
    running: 'Running',
    suspended: 'Suspended',
    waiting_person: 'Waiting for you',
    killing: 'Stopping',
  },
  actions: {
    suspend: 'Suspend',
    resume: 'Resume',
    cancel: 'Stop',
    goReview: 'Review',
  },
  hints: {
    suspend: 'Takes effect at the next checkpoint; the current step finishes first',
    resume: 'Continue from where it was suspended',
    cancel: 'Cannot be undone',
    terminalSuspendUnsupported: 'This device does not support suspending terminal processes',
  },
  actionFailed: 'Action failed',
  actionDone: 'Action submitted',
  offline: 'Device offline; showing the last known state',
}
