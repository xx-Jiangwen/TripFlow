// @vitest-environment happy-dom

import { createApp } from 'vue'
import { afterEach, describe, expect, it, vi } from 'vitest'
import App from '../App.vue'

const mounted: Array<ReturnType<typeof createApp>> = []

async function flush() {
  for (let index = 0; index < 6; index += 1) await Promise.resolve()
  await new Promise((resolve) => setTimeout(resolve, 0))
  for (let index = 0; index < 4; index += 1) await Promise.resolve()
}

function reply(body: unknown): Promise<Response> {
  return Promise.resolve({
    ok: true,
    status: 200,
    json: async () => JSON.parse(JSON.stringify(body)),
  } as Response)
}

afterEach(() => {
  while (mounted.length) mounted.pop()!.unmount()
  document.body.innerHTML = ''
  if (globalThis.localStorage) globalThis.localStorage.clear()
  vi.restoreAllMocks()
})

describe('conversation question dock', () => {
  it('replaces the composer with the docked card while keeping the disclaimer', async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input)
      if (url === '/api/auth/me') return reply({ user_id: 'u1', email: 'u1@example.com' })
      if (url === '/api/agent/conversations') {
        return reply({
          conversations: [{
            id: 'conversation-dock',
            title: '日期讨论',
            updated_at: '2026-12-22T08:00:00',
            topic_count: 1,
            has_pending: true,
          }],
        })
      }
      if (url === '/api/plugins') return reply({ plugins: [] })
      if (url === '/api/agent/conversations/conversation-dock') {
        return reply({
          id: 'conversation-dock',
          title: '日期讨论',
          topics: [{ id: 'topic-1', title: '日期讨论', trip_id: null }],
          locks: [],
          paused_task: null,
          messages: [],
          pending_need_input: {
            question: '哪天出发、哪天返程？只认出了返程日期 1月15日，还缺出发日期。',
            options: [],
            slot: 'route_date_range',
            input_type: 'date_range',
            min: '2026-12-22',
            max: '2027-12-22',
          },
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

    const dock = target.querySelector('.question-dock')
    expect(dock?.querySelector('.decision-card')).toBeTruthy()
    expect(dock?.querySelector('.decision-question')?.textContent).toContain(
      '只认出了返程日期 1月15日，还缺出发日期',
    )
    expect(dock?.querySelector('button[aria-label="出发日期"]')).toBeTruthy()
    expect(dock?.querySelector('button[aria-label="返程日期"]')).toBeTruthy()
    expect(target.querySelector('.messages-inner .decision-card')).toBeNull()
    expect(dock?.querySelector('.decision-disclaimer')?.textContent).toBe(
      '内容由 AI 生成，请核实重要信息',
    )
    expect(
      target.querySelector<HTMLElement>('.conversation-view .composer-shell')?.style.display,
    ).toBe('none')
  })
})
