// @vitest-environment happy-dom

import { createApp, nextTick } from 'vue'
import { afterEach, describe, expect, it, vi } from 'vitest'
import Composer from './shell/Composer.vue'
import MessageList from './chat/MessageList.vue'
import { emptyChatState, type ChatItem } from '../types/chat'

const mounted: Array<ReturnType<typeof createApp>> = []

type NeedInput = Extract<ChatItem, { kind: 'need_input' }>

function question(overrides: Partial<NeedInput> = {}): NeedInput {
  return {
    id: 'need-1',
    kind: 'need_input',
    question: '这次去成都，想先定哪种玩法？',
    options: [
      '轻松城市漫游｜宽窄巷子、春熙路、人民公园，节奏轻松',
      '经典景点打卡｜都江堰、青城山、大熊猫基地',
      '美食主题路线｜火锅、串串、苍蝇馆子，重点找吃的',
    ],
    field: 'route_preferences',
    inputType: 'text',
    ...overrides,
  }
}

function mountComposer(
  prompt: NeedInput = question(),
  listeners: Record<string, (...args: never[]) => unknown> = {},
) {
  const target = document.createElement('div')
  document.body.appendChild(target)
  const app = createApp(Composer as never, {
    modelValue: '',
    question: prompt,
    ...listeners,
  })
  app.mount(target)
  mounted.push(app)
  return target
}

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

afterEach(() => {
  while (mounted.length) mounted.pop()!.unmount()
  document.body.innerHTML = ''
  vi.restoreAllMocks()
})

describe('DecisionCard inside Composer', () => {
  it('renders numbered radio options, selects the first recommendation, and shows descriptions', () => {
    const root = mountComposer()

    const options = root.querySelectorAll<HTMLButtonElement>('[role="radio"]')
    expect(options).toHaveLength(3)
    expect(options[0].getAttribute('aria-checked')).toBe('true')
    expect(options[1].getAttribute('aria-checked')).toBe('false')
    expect(options[0].textContent).toContain('轻松城市漫游')
    expect(options[0].textContent).toContain('宽窄巷子、春熙路、人民公园，节奏轻松')
    expect(options[0].textContent).toContain('推荐')
    expect(root.querySelectorAll('.recommended')).toHaveLength(1)
    expect(root.querySelectorAll('.option-description')).toHaveLength(3)
    expect(Array.from(root.querySelectorAll('.option-description')).map(
      (item) => item.textContent?.trim(),
    )).toEqual([
      '宽窄巷子、春熙路、人民公园，节奏轻松',
      '都江堰、青城山、大熊猫基地',
      '火锅、串串、苍蝇馆子，重点找吃的',
    ])
  })

  it('renders the question title without a question-mark icon', () => {
    const root = mountComposer()

    expect(root.querySelector('.decision-question')?.textContent).toContain('这次去成都')
    expect(root.querySelectorAll('.decision-question svg')).toHaveLength(0)
  })

  it('sits directly above the composer box and submits an option once', async () => {
    const onAnswer = vi.fn()
    const root = mountComposer(question(), { onAnswer })
    const card = root.querySelector('.composer > .composer-question')
    expect(card).toBeTruthy()
    expect(card?.nextElementSibling?.classList.contains('composer-box')).toBe(true)

    const options = root.querySelectorAll<HTMLButtonElement>('[role="radio"]')
    options[1].click()
    await nextTick()
    expect(onAnswer).not.toHaveBeenCalled()

    const submit = root.querySelector<HTMLButtonElement>('.decision-submit')!
    submit.click()
    submit.click()
    await nextTick()

    expect(onAnswer).toHaveBeenCalledTimes(1)
    expect(onAnswer).toHaveBeenCalledWith(question().options[1])
  })

  it('prefers trimmed free text, restores the recommendation when cleared, and supports Enter', async () => {
    const onAnswer = vi.fn()
    const root = mountComposer(question(), { onAnswer })
    const input = root.querySelector<HTMLInputElement>('input[placeholder="输入你的回答"]')!

    setInputValue(input, '  我想吃火锅  ')
    await nextTick()
    expect(Array.from(root.querySelectorAll('[role="radio"]')).every(
      (option) => option.getAttribute('aria-checked') === 'false',
    )).toBe(true)
    input.dispatchEvent(new KeyboardEvent('keydown', {
      key: 'Enter',
      bubbles: true,
      cancelable: true,
    }))
    await nextTick()
    expect(onAnswer).toHaveBeenCalledWith('我想吃火锅')

    const secondAnswer = vi.fn()
    const secondRoot = mountComposer(question(), { onAnswer: secondAnswer })
    const secondInput = secondRoot.querySelector<HTMLInputElement>('input[placeholder="输入你的回答"]')!
    setInputValue(secondInput, 'x')
    await nextTick()
    setInputValue(secondInput, '')
    await nextTick()
    expect(secondRoot.querySelector('[role="radio"]')?.getAttribute('aria-checked')).toBe('true')
  })

  it('selects a bounded ISO date from the calendar and submits only after the card submit', async () => {
    const onAnswer = vi.fn()
    const root = mountComposer(question({
      question: '哪天出发？',
      options: [],
      inputType: 'date',
      min: '2026-12-21',
      max: '2027-12-21',
    }), { onAnswer })
    const submit = root.querySelector<HTMLButtonElement>('.decision-submit')!
    const trigger = root.querySelector<HTMLButtonElement>('button[aria-label="日期"]')!

    expect(root.querySelector('.answer-row')).toBeNull()
    expect(root.querySelector('[role="radio"]')).toBeNull()
    expect(root.querySelector('input[type="date"]')).toBeNull()
    expect(trigger.textContent).toContain('添加日期')
    expect(trigger.getAttribute('aria-expanded')).toBe('false')
    expect(submit.disabled).toBe(true)

    trigger.click()
    await nextTick()
    expect(root.querySelector('.date-range-calendar')).toBeTruthy()
    expect(trigger.getAttribute('aria-expanded')).toBe('true')
    const belowMin = root.querySelector<HTMLButtonElement>('[data-date="2026-12-20"]')!
    expect(belowMin.disabled).toBe(true)
    belowMin.click()
    await nextTick()
    expect(submit.disabled).toBe(true)

    const chosen = root.querySelector<HTMLButtonElement>('[data-date="2026-12-24"]')!
    expect(chosen.disabled).toBe(false)
    chosen.click()
    await nextTick()
    expect(submit.disabled).toBe(false)
    expect(trigger.textContent).toContain('2026-12-24')
    root.querySelector<HTMLButtonElement>('.calendar-done')!.click()
    await nextTick()
    expect(root.querySelector('.date-range-calendar')).toBeNull()
    expect(onAnswer).not.toHaveBeenCalled()

    submit.click()
    await nextTick()
    expect(onAnswer).toHaveBeenCalledWith('2026-12-24')
  })

  it('selects a date range in order, restarts when clicking earlier, and submits both ISO dates', async () => {
    const onAnswer = vi.fn()
    const root = mountComposer(question({
      question: '哪天出发、哪天返程？',
      options: [],
      inputType: 'date_range',
      min: '2026-12-21',
      max: '2027-12-21',
    }), { onAnswer })
    const submit = root.querySelector<HTMLButtonElement>('.decision-submit')!
    const startTrigger = root.querySelector<HTMLButtonElement>('button[aria-label="出发日期"]')!
    const endTrigger = root.querySelector<HTMLButtonElement>('button[aria-label="返程日期"]')!

    expect(root.querySelector('.answer-row')).toBeNull()
    expect(startTrigger.textContent).toContain('添加日期')
    expect(endTrigger.textContent).toContain('添加日期')
    expect(submit.disabled).toBe(true)

    startTrigger.click()
    await nextTick()
    root.querySelector<HTMLButtonElement>('[data-date="2026-12-25"]')!.click()
    await nextTick()
    expect(startTrigger.textContent).toContain('2026-12-25')
    expect(endTrigger.textContent).toContain('添加日期')
    expect(submit.disabled).toBe(true)

    root.querySelector<HTMLButtonElement>('[data-date="2026-12-24"]')!.click()
    await nextTick()
    expect(startTrigger.textContent).toContain('2026-12-24')
    expect(endTrigger.textContent).toContain('添加日期')
    expect(submit.disabled).toBe(true)

    root.querySelector<HTMLButtonElement>('[data-date="2026-12-27"]')!.click()
    await nextTick()
    expect(endTrigger.textContent).toContain('2026-12-27')
    expect(submit.disabled).toBe(false)
    expect(root.querySelector('.calendar-day.range-start')?.getAttribute('data-date')).toBe('2026-12-24')
    expect(root.querySelector('.calendar-day.range-end')?.getAttribute('data-date')).toBe('2026-12-27')
    expect(root.querySelectorAll('.calendar-day.in-range').length).toBeGreaterThanOrEqual(4)
    root.querySelector<HTMLButtonElement>('.calendar-done')!.click()
    await nextTick()
    submit.click()
    await nextTick()
    expect(onAnswer).toHaveBeenCalledWith('2026-12-24 至 2026-12-27')
  })

  it('emits dismiss from the close control', async () => {
    const onDismiss = vi.fn()
    const root = mountComposer(question(), { onDismiss })

    root.querySelector<HTMLButtonElement>('button[aria-label="关闭"]')!.click()
    await nextTick()

    expect(onDismiss).toHaveBeenCalledTimes(1)
  })
})

describe('MessageList decision cards', () => {
  it('does not render a need-input card in the message flow', () => {
    const root = mountMessageList([question()])

    expect(root.querySelector('.decision-card')).toBeNull()
    expect(root.textContent).not.toContain('这次去成都，想先定哪种玩法？')
  })

  it('keeps confirmation in the message flow with two options and no recommendation', async () => {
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
