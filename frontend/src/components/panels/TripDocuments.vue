<script setup lang="ts">
import { computed, reactive, ref, watch } from 'vue'
import { ExternalLink, FileText, Pencil, Plus, RefreshCw, Trash2 } from '@lucide/vue'
import { ApiError } from '../../api/client'
import {
  DOCUMENT_CATEGORIES,
  documentCategoryLabel,
  safeDocumentHref,
} from '../../utils/tripWorkspace'
import {
  tripsApi,
  type Document,
  type DocumentCategory,
  type DocumentCreatePayload,
  type DocumentPatchPayload,
  type Item,
  type TripDetail,
} from '../../utils/tripsApi'

interface DocumentForm {
  title: string
  category: DocumentCategory
  day_id: string
  item_id: string
  event_start: string
  event_end: string
  address: string
  url: string
  confirmation_code: string
  notes: string
}

const props = defineProps<{ trip: TripDetail }>()
const emit = defineEmits<{ changed: [] }>()

const categoryFilter = ref<DocumentCategory | ''>('')
const dayFilter = ref('')
const documents = ref<Document[]>([])
const loading = ref(false)
const actionBusy = ref(false)
const error = ref('')
const creating = ref(false)
const editingId = ref<string | null>(null)
const deletingId = ref<string | null>(null)
const editingVersion = ref<number | null>(null)
const originalConfirmationCode = ref<string | null>(null)
const form = reactive<DocumentForm>(blankForm())
let loadSequence = 0

const orderedDays = computed(() => [...props.trip.days].sort((left, right) => (
  left.day_index - right.day_index || left.day_id.localeCompare(right.day_id)
)))
const formItems = computed<Item[]>(() => {
  if (!form.day_id) return []
  return props.trip.items
    .filter((item) => item.day_id === form.day_id)
    .sort((left, right) => (
      left.sort_order - right.sort_order || left.item_id.localeCompare(right.item_id)
    ))
})
const hasActiveFilters = computed(() => Boolean(categoryFilter.value || dayFilter.value))
const editorOpen = computed(() => creating.value || editingId.value !== null)

watch(
  () => props.trip.trip_id,
  () => {
    categoryFilter.value = ''
    dayFilter.value = ''
    closeEditor()
    deletingId.value = null
    void loadDocuments()
  },
  { immediate: true },
)

function blankForm(): DocumentForm {
  return {
    title: '',
    category: 'other',
    day_id: '',
    item_id: '',
    event_start: '',
    event_end: '',
    address: '',
    url: '',
    confirmation_code: '',
    notes: '',
  }
}

function closeEditor() {
  creating.value = false
  editingId.value = null
  editingVersion.value = null
  originalConfirmationCode.value = null
  Object.assign(form, blankForm())
}

function errorMessage(exc: unknown, fallback: string): string {
  if (exc instanceof ApiError) {
    if (exc.status === 409) {
      return '该资料已被更新或不存在（版本冲突），请刷新资料夹后重试。'
    }
    if (exc.status === 404) return '资料或关联的日期、项目已不存在，请刷新后重试。'
    if (exc.message) return exc.message
  }
  return exc instanceof Error && exc.message ? exc.message : fallback
}

async function loadDocuments() {
  const sequence = ++loadSequence
  loading.value = true
  error.value = ''
  try {
    const result = await tripsApi.listDocuments(props.trip.trip_id, {
      category: categoryFilter.value,
      day_id: dayFilter.value,
    })
    if (sequence === loadSequence) documents.value = result
  } catch (exc) {
    if (sequence === loadSequence) {
      error.value = errorMessage(exc, '旅行资料加载失败')
    }
  } finally {
    if (sequence === loadSequence) loading.value = false
  }
}

function openCreate() {
  if (actionBusy.value) return
  deletingId.value = null
  editingId.value = null
  editingVersion.value = null
  originalConfirmationCode.value = null
  Object.assign(form, blankForm())
  creating.value = true
  error.value = ''
}

function inputDateTime(value: string | null): string {
  if (!value) return ''
  return value.replace(' ', 'T').slice(0, 16)
}

function wireDateTime(value: string): string | null {
  const trimmed = value.trim()
  if (!trimmed) return null
  return trimmed.length === 16 ? `${trimmed}:00` : trimmed
}

function fillForm(document: Document) {
  Object.assign(form, {
    title: document.title,
    category: (DOCUMENT_CATEGORIES.some((entry) => entry.value === document.category)
      ? document.category
      : 'other') as DocumentCategory,
    day_id: document.day_id || '',
    item_id: document.item_id || '',
    event_start: inputDateTime(document.event_start),
    event_end: inputDateTime(document.event_end),
    address: document.address || '',
    url: document.url || '',
    confirmation_code: document.confirmation_code || '',
    notes: document.notes || '',
  })
}

async function beginEdit(document: Document) {
  if (actionBusy.value) return
  const tripId = props.trip.trip_id
  actionBusy.value = true
  error.value = ''
  try {
    const detail = await tripsApi.getDocument(tripId, document.document_id)
    if (props.trip.trip_id !== tripId) return
    creating.value = false
    deletingId.value = null
    editingId.value = detail.document_id
    editingVersion.value = detail.version
    originalConfirmationCode.value = detail.confirmation_code
    fillForm(detail)
  } catch (exc) {
    error.value = errorMessage(exc, '资料详情加载失败')
  } finally {
    actionBusy.value = false
  }
}

function chooseFormDay() {
  if (form.item_id && !formItems.value.some((item) => item.item_id === form.item_id)) {
    form.item_id = ''
  }
}

function validateForm(): string {
  if (!form.title.trim()) return '请填写资料标题'
  if (form.event_start && form.event_end) {
    const start = new Date(form.event_start).getTime()
    const end = new Date(form.event_end).getTime()
    if (Number.isFinite(start) && Number.isFinite(end) && end < start) {
      return '结束时间不能早于开始时间'
    }
  }
  if (form.url.trim() && !safeDocumentHref(form.url)) {
    return '链接仅支持有效的 http:// 或 https:// 地址'
  }
  return ''
}

function payload(): DocumentCreatePayload {
  return {
    title: form.title.trim(),
    category: form.category,
    day_id: form.day_id || null,
    item_id: form.day_id && form.item_id ? form.item_id : null,
    event_start: wireDateTime(form.event_start),
    event_end: wireDateTime(form.event_end),
    address: form.address.trim() || null,
    url: form.url.trim() || null,
    confirmation_code: form.confirmation_code.trim() || null,
    notes: form.notes.trim() || null,
  }
}

function patchPayload(data: DocumentCreatePayload): DocumentPatchPayload {
  const { confirmation_code: confirmationCode, ...fields } = data
  // The list API masks this field. Only send it when the user actually changed
  // the value loaded from the single-document endpoint: blank means "clear".
  if (confirmationCode === originalConfirmationCode.value) return fields
  return { ...fields, confirmation_code: confirmationCode }
}

async function saveDocument() {
  if (actionBusy.value) return
  const invalid = validateForm()
  if (invalid) {
    error.value = invalid
    return
  }
  const data = payload()
  const tripId = props.trip.trip_id
  const documentId = editingId.value
  const version = editingVersion.value
  actionBusy.value = true
  error.value = ''
  try {
    if (documentId !== null && version !== null) {
      await tripsApi.updateDocument(
        tripId,
        documentId,
        patchPayload(data),
        version,
      )
    } else {
      await tripsApi.createDocument(tripId, data)
    }
    closeEditor()
    await loadDocuments()
    emit('changed')
  } catch (exc) {
    error.value = errorMessage(exc, '保存资料失败')
  } finally {
    actionBusy.value = false
  }
}

async function deleteDocument(document: Document) {
  if (actionBusy.value || deletingId.value !== document.document_id) return
  const tripId = props.trip.trip_id
  actionBusy.value = true
  error.value = ''
  try {
    await tripsApi.removeDocument(tripId, document.document_id, document.version)
    deletingId.value = null
    if (editingId.value === document.document_id) closeEditor()
    await loadDocuments()
    emit('changed')
  } catch (exc) {
    error.value = errorMessage(exc, '删除资料失败')
  } finally {
    actionBusy.value = false
  }
}

function linkedDayLabel(dayId: string | null): string {
  const day = props.trip.days.find((entry) => entry.day_id === dayId)
  return day ? `DAY ${day.day_index} · ${day.day_date || '日期未定'}` : ''
}

function linkedItemTitle(itemId: string | null): string {
  return props.trip.items.find((item) => item.item_id === itemId)?.title || ''
}

function dateTimeLabel(value: string | null): string {
  if (!value) return ''
  return value.replace('T', ' ').slice(0, 16)
}
</script>

<template>
  <section class="document-library" aria-labelledby="trip-documents-heading">
    <header class="documents-header">
      <div>
        <span class="eyebrow">TRAVEL DOCUMENTS</span>
        <h3 id="trip-documents-heading">旅行资料夹</h3>
        <p>集中保存订单确认、票据与地点信息，共 {{ trip.document_count }} 份。</p>
      </div>
      <div class="documents-header-actions">
        <button
          type="button"
          class="quiet-button"
          :disabled="actionBusy || loading"
          @click="loadDocuments"
        ><RefreshCw :size="13" />刷新</button>
        <button
          type="button"
          class="primary-button"
          :disabled="actionBusy"
          @click="openCreate"
        ><Plus :size="13" />新建资料</button>
      </div>
    </header>

    <div class="document-filters">
      <label>
        <span>分类</span>
        <select
          v-model="categoryFilter"
          aria-label="资料分类筛选"
          :disabled="loading"
          @change="loadDocuments"
        >
          <option value="">全部分类</option>
          <option
            v-for="category in DOCUMENT_CATEGORIES"
            :key="category.value"
            :value="category.value"
          >{{ category.label }}</option>
        </select>
      </label>
      <label>
        <span>日期</span>
        <select
          v-model="dayFilter"
          aria-label="资料日期筛选"
          :disabled="loading"
          @change="loadDocuments"
        >
          <option value="">全部日期</option>
          <option v-for="day in orderedDays" :key="day.day_id" :value="day.day_id">
            DAY {{ day.day_index }} · {{ day.day_date || '日期未定' }}
          </option>
        </select>
      </label>
    </div>

    <div v-if="error" class="document-error" role="alert">{{ error }}</div>

    <form
      v-if="editorOpen"
      class="document-editor"
      @submit.prevent="saveDocument"
    >
      <div class="editor-heading">
        <h4>{{ editingId ? '编辑旅行资料' : '新建旅行资料' }}</h4>
        <span>{{ editingId ? '保存时仅更新有改动的确认号' : '带 * 的字段为必填项' }}</span>
      </div>
      <div class="document-form-grid">
        <label class="wide">
          <span>标题 *</span>
          <input v-model="form.title" aria-label="资料标题" maxlength="200" placeholder="例如：羽田机场酒店确认单" />
        </label>
        <label>
          <span>分类 *</span>
          <select v-model="form.category" aria-label="资料分类">
            <option
              v-for="category in DOCUMENT_CATEGORIES"
              :key="category.value"
              :value="category.value"
            >{{ category.label }}</option>
          </select>
        </label>
        <label>
          <span>关联日期（可选）</span>
          <select v-model="form.day_id" aria-label="关联日期" @change="chooseFormDay">
            <option value="">不关联日期</option>
            <option v-for="day in orderedDays" :key="day.day_id" :value="day.day_id">
              DAY {{ day.day_index }} · {{ day.day_date || '日期未定' }}
            </option>
          </select>
        </label>
        <label>
          <span>关联项目（可选）</span>
          <select
            v-model="form.item_id"
            aria-label="关联项目"
            :disabled="!form.day_id || !formItems.length"
          >
            <option value="">不关联项目</option>
            <option v-for="item in formItems" :key="item.item_id" :value="item.item_id">
              {{ item.title }}
            </option>
          </select>
        </label>
        <label>
          <span>开始时间</span>
          <input v-model="form.event_start" type="datetime-local" aria-label="资料开始时间" />
        </label>
        <label>
          <span>结束时间</span>
          <input v-model="form.event_end" type="datetime-local" aria-label="资料结束时间" />
        </label>
        <label class="wide">
          <span>地址</span>
          <input v-model="form.address" aria-label="资料地址" maxlength="500" placeholder="酒店、机场或场馆地址" />
        </label>
        <label class="wide">
          <span>链接</span>
          <input v-model="form.url" aria-label="资料链接" maxlength="2048" placeholder="https://…" />
        </label>
        <label class="wide">
          <span>确认号</span>
          <input
            v-model="form.confirmation_code"
            aria-label="资料确认号"
            maxlength="128"
            autocomplete="off"
            placeholder="订单或预约确认号"
          />
          <small v-if="editingId">未改动时不会提交此字段；清空保存会明确清除已有确认号。</small>
        </label>
        <label class="wide">
          <span>备注</span>
          <textarea v-model="form.notes" rows="3" aria-label="资料备注" placeholder="取件方式、联系电话或注意事项" />
        </label>
      </div>
      <div class="form-actions">
        <button type="submit" class="primary-button" :disabled="actionBusy">
          {{ actionBusy ? '保存中…' : (editingId ? '保存修改' : '保存资料') }}
        </button>
        <button type="button" class="quiet-button" :disabled="actionBusy" @click="closeEditor">取消</button>
      </div>
    </form>

    <div v-if="loading" class="documents-state" aria-live="polite">正在读取旅行资料…</div>
    <div v-else-if="!documents.length" class="documents-state">
      <FileText :size="22" />
      <strong>{{ hasActiveFilters ? '没有符合条件的资料' : '旅行资料夹还是空的' }}</strong>
      <span>{{ hasActiveFilters ? '可以调整分类或日期筛选。' : '新建资料，保存酒店确认单、票据或常用联系方式。' }}</span>
    </div>
    <div v-else class="document-list">
      <article
        v-for="document in documents"
        :key="document.document_id"
        class="document-card"
      >
        <div class="document-card-main">
          <span class="category-badge">{{ documentCategoryLabel(document.category) }}</span>
          <div class="document-copy">
            <h4>{{ document.title }}</h4>
            <p v-if="document.event_start || document.event_end" class="document-time">
              {{ dateTimeLabel(document.event_start) || '未设开始时间' }}
              <template v-if="document.event_end"> — {{ dateTimeLabel(document.event_end) }}</template>
            </p>
            <p v-if="document.day_id || document.item_id" class="document-links-meta">
              <span v-if="document.day_id">关联 {{ linkedDayLabel(document.day_id) }}</span>
              <span v-if="document.item_id"> · {{ linkedItemTitle(document.item_id) || '行程项目' }}</span>
            </p>
            <p v-if="document.address" class="document-address">{{ document.address }}</p>
            <p v-if="document.notes" class="document-notes">{{ document.notes }}</p>
            <a
              v-if="safeDocumentHref(document.url)"
              class="document-url"
              :href="safeDocumentHref(document.url) || undefined"
              target="_blank"
              rel="noopener noreferrer"
            ><ExternalLink :size="12" />打开资料链接</a>
            <span v-else-if="document.url" class="invalid-url">链接地址无效或不是 http/https，已禁止打开</span>
          </div>
        </div>
        <div class="document-actions">
          <button
            type="button"
            class="quiet-button"
            :disabled="actionBusy"
            :aria-label="`编辑资料 ${document.title}`"
            @click="beginEdit(document)"
          ><Pencil :size="12" />编辑</button>
          <template v-if="deletingId !== document.document_id">
            <button
              type="button"
              class="quiet-button danger"
              :disabled="actionBusy"
              :aria-label="`删除资料 ${document.title}`"
              @click="deletingId = document.document_id"
            ><Trash2 :size="12" />删除</button>
          </template>
          <template v-else>
            <button
              type="button"
              class="quiet-button danger"
              :disabled="actionBusy"
              @click="deleteDocument(document)"
            >确认删除</button>
            <button
              type="button"
              class="quiet-button"
              :disabled="actionBusy"
              @click="deletingId = null"
            >取消</button>
          </template>
        </div>
      </article>
    </div>
  </section>
</template>

<style scoped>
.document-library { margin-top: 22px; padding: 16px; border: 1px solid var(--app-border); border-radius: var(--app-radius-xl); background: var(--app-bg-card); }
.quiet-button, .primary-button { padding: 6px 10px; border: 1px solid var(--app-border); border-radius: var(--app-radius-lg); background: var(--app-bg-card); color: var(--app-text-secondary); font-size: 11px; }
.quiet-button:hover:not(:disabled) { border-color: var(--app-brand-deep); color: var(--app-brand-deep); }
.primary-button { border-color: var(--app-brand); background: var(--app-brand); color: #fff; }
.primary-button:hover:not(:disabled) { background: var(--app-brand-hover); }
.quiet-button.danger { color: var(--app-error); }
.quiet-button:disabled, .primary-button:disabled { cursor: not-allowed; opacity: .45; }
.documents-header { display: flex; align-items: flex-start; justify-content: space-between; gap: 16px; }
.eyebrow { color: var(--app-brand-deep); font-size: 9px; font-weight: 600; letter-spacing: .13em; }
.documents-header h3 { margin: 5px 0 3px; font-size: 15px; font-weight: 600; }
.documents-header p { margin: 0; color: var(--app-text-tertiary); font-size: 10px; }
.documents-header-actions, .document-actions { display: flex; align-items: center; gap: 5px; flex-wrap: wrap; }
.documents-header-actions button, .document-actions button { display: inline-flex; align-items: center; gap: 4px; }
.document-filters { display: flex; align-items: end; gap: 10px; margin-top: 14px; padding: 10px; border-radius: var(--app-radius-lg); background: var(--app-bg-content); }
.document-filters label { display: grid; min-width: 150px; gap: 4px; color: var(--app-text-secondary); font-size: 10px; }
.document-filters select, .document-editor input, .document-editor select, .document-editor textarea { min-width: 0; padding: 7px 8px; border: 1px solid var(--app-border); border-radius: var(--app-radius-lg); background: var(--app-bg-content); color: var(--app-text-primary); font: inherit; font-size: 11px; }
.document-error { margin-top: 10px; padding: 9px 11px; border-radius: var(--app-radius-lg); background: color-mix(in srgb, var(--app-error) 8%, var(--app-bg-card)); color: var(--app-error); font-size: 11px; }
.document-editor { margin-top: 12px; padding: 13px; border: 1px solid var(--app-border); border-radius: var(--app-radius-lg); background: var(--app-bg-content); }
.editor-heading { display: flex; align-items: center; justify-content: space-between; gap: 10px; margin-bottom: 10px; }
.editor-heading h4 { margin: 0; font-size: 12px; font-weight: 600; }
.editor-heading span { color: var(--app-text-tertiary); font-size: 9px; }
.document-form-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px; }
.document-form-grid label { display: grid; gap: 4px; color: var(--app-text-secondary); font-size: 10px; }
.document-form-grid label.wide { grid-column: 1 / -1; }
.document-form-grid small { color: var(--app-text-tertiary); font-size: 9px; }
.documents-state { display: grid; min-height: 120px; place-content: center; justify-items: center; gap: 5px; color: var(--app-text-tertiary); font-size: 11px; text-align: center; }
.documents-state strong { color: var(--app-text-secondary); font-size: 12px; font-weight: 500; }
.document-list { display: grid; gap: 8px; margin-top: 12px; }
.document-card { display: flex; align-items: flex-start; justify-content: space-between; gap: 12px; padding: 11px; border: 1px solid var(--app-border-subtle); border-radius: var(--app-radius-lg); }
.document-card-main { display: flex; min-width: 0; align-items: flex-start; gap: 9px; }
.category-badge { flex: none; padding: 2px 7px; border-radius: 999px; background: var(--app-brand-soft); color: var(--app-brand-deep); font-size: 9px; }
.document-copy { min-width: 0; }
.document-copy h4 { margin: 0 0 3px; font-size: 12px; font-weight: 600; }
.document-copy p { margin: 2px 0 0; color: var(--app-text-tertiary); font-size: 10px; overflow-wrap: anywhere; }
.document-copy .document-notes { color: var(--app-text-secondary); white-space: pre-wrap; }
.document-url { display: inline-flex; align-items: center; gap: 4px; margin-top: 5px; color: var(--app-brand-deep); font-size: 10px; text-decoration: none; }
.document-url:hover { text-decoration: underline; }
.invalid-url { display: inline-block; margin-top: 5px; color: var(--app-error); font-size: 9px; }
@media (max-width: 680px) {
  .documents-header, .document-card { flex-direction: column; }
  .document-filters, .document-form-grid { display: grid; grid-template-columns: 1fr; }
  .document-form-grid label.wide { grid-column: auto; }
}
</style>
