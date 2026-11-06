import { get } from '@/shared/utils/request'

export const getBillingCenterSummary = (params?: Record<string, unknown>) =>
  get('/admin/billing-center/summary', { params })

export const getBillingCenterResources = (params?: Record<string, unknown>) =>
  get('/admin/billing-center/resources', { params })

export const getBillingCenterEvents = (params?: Record<string, unknown>) =>
  get('/admin/billing-center/events', { params })

export const getBillingCenterAccounts = (params?: Record<string, unknown>) =>
  get('/admin/billing-center/accounts', { params })
