// @vitest-environment happy-dom

import { createApp } from 'vue'
import { afterEach, describe, expect, it, vi } from 'vitest'
import AssistantMessage from './chat/AssistantMessage.vue'
import UserBubble from './chat/UserBubble.vue'
import Composer from './shell/Composer.vue'

const mounted: Array<ReturnType<typeof createApp>> = []

function mount(component: unknown, props: Record<string, unknown>) {
  const target = document.createElement('div')
  document.body.appendChild(target)
  const app = createApp(component as never, props)
  app.mount(target)
  mounted.push(app)
  return target
}

afterEach(() => {
  while (mounted.length) mounted.pop()!.unmount()
  document.body.innerHTML = ''
  vi.restoreAllMocks()
})

describe('message actions', () => {
  it('shows copy and time on user and assistant messages, and retry on assistant messages', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined)
    Object.defineProperty(navigator, 'clipboard', {
      configurable: true,
      value: { writeText },
    })
    const onRetry = vi.fn()
    const user = mount(UserBubble, {
      text: '查上海酒店',
      initial: 'X',
      createdAt: '2026-12-10T08:30:00',
    })
    const assistant = mount(AssistantMessage, {
      text: '找到三家酒店。',
      createdAt: '2026-12-10T08:31:00',
      retryText: '查上海酒店',
      onRetry,
    })

    expect(user.querySelector('time')?.textContent).toMatch(/\d{2}:\d{2}/)
    expect(assistant.querySelector('time')?.textContent).toMatch(/\d{2}:\d{2}/)
    const retry = [...assistant.querySelectorAll('button')]
      .find((button) => button.textContent?.includes('重试'))
    retry!.click()
    expect(onRetry).toHaveBeenCalledWith('查上海酒店')

    const copy = [...assistant.querySelectorAll('button')]
      .find((button) => button.textContent?.includes('复制'))
    copy!.click()
    await Promise.resolve()
    expect(writeText).toHaveBeenCalledWith('找到三家酒店。')
  })

  it('does not list disabled or disconnected plugins in the slash menu', async () => {
    const root = mount(Composer, {
      modelValue: '',
      plugins: [
        { id: 'disabled', name: '天翼出行', enabled: false, connected: true, requires_auth: true },
        { id: 'offline', name: '离线插件', enabled: true, connected: false, requires_auth: true },
        { id: 'ready', name: '可用插件', enabled: true, connected: true, requires_auth: true },
      ],
    })
    const textarea = root.querySelector('textarea')!
    textarea.value = '/'
    textarea.dispatchEvent(new Event('input', { bubbles: true }))
    await Promise.resolve()
    await Promise.resolve()

    const menu = root.querySelector('.slash-menu')
    expect(menu?.textContent).toContain('可用插件')
    expect(menu?.textContent).not.toContain('天翼出行')
    expect(menu?.textContent).not.toContain('离线插件')
  })
})
