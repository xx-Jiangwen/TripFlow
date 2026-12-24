import type { Artifact, ChatItem } from '../types/chat'
import { tianyiFlightRows, tianyiHotelRows } from './tianyiArtifact'

export interface MapStop {
  index: number
  name: string
  lat: number
  lng: number
  detail?: string
}

export interface ScreenPoint {
  x: number
  y: number
}

export interface ArrowPoint extends ScreenPoint {
  angle: number
}

export interface ItinerarySegment {
  city: string
  startIndex: number
  endIndex: number
  days: number
  startDate?: string
  endDate?: string
}

export interface HotelRow {
  name?: string
  area?: string
  rating?: number
  price_cny_per_night?: number
  star?: number
  link?: string
  image?: string
  summary?: string
  tags?: string[]
  city?: string
  checkin?: string
  checkout?: string
  stayKey?: string
  anchor?: string
}

export interface FlightRow {
  airline?: string
  depart?: string
  arrive?: string
  duration_min?: number
  price_cny?: number
  origin?: string
  dest?: string
  date?: string
  link?: string
  fromCity?: string
  toCity?: string
  legKey?: string
}

export interface FlightGroup {
  key: string
  label: string
  fromCity: string
  toCity: string
  date?: string
  flights: FlightRow[]
}

export interface HotelGroup {
  key: string
  city: string
  checkin?: string
  checkout?: string
  anchor?: string
  hotels: HotelRow[]
}

const ITEM_TYPE_LABELS: Record<string, string> = {
  poi: '景点',
  transport: '交通',
  meal: '餐饮',
  stay: '住宿',
  note: '备注',
}

export function itemTypeLabel(value: unknown): string {
  const raw = typeof value === 'string' ? value.trim() : ''
  if (!raw) return ''
  const mapped = ITEM_TYPE_LABELS[raw.toLowerCase()]
  if (mapped) return mapped
  return /[\u4e00-\u9fff]/.test(raw) ? raw : ''
}

function cleanText(value: unknown): string {
  return typeof value === 'string' ? value.trim() : ''
}

function normalizeCity(value: unknown): string {
  const raw = cleanText(value)
  if (!raw) return ''
  return raw.endsWith('市') ? raw.slice(0, -1).trim() : raw
}

function placeKey(value: string): string {
  return value.replace(/\s+/g, '').toUpperCase()
}

function airportBase(value: string): string {
  return value.replace(/(?:T\d+|航站楼|机场|站)$/i, '').trim()
}

function routePlaceAliases(feed: ChatItem[]): Map<string, string> {
  const aliases = new Map<string, string>()
  const add = (place: unknown, city: unknown) => {
    const target = normalizeCity(city)
    const raw = cleanText(place)
    if (!target || !raw) return
    for (const variant of [raw, airportBase(raw)]) {
      const key = placeKey(variant)
      if (key && !aliases.has(key)) aliases.set(key, target)
    }
    const cityKey = placeKey(target)
    if (cityKey && !aliases.has(cityKey)) aliases.set(cityKey, target)
  }
  for (const item of feed) {
    const artifact = artifactFromItem(item)
    if (!artifact || artifact.renderer !== 'route-compare') continue
    const data = record(artifact.data)
    const routes = Array.isArray(data?.routes) ? data.routes : []
    for (const routeValue of routes) {
      const route = record(routeValue)
      const legs = Array.isArray(route?.legs) ? route.legs : []
      for (const legValue of legs) {
        const leg = record(legValue)
        if (!leg) continue
        add(leg.origin, leg.origin)
        add(leg.dest, leg.dest)
        add(leg.dep_place, leg.origin)
        add(leg.arr_place, leg.dest)
      }
    }
  }
  return aliases
}

function resolveCity(value: unknown, aliases: Map<string, string>): string {
  const raw = cleanText(value)
  if (!raw) return ''
  for (const variant of [raw, airportBase(raw)]) {
    const hit = aliases.get(placeKey(variant))
    if (hit) return hit
  }
  return normalizeCity(raw)
}

interface RouteLegFocus {
  key: string
  origin: string
  dest: string
  date: string
}

interface RouteStayFocus {
  city: string
  checkin: string
  checkout: string
}

interface RouteFocus {
  order: string[]
  legs: RouteLegFocus[]
  stays: RouteStayFocus[]
}

function itineraryCityOrder(artifact: Artifact): string[] {
  if (artifact.renderer !== 'itinerary') return []
  const data = record(artifact.data)
  const inner = record(data?.itinerary)
  const days = Array.isArray(data?.days)
    ? data.days
    : Array.isArray(inner?.days) ? inner.days : []
  const order: string[] = []
  for (const dayValue of days) {
    const day = record(dayValue)
    const city = normalizeCity(day?.city)
    if (city && order[order.length - 1] !== city) order.push(city)
  }
  return order
}

function findRouteFocus(feed: ChatItem[]): RouteFocus | null {
  let order: string[] = []
  for (let index = feed.length - 1; index >= 0; index -= 1) {
    const artifact = artifactFromItem(feed[index])
    if (!artifact || artifact.renderer !== 'itinerary') continue
    order = itineraryCityOrder(artifact)
    break
  }
  if (order.length < 2) return null
  for (let index = feed.length - 1; index >= 0; index -= 1) {
    const artifact = artifactFromItem(feed[index])
    if (!artifact || artifact.renderer !== 'route-compare') continue
    const data = record(artifact.data)
    const routes = Array.isArray(data?.routes) ? data.routes : []
    for (const routeValue of routes) {
      const route = record(routeValue)
      const routeOrder = Array.isArray(route?.order)
        ? route.order.map((city) => normalizeCity(city)).filter(Boolean)
        : []
      if (routeOrder.join('→') !== order.join('→')) continue
      const legs: RouteLegFocus[] = []
      for (const legValue of Array.isArray(route?.legs) ? route.legs : []) {
        const leg = record(legValue)
        if (!leg) continue
        const origin = normalizeCity(leg.origin)
        const dest = normalizeCity(leg.dest)
        if (!origin || !dest) continue
        legs.push({
          key: cleanText(leg.key),
          origin,
          dest,
          date: cleanText(leg.date),
        })
      }
      const stays: RouteStayFocus[] = []
      for (const stayValue of Array.isArray(route?.stays) ? route.stays : []) {
        const stay = record(stayValue)
        if (!stay) continue
        const city = normalizeCity(stay.city)
        if (!city) continue
        stays.push({
          city,
          checkin: cleanText(stay.checkin),
          checkout: cleanText(stay.checkout),
        })
      }
      if (!legs.length && !stays.length) continue
      return { order, legs, stays }
    }
  }
  return null
}

function record(value: unknown): Record<string, unknown> | null {
  return value && typeof value === 'object' && !Array.isArray(value)
    ? value as Record<string, unknown>
    : null
}

function finiteCoordinate(value: unknown): number | null {
  if (typeof value === 'number') return Number.isFinite(value) ? value : null
  if (typeof value !== 'string' || !value.trim()) return null
  const parsed = Number(value.trim())
  return Number.isFinite(parsed) ? parsed : null
}

export function dayStops(
  days: readonly unknown[] | null | undefined,
  dayIndex: number,
): MapStop[] {
  const day = Array.isArray(days) ? record(days[dayIndex]) : null
  if (!day || !Array.isArray(day.items)) return []

  const stops: MapStop[] = []
  for (const value of day.items) {
    const item = record(value)
    if (!item) continue
    const lat = finiteCoordinate(item.lat)
    const lng = finiteCoordinate(item.lng)
    if (
      lat === null
      || lng === null
      || Math.abs(lat) > 90
      || Math.abs(lng) > 180
    ) continue
    const detail = itemTypeLabel(item.type) || cleanText(item.notes)
    stops.push({
      index: stops.length + 1,
      name: String(item.name || item.title || ''),
      lat,
      lng,
      detail: detail || undefined,
    })
  }
  return stops
}

export function itinerarySegments(
  days: readonly unknown[] | null | undefined,
): ItinerarySegment[] {
  if (!Array.isArray(days)) return []
  const segments: ItinerarySegment[] = []
  let current: ItinerarySegment | null = null
  days.forEach((value, index) => {
    const day = record(value)
    const rawCity = day?.city
    const city = typeof rawCity === 'string' ? rawCity.trim() : ''
    if (!city) {
      current = null
      return
    }
    const date = typeof day?.date === 'string' && day.date.trim()
      ? day.date.trim()
      : undefined
    if (current && current.city === city) {
      current.endIndex = index
      current.days = current.endIndex - current.startIndex + 1
      current.endDate = date
      return
    }
    current = {
      city,
      startIndex: index,
      endIndex: index,
      days: 1,
      startDate: date,
      endDate: date,
    }
    segments.push(current)
  })
  return segments
}

export function shortDate(value: unknown): string {
  if (typeof value !== 'string') return ''
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(value)
  if (!match) return ''
  const year = Number(match[1])
  const month = Number(match[2])
  const day = Number(match[3])
  const parsed = new Date(Date.UTC(year, month - 1, day))
  if (
    parsed.getUTCFullYear() !== year
    || parsed.getUTCMonth() !== month - 1
    || parsed.getUTCDate() !== day
  ) return ''
  return `${match[2]}-${match[3]}`
}

export function screenAngle(a: ScreenPoint, b: ScreenPoint): number {
  const angle = Math.atan2(b.x - a.x, a.y - b.y) * 180 / Math.PI
  return Object.is(angle, -0) ? 0 : angle
}

export function arrowPoints(
  a: ScreenPoint,
  b: ScreenPoint,
  minSpacingPx = 120,
  maxArrows = 4,
): ArrowPoint[] {
  const length = Math.hypot(b.x - a.x, b.y - a.y)
  const spacing = Number.isFinite(minSpacingPx) && minSpacingPx > 0 ? minSpacingPx : 120
  const limit = Number.isFinite(maxArrows) ? Math.max(1, Math.floor(maxArrows)) : 4
  const count = Math.min(limit, Math.max(1, Math.floor(length / spacing)))
  const angle = screenAngle(a, b)

  return Array.from({ length: count }, (_, index) => {
    const progress = (index + 1) / (count + 1)
    return {
      x: a.x + (b.x - a.x) * progress,
      y: a.y + (b.y - a.y) * progress,
      angle,
    }
  })
}

function routeCompareHotelRows(artifact: Artifact): HotelRow[] {
  if (artifact.renderer !== 'route-compare') return []
  const data = record(artifact.data)
  const routes = Array.isArray(data?.routes) ? data.routes : []
  const hotels: HotelRow[] = []
  for (const routeValue of routes) {
    const route = record(routeValue)
    const stays = Array.isArray(route?.stays) ? route.stays : []
    for (const stayValue of stays) {
      const stay = record(stayValue)
      if (!stay || !Array.isArray(stay.hotels)) continue
      const city = normalizeCity(stay.city)
      const checkin = cleanText(stay.checkin)
      const checkout = cleanText(stay.checkout)
      const stayKey = city && checkin && checkout
        ? `${city}|${checkin}|${checkout}`
        : city
      for (const rowValue of stay.hotels) {
        const row = record(rowValue)
        if (!row) continue
        const name = typeof row.name === 'string' ? row.name.trim() : ''
        const link = typeof row.url === 'string' && row.url.trim()
          ? row.url.trim()
          : typeof row.link === 'string' ? row.link.trim() : ''
        if (!name && !link) continue
        const area = typeof row.area === 'string' ? row.area.trim() : ''
        const image = [
          row.image,
          row.image_url,
          row.cover_image,
          row.coverImage,
          row.picture_url,
        ].map(cleanText).find(Boolean) || ''
        const summary = (cleanText(row.summary) || cleanText(row.recReason))
        const tags = Array.isArray(row.tags)
          ? row.tags.map(cleanText).filter(Boolean).slice(0, 4)
          : []
        hotels.push({
          name,
          link,
          area: area || city,
          city: city || undefined,
          checkin: checkin || undefined,
          checkout: checkout || undefined,
          stayKey: stayKey || undefined,
          ...(cleanText(row.anchor) || cleanText(stay.anchor)
            ? { anchor: cleanText(row.anchor) || cleanText(stay.anchor) }
            : {}),
          rating: typeof row.rating === 'number' && Number.isFinite(row.rating)
            ? row.rating
            : undefined,
          star: typeof row.star === 'number' && Number.isFinite(row.star)
            ? row.star
            : undefined,
          price_cny_per_night:
            typeof row.price_cny_per_night === 'number'
            && Number.isFinite(row.price_cny_per_night)
              ? row.price_cny_per_night
              : undefined,
          ...(image ? { image } : {}),
          ...(summary ? { summary } : {}),
          ...(tags.length ? { tags } : {}),
        })
      }
    }
  }
  return hotels
}

function hotelRows(artifact: Artifact): HotelRow[] {
  const data = record(artifact.data)
  if (artifact.renderer === 'hotel-list' && Array.isArray(data?.hotels)) {
    return data.hotels
      .map(record)
      .filter((row): row is Record<string, unknown> => row !== null)
      .map((row) => ({
        ...(row as HotelRow),
        city: normalizeCity(row.city ?? row.cityName ?? row.city_name) || undefined,
        checkin: cleanText(row.checkin ?? row.check_in) || undefined,
        checkout: cleanText(row.checkout ?? row.check_out) || undefined,
      }))
  }
  if (artifact.renderer === 'route-compare') return routeCompareHotelRows(artifact)
  return tianyiHotelRows(artifact)
}

function artifactFromItem(item: ChatItem): Artifact | null {
  if (item.kind === 'artifact') return item.artifact
  if (item.kind === 'tool') return item.step.artifact || null
  return null
}

function flightRows(artifact: Artifact): FlightRow[] {
  const data = record(artifact.data)
  if (artifact.renderer === 'flight-list' && Array.isArray(data?.flights)) {
    return data.flights
      .map(record)
      .filter((row): row is Record<string, unknown> => row !== null)
      .map((row) => ({
        ...(row as FlightRow),
        fromCity: normalizeCity(row.from_city ?? row.fromCity) || undefined,
        toCity: normalizeCity(row.to_city ?? row.toCity) || undefined,
        legKey: cleanText(row.leg_key ?? row.legKey) || undefined,
      }))
  }
  if (artifact.renderer === 'route-compare') {
    const routes = Array.isArray(data?.routes) ? data.routes : []
    const flights: FlightRow[] = []
    for (const routeValue of routes) {
      const route = record(routeValue)
      const legs = Array.isArray(route?.legs) ? route.legs : []
      for (const legValue of legs) {
        const leg = record(legValue)
        if (!leg) continue
        const status = typeof leg.status === 'string' ? leg.status.toLowerCase() : ''
        const mode = typeof leg.mode === 'string' ? leg.mode.toLowerCase() : ''
        if (status !== 'ok' || mode === 'user' || mode === 'missing') continue
        const origin = typeof leg.origin === 'string' ? leg.origin.trim() : ''
        const dest = typeof leg.dest === 'string' ? leg.dest.trim() : ''
        const depTime = typeof leg.dep_time === 'string' ? leg.dep_time.trim() : ''
        const arrTime = typeof leg.arr_time === 'string' ? leg.arr_time.trim() : ''
        const date = typeof leg.date === 'string' ? leg.date.trim() : ''
        const price = typeof leg.price_cny === 'number' && Number.isFinite(leg.price_cny)
          ? leg.price_cny
          : undefined
        const link = typeof leg.url === 'string' && leg.url.trim()
          ? leg.url.trim()
          : typeof leg.link === 'string' ? leg.link.trim() : ''
        if (!origin && !dest && !depTime && !arrTime) continue
        const carrier = typeof leg.carrier === 'string' ? leg.carrier.trim() : ''
        flights.push({
          airline: mode === 'train'
            ? `火车${carrier ? ` · ${carrier}` : ''}`
            : carrier || '航班',
          depart: depTime,
          arrive: arrTime,
          duration_min: typeof leg.duration_min === 'number'
            && Number.isFinite(leg.duration_min)
            ? leg.duration_min
            : undefined,
          price_cny: price,
          origin: typeof leg.dep_place === 'string' && leg.dep_place.trim()
            ? leg.dep_place.trim()
            : origin,
          dest: typeof leg.arr_place === 'string' && leg.arr_place.trim()
            ? leg.arr_place.trim()
            : dest,
          date,
          link: link || undefined,
          fromCity: normalizeCity(origin) || undefined,
          toCity: normalizeCity(dest) || undefined,
          legKey: cleanText(leg.key) || undefined,
        })
      }
    }
    return flights
  }
  return tianyiFlightRows(artifact)
}

function knownCities(feed: ChatItem[]): string[] {
  const cities: string[] = []
  const add = (value: unknown) => {
    const city = normalizeCity(value)
    if (city && city !== '出发地' && !cities.includes(city)) cities.push(city)
  }
  for (const item of feed) {
    const artifact = artifactFromItem(item)
    if (!artifact) continue
    if (artifact.renderer === 'route-compare') {
      const data = record(artifact.data)
      const request = record(data?.request)
      add(request?.origin)
      if (Array.isArray(request?.destinations)) request.destinations.forEach(add)
      const routes = Array.isArray(data?.routes) ? data.routes : []
      for (const routeValue of routes) {
        const route = record(routeValue)
        if (Array.isArray(route?.order)) route.order.forEach(add)
      }
    } else if (artifact.renderer === 'itinerary') {
      itineraryCityOrder(artifact).forEach(add)
    }
  }
  return cities
}

export function conversationFlights(feed: ChatItem[]): FlightRow[] {
  const flights: FlightRow[] = []
  const seen = new Set<string>()
  for (const item of feed) {
    const artifact = artifactFromItem(item)
    if (!artifact) continue
    for (const flight of flightRows(artifact)) {
      const key = [
        flight.origin, flight.dest, flight.date, flight.airline,
        flight.depart, flight.arrive, flight.price_cny,
      ].map((value) => value ?? '').join('\u0000')
      if (seen.has(key)) continue
      seen.add(key)
      flights.push(flight)
    }
  }
  const aliases = routePlaceAliases(feed)
  const resolved = flights.map((flight) => ({
    ...flight,
    fromCity: resolveCity(flight.fromCity || flight.origin, aliases) || undefined,
    toCity: resolveCity(flight.toCity || flight.dest, aliases) || undefined,
  }))
  const focus = findRouteFocus(feed)
  if (!focus || !focus.legs.length) return resolved
  const ordered: FlightRow[] = []
  const used = new Set<number>()
  for (const leg of focus.legs) {
    for (let index = 0; index < resolved.length; index += 1) {
      if (used.has(index)) continue
      const row = resolved[index]
      const from = resolveCity(row.fromCity || row.origin, aliases)
      const to = resolveCity(row.toCity || row.dest, aliases)
      if (from !== leg.origin || to !== leg.dest) continue
      if (row.date && leg.date && row.date !== leg.date) continue
      used.add(index)
      ordered.push({ ...row, fromCity: leg.origin, toCity: leg.dest })
    }
  }
  return ordered.length ? ordered : resolved
}

export function groupFlightRows(rows: readonly FlightRow[]): FlightGroup[] {
  const groups: FlightGroup[] = []
  const byKey = new Map<string, FlightGroup>()
  for (const row of rows) {
    const fromCity = normalizeCity(row.fromCity) || normalizeCity(row.origin)
    const toCity = normalizeCity(row.toCity) || normalizeCity(row.dest)
    const date = cleanText(row.date)
    const hasRoute = Boolean(fromCity && toCity)
    const key = hasRoute ? `${fromCity}→${toCity}@${date}` : `other@${date}`
    let group = byKey.get(key)
    if (!group) {
      group = {
        key,
        fromCity,
        toCity,
        date: date || undefined,
        label: hasRoute ? `${fromCity} → ${toCity}` : '航班',
        flights: [],
      }
      byKey.set(key, group)
      groups.push(group)
    }
    group.flights.push(row)
  }
  return groups
}

export function conversationHotels(feed: ChatItem[]): HotelRow[] {
  const hotels: HotelRow[] = []
  const seen = new Set<string>()

  for (const item of feed) {
    const artifact = artifactFromItem(item)
    if (!artifact) continue
    for (const hotel of hotelRows(artifact)) {
      const name = typeof hotel.name === 'string' ? hotel.name.trim() : ''
      const link = typeof hotel.link === 'string' ? hotel.link.trim() : ''
      const segment = cleanText(hotel.stayKey) || [
        normalizeCity(hotel.city),
        cleanText(hotel.checkin),
        cleanText(hotel.checkout),
      ].join('|')
      const key = `${segment}\u0000${name}\u0000${link}`
      if (seen.has(key)) continue
      seen.add(key)
      hotels.push(hotel)
    }
  }
  const cities = knownCities(feed)
  const withCity = hotels.map((hotel) => {
    const direct = normalizeCity(hotel.city)
    if (direct) return { ...hotel, city: direct }
    const haystack = `${hotel.area || ''} ${hotel.name || ''}`
    const matched = cities.find((city) => city && haystack.includes(city))
    return matched ? { ...hotel, city: matched } : hotel
  })
  const focus = findRouteFocus(feed)
  if (!focus || !focus.stays.length) return withCity
  const ordered: HotelRow[] = []
  const used = new Set<number>()
  for (const stay of focus.stays) {
    const stayKey = stay.city && stay.checkin && stay.checkout
      ? `${stay.city}|${stay.checkin}|${stay.checkout}`
      : stay.city
    for (let index = 0; index < withCity.length; index += 1) {
      if (used.has(index)) continue
      const hotel = withCity[index]
      const key = hotel.stayKey || hotel.city || ''
      const matchesStay = key === stayKey
        || (
          hotel.city === stay.city
          && (!hotel.checkin || hotel.checkin === stay.checkin)
          && (!hotel.checkout || hotel.checkout === stay.checkout)
        )
      if (!matchesStay) continue
      used.add(index)
      ordered.push({
        ...hotel,
        city: stay.city,
        checkin: hotel.checkin || stay.checkin || undefined,
        checkout: hotel.checkout || stay.checkout || undefined,
      })
    }
  }
  for (let index = 0; index < withCity.length; index += 1) {
    if (!used.has(index)) ordered.push(withCity[index])
  }
  return ordered.length ? ordered : withCity
}

export function groupHotelRows(rows: readonly HotelRow[]): HotelGroup[] {
  const groups: HotelGroup[] = []
  const byKey = new Map<string, HotelGroup>()
  for (const hotel of rows) {
    const city = normalizeCity(hotel.city)
    const checkin = cleanText(hotel.checkin)
    const checkout = cleanText(hotel.checkout)
    const key = `${city}|${checkin}|${checkout}`
    const anchor = cleanText(hotel.anchor)
    let group = byKey.get(key)
    if (!group) {
      group = {
        key,
        city,
        checkin: checkin || undefined,
        checkout: checkout || undefined,
        ...(anchor ? { anchor } : {}),
        hotels: [],
      }
      byKey.set(key, group)
      groups.push(group)
    } else if (!group.anchor && anchor) {
      group.anchor = anchor
    }
    group.hotels.push(hotel)
  }
  return groups
}
