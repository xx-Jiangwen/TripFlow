<script setup lang="ts">
import { computed, ref } from 'vue'
import { ChevronDown, ExternalLink } from '@lucide/vue'
import type { RouteSelection } from '../../types/chat'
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
  partyConfirmed: boolean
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

interface RouteView {
  rank: number | null
  complete: boolean
  order: string[]
  flightCny: number | null
  totalCny: number | null
  partialCny: number | null
  legs: LegView[]
  missing: string[]
}

interface PayloadView {
  request: RequestView
  routes: RouteView[]
  droppedRoutes: number
  generatedAt: string
  notes: string[]
}

const props = withDefaults(defineProps<{
  data: Shape
  routeSelection?: RouteSelection | null
  busy?: boolean
}>(), {
  routeSelection: null,
  busy: false,
})

const emit = defineEmits<{
  'choose-route': [{ route_index: number; order: string[] }]
  'retry-route': []
}>()

const REFERENCE_NOTE = '交通价格为参考价，实时变动，以预订链接页为准。'
const moneyFormat = new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 2 })
const expandedRoutes = ref<number[]>([0])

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

function normalizeRoute(raw: Shape, travelers: number): RouteView {
  const legs = records(raw.legs).map(normalizeLeg)
  if (legs.length) {
    const priced = legs.every((leg) => leg.status === 'ok' && leg.priceCny !== null)
    const partialCny = legs.reduce(
      (sum, leg) => sum + (leg.status === 'ok' && leg.priceCny !== null ? leg.priceCny : 0),
      0,
    ) * travelers
    const complete = priced && partialCny > 0
    return {
      rank: numberValue(raw.rank),
      complete,
      order: texts(raw.order),
      flightCny: complete ? partialCny : null,
      totalCny: complete ? partialCny : null,
      partialCny,
      legs,
      missing: texts(raw.missing),
    }
  }
  const totalCny = numberValue(raw.total_cny)
  return {
    rank: numberValue(raw.rank),
    complete: raw.complete === true && totalCny !== null,
    order: texts(raw.order),
    flightCny: numberValue(raw.flight_cny),
    totalCny,
    partialCny: numberValue(raw.partial_cny),
    legs,
    missing: texts(raw.missing),
  }
}

const payload = computed<PayloadView>(() => {
  const root = record(props.data)
  const request = record(root.request)
  const stats = record(root.stats)
  const travelers = numberValue(request.travelers) ?? 1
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
      partyConfirmed: request.party_confirmed !== false,
    },
    routes: records(root.routes).map((raw) => normalizeRoute(raw, travelers)),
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
    if (!request.origin) {
      return `出发地待确认 · 游玩顺序：${routes[0].order.join(' → ')}`
    }
    const cities = [request.origin, ...routes[0].order].filter(Boolean)
    if (request.returnToOrigin && request.origin) cities.push(request.origin)
    return cities.length ? cities.join(' → ') : '路线待确认'
  }
  if (request.origin && request.destinations.length) {
    const scope = request.returnToOrigin ? `${request.origin}往返` : `${request.origin}出发`
    return `${scope} · ${request.destinations.join(' / ')}`
  }
  if (request.destinations.length) {
    return `出发地待确认 · 目的地：${request.destinations.join(' / ')}`
  }
  return '路线待确认'
})

const journeyContext = computed(() => {
  const request = payload.value.request
  const routes = payload.value.routes
  const parts: string[] = []
  if (request.origin) {
    parts.push(`从${request.origin}出发`)
    parts.push(request.returnToOrigin ? `返程回${request.origin}` : '单程')
  } else {
    parts.push('出发地待确认')
  }
  if (request.origin && routes.length === 1 && routes[0].order.length) {
    parts.push(`游玩顺序：${routes[0].order.join(' → ')}`)
  }
  return parts.join(' · ')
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
const rateLimitNotes = computed(() => (
  extraNotes.value.filter((note) => note.includes('频繁') || note.includes('限流'))
))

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

function routeOrderLabel(order: string[]): string {
  return `游玩顺序：${routeOrder(order)}`
}

function routePlanContext(order: string[]): string {
  const request = payload.value.request
  const origin = request.origin ? `从${request.origin}出发` : '出发地待确认'
  const returning = request.origin && request.returnToOrigin
    ? `，返程回${request.origin}`
    : ''
  return `${origin}${returning}，游玩顺序：${routeOrder(order)}`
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
    rate_limited: '请求限流',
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

function routePending(route: RouteView): boolean {
  return route.legs.some((leg) => leg.status === 'pending')
}

const anyPending = computed(() => payload.value.routes.some(routePending))
const hasMissing = computed(() => payload.value.routes.some((route) => (
  route.missing.length > 0
  || route.legs.some((leg) => leg.status !== 'ok' && leg.status !== 'pending')
)))
const selectionPending = computed(() => props.routeSelection?.pending === true)
const selectionDone = computed(() => Boolean(props.routeSelection) && !selectionPending.value)
const selectionIndex = computed(() => {
  const index = props.routeSelection?.route_index
  return typeof index === 'number' && Number.isInteger(index) ? index : -1
})
const actionsLocked = computed(() => (
  props.busy || selectionPending.value || selectionDone.value
))

function isCheapest(route: RouteView): boolean {
  return !anyPending.value && route.complete && route.rank === 1
}

function isSelected(routeIndex: number): boolean {
  return selectionIndex.value === routeIndex
}

function chooseRoute(route: RouteView, routeIndex: number) {
  if (actionsLocked.value) return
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
    <section class="trip-summary">
      <div class="summary-copy">
        <span class="eyebrow">{{ payload.routes.length > 1 ? '行程范围' : '行程摘要' }}</span>
        <strong>{{ journeySummary }}</strong>
        <p class="journey-context">{{ journeyContext }}</p>
        <div class="summary-meta">
          <span>{{ dateRange(payload.request.startDate, payload.request.endDate) }}</span>
          <span v-if="tripDuration">{{ tripDuration }}</span>
          <span v-if="!payload.request.partyConfirmed" class="estimate-party">按 1 人估算</span>
          <template v-else>
            <span v-if="payload.request.travelers !== null">{{ payload.request.travelers }} 人</span>
            <span v-if="payload.request.rooms !== null">{{ payload.request.rooms }} 间{{ payload.request.roomType }}</span>
          </template>
        </div>
      </div>
      <div class="summary-price">
        <span>{{ !anyPending && referenceTotal !== null ? '最低交通参考价' : '交通参考价' }}</span>
        <strong v-if="!anyPending && referenceTotal !== null">{{ formatMoney(referenceTotal) }}</strong>
        <strong v-else-if="anyPending" class="skeleton-total" aria-label="价格计算中">
          <span class="skeleton-bar wide" aria-hidden="true" />
        </strong>
        <strong v-else class="no-total">暂无完整报价</strong>
        <small v-if="!anyPending && referenceTotal !== null">
          {{ payload.request.partyConfirmed ? '参考价' : '参考价 · 按 1 人估算' }}
        </small>
        <small v-else-if="anyPending">价格计算中</small>
      </div>
    </section>
    <p v-for="note in rateLimitNotes" :key="note" class="route-rate-alert" role="status">
      {{ note }}
    </p>

    <section class="route-section" aria-label="路线方案">
      <header class="section-heading">
        <div>
          <h4>路线方案</h4>
          <span v-if="payload.droppedRoutes">已按条件排除 {{ payload.droppedRoutes }} 条</span>
          <span v-if="anyPending" class="pending-heading">
            <span class="skeleton-dot" aria-hidden="true" />价格计算中
          </span>
        </div>
        <div class="section-actions">
          <span>{{ payload.routes.length }} 条</span>
          <button
            v-if="hasMissing && !selectionPending && !selectionDone"
            type="button"
            class="route-retry"
            :disabled="busy"
            @click="emit('retry-route')"
          >重试缺失航段</button>
        </div>
      </header>
      <p v-if="!payload.routes.length" class="empty-copy">
        暂无可用路线{{ payload.droppedRoutes ? `，已按条件排除 ${payload.droppedRoutes} 条` : '' }}。
      </p>
      <div v-else class="route-list">
        <article
          v-for="(route, routeIndex) in payload.routes"
          :key="routeIndex"
          class="route-item"
          :class="{
            incomplete: !routePending(route) && !route.complete,
            placeholder: routePending(route),
            selected: isSelected(routeIndex),
            selecting: isSelected(routeIndex) && selectionPending,
          }"
        >
          <div
            v-if="routePending(route)"
            class="route-placeholder"
            role="status"
            aria-label="价格计算中"
          >
            <span class="rank placeholder" aria-hidden="true" />
            <div class="placeholder-copy">
              <span class="route-order">{{ routeOrderLabel(route.order) }}</span>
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
                <span class="route-order">{{ routeOrderLabel(route.order) }}</span>
                <span
                  v-if="isSelected(routeIndex)"
                  class="selected-status"
                  :class="{ pending: selectionPending }"
                >{{ selectionPending ? '正在生成景点分配' : '已选择' }}</span>
                <span
                  v-if="route.complete && route.flightCny !== null"
                  class="route-breakdown"
                >
                  交通 {{ formatMoney(route.flightCny) }}
                  <template v-if="!payload.request.partyConfirmed"> · 按 1 人估算</template>
                </span>
                <span v-else-if="!route.complete && route.partialCny !== null" class="route-breakdown">
                  已知部分交通价 {{ formatMoney(route.partialCny) }}
                  <template v-if="!payload.request.partyConfirmed"> · 按 1 人估算</template>
                </span>
              </span>
              <span class="route-cost">
                <span v-if="anyPending" class="tag-skeleton" aria-hidden="true" />
                <span v-else-if="isCheapest(route)" class="cheapest-tag">最低交通组合</span>
                <span v-else-if="!route.complete" class="incomplete-badge">不完整</span>
                <strong v-if="route.complete && route.totalCny !== null">{{ formatMoney(route.totalCny) }}</strong>
                <span v-else class="partial-price">交通报价待补全</span>
                <small>{{ route.complete ? '交通参考价' : '未计入缺失段' }}</small>
              </span>
              <ChevronDown :size="15" class="chevron" :class="{ open: isExpanded(routeIndex) }" />
            </button>
            <div class="route-select-row">
              <span v-if="!route.complete" class="incomplete-note">不完整</span>
              <button
                type="button"
                class="choose-route"
                :disabled="actionsLocked"
                :aria-label="isSelected(routeIndex)
                  ? `${selectionPending ? '已选择，正在生成景点分配' : '已选择'}：${routePlanContext(route.order)}`
                  : `用这个方案做行程：${routePlanContext(route.order)}`"
                @click.stop="chooseRoute(route, routeIndex)"
              >{{
                isSelected(routeIndex)
                  ? (selectionPending ? '已选择 · 正在生成景点分配…' : '已选择')
                  : '用这个方案做行程'
              }}</button>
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

            </div>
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
.journey-context { margin: 4px 0 0; color: var(--app-brand-deep); font-size: 10.5px; font-weight: 600; line-height: 1.45; }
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
.section-actions { display: inline-flex; flex: none; align-items: center; gap: 6px; }
.route-retry { min-height: 25px; padding: 0 8px; border: 1px solid var(--app-border); border-radius: var(--app-radius-pill); background: var(--app-bg-card); color: var(--app-link); font-size: 10px; font-weight: 600; white-space: nowrap; }
.route-retry:hover { background: var(--app-bg-hover); }
.route-retry:disabled { opacity: .5; cursor: not-allowed; }
.empty-copy { margin: 0; padding: 10px; border: 1px dashed var(--app-border); border-radius: var(--app-radius-lg); color: var(--app-text-tertiary); text-align: center; }
.route-list { display: grid; gap: 7px; }
.route-item { overflow: hidden; border: 1px solid var(--app-border); border-radius: var(--app-radius-xl); background: var(--app-bg-card); }
.route-item.incomplete { border-color: color-mix(in srgb, var(--app-warning) 28%, var(--app-border)); }
.route-item.selected { border-color: color-mix(in srgb, var(--app-brand) 62%, var(--app-border)); background: var(--app-bg-card); }
.route-item.selecting { border-color: var(--app-border); background: var(--app-bg-card); }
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
@keyframes skeleton-shimmer { 0% { background-position: 100% 0; } 100% { background-position: -100% 0; } }
.route-summary-copy { display: grid; min-width: 0; gap: 3px; }
.route-order { overflow-wrap: anywhere; font-size: 12px; font-weight: 650; line-height: 1.45; }
.selected-status { width: fit-content; padding: 1px 6px; border-radius: var(--app-radius-pill); background: var(--app-brand); color: var(--app-text-inverse); font-size: 9px; font-weight: 700; }
.selected-status.pending { background: var(--app-brand-soft); color: var(--app-brand-deep); }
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
.choose-route:disabled { opacity: .58; cursor: not-allowed; }
.route-item.selected .choose-route:disabled { border-color: var(--app-brand); background: var(--app-brand); color: var(--app-text-inverse); opacity: 1; }
.route-item.selecting .choose-route:disabled { border-color: color-mix(in srgb, var(--app-brand) 35%, var(--app-border)); background: var(--app-brand-soft); color: var(--app-brand-deep); }
.route-details { padding: 0 10px 10px; border-top: 1px solid var(--app-border-subtle); background: color-mix(in srgb, var(--app-bg-content) 70%, transparent); }
.detail-block { padding-top: 10px; }
.detail-heading { padding-bottom: 6px; }
.detail-heading h5 { font-size: 11px; }
.leg-list, .note-list { margin: 0; padding: 0; list-style: none; }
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
.status-error, .status-rate_limited, .status-timeout, .status-auth, .status-unavailable { background: color-mix(in srgb, var(--app-warning) 13%, var(--app-bg-card)); color: var(--app-warning); }
.status-auth { background: color-mix(in srgb, var(--app-error) 10%, var(--app-bg-card)); color: var(--app-error); }
.leg-carrier { margin-top: 3px; color: var(--app-text-secondary); font-size: 10.5px; }
.leg-schedule { display: flex; gap: 4px 8px; margin-top: 4px; flex-wrap: wrap; color: var(--app-text-tertiary); font-size: 10px; }
.leg-schedule strong { color: var(--app-text-secondary); font: 600 10.5px/1.5 var(--app-font-mono); font-variant-numeric: tabular-nums; }
.leg-message { margin: 5px 0 0; padding: 5px 7px; border-radius: var(--app-radius-lg); background: color-mix(in srgb, var(--app-warning) 7%, transparent); color: var(--app-text-secondary); font-size: 10px; line-height: 1.45; }
.pending-message { background: color-mix(in srgb, var(--app-brand-soft) 40%, transparent); color: var(--app-brand-deep); }
.leg-message.user-note { background: var(--app-demo-soft); color: var(--app-demo); }
.leg-actions { display: grid; min-width: 64px; justify-items: end; gap: 5px; }
.item-price { font-size: 14px; font-variant-numeric: tabular-nums; white-space: nowrap; }
.no-link { color: var(--app-text-tertiary); font-size: 9px; white-space: nowrap; }
.reference-footer { margin-top: 14px; padding: 9px 10px; border-radius: var(--app-radius-lg); background: var(--app-bg-hover); color: var(--app-text-tertiary); font-size: 9.5px; line-height: 1.5; }
.reference-footer p { margin: 0; }
.reference-footer p + p { margin-top: 2px; }
.route-rate-alert { margin: 0 0 10px; padding: 7px 9px; border: 1px solid color-mix(in srgb, var(--app-warning) 30%, var(--app-border)); border-radius: var(--app-radius-lg); background: color-mix(in srgb, var(--app-warning) 9%, var(--app-bg-card)); color: var(--app-text-secondary); font-size: 10.5px; line-height: 1.5; }
.fetched-at { display: flex; gap: 6px; margin-top: 4px; color: var(--app-text-secondary); }
.fetched-at time { font-variant-numeric: tabular-nums; }
@media (max-width: 520px) {
  .route-compare { padding-right: 9px; padding-left: 9px; }
  .trip-summary { align-items: start; }
  .route-toggle { grid-template-columns: 25px minmax(0, 1fr) 15px; }
  .route-cost { grid-column: 2; grid-row: 2; justify-items: start; text-align: left; }
  .route-cost small { display: none; }
  .chevron { grid-column: 3; grid-row: 1 / span 2; }
  .leg-row { gap: 7px; }
}
</style>
