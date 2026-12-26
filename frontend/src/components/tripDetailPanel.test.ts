// @vitest-environment happy-dom

import { createApp, nextTick } from 'vue'
import { afterEach, describe, expect, it, vi } from 'vitest'
import type { Artifact } from '../types/chat'
import HotelListCard from './cards/HotelListCard.vue'
import TripDetailPanel from './panels/TripDetailPanel.vue'
import tripDetailPanelSource from './panels/TripDetailPanel.vue?raw'

const exportMocks = vi.hoisted(() => ({
  printItinerary: vi.fn(),
  copyItineraryForNotes: vi.fn(),
  downloadItineraryHtml: vi.fn(),
}))
vi.mock('../utils/itineraryExport', () => exportMocks)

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

function addDays(iso: string, offset: number): string {
  const [year, month, day] = iso.split('-').map(Number)
  return new Date(Date.UTC(year, month - 1, day + offset)).toISOString().slice(0, 10)
}

function multiCityItinerary(): Artifact {
  const groups = [
    { city: '广州', start: '2026-12-22', days: 3, firstStops: 1 },
    { city: '上海', start: '2026-12-25', days: 2, firstStops: 2 },
    { city: '北京', start: '2026-12-27', days: 5, firstStops: 3 },
  ]
  let point = 0
  const days = groups.flatMap((group, groupIndex) =>
    Array.from({ length: group.days }, (_, index) => {
      const stopCount = index === 0 ? group.firstStops : 1
      return {
        city: group.city,
        date: addDays(group.start, index),
        theme: `${group.city}主题${index + 1}`,
        items: Array.from({ length: stopCount }, (_, itemIndex) => ({
          time: '09:00',
          name: `${group.city}${index + 1}-${itemIndex + 1}`,
          type: '景点',
          lat: 23 + groupIndex + point * 0.001,
          lng: 113 + groupIndex + point++ * 0.001,
        })),
      }
    }),
  )
  return {
    id: 'trip-multi',
    renderer: 'itinerary',
    title: '广州→上海→北京 · 10 天行程',
    provenance: { plugin: 'trip_planner' },
    data: { days },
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

function chipStartingWith(
  root: ParentNode,
  selector: string,
  prefix: string,
): HTMLButtonElement {
  const chip = Array.from(root.querySelectorAll<HTMLButtonElement>(selector))
    .find((item) => item.textContent?.trim().startsWith(prefix))
  if (!chip) throw new Error(`找不到日期按钮：${prefix}`)
  return chip
}

function mountHotelList(hotels: Array<Record<string, unknown>>) {
  const target = document.createElement('div')
  document.body.appendChild(target)
  const app = createApp(HotelListCard as never, { hotels })
  app.mount(target)
  mounted.push(app)
  return target
}

afterEach(async () => {
  // Let TripMap's async Leaflet import settle before the test environment tears down.
  await new Promise((resolve) => setTimeout(resolve, 40))
  while (mounted.length) mounted.pop()!.unmount()
  document.body.innerHTML = ''
  exportMocks.printItinerary.mockReset()
  exportMocks.copyItineraryForNotes.mockReset()
  exportMocks.downloadItineraryHtml.mockReset()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

describe('TripDetailPanel', () => {
  it('keeps all four tabs inside compact 300–420px panel toolbars', () => {
    expect(tripDetailPanelSource).toContain('container: trip-detail / inline-size')
    expect(tripDetailPanelSource).toContain('@container trip-detail (max-width: 430px)')
    expect(tripDetailPanelSource).toContain('@container trip-detail (max-width: 340px)')
    expect(tripDetailPanelSource).toContain('.panel-export span, .panel-expand span { display: none; }')
    expect(tripDetailPanelSource).not.toContain('.trip-tab:nth-child')
  })
  it('renders four tabs, defaults to itinerary, and switches the visible tab panel', async () => {
    const root = mount()
    const tabs = Array.from(root.querySelectorAll<HTMLButtonElement>('[role="tab"]'))

    expect(tabs.map((tab) => tab.textContent?.trim())).toEqual(['行程', '地图', '机票', '酒店'])
    expect(tabs[0].getAttribute('aria-selected')).toBe('true')
    expect(root.querySelector('#trip-panel-itinerary h2')?.textContent).toBe('成都慢游行程')

    tabs[1].click()
    await nextTick()
    expect(tabs[1].getAttribute('aria-selected')).toBe('true')
    expect(root.querySelector('#trip-panel-map')).toBeTruthy()

    tabs[2].click()
    await nextTick()
    expect(tabs[2].getAttribute('aria-selected')).toBe('true')
    expect(root.querySelector('#trip-panel-flights')).toBeTruthy()
    expect(root.querySelector('#trip-panel-flights h2')?.textContent).toBe('0 个航班可查看')
    expect(root.querySelector('.flight-empty')?.textContent).toBe('本轮对话还没有机票结果。')

    tabs[3].click()
    await nextTick()
    expect(tabs[3].getAttribute('aria-selected')).toBe('true')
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

  it('shows collected flights with a count heading and no lock actions in the flights tab', async () => {
    const root = mount({
      flights: [{
        airline: '中国国航 CA1234',
        depart: '08:00',
        arrive: '10:50',
        duration_min: 170,
        price_cny: 760,
        origin: '成都',
        dest: '北京',
        date: '2026-12-23',
        link: 'https://example.test/flight/1',
      }],
    })

    buttonByText(root, '机票').click()
    await nextTick()

    expect(root.querySelector('#trip-panel-flights h2')?.textContent).toBe('1 个航班可查看')
    expect(root.querySelectorAll('.flight-row')).toHaveLength(1)
    expect(root.textContent).toContain('中国国航 CA1234')
    expect(root.textContent).toContain('08:00')
    expect(root.textContent).toContain('¥760')
    expect(root.querySelector('.use-button')).toBeNull()
    expect(root.querySelector('.flight-empty')).toBeNull()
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
    expect(root.querySelector('.stop-desc')).toBeNull()
    expect(root.querySelector('.stop-images')).toBeNull()
  })

  it('renders a transport item using both departure and arrival clocks', () => {
    const artifact = itinerary()
    const data = artifact.data as { days: Array<{ items: Array<Record<string, unknown>> }> }
    data.days[0].items = [{
      time: '11:50',
      end_time: '14:30',
      name: '东航 MU6644 成都 11:50 → 北京 14:30',
      type: 'transport',
    }]
    const root = mount({ artifact })

    expect(root.querySelector('.item-heading strong')?.textContent?.trim())
      .toBe('11:50–14:30 · 东航 MU6644 成都 11:50 → 北京 14:30')
  })

  it('emits close from the close button', async () => {
    const onClose = vi.fn()
    const root = mount({}, { onClose })

    root.querySelector<HTMLButtonElement>('.panel-close')!.click()
    await nextTick()

    expect(onClose).toHaveBeenCalledOnce()
  })

  it('keeps one accessible save label and reserves icon-button width in compact toolbars', () => {
    const root = mount()
    const save = root.querySelector<HTMLButtonElement>('.panel-save')!
    expect(save.getAttribute('aria-label')).toBe('保存到我的行程')
    expect(save.getAttribute('title')).toBe('保存到我的行程')
    expect(save.textContent?.trim()).toBe('保存到我的行程')
    expect(tripDetailPanelSource).toContain('flex: none')
    expect(tripDetailPanelSource).toContain(
      '@container trip-detail (max-width: 430px)',
    )
    expect(tripDetailPanelSource).toMatch(
      /@container trip-detail \(max-width: 430px\)[\s\S]*?\.panel-save span, \.panel-export span, \.panel-expand span \{ display: none; \}/,
    )
    expect(tripDetailPanelSource).toMatch(
      /@container trip-detail \(max-width: 340px\)[\s\S]*?\.panel-save, \.panel-export, \.panel-expand, \.panel-close \{ width: 27px; \}/,
    )
  })

  it('toggles between expand and collapse without persisting state', async () => {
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
    const expanded = buttonByText(expandedRoot, '收起')
    expect(expandedRoot.querySelector('.trip-detail-panel')?.classList.contains('expanded')).toBe(true)
    expect(expanded.getAttribute('aria-label')).toBe('收起行程面板')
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

  it('shows hotel images and details read-only in the itinerary panel', async () => {
    const root = mount({
      hotels: [
        {
          name: '滨江酒店',
          area: '春熙路',
          rating: 4.8,
          star: 4,
          price_cny_per_night: 420,
          link: 'https://example.test/hotel',
          image: 'https://example.test/hotel.jpg',
          summary: '步行到地铁站',
          tags: ['含早餐'],
          city: '成都',
          checkin: '2026-12-23',
          checkout: '2026-12-25',
        },
        {
          name: '天府酒店',
          link: 'https://example.test/hotel-2',
          city: '成都',
          checkin: '2026-12-23',
          checkout: '2026-12-25',
          tags: [],
        },
      ],
    })

    buttonByText(root, '酒店').click()
    await nextTick()

    const rows = Array.from(root.querySelectorAll<HTMLElement>('.hotel-row'))
    expect(rows).toHaveLength(2)
    expect(rows[0].querySelector('.actions a')?.textContent).toContain('查看')
    const thumb = rows[0].querySelector<HTMLImageElement>('.thumb')
    expect(thumb?.getAttribute('src')).toBe('https://example.test/hotel.jpg')
    expect(thumb?.getAttribute('alt')).toBe('滨江酒店')
    expect(thumb?.getAttribute('loading')).toBe('lazy')
    expect(rows[0].textContent).toContain('步行到地铁站')
    expect(rows[0].textContent).toContain('含早餐')
    expect(rows[1].querySelector('.thumb')).toBeNull()
    expect(root.textContent).not.toContain('用这个')
    expect(root.querySelectorAll('.actions button')).toHaveLength(0)
    expect(root.querySelector('#trip-panel-hotels h2')?.textContent).toBe('2 家酒店可探索')
  })

  it('shows a confirm stage banner for an attraction draft and asks to pick hotels', async () => {
    const onConfirmAttraction = vi.fn()
    const artifact = itinerary()
    artifact.provenance = { plugin: 'trip_planner', stage: 'attraction' }
    artifact.data = { ...artifact.data, stage: 'attraction' }
    const root = mount({ artifact }, { onConfirmAttraction })

    expect(root.querySelector('.stage-pill')?.textContent).toBe('景点分配')
    expect(root.querySelector('.stage-banner')?.textContent).toContain('景点分配草案')
    const button = root.querySelector<HTMLButtonElement>('.confirm-attraction')!
    expect(button.textContent?.trim()).toBe('确认景点，去选酒店')
    button.click()
    await nextTick()
    expect(onConfirmAttraction).toHaveBeenCalledWith('trip')

    buttonByText(root, '酒店').click()
    await nextTick()
    expect(root.querySelector('#trip-panel-hotels h2')?.textContent).toBe('酒店')
    expect(root.querySelector('.stage-hint')?.textContent).toContain('确认景点分配后')
    expect(root.querySelectorAll('.hotel-row')).toHaveLength(0)
    expect(root.querySelector('.confirm-attraction')).toBeNull()
  })

  it('renders final embedded hotels read-only and marks the final stage', async () => {
    const artifact = itinerary()
    artifact.provenance = { plugin: 'trip_planner', stage: 'final' }
    artifact.data = {
      ...artifact.data,
      stage: 'final',
      hotels: [{
        name: '广州塔酒店',
        city: '广州',
        checkin: '2026-12-23',
        checkout: '2026-12-25',
        nights: 2,
        price_cny_per_night: 400,
        link: 'https://example.test/hotel',
        anchor: '广州塔',
      }],
      flights: [{
        airline: '中国国航 CA1234',
        origin: '成都',
        dest: '广州',
        date: '2026-12-23',
        depart: '08:00',
        arrive: '10:50',
        price_cny: 760,
      }],
    }
    const root = mount({
      artifact,
      hotels: [{ name: '旧候选酒店', city: '成都' }],
      flights: [],
    })

    expect(root.querySelector('.stage-pill.final')?.textContent).toBe('最终版')
    expect(root.querySelector('.stage-banner')).toBeNull()
    buttonByText(root, '酒店').click()
    await nextTick()
    expect(root.querySelector('#trip-panel-hotels h2')?.textContent).toBe('1 家已确认酒店')
    expect(root.querySelector('#trip-panel-hotels')?.textContent).toContain('广州塔酒店')
    expect(root.querySelector('#trip-panel-hotels')?.textContent).not.toContain('旧候选酒店')
    expect(root.querySelector('.result-group-anchor')?.textContent).toBe('靠近 广州塔')
    expect(root.querySelector('.hotel-row')?.classList.contains('selected')).toBe(true)
    expect(root.querySelectorAll('.actions button')).toHaveLength(0)

    buttonByText(root, '机票').click()
    await nextTick()
    expect(root.querySelector('#trip-panel-flights h2')?.textContent).toBe('1 个航班可查看')
    expect(root.querySelector('#trip-panel-flights')?.textContent).toContain('中国国航 CA1234')
  })

  it('keeps hotel lock controls enabled by default for chat cards', () => {
    const root = mountHotelList([{ name: '滨江酒店', tags: [] }])

    expect(root.querySelector('.actions button')?.textContent).toBe('用这个')
  })

  it('renders city segments, ten dated day chips, and city/date headers for a multi-city itinerary', () => {
    const root = mount({ artifact: multiCityItinerary() })
    const cities = Array.from(root.querySelectorAll<HTMLButtonElement>('.itinerary-city-chips .city-chip'))
    const chips = Array.from(root.querySelectorAll<HTMLButtonElement>('.itinerary-chips .day-chip'))

    expect(cities.map((chip) => chip.textContent?.trim())).toEqual([
      '广州 3 天', '上海 2 天', '北京 5 天',
    ])
    expect(cities[0].classList.contains('selected')).toBe(true)
    expect(cities[0].getAttribute('aria-pressed')).toBe('true')
    expect(root.querySelector('.itinerary-city-chips')?.getAttribute('aria-label')).toBe('选择城市')
    expect(chips).toHaveLength(10)
    expect(chips[0].getAttribute('aria-pressed')).toBe('true')
    expect(chips[0].textContent?.trim().startsWith('第 1 天')).toBe(true)
    expect(chips[0].querySelector('.day-chip-date')?.textContent).toBe('12-22')
    expect(chips[9].querySelector('.day-chip-date')?.textContent).toBe('12-31')
    expect(chips[0].getAttribute('aria-label')).toBe('第 1 天 2026-12-22')
    expect(chips[9].getAttribute('title')).toBe('第 10 天 2026-12-31')

    const headers = Array.from(root.querySelectorAll('.itinerary-day header'))
    expect(headers[0].querySelector('.day-city')?.textContent).toBe('广州')
    expect(headers[0].querySelector('.day-date')?.textContent).toBe('2026-12-22')
    expect(headers[3].querySelector('.day-city')?.textContent).toBe('上海')
    expect(headers[3].querySelector('.day-date')?.textContent).toBe('2026-12-25')
    expect(headers[5].querySelector('.day-city')?.textContent).toBe('北京')
    expect(headers[5].querySelector('.day-date')?.textContent).toBe('2026-12-27')
  })

  it('syncs city selection when clicking a city or any day chip', async () => {
    const root = mount({ artifact: multiCityItinerary() })
    const cityChip = (text: string) => Array.from(
      root.querySelectorAll<HTMLButtonElement>('.itinerary-city-chips .city-chip'),
    ).find((chip) => chip.textContent?.trim() === text)!
    const dayChips = () => Array.from(
      root.querySelectorAll<HTMLButtonElement>('.itinerary-chips .day-chip'),
    )

    cityChip('上海 2 天').click()
    await nextTick()
    expect(dayChips()[3].classList.contains('selected')).toBe(true)
    expect(dayChips()[3].getAttribute('aria-pressed')).toBe('true')
    expect(cityChip('上海 2 天').classList.contains('selected')).toBe(true)
    expect(cityChip('广州 3 天').classList.contains('selected')).toBe(false)

    chipStartingWith(root, '.itinerary-chips .day-chip', '第 8 天').click()
    await nextTick()
    expect(dayChips()[7].classList.contains('selected')).toBe(true)
    expect(dayChips()[7].getAttribute('aria-pressed')).toBe('true')
    expect(cityChip('北京 5 天').classList.contains('selected')).toBe(true)
    expect(cityChip('上海 2 天').classList.contains('selected')).toBe(false)
  })

  it('keeps city segments and all day chips in the map tab and switches map stops with the selected day', async () => {
    const root = mount({ artifact: multiCityItinerary() })

    buttonByText(root, '地图').click()
    await nextTick()

    const cityButtons = () => Array.from(
      root.querySelectorAll<HTMLButtonElement>('.map-overlay .city-chip'),
    )
    const mapDays = () => Array.from(
      root.querySelectorAll<HTMLButtonElement>('.map-chips .day-chip'),
    )
    expect(cityButtons().map((chip) => chip.textContent?.trim())).toEqual([
      '广州 3 天', '上海 2 天', '北京 5 天',
    ])
    expect(root.querySelector('.map-city-chips')?.getAttribute('aria-label')).toBe('选择地图城市')
    expect(mapDays()).toHaveLength(10)
    expect(mapDays()[0].querySelector('.day-chip-date')?.textContent).toBe('12-22')
    expect(mapDays()[9].querySelector('.day-chip-date')?.textContent).toBe('12-31')
    expect(root.querySelectorAll('.stop-strip .stop-chip')).toHaveLength(1)
    expect(cityButtons()[0].classList.contains('selected')).toBe(true)
    expect(mapDays()[0].classList.contains('selected')).toBe(true)

    cityButtons()[1].click()
    await nextTick()
    expect(root.querySelectorAll('.stop-strip .stop-chip')).toHaveLength(2)
    expect(cityButtons()[1].classList.contains('selected')).toBe(true)
    expect(mapDays()[3].classList.contains('selected')).toBe(true)

    mapDays()[7].click()
    await nextTick()
    expect(mapDays()[7].classList.contains('selected')).toBe(true)
    expect(cityButtons()[2].classList.contains('selected')).toBe(true)
    expect(root.querySelectorAll('.stop-strip .stop-chip')).toHaveLength(1)

    cityButtons()[2].click()
    await nextTick()
    expect(mapDays()[5].classList.contains('selected')).toBe(true)
    expect(root.querySelectorAll('.stop-strip .stop-chip')).toHaveLength(3)
    expect(
      Array.from(root.querySelectorAll('.stop-strip .stop-chip > span'))
        .map((item) => item.textContent),
    ).toEqual(['1', '2', '3'])

    await new Promise((resolve) => setTimeout(resolve, 40))
    buttonByText(root, '酒店').click()
    await nextTick()
    expect(root.querySelector('.city-chips')).toBeNull()
    expect(root.querySelector('.day-chips')).toBeNull()
  })

  it('keeps legacy single-city output without city segments or date chips', () => {
    const root = mount()

    expect(root.querySelector('.city-chips')).toBeNull()
    expect(root.querySelector('.map-city-chips')).toBeNull()
    const chips = Array.from(root.querySelectorAll<HTMLButtonElement>('.itinerary-chips .day-chip'))
    expect(chips.map((chip) => chip.textContent?.trim())).toEqual([
      '第 1 天', '第 2 天', '第 3 天',
    ])
    expect(chips[0].querySelector('.day-chip-date')).toBeNull()
    expect(root.querySelector('.day-city')).toBeNull()
    expect(root.querySelector('.day-date')).toBeNull()
  })

  it('renders inline citations in headings and cross-referenced copy with safe links', async () => {
    const artifact: Artifact = {
      id: 'trip-guide',
      renderer: 'itinerary',
      title: '北京图文行程',
      provenance: { plugin: 'trip_planner' },
      data: {
        days: [{
          city: '北京',
          date: '2026-12-23',
          theme: '皇城',
          items: [
            {
              time: '09:00',
              name: '故宫',
              type: '景点',
              lat: 39.9163,
              lng: 116.3972,
              description: '红墙金瓦，适合清晨游览。\n建议从午门进入。',
              images: [
                {
                  url: '/api/knowledge/xhs-image?path=a.webp',
                  alt: '故宫 · 故宫攻略',
                  source: '小红书《故宫攻略》（作者A）',
                  source_url: 'https://www.xiaohongshu.com/explore/abc',
                },
                {
                  url: '/api/knowledge/xhs-image?path=b.webp',
                  source: '小红书《角楼》',
                  source_url: 'javascript:alert(1)',
                },
                {
                  url: '/api/knowledge/xhs-image?path=c.webp',
                  alt: '第三张',
                  source: '小红书《第三篇》',
                  source_url: 'https://example.test/3',
                },
              ],
            },
            {
              time: '11:00',
              name: '天安门广场',
              type: '景点',
              notes: '从故宫南门出来，步行到天安门广场，可参考故宫攻略。',
              images: [{
                url: '/api/knowledge/xhs-image?path=tam.webp',
                alt: '天安门广场 · 攻略',
                source: '小红书《天安门》',
                source_url: 'https://example.test/tam',
              }],
            },
          ],
        }],
      },
    }
    const root = mount({ artifact })

    expect(root.querySelector('.stop-desc')?.textContent)
      .toBe('红墙金瓦，适合清晨游览。\n建议从午门进入。')
    const headingLinks = Array.from(
      root.querySelectorAll<HTMLAnchorElement>('.item-heading .inline-citation'),
    )
    expect(headingLinks).toHaveLength(2)
    expect(headingLinks[0].textContent?.trim()).toBe('故宫')
    expect(headingLinks[0].getAttribute('href')).toBe('https://www.xiaohongshu.com/explore/abc')
    expect(headingLinks[0].getAttribute('target')).toBe('_blank')
    expect(headingLinks[0].getAttribute('rel')).toBe('noopener noreferrer')
    const firstThumb = headingLinks[0].querySelector<HTMLImageElement>('.inline-citation-thumb')
    expect(firstThumb?.getAttribute('src')).toBe('/api/knowledge/xhs-image?path=a.webp')
    expect(firstThumb?.getAttribute('alt')).toBe('故宫')
    expect(firstThumb?.getAttribute('loading')).toBe('lazy')
    expect(firstThumb?.getAttribute('width')).toBe('22')
    expect(firstThumb?.getAttribute('height')).toBe('22')
    expect(headingLinks[1].textContent?.trim()).toBe('天安门广场')
    expect(headingLinks[1].getAttribute('href')).toBe('https://example.test/tam')

    const noteLinks = Array.from(
      root.querySelectorAll<HTMLAnchorElement>('.item-notes .inline-citation'),
    )
    expect(noteLinks.map((link) => link.textContent?.trim()))
      .toEqual(['故宫', '天安门广场', '故宫攻略'])
    expect(noteLinks[0].getAttribute('href')).toBe('https://www.xiaohongshu.com/explore/abc')
    expect(noteLinks[0].querySelector('.inline-citation-thumb')?.getAttribute('src'))
      .toBe('/api/knowledge/xhs-image?path=a.webp')
    expect(noteLinks[1].getAttribute('href')).toBe('https://example.test/tam')
    expect(noteLinks[2].getAttribute('href')).toBe('https://www.xiaohongshu.com/explore/abc')
    expect(root.querySelector('.stop-images')).toBeNull()
    expect(root.querySelector('.stop-image-card')).toBeNull()
    expect(root.querySelector('.image-source')).toBeNull()
    expect(root.innerHTML).not.toContain('javascript:')
    expect(root.innerHTML).not.toContain('b.webp')
    expect(root.innerHTML).not.toContain('c.webp')
    expect(root.innerHTML).not.toContain('第三篇')

    buttonByText(root, '地图').click()
    await nextTick()
    expect(root.querySelectorAll('.stop-strip .stop-chip')).toHaveLength(1)
  })

  it('filters unsafe image urls and hides broken thumbnails after load errors', async () => {
    const artifact: Artifact = {
      id: 'trip-broken-images',
      renderer: 'itinerary',
      title: '坏图行程',
      provenance: { plugin: 'trip_planner' },
      data: {
        days: [{
          city: '北京',
          theme: '测试',
          items: [
            {
              time: '09:00',
              name: '故宫',
              type: '景点',
              images: [
                {
                  url: '/api/knowledge/xhs-image?path=ok.webp',
                  source: '小红书《故宫》',
                  source_url: 'https://example.test/post',
                },
                { url: 'javascript:alert(1)' },
                { url: '//evil.example/x.png' },
                { url: 'http://example.test/pic.png', source: '外链图' },
                { url: 'not-a-url' },
                {},
                null,
              ],
            },
            {
              time: '11:00',
              name: '无图',
              type: '景点',
              images: [{ url: 'javascript:void(0)' }, { url: '' }],
            },
            {
              time: '13:00',
              name: '前门大街',
              type: '景点',
              images: [{
                url: '/api/knowledge/xhs-image?path=qianmen.webp',
                source: '小红书《前门》',
                source_url: 'javascript:alert(1)',
              }],
            },
          ],
        }],
      },
    }
    const root = mount({ artifact })

    const citations = Array.from(root.querySelectorAll<HTMLElement>('.item-heading .inline-citation'))
    expect(citations).toHaveLength(2)
    expect(citations[0].tagName).toBe('A')
    expect(citations[0].getAttribute('href')).toBe('https://example.test/post')
    expect(citations[1].tagName).toBe('SPAN')
    expect(citations[1].classList.contains('preview-only')).toBe(true)
    expect(citations[1].getAttribute('tabindex')).toBe('0')
    expect(citations[1].hasAttribute('href')).toBe(false)
    let images = Array.from(root.querySelectorAll<HTMLImageElement>('.inline-citation-thumb'))
    expect(images.map((image) => image.getAttribute('src'))).toEqual([
      '/api/knowledge/xhs-image?path=ok.webp',
      '/api/knowledge/xhs-image?path=qianmen.webp',
    ])
    expect(root.innerHTML).not.toContain('javascript:')
    expect(root.innerHTML).not.toContain('//evil.example')
    expect(root.innerHTML).not.toContain('not-a-url')
    expect(root.innerHTML).not.toContain('pic.png')

    images[0].dispatchEvent(new Event('error'))
    await nextTick()
    images = Array.from(root.querySelectorAll<HTMLImageElement>('.inline-citation-thumb'))
    expect(images.map((image) => image.getAttribute('src'))).toEqual([
      '/api/knowledge/xhs-image?path=qianmen.webp',
    ])
    expect(root.querySelectorAll('.item-heading .inline-citation')).toHaveLength(2)
    expect(root.querySelector('.item-heading .inline-citation')?.textContent?.trim()).toBe('故宫')

    images[0].dispatchEvent(new Event('error'))
    await nextTick()
    expect(root.querySelectorAll('.inline-citation-thumb')).toHaveLength(0)
    expect(root.querySelectorAll('.item-heading .inline-citation')).toHaveLength(2)

    citations[1].dispatchEvent(new Event('mouseenter'))
    await nextTick()
    const popover = document.querySelector<HTMLElement>('.image-preview-popover')
    expect(popover?.querySelector('img')?.getAttribute('src'))
      .toBe('/api/knowledge/xhs-image?path=qianmen.webp')
    expect(popover?.querySelector('.image-preview-copy strong')?.textContent).toBe('前门大街')
    expect(root.innerHTML).not.toContain('javascript:')
  })

  it('renders item type tags in Chinese and hides unknown English types', () => {
    const artifact: Artifact = {
      id: 'trip-types',
      renderer: 'itinerary',
      title: '交通与景点',
      provenance: { plugin: 'trip_planner' },
      data: {
        days: [{
          city: '北京',
          theme: '市内移动',
          items: [
            { time: '09:00', name: '地铁', type: 'transport' },
            { time: '10:00', name: '故宫', type: 'poi' },
            { time: '12:00', name: '午餐', type: 'meal' },
            { time: '13:00', name: '未知类型', type: 'mystery-kind' },
          ],
        }],
      },
    }
    const root = mount({ artifact })

    expect(Array.from(root.querySelectorAll('.item-type')).map((tag) => tag.textContent))
      .toEqual(['交通', '景点', '餐饮'])
    expect(root.innerHTML).not.toContain('transport')
    expect(root.innerHTML).not.toContain('mystery-kind')
  })

  it('groups flights by route leg and date in the flights tab', async () => {
    const flight = (
      origin: string,
      dest: string,
      date: string,
      airline: string,
      price: number,
    ) => ({
      airline,
      depart: '08:00',
      arrive: '10:00',
      duration_min: 120,
      price_cny: price,
      origin,
      dest,
      date,
      link: 'https://example.test/flight',
    })
    const root = mount({
      flights: [
        {
          ...flight('成都', '北京', '2026-12-23', '中国国航 CA1234', 760),
          fromCity: '成都',
          toCity: '北京',
        },
        {
          ...flight('成都', '北京', '2026-12-23', '四川航空 3U8888', 820),
          fromCity: '成都',
          toCity: '北京',
        },
        {
          ...flight('北京', '上海', '2026-12-26', '中国国航 CA5678', 980),
          fromCity: '北京',
          toCity: '上海',
        },
      ],
    })

    buttonByText(root, '机票').click()
    await nextTick()

    expect(root.querySelector('#trip-panel-flights h2')?.textContent).toBe('3 个航班可查看')
    const groups = Array.from(root.querySelectorAll('.flight-group'))
    expect(groups).toHaveLength(2)
    expect(groups.map((group) => group.querySelector('.result-group-header strong')?.textContent))
      .toEqual(['成都 → 北京', '北京 → 上海'])
    expect(groups.map((group) => group.querySelector('.result-group-date')?.textContent))
      .toEqual(['12-23', '12-26'])
    expect(groups.map((group) => group.querySelector('.result-group-header small')?.textContent))
      .toEqual(['2 个航班', '1 个航班'])
    expect(root.querySelectorAll('.flight-row')).toHaveLength(3)
  })

  it('groups hotels by normalized city and stay dates in the hotels tab', async () => {
    const root = mount({
      hotels: [
        {
          name: '广州塔酒店',
          city: '广州市',
          checkin: '2026-12-22',
          checkout: '2026-12-25',
          tags: [],
        },
        {
          name: '珠江酒店',
          city: '广州',
          checkin: '2026-12-22',
          checkout: '2026-12-25',
          tags: [],
        },
        {
          name: '外滩酒店',
          city: '上海市',
          checkin: '2026-12-25',
          checkout: '2026-12-27',
          tags: [],
        },
      ],
    })

    buttonByText(root, '酒店').click()
    await nextTick()

    expect(root.querySelector('#trip-panel-hotels h2')?.textContent).toBe('3 家酒店可探索')
    const groups = Array.from(root.querySelectorAll('.hotel-group'))
    expect(groups).toHaveLength(2)
    expect(groups.map((group) => group.querySelector('.result-group-header strong')?.textContent))
      .toEqual(['广州', '上海'])
    expect(groups.map((group) => group.querySelector('.result-group-date')?.textContent))
      .toEqual(['2026-12-22 至 2026-12-25', '2026-12-25 至 2026-12-27'])
    expect(groups.map((group) => group.querySelector('.result-group-header small')?.textContent))
      .toEqual(['2 家酒店', '1 家酒店'])
    expect(root.querySelectorAll('.hotel-row')).toHaveLength(3)
  })

  it('keeps same-city split segments separate for candidates and confirmed final hotels', async () => {
    const segmentedHotels = [
      {
        name: '珠江酒店',
        city: '广州',
        checkin: '2026-12-23',
        checkout: '2026-12-25',
        stayKey: '广州|2026-12-23|2026-12-25',
        anchor: '广州塔',
        tags: [],
      },
      {
        name: '珠江酒店',
        city: '广州',
        checkin: '2026-12-25',
        checkout: '2026-12-27',
        stayKey: '广州|2026-12-25|2026-12-27',
        anchor: '越秀公园',
        tags: [],
      },
    ]
    const candidate = mount({ hotels: segmentedHotels })
    buttonByText(candidate, '酒店').click()
    await nextTick()
    let groups = Array.from(candidate.querySelectorAll<HTMLElement>('.hotel-group'))
    expect(groups).toHaveLength(2)
    expect(groups.map((group) => group.querySelector('.result-group-date')?.textContent))
      .toEqual(['2026-12-23 至 2026-12-25', '2026-12-25 至 2026-12-27'])
    expect(groups.map((group) => group.querySelector('.result-group-anchor')?.textContent))
      .toEqual(['靠近 广州塔', '靠近 越秀公园'])

    const finalArtifact = itinerary()
    finalArtifact.provenance = { plugin: 'trip_planner', stage: 'final' }
    finalArtifact.data = {
      ...finalArtifact.data,
      hotels: segmentedHotels,
    }
    const final = mount({ artifact: finalArtifact, hotels: [] })
    buttonByText(final, '酒店').click()
    await nextTick()
    groups = Array.from(final.querySelectorAll<HTMLElement>('.hotel-group'))
    expect(groups).toHaveLength(2)
    expect(groups.every((group) => group.querySelectorAll('.hotel-row.selected').length === 1))
      .toBe(true)
    expect(final.querySelector('#trip-panel-hotels h2')?.textContent)
      .toBe('2 家已确认酒店')
  })

  it('shows a teleported image preview on inline citation hover and hides it on leave', async () => {
    const artifact: Artifact = {
      id: 'trip-preview',
      renderer: 'itinerary',
      title: '图片预览',
      provenance: { plugin: 'trip_planner' },
      data: {
        days: [{
          city: '北京',
          theme: '皇城',
          items: [{
            time: '09:00',
            name: '北海公园',
            type: 'poi',
            images: [{
              url: '/api/knowledge/xhs-image?path=beihai.webp',
              alt: '北海公园白塔',
              source: '小红书《北海公园攻略》',
              source_url: 'https://www.xiaohongshu.com/explore/beihai',
            }],
          }],
        }],
      },
    }
    const root = mount({ artifact })
    const link = root.querySelector<HTMLAnchorElement>('.item-heading .inline-citation')!
    expect(link).toBeTruthy()
    expect(link.getAttribute('href')).toBe('https://www.xiaohongshu.com/explore/beihai')
    expect(link.textContent?.trim()).toBe('北海公园')
    expect(document.querySelector('.image-preview-popover')).toBeNull()

    link.dispatchEvent(new Event('mouseenter'))
    await nextTick()

    const popover = document.querySelector<HTMLElement>('.image-preview-popover')
    expect(popover).toBeTruthy()
    expect(popover!.getAttribute('role')).toBe('tooltip')
    const image = popover!.querySelector<HTMLImageElement>('img')
    expect(image?.getAttribute('src')).toBe('/api/knowledge/xhs-image?path=beihai.webp')
    expect(image?.getAttribute('alt')).toBe('北海公园')
    expect(popover!.querySelector('.image-preview-copy strong')?.textContent).toBe('北海公园')
    expect(popover!.querySelector('.image-preview-copy span')?.textContent)
      .toBe('点击查看图片和详情')

    link.dispatchEvent(new Event('mouseleave'))
    await nextTick()
    expect(document.querySelector('.image-preview-popover')).toBeNull()

    link.dispatchEvent(new Event('focus'))
    await nextTick()
    expect(document.querySelector('.image-preview-popover')).toBeTruthy()
    root.querySelector<HTMLElement>('.itinerary-scroll')!.dispatchEvent(new Event('scroll'))
    await nextTick()
    expect(document.querySelector('.image-preview-popover')).toBeNull()

    link.dispatchEvent(new Event('focus'))
    await nextTick()
    expect(document.querySelector('.image-preview-popover')).toBeTruthy()
    window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }))
    await nextTick()
    expect(document.querySelector('.image-preview-popover')).toBeNull()
  })

  it('opens the export menu and exports as PDF, notes copy, or HTML download', async () => {
    const onNotify = vi.fn()
    exportMocks.printItinerary.mockResolvedValue(undefined)
    exportMocks.copyItineraryForNotes.mockResolvedValue('rich')
    exportMocks.downloadItineraryHtml.mockResolvedValue('北京行程.html')
    const root = mount({}, { onNotify })
    const button = root.querySelector<HTMLButtonElement>('.panel-export')!
    expect(button.getAttribute('aria-expanded')).toBe('false')
    expect(root.querySelector('.export-menu')).toBeNull()

    button.click()
    await nextTick()
    expect(button.getAttribute('aria-expanded')).toBe('true')
    expect(Array.from(root.querySelectorAll<HTMLButtonElement>('.export-item'))
      .map((item) => item.textContent?.trim()))
      .toEqual(['导出 PDF', '复制到备忘录', '下载 HTML'])

    window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }))
    await nextTick()
    expect(root.querySelector('.export-menu')).toBeNull()

    button.click()
    await nextTick()
    expect(root.querySelector('.export-menu')).toBeTruthy()
    document.body.click()
    await nextTick()
    expect(root.querySelector('.export-menu')).toBeNull()

    const choose = async (label: string) => {
      button.click()
      await nextTick()
      const item = Array.from(root.querySelectorAll<HTMLButtonElement>('.export-item'))
        .find((node) => node.textContent?.trim() === label)!
      expect(item).toBeTruthy()
      item.click()
      await nextTick()
      await new Promise((resolve) => setTimeout(resolve, 0))
      await nextTick()
      expect(root.querySelector('.export-menu')).toBeNull()
    }

    await choose('导出 PDF')
    expect(exportMocks.printItinerary).toHaveBeenCalledOnce()
    expect(exportMocks.printItinerary.mock.calls[0][0]).toMatchObject({ id: 'trip' })
    expect(onNotify).toHaveBeenCalledWith('已打开打印窗口，可选择“另存为 PDF”')

    await choose('复制到备忘录')
    expect(exportMocks.copyItineraryForNotes).toHaveBeenCalledOnce()
    expect(onNotify).toHaveBeenCalledWith('已复制行程，可直接粘贴到备忘录')

    await choose('下载 HTML')
    expect(exportMocks.downloadItineraryHtml).toHaveBeenCalledOnce()
    expect(onNotify).toHaveBeenCalledWith('已下载 北京行程.html')
  })

  it('shows the matched itinerary landmark anchor on hotel groups', async () => {
    const root = mount({
      hotels: [
        {
          name: '广州塔附近酒店',
          city: '广州',
          checkin: '2026-12-22',
          checkout: '2026-12-25',
          anchor: '广州塔',
          area: '广州塔',
          rating: 4.8,
          star: 4,
          price_cny_per_night: 400,
          link: 'https://example.test/hotel/gz',
          image: 'https://example.test/hotel/gz.jpg',
          summary: '步行到广州塔',
          tags: ['含早餐', '近地铁'],
        },
        {
          name: '上海城市酒店',
          city: '上海',
          checkin: '2026-12-25',
          checkout: '2026-12-27',
          tags: [],
        },
      ],
    })

    buttonByText(root, '酒店').click()
    await nextTick()

    const groups = Array.from(root.querySelectorAll<HTMLElement>('.hotel-group'))
    expect(groups).toHaveLength(2)
    expect(groups[0].querySelector('.result-group-anchor')?.textContent).toBe('靠近 广州塔')
    expect(groups[0].textContent).toContain('广州塔附近酒店')
    expect(groups[0].textContent).toContain('4星')
    expect(groups[0].textContent).toContain('评分 4.8')
    expect(groups[0].textContent).toContain('广州塔')
    expect(groups[0].textContent).toContain('步行到广州塔')
    expect(groups[0].textContent).toContain('含早餐')
    expect(groups[0].querySelector<HTMLImageElement>('.thumb')?.getAttribute('src'))
      .toBe('https://example.test/hotel/gz.jpg')
    expect(groups[1].querySelector('.result-group-anchor')).toBeNull()
    expect(groups[1].textContent).toContain('上海城市酒店')
  })
})
