// @vitest-environment happy-dom

import { createApp, nextTick } from 'vue'
import { afterEach, describe, expect, it, vi } from 'vitest'
import ArtifactCard from './cards/ArtifactCard.vue'
import RouteCompareCard from './cards/RouteCompareCard.vue'
import routeCompareCardSource from './cards/RouteCompareCard.vue?raw'
import type { Artifact } from '../types/chat'

const mounted: Array<ReturnType<typeof createApp>> = []

function mountArtifact(
  data: Record<string, unknown>,
  demo = false,
  listeners: Record<string, (...args: never[]) => unknown> = {},
  props: Record<string, unknown> = {},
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
  const app = createApp(ArtifactCard, { artifact, ...props, ...listeners })
  app.mount(target)
  mounted.push(app)
  return target
}

function mountRouteCard(
  data: Record<string, unknown>,
  listeners: Record<string, (...args: never[]) => unknown> = {},
  props: Record<string, unknown> = {},
): HTMLElement {
  const target = document.createElement('div')
  document.body.appendChild(target)
  const app = createApp(RouteCompareCard as never, { data, ...props, ...listeners })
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
      total_cny: 2600,
      partial_cny: 2600,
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
      train_queries: 0,
      failed: 0,
      dropped_routes: 0,
      elapsed_ms: 41234,
    },
    generated_at: '2026-12-21T15:30:00+08:00',
    notes: [
      '交通价格为参考价，实时变动，以预订链接页为准。',
      '确认路线后先生成景点分配，再按景点位置推荐住宿并生成最终行程。',
    ],
  }
}

afterEach(() => {
  while (mounted.length) mounted.pop()!.unmount()
  document.body.innerHTML = ''
})

describe('route compare card', () => {
  it('labels an unconfirmed party as a one-person estimate instead of a confirmed room choice', () => {
    const data = completeData()
    data.request.party_confirmed = false
    const root = mountArtifact(data)
    const text = root.textContent || ''

    expect(text).toContain('按 1 人估算')
    expect(text).toContain('参考价 · 按 1 人估算')
    expect(text).not.toContain('1 间大床房')
  })

  it('shows the confirmed party and room values after the hotel-stage answer reprices the card', () => {
    const data = completeData()
    Object.assign(data.request, {
      party_confirmed: true,
      travelers: 2,
      rooms: 1,
      room_type: '双床房',
    })
    const root = mountArtifact(data)
    const text = root.textContent || ''

    expect(text).toContain('2 人')
    expect(text).toContain('1 间双床房')
    expect(text).not.toContain('按 1 人估算')
  })

  it('offers a structured retry only when a route still has missing legs', async () => {
    const data = completeData()
    data.routes[0].complete = false
    data.routes[0].missing = ['上海-广州-2026-10-07']
    Object.assign(data.routes[0].legs[2], {
      status: 'empty',
      price_cny: null,
    })
    const onRetryRoute = vi.fn()
    const root = mountRouteCard(data, { onRetryRoute })

    const retry = root.querySelector<HTMLButtonElement>('.route-retry')
    expect(retry?.textContent?.trim()).toBe('重试缺失航段')
    retry!.click()
    await nextTick()
    expect(onRetryRoute).toHaveBeenCalledOnce()
  })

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
    expect(text).toContain('最低交通参考价')
    expect(text).toContain('¥2,600')
    expect(text).toContain('中国国航 CA1234')
    expect(text).toContain('08:00 – 10:50')
    expect(text).toContain('双流T2 → 首都T3')
    expect(text).toContain('¥760')
    expect(text).not.toContain('酒店')
    expect(text).not.toContain('住宿明细')
    expect(text).not.toContain('城市攻略线索')
    expect(text).not.toContain('北京三日路线笔记')
    expect(text).not.toContain('旅行作者甲')
    expect(text).not.toContain('暂无采集攻略')
    expect(text).toContain('确认路线后先生成景点分配，再按景点位置推荐住宿并生成最终行程。')
    expect(root.querySelector('.fetched-at time')?.textContent).toMatch(/\d{2}:\d{2}/)

    const links = [...root.querySelectorAll<HTMLAnchorElement>('.route-compare a[href]')]
    expect(links.length).toBeGreaterThanOrEqual(4)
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

  it('keeps empty, failed, and timed-out legs distinct and shows only the known partial price', () => {
    const data = completeData()
    const route = data.routes[0]
    route.complete = false
    route.total_cny = null
    route.flight_cny = null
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
    expect(text).toContain('已知部分交通价 ¥1,220')
    expect(text).toContain('交通报价待补全')
    expect(text).toContain('未计入缺失段')
    expect(text).not.toContain('¥0')
    expect(root.querySelector('.status-empty')?.textContent?.trim()).toBe('没查到')
    expect(root.querySelector('.status-timeout')?.textContent?.trim()).toBe('超时')
    expect(root.querySelector('.incomplete-note')?.textContent).toBe('不完整')
    expect(root.querySelector('.choose-route')?.textContent?.trim()).toBe('用这个方案做行程')
    expect(text).toContain('未查到航班')
  })

  it('shows rate limiting as an explicit failed query and keeps empty results distinct', () => {
    const data = completeData()
    const route = data.routes[0]
    route.complete = false
    route.total_cny = null
    route.flight_cny = null
    route.partial_cny = 5000
    route.missing = [route.legs[0].key]
    Object.assign(route.legs[0], {
      mode: 'missing',
      status: 'rate_limited',
      price_cny: null,
      carrier: '',
      dep_time: '',
      arr_time: '',
      dep_place: '',
      arr_place: '',
      duration_min: null,
      url: '',
      message: '天翼出行请求过于频繁，已暂停查询，请稍后重试',
    })
    data.notes = ['天翼出行请求过于频繁，已暂停查询，请稍后重试。']

    const root = mountArtifact(data)
    const text = root.textContent || ''
    expect(root.querySelector('.route-rate-alert')?.textContent)
      .toContain('请求过于频繁，已暂停查询')
    expect(root.querySelector('.status-rate_limited')?.textContent?.trim()).toBe('请求限流')
    expect(root.querySelector('.leg-message')?.textContent)
      .toContain('天翼出行请求过于频繁')
    expect(text).not.toContain('没查到')
    expect(text).not.toContain('未查到航班')

    Object.assign(route.legs[0], {
      status: 'empty',
      message: '未查到航班',
    })
    data.notes = []
    const emptyRoot = mountArtifact(data)
    expect(emptyRoot.textContent).toContain('没查到')
    expect(emptyRoot.textContent).toContain('未查到航班')
    expect(emptyRoot.querySelector('.route-rate-alert')).toBeNull()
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
    expect(text).toContain('交通报价待补全')
    expect(text).toContain('交通明细暂缺')
    expect(text).not.toContain('住宿明细')
    expect(text).not.toContain('城市攻略线索')
    expect(text).not.toContain('暂无采集攻略')
    expect(text).toContain('交通价格为参考价，实时变动，以预订链接页为准。')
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
    route.partial_cny = null
    route.missing = []
    Object.assign(route.legs[0], { status: 'pending', price_cny: null, message: '查询中' })

    const root = mountArtifact(data)
    const text = root.textContent || ''

    expect(root.querySelector('.trip-summary')).toBeTruthy()
    expect(root.querySelectorAll('.route-item.placeholder')).toHaveLength(1)
    expect(root.querySelector('.route-placeholder')).toBeTruthy()
    expect(root.querySelector('.route-placeholder .rank.placeholder')).toBeTruthy()
    expect(root.querySelector('.route-placeholder .skeleton-bar')).toBeTruthy()
    expect(root.querySelector('.route-placeholder .route-order')?.textContent)
      .toBe('游玩顺序：北京 → 上海 → 广州')
    expect(text).toContain('从成都出发')
    expect(text).toContain('游玩顺序：北京 → 上海 → 广州')
    expect(text).toContain('价格计算中')
    expect(root.querySelector('.leg-row')).toBeNull()
    expect(root.querySelector('.stay-row')).toBeNull()
    expect(root.querySelector('.choose-route')).toBeNull()
    expect(root.querySelector('.cheapest-tag')).toBeNull()
    expect(root.querySelector('.tag-skeleton')).toBeNull()
    expect(text).not.toContain('查询中')
    expect(text).not.toContain('待补全')
    expect(text).not.toContain('查询失败')
    expect(root.querySelector('.guide-card')).toBeNull()
    expect(text).not.toContain('攻略')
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
    second.partial_cny = null
    Object.assign(second.legs[0], { status: 'pending', price_cny: null, message: '查询中' })
    data.routes[0].rank = null
    data.routes.push(second)

    const root = mountArtifact(data)
    const text = root.textContent || ''

    expect(root.querySelectorAll('.route-item.placeholder')).toHaveLength(1)
    expect(root.querySelectorAll('.route-toggle')).toHaveLength(1)
    expect(root.querySelector('.trip-summary')).toBeTruthy()
    expect(root.querySelector('.route-toggle .rank.placeholder')).toBeTruthy()
    expect(root.querySelector('.tag-skeleton')).toBeTruthy()
    expect(root.querySelector('.cheapest-tag')).toBeNull()
    expect(text).not.toContain('最低交通组合')
    expect(text).not.toContain('最低交通参考价')
    expect(text).toContain('成都往返 · 北京 / 上海 / 广州')
    expect(text).toContain('从成都出发 · 返程回成都')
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
    expect(root.querySelector('.cheapest-tag')?.textContent?.trim()).toBe('最低交通组合')
    expect(items[0].querySelector('.rank')?.classList.contains('cheapest')).toBe(true)
    expect(items[1].querySelector('.rank')?.textContent?.trim()).toBe('2')
    expect(root.textContent).toContain('最低交通参考价')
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
    expect(chooses[0].getAttribute('aria-label')).toBe(
      '用这个方案做行程：从成都出发，返程回成都，游玩顺序：北京 → 上海 → 广州',
    )
    expect(chooses[1].getAttribute('aria-label')).toBe(
      '用这个方案做行程：从成都出发，返程回成都，游玩顺序：上海 → 北京 → 广州',
    )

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

  it('marks the pending route and disables every route action until generation completes', async () => {
    const data = completeData()
    const second = JSON.parse(JSON.stringify(data.routes[0]))
    second.index = 1
    second.rank = 2
    second.order = ['上海', '北京', '广州']
    second.total_cny = 8000
    data.routes.push(second)
    data.routes[0].complete = false
    data.routes[0].missing = ['上海-广州-2026-10-07']
    const onChooseRoute = vi.fn()
    const onRetryRoute = vi.fn()
    const root = mountRouteCard(
      data,
      { onChooseRoute, onRetryRoute },
      {
        routeSelection: {
          artifact_id: 'route-card',
          route_index: 0,
          order: ['北京', '上海', '广州'],
          pending: true,
        },
      },
    )

    const items = root.querySelectorAll('.route-item')
    const chooses = Array.from(root.querySelectorAll<HTMLButtonElement>('.choose-route'))
    expect(items[0].classList.contains('selected')).toBe(true)
    expect(items[0].classList.contains('selecting')).toBe(true)
    expect(root.querySelector('.selected-status')?.textContent?.trim())
      .toBe('正在生成景点分配')
    expect(chooses).toHaveLength(2)
    expect(chooses.every((button) => button.disabled)).toBe(true)
    expect(chooses[0].textContent?.trim()).toBe('已选择 · 正在生成景点分配…')
    expect(chooses[1].textContent?.trim()).toBe('用这个方案做行程')
    expect(root.querySelector('.route-retry')).toBeNull()
    chooses[0].click()
    chooses[1].click()
    await nextTick()
    expect(onChooseRoute).not.toHaveBeenCalled()
    expect(onRetryRoute).not.toHaveBeenCalled()
  })

  it('keeps a completed route selection read-only while route details stay available', async () => {
    const data = completeData()
    const second = JSON.parse(JSON.stringify(data.routes[0]))
    second.index = 1
    second.rank = 2
    second.order = ['上海', '北京', '广州']
    second.total_cny = 8000
    data.routes.push(second)
    data.routes[0].complete = false
    data.routes[0].missing = ['上海-广州-2026-10-07']
    const onChooseRoute = vi.fn()
    const root = mountRouteCard(
      data,
      { onChooseRoute },
      {
        routeSelection: {
          artifact_id: 'route-card',
          route_index: 0,
          order: ['北京', '上海', '广州'],
          pending: false,
        },
      },
    )

    const items = root.querySelectorAll('.route-item')
    const chooses = Array.from(root.querySelectorAll<HTMLButtonElement>('.choose-route'))
    expect(items[0].classList.contains('selected')).toBe(true)
    expect(root.querySelector('.selected-status')?.textContent?.trim()).toBe('已选择')
    expect(chooses.every((button) => button.disabled)).toBe(true)
    expect(chooses[0].textContent?.trim()).toBe('已选择')
    expect(chooses[1].textContent?.trim()).toBe('用这个方案做行程')
    expect(root.querySelector('.route-retry')).toBeNull()

    const toggle = root.querySelector<HTMLButtonElement>('.route-toggle')!
    toggle.click()
    await nextTick()
    expect(toggle.getAttribute('aria-expanded')).toBe('false')
    toggle.click()
    await nextTick()
    expect(toggle.getAttribute('aria-expanded')).toBe('true')
    choose(0)
    choose(1)
    await nextTick()
    expect(onChooseRoute).not.toHaveBeenCalled()

    function choose(index: number) {
      chooses[index].dispatchEvent(new MouseEvent('click', { bubbles: true }))
    }
  })

  it('keeps origin and play order visible while pending and in route actions', () => {
    const pending = completeData()
    Object.assign(pending.request, {
      origin: '北京',
      destinations: ['成都', '重庆'],
      return_to_origin: true,
    })
    pending.routes[0].order = ['成都', '重庆']
    Object.assign(pending.routes[0].legs[0], {
      origin: '北京',
      dest: '成都',
      status: 'pending',
      price_cny: null,
    })

    const pendingRoot = mountArtifact(pending)
    const pendingText = pendingRoot.textContent || ''
    expect(pendingRoot.querySelector('.trip-summary')).toBeTruthy()
    expect(pendingRoot.querySelector('.summary-copy strong')?.textContent)
      .toBe('北京 → 成都 → 重庆 → 北京')
    expect(pendingText).toContain('从北京出发 · 返程回北京 · 游玩顺序：成都 → 重庆')
    expect(pendingText).toContain('价格计算中')
    expect(pendingRoot.querySelector('.route-placeholder .route-order')?.textContent)
      .toBe('游玩顺序：成都 → 重庆')

    const complete = completeData()
    Object.assign(complete.request, {
      origin: '北京',
      destinations: ['成都', '重庆'],
      return_to_origin: true,
    })
    complete.routes[0].order = ['成都', '重庆']
    const completeRoot = mountArtifact(complete)
    expect(completeRoot.querySelector('.route-order')?.textContent)
      .toBe('游玩顺序：成都 → 重庆')
    expect(completeRoot.querySelector('.choose-route')?.getAttribute('aria-label')).toBe(
      '用这个方案做行程：从北京出发，返程回北京，游玩顺序：成都 → 重庆',
    )
  })

  it('marks an unknown origin instead of treating the first destination as departure', () => {
    const data = completeData()
    Object.assign(data.request, {
      origin: '',
      destinations: ['成都', '重庆'],
      return_to_origin: true,
    })
    data.routes[0].order = ['成都', '重庆']

    const root = mountArtifact(data)

    expect(root.querySelector('.summary-copy strong')?.textContent)
      .toBe('出发地待确认 · 游玩顺序：成都 → 重庆')
    expect(root.querySelector('.journey-context')?.textContent)
      .toBe('出发地待确认')
    expect(root.querySelector('.route-order')?.textContent).toBe('游玩顺序：成都 → 重庆')
    expect(root.querySelector('.choose-route')?.getAttribute('aria-label')).toBe(
      '用这个方案做行程：出发地待确认，游玩顺序：成都 → 重庆',
    )
  })

  it('keeps selected and selecting route cards on the normal white surface', () => {
    const selected = routeCompareCardSource.match(/\.route-item\.selected\s*\{([^}]*)\}/)?.[1] || ''
    const selecting = routeCompareCardSource.match(/\.route-item\.selecting\s*\{([^}]*)\}/)?.[1] || ''
    expect(selected).toContain('background: var(--app-bg-card)')
    expect(selected).not.toContain('inset')
    expect(selecting).toContain('background: var(--app-bg-card)')
    expect(selecting).not.toContain('gradient')
  })
})
