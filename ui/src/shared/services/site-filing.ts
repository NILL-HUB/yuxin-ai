// 站点备案信息（公开）：admin「全局控制配置 → 站点备案」维护，用户端页脚展示。
import type { BaseResponse } from '@/shared/models/base'
import { get } from '@/shared/utils/request'

export interface SiteFilingConfig {
  icp_label: string
  icp_number: string
  /** ICP 备案号末尾序号（如 `-5`）；编号本身只含数字，展示时拼在「号」之后 */
  icp_sequence: string
  icp_url: string
  public_security_label: string
  public_security_number: string
  public_security_url: string
}

export const getSiteFiling = () =>
  get<BaseResponse<Partial<SiteFilingConfig>>>('/site/filing')
