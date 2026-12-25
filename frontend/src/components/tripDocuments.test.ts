// @vitest-environment happy-dom

import { createApp } from 'vue'
import { afterEach, describe, expect, it, vi } from 'vitest'
import TripDocuments from './panels/TripDocuments.vue'
import type { TripDetail } from '../utils/tripsApi'

const NOW = '2026-12-20T08:00:00'
const mounted: Array<ReturnType<typeof createApp>> = []

function trip(): TripDetail {
  return {
    trip_id: 'trip-1',
    title: '东京行程',
    destinations: ['东京'],
    start_date: '2026-12-20',
    end_date: '2026-12-21',
    notes: null,
    origin: 'saved',
    status: 'active',
    lifecycle_state: 'planning',
    version: 1,
    created_at: NOW,
    updated_at: NOW,
    document_count: 2,
    days: [
      {
        day_id: 'day-1', trip_id: 'trip-1', day_index: 1,
        day_date: '2026-12-20', notes: null, version: 1,
        created_at: NOW, updated_at: NOW,
      },
      {
        day_id: 'day-2', trip_id: 'trip-1', day_index: 2,
        day_date: '2026-12-21', notes: null, version: 1,
        created_at: NOW, updated_at: NOW,
      },
    ],
    items: [{
      item_id: 'item-1', trip_id: 'trip-1', day_id: 'day-1',
      title: '浅草寺', item_type: 'poi', start_time: '09:00:00',
      end_time: null, place_name: null, address: null, lat: null, lng: null,
      notes: null, sort_order: 0, version: 1, created_at: NOW, updated_at: NOW,
    }],
  }
}

function mount() {
  const target = document.createElement('div')
  document.body.appendChild(target)
  const app = createApp(TripDocuments as never, { trip: trip() })
  app.mount(target)
  mounted.push(app)
  return target
}

async function flush() {
  for (let index = 0; index < 8; index += 1) await Promise.resolve()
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

function setValue(
  element: HTMLInputElement | HTMLTextAreaElement | HTMLSelectElement,
  value: string,
) {
  element.value = value
  element.dispatchEvent(new Event(
    element instanceof HTMLSelectElement ? 'change' : 'input',
    { bubbles: true },
  ))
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
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

describe('TripDocuments', () => {
  it('shows Chinese loading and filter-empty states while the list is fetched independently', async () => {
    let releaseInitial!: () => void
    let firstRequest = true
    const fetchMock = vi.fn(async () => {
      if (firstRequest) {
        firstRequest = false
        return new Promise<Response>((resolve) => {
          releaseInitial = () => resolve({
            ok: true,
            status: 200,
            json: async () => [],
          } as Response)
        })
      }
      return reply([])
    })
    vi.stubGlobal('fetch', fetchMock)

    const root = mount()
    expect(root.textContent).toContain('正在读取旅行资料')
    releaseInitial()
    await flush()
    expect(root.textContent).toContain('旅行资料夹还是空的')
    setValue(field<HTMLSelectElement>(root, '资料分类筛选'), 'hotel')
    await flush()
    expect(root.textContent).toContain('没有符合条件的资料')
    expect(root.textContent).toContain('可以调整分类或日期筛选')
  })

  it('loads separate lists with filters, creates linked documents, and only renders safe links', async () => {
    const documents = [
      {
        document_id: 'doc-1', trip_id: 'trip-1', day_id: 'day-1', item_id: 'item-1',
        category: 'hotel', title: '酒店确认单', event_start: '2026-12-20T14:00:00',
        event_end: '2026-12-20T15:00:00', address: '浅草一丁目',
        url: 'javascript:alert(1)', confirmation_code: null, notes: '前台取钥匙',
        version: 2, created_at: NOW, updated_at: NOW,
      },
      {
        document_id: 'doc-2', trip_id: 'trip-1', day_id: 'day-1', item_id: null,
        category: 'flight', title: '机票行程单', event_start: null, event_end: null,
        address: null, url: 'https://air.test/ticket', confirmation_code: null,
        notes: null, version: 1, created_at: NOW, updated_at: NOW,
      },
    ] as Array<Record<string, unknown>>
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = new URL(String(input), 'http://test')
      const method = (init?.method || 'GET').toUpperCase()
      const body = init?.body ? JSON.parse(String(init.body)) : {}
      if (method === 'GET' && url.pathname === '/api/trips/trip-1/documents') {
        return reply(documents.filter((document) => (
          (!url.searchParams.get('category') || document.category === url.searchParams.get('category'))
          && (!url.searchParams.get('day_id') || document.day_id === url.searchParams.get('day_id'))
        )))
      }
      if (method === 'POST' && url.pathname === '/api/trips/trip-1/documents') {
        const created = {
          document_id: 'doc-3', trip_id: 'trip-1', ...body,
          version: 1, created_at: NOW, updated_at: NOW,
        }
        documents.push(created)
        return reply(created, 201)
      }
      throw new Error(`unexpected ${method} ${url.pathname}`)
    })
    vi.stubGlobal('fetch', fetchMock)

    const root = mount()
    await flush()
    expect(root.textContent).toContain('酒店确认单')
    expect(root.textContent).toContain('机票行程单')
    const unsafeCard = Array.from(root.querySelectorAll<HTMLElement>('.document-card'))
      .find((card) => card.textContent?.includes('酒店确认单'))!
    expect(unsafeCard.querySelector('a.document-url')).toBeNull()
    expect(unsafeCard.textContent).toContain('已禁止打开')

    setValue(field<HTMLSelectElement>(root, '资料分类筛选'), 'hotel')
    setValue(field<HTMLSelectElement>(root, '资料日期筛选'), 'day-1')
    await flush()
    expect(fetchMock.mock.calls.some(([input]) => {
      const url = new URL(String(input), 'http://test')
      return url.searchParams.get('category') === 'hotel'
        && url.searchParams.get('day_id') === 'day-1'
    })).toBe(true)
    expect(root.textContent).toContain('酒店确认单')
    expect(root.textContent).not.toContain('机票行程单')

    setValue(field<HTMLSelectElement>(root, '资料分类筛选'), '')
    setValue(field<HTMLSelectElement>(root, '资料日期筛选'), '')
    await flush()
    button(root, '新建资料')!.click()
    await flush()
    const form = root.querySelector<HTMLFormElement>('form.document-editor')!
    setValue(field<HTMLInputElement>(form, '资料标题'), '机场快线车票')
    setValue(field<HTMLSelectElement>(form, '资料分类'), 'ticket')
    setValue(field<HTMLSelectElement>(form, '关联日期'), 'day-1')
    await flush()
    setValue(field<HTMLSelectElement>(form, '关联项目'), 'item-1')
    setValue(field<HTMLInputElement>(form, '资料开始时间'), '2026-12-20T09:30')
    setValue(field<HTMLInputElement>(form, '资料结束时间'), '2026-12-20T10:15')
    setValue(field<HTMLInputElement>(form, '资料地址'), '羽田机场')
    setValue(field<HTMLInputElement>(form, '资料链接'), 'https://rail.test/ticket/1')
    setValue(field<HTMLInputElement>(form, '资料确认号'), 'ABC123')
    setValue(field<HTMLTextAreaElement>(form, '资料备注'), '出发前取票')
    submit(form)
    await flush()

    const createCall = fetchMock.mock.calls.find(
      ([input, init]) => String(input) === '/api/trips/trip-1/documents'
        && init?.method === 'POST',
    )
    expect(JSON.parse(String(createCall?.[1]?.body))).toEqual({
      title: '机场快线车票',
      category: 'ticket',
      day_id: 'day-1',
      item_id: 'item-1',
      event_start: '2026-12-20T09:30:00',
      event_end: '2026-12-20T10:15:00',
      address: '羽田机场',
      url: 'https://rail.test/ticket/1',
      confirmation_code: 'ABC123',
      notes: '出发前取票',
    })
    expect(root.textContent).toContain('机场快线车票')
    const createdCard = Array.from(root.querySelectorAll<HTMLElement>('.document-card'))
      .find((card) => card.textContent?.includes('机场快线车票'))!
    const link = createdCard.querySelector<HTMLAnchorElement>('a.document-url')!
    expect(link.href).toBe('https://rail.test/ticket/1')
    expect(link.getAttribute('target')).toBe('_blank')
    expect(link.getAttribute('rel')).toBe('noopener noreferrer')
  })

  it('preserves a masked confirmation code on edit unless the user explicitly clears it, then deletes with version', async () => {
    const stored: Record<string, unknown> & {
      version: number
      confirmation_code: string | null
      deleted?: boolean
    } = {
      document_id: 'doc-1', trip_id: 'trip-1', day_id: 'day-1', item_id: null,
      category: 'restaurant', title: '晚餐预约', event_start: null, event_end: null,
      address: null, url: null, confirmation_code: 'KEEP-ME', notes: '靠窗',
      version: 3, created_at: NOW, updated_at: NOW,
    }
    const masked = () => ({ ...stored, confirmation_code: null })
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = new URL(String(input), 'http://test')
      const method = (init?.method || 'GET').toUpperCase()
      const body = init?.body ? JSON.parse(String(init.body)) : {}
      if (method === 'GET' && url.pathname === '/api/trips/trip-1/documents') {
        return reply(stored.deleted ? [] : [masked()])
      }
      if (method === 'GET' && url.pathname === '/api/trips/trip-1/documents/doc-1') {
        return reply(stored)
      }
      if (method === 'PATCH' && url.pathname === '/api/trips/trip-1/documents/doc-1') {
        expect(body.expected_version).toBe(stored.version)
        const { expected_version: _version, ...fields } = body
        Object.assign(stored, fields)
        stored.version += 1
        return reply(stored)
      }
      if (method === 'DELETE' && url.pathname === '/api/trips/trip-1/documents/doc-1') {
        expect(url.searchParams.get('expected_version')).toBe(String(stored.version))
        stored.deleted = true
        return reply(undefined, 204)
      }
      throw new Error(`unexpected ${method} ${url.pathname}`)
    })
    vi.stubGlobal('fetch', fetchMock)

    const root = mount()
    await flush()
    root.querySelector<HTMLButtonElement>('[aria-label="编辑资料 晚餐预约"]')!.click()
    await flush()
    let form = root.querySelector<HTMLFormElement>('form.document-editor')!
    expect(field<HTMLInputElement>(form, '资料确认号').value).toBe('KEEP-ME')
    setValue(field<HTMLTextAreaElement>(form, '资料备注'), '改到吧台')
    submit(form)
    await flush()
    const patchCalls = () => fetchMock.mock.calls.filter(
      ([input, init]) => String(input).endsWith('/documents/doc-1') && init?.method === 'PATCH',
    )
    const patches = patchCalls()
    let body = JSON.parse(String(patches[0][1]?.body))
    expect(body).toMatchObject({
      title: '晚餐预约',
      notes: '改到吧台',
      expected_version: 3,
    })
    expect(body).not.toHaveProperty('confirmation_code')
    expect(stored.confirmation_code).toBe('KEEP-ME')

    root.querySelector<HTMLButtonElement>('[aria-label="编辑资料 晚餐预约"]')!.click()
    await flush()
    form = root.querySelector<HTMLFormElement>('form.document-editor')!
    expect(field<HTMLInputElement>(form, '资料确认号').value).toBe('KEEP-ME')
    setValue(field<HTMLInputElement>(form, '资料确认号'), '')
    submit(form)
    await flush()
    body = JSON.parse(String(patchCalls()[1]?.[1]?.body))
    expect(body).toMatchObject({ confirmation_code: null, expected_version: 4 })
    expect(stored.confirmation_code).toBeNull()

    root.querySelector<HTMLButtonElement>('[aria-label="删除资料 晚餐预约"]')!.click()
    await flush()
    expect(fetchMock.mock.calls.some(([, init]) => init?.method === 'DELETE')).toBe(false)
    button(root, '确认删除')!.click()
    await flush()
    expect(fetchMock.mock.calls.some(([input, init]) => (
      String(input).endsWith('/documents/doc-1?expected_version=5')
      && init?.method === 'DELETE'
    ))).toBe(true)
    expect(root.textContent).toContain('旅行资料夹还是空的')
  })

  it('keeps the editor open and explains a 409 version conflict', async () => {
    const stored = {
      document_id: 'doc-1', trip_id: 'trip-1', day_id: null, item_id: null,
      category: 'other', title: '旧资料', event_start: null, event_end: null,
      address: null, url: null, confirmation_code: null, notes: null,
      version: 7, created_at: NOW, updated_at: NOW,
    }
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = new URL(String(input), 'http://test')
      const method = (init?.method || 'GET').toUpperCase()
      if (method === 'GET' && url.pathname === '/api/trips/trip-1/documents') return reply([stored])
      if (method === 'GET' && url.pathname === '/api/trips/trip-1/documents/doc-1') return reply(stored)
      if (method === 'PATCH') {
        return reply({
          error: { code: 'conflict', message: '版本已过期', details: {} },
        }, 409)
      }
      throw new Error(`unexpected ${method} ${url.pathname}`)
    })
    vi.stubGlobal('fetch', fetchMock)

    const root = mount()
    await flush()
    root.querySelector<HTMLButtonElement>('[aria-label="编辑资料 旧资料"]')!.click()
    await flush()
    const form = root.querySelector<HTMLFormElement>('form.document-editor')!
    setValue(field<HTMLInputElement>(form, '资料标题'), '并发修改')
    submit(form)
    await flush()
    expect(root.textContent).toContain('版本冲突')
    expect(root.querySelector('form.document-editor')).toBeTruthy()
    expect(field<HTMLInputElement>(root, '资料标题').value).toBe('并发修改')
  })
})
