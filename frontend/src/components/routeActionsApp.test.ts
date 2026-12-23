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
      total_cny: 800,
      partial_cny: 800,
      legs: [],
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
    expect(target.textContent).toContain('选择方案：北京→上海，生成景点分配')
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
    const roomInput = document.querySelector<HTMLInputElement>('.room-type-input')!
    roomInput.value = '双床房'
    roomInput.dispatchEvent(new Event('input', { bubbles: true }))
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

  it('shows guide sources for the selected question option in the right panel', async () => {
    const chatBodies: Array<Record<string, unknown>> = []
    const detail = conversationDetail({
      pending_need_input: {
        question: '每个城市各玩几天？',
        options: [
          '北京 5 天 · 上海 1 天 · 广州 3 天｜北京：慢逛五天；上海：一天走完；广州：三日路线',
          '北京 4 天 · 上海 2 天 · 广州 3 天｜北京：经典集中；上海：两天打卡；广州：三日路线',
        ],
        slot: 'route_days_per_city',
        input_type: 'text',
        option_sources: [
          [{
            city: '北京',
            reason: '慢逛五天',
            snapshot_date: '2026-12-01',
            notes: [{
              title: '北京五日慢游笔记',
              author: '作者甲',
              url: 'https://example.test/guide-bj',
              likes: 88,
              excerpt: '慢逛胡同与公园',
            }],
          }],
          [{
            city: '上海',
            reason: '两天打卡',
            snapshot_date: '2026-12-01',
            notes: [{
              title: '上海两日经典路线',
              author: '作者乙',
              url: 'https://example.test/guide-sh',
              likes: 42,
              excerpt: '外滩与武康路',
            }],
          }],
        ],
      },
    })
    const fetchMock = baseFetch(chatBodies, detail, () => sseResponse([
      { event: 'done', data: { reason: 'completed' } },
    ]))

    const target = await mountApp(fetchMock)
    expect(target.querySelector('.question-dock [role="radio"]')).toBeTruthy()
    const panel = target.querySelector('.option-source-panel')
    expect(panel).toBeTruthy()
    expect(panel!.textContent).toContain('北京五日慢游笔记')
    expect(panel!.textContent).toContain('慢逛五天')
    expect(panel!.textContent).not.toContain('上海两日经典路线')
    const expand = panel!.querySelector<HTMLButtonElement>('.panel-expand')!
    expect(expand.getAttribute('aria-label')).toBe('展开选项来源')
    expect(expand.getAttribute('aria-expanded')).toBe('false')
    expect(panel!.classList.contains('expanded')).toBe(false)
    expand.click()
    await flush()
    const expandedPanel = target.querySelector('.option-source-panel')!
    expect(expandedPanel.classList.contains('expanded')).toBe(true)
    const conversation = target.querySelector<HTMLElement>('.conversation-view')!
    expect(conversation.style.display).toBe('none')
    const collapse = expandedPanel.querySelector<HTMLButtonElement>('.panel-expand')!
    expect(collapse.getAttribute('aria-label')).toBe('显示对话')
    expect(collapse.getAttribute('aria-expanded')).toBe('true')
    expect(collapse.textContent).toContain('显示对话')
    collapse.click()
    await flush()
    expect(target.querySelector('.option-source-panel')!.classList.contains('expanded')).toBe(false)
    expect(conversation.style.display).not.toBe('none')

    const options = target.querySelectorAll<HTMLButtonElement>('.question-dock [role="radio"]')
    options[1].click()
    await flush()
    const updated = target.querySelector('.option-source-panel')!
    expect(updated.textContent).toContain('上海两日经典路线')
    expect(updated.textContent).toContain('两天打卡')
    expect(updated.textContent).not.toContain('北京五日慢游笔记')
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

  it('closes the pending question card from the close button', async () => {
    const chatBodies: Array<Record<string, unknown>> = []
    let deletes = 0
    const detail = conversationDetail({
      pending_need_input: {
        question: '每个城市各玩几天？',
        options: ['北京 5 天', '上海 2 天'],
        slot: 'route_days_per_city',
        input_type: 'text',
      },
    })
    const fetchMock = baseFetch(chatBodies, detail, () => sseResponse([
      { event: 'done', data: { reason: 'completed' } },
    ]), () => { deletes += 1 })

    const target = await mountApp(fetchMock)
    expect(target.querySelector('.question-dock .decision-card')).toBeTruthy()
    target.querySelector<HTMLButtonElement>('.decision-close')!.click()
    await flush()

    expect(target.querySelector('.question-dock .decision-card')).toBeNull()
    expect(deletes).toBe(1)
    expect(chatBodies).toHaveLength(0)
  })

  it('dismisses the question card with skip even while a turn is busy', async () => {
    const chatBodies: Array<Record<string, unknown>> = []
    let deletes = 0
    let releaseChat: ((value: Response) => void) | null = null
    const detail = conversationDetail({
      pending_need_input: {
        question: '每个城市各玩几天？',
        options: ['北京 5 天', '上海 2 天'],
        slot: 'route_days_per_city',
        input_type: 'text',
      },
    })
    const fetchMock = baseFetch(chatBodies, detail, () => new Promise<Response>((resolve) => {
      releaseChat = resolve
    }), () => { deletes += 1 })

    const target = await mountApp(fetchMock)
    expect(target.querySelector('.question-dock .decision-card')).toBeTruthy()
    target.querySelector<HTMLButtonElement>('.choose-route')!.click()
    await flush()
    expect(chatBodies).toHaveLength(1)

    target.querySelector<HTMLButtonElement>('.decision-skip')!.click()
    await flush()

    expect(target.querySelector('.question-dock .decision-card')).toBeNull()
    expect(deletes).toBe(1)
    expect(chatBodies).toHaveLength(1)

    const release = releaseChat as ((value: Response) => void) | null
    expect(release).not.toBeNull()
    release!(sseResponse([
      { event: 'session', data: { session_id: 'c-route' } },
      { event: 'done', data: { reason: 'completed' } },
    ]))
    await flush()
  })
  it('sends a date range answer with its pending field and renders the backend feedback', async () => {
    const chatBodies: Array<Record<string, unknown>> = []
    const detail = conversationDetail({
      pending_need_input: {
        question: '哪天出发、哪天返程？',
        options: [],
        slot: 'route_date_range',
        input_type: 'date_range',
        min: '2026-12-22',
        max: '2027-12-22',
      },
    })
    const fetchMock = baseFetch(chatBodies, detail, () => sseResponse([
      { event: 'session', data: { session_id: 'c-route' } },
      {
        event: 'need_input',
        data: {
          question: '哪天出发、哪天返程？只认出了返程日期 1月15日，还缺出发日期。',
          options: [],
          field: 'route_date_range',
          input_type: 'date_range',
          min: '2026-12-22',
          max: '2027-12-22',
        },
      },
      { event: 'done', data: { reason: 'need_input' } },
    ]))

    const target = await mountApp(fetchMock)
    const input = target.querySelector<HTMLInputElement>('.question-dock .answer-row input')!
    input.value = '2027-01-15返程'
    input.dispatchEvent(new Event('input', { bubbles: true }))
    await flush()
    target.querySelector<HTMLButtonElement>('.question-dock .decision-submit')!.click()
    await flush()

    expect(chatBodies).toHaveLength(1)
    expect(chatBodies[0]).toEqual({
      session_id: 'c-route',
      message: '2027-01-15返程',
      answer_to: 'route_date_range',
    })
    const dock = target.querySelector('.question-dock')!
    expect(dock.querySelector('.decision-question')?.textContent).toContain(
      '只认出了返程日期 1月15日，还缺出发日期',
    )
    expect(dock.querySelector<HTMLInputElement>('.answer-row input')?.value).toBe('')
  })

  it('sends a preference-card date change with its pending field and renders host feedback', async () => {
    const chatBodies: Array<Record<string, unknown>> = []
    const detail = conversationDetail({
      pending_need_input: {
        question: '这次更想怎么玩？',
        options: [
          '经典景点｜第一次去，标志性景点都想看',
          '美食优先｜吃和逛并重',
        ],
        slot: 'route_preferences',
        input_type: 'text',
      },
    })
    const fetchMock = baseFetch(chatBodies, detail, () => sseResponse([
      { event: 'session', data: { session_id: 'c-route' } },
      {
        event: 'text_delta',
        data: {
          agent: 'host',
          delta: '已把返程日期改为 2027年12月29日，行程共 9 天。',
        },
      },
      {
        event: 'need_input',
        data: {
          question: '这次更想怎么玩？',
          options: [
            '经典景点｜第一次去，标志性景点都想看',
            '美食优先｜吃和逛并重',
          ],
          field: 'route_preferences',
          input_type: 'text',
        },
      },
      { event: 'done', data: { reason: 'need_input' } },
    ]))

    const target = await mountApp(fetchMock)
    const input = target.querySelector<HTMLInputElement>(
      '.question-dock .answer-row input',
    )!
    input.value = '等等我要改成29号回来'
    input.dispatchEvent(new Event('input', { bubbles: true }))
    await flush()
    target.querySelector<HTMLButtonElement>('.question-dock .decision-submit')!.click()
    await flush()

    expect(chatBodies).toHaveLength(1)
    expect(chatBodies[0]).toEqual({
      session_id: 'c-route',
      message: '等等我要改成29号回来',
      answer_to: 'route_preferences',
    })
    expect(target.textContent).toContain('已把返程日期改为 2027年12月29日，行程共 9 天')
    const dock = target.querySelector('.question-dock')!
    expect(dock.querySelector('.decision-question')?.textContent).toContain(
      '这次更想怎么玩？',
    )
  })

  it('keeps the itinerary panel open when the hotel artifact arrives and fills the hotel tab', async () => {
    const chatBodies: Array<Record<string, unknown>> = []
    const itineraryArtifact = {
      id: 'card-trip',
      renderer: 'itinerary',
      title: '北京→上海 · 4 天行程',
      provenance: { plugin: 'trip_planner' },
      data: {
        days: [{
          city: '北京',
          date: '2026-12-23',
          theme: '老城漫步',
          items: [{ type: 'poi', name: '故宫', time: '09:00' }],
        }],
      },
    }
    const hotelArtifact = {
      id: 'card-hotels',
      renderer: 'hotel-list',
      title: '行程酒店推荐',
      provenance: { plugin: 'tianyi-travel' },
      data: {
        stays: [{
          city: '北京',
          checkin: '2026-12-23',
          checkout: '2026-12-25',
          nights: 2,
          status: 'ok',
          anchor: '故宫',
          anchor_matched: true,
          anchor_fallback: false,
          price_cny_per_night: 400,
          total_cny: 800,
          message: '',
          hotels: [{
            name: '故宫附近酒店',
            area: '东城区',
            price_cny_per_night: 400,
            link: 'https://example.test/hotel/gugong',
            anchor: '故宫',
            city: '北京',
            checkin: '2026-12-23',
            checkout: '2026-12-25',
            stayKey: '北京|2026-12-23|2026-12-25',
          }],
        }],
        hotels: [{
          name: '故宫附近酒店',
          area: '东城区',
          price_cny_per_night: 400,
          link: 'https://example.test/hotel/gugong',
          anchor: '故宫',
          city: '北京',
          checkin: '2026-12-23',
          checkout: '2026-12-25',
          stayKey: '北京|2026-12-23|2026-12-25',
        }],
      },
    }
    const fetchMock = baseFetch(chatBodies, conversationDetail(), () => sseResponse([
      { event: 'session', data: { session_id: 'c-route' } },
      { event: 'artifact', data: { ...itineraryArtifact, call_id: 'plan-1' } },
      { event: 'artifact', data: { ...hotelArtifact, call_id: 'plan-1:hotels', parent_call_id: 'plan-1' } },
      { event: 'text_delta', data: { agent: 'main', delta: '已生成行程和酒店推荐。' } },
      { event: 'done', data: { reason: 'completed' } },
    ]))

    const target = await mountApp(fetchMock)
    target.querySelector<HTMLButtonElement>('.choose-route')!.click()
    await flush()

    expect(target.querySelector('aside.artifact-panel')).toBeNull()
    expect(target.querySelector('aside.trip-detail-panel')).toBeTruthy()
    expect(target.querySelector('#trip-panel-itinerary')).toBeTruthy()
    expect(target.textContent).toContain('已生成行程和酒店推荐。')

    const hotelsTab = Array.from(target.querySelectorAll<HTMLButtonElement>('.trip-tab'))
      .find((tab) => tab.textContent?.trim() === '酒店')!
    hotelsTab.click()
    await flush()
    expect(target.querySelector('#trip-panel-hotels')).toBeTruthy()
    expect(target.querySelector('#trip-panel-hotels h2')?.textContent).toBe('1 家酒店可探索')
    expect(target.querySelector('#trip-panel-hotels')?.textContent).toContain('故宫附近酒店')
    expect(target.querySelector('.result-group-anchor')?.textContent).toBe('靠近 故宫')
  })

  it('prefers the itinerary artifact over a trailing hotel artifact when reopening a conversation', async () => {
    const chatBodies: Array<Record<string, unknown>> = []
    const itineraryArtifact = {
      id: 'card-trip',
      renderer: 'itinerary',
      title: '北京→上海 · 4 天行程',
      provenance: { plugin: 'trip_planner' },
      data: {
        days: [{
          city: '北京',
          date: '2026-12-23',
          theme: '老城漫步',
          items: [{ type: 'poi', name: '故宫', time: '09:00' }],
        }],
      },
    }
    const hotelArtifact = {
      id: 'card-hotels',
      renderer: 'hotel-list',
      title: '行程酒店推荐',
      provenance: { plugin: 'tianyi-travel' },
      data: {
        stays: [],
        hotels: [{
          name: '故宫附近酒店',
          area: '东城区',
          price_cny_per_night: 400,
          city: '北京',
          checkin: '2026-12-23',
          checkout: '2026-12-25',
          anchor: '故宫',
        }],
      },
    }
    const detail = conversationDetail({
      messages: [
        { id: 1, role: 'user', text: '比较路线', turn_index: 1, seq: 0 },
        { id: 2, role: 'assistant', text: '行程已生成。', turn_index: 1, seq: 1 },
        {
          id: 3,
          role: 'tool',
          text: '',
          summary: '',
          turn_index: 1,
          seq: 2,
          tool_steps: [
            {
              call_id: 'plan-1',
              tool: 'delegate_trip_planner',
              display_name: '行程规划',
              status: 'OK',
              summary: '已生成行程',
              artifact: itineraryArtifact,
            },
            {
              call_id: 'plan-1:hotels',
              parent_call_id: 'plan-1',
              tool: 'hotel-list',
              display_name: '酒店',
              status: 'OK',
              summary: '行程酒店推荐',
              artifact: hotelArtifact,
            },
          ],
        },
      ],
    })
    const fetchMock = baseFetch(chatBodies, detail, () => sseResponse([
      { event: 'done', data: { reason: 'completed' } },
    ]))

    const target = await mountApp(fetchMock)

    expect(target.querySelector('aside.artifact-panel')).toBeNull()
    expect(target.querySelector('aside.trip-detail-panel')).toBeTruthy()
    expect(target.querySelector('#trip-panel-itinerary')).toBeTruthy()
    const hotelsTab = Array.from(target.querySelectorAll<HTMLButtonElement>('.trip-tab'))
      .find((tab) => tab.textContent?.trim() === '酒店')!
    hotelsTab.click()
    await flush()
    expect(target.querySelector('#trip-panel-hotels')?.textContent).toContain('故宫附近酒店')
    expect(target.querySelector('.result-group-anchor')?.textContent).toBe('靠近 故宫')
  })

  it('walks through attraction confirm, hotel options, and final itinerary in the right panel', async () => {
    const chatBodies: Array<Record<string, unknown>> = []
    const draftArtifact = {
      id: 'card-draft',
      renderer: 'itinerary',
      title: '广州→上海 · 2 天行程',
      provenance: { plugin: 'trip_planner', tool: 'attraction_plan', stage: 'attraction' },
      data: {
        days: [
          {
            day_index: 1,
            city: '广州',
            date: '2026-12-23',
            theme: '广州',
            items: [{ type: 'poi', name: '广州塔', time: '09:00' }],
          },
          {
            day_index: 2,
            city: '上海',
            date: '2026-12-24',
            theme: '上海',
            items: [{ type: 'poi', name: '外滩', time: '09:00' }],
          },
        ],
      },
    }
    const hotelArtifact = {
      id: 'card-hotels',
      renderer: 'hotel-list',
      title: '选择酒店',
      provenance: {
        plugin: 'fake-hotel',
        tool: 'recommend_hotels',
        stage: 'hotel_options',
        itinerary_artifact_id: 'card-draft',
        route_artifact_id: 'card-route',
      },
      data: {
        stays: [
          {
            city: '广州',
            checkin: '2026-12-23',
            checkout: '2026-12-24',
            nights: 1,
            stayKey: '广州|2026-12-23|2026-12-24',
            status: 'ok',
            anchor: '广州塔',
            anchor_matched: true,
            anchor_fallback: false,
            message: '',
            hotels: [{ name: '广州塔酒店', area: '海珠区', price_cny_per_night: 400 }],
          },
          {
            city: '上海',
            checkin: '2026-12-24',
            checkout: '2026-12-25',
            nights: 1,
            stayKey: '上海|2026-12-24|2026-12-25',
            status: 'ok',
            anchor: '外滩',
            anchor_matched: true,
            anchor_fallback: false,
            message: '',
            hotels: [{ name: '外滩酒店', area: '黄浦区', price_cny_per_night: 500 }],
          },
        ],
        hotels: [],
        notes: ['价格供参考'],
      },
    }
    const finalArtifact = {
      id: 'card-final',
      renderer: 'itinerary',
      title: '广州→上海 · 2 天行程 · 最终版',
      provenance: {
        plugin: 'trip_planner',
        tool: 'final_itinerary',
        stage: 'final',
        itinerary_artifact_id: 'card-draft',
        hotel_artifact_id: 'card-hotels',
      },
      data: {
        days: draftArtifact.data.days,
        stage: 'final',
        hotels: [
          {
            name: '广州塔酒店',
            city: '广州',
            checkin: '2026-12-23',
            checkout: '2026-12-24',
            price_cny_per_night: 400,
            anchor: '广州塔',
          },
          {
            name: '外滩酒店',
            city: '上海',
            checkin: '2026-12-24',
            checkout: '2026-12-25',
            price_cny_per_night: 500,
            anchor: '外滩',
          },
        ],
        flights: [{
          airline: '中国国航 CA1234',
          origin: '成都',
          dest: '广州',
          date: '2026-12-23',
          depart: '08:00',
          arrive: '10:50',
          price_cny: 760,
          link: 'https://example.test/flight',
        }],
      },
    }
    const detail = conversationDetail({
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
            call_id: 'attr-1',
            tool: 'delegate_attraction_planner',
            display_name: '景点分配',
            status: 'OK',
            summary: '景点分配草案',
            artifact: draftArtifact,
          }],
        },
      ],
    })
    let turn = 0
    const fetchMock = baseFetch(chatBodies, detail, () => {
      turn += 1
      if (turn === 1) {
        return sseResponse([
          { event: 'session', data: { session_id: 'c-route' } },
          { event: 'artifact', data: { ...hotelArtifact, call_id: 'hotel-1' } },
          { event: 'text_delta', data: { agent: 'main', delta: '已按景点推荐酒店，请选择。' } },
          { event: 'done', data: { reason: 'completed' } },
        ])
      }
      return sseResponse([
        { event: 'session', data: { session_id: 'c-route' } },
        { event: 'artifact', data: { ...finalArtifact, call_id: 'final-1' } },
        { event: 'text_delta', data: { agent: 'main', delta: '最终行程已生成。' } },
        { event: 'done', data: { reason: 'completed' } },
      ])
    })

    const target = await mountApp(fetchMock)
    expect(target.querySelector('aside.trip-detail-panel')).toBeTruthy()
    expect(target.querySelector('.confirm-attraction')?.textContent?.trim())
      .toBe('确认景点，去选酒店')
    target.querySelector<HTMLButtonElement>('.confirm-attraction')!.click()
    await flush()

    expect(chatBodies[0]).toEqual({
      session_id: 'c-route',
      attraction_confirm: { artifact_id: 'card-draft' },
    })
    expect(target.querySelector('aside.trip-detail-panel')).toBeNull()
    expect(target.querySelector('aside.artifact-panel .hotel-options-card')).toBeTruthy()
    expect(target.querySelector('.hotel-options-card')?.textContent).toContain('广州塔酒店')

    const selectButtons = Array.from(
      target.querySelectorAll<HTMLButtonElement>('.hotel-options-card .select-hotel'),
    )
    expect(selectButtons).toHaveLength(2)
    selectButtons[0].click()
    selectButtons[1].click()
    await flush()
    target.querySelector<HTMLButtonElement>('.confirm-hotel-choice')!.click()
    await flush()

    expect(chatBodies[1]).toEqual({
      session_id: 'c-route',
      hotel_choice: {
        artifact_id: 'card-hotels',
        selections: [
          { stay_key: '广州|2026-12-23|2026-12-24', hotel_index: 0 },
          { stay_key: '上海|2026-12-24|2026-12-25', hotel_index: 0 },
        ],
      },
    })
    expect(target.querySelector('aside.artifact-panel')).toBeNull()
    expect(target.querySelector('.trip-detail-panel .stage-pill.final')?.textContent)
      .toBe('最终版')
    const hotelsTab = Array.from(target.querySelectorAll<HTMLButtonElement>('.trip-tab'))
      .find((tab) => tab.textContent?.trim() === '酒店')!
    hotelsTab.click()
    await flush()
    expect(target.querySelector('#trip-panel-hotels h2')?.textContent).toBe('2 家已确认酒店')
    expect(target.querySelector('#trip-panel-hotels')?.textContent).toContain('广州塔酒店')
    expect(target.querySelector('#trip-panel-hotels')?.textContent).toContain('外滩酒店')
    expect(target.querySelectorAll('#trip-panel-hotels .actions button')).toHaveLength(0)
  })
})
