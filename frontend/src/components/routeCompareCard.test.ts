// @vitest-environment happy-dom

import { createApp, nextTick } from 'vue'
import { afterEach, describe, expect, it, vi } from 'vitest'
import ArtifactCard from './cards/ArtifactCard.vue'
import RouteCompareCard from './cards/RouteCompareCard.vue'
import type { Artifact } from '../types/chat'

const mounted: Array<ReturnType<typeof createApp>> = []

function mountArtifact(
  data: Record<string, unknown>,
  demo = false,
  listeners: Record<string, (...args: never[]) => unknown> = {},
): HTMLElement {
  const target = document.createElement('div')
  document.body.appendChild(target)
  const artifact: Artifact = {
    id: 'route-card',
    renderer: 'route-compare',
    title: '多城市路线参考价',
    provenance: {
      plugin: 'route_planner',
      tool: 'compare_routes',
      demo,
      fallback: false,
    },
    data,
  }
  const app = createApp(ArtifactCard, { artifact, ...listeners })
  app.mount(target)
  mounted.push(app)
  return target
}

function mountRouteCard(
  data: Record<string, unknown>,
  listeners: Record<string, (...args: never[]) => unknown> = {},
): HTMLElement {
  const target = document.createElement('div')
  document.body.appendChild(target)
  const app = createApp(RouteCompareCard as never, { data, ...listeners })
  app.mount(target)
  mounted.push(app)
  return target
}

function flightLeg(
  date: string,
  origin: string,
  dest: string,
  carrier: string,
  price: number,
  depTime: string,
  arrTime: string,
  depPlace: string,
  arrPlace: string,
  url: string,
) {
  return {
    key: `${origin}-${dest}-${date}`,
    date,
    origin,
    dest,
    mode: 'flight',
    status: 'ok',
    price_cny: price,
    carrier,
    dep_time: depTime,
    arr_time: arrTime,
    dep_place: depPlace,
    arr_place: arrPlace,
    duration_min: 140,
    url,
    source: 'tianyi-travel',
    demo: false,
    cached: false,
    message: '',
  }
}

function hotel(
  name: string,
  price: number,
  star: number,
  rating: number,
  area: string,
  url: string,
) {
  return { name, price_cny_per_night: price, star, rating, area, url }
}

function stay(
  city: string,
  checkin: string,
  checkout: string,
  price: number,
  hotels: ReturnType<typeof hotel>[],
) {
  return {
    city,
    checkin,
    checkout,
    nights: 3,
    status: 'ok',
    price_cny_per_night: price,
    total_cny: price * 3,
    hotels,
    source: 'tianyi-travel',
    demo: false,
    cached: false,
    message: '',
  }
}

// The fixture mirrors the route-compare contract and keeps the prices internally consistent.
function completeData(): any {
  return {
    request: {
      origin: '成都',
      destinations: ['北京', '上海', '广州'],
      days_total: 10,
      start_date: '2026-10-01',
      end_date: '2026-10-10',
      nights: 9,
      days_per_city: { 北京: 3, 上海: 3, 广州: 4 },
      return_to_origin: true,
      travelers: 1,
      rooms: 1,
    },
    routes: [{
      index: 0,
      rank: 1,
      complete: true,
      order: ['北京', '上海', '广州'],
      flight_cny: 2600,
      hotel_cny: 4620,
      total_cny: 7220,
      partial_cny: 7220,
      legs: [
        flightLeg(
          '2026-10-01', '成都', '北京', '中国国航 CA1234', 760,
          '08:00', '10:50', '双流T2', '首都T3', 'https://example.test/flight/1',
        ),
        flightLeg(
          '2026-10-04', '北京', '上海', '东方航空 MU5101', 620,
          '09:10', '11:25', '首都T2', '虹桥T2', 'https://example.test/flight/2',
        ),
        flightLeg(
          '2026-10-07', '上海', '广州', '南方航空 CZ3524', 540,
          '10:20', '12:55', '浦东T2', '白云T2', 'https://example.test/flight/3',
        ),
        flightLeg(
          '2026-10-10', '广州', '成都', '四川航空 3U8736', 680,
          '18:15', '20:45', '白云T1', '天府T2', 'https://example.test/flight/4',
        ),
      ],
      stays: [
        stay('北京', '2026-10-01', '2026-10-04', 540, [
          hotel('北京酒店 1', 420, 4, 4.6, '东城区', 'https://example.test/hotel/1'),
          hotel('北京酒店 2', 480, 4, 4.7, '朝阳区', 'https://example.test/hotel/2'),
          hotel('北京酒店 3', 540, 4, 4.8, '西城区', 'https://example.test/hotel/3'),
          hotel('北京酒店 4', 600, 5, 4.9, '国贸', 'https://example.test/hotel/4'),
        ]),
        stay('上海', '2026-10-04', '2026-10-07', 480, [
          hotel('上海酒店', 480, 4, 4.7, '静安区', 'https://example.test/hotel/5'),
        ]),
        stay('广州', '2026-10-07', '2026-10-10', 520, [
          hotel('广州酒店', 520, 4, 4.7, '天河区', 'https://example.test/hotel/6'),
        ]),
      ],
      missing: [],
    }],
    guides: [
      {
        city: '北京',
        status: 'ok',
        snapshot_date: '2026-11-01',
        notes: [
          {
            title: '北京三日路线笔记',
            author: '旅行作者甲',
            url: 'https://example.test/guide/1',
            likes: 88,
          },
          {
            title: '胡同散步地图',
            author: '旅行作者乙',
            url: 'https://example.test/guide/2',
            likes: 32,
          },
        ],
      },
      {
        city: '上海',
        status: 'empty',
        snapshot_date: '2026-11-01',
        notes: [],
      },
    ],
    stats: {
      flight_queries: 18,
      hotel_queries: 11,
      train_queries: 0,
      failed: 0,
      dropped_routes: 0,
      elapsed_ms: 41234,
    },
    generated_at: '2026-12-21T15:30:00+08:00',
    notes: [
      '价格为参考价，实时变动，以预订链接页为准。',
      '酒店参考价取返回列表每晚价的中位数。',
    ],
  }
}

afterEach(() => {
  while (mounted.length) mounted.pop()!.unmount()
  document.body.innerHTML = ''
})

describe('route compare card', () => {
  it('renders a complete route, expands its details, and safely opens external links', async () => {
    const root = mountArtifact(completeData())
    const text = root.textContent || ''

    expect(root.querySelector('.route-compare')).toBeTruthy()
    expect(text).toContain('成都 → 北京 → 上海 → 广州 → 成都')
    expect(text).toContain('2026年10月1日 – 10月10日')
    expect(text).toContain('10 天 9 晚')
    expect(text).toContain('1 人')
    expect(text).toContain('1 间大床房')
    expect(root.querySelector('button[aria-label="修改人数和房型"]')).toBeNull()
    expect(root.querySelector('.party-edit')).toBeNull()
    expect(text).toContain('最低参考总价')
    expect(text).toContain('¥7,220')
    expect(text).toContain('中国国航 CA1234')
    expect(text).toContain('08:00 – 10:50')
    expect(text).toContain('双流T2 → 首都T3')
    expect(text).toContain('¥760')
    expect(text).toContain('北京酒店 1')
    expect(text).toContain('北京酒店 2')
    expect(text).toContain('北京酒店 3')
    expect(text).not.toContain('北京酒店 4')
    expect(text).toContain('北京三日路线笔记')
    expect(text).toContain('旅行作者甲')
    expect(text).toContain('暂无采集攻略')
    expect(text).toContain('酒店参考价取返回列表每晚价的中位数。')
    expect(root.querySelector('.fetched-at time')?.textContent).toMatch(/\d{2}:\d{2}/)

    const links = [...root.querySelectorAll<HTMLAnchorElement>('.route-compare a[href]')]
    expect(links.length).toBeGreaterThanOrEqual(10)
    for (const link of links) {
      expect(link.target).toBe('_blank')
      expect(link.rel).toBe('noopener noreferrer')
    }

    const toggle = root.querySelector<HTMLButtonElement>('.route-toggle')!
    expect(toggle.getAttribute('aria-expanded')).toBe('true')
    expect(root.querySelector('.route-details')).toBeTruthy()
    toggle.click()
    await nextTick()
    expect(toggle.getAttribute('aria-expanded')).toBe('false')
    expect(root.querySelector('.route-details')).toBeNull()
    toggle.click()
    await nextTick()
    expect(root.querySelector('.route-details')).toBeTruthy()
  })

  it('shows hotel photos, facts, summaries, tags, booking links and extra hotels on demand', async () => {
    const data = completeData()
    Object.assign(data.routes[0].stays[0].hotels[0], {
      image: 'https://example.test/hotel/photo.jpg',
      summary: '近地铁，步行可达商圈',
      tags: ['免费停车', '含早餐', '近地铁'],
    })
    const root = mountArtifact(data)
    const first = root.querySelector<HTMLElement>('.hotel-row')!

    expect(first.querySelector('img.hotel-thumb')?.getAttribute('src'))
      .toBe('https://example.test/hotel/photo.jpg')
    expect(first.textContent).toContain('北京酒店 1')
    expect(first.textContent).toContain('4 星 · 评分 4.6 · 东城区')
    expect(first.textContent).toContain('近地铁，步行可达商圈')
    expect([...first.querySelectorAll('.hotel-tags span')].map((tag) => tag.textContent))
      .toEqual(['免费停车', '含早餐', '近地铁'])
    expect(first.querySelector<HTMLAnchorElement>('a.hotel-link')?.getAttribute('href'))
      .toBe('https://example.test/hotel/1')
    expect(first.querySelector<HTMLAnchorElement>('a.hotel-link')?.rel)
      .toBe('noopener noreferrer')

    expect(root.textContent).not.toContain('北京酒店 4')
    const toggle = root.querySelector<HTMLButtonElement>('.hotel-more button')!
    expect(toggle.textContent?.trim()).toBe('展开全部 4 家酒店')
    toggle.click()
    await nextTick()
    expect(root.textContent).toContain('北京酒店 4')
    expect(root.querySelectorAll('.hotel-row')).toHaveLength(6)
    expect(root.querySelector<HTMLButtonElement>('.hotel-more button')?.textContent?.trim())
      .toBe('收起酒店')
    root.querySelector<HTMLButtonElement>('.hotel-more button')!.click()
    await nextTick()
    expect(root.textContent).not.toContain('北京酒店 4')
  })

  it('drops unsafe hotel image and booking URLs before rendering', () => {
    const data = completeData()
    Object.assign(data.routes[0].stays[0].hotels[0], {
      image: 'javascript:alert(1)',
      url: 'javascript:alert(2)',
      summary: '安全测试',
    })
    const root = mountArtifact(data)
    const first = root.querySelector<HTMLElement>('.hotel-row')!

    expect(first.querySelector('img.hotel-thumb')).toBeNull()
    expect(first.querySelector('a.hotel-link')).toBeNull()
    expect(first.textContent).toContain('安全测试')
  })

  it('keeps empty, failed, and timed-out legs distinct and shows only the known partial price', () => {
    const data = completeData()
    const route = data.routes[0]
    route.complete = false
    route.total_cny = null
    route.flight_cny = null
    route.hotel_cny = null
    route.partial_cny = 5000
    route.missing = [route.legs[0].key, route.legs[1].key]
    Object.assign(route.legs[0], {
      mode: 'missing',
      status: 'empty',
      price_cny: null,
      carrier: '',
      dep_time: '',
      arr_time: '',
      dep_place: '',
      arr_place: '',
      duration_min: null,
      url: '',
      message: '未查到航班',
    })
    Object.assign(route.legs[1], {
      mode: 'missing',
      status: 'timeout',
      price_cny: null,
      carrier: '',
      dep_time: '',
      arr_time: '',
      dep_place: '',
      arr_place: '',
      duration_min: null,
      url: '',
      message: '查询超时',
    })

    const root = mountArtifact(data)
    const text = root.textContent || ''

    expect(text).toContain('暂无完整报价')
    expect(text).toContain('不完整')
    expect(text).toContain('已知部分参考价 ¥5,000')
    expect(text).toContain('总价待补全')
    expect(text).toContain('未计入缺失项')
    expect(text).not.toContain('¥0')
    expect(root.querySelector('.status-empty')?.textContent?.trim()).toBe('没查到')
    expect(root.querySelector('.status-timeout')?.textContent?.trim()).toBe('超时')
    expect(root.querySelector('.incomplete-note')?.textContent).toBe('不完整')
    expect(root.querySelector('.choose-route')?.textContent?.trim()).toBe('用这个方案做行程')
    expect(text).toContain('未查到航班')
  })

  it('marks user-provided prices and train fallbacks without presenting them as live flight quotes', () => {
    const data = completeData()
    const legs = data.routes[0].legs
    Object.assign(legs[0], {
      mode: 'user',
      status: 'ok',
      price_cny: 800,
      carrier: '',
      dep_time: '',
      arr_time: '',
      dep_place: '',
      arr_place: '',
      duration_min: null,
      url: '',
      source: 'user',
      message: '用户提供，非实时',
    })
    Object.assign(legs[1], {
      mode: 'train',
      status: 'ok',
      price_cny: 553,
      carrier: 'G123',
      dep_time: '09:00',
      arr_time: '11:20',
      dep_place: '北京南',
      arr_place: '上海虹桥',
      duration_min: 140,
      url: 'https://example.test/train',
      source: 'tianyi-travel',
      message: '',
    })

    const root = mountArtifact(data)
    const text = root.textContent || ''

    expect(root.querySelector('.mark.user')?.textContent?.trim()).toBe('用户提供')
    expect(text).toContain('用户提供，非实时')
    expect(text).toContain('¥800')
    expect(root.querySelector('.mark.train')?.textContent?.trim()).toBe('火车兜底')
    expect(text).toContain('G123')
    expect(text).toContain('北京南 → 上海虹桥')
    expect(text).toContain('¥553')
    expect(root.querySelector<HTMLAnchorElement>('a[href="https://example.test/train"]')?.rel)
      .toBe('noopener noreferrer')
  })

  it('uses the existing demo banner for demo route data', () => {
    const root = mountArtifact(completeData(), true)

    expect(root.querySelector('.artifact-card')?.classList.contains('demo')).toBe(true)
    expect(root.querySelector('.demo-banner')?.textContent)
      .toContain('演示数据 · 非真实报价，不可作为预订依据')
    expect(root.querySelector('.route-compare')).toBeTruthy()
  })

  it('renders useful fallbacks when request, route, guide, and nested fields are missing', () => {
    const root = mountArtifact({
      request: null,
      routes: [{}],
      guides: [{}],
      generated_at: '',
      notes: null,
    })
    const text = root.textContent || ''

    expect(text).toContain('路线待确认')
    expect(text).toContain('日期未注明')
    expect(text).toContain('暂无完整报价')
    expect(text).toContain('顺序未注明')
    expect(text).toContain('总价待补全')
    expect(text).toContain('交通明细暂缺')
    expect(text).toContain('住宿明细暂缺')
    expect(text).toContain('城市未注明')
    expect(text).toContain('暂无采集攻略')
    expect(text).toContain('价格为参考价，实时变动，以预订链接页为准。')
    expect(text).toContain('抓取时间')
    expect(text).toContain('未注明')
  })

  it('emits choose-route directly from RouteCompareCard', async () => {
    const onChooseRoute = vi.fn()
    const root = mountRouteCard(completeData(), { onChooseRoute })

    root.querySelector<HTMLButtonElement>('.choose-route')!.click()
    await nextTick()
    expect(onChooseRoute).toHaveBeenCalledWith({
      route_index: 0,
      order: ['北京', '上海', '广州'],
    })
  })

  it('renders skeleton placeholders for pending routes and guides without per-item pending rows', () => {
    const data = completeData()
    const route = data.routes[0]
    route.rank = null
    route.complete = false
    route.total_cny = null
    route.flight_cny = null
    route.hotel_cny = null
    route.partial_cny = null
    route.missing = []
    Object.assign(route.legs[0], { status: 'pending', price_cny: null, message: '查询中' })
    Object.assign(route.stays[0], {
      status: 'pending',
      price_cny_per_night: null,
      total_cny: null,
      hotels: [],
      message: '查询中',
    })
    data.guides[0].status = 'pending'
    data.guides[0].notes = []
    data.guides[1].status = 'pending'

    const root = mountArtifact(data)
    const text = root.textContent || ''

    expect(root.querySelector('.trip-summary')).toBeNull()
    expect(root.querySelectorAll('.route-item.placeholder')).toHaveLength(1)
    expect(root.querySelector('.route-placeholder')).toBeTruthy()
    expect(root.querySelector('.route-placeholder .rank.placeholder')).toBeTruthy()
    expect(root.querySelector('.route-placeholder .skeleton-bar')).toBeTruthy()
    expect(text).toContain('北京 → 上海 → 广州')
    expect(text).toContain('价格计算中')
    expect(root.querySelector('.leg-row')).toBeNull()
    expect(root.querySelector('.stay-row')).toBeNull()
    expect(root.querySelector('.choose-route')).toBeNull()
    expect(root.querySelector('.cheapest-tag')).toBeNull()
    expect(root.querySelector('.tag-skeleton')).toBeNull()
    expect(text).not.toContain('查询中')
    expect(text).not.toContain('待补全')
    expect(text).not.toContain('查询失败')
    expect(root.querySelector('.guide-card.placeholder')).toBeTruthy()
    expect(root.querySelector('.guide-card.placeholder .skeleton-bar')).toBeTruthy()
    expect(text).not.toContain('攻略查询中')
  })

  it('withholds ranking labels while another route is still pending', () => {
    const data = completeData()
    const second = JSON.parse(JSON.stringify(data.routes[0]))
    second.index = 1
    second.rank = null
    second.complete = false
    second.order = ['上海', '北京', '广州']
    second.total_cny = null
    second.flight_cny = null
    second.hotel_cny = null
    second.partial_cny = null
    Object.assign(second.legs[0], { status: 'pending', price_cny: null, message: '查询中' })
    data.routes[0].rank = null
    data.routes.push(second)

    const root = mountArtifact(data)
    const text = root.textContent || ''

    expect(root.querySelectorAll('.route-item.placeholder')).toHaveLength(1)
    expect(root.querySelectorAll('.route-toggle')).toHaveLength(1)
    expect(root.querySelector('.trip-summary')).toBeNull()
    expect(root.querySelector('.route-toggle .rank.placeholder')).toBeTruthy()
    expect(root.querySelector('.tag-skeleton')).toBeTruthy()
    expect(root.querySelector('.cheapest-tag')).toBeNull()
    expect(text).not.toContain('最低价组合')
    expect(text).not.toContain('最低参考总价')
    expect(text).toContain('价格计算中')
  })

  it('labels only the cheapest complete route after every route query finishes', () => {
    const data = completeData()
    const second = JSON.parse(JSON.stringify(data.routes[0]))
    second.index = 1
    second.rank = 2
    second.order = ['上海', '北京', '广州']
    second.total_cny = 8000
    second.partial_cny = 8000
    data.routes.push(second)

    const root = mountArtifact(data)
    const items = root.querySelectorAll('.route-item')

    expect(items).toHaveLength(2)
    expect(root.querySelector('.route-item.placeholder')).toBeNull()
    expect(root.querySelectorAll('.cheapest-tag')).toHaveLength(1)
    expect(root.querySelector('.cheapest-tag')?.textContent?.trim()).toBe('最低价组合')
    expect(items[0].querySelector('.rank')?.classList.contains('cheapest')).toBe(true)
    expect(items[1].querySelector('.rank')?.textContent?.trim()).toBe('2')
    expect(root.textContent).toContain('最低参考总价')
  })

  it('shows an unordered scope summary when several route orders are compared', () => {
    const data = completeData()
    const second = JSON.parse(JSON.stringify(data.routes[0]))
    second.index = 1
    second.rank = 2
    second.order = ['上海', '北京', '广州']
    second.total_cny = 8000
    second.partial_cny = 8000
    data.routes.push(second)

    const root = mountArtifact(data)
    const summary = root.querySelector('.trip-summary')!
    expect(summary.textContent).toContain('行程范围')
    expect(summary.textContent).toContain('成都往返 · 北京 / 上海 / 广州')
    expect(summary.textContent).not.toContain('成都 → 北京 → 上海 → 广州 → 成都')
  })

  it('renders a choose button for every route and emits without toggling route details', async () => {
    const data = completeData()
    const second = JSON.parse(JSON.stringify(data.routes[0]))
    second.index = 1
    second.rank = 2
    second.order = ['上海', '北京', '广州']
    second.total_cny = 8000
    data.routes.push(second)
    const onRouteChoice = vi.fn()
    const root = mountArtifact(data, false, { onRouteChoice })
    const toggles = Array.from(root.querySelectorAll<HTMLButtonElement>('.route-toggle'))
    const chooses = Array.from(root.querySelectorAll<HTMLButtonElement>('.choose-route'))

    expect(toggles).toHaveLength(2)
    expect(toggles[0].getAttribute('aria-expanded')).toBe('true')
    expect(toggles[1].getAttribute('aria-expanded')).toBe('false')
    expect(chooses).toHaveLength(2)
    expect(chooses[0].textContent?.trim()).toBe('用这个方案做行程')
    expect(chooses[0].getAttribute('aria-label')).toBe('用这个方案做行程：北京 → 上海 → 广州')
    expect(chooses[1].getAttribute('aria-label')).toBe('用这个方案做行程：上海 → 北京 → 广州')

    chooses[1].click()
    await nextTick()
    expect(onRouteChoice).toHaveBeenCalledWith({
      artifact_id: 'route-card',
      route_index: 1,
      order: ['上海', '北京', '广州'],
    })
    expect(toggles[1].getAttribute('aria-expanded')).toBe('false')
    expect(root.querySelectorAll('.route-details')).toHaveLength(1)

    chooses[0].click()
    await nextTick()
    expect(toggles[0].getAttribute('aria-expanded')).toBe('true')
  })
})
