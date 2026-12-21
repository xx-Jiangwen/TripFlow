<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import {
  BedDouble,
  ClipboardList,
  Map as MapIcon,
  MessageSquare,
  PanelRightClose,
  PanelRightOpen,
} from '@lucide/vue'
import type { Artifact } from '../../types/chat'
import { dayStops, type HotelRow, type MapStop } from '../../utils/mapRoute'
import HotelListCard from '../cards/HotelListCard.vue'
import TripMap from './TripMap.vue'

type DetailTab = 'itinerary' | 'map' | 'hotels'

interface ItineraryItem {
  name?: string
  title?: string
  type?: string
  time?: string
  notes?: string
}

interface ItineraryDay {
  theme?: string
  items: ItineraryItem[]
}

const props = withDefaults(defineProps<{
  artifact: Artifact
  hotels: HotelRow[]
  initialTab?: DetailTab
  expanded?: boolean
}>(), {
  initialTab: 'itinerary',
  expanded: false,
})
const emit = defineEmits<{ close: []; 'toggle-expand': [] }>()

const tabs = [
  { value: 'itinerary', label: '行程', icon: ClipboardList },
  { value: 'map', label: '地图', icon: MapIcon },
  { value: 'hotels', label: '酒店', icon: BedDouble },
] as const

const activeTab = ref<DetailTab>(props.initialTab)
const selectedDay = ref(0)
const selectedStop = ref<number | null>(null)
const dayElements = ref<HTMLElement[]>([])

function object(value: unknown): Record<string, unknown> | null {
  return value && typeof value === 'object' && !Array.isArray(value)
    ? value as Record<string, unknown>
    : null
}

function text(value: unknown): string | undefined {
  if (value == null || value === '') return undefined
  return String(value)
}

const rawDays = computed<unknown[]>(() => {
  const data = object(props.artifact.data)
  return Array.isArray(data?.days) ? data.days : []
})

const days = computed<ItineraryDay[]>(() =>
  rawDays.value.flatMap((value) => {
    const day = object(value)
    if (!day) return []
    const items = Array.isArray(day.items)
      ? day.items.flatMap((itemValue) => {
          const item = object(itemValue)
          if (!item) return []
          return [{
            name: text(item.name),
            title: text(item.title),
            type: text(item.type),
            time: text(item.time),
            notes: text(item.notes),
          }]
        })
      : []
    return [{ theme: text(day.theme), items }]
  }),
)

const stops = computed<MapStop[]>(() => dayStops(rawDays.value, selectedDay.value))

watch(
  () => props.artifact.id,
  () => {
    activeTab.value = props.initialTab
    selectedDay.value = 0
    selectedStop.value = null
  },
)

watch(
  () => props.initialTab,
  (tab) => {
    activeTab.value = tab
  },
)

watch(
  () => days.value.length,
  (length) => {
    if (!length) selectedDay.value = 0
    else if (selectedDay.value >= length) selectedDay.value = length - 1
    selectedStop.value = null
  },
)

async function chooseDay(index: number) {
  if (selectedDay.value !== index) selectedStop.value = null
  selectedDay.value = index
  if (activeTab.value !== 'itinerary') return
  await nextTick()
  dayElements.value[index]?.scrollIntoView?.({
    behavior: 'smooth',
    block: 'start',
  })
}

function itemTitle(item: ItineraryItem): string {
  return item.name || item.title || '行程项目'
}
</script>

<template>
  <aside class="trip-detail-panel" :class="{ expanded }" aria-label="行程详情">
    <header class="panel-toolbar">
      <div class="trip-tabs" role="tablist" aria-label="行程详情标签">
        <button
          v-for="tab in tabs"
          :id="`trip-tab-${tab.value}`"
          :key="tab.value"
          type="button"
          role="tab"
          class="trip-tab"
          :class="{ selected: activeTab === tab.value }"
          :aria-selected="activeTab === tab.value"
          :aria-controls="`trip-panel-${tab.value}`"
          :tabindex="activeTab === tab.value ? 0 : -1"
          @click="activeTab = tab.value"
        >
          <component :is="tab.icon" :size="15" />
          {{ tab.label }}
        </button>
      </div>
      <div class="panel-actions">
        <button
          type="button"
          class="panel-expand"
          :aria-label="expanded ? '显示对话' : '展开行程面板'"
          :aria-expanded="expanded"
          :title="expanded ? '显示对话' : '展开'"
          @click="emit('toggle-expand')"
        >
          <MessageSquare v-if="expanded" :size="15" aria-hidden="true" />
          <PanelRightOpen v-else :size="15" aria-hidden="true" />
          <span>{{ expanded ? '显示对话' : '展开' }}</span>
        </button>
        <button
          type="button"
          class="panel-close"
          aria-label="关闭行程面板"
          title="关闭"
          @click="emit('close')"
        >
          <PanelRightClose :size="17" />
        </button>
      </div>
    </header>

    <section
      v-if="activeTab === 'itinerary'"
      id="trip-panel-itinerary"
      class="trip-view itinerary-view"
      role="tabpanel"
      aria-labelledby="trip-tab-itinerary"
    >
      <div class="trip-heading">
        <h2 :title="artifact.title">{{ artifact.title }}</h2>
      </div>
      <div v-if="days.length" class="day-chips itinerary-chips" aria-label="选择行程天数">
        <button
          v-for="(_, dayIndex) in days"
          :key="dayIndex"
          type="button"
          class="day-chip"
          :class="{ selected: selectedDay === dayIndex }"
          :aria-pressed="selectedDay === dayIndex"
          @click="chooseDay(dayIndex)"
        >
          第 {{ dayIndex + 1 }} 天
        </button>
      </div>
      <div class="itinerary-scroll">
        <article
          v-for="(day, dayIndex) in days"
          :key="dayIndex"
          ref="dayElements"
          class="itinerary-day"
        >
          <header>
            <span class="day-badge">第 {{ dayIndex + 1 }} 天</span>
            <strong v-if="day.theme">{{ day.theme }}</strong>
          </header>
          <ol v-if="day.items.length">
            <li v-for="(item, itemIndex) in day.items" :key="itemIndex">
              <div class="item-heading">
                <strong>{{ item.time || '—' }} · {{ itemTitle(item) }}</strong>
                <span v-if="item.type" class="item-type">{{ item.type }}</span>
              </div>
              <p v-if="item.notes" class="item-notes">{{ item.notes }}</p>
            </li>
          </ol>
          <p v-else class="empty-copy">这一天还没有具体安排。</p>
        </article>
        <p v-if="!days.length" class="empty-copy itinerary-empty">这份行程还没有每日安排。</p>
      </div>
    </section>

    <section
      v-else-if="activeTab === 'map'"
      id="trip-panel-map"
      class="trip-view map-view"
      role="tabpanel"
      aria-labelledby="trip-tab-map"
    >
      <div v-if="days.length" class="day-chips map-chips" aria-label="选择地图日期">
        <button
          v-for="(_, dayIndex) in days"
          :key="dayIndex"
          type="button"
          class="day-chip"
          :class="{ selected: selectedDay === dayIndex }"
          :aria-pressed="selectedDay === dayIndex"
          @click="chooseDay(dayIndex)"
        >
          第 {{ dayIndex + 1 }} 天
        </button>
      </div>
      <TripMap
        :stops="stops"
        :selected-index="selectedStop"
        @select="selectedStop = $event"
      />
    </section>

    <section
      v-else
      id="trip-panel-hotels"
      class="trip-view hotel-view"
      role="tabpanel"
      aria-labelledby="trip-tab-hotels"
    >
      <div class="hotel-scroll">
        <h2>{{ hotels.length }} 家酒店可探索</h2>
        <HotelListCard
          v-if="hotels.length"
          :hotels="hotels"
          hide-lock
        />
        <p v-else class="empty-copy hotel-empty">本轮对话还没有酒店结果。</p>
      </div>
    </section>
  </aside>
</template>

<style scoped>
.trip-detail-panel {
  display: flex;
  width: clamp(300px, 34vw, var(--app-detail-w));
  min-height: 0;
  flex: none;
  flex-direction: column;
  overflow: hidden;
  border-left: 1px solid var(--app-border-subtle);
  background: var(--app-bg-content);
}
.trip-detail-panel.expanded { width: auto; max-width: none; flex: 1 1 0; }
.panel-toolbar { display: flex; flex: none; align-items: center; justify-content: space-between; gap: 10px; padding: 12px 14px 10px; }
.trip-tabs { display: inline-flex; align-items: center; gap: 2px; padding: 3px; border-radius: 13px; background: var(--app-bg-hover); }
.trip-tab { display: inline-flex; min-height: 31px; align-items: center; gap: 5px; padding: 0 12px; border-radius: 10px; background: transparent; color: var(--app-text-secondary); font-size: 12px; font-weight: 500; white-space: nowrap; }
.trip-tab:hover { color: var(--app-text-primary); }
.trip-tab.selected { background: var(--app-bg-card); color: var(--app-text-primary); box-shadow: var(--app-shadow-sm); font-weight: 600; }
.panel-actions { display: inline-flex; flex: none; align-items: center; gap: 4px; }
.panel-expand { display: inline-flex; min-height: 30px; align-items: center; gap: 5px; padding: 0 8px; border-radius: 9px; background: transparent; color: var(--app-text-secondary); font-size: 11px; font-weight: 550; white-space: nowrap; }
.panel-expand:hover { background: var(--app-bg-hover); color: var(--app-text-primary); }
.panel-close { display: grid; width: 30px; height: 30px; flex: none; place-items: center; border-radius: 9px; background: transparent; color: var(--app-text-tertiary); }
.panel-close:hover { background: var(--app-bg-hover); color: var(--app-text-primary); }
.trip-view { min-height: 0; flex: 1; }
.itinerary-view { display: flex; flex-direction: column; }
.trip-heading { flex: none; padding: 7px 18px 4px; }
.trip-heading h2, .hotel-scroll h2 { margin: 0; overflow: hidden; color: var(--app-text-primary); font-size: 19px; font-weight: 650; letter-spacing: -.015em; text-overflow: ellipsis; white-space: nowrap; }
.day-chips { display: flex; gap: 7px; overflow-x: auto; scrollbar-width: none; }
.day-chips::-webkit-scrollbar { display: none; }
.itinerary-chips { flex: none; padding: 11px 18px 13px; }
.day-chip { flex: none; padding: 6px 11px; border: 1px solid var(--app-border); border-radius: 999px; background: var(--app-bg-card); color: var(--app-text-secondary); font-size: 11px; font-weight: 500; white-space: nowrap; }
.day-chip:hover { border-color: var(--app-border-solid); color: var(--app-text-primary); }
.day-chip.selected { border-color: var(--app-bg-strong); background: var(--app-bg-strong); color: var(--app-text-inverse); }
.itinerary-scroll { min-height: 0; flex: 1; padding: 0 18px 22px; overflow-y: auto; scroll-behavior: smooth; }
.itinerary-day { padding: 17px 0 19px; border-top: 1px solid var(--app-border-subtle); scroll-margin-top: 8px; }
.itinerary-day:first-child { border-top: 0; }
.itinerary-day > header { display: flex; align-items: center; gap: 11px; margin-bottom: 13px; }
.day-badge { display: grid; width: 48px; height: 48px; flex: none; place-items: center; border: 1px solid color-mix(in srgb, var(--app-info) 22%, var(--app-border)); border-radius: 50%; background: color-mix(in srgb, var(--app-info) 9%, var(--app-bg-card)); color: var(--app-info); font-size: 10px; font-weight: 700; letter-spacing: -.02em; }
.itinerary-day > header strong { color: var(--app-text-primary); font-size: 14px; font-weight: 650; }
.itinerary-day ol { display: grid; gap: 13px; margin: 0; padding: 0 0 0 24px; list-style: none; }
.itinerary-day li { position: relative; padding-left: 13px; }
.itinerary-day li::before { position: absolute; top: 7px; left: 0; width: 5px; height: 5px; border-radius: 50%; background: var(--app-info); content: ""; }
.item-heading { display: flex; align-items: center; gap: 7px; flex-wrap: wrap; line-height: 1.55; }
.item-heading strong { font-size: 12.5px; font-weight: 650; }
.item-type { padding: 1px 6px; border-radius: 5px; background: var(--app-bg-hover); color: var(--app-text-secondary); font-size: 9.5px; }
.item-notes { margin: 3px 0 0; color: var(--app-text-tertiary); font-size: 11px; line-height: 1.55; }
.empty-copy { margin: 0; color: var(--app-text-tertiary); font-size: 12px; line-height: 1.6; }
.itinerary-empty { padding: 30px 0; }
.map-view { position: relative; display: flex; overflow: hidden; }
.map-chips { position: absolute; z-index: 650; top: 12px; right: 12px; left: 12px; padding: 3px; border-radius: 14px; background: color-mix(in srgb, var(--app-bg-card) 88%, transparent); box-shadow: var(--app-shadow-sm); backdrop-filter: blur(8px); }
.map-chips .day-chip { border-color: transparent; background: transparent; }
.map-chips .day-chip:hover { background: var(--app-bg-hover); }
.map-chips .day-chip.selected { background: var(--app-bg-strong); color: var(--app-text-inverse); }
.hotel-view { overflow-y: auto; }
.hotel-scroll { padding: 10px 18px 24px; }
.hotel-scroll h2 { margin-bottom: 12px; }
.hotel-empty { padding: 30px 0; }
@media (max-width: 860px) {
  .trip-detail-panel { position: fixed; z-index: 70; inset: 0; width: 100%; }
  .panel-expand { display: none; }
}
</style>
