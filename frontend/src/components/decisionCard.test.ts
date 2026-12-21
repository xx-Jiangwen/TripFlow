// @vitest-environment happy-dom

import { createApp, nextTick } from 'vue'
import { afterEach, describe, expect, it, vi } from 'vitest'
import MessageList from './chat/MessageList.vue'
import { emptyChatState, type ChatItem } from '../types/chat'

const mounted: Array<ReturnType<typeof createApp>> = []

function mountMessageList(feed: ChatItem[], listeners: Record<string, (...args: never[]) => unknown> = {}) {
  const target = document.createElement('div')
  document.body.appendChild(target)
  const app = createApp(MessageList as never, {
    state: { ...emptyChatState(), feed },
    locked: {},
    ...listeners,
  })
  app.mount(target)
  mounted.push(app)
  return target
}

function setInputValue(input: HTMLInputElement, value: string) {
  input.value = value
  input.dispatchEvent(new Event('input', { bubbles: true }))
}

const needInputOptions = [
  '轻松城市漫游｜宽窄巷子、春熙路、人民公园，节奏轻松',
  '经典景点打卡｜都江堰、青城山、大熊猫基地',
  '美食主题路线｜火锅、串串、苍蝇馆子，重点找吃的',
]

function needInputFeed(): ChatItem[] {
  return [{
    id: 'need-1',
    kind: 'need_input',
    question: '这次去成都，想先定哪种玩法？',
    options: needInputOptions,
    field: 'theme',
  }]
}

afterEach(() => {
  while (mounted.length) mounted.pop()!.unmount()
  document.body.innerHTML = ''
  vi.restoreAllMocks()
})

describe('DecisionCard through MessageList', () => {
  it('renders numbered radio options, selects the first recommendation, and shows descriptions', () => {
    const root = mountMessageList(needInputFeed(), { onNeedInput: vi.fn() })

    const options = root.querySelectorAll<HTMLButtonElement>('[role="radio"]')
    expect(options).toHaveLength(3)
    expect(options[0].getAttribute('aria-checked')).toBe('true')
    expect(options[1].getAttribute('aria-checked')).toBe('false')
    expect(options[0].textContent).toContain('轻松城市漫游')
    expect(options[0].textContent).toContain('宽窄巷子、春熙路、人民公园，节奏轻松')
    expect(options[0].textContent).toContain('推荐')
    expect(root.querySelectorAll('.recommended')).toHaveLength(1)
  })

  it('only selects on option click and submits the complete original value once', async () => {
    const onNeedInput = vi.fn()
    const root = mountMessageList(needInputFeed(), { onNeedInput })
    const options = root.querySelectorAll<HTMLButtonElement>('[role="radio"]')

    options[1].click()
    await nextTick()

    expect(onNeedInput).not.toHaveBeenCalled()
    expect(options[1].getAttribute('aria-checked')).toBe('true')
    expect(options[0].getAttribute('aria-checked')).toBe('false')

    const submit = root.querySelector<HTMLButtonElement>('.decision-submit')!
    submit.click()
    submit.click()
    await nextTick()

    expect(onNeedInput).toHaveBeenCalledTimes(1)
    expect(onNeedInput).toHaveBeenCalledWith(needInputOptions[1])
  })

  it('clears selection while typing, restores the recommendation when empty, and submits trimmed text', async () => {
    const onNeedInput = vi.fn()
    const root = mountMessageList(needInputFeed(), { onNeedInput })
    const input = root.querySelector<HTMLInputElement>('input[placeholder="输入你的回答"]')!

    setInputValue(input, '  我想吃火锅  ')
    await nextTick()

    expect(Array.from(root.querySelectorAll('[role="radio"]')).every(
      (option) => option.getAttribute('aria-checked') === 'false',
    )).toBe(true)

    root.querySelector<HTMLButtonElement>('.decision-submit')!.click()
    await nextTick()
    expect(onNeedInput).toHaveBeenCalledWith('我想吃火锅')

    setInputValue(input, '')
    await nextTick()
    expect(root.querySelector('[role="radio"]')?.getAttribute('aria-checked')).toBe('true')
  })

  it('submits typed text with Enter', async () => {
    const firstSubmit = vi.fn()
    const firstRoot = mountMessageList(needInputFeed(), { onNeedInput: firstSubmit })
    const firstInput = firstRoot.querySelector<HTMLInputElement>('input')!
    setInputValue(firstInput, '先吃再逛')
    await nextTick()
    firstInput.dispatchEvent(new KeyboardEvent('keydown', {
      key: 'Enter',
      bubbles: true,
      cancelable: true,
    }))
    await nextTick()
    expect(firstSubmit).toHaveBeenCalledTimes(1)
    expect(firstSubmit).toHaveBeenCalledWith('先吃再逛')
  })

  it('keeps typed digits in the input instead of intercepting them as shortcuts', async () => {
    const onNeedInput = vi.fn()
    const root = mountMessageList(needInputFeed(), { onNeedInput })
    const input = root.querySelector<HTMLInputElement>('input')!

    for (const key of ['1', '2']) {
      const event = new KeyboardEvent('keydown', {
        key,
        bubbles: true,
        cancelable: true,
      })
      expect(input.dispatchEvent(event)).toBe(true)
      expect(event.defaultPrevented).toBe(false)
    }
    setInputValue(input, '12')
    await nextTick()

    expect(input.value).toBe('12')
    expect(Array.from(root.querySelectorAll('[role="radio"]')).every(
      (option) => option.getAttribute('aria-checked') === 'false',
    )).toBe(true)
    root.querySelector<HTMLButtonElement>('.decision-submit')!.click()
    await nextTick()
    expect(onNeedInput).toHaveBeenCalledWith('12')
  })

  it('emits dismiss from the close control', async () => {
    const onDismissNeedInput = vi.fn()
    const root = mountMessageList(needInputFeed(), { onDismissNeedInput })

    root.querySelector<HTMLButtonElement>('button[aria-label="关闭"]')!.click()
    await nextTick()

    expect(onDismissNeedInput).toHaveBeenCalledTimes(1)
  })

  it('renders confirmation with two options, no free text or recommendation, and approves from the second option', async () => {
    const onConfirm = vi.fn()
    const root = mountMessageList([{
      id: 'confirm-1',
      kind: 'confirm',
      plugin: 'demo',
      tool: 'write',
      args: { city: '东京' },
      callId: 'call-1',
    }], { onConfirm })

    const options = root.querySelectorAll<HTMLButtonElement>('[role="radio"]')
    expect(options).toHaveLength(2)
    expect(root.querySelector('.answer-row')).toBeNull()
    expect(root.querySelector('.recommended')).toBeNull()
    expect(root.querySelector('.decision-detail')?.textContent)
      .toContain('执行 demo · write')
    expect(root.querySelector('.decision-detail')?.textContent).toContain('"city": "东京"')

    options[1].click()
    await nextTick()
    root.querySelector<HTMLButtonElement>('.decision-submit')!.click()
    await nextTick()

    expect(onConfirm).toHaveBeenCalledTimes(1)
    expect(onConfirm).toHaveBeenCalledWith(true)
  })
})
