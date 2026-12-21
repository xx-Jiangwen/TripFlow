// @vitest-environment happy-dom

import { createApp, nextTick } from 'vue'
import { afterEach, describe, expect, it, vi } from 'vitest'
import type { Artifact } from '../types/chat'
import HotelListCard from './cards/HotelListCard.vue'
import TripDetailPanel from './panels/TripDetailPanel.vue'

const mounted: Array<ReturnType<typeof createApp>> = []

function itinerary(): Artifact {
  return {
    id: 'trip',
    renderer: 'itinerary',
    title: '成都慢游行程',
    provenance: { plugin: 'demo' },
    data: {
      days: [
        {
          theme: '老城与茶馆',
          items: [
            {
              time: '09:00',
              name: '宽窄巷子',
              type: '景点',
              notes: '从窄巷子慢慢逛到宽巷子',
            },
          ],
        },
        {
          theme: '公园与美食',
          items: [{ time: '14:00', title: '人民公园', notes: '喝盖碗茶' }],
        },
        {
          theme: '自由活动',
          items: [],
        },
      ],
    },
  }
}

function mount(
  props: Record<string, unknown> = {},
  listeners: Record<string, (...args: never[]) => unknown> = {},
) {
  const target = document.createElement('div')
  document.body.appendChild(target)
  const app = createApp(TripDetailPanel as never, {
    artifact: itinerary(),
    hotels: [],
    ...props,
    ...listeners,
  })
  app.mount(target)
  mounted.push(app)
  return target
}

function buttonByText(root: ParentNode, text: string): HTMLButtonElement {
  const button = Array.from(root.querySelectorAll<HTMLButtonElement>('button'))
    .find((item) => item.textContent?.trim() === text)
  if (!button) throw new Error(`找不到按钮：${text}`)
  return button
}

function mountHotelList(hotels: Array<Record<string, unknown>>) {
  const target = document.createElement('div')
  document.body.appendChild(target)
  const app = createApp(HotelListCard as never, { hotels })
  app.mount(target)
  mounted.push(app)
  return target
}

afterEach(() => {
  while (mounted.length) mounted.pop()!.unmount()
  document.body.innerHTML = ''
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

describe('TripDetailPanel', () => {
  it('renders three tabs, defaults to itinerary, and switches the visible tab panel', async () => {
    const root = mount()
    const tabs = Array.from(root.querySelectorAll<HTMLButtonElement>('[role="tab"]'))

    expect(tabs.map((tab) => tab.textContent?.trim())).toEqual(['行程', '地图', '酒店'])
    expect(tabs[0].getAttribute('aria-selected')).toBe('true')
    expect(root.querySelector('#trip-panel-itinerary h2')?.textContent).toBe('成都慢游行程')

    tabs[1].click()
    await nextTick()
    expect(tabs[1].getAttribute('aria-selected')).toBe('true')
    expect(root.querySelector('#trip-panel-map')).toBeTruthy()

    tabs[2].click()
    await nextTick()
    expect(tabs[2].getAttribute('aria-selected')).toBe('true')
    expect(root.querySelector('#trip-panel-hotels')).toBeTruthy()
    expect(root.querySelector('#trip-panel-itinerary')).toBeNull()
  })

  it('shows only the hotel count heading and list in the hotels tab', async () => {
    const root = mount({
      hotels: [
        { name: '滨江酒店', area: '春熙路', tags: [] },
        { name: '天府酒店', area: '天府广场', tags: [] },
      ],
    })

    buttonByText(root, '酒店').click()
    await nextTick()

    expect(root.querySelector('#trip-panel-hotels h2')?.textContent).toBe('2 家酒店可探索')
    expect(root.querySelector('.trip-heading')).toBeNull()
    expect(root.querySelector('.day-chips')).toBeNull()
    expect(root.querySelectorAll('.hotel-row')).toHaveLength(2)
  })

  it('renders one chip per day and marks the clicked day as selected', async () => {
    const root = mount()
    const chips = Array.from(root.querySelectorAll<HTMLButtonElement>('.itinerary-chips .day-chip'))

    expect(chips).toHaveLength(3)
    expect(chips[0].getAttribute('aria-pressed')).toBe('true')
    chips[1].click()
    await nextTick()

    expect(chips[1].classList.contains('selected')).toBe(true)
    expect(chips[1].getAttribute('aria-pressed')).toBe('true')
    expect(chips[0].getAttribute('aria-pressed')).toBe('false')
  })

  it('renders the day badge, time, item name, type tag, and notes', () => {
    const root = mount()

    expect(root.querySelector('.day-badge')?.textContent).toBe('第 1 天')
    expect(root.querySelector('.item-heading strong')?.textContent).toContain('09:00 · 宽窄巷子')
    expect(root.querySelector('.item-type')?.textContent).toBe('景点')
    expect(root.querySelector('.item-notes')?.textContent).toBe('从窄巷子慢慢逛到宽巷子')
  })

  it('emits close from the close button', async () => {
    const onClose = vi.fn()
    const root = mount({}, { onClose })

    root.querySelector<HTMLButtonElement>('.panel-close')!.click()
    await nextTick()

    expect(onClose).toHaveBeenCalledOnce()
  })

  it('toggles between expand and show-conversation without persisting state', async () => {
    const onToggleExpand = vi.fn()
    const setItem = vi.fn()
    vi.stubGlobal('localStorage', { setItem })
    const root = mount({}, { onToggleExpand })
    const panel = root.querySelector('.trip-detail-panel')!
    const collapsed = buttonByText(root, '展开')

    expect(panel.classList.contains('expanded')).toBe(false)
    expect(collapsed.getAttribute('aria-label')).toBe('展开行程面板')
    expect(collapsed.getAttribute('aria-expanded')).toBe('false')

    collapsed.click()
    await nextTick()
    expect(onToggleExpand).toHaveBeenCalledOnce()

    const expandedRoot = mount({ expanded: true })
    const expanded = buttonByText(expandedRoot, '显示对话')
    expect(expandedRoot.querySelector('.trip-detail-panel')?.classList.contains('expanded')).toBe(true)
    expect(expanded.getAttribute('aria-label')).toBe('显示对话')
    expect(expanded.getAttribute('aria-expanded')).toBe('true')
    expect(setItem).not.toHaveBeenCalled()
  })

  it('shows the empty state when there are no hotels in this conversation', async () => {
    const root = mount({ hotels: [] })

    buttonByText(root, '酒店').click()
    await nextTick()

    expect(root.querySelector('.hotel-empty')?.textContent).toBe('本轮对话还没有酒店结果。')
  })

  it('renders one map station for every coordinate item in the selected day', async () => {
    const artifact = itinerary()
    artifact.data.days = [{
      theme: '市中心',
      items: [
        { time: '09:00', name: '宽窄巷子', lat: 30.669, lng: 104.054 },
        { time: '11:00', name: '没有坐标的茶馆', notes: '临时找一家' },
        { time: '14:00', title: '人民公园', lat: '30.657', lng: '104.061' },
      ],
    }]
    const root = mount({ artifact })

    buttonByText(root, '地图').click()
    await nextTick()

    expect(root.querySelectorAll('.stop-strip .stop-chip')).toHaveLength(2)
    expect(root.querySelector('.trip-map-empty')).toBeNull()
  })

  it('shows the map empty state when the selected day has no coordinates', async () => {
    const artifact = itinerary()
    artifact.data.days = [{
      theme: '城市漫游',
      items: [{ time: '09:00', name: '宽窄巷子', notes: '没有坐标' }],
    }]
    const root = mount({ artifact })

    buttonByText(root, '地图').click()
    await nextTick()

    expect(root.querySelectorAll('.stop-strip .stop-chip')).toHaveLength(0)
    expect(root.querySelector('.trip-map-empty')?.textContent)
      .toBe('这一天没有带坐标的地点。')
  })

  it('hides hotel lock controls in the aggregated hotel list', async () => {
    const root = mount({
      hotels: [{ name: '滨江酒店', link: 'https://example.test/hotel', tags: [] }],
    })

    buttonByText(root, '酒店').click()
    await nextTick()

    expect(root.querySelector('.hotel-row')).toBeTruthy()
    expect(root.querySelector('.actions a')?.textContent).toContain('查看')
    expect(root.querySelector('.actions button')).toBeNull()
    expect(root.textContent).not.toContain('用这个')
  })

  it('keeps hotel lock controls enabled by default for chat cards', () => {
    const root = mountHotelList([{ name: '滨江酒店', tags: [] }])

    expect(root.querySelector('.actions button')?.textContent).toBe('用这个')
  })
})
