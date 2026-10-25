import { config } from '@vue/test-utils'
import { createTestI18n } from '@/shared/i18n'

config.global.plugins = [...(config.global.plugins || []), createTestI18n()]
