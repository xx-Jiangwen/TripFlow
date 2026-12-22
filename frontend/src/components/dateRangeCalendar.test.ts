// @vitest-environment happy-dom

import { createApp, nextTick } from 'vue'
import { afterEach, describe, expect, it, vi } from 'vitest'
import DateRangeCalendar from './chat/DateRangeCalendar.vue'
import dateRangeCalendarSource from './chat/DateRangeCalendar.vue?raw'

const mounted: Array<ReturnType<typeof createApp>> = []

function mount(
  props: Record<string, unknown>,
  listeners: Record<string, (...args: never[]) => unknown> = {},
) {
  const target = document.createElement('div')
  document.body.appendChild(target)
  const app = createApp(DateRangeCalendar as never, { ...props, ...listeners })
  app.mount(target)
  mounted.push(app)
  return target
}

function dateButton(root: ParentNode, iso: string): HTMLButtonElement {
  const button = root.querySelector<HTMLButtonElement>(`[data-date="${iso}"]`)
  if (!button) throw new Error(`找不到日期：${iso}`)
  return button
}

async function setClientWidth(root: ParentNode, width: number) {
  const calendar = root.querySelector<HTMLElement>('.date-range-calendar')!
  Object.defineProperty(calendar, 'clientWidth', {
    configurable: true,
    value: width,
  })
  await nextTick()
  await nextTick()
}

afterEach(() => {
  while (mounted.length) mounted.pop()!.unmount()
  document.body.innerHTML = ''
  vi.restoreAllMocks()
})

describe('DateRangeCalendar', () => {
  it('keeps selected dates dark on hover while ordinary in-range dates keep hover feedback', () => {
    const hoverRule = dateRangeCalendarSource.match(
      /\.calendar-day:hover:not\(:disabled\):not\(\.selected\)\s*\{([^}]*)\}/,
    )?.[1] || ''
    const selectedRule = dateRangeCalendarSource.match(
      /\.calendar-day\.selected\s*\{([^}]*)\}/,
    )?.[1] || ''

    expect(hoverRule).toContain('background: var(--app-bg-hover)')
    expect(selectedRule).toContain('background: var(--app-bg-strong)')
    expect(selectedRule).toContain('color: var(--app-text-inverse)')
    expect(dateRangeCalendarSource).not.toContain(
      '.calendar-day:hover:not(:disabled) {',
    )
    expect(dateRangeCalendarSource).toContain(
      '.calendar-day.in-range:not(.selected)',
    )
  })

  it('shows two adjacent months, navigates one month at a time, and disables out-of-bounds dates', async () => {
    const root = mount({
      mode: 'single',
      modelValue: '',
      min: '2030-01-15',
      max: '2030-02-20',
    })

    expect(Array.from(root.querySelectorAll('.month-headings span')).map(
      (item) => item.textContent,
    )).toEqual(['2030年1月', '2030年2月'])
    expect(root.querySelectorAll('.calendar-month')).toHaveLength(2)
    expect(root.querySelector('.date-range-calendar')?.classList.contains('compact')).toBe(false)
    expect(dateButton(root, '2030-01-14').disabled).toBe(true)
    expect(dateButton(root, '2030-01-15').disabled).toBe(false)
    expect(dateButton(root, '2030-02-20').disabled).toBe(false)
    expect(dateButton(root, '2030-02-21').disabled).toBe(true)

    root.querySelector<HTMLButtonElement>('button[aria-label="下一月"]')!.click()
    await nextTick()
    expect(Array.from(root.querySelectorAll('.month-headings span')).map(
      (item) => item.textContent,
    )).toEqual(['2030年2月', '2030年3月'])
    expect(dateButton(root, '2030-02-21').disabled).toBe(true)
  })

  it('uses the measured width to show two months at 520px and one month at 400px', async () => {
    const wide = mount({
      mode: 'single',
      modelValue: '',
      min: '2030-01-15',
      max: '2030-03-02',
    })
    await setClientWidth(wide, 520)
    expect(wide.querySelector('.date-range-calendar')?.classList.contains('compact')).toBe(false)
    expect(wide.querySelectorAll('.calendar-month')).toHaveLength(2)

    const narrow = mount({
      mode: 'single',
      modelValue: '',
      min: '2030-01-15',
      max: '2030-03-02',
    })
    await setClientWidth(narrow, 400)
    expect(narrow.querySelector('.date-range-calendar')?.classList.contains('compact')).toBe(true)
    expect(narrow.querySelectorAll('.calendar-month')).toHaveLength(1)
  })

  it('renders adjacent-month cells as inert placeholders in two-month mode', () => {
    const root = mount({
      mode: 'range',
      modelValue: { start: '2026-12-23', end: '2026-12-31' },
      min: '2026-12-01',
      max: '2027-01-31',
    })
    const panels = Array.from(root.querySelectorAll<HTMLElement>('.calendar-month'))
    const dates = Array.from(root.querySelectorAll<HTMLButtonElement>('[data-date]'))
      .map((button) => button.dataset.date!)

    expect(panels).toHaveLength(2)
    expect(new Set(dates).size).toBe(dates.length)
    expect(panels[0].querySelector('[data-date="2026-12-31"]')).toBeTruthy()
    expect(panels[1].querySelector('[data-date="2026-12-31"]')).toBeNull()
    expect(panels[0].querySelector('[data-date="2027-01-01"]')).toBeNull()
    expect(panels[1].querySelector('[data-date="2027-01-01"]')).toBeTruthy()

    for (const panel of panels) {
      expect(panel.querySelectorAll('.calendar-days > .calendar-day')).toHaveLength(42)
    }
    const placeholders = Array.from(
      root.querySelectorAll<HTMLElement>('.calendar-day.placeholder'),
    )
    expect(placeholders.length).toBeGreaterThan(0)
    for (const placeholder of placeholders) {
      expect(placeholder.tagName).toBe('SPAN')
      expect(placeholder.textContent).toBe('')
      expect(placeholder.hasAttribute('data-date')).toBe(false)
      expect(placeholder.getAttribute('aria-hidden')).toBe('true')
      expect(placeholder.classList.contains('outside')).toBe(false)
      expect(placeholder.classList.contains('selected')).toBe(false)
      expect(placeholder.classList.contains('in-range')).toBe(false)
      expect(placeholder.classList.contains('today')).toBe(false)
    }

    const selected = Array.from(
      root.querySelectorAll<HTMLElement>('.calendar-day.selected'),
    )
    expect(selected.map((cell) => cell.dataset.date)).toEqual([
      '2026-12-23',
      '2026-12-31',
    ])
    expect(selected.every((cell) => panels[0].contains(cell))).toBe(true)
    expect(panels[1].querySelectorAll('.selected, .in-range')).toHaveLength(0)
  })

  it('keeps adjacent-month overflow dates clickable in single-month mode', async () => {
    const onUpdate = vi.fn()
    const root = mount({
      mode: 'single',
      modelValue: '',
      min: '2030-01-10',
      max: '2030-03-02',
    }, { 'onUpdate:modelValue': onUpdate })
    await setClientWidth(root, 400)
    const overflow = dateButton(root, '2030-02-01')

    expect(root.querySelectorAll('.calendar-month')).toHaveLength(1)
    expect(root.querySelector('.calendar-day.placeholder')).toBeNull()
    expect(overflow.classList.contains('outside')).toBe(true)
    expect(overflow.disabled).toBe(false)
    overflow.click()
    await nextTick()
    expect(onUpdate).toHaveBeenCalledWith('2030-02-01')
  })

  it('selects a range in order, highlights the middle, and restarts on an earlier date', async () => {
    const onUpdate = vi.fn()
    const root = mount({
      mode: 'range',
      modelValue: { start: '', end: '' },
      min: '2030-01-10',
      max: '2030-02-20',
    }, { 'onUpdate:modelValue': onUpdate })

    dateButton(root, '2030-01-20').click()
    await nextTick()
    expect(onUpdate).toHaveBeenLastCalledWith({ start: '2030-01-20', end: '' })
    expect(dateButton(root, '2030-01-20').classList.contains('range-start')).toBe(true)

    dateButton(root, '2030-01-25').click()
    await nextTick()
    expect(onUpdate).toHaveBeenLastCalledWith({ start: '2030-01-20', end: '2030-01-25' })
    expect(dateButton(root, '2030-01-22').classList.contains('in-range')).toBe(true)
    expect(dateButton(root, '2030-01-20').classList.contains('range-start')).toBe(true)
    expect(dateButton(root, '2030-01-25').classList.contains('range-end')).toBe(true)

    dateButton(root, '2030-01-18').click()
    await nextTick()
    expect(onUpdate).toHaveBeenLastCalledWith({ start: '2030-01-18', end: '' })
    expect(dateButton(root, '2030-01-18').classList.contains('range-start')).toBe(true)
    expect(root.querySelector('.range-end')).toBeNull()
  })

  it('clears or completes without treating either as card submission', async () => {
    const onUpdate = vi.fn()
    const onClose = vi.fn()
    const root = mount({
      mode: 'single',
      modelValue: '2030-01-20',
      min: '2030-01-10',
      max: '2030-02-20',
    }, { 'onUpdate:modelValue': onUpdate, onClose })

    root.querySelector<HTMLButtonElement>('.calendar-clear')!.click()
    await nextTick()
    expect(onUpdate).toHaveBeenCalledWith('')
    expect(onClose).toHaveBeenCalledTimes(1)

    const secondClose = vi.fn()
    const secondRoot = mount({
      mode: 'single',
      modelValue: '2030-01-20',
      min: '2030-01-10',
      max: '2030-02-20',
    }, { onClose: secondClose })
    secondRoot.querySelector<HTMLButtonElement>('.calendar-done')!.click()
    await nextTick()
    expect(secondClose).toHaveBeenCalledTimes(1)

    window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }))
    await nextTick()
    expect(secondClose).toHaveBeenCalledTimes(2)
    expect(onUpdate).toHaveBeenCalledTimes(1)
  })
})
