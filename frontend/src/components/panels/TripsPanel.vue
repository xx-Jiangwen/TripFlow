<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { ArrowLeft, CalendarDays, Luggage, MapPin } from '@lucide/vue'
import { apiRequest } from '../../api/client'
import { groupTrips, lifecycleLabel, type TripOrigin } from '../../utils/trips'

interface Trip {
  trip_id: string
  title: string
  destinations: string[]
  start_date?: string | null
  end_date?: string | null
  notes?: string | null
  origin: TripOrigin
  status?: string
  lifecycle_state?: 'planning' | 'ongoing' | 'ended' | null
  version: number
  created_at: string
  updated_at: string
}

interface Day {
  day_id: string
  day_index: number
  day_date?: string | null
  notes?: string | null
}

interface Item {
  item_id: string
  day_id: string
  title: string
  item_type: string
  start_time?: string | null
  place_name?: string | null
  address?: string | null
  lat?: number | null
  lng?: number | null
  notes?: string | null
  sort_order: number
}

interface TripDetail extends Trip {
  days: Day[]
  items: Item[]
  document_count: number
}

const trips = ref<Trip[]>([])
const selected = ref<TripDetail | null>(null)
const loading = ref(true), error = ref('')
const savedOnly = ref(false)
const groupedTrips = computed(() => groupTrips(trips.value, savedOnly.value))
const itemsByDay = computed(() => {
  const map = new Map<string, Item[]>()
  for (const item of selected.value?.items || []) map.set(item.day_id, [...(map.get(item.day_id) || []), item])
  return map
})

function dateRange(trip: Trip): string {
  if (!trip.start_date && !trip.end_date) return '日期未定'
  return [trip.start_date, trip.end_date].filter(Boolean).join(' — ')
}

async function loadTrips() {
  loading.value = true
  error.value = ''
  try {
    trips.value = await apiRequest<Trip[]>('/api/trips')
  } catch (exc) {
    error.value = exc instanceof Error ? exc.message : '行程加载失败'
  } finally {
    loading.value = false
  }
}

async function openTrip(trip: Trip) {
  loading.value = true
  try {
    selected.value = await apiRequest<TripDetail>(`/api/trips/${encodeURIComponent(trip.trip_id)}`)
  } catch (exc) {
    error.value = exc instanceof Error ? exc.message : '行程读取失败'
  } finally {
    loading.value = false
  }
}

async function markEnded(trip: TripDetail) {
  if (trip.lifecycle_state === 'ended') return
  try {
    const updated = await apiRequest<TripDetail>(
      `/api/trips/${encodeURIComponent(trip.trip_id)}/end?expected_version=${trip.version}`,
      { method: 'POST' },
    )
    selected.value = { ...trip, ...updated }
    trips.value = trips.value.map((row) => (row.trip_id === trip.trip_id ? { ...row, ...updated } : row))
  } catch (exc) {
    error.value = exc instanceof Error ? exc.message : '操作失败'
  }
}

async function activateTrip(trip: TripDetail) {
  if (trip.status !== 'ended') return
  try {
    const updated = await apiRequest<TripDetail>(
      `/api/trips/${encodeURIComponent(trip.trip_id)}/activate?expected_version=${trip.version}`,
      { method: 'POST' },
    )
    selected.value = { ...trip, ...updated }
    trips.value = trips.value.map((row) => (row.trip_id === trip.trip_id ? { ...row, ...updated } : row))
  } catch (exc) {
    error.value = exc instanceof Error ? exc.message : '操作失败'
  }
}

onMounted(loadTrips)
</script>

<template>
  <section class="trips-page">
    <header v-if="!selected" class="page-header">
      <div><span>MY JOURNEYS</span><h2>我的行程</h2><p>已保存行程与对话草稿分开展示，当前页面只读。</p></div>
      <button
        type="button"
        class="filter-button"
        :class="{ active: savedOnly }"
        :aria-pressed="savedOnly"
        @click="savedOnly = !savedOnly"
      >{{ savedOnly ? '显示全部' : '只看已保存' }}</button>
    </header>
    <header v-else class="page-header detail-header">
      <button type="button" class="back-button" @click="selected = null"><ArrowLeft :size="15" />全部行程</button>
      <div>
        <span>TRIP · {{ selected.destinations.join(' / ') || '未设目的地' }}</span>
        <h2>{{ selected.title }}</h2>
        <p>{{ dateRange(selected) }} · {{ selected.days.length }} 天</p>
        <div class="lifecycle-row">
          <span class="lifecycle-badge" :class="selected.lifecycle_state || 'planning'">{{ lifecycleLabel(selected.lifecycle_state) }}</span>
          <button v-if="selected.lifecycle_state !== 'ended'" type="button" class="quiet-button" @click="markEnded(selected)">标记为已结束</button>
          <button v-if="selected.status === 'ended'" type="button" class="quiet-button" @click="activateTrip(selected)">恢复为进行中</button>
        </div>
      </div>
    </header>
    <div v-if="error" class="page-error">{{ error }}</div>
    <div v-if="loading" class="empty-state">正在读取行程…</div>

    <div v-else-if="!selected && !groupedTrips.saved.length && !groupedTrips.drafts.length" class="empty-state">
      <div><Luggage :size="24" /><p>还没有保存的行程。在对话中确认保存后，这里会显示只读行程。</p></div>
    </div>
    <div v-else-if="!selected" class="trip-sections">
      <section v-if="groupedTrips.saved.length" class="trip-section">
        <header class="section-heading"><h3>已保存</h3><span>{{ groupedTrips.saved.length }}</span></header>
        <div class="trip-grid">
          <button v-for="trip in groupedTrips.saved" :key="trip.trip_id" type="button" class="trip-card" @click="openTrip(trip)">
            <span class="trip-icon"><Luggage :size="16" /></span>
            <span class="trip-copy"><strong>{{ trip.title }}</strong><small>{{ trip.destinations.join(' · ') || '未设目的地' }}</small><em><CalendarDays :size="12" />{{ dateRange(trip) }}</em></span>
            <span class="version">{{ lifecycleLabel(trip.lifecycle_state) }} · v{{ trip.version }}</span>
          </button>
        </div>
      </section>
      <section v-if="groupedTrips.drafts.length" class="trip-section draft-section">
        <header class="section-heading">
          <h3>草稿 <span class="draft-badge">草稿 · 来自对话，尚未保存</span></h3>
          <span>{{ groupedTrips.drafts.length }}</span>
        </header>
        <p>这些行程只存在于对话中，确认保存前仍标记为草稿。</p>
        <div class="trip-grid">
          <button v-for="trip in groupedTrips.drafts" :key="trip.trip_id" type="button" class="trip-card draft-card" @click="openTrip(trip)">
            <span class="trip-icon"><Luggage :size="16" /></span>
            <span class="trip-copy"><strong>{{ trip.title }}</strong><small>{{ trip.destinations.join(' · ') || '未设目的地' }}</small><em><CalendarDays :size="12" />{{ dateRange(trip) }}</em></span>
            <span class="version">{{ lifecycleLabel(trip.lifecycle_state) }} · v{{ trip.version }}</span>
          </button>
        </div>
      </section>
      <div v-if="savedOnly && !groupedTrips.saved.length" class="empty-state filtered-empty">
        <div><Luggage :size="24" /><p>还没有已保存的行程。</p></div>
      </div>
    </div>

    <div v-else class="trip-days">
      <section v-for="day in selected.days" :key="day.day_id" class="day-card">
        <header><span>DAY {{ day.day_index }}</span><h3>{{ day.day_date || '日期未定' }}</h3><p v-if="day.notes">{{ day.notes }}</p></header>
        <ol v-if="itemsByDay.get(day.day_id)?.length">
          <li v-for="item in itemsByDay.get(day.day_id)" :key="item.item_id">
            <time>{{ item.start_time?.slice(0, 5) || '—' }}</time>
            <div><strong>{{ item.title }}</strong><small>{{ [item.place_name, item.address, item.notes].filter(Boolean).join(' · ') }}</small></div>
            <MapPin v-if="item.lat != null && item.lng != null" :size="13" />
          </li>
        </ol>
        <p v-else class="no-items">这一天还没有安排。</p>
      </section>
    </div>
  </section>
</template>

<style scoped>
.trips-page { height: 100%; overflow-y: auto; padding: 32px max(28px, calc((100% - 880px) / 2)); }
.page-header { display: flex; align-items: flex-start; justify-content: space-between; margin-bottom: 22px; }
.page-header > div { min-width: 0; }
.page-header span { color: var(--app-brand-deep); font-size: 9px; font-weight: 600; letter-spacing: .13em; }
h2 { margin: 7px 0 5px; font-size: 22px; font-weight: 500; }
.page-header p { margin: 0; color: var(--app-text-tertiary); font-size: 11px; }
.filter-button { flex: none; padding: 7px 11px; border: 1px solid var(--app-border); border-radius: var(--app-radius-lg); background: var(--app-bg-card); color: var(--app-text-secondary); font-size: 11px; }
.filter-button:hover, .filter-button.active { border-color: var(--app-brand-deep); color: var(--app-brand-deep); }
.detail-header { display: grid; grid-template-columns: 110px 1fr; gap: 16px; }
.back-button { display: inline-flex; height: 30px; align-items: center; gap: 5px; justify-self: start; padding: 0 7px; border-radius: var(--app-radius-lg); background: transparent; color: var(--app-text-secondary); font-size: 11px; }
.back-button:hover { background: var(--app-bg-hover); }
.page-error { margin-bottom: 14px; padding: 9px 11px; border-radius: var(--app-radius-lg); background: color-mix(in srgb, var(--app-error) 8%, var(--app-bg-card)); color: var(--app-error); font-size: 11px; }
.trip-sections { display: grid; gap: 24px; }
.trip-section { display: grid; gap: 10px; }
.section-heading { display: flex; align-items: center; justify-content: space-between; }
.section-heading h3 { display: flex; align-items: center; gap: 8px; margin: 0; font-size: 13px; font-weight: 600; }
.section-heading > span { color: var(--app-text-tertiary); font-size: 10px; }
.draft-section > p { margin: -3px 0 2px; color: var(--app-text-tertiary); font-size: 10px; }
.draft-badge { padding: 3px 7px; border: 1px solid color-mix(in srgb, var(--app-brand-deep) 25%, var(--app-border)); border-radius: 999px; background: var(--app-brand-soft); color: var(--app-brand-deep); font-size: 9px; font-weight: 500; }
.trip-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px; }
.trip-card { display: flex; min-height: 108px; align-items: flex-start; gap: 11px; padding: 13px; border: 1px solid var(--app-border); border-radius: var(--app-radius-xl); background: var(--app-bg-card); text-align: left; }
.trip-card:hover { border-color: var(--app-border-solid); background: var(--app-bg-hover); }
.draft-card { border-style: dashed; }
.trip-icon { display: grid; width: 30px; height: 30px; flex: none; place-items: center; border-radius: var(--app-radius-lg); background: var(--app-brand-soft); color: var(--app-brand-deep); }
.trip-copy { display: flex; min-width: 0; flex: 1; flex-direction: column; gap: 4px; }
.trip-copy strong { overflow: hidden; font-size: 13px; font-weight: 600; text-overflow: ellipsis; white-space: nowrap; }
.trip-copy small, .trip-copy em { color: var(--app-text-tertiary); font-size: 10px; font-style: normal; }
.trip-copy em { display: flex; align-items: center; gap: 4px; margin-top: auto; }
.version { color: var(--app-text-tertiary); font: 9px var(--app-font-mono); }
.trip-days { display: grid; gap: 12px; }
.day-card { padding: 14px; border: 1px solid var(--app-border); border-radius: var(--app-radius-xl); background: var(--app-bg-card); }
.day-card header span { color: var(--app-brand-deep); font-size: 9px; font-weight: 600; letter-spacing: .1em; }
.day-card h3 { margin: 4px 0 0; font-size: 14px; font-weight: 600; }
.day-card header p { margin: 4px 0 0; color: var(--app-text-tertiary); font-size: 11px; }
ol { margin: 14px 0 0; padding: 0; list-style: none; }
li { display: flex; align-items: flex-start; gap: 11px; padding: 9px 0; border-top: 1px solid var(--app-border-subtle); }
li time { width: 42px; flex: none; color: var(--app-text-tertiary); font: 11px var(--app-font-mono); }
li div { display: flex; min-width: 0; flex: 1; flex-direction: column; gap: 2px; }
li strong { font-size: 12px; font-weight: 500; }
li small { color: var(--app-text-tertiary); font-size: 10px; }
.no-items { margin: 12px 0 0; color: var(--app-text-tertiary); font-size: 11px; }
.filtered-empty { margin-top: 4px; }
.lifecycle-row { display: flex; align-items: center; gap: 8px; margin-top: 8px; }
.lifecycle-badge { padding: 2px 7px; border-radius: 999px; background: var(--app-brand-soft); color: var(--app-brand-deep); font-size: 9px; }
.lifecycle-badge.ongoing { background: color-mix(in srgb, #2f9e44 14%, var(--app-bg-card)); color: #237a34; }
.lifecycle-badge.ended { background: var(--app-bg-hover); color: var(--app-text-tertiary); }
@media (max-width: 680px) {
  .trips-page { padding: 24px 16px; }
  .trip-grid { grid-template-columns: 1fr; }
  .detail-header { grid-template-columns: 1fr; }
  .page-header:not(.detail-header) { gap: 12px; }
}
</style>
