// @vitest-environment happy-dom

import { createApp } from 'vue'
import { afterEach, describe, expect, it, vi } from 'vitest'
import App from '../App.vue'

const mounted: Array<ReturnType<typeof createApp>> = []

async function flush() {
  for (let round = 0; round < 4; round += 1) {
    for (let index = 0; index < 10; index += 1) await Promise.resolve()
    await new Promise((resolve) => setTimeout(resolve, 0))
  }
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

function conversationDetail(messages: Array<Record<string, unknown>>) {
  return {
    id: 'c-history',
    title: '历史对话',
    topics: [{ id: 't1', title: '历史对话', trip_id: null }],
    locks: [],
    paused_task: null,
    messages,
  }
}

const fullMessages = [
  { id: 1, role: 'user', text: '第一问', turn_index: 1, seq: 0 },
  { id: 2, role: 'assistant', text: '第一答', turn_index: 1, seq: 1 },
  { id: 3, role: 'user', text: '第二问', turn_index: 2, seq: 0 },
  { id: 4, role: 'assistant', text: '第二答', turn_index: 2, seq: 1 },
]

function baseFetch(
  rollbackBodies: Array<Record<string, unknown>>,
  chatBodies: Array<Record<string, unknown>>,
  calls: string[],
) {
  return vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input)
    if (url === '/api/auth/me') return reply({ user_id: 'u1', email: 'u1@example.com' })
    if (url === '/api/plugins') return reply({ plugins: [] })
    if (url === '/api/agent/conversations') {
      return reply({
        conversations: [{
          id: 'c-history',
          title: '历史对话',
          updated_at: '2026-12-22T08:00:00',
          topic_count: 1,
          has_pending: false,
        }],
      })
    }
    if (url === '/api/agent/conversations/c-history/rollback' && init?.method === 'POST') {
      const body = JSON.parse(String(init.body || '{}'))
      rollbackBodies.push(body)
      calls.push('rollback')
      const kept = Number(body.turn_index) <= 1 ? [] : fullMessages.slice(0, 2)
      return reply(conversationDetail(kept))
    }
    if (url === '/api/agent/conversations/c-history') return reply(conversationDetail(fullMessages))
    if (url === '/api/agent/chat' && init?.method === 'POST') {
      const body = JSON.parse(String(init.body || '{}'))
      chatBodies.push(body)
      calls.push('chat')
      const edited = body.message === '修改后的第一问'
      return sseResponse([
        {
          event: 'session',
          data: { session_id: 'c-history', turn_index: edited ? 1 : 2 },
        },
        {
          event: 'text_delta',
          data: { agent: 'main', delta: edited ? '改写回答' : '重试回答' },
        },
        { event: 'done', data: { reason: 'completed' } },
      ])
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

describe('user message history actions in App', () => {
  it('rolls back the selected user turn before retrying it', async () => {
    const rollbackBodies: Array<Record<string, unknown>> = []
    const chatBodies: Array<Record<string, unknown>> = []
    const calls: string[] = []
    const target = await mountApp(baseFetch(rollbackBodies, chatBodies, calls))
    expect(target.textContent).toContain('第二答')
    const userMessages = target.querySelectorAll('.user-message')
    expect(userMessages).toHaveLength(2)

    userMessages[1].querySelector<HTMLButtonElement>('button[aria-label="重试"]')!.click()
    await flush()

    expect(rollbackBodies).toEqual([{ turn_index: 2 }])
    expect(chatBodies).toEqual([{ session_id: 'c-history', message: '第二问' }])
    expect(calls).toEqual(['rollback', 'chat'])
    expect(target.textContent).toContain('第一答')
    expect(target.textContent).toContain('重试回答')
    expect(target.textContent).not.toContain('第二答')
    expect(target.querySelectorAll('.user-bubble')).toHaveLength(2)
  })

  it('rolls back the selected user turn before sending the edited text', async () => {
    const rollbackBodies: Array<Record<string, unknown>> = []
    const chatBodies: Array<Record<string, unknown>> = []
    const calls: string[] = []
    const target = await mountApp(baseFetch(rollbackBodies, chatBodies, calls))
    const first = target.querySelectorAll('.user-message')[0]
    first.querySelector<HTMLButtonElement>('button[aria-label="编辑"]')!.click()
    await flush()
    const textarea = target.querySelector<HTMLTextAreaElement>('.user-edit-input')!
    textarea.value = '修改后的第一问'
    textarea.dispatchEvent(new Event('input', { bubbles: true }))
    await flush()
    const save = [...target.querySelectorAll('button')]
      .find((button) => button.textContent?.includes('保存并发送')) as HTMLButtonElement
    save.click()
    await flush()

    expect(rollbackBodies).toEqual([{ turn_index: 1 }])
    expect(chatBodies).toEqual([{ session_id: 'c-history', message: '修改后的第一问' }])
    expect(calls).toEqual(['rollback', 'chat'])
    expect(target.textContent).toContain('改写回答')
    expect(target.textContent).not.toContain('第一答')
    expect(target.textContent).not.toContain('第二答')
    expect(target.querySelectorAll('.user-bubble')).toHaveLength(1)
    expect(target.querySelector('.user-bubble')?.textContent).toBe('修改后的第一问')
  })
})
