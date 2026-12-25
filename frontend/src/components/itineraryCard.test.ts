// @vitest-environment happy-dom

import { createApp } from 'vue'
import { afterEach, describe, expect, it } from 'vitest'
import ItineraryCard from './cards/ItineraryCard.vue'

const mounted: Array<ReturnType<typeof createApp>> = []

function mountCard(data: Record<string, unknown>): HTMLElement {
  const target = document.createElement('div')
  document.body.appendChild(target)
  const app = createApp(ItineraryCard as never, { data })
  app.mount(target)
  mounted.push(app)
  return target
}

function multiCityData(): Record<string, unknown> {
  const days = [
    { city: '广州', date: '2026-12-22', theme: '老城早茶' },
    { city: '广州', date: '2026-12-23', theme: '沙面漫步' },
    { city: '广州', date: '2026-12-24', theme: '西关寻味' },
    { city: '上海', date: '2026-12-25', theme: '外滩夜色' },
    { city: '上海', date: '2026-12-26', theme: '弄堂咖啡' },
    { city: '北京', date: '2026-12-27', theme: '故宫红墙' },
    { city: '北京', date: '2026-12-28', theme: '胡同漫步' },
    { city: '北京', date: '2026-12-29', theme: '颐和园' },
    { city: '北京', date: '2026-12-30', theme: '长城一日' },
    { city: '北京', date: '2026-12-31', theme: '返程前散步' },
  ]
  return { title: '广州→上海→北京 · 10 天行程', status: 'ok', days }
}

afterEach(() => {
  while (mounted.length) mounted.pop()!.unmount()
  document.body.innerHTML = ''
})

describe('ItineraryCard', () => {
  it('shows city and date in headers and the city count in the summary', () => {
    const root = mountCard(multiCityData())

    const summary = root.querySelector('.summary')?.textContent?.replace(/\s+/g, ' ').trim()
    expect(summary).toContain('10 天 · 3 城')
    const headers = Array.from(root.querySelectorAll('.day header'))
    expect(headers).toHaveLength(3)
    expect(headers[0].querySelector('strong')?.textContent).toBe('第 1 天')
    expect(headers[0].querySelector('.day-city')?.textContent).toBe('广州')
    expect(headers[0].textContent).toContain('2026-12-22')
    expect(headers[0].textContent).toContain('老城早茶')
    expect(root.querySelector('.expand')?.textContent).toContain('展开全部 10 天')
  })

  it('keeps legacy single-city card markup without city labels or city count', () => {
    const root = mountCard({
      title: '成都慢游行程',
      days: [
        { date: '2026-12-22', theme: '老城与茶馆' },
        { date: '2026-12-23', theme: '公园与美食' },
        { date: '2026-12-24', theme: '自由活动' },
      ],
    })

    expect(root.querySelector('.summary > span')?.textContent?.trim()).toBe('3 天')
    expect(root.querySelector('.save-itinerary')?.textContent).toContain('保存到我的行程')
    expect(root.querySelector('.day-city')).toBeNull()
    const header = root.querySelector('.day header')
    expect(header?.textContent).toContain('第 1 天')
    expect(header?.textContent).toContain('2026-12-22')
    expect(header?.textContent).toContain('老城与茶馆')
    expect(root.querySelector('.expand')).toBeNull()
  })

  it('shows a compact description for items that have one and keeps legacy items unchanged', () => {
    const root = mountCard({
      title: '北京行程',
      days: [{
        date: '2026-12-23',
        theme: '皇城',
        items: [
          { time: '09:00', name: '故宫', type: '景点', description: '红墙金瓦，适合清晨游览。' },
          { time: '12:00', name: '烤鸭', type: '美食' },
        ],
      }],
    })

    const descriptions = root.querySelectorAll('.item-desc')
    expect(descriptions).toHaveLength(1)
    expect(descriptions[0].textContent).toBe('红墙金瓦，适合清晨游览。')
    expect(root.querySelectorAll('.day li')).toHaveLength(2)
    expect(root.innerHTML).not.toContain('undefined')
  })
})
