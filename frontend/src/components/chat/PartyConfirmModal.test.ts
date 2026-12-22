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

function roomTypeButton(label: string): HTMLButtonElement {
  const button = Array.from(document.querySelectorAll<HTMLButtonElement>('.room-type'))
    .find((item) => item.textContent?.trim() === label)
  if (!button) throw new Error(`找不到房型按钮：${label}`)
  return button
}

afterEach(() => {
  while (mounted.length) mounted.pop()!.unmount()
  document.body.innerHTML = ''
  vi.restoreAllMocks()
})

describe('PartyConfirmModal', () => {
  it('renders as a modal dialog, bounds travelers between 1 and 9, and emits the confirmation summary', async () => {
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
    expect(document.querySelector('.party-feedback')).toBeNull()
    expect(document.querySelector('.party-value')?.textContent).toBe('1 人')
    expect(document.querySelector('.party-summary')?.textContent).toBe('同行 1 人 · 1 间大床房')
    expect(buttonByLabel('减少人数').disabled).toBe(true)
    expect(roomTypeButton('大床房').getAttribute('aria-pressed')).toBe('true')
    expect(roomTypeButton('双床房').getAttribute('aria-pressed')).toBe('false')

    for (let index = 0; index < 12; index += 1) {
      buttonByLabel('增加人数').click()
      await nextTick()
    }
    expect(document.querySelector('.party-value')?.textContent).toBe('9 人')
    expect(buttonByLabel('增加人数').disabled).toBe(true)
    expect(buttonByLabel('减少人数').disabled).toBe(false)
    expect(document.querySelector('.party-summary')?.textContent).toBe('同行 9 人 · 5 间大床房')

    roomTypeButton('双床房').click()
    await nextTick()
    expect(roomTypeButton('双床房').getAttribute('aria-pressed')).toBe('true')
    expect(document.querySelector('.party-summary')?.textContent).toBe('同行 9 人 · 5 间双床房')

    document.querySelector<HTMLButtonElement>('.party-confirm')!.click()
    await nextTick()
    expect(onAnswer).toHaveBeenCalledOnce()
    expect(onAnswer).toHaveBeenCalledWith('同行 9 人 · 5 间双床房')
    expect(onDismiss).not.toHaveBeenCalled()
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
    expect(roomTypeButton('双床房').getAttribute('aria-pressed')).toBe('true')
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
    expect(roomTypeButton('大床房').disabled).toBe(true)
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
