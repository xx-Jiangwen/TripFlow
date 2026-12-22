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

afterEach(() => {
  while (mounted.length) mounted.pop()!.unmount()
  document.body.innerHTML = ''
  if (globalThis.localStorage) globalThis.localStorage.clear()
  vi.restoreAllMocks()
})

describe('route card actions in App', () => {
  it('sends party and route_choice payloads with matching local user text', async () => {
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
    const artifact = {
      id: 'card-route',
      renderer: 'route-compare',
      title: '多城市路线参考价',
      data: routeData,
      provenance: { plugin: 'route_planner' },
    }
    const chatBodies: Array<Record<string, unknown>> = []
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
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
      if (url === '/api/agent/conversations/c-route') {
        return reply({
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
        })
      }
      if (url === '/api/agent/chat' && init?.method === 'POST') {
        const body = JSON.parse(String(init.body || '{}'))
        chatBodies.push(body)
        const updatedRoute = {
          ...artifact,
          data: {
            ...routeData,
            request: { ...routeData.request, travelers: 2, room_type: '双床房' },
          },
        }
        return sseResponse(body.party
          ? [
              { event: 'session', data: { session_id: 'c-route' } },
              { event: 'artifact', data: updatedRoute },
              {
                event: 'text_delta',
                data: { agent: 'host', delta: '已更新为 2 人 · 1 间双床房，参考价已重新计算。' },
              },
              { event: 'done', data: { reason: 'completed' } },
            ]
          : [
              { event: 'session', data: { session_id: 'c-route' } },
              {
                event: 'text_delta',
                data: { agent: 'main', delta: '已按你选择的路线生成逐日行程。' },
              },
              { event: 'done', data: { reason: 'completed' } },
            ])
      }
      throw new Error(`unexpected request ${url}`)
    })
    vi.stubGlobal('fetch', fetchMock)

    const target = document.createElement('div')
    document.body.appendChild(target)
    const app = createApp(App as never, {})
    app.mount(target)
    mounted.push(app)
    await flush()
    target.querySelector<HTMLButtonElement>('.conversation-main')!.click()
    await flush()

    const partyButton = target.querySelector<HTMLButtonElement>('.party-edit')
    expect(partyButton).toBeTruthy()
    partyButton!.click()
    await flush()
    target.querySelector<HTMLButtonElement>('button[aria-label="增加人数"]')!.click()
    await flush()
    const twin = Array.from(target.querySelectorAll<HTMLButtonElement>('.room-type'))
      .find((button) => button.textContent?.trim() === '双床房')!
    twin.click()
    await flush()
    target.querySelector<HTMLButtonElement>('.party-apply')!.click()
    await flush()

    expect(chatBodies).toHaveLength(1)
    expect(chatBodies[0]).toEqual({
      session_id: 'c-route',
      party: { artifact_id: 'card-route', travelers: 2, room_type: '双床房' },
    })
    expect(target.textContent).toContain('改为 2 人 · 1 间双床房')
    expect(target.textContent).toContain('已更新为 2 人 · 1 间双床房，参考价已重新计算。')

    target.querySelector<HTMLButtonElement>('.choose-route')!.click()
    await flush()
    expect(chatBodies).toHaveLength(2)
    expect(chatBodies[1]).toEqual({
      session_id: 'c-route',
      route_choice: { artifact_id: 'card-route', route_index: 0 },
    })
    expect(target.textContent).toContain('选择方案：北京→上海，生成逐日行程')
  })

  it('ignores route actions while a turn is busy', async () => {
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
    const artifact = {
      id: 'card-route',
      renderer: 'route-compare',
      title: '多城市路线参考价',
      data: routeData,
      provenance: { plugin: 'route_planner' },
    }
    const chatBodies: Array<Record<string, unknown>> = []
    let releaseChat: ((value: Response) => void) | null = null
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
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
      if (url === '/api/agent/conversations/c-route') {
        return reply({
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
        })
      }
      if (url === '/api/agent/chat' && init?.method === 'POST') {
        chatBodies.push(JSON.parse(String(init.body || '{}')))
        return await new Promise<Response>((resolve) => {
          releaseChat = resolve
        })
      }
      throw new Error(`unexpected request ${url}`)
    })
    vi.stubGlobal('fetch', fetchMock)

    const target = document.createElement('div')
    document.body.appendChild(target)
    const app = createApp(App as never, {})
    app.mount(target)
    mounted.push(app)
    await flush()
    target.querySelector<HTMLButtonElement>('.conversation-main')!.click()
    await flush()

    target.querySelector<HTMLButtonElement>('.party-edit')!.click()
    await flush()
    target.querySelector<HTMLButtonElement>('button[aria-label="增加人数"]')!.click()
    await flush()
    const twin = Array.from(target.querySelectorAll<HTMLButtonElement>('.room-type'))
      .find((button) => button.textContent?.trim() === '双床房')!
    twin.click()
    await flush()
    target.querySelector<HTMLButtonElement>('.party-apply')!.click()
    await flush()
    expect(chatBodies).toHaveLength(1)
    expect(chatBodies[0]).toEqual({
      session_id: 'c-route',
      party: { artifact_id: 'card-route', travelers: 2, room_type: '双床房' },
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
        data: { agent: 'host', delta: '已更新为 2 人 · 1 间双床房，参考价已重新计算。' },
      },
      { event: 'done', data: { reason: 'completed' } },
    ]))
    await flush()
    expect(chatBodies).toHaveLength(1)
  })
})
