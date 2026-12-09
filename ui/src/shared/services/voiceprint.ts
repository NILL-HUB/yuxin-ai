import { del, get, put } from '@/shared/utils/request'
import type { BaseResponse } from '@/shared/models/base'

/**
 * 声纹（语音唤醒）云端存储：只存**特征向量**，不存原始录音。
 *
 * 设计边界：
 * - 提取与比对在本机桌面 worker 完成（音频不出设备）；
 * - 云端负责多设备同步：登录后拉取向量写进本机缓存；
 * - 向量属生物特征，服务端加密落库（Fernet），读取仅限账号本人。
 */
export type VoiceprintStatus = {
  enrolled: boolean
  model_name: string
  dimension: number
  sample_count?: number
  updated_at?: string | null
}

export type VoiceprintVector = {
  embedding: string
  dimension: number
  model_name: string
  sample_count: number
}

export const getVoiceprintStatus = () =>
  get<BaseResponse<VoiceprintStatus>>('/account/voiceprint')

export const getVoiceprintVector = () =>
  get<BaseResponse<VoiceprintVector>>('/account/voiceprint/vector')

export const saveVoiceprint = (payload: {
  embedding: string
  dimension: number
  model_name: string
  sample_count?: number
}) => put<BaseResponse<VoiceprintStatus>>('/account/voiceprint', { body: payload })

export const deleteVoiceprint = () =>
  del<BaseResponse<VoiceprintStatus>>('/account/voiceprint')
