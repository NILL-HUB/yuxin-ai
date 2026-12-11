import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { nextTick } from 'vue'

import SettingModal from '@/user/layouts/components/SettingModal.vue'

const storeState = vi.hoisted(() => ({
  proxy: null as Record<string, unknown> | null,
}))

const mocks = vi.hoisted(() => ({
  account: {} as Record<string, unknown>,
  accountUpdate: vi.fn(),
  loadCurrentUser: vi.fn(),
  messageSuccess: vi.fn(),
  messageError: vi.fn(),
  messageWarning: vi.fn(),
  messageInfo: vi.fn(),
  handleProvider: vi.fn(),
  sendBindPhoneCode: vi.fn(),
  bindPhone: vi.fn(),
  unbindPhone: vi.fn(),
  sendVerifyEmailCode: vi.fn(),
  verifyEmail: vi.fn(),
  getPrivacyStatus: vi.fn(),
  updateUserNo: vi.fn(),
}))

const account = (overrides: Record<string, unknown> = {}) => ({
  id: 'account-1',
  name: 'tester',
  email: 'tester@example.com',
  email_verified: false,
  phone: '',
  phone_verified: false,
  avatar: '',
  last_login_ip: '',
  last_login_location: '',
  last_login_at: 0,
  created_at: 0,
  password_set: true,
  oauth_bindings: [],
  ...overrides,
})

const baseAccount = account()

vi.mock('@/shared/stores/account', async () => {
  const { reactive } = await import('vue')
  return {
    useAccountStore: () => {
      // 与真实 Pinia store 一致：account 是响应式对象，模板直接读取即可随更新重渲染
      storeState.proxy = reactive(mocks.account)
      return {
        account: storeState.proxy,
        update: mocks.accountUpdate,
      }
    },
  }
})

vi.mock('@/shared/hooks/use-account', async () => {
  const { ref } = await import('vue')
  return {
    useGetCurrentUser: () => ({
      current_user: ref({}),
      loadCurrentUser: mocks.loadCurrentUser,
    }),
    useGetAccountLoginHistory: () => ({
      loading: ref(false),
      history_state: ref({ history: [], total: 0, current_page: 1, page_size: 5 }),
      loadAccountLoginHistory: vi.fn(),
    }),
    useGetAccountSessions: () => ({
      loading: ref(false),
      session_state: ref({ session_capable: false, current_session_id: null, sessions: [] }),
      loadAccountSessions: vi.fn(),
    }),
    useUpdateAvatar: () => ({ handleUpdateAvatar: vi.fn() }),
    useUpdateName: () => ({ handleUpdateName: vi.fn() }),
    useUpdatePassword: () => ({ handleUpdatePassword: vi.fn() }),
    useSendChangeEmailCode: () => ({ loading: ref(false), handleSendChangeEmailCode: vi.fn() }),
    useUpdateEmail: () => ({ loading: ref(false), handleUpdateEmail: vi.fn() }),
    useUnbindOAuth: () => ({ handleUnbindOAuth: vi.fn() }),
    useSendBindPhoneCode: () => ({
      loading: ref(false),
      handleSendBindPhoneCode: mocks.sendBindPhoneCode,
    }),
    useBindPhone: () => ({ loading: ref(false), handleBindPhone: mocks.bindPhone }),
    useUnbindPhone: () => ({ loading: ref(false), handleUnbindPhone: mocks.unbindPhone }),
    useSendVerifyEmailCode: () => ({
      loading: ref(false),
      handleSendVerifyEmailCode: mocks.sendVerifyEmailCode,
    }),
    useVerifyEmail: () => ({ loading: ref(false), handleVerifyEmail: mocks.verifyEmail }),
    useRevokeAccountSession: () => ({ handleRevokeAccountSession: vi.fn() }),
    useRevokeOtherAccountSessions: () => ({
      loading: ref(false),
      handleRevokeOtherAccountSessions: vi.fn(),
    }),
  }
})

vi.mock('@/shared/services/account', () => ({
  getAiWatermark: vi.fn().mockResolvedValue({ data: { enabled: false } }),
  updateAiWatermark: vi.fn(),
  updateUserNo: mocks.updateUserNo,
}))

vi.mock('@/shared/services/privacy', () => ({
  getPrivacyStatus: mocks.getPrivacyStatus,
  setupPrivacyPin: vi.fn(),
  changePrivacyPin: vi.fn(),
  disablePrivacyPin: vi.fn(),
  resetPrivacyPin: vi.fn(),
  sendPrivacyResetCode: vi.fn(),
}))

vi.mock('@/shared/hooks/use-upload-file', () => ({
  useUploadImage: () => ({
    image_url: { value: '' },
    handleUploadImage: vi.fn(),
  }),
}))

vi.mock('@/shared/hooks/use-oauth', () => ({
  useProvider: () => ({
    redirect_url: { value: '' },
    handleProvider: mocks.handleProvider,
  }),
}))

vi.mock('@arco-design/web-vue', () => ({
  Message: {
    success: mocks.messageSuccess,
    error: mocks.messageError,
    warning: mocks.messageWarning,
    info: mocks.messageInfo,
  },
}))

const inputStub = {
  props: ['modelValue', 'placeholder'],
  emits: ['update:modelValue'],
  template:
    '<input :value="modelValue" :placeholder="placeholder" @input="$emit(\'update:modelValue\', $event.target.value)" />',
}

const buttonStub = {
  props: ['loading', 'disabled', 'type', 'status'],
  emits: ['click'],
  template:
    '<button type="button" :disabled="loading || disabled" @click="$emit(\'click\')"><slot /></button>',
}

const tagStub = {
  props: ['color'],
  template: '<span><slot /></span>',
}

const formStub = {
  template: '<div><slot /></div>',
}

const formItemStub = {
  props: ['field', 'label'],
  template: '<div><slot /></div>',
}

const inputPasswordStub = inputStub

const mountSecurityTab = async (accountData: Record<string, unknown>) => {
  mocks.account = accountData
  mocks.accountUpdate.mockClear()
  mocks.loadCurrentUser.mockResolvedValue(accountData)
  const wrapper = mount(SettingModal, {
    props: {
      visible: true,
      initialTab: 'security',
    },
    global: {
      stubs: {
        'a-modal': {
          template: '<div><slot /></div>',
        },
        'a-input': inputStub,
        'a-input-password': inputPasswordStub,
        'a-button': buttonStub,
        'a-tag': tagStub,
        'a-form': formStub,
        'a-form-item': formItemStub,
        'a-pagination': true,
        'a-select': true,
        'a-input-search': true,
      },
    },
  })
  await flushPromises()
  return wrapper
}

const mountProfileTab = async (accountData: Record<string, unknown>) => {
  mocks.account = accountData
  mocks.accountUpdate.mockClear()
  mocks.loadCurrentUser.mockResolvedValue(accountData)
  const wrapper = mount(SettingModal, {
    props: {
      visible: true,
      initialTab: 'profile',
    },
    global: {
      stubs: {
        'a-modal': {
          template: '<div><slot /></div>',
        },
        'a-input': inputStub,
        'a-input-password': inputPasswordStub,
        'a-button': buttonStub,
        'a-tag': tagStub,
        'a-form': formStub,
        'a-form-item': formItemStub,
        'a-pagination': true,
        'a-select': true,
        'a-input-search': true,
      },
    },
  })
  await flushPromises()
  return wrapper
}

describe('SettingModal security tab', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mocks.account = baseAccount
  })

  it('renders masked phone and verified badge when phone is bound', async () => {
    const wrapper = await mountSecurityTab(account({ phone: '138****8000', phone_verified: true }))

    expect(wrapper.text()).toContain('138****8000')
    expect(wrapper.text()).toContain('已绑定')
    expect(wrapper.text()).toContain('解绑')
  })

  it('renders unbound phone state with bind button', async () => {
    const wrapper = await mountSecurityTab(baseAccount)

    expect(wrapper.text()).toContain('绑定手机号')
    expect(wrapper.text()).toContain('未绑定')
  })

  it('renders email verified badge when email is verified', async () => {
    const wrapper = await mountSecurityTab(account({ email_verified: true }))

    expect(wrapper.text()).toContain('已验证')
    expect(wrapper.text()).not.toContain('验证邮箱')
  })

  it('runs the bind phone flow', async () => {
    mocks.sendBindPhoneCode.mockResolvedValue({ message: '验证码已发送' })
    mocks.bindPhone.mockResolvedValue({ message: '手机号绑定成功' })
    mocks.loadCurrentUser.mockResolvedValue(
      account({ phone: '138****8000', phone_verified: true }),
    )
    const wrapper = await mountSecurityTab(baseAccount)

    await wrapper.findAll('button').find((b) => b.text() === '绑定手机号')!.trigger('click')
    await flushPromises()

    const phoneInput = wrapper
      .findAll('input')
      .find((i) => i.attributes('placeholder') === '请输入手机号')!
    await phoneInput.setValue('13800138000')

    await wrapper.findAll('button').find((b) => b.text() === '发送验证码')!.trigger('click')
    await flushPromises()
    expect(mocks.sendBindPhoneCode).toHaveBeenCalledWith('13800138000')

    const codeInput = wrapper
      .findAll('input')
      .find((i) => i.attributes('placeholder') === '请输入6位验证码')!
    await codeInput.setValue('123456')

    await wrapper.findAll('button').find((b) => b.text() === '确认绑定')!.trigger('click')
    await flushPromises()

    expect(mocks.bindPhone).toHaveBeenCalledWith('13800138000', '123456')
    expect(mocks.loadCurrentUser).toHaveBeenCalled()
    expect(mocks.accountUpdate).toHaveBeenCalled()
  })

  it('runs the unbind phone flow', async () => {
    mocks.unbindPhone.mockResolvedValue({ message: '手机号解绑成功' })
    mocks.loadCurrentUser.mockResolvedValue(baseAccount)
    vi.spyOn(window, 'confirm').mockReturnValue(true)
    const wrapper = await mountSecurityTab(account({ phone: '138****8000', phone_verified: true }))

    await wrapper.findAll('button').find((b) => b.text() === '解绑')!.trigger('click')
    await flushPromises()

    const codeInput = wrapper
      .findAll('input')
      .find((i) => i.attributes('placeholder') === '请输入6位验证码')!
    await codeInput.setValue('123456')

    const confirmButtons = wrapper.findAll('button').filter((b) => b.text() === '解绑')
    await confirmButtons[confirmButtons.length - 1].trigger('click')
    await flushPromises()

    expect(mocks.unbindPhone).toHaveBeenCalledWith('123456')
    expect(mocks.loadCurrentUser).toHaveBeenCalled()
  })

  it('runs the email verification flow', async () => {
    mocks.sendVerifyEmailCode.mockResolvedValue({ message: '验证码已发送' })
    mocks.verifyEmail.mockResolvedValue({ message: '邮箱验证成功' })
    mocks.loadCurrentUser.mockResolvedValue(account({ email_verified: true }))
    const wrapper = await mountSecurityTab(baseAccount)

    await wrapper.findAll('button').find((b) => b.text() === '验证邮箱')!.trigger('click')
    await flushPromises()

    await wrapper.findAll('button').find((b) => b.text() === '发送验证码')!.trigger('click')
    await flushPromises()
    expect(mocks.sendVerifyEmailCode).toHaveBeenCalled()

    const codeInput = wrapper
      .findAll('input')
      .find((i) => i.attributes('placeholder') === '请输入6位验证码')!
    await codeInput.setValue('123456')

    await wrapper.findAll('button').find((b) => b.text() === '确认验证')!.trigger('click')
    await flushPromises()

    expect(mocks.verifyEmail).toHaveBeenCalledWith('123456')
    expect(mocks.loadCurrentUser).toHaveBeenCalled()
    expect(mocks.accountUpdate).toHaveBeenCalled()
  })
})


describe('SettingModal profile tab', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mocks.account = baseAccount
  })

  it('renders the profile email directly from the account store (no stale snapshot)', async () => {
    const data = account({ email: 'old-email@example.com' })
    const wrapper = await mountProfileTab(data)
    const emailInput = wrapper.find('input[data-test="profile-email"]')

    expect((emailInput.element as HTMLInputElement).value).toBe('old-email@example.com')

    // 换绑成功后账号 store 被更新：展示必须立刻跟随，不能等刷新页面
    storeState.proxy!.email = 'new-email@example.com'
    await nextTick()

    expect((emailInput.element as HTMLInputElement).value).toBe('new-email@example.com')
  })

  it('updates the editable user ID and follows the store', async () => {
    mocks.updateUserNo.mockResolvedValue({
      data: { user_no: '88888888', user_no_next_change_at: 4102444800 },
    })
    const wrapper = await mountProfileTab(
      account({ user_no: '12345678', user_no_next_change_at: 0 })
    )

    const editButton = wrapper
      .findAll('button')
      .find((button) => button.attributes('title') === '修改用户ID')
    expect(editButton).toBeTruthy()
    await editButton!.trigger('click')

    const input = wrapper.find('input[data-test="user-no-input"]')
    expect(input.exists()).toBe(true)
    await input.setValue('88888888')

    await wrapper.find('button[data-test="user-no-save"]').trigger('click')
    await flushPromises()

    expect(mocks.updateUserNo).toHaveBeenCalledWith('88888888')
    expect(mocks.accountUpdate).toHaveBeenCalledWith({
      user_no: '88888888',
      user_no_next_change_at: 4102444800,
    })
    expect(mocks.messageSuccess).toHaveBeenCalled()
  })
})

describe('SettingModal privacy tab', () => {
  it('loads privacy status when the tab is opened after mount', async () => {
    mocks.getPrivacyStatus.mockResolvedValue({ enabled: true, pin_set_at: 1, locked_until: null })
    mocks.account = baseAccount
    const wrapper = mount(SettingModal, {
      props: { visible: true, initialTab: 'profile' },
      global: {
        stubs: {
          'a-modal': { template: '<div><slot /></div>' },
          'a-input': inputStub,
          'a-input-password': inputPasswordStub,
          'a-button': buttonStub,
          'a-tag': tagStub,
          'a-form': formStub,
          'a-form-item': formItemStub,
          'a-pagination': true,
          'a-select': true,
          'a-input-search': true,
        },
      },
    })
    await flushPromises()
    const privacyTab = wrapper.findAll('button').find((btn) => btn.text().includes('隐私与安全'))
    expect(privacyTab).toBeTruthy()
    await privacyTab!.trigger('click')
    await flushPromises()

    expect(mocks.getPrivacyStatus).toHaveBeenCalled()
    expect(wrapper.text()).toContain('已启用')
  })
})
