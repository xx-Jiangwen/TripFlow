<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import {
  BedDouble,
  ClipboardCopy,
  ClipboardList,
  Download,
  FileText,
  Map as MapIcon,
  MessageSquare,
  PanelRightClose,
  PanelRightOpen,
  Plane,
  Printer,
  Save,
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
import {
  copyItineraryForNotes,
  downloadItineraryHtml,
  printItinerary,
} from '../../utils/itineraryExport'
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
  end_time?: string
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
  busy?: boolean
}>(), {
  flights: () => [],
  initialTab: 'itinerary',
  expanded: false,
  busy: false,
})
const emit = defineEmits<{
  close: []
  'toggle-expand': []
  'confirm-attraction': [artifactId: string]
  'route-retry': [artifactId: string]
  save: [artifactId: string]
  notify: [message: string, tone?: 'neutral' | 'error']
}>()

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

interface CitationTarget {
  key: string
  label: string
  aliases: string[]
  image: ItineraryImage
}

interface CitationSegment {
  text: string
  citation?: CitationTarget
}

const preview = ref<ImagePreview | null>(null)
const exportOpen = ref(false)
const exportWrap = ref<HTMLElement | null>(null)
const exportBusy = ref(false)

const stage = computed(() => {
  const provenance = object(props.artifact.provenance)
  const data = object(props.artifact.data)
  return text(provenance?.stage) || text(data?.stage) || ''
})
const isAttractionDraft = computed(() => stage.value === 'attraction')
const isFinal = computed(() => stage.value === 'final')
const hasMissingFlights = computed(() => {
  if (!isFinal.value) return false
  const data = object(props.artifact.data)
  const flights = Array.isArray(data?.flights) ? data.flights : []
  return flights.some((raw) => {
    const flight = object(raw)
    if (!flight) return false
    const status = (text(flight.status) || '').toLowerCase()
    if (status && status !== 'ok') return true
    const price = Number(flight.price_cny)
    return !(Number.isFinite(price) && price > 0)
  })
})

function embeddedRows<T>(key: 'hotels' | 'flights'): T[] {
  const data = object(props.artifact.data)
  return Array.isArray(data?.[key]) ? data![key] as T[] : []
}

const displayHotels = computed<HotelRow[]>(() => {
  if (isAttractionDraft.value) return []
  if (isFinal.value) return embeddedRows<HotelRow>('hotels')
  return props.hotels
})
const displayFlights = computed<FlightRow[]>(() => {
  const rows = embeddedRows<FlightRow>('flights')
  if (isFinal.value && Array.isArray(object(props.artifact.data)?.flights)) return rows
  return props.flights
})

const flightGroups = computed<FlightGroup[]>(() => groupFlightRows(displayFlights.value))
const hotelGroups = computed<HotelGroup[]>(() => groupHotelRows(displayHotels.value))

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
            end_time: text(item.end_time),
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

function isImageFailed(url: string): boolean {
  return failedImages.value.includes(url)
}

function markImageFailed(url: string) {
  if (!failedImages.value.includes(url)) {
    failedImages.value = [...failedImages.value, url]
  }
}

const GENERIC_CITATION_LABELS = new Set([
  '午餐', '晚餐', '早餐', '住宿', '酒店', '交通', '景点', '自由活动',
  '休息', '返程', '出发', '行程', '地铁', '公交', '打车', '步行',
])

function addCitationAlias(aliases: string[], value: string | undefined) {
  const trimmed = (value || '').trim()
  if (trimmed.length < 2 || GENERIC_CITATION_LABELS.has(trimmed)) return
  if (!aliases.includes(trimmed)) aliases.push(trimmed)
}

function citationTitleAliases(title: string): string[] {
  const aliases: string[] = []
  addCitationAlias(aliases, title)
  addCitationAlias(aliases, title.replace(/[（(][^）)]*[）)]/g, ''))
  if (/[：:]/.test(title)) addCitationAlias(aliases, title.split(/[：:]/).pop())
  return aliases.sort((left, right) => right.length - left.length)
}

function citationImageAliases(image: ItineraryImage): string[] {
  const aliases: string[] = []
  const sourceMatch = (image.source || '').match(/《([^《》]+)》/)
  if (sourceMatch) addCitationAlias(aliases, sourceMatch[1])
  const altParts = (image.alt || '').split(/\s*[·•]\s*/)
  if (altParts.length > 1) {
    addCitationAlias(aliases, altParts[altParts.length - 1])
  }
  return aliases
}

const citationByItem = computed(() => {
  const map = new Map<ItineraryItem, CitationTarget>()
  days.value.forEach((day, dayIndex) => {
    day.items.forEach((item, itemIndex) => {
      const image = (item.images || [])[0]
      if (!image) return
      const titleAliases = citationTitleAliases(itemTitle(item))
      if (!titleAliases.length) return
      const aliases = [...titleAliases]
      for (const alias of citationImageAliases(image)) {
        if (!aliases.includes(alias)) aliases.push(alias)
      }
      aliases.sort((left, right) => right.length - left.length)
      map.set(item, {
        key: `d${dayIndex}-i${itemIndex}`,
        label: titleAliases[0],
        aliases,
        image,
      })
    })
  })
  return map
})

const citationTargets = computed(() => Array.from(citationByItem.value.values()))

function itemTimeLabel(item: ItineraryItem) {
  const start = text(item.time)?.slice(0, 5) || ''
  const end = text(item.end_time)?.slice(0, 5) || ''
  if (start && end && start !== end) return `${start}–${end}`
  return start || end || '—'
}

function itemCitation(item: ItineraryItem): CitationTarget | null {
  return citationByItem.value.get(item) || null
}

function citationHref(target: CitationTarget | null): string | null {
  return target ? safeHref(target.image.source_url) : null
}

function splitCitationText(
  value: string,
  targets: readonly CitationTarget[],
): CitationSegment[] {
  const segments: CitationSegment[] = []
  let cursor = 0
  while (cursor < value.length) {
    let best: { index: number; alias: string; target: CitationTarget } | null = null
    for (const target of targets) {
      for (const alias of target.aliases) {
        const index = value.indexOf(alias, cursor)
        if (index < 0) continue
        if (
          !best
          || index < best.index
          || (index === best.index && alias.length > best.alias.length)
        ) {
          best = { index, alias, target }
        }
      }
    }
    if (!best) {
      segments.push({ text: value.slice(cursor) })
      break
    }
    if (best.index > cursor) {
      segments.push({ text: value.slice(cursor, best.index) })
    }
    segments.push({ text: best.alias, citation: best.target })
    cursor = best.index + best.alias.length
  }
  return segments
}

function citationSegments(value: string | undefined, item: ItineraryItem): CitationSegment[] {
  if (!value) return []
  const own = itemCitation(item)
  const targets: CitationTarget[] = []
  if (own) targets.push(own)
  for (const target of citationTargets.value) {
    if (target.key !== own?.key) targets.push(target)
  }
  return splitCitationText(value, targets)
}

function groupDateLabel(value?: string): string {
  if (!value) return ''
  return shortDate(value) || value
}

function stayDateLabel(group: HotelGroup): string {
  if (group.checkin && group.checkout) return `${group.checkin} 至 ${group.checkout}`
  return group.checkin || group.checkout || ''
}

function showCitationPreview(
  event: MouseEvent | FocusEvent,
  target: CitationTarget | null,
) {
  if (!target) return
  const anchor = event.currentTarget as HTMLElement | null
  const rect = anchor?.getBoundingClientRect?.()
  const viewportWidth = typeof window !== 'undefined' ? window.innerWidth : 1024
  const viewportHeight = typeof window !== 'undefined' ? window.innerHeight : 768
  const width = Math.min(260, Math.max(200, viewportWidth - 32))
  const left = Math.max(12, Math.min(rect?.left ?? 12, viewportWidth - width - 12))
  const estimatedHeight = 190
  const top = rect && rect.top > estimatedHeight + 16
    ? rect.top - estimatedHeight - 10
    : Math.min((rect?.bottom ?? 20) + 10, Math.max(12, viewportHeight - estimatedHeight - 12))
  preview.value = {
    url: target.image.url,
    title: target.label || target.image.alt?.trim() || '配图',
    subtitle: '点击查看图片和详情',
    x: left,
    y: top,
    width,
  }
}

function hideImagePreview() {
  preview.value = null
}

function onDocumentClick(event: MouseEvent) {
  if (!exportOpen.value) return
  const node = event.target as Node | null
  if (node && exportWrap.value?.contains(node)) return
  exportOpen.value = false
}

function onWindowKeydown(event: KeyboardEvent) {
  if (event.key !== 'Escape') return
  if (exportOpen.value) exportOpen.value = false
  hideImagePreview()
}

onMounted(() => {
  document.addEventListener('click', onDocumentClick)
  window.addEventListener('keydown', onWindowKeydown)
})

onUnmounted(() => {
  document.removeEventListener('click', onDocumentClick)
  window.removeEventListener('keydown', onWindowKeydown)
})

function toggleExportMenu() {
  if (exportBusy.value) return
  exportOpen.value = !exportOpen.value
}

async function exportPdf() {
  if (exportBusy.value) return
  exportOpen.value = false
  exportBusy.value = true
  try {
    await printItinerary(props.artifact)
    emit('notify', '已打开打印窗口，可选择“另存为 PDF”')
  } catch (error) {
    emit('notify', error instanceof Error ? error.message : 'PDF 导出失败', 'error')
  } finally {
    exportBusy.value = false
  }
}

async function copyForNotes() {
  if (exportBusy.value) return
  exportOpen.value = false
  exportBusy.value = true
  try {
    const result = await copyItineraryForNotes(props.artifact)
    emit(
      'notify',
      result === 'rich'
        ? '已复制行程，可直接粘贴到备忘录'
        : '已复制纯文本，可直接粘贴到备忘录',
    )
  } catch (error) {
    emit('notify', error instanceof Error ? error.message : '复制失败', 'error')
  } finally {
    exportBusy.value = false
  }
}

async function downloadHtml() {
  if (exportBusy.value) return
  exportOpen.value = false
  exportBusy.value = true
  try {
    const filename = await downloadItineraryHtml(props.artifact)
    emit('notify', `已下载 ${filename}`)
  } catch (error) {
    emit('notify', error instanceof Error ? error.message : '导出 HTML 失败', 'error')
  } finally {
    exportBusy.value = false
  }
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
          v-if="!isAttractionDraft"
          type="button"
          class="panel-save"
          aria-label="保存到我的行程"
          title="保存到我的行程"
          :disabled="busy"
          @click="emit('save', artifact.id)"
        >
          <Save :size="15" aria-hidden="true" />
          <span>保存到我的行程</span>
        </button>
        <div ref="exportWrap" class="export-wrap">
          <button
            type="button"
            class="panel-export"
            :class="{ active: exportOpen }"
            aria-label="导出"
            aria-haspopup="menu"
            :aria-expanded="exportOpen"
            title="导出"
            :disabled="exportBusy"
            @click="toggleExportMenu"
          >
            <Download :size="15" aria-hidden="true" />
            <span>导出</span>
          </button>
          <div v-if="exportOpen" class="export-menu" role="menu" aria-label="导出行程">
            <button type="button" class="export-item" role="menuitem" @click="exportPdf">
              <Printer :size="14" aria-hidden="true" />导出 PDF
            </button>
            <button type="button" class="export-item" role="menuitem" @click="copyForNotes">
              <ClipboardCopy :size="14" aria-hidden="true" />复制到备忘录
            </button>
            <button type="button" class="export-item" role="menuitem" @click="downloadHtml">
              <FileText :size="14" aria-hidden="true" />下载 HTML
            </button>
          </div>
        </div>
        <button
          type="button"
          class="panel-expand"
          :aria-label="expanded ? '收起行程面板' : '展开行程面板'"
          :aria-expanded="expanded"
          :title="expanded ? '收起' : '展开'"
          @click="emit('toggle-expand')"
        >
          <MessageSquare v-if="expanded" :size="15" aria-hidden="true" />
          <PanelRightOpen v-else :size="15" aria-hidden="true" />
          <span>{{ expanded ? '收起' : '展开' }}</span>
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
        <span v-if="isAttractionDraft" class="stage-pill">景点分配</span>
        <span v-else-if="isFinal" class="stage-pill final">最终版</span>
      </div>
      <section
        v-if="isAttractionDraft"
        class="stage-banner"
        aria-label="确认景点分配"
      >
        <div class="stage-banner-copy">
          <strong>景点分配草案</strong>
          <p>确认景点后，下一步按景点位置推荐酒店；选好酒店再生成最终行程。</p>
        </div>
        <button
          type="button"
          class="stage-action confirm-attraction"
          @click="emit('confirm-attraction', artifact.id)"
        >
          确认景点，去选酒店
        </button>
      </section>
      <section
        v-else-if="isFinal && hasMissingFlights"
        class="stage-banner"
        aria-label="重试缺失航段"
      >
        <div class="stage-banner-copy">
          <strong>部分交通航段尚未查到</strong>
          <p>将只重试缺失航段并绕过缓存，已有结果不会重复查询。</p>
        </div>
        <button
          type="button"
          class="stage-action route-retry"
          @click="emit('route-retry', artifact.id)"
        >重试缺失航段</button>
      </section>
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
                <strong>
                  {{ itemTimeLabel(item) }} ·
                  <template v-if="itemCitation(item)">
                    <a
                      v-if="citationHref(itemCitation(item))"
                      class="inline-citation"
                      :href="citationHref(itemCitation(item)) || undefined"
                      target="_blank"
                      rel="noopener noreferrer"
                      @mouseenter="showCitationPreview($event, itemCitation(item))"
                      @mouseleave="hideImagePreview"
                      @focus="showCitationPreview($event, itemCitation(item))"
                      @blur="hideImagePreview"
                    >
                      <img
                        v-if="!isImageFailed(itemCitation(item)?.image.url || '')"
                        class="inline-citation-thumb"
                        :src="itemCitation(item)?.image.url"
                        :alt="itemTitle(item)"
                        loading="lazy"
                        width="22"
                        height="22"
                        @error="markImageFailed(itemCitation(item)?.image.url || '')"
                      />
                      <span>{{ itemTitle(item) }}</span>
                    </a>
                    <span
                      v-else
                      class="inline-citation preview-only"
                      tabindex="0"
                      @mouseenter="showCitationPreview($event, itemCitation(item))"
                      @mouseleave="hideImagePreview"
                      @focus="showCitationPreview($event, itemCitation(item))"
                      @blur="hideImagePreview"
                    >
                      <img
                        v-if="!isImageFailed(itemCitation(item)?.image.url || '')"
                        class="inline-citation-thumb"
                        :src="itemCitation(item)?.image.url"
                        :alt="itemTitle(item)"
                        loading="lazy"
                        width="22"
                        height="22"
                        @error="markImageFailed(itemCitation(item)?.image.url || '')"
                      />
                      <span>{{ itemTitle(item) }}</span>
                    </span>
                  </template>
                  <template v-else>{{ itemTitle(item) }}</template>
                </strong>
                <span v-if="itemTypeText(item)" class="item-type">{{ itemTypeText(item) }}</span>
              </div>
              <p v-if="item.notes" class="item-notes">
                <template
                  v-for="(segment, segmentIndex) in citationSegments(item.notes, item)"
                  :key="`note-${segmentIndex}`"
                >
                  <a
                    v-if="segment.citation && citationHref(segment.citation)"
                    class="inline-citation"
                    :href="citationHref(segment.citation) || undefined"
                    target="_blank"
                    rel="noopener noreferrer"
                    @mouseenter="showCitationPreview($event, segment.citation || null)"
                    @mouseleave="hideImagePreview"
                    @focus="showCitationPreview($event, segment.citation || null)"
                    @blur="hideImagePreview"
                  >
                    <img
                      v-if="!isImageFailed(segment.citation?.image.url || '')"
                      class="inline-citation-thumb"
                      :src="segment.citation?.image.url"
                      :alt="segment.text"
                      loading="lazy"
                      width="22"
                      height="22"
                      @error="markImageFailed(segment.citation?.image.url || '')"
                    />
                    <span>{{ segment.text }}</span>
                  </a>
                  <span
                    v-else-if="segment.citation"
                    class="inline-citation preview-only"
                    tabindex="0"
                    @mouseenter="showCitationPreview($event, segment.citation)"
                    @mouseleave="hideImagePreview"
                    @focus="showCitationPreview($event, segment.citation)"
                    @blur="hideImagePreview"
                  >
                    <img
                      v-if="!isImageFailed(segment.citation.image.url)"
                      class="inline-citation-thumb"
                      :src="segment.citation.image.url"
                      :alt="segment.text"
                      loading="lazy"
                      width="22"
                      height="22"
                      @error="markImageFailed(segment.citation.image.url)"
                    />
                    <span>{{ segment.text }}</span>
                  </span>
                  <template v-else>{{ segment.text }}</template>
                </template>
              </p>
              <p v-if="item.description" class="stop-desc">
                <template
                  v-for="(segment, segmentIndex) in citationSegments(item.description, item)"
                  :key="`desc-${segmentIndex}`"
                >
                  <a
                    v-if="segment.citation && citationHref(segment.citation)"
                    class="inline-citation"
                    :href="citationHref(segment.citation) || undefined"
                    target="_blank"
                    rel="noopener noreferrer"
                    @mouseenter="showCitationPreview($event, segment.citation || null)"
                    @mouseleave="hideImagePreview"
                    @focus="showCitationPreview($event, segment.citation || null)"
                    @blur="hideImagePreview"
                  >
                    <img
                      v-if="!isImageFailed(segment.citation?.image.url || '')"
                      class="inline-citation-thumb"
                      :src="segment.citation?.image.url"
                      :alt="segment.text"
                      loading="lazy"
                      width="22"
                      height="22"
                      @error="markImageFailed(segment.citation?.image.url || '')"
                    />
                    <span>{{ segment.text }}</span>
                  </a>
                  <span
                    v-else-if="segment.citation"
                    class="inline-citation preview-only"
                    tabindex="0"
                    @mouseenter="showCitationPreview($event, segment.citation)"
                    @mouseleave="hideImagePreview"
                    @focus="showCitationPreview($event, segment.citation)"
                    @blur="hideImagePreview"
                  >
                    <img
                      v-if="!isImageFailed(segment.citation.image.url)"
                      class="inline-citation-thumb"
                      :src="segment.citation.image.url"
                      :alt="segment.text"
                      loading="lazy"
                      width="22"
                      height="22"
                      @error="markImageFailed(segment.citation.image.url)"
                    />
                    <span>{{ segment.text }}</span>
                  </span>
                  <template v-else>{{ segment.text }}</template>
                </template>
              </p>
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
        <h2>{{ displayFlights.length }} 个航班可查看</h2>
        <template v-if="displayFlights.length">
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
        <template v-if="isAttractionDraft">
          <h2>酒店</h2>
          <p class="stage-hint">确认景点分配后，会按景点位置推荐酒店供你选择，再生成最终行程。</p>
        </template>
        <template v-else>
          <h2 v-if="isFinal">
            {{ displayHotels.length ? `${displayHotels.length} 家已确认酒店` : '还没有确认酒店' }}
          </h2>
          <h2 v-else>{{ displayHotels.length }} 家酒店可探索</h2>
          <template v-if="displayHotels.length">
            <section
              v-for="group in hotelGroups"
              :key="group.key"
              class="result-group hotel-group"
            >
              <header
                v-if="group.city || group.checkin || group.checkout || group.anchor || hotelGroups.length > 1"
                class="result-group-header"
              >
                <strong>{{ group.city || '酒店列表' }}</strong>
                <span v-if="stayDateLabel(group)" class="result-group-date">{{ stayDateLabel(group) }}</span>
                <span v-if="group.anchor" class="result-group-anchor">靠近 {{ group.anchor }}</span>
                <small>{{ isFinal ? '已确认' : `${group.hotels.length} 家酒店` }}</small>
              </header>
              <HotelListCard
                :hotels="group.hotels"
                hide-lock
                :locked-index="isFinal ? 0 : undefined"
              />
            </section>
          </template>
          <p v-else class="empty-copy hotel-empty">
            {{ isFinal ? '最终行程还没有确认酒店。' : '本轮对话还没有酒店结果。' }}
          </p>
        </template>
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
  container: trip-detail / inline-size;
  min-height: 0;
  flex: none;
  flex-direction: column;
  overflow: hidden;
  border-left: 1px solid var(--app-border-subtle);
  background: var(--app-bg-content);
}
.trip-detail-panel.expanded { width: auto; max-width: none; flex: 1 1 0; }
.panel-toolbar { display: flex; min-width: 0; flex: none; align-items: center; justify-content: space-between; gap: 6px; padding: 10px 10px 8px 12px; }
.trip-tabs { display: inline-flex; min-width: 0; flex: 0 1 auto; align-items: center; gap: 2px; padding: 3px; overflow-x: auto; border-radius: 13px; background: var(--app-bg-hover); scrollbar-width: none; }
.trip-tabs::-webkit-scrollbar { display: none; }
.trip-tab { display: inline-flex; min-height: 31px; flex: none; align-items: center; gap: 4px; padding: 0 9px; border-radius: 10px; background: transparent; color: var(--app-text-secondary); font-size: 12px; font-weight: 500; white-space: nowrap; }
.trip-tab:hover { color: var(--app-text-primary); }
.trip-tab.selected { background: var(--app-bg-card); color: var(--app-text-primary); box-shadow: var(--app-shadow-sm); font-weight: 600; }
.panel-actions { display: inline-flex; flex: none; align-items: center; gap: 1px; }
.export-wrap { position: relative; }
.panel-export { display: inline-flex; min-height: 30px; align-items: center; gap: 4px; padding: 0 7px; border-radius: 9px; background: transparent; color: var(--app-text-secondary); font-size: 11px; font-weight: 550; white-space: nowrap; }
.panel-export:hover, .panel-export.active { background: var(--app-bg-hover); color: var(--app-text-primary); }
.panel-export:disabled { opacity: .5; }
.export-menu { position: absolute; z-index: 80; top: calc(100% + 6px); right: 0; display: grid; min-width: 148px; padding: 5px; border: 1px solid var(--app-border); border-radius: 12px; background: var(--app-bg-card); box-shadow: var(--app-shadow-md); }
.export-item { display: flex; width: 100%; min-height: 32px; align-items: center; gap: 7px; padding: 0 9px; border-radius: 8px; background: transparent; color: var(--app-text-primary); font-size: 12px; text-align: left; white-space: nowrap; }
.export-item:hover, .export-item:focus-visible { background: var(--app-bg-hover); }
.export-item svg { color: var(--app-text-secondary); }
.panel-expand { display: inline-flex; min-height: 30px; align-items: center; gap: 5px; padding: 0 8px; border-radius: 9px; background: transparent; color: var(--app-text-secondary); font-size: 11px; font-weight: 550; white-space: nowrap; }
.panel-expand:hover { background: var(--app-bg-hover); color: var(--app-text-primary); }
.panel-close { display: grid; width: 30px; height: 30px; flex: none; place-items: center; border-radius: 9px; background: transparent; color: var(--app-text-tertiary); }
.panel-close:hover { background: var(--app-bg-hover); color: var(--app-text-primary); }
.panel-save { display: inline-flex; min-height: 30px; flex: none; align-items: center; gap: 5px; padding: 0 9px; border: 1px solid color-mix(in srgb, var(--app-brand) 35%, var(--app-border)); border-radius: 9px; background: var(--app-brand-soft); color: var(--app-brand-deep); font-size: 11px; font-weight: 650; white-space: nowrap; }
.panel-save:disabled { opacity: .55; cursor: not-allowed; }
.trip-view { min-height: 0; flex: 1; }
.itinerary-view { display: flex; flex-direction: column; }
.trip-heading { display: flex; flex: none; align-items: center; gap: 8px; padding: 7px 18px 4px; }
.stage-pill { flex: none; padding: 1px 7px; border-radius: var(--app-radius-pill); background: var(--app-brand-soft); color: var(--app-brand-deep); font-size: 10px; font-weight: 600; }
.stage-pill.final { background: color-mix(in srgb, var(--app-success) 14%, var(--app-bg-card)); color: var(--app-success); }
.stage-banner { display: flex; flex: none; align-items: center; justify-content: space-between; gap: 10px; margin: 8px 18px 4px; padding: 10px 11px; border: 1px solid color-mix(in srgb, var(--app-brand) 35%, var(--app-border)); border-radius: var(--app-radius-lg); background: color-mix(in srgb, var(--app-brand-soft) 62%, var(--app-bg-card)); }
.stage-banner-copy { min-width: 0; }
.stage-banner-copy strong { display: block; color: var(--app-text-primary); font-size: 12px; font-weight: 650; }
.stage-banner-copy p { margin: 3px 0 0; color: var(--app-text-secondary); font-size: 11px; line-height: 1.5; }
.stage-action { flex: none; min-height: 30px; padding: 0 10px; border: 1px solid var(--app-brand); border-radius: var(--app-radius-lg); background: var(--app-brand); color: #fff; font-size: 11px; font-weight: 600; white-space: nowrap; }
.stage-action:hover { filter: brightness(1.04); }
.stage-hint { margin: 0; color: var(--app-text-secondary); font-size: 12px; line-height: 1.7; }
.trip-heading h2, .hotel-scroll h2 { min-width: 0; margin: 0; overflow: hidden; color: var(--app-text-primary); font-size: 19px; font-weight: 650; letter-spacing: -.015em; text-overflow: ellipsis; white-space: nowrap; }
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
.inline-citation { color: var(--app-link); text-decoration: underline; text-decoration-thickness: 1px; text-underline-offset: 3px; overflow-wrap: anywhere; }
.inline-citation:hover, .inline-citation:focus-visible { border-radius: 5px; background: color-mix(in srgb, var(--app-info) 9%, transparent); }
.item-heading .inline-citation { font-weight: inherit; }
.inline-citation-thumb { display: inline-block; width: 22px; height: 22px; margin-right: 4px; border-radius: 6px; background: var(--app-bg-hover); object-fit: cover; vertical-align: -5px; }
.inline-citation.preview-only { cursor: default; }
.image-preview-popover { position: fixed; z-index: 900; overflow: hidden; border: 1px solid var(--app-border); border-radius: 14px; background: var(--app-bg-card); box-shadow: var(--app-shadow-md); pointer-events: none; }
.image-preview-popover img { display: block; width: 100%; height: 132px; background: var(--app-bg-hover); object-fit: cover; }
.image-preview-copy { display: grid; gap: 3px; padding: 10px 12px 11px; }
.image-preview-copy strong { overflow: hidden; color: var(--app-text-primary); font-size: 13px; font-weight: 650; line-height: 1.4; text-overflow: ellipsis; white-space: nowrap; }
.image-preview-copy span { color: var(--app-text-tertiary); font-size: 11px; line-height: 1.4; }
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
.result-group-anchor { padding: 1px 7px; border-radius: var(--app-radius-pill); background: var(--app-brand-soft); color: var(--app-brand-deep); font-size: 10.5px; font-weight: 600; }
.result-group-header small { margin-left: auto; color: var(--app-text-tertiary); font-size: 11px; }
.hotel-empty { padding: 30px 0; }
@container trip-detail (max-width: 430px) {
  .panel-toolbar { gap: 5px; padding: 9px 8px 8px; }
  .trip-tabs { gap: 2px; padding: 3px; overflow: visible; }
  .trip-tab { gap: 3px; padding: 0 7px; font-size: 11.5px; }
  .trip-tab svg { width: 14px; height: 14px; }
  .panel-actions { gap: 0; }
  .panel-save span, .panel-export span, .panel-expand span { display: none; }
  .panel-save, .panel-export, .panel-expand, .panel-close {
    width: 30px;
    justify-content: center;
    padding: 0;
  }
}
@container trip-detail (max-width: 340px) {
  .panel-toolbar { gap: 3px; padding: 8px 6px 8px 8px; }
  .trip-tabs { gap: 1px; padding: 2px; overflow: visible; }
  .trip-tab { gap: 2px; padding: 0 6px; font-size: 10.5px; }
  .trip-tab svg { width: 12px; height: 12px; }
  .panel-save, .panel-export, .panel-expand, .panel-close { width: 27px; }
}
@media (max-width: 1100px) {
  .panel-export span { display: none; }
}
@media (max-width: 860px) {
  .trip-detail-panel { position: fixed; z-index: 70; inset: 0; width: 100%; }
  .panel-expand { display: none; }
}
</style>
