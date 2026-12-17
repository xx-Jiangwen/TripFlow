// @vitest-environment happy-dom

import { createApp } from 'vue'
import { afterEach, describe, expect, it, vi } from 'vitest'
import App from '../App.vue'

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

function reply(body: unknown, status = 200): Promise<Response> {
  return Promise.resolve({
    ok: status >= 200 && status < 300,
    status,
    json: async () => JSON.parse(JSON.stringify(body)),
  } as Response)
}

afterEach(() => {
  while (mounted.length) mounted.pop()!.unmount()
  document.body.innerHTML = ''
  if (globalThis.localStorage) globalThis.localStorage.clear()
  vi.restoreAllMocks()
})

describe('conversation preview reopen control', () => {
  it('shows the reopen button after closing the preview and reopens the latest artifact', async () => {
    const artifact = {
      id: 'artifact-1',
      renderer: 'markdown',
      title: '行程结果',
      data: { markdown: '这是结果正文' },
      provenance: { plugin: 'test' },
    }
    const detail = {
      id: 'conversation-1',
      title: '测试对话',
      topics: [{ id: 'topic-1', title: '测试对话', trip_id: null }],
      locks: [],
      paused_task: null,
      messages: [{
        id: 1,
        role: 'assistant',
        text: '结果已经准备好',
        tool_steps: [{
          call_id: 'call-1',
          tool: 'trip_planner',
          status: 'OK',
          artifact,
        }],
      }],
    }
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input)
      if (url === '/api/auth/me') {
        return reply({ user_id: 'u1', email: 'u1@example.com' })
      }
      if (url === '/api/agent/conversations') {
        return reply({
          conversations: [{
            id: 'conversation-1',
            title: '测试对话',
            updated_at: '2026-12-17T08:00:00',
            topic_count: 1,
            has_pending: false,
          }],
        })
      }
      if (url === '/api/plugins') return reply({ plugins: [] })
      if (url === '/api/agent/conversations/conversation-1') return reply(detail)
      throw new Error(`unexpected request ${url}`)
    })
    vi.stubGlobal('fetch', fetchMock)

    const root = mount(App, {})
    await flush()
    root.querySelector<HTMLButtonElement>('.conversation-main')!.click()
    await flush()

    expect(root.querySelector('aside.artifact-panel')).toBeTruthy()
    expect(root.querySelector('button[aria-label="打开结果预览"]')).toBeNull()

    root.querySelector<HTMLButtonElement>('button[aria-label="关闭结果预览"]')!.click()
    await flush()
    expect(root.querySelector('aside.artifact-panel')).toBeNull()
    const reopen = root.querySelector<HTMLButtonElement>('button[aria-label="打开结果预览"]')
    expect(reopen).toBeTruthy()
    expect(reopen?.title).toBe('打开结果预览')

    reopen!.click()
    await flush()
    expect(root.querySelector('aside.artifact-panel')).toBeTruthy()
    expect(root.querySelector('button[aria-label="打开结果预览"]')).toBeNull()
  })
})
