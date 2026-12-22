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
    const detail = item.type || item.notes
    stops.push({
      index: stops.length + 1,
      name: String(item.name || item.title || ''),
      lat,
      lng,
      detail: detail ? String(detail) : undefined,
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
      const city = typeof stay.city === 'string' ? stay.city.trim() : ''
      const checkin = typeof stay.checkin === 'string' ? stay.checkin.trim() : ''
      const checkout = typeof stay.checkout === 'string' ? stay.checkout.trim() : ''
      const staySummary = city && checkin && checkout
        ? `${city} · ${checkin} 至 ${checkout}`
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
        hotels.push({
          name,
          link,
          area: area || city,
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
          summary: staySummary || undefined,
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
      .filter((row): row is Record<string, unknown> => row !== null) as HotelRow[]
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
      .filter((row): row is Record<string, unknown> => row !== null) as FlightRow[]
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
        })
      }
    }
    return flights
  }
  return tianyiFlightRows(artifact)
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
  return flights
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
      const key = `${name}\u0000${link}`
      if (seen.has(key)) continue
      seen.add(key)
      hotels.push(hotel)
    }
  }
  return hotels
}
