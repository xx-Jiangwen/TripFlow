// @vitest-environment happy-dom

import { createApp } from 'vue'
import { afterEach, describe, expect, it, vi } from 'vitest'
import TripsPanel from './panels/TripsPanel.vue'

const mounted: Array<ReturnType<typeof createApp>> = []

function mount(component: unknown, props: Record<string, unknown>) {
  const target = document.createElement('div')
  document.body.appendChild(target)
  const app = createApp(component as never, props)
  app.mount(target)
  mounted.push(app)
  return target
}

async function flush() {
  for (let index = 0; index < 6; index += 1) await Promise.resolve()
  await new Promise((resolve) => setTimeout(resolve, 0))
  for (let index = 0; index < 4; index += 1) await Promise.resolve()
}

function reply(body?: unknown, status = 200): Promise<Response> {
  return Promise.resolve({
    ok: status >= 200 && status < 300,
    status,
    json: async () => JSON.parse(JSON.stringify(body ?? {})),
  } as Response)
}

function setValue(element: HTMLInputElement | HTMLTextAreaElement | HTMLSelectElement, value: string) {
  element.value = value
  element.dispatchEvent(new Event(element instanceof HTMLSelectElement ? 'change' : 'input', { bubbles: true }))
}

function submit(form: HTMLFormElement) {
  form.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }))
}

function button(scope: ParentNode, label: string): HTMLButtonElement | undefined {
  return Array.from(scope.querySelectorAll<HTMLButtonElement>('button'))
    .find((element) => element.textContent?.trim() === label)
}

function field<T extends HTMLElement>(scope: ParentNode, label: string): T {
  return scope.querySelector<T>(`[aria-label="${label}"]`)!
}

afterEach(() => {
  while (mounted.length) mounted.pop()!.unmount()
  document.body.innerHTML = ''
  vi.restoreAllMocks()
})

describe('trips CRUD', () => {
  it('deletes a trip from the list only after inline confirmation and refreshes without opening it', async () => {
    const now = '2026-12-17T08:00:00'
    const trips = [
      {
        trip_id: 'saved-1', title: '成都行程', destinations: ['成都'],
        start_date: '2026-12-20', end_date: '2026-12-22', notes: null,
        origin: 'saved', status: 'active', lifecycle_state: 'planning',
        version: 3, created_at: now, updated_at: now,
      },
      {
        trip_id: 'draft-1', title: '重庆草稿', destinations: ['重庆'],
        start_date: '2026-12-23', end_date: '2026-12-24', notes: null,
        origin: 'topic', status: 'draft', lifecycle_state: 'planning',
        version: 1, created_at: now, updated_at: now,
      },
    ]
    let listCalls = 0
    let deleteCalls = 0
    let releaseDelete: (() => void) | null = null
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = new URL(String(input), 'http://test')
      const method = (init?.method || 'GET').toUpperCase()
      if (method === 'GET' && url.pathname === '/api/trips') {
        listCalls += 1
        return reply(trips)
      }
      if (method === 'DELETE' && url.pathname === '/api/trips/saved-1') {
        deleteCalls += 1
        expect(url.searchParams.get('expected_version')).toBe('3')
        await new Promise<void>((resolve) => { releaseDelete = resolve })
        trips.splice(0, 1)
        return reply(undefined, 204)
      }
      throw new Error(`unexpected ${method} ${url.pathname}`)
    })
    vi.stubGlobal('fetch', fetchMock)

    const root = mount(TripsPanel, {})
    await flush()
    const deleteButtons = Array.from(root.querySelectorAll<HTMLButtonElement>('.trip-delete'))
    expect(deleteButtons).toHaveLength(2)
    expect(deleteButtons[0].getAttribute('aria-label')).toBe('删除行程 成都行程')
    expect(deleteButtons[1].getAttribute('aria-label')).toBe('删除行程 重庆草稿')

    deleteButtons[0].click()
    await flush()
    expect(root.querySelector('.trip-delete-confirmed')).toBeTruthy()
    expect(deleteCalls).toBe(0)
    expect(fetchMock.mock.calls.some(
      ([url]) => String(url) === '/api/trips/saved-1',
    )).toBe(false)
    button(root, '取消')!.click()
    await flush()
    expect(root.querySelector('.trip-delete-confirmed')).toBeNull()

    button(root, '删除')!.click()
    await flush()
    const confirm = root.querySelector<HTMLButtonElement>('.trip-delete-confirmed')!
    confirm.click()
    await Promise.resolve()
    expect(deleteCalls).toBe(1)
    expect(confirm.disabled).toBe(true)
    confirm.click()
    expect(deleteCalls).toBe(1)
    releaseDelete!()
    await flush()

    expect(listCalls).toBe(2)
    expect(root.textContent).not.toContain('成都行程')
    expect(root.textContent).toContain('重庆草稿')
    expect(root.querySelectorAll('.trip-delete')).toHaveLength(1)
  })

  it('shows a version conflict on list deletion and keeps the row for retry', async () => {
    const now = '2026-12-17T08:00:00'
    const trip = {
      trip_id: 'conflict-1', title: '版本冲突行程', destinations: ['北京'],
      start_date: '2026-12-20', end_date: '2026-12-22', notes: null,
      origin: 'saved', status: 'active', lifecycle_state: 'planning',
      version: 2, created_at: now, updated_at: now,
    }
    let listCalls = 0
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = new URL(String(input), 'http://test')
      const method = (init?.method || 'GET').toUpperCase()
      if (method === 'GET' && url.pathname === '/api/trips') {
        listCalls += 1
        return reply([trip])
      }
      if (method === 'DELETE' && url.pathname === '/api/trips/conflict-1') {
        expect(url.searchParams.get('expected_version')).toBe('2')
        return reply({
          error: { code: 'trip_version_conflict', message: '数据版本冲突' },
        }, 409)
      }
      throw new Error(`unexpected ${method} ${url.pathname}`)
    })
    vi.stubGlobal('fetch', fetchMock)

    const root = mount(TripsPanel, {})
    await flush()
    root.querySelector<HTMLButtonElement>('.trip-delete')!.click()
    await flush()
    root.querySelector<HTMLButtonElement>('.trip-delete-confirmed')!.click()
    await flush()

    expect(root.querySelector('.page-error')?.textContent).toContain('版本冲突')
    expect(root.querySelector('.page-error')?.textContent).toContain('请刷新后重试')
    expect(root.textContent).toContain('版本冲突行程')
    expect(root.querySelector<HTMLButtonElement>('.trip-delete-confirmed')?.disabled).toBe(false)
    expect(listCalls).toBe(1)
  })

  it('creates, renames and confirms deletion of a trip, refreshing detail after changes', async () => {
    const now = '2026-12-17T08:00:00'
    const trips = [{
      trip_id: 'trip-1', title: '东京行程', destinations: ['东京'],
      start_date: '2026-12-20', end_date: '2026-12-22', notes: null,
      origin: 'saved', status: 'active', lifecycle_state: 'planning',
      version: 2, created_at: now, updated_at: now,
    }]
    const details = new Map<string, Record<string, unknown>>([
      ['trip-1', { ...trips[0], days: [], items: [], document_count: 0 }],
    ])
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = new URL(String(input), 'http://test')
      const method = (init?.method || 'GET').toUpperCase()
      const body = init?.body ? JSON.parse(String(init.body)) : {}
      if (method === 'GET' && url.pathname === '/api/trips') return reply(trips)
      if (
        method === 'GET'
        && url.pathname === '/api/trips/trip-1/documents'
      ) return reply([])
      if (method === 'GET' && url.pathname.startsWith('/api/trips/')) {
        return reply(details.get(decodeURIComponent(url.pathname.split('/').pop()!)))
      }
      if (method === 'POST' && url.pathname === '/api/trips') {
        const created = {
          trip_id: 'trip-2', ...body, origin: 'saved', status: 'active',
          lifecycle_state: 'planning', version: 1, created_at: now, updated_at: now,
        }
        trips.unshift(created)
        details.set('trip-2', { ...created, days: [], items: [], document_count: 0 })
        return reply(created, 201)
      }
      if (method === 'PATCH' && url.pathname === '/api/trips/trip-2') {
        const { expected_version: _version, ...fields } = body
        const current = trips.find((trip) => trip.trip_id === 'trip-2')!
        const updated = { ...current, ...fields, version: current.version + 1 }
        trips[trips.indexOf(current)] = updated
        details.set('trip-2', { ...details.get('trip-2'), ...updated })
        return reply(updated)
      }
      if (method === 'DELETE' && url.pathname === '/api/trips/trip-2') {
        const index = trips.findIndex((trip) => trip.trip_id === 'trip-2')
        if (index >= 0) trips.splice(index, 1)
        details.delete('trip-2')
        return reply(undefined, 204)
      }
      throw new Error(`unexpected ${method} ${url.pathname}`)
    })
    vi.stubGlobal('fetch', fetchMock)

    const root = mount(TripsPanel, {})
    await flush()
    expect(root.textContent).not.toContain('只读')

    button(root, '新建行程')!.click()
    await flush()
    setValue(field<HTMLInputElement>(root, '行程标题'), '成都周末')
    setValue(field<HTMLInputElement>(root, '行程目的地'), '成都，重庆')
    setValue(field<HTMLInputElement>(root, '开始日期'), '2026-12-20')
    setValue(field<HTMLInputElement>(root, '结束日期'), '2026-12-22')
    submit(root.querySelector<HTMLFormElement>('form.editor-card')!)
    await flush()

    const createCall = fetchMock.mock.calls.find(
      ([url, init]) => String(url) === '/api/trips' && init?.method === 'POST',
    )
    expect(JSON.parse(String(createCall?.[1]?.body))).toEqual({
      title: '成都周末',
      destinations: ['成都', '重庆'],
      start_date: '2026-12-20',
      end_date: '2026-12-22',
      notes: null,
    })
    expect(root.textContent).toContain('成都周末')
    expect(fetchMock.mock.calls.some(
      ([url]) => String(url) === '/api/trips/trip-2',
    )).toBe(true)

    button(root, '编辑行程')!.click()
    await flush()
    setValue(field<HTMLInputElement>(root, '编辑行程标题'), '成都周末改名')
    submit(root.querySelector<HTMLFormElement>('form.editor-card')!)
    await flush()
    const patchCall = fetchMock.mock.calls.find(
      ([url, init]) => String(url) === '/api/trips/trip-2' && init?.method === 'PATCH',
    )
    expect(JSON.parse(String(patchCall?.[1]?.body))).toMatchObject({
      title: '成都周末改名',
      expected_version: 1,
    })
    expect(root.textContent).toContain('成都周末改名')

    button(root, '删除行程')!.click()
    await flush()
    expect(fetchMock.mock.calls.some(
      ([url, init]) => String(url) === '/api/trips/trip-2' && init?.method === 'DELETE',
    )).toBe(false)
    button(root, '确认删除')!.click()
    await flush()
    const deleteCall = fetchMock.mock.calls.find(
      ([url, init]) => String(url) === '/api/trips/trip-2?expected_version=2' && init?.method === 'DELETE',
    )
    expect(deleteCall).toBeTruthy()
    expect(root.textContent).toContain('东京行程')
  })

  it('adds, edits, moves and deletes days and items through the backend endpoints', async () => {
    const now = '2026-12-17T08:00:00'
    const trip = {
      trip_id: 'trip-1', title: '北京行程', destinations: ['北京'],
      start_date: '2026-12-19', end_date: '2026-12-20', notes: null,
      origin: 'saved', status: 'active', lifecycle_state: 'planning',
      version: 2, created_at: now, updated_at: now,
    }
    const detail = {
      ...trip,
      days: [
        {
          day_id: 'd1', trip_id: 'trip-1', day_index: 1, day_date: '2026-12-19',
          notes: null, version: 1, created_at: now, updated_at: now,
        },
        {
          day_id: 'd2', trip_id: 'trip-1', day_index: 2, day_date: '2026-12-20',
          notes: null, version: 1, created_at: now, updated_at: now,
        },
      ],
      items: [{
        item_id: 'it1', trip_id: 'trip-1', day_id: 'd1', title: '故宫',
        item_type: 'poi', start_time: '09:00:00', place_name: '故宫博物院',
        address: null, notes: null, sort_order: 0, version: 1,
        created_at: now, updated_at: now,
      }],
      document_count: 0,
    }
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = new URL(String(input), 'http://test')
      const method = (init?.method || 'GET').toUpperCase()
      const body = init?.body ? JSON.parse(String(init.body)) : {}
      const path = url.pathname

      if (method === 'GET' && path === '/api/trips') return reply([trip])
      if (method === 'GET' && path === '/api/trips/trip-1') return reply(detail)
      if (method === 'GET' && path === '/api/trips/trip-1/documents') return reply([])

      if (method === 'POST' && path === '/api/trips/trip-1/days') {
        const day = {
          day_id: 'd3', trip_id: 'trip-1', day_index: 3,
          day_date: body.day_date, notes: body.notes, version: 1,
          created_at: now, updated_at: now,
        }
        detail.days.push(day)
        return reply(day, 201)
      }
      if (method === 'PATCH' && path === '/api/trips/trip-1/days/d1') {
        const day = detail.days.find((entry) => entry.day_id === 'd1')!
        day.day_date = body.day_date
        day.notes = body.notes
        day.version += 1
        return reply(day)
      }
      if (method === 'DELETE' && path === '/api/trips/trip-1/days/d3') {
        const index = detail.days.findIndex((entry) => entry.day_id === 'd3')
        if (index >= 0) detail.days.splice(index, 1)
        return reply(undefined, 204)
      }
      if (method === 'POST' && path === '/api/trips/trip-1/days/d1/items') {
        const item = {
          item_id: 'it2', trip_id: 'trip-1', day_id: 'd1', ...body,
          sort_order: 1, version: 1, created_at: now, updated_at: now,
        }
        detail.items.push(item)
        return reply(item, 201)
      }
      if (method === 'PATCH' && path === '/api/trips/trip-1/items/it1') {
        const item = detail.items.find((entry) => entry.item_id === 'it1')!
        Object.assign(item, body)
        delete (item as Record<string, unknown>).expected_version
        item.version += 1
        return reply(item)
      }
      if (method === 'POST' && path === '/api/trips/trip-1/items/it1/move') {
        const item = detail.items.find((entry) => entry.item_id === 'it1')!
        item.day_id = body.target_day_id
        item.version += 1
        return reply(item)
      }
      if (method === 'DELETE' && path === '/api/trips/trip-1/items/it1') {
        const index = detail.items.findIndex((entry) => entry.item_id === 'it1')
        if (index >= 0) detail.items.splice(index, 1)
        return reply(undefined, 204)
      }
      throw new Error(`unexpected ${method} ${path}`)
    })
    vi.stubGlobal('fetch', fetchMock)

    const root = mount(TripsPanel, {})
    await flush()
    root.querySelector<HTMLButtonElement>('.trip-card')!.click()
    await flush()

    // Add a day.
    button(root, '添加一天')!.click()
    await flush()
    setValue(field<HTMLInputElement>(root, '新日期'), '2026-12-21')
    setValue(field<HTMLInputElement>(root, '日期备注'), '机动日')
    submit(root.querySelector<HTMLFormElement>('form.editor-card')!)
    await flush()
    let call = fetchMock.mock.calls.find(
      ([url, init]) => String(url) === '/api/trips/trip-1/days' && init?.method === 'POST',
    )
    expect(JSON.parse(String(call?.[1]?.body))).toEqual({
      day_date: '2026-12-21',
      notes: '机动日',
    })
    expect(root.textContent).toContain('2026-12-21')

    // Edit the first day.
    const firstDay = Array.from(root.querySelectorAll<HTMLElement>('.day-card'))
      .find((element) => element.textContent?.includes('DAY 1'))!
    button(firstDay, '编辑')!.click()
    await flush()
    setValue(field<HTMLInputElement>(root, '编辑日期'), '2026-12-18')
    setValue(field<HTMLInputElement>(root, '编辑日期备注'), '改期')
    submit(firstDay.querySelector<HTMLFormElement>('form.inline-form')!)
    await flush()
    call = fetchMock.mock.calls.find(
      ([url, init]) => String(url) === '/api/trips/trip-1/days/d1' && init?.method === 'PATCH',
    )
    expect(JSON.parse(String(call?.[1]?.body))).toEqual({
      day_date: '2026-12-18',
      notes: '改期',
      expected_version: 1,
    })

    // Add an item to day 1.
    let dayOne = Array.from(root.querySelectorAll<HTMLElement>('.day-card'))
      .find((element) => element.textContent?.includes('DAY 1'))!
    button(dayOne, '添加项目')!.click()
    await flush()
    setValue(field<HTMLInputElement>(root, '新项目名称'), '午餐')
    setValue(field<HTMLSelectElement>(root, '新项目类型'), 'meal')
    setValue(field<HTMLInputElement>(root, '新项目开始时间'), '12:00')
    setValue(field<HTMLInputElement>(root, '新项目地点'), '王府井')
    submit(dayOne.querySelector<HTMLFormElement>('form.item-editor')!)
    await flush()
    call = fetchMock.mock.calls.find(
      ([url, init]) => String(url) === '/api/trips/trip-1/days/d1/items' && init?.method === 'POST',
    )
    expect(JSON.parse(String(call?.[1]?.body))).toEqual({
      title: '午餐',
      item_type: 'meal',
      start_time: '12:00',
      place_name: '王府井',
      address: null,
      notes: null,
    })

    // Edit the existing item.
    dayOne = Array.from(root.querySelectorAll<HTMLElement>('.day-card'))
      .find((element) => element.textContent?.includes('DAY 1'))!
    let itemRow = Array.from(dayOne.querySelectorAll<HTMLElement>('li'))
      .find((element) => element.textContent?.includes('故宫'))!
    button(itemRow, '编辑')!.click()
    await flush()
    setValue(field<HTMLInputElement>(root, '项目名称'), '故宫博物院')
    submit(itemRow.querySelector<HTMLFormElement>('form.item-editor')!)
    await flush()
    call = fetchMock.mock.calls.find(
      ([url, init]) => String(url) === '/api/trips/trip-1/items/it1' && init?.method === 'PATCH',
    )
    expect(JSON.parse(String(call?.[1]?.body))).toMatchObject({
      title: '故宫博物院',
      expected_version: 1,
    })

    // Move the item to day 2.
    dayOne = Array.from(root.querySelectorAll<HTMLElement>('.day-card'))
      .find((element) => element.textContent?.includes('DAY 1'))!
    itemRow = Array.from(dayOne.querySelectorAll<HTMLElement>('li'))
      .find((element) => element.textContent?.includes('故宫博物院'))!
    button(itemRow, '移动')!.click()
    await flush()
    setValue(field<HTMLSelectElement>(itemRow, '目标日期'), 'd2')
    submit(itemRow.querySelector<HTMLFormElement>('form.move-row')!)
    await flush()
    call = fetchMock.mock.calls.find(
      ([url, init]) => String(url) === '/api/trips/trip-1/items/it1/move' && init?.method === 'POST',
    )
    expect(JSON.parse(String(call?.[1]?.body))).toEqual({ target_day_id: 'd2' })

    // Delete the item (version 3 after edit + move).
    const dayTwo = Array.from(root.querySelectorAll<HTMLElement>('.day-card'))
      .find((element) => element.textContent?.includes('DAY 2'))!
    itemRow = Array.from(dayTwo.querySelectorAll<HTMLElement>('li'))
      .find((element) => element.textContent?.includes('故宫博物院'))!
    button(itemRow, '删除')!.click()
    await flush()
    button(itemRow, '确认删除')!.click()
    await flush()
    call = fetchMock.mock.calls.find(
      ([url, init]) => String(url).includes('/api/trips/trip-1/items/it1?expected_version=') && init?.method === 'DELETE',
    )
    expect(String(call?.[0])).toBe('/api/trips/trip-1/items/it1?expected_version=3')
    expect(root.textContent).not.toContain('故宫博物院')

    // Delete the third day with confirmation.
    const thirdDay = Array.from(root.querySelectorAll<HTMLElement>('.day-card'))
      .find((element) => element.textContent?.includes('DAY 3'))!
    button(thirdDay, '删除')!.click()
    await flush()
    button(thirdDay, '确认删除')!.click()
    await flush()
    call = fetchMock.mock.calls.find(
      ([url, init]) => String(url) === '/api/trips/trip-1/days/d3?expected_version=1' && init?.method === 'DELETE',
    )
    expect(call).toBeTruthy()
    expect(root.textContent).not.toContain('DAY 3')
  })

  it('reorders timed items through the atomic endpoint and keeps each duration', async () => {
    const now = '2026-12-17T08:00:00'
    const trip = {
      trip_id: 'trip-sort', title: '老城慢游', destinations: ['北京'],
      start_date: '2026-12-20', end_date: '2026-12-20', notes: null,
      origin: 'saved', status: 'active', lifecycle_state: 'planning',
      version: 1, created_at: now, updated_at: now,
    }
    const makeItem = (
      id: string,
      title: string,
      sortOrder: number,
      startTime: string | null,
      endTime: string | null,
      durationMin: number | null,
      itemType = 'poi',
    ) => ({
      item_id: id, trip_id: 'trip-sort', day_id: 'day-1', title,
      item_type: itemType, start_time: startTime, end_time: endTime,
      duration_min: durationMin,
      place_name: null, address: null, lat: null, lng: null, notes: null,
      sort_order: sortOrder, version: 1, created_at: now, updated_at: now,
    })
    const detail = {
      ...trip,
      days: [
        {
          day_id: 'day-1', trip_id: 'trip-sort', day_index: 1,
          day_date: '2026-12-20', notes: null, version: 1,
          created_at: now, updated_at: now,
        },
        {
          day_id: 'day-2', trip_id: 'trip-sort', day_index: 2,
          day_date: '2026-12-21', notes: null, version: 1,
          created_at: now, updated_at: now,
        },
      ],
      items: [
        makeItem('a', '地铁', 0, '08:00:00', '08:30:00', 30, 'transport'),
        makeItem('b', '博物馆', 1, '10:00:00', '11:30:00', 90),
      ],
      document_count: 0,
    }
    const seconds = (value: string | null) => {
      if (!value) return null
      const [hours, minutes] = value.slice(0, 5).split(':').map(Number)
      return hours * 3600 + minutes * 60
    }
    const clock = (value: number) => (
      `${String(Math.floor(value / 3600)).padStart(2, '0')}:${String(Math.floor((value % 3600) / 60)).padStart(2, '0')}:00`
    )
    let conflict = false
    let detailReads = 0
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = new URL(String(input), 'http://test')
      const method = (init?.method || 'GET').toUpperCase()
      const path = url.pathname
      const body = init?.body ? JSON.parse(String(init.body)) : {}
      if (method === 'GET' && path === '/api/trips') return reply([trip])
      if (method === 'GET' && path === '/api/trips/trip-sort') {
        detailReads += 1
        return reply(detail)
      }
      if (method === 'GET' && path === '/api/trips/trip-sort/documents') return reply([])
      if (method === 'POST' && /\/items\/[^/]+\/reorder$/.test(path)) {
        if (conflict) {
          return reply({
            error: { code: 'conflict', message: '版本已过期', details: {} },
          }, 409)
        }
        const pathParts = path.split('/')
        const itemId = pathParts[pathParts.length - 2]
        const item = detail.items.find((entry) => entry.item_id === itemId)!
        const neighbor = detail.items.find((entry) => entry.item_id === body.neighbor_item_id)!
        expect(body.expected_version).toBe(item.version)
        expect(body.neighbor_expected_version).toBe(neighbor.version)
        const dayItems = detail.items
          .filter((entry) => entry.day_id === item.day_id)
          .sort((left, right) => left.sort_order - right.sort_order)
        const currentIndex = dayItems.indexOf(item)
        const neighborIndex = dayItems.indexOf(neighbor)
        expect(Math.abs(currentIndex - neighborIndex)).toBe(1)
        expect(body.direction).toBe(currentIndex > neighborIndex ? 'up' : 'down')
        const currentStart = seconds(item.start_time)
        const neighborStart = seconds(neighbor.start_time)
        let timesChanged = false
        if (currentStart !== null && neighborStart !== null) {
          const currentEnd = seconds(item.end_time)
          const neighborEnd = seconds(neighbor.end_time)
          const currentDelta = (neighborStart - currentStart + 86400) % 86400
          const neighborDelta = (currentStart - neighborStart + 86400) % 86400
          item.start_time = clock(neighborStart)
          neighbor.start_time = clock(currentStart)
          if (currentEnd !== null) item.end_time = clock((currentEnd + currentDelta) % 86400)
          if (neighborEnd !== null) neighbor.end_time = clock((neighborEnd + neighborDelta) % 86400)
          timesChanged = true
        }
        item.version += 1
        if (timesChanged) neighbor.version += 1
        const targetOrder = item.sort_order
        item.sort_order = neighbor.sort_order
        neighbor.sort_order = targetOrder
        // The persisted response order must not be trusted over sort_order.
        detail.items.reverse()
        return reply({
          items: [item, neighbor].sort((left, right) => left.sort_order - right.sort_order),
        })
      }
      throw new Error(`unexpected ${method} ${path}`)
    })
    vi.stubGlobal('fetch', fetchMock)

    const root = mount(TripsPanel, {})
    await flush()
    root.querySelector<HTMLButtonElement>('.trip-card')!.click()
    await flush()
    const dayOne = () => Array.from(root.querySelectorAll<HTMLElement>('.day-card'))
      .find((element) => element.textContent?.includes('DAY 1'))!
    const row = (title: string) => Array.from(dayOne().querySelectorAll<HTMLElement>('li'))
      .find((element) => element.textContent?.includes(title))!
    const titles = () => Array.from(dayOne().querySelectorAll<HTMLElement>('li strong'))
      .map((element) => element.textContent?.trim())
    const rowTimes = () => Array.from(dayOne().querySelectorAll<HTMLElement>('li time'))
      .map((element) => element.textContent?.trim())

    expect(titles()).toEqual(['地铁', '博物馆'])
    expect(rowTimes()).toEqual(['08:00–08:30', '10:00–11:30'])
    expect(row('地铁').querySelector<HTMLButtonElement>('[aria-label="上移 地铁"]')!.disabled).toBe(true)
    expect(row('博物馆').querySelector<HTMLButtonElement>('[aria-label="下移 博物馆"]')!.disabled).toBe(true)

    row('博物馆').querySelector<HTMLButtonElement>('[aria-label="上移 博物馆"]')!.click()
    await flush()
    expect(titles()).toEqual(['博物馆', '地铁'])
    expect(rowTimes()).toEqual(['08:00–09:30', '10:00–10:30'])
    expect(detailReads).toBeGreaterThanOrEqual(2)
    let reorderCall = fetchMock.mock.calls.find(
      ([url, init]) => String(url).endsWith('/items/b/reorder') && init?.method === 'POST',
    )
    expect(JSON.parse(String(reorderCall?.[1]?.body))).toEqual({
      direction: 'up',
      neighbor_item_id: 'a',
      expected_version: 1,
      neighbor_expected_version: 1,
    })
    expect(detail.items.find((entry) => entry.item_id === 'b')).toMatchObject({
      start_time: '08:00:00', end_time: '09:30:00', duration_min: 90, version: 2,
    })
    expect(detail.items.find((entry) => entry.item_id === 'a')).toMatchObject({
      start_time: '10:00:00', end_time: '10:30:00', duration_min: 30, version: 2,
    })

    row('博物馆').querySelector<HTMLButtonElement>('[aria-label="下移 博物馆"]')!.click()
    await flush()
    expect(titles()).toEqual(['地铁', '博物馆'])
    expect(rowTimes()).toEqual(['08:00–08:30', '10:00–11:30'])
    const downCalls = fetchMock.mock.calls.filter(
      ([url, init]) => String(url).endsWith('/items/b/reorder') && init?.method === 'POST',
    )
    expect(JSON.parse(String(downCalls[downCalls.length - 1]?.[1]?.body))).toEqual({
      direction: 'down',
      neighbor_item_id: 'a',
      expected_version: 2,
      neighbor_expected_version: 2,
    })
    expect(detail.items.find((entry) => entry.item_id === 'b')?.duration_min).toBe(90)
    expect(detail.items.find((entry) => entry.item_id === 'a')?.duration_min).toBe(30)

    conflict = true
    const readsBeforeConflict = detailReads
    row('地铁').querySelector<HTMLButtonElement>('[aria-label="下移 地铁"]')!.click()
    await flush()
    expect(root.textContent).toContain('数据已被更新（版本冲突），请刷新后重试')
    expect(titles()).toEqual(['地铁', '博物馆'])
    expect(detailReads).toBe(readsBeforeConflict)
    expect(fetchMock.mock.calls.some(
      ([url, init]) => String(url).includes('/items/') && init?.method === 'PATCH',
    )).toBe(false)
  })

  it('allows an untimed hotel to move across a timed item without changing time', async () => {
    const now = '2026-12-17T08:00:00'
    const trip = {
      trip_id: 'trip-untimed', title: '灵活安排', destinations: ['北京'],
      start_date: '2026-12-20', end_date: '2026-12-20', notes: null,
      origin: 'saved', status: 'active', lifecycle_state: 'planning',
      version: 1, created_at: now, updated_at: now,
    }
    const makeItem = (
      id: string,
      title: string,
      sortOrder: number,
      startTime: string | null,
      itemType = 'poi',
    ) => ({
      item_id: id, trip_id: 'trip-untimed', day_id: 'day-1', title,
      item_type: itemType, start_time: startTime, end_time: null, duration_min: null,
      place_name: null, address: null, lat: null, lng: null, notes: null,
      sort_order: sortOrder, version: 1, created_at: now, updated_at: now,
    })
    const detail = {
      ...trip,
      days: [{
        day_id: 'day-1', trip_id: 'trip-untimed', day_index: 1,
        day_date: '2026-12-20', notes: null, version: 1,
        created_at: now, updated_at: now,
      }],
      items: [
        makeItem('timed', '定时项目', 0, '10:00:00'),
        makeItem('free', '酒店入住', 1, null, 'stay'),
      ],
      document_count: 0,
    }
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = new URL(String(input), 'http://test')
      const method = (init?.method || 'GET').toUpperCase()
      const path = url.pathname
      const body = init?.body ? JSON.parse(String(init.body)) : {}
      if (method === 'GET' && path === '/api/trips') return reply([trip])
      if (method === 'GET' && path === '/api/trips/trip-untimed') return reply(detail)
      if (method === 'GET' && path === '/api/trips/trip-untimed/documents') return reply([])
      if (method === 'POST' && /\/items\/[^/]+\/reorder$/.test(path)) {
        const pathParts = path.split('/')
        const itemId = pathParts[pathParts.length - 2]
        const item = detail.items.find((entry) => entry.item_id === itemId)!
        const neighbor = detail.items.find((entry) => entry.item_id === body.neighbor_item_id)!
        expect(body.expected_version).toBe(item.version)
        expect(body.neighbor_expected_version).toBe(neighbor.version)
        const currentIndex = detail.items.findIndex((entry) => entry.item_id === item.item_id)
        const neighborIndex = detail.items.findIndex((entry) => entry.item_id === neighbor.item_id)
        expect(Math.abs(currentIndex - neighborIndex)).toBe(1)
        expect(body.direction).toBe(currentIndex > neighborIndex ? 'up' : 'down')
        const targetOrder = item.sort_order
        item.sort_order = neighbor.sort_order
        neighbor.sort_order = targetOrder
        item.version += 1
        detail.items.reverse()
        return reply({
          items: [item, neighbor].sort((left, right) => left.sort_order - right.sort_order),
        })
      }
      throw new Error(`unexpected ${method} ${path}`)
    })
    vi.stubGlobal('fetch', fetchMock)

    const root = mount(TripsPanel, {})
    await flush()
    root.querySelector<HTMLButtonElement>('.trip-card')!.click()
    await flush()
    const rows = () => Array.from(root.querySelectorAll<HTMLElement>('.day-card li'))
    expect(rows().map((entry) => entry.querySelector('strong')?.textContent?.trim()))
      .toEqual(['定时项目', '酒店入住'])
    expect(rows().map((entry) => entry.querySelector('time')?.textContent?.trim()))
      .toEqual(['10:00', '—'])
    expect(rows()[0].querySelector<HTMLButtonElement>('[aria-label="下移 定时项目"]')!.disabled).toBe(false)
    expect(rows()[1].querySelector<HTMLButtonElement>('[aria-label="上移 酒店入住"]')!.disabled).toBe(false)

    rows()[1].querySelector<HTMLButtonElement>('[aria-label="上移 酒店入住"]')!.click()
    await flush()
    expect(rows().map((entry) => entry.querySelector('strong')?.textContent?.trim()))
      .toEqual(['酒店入住', '定时项目'])
    expect(rows().map((entry) => entry.querySelector('time')?.textContent?.trim()))
      .toEqual(['—', '10:00'])
    expect(fetchMock.mock.calls.some(
      ([url, init]) => String(url).endsWith('/reorder') && init?.method === 'POST',
    )).toBe(true)
    expect(detail.items.find((entry) => entry.item_id === 'free')).toMatchObject({
      sort_order: 0, start_time: null, end_time: null, duration_min: null, version: 2,
    })
    expect(detail.items.find((entry) => entry.item_id === 'timed')).toMatchObject({
      sort_order: 1, start_time: '10:00:00', end_time: null, duration_min: null, version: 1,
    })

    rows()[0].querySelector<HTMLButtonElement>('[aria-label="下移 酒店入住"]')!.click()
    await flush()
    expect(rows().map((entry) => entry.querySelector('strong')?.textContent?.trim()))
      .toEqual(['定时项目', '酒店入住'])
    expect(detail.items.find((entry) => entry.item_id === 'free')).toMatchObject({
      sort_order: 1, start_time: null, version: 3,
    })
  })

  it('hides order and move actions for fixed flights and blocks crossing them', async () => {
    const now = '2026-12-17T08:00:00'
    const trip = {
      trip_id: 'trip-fixed', title: '固定航班', destinations: ['北京'],
      start_date: '2026-12-20', end_date: '2026-12-21', notes: null,
      origin: 'saved', status: 'active', lifecycle_state: 'planning',
      version: 1, created_at: now, updated_at: now,
    }
    const makeItem = (
      id: string,
      title: string,
      sortOrder: number,
      startTime: string | null,
      itemType: string,
      notes: string | null = null,
    ) => ({
      item_id: id, trip_id: 'trip-fixed', day_id: 'day-1', title,
      item_type: itemType, start_time: startTime, end_time: null, duration_min: null,
      place_name: null, address: null, lat: null, lng: null, notes,
      sort_order: sortOrder, version: 1, created_at: now, updated_at: now,
    })
    const detail = {
      ...trip,
      days: [
        {
          day_id: 'day-1', trip_id: 'trip-fixed', day_index: 1,
          day_date: '2026-12-20', notes: null, version: 1,
          created_at: now, updated_at: now,
        },
        {
          day_id: 'day-2', trip_id: 'trip-fixed', day_index: 2,
          day_date: '2026-12-21', notes: null, version: 1,
          created_at: now, updated_at: now,
        },
      ],
      items: [
        makeItem('early', '早项', 0, '08:00:00', 'poi'),
        makeItem('flight', '东航 MU6644', 1, '11:50:00', 'transport', 'confirmed:flight'),
        makeItem('hotel', '酒店入住', 2, null, 'stay'),
        makeItem(
          'lookalike', '伪航班', 3, '20:00:00', 'transport', 'notconfirmed:flight',
        ),
      ],
      document_count: 0,
    }
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = new URL(String(input), 'http://test')
      const method = (init?.method || 'GET').toUpperCase()
      if (method === 'GET' && url.pathname === '/api/trips') return reply([trip])
      if (method === 'GET' && url.pathname === '/api/trips/trip-fixed') return reply(detail)
      if (method === 'GET' && url.pathname === '/api/trips/trip-fixed/documents') return reply([])
      throw new Error(`unexpected ${method} ${url.pathname}`)
    })
    vi.stubGlobal('fetch', fetchMock)

    const root = mount(TripsPanel, {})
    await flush()
    root.querySelector<HTMLButtonElement>('.trip-card')!.click()
    await flush()
    const row = (title: string) => Array.from(root.querySelectorAll<HTMLElement>('.day-card li'))
      .find((entry) => entry.textContent?.includes(title))!

    const fixed = row('东航 MU6644')
    expect(fixed.querySelector('[aria-label="上移 东航 MU6644"]')).toBeNull()
    expect(fixed.querySelector('[aria-label="下移 东航 MU6644"]')).toBeNull()
    expect(Array.from(fixed.querySelectorAll('button')).some((entry) => entry.textContent?.trim() === '移动')).toBe(false)
    expect(Array.from(fixed.querySelectorAll('button')).map((entry) => entry.textContent?.trim()))
      .toEqual(expect.arrayContaining(['编辑', '删除']))

    expect(row('早项').querySelector<HTMLButtonElement>('[aria-label="下移 早项"]')!.disabled).toBe(true)
    expect(row('酒店入住').querySelector<HTMLButtonElement>('[aria-label="上移 酒店入住"]')!.disabled).toBe(true)
    const lookalike = row('伪航班')
    expect(lookalike.querySelector<HTMLButtonElement>('[aria-label="上移 伪航班"]')!.disabled).toBe(false)
    expect(lookalike.querySelector<HTMLButtonElement>('[aria-label="下移 伪航班"]')!.disabled).toBe(true)
    expect(Array.from(lookalike.querySelectorAll('button')).some((entry) => entry.textContent?.trim() === '移动')).toBe(true)
    expect(fetchMock.mock.calls.some(
      ([url, init]) => String(url).endsWith('/reorder') || init?.method === 'POST',
    )).toBe(false)
  })
})
