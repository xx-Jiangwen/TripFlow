// @vitest-environment happy-dom

import { createApp } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { Artifact } from '../types/chat'
import TripsPanel from './panels/TripsPanel.vue'

const exportMocks = vi.hoisted(() => ({
  printItinerary: vi.fn(),
  copyItineraryForNotes: vi.fn(),
  downloadItineraryHtml: vi.fn(),
}))
vi.mock('../utils/itineraryExport', () => exportMocks)

const NOW = '2026-12-20T08:00:00'
const mounted: Array<ReturnType<typeof createApp>> = []

function tripDetail(includePlan = true) {
  return {
    trip_id: 'trip-1',
    title: '东京行程',
    destinations: ['东京'],
    start_date: '2026-12-20',
    end_date: '2026-12-20',
    notes: null,
    origin: 'saved',
    status: 'active',
    lifecycle_state: 'planning',
    version: 2,
    created_at: NOW,
    updated_at: NOW,
    document_count: 0,
    days: includePlan ? [{
      day_id: 'day-1', trip_id: 'trip-1', day_index: 1,
      day_date: '2026-12-20', notes: '浅草一日', version: 1,
      created_at: NOW, updated_at: NOW,
    }] : [],
    items: includePlan ? [
      {
        item_id: 'item-1', trip_id: 'trip-1', day_id: 'day-1',
        title: '浅草寺', item_type: 'poi', start_time: '09:00:00',
        end_time: '10:30:00', place_name: '浅草寺本堂', address: null,
        lat: 35.7148, lng: 139.7967, notes: '提前预约', sort_order: 0,
        version: 1, created_at: NOW, updated_at: NOW,
      },
      {
        item_id: 'item-2', trip_id: 'trip-1', day_id: 'day-1',
        title: '无坐标午餐', item_type: 'meal', start_time: '12:00:00',
        end_time: null, place_name: null, address: null, lat: null, lng: null,
        notes: null, sort_order: 1, version: 1, created_at: NOW, updated_at: NOW,
      },
    ] : [],
  }
}

function reply(body?: unknown): Promise<Response> {
  return Promise.resolve({
    ok: true,
    status: 200,
    json: async () => JSON.parse(JSON.stringify(body ?? {})),
  } as Response)
}

function mount() {
  const target = document.createElement('div')
  document.body.appendChild(target)
  const app = createApp(TripsPanel as never, {})
  app.mount(target)
  mounted.push(app)
  return target
}

async function flush() {
  for (let index = 0; index < 8; index += 1) await Promise.resolve()
  await new Promise((resolve) => setTimeout(resolve, 0))
  for (let index = 0; index < 6; index += 1) await Promise.resolve()
}

function button(scope: ParentNode, label: string): HTMLButtonElement {
  const match = Array.from(scope.querySelectorAll<HTMLButtonElement>('button'))
    .find((element) => element.textContent?.trim() === label)
  if (!match) throw new Error(`找不到按钮：${label}`)
  return match
}

function stubWorkspaceFetch(detail = tripDetail()) {
  const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
    const url = new URL(String(input), 'http://test')
    if (url.pathname === '/api/trips') {
      const list = {
        trip_id: detail.trip_id,
        title: detail.title,
        destinations: detail.destinations,
        start_date: detail.start_date,
        end_date: detail.end_date,
        notes: detail.notes,
        origin: detail.origin,
        status: detail.status,
        lifecycle_state: detail.lifecycle_state,
        version: detail.version,
        created_at: detail.created_at,
        updated_at: detail.updated_at,
      }
      return reply([list])
    }
    if (url.pathname === `/api/trips/${detail.trip_id}`) return reply(detail)
    if (url.pathname === `/api/trips/${detail.trip_id}/documents`) return reply([])
    throw new Error(`unexpected GET ${url.pathname}`)
  })
  vi.stubGlobal('fetch', fetchMock)
  return fetchMock
}

beforeEach(() => {
  exportMocks.printItinerary.mockReset()
  exportMocks.copyItineraryForNotes.mockReset()
  exportMocks.downloadItineraryHtml.mockReset()
  exportMocks.printItinerary.mockResolvedValue(undefined)
  exportMocks.copyItineraryForNotes.mockResolvedValue('plain')
  exportMocks.downloadItineraryHtml.mockResolvedValue('东京行程.html')
})

afterEach(async () => {
  await new Promise((resolve) => setTimeout(resolve, 50))
  while (mounted.length) mounted.pop()!.unmount()
  document.body.innerHTML = ''
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

describe('saved trip workspace tools', () => {
  it('renders persisted coordinates on the map and exports the saved itinerary in all formats', async () => {
    stubWorkspaceFetch()
    const root = mount()
    await flush()
    root.querySelector<HTMLButtonElement>('.trip-card')!.click()
    await flush()

    button(root, '地图').click()
    await flush()
    await new Promise((resolve) => setTimeout(resolve, 40))
    expect(root.querySelector('.saved-map')?.textContent).toContain('DAY 1 · 2026-12-20')
    expect(root.querySelector('.saved-map')?.textContent).toContain('浅草寺')
    expect(root.querySelector('.saved-map')?.textContent).toContain('另有 1 个项目没有完整且有效的坐标')

    button(root, '导出').click()
    await flush()
    button(root, '导出 PDF').click()
    await flush()
    button(root, '复制文本').click()
    await flush()
    button(root, '下载 HTML').click()
    await flush()

    expect(exportMocks.printItinerary).toHaveBeenCalledOnce()
    expect(exportMocks.copyItineraryForNotes).toHaveBeenCalledOnce()
    expect(exportMocks.downloadItineraryHtml).toHaveBeenCalledOnce()
    const artifact = exportMocks.printItinerary.mock.calls[0][0] as Artifact
    expect(artifact.title).toBe('东京行程')
    expect(artifact.data.days).toEqual([{
      date: '2026-12-20',
      theme: '浅草一日',
      items: [
        {
          name: '浅草寺',
          type: 'poi',
          time: '09:00–10:30',
          notes: '提前预约',
          description: '浅草寺本堂',
        },
        {
          name: '无坐标午餐',
          type: 'meal',
          time: '12:00',
          notes: undefined,
          description: undefined,
        },
      ],
    }])
    expect(exportMocks.copyItineraryForNotes.mock.calls[0][0]).toEqual(artifact)
    expect(exportMocks.downloadItineraryHtml.mock.calls[0][0]).toEqual(artifact)
    expect(root.textContent).toContain('已下载 东京行程.html')
  })

  it('shows an explicit empty state when the saved trip has no days', async () => {
    stubWorkspaceFetch(tripDetail(false))
    const root = mount()
    await flush()
    root.querySelector<HTMLButtonElement>('.trip-card')!.click()
    await flush()
    button(root, '地图').click()
    await flush()

    expect(root.querySelector('.saved-map')?.textContent).toContain('行程还是空的')
    expect(root.querySelector('.saved-map')?.textContent).toContain('先添加日期和带坐标的项目')
  })
})
