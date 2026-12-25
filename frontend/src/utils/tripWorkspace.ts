import type { Artifact } from '../types/chat'
import { itemTypeLabel, type MapStop } from './mapRoute'
import type {
  DocumentCategory,
  Item,
  TripDetail,
} from './tripsApi'

export const DOCUMENT_CATEGORIES: ReadonlyArray<{
  value: DocumentCategory
  label: string
}> = [
  { value: 'hotel', label: '住宿' },
  { value: 'flight', label: '机票' },
  { value: 'ticket', label: '门票' },
  { value: 'transport', label: '交通' },
  { value: 'restaurant', label: '餐饮' },
  { value: 'other', label: '其他' },
]

export function documentCategoryLabel(category: string): string {
  return DOCUMENT_CATEGORIES.find((entry) => entry.value === category)?.label || '其他'
}

export function safeDocumentHref(raw: unknown): string | null {
  if (typeof raw !== 'string' || !raw.trim()) return null
  try {
    const parsed = new URL(
      raw.trim(),
      typeof window === 'undefined' ? 'http://localhost' : window.location.origin,
    )
    return ['http:', 'https:'].includes(parsed.protocol) ? parsed.href : null
  } catch {
    return null
  }
}

export interface SavedTripMapDay {
  dayId: string
  label: string
  date?: string
  itemCount: number
  missingCoordinateCount: number
  stops: MapStop[]
}

function orderedDays(trip: TripDetail) {
  return [...trip.days].sort((left, right) => (
    left.day_index - right.day_index
    || String(left.day_date || '').localeCompare(String(right.day_date || ''))
    || left.day_id.localeCompare(right.day_id)
  ))
}

function orderedItems(trip: TripDetail, dayId: string): Item[] {
  return trip.items
    .filter((item) => item.day_id === dayId)
    .sort((left, right) => (
      (left.sort_order ?? 0) - (right.sort_order ?? 0)
      || String(left.created_at || '').localeCompare(String(right.created_at || ''))
      || left.item_id.localeCompare(right.item_id)
    ))
}

function coordinate(value: number | null | undefined, limit: number): number | null {
  return typeof value === 'number'
    && Number.isFinite(value)
    && Math.abs(value) <= limit
    ? value
    : null
}

function stopDetail(item: Item): string | undefined {
  const detail = [
    itemTypeLabel(item.item_type),
    item.place_name,
    item.address,
  ].map((part) => part?.trim()).filter(Boolean).join(' · ')
  return detail || undefined
}

/**
 * Maps the persisted TripDetail into day-scoped stops for TripMap.
 * Incomplete or out-of-range coordinates are counted and skipped.
 */
export function savedTripMapDays(trip: TripDetail): SavedTripMapDay[] {
  return orderedDays(trip).map((day) => {
    const items = orderedItems(trip, day.day_id)
    const stops: MapStop[] = []
    let missingCoordinateCount = 0
    for (const item of items) {
      const lat = coordinate(item.lat, 90)
      const lng = coordinate(item.lng, 180)
      if (lat === null || lng === null) {
        missingCoordinateCount += 1
        continue
      }
      stops.push({
        index: stops.length + 1,
        name: item.title.trim() || '行程项目',
        lat,
        lng,
        detail: stopDetail(item),
      })
    }
    return {
      dayId: day.day_id,
      label: `DAY ${day.day_index} · ${day.day_date || '日期未定'}`,
      date: day.day_date || undefined,
      itemCount: items.length,
      missingCoordinateCount,
      stops,
    }
  })
}

function savedItemTime(item: Item): string | undefined {
  const start = item.start_time?.slice(0, 5)
  const end = item.end_time?.slice(0, 5)
  if (start && end) return `${start}–${end}`
  return start || end || undefined
}

function savedItemDescription(item: Item): string | undefined {
  return [
    item.place_name?.trim(),
    item.address?.trim(),
  ].filter(Boolean).join(' · ') || undefined
}

/**
 * Adapts persisted TripDetail data to the existing itinerary export format.
 * It intentionally reads the API response rather than a conversation artifact.
 */
export function savedTripExportArtifact(trip: TripDetail): Artifact {
  return {
    id: `saved-trip:${trip.trip_id}`,
    renderer: 'itinerary',
    title: trip.title,
    provenance: { plugin: 'saved_trip' },
    data: {
      days: orderedDays(trip).map((day) => ({
        date: day.day_date || undefined,
        theme: day.notes?.trim() || undefined,
        items: orderedItems(trip, day.day_id).map((item) => ({
          name: item.title,
          type: item.item_type,
          time: savedItemTime(item),
          notes: item.notes?.trim() || undefined,
          description: savedItemDescription(item),
        })),
      })),
    },
  }
}
