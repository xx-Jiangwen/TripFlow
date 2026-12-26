import { apiRequest } from '../api/client'
import type { TripOrigin } from './trips'

export interface Trip {
  trip_id: string
  title: string
  destinations: string[]
  start_date?: string | null
  end_date?: string | null
  notes?: string | null
  origin: TripOrigin
  status?: string
  lifecycle_state?: 'planning' | 'ongoing' | 'ended' | null
  version: number
  created_at: string
  updated_at: string
}

export interface Day {
  day_id: string
  trip_id: string
  day_index: number
  day_date?: string | null
  notes?: string | null
  version: number
  created_at?: string
  updated_at?: string
}

export type ItemType = 'poi' | 'transport' | 'meal' | 'stay' | 'note'
export type DocumentCategory =
  | 'hotel'
  | 'flight'
  | 'ticket'
  | 'transport'
  | 'restaurant'
  | 'other'

export interface Item {
  item_id: string
  trip_id?: string
  day_id: string
  title: string
  item_type: ItemType | string
  start_time?: string | null
  end_time?: string | null
  duration_min?: number | null
  place_name?: string | null
  address?: string | null
  lat?: number | null
  lng?: number | null
  notes?: string | null
  sort_order: number
  version: number
  created_at?: string
  updated_at?: string
}

export interface TripDetail extends Trip {
  days: Day[]
  items: Item[]
  document_count: number
}

export interface TripPayload {
  title: string
  destinations: string[]
  start_date: string | null
  end_date: string | null
  notes: string | null
}

export interface DayPayload {
  day_date: string | null
  notes: string | null
}

export interface ItemPayload {
  title: string
  item_type: ItemType
  start_time: string | null
  place_name: string | null
  address: string | null
  notes: string | null
  sort_order?: number | null
  expected_version?: number
}

export type ItemPatchPayload = Partial<ItemPayload>

export interface ItemReorderPayload {
  direction: 'up' | 'down'
  neighbor_item_id: string
  expected_version: number
  neighbor_expected_version: number
}

export interface ItemReorderResult {
  items: Item[]
}

export interface Document {
  document_id: string
  trip_id: string
  day_id: string | null
  item_id: string | null
  category: DocumentCategory
  title: string
  event_start: string | null
  event_end: string | null
  address: string | null
  url: string | null
  confirmation_code: string | null
  notes: string | null
  version: number
  created_at: string
  updated_at: string
}

export interface DocumentCreatePayload {
  title: string
  category: DocumentCategory
  day_id: string | null
  item_id: string | null
  event_start: string | null
  event_end: string | null
  address: string | null
  url: string | null
  confirmation_code: string | null
  notes: string | null
}

export type DocumentPatchPayload = Partial<DocumentCreatePayload>

export interface DocumentFilters {
  category?: DocumentCategory | ''
  day_id?: string
}

const json = (method: string, body: unknown): RequestInit => ({
  method,
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify(body),
})

const tripPath = (tripId: string): string =>
  `/api/trips/${encodeURIComponent(tripId)}`

export const tripsApi = {
  list: (): Promise<Trip[]> => apiRequest('/api/trips'),
  get: (tripId: string): Promise<TripDetail> =>
    apiRequest(tripPath(tripId)),
  create: (payload: TripPayload): Promise<Trip> =>
    apiRequest('/api/trips', json('POST', payload)),
  update: (tripId: string, payload: TripPayload, expectedVersion: number): Promise<Trip> =>
    apiRequest(tripPath(tripId), json('PATCH', {
      ...payload,
      expected_version: expectedVersion,
    })),
  remove: (tripId: string, expectedVersion: number): Promise<void> =>
    apiRequest(`${tripPath(tripId)}?expected_version=${expectedVersion}`, {
      method: 'DELETE',
    }),
  end: (tripId: string, expectedVersion: number): Promise<Trip> =>
    apiRequest(`${tripPath(tripId)}/end?expected_version=${expectedVersion}`, {
      method: 'POST',
    }),
  activate: (tripId: string, expectedVersion: number): Promise<Trip> =>
    apiRequest(`${tripPath(tripId)}/activate?expected_version=${expectedVersion}`, {
      method: 'POST',
    }),
  createDay: (tripId: string, payload: DayPayload): Promise<Day> =>
    apiRequest(`${tripPath(tripId)}/days`, json('POST', payload)),
  updateDay: (
    tripId: string,
    dayId: string,
    payload: DayPayload,
    expectedVersion: number,
  ): Promise<Day> =>
    apiRequest(`${tripPath(tripId)}/days/${encodeURIComponent(dayId)}`, json('PATCH', {
      ...payload,
      expected_version: expectedVersion,
    })),
  removeDay: (tripId: string, dayId: string, expectedVersion: number): Promise<void> =>
    apiRequest(
      `${tripPath(tripId)}/days/${encodeURIComponent(dayId)}?expected_version=${expectedVersion}`,
      { method: 'DELETE' },
    ),
  createItem: (tripId: string, dayId: string, payload: ItemPayload): Promise<Item> =>
    apiRequest(
      `${tripPath(tripId)}/days/${encodeURIComponent(dayId)}/items`,
      json('POST', payload),
    ),
  updateItem: (
    tripId: string,
    itemId: string,
    payload: ItemPatchPayload,
    expectedVersion: number,
  ): Promise<Item> =>
    apiRequest(`${tripPath(tripId)}/items/${encodeURIComponent(itemId)}`, json('PATCH', {
      ...payload,
      expected_version: expectedVersion,
    })),
  removeItem: (tripId: string, itemId: string, expectedVersion: number): Promise<void> =>
    apiRequest(
      `${tripPath(tripId)}/items/${encodeURIComponent(itemId)}?expected_version=${expectedVersion}`,
      { method: 'DELETE' },
    ),
  moveItem: (
    tripId: string,
    itemId: string,
    targetDayId: string,
    position?: number,
  ): Promise<Item> =>
    apiRequest(
      `${tripPath(tripId)}/items/${encodeURIComponent(itemId)}/move`,
      json('POST', {
        target_day_id: targetDayId,
        ...(position == null ? {} : { position }),
      }),
    ),
  reorderItem: (
    tripId: string,
    itemId: string,
    payload: ItemReorderPayload,
  ): Promise<ItemReorderResult> =>
    apiRequest(
      `${tripPath(tripId)}/items/${encodeURIComponent(itemId)}/reorder`,
      json('POST', payload),
    ),
  listDocuments: (
    tripId: string,
    filters: DocumentFilters = {},
  ): Promise<Document[]> => {
    const query = new URLSearchParams()
    if (filters.category) query.set('category', filters.category)
    if (filters.day_id) query.set('day_id', filters.day_id)
    const search = query.toString()
    const suffix = search ? `?${search}` : ''
    return apiRequest(`${tripPath(tripId)}/documents${suffix}`)
  },
  getDocument: (tripId: string, documentId: string): Promise<Document> =>
    apiRequest(
      `${tripPath(tripId)}/documents/${encodeURIComponent(documentId)}`,
    ),
  createDocument: (
    tripId: string,
    payload: DocumentCreatePayload,
  ): Promise<Document> =>
    apiRequest(`${tripPath(tripId)}/documents`, json('POST', payload)),
  updateDocument: (
    tripId: string,
    documentId: string,
    payload: DocumentPatchPayload,
    expectedVersion: number,
  ): Promise<Document> =>
    apiRequest(
      `${tripPath(tripId)}/documents/${encodeURIComponent(documentId)}`,
      json('PATCH', {
        ...payload,
        expected_version: expectedVersion,
      }),
    ),
  removeDocument: (
    tripId: string,
    documentId: string,
    expectedVersion: number,
  ): Promise<void> =>
    apiRequest(
      `${tripPath(tripId)}/documents/${encodeURIComponent(documentId)}?expected_version=${expectedVersion}`,
      { method: 'DELETE' },
    ),
}
