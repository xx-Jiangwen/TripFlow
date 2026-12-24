// @vitest-environment happy-dom

import { createApp, h, nextTick, reactive } from 'vue'
import { afterEach, describe, expect, it, vi } from 'vitest'
import ArtifactCard from './cards/ArtifactCard.vue'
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
    onHotelSplit?: (payload: unknown) => void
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
      onHotelSplit: options.onHotelSplit,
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

    const buttons = Array.from(root.querySelectorAll<HTMLButtonElement>('.select-hotel'))
    expect(buttons.map((button) => button.textContent?.trim()))
      .toEqual(['选择这家', '选择这家', '选择这家'])
    buttons[0].click()
    await nextTick()
    expect(confirm.disabled).toBe(true)
    expect(buttons[0].getAttribute('aria-pressed')).toBe('true')
    expect(buttons[0].textContent?.trim()).toBe('已选择')
    expect(root.querySelector('.options-progress')?.textContent).toContain('已选 1 / 2 段')

    buttons[2].click()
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

  it('offers every legal split date once and emits a pending hotel-split action', async () => {
    const onHotelSplit = vi.fn()
    const root = mount({ onHotelSplit })
    const split = root.querySelector<HTMLButtonElement>('.split-stay')!
    expect(root.querySelectorAll('.split-stay')).toHaveLength(2)
    expect(root.querySelector('.merge-stay')).toBeNull()

    split.click()
    await nextTick()
    const editor = root.querySelector('.split-editor')!
    const select = editor.querySelector<HTMLSelectElement>('.split-date')!
    expect([...select.options].map((option) => option.textContent?.trim())).toEqual([
      '2026-12-24 · 前 1 晚 + 后 1 晚',
    ])
    editor.querySelector<HTMLButtonElement>('.split-confirm')!.click()
    await nextTick()

    expect(onHotelSplit).toHaveBeenCalledWith({
      artifact_id: 'hotel-options-1',
      stay_key: '广州|2026-12-23|2026-12-25',
      split_date: '2026-12-24',
    })
    expect([...root.querySelectorAll<HTMLButtonElement>('.select-hotel')]
      .every((button) => button.disabled)).toBe(true)
    expect([...root.querySelectorAll<HTMLButtonElement>('.stay-actions button')]
      .every((button) => button.disabled)).toBe(true)
    expect(root.querySelector<HTMLButtonElement>('.confirm-hotel-choice')!.disabled).toBe(true)
    root.querySelector<HTMLButtonElement>('.merge-stay')?.click()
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
    expect(groups[1].querySelector('.split-stay')).not.toBeNull()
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

  it('hides split after four same-city segments and keeps selections for unaffected stays on in-place updates', async () => {
    const onHotelSplit = vi.fn()
    const state = reactive<CardState>({ artifact: artifact(), busy: false })
    const root = mount({ onHotelSplit }, state)
    const initialButtons = Array.from(root.querySelectorAll<HTMLButtonElement>('.select-hotel'))
    initialButtons[0].click()
    initialButtons[2].click()
    await nextTick()

    root.querySelector<HTMLButtonElement>('.split-stay')!.click()
    await nextTick()
    root.querySelector<HTMLButtonElement>('.split-confirm')!.click()
    await nextTick()
    expect(root.querySelector('.split-editor')).toBeTruthy()

    const next = artifact()
    const original = next.data.stays as Array<Record<string, unknown>>
    const splitA = {
      ...original[0],
      checkin: '2026-12-23',
      checkout: '2026-12-24',
      nights: 1,
      stayKey: '广州|2026-12-23|2026-12-24',
    }
    const splitB = {
      ...original[0],
      checkin: '2026-12-24',
      checkout: '2026-12-25',
      nights: 1,
      stayKey: '广州|2026-12-24|2026-12-25',
    }
    next.data.stays = [splitA, splitB, original[1]]
    state.artifact = next
    await nextTick()

    expect(root.querySelector('.split-editor')).toBeNull()
    const groups = Array.from(root.querySelectorAll<HTMLElement>('.stay-group'))
    expect(groups).toHaveLength(3)
    const shanghai = groups.find((group) => group.textContent?.includes('上海'))!
    expect(shanghai.querySelector('.select-hotel')?.getAttribute('aria-pressed')).toBe('true')
    expect(root.querySelectorAll('.option-row.selected')).toHaveLength(1)
    expect(root.querySelector('.split-editor')).toBeNull()
    expect(root.querySelector<HTMLButtonElement>('.merge-stay')?.disabled).toBe(false)
    expect(root.querySelector<HTMLButtonElement>('.confirm-hotel-choice')?.disabled).toBe(true)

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
    expect(root.querySelectorAll('.split-stay')).toHaveLength(0)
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
    buttons[2].click()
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
