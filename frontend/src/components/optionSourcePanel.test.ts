// @vitest-environment happy-dom

import { createApp, nextTick } from 'vue'
import { afterEach, describe, expect, it, vi } from 'vitest'
import OptionSourcePanel from './panels/OptionSourcePanel.vue'
import panelSource from './panels/OptionSourcePanel.vue?raw'
import type { ChatItem } from '../types/chat'

const mounted: Array<ReturnType<typeof createApp>> = []

afterEach(() => {
  while (mounted.length) mounted.pop()!.unmount()
  document.body.innerHTML = ''
  vi.restoreAllMocks()
})

describe('OptionSourcePanel', () => {
  it('keeps a mobile-visible close control that emits close without changing the question', async () => {
    const onClose = vi.fn()
    const question: Extract<ChatItem, { kind: 'need_input' }> = {
      id: 'need-source',
      kind: 'need_input',
      question: '怎么玩？',
      options: ['慢游'],
      inputType: 'text',
    }
    const target = document.createElement('div')
    const app = createApp(OptionSourcePanel, {
      question,
      selectedIndex: 0,
      onClose,
    })
    app.mount(target)
    mounted.push(app)

    const close = target.querySelector<HTMLButtonElement>('.panel-close')!
    expect(close.getAttribute('aria-label')).toBe('关闭选项来源')
    close.click()
    await nextTick()
    expect(onClose).toHaveBeenCalledOnce()
    expect(question.question).toBe('怎么玩？')

    const mobileRule = panelSource.match(/@media \(max-width: 860px\) \{([\s\S]*?)\n\}/)?.[1] || ''
    expect(mobileRule).toContain('.panel-expand { display: none; }')
    expect(mobileRule).not.toContain('.panel-close { display: none; }')
  })
})
