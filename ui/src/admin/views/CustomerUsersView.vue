<script setup lang="ts">
import { computed, h, onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { Message, Modal } from '@arco-design/web-vue'
import {
  createCustomerUser,
  deleteCustomerUser,
  disableCustomerUser,
  enableCustomerUser,
  getCustomerUser,
  listCustomerUsers,
  revokeCustomerUserSessions,
  updateCustomerUser,
} from '@/admin/services/admin-customer-users'
import { getErrorMessage } from '@/shared/utils/error'
import { type CustomerUser, type CustomerUserStatus } from '@/admin/models/admin-customer-user'
import { useAdminStore } from '@/shared/stores/admin'
import AppConfirmModal from '@/shared/components/AppConfirmModal.vue'
import AppPagination from '@/shared/components/AppPagination.vue'
import { paginationFromState, usePagination } from '@/shared/hooks/use-pagination'
import AppTableScroll from '@/shared/components/AppTableScroll.vue'

const { t } = useI18n()
const adminStore = useAdminStore()
const canCreateUser = computed(() => adminStore.hasPermission('user:create'))
const canUpdateUser = computed(() => adminStore.hasPermission('user:update'))
const canDeleteUser = computed(() => adminStore.hasPermission('user:delete'))

const loading = ref(false)
const actionLoading = ref(false)
const saving = ref(false)
const users = ref<CustomerUser[]>([])
const total = ref(0)
const filters = ref({ keyword: '', status: '' as '' | CustomerUserStatus, current_page: 1, page_size: 20 })

// 新建/编辑用户弹窗
const showCreateModal = ref(false)
const editingUser = ref<CustomerUser | null>(null)
const form = ref({
  email: '',
  name: '',
  password: '',
  username: '',
  phone: '',
})

// 删除确认
const deleteReason = ref('')

const statusOptions = computed(() => [
  { label: t('admin.customerUsers.allStatus'), value: '' },
  { label: t('admin.customerUsers.statusActive'), value: 'active' },
  { label: t('admin.customerUsers.statusDisabled'), value: 'disabled' },
  { label: t('admin.customerUsers.statusRecycled'), value: 'recycled' },
  { label: t('admin.customerUsers.statusDeleted'), value: 'deleted' },
])

const activeCount = computed(() => users.value.filter((user) => user.status === 'active').length)

const formatTime = (value: number | null) => {
  if (!value) return '-'
  return new Date(value * 1000).toLocaleString('zh-CN', { hour12: false })
}

const columns = computed(() => [
  { title: t('admin.customerUsers.user'), slotName: 'user', width: 260 },
  { title: t('admin.customerUsers.status'), slotName: 'status', width: 96 },
  { title: t('admin.customerUsers.onlineStatus'), slotName: 'online_status', width: 110 },
  { title: t('admin.customerUsers.lastLogin'), slotName: 'last_login', width: 190 },
  { title: t('admin.customerUsers.actions'), slotName: 'actions', width: 480 },
])

const loadUsers = async () => {
  loading.value = true
  try {
    const response = await listCustomerUsers(filters.value)
    users.value = response.list
    total.value = response.paginator.total_record
  } catch (error) {
    Message.error(getErrorMessage(error, t('admin.customerUsers.loadFailed')))
  } finally {
    loading.value = false
  }
}

const { page: listPage, pageSize: listPageSize } = paginationFromState(filters)
const { onPageChange, onPageSizeChange } = usePagination({
  page: listPage,
  pageSize: listPageSize,
  total,
  reload: loadUsers,
})

const handleSearch = async () => {
  filters.value.current_page = 1
  await loadUsers()
}

const handleDisable = (user: CustomerUser) => {
  // 禁用会立即踢下线，必须二次确认并说明影响（复用统一确认弹窗基座）。
  disableTarget.value = user
  disableVisible.value = true
}

const disableVisible = ref(false)
const disableTarget = ref<CustomerUser | null>(null)
const disableSubmitting = ref(false)
const disableTargetName = computed(() => {
  const target = disableTarget.value
  return target ? target.name || target.email || target.id : ''
})

const submitDisable = async () => {
  const user = disableTarget.value
  if (!user) return
  disableSubmitting.value = true
  try {
    await disableCustomerUser(user.id, t('admin.customerUsers.disableReason'))
    Message.success(t('admin.customerUsers.userDisabled'))
    disableVisible.value = false
    disableTarget.value = null
    await loadUsers()
  } catch (error) {
    Message.error(getErrorMessage(error, t('admin.customerUsers.disableFailed')))
  } finally {
    disableSubmitting.value = false
  }
}

const handleEnable = async (user: CustomerUser) => {
  actionLoading.value = true
  try {
    await enableCustomerUser(user.id)
    Message.success(t('admin.customerUsers.userEnabled'))
    await loadUsers()
  } catch (error) {
    Message.error(getErrorMessage(error, t('admin.customerUsers.enableFailed')))
  } finally {
    actionLoading.value = false
  }
}

const handleRevokeSessions = async (user: CustomerUser) => {
  actionLoading.value = true
  try {
    const response = await revokeCustomerUserSessions(user.id)
    Message.success(t('admin.customerUsers.sessionsRevoked', { count: response.revoked_sessions }))
  } catch (error) {
    Message.error(getErrorMessage(error, t('admin.customerUsers.revokeSessionsFailed')))
  } finally {
    actionLoading.value = false
  }
}

const copyUserId = async (id: string) => {
  try {
    await navigator.clipboard.writeText(id)
    Message.success(t('admin.customerUsers.idCopied'))
  } catch {
    Message.error(t('admin.customerUsers.copyFailed'))
  }
}

const emailPattern = /^[^\s@]+@[^\s@]+\.[^\s@]+$/

const openCreate = () => {
  editingUser.value = null
  form.value = { email: '', name: '', password: '', username: '', phone: '' }
  showCreateModal.value = true
}

/** 用户全景（I-007）：打开编辑时按详情接口拉一次；失败不影响编辑表单 */
const userOverview = ref<Record<string, any> | null>(null)

const openEdit = async (user: CustomerUser) => {
  editingUser.value = user
  userOverview.value = null
  form.value = {
    email: user.email || '',
    name: user.name || '',
    password: '',
    username: '',
    phone: '',
  }
  showCreateModal.value = true
  try {
    const detail = await getCustomerUser(String(user.id || ''))
    userOverview.value = ((detail as any)?.overview as Record<string, any>) || null
  } catch {
    userOverview.value = null
  }
}

const closeUserModal = () => {
  showCreateModal.value = false
  editingUser.value = null
}

const validateUserForm = () => {
  const email = form.value.email.trim()
  const name = form.value.name.trim()
  // 新建必须填邮箱；编辑用户名注册的账号时允许邮箱为空（只改姓名/手机/密码）。
  if (!email && !editingUser.value) {
    Message.error(t('admin.customerUsers.emailRequired'))
    return null
  }
  if (email && !emailPattern.test(email)) {
    Message.error(t('admin.customerUsers.emailInvalid'))
    return null
  }
  if (!name) {
    Message.error(t('admin.customerUsers.nameRequired'))
    return null
  }
  return { email, name }
}

const handleSaveCreate = async () => {
  const validated = validateUserForm()
  if (!validated) return false
  saving.value = true
  try {
    await createCustomerUser({
      email: validated.email,
      name: validated.name,
      password: form.value.password || undefined,
      username: form.value.username.trim() || undefined,
      phone: form.value.phone.trim() || undefined,
    })
    Message.success(t('admin.customerUsers.userCreated'))
    closeUserModal()
    await loadUsers()
    return true
  } catch (error) {
    Message.error(getErrorMessage(error, t('admin.customerUsers.createFailed')))
    return false
  } finally {
    saving.value = false
  }
}

const handleSaveEdit = async () => {
  if (!editingUser.value) return false
  const validated = validateUserForm()
  if (!validated) return false
  saving.value = true
  try {
    await updateCustomerUser(editingUser.value.id, {
      email: validated.email,
      name: validated.name,
      phone: form.value.phone.trim() || undefined,
      password: form.value.password || undefined,
    })
    Message.success(t('admin.customerUsers.userUpdated'))
    closeUserModal()
    await loadUsers()
    return true
  } catch (error) {
    Message.error(getErrorMessage(error, t('admin.customerUsers.updateFailed')))
    return false
  } finally {
    saving.value = false
  }
}

const handleDelete = (user: CustomerUser) => {
  deleteReason.value = ''
  Modal.confirm({
    title: t('admin.customerUsers.deleteTitle'),
    content: () => h('div', { class: 'space-y-3' }, [
      h('p', t('admin.customerUsers.deleteDesc', { name: user.name || user.email || user.id })),
      h('div', [
        h('div', { class: 'text-xs text-gray-500 mb-1' }, t('admin.customerUsers.deleteReason')),
        h('input', {
          value: deleteReason.value,
          class: 'delete-reason-input',
          placeholder: t('admin.customerUsers.deleteReasonPlaceholder'),
          onInput: (event: Event) => {
            deleteReason.value = (event.target as HTMLInputElement).value
          },
        }),
      ]),
    ]),
    okText: t('admin.customerUsers.deleteUser'),
    okButtonProps: { status: 'danger' },
    cancelText: t('admin.customerUsers.cancel'),
    onBeforeOk: async () => {
      try {
        await deleteCustomerUser(user.id, deleteReason.value.trim())
        Message.success(t('admin.customerUsers.userDeleted'))
        await loadUsers()
        return true
      } catch (error) {
        Message.error(getErrorMessage(error, t('admin.customerUsers.deleteFailed')))
        return false
      }
    },
  })
}

onMounted(async () => {
  await loadUsers()
})
</script>

<template>
  <section class="space-y-6 p-6">
    <!-- 页头 -->
    <header class="flex items-center justify-between">
      <div>
        <h1 class="text-2xl font-semibold text-gray-900">{{ t('admin.customerUsers.title') }}</h1>
        <p class="mt-1 text-sm text-gray-500">{{ t('admin.customerUsers.description') }}</p>
      </div>
      <div class="flex items-center gap-3">
        <div class="flex items-center gap-2 rounded-lg border bg-white px-4 py-2">
          <span class="text-sm text-gray-500">{{ t('admin.customerUsers.activeUsersLabel') }}</span>
          <span class="text-xl font-semibold text-green-600">{{ activeCount }}</span>
        </div>
        <a-button v-if="canCreateUser" type="primary" @click="openCreate">{{ t('admin.customerUsers.createUser') }}</a-button>
      </div>
    </header>

    <!-- 筛选 -->
    <div class="rounded-lg border bg-white p-4">
      <div class="grid gap-3 md:grid-cols-4">
        <a-input v-model="filters.keyword" :placeholder="t('admin.customerUsers.searchPlaceholder')" allow-clear @press-enter="handleSearch" />
        <a-select v-model="filters.status" :options="statusOptions" />
        <a-button type="primary" :loading="loading" @click="handleSearch">{{ t('admin.customerUsers.search') }}</a-button>
      </div>
    </div>

    <!-- 用户表格 -->
    <AppTableScroll>
    <a-table
      :loading="loading"
      :data="users"
      :columns="columns"
      :pagination="false"
      :scroll="{ x: 1140 }"
      :bordered="{ wrapper: true, cell: true }"
      row-key="id"
    >
      <template #columns>
        <a-table-column v-for="col of columns" :key="col.slotName" :title="col.title" :width="col.width">
          <template #cell="{ record }">
            <template v-if="col.slotName === 'user'">
              <div class="flex items-start gap-2">
                <a-avatar :size="32">{{ (record.name || record.email || '?').charAt(0).toUpperCase() }}</a-avatar>
                <div class="cell-stack">
                  <span class="font-medium text-gray-900">{{ record.name || '-' }}</span>
                  <span v-if="record.email" class="cell-sub">{{ record.email }}</span>
                  <span v-if="record.user_no" class="cell-sub">
                    {{ t('admin.customerUsers.userNo') }} {{ record.user_no }}
                    <template v-if="record.username"> · {{ record.username }}</template>
                  </span>
                  <div class="cell-id-row">
                    <span class="cell-id-label">{{ t('admin.customerUsers.accountId') }}</span>
                    <code class="cell-id">{{ record.id }}</code>
                    <a-button size="mini" type="text" @click="copyUserId(record.id)">{{ t('admin.customerUsers.copyId') }}</a-button>
                  </div>
                </div>
              </div>
            </template>
            <template v-else-if="col.slotName === 'status'">
              <a-tag v-if="record.status === 'active'" size="small" color="green">{{ t('admin.customerUsers.pillActive') }}</a-tag>
              <a-tag v-else-if="record.status === 'disabled'" size="small" color="red">{{ t('admin.customerUsers.pillDisabled') }}</a-tag>
              <a-tag v-else-if="record.status === 'recycled'" size="small" color="gold">{{ t('admin.customerUsers.pillRecycled') }}</a-tag>
              <a-tag v-else size="small" color="gray">{{ t('admin.customerUsers.pillDeleted') }}</a-tag>
              <div v-if="record.disabled_reason" class="text-xs text-gray-400 mt-1">{{ record.disabled_reason }}</div>
              <div v-if="record.deleted_reason" class="text-xs text-gray-400 mt-1">{{ record.deleted_reason }}</div>
            </template>
            <template v-else-if="col.slotName === 'online_status'">
              <a-tag v-if="record.is_online" size="small" color="green">{{ t('admin.customerUsers.online') }}</a-tag>
              <a-tag v-else size="small" color="gray">{{ t('admin.customerUsers.offline') }}</a-tag>
            </template>
            <template v-else-if="col.slotName === 'last_login'">
              <div>{{ formatTime(record.last_login_at) }}</div>
              <div v-if="record.last_login_ip" class="text-xs text-gray-400">{{ record.last_login_ip }}</div>
            </template>
            <template v-else-if="col.slotName === 'actions'">
              <template v-if="record.status === 'deleted'">
                <a-space wrap>
                  <a-button size="mini" @click="copyUserId(record.id)">{{ t('admin.customerUsers.copyId') }}</a-button>
                </a-space>
              </template>
              <template v-else-if="record.status === 'recycled'">
                <div class="text-xs text-amber-600 mb-1">{{ t('admin.customerUsers.recycledHint') }}</div>
                <a-space wrap>
                  <a-button size="mini" @click="copyUserId(record.id)">{{ t('admin.customerUsers.copyId') }}</a-button>
                </a-space>
              </template>
              <a-space v-else wrap>
                <a-button
                  v-if="canUpdateUser"
                  size="mini"
                  @click="openEdit(record)"
                >{{ t('admin.customerUsers.editUser') }}</a-button>
                <a-button
                  v-if="record.status === 'active'"
                  size="mini"
                  status="danger"
                  :loading="actionLoading"
                  @click="handleDisable(record)"
                >{{ t('admin.customerUsers.disable') }}</a-button>
                <a-button
                  v-else
                  size="mini"
                  type="primary"
                  :loading="actionLoading"
                  @click="handleEnable(record)"
                >{{ t('admin.customerUsers.enable') }}</a-button>
                <a-button
                  v-if="record.is_online"
                  size="mini"
                  status="warning"
                  :loading="actionLoading"
                  @click="handleRevokeSessions(record)"
                >{{ t('admin.customerUsers.revokeSessions') }}</a-button>
                <a-button
                  v-if="canDeleteUser"
                  size="mini"
                  status="danger"
                  @click="handleDelete(record)"
                >{{ t('admin.customerUsers.deleteUser') }}</a-button>
              </a-space>
            </template>
          </template>
        </a-table-column>
      </template>
    </a-table>
    </AppTableScroll>

    <!-- 分页 -->
    <div class="flex justify-end">
      <AppPagination
        :total="total"
        :current="filters.current_page"
        :page-size="filters.page_size"
        @change="onPageChange"
        @page-size-change="onPageSizeChange"
      />
    </div>

    <!-- 新建/编辑用户弹窗 -->
    <a-modal
      v-model:visible="showCreateModal"
      :title="editingUser ? t('admin.customerUsers.editTitle', { name: editingUser.name || editingUser.email || editingUser.id }) : t('admin.customerUsers.createTitle')"
      :ok-text="t('admin.customerUsers.save')"
      :cancel-text="t('admin.customerUsers.cancel')"
      :ok-loading="saving"
      :mask-closable="false"
      @before-ok="editingUser ? handleSaveEdit() : handleSaveCreate()"
      @cancel="closeUserModal"
    >
      <div
        v-if="editingUser && userOverview"
        class="mb-4 grid grid-cols-2 gap-x-4 gap-y-1.5 rounded-lg bg-surface-2 p-3 text-sm"
      >
        <div>
          <span class="text-muted">{{ t('admin.customerUsers.overview.remaining') }}</span>
          <span class="ml-1 font-medium">{{ userOverview.credit?.remaining ?? '-' }}</span>
        </div>
        <div>
          <span class="text-muted">{{ t('admin.customerUsers.overview.consumed') }}</span>
          <span class="ml-1 font-medium">{{ userOverview.credit?.total_consumed ?? '-' }}</span>
        </div>
        <div>
          <span class="text-muted">{{ t('admin.customerUsers.overview.membership') }}</span>
          <span class="ml-1 font-medium">{{ userOverview.membership?.plan_name || t('admin.customerUsers.overview.none') }}</span>
        </div>
        <div>
          <span class="text-muted">{{ t('admin.customerUsers.overview.devices') }}</span>
          <span class="ml-1 font-medium">{{ userOverview.devices?.online ?? 0 }}/{{ userOverview.devices?.total ?? 0 }}</span>
        </div>
        <div>
          <span class="text-muted">{{ t('admin.customerUsers.overview.conversations') }}</span>
          <span class="ml-1 font-medium">{{ userOverview.conversations ?? '-' }}</span>
        </div>
        <div>
          <span class="text-muted">{{ t('admin.customerUsers.overview.balance') }}</span>
          <span class="ml-1 font-medium">¥{{ userOverview.balance ?? 0 }}</span>
        </div>
      </div>
      <a-form :model="form" layout="vertical">
        <a-form-item :label="t('admin.customerUsers.email')" field="email" :required="true">
          <a-input v-model="form.email" :placeholder="t('admin.customerUsers.email')" allow-clear />
        </a-form-item>
        <a-form-item :label="t('admin.customerUsers.name')" field="name" :required="true">
          <a-input v-model="form.name" :placeholder="t('admin.customerUsers.name')" allow-clear />
        </a-form-item>
        <a-form-item :label="t('admin.customerUsers.password')" field="password">
          <a-input
            v-model="form.password"
            type="password"
            :placeholder="t('admin.customerUsers.passwordPlaceholder')"
          />
        </a-form-item>
        <a-form-item v-if="!editingUser" :label="t('admin.customerUsers.username')" field="username">
          <a-input v-model="form.username" :placeholder="t('admin.customerUsers.usernamePlaceholder')" allow-clear />
        </a-form-item>
        <a-form-item :label="t('admin.customerUsers.phone')" field="phone">
          <a-input v-model="form.phone" :placeholder="t('admin.customerUsers.phonePlaceholder')" allow-clear />
        </a-form-item>
      </a-form>
    </a-modal>

    <AppConfirmModal
      v-model:visible="disableVisible"
      :title="t('admin.customerUsers.disableTitle')"
      :message="t('admin.customerUsers.disableDesc', { name: disableTargetName })"
      :confirm-text="t('admin.customerUsers.disable')"
      :cancel-text="t('admin.customerUsers.cancel')"
      :loading="disableSubmitting"
      confirm-variant="danger"
      @confirm="submitDisable"
    />
  </section>
</template>

<style scoped>
.cell-stack {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}

.cell-sub {
  color: #667085;
  font-size: 12px;
}

.cell-id-row {
  display: flex;
  align-items: center;
  gap: 4px;
}

.cell-id-label {
  font-size: 11px;
  color: #667085;
  white-space: nowrap;
}

.cell-id {
  font-family: 'SFMono-Regular', Consolas, 'Liberation Mono', Menlo, monospace;
  font-size: 11px;
  color: #98a2b3;
}

.delete-reason-input {
  box-sizing: border-box;
  width: 100%;
  height: 32px;
  padding: 0 12px;
  font-size: 14px;
  color: #1d2129;
  background-color: #fff;
  border: 1px solid #e5e6eb;
  border-radius: 4px;
  outline: none;
  transition: border-color 0.1s ease;
}

.delete-reason-input::placeholder {
  color: #c9cdd4;
}

.delete-reason-input:focus {
  border-color: #165dff;
}
</style>