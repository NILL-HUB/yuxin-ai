import AudioRecorder from 'js-audio-recorder'

/**
 * `js-audio-recorder` 的最小契约（该包无类型声明）。
 * 组件收起态与展开态共用同一套录音流程，类型只在此处维护。
 */
export type AudioRecorderLike = {
  start: () => Promise<unknown> | unknown
  stop: () => Promise<unknown> | unknown
  getWAVBlob: () => Blob
}

export const createAudioRecorder = (): AudioRecorderLike =>
  new AudioRecorder() as unknown as AudioRecorderLike
