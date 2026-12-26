// @vitest-environment happy-dom

import { createApp, h, nextTick, reactive } from 'vue'
import { afterEach, describe, expect, it, vi } from 'vitest'
import ArtifactCard from './cards/ArtifactCard.vue'
import HotelNightsModal from './cards/HotelNightsModal.vue'
import type { Artifact } from '../types/chat'

const mounted: Array<ReturnType<typeof createApp>> = []

function artifact(): Artifact {
  return {
    id: 'hotel-options-1',
    renderer: 'hotel-list',
    title: '选择酒店',
    provenance: { plugin: 'fake-hotel', tool: 'recommend_hotels', stage: 'hotel_options' },
    data: {
      stays: [
        {
          city: '广州',
          checkin: '2026-12-23',
          checkout: '2026-12-25',
          nights: 2,
          stayKey: '广州|2026-12-23|2026-12-25',
          status: 'ok',
          anchor: '广州塔',
          anchor_matched: true,
          anchor_fallback: false,
          message: '',
          hotels: [
            {
              name: '广州塔酒店',
              area: '海珠区',
              rating: 4.8,
              star: 4,
              price_cny_per_night: 400,
              total_cny: 800,
              link: 'https://example.test/hotel',
              tags: ['近地铁'],
              summary: '步行到广州塔',
            },
            { name: '珠江酒店', area: '天河区', price_cny_per_night: 300 },
          ],
        },
        {
          city: '上海',
          checkin: '2026-12-25',
          checkout: '2026-12-27',
          nights: 2,
          stayKey: '上海|2026-12-25|2026-12-27',
          status: 'ok',
          anchor: '外滩',
          anchor_matched: false,
          anchor_fallback: true,
          message: '',
          hotels: [{ name: '外滩酒店', area: '黄浦区', price_cny_per_night: 500 }],
        },
      ],
      notes: ['价格仅供参考', '演示数据'],
      hotels: [],
    },
  }
}

interface CardState {
  artifact: Artifact
  busy: boolean
}

function mount(
  options: {
    onHotelChoice?: (payload: unknown) => void
    onHotelSelectNights?: (payload: unknown) => void
    onHotelMerge?: (payload: unknown) => void
  } = {},
  provided?: CardState,
) {
  const target = document.createElement('div')
  document.body.appendChild(target)
  const state = reactive<CardState>(provided || { artifact: artifact(), busy: false })
  const app = createApp({
    render: () => h(ArtifactCard, {
      artifact: state.artifact,
      busy: state.busy,
      onHotelChoice: options.onHotelChoice,
      onHotelSelectNights: options.onHotelSelectNights,
      onHotelMerge: options.onHotelMerge,
    }),
  })
  app.mount(target)
  mounted.push(app)
  return target
}

afterEach(() => {
  while (mounted.length) mounted.pop()!.unmount()
  document.body.innerHTML = ''
  vi.restoreAllMocks()
})

describe('HotelOptionsCard', () => {
  it('shows the chosen middle window, both remaining sides, and validates dates', async () => {
    const onConfirm = vi.fn()
    const target = document.createElement('div')
    document.body.appendChild(target)
    const app = createApp({
      render: () => h(HotelNightsModal, {
        hotelName: '中段酒店',
        city: '广州',
        checkin: '2026-12-23',
        checkout: '2026-12-27',
        totalNights: 4,
        maxExtraSegments: 2,
        onConfirm,
      }),
    })
    app.mount(target)
    mounted.push(app)
    const checkin = target.ownerDocument.querySelector<HTMLInputElement>(
      '#hotel-nights-checkin',
    )!
    const checkout = target.ownerDocument.querySelector<HTMLInputElement>(
      '#hotel-nights-checkout',
    )!
    expect(checkin.min).toBe('2026-12-23')
    expect(checkin.max).toBe('2026-12-27')
    expect(checkout.min).toBe('2026-12-23')
    expect(checkout.max).toBe('2026-12-27')
    expect(target.ownerDocument.querySelector('.hotel-nights-preview')).toBeNull()
    expect(target.ownerDocument.querySelector('.hotel-nights-full')?.textContent)
      .toContain('2026-12-23 → 2026-12-27')

    checkin.value = '2026-12-24'
    checkin.dispatchEvent(new Event('input', { bubbles: true }))
    checkout.value = '2026-12-24'
    checkout.dispatchEvent(new Event('input', { bubbles: true }))
    await nextTick()
    expect(target.ownerDocument.querySelector<HTMLButtonElement>('.hotel-nights-confirm')?.disabled)
      .toBe(true)
    expect(target.ownerDocument.querySelector('.hotel-nights-error')?.textContent)
      .toContain('退房日期必须晚于入住日期')

    checkout.value = '2026-12-26'
    checkout.dispatchEvent(new Event('input', { bubbles: true }))
    await nextTick()
    const preview = target.ownerDocument.querySelector('.hotel-nights-preview')!
    expect(preview.textContent).toContain('需重新推荐前段 · 1 晚')
    expect(preview.textContent).toContain('2026-12-23 → 2026-12-24')
    expect(preview.textContent).toContain('所选时间段 · 共 2 晚')
    expect(preview.textContent).toContain('2026-12-24 → 2026-12-26')
    expect(preview.textContent).toContain('需重新推荐后段 · 1 晚')
    expect(preview.textContent).toContain('2026-12-26 → 2026-12-27')
    expect(preview.textContent).not.toContain('start_night')
    target.ownerDocument.querySelector<HTMLButtonElement>('.hotel-nights-confirm')!.click()
    await nextTick()
    expect(onConfirm).toHaveBeenCalledWith({ start_night: 1, nights: 2 })
  })

  it('shows stays with anchors, filters bad rows, and requires one hotel per stay', async () => {
    const onHotelChoice = vi.fn()
    const root = mount({ onHotelChoice })
    const groups = root.querySelectorAll('.stay-group')
    expect(groups).toHaveLength(2)
    expect(groups[0].textContent).toContain('广州')
    expect(groups[0].textContent).toContain('2026-12-23 至 2026-12-25 · 2 晚')
    expect(groups[0].textContent).toContain('靠近 广州塔')
    expect(groups[0].textContent).toContain('广州塔酒店')
    expect(groups[0].textContent).toContain('步行到广州塔')
    expect(groups[0].textContent).toContain('近地铁')
    expect(groups[0].querySelector<HTMLAnchorElement>('a')?.rel).toBe('noopener noreferrer')
    expect(groups[1].textContent).toContain('外滩附近无结果 · 按城市推荐')
    expect(root.textContent).toContain('价格仅供参考')

    const confirm = root.querySelector<HTMLButtonElement>('.confirm-hotel-choice')!
    expect(confirm.disabled).toBe(true)
    expect(root.textContent).toContain('每段住宿选 1 家；同一城市可拆分住宿、分别选择不同酒店')
    expect(root.querySelector('.options-progress')?.textContent).toContain('已选 0 / 2 段')
    expect(root.querySelector('.options-footer')).toBeNull()
    const actionBar = root.querySelector('.options-action-bar')!
    const intro = root.querySelector('.options-intro')!
    const firstStay = root.querySelector('.stay-group')!
    expect(intro.compareDocumentPosition(actionBar) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(actionBar.compareDocumentPosition(firstStay) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()

    const buttons = Array.from(root.querySelectorAll<HTMLButtonElement>('.select-hotel'))
    expect(buttons.map((button) => button.textContent?.trim()))
      .toEqual(['选择这家', '选择这家', '选择这家'])
    buttons[0].click()
    await nextTick()
    expect(confirm.disabled).toBe(true)
    expect(document.querySelector('.hotel-nights-modal')?.textContent).toContain('广州塔酒店')
    expect(document.querySelector<HTMLInputElement>('#hotel-nights-checkin')?.value)
      .toBe('2026-12-23')
    expect(document.querySelector<HTMLInputElement>('#hotel-nights-checkout')?.value)
      .toBe('2026-12-25')
    document.querySelector<HTMLButtonElement>('.hotel-nights-confirm')!.click()
    await nextTick()
    expect(buttons[0].getAttribute('aria-pressed')).toBe('true')
    expect(buttons[0].textContent?.trim()).toBe('已选择')
    expect(root.querySelector('.options-progress')?.textContent).toContain('已选 1 / 2 段')

    buttons[2].click()
    await nextTick()
    document.querySelector<HTMLButtonElement>('.hotel-nights-confirm')!.click()
    await nextTick()
    expect(confirm.disabled).toBe(false)
    confirm.click()
    await nextTick()
    expect(onHotelChoice).toHaveBeenCalledWith({
      artifact_id: 'hotel-options-1',
      selections: [
        { stay_key: '广州|2026-12-23|2026-12-25', hotel_index: 0 },
        { stay_key: '上海|2026-12-25|2026-12-27', hotel_index: 0 },
      ],
    })
  })

  it('disables confirmation when no stay has available hotels', () => {
    const root = document.createElement('div')
    document.body.appendChild(root)
    const app = createApp(ArtifactCard as never, {
      artifact: {
        ...artifact(),
        data: {
          stays: [{
            city: '广州',
            checkin: '2026-12-23',
            checkout: '2026-12-25',
            nights: 2,
            stayKey: '广州|2026-12-23|2026-12-25',
            status: 'error',
            message: '查询失败',
            hotels: [],
          }],
          notes: [],
        },
      },
    })
    app.mount(root)
    mounted.push(app)
    expect(root.querySelector('.stay-empty')?.textContent).toContain('查询失败')
    expect(root.querySelector<HTMLButtonElement>('.confirm-hotel-choice')?.disabled).toBe(true)
  })

  it('opens a time-range dialog, defaults to the full stay, cancels cleanly, and previews a split', async () => {
    const onHotelSelectNights = vi.fn()
    const root = mount({ onHotelSelectNights })
    expect(root.querySelector('.split-stay')).toBeNull()
    expect(root.querySelector('.split-editor')).toBeNull()

    root.querySelector<HTMLButtonElement>('.select-hotel')!.click()
    await nextTick()
    await nextTick()
    let modal = document.querySelector<HTMLElement>('.hotel-nights-modal')!
    expect(modal.getAttribute('role')).toBe('dialog')
    expect(modal.getAttribute('aria-modal')).toBe('true')
    expect(modal.textContent).toContain('选择入住时间段')
    expect(modal.textContent).toContain('2026-12-23')
    expect(modal.textContent).toContain('2026-12-25')
    const checkin = modal.querySelector<HTMLInputElement>('#hotel-nights-checkin')!
    const checkout = modal.querySelector<HTMLInputElement>('#hotel-nights-checkout')!
    expect(checkin.value).toBe('2026-12-23')
    expect(checkout.value).toBe('2026-12-25')
    expect(document.activeElement).toBe(checkin)
    modal.querySelector<HTMLButtonElement>('.hotel-nights-cancel')!.click()
    await nextTick()
    expect(document.querySelector('.hotel-nights-modal')).toBeNull()
    expect(root.querySelector('.option-row.selected')).toBeNull()
    expect(onHotelSelectNights).not.toHaveBeenCalled()

    root.querySelector<HTMLButtonElement>('.select-hotel')!.click()
    await nextTick()
    document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }))
    await nextTick()
    expect(document.querySelector('.hotel-nights-modal')).toBeNull()
    root.querySelector<HTMLButtonElement>('.select-hotel')!.click()
    await nextTick()
    document.querySelector<HTMLElement>('.hotel-nights-backdrop')!
      .dispatchEvent(new MouseEvent('click', { bubbles: true }))
    await nextTick()
    expect(document.querySelector('.hotel-nights-modal')).toBeNull()
    root.querySelector<HTMLButtonElement>('.select-hotel')!.click()
    await nextTick()
    modal = document.querySelector<HTMLElement>('.hotel-nights-modal')!
    const modalCheckout = modal.querySelector<HTMLInputElement>('#hotel-nights-checkout')!
    modalCheckout.value = '2026-12-24'
    modalCheckout.dispatchEvent(new Event('input', { bubbles: true }))
    await nextTick()
    expect(modal.querySelector('.hotel-nights-preview')?.textContent).toContain('2026-12-23 → 2026-12-24')
    expect(modal.querySelector('.hotel-nights-preview')?.textContent).toContain('2026-12-24 → 2026-12-25')
    modal.querySelector<HTMLButtonElement>('.hotel-nights-confirm')!.click()
    await nextTick()

    expect(onHotelSelectNights).toHaveBeenCalledWith({
      artifact_id: 'hotel-options-1',
      stay_key: '广州|2026-12-23|2026-12-25',
      hotel_index: 0,
      nights: 1,
      start_night: 0,
    })
    expect([...root.querySelectorAll<HTMLButtonElement>('.select-hotel')]
      .every((button) => button.disabled)).toBe(true)
    expect(root.querySelector<HTMLButtonElement>('.confirm-hotel-choice')!.disabled).toBe(true)
  })

  it('selects a one-night stay directly and limits four city segments to the full stay', async () => {
    const onHotelSelectNights = vi.fn()
    const state = reactive<CardState>({ artifact: artifact(), busy: false })
    const root = mount({ onHotelSelectNights }, state)
    const first = (artifact().data.stays as Array<Record<string, unknown>>)[0]
    state.artifact = {
      ...artifact(),
      data: {
        stays: [0, 1, 2, 3].map((index) => ({
          ...first,
          checkin: `2026-12-${23 + index}`,
          checkout: `2026-12-${24 + index}`,
          nights: 1,
          stayKey: `广州|2026-12-${23 + index}|2026-12-${24 + index}`,
        })),
        notes: [],
      },
    }
    await nextTick()
    root.querySelector<HTMLButtonElement>('.select-hotel')!.click()
    await nextTick()
    expect(document.querySelector('.hotel-nights-modal')).toBeNull()
    expect(root.querySelector('.option-row.selected')).toBeTruthy()

    const four = artifact()
    const base = (four.data.stays as Array<Record<string, unknown>>)[0]
    const fourStays = [0, 1, 2, 3].map((index) => ({
      ...base,
      checkin: `2026-12-${23 + index}`,
      checkout: `2026-12-${24 + index}`,
      nights: 1,
      stayKey: `广州|2026-12-${23 + index}|2026-12-${24 + index}`,
    }))
    fourStays[0].checkout = '2026-12-26'
    fourStays[0].nights = 3
    fourStays[0].stayKey = '广州|2026-12-23|2026-12-26'
    fourStays[1].checkin = '2026-12-26'
    fourStays[1].checkout = '2026-12-27'
    fourStays[1].stayKey = '广州|2026-12-26|2026-12-27'
    fourStays[2].checkin = '2026-12-27'
    fourStays[2].checkout = '2026-12-28'
    fourStays[2].stayKey = '广州|2026-12-27|2026-12-28'
    fourStays[3].checkin = '2026-12-28'
    fourStays[3].checkout = '2026-12-29'
    fourStays[3].stayKey = '广州|2026-12-28|2026-12-29'
    four.data.stays = fourStays
    state.artifact = four
    await nextTick()
    root.querySelector<HTMLButtonElement>('.select-hotel')!.click()
    await nextTick()
    const modal = document.querySelector<HTMLElement>('.hotel-nights-modal')!
    expect(modal.textContent).toContain('该城市已达 4 段住宿上限')
    expect(modal.querySelector<HTMLInputElement>('#hotel-nights-checkin')?.disabled).toBe(true)
    expect(modal.querySelector<HTMLInputElement>('#hotel-nights-checkout')?.disabled).toBe(true)
    expect(modal.querySelector<HTMLInputElement>('#hotel-nights-checkin')?.value)
      .toBe('2026-12-23')
    expect(modal.querySelector<HTMLInputElement>('#hotel-nights-checkout')?.value)
      .toBe('2026-12-26')
    modal.querySelector<HTMLButtonElement>('.hotel-nights-confirm')!.click()
    await nextTick()
    expect(root.querySelector('.option-row.selected')).toBeTruthy()
    expect(onHotelSelectNights).toHaveBeenCalledWith({
      artifact_id: 'hotel-options-1',
      stay_key: '广州|2026-12-23|2026-12-26',
      hotel_index: 0,
      nights: 3,
      start_night: 0,
    })
  })

  it('shows merge only between contiguous same-city stays and emits hotel-merge', async () => {
    const onHotelMerge = vi.fn()
    const first = artifact().data.stays as Array<Record<string, unknown>>
    const state: CardState = {
      busy: false,
      artifact: {
        ...artifact(),
        data: {
          stays: [
            {
              ...first[0],
              checkin: '2026-12-23',
              checkout: '2026-12-24',
              nights: 1,
              stayKey: '广州|2026-12-23|2026-12-24',
            },
            {
              ...first[0],
              checkin: '2026-12-24',
              checkout: '2026-12-27',
              nights: 3,
              stayKey: '广州|2026-12-24|2026-12-27',
            },
          ],
          notes: [],
        },
      },
    }
    const root = mount({ onHotelMerge }, state)
    const groups = root.querySelectorAll('.stay-group')
    expect(groups[0].querySelector('.split-stay')).toBeNull()
    expect(root.querySelectorAll('.merge-stay')).toHaveLength(2)

    groups[1].querySelector<HTMLButtonElement>('.merge-stay')!.click()
    await nextTick()
    expect(onHotelMerge).toHaveBeenCalledWith({
      artifact_id: 'hotel-options-1',
      stay_key: '广州|2026-12-24|2026-12-27',
    })
    groups[0].querySelector<HTMLButtonElement>('.merge-stay')!.click()
    await nextTick()
    expect(onHotelMerge).toHaveBeenCalledTimes(1)
  })

  it('keeps the server-selected prefix and unaffected selections after a split update', async () => {
    const onHotelSelectNights = vi.fn()
    const state = reactive<CardState>({ artifact: artifact(), busy: false })
    const root = mount({ onHotelSelectNights }, state)
    const initialButtons = Array.from(root.querySelectorAll<HTMLButtonElement>('.select-hotel'))
    initialButtons[2].click()
    await nextTick()
    document.querySelector<HTMLButtonElement>('.hotel-nights-confirm')!.click()
    await nextTick()

    root.querySelector<HTMLButtonElement>('.select-hotel')!.click()
    await nextTick()
    const checkout = document.querySelector<HTMLInputElement>('#hotel-nights-checkout')!
    checkout.value = '2026-12-24'
    checkout.dispatchEvent(new Event('input', { bubbles: true }))
    await nextTick()
    document.querySelector<HTMLButtonElement>('.hotel-nights-confirm')!.click()
    await nextTick()
    expect(onHotelSelectNights).toHaveBeenCalledWith({
      artifact_id: 'hotel-options-1',
      stay_key: '广州|2026-12-23|2026-12-25',
      hotel_index: 0,
      nights: 1,
      start_night: 0,
    })

    const next = artifact()
    const original = next.data.stays as Array<Record<string, unknown>>
    const splitA = {
      ...original[0],
      checkin: '2026-12-23',
      checkout: '2026-12-24',
      nights: 1,
      stayKey: '广州|2026-12-23|2026-12-24',
      selectedHotelIndex: 0,
      hotels: [(original[0].hotels as Array<Record<string, unknown>>)[0]],
    }
    const splitB = {
      ...original[0],
      checkin: '2026-12-24',
      checkout: '2026-12-25',
      nights: 1,
      stayKey: '广州|2026-12-24|2026-12-25',
      hotels: [{ name: '新推荐酒店', price_cny_per_night: 350 }],
    }
    next.data.stays = [splitA, splitB, original[1]]
    state.artifact = next
    await nextTick()

    const groups = Array.from(root.querySelectorAll<HTMLElement>('.stay-group'))
    expect(groups).toHaveLength(3)
    expect(groups[0].querySelector('.select-hotel')?.getAttribute('aria-pressed')).toBe('true')
    const shanghai = groups.find((group) => group.textContent?.includes('上海'))!
    expect(shanghai.querySelector('.select-hotel')?.getAttribute('aria-pressed')).toBe('true')
    expect(root.querySelectorAll('.option-row.selected')).toHaveLength(2)
    expect(root.querySelector('.options-progress')?.textContent).toContain('已选 2 / 3 段')
    expect(root.querySelector<HTMLButtonElement>('.merge-stay')?.disabled).toBe(false)
    expect(root.querySelector<HTMLButtonElement>('.confirm-hotel-choice')?.disabled).toBe(true)

    groups[1].querySelector<HTMLButtonElement>('.select-hotel')!.click()
    await nextTick()
    expect(root.querySelector('.options-progress')?.textContent).toContain('已选 3 / 3 段')
    expect(root.querySelector<HTMLButtonElement>('.confirm-hotel-choice')?.disabled).toBe(false)
  })

  it('does not block confirmation when an empty stay is not selectable', async () => {
    const onHotelChoice = vi.fn()
    const state: CardState = { artifact: artifact(), busy: false }
    const data = state.artifact.data
    ;(data.stays as Array<Record<string, unknown>>).push({
      city: '北京',
      checkin: '2026-12-27',
      checkout: '2026-12-29',
      nights: 2,
      stayKey: '北京|2026-12-27|2026-12-29',
      status: 'error',
      message: '查询失败',
      hotels: [],
    })
    const root = mount({ onHotelChoice }, state)
    const buttons = Array.from(root.querySelectorAll<HTMLButtonElement>('.select-hotel'))
    buttons[0].click()
    await nextTick()
    document.querySelector<HTMLButtonElement>('.hotel-nights-confirm')!.click()
    await nextTick()
    buttons[2].click()
    await nextTick()
    document.querySelector<HTMLButtonElement>('.hotel-nights-confirm')!.click()
    await nextTick()

    const confirm = root.querySelector<HTMLButtonElement>('.confirm-hotel-choice')!
    expect(root.querySelector('.options-progress')?.textContent).toContain('已选 2 / 2 段')
    expect(confirm.disabled).toBe(false)
    confirm.click()
    await nextTick()
    expect(onHotelChoice).toHaveBeenCalledOnce()
    expect((onHotelChoice.mock.calls[0][0] as {
      selections: Array<{ stay_key: string }>
    }).selections.map((row) => row.stay_key)).toEqual([
      '广州|2026-12-23|2026-12-25',
      '上海|2026-12-25|2026-12-27',
    ])
  })
})
