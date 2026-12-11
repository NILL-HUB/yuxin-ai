import { upload } from '@/shared/utils/request'
import { type UploadFileResponse, type UploadImageResponse } from '@/shared/models/upload-file'

// 上传图片服务
export const uploadImage = (image: File) => {
  // 1.构建表单并添加图片数据
  const formData = new FormData()
  formData.append('file', image)

  // 2.调用upload服务实现图片上传
  return upload<UploadImageResponse>(`/upload-files/image`, {
    data: formData,
  })
}

export type UploadAudioResponse = {
  data: {
    audio_url: string
  }
}

// 上传音频附件（记忆 ASR 转写用，≤20MB）
export const uploadAudio = (audio: File) => {
  const formData = new FormData()
  formData.append('file', audio)
  return upload<UploadAudioResponse>(`/upload-files/audio`, {
    data: formData,
  })
}


export type UploadVideoResponse = {
  data: {
    video_url: string
  }
}

// 上传视频附件（记忆抽帧/抽音轨描述用，≤50MB）
export const uploadVideo = (video: File) => {
  const formData = new FormData()
  formData.append('file', video)
  return upload<UploadVideoResponse>(`/upload-files/video`, {
    data: formData,
  })
}

/**
 * 上传文档附件（PDF/Word/PPT/Excel/文本）。
 *
 * 返回的是**对象存储 key**（不是可访问 URL）——后端 `/upload-files/file` 的契约如此。
 * 提交时把 `key` 放进 `file_urls`，服务端据此查 `upload_file` 记录、校验归属并解析。
 */
export const uploadDocument = (file: File) => {
  const formData = new FormData()
  formData.append('file', file)
  return upload<UploadFileResponse>(`/upload-files/file`, {
    data: formData,
  })
}
