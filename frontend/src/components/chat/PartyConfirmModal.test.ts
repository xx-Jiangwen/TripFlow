// @vitest-environment happy-dom

import { createApp, nextTick } from 'vue'
import { afterEach, describe, expect, it, vi } from 'vitest'
import PartyConfirmModal from './PartyConfirmModal.vue'

const mounted: Array<ReturnType<typeof createApp>> = []

function mountModal(
  question: Record<string, unknown>,
  props: Record<string, unknown> = {},
  listeners: Record<string, (...args: never[]) => unknown> = {},
) {
  const target = document.createElement('div')
  document.body.appendChild(target)
  const app = createApp(PartyConfirmModal as never, {
    question,
    ...props,
    ...listeners,
  })
  app.mount(target)
  mounted.push(app)
  return target
}

function buttonByLabel(label: string): HTMLButtonElement {
  const button = document.querySelector<HTMLButtonElement>(`button[aria-label="${label}"]`)
  if (!button) throw new Error(`找不到按钮：${label}`)
  return button
}

function roomTypeInput(): HTMLInputElement {
  const input = document.querySelector<HTMLInputElement>('.room-type-input')
  if (!input) throw new Error('找不到房型输入框')
  return input
}

function typeRoomType(value: string) {
  const input = roomTypeInput()
  input.value = value
  input.dispatchEvent(new Event('input', { bubbles: true }))
}

function roomTypeOption(label: string): HTMLButtonElement {
  const button = Array.from(document.querySelectorAll<HTMLButtonElement>('.room-type-option'))
    .find((item) => item.textContent?.trim() === label)
  if (!button) throw new Error(`找不到房型选项：${label}`)
  return button
}

afterEach(() => {
  while (mounted.length) mounted.pop()!.unmount()
  document.body.innerHTML = ''
  vi.restoreAllMocks()
})

describe('PartyConfirmModal', () => {
  it('renders as a modal dialog, bounds travelers, combines typing with a room type dropdown, and emits the confirmation summary', async () => {
    const onAnswer = vi.fn()
    const onDismiss = vi.fn()
    mountModal(
      {
        id: 'party-1',
        question: '确认同行人数和房型',
        travelers: 1,
        roomType: '大床房',
        maxTravelers: 9,
      },
      {},
      { onAnswer, onDismiss },
    )
    await nextTick()

    const dialog = document.querySelector('.party-modal')!
    expect(dialog.getAttribute('role')).toBe('dialog')
    expect(dialog.getAttribute('aria-modal')).toBe('true')
    expect(document.querySelector('#party-modal-title')?.textContent).toBe('同行人数和房型')
    expect(document.querySelector('.party-eyebrow')?.textContent).toBe('酒店环节确认')
    expect(document.querySelector('.party-confirm')?.textContent?.trim()).toBe('确认并继续查询酒店')
    expect(document.querySelector('.party-feedback')).toBeNull()
    expect(document.querySelector('.party-value')?.textContent).toBe('1 人')
    expect(document.querySelector('.party-summary')?.textContent).toBe('同行 1 人 · 1 间大床房')
    expect(buttonByLabel('减少人数').disabled).toBe(true)

    const input = roomTypeInput()
    expect(input.value).toBe('大床房')
    expect(input.getAttribute('role')).toBe('combobox')
    expect(document.querySelector('.room-type-options')).toBeNull()

    input.dispatchEvent(new Event('focus'))
    await nextTick()
    expect(document.querySelector('.room-type-options')).toBeTruthy()
    expect(Array.from(document.querySelectorAll('.room-type-option')).map(
      (option) => option.textContent?.trim(),
    )).toEqual(['大床房', '双床房', '家庭房', '三人间', '套房'])
    expect(roomTypeOption('大床房').getAttribute('aria-selected')).toBe('true')

    for (let index = 0; index < 12; index += 1) {
      buttonByLabel('增加人数').click()
      await nextTick()
    }
    expect(document.querySelector('.party-value')?.textContent).toBe('9 人')
    expect(buttonByLabel('增加人数').disabled).toBe(true)
    expect(buttonByLabel('减少人数').disabled).toBe(false)
    expect(document.querySelector('.party-summary')?.textContent).toBe('同行 9 人 · 5 间大床房')

    roomTypeOption('双床房').click()
    await nextTick()
    expect(roomTypeInput().value).toBe('双床房')
    expect(document.querySelector('.room-type-options')).toBeNull()
    expect(document.querySelector('.party-summary')?.textContent).toBe('同行 9 人 · 5 间双床房')

    document.querySelector<HTMLButtonElement>('.party-confirm')!.click()
    await nextTick()
    expect(onAnswer).toHaveBeenCalledOnce()
    expect(onAnswer).toHaveBeenCalledWith('同行 9 人 · 5 间双床房')
    expect(onDismiss).not.toHaveBeenCalled()
  })

  it('accepts typed custom room types directly and prefills unknown initial room types', async () => {
    const onAnswer = vi.fn()
    mountModal(
      {
        id: 'party-custom-1',
        question: '确认同行人数和房型',
        travelers: 2,
        roomType: '大床房',
        maxTravelers: 9,
      },
      {},
      { onAnswer },
    )
    await nextTick()

    typeRoomType('')
    await nextTick()
    expect(document.querySelector('.party-summary')?.textContent).toBe('同行 2 人 · 1 间')
    expect(document.querySelector<HTMLButtonElement>('.party-confirm')!.disabled).toBe(true)

    typeRoomType('亲子房')
    await nextTick()
    expect(roomTypeInput().value).toBe('亲子房')
    expect(document.querySelector('.party-summary')?.textContent).toBe('同行 2 人 · 1 间亲子房')
    expect(document.querySelector<HTMLButtonElement>('.party-confirm')!.disabled).toBe(false)

    document.querySelector<HTMLButtonElement>('.party-confirm')!.click()
    await nextTick()
    expect(onAnswer).toHaveBeenCalledWith('同行 2 人 · 1 间亲子房')

    while (mounted.length) mounted.pop()!.unmount()
    document.body.innerHTML = ''
    mountModal({
      id: 'party-custom-2',
      question: '确认同行人数和房型',
      travelers: 2,
      roomType: '榻榻米房',
      maxTravelers: 9,
    })
    await nextTick()
    expect(roomTypeInput().value).toBe('榻榻米房')
    expect(document.querySelector('.party-summary')?.textContent).toBe('同行 2 人 · 1 间榻榻米房')
  })

  it('shows retry feedback and emits dismiss on cancel, backdrop click, and Escape', async () => {
    const onDismiss = vi.fn()
    mountModal(
      {
        id: 'party-2',
        question: '没认出人数和房型，请重新选择',
        travelers: 2,
        roomType: '双床房',
        maxTravelers: 9,
      },
      {},
      { onDismiss },
    )
    await nextTick()

    expect(document.querySelector('.party-feedback')?.textContent)
      .toBe('没认出人数和房型，请重新选择')
    expect(document.querySelector('.party-value')?.textContent).toBe('2 人')
    expect(roomTypeInput().value).toBe('双床房')
    expect(document.querySelector('.party-summary')?.textContent).toBe('同行 2 人 · 1 间双床房')

    document.querySelector<HTMLButtonElement>('.party-cancel')!.click()
    await nextTick()
    expect(onDismiss).toHaveBeenCalledTimes(1)

    document.querySelector<HTMLElement>('.party-modal-backdrop')!.click()
    await nextTick()
    expect(onDismiss).toHaveBeenCalledTimes(2)

    window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }))
    await nextTick()
    expect(onDismiss).toHaveBeenCalledTimes(3)
  })

  it('disables controls and ignores dismissal while busy', async () => {
    const onAnswer = vi.fn()
    const onDismiss = vi.fn()
    mountModal(
      {
        id: 'party-3',
        question: '确认同行人数和房型',
        travelers: 1,
        roomType: '大床房',
        maxTravelers: 9,
      },
      { busy: true },
      { onAnswer, onDismiss },
    )
    await nextTick()

    expect(buttonByLabel('减少人数').disabled).toBe(true)
    expect(buttonByLabel('增加人数').disabled).toBe(true)
    expect(roomTypeInput().disabled).toBe(true)
    expect(document.querySelector<HTMLButtonElement>('.room-type-toggle')!.disabled).toBe(true)
    expect(document.querySelector<HTMLButtonElement>('.party-cancel')!.disabled).toBe(true)
    expect(document.querySelector<HTMLButtonElement>('.party-confirm')!.disabled).toBe(true)

    document.querySelector<HTMLButtonElement>('.party-confirm')!.click()
    document.querySelector<HTMLButtonElement>('.party-cancel')!.click()
    window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }))
    await nextTick()
    expect(onAnswer).not.toHaveBeenCalled()
    expect(onDismiss).not.toHaveBeenCalled()
  })
})
