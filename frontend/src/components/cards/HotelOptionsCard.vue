<script setup lang="ts">
import { computed, reactive, ref, watch } from 'vue'
import { Check, ExternalLink, MapPin } from '@lucide/vue'
import type { Artifact } from '../../types/chat'
import { safeHref } from '../../utils/links'

interface HotelOption {
  name: string
  area: string
  rating?: number
  star?: number
  price_cny_per_night?: number
  total_cny?: number
  link: string
  image: string
  summary: string
  tags: string[]
}

interface StayOption {
  city: string
  checkin: string
  checkout: string
  nights?: number
  stayKey: string
  status: string
  anchor: string
  anchorMatched: boolean
  anchorFallback: boolean
  message: string
  hotels: HotelOption[]
}

interface PendingHotelAction {
  kind: 'choice' | 'split' | 'merge'
  stayKey?: string
}

const props = withDefaults(defineProps<{
  artifact: Artifact
  busy?: boolean
}>(), {
  busy: false,
})
const emit = defineEmits<{
  'hotel-choice': [payload: {
    artifact_id: string
    selections: Array<{ stay_key: string; hotel_index: number }>
  }]
  'hotel-split': [{ artifact_id: string; stay_key: string; split_date: string }]
  'hotel-merge': [{ artifact_id: string; stay_key: string }]
}>()

const selected = reactive<Record<string, number>>({})
const pendingAction = ref<PendingHotelAction | null>(null)
const editingSplitKey = ref<string | null>(null)
const splitDate = ref('')

function object(value: unknown): Record<string, unknown> | null {
  return value && typeof value === 'object' && !Array.isArray(value)
    ? value as Record<string, unknown>
    : null
}

function text(value: unknown): string {
  return typeof value === 'string' ? value.trim() : ''
}

function numeric(value: unknown): number | undefined {
  return typeof value === 'number' && Number.isFinite(value) ? value : undefined
}

function parseIsoDate(value: string): Date | null {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(value)
  if (!match) return null
  const year = Number(match[1])
  const month = Number(match[2])
  const day = Number(match[3])
  const parsed = new Date(Date.UTC(year, month - 1, day))
  if (
    parsed.getUTCFullYear() !== year
    || parsed.getUTCMonth() !== month - 1
    || parsed.getUTCDate() !== day
  ) return null
  return parsed
}

function nightsBetween(checkin: string, checkout: string): number | undefined {
  const start = parseIsoDate(checkin)
  const end = parseIsoDate(checkout)
  if (!start || !end) return undefined
  const nights = Math.round((end.getTime() - start.getTime()) / 86_400_000)
  return nights > 0 ? nights : undefined
}

function normalizeHotel(value: unknown): HotelOption | null {
  const row = object(value)
  if (!row) return null
  const name = text(row.name)
  if (!name) return null
  const tags = Array.isArray(row.tags)
    ? row.tags.map((item) => text(item)).filter(Boolean).slice(0, 4)
    : []
  return {
    name,
    area: text(row.area),
    rating: numeric(row.rating),
    star: numeric(row.star),
    price_cny_per_night: numeric(row.price_cny_per_night),
    total_cny: numeric(row.total_cny),
    link: safeHref(row.link) || '',
    image: safeHref(row.image) || '',
    summary: text(row.summary),
    tags,
  }
}

const data = computed<Record<string, unknown>>(() => object(props.artifact.data) || {})
const notes = computed<string[]>(() => {
  const raw = data.value.notes
  return Array.isArray(raw) ? raw.map((item) => text(item)).filter(Boolean) : []
})
const stays = computed<StayOption[]>(() => {
  const raw = data.value.stays
  if (!Array.isArray(raw)) return []
  return raw.flatMap((value) => {
    const row = object(value)
    if (!row) return []
    const city = text(row.city)
    const checkin = text(row.checkin)
    const checkout = text(row.checkout)
    const key = text(row.stayKey) || text(row.stay_key) || `${city}|${checkin}|${checkout}`
    if (!city || !key) return []
    const hotels = Array.isArray(row.hotels)
      ? row.hotels.flatMap((hotel) => {
          const normalized = normalizeHotel(hotel)
          return normalized ? [normalized] : []
        })
      : []
    const nights = numeric(row.nights) || nightsBetween(checkin, checkout)
    return [{
      city,
      checkin,
      checkout,
      nights: nights && nights > 0 ? nights : undefined,
      stayKey: key,
      status: text(row.status),
      anchor: text(row.anchor),
      anchorMatched: Boolean(row.anchor_matched),
      anchorFallback: Boolean(row.anchor_fallback),
      message: text(row.message),
      hotels,
    }]
  })
})

const selectableStays = computed(() => stays.value.filter((stay) => stay.hotels.length > 0))
const selectedCount = computed(() => selectableStays.value.filter(
  (stay) => selected[stay.stayKey] !== undefined,
).length)
const locked = computed(() => props.busy || pendingAction.value !== null)
const ready = computed(() => (
  selectableStays.value.length > 0
  && selectableStays.value.every((stay) => selected[stay.stayKey] !== undefined)
))

function clearSelections() {
  for (const key of Object.keys(selected)) delete selected[key]
}

function clearTransientState() {
  pendingAction.value = null
  editingSplitKey.value = null
  splitDate.value = ''
}

watch(
  () => props.artifact,
  (next, previous) => {
    if (!previous) return
    if (next.id !== previous.id) {
      clearSelections()
      clearTransientState()
      return
    }
    if (next.data !== previous.data) {
      const present = new Set(stays.value.map((stay) => stay.stayKey))
      for (const key of Object.keys(selected)) {
        if (!present.has(key)) delete selected[key]
      }
      clearTransientState()
    }
  },
)

watch(
  () => stays.value.map((stay) => stay.stayKey).join('\u0000'),
  (signature, previous) => {
    if (previous === undefined) return
    const present = new Set(stays.value.map((stay) => stay.stayKey))
    for (const key of Object.keys(selected)) {
      if (!present.has(key)) delete selected[key]
    }
    if (signature !== previous) clearTransientState()
  },
)

watch(
  () => props.busy,
  (current, previous) => {
    if (previous && !current && pendingAction.value) clearTransientState()
  },
)

function stayDateLabel(stay: StayOption): string {
  if (stay.checkin && stay.checkout) {
    return `${stay.checkin} 至 ${stay.checkout}${stay.nights ? ` · ${stay.nights} 晚` : ''}`
  }
  return stay.checkin || stay.checkout
}

function nearbyLabel(stay: StayOption): string {
  if (stay.anchor && stay.anchorMatched) return `靠近 ${stay.anchor}`
  if (stay.anchor && stay.anchorFallback) return `${stay.anchor}附近无结果 · 按城市推荐`
  if (stay.anchor) return `按城市推荐（参考 ${stay.anchor}）`
  return '按城市推荐'
}

function selectHotel(stayKey: string, index: number) {
  if (locked.value) return
  selected[stayKey] = index
}

function submit() {
  if (!ready.value || locked.value) return
  pendingAction.value = { kind: 'choice' }
  emit('hotel-choice', {
    artifact_id: props.artifact.id,
    selections: selectableStays.value.map((stay) => ({
      stay_key: stay.stayKey,
      hotel_index: selected[stay.stayKey],
    })),
  })
}

function cityStayCount(city: string): number {
  return stays.value.filter((stay) => stay.city === city).length
}

function canSplit(stay: StayOption): boolean {
  return (stay.nights || 0) > 1 && cityStayCount(stay.city) < 4
}

function canMerge(stay: StayOption, index: number): boolean {
  for (let cursor = index - 1; cursor >= 0; cursor -= 1) {
    const previous = stays.value[cursor]
    if (previous.city === stay.city && previous.checkout === stay.checkin) return true
  }
  for (let cursor = index + 1; cursor < stays.value.length; cursor += 1) {
    const next = stays.value[cursor]
    if (next.city === stay.city && stay.checkout === next.checkin) return true
  }
  return false
}

function splitOptions(stay: StayOption): Array<{ value: string; label: string }> {
  const start = parseIsoDate(stay.checkin)
  const end = parseIsoDate(stay.checkout)
  if (!start || !end) return []
  const options: Array<{ value: string; label: string }> = []
  for (
    let cursor = start.getTime() + 86_400_000;
    cursor < end.getTime();
    cursor += 86_400_000
  ) {
    const value = new Date(cursor).toISOString().slice(0, 10)
    const before = Math.round((cursor - start.getTime()) / 86_400_000)
    const after = Math.round((end.getTime() - cursor) / 86_400_000)
    options.push({
      value,
      label: `${value} · 前 ${before} 晚 + 后 ${after} 晚`,
    })
  }
  return options
}

function openSplit(stay: StayOption) {
  if (locked.value || !canSplit(stay)) return
  if (editingSplitKey.value === stay.stayKey) {
    editingSplitKey.value = null
    splitDate.value = ''
    return
  }
  editingSplitKey.value = stay.stayKey
  splitDate.value = splitOptions(stay)[0]?.value || ''
}

function cancelSplit() {
  if (locked.value) return
  editingSplitKey.value = null
  splitDate.value = ''
}

function confirmSplit(stay: StayOption) {
  if (
    locked.value
    || editingSplitKey.value !== stay.stayKey
    || !splitOptions(stay).some((option) => option.value === splitDate.value)
  ) return
  pendingAction.value = { kind: 'split', stayKey: stay.stayKey }
  emit('hotel-split', {
    artifact_id: props.artifact.id,
    stay_key: stay.stayKey,
    split_date: splitDate.value,
  })
}

function mergeStay(stay: StayOption, index: number) {
  if (locked.value || !canMerge(stay, index)) return
  pendingAction.value = { kind: 'merge', stayKey: stay.stayKey }
  emit('hotel-merge', {
    artifact_id: props.artifact.id,
    stay_key: stay.stayKey,
  })
}

function pendingFor(kind: PendingHotelAction['kind'], stayKey?: string): boolean {
  return (
    pendingAction.value?.kind === kind
    && (!stayKey || pendingAction.value.stayKey === stayKey)
  )
}
</script>

<template>
  <div class="hotel-options-card">
    <div class="options-intro">
      <strong>按景点分配推荐酒店</strong>
      <p>每段住宿选 1 家；同一城市可拆分住宿、分别选择不同酒店，确认后会结合机票、景点和所选酒店生成最终行程。</p>
    </div>
    <section v-for="(stay, stayIndex) in stays" :key="stay.stayKey" class="stay-group">
      <header class="stay-header">
        <div class="stay-heading">
          <strong>{{ stay.city }}</strong>
          <span v-if="stayDateLabel(stay)" class="stay-date">{{ stayDateLabel(stay) }}</span>
        </div>
        <div class="stay-tools">
          <span class="stay-nearby">
            <MapPin :size="11" aria-hidden="true" />
            {{ nearbyLabel(stay) }}
          </span>
          <div v-if="canSplit(stay) || canMerge(stay, stayIndex)" class="stay-actions">
            <button
              v-if="canSplit(stay)"
              type="button"
              class="split-stay"
              :disabled="locked"
              @click="openSplit(stay)"
            >{{ pendingFor('split', stay.stayKey) ? '正在拆分…' : '拆分/换酒店' }}</button>
            <button
              v-if="canMerge(stay, stayIndex)"
              type="button"
              class="merge-stay"
              :disabled="locked"
              @click="mergeStay(stay, stayIndex)"
            >{{ pendingFor('merge', stay.stayKey) ? '正在合并…' : '合并住宿' }}</button>
          </div>
        </div>
      </header>
      <div v-if="editingSplitKey === stay.stayKey" class="split-editor">
        <label :for="`split-date-${stayIndex}`">选择拆分日期</label>
        <select
          :id="`split-date-${stayIndex}`"
          v-model="splitDate"
          class="split-date"
          :disabled="locked"
        >
          <option
            v-for="option in splitOptions(stay)"
            :key="option.value"
            :value="option.value"
          >{{ option.label }}</option>
        </select>
        <div class="split-actions">
          <button type="button" class="split-cancel" :disabled="locked" @click="cancelSplit">
            取消
          </button>
          <button
            type="button"
            class="split-confirm"
            :disabled="locked || !splitDate"
            @click="confirmSplit(stay)"
          >{{ pendingFor('split', stay.stayKey) ? '正在更新…' : '确认拆分' }}</button>
        </div>
      </div>
      <p v-if="!stay.hotels.length" class="stay-empty">
        {{ stay.message || '未查到酒店，暂时无法为该住宿段选择酒店。' }}
      </p>
      <article
        v-for="(hotel, index) in stay.hotels"
        :key="`${stay.stayKey}-${index}`"
        class="option-row"
        :class="{ selected: selected[stay.stayKey] === index }"
      >
        <img
          v-if="hotel.image"
          :src="hotel.image"
          :alt="hotel.name"
          class="option-thumb"
          loading="lazy"
          width="72"
          height="56"
        />
        <div class="option-copy">
          <strong>{{ hotel.name }}</strong>
          <p class="option-facts">
            <span v-if="hotel.star">{{ hotel.star }}星</span>
            <span v-if="hotel.rating != null">评分 {{ hotel.rating }}</span>
            <span v-if="hotel.area">{{ hotel.area }}</span>
          </p>
          <small v-if="hotel.summary">{{ hotel.summary }}</small>
          <div v-if="hotel.tags.length" class="option-tags">
            <span v-for="tag in hotel.tags" :key="tag">{{ tag }}</span>
          </div>
        </div>
        <div class="option-side">
          <strong v-if="hotel.price_cny_per_night != null" class="option-price">
            ¥{{ hotel.price_cny_per_night }}<small>/晚</small>
          </strong>
          <small v-if="hotel.total_cny != null" class="option-total">
            {{ stay.nights ? `${stay.nights} 晚约 ¥${hotel.total_cny}` : `约 ¥${hotel.total_cny}` }}
          </small>
          <div class="option-actions">
            <a
              v-if="hotel.link"
              :href="hotel.link"
              target="_blank"
              rel="noopener noreferrer"
            >
              查看 <ExternalLink :size="12" />
            </a>
            <span v-else class="no-link">暂无详情链接</span>
            <button
              type="button"
              class="select-hotel"
              :class="{ selected: selected[stay.stayKey] === index }"
              :aria-pressed="selected[stay.stayKey] === index"
              :disabled="locked"
              @click="selectHotel(stay.stayKey, index)"
            >
              <Check v-if="selected[stay.stayKey] === index" :size="12" aria-hidden="true" />
              {{ selected[stay.stayKey] === index ? '已选择' : '选择这家' }}
            </button>
          </div>
        </div>
      </article>
    </section>
    <p v-if="!stays.length" class="options-empty">酒店卡片暂无候选，请稍后重试。</p>
    <div v-if="notes.length" class="option-notes">
      <p v-for="note in notes" :key="note">{{ note }}</p>
    </div>
    <footer class="options-footer">
      <span class="options-progress">
        已选 {{ selectedCount }} / {{ selectableStays.length }} 段
      </span>
      <button
        type="button"
        class="confirm-hotel-choice"
        :disabled="!ready || locked"
        @click="submit"
      >
        {{ pendingFor('choice') ? '正在提交…' : '确认酒店并生成最终行程' }}
      </button>
    </footer>
  </div>
</template>

<style scoped>
.hotel-options-card { display: grid; gap: 12px; padding: 0 12px 12px; }
.options-intro strong { display: block; color: var(--app-text-primary); font-size: 13px; font-weight: 650; }
.options-intro p { margin: 3px 0 0; color: var(--app-text-secondary); font-size: 11px; line-height: 1.55; }
.stay-group { padding-top: 11px; border-top: 1px solid var(--app-border-subtle); }
.stay-header { display: flex; align-items: flex-start; justify-content: space-between; gap: 8px; margin-bottom: 4px; }
.stay-heading { display: flex; min-width: 0; align-items: baseline; gap: 7px; flex-wrap: wrap; }
.stay-heading strong { color: var(--app-text-primary); font-size: 13px; font-weight: 650; }
.stay-date { color: var(--app-text-tertiary); font-size: 10.5px; font-variant-numeric: tabular-nums; }
.stay-tools { display: grid; flex: none; justify-items: end; gap: 5px; }
.stay-actions { display: flex; gap: 5px; flex-wrap: wrap; justify-content: flex-end; }
.stay-actions button { min-height: 24px; padding: 0 7px; border: 1px solid var(--app-border); border-radius: var(--app-radius-pill); background: var(--app-bg-card); color: var(--app-link); font-size: 9.5px; font-weight: 600; }
.stay-actions button:disabled { opacity: .5; cursor: not-allowed; }
.stay-nearby { display: inline-flex; flex: none; align-items: center; gap: 3px; padding: 1px 6px; border-radius: var(--app-radius-pill); background: var(--app-brand-soft); color: var(--app-brand-deep); font-size: 10px; font-weight: 600; }
.split-editor { display: grid; grid-template-columns: auto minmax(0, 1fr) auto; gap: 7px; align-items: center; margin: 7px 0; padding: 8px; border: 1px solid color-mix(in srgb, var(--app-brand) 28%, var(--app-border)); border-radius: var(--app-radius-lg); background: var(--app-brand-soft); font-size: 10.5px; }
.split-editor label { color: var(--app-text-secondary); font-weight: 600; }
.split-date { min-width: 0; min-height: 27px; padding: 0 6px; border: 1px solid var(--app-border); border-radius: var(--app-radius-lg); background: var(--app-bg-card); color: var(--app-text-primary); font-size: 10.5px; }
.split-actions { display: flex; gap: 5px; }
.split-actions button { min-height: 27px; padding: 0 8px; border-radius: var(--app-radius-lg); font-size: 10px; font-weight: 600; }
.split-cancel { border: 1px solid var(--app-border); background: var(--app-bg-card); color: var(--app-text-secondary); }
.split-confirm { border: 1px solid var(--app-brand); background: var(--app-brand); color: var(--app-text-inverse); }
.split-actions button:disabled { opacity: .5; cursor: not-allowed; }
.stay-empty { margin: 6px 0 0; color: var(--app-text-tertiary); font-size: 11px; line-height: 1.6; }
.option-row { display: flex; justify-content: space-between; gap: 10px; padding: 10px 0; border-top: 1px solid var(--app-border-subtle); }
.option-row:first-of-type { border-top: 0; }
.option-row.selected .option-copy strong { color: var(--app-brand-deep); }
.option-thumb { width: 72px; height: 56px; flex: none; border-radius: 10px; background: var(--app-bg-hover); object-fit: cover; }
.option-copy { min-width: 0; flex: 1; }
.option-copy strong { font-size: 12.5px; font-weight: 600; }
.option-facts { display: flex; gap: 7px; margin: 4px 0 0; flex-wrap: wrap; color: var(--app-text-tertiary); font-size: 10.5px; }
.option-copy small { display: block; margin-top: 4px; color: var(--app-text-tertiary); font-size: 10px; line-height: 1.5; }
.option-tags { display: flex; gap: 4px; margin-top: 5px; flex-wrap: wrap; }
.option-tags span { padding: 1px 5px; border-radius: var(--app-radius-pill); background: var(--app-bg-hover); color: var(--app-text-secondary); font-size: 9px; }
.option-side { display: flex; flex: none; flex-direction: column; align-items: flex-end; gap: 4px; }
.option-price { font-size: 15px; font-weight: 650; }
.option-price small { color: var(--app-text-tertiary); font-size: 10px; font-weight: 400; }
.option-total { color: var(--app-text-tertiary); font-size: 9.5px; }
.option-actions { display: flex; align-items: center; gap: 7px; margin-top: 2px; }
.option-actions a { display: inline-flex; align-items: center; gap: 3px; font-size: 10.5px; text-decoration: none; }
.option-actions .no-link { color: var(--app-text-tertiary); font-size: 9px; }
.select-hotel { display: inline-flex; min-height: 27px; align-items: center; gap: 3px; padding: 0 8px; border: 1px solid var(--app-border); border-radius: var(--app-radius-lg); background: var(--app-bg-card); color: var(--app-text-primary); font-size: 11px; }
.select-hotel:hover { background: var(--app-bg-hover); }
.select-hotel:disabled { opacity: .55; cursor: not-allowed; }
.select-hotel.selected { border-color: var(--app-brand); background: var(--app-brand-soft); color: var(--app-brand-deep); font-weight: 600; }
.options-empty { margin: 0; color: var(--app-text-tertiary); font-size: 12px; }
.option-notes { display: grid; gap: 3px; color: var(--app-text-tertiary); font-size: 9.5px; line-height: 1.5; }
.option-notes p { margin: 0; }
.options-footer { display: flex; align-items: center; justify-content: space-between; gap: 10px; padding-top: 10px; border-top: 1px solid var(--app-border-subtle); }
.options-progress { color: var(--app-text-tertiary); font-size: 10.5px; }
.confirm-hotel-choice { min-height: 32px; padding: 0 12px; border: 1px solid var(--app-brand); border-radius: var(--app-radius-lg); background: var(--app-brand); color: #fff; font-size: 12px; font-weight: 600; }
.confirm-hotel-choice:disabled { border-color: var(--app-border); background: var(--app-bg-hover); color: var(--app-text-tertiary); cursor: not-allowed; }
@media (max-width: 520px) {
  .hotel-options-card { padding-inline: 8px; }
  .option-thumb { width: 52px; height: 42px; }
  .option-tags span:nth-child(n+3) { display: none; }
  .stay-header { flex-direction: column; }
  .stay-tools { width: 100%; justify-items: start; }
  .stay-actions { justify-content: flex-start; }
  .split-editor { grid-template-columns: 1fr; }
  .options-footer { align-items: stretch; flex-direction: column; }
}
</style>
