<script setup lang="ts">
import { computed, reactive, watch } from 'vue'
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

const props = defineProps<{ artifact: Artifact }>()
const emit = defineEmits<{
  'hotel-choice': [payload: {
    artifact_id: string
    selections: Array<{ stay_key: string; hotel_index: number }>
  }]
}>()

const selected = reactive<Record<string, number>>({})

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
    const nights = numeric(row.nights)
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
const ready = computed(() => (
  selectableStays.value.length > 0
  && selectableStays.value.every((stay) => selected[stay.stayKey] !== undefined)
))

watch(
  () => props.artifact.id,
  () => {
    for (const key of Object.keys(selected)) delete selected[key]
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
  selected[stayKey] = index
}

function submit() {
  if (!ready.value) return
  emit('hotel-choice', {
    artifact_id: props.artifact.id,
    selections: selectableStays.value.map((stay) => ({
      stay_key: stay.stayKey,
      hotel_index: selected[stay.stayKey],
    })),
  })
}
</script>

<template>
  <div class="hotel-options-card">
    <div class="options-intro">
      <strong>按景点分配推荐酒店</strong>
      <p>每个城市选 1 家；确认后会结合机票、景点和所选酒店生成最终行程。</p>
    </div>
    <section v-for="stay in stays" :key="stay.stayKey" class="stay-group">
      <header class="stay-header">
        <div class="stay-heading">
          <strong>{{ stay.city }}</strong>
          <span v-if="stayDateLabel(stay)" class="stay-date">{{ stayDateLabel(stay) }}</span>
        </div>
        <span class="stay-nearby">
          <MapPin :size="11" aria-hidden="true" />
          {{ nearbyLabel(stay) }}
        </span>
      </header>
      <p v-if="!stay.hotels.length" class="stay-empty">
        {{ stay.message || '未查到酒店，暂时无法为该城市选择住宿。' }}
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
        已选 {{ selectedCount }} / {{ selectableStays.length }} 城
      </span>
      <button
        type="button"
        class="confirm-hotel-choice"
        :disabled="!ready"
        @click="submit"
      >
        确认酒店并生成最终行程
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
.stay-nearby { display: inline-flex; flex: none; align-items: center; gap: 3px; padding: 1px 6px; border-radius: var(--app-radius-pill); background: var(--app-brand-soft); color: var(--app-brand-deep); font-size: 10px; font-weight: 600; }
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
  .options-footer { align-items: stretch; flex-direction: column; }
}
</style>
