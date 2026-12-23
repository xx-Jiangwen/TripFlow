<script setup lang="ts">
import { computed, ref } from 'vue'
import { ChevronDown, ExternalLink } from '@lucide/vue'
import { safeHref } from '../../utils/links'

type Shape = Record<string, unknown>

interface RequestView {
  origin: string
  destinations: string[]
  daysTotal: number | null
  startDate: string
  endDate: string
  nights: number | null
  returnToOrigin: boolean
  travelers: number | null
  rooms: number | null
  roomType: string
}

interface LegView {
  date: string
  origin: string
  dest: string
  mode: string
  status: string
  priceCny: number | null
  carrier: string
  depTime: string
  arrTime: string
  depPlace: string
  arrPlace: string
  durationMin: number | null
  url: string
  source: string
  cached: boolean
  message: string
}

interface HotelView {
  name: string
  priceCnyPerNight: number | null
  rating: number | null
  star: number | null
  area: string
  url: string
  image: string
  summary: string
  tags: string[]
}

interface StayView {
  city: string
  checkin: string
  checkout: string
  nights: number | null
  status: string
  priceCnyPerNight: number | null
  totalCny: number | null
  hotels: HotelView[]
  message: string
}

interface RouteView {
  rank: number | null
  complete: boolean
  order: string[]
  flightCny: number | null
  hotelCny: number | null
  totalCny: number | null
  partialCny: number | null
  legs: LegView[]
  stays: StayView[]
}

interface GuideNoteView {
  title: string
  author: string
  url: string
  likes: number | null
}

interface GuideView {
  city: string
  status: string
  snapshotDate: string
  notes: GuideNoteView[]
}

interface PayloadView {
  request: RequestView
  routes: RouteView[]
  guides: GuideView[]
  droppedRoutes: number
  generatedAt: string
  notes: string[]
}

const props = defineProps<{ data: Shape }>()

const emit = defineEmits<{
  'choose-route': [{ route_index: number; order: string[] }]
}>()

const REFERENCE_NOTE = '价格为参考价，实时变动，以预订链接页为准。'
const HOTEL_PREVIEW_COUNT = 3
const moneyFormat = new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 2 })
const expandedRoutes = ref<number[]>([0])
const expandedStays = ref<string[]>([])

function stayExpandKey(routeIndex: number, stayIndex: number): string {
  return `${routeIndex}:${stayIndex}`
}

function isStayExpanded(routeIndex: number, stayIndex: number): boolean {
  return expandedStays.value.includes(stayExpandKey(routeIndex, stayIndex))
}

function toggleStay(routeIndex: number, stayIndex: number): void {
  const key = stayExpandKey(routeIndex, stayIndex)
  expandedStays.value = expandedStays.value.includes(key)
    ? expandedStays.value.filter((item) => item !== key)
    : [...expandedStays.value, key]
}

function visibleStayHotels(
  routeIndex: number,
  stayIndex: number,
  stay: StayView,
): HotelView[] {
  return isStayExpanded(routeIndex, stayIndex)
    ? stay.hotels
    : stay.hotels.slice(0, HOTEL_PREVIEW_COUNT)
}

function record(value: unknown): Shape {
  return value && typeof value === 'object' && !Array.isArray(value) ? value as Shape : {}
}

function records(value: unknown): Shape[] {
  return Array.isArray(value)
    ? value.filter((item): item is Shape => Boolean(item) && typeof item === 'object' && !Array.isArray(item))
    : []
}

function text(value: unknown): string {
  return typeof value === 'string' ? value.trim() : ''
}

function texts(value: unknown): string[] {
  return Array.isArray(value) ? value.map(text).filter(Boolean) : []
}

function numberValue(value: unknown): number | null {
  return typeof value === 'number' && Number.isFinite(value) ? value : null
}

function normalizeLeg(raw: Shape): LegView {
  return {
    date: text(raw.date),
    origin: text(raw.origin),
    dest: text(raw.dest),
    mode: text(raw.mode),
    status: text(raw.status).toLowerCase(),
    priceCny: numberValue(raw.price_cny),
    carrier: text(raw.carrier),
    depTime: text(raw.dep_time),
    arrTime: text(raw.arr_time),
    depPlace: text(raw.dep_place),
    arrPlace: text(raw.arr_place),
    durationMin: numberValue(raw.duration_min),
    url: text(raw.url) || text(raw.link),
    source: text(raw.source),
    cached: raw.cached === true,
    message: text(raw.message),
  }
}

function normalizeHotel(raw: Shape): HotelView {
  return {
    name: text(raw.name),
    priceCnyPerNight: numberValue(raw.price_cny_per_night),
    rating: numberValue(raw.rating),
    star: numberValue(raw.star),
    area: text(raw.area),
    url: text(raw.url) || text(raw.link),
    image: text(raw.image),
    summary: text(raw.summary),
    tags: texts(raw.tags).slice(0, 4),
  }
}

function normalizeStay(raw: Shape): StayView {
  return {
    city: text(raw.city),
    checkin: text(raw.checkin),
    checkout: text(raw.checkout),
    nights: numberValue(raw.nights),
    status: text(raw.status).toLowerCase(),
    priceCnyPerNight: numberValue(raw.price_cny_per_night),
    totalCny: numberValue(raw.total_cny),
    hotels: records(raw.hotels).map(normalizeHotel),
    message: text(raw.message),
  }
}

function normalizeRoute(raw: Shape): RouteView {
  const totalCny = numberValue(raw.total_cny)
  return {
    rank: numberValue(raw.rank),
    complete: raw.complete === true && totalCny !== null,
    order: texts(raw.order),
    flightCny: numberValue(raw.flight_cny),
    hotelCny: numberValue(raw.hotel_cny),
    totalCny,
    partialCny: numberValue(raw.partial_cny),
    legs: records(raw.legs).map(normalizeLeg),
    stays: records(raw.stays).map(normalizeStay),
  }
}

function normalizeGuide(raw: Shape): GuideView {
  return {
    city: text(raw.city),
    status: text(raw.status).toLowerCase(),
    snapshotDate: text(raw.snapshot_date),
    notes: records(raw.notes).map((note) => ({
      title: text(note.title),
      author: text(note.author),
      url: text(note.url),
      likes: numberValue(note.likes),
    })),
  }
}

const payload = computed<PayloadView>(() => {
  const root = record(props.data)
  const request = record(root.request)
  const stats = record(root.stats)
  return {
    request: {
      origin: text(request.origin),
      destinations: texts(request.destinations),
      daysTotal: numberValue(request.days_total),
      startDate: text(request.start_date),
      endDate: text(request.end_date),
      nights: numberValue(request.nights),
      returnToOrigin: request.return_to_origin !== false,
      travelers: numberValue(request.travelers),
      rooms: numberValue(request.rooms),
      roomType: text(request.room_type) || '大床房',
    },
    routes: records(root.routes).map(normalizeRoute),
    guides: records(root.guides).map(normalizeGuide),
    droppedRoutes: numberValue(stats.dropped_routes) ?? 0,
    generatedAt: text(root.generated_at),
    notes: texts(root.notes),
  }
})

const referenceTotal = computed<number | null>(() => {
  const totals = payload.value.routes
    .filter((route) => route.complete && route.totalCny !== null)
    .map((route) => route.totalCny as number)
  return totals.length ? Math.min(...totals) : null
})

const journeySummary = computed(() => {
  const request = payload.value.request
  const routes = payload.value.routes
  if (routes.length === 1 && routes[0].order.length) {
    const cities = [request.origin, ...routes[0].order].filter(Boolean)
    if (request.returnToOrigin && request.origin) cities.push(request.origin)
    return cities.length ? cities.join(' → ') : '路线待确认'
  }
  if (request.origin && request.destinations.length) {
    const scope = request.returnToOrigin ? `${request.origin}往返` : `${request.origin}出发`
    return `${scope} · ${request.destinations.join(' / ')}`
  }
  const cities = [request.origin, ...request.destinations].filter(Boolean)
  if (request.returnToOrigin && request.origin && request.destinations.length) cities.push(request.origin)
  return cities.length ? cities.join(' → ') : '路线待确认'
})

const tripDuration = computed(() => {
  const parts: string[] = []
  if (payload.value.request.daysTotal !== null) parts.push(`${payload.value.request.daysTotal} 天`)
  if (payload.value.request.nights !== null) parts.push(`${payload.value.request.nights} 晚`)
  return parts.join(' ')
})

const extraNotes = computed(() =>
  payload.value.notes.filter((note) => note !== REFERENCE_NOTE && !note.startsWith('价格为参考价，实时变动')),
)

const generatedTime = computed(() => formatTimestamp(payload.value.generatedAt))

function formatMoney(value: number): string {
  return `¥${moneyFormat.format(value)}`
}

function isoDateParts(value: string): [number, number, number] | null {
  const match = /^(\d{4})-(\d{2})-(\d{2})/.exec(value)
  if (!match) return null
  const year = Number(match[1])
  const month = Number(match[2])
  const day = Number(match[3])
  const check = new Date(Date.UTC(year, month - 1, day))
  if (
    check.getUTCFullYear() !== year
    || check.getUTCMonth() !== month - 1
    || check.getUTCDate() !== day
  ) return null
  return [year, month, day]
}

function fullDate(value: string, fallback = '日期未注明'): string {
  const parts = isoDateParts(value)
  if (!parts) return value || fallback
  return `${parts[0]}年${parts[1]}月${parts[2]}日`
}

function shortDate(value: string, fallback = '日期未注明'): string {
  const parts = isoDateParts(value)
  return parts ? `${parts[1]}月${parts[2]}日` : value || fallback
}

function dateRange(start: string, end: string): string {
  const first = isoDateParts(start)
  const last = isoDateParts(end)
  if (first && last) {
    if (first[0] === last[0]) return `${first[0]}年${first[1]}月${first[2]}日 – ${last[1]}月${last[2]}日`
    return `${first[0]}年${first[1]}月${first[2]}日 – ${last[0]}年${last[1]}月${last[2]}日`
  }
  if (start || end) return `${fullDate(start)} – ${fullDate(end)}`
  return '日期未注明'
}

function formatTimestamp(value: string): string {
  if (!value) return '未注明'
  const parsed = Date.parse(value)
  if (!Number.isFinite(parsed)) return value
  const parts = new Intl.DateTimeFormat('zh-CN', {
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    hourCycle: 'h23',
  }).formatToParts(new Date(parsed))
  const part = (type: Intl.DateTimeFormatPartTypes) => parts.find((item) => item.type === type)?.value || ''
  return `${part('year')}年${Number(part('month'))}月${Number(part('day'))}日 ${part('hour')}:${part('minute')}`
}

function formatDuration(minutes: number | null): string {
  if (minutes === null || minutes <= 0) return ''
  const total = Math.round(minutes)
  const hours = Math.floor(total / 60)
  const rest = total % 60
  if (!hours) return `${rest} 分钟`
  return `${hours} 小时${rest ? ` ${rest} 分钟` : ''}`
}

function routeOrder(order: string[]): string {
  return order.length ? order.join(' → ') : '顺序未注明'
}

function endpointLabel(leg: LegView): string {
  if (leg.origin && leg.dest) return `${leg.origin} → ${leg.dest}`
  return leg.origin || leg.dest || '起止城市未注明'
}

function legModeLabel(leg: LegView): string {
  if (leg.source === 'user' || leg.mode === 'user') return '用户提供'
  if (leg.mode === 'train') return '火车兜底'
  if (leg.mode === 'flight') return '机票'
  if (leg.mode === 'missing') return '待补全'
  return ''
}

function statusLabel(status: string): string {
  return {
    empty: '没查到',
    error: '查询失败',
    timeout: '超时',
    auth: '授权失败',
    skipped: '无需查询',
    unavailable: '暂不可用',
  }[status] || '结果未注明'
}

function failureDetail(status: string, message: string): string {
  if (!message) return ''
  const label = statusLabel(status)
  if (message === label || message.includes(label)) return ''
  return message
}

function clockRange(leg: LegView): string {
  if (leg.depTime && leg.arrTime) return `${leg.depTime} – ${leg.arrTime}`
  return leg.depTime || leg.arrTime
}

function placeRange(leg: LegView): string {
  if (leg.depPlace && leg.arrPlace) return `${leg.depPlace} → ${leg.arrPlace}`
  return leg.depPlace || leg.arrPlace
}

function hotelFacts(hotel: HotelView): string {
  const facts: string[] = []
  if (hotel.star !== null && hotel.star > 0) facts.push(`${hotel.star} 星`)
  if (hotel.rating !== null) facts.push(`评分 ${hotel.rating}`)
  if (hotel.area) facts.push(hotel.area)
  return facts.join(' · ')
}

function guideFallback(guide: GuideView): string {
  if (guide.status === 'error') return '攻略查询失败，请稍后再试'
  if (guide.status === 'unavailable') return '攻略暂不可用'
  return '暂无采集攻略'
}

function guideStatus(guide: GuideView): string {
  if (guide.status === 'error') return '查询失败'
  if (guide.status === 'unavailable') return '暂不可用'
  return ''
}

function routePending(route: RouteView): boolean {
  return route.legs.some((leg) => leg.status === 'pending')
    || route.stays.some((stay) => stay.status === 'pending')
}

const anyPending = computed(() => payload.value.routes.some(routePending))

function isCheapest(route: RouteView): boolean {
  return !anyPending.value && route.complete && route.rank === 1
}

function chooseRoute(route: RouteView, routeIndex: number) {
  emit('choose-route', { route_index: routeIndex, order: [...route.order] })
}

function isExpanded(index: number): boolean {
  return expandedRoutes.value.includes(index)
}

function toggleRoute(index: number) {
  expandedRoutes.value = isExpanded(index)
    ? expandedRoutes.value.filter((item) => item !== index)
    : [...expandedRoutes.value, index]
}
</script>

<template>
  <div class="route-compare">
    <section v-if="!anyPending" class="trip-summary">
      <div class="summary-copy">
        <span class="eyebrow">{{ payload.routes.length > 1 ? '行程范围' : '行程摘要' }}</span>
        <strong>{{ journeySummary }}</strong>
        <div class="summary-meta">
          <span>{{ dateRange(payload.request.startDate, payload.request.endDate) }}</span>
          <span v-if="tripDuration">{{ tripDuration }}</span>
          <span v-if="payload.request.travelers !== null">{{ payload.request.travelers }} 人</span>
          <span v-if="payload.request.rooms !== null">{{ payload.request.rooms }} 间{{ payload.request.roomType }}</span>
        </div>
      </div>
      <div class="summary-price">
        <span>{{ !anyPending && referenceTotal !== null ? '最低参考总价' : '参考总价' }}</span>
        <strong v-if="!anyPending && referenceTotal !== null">{{ formatMoney(referenceTotal) }}</strong>
        <strong v-else-if="anyPending" class="skeleton-total" aria-label="价格计算中">
          <span class="skeleton-bar wide" aria-hidden="true" />
        </strong>
        <strong v-else class="no-total">暂无完整报价</strong>
        <small v-if="!anyPending && referenceTotal !== null">参考价</small>
        <small v-else-if="anyPending">价格计算中</small>
      </div>
    </section>

    <section class="route-section" aria-label="路线方案">
      <header class="section-heading">
        <div>
          <h4>路线方案</h4>
          <span v-if="payload.droppedRoutes">已按条件排除 {{ payload.droppedRoutes }} 条</span>
          <span v-if="anyPending" class="pending-heading">
            <span class="skeleton-dot" aria-hidden="true" />价格计算中
          </span>
        </div>
        <span>{{ payload.routes.length }} 条</span>
      </header>
      <p v-if="!payload.routes.length" class="empty-copy">
        暂无可用路线{{ payload.droppedRoutes ? `，已按条件排除 ${payload.droppedRoutes} 条` : '' }}。
      </p>
      <div v-else class="route-list">
        <article
          v-for="(route, routeIndex) in payload.routes"
          :key="routeIndex"
          class="route-item"
          :class="{ incomplete: !routePending(route) && !route.complete, placeholder: routePending(route) }"
        >
          <div
            v-if="routePending(route)"
            class="route-placeholder"
            role="status"
            aria-label="价格计算中"
          >
            <span class="rank placeholder" aria-hidden="true" />
            <div class="placeholder-copy">
              <span class="route-order">{{ routeOrder(route.order) }}</span>
              <span class="skeleton-bar wide" aria-hidden="true" />
              <span class="skeleton-bar narrow" aria-hidden="true" />
            </div>
            <div class="placeholder-cost" aria-hidden="true">
              <span class="skeleton-bar price" />
              <span class="skeleton-bar tag" />
            </div>
          </div>
          <template v-else>
            <button
              type="button"
              class="route-toggle"
              :aria-expanded="isExpanded(routeIndex)"
              @click="toggleRoute(routeIndex)"
            >
              <span v-if="anyPending" class="rank placeholder" aria-hidden="true" />
              <span
                v-else
                class="rank"
                :class="{ cheapest: isCheapest(route) }"
                aria-hidden="true"
              >{{ route.rank ?? routeIndex + 1 }}</span>
              <span class="route-summary-copy">
                <span class="route-order">{{ routeOrder(route.order) }}</span>
                <span
                  v-if="route.complete && (route.flightCny !== null || route.hotelCny !== null)"
                  class="route-breakdown"
                >
                  <template v-if="route.flightCny !== null">交通 {{ formatMoney(route.flightCny) }}</template>
                  <template v-if="route.flightCny !== null && route.hotelCny !== null"> · </template>
                  <template v-if="route.hotelCny !== null">住宿 {{ formatMoney(route.hotelCny) }}</template>
                </span>
                <span v-else-if="!route.complete && route.partialCny !== null" class="route-breakdown">
                  已知部分参考价 {{ formatMoney(route.partialCny) }}
                </span>
              </span>
              <span class="route-cost">
                <span v-if="anyPending" class="tag-skeleton" aria-hidden="true" />
                <span v-else-if="isCheapest(route)" class="cheapest-tag">最低价组合</span>
                <span v-else-if="!route.complete" class="incomplete-badge">不完整</span>
                <strong v-if="route.complete && route.totalCny !== null">{{ formatMoney(route.totalCny) }}</strong>
                <span v-else class="partial-price">总价待补全</span>
                <small>{{ route.complete ? '参考总价' : '未计入缺失项' }}</small>
              </span>
              <ChevronDown :size="15" class="chevron" :class="{ open: isExpanded(routeIndex) }" />
            </button>
            <div class="route-select-row">
              <span v-if="!route.complete" class="incomplete-note">不完整</span>
              <button
                type="button"
                class="choose-route"
                :aria-label="`用这个方案做行程：${routeOrder(route.order)}`"
                @click.stop="chooseRoute(route, routeIndex)"
              >用这个方案做行程</button>
            </div>

            <div v-if="isExpanded(routeIndex)" class="route-details">
            <section class="detail-block">
              <header class="detail-heading">
                <h5>交通</h5>
                <span>{{ route.legs.length }} 段</span>
              </header>
              <p v-if="!route.legs.length" class="empty-copy">交通明细暂缺。</p>
              <ol v-else class="leg-list">
                <li
                  v-for="(leg, legIndex) in route.legs"
                  :key="legIndex"
                  class="leg-row"
                  :class="{ issue: leg.status !== 'ok' && leg.status !== 'pending', pending: leg.status === 'pending' }"
                >
                  <div class="leg-overview">
                    <div class="leg-title">
                      <time :datetime="leg.date || undefined">{{ shortDate(leg.date) }}</time>
                      <strong>{{ endpointLabel(leg) }}</strong>
                      <span v-if="legModeLabel(leg)" class="mark" :class="leg.mode">{{ legModeLabel(leg) }}</span>
                      <span
                        v-if="leg.status && leg.status !== 'ok'"
                        class="status-badge"
                        :class="`status-${leg.status}`"
                      >
                        {{ statusLabel(leg.status) }}
                      </span>
                      <span v-if="leg.cached && leg.source !== 'user'" class="mark">缓存结果</span>
                    </div>
                    <div v-if="leg.carrier && leg.status === 'ok'" class="leg-carrier">{{ leg.carrier }}</div>
                    <div v-if="clockRange(leg) || placeRange(leg) || formatDuration(leg.durationMin)" class="leg-schedule">
                      <strong v-if="clockRange(leg)">{{ clockRange(leg) }}</strong>
                      <span v-if="placeRange(leg)">{{ placeRange(leg) }}</span>
                      <span v-if="formatDuration(leg.durationMin)">{{ formatDuration(leg.durationMin) }}</span>
                    </div>
                    <p
                      v-if="leg.status && leg.status !== 'ok' && failureDetail(leg.status, leg.message)"
                      class="leg-message"
                    >
                      {{ failureDetail(leg.status, leg.message) }}
                    </p>
                    <p v-else-if="leg.source === 'user' || leg.mode === 'user'" class="leg-message user-note">
                      {{ leg.message || '用户提供，非实时' }}
                    </p>
                  </div>
                  <div class="leg-actions">
                    <strong v-if="leg.status === 'ok' && leg.priceCny !== null" class="item-price">
                      {{ formatMoney(leg.priceCny) }}
                    </strong>
                    <a
                      v-if="safeHref(leg.url)"
                      :href="safeHref(leg.url)!"
                      target="_blank"
                      rel="noopener noreferrer"
                    >
                      查看预订 <ExternalLink :size="12" />
                    </a>
                    <span v-else-if="leg.status === 'ok' && leg.mode !== 'user' && leg.source !== 'user'" class="no-link">
                      暂无预订链接
                    </span>
                  </div>
                </li>
              </ol>
            </section>

            <section class="detail-block stay-block">
              <header class="detail-heading">
                <h5>住宿</h5>
                <span>{{ route.stays.length }} 城</span>
              </header>
              <p v-if="!route.stays.length" class="empty-copy">住宿明细暂缺。</p>
              <div v-else class="stay-list">
                <article
                  v-for="(stay, stayIndex) in route.stays"
                  :key="stayIndex"
                  class="stay-row"
                  :class="{ issue: stay.status !== 'ok' && stay.status !== 'skipped' && stay.status !== 'pending', pending: stay.status === 'pending' }"
                >
                  <header class="stay-header">
                    <div class="stay-title">
                      <strong>{{ stay.city || '住宿城市未注明' }}</strong>
                      <span>{{ shortDate(stay.checkin) }} – {{ shortDate(stay.checkout) }}</span>
                      <span v-if="stay.nights !== null">{{ stay.nights }} 晚</span>
                    </div>
                    <div v-if="stay.status === 'ok'" class="stay-cost">
                      <span v-if="stay.priceCnyPerNight !== null">
                        参考 {{ formatMoney(stay.priceCnyPerNight) }}/晚
                      </span>
                      <strong v-if="stay.totalCny !== null">合计 {{ formatMoney(stay.totalCny) }}</strong>
                    </div>
                    <span
                      v-else-if="stay.status && stay.status !== 'skipped'"
                      class="status-badge"
                      :class="`status-${stay.status}`"
                    >
                      {{ statusLabel(stay.status) }}
                    </span>
                    <span v-else-if="stay.status === 'skipped'" class="mark">无需查询</span>
                    <span v-else class="status-badge status-unknown">{{ statusLabel(stay.status) }}</span>
                  </header>

                  <p v-if="stay.status === 'skipped'" class="stay-message">无需查询住宿。</p>
                  <p v-else-if="stay.status !== 'ok'" class="stay-message issue-message">
                    {{ failureDetail(stay.status, stay.message) || '住宿报价未能取得，未计入总价。' }}
                  </p>
                  <ul v-else-if="stay.hotels.length" class="hotel-list">
                    <li
                      v-for="(hotel, hotelIndex) in visibleStayHotels(routeIndex, stayIndex, stay)"
                      :key="hotelIndex"
                      class="hotel-row"
                    >
                      <img
                        v-if="safeHref(hotel.image)"
                        :src="safeHref(hotel.image)!"
                        :alt="hotel.name || '酒店图片'"
                        class="hotel-thumb"
                        loading="lazy"
                        width="60"
                        height="46"
                      />
                      <div class="hotel-copy">
                        <strong>{{ hotel.name || '酒店名称未注明' }}</strong>
                        <span v-if="hotelFacts(hotel)" class="hotel-facts">{{ hotelFacts(hotel) }}</span>
                        <small v-if="hotel.summary" class="hotel-summary">{{ hotel.summary }}</small>
                        <div v-if="hotel.tags.length" class="hotel-tags">
                          <span v-for="tag in hotel.tags" :key="tag">{{ tag }}</span>
                        </div>
                      </div>
                      <div class="hotel-side">
                        <strong v-if="hotel.priceCnyPerNight !== null" class="hotel-price">
                          {{ formatMoney(hotel.priceCnyPerNight) }}<small>/晚</small>
                        </strong>
                        <a
                          v-if="safeHref(hotel.url)"
                          class="hotel-link"
                          :href="safeHref(hotel.url)!"
                          target="_blank"
                          rel="noopener noreferrer"
                        >
                          查看预订 <ExternalLink :size="10" />
                        </a>
                      </div>
                    </li>
                    <li v-if="stay.hotels.length > HOTEL_PREVIEW_COUNT" class="hotel-more">
                      <button type="button" @click="toggleStay(routeIndex, stayIndex)">
                        {{
                          isStayExpanded(routeIndex, stayIndex)
                            ? '收起酒店'
                            : `展开全部 ${stay.hotels.length} 家酒店`
                        }}
                      </button>
                    </li>
                  </ul>
                  <p v-else class="stay-message">暂无酒店明细。</p>
                </article>
              </div>
            </section>
            </div>
          </template>
        </article>
      </div>
    </section>

    <section class="guide-section" aria-label="城市攻略线索">
      <header class="section-heading">
        <div>
          <h4>城市攻略线索</h4>
          <span>来自已采集的笔记</span>
        </div>
        <span>{{ payload.guides.length }} 城</span>
      </header>
      <p v-if="!payload.guides.length" class="empty-copy">暂无采集攻略。</p>
      <div v-else class="guide-grid">
        <article
          v-for="(guide, guideIndex) in payload.guides"
          :key="guideIndex"
          class="guide-card"
          :class="{ placeholder: guide.status === 'pending' }"
        >
          <template v-if="guide.status === 'pending'">
            <header>
              <div>
                <strong>{{ guide.city || '城市未注明' }}</strong>
              </div>
            </header>
            <div class="guide-skeleton" role="status" aria-label="攻略加载中">
              <span class="skeleton-bar wide" aria-hidden="true" />
              <span class="skeleton-bar wide" aria-hidden="true" />
              <span class="skeleton-bar narrow" aria-hidden="true" />
            </div>
          </template>
          <template v-else>
            <header>
              <div>
                <strong>{{ guide.city || '城市未注明' }}</strong>
                <span v-if="guide.snapshotDate">采集于 {{ fullDate(guide.snapshotDate) }}</span>
              </div>
              <span v-if="guideStatus(guide)" class="guide-status">{{ guideStatus(guide) }}</span>
            </header>
            <ul v-if="guide.notes.length" class="note-list">
              <li v-for="(note, noteIndex) in guide.notes" :key="noteIndex">
                <a
                  v-if="safeHref(note.url)"
                  :href="safeHref(note.url)!"
                  target="_blank"
                  rel="noopener noreferrer"
                >
                  <span>{{ note.title || '未命名攻略' }}</span>
                  <ExternalLink :size="11" />
                </a>
                <strong v-else>{{ note.title || '未命名攻略' }}</strong>
                <small>
                  {{ note.author || '作者未注明' }}<template v-if="note.likes !== null"> · {{ note.likes }} 赞</template>
                </small>
              </li>
            </ul>
            <p v-else class="guide-empty">{{ guideFallback(guide) }}</p>
          </template>
        </article>
      </div>
    </section>

    <footer class="reference-footer">
      <p>{{ REFERENCE_NOTE }}</p>
      <p v-for="(note, noteIndex) in extraNotes" :key="noteIndex">{{ note }}</p>
      <div class="fetched-at">
        <span>抓取时间</span>
        <time v-if="payload.generatedAt" :datetime="payload.generatedAt">{{ generatedTime }}</time>
        <span v-else>未注明</span>
      </div>
    </footer>
  </div>
</template>

<style scoped>
.route-compare {
  min-width: 0;
  padding: 4px 12px 12px;
  color: var(--app-text-primary);
  font-size: 11px;
}
.trip-summary {
  display: grid;
  grid-template-columns: minmax(0, 1fr) auto;
  gap: 12px;
  align-items: center;
  padding: 12px;
  border: 1px solid color-mix(in srgb, var(--app-brand) 26%, var(--app-border));
  border-radius: var(--app-radius-xl);
  background:
    linear-gradient(135deg, color-mix(in srgb, var(--app-brand-soft) 72%, var(--app-bg-card)), var(--app-bg-card));
}
.summary-copy { min-width: 0; }
.eyebrow { display: block; margin-bottom: 4px; color: var(--app-brand-deep); font-size: 9px; font-weight: 700; letter-spacing: .1em; }
.summary-copy > strong { display: block; overflow-wrap: anywhere; font-size: 15px; line-height: 1.45; }
.summary-meta { display: flex; gap: 5px 9px; margin-top: 7px; flex-wrap: wrap; color: var(--app-text-tertiary); font-size: 10.5px; }
.summary-meta span { display: inline-flex; align-items: center; gap: 9px; }
.summary-meta span + span::before { width: 2px; height: 2px; border-radius: 50%; background: var(--app-text-tertiary); content: ""; }
.party-edit { padding: 1px 7px; border: 1px solid var(--app-border); border-radius: var(--app-radius-pill); background: var(--app-bg-card); color: var(--app-text-secondary); font-size: 10px; font-weight: 600; }
.party-edit:hover { border-color: var(--app-border-solid); color: var(--app-text-primary); }
.party-editor { margin-top: 10px; padding: 10px; border: 1px solid var(--app-border); border-radius: var(--app-radius-lg); background: var(--app-bg-card); }
.party-row { display: flex; align-items: center; gap: 10px; margin-bottom: 8px; }
.party-label { width: 56px; flex: none; color: var(--app-text-secondary); font-size: 10.5px; }
.party-stepper, .room-types { display: inline-flex; align-items: center; gap: 5px; }
.stepper-button { display: grid; width: 24px; height: 24px; place-items: center; border: 1px solid var(--app-border); border-radius: 7px; background: var(--app-bg-card); color: var(--app-text-primary); font-size: 14px; line-height: 1; }
.stepper-button:disabled { opacity: .45; cursor: not-allowed; }
.party-count { min-width: 36px; text-align: center; font-size: 11.5px; font-weight: 600; font-variant-numeric: tabular-nums; }
.room-type { padding: 4px 10px; border: 1px solid var(--app-border); border-radius: var(--app-radius-pill); background: var(--app-bg-card); color: var(--app-text-secondary); font-size: 10.5px; font-weight: 550; }
.room-type.selected { border-color: var(--app-brand); background: var(--app-brand-soft); color: var(--app-brand-deep); font-weight: 650; }
.party-hint { margin: 0 0 8px; color: var(--app-text-tertiary); font-size: 9.5px; line-height: 1.45; }
.party-actions { display: flex; justify-content: flex-end; gap: 6px; }
.party-cancel, .party-apply { min-height: 26px; padding: 0 10px; border-radius: var(--app-radius-pill); font-size: 10.5px; font-weight: 600; }
.party-cancel { border: 1px solid var(--app-border); background: var(--app-bg-card); color: var(--app-text-secondary); }
.party-apply { border: 0; background: var(--app-brand); color: var(--app-text-inverse); }
.party-apply:disabled { opacity: .45; cursor: not-allowed; }
.summary-price { display: grid; min-width: 104px; justify-items: end; text-align: right; }
.summary-price > span { color: var(--app-text-tertiary); font-size: 9.5px; }
.summary-price strong { margin-top: 2px; font-size: 20px; font-variant-numeric: tabular-nums; line-height: 1.2; white-space: nowrap; }
.summary-price .no-total { color: var(--app-text-secondary); font-size: 12px; font-weight: 600; white-space: normal; }
.summary-price small { margin-top: 2px; color: var(--app-text-tertiary); font-size: 9px; }
.route-section { margin-top: 14px; }
.section-heading, .detail-heading { display: flex; align-items: center; justify-content: space-between; gap: 10px; }
.section-heading { margin-bottom: 7px; }
.section-heading > div { display: flex; align-items: baseline; gap: 7px; min-width: 0; }
.section-heading h4, .detail-heading h5 { margin: 0; font-weight: 650; }
.section-heading h4 { font-size: 12.5px; }
.section-heading span, .detail-heading span { color: var(--app-text-tertiary); font-size: 10px; }
.empty-copy { margin: 0; padding: 10px; border: 1px dashed var(--app-border); border-radius: var(--app-radius-lg); color: var(--app-text-tertiary); text-align: center; }
.route-list { display: grid; gap: 7px; }
.route-item { overflow: hidden; border: 1px solid var(--app-border); border-radius: var(--app-radius-xl); background: var(--app-bg-card); }
.route-item.incomplete { border-color: color-mix(in srgb, var(--app-warning) 28%, var(--app-border)); }
.route-toggle {
  display: grid;
  width: 100%;
  grid-template-columns: 27px minmax(0, 1fr) auto 16px;
  gap: 8px;
  align-items: center;
  padding: 10px;
  background: transparent;
  text-align: left;
}
.route-toggle:hover { background: var(--app-bg-hover); }
.rank { display: grid; width: 25px; height: 25px; place-items: center; border-radius: 50%; background: var(--app-brand-soft); color: var(--app-brand-deep); font: 700 11px/1 var(--app-font-mono); }
.rank.cheapest { background: var(--app-brand); color: var(--app-text-inverse); }
.rank.placeholder, .tag-skeleton, .skeleton-dot, .skeleton-bar {
  background: linear-gradient(90deg, var(--app-bg-hover) 25%, color-mix(in srgb, var(--app-bg-hover) 55%, var(--app-bg-card)) 37%, var(--app-bg-hover) 63%);
  background-size: 400% 100%;
  animation: skeleton-shimmer 1.4s ease infinite;
}
.rank.placeholder { background-color: transparent; }
.tag-skeleton { display: block; width: 42px; height: 10px; border-radius: 999px; }
.skeleton-dot { display: inline-block; width: 6px; height: 6px; margin-right: 4px; border-radius: 50%; vertical-align: middle; }
.skeleton-bar { display: block; height: 9px; border-radius: 999px; }
.skeleton-bar.wide { width: 100%; }
.skeleton-bar.narrow { width: 58%; }
.skeleton-bar.price { width: 62px; height: 14px; }
.skeleton-bar.tag { width: 44px; height: 9px; }
.route-item.placeholder { border-style: dashed; }
.route-placeholder { display: grid; grid-template-columns: 27px minmax(0, 1fr) auto; gap: 8px; align-items: center; padding: 10px; }
.placeholder-copy { display: grid; min-width: 0; gap: 6px; }
.placeholder-copy .route-order { color: var(--app-text-secondary); }
.placeholder-cost { display: grid; justify-items: end; gap: 5px; }
.summary-price .skeleton-total { display: flex; justify-content: flex-end; }
.skeleton-total .skeleton-bar { width: 88px; height: 18px; }
.cheapest-tag { padding: 1px 6px; border-radius: var(--app-radius-pill); background: var(--app-brand); color: var(--app-text-inverse); font-size: 9px; font-weight: 700; white-space: nowrap; }
.guide-skeleton { display: grid; gap: 6px; margin-top: 8px; }
@keyframes skeleton-shimmer { 0% { background-position: 100% 0; } 100% { background-position: -100% 0; } }
.route-summary-copy { display: grid; min-width: 0; gap: 3px; }
.route-order { overflow-wrap: anywhere; font-size: 12px; font-weight: 650; line-height: 1.45; }
.route-breakdown { color: var(--app-text-tertiary); font-size: 9.5px; }
.route-cost { display: grid; justify-items: end; gap: 2px; text-align: right; }
.route-cost strong { font-size: 14px; font-variant-numeric: tabular-nums; white-space: nowrap; }
.route-cost small { color: var(--app-text-tertiary); font-size: 9px; white-space: nowrap; }
.incomplete-badge { padding: 1px 6px; border-radius: var(--app-radius-pill); background: color-mix(in srgb, var(--app-warning) 13%, var(--app-bg-card)); color: var(--app-warning); font-size: 9px; font-weight: 700; }
.pending-badge { padding: 1px 6px; border-radius: var(--app-radius-pill); background: var(--app-brand-soft); color: var(--app-brand-deep); font-size: 9px; font-weight: 700; }
.pending-heading { display: inline-flex; align-items: center; color: var(--app-brand-deep) !important; }
.pending-note { color: var(--app-brand-deep); font-size: 9.5px; font-weight: 600; }
.partial-price { color: var(--app-text-secondary); font-size: 10px; white-space: nowrap; }
.chevron { color: var(--app-text-tertiary); transition: transform var(--app-dur-fast) var(--app-ease); }
.chevron.open { transform: rotate(180deg); }
.route-select-row { display: flex; align-items: center; justify-content: flex-end; gap: 6px; padding: 0 10px 9px; }
.incomplete-note { color: var(--app-warning); font-size: 9.5px; font-weight: 600; }
.choose-route { min-height: 27px; padding: 0 10px; border: 1px solid color-mix(in srgb, var(--app-brand) 35%, var(--app-border)); border-radius: var(--app-radius-pill); background: var(--app-brand-soft); color: var(--app-brand-deep); font-size: 10.5px; font-weight: 650; }
.choose-route:hover { border-color: var(--app-brand); background: color-mix(in srgb, var(--app-brand-soft) 78%, var(--app-bg-card)); }
.route-details { padding: 0 10px 10px; border-top: 1px solid var(--app-border-subtle); background: color-mix(in srgb, var(--app-bg-content) 70%, transparent); }
.detail-block { padding-top: 10px; }
.detail-heading { padding-bottom: 6px; }
.detail-heading h5 { font-size: 11px; }
.leg-list, .hotel-list, .note-list { margin: 0; padding: 0; list-style: none; }
.leg-list { display: grid; gap: 7px; }
.leg-row { display: grid; grid-template-columns: minmax(0, 1fr) auto; gap: 12px; align-items: start; padding: 9px; border: 1px solid var(--app-border-subtle); border-radius: var(--app-radius-lg); }
.leg-row.issue { background: linear-gradient(90deg, color-mix(in srgb, var(--app-warning) 5%, transparent), transparent 70%); }
.leg-row.pending { background: linear-gradient(90deg, color-mix(in srgb, var(--app-brand-soft) 45%, transparent), transparent 75%); }
.leg-overview { min-width: 0; }
.leg-title { display: flex; align-items: center; gap: 5px; flex-wrap: wrap; }
.leg-title time { color: var(--app-text-tertiary); font: 10px/1.5 var(--app-font-mono); }
.leg-title > strong { font-size: 11.5px; font-weight: 650; }
.mark { padding: 1px 5px; border-radius: var(--app-radius-pill); background: var(--app-bg-hover); color: var(--app-text-secondary); font-size: 9px; font-weight: 600; white-space: nowrap; }
.mark.train { background: var(--app-brand-soft); color: var(--app-brand-deep); }
.mark.user { background: var(--app-demo-soft); color: var(--app-demo); }
.status-badge { padding: 1px 6px; border-radius: var(--app-radius-pill); font-size: 9px; font-weight: 700; white-space: nowrap; }
.status-empty, .status-skipped, .status-unknown { background: var(--app-bg-hover); color: var(--app-text-secondary); }
.status-pending { background: var(--app-brand-soft); color: var(--app-brand-deep); }
.status-error, .status-timeout, .status-auth, .status-unavailable { background: color-mix(in srgb, var(--app-warning) 13%, var(--app-bg-card)); color: var(--app-warning); }
.status-auth { background: color-mix(in srgb, var(--app-error) 10%, var(--app-bg-card)); color: var(--app-error); }
.leg-carrier { margin-top: 3px; color: var(--app-text-secondary); font-size: 10.5px; }
.leg-schedule { display: flex; gap: 4px 8px; margin-top: 4px; flex-wrap: wrap; color: var(--app-text-tertiary); font-size: 10px; }
.leg-schedule strong { color: var(--app-text-secondary); font: 600 10.5px/1.5 var(--app-font-mono); font-variant-numeric: tabular-nums; }
.leg-message, .stay-message { margin: 5px 0 0; padding: 5px 7px; border-radius: var(--app-radius-lg); background: color-mix(in srgb, var(--app-warning) 7%, transparent); color: var(--app-text-secondary); font-size: 10px; line-height: 1.45; }
.pending-message { background: color-mix(in srgb, var(--app-brand-soft) 40%, transparent); color: var(--app-brand-deep); }
.leg-message.user-note { background: var(--app-demo-soft); color: var(--app-demo); }
.leg-actions { display: grid; min-width: 64px; justify-items: end; gap: 5px; }
.item-price { font-size: 14px; font-variant-numeric: tabular-nums; white-space: nowrap; }
.leg-actions a, .hotel-copy a, .note-list a { display: inline-flex; align-items: center; gap: 3px; color: var(--app-link); font-size: 10px; text-decoration: none; }
.leg-actions a:hover, .hotel-copy a:hover, .note-list a:hover { text-decoration: underline; }
.no-link { color: var(--app-text-tertiary); font-size: 9px; white-space: nowrap; }
.stay-block { margin-top: 3px; }
.stay-list { display: grid; gap: 7px; }
.stay-row { padding: 9px; border: 1px solid var(--app-border-subtle); border-radius: var(--app-radius-lg); }
.stay-row.issue { border-color: color-mix(in srgb, var(--app-warning) 24%, var(--app-border-subtle)); }
.stay-row.pending { border-color: color-mix(in srgb, var(--app-brand) 24%, var(--app-border-subtle)); }
.stay-header { display: flex; align-items: flex-start; justify-content: space-between; gap: 9px; }
.stay-title { display: flex; align-items: baseline; gap: 4px 7px; flex-wrap: wrap; }
.stay-title strong { font-size: 11.5px; }
.stay-title span { color: var(--app-text-tertiary); font-size: 9.5px; }
.stay-cost { display: grid; flex: none; justify-items: end; gap: 1px; text-align: right; }
.stay-cost span { color: var(--app-text-tertiary); font-size: 9.5px; white-space: nowrap; }
.stay-cost strong { font-size: 10.5px; font-variant-numeric: tabular-nums; white-space: nowrap; }
.stay-message { margin-top: 7px; }
.hotel-list { margin-top: 7px; border-top: 1px solid var(--app-border-subtle); }
.hotel-list li { display: flex; align-items: flex-start; justify-content: space-between; gap: 8px; padding: 7px 0 0; }
.hotel-thumb { width: 60px; height: 46px; flex: none; border-radius: 8px; object-fit: cover; background: var(--app-bg-hover); }
.hotel-copy { display: grid; min-width: 0; flex: 1; gap: 2px; }
.hotel-copy strong { overflow-wrap: anywhere; font-size: 10.5px; font-weight: 600; line-height: 1.35; }
.hotel-facts { overflow: hidden; color: var(--app-text-tertiary); font-size: 9.5px; text-overflow: ellipsis; white-space: nowrap; }
.hotel-summary {
  display: -webkit-box;
  overflow: hidden;
  color: var(--app-text-secondary);
  font-size: 9.5px;
  line-height: 1.4;
  -webkit-box-orient: vertical;
  -webkit-line-clamp: 2;
}
.hotel-tags { display: flex; gap: 4px; flex-wrap: wrap; margin-top: 1px; }
.hotel-tags span { padding: 0 5px; border-radius: var(--app-radius-pill); background: var(--app-bg-hover); color: var(--app-text-secondary); font-size: 8.5px; line-height: 1.5; }
.hotel-side { display: grid; flex: none; justify-items: end; gap: 3px; }
.hotel-price { font-size: 10.5px; font-variant-numeric: tabular-nums; white-space: nowrap; }
.hotel-price small { color: var(--app-text-tertiary); font-size: 8.5px; font-weight: 400; }
.hotel-link { display: inline-flex; align-items: center; gap: 2px; color: var(--app-link); font-size: 9.5px; text-decoration: none; white-space: nowrap; }
.hotel-link:hover { text-decoration: underline; }
.hotel-more button { padding: 3px 0; background: transparent; color: var(--app-link); font-size: 10px; }
.guide-section { margin-top: 14px; padding-top: 12px; border-top: 1px solid var(--app-border-subtle); }
.guide-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(190px, 1fr)); gap: 7px; }
.guide-card { min-width: 0; padding: 9px; border: 1px solid var(--app-border-subtle); border-radius: var(--app-radius-lg); background: var(--app-bg-card); }
.guide-card > header { display: flex; align-items: flex-start; justify-content: space-between; gap: 8px; }
.guide-card > header > div { display: flex; min-width: 0; align-items: baseline; gap: 6px; flex-wrap: wrap; }
.guide-card > header strong { font-size: 11px; }
.guide-card > header span { color: var(--app-text-tertiary); font-size: 9px; }
.guide-card .guide-status { flex: none; color: var(--app-warning); }
.guide-card .guide-status.pending { color: var(--app-brand-deep); }
.note-list { margin-top: 7px; }
.note-list li { display: grid; gap: 2px; padding: 6px 0 0; border-top: 1px solid var(--app-border-subtle); }
.note-list a, .note-list strong { align-items: flex-start; overflow-wrap: anywhere; font-size: 10.5px; font-weight: 600; line-height: 1.4; }
.note-list a svg { flex: none; margin-top: 2px; }
.note-list small { color: var(--app-text-tertiary); font-size: 9px; }
.guide-empty { margin: 8px 0 0; padding-top: 7px; border-top: 1px solid var(--app-border-subtle); color: var(--app-text-tertiary); font-size: 10px; }
.reference-footer { margin-top: 14px; padding: 9px 10px; border-radius: var(--app-radius-lg); background: var(--app-bg-hover); color: var(--app-text-tertiary); font-size: 9.5px; line-height: 1.5; }
.reference-footer p { margin: 0; }
.reference-footer p + p { margin-top: 2px; }
.fetched-at { display: flex; gap: 6px; margin-top: 4px; color: var(--app-text-secondary); }
.fetched-at time { font-variant-numeric: tabular-nums; }
@media (max-width: 520px) {
  .route-compare { padding-right: 9px; padding-left: 9px; }
  .hotel-thumb { width: 48px; height: 38px; }
  .trip-summary { align-items: start; }
  .route-toggle { grid-template-columns: 25px minmax(0, 1fr) 15px; }
  .route-cost { grid-column: 2; grid-row: 2; justify-items: start; text-align: left; }
  .route-cost small { display: none; }
  .chevron { grid-column: 3; grid-row: 1 / span 2; }
  .leg-row { gap: 7px; }
}
</style>
