// @vitest-environment happy-dom

import { createApp } from 'vue'
import { afterEach, describe, expect, it, vi } from 'vitest'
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

describe('composer action button', () => {
  it('shows only stop while busy', () => {
    const onStop = vi.fn()
    const root = mount(Composer, {
      modelValue: '继续',
      busy: true,
      onStop,
      onSend: vi.fn(),
    })

    expect(root.querySelectorAll('button[aria-label="发送"]')).toHaveLength(0)
    const stopButtons = root.querySelectorAll<HTMLButtonElement>('button[aria-label="停止生成"]')
    expect(stopButtons).toHaveLength(1)
    expect(root.querySelectorAll('.send')).toHaveLength(1)
    expect(root.querySelector('.send.stop')).toBeTruthy()
    expect(root.textContent).toContain('Enter 发送 · Shift+Enter 换行')

    stopButtons[0].click()
    expect(onStop).toHaveBeenCalledOnce()
  })

  it('shows only send while idle', () => {
    const onSend = vi.fn()
    const root = mount(Composer, {
      modelValue: '继续',
      busy: false,
      onSend,
      onStop: vi.fn(),
    })

    const sendButtons = root.querySelectorAll<HTMLButtonElement>('button[aria-label="发送"]')
    expect(sendButtons).toHaveLength(1)
    expect(root.querySelectorAll('button[aria-label="停止生成"]')).toHaveLength(0)
    expect(root.querySelectorAll('.send')).toHaveLength(1)
    expect(root.querySelector('.send.stop')).toBeNull()

    sendButtons[0].click()
    expect(onSend).toHaveBeenCalledWith('继续')
  })

  it('does not render interactive question cards above the input', () => {
    const root = mount(Composer, {
      modelValue: '',
      busy: false,
      onSend: vi.fn(),
      onStop: vi.fn(),
    })

    expect(root.querySelector('.composer-question')).toBeNull()
    expect(root.querySelector('.decision-card')).toBeNull()
  })
})
