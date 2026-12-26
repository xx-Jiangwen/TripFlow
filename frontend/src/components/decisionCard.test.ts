// @vitest-environment happy-dom

import { createApp, nextTick } from 'vue'
import { afterEach, describe, expect, it, vi } from 'vitest'
import ConfirmDock from './chat/ConfirmDock.vue'
import MessageList from './chat/MessageList.vue'
import QuestionDock from './chat/QuestionDock.vue'
import decisionCardSource from './chat/DecisionCard.vue?raw'
import { emptyChatState, type ChatItem } from '../types/chat'

const mounted: Array<ReturnType<typeof createApp>> = []

type NeedInput = Extract<ChatItem, { kind: 'need_input' }>
type ConfirmRequest = Extract<ChatItem, { kind: 'confirm' }>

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

function mountQuestion(
  prompt: NeedInput = question(),
  listeners: Record<string, (...args: never[]) => unknown> = {},
) {
  const target = document.createElement('div')
  document.body.appendChild(target)
  const app = createApp(QuestionDock as never, {
    question: prompt,
    ...listeners,
  })
  app.mount(target)
  mounted.push(app)
  return target
}

function mountMessageList(feed: ChatItem[], listeners: Record<string, unknown> = {}) {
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

function mountConfirm(
  confirm: ConfirmRequest,
  listeners: Record<string, (...args: never[]) => unknown> = {},
) {
  const target = document.createElement('div')
  document.body.appendChild(target)
  const app = createApp(ConfirmDock as never, {
    confirm,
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

describe('DecisionCard inside MessageList', () => {
  it('renders numbered radio options, selects the first recommendation, and shows descriptions', () => {
    const root = mountQuestion()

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
    const card = root.querySelector<HTMLElement>('.decision-card')!
    const header = card.querySelector<HTMLElement>('.decision-header')!
    const optionsArea = card.querySelector<HTMLElement>('.decision-options')!
    const submit = card.querySelector<HTMLElement>('.decision-submit')!
    const cardStyles = decisionCardSource.match(/\.decision-card\s*\{([^}]*)\}/)?.[1] || ''
    const optionStyles = decisionCardSource.match(/\.decision-options\s*\{([^}]*)\}/)?.[1] || ''
    const answerFocusStyles = decisionCardSource.match(
      /\.answer-row input:focus,\s*\.answer-row input:focus-visible\s*\{([^}]*)\}/,
    )?.[1] || ''
    expect(cardStyles).toContain('display: flex')
    expect(cardStyles).toContain('max-height: var(--card-max-h, none)')
    expect(optionStyles).toContain('min-height: 0')
    expect(optionStyles).toContain('overflow-y: auto')
    expect(answerFocusStyles).toContain('outline: 0')
    expect(answerFocusStyles).toContain('box-shadow: none')
    expect(optionsArea.contains(header)).toBe(false)
    expect(optionsArea.contains(submit)).toBe(false)
  })

  it('renders the question bubble icon and header controls', () => {
    const root = mountQuestion()
    const icon = root.querySelector('.decision-question-icon')

    expect(root.querySelector('.decision-question')?.textContent).toContain('这次去成都')
    expect(icon).toBeTruthy()
    expect(icon?.classList.contains('lucide-message-circle-question')).toBe(true)
    expect(root.querySelector('button[aria-label="收起"]')).toBeTruthy()
    expect(root.querySelector('button[aria-label="关闭"]')).toBeTruthy()
  })

  it('collapses to the header and expands the same card again', async () => {
    const root = mountQuestion()
    const body = root.querySelector<HTMLFormElement>('.decision-body')!
    const collapse = root.querySelector<HTMLButtonElement>('button[aria-label="收起"]')!

    expect(collapse.getAttribute('aria-expanded')).toBe('true')
    expect(body.style.display).not.toBe('none')

    collapse.click()
    await nextTick()
    const expand = root.querySelector<HTMLButtonElement>('button[aria-label="展开"]')!
    expect(expand.getAttribute('aria-expanded')).toBe('false')
    expect(body.style.display).toBe('none')
    expect(root.querySelector('.decision-header')).toBeTruthy()

    expand.click()
    await nextTick()
    expect(root.querySelector('button[aria-label="收起"]')?.getAttribute('aria-expanded')).toBe('true')
    expect(body.style.display).not.toBe('none')
  })

  it('renders in the dock and submits an option once', async () => {
    const onAnswer = vi.fn()
    const onSelectOption = vi.fn()
    const root = mountQuestion(question(), { onAnswer, onSelectOption })
    const card = root.querySelector('.question-dock > .docked-question-card')
    expect(card).toBeTruthy()
    expect(root.querySelector('.composer')).toBeNull()

    const options = root.querySelectorAll<HTMLButtonElement>('[role="radio"]')
    options[1].click()
    await nextTick()
    expect(onSelectOption).toHaveBeenCalledWith(1)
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
    const root = mountQuestion(question(), { onAnswer })
    const input = root.querySelector<HTMLInputElement>('input[placeholder="输入你的想法"]')!
    const icon = root.querySelector('.answer-row .decision-answer-icon')
    expect(icon?.classList.contains('lucide-pencil')).toBe(true)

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
    const secondRoot = mountQuestion(question(), { onAnswer: secondAnswer })
    const secondInput = secondRoot.querySelector<HTMLInputElement>('input[placeholder="输入你的想法"]')!
    setInputValue(secondInput, 'x')
    await nextTick()
    setInputValue(secondInput, '')
    await nextTick()
    expect(secondRoot.querySelector('[role="radio"]')?.getAttribute('aria-checked')).toBe('true')
  })

  it('selects a bounded ISO date from the calendar and submits only after the card submit', async () => {
    const onAnswer = vi.fn()
    const root = mountQuestion(question({
      question: '哪天出发？',
      options: [],
      inputType: 'date',
      min: '2026-12-21',
      max: '2027-12-21',
    }), { onAnswer })
    const submit = root.querySelector<HTMLButtonElement>('.decision-submit')!
    const trigger = root.querySelector<HTMLButtonElement>('button[aria-label="日期"]')!

    const freeInput = root.querySelector<HTMLInputElement>('.answer-row input')!
    expect(freeInput.placeholder).toBe('输入你的想法，例如：1月10日')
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
    const root = mountQuestion(question({
      question: '哪天出发、哪天返程？',
      options: [],
      inputType: 'date_range',
      min: '2026-12-21',
      max: '2027-12-21',
    }), { onAnswer })
    const submit = root.querySelector<HTMLButtonElement>('.decision-submit')!
    const startTrigger = root.querySelector<HTMLButtonElement>('button[aria-label="出发日期"]')!
    const endTrigger = root.querySelector<HTMLButtonElement>('button[aria-label="返程日期"]')!

    expect(root.querySelector<HTMLInputElement>('.answer-row input')?.placeholder).toBe(
      '输入你的想法，例如：1月10日出发，1月15日返程',
    )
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

  it.each([
    ['date', '明天出发', '输入你的想法，例如：1月10日'],
    ['date_range', '下周五出发，下周日回', '输入你的想法，例如：1月10日出发，1月15日返程'],
  ] as const)('submits free text for a %s card', async (inputType, text, placeholder) => {
    const onAnswer = vi.fn()
    const root = mountQuestion(question({
      question: '选择日期',
      options: [],
      inputType,
      min: '2026-12-21',
      max: '2027-12-21',
    }), { onAnswer })
    const input = root.querySelector<HTMLInputElement>('.answer-row input')!

    expect(input.placeholder).toBe(placeholder)
    setInputValue(input, `  ${text}  `)
    await nextTick()
    root.querySelector<HTMLButtonElement>('.decision-submit')!.click()
    await nextTick()

    expect(onAnswer).toHaveBeenCalledWith(text)
  })

  it('uses whichever the user edits last between free text and the calendar', async () => {
    const calendarThenText = vi.fn()
    const firstRoot = mountQuestion(question({
      question: '哪天出发？',
      options: [],
      inputType: 'date',
      min: '2026-12-21',
      max: '2027-12-21',
    }), { onAnswer: calendarThenText })

    firstRoot.querySelector<HTMLButtonElement>('button[aria-label="日期"]')!.click()
    await nextTick()
    firstRoot.querySelector<HTMLButtonElement>('[data-date="2026-12-24"]')!.click()
    await nextTick()
    setInputValue(
      firstRoot.querySelector<HTMLInputElement>('.answer-row input')!,
      '改成下周一',
    )
    await nextTick()
    firstRoot.querySelector<HTMLButtonElement>('.decision-submit')!.click()
    await nextTick()
    expect(calendarThenText).toHaveBeenCalledWith('改成下周一')

    const textThenCalendar = vi.fn()
    const secondRoot = mountQuestion(question({
      question: '哪天出发？',
      options: [],
      inputType: 'date',
      min: '2026-12-21',
      max: '2027-12-21',
    }), { onAnswer: textThenCalendar })
    const secondInput = secondRoot.querySelector<HTMLInputElement>('.answer-row input')!
    setInputValue(secondInput, '下周一')
    await nextTick()
    expect(secondInput.value).toBe('下周一')

    secondRoot.querySelector<HTMLButtonElement>('button[aria-label="日期"]')!.click()
    await nextTick()
    secondRoot.querySelector<HTMLButtonElement>('[data-date="2026-12-25"]')!.click()
    await nextTick()
    expect(secondInput.value).toBe('')
    secondRoot.querySelector<HTMLButtonElement>('.decision-submit')!.click()
    await nextTick()
    expect(textThenCalendar).toHaveBeenCalledWith('2026-12-25')
  })

  it.each([
    ['date_range', '哪天出发、哪天返程？只认出了返程日期 1月15日，还缺出发日期。', 'route_date_range'],
    ['date', '哪天返程？返程日期不能早于出发日期，请重新选择。', 'route_end_date'],
    ['text', '想去哪些城市？暂不支持「浙江省上海市」作为目的地，请换一个城市。', 'route_destinations'],
  ] as const)('renders backend validation feedback for %s questions and accepts a correction', async (inputType, feedback, field) => {
    const onAnswer = vi.fn()
    const root = mountQuestion(question({
      question: feedback,
      options: [],
      inputType,
      field,
      min: '2026-12-21',
      max: '2027-12-21',
    }), { onAnswer })

    expect(root.querySelector('.decision-question')?.textContent).toContain(feedback)
    if (inputType === 'date_range') {
      expect(root.querySelector('button[aria-label="出发日期"]')).toBeTruthy()
      expect(root.querySelector('button[aria-label="返程日期"]')).toBeTruthy()
    } else if (inputType === 'date') {
      expect(root.querySelector('button[aria-label="日期"]')).toBeTruthy()
    }

    const input = root.querySelector<HTMLInputElement>('.answer-row input')!
    const correction = inputType === 'date_range'
      ? '2027-01-10 至 2027-01-15'
      : inputType === 'date' ? '2027-01-10' : '杭州、南京'
    setInputValue(input, correction)
    await nextTick()
    root.querySelector<HTMLButtonElement>('.decision-submit')!.click()
    await nextTick()
    expect(onAnswer).toHaveBeenCalledWith(correction)
  })

  it('disables out-of-bounds dates in range mode while forwarding typed text for backend validation', async () => {
    const onAnswer = vi.fn()
    const root = mountQuestion(question({
      question: '哪天出发、哪天返程？',
      options: [],
      inputType: 'date_range',
      min: '2030-01-15',
      max: '2030-02-05',
    }), { onAnswer })

    root.querySelector<HTMLButtonElement>('button[aria-label="出发日期"]')!.click()
    await nextTick()
    expect(root.querySelector<HTMLButtonElement>('[data-date="2030-01-14"]')!.disabled).toBe(true)
    expect(root.querySelector<HTMLButtonElement>('[data-date="2030-02-06"]')!.disabled).toBe(true)
    expect(root.querySelector<HTMLButtonElement>('[data-date="2030-01-15"]')!.disabled).toBe(false)
    expect(root.querySelector<HTMLButtonElement>('[data-date="2030-02-05"]')!.disabled).toBe(false)

    const input = root.querySelector<HTMLInputElement>('.answer-row input')!
    setInputValue(input, '2030-02-05 至 2030-02-01')
    await nextTick()
    root.querySelector<HTMLButtonElement>('.decision-submit')!.click()
    await nextTick()
    expect(onAnswer).toHaveBeenCalledWith('2030-02-05 至 2030-02-01')
  })

  it('scrolls the open calendar popover into the nearest scroll viewport', async () => {
    const original = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'scrollIntoView')
    const scrolled: HTMLElement[] = []
    Object.defineProperty(HTMLElement.prototype, 'scrollIntoView', {
      configurable: true,
      value(this: HTMLElement) {
        scrolled.push(this)
      },
    })
    try {
      const root = mountQuestion(question({
        question: '哪天出发？',
        options: [],
        inputType: 'date',
        min: '2026-12-21',
        max: '2027-12-21',
      }))

      root.querySelector<HTMLButtonElement>('button[aria-label="日期"]')!.click()
      await nextTick()
      await nextTick()

      expect(scrolled).toHaveLength(1)
      expect(scrolled[0].classList.contains('calendar-popover')).toBe(true)
    } finally {
      if (original) {
        Object.defineProperty(HTMLElement.prototype, 'scrollIntoView', original)
      } else {
        delete (HTMLElement.prototype as unknown as Record<string, unknown>).scrollIntoView
      }
    }
  })

  it('emits dismiss from the close control', async () => {
    const onDismiss = vi.fn()
    const root = mountQuestion(question(), { onDismiss })

    root.querySelector<HTMLButtonElement>('button[aria-label="关闭"]')!.click()
    await nextTick()

    expect(onDismiss).toHaveBeenCalledTimes(1)
  })

  it('emits dismiss from the skip button', async () => {
    const onAnswer = vi.fn()
    const onDismiss = vi.fn()
    const root = mountQuestion(question(), { onAnswer, onDismiss })

    const skip = root.querySelector<HTMLButtonElement>('.decision-skip')!
    expect(skip.textContent?.trim()).toBe('跳过')
    skip.click()
    await nextTick()

    expect(onDismiss).toHaveBeenCalledTimes(1)
    expect(onAnswer).not.toHaveBeenCalled()
  })
})

describe('MessageList decision cards', () => {
  it('does not render a need-input card in the message flow', () => {
    const root = mountMessageList([question()])

    expect(root.querySelector('.decision-card')).toBeNull()
    expect(root.textContent).not.toContain('这次去成都，想先定哪种玩法？')
  })

  it('does not render a confirmation card in the message flow', () => {
    const root = mountMessageList([{
      id: 'confirm-1',
      kind: 'confirm',
      plugin: 'demo',
      tool: 'write',
      args: { city: '东京' },
      callId: 'call-1',
    }])

    expect(root.querySelector('.decision-card')).toBeNull()
    expect(root.textContent).not.toContain('需要你确认')
  })
})

describe('ConfirmDock', () => {
  it('renders a generic confirmation in the dock and emits approval once', async () => {
    const onConfirm = vi.fn()
    const root = mountConfirm({
      id: 'confirm-1',
      kind: 'confirm',
      plugin: 'demo',
      tool: 'write',
      args: { city: '东京' },
      callId: 'call-1',
    }, { onConfirm })

    expect(root.querySelector('.decision-dock.confirm-dock > .docked-confirm-card')).toBeTruthy()
    expect(root.querySelector('.decision-question')?.textContent).toContain('需要你确认')
    const options = root.querySelectorAll<HTMLButtonElement>('[role="radio"]')
    expect(Array.from(options).map((option) => option.textContent?.trim())).toEqual([
      '1取消',
      '2确认执行',
    ])
    expect(root.querySelector('.answer-row')).toBeNull()
    expect(root.querySelector('.recommended')).toBeNull()
    expect(root.querySelector('button[aria-label="收起"]')).toBeTruthy()
    expect(root.querySelector('.decision-skip')?.textContent?.trim()).toBe('取消')
    expect(root.querySelector('.decision-detail')?.textContent).toContain('执行 demo · write')
    expect(root.querySelector('.decision-detail')?.textContent).toContain('"city": "东京"')

    options[1].click()
    await nextTick()
    root.querySelector<HTMLButtonElement>('.decision-submit')!.click()
    root.querySelector<HTMLButtonElement>('.decision-submit')!.click()
    await nextTick()

    expect(onConfirm).toHaveBeenCalledTimes(1)
    expect(onConfirm).toHaveBeenCalledWith(true)
  })

  it('uses save copy without exposing the artifact id and maps cancel or close to rejection', async () => {
    const confirm = {
      id: 'confirm-save',
      kind: 'confirm' as const,
      plugin: 'trip-workspace',
      tool: 'save_itinerary',
      args: { artifact_id: 'internal-artifact-id' },
      callId: 'save-1',
    }
    const onCancel = vi.fn()
    const cancelRoot = mountConfirm(confirm, { onConfirm: onCancel })

    expect(cancelRoot.querySelector('.decision-question')?.textContent).toContain('确认保存行程')
    expect(cancelRoot.querySelectorAll('[role="radio"]')[1]?.textContent).toContain('确认保存')
    const detail = cancelRoot.querySelector('.decision-detail')?.textContent || ''
    expect(detail).toContain('保存行程到旅行工作区')
    expect(detail).toContain('确认后才会写入“我的行程”')
    expect(detail).not.toContain('行程卡片：')
    expect(detail).not.toContain('internal-artifact-id')
    expect(cancelRoot.textContent).not.toContain('internal-artifact-id')

    cancelRoot.querySelector<HTMLButtonElement>('.decision-skip')!.click()
    await nextTick()
    expect(onCancel).toHaveBeenCalledTimes(1)
    expect(onCancel).toHaveBeenCalledWith(false)

    const onClose = vi.fn()
    const closeRoot = mountConfirm(confirm, { onConfirm: onClose })
    closeRoot.querySelector<HTMLButtonElement>('button[aria-label="关闭"]')!.click()
    await nextTick()
    expect(onClose).toHaveBeenCalledTimes(1)
    expect(onClose).toHaveBeenCalledWith(false)
  })
})
