import { get, post } from '@/shared/utils/request'
import { type BaseResponse } from '@/shared/models/base'
import type { PrivacyScope, PrivacyStatus, PrivacyVerifyResult } from '@/shared/models/privacy'

export const getPrivacyStatus = () =>
  get<BaseResponse<PrivacyStatus>>('/account/privacy').then((res) => res.data)

export const setupPrivacyPin = (pin: string, currentPin = '') =>
  post<BaseResponse<PrivacyStatus>>('/account/privacy/setup', {
    body: { pin, current_pin: currentPin },
  }).then((res) => res.data)

export const changePrivacyPin = (currentPin: string, newPin: string) =>
  post<BaseResponse<PrivacyStatus>>('/account/privacy/change', {
    body: { current_pin: currentPin, new_pin: newPin },
  }).then((res) => res.data)

export const disablePrivacyPin = (pin: string) =>
  post<BaseResponse<PrivacyStatus>>('/account/privacy/disable', {
    body: { pin },
  }).then((res) => res.data)

export const verifyPrivacyPin = (pin: string, scope: PrivacyScope = 'memory') =>
  post<BaseResponse<PrivacyVerifyResult>>('/account/privacy/verify', {
    body: { pin, scope },
  }).then((res) => res.data)

export const sendPrivacyResetCode = () =>
  post<BaseResponse<Record<string, unknown>>>('/account/privacy/reset/send-code')

export const resetPrivacyPin = (code: string, newPin: string) =>
  post<BaseResponse<PrivacyStatus>>('/account/privacy/reset', {
    body: { code, new_pin: newPin },
  }).then((res) => res.data)
