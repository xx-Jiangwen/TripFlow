// @vitest-environment happy-dom

import { createApp } from 'vue'
import { afterEach, describe, expect, it, vi } from 'vitest'
import App from '../App.vue'

const mounted: Array<ReturnType<typeof createApp>> = []

async function flush() {
  for (let index = 0; index < 10; index += 1) await Promise.resolve()
  await new Promise((resolve) => setTimeout(resolve, 0))
  for (let index = 0; index < 6; index += 1) await Promise.resolve()
}

function reply(body: unknown): Promise<Response> {
  return Promise.resolve({
    ok: true,
    status: 200,
    json: async () => JSON.parse(JSON.stringify(body)),
  } as Response)
}

function sseResponse(events: Array<{ event: string; data: unknown }>): Response {
  const text = events
    .map(({ event, data }) => `event: ${event}\ndata: ${JSON.stringify(data)}\n\n`)
    .join('')
  const stream = new ReadableStream<Uint8Array>({
    start(controller) {
      controller.enqueue(new TextEncoder().encode(text))
      controller.close()
    },
  })
  return {
    ok: true,
    status: 200,
    headers: new Headers({ 'Content-Type': 'text/event-stream' }),
    body: stream,
  } as unknown as Response
}

function routeArtifact() {
  const routeData = {
    request: {
      origin: '成都',
      destinations: ['北京', '上海'],
      days_total: 5,
      start_date: '2026-12-23',
      end_date: '2026-12-27',
      travelers: 1,
      rooms: 1,
      room_type: '大床房',
    },
    routes: [{
      index: 0,
      rank: 1,
      complete: true,
      order: ['北京', '上海'],
      flight_cny: 800,
      hotel_cny: 400,
      total_cny: 1200,
      partial_cny: 1200,
      legs: [],
      stays: [],
      missing: [],
    }],
  }
  return {
    id: 'card-route',
    renderer: 'route-compare',
    title: '多城市路线参考价',
    data: routeData,
    provenance: { plugin: 'route_planner' },
  }
}

function conversationDetail(extra: Record<string, unknown> = {}) {
  const artifact = routeArtifact()
  return {
    id: 'c-route',
    title: '路线讨论',
    topics: [{ id: 'topic-1', title: '路线讨论', trip_id: null }],
    locks: [],
    paused_task: null,
    messages: [
      { id: 1, role: 'user', text: '比较路线', turn_index: 1, seq: 0 },
      {
        id: 2,
        role: 'tool',
        text: '',
        summary: '',
        turn_index: 1,
        seq: 1,
        tool_steps: [{
          call_id: 'tool-1',
          tool: 'compare_routes',
          display_name: '路线比较',
          status: 'OK',
          summary: '',
          artifact,
        }],
      },
    ],
    ...extra,
  }
}

function baseFetch(
  chatBodies: Array<Record<string, unknown>>,
  detail: Record<string, unknown>,
  chatResponse: (body: Record<string, unknown>, resolve: (value: Response) => void) => Response | Promise<Response>,
  onDelete?: () => void,
) {
  return vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input)
    if (url === '/api/auth/me') return reply({ user_id: 'u1', email: 'u1@example.com' })
    if (url === '/api/plugins') return reply({ plugins: [] })
    if (url === '/api/agent/conversations') {
      return reply({
        conversations: [{
          id: 'c-route',
          title: '路线讨论',
          updated_at: '2026-12-22T08:00:00',
          topic_count: 1,
          has_pending: false,
        }],
      })
    }
    if (url === '/api/agent/conversations/c-route/pending-need-input' && init?.method === 'DELETE') {
      onDelete?.()
      return reply({ cleared: true })
    }
    if (url === '/api/agent/conversations/c-route') return reply(detail)
    if (url === '/api/agent/chat' && init?.method === 'POST') {
      const body = JSON.parse(String(init.body || '{}'))
      chatBodies.push(body)
      return await chatResponse(body, () => undefined)
    }
    throw new Error(`unexpected request ${url}`)
  })
}

async function mountApp(fetchMock: ReturnType<typeof vi.fn>) {
  vi.stubGlobal('fetch', fetchMock)
  const target = document.createElement('div')
  document.body.appendChild(target)
  const app = createApp(App as never, {})
  app.mount(target)
  mounted.push(app)
  await flush()
  target.querySelector<HTMLButtonElement>('.conversation-main')!.click()
  await flush()
  return target
}

afterEach(() => {
  while (mounted.length) mounted.pop()!.unmount()
  document.body.innerHTML = ''
  if (globalThis.localStorage) globalThis.localStorage.clear()
  vi.restoreAllMocks()
})

describe('route card actions in App', () => {
  it('sends route_choice payloads with matching local user text from the card', async () => {
    const chatBodies: Array<Record<string, unknown>> = []
    const fetchMock = baseFetch(chatBodies, conversationDetail(), () => sseResponse([
      { event: 'session', data: { session_id: 'c-route' } },
      {
        event: 'text_delta',
        data: { agent: 'main', delta: '已按你选择的路线生成逐日行程。' },
      },
      { event: 'done', data: { reason: 'completed' } },
    ]))

    const target = await mountApp(fetchMock)
    expect(target.querySelector('.party-edit')).toBeNull()
    expect(target.querySelector('.messages .artifact-card')).toBeNull()
    expect(target.querySelector('.messages .route-compare')).toBeNull()
    expect(target.querySelector('aside.artifact-panel .route-compare')).toBeTruthy()
    target.querySelector<HTMLButtonElement>('.choose-route')!.click()
    await flush()

    expect(chatBodies).toHaveLength(1)
    expect(chatBodies[0]).toEqual({
      session_id: 'c-route',
      route_choice: { artifact_id: 'card-route', route_index: 0 },
    })
    expect(target.textContent).toContain('选择方案：北京→上海，生成逐日行程')
    expect(target.textContent).toContain('已按你选择的路线生成逐日行程。')
  })

  it('confirms travelers and room type in a modal and sends the modal answer', async () => {
    const chatBodies: Array<Record<string, unknown>> = []
    const detail = conversationDetail({
      pending_need_input: {
        question: '确认同行人数和房型',
        options: [],
        slot: 'route_party',
        input_type: 'party',
        travelers: 1,
        room_type: '大床房',
        max_travelers: 9,
      },
    })
    const fetchMock = baseFetch(chatBodies, detail, () => sseResponse([
      { event: 'session', data: { session_id: 'c-route' } },
      {
        event: 'text_delta',
        data: { agent: 'host', delta: '已按 2 人双床房查询路线。' },
      },
      { event: 'done', data: { reason: 'completed' } },
    ]))

    const target = await mountApp(fetchMock)
    const dialog = document.querySelector<HTMLElement>('.party-modal')
    expect(dialog).toBeTruthy()
    expect(dialog!.getAttribute('role')).toBe('dialog')
    expect(document.querySelector('.party-value')?.textContent).toBe('1 人')
    expect(document.querySelector('.party-summary')?.textContent).toBe('同行 1 人 · 1 间大床房')

    document.querySelector<HTMLButtonElement>('button[aria-label="增加人数"]')!.click()
    await flush()
    const roomSelect = document.querySelector<HTMLSelectElement>('.room-type-select')!
    roomSelect.value = '双床房'
    roomSelect.dispatchEvent(new Event('change', { bubbles: true }))
    await flush()
    expect(document.querySelector('.party-summary')?.textContent).toBe('同行 2 人 · 1 间双床房')
    document.querySelector<HTMLButtonElement>('.party-confirm')!.click()
    await flush()

    expect(chatBodies).toHaveLength(1)
    expect(chatBodies[0]).toEqual({
      session_id: 'c-route',
      message: '同行 2 人 · 1 间双床房',
      answer_to: 'route_party',
    })
    expect(document.querySelector('.party-modal')).toBeNull()
    expect(target.textContent).toContain('同行 2 人 · 1 间双床房')
    expect(target.textContent).toContain('已按 2 人双床房查询路线。')
  })

  it('dismisses the party modal without sending a chat turn', async () => {
    const chatBodies: Array<Record<string, unknown>> = []
    let deletes = 0
    const detail = conversationDetail({
      pending_need_input: {
        question: '确认同行人数和房型',
        options: [],
        slot: 'route_party',
        input_type: 'party',
        travelers: 2,
        room_type: '双床房',
        max_travelers: 9,
      },
    })
    const fetchMock = baseFetch(chatBodies, detail, () => sseResponse([
      { event: 'done', data: { reason: 'completed' } },
    ]), () => { deletes += 1 })

    await mountApp(fetchMock)
    expect(document.querySelector('.party-summary')?.textContent).toBe('同行 2 人 · 1 间双床房')
    document.querySelector<HTMLButtonElement>('.party-cancel')!.click()
    await flush()

    expect(deletes).toBe(1)
    expect(chatBodies).toHaveLength(0)
    expect(document.querySelector('.party-modal')).toBeNull()
  })

  it('ignores route actions while a turn is busy', async () => {
    const chatBodies: Array<Record<string, unknown>> = []
    let releaseChat: ((value: Response) => void) | null = null
    const fetchMock = baseFetch(chatBodies, conversationDetail(), () => new Promise<Response>((resolve) => {
      releaseChat = resolve
    }))

    const target = await mountApp(fetchMock)
    target.querySelector<HTMLButtonElement>('.choose-route')!.click()
    await flush()
    expect(chatBodies).toHaveLength(1)
    expect(chatBodies[0]).toEqual({
      session_id: 'c-route',
      route_choice: { artifact_id: 'card-route', route_index: 0 },
    })

    target.querySelector<HTMLButtonElement>('.choose-route')!.click()
    await flush()
    expect(chatBodies).toHaveLength(1)

    const release = releaseChat as ((value: Response) => void) | null
    expect(release).not.toBeNull()
    release!(sseResponse([
      { event: 'session', data: { session_id: 'c-route' } },
      {
        event: 'text_delta',
        data: { agent: 'main', delta: '已按你选择的路线生成逐日行程。' },
      },
      { event: 'done', data: { reason: 'completed' } },
    ]))
    await flush()
    expect(chatBodies).toHaveLength(1)
    expect(target.textContent).toContain('已按你选择的路线生成逐日行程。')
  })
})
