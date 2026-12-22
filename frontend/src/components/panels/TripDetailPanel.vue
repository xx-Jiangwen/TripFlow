<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import {
  BedDouble,
  ClipboardList,
  Map as MapIcon,
  MessageSquare,
  PanelRightClose,
  PanelRightOpen,
  Plane,
} from '@lucide/vue'
import type { Artifact } from '../../types/chat'
import {
  dayStops,
  groupFlightRows,
  groupHotelRows,
  itemTypeLabel,
  itinerarySegments,
  shortDate,
  type FlightGroup,
  type FlightRow,
  type HotelGroup,
  type HotelRow,
  type MapStop,
} from '../../utils/mapRoute'
import { safeHref } from '../../utils/links'
import FlightListCard from '../cards/FlightListCard.vue'
import HotelListCard from '../cards/HotelListCard.vue'
import TripMap from './TripMap.vue'

type DetailTab = 'itinerary' | 'map' | 'flights' | 'hotels'

interface ItineraryImage {
  url: string
  alt?: string
  source?: string
  source_url?: string
}

interface ItineraryItem {
  name?: string
  title?: string
  type?: string
  time?: string
  notes?: string
  description?: string
  images?: ItineraryImage[]
}

interface ItineraryDay {
  city?: string
  date?: string
  theme?: string
  items: ItineraryItem[]
}

const props = withDefaults(defineProps<{
  artifact: Artifact
  hotels: HotelRow[]
  flights?: FlightRow[]
  initialTab?: DetailTab
  expanded?: boolean
}>(), {
  flights: () => [],
  initialTab: 'itinerary',
  expanded: false,
})
const emit = defineEmits<{ close: []; 'toggle-expand': [] }>()

const tabs = [
  { value: 'itinerary', label: '行程', icon: ClipboardList },
  { value: 'map', label: '地图', icon: MapIcon },
  { value: 'flights', label: '机票', icon: Plane },
  { value: 'hotels', label: '酒店', icon: BedDouble },
] as const

const activeTab = ref<DetailTab>(props.initialTab)
const selectedDay = ref(0)
const selectedStop = ref<number | null>(null)
const dayElements = ref<HTMLElement[]>([])
const failedImages = ref<string[]>([])

interface ImagePreview {
  url: string
  title: string
  subtitle: string
  x: number
  y: number
  width: number
}

const preview = ref<ImagePreview | null>(null)

const flightGroups = computed<FlightGroup[]>(() => groupFlightRows(props.flights))
const hotelGroups = computed<HotelGroup[]>(() => groupHotelRows(props.hotels))

function object(value: unknown): Record<string, unknown> | null {
  return value && typeof value === 'object' && !Array.isArray(value)
    ? value as Record<string, unknown>
    : null
}

function text(value: unknown): string | undefined {
  if (value == null || value === '') return undefined
  return String(value)
}

function imageUrl(value: unknown): string | undefined {
  const raw = typeof value === 'string' ? value.trim() : ''
  if (!raw || raw.startsWith('//')) return undefined
  if (raw.startsWith('/')) return raw
  return safeHref(raw) || undefined
}

function parseImages(value: unknown): ItineraryImage[] {
  if (!Array.isArray(value)) return []
  const out: ItineraryImage[] = []
  for (const entry of value) {
    const image = object(entry)
    if (!image) continue
    const url = imageUrl(image.url)
    if (!url) continue
    const alt = text(image.alt)?.trim()
    const source = text(image.source)?.trim()
    const sourceUrl = imageUrl(image.source_url)
    out.push({
      url,
      alt: alt || undefined,
      source: source || undefined,
      source_url: sourceUrl,
    })
  }
  return out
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
            description: text(item.description),
            images: parseImages(item.images),
          }]
        })
      : []
    return [{
      city: text(day.city),
      date: text(day.date),
      theme: text(day.theme),
      items,
    }]
  }),
)

const segments = computed(() => itinerarySegments(rawDays.value))
const showCitySegments = computed(() => segments.value.length >= 2)
const activeSegment = computed(() =>
  segments.value.find((segment) => (
    selectedDay.value >= segment.startIndex
    && selectedDay.value <= segment.endIndex
  )) ?? null,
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
  selectedStop.value = null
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

function itemTypeText(item: ItineraryItem): string {
  return itemTypeLabel(item.type)
}

function dayLabel(dayIndex: number, day: ItineraryDay): string {
  const rawDate = typeof day.date === 'string' ? day.date.trim() : ''
  const label = `第 ${dayIndex + 1} 天`
  return shortDate(rawDate) ? `${label} ${rawDate}` : label
}

function visibleImages(item: ItineraryItem): ItineraryImage[] {
  return (item.images || []).slice(0, 2)
}

function isImageFailed(url: string): boolean {
  return failedImages.value.includes(url)
}

function markImageFailed(url: string) {
  if (!failedImages.value.includes(url)) {
    failedImages.value = [...failedImages.value, url]
  }
}

function imageSourceLabel(image: ItineraryImage): string {
  return image.source || image.source_url || ''
}

function groupDateLabel(value?: string): string {
  if (!value) return ''
  return shortDate(value) || value
}

function stayDateLabel(group: HotelGroup): string {
  if (group.checkin && group.checkout) return `${group.checkin} 至 ${group.checkout}`
  return group.checkin || group.checkout || ''
}

function showImagePreview(
  event: MouseEvent | FocusEvent,
  image: ItineraryImage,
  itemName: string,
) {
  const target = event.currentTarget as HTMLElement | null
  const rect = target?.getBoundingClientRect?.()
  const viewportWidth = typeof window !== 'undefined' ? window.innerWidth : 1024
  const viewportHeight = typeof window !== 'undefined' ? window.innerHeight : 768
  const width = Math.min(260, Math.max(200, viewportWidth - 32))
  const left = Math.max(12, Math.min(rect?.left ?? 12, viewportWidth - width - 12))
  const estimatedHeight = 190
  const top = rect && rect.top > estimatedHeight + 16
    ? rect.top - estimatedHeight - 10
    : Math.min((rect?.bottom ?? 20) + 10, Math.max(12, viewportHeight - estimatedHeight - 12))
  preview.value = {
    url: image.url,
    title: image.alt?.trim() || itemName || imageSourceLabel(image) || '配图',
    subtitle: '点击查看图片和详情',
    x: left,
    y: top,
    width,
  }
}

function hideImagePreview() {
  preview.value = null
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
      <div
        v-if="showCitySegments"
        class="city-chips itinerary-city-chips"
        aria-label="选择城市"
      >
        <button
          v-for="seg in segments"
          :key="`${seg.city}-${seg.startIndex}`"
          type="button"
          class="city-chip"
          :class="{ selected: activeSegment?.startIndex === seg.startIndex }"
          :aria-pressed="activeSegment?.startIndex === seg.startIndex"
          @click="chooseDay(seg.startIndex)"
        >{{ seg.city }} {{ seg.days }} 天</button>
      </div>
      <div v-if="days.length" class="day-chips itinerary-chips" aria-label="选择行程天数">
        <button
          v-for="(day, dayIndex) in days"
          :key="dayIndex"
          type="button"
          class="day-chip"
          :class="{ selected: selectedDay === dayIndex }"
          :aria-pressed="selectedDay === dayIndex"
          :title="dayLabel(dayIndex, day)"
          :aria-label="dayLabel(dayIndex, day)"
          @click="chooseDay(dayIndex)"
        >
          第 {{ dayIndex + 1 }} 天
          <span v-if="shortDate(day.date)" class="day-chip-date">{{ shortDate(day.date) }}</span>
        </button>
      </div>
      <div class="itinerary-scroll" @scroll="hideImagePreview">
        <article
          v-for="(day, dayIndex) in days"
          :key="dayIndex"
          ref="dayElements"
          class="itinerary-day"
        >
          <header>
            <span class="day-badge">第 {{ dayIndex + 1 }} 天</span>
            <span v-if="day.city" class="day-city">{{ day.city }}</span>
            <span v-if="day.date" class="day-date">{{ day.date }}</span>
            <strong v-if="day.theme">{{ day.theme }}</strong>
          </header>
          <ol v-if="day.items.length">
            <li v-for="(item, itemIndex) in day.items" :key="itemIndex">
              <div class="item-heading">
                <strong>{{ item.time || '—' }} · {{ itemTitle(item) }}</strong>
                <span v-if="itemTypeText(item)" class="item-type">{{ itemTypeText(item) }}</span>
              </div>
              <p v-if="item.notes" class="item-notes">{{ item.notes }}</p>
              <p v-if="item.description" class="stop-desc">{{ item.description }}</p>
              <div v-if="visibleImages(item).length" class="stop-images">
                <div
                  v-for="(image, imageIndex) in visibleImages(item)"
                  :key="`${image.url}-${imageIndex}`"
                  class="stop-image-card"
                >
                  <img
                    v-if="!isImageFailed(image.url)"
                    class="stop-image"
                    :src="image.url"
                    :alt="image.alt || itemTitle(item)"
                    loading="lazy"
                    width="160"
                    height="120"
                    @error="markImageFailed(image.url)"
                  />
                  <p v-if="imageSourceLabel(image)" class="image-source">
                    配图来源：
                    <a
                      v-if="safeHref(image.source_url)"
                      :href="safeHref(image.source_url)!"
                      target="_blank"
                      rel="noopener noreferrer"
                      @mouseenter="showImagePreview($event, image, itemTitle(item))"
                      @mouseleave="hideImagePreview"
                      @focus="showImagePreview($event, image, itemTitle(item))"
                      @blur="hideImagePreview"
                    >{{ imageSourceLabel(image) }}</a>
                    <span v-else>{{ imageSourceLabel(image) }}</span>
                  </p>
                </div>
              </div>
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
      <div
        v-if="showCitySegments || days.length"
        class="map-overlay"
      >
        <div
          v-if="showCitySegments"
          class="city-chips map-city-chips"
          aria-label="选择地图城市"
        >
          <button
            v-for="seg in segments"
            :key="`${seg.city}-${seg.startIndex}`"
            type="button"
            class="city-chip"
            :class="{ selected: activeSegment?.startIndex === seg.startIndex }"
            :aria-pressed="activeSegment?.startIndex === seg.startIndex"
            @click="chooseDay(seg.startIndex)"
          >{{ seg.city }} {{ seg.days }} 天</button>
        </div>
        <div v-if="days.length" class="day-chips map-chips" aria-label="选择地图日期">
          <button
            v-for="(day, dayIndex) in days"
            :key="dayIndex"
            type="button"
            class="day-chip"
            :class="{ selected: selectedDay === dayIndex }"
            :aria-pressed="selectedDay === dayIndex"
            :title="dayLabel(dayIndex, day)"
            :aria-label="dayLabel(dayIndex, day)"
            @click="chooseDay(dayIndex)"
          >
            第 {{ dayIndex + 1 }} 天
            <span v-if="shortDate(day.date)" class="day-chip-date">{{ shortDate(day.date) }}</span>
          </button>
        </div>
      </div>
      <TripMap
        :stops="stops"
        :selected-index="selectedStop"
        @select="selectedStop = $event"
      />
    </section>

    <section
      v-else-if="activeTab === 'flights'"
      id="trip-panel-flights"
      class="trip-view hotel-view"
      role="tabpanel"
      aria-labelledby="trip-tab-flights"
    >
      <div class="hotel-scroll">
        <h2>{{ flights.length }} 个航班可查看</h2>
        <template v-if="flights.length">
          <section
            v-for="group in flightGroups"
            :key="group.key"
            class="result-group flight-group"
          >
            <header class="result-group-header">
              <strong>{{ group.label }}</strong>
              <span v-if="group.date" class="result-group-date">{{ groupDateLabel(group.date) }}</span>
              <small>{{ group.flights.length }} 个航班</small>
            </header>
            <FlightListCard
              :flights="group.flights"
              hide-lock
            />
          </section>
        </template>
        <p v-else class="empty-copy flight-empty">本轮对话还没有机票结果。</p>
      </div>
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
        <template v-if="hotels.length">
          <section
            v-for="group in hotelGroups"
            :key="group.key"
            class="result-group hotel-group"
          >
            <header
              v-if="group.city || group.checkin || group.checkout || hotelGroups.length > 1"
              class="result-group-header"
            >
              <strong>{{ group.city || '酒店列表' }}</strong>
              <span v-if="stayDateLabel(group)" class="result-group-date">{{ stayDateLabel(group) }}</span>
              <small>{{ group.hotels.length }} 家酒店</small>
            </header>
            <HotelListCard
              :hotels="group.hotels"
              hide-lock
            />
          </section>
        </template>
        <p v-else class="empty-copy hotel-empty">本轮对话还没有酒店结果。</p>
      </div>
    </section>
  </aside>
  <Teleport to="body">
    <div
      v-if="preview"
      class="image-preview-popover"
      role="tooltip"
      :style="{ left: `${preview.x}px`, top: `${preview.y}px`, width: `${preview.width}px` }"
    >
      <img :src="preview.url" :alt="preview.title" />
      <div class="image-preview-copy">
        <strong>{{ preview.title }}</strong>
        <span>{{ preview.subtitle }}</span>
      </div>
    </div>
  </Teleport>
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
.city-chips { display: flex; gap: 7px; overflow-x: auto; scrollbar-width: none; }
.city-chips::-webkit-scrollbar { display: none; }
.itinerary-city-chips { flex: none; padding: 0 18px 10px; }
.itinerary-chips { flex: none; padding: 11px 18px 13px; }
.day-chip { flex: none; padding: 6px 11px; border: 1px solid var(--app-border); border-radius: 999px; background: var(--app-bg-card); color: var(--app-text-secondary); font-size: 11px; font-weight: 500; white-space: nowrap; }
.day-chip:hover { border-color: var(--app-border-solid); color: var(--app-text-primary); }
.day-chip.selected { border-color: var(--app-bg-strong); background: var(--app-bg-strong); color: var(--app-text-inverse); }
.day-chip-date { margin-left: 4px; opacity: .72; font-variant-numeric: tabular-nums; }
.city-chip { flex: none; padding: 6px 11px; border: 1px solid var(--app-border); border-radius: 999px; background: var(--app-bg-card); color: var(--app-text-secondary); font-size: 11px; font-weight: 600; white-space: nowrap; }
.city-chip:hover { border-color: var(--app-border-solid); color: var(--app-text-primary); }
.city-chip.selected { border-color: var(--app-info); background: color-mix(in srgb, var(--app-info) 12%, var(--app-bg-card)); color: var(--app-info); }
.itinerary-scroll { min-height: 0; flex: 1; padding: 0 18px 22px; overflow-y: auto; scroll-behavior: smooth; }
.itinerary-day { padding: 17px 0 19px; border-top: 1px solid var(--app-border-subtle); scroll-margin-top: 8px; }
.itinerary-day:first-child { border-top: 0; }
.itinerary-day > header { display: flex; align-items: center; gap: 11px; flex-wrap: wrap; margin-bottom: 13px; }
.day-badge { display: grid; width: 48px; height: 48px; flex: none; place-items: center; border: 1px solid color-mix(in srgb, var(--app-info) 22%, var(--app-border)); border-radius: 50%; background: color-mix(in srgb, var(--app-info) 9%, var(--app-bg-card)); color: var(--app-info); font-size: 10px; font-weight: 700; letter-spacing: -.02em; }
.day-city { color: var(--app-info); font-size: 12px; font-weight: 600; }
.day-date { color: var(--app-text-tertiary); font-size: 12px; font-variant-numeric: tabular-nums; }
.itinerary-day > header strong { color: var(--app-text-primary); font-size: 15px; font-weight: 650; }
.itinerary-day ol { display: grid; gap: 13px; margin: 0; padding: 0 0 0 24px; list-style: none; }
.itinerary-day li { position: relative; padding-left: 13px; }
.itinerary-day li::before { position: absolute; top: 7px; left: 0; width: 5px; height: 5px; border-radius: 50%; background: var(--app-info); content: ""; }
.item-heading { display: flex; align-items: center; gap: 7px; flex-wrap: wrap; line-height: 1.55; }
.item-heading strong { font-size: 13.5px; font-weight: 650; }
.item-type { padding: 2px 8px; border-radius: 6px; background: var(--app-bg-hover); color: var(--app-text-secondary); font-size: 10.5px; font-weight: 550; line-height: 1.45; }
.item-notes { margin: 4px 0 0; color: var(--app-text-tertiary); font-size: 12px; line-height: 1.6; }
.stop-desc { margin: 5px 0 0; color: var(--app-text-secondary); font-size: 13px; line-height: 1.7; white-space: pre-wrap; overflow-wrap: anywhere; }
.stop-images { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px; margin-top: 9px; max-width: 440px; }
.stop-image-card { display: grid; min-width: 0; gap: 5px; }
.stop-image { display: block; width: 100%; height: auto; aspect-ratio: 4 / 3; border-radius: 11px; background: var(--app-bg-hover); object-fit: cover; }
.image-source { margin: 0; color: var(--app-text-tertiary); font-size: 11.5px; line-height: 1.5; overflow-wrap: anywhere; }
.image-source a { color: var(--app-link); text-decoration: none; }
.image-source a:hover, .image-source a:focus-visible { text-decoration: underline; }
.image-preview-popover { position: fixed; z-index: 900; overflow: hidden; border: 1px solid var(--app-border); border-radius: 14px; background: var(--app-bg-card); box-shadow: var(--app-shadow-md); pointer-events: none; }
.image-preview-popover img { display: block; width: 100%; height: 132px; background: var(--app-bg-hover); object-fit: cover; }
.image-preview-copy { display: grid; gap: 3px; padding: 10px 12px 11px; }
.image-preview-copy strong { overflow: hidden; color: var(--app-text-primary); font-size: 13px; font-weight: 650; line-height: 1.4; text-overflow: ellipsis; white-space: nowrap; }
.image-preview-copy span { color: var(--app-text-tertiary); font-size: 11px; line-height: 1.4; }
@media (max-width: 560px) {
  .stop-images { max-width: none; }
}
.empty-copy { margin: 0; color: var(--app-text-tertiary); font-size: 12px; line-height: 1.6; }
.itinerary-empty { padding: 30px 0; }
.map-view { position: relative; display: flex; overflow: hidden; }
.map-overlay { position: absolute; z-index: 650; top: 12px; right: 12px; left: 12px; display: flex; flex-direction: column; gap: 7px; pointer-events: none; }
.map-overlay > * { min-width: 0; pointer-events: auto; }
.map-city-chips, .map-chips { padding: 3px; border-radius: 14px; background: color-mix(in srgb, var(--app-bg-card) 88%, transparent); box-shadow: var(--app-shadow-sm); backdrop-filter: blur(8px); }
.map-city-chips .city-chip, .map-chips .day-chip { border-color: transparent; background: transparent; }
.map-city-chips .city-chip:hover, .map-chips .day-chip:hover { background: var(--app-bg-hover); }
.map-city-chips .city-chip.selected, .map-chips .day-chip.selected { border-color: transparent; background: var(--app-bg-strong); color: var(--app-text-inverse); }
.hotel-view { overflow-y: auto; }
.hotel-scroll { padding: 10px 18px 24px; }
.hotel-scroll h2 { margin-bottom: 12px; }
.result-group + .result-group { margin-top: 16px; padding-top: 14px; border-top: 1px solid var(--app-border-subtle); }
.result-group-header { display: flex; align-items: baseline; gap: 8px; flex-wrap: wrap; margin-bottom: 6px; }
.result-group-header strong { color: var(--app-text-primary); font-size: 14px; font-weight: 650; }
.result-group-date { color: var(--app-text-secondary); font-size: 11.5px; }
.result-group-header small { margin-left: auto; color: var(--app-text-tertiary); font-size: 11px; }
.hotel-empty { padding: 30px 0; }
@media (max-width: 860px) {
  .trip-detail-panel { position: fixed; z-index: 70; inset: 0; width: 100%; }
  .panel-expand { display: none; }
}
</style>
