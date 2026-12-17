<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import { Download, Heart, Pencil, RotateCcw, ShieldCheck, Trash2, X } from '@lucide/vue'
import { apiBlob, apiRequest } from '../../api/client'
import { humanValue } from '../../utils/links'
import { archiveReason, archiveTime, archivedItems, categoryLabel } from '../../utils/memory'

interface MemoryItem {
  id: string
  category: string
  value: unknown
  scope: 'global' | 'trip'
  trip_id?: string | null
  source: string
  status: 'proposed' | 'active' | 'archived'
  evidence: Record<string, unknown>
  updated_at?: string | null
  expires_at?: string | null
  version: number
}

interface MemoryCandidate {
  id: string
  category: string
  value: unknown
  trip_ids: string[]
  memory_ids: string[]
  trip_count: number
}

const items = ref<MemoryItem[]>([])
const candidates = ref<MemoryCandidate[]>([])
const suppressions = ref<Array<{ category: string; created_at?: string | null }>>([])
const loading = ref(true), error = ref('')
const selectedCandidates = ref<string[]>([])
const editingId = ref<string | null>(null)
const edit = reactive({ category: '', value: '', scope: 'global' as 'global' | 'trip' })

const grouped = computed(() => {
  const map = new Map<string, MemoryItem[]>()
  for (const item of items.value.filter((item) => item.status !== 'archived')) {
    map.set(item.category, [...(map.get(item.category) || []), item])
  }
  return [...map.entries()].sort(([a], [b]) => a.localeCompare(b, 'zh-CN'))
})
const archived = computed(() =>
  archivedItems(items.value).sort((a, b) => String(b.updated_at || '').localeCompare(String(a.updated_at || ''))),
)

async function load() {
  loading.value = true
  error.value = ''
  try {
    const [memory, pending, suppressed] = await Promise.all([
      apiRequest<{ items: MemoryItem[] }>('/api/memory'),
      apiRequest<{ candidates: MemoryCandidate[] }>('/api/memory/candidates'),
      apiRequest<{ suppressions: Array<{ category: string; created_at?: string | null }> }>('/api/memory/suppressions'),
    ])
    items.value = memory.items
    candidates.value = pending.candidates
    suppressions.value = suppressed.suppressions
  } catch (exc) {
    error.value = exc instanceof Error ? exc.message : '偏好加载失败'
  } finally {
    loading.value = false
  }
}

function beginEdit(item: MemoryItem) {
  editingId.value = item.id
  edit.category = item.category
  edit.value = humanValue(item.value)
  edit.scope = item.scope
}

async function saveEdit(item: MemoryItem) {
  try {
    const updated = await apiRequest<MemoryItem>(`/api/memory/${encodeURIComponent(item.id)}`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        category: edit.category.trim() || item.category,
        value: edit.value,
        scope: edit.scope,
        expected_version: item.version,
      }),
    })
    items.value = items.value.map((row) => (row.id === item.id ? updated : row))
    editingId.value = null
  } catch (exc) {
    error.value = exc instanceof Error ? exc.message : '保存失败'
  }
}

async function archive(item: MemoryItem) {
  try {
    const result = await apiRequest<{ archived: boolean; item: MemoryItem }>(
      `/api/memory/${encodeURIComponent(item.id)}`, { method: 'DELETE' },
    )
    items.value = items.value.map((row) => (row.id === item.id ? result.item : row))
  } catch (exc) {
    error.value = exc instanceof Error ? exc.message : '删除失败'
  }
}

async function restore(item: MemoryItem) {
  try {
    const updated = await apiRequest<MemoryItem>(`/api/memory/${encodeURIComponent(item.id)}`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ status: 'active', expected_version: item.version }),
    })
    items.value = items.value.map((row) => (row.id === item.id ? updated : row))
  } catch (exc) {
    error.value = exc instanceof Error ? exc.message : '恢复失败'
  }
}

async function purge(item: MemoryItem) {
  if (!window.confirm(`彻底删除「${humanValue(item.value)}」后无法恢复，确定继续？`)) return
  try {
    await apiRequest(`/api/memory/${encodeURIComponent(item.id)}/purge`, { method: 'DELETE' })
    items.value = items.value.filter((row) => row.id !== item.id)
  } catch (exc) {
    error.value = exc instanceof Error ? exc.message : '彻底删除失败'
  }
}

async function purgeArchived() {
  if (!archived.value.length) return
  if (!window.confirm(`彻底删除全部 ${archived.value.length} 条已归档记忆后无法恢复，确定继续？`)) return
  try {
    await apiRequest('/api/memory/archived/purge', { method: 'DELETE' })
    items.value = items.value.filter((row) => row.status !== 'archived')
  } catch (exc) {
    error.value = exc instanceof Error ? exc.message : '清理失败'
  }
}

async function restoreRecording(category: string) {
  try {
    await apiRequest(`/api/memory/suppressions/${encodeURIComponent(category)}`, { method: 'DELETE' })
    suppressions.value = suppressions.value.filter((row) => row.category !== category)
  } catch (exc) {
    error.value = exc instanceof Error ? exc.message : '恢复记录失败'
  }
}

async function exportMemory() {
  try {
    const blob = await apiBlob('/api/memory/export')
    const url = URL.createObjectURL(blob)
    const link = document.createElement('a')
    link.href = url
    link.download = 'tripflow-memory.json'
    link.click()
    URL.revokeObjectURL(url)
  } catch (exc) {
    error.value = exc instanceof Error ? exc.message : '导出失败'
  }
}

async function confirmCandidates() {
  if (!selectedCandidates.value.length) return
  try {
    const result = await apiRequest<{ items: MemoryItem[] }>('/api/memory/candidates/confirm', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ candidate_ids: selectedCandidates.value }),
    })
    items.value = [...items.value, ...result.items]
    candidates.value = candidates.value.filter((candidate) => !selectedCandidates.value.includes(candidate.id))
    selectedCandidates.value = []
  } catch (exc) {
    error.value = exc instanceof Error ? exc.message : '确认失败'
  }
}

onMounted(load)
</script>

<template>
  <section class="preferences-page">
    <header class="page-header">
      <div><span>LONG-TERM MEMORY</span><h2>我的偏好</h2><p>这些内容只保存在 TripFlow 账号中，不会作为普通对话内容发送给第三方插件。</p></div>
      <button type="button" class="secondary-button" @click="exportMemory"><Download :size="14" />导出</button>
    </header>
    <div v-if="error" class="page-error">{{ error }}</div>

    <section v-if="candidates.length" class="candidate-section">
      <h3>也许可以记住</h3>
      <p>这些偏好在多趟行程中重复出现。确认后才会进入长期偏好。</p>
      <label v-for="candidate in candidates" :key="candidate.id">
        <input v-model="selectedCandidates" type="checkbox" :value="candidate.id" />
        <span><strong>{{ candidate.category }}</strong>{{ humanValue(candidate.value) }}<small>出现在 {{ candidate.trip_count }} 趟行程中</small></span>
      </label>
      <button type="button" class="primary-button" :disabled="!selectedCandidates.length" @click="confirmCandidates">确认选中项</button>
    </section>
    <section v-if="suppressions.length" class="suppression-section">
      <h3>不再记录</h3>
      <p>你要求过这些类别不要再记录；恢复后新的明确陈述会重新被记住。</p>
      <div v-for="row in suppressions" :key="row.category" class="suppression-row">
        <span>{{ categoryLabel(row.category) }}</span>
        <button type="button" class="quiet-button" @click="restoreRecording(row.category)">恢复记录</button>
      </div>
    </section>

    <div v-if="loading" class="empty-state">正在读取偏好…</div>
    <div v-else-if="!grouped.length" class="empty-state">
      <div><Heart :size="22" /><p>还没有保存偏好。在对话里直接说出饮食、节奏或同行偏好即可。</p></div>
    </div>
    <div v-else class="memory-groups">
      <section v-for="[category, rows] in grouped" :key="category" class="memory-group">
        <header><h3>{{ category }}</h3><span>{{ rows.length }} 条</span></header>
        <article v-for="item in rows" :key="item.id" class="memory-item">
          <template v-if="editingId === item.id">
            <div class="edit-grid">
              <label>分类<input v-model="edit.category" /></label>
              <label>范围<select v-model="edit.scope"><option value="global">全局</option><option value="trip">单趟行程</option></select></label>
              <label class="wide">内容<textarea v-model="edit.value" rows="3" /></label>
            </div>
            <div class="item-actions">
              <button type="button" class="quiet-button" @click="editingId = null"><X :size="13" />取消</button>
              <button type="button" class="primary-button" @click="saveEdit(item)">保存</button>
            </div>
          </template>
          <template v-else>
            <div class="item-copy">
              <p>{{ humanValue(item.value) }}</p>
              <div><span :class="item.scope">{{ item.scope === 'global' ? '全局' : '当前行程' }}</span><small>{{ item.source === 'user_explicit' ? '你明确说过' : item.source === 'user_confirmed' ? '你确认过' : '系统推断' }}</small></div>
            </div>
            <div class="item-actions">
              <button type="button" class="quiet-button" @click="beginEdit(item)"><Pencil :size="13" />编辑</button>
              <button type="button" class="quiet-button danger" @click="archive(item)"><Trash2 :size="13" />删除</button>
            </div>
          </template>
        </article>
      </section>
    </div>
    <section v-if="archived.length" class="archived-section">
      <header class="archived-header">
        <div><h3>已归档</h3><span>{{ archived.length }} 条</span></div>
        <button type="button" class="quiet-button danger" @click="purgeArchived">
          <Trash2 :size="13" />清空已归档
        </button>
      </header>
      <article v-for="item in archived" :key="item.id" class="memory-item archived-item">
        <div class="item-copy">
          <p>{{ humanValue(item.value) }}</p>
          <div>
            <span>{{ archiveReason(item) }}</span>
            <small v-if="archiveTime(item)">{{ archiveTime(item) }}</small>
          </div>
        </div>
        <div class="item-actions">
          <button type="button" class="quiet-button" @click="restore(item)"><RotateCcw :size="13" />恢复</button>
          <button type="button" class="quiet-button danger" @click="purge(item)"><Trash2 :size="13" />彻底删除</button>
        </div>
      </article>
    </section>
    <footer class="privacy-note"><ShieldCheck :size="14" />敏感字段与第三方插件调用分开保存；授权凭证不会出现在偏好列表中。</footer>
  </section>
</template>

<style scoped>
.preferences-page { height: 100%; overflow-y: auto; padding: 32px max(28px, calc((100% - 880px) / 2)); }
.page-header { display: flex; align-items: flex-start; justify-content: space-between; gap: 20px; margin-bottom: 24px; }
.page-header span { color: var(--app-brand-deep); font-size: 9px; font-weight: 600; letter-spacing: .13em; }
h2 { margin: 7px 0 5px; font-size: 22px; font-weight: 500; }
.page-header p, .candidate-section > p { margin: 0; color: var(--app-text-tertiary); font-size: 11px; line-height: 1.7; }
.page-error { margin-bottom: 16px; padding: 9px 11px; border-radius: var(--app-radius-lg); background: color-mix(in srgb, var(--app-error) 8%, var(--app-bg-card)); color: var(--app-error); font-size: 11px; }
.candidate-section { margin-bottom: 24px; padding: 14px; border: 1px solid var(--app-border); border-radius: var(--app-radius-xl); background: var(--app-bg-card); }
.candidate-section h3 { margin: 0 0 4px; font-size: 13px; }
.candidate-section label { display: flex; align-items: flex-start; gap: 9px; padding: 9px 0; border-top: 1px solid var(--app-border-subtle); font-size: 12px; }
.candidate-section label span { display: flex; flex-direction: column; gap: 2px; }
.candidate-section label strong { font-size: 10px; color: var(--app-text-tertiary); }
.candidate-section label small { color: var(--app-text-tertiary); font-size: 10px; }
.candidate-section > button { margin-top: 7px; }
.memory-group { margin-bottom: 24px; }
.memory-group > header { display: flex; align-items: center; gap: 7px; margin-bottom: 8px; }
.memory-group h3 { margin: 0; font-size: 12px; font-weight: 600; }
.memory-group > header span { color: var(--app-text-tertiary); font-size: 10px; }
.memory-item { display: flex; align-items: flex-start; gap: 14px; padding: 12px; border-top: 1px solid var(--app-border-subtle); }
.memory-item:last-child { border-bottom: 1px solid var(--app-border-subtle); }
.item-copy { min-width: 0; flex: 1; }
.item-copy p { margin: 0 0 7px; font-size: 13px; line-height: 1.6; }
.item-copy div { display: flex; align-items: center; gap: 8px; color: var(--app-text-tertiary); font-size: 10px; }
.item-copy div span { padding: 1px 6px; border-radius: var(--app-radius-pill); background: var(--app-bg-hover); }
.item-copy div span.trip { color: var(--app-brand-deep); background: var(--app-brand-soft); }
.item-actions { display: flex; flex: none; gap: 3px; }
.item-actions button { display: inline-flex; align-items: center; gap: 4px; min-height: 28px; padding-inline: 8px; font-size: 10px; }
.danger { color: var(--app-error); }
.edit-grid { display: grid; width: 100%; grid-template-columns: 1fr 1fr; gap: 9px; }
.edit-grid label { display: grid; gap: 4px; color: var(--app-text-tertiary); font-size: 10px; }
.edit-grid .wide { grid-column: 1 / -1; }
.edit-grid input, .edit-grid select, .edit-grid textarea { padding: 7px 8px; border: 1px solid var(--app-border); border-radius: var(--app-radius-lg); background: var(--app-bg-card); font-size: 12px; }
.privacy-note { display: flex; align-items: center; gap: 6px; color: var(--app-text-tertiary); font-size: 10px; }
.archived-section { margin-top: 26px; padding-top: 18px; border-top: 1px solid var(--app-border); }
.archived-header { display: flex; align-items: center; justify-content: space-between; margin-bottom: 8px; }
.archived-header > div { display: flex; align-items: center; gap: 7px; }
.archived-header h3 { margin: 0; font-size: 12px; font-weight: 600; }
.archived-header span { color: var(--app-text-tertiary); font-size: 10px; }
.archived-item { opacity: .86; }
.suppression-section { margin-bottom: 24px; padding: 14px; border: 1px solid var(--app-border); border-radius: var(--app-radius-xl); background: var(--app-bg-card); }
.suppression-section h3 { margin: 0 0 4px; font-size: 13px; }
.suppression-section p { margin: 0 0 8px; color: var(--app-text-tertiary); font-size: 11px; line-height: 1.6; }
.suppression-row { display: flex; align-items: center; justify-content: space-between; padding: 7px 0; border-top: 1px solid var(--app-border-subtle); font-size: 12px; }
@media (max-width: 680px) {
  .preferences-page { padding: 24px 16px; }
  .page-header { flex-direction: column; }
  .memory-item { flex-direction: column; }
  .item-actions { align-self: flex-end; }
}
</style>
