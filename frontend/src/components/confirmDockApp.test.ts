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

function saveItineraryArtifact() {
  return {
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
}

function conversationDetail(extra: Record<string, unknown> = {}) {
  return {
    id: 'c-confirm',
    title: '保存行程',
    topics: [{ id: 'topic-1', title: '保存行程', trip_id: null }],
    locks: [],
    paused_task: null,
    messages: [
      { id: 1, role: 'user', text: '安排成都三日行程', turn_index: 1, seq: 0 },
      {
        id: 2,
        role: 'tool',
        text: '',
        summary: '',
        turn_index: 1,
        seq: 1,
        tool_steps: [{
          call_id: 'tool-1',
          tool: 'plan',
          display_name: '行程规划',
          status: 'OK',
          summary: '',
          artifact: saveItineraryArtifact(),
        }],
      },
    ],
    ...extra,
  }
}

function pendingSaveConfirm(callId = 'restore-confirm-1') {
  return {
    call_id: callId,
    plugin: 'trip-workspace',
    tool: 'save_itinerary',
    args: { artifact_id: 'itinerary-save-card' },
  }
}

function confirmedChatResponse() {
  return sseResponse([
    { event: 'session', data: { session_id: 'c-confirm', turn_index: 3 } },
    { event: 'text_delta', data: { agent: 'host', delta: '确认操作已完成。' } },
    { event: 'done', data: { reason: 'completed' } },
  ])
}

function appFetch(
  detail: Record<string, unknown>,
  chatBodies: Array<Record<string, unknown>>,
  onChat: (body: Record<string, unknown>) => Response | Promise<Response>,
) {
  return vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input)
    if (url === '/api/auth/me') return reply({ user_id: 'u1', email: 'u1@example.com' })
    if (url === '/api/plugins') return reply({ plugins: [] })
    if (url === '/api/agent/conversations') {
      return reply({
        conversations: [{
          id: 'c-confirm',
          title: '保存行程',
          updated_at: '2026-12-26T08:00:00',
          topic_count: 1,
          has_pending: true,
        }],
      })
    }
    if (url === '/api/agent/conversations/c-confirm') return reply(detail)
    if (url === '/api/agent/chat' && init?.method === 'POST') {
      const body = JSON.parse(String(init.body || '{}'))
      chatBodies.push(body)
      return await onChat(body)
    }
    throw new Error(`unexpected request ${url}`)
  })
}

async function mountApp(fetchMock: ReturnType<typeof vi.fn>, openConversation = true) {
  vi.stubGlobal('fetch', fetchMock)
  const target = document.createElement('div')
  document.body.appendChild(target)
  const app = createApp(App as never, {})
  app.mount(target)
  mounted.push(app)
  await flush()
  if (openConversation) {
    target.querySelector<HTMLButtonElement>('.conversation-main')!.click()
    await flush()
  }
  return target
}

async function confirmDockAction(
  target: HTMLElement,
  action: 'confirm' | 'cancel' | 'close',
) {
  const dock = target.querySelector<HTMLElement>('.confirm-dock')!
  if (action === 'confirm') {
    dock.querySelectorAll<HTMLButtonElement>('[role="radio"]')[1].click()
    await nextTick()
    dock.querySelector<HTMLButtonElement>('.decision-submit')!.click()
    return
  }
  const control = action === 'cancel'
    ? dock.querySelector<HTMLButtonElement>('.decision-skip')!
    : dock.querySelector<HTMLButtonElement>('button[aria-label="关闭"]')!
  control.click()
}

afterEach(() => {
  while (mounted.length) mounted.pop()!.unmount()
  document.body.innerHTML = ''
  if (globalThis.localStorage) globalThis.localStorage.clear()
  vi.restoreAllMocks()
})

describe('confirmation dock in App', () => {
  it.each([
    { action: 'confirm', approve: true },
    { action: 'cancel', approve: false },
    { action: 'close', approve: false },
  ] as const)(
    'docks a real-time save confirmation, keeps the draft, and restores the composer after $action',
    async ({ action, approve }) => {
      const chatBodies: Array<Record<string, unknown>> = []
      const fetchMock = appFetch(
        conversationDetail(),
        chatBodies,
        (body) => {
          if ('save_itinerary' in body) {
            return sseResponse([
              { event: 'session', data: { session_id: 'c-confirm', turn_index: 2 } },
              {
                event: 'text_delta',
                data: { agent: 'host', delta: '请确认是否保存到旅行工作区。' },
              },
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
            ])
          }
          if ('confirm' in body) return confirmedChatResponse()
          throw new Error('unexpected chat action')
        },
      )
      const target = await mountApp(fetchMock)
      const textarea = target.querySelector<HTMLTextAreaElement>(
        '.conversation-view textarea[aria-label="给 TripFlow 发消息"]',
      )!
      textarea.value = '下一程想去九寨沟'
      textarea.dispatchEvent(new Event('input', { bubbles: true }))
      await flush()

      target.querySelector<HTMLButtonElement>('.trip-detail-panel .panel-save')!.click()
      await flush()

      const dock = target.querySelector<HTMLElement>('.confirm-dock')!
      expect(dock.querySelector('.decision-question')?.textContent).toContain('确认保存行程')
      expect(dock.querySelector('.decision-detail')?.textContent).toContain(
        '确认后才会写入“我的行程”',
      )
      expect(dock.textContent).not.toContain('行程卡片：')
      expect(dock.textContent).not.toContain('itinerary-save-card')
      expect(dock.querySelector('.decision-skip')?.textContent?.trim()).toBe('取消')
      expect(target.querySelector('.messages .decision-card')).toBeNull()
      expect(
        target.querySelector<HTMLElement>('.conversation-view .composer-shell')?.style.display,
      ).toBe('none')
      expect(textarea.value).toBe('下一程想去九寨沟')

      await confirmDockAction(target, action)
      await flush()

      expect(chatBodies[1]).toEqual({
        confirm: { call_id: 'save-confirm-1', approve },
        session_id: 'c-confirm',
      })
      expect(target.querySelector('.confirm-dock')).toBeNull()
      expect(
        target.querySelector<HTMLElement>('.conversation-view .composer-shell')?.style.display,
      ).not.toBe('none')
      expect(target.contains(textarea)).toBe(true)
      expect(textarea.value).toBe('下一程想去九寨沟')
    },
  )

  it.each([
    { action: 'confirm', approve: true },
    { action: 'cancel', approve: false },
  ] as const)(
    'restores a pending confirmation in the dock and handles $action after reopening',
    async ({ action, approve }) => {
      const chatBodies: Array<Record<string, unknown>> = []
      const fetchMock = appFetch(
        conversationDetail({ pending_confirm: pendingSaveConfirm() }),
        chatBodies,
        () => confirmedChatResponse(),
      )
      const target = await mountApp(fetchMock)

      expect(target.querySelector('.confirm-dock .decision-card')).toBeTruthy()
      expect(target.querySelector('.messages .decision-card')).toBeNull()
      expect(
        target.querySelector<HTMLElement>('.conversation-view .composer-shell')?.style.display,
      ).toBe('none')

      await confirmDockAction(target, action)
      await flush()

      expect(chatBodies).toEqual([{
        confirm: { call_id: 'restore-confirm-1', approve },
        session_id: 'c-confirm',
      }])
      expect(target.querySelector('.confirm-dock')).toBeNull()
      expect(
        target.querySelector<HTMLElement>('.conversation-view .composer-shell')?.style.display,
      ).not.toBe('none')
    },
  )

  it('docks a generic model tool confirmation and sends rejection from its close control', async () => {
    const chatBodies: Array<Record<string, unknown>> = []
    const fetchMock = appFetch(
      conversationDetail(),
      chatBodies,
      (body) => {
        if ('message' in body) {
          return sseResponse([
            { event: 'session', data: { session_id: 'c-confirm', turn_index: 2 } },
            {
              event: 'confirm_required',
              data: {
                call_id: 'generic-confirm-1',
                plugin: 'demo',
                tool: 'write',
                args: { city: '东京' },
              },
            },
            { event: 'done', data: { reason: 'confirm' } },
          ])
        }
        if ('confirm' in body) return confirmedChatResponse()
        throw new Error('unexpected chat action')
      },
    )
    const target = await mountApp(fetchMock, false)
    const textarea = target.querySelector<HTMLTextAreaElement>(
      'textarea[aria-label="给 TripFlow 发消息"]',
    )!
    textarea.value = '帮我写入东京'
    textarea.dispatchEvent(new Event('input', { bubbles: true }))
    await flush()
    target.querySelector<HTMLButtonElement>('button[aria-label="发送"]')!.click()
    await flush()

    const dock = target.querySelector<HTMLElement>('.confirm-dock')!
    expect(dock.querySelector('.decision-question')?.textContent).toContain('需要你确认')
    expect(dock.querySelector('.decision-detail')?.textContent).toContain('执行 demo · write')
    expect(dock.querySelectorAll('[role="radio"]')[1]?.textContent).toContain('确认执行')
    expect(dock.querySelector('.decision-skip')?.textContent?.trim()).toBe('取消')
    expect(target.querySelector('.messages .decision-card')).toBeNull()
    expect(
      target.querySelector<HTMLElement>('.conversation-view .composer-shell')?.style.display,
    ).toBe('none')

    dock.querySelector<HTMLButtonElement>('button[aria-label="关闭"]')!.click()
    await flush()

    expect(chatBodies[1]).toEqual({
      confirm: { call_id: 'generic-confirm-1', approve: false },
      session_id: 'c-confirm',
    })
    expect(target.querySelector('.confirm-dock')).toBeNull()
  })

  it('keeps one dock with the pending question taking priority over a confirmation', async () => {
    const chatBodies: Array<Record<string, unknown>> = []
    const fetchMock = appFetch(
      conversationDetail({
        pending_need_input: {
          question: '这次更想怎么玩？',
          options: ['轻松城市漫游', '经典景点打卡'],
          input_type: 'text',
        },
        pending_confirm: pendingSaveConfirm(),
      }),
      chatBodies,
      () => confirmedChatResponse(),
    )
    const target = await mountApp(fetchMock)

    expect(target.querySelectorAll('.decision-dock')).toHaveLength(1)
    expect(target.querySelector('.question-dock')).toBeTruthy()
    expect(target.querySelector('.confirm-dock')).toBeNull()
    expect(target.querySelector('.messages .decision-card')).toBeNull()
    expect(target.querySelector('.question-dock .decision-skip')?.textContent?.trim()).toBe('跳过')
    expect(
      target.querySelector<HTMLElement>('.conversation-view .composer-shell')?.style.display,
    ).toBe('none')
  })
})
