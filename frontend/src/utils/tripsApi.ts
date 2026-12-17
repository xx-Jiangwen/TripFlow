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

export interface Item {
  item_id: string
  trip_id?: string
  day_id: string
  title: string
  item_type: ItemType | string
  start_time?: string | null
  end_time?: string | null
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
    payload: ItemPayload,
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
}
