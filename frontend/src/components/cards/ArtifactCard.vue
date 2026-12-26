<script setup lang="ts">
import { computed, ref } from 'vue'
import { ChevronDown, ExternalLink, PanelRightOpen, RefreshCw } from '@lucide/vue'
import type { Artifact, RouteSelection } from '../../types/chat'
import { cardKindForRenderer } from '../../types/chat'
import {
  tianyiFlightRows,
  tianyiHotelRows,
  tianyiWeather,
  weatherTextZh,
  windDirectionZh,
  type TianyiWeatherForecast,
} from '../../utils/tianyiArtifact'
import FlightListCard from './FlightListCard.vue'
import HotelListCard from './HotelListCard.vue'
import HotelOptionsCard from './HotelOptionsCard.vue'
import ItineraryCard from './ItineraryCard.vue'
import MarkdownCard from './MarkdownCard.vue'
import PoiListCard from './PoiListCard.vue'
import RouteCompareCard from './RouteCompareCard.vue'

const props = withDefaults(defineProps<{
  artifact: Artifact
  lockedIndex?: number
  hideHeader?: boolean
  routeSelection?: RouteSelection | null
  busy?: boolean
}>(), {
  routeSelection: null,
  busy: false,
})
const emit = defineEmits<{
  lock: [{ artifact_id: string; item_index: number }]
  party: [{ artifact_id: string; travelers: number; room_type: string }]
  'route-choice': [{ artifact_id: string; route_index: number; order: string[] }]
  'route-retry': [{ artifact_id: string }]
  save: [{ artifact_id: string }]
  'hotel-choice': [payload: {
    artifact_id: string
    selections: Array<{ stay_key: string; hotel_index: number }>
  }]
  'hotel-select-nights': [{
    artifact_id: string
    stay_key: string
    hotel_index: number
    nights: number
    start_night: number
  }]
  'hotel-merge': [{ artifact_id: string; stay_key: string }]
  map: [artifact: Artifact]
  open: [artifact: Artifact]
  refresh: [artifact: Artifact]
}>()

const kind = computed(() => cardKindForRenderer(props.artifact.renderer))
const canSaveItinerary = computed(() => (
  kind.value === 'itinerary' && props.artifact.provenance?.stage !== 'attraction'
))
const collapsed = ref(false)
const tianyiFlights = computed(() => tianyiFlightRows(props.artifact))
const tianyiHotels = computed(() => tianyiHotelRows(props.artifact))
const weather = computed(() => tianyiWeather(props.artifact))
const markdown = computed(() => {
  const value = props.artifact.data?.markdown
  return typeof value === 'string' ? value : ''
})
const structuredFallback = computed(() => {
  const value = JSON.stringify(props.artifact.data || {}, null, 2)
  return value.length > 12000 ? `${value.slice(0, 12000)}\n…` : value
})
const source = computed(() => {
  const names: Record<string, string> = {
    'flight-hotel-mock': '演示机酒',
    'poi-search': '景点搜索',
    'ctrip-wendao': '携程问道',
    'tianyi-travel': '天翼出行',
    'trip-workspace': '旅行工作区',
  }
  const plugin = props.artifact.provenance?.plugin || 'TripFlow'
  return names[plugin] || plugin
})
const demo = computed(() => Boolean(props.artifact.provenance?.demo))
const canRetryFinal = computed(() => {
  if (props.artifact.provenance?.stage !== 'final') return false
  const flights = props.artifact.data?.flights
  return Array.isArray(flights) && flights.some((flight) => {
    if (!flight || typeof flight !== 'object') return false
    const row = flight as Record<string, unknown>
    const status = String(row.status || '').toLowerCase()
    if (status && status !== 'ok') return true
    return !(typeof row.price_cny === 'number' && Number.isFinite(row.price_cny) && row.price_cny > 0)
  })
})
const cached = computed(() => Boolean(props.artifact.provenance?.cached))
const cacheAge = computed(() => {
  const fetched = props.artifact.provenance?.fetched_at
  if (!fetched) return 0
  const time = Date.parse(fetched)
  return Number.isFinite(time) ? Math.max(0, Math.floor((Date.now() - time) / 60000)) : 0
})

function windText(direction?: string, windClass?: string): string {
  return [windDirectionZh(direction), (windClass || '').trim()].filter(Boolean).join(' ')
}

function temperatureRange(day: TianyiWeatherForecast): string {
  if (day.low != null && day.high != null) return `${day.low}–${day.high}°C`
  if (day.low != null) return `最低 ${day.low}°C`
  if (day.high != null) return `最高 ${day.high}°C`
  return ''
}
</script>

<template>
  <section class="artifact-card" :class="{ demo }">
    <div v-if="demo" class="demo-banner" role="note">演示数据 · 非真实报价，不可作为预订依据</div>
    <header v-if="!hideHeader" @click="collapsed = !collapsed">
      <button type="button" class="title-toggle" :aria-expanded="!collapsed">
        <ChevronDown :size="13" :class="{ collapsed }" />
        <h3>{{ artifact.title }}</h3>
        <a
          v-if="artifact.provenance?.source_url"
          :href="artifact.provenance.source_url"
          target="_blank"
          rel="noopener noreferrer"
          @click.stop
        >
          来源 <ExternalLink :size="11" />
        </a>
      </button>
      <div class="badges">
        <button
          type="button"
          class="badge panel-open"
          title="在右侧预览"
          aria-label="在右侧预览"
          @click.stop="emit('open', artifact)"
        >
          <PanelRightOpen :size="11" />
        </button>
        <button
          v-if="cached"
          type="button"
          class="badge cached"
          title="重新查询"
          @click.stop="emit('refresh', artifact)"
        >
          <RefreshCw :size="10" />
          缓存 · {{ cacheAge }} 分钟前
          <span>重新查询</span>
        </button>
        <span v-if="artifact.provenance?.fallback" class="badge warning">降级数据</span>
        <span class="badge">{{ source }}</span>
      </div>
    </header>
    <div v-show="!collapsed" class="artifact-content">
      <RouteCompareCard
        v-if="kind === 'route'"
        :data="artifact.data || {}"
        :route-selection="routeSelection?.artifact_id === artifact.id ? routeSelection : null"
        :busy="busy"
        @choose-route="(value) => emit('route-choice', { artifact_id: artifact.id, ...value })"
        @retry-route="emit('route-retry', { artifact_id: artifact.id })"
      />
      <HotelOptionsCard
        v-else-if="kind === 'hotel' && artifact.provenance?.stage === 'hotel_options'"
        :artifact="artifact"
        :busy="busy"
        @hotel-choice="(payload) => emit('hotel-choice', payload)"
        @hotel-select-nights="emit('hotel-select-nights', $event)"
        @hotel-merge="emit('hotel-merge', $event)"
      />
      <FlightListCard
        v-else-if="kind === 'flight' || tianyiFlights.length"
        :flights="kind === 'flight' && Array.isArray(artifact.data?.flights) ? artifact.data.flights : tianyiFlights"
        :locked-index="lockedIndex"
        @lock="(item_index) => emit('lock', { artifact_id: artifact.id, item_index })"
      />
      <HotelListCard
        v-else-if="kind === 'hotel' || tianyiHotels.length"
        :hotels="kind === 'hotel' && Array.isArray(artifact.data?.hotels) ? artifact.data.hotels : tianyiHotels"
        :locked-index="lockedIndex"
        @lock="(item_index) => emit('lock', { artifact_id: artifact.id, item_index })"
      />
      <div v-else-if="weather" class="weather-card">
        <div class="weather-heading">
          <strong>{{ weather.city || '天气' }}</strong>
          <span v-if="weather.date">{{ weather.date }}</span>
        </div>
        <div
          v-if="weather.now.temp != null || weather.now.text || weather.now.feelsLike != null || weather.now.humidity != null || weather.now.windDir || weather.now.windClass || weather.now.visibility"
          class="weather-now"
        >
          <div v-if="weather.now.temp != null" class="weather-temp">{{ weather.now.temp }}°C</div>
          <div class="weather-now-copy">
            <strong>{{ weatherTextZh(weather.now.text) || '当前天气' }}</strong>
            <p class="weather-facts">
              <span v-if="weather.now.feelsLike != null">体感 {{ weather.now.feelsLike }}°C</span>
              <span v-if="weather.now.humidity != null">湿度 {{ weather.now.humidity }}%</span>
              <span v-if="windText(weather.now.windDir, weather.now.windClass)">
                风 {{ windText(weather.now.windDir, weather.now.windClass) }}
              </span>
              <span v-if="weather.now.visibility">能见度 {{ weather.now.visibility }}</span>
            </p>
          </div>
        </div>
        <div v-if="weather.forecasts.length" class="weather-forecasts">
          <div
            v-for="(day, index) in weather.forecasts"
            :key="`${day.date || 'day'}-${index}`"
            class="weather-day"
          >
            <time>{{ day.date || '—' }}</time>
            <span class="weather-day-text">{{ weatherTextZh(day.text) || '—' }}</span>
            <span class="weather-range">{{ temperatureRange(day) || '—' }}</span>
            <small>
              <span v-if="day.humidity != null">湿度 {{ day.humidity }}%</span>
              <span v-if="windText('', day.windClass)">风 {{ windText('', day.windClass) }}</span>
            </small>
          </div>
        </div>
      </div>
      <PoiListCard
        v-else-if="kind === 'poi'"
        :pois="Array.isArray(artifact.data?.pois) ? artifact.data.pois : []"
        @map="emit('map', artifact)"
      />
      <ItineraryCard
        v-else-if="kind === 'itinerary'"
        :data="artifact.data || {}"
        :retry-available="canRetryFinal"
        :busy="busy"
        :save-available="canSaveItinerary"
        @save="emit('save', { artifact_id: artifact.id })"
        @map="emit('map', artifact)"
        @retry-route="emit('route-retry', { artifact_id: artifact.id })"
      />
      <MarkdownCard v-else-if="markdown" :markdown="markdown" />
      <pre v-else class="artifact-json">{{ structuredFallback }}</pre>
    </div>
  </section>
</template>

<style scoped>
.artifact-card { margin-top: 9px; overflow: hidden; border: 1px solid var(--app-border); border-radius: var(--app-radius-xl); background: var(--app-bg-card); }
.artifact-card.demo { border-color: color-mix(in srgb, var(--app-demo) 45%, var(--app-border)); }
.demo-banner { padding: 6px 12px; background: var(--app-demo-soft); color: var(--app-demo); font-size: 11px; font-weight: 600; }
header { display: flex; align-items: flex-start; justify-content: space-between; gap: 12px; padding: 11px 12px 7px; cursor: pointer; }
.title-toggle { display: flex; min-width: 0; flex: 1; align-items: flex-start; gap: 6px; padding: 0; background: transparent; text-align: left; }
.title-toggle > svg { flex: none; margin-top: 3px; color: var(--app-text-tertiary); transition: transform var(--app-dur-fast) var(--app-ease); }
.title-toggle > svg.collapsed { transform: rotate(-90deg); }
h3 { min-width: 0; margin: 0; overflow: hidden; font-size: 13px; font-weight: 600; text-overflow: ellipsis; white-space: nowrap; }
.title-toggle a { display: inline-flex; flex: none; align-items: center; gap: 3px; margin-top: 3px; font-size: 10px; text-decoration: none; }
.badges { display: flex; flex: none; gap: 4px; }
.badge { padding: 2px 7px; border-radius: var(--app-radius-pill); background: var(--app-bg-hover); color: var(--app-text-secondary); font-size: 10px; }
.badge.warning { background: var(--app-demo-soft); color: var(--app-demo); }
.badge.cached { display: inline-flex; align-items: center; gap: 3px; border: 0; background: var(--app-bg-hover); color: var(--app-text-secondary); }
.badge.cached span { color: var(--app-link); font-weight: 600; }
.badge.panel-open { display: grid; width: 24px; height: 22px; place-items: center; padding: 0; border: 0; background: var(--app-bg-hover); color: var(--app-text-secondary); }
.badge.panel-open:hover { color: var(--app-text-primary); }
.artifact-content { min-width: 0; }
.artifact-json { max-height: 260px; margin: 0; padding: 10px 12px 12px; overflow: auto; color: var(--app-text-secondary); font: 10.5px/1.55 var(--app-font-mono); white-space: pre-wrap; overflow-wrap: anywhere; }
.artifact-card :deep(.markdown-card) { padding: 0 12px 12px; }
.weather-card { padding: 0 12px 12px; }
.weather-heading { display: flex; align-items: baseline; justify-content: space-between; gap: 10px; padding: 10px 0 8px; border-bottom: 1px solid var(--app-border-subtle); }
.weather-heading strong { font-size: 14px; font-weight: 600; }
.weather-heading span { color: var(--app-text-tertiary); font-size: 10px; }
.weather-now { display: flex; align-items: center; gap: 14px; padding: 12px 0; }
.weather-temp { min-width: 82px; font-size: 30px; font-weight: 600; line-height: 1; }
.weather-now-copy strong { font-size: 13px; font-weight: 600; }
.weather-facts { display: flex; gap: 8px; margin: 5px 0 0; flex-wrap: wrap; color: var(--app-text-tertiary); font-size: 10.5px; }
.weather-forecasts { display: grid; }
.weather-day { display: grid; grid-template-columns: 86px minmax(0, 1fr) auto; gap: 4px 10px; align-items: center; padding: 8px 0; border-top: 1px solid var(--app-border-subtle); font-size: 11px; }
.weather-day time { color: var(--app-text-tertiary); font: 10px var(--app-font-mono); }
.weather-day-text { font-size: 11.5px; }
.weather-range { font-weight: 600; white-space: nowrap; }
.weather-day small { grid-column: 2 / -1; display: flex; gap: 8px; flex-wrap: wrap; color: var(--app-text-tertiary); font-size: 10px; }
</style>
