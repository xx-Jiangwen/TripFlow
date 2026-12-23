// @vitest-environment happy-dom

import { createApp, nextTick } from 'vue'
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

function mount(options: { onHotelChoice?: (payload: unknown) => void } = {}) {
  const target = document.createElement('div')
  document.body.appendChild(target)
  const app = createApp(ArtifactCard as never, {
    artifact: artifact(),
    onHotelChoice: options.onHotelChoice,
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
    expect(root.querySelector('.options-progress')?.textContent).toContain('已选 0 / 2 城')

    const buttons = Array.from(root.querySelectorAll<HTMLButtonElement>('.select-hotel'))
    expect(buttons.map((button) => button.textContent?.trim()))
      .toEqual(['选择这家', '选择这家', '选择这家'])
    buttons[0].click()
    await nextTick()
    expect(confirm.disabled).toBe(true)
    expect(buttons[0].getAttribute('aria-pressed')).toBe('true')
    expect(buttons[0].textContent?.trim()).toBe('已选择')
    expect(root.querySelector('.options-progress')?.textContent).toContain('已选 1 / 2 城')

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
})
