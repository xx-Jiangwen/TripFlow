// @vitest-environment happy-dom

import { describe, expect, it } from 'vitest'
import { buildItineraryExportHtml, buildItineraryPlainText } from './itineraryExport'
import {
  documentCategoryLabel,
  safeDocumentHref,
  savedTripExportArtifact,
  savedTripMapDays,
} from './tripWorkspace'
import type { Item, TripDetail } from './tripsApi'

const NOW = '2026-12-20T08:00:00'

function item(overrides: Partial<Item>): Item {
  return {
    item_id: 'item',
    trip_id: 'trip',
    day_id: 'day-1',
    title: '行程项目',
    item_type: 'poi',
    start_time: null,
    end_time: null,
    place_name: null,
    address: null,
    lat: null,
    lng: null,
    notes: null,
    sort_order: 0,
    version: 1,
    created_at: NOW,
    updated_at: NOW,
    ...overrides,
  }
}

function savedTrip(): TripDetail {
  return {
    trip_id: 'trip',
    title: '东京五日慢游',
    destinations: ['东京'],
    start_date: '2026-12-21',
    end_date: '2026-12-22',
    notes: '少走路',
    origin: 'saved',
    status: 'active',
    lifecycle_state: 'planning',
    version: 3,
    created_at: NOW,
    updated_at: NOW,
    document_count: 2,
    days: [
      {
        day_id: 'day-2',
        trip_id: 'trip',
        day_index: 2,
        day_date: '2026-12-22',
        notes: '购物日',
        version: 1,
        created_at: NOW,
        updated_at: NOW,
      },
      {
        day_id: 'day-1',
        trip_id: 'trip',
        day_index: 1,
        day_date: '2026-12-21',
        notes: '浅草与上野',
        version: 1,
        created_at: NOW,
        updated_at: NOW,
      },
    ],
    items: [
      item({
        item_id: 'late',
        day_id: 'day-1',
        title: '秋叶原',
        sort_order: 2,
        lat: 35.6984,
        lng: 139.7731,
      }),
      item({
        item_id: 'first',
        day_id: 'day-1',
        title: '浅草寺',
        item_type: 'poi',
        sort_order: 0,
        start_time: '09:00:00',
        end_time: '10:30:00',
        place_name: '浅草寺本堂',
        address: '东京都台东区浅草',
        lat: 35.7148,
        lng: 139.7967,
        notes: '提前预约',
      }),
      item({
        item_id: 'missing',
        day_id: 'day-1',
        title: '没有坐标的午餐',
        item_type: 'meal',
        sort_order: 1,
      }),
      item({
        item_id: 'invalid',
        day_id: 'day-1',
        title: '坐标越界的项目',
        sort_order: 3,
        lat: 91,
        lng: 139.7,
      }),
      item({
        item_id: 'day-two',
        day_id: 'day-2',
        title: '银座',
        sort_order: 0,
        lat: 35.6717,
        lng: 139.765,
      }),
    ],
  }
}

describe('saved trip adapters', () => {
  it('groups persisted coordinates by day, sorts both levels, and skips invalid pairs', () => {
    const days = savedTripMapDays(savedTrip())

    expect(days.map((day) => day.dayId)).toEqual(['day-1', 'day-2'])
    expect(days[0]).toMatchObject({
      label: 'DAY 1 · 2026-12-21',
      date: '2026-12-21',
      itemCount: 4,
      missingCoordinateCount: 2,
    })
    expect(days[0].stops).toEqual([
      {
        index: 1,
        name: '浅草寺',
        lat: 35.7148,
        lng: 139.7967,
        detail: '景点 · 浅草寺本堂 · 东京都台东区浅草',
      },
      {
        index: 2,
        name: '秋叶原',
        lat: 35.6984,
        lng: 139.7731,
        detail: '景点',
      },
    ])
    expect(days[1].stops.map((stop) => stop.name)).toEqual(['银座'])
  })

  it('maps persisted days and items into the existing plain-text and HTML export formats', () => {
    const artifact = savedTripExportArtifact(savedTrip())

    expect(artifact).toMatchObject({
      id: 'saved-trip:trip',
      renderer: 'itinerary',
      title: '东京五日慢游',
      provenance: { plugin: 'saved_trip' },
    })
    const plain = buildItineraryPlainText(artifact)
    expect(plain).toContain('东京五日慢游')
    expect(plain.indexOf('第 1 天')).toBeLessThan(plain.indexOf('第 2 天'))
    expect(plain.indexOf('浅草寺')).toBeLessThan(plain.indexOf('秋叶原'))
    expect(plain).toContain('09:00–10:30 · 浅草寺 [景点]')
    expect(plain).toContain('提前预约')
    expect(plain).toContain('浅草寺本堂 · 东京都台东区浅草')
    expect(plain).toContain('购物日')
    const html = buildItineraryExportHtml(artifact)
    expect(html).toContain('<h1>东京五日慢游</h1>')
    expect(html).toContain('浅草寺')
    expect(html).toContain('第 2 天')
  })
})

describe('document helpers', () => {
  it('provides Chinese labels for backend categories', () => {
    expect(documentCategoryLabel('hotel')).toBe('住宿')
    expect(documentCategoryLabel('flight')).toBe('机票')
    expect(documentCategoryLabel('ticket')).toBe('门票')
    expect(documentCategoryLabel('transport')).toBe('交通')
    expect(documentCategoryLabel('restaurant')).toBe('餐饮')
    expect(documentCategoryLabel('other')).toBe('其他')
  })

  it('only produces http/https links and rejects executable or unsafe schemes', () => {
    expect(safeDocumentHref('https://example.test/order?id=1')).toBe(
      'https://example.test/order?id=1',
    )
    expect(safeDocumentHref('/api/trips/trip/documents/file')).toBe(
      `${window.location.origin}/api/trips/trip/documents/file`,
    )
    expect(safeDocumentHref('javascript:alert(1)')).toBeNull()
    expect(safeDocumentHref('data:text/html,<script>alert(1)</script>')).toBeNull()
    expect(safeDocumentHref('   ')).toBeNull()
  })
})
