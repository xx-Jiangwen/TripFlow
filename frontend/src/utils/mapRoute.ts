import type { Artifact, ChatItem } from '../types/chat'
import { tianyiHotelRows } from './tianyiArtifact'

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

function hotelRows(artifact: Artifact): HotelRow[] {
  const data = record(artifact.data)
  if (artifact.renderer === 'hotel-list' && Array.isArray(data?.hotels)) {
    return data.hotels
      .map(record)
      .filter((row): row is Record<string, unknown> => row !== null) as HotelRow[]
  }
  return tianyiHotelRows(artifact)
}

function artifactFromItem(item: ChatItem): Artifact | null {
  if (item.kind === 'artifact') return item.artifact
  if (item.kind === 'tool') return item.step.artifact || null
  return null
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
