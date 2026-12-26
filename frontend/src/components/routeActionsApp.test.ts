// @vitest-environment happy-dom

import { createApp, nextTick } from 'vue'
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

function hotelArtifact(
  stays = [{
    city: '广州',
    checkin: '2026-12-23',
    checkout: '2026-12-27',
    nights: 4,
    stayKey: '广州|2026-12-23|2026-12-27',
    status: 'ok',
    anchor: '广州塔',
    anchor_matched: true,
    anchor_fallback: false,
    message: '',
    hotels: [
      { name: '珠江酒店', price_cny_per_night: 400 },
      { name: '越秀酒店', price_cny_per_night: 360 },
    ],
  }],
) {
  return {
    id: 'hotel-options-card',
    renderer: 'hotel-list',
    title: '选择酒店',
    provenance: {
      plugin: 'fake-hotel',
      tool: 'recommend_hotels',
      stage: 'hotel_options',
      itinerary_artifact_id: 'draft-card',
      route_artifact_id: 'card-route',
    },
    data: {
      stays,
      hotels: stays.flatMap((stay) => stay.hotels.map((hotel) => ({
        ...hotel,
        city: stay.city,
        checkin: stay.checkin,
        checkout: stay.checkout,
        stayKey: stay.stayKey,
      }))),
      notes: [],
    },
  }
}

function saveItineraryArtifact(stage?: string) {
  return {
    id: stage === 'attraction' ? 'attraction-draft' : 'itinerary-save-card',
    renderer: 'itinerary',
    title: stage === 'attraction' ? '成都三日 · 景点分配草案' : '成都三日行程',
    provenance: {
      plugin: 'trip_planner',
      tool: stage === 'attraction' ? 'attraction_plan' : 'plan',
      ...(stage ? { stage } : {}),
    },
    data: {
      title: '成都三日行程',
      days: [{
        city: '成都',
        date: '2026-12-25',
        theme: '市区',
        items: [{ name: '宽窄巷子', type: 'poi', time: '09:00' }],
      }],
    },
  }
}

function conversationDetail(
  extra: Record<string, unknown> = {},
  artifact: Record<string, unknown> = routeArtifact(),
) {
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
  it('sends a structured save_itinerary action from the panel and keeps the summary action busy', async () => {
    const chatBodies: Array<Record<string, unknown>> = []
    const itinerary = {
      id: 'itinerary-save-card',
      renderer: 'itinerary',
      title: '成都三日行程',
      provenance: { plugin: 'trip_planner', tool: 'plan' },
      data: {
        title: '成都三日行程',
        days: [{
          city: '成都',
          date: '2026-12-25',
          theme: '市区',
          items: [{ name: '宽窄巷子', type: 'poi', time: '09:00' }],
        }],
      },
    }
    const detail = conversationDetail({}, itinerary)
    const fetchMock = baseFetch(chatBodies, detail, () => sseResponse([
      { event: 'session', data: { session_id: 'c-route', turn_index: 2 } },
      { event: 'text_delta', data: { agent: 'host', delta: '请确认是否将「成都三日行程」保存到旅行工作区。' } },
      {
        event: 'confirm_required',
        data: {
          call_id: 'save-confirm-1',
          plugin: 'trip-workspace',
          tool: 'save_itinerary',
          args: { artifact_id: 'itinerary-save-card' },
        },
      },
      { event: 'done', data: { reason: 'confirm' } },
    ]))
    const target = await mountApp(fetchMock)

    const panelSave = target.querySelector<HTMLButtonElement>('.trip-detail-panel .panel-save')!
    const inlineSave = target.querySelector<HTMLButtonElement>('.messages .itinerary-summary-save')!
    expect(panelSave.textContent).toContain('保存到我的行程')
    expect(inlineSave.textContent).toContain('保存到我的行程')
    expect(target.querySelector('.messages .artifact-card')).toBeNull()
    panelSave.click()
    await flush()

    expect(chatBodies).toEqual([{
      session_id: 'c-route',
      save_itinerary: { artifact_id: 'itinerary-save-card' },
    }])
    const confirmDock = target.querySelector('.confirm-dock')
    expect(confirmDock?.textContent).toContain('确认保存行程')
    expect(confirmDock?.textContent).toContain('确认保存')
    expect(confirmDock?.textContent).toContain('保存行程到旅行工作区')
    expect(confirmDock?.textContent).not.toContain('行程卡片：')
    expect(confirmDock?.textContent).not.toContain('itinerary-save-card')
    expect(target.querySelector('.messages .decision-card')).toBeNull()
    expect(
      target.querySelector<HTMLElement>('.conversation-view .composer-shell')?.style.display,
    ).toBe('none')
    expect(panelSave.disabled).toBe(true)
    expect(inlineSave.disabled).toBe(true)
  })

  it('sends a structured save_itinerary action from the compact chat summary', async () => {
    const chatBodies: Array<Record<string, unknown>> = []
    const fetchMock = baseFetch(
      chatBodies,
      conversationDetail({}, saveItineraryArtifact()),
      () => sseResponse([
        { event: 'session', data: { session_id: 'c-route' } },
        { event: 'done', data: { reason: 'completed' } },
      ]),
    )
    const target = await mountApp(fetchMock)
    const summarySave = target.querySelector<HTMLButtonElement>(
      '.messages .itinerary-summary-save',
    )!
    expect(summarySave.textContent).toContain('保存到我的行程')
    summarySave.click()
    await flush()
    expect(chatBodies).toEqual([{
      session_id: 'c-route',
      save_itinerary: { artifact_id: 'itinerary-save-card' },
    }])
  })

  it('hides the composer for a pending save, preserves its draft, and allows saving again after cancel', async () => {
    const chatBodies: Array<Record<string, unknown>> = []
    let saveCount = 0
    const fetchMock = baseFetch(
      chatBodies,
      conversationDetail({}, saveItineraryArtifact()),
      () => {
        const body = chatBodies[chatBodies.length - 1] || {}
        if ('save_itinerary' in body) {
          saveCount += 1
          return sseResponse([
            { event: 'session', data: { session_id: 'c-route', turn_index: saveCount + 1 } },
            {
              event: 'text_delta',
              data: { agent: 'host', delta: '请确认是否保存到旅行工作区。' },
            },
            {
              event: 'confirm_required',
              data: {
                call_id: `save-confirm-${saveCount}`,
                plugin: 'trip-workspace',
                tool: 'save_itinerary',
                args: { artifact_id: 'itinerary-save-card' },
              },
            },
            { event: 'done', data: { reason: 'confirm' } },
          ])
        }
        if ('confirm' in body) {
          return sseResponse([
            { event: 'session', data: { session_id: 'c-route', turn_index: 3 } },
            { event: 'text_delta', data: { agent: 'host', delta: '已取消保存。' } },
            { event: 'done', data: { reason: 'completed' } },
          ])
        }
        throw new Error('unexpected chat action')
      },
    )
    const target = await mountApp(fetchMock)

    const textarea = target.querySelector<HTMLTextAreaElement>(
      'textarea[aria-label="给 TripFlow 发消息"]',
    )!
    textarea.value = '先看北京方案'
    textarea.dispatchEvent(new Event('input', { bubbles: true }))
    await flush()

    target.querySelector<HTMLButtonElement>('.trip-detail-panel .panel-save')!.click()
    await flush()
    expect(target.querySelector('.confirm-dock .decision-card')).toBeTruthy()
    expect(target.querySelector('.messages .decision-card')).toBeNull()
    expect(
      target.querySelector<HTMLElement>('.conversation-view .composer-shell')?.style.display,
    ).toBe('none')
    expect(target.querySelector<HTMLButtonElement>('.trip-detail-panel .panel-save')!.disabled)
      .toBe(true)

    target.querySelector<HTMLButtonElement>('.confirm-dock .decision-skip')!.click()
    await flush()

    expect(chatBodies[1]).toEqual({
      session_id: 'c-route',
      confirm: { call_id: 'save-confirm-1', approve: false },
    })
    expect(target.querySelector('.confirm-dock')).toBeNull()
    expect(
      target.querySelector<HTMLElement>('.conversation-view .composer-shell')?.style.display,
    ).not.toBe('none')
    expect(textarea.value).toBe('先看北京方案')
    expect(target.textContent).toContain('已取消保存。')
    const recoveredSave = target.querySelector<HTMLButtonElement>(
      '.trip-detail-panel .panel-save',
    )!
    expect(recoveredSave.disabled).toBe(false)

    recoveredSave.click()
    await flush()
    expect(chatBodies[2]).toEqual({
      session_id: 'c-route',
      save_itinerary: { artifact_id: 'itinerary-save-card' },
    })
    expect(target.querySelectorAll('.confirm-dock .decision-card')).toHaveLength(1)
    expect(target.querySelector('.messages .decision-card')).toBeNull()
    expect(target.querySelector<HTMLButtonElement>('.trip-detail-panel .panel-save')!.disabled)
      .toBe(true)
  })

  it('sends a structured route_retry payload from a route card with missing legs', async () => {
    const chatBodies: Array<Record<string, unknown>> = []
    const artifact = routeArtifact()
    Object.assign(artifact.data.routes[0], {
      complete: false,
      missing: ['北京-上海-2026-12-25'],
      legs: [{
        origin: '北京',
        dest: '上海',
        date: '2026-12-25',
        mode: 'flight',
        status: 'empty',
        price_cny: null,
      }],
    })
    const detail = conversationDetail({}, artifact)
    const fetchMock = baseFetch(chatBodies, detail, () => sseResponse([
      { event: 'session', data: { session_id: 'c-route' } },
      {
        event: 'text_delta',
        data: { agent: 'host', delta: '已重试缺失航段，路线参考价已更新。' },
      },
      { event: 'done', data: { reason: 'completed' } },
    ]))

    const target = await mountApp(fetchMock)
    target.querySelector<HTMLButtonElement>('aside.artifact-panel .route-retry')!.click()
    await flush()

    expect(chatBodies).toEqual([{
      session_id: 'c-route',
      route_retry: { artifact_id: 'card-route' },
    }])
    expect(target.textContent).toContain('重试缺失航段')
    expect(target.textContent).toContain('路线参考价已更新')
  })

  it('sends route_retry from a final itinerary with a missing flight', async () => {
    const chatBodies: Array<Record<string, unknown>> = []
    const finalArtifact = {
      id: 'final-card',
      renderer: 'itinerary',
      title: '北京→上海 · 最终版',
      provenance: {
        plugin: 'trip_planner',
        tool: 'final_itinerary',
        stage: 'final',
      },
      data: {
        stage: 'final',
        title: '北京→上海 · 最终版',
        days: [{
          city: '北京',
          date: '2026-12-25',
          theme: '出发',
          items: [{ name: '故宫', type: 'poi' }],
        }],
        flights: [{
          airline: '待补航段',
          price_cny: null,
          status: 'empty',
          origin: '北京',
          dest: '上海',
        }],
        hotels: [],
      },
    }
    const detail = conversationDetail({}, finalArtifact)
    const fetchMock = baseFetch(chatBodies, detail, () => sseResponse([
      { event: 'session', data: { session_id: 'c-route' } },
      {
        event: 'text_delta',
        data: { agent: 'host', delta: '最终行程已重新生成。' },
      },
      { event: 'done', data: { reason: 'completed' } },
    ]))

    const target = await mountApp(fetchMock)
    const retry = target.querySelector<HTMLButtonElement>('.trip-detail-panel .route-retry')
    expect(retry?.textContent?.trim()).toBe('重试缺失航段')
    retry!.click()
    await flush()

    expect(chatBodies).toEqual([{
      session_id: 'c-route',
      route_retry: { artifact_id: 'final-card' },
    }])
    expect(target.textContent).toContain('最终行程已重新生成')
  })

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

  it('shows route selection pending immediately, blocks repeat clicks, and opens the generated attraction draft', async () => {
    const chatBodies: Array<Record<string, unknown>> = []
    let resolveChat!: (response: Response) => void
    const fetchMock = baseFetch(
      chatBodies,
      conversationDetail(),
      () => new Promise<Response>((resolve) => { resolveChat = resolve }),
    )
    const target = await mountApp(fetchMock)
    const choose = target.querySelector<HTMLButtonElement>('aside.artifact-panel .choose-route')!

    choose.click()
    await nextTick()
    await Promise.resolve()

    expect(chatBodies).toHaveLength(1)
    expect(choose.disabled).toBe(true)
    expect(choose.textContent?.trim()).toBe('已选择 · 正在生成景点分配…')
    expect(target.querySelector('.route-item.selected .selected-status')?.textContent?.trim())
      .toBe('正在生成景点分配')
    choose.click()
    await flush()
    expect(chatBodies).toHaveLength(1)

    resolveChat(sseResponse([
      { event: 'session', data: { session_id: 'c-route', turn_index: 2 } },
      {
        event: 'artifact',
        data: {
          id: 'attraction-draft',
          renderer: 'itinerary',
          title: '成都→北京→上海 · 景点分配',
          data: {
            title: '成都→北京→上海',
            days: [{
              date: '2026-12-23',
              city: '北京',
              items: [{ type: 'poi', name: '故宫' }],
            }],
          },
          provenance: {
            stage: 'attraction',
            route_artifact_id: 'card-route',
            route_index: 0,
          },
        },
      },
      { event: 'text_delta', data: { agent: 'main', delta: '景点分配已生成。' } },
      { event: 'done', data: { reason: 'completed' } },
    ]))
    await flush()

    expect(target.querySelector('.trip-detail-panel')?.textContent).toContain('景点分配')
    expect(target.querySelector('aside.artifact-panel .route-compare')).toBeNull()
    expect(target.textContent).toContain('景点分配已生成。')
  })

  it('clears a failed route selection so the route card can be used again', async () => {
    const chatBodies: Array<Record<string, unknown>> = []
    const fetchMock = baseFetch(
      chatBodies,
      conversationDetail(),
      () => Promise.resolve({
        ok: false,
        status: 422,
        json: async () => ({
          error: { code: 'route_choice_invalid', message: '路线方案已不可用，请重试' },
        }),
      } as Response),
    )
    const target = await mountApp(fetchMock)
    const choose = target.querySelector<HTMLButtonElement>('aside.artifact-panel .choose-route')!

    choose.click()
    await flush()
    await flush()

    expect(chatBodies).toHaveLength(1)
    const recovered = target.querySelector<HTMLButtonElement>('aside.artifact-panel .choose-route')!
    expect(recovered.disabled).toBe(false)
    expect(recovered.textContent?.trim()).toBe('用这个方案做行程')
    expect(target.querySelector('.route-item.selected')).toBeNull()
    expect(target.querySelector('.notice-line.error')?.textContent)
      .toContain('路线方案已不可用，请重试')
  })

  it('recovers from an SSE route-selection error without leaving a pending state', async () => {
    const chatBodies: Array<Record<string, unknown>> = []
    const fetchMock = baseFetch(
      chatBodies,
      conversationDetail(),
      () => sseResponse([
        { event: 'session', data: { session_id: 'c-route', turn_index: 2 } },
        {
          event: 'error',
          data: { code: 'route_choice_failed', message: '生成景点分配失败，请稍后重试' },
        },
      ]),
    )
    const target = await mountApp(fetchMock)
    target.querySelector<HTMLButtonElement>('aside.artifact-panel .choose-route')!.click()
    await flush()
    await flush()

    expect(chatBodies).toHaveLength(1)
    const recovered = target.querySelector<HTMLButtonElement>('aside.artifact-panel .choose-route')!
    expect(recovered.disabled).toBe(false)
    expect(recovered.textContent?.trim()).toBe('用这个方案做行程')
    expect(target.textContent).toContain('生成景点分配失败，请稍后重试')
  })

  it('restores a read-only route selection from historical feed artifacts', async () => {
    const chatBodies: Array<Record<string, unknown>> = []
    const detail = conversationDetail()
    detail.messages = [
      detail.messages[0],
      {
        id: 2,
        role: 'tool',
        text: '',
        summary: '',
        turn_index: 2,
        seq: 1,
        tool_steps: [{
          call_id: 'attraction-call',
          tool: 'delegate_attraction_planner',
          display_name: '景点分配',
          status: 'OK',
          summary: '',
          artifact: {
            id: 'attraction-draft',
            renderer: 'itinerary',
            title: '景点分配',
            data: { title: '景点分配', days: [] },
            provenance: {
              stage: 'attraction',
              route_artifact_id: 'card-route',
              route_index: 0,
            },
          },
        }],
      },
      detail.messages[1],
    ]
    const fetchMock = baseFetch(
      chatBodies,
      detail,
      () => sseResponse([{ event: 'done', data: { reason: 'completed' } }]),
    )
    const target = await mountApp(fetchMock)

    expect(target.querySelector('aside.artifact-panel .route-compare')).toBeTruthy()
    expect(target.querySelector('.route-item.selected')).toBeTruthy()
    expect(target.querySelector('.selected-status')?.textContent?.trim()).toBe('已选择')
    const choose = target.querySelector<HTMLButtonElement>('aside.artifact-panel .choose-route')!
    expect(choose.disabled).toBe(true)
    expect(choose.textContent?.trim()).toBe('已选择')
    choose.click()
    await flush()
    expect(chatBodies).toHaveLength(0)
  })

  it('sends hotel_select_nights with the matching local user message and keeps the selected prefix', async () => {
    const chatBodies: Array<Record<string, unknown>> = []
    const original = hotelArtifact()
    const splitStays = [
      {
        ...original.data.stays[0],
        checkout: '2026-12-25',
        nights: 2,
        stayKey: '广州|2026-12-23|2026-12-25',
        anchor: '广州塔',
        selectedHotelIndex: 0,
        hotels: [original.data.stays[0].hotels[0]],
      },
      {
        ...original.data.stays[0],
        checkin: '2026-12-25',
        nights: 2,
        stayKey: '广州|2026-12-25|2026-12-27',
        anchor: '越秀公园',
      },
    ]
    const updated = hotelArtifact(splitStays)
    const fetchMock = baseFetch(chatBodies, conversationDetail({}, original), () => sseResponse([
      { event: 'session', data: { session_id: 'c-route', turn_index: 2 } },
      { event: 'artifact', data: updated },
      { event: 'text_delta', data: { agent: 'host', delta: '已选择酒店并拆分住宿段，剩余住宿已更新。' } },
      { event: 'done', data: { reason: 'completed' } },
    ]))
    const target = await mountApp(fetchMock)

    target.querySelector<HTMLButtonElement>('aside.artifact-panel .select-hotel')!.click()
    await nextTick()
    const checkin = document.querySelector<HTMLInputElement>('#hotel-nights-checkin')!
    const checkout = document.querySelector<HTMLInputElement>('#hotel-nights-checkout')!
    expect(checkin.value).toBe('2026-12-23')
    expect(checkout.value).toBe('2026-12-27')
    checkout.value = '2026-12-25'
    checkout.dispatchEvent(new Event('input', { bubbles: true }))
    await nextTick()
    document.querySelector<HTMLButtonElement>('.hotel-nights-confirm')!.click()
    await flush()
    await flush()

    expect(chatBodies).toEqual([{
      session_id: 'c-route',
      hotel_select_nights: {
        artifact_id: 'hotel-options-card',
        stay_key: '广州|2026-12-23|2026-12-27',
        hotel_index: 0,
        nights: 2,
        start_night: 0,
      },
    }])
    expect(target.textContent).toContain('选择酒店并住 2 晚')
    expect(target.textContent).toContain('已选择酒店并拆分住宿段，剩余住宿已更新')
    const panel = target.querySelector('aside.artifact-panel')!
    expect(panel.textContent).toContain('广州')
    expect(panel.querySelectorAll('.stay-group')).toHaveLength(2)
    expect(panel.textContent).toContain('2026-12-23 至 2026-12-25 · 2 晚')
    expect(panel.textContent).toContain('靠近 越秀公园')
    expect(panel.querySelector('.option-row.selected')?.textContent).toContain('珠江酒店')
    expect(panel.querySelector('.options-progress')?.textContent).toContain('已选 1 / 2 段')
    expect(panel.querySelector('.split-editor')).toBeNull()
  })

  it('keeps a full-stay selection local without a turn and preserves candidates', async () => {
    const chatBodies: Array<Record<string, unknown>> = []
    const original = hotelArtifact()
    const fetchMock = baseFetch(
      chatBodies,
      conversationDetail({}, original),
      () => sseResponse([{ event: 'done', data: { reason: 'completed' } }]),
    )
    const target = await mountApp(fetchMock)
    const candidates = (): NodeListOf<HTMLButtonElement> => (
      target.querySelectorAll<HTMLButtonElement>('aside.artifact-panel .select-hotel')
    )
    expect(candidates()).toHaveLength(2)
    candidates()[0].click()
    await nextTick()
    expect(document.querySelector<HTMLInputElement>('#hotel-nights-checkin')?.value)
      .toBe('2026-12-23')
    expect(document.querySelector<HTMLInputElement>('#hotel-nights-checkout')?.value)
      .toBe('2026-12-27')
    document.querySelector<HTMLButtonElement>('.hotel-nights-confirm')!.click()
    await flush()

    expect(chatBodies).toEqual([])
    expect(document.querySelector('.hotel-nights-modal')).toBeNull()
    expect(candidates()).toHaveLength(2)
    expect(candidates()[0].getAttribute('aria-pressed')).toBe('true')
    expect(target.querySelector('.options-progress')?.textContent).toContain('已选 1 / 1 段')
    expect(target.querySelector('.messages')?.textContent).not.toContain('选择酒店并住 4 晚')
  })

  it('reopens the time modal for an already selected multi-night hotel', async () => {
    const chatBodies: Array<Record<string, unknown>> = []
    const selected = hotelArtifact()
    ;(selected.data.stays[0] as Record<string, unknown>).selectedHotelIndex = 1
    const fetchMock = baseFetch(
      chatBodies,
      conversationDetail({}, selected),
      () => sseResponse([{ event: 'done', data: { reason: 'completed' } }]),
    )
    const target = await mountApp(fetchMock)
    const candidates = target.querySelectorAll<HTMLButtonElement>(
      'aside.artifact-panel .select-hotel',
    )
    expect(candidates[1].getAttribute('aria-pressed')).toBe('true')

    candidates[1].click()
    await nextTick()
    const modal = document.querySelector<HTMLElement>('.hotel-nights-modal')
    expect(modal).toBeTruthy()
    expect(modal?.querySelector('h3')?.textContent).toBe('越秀酒店')
    expect(modal?.querySelector<HTMLInputElement>('#hotel-nights-checkin')?.value)
      .toBe('2026-12-23')
    expect(modal?.querySelector<HTMLInputElement>('#hotel-nights-checkout')?.value)
      .toBe('2026-12-27')
    expect(chatBodies).toEqual([])
  })

  it('keeps a one-night hotel click purely local without opening the time modal', async () => {
    const chatBodies: Array<Record<string, unknown>> = []
    const base = hotelArtifact().data.stays[0]
    const oneNight = hotelArtifact([{
      ...base,
      checkout: '2026-12-24',
      nights: 1,
      stayKey: '广州|2026-12-23|2026-12-24',
    }])
    const fetchMock = baseFetch(
      chatBodies,
      conversationDetail({}, oneNight),
      () => sseResponse([{ event: 'done', data: { reason: 'completed' } }]),
    )
    const target = await mountApp(fetchMock)
    const hotel = target.querySelector<HTMLButtonElement>(
      'aside.artifact-panel .select-hotel',
    )!
    hotel.click()
    await nextTick()

    expect(document.querySelector('.hotel-nights-modal')).toBeNull()
    expect(hotel.getAttribute('aria-pressed')).toBe('true')
    expect(target.querySelector('.options-progress')?.textContent).toContain('已选 1 / 1 段')
    expect(chatBodies).toEqual([])
  })

  it('sends hotel_merge from a contiguous same-city segment and refreshes the same panel card', async () => {
    const chatBodies: Array<Record<string, unknown>> = []
    const base = hotelArtifact().data.stays[0]
    const artifact = hotelArtifact([
      {
        ...base,
        checkout: '2026-12-25',
        nights: 2,
        stayKey: '广州|2026-12-23|2026-12-25',
      },
      {
        ...base,
        checkin: '2026-12-25',
        nights: 2,
        stayKey: '广州|2026-12-25|2026-12-27',
      },
    ])
    const merged = hotelArtifact()
    const fetchMock = baseFetch(chatBodies, conversationDetail({}, artifact), () => sseResponse([
      { event: 'session', data: { session_id: 'c-route', turn_index: 2 } },
      { event: 'artifact', data: merged },
      { event: 'text_delta', data: { agent: 'host', delta: '已合并住宿段并更新酒店推荐。' } },
      { event: 'done', data: { reason: 'completed' } },
    ]))
    const target = await mountApp(fetchMock)

    const merge = target.querySelectorAll<HTMLButtonElement>('aside.artifact-panel .merge-stay')[1]
    merge.click()
    await flush()
    await flush()

    expect(chatBodies).toEqual([{
      session_id: 'c-route',
      hotel_merge: {
        artifact_id: 'hotel-options-card',
        stay_key: '广州|2026-12-25|2026-12-27',
      },
    }])
    expect(target.textContent).toContain('合并住宿段并更新酒店推荐')
    expect(target.textContent).toContain('已合并住宿段并更新酒店推荐')
    const panel = target.querySelector('aside.artifact-panel')!
    expect(panel.querySelectorAll('.stay-group')).toHaveLength(1)
    expect(panel.textContent).toContain('2026-12-23 至 2026-12-27 · 4 晚')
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
        data: { agent: 'host', delta: '已按 2 人双床房继续查询酒店。' },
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
    expect(target.textContent).toContain('已按 2 人双床房继续查询酒店。')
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
    expect(collapse.getAttribute('aria-label')).toBe('收起选项来源')
    expect(collapse.getAttribute('aria-expanded')).toBe('true')
    expect(collapse.textContent).toContain('收起')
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
    expect(target.querySelector('.trip-detail-panel .panel-save')).toBeNull()
    const draftSummary = target.querySelector('.messages .itinerary-summary-bar')
    expect(draftSummary).toBeTruthy()
    expect(draftSummary?.querySelector('.itinerary-summary-save')).toBeNull()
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
    expect(target.querySelector('.trip-detail-panel .panel-save')).toBeTruthy()
    const hotelsTab = Array.from(target.querySelectorAll<HTMLButtonElement>('.trip-tab'))
      .find((tab) => tab.textContent?.trim() === '酒店')!
    hotelsTab.click()
    await flush()
    expect(target.querySelector('#trip-panel-hotels h2')?.textContent).toBe('2 家已确认酒店')
    expect(target.querySelector('#trip-panel-hotels')?.textContent).toContain('广州塔酒店')
    expect(target.querySelector('#trip-panel-hotels')?.textContent).toContain('外滩酒店')
    expect(target.querySelectorAll('#trip-panel-hotels .actions button')).toHaveLength(0)
  })

  it('reopens the full itinerary panel from its compact chat summary', async () => {
    const chatBodies: Array<Record<string, unknown>> = []
    const itinerary = saveItineraryArtifact()
    const fetchMock = baseFetch(
      chatBodies,
      conversationDetail({}, itinerary),
      () => sseResponse([{ event: 'done', data: { reason: 'completed' } }]),
    )
    const target = await mountApp(fetchMock)
    expect(target.querySelector('.messages .artifact-card')).toBeNull()
    target.querySelector<HTMLButtonElement>('.trip-detail-panel .panel-close')!.click()
    await flush()
    expect(target.querySelector('.trip-detail-panel')).toBeNull()

    const summary = target.querySelector<HTMLElement>('.messages .itinerary-summary-bar')!
    expect(summary.textContent).toContain('成都三日行程')
    summary.querySelector<HTMLButtonElement>('.itinerary-summary-open')!.click()
    await flush()

    expect(target.querySelector('.trip-detail-panel.expanded')).toBeTruthy()
    expect(target.querySelector<HTMLElement>('.conversation-view')?.style.display).toBe('none')
    expect(target.querySelector('.trip-detail-panel .panel-save')).toBeTruthy()
    expect(target.querySelector('.messages .artifact-card')).toBeNull()
  })

  it('keeps an expanded panel open when the same artifact id updates in place', async () => {
    const chatBodies: Array<Record<string, unknown>> = []
    const updated = { ...routeArtifact(), title: '更新后的路线参考价' }
    const fetchMock = baseFetch(chatBodies, conversationDetail(), () => sseResponse([
      { event: 'session', data: { session_id: 'c-route' } },
      { event: 'artifact', data: updated },
      { event: 'done', data: { reason: 'completed' } },
    ]))
    const target = await mountApp(fetchMock)
    target.querySelector<HTMLButtonElement>('.artifact-panel .panel-expand')!.click()
    await flush()
    expect(target.querySelector('.artifact-panel.expanded')).toBeTruthy()
    target.querySelector<HTMLButtonElement>('.artifact-panel .choose-route')!.click()
    await flush()

    expect(target.querySelector('.artifact-panel.expanded')).toBeTruthy()
    expect(target.querySelector('.artifact-panel h2')?.textContent).toBe('更新后的路线参考价')
    expect(target.querySelector<HTMLElement>('.conversation-view')?.style.display).toBe('none')
  })

  it('does not switch away from an itinerary panel for a background hotel update', async () => {
    const chatBodies: Array<Record<string, unknown>> = []
    const itinerary = saveItineraryArtifact()
    const backgroundHotel = {
      id: 'background-hotels',
      renderer: 'hotel-list',
      title: '后台酒店推荐',
      provenance: { plugin: 'demo' },
      data: { stays: [], hotels: [] },
    }
    const detail = conversationDetail({
      messages: [
        { id: 1, role: 'user', text: '规划行程', turn_index: 1, seq: 0 },
        {
          id: 2,
          role: 'tool',
          text: '',
          summary: '',
          turn_index: 1,
          seq: 1,
          tool_steps: [
            {
              call_id: 'trip-1',
              tool: 'plan',
              display_name: '行程规划',
              status: 'OK',
              summary: '',
              artifact: itinerary,
            },
            {
              call_id: 'hotel-1',
              tool: 'hotels',
              display_name: '酒店推荐',
              status: 'OK',
              summary: '',
              artifact: backgroundHotel,
            },
          ],
        },
      ],
    })
    const fetchMock = baseFetch(chatBodies, detail, () => sseResponse([
      { event: 'session', data: { session_id: 'c-route' } },
      { event: 'artifact', data: { ...backgroundHotel, title: '后台酒店推荐已更新' } },
      { event: 'done', data: { reason: 'completed' } },
    ]))
    const target = await mountApp(fetchMock)
    expect(target.querySelector('.trip-detail-panel h2')?.textContent).toBe('成都三日行程')
    target.querySelector<HTMLButtonElement>('.trip-detail-panel .panel-expand')!.click()
    await flush()
    target.querySelector<HTMLButtonElement>('.trip-detail-panel .panel-save')!.click()
    await flush()

    expect(target.querySelector('.trip-detail-panel.expanded')).toBeTruthy()
    expect(target.querySelector('.trip-detail-panel h2')?.textContent).toBe('成都三日行程')
    expect(target.querySelector('.artifact-panel')).toBeNull()
  })

  it('auto-opens only a newly appearing artifact after the right panel was closed', async () => {
    const chatBodies: Array<Record<string, unknown>> = []
    const fresh = {
      ...saveItineraryArtifact(),
      id: 'fresh-itinerary',
      title: '刚刚生成的新行程',
    }
    const fetchMock = baseFetch(chatBodies, conversationDetail(), () => sseResponse([
      { event: 'session', data: { session_id: 'c-route' } },
      { event: 'artifact', data: fresh },
      { event: 'done', data: { reason: 'completed' } },
    ]))
    const target = await mountApp(fetchMock)
    target.querySelector<HTMLButtonElement>('.artifact-panel .panel-close')!.click()
    await flush()
    expect(target.querySelector('.artifact-panel')).toBeNull()

    const composer = target.querySelector<HTMLTextAreaElement>(
      'textarea[aria-label="给 TripFlow 发消息"]',
    )!
    composer.value = '重新生成行程'
    composer.dispatchEvent(new Event('input', { bubbles: true }))
    await flush()
    target.querySelector<HTMLButtonElement>('.conversation-view .composer .send')!.click()
    await flush()

    expect(target.querySelector('.trip-detail-panel h2')?.textContent).toBe('刚刚生成的新行程')
    expect(target.querySelector('.artifact-panel')).toBeNull()
  })

  it('hides option sources without dismissing the question and restores them for a new question', async () => {
    const chatBodies: Array<Record<string, unknown>> = []
    let deletes = 0
    const sources = [{
      city: '北京',
      reason: '慢逛五天',
      snapshot_date: '2026-12-01',
      notes: [{
        title: '北京五日慢游笔记',
        author: '作者甲',
        url: 'https://example.test/guide-bj',
        likes: 8,
        excerpt: '慢逛胡同',
      }],
    }]
    const detail = conversationDetail({
      pending_need_input: {
        question: '每个城市各玩几天？',
        options: ['北京 5 天｜慢逛五天'],
        slot: 'route_days_per_city',
        input_type: 'text',
        option_sources: [sources],
      },
    })
    const fetchMock = baseFetch(chatBodies, detail, () => sseResponse([
      { event: 'session', data: { session_id: 'c-route' } },
      {
        event: 'need_input',
        data: {
          question: '返程更想上午还是下午？',
          options: ['上午｜下午返程', '下午｜晚上返程'],
          field: 'return_time',
          input_type: 'text',
          option_sources: [sources, [{
            ...sources[0],
            city: '上海',
            reason: '下午返程',
            notes: [{ ...sources[0].notes[0], title: '上海返程笔记' }],
          }]],
        },
      },
      { event: 'done', data: { reason: 'need_input' } },
    ]), () => { deletes += 1 })
    const target = await mountApp(fetchMock)
    expect(target.querySelector('.option-source-panel')).toBeTruthy()

    target.querySelector<HTMLButtonElement>('.option-source-panel .panel-close')!.click()
    await flush()
    expect(target.querySelector('.option-source-panel')).toBeNull()
    expect(target.querySelector('.question-dock .decision-card')).toBeTruthy()
    expect(deletes).toBe(0)
    expect(chatBodies).toHaveLength(0)

    target.querySelector<HTMLButtonElement>('button[aria-label="查看选项来源"]')!.click()
    await flush()
    expect(target.querySelector('.option-source-panel')).toBeTruthy()
    target.querySelector<HTMLButtonElement>('.option-source-panel .panel-close')!.click()
    await flush()
    target.querySelector<HTMLButtonElement>('.question-dock .decision-submit')!.click()
    await flush()

    expect(deletes).toBe(0)
    expect(target.querySelector('.option-source-panel')).toBeTruthy()
    expect(target.querySelector('.decision-question')?.textContent)
      .toContain('返程更想上午还是下午')
  })

  it('shows an actionable workspace CTA for a structured disabled-save error', async () => {
    const chatBodies: Array<Record<string, unknown>> = []
    const fetchMock = baseFetch(chatBodies, conversationDetail({}, saveItineraryArtifact()), () => ({
      ok: false,
      status: 409,
      json: async () => ({
        error: {
          code: 'trip_workspace_disabled',
          message: '旅行工作区已关闭，请到插件中开启后再保存',
        },
      }),
    }) as Response)
    const target = await mountApp(fetchMock)
    target.querySelector<HTMLButtonElement>('.trip-detail-panel .panel-save')!.click()
    await flush()

    const alert = target.querySelector<HTMLElement>('.save-action-error')!
    expect(alert.textContent).toContain('旅行工作区已关闭')
    const cta = alert.querySelector<HTMLButtonElement>('button')!
    expect(cta.textContent).toBe('去开启旅行工作区')
    cta.click()
    await flush()
    expect(target.querySelector('.plugin-panel')).toBeTruthy()
  })

  it('keeps generic red feedback without a workspace CTA for a 503 save failure', async () => {
    const chatBodies: Array<Record<string, unknown>> = []
    const fetchMock = baseFetch(chatBodies, conversationDetail({}, saveItineraryArtifact()), () => ({
      ok: false,
      status: 503,
      json: async () => ({
        error: {
          code: 'save_itinerary_unavailable',
          message: '保存行程暂不可用，请稍后重试',
        },
      }),
    }) as Response)
    const target = await mountApp(fetchMock)
    target.querySelector<HTMLButtonElement>('.trip-detail-panel .panel-save')!.click()
    await flush()

    expect(target.querySelector('.save-action-error')).toBeNull()
    expect(target.querySelector('.notice-line.error')?.textContent)
      .toContain('保存行程暂不可用，请稍后重试')
  })
})
