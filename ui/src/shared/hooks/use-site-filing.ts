/**
 * 站点备案展示的单一权威（ICP 备案 + 公安备案）。
 *
 * 为什么单独抽出来：备案信息要出现在**四处首屏**（用户端登录、移动端登录/我的、
 * 管理端登录、用户首页），各写一套必然漂移——历史问题就是「首页有、登录页没有」。
 *
 * 数据源：`GET /site/filing`（公开、无鉴权），由 admin「全局控制配置 → 站点备案」维护。
 * 接口不可用时回退内置默认，保证页脚不漏备案号（合规要求）。
 */
import { computed, onMounted, ref } from 'vue'
import { getSiteFiling, type SiteFilingConfig } from '@/shared/services/site-filing'

/** 内置兜底：与后端 DEFAULT_CONFIGS.site_filing 保持一致（接口不可用时展示）。 */
const FALLBACK: Required<SiteFilingConfig> = {
  icp_label: '赣ICP备',
  icp_number: '2024039481',
  icp_sequence: '-5',
  icp_url: 'https://beian.miit.gov.cn',
  public_security_label: '赣公网安备',
  public_security_number: '36050202000674',
  public_security_url:
    'http://www.beian.gov.cn/portal/registerSystemInfo?recordcode=36050202000674',
}

/**
 * 拼装备案展示文案。
 *
 * 规则（照工信部与实际备案写法）：
 * - ICP 有末尾序号时，「号」在序号**之前**：`赣ICP备2024039481号-5`；
 * - 公安备案没有序号：`赣公网安备36050202000674号`。
 */
export function formatFilingNumber(input: {
  label: string
  number: string
  sequence?: string
}): string {
  const label = String(input.label || '').trim()
  const number = String(input.number || '').trim()
  const sequence = String(input.sequence || '').trim()
  if (!number) return ''
  return `${label}${number}号${sequence}`
}

export function useSiteFiling() {
  const raw = ref<Partial<SiteFilingConfig> | null>(null)
  const loaded = ref(false)

  const load = async () => {
    try {
      const resp = await getSiteFiling()
      raw.value = resp.data || null
    } catch {
      // 离线/旧后端：保留 null，由 computed 回退 FALLBACK
      raw.value = null
    } finally {
      loaded.value = true
    }
  }

  const merged = computed<Required<SiteFilingConfig>>(() => ({
    icp_label: raw.value?.icp_label || FALLBACK.icp_label,
    icp_number: raw.value?.icp_number || FALLBACK.icp_number,
    icp_sequence: raw.value?.icp_sequence ?? FALLBACK.icp_sequence,
    icp_url: raw.value?.icp_url || FALLBACK.icp_url,
    public_security_label:
      raw.value?.public_security_label || FALLBACK.public_security_label,
    public_security_number:
      raw.value?.public_security_number || FALLBACK.public_security_number,
    public_security_url:
      raw.value?.public_security_url ||
      `http://www.beian.gov.cn/portal/registerSystemInfo?recordcode=${FALLBACK.public_security_number}`,
  }))

  const icpText = computed(() =>
    formatFilingNumber({
      label: merged.value.icp_label,
      number: merged.value.icp_number,
      sequence: merged.value.icp_sequence,
    }),
  )
  const publicSecurityText = computed(() =>
    formatFilingNumber({
      label: merged.value.public_security_label,
      number: merged.value.public_security_number,
    }),
  )

  onMounted(() => {
    void load()
  })

  return { filing: merged, icpText, publicSecurityText, loaded, reload: load }
}
