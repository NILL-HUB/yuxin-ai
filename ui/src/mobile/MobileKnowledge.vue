<template>
  <div class="m2-page">
    <IosNavBar
      large
      :title="t('mobile.knowledge.title')"
      :subtitle="t('mobile.knowledge.subtitle')"
      back-to="/m/home"
    >
      <template #right>
        <IosButton size="sm" variant="tinted" data-test="create-kb" @click="openCreate">
          {{ t('mobile.knowledge.new') }}
        </IosButton>
      </template>
    </IosNavBar>

    <div class="m2-body">
      <IosField
        v-model="searchWord"
        inputmode="search"
        :placeholder="t('mobile.knowledge.searchPlaceholder')"
      />

      <p v-if="loading && bases.length === 0" class="mk-hint">{{ t('mobile.common.loading') }}</p>

      <IosList v-else-if="bases.length">
        <IosListRow
          v-for="kb in bases"
          :key="kb.id"
          clickable
          :label="kb.name"
          :description="kb.description || ''"
          :value="`${kb.document_count || 0} ${t('mobile.knowledge.docs')}`"
          chevron
          @click="openBase(kb.id)"
        >
          <template #icon>
            <icon-book class="ios-row__icon" />
          </template>
        </IosListRow>
      </IosList>

      <IosEmpty
        v-else-if="!loading"
        :title="searchWord.trim() ? t('mobile.knowledge.emptySearch') : t('mobile.knowledge.empty')"
      />

      <div v-if="hasMore" class="mk-more">
        <IosButton size="sm" variant="tinted" :loading="loading" @click="loadMore">
          {{ t('mobile.knowledge.loadMore') }}
        </IosButton>
      </div>
    </div>

    <IosSheet v-model:visible="createVisible" :title="t('mobile.knowledge.createTitle')">
      <div class="mk-form">
        <IosField
          v-model="form.name"
          :label="t('mobile.knowledge.nameLabel')"
          :placeholder="t('mobile.knowledge.namePlaceholder')"
          :maxlength="80"
        />
        <IosField
          v-model="form.description"
          :label="t('mobile.knowledge.descriptionLabel')"
          :placeholder="t('mobile.knowledge.descriptionPlaceholder')"
          :maxlength="200"
        />
        <div class="mk-field">
          <span class="mk-field__label">{{ t('mobile.knowledge.baseTypeLabel') }}</span>
          <IosSegmented v-model="form.base_type" :options="baseTypeOptions" />
        </div>
        <IosButton
          variant="filled"
          block
          :loading="creating"
          :disabled="!form.name.trim()"
          data-test="submit-create-kb"
          @click="createBase"
        >
          {{ creating ? t('mobile.knowledge.creating') : t('mobile.knowledge.createAction') }}
        </IosButton>
      </div>
    </IosSheet>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { useI18n } from 'vue-i18n'
import { Message } from '@arco-design/web-vue'
import { IosButton, IosEmpty, IosField, IosList, IosListRow, IosNavBar, IosSegmented, IosSheet } from './components/ios'
import { createKnowledgeBase, getKnowledgeBasesWithPage } from '@/shared/services/knowledge-base'
import { getErrorMessage } from '@/shared/utils/error'
import type { KnowledgeBaseType } from '@/shared/models/knowledge-base'

type KnowledgeBaseItem = {
  id: string
  name: string
  description?: string
  document_count?: number
  character_count?: number
  base_type?: string
  storage_location?: string
}

const { t } = useI18n()
const router = useRouter()

const bases = ref<KnowledgeBaseItem[]>([])
const loading = ref(false)
const paginator = ref({ current_page: 1, total_page: 0, total_record: 0 })
const searchWord = ref('')
let searchTimer: ReturnType<typeof setTimeout> | undefined

const createVisible = ref(false)
const creating = ref(false)
const form = ref<{ name: string; description: string; base_type: KnowledgeBaseType }>({
  name: '',
  description: '',
  base_type: 'mixed',
})

const baseTypeOptions = computed(() => [
  { value: 'mixed', label: t('space.datasets.baseType.mixed') },
  { value: 'document', label: t('space.datasets.baseType.document') },
  { value: 'image', label: t('space.datasets.baseType.image') },
  { value: 'video', label: t('space.datasets.baseType.video') },
  { value: 'audio', label: t('space.datasets.baseType.audio') },
])

const hasMore = computed(() => paginator.value.current_page < paginator.value.total_page)

const load = async (reset = true) => {
  if (loading.value) return
  loading.value = true
  const page = reset ? 1 : paginator.value.current_page + 1
  try {
    const resp = await getKnowledgeBasesWithPage(page, 20, searchWord.value.trim())
    const data = resp.data as {
      list?: KnowledgeBaseItem[]
      paginator?: { current_page?: number; total_page?: number; total_record?: number }
    }
    const list = data?.list || []
    bases.value = reset ? list : [...bases.value, ...list]
    paginator.value = {
      current_page: Number(data?.paginator?.current_page ?? page),
      total_page: Number(data?.paginator?.total_page ?? 0),
      total_record: Number(data?.paginator?.total_record ?? bases.value.length),
    }
  } catch (error) {
    if (reset) bases.value = []
    Message.error(getErrorMessage(error, t('mobile.knowledge.loadFailed')))
  } finally {
    loading.value = false
  }
}

const loadMore = () => void load(false)

const openBase = (id: string) => {
  void router.push({ name: 'mobile-knowledge-detail', params: { dataset_id: id } })
}

const openCreate = () => {
  form.value = { name: '', description: '', base_type: 'mixed' }
  createVisible.value = true
}

const createBase = async () => {
  const name = form.value.name.trim()
  if (!name || creating.value) return
  creating.value = true
  try {
    await createKnowledgeBase({
      name,
      description: form.value.description.trim(),
      icon: '',
      base_type: form.value.base_type,
      partition_mode: 'none',
      storage_location: 'cloud',
    })
    Message.success(t('mobile.knowledge.createSuccess'))
    createVisible.value = false
    await load(true)
  } catch (error) {
    Message.error(getErrorMessage(error, t('mobile.knowledge.createFailed')))
  } finally {
    creating.value = false
  }
}

watch(searchWord, () => {
  if (searchTimer) clearTimeout(searchTimer)
  searchTimer = setTimeout(() => void load(true), 300)
})

onMounted(() => void load(true))
</script>

<style scoped>
.mk-hint {
  padding: 20px 0;
  text-align: center;
  font-size: 13px;
  color: var(--ios-label-2, var(--aicss-muted));
}
.mk-more {
  display: flex;
  justify-content: center;
  padding: 12px 0;
}
.mk-form {
  display: flex;
  flex-direction: column;
  gap: 14px;
  padding: 4px 0 10px;
}
.mk-field {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.mk-field__label {
  font-size: 13px;
  color: var(--ios-label-2, var(--aicss-muted));
}
</style>
