// @vitest-environment happy-dom

import { createApp } from 'vue'
import { afterEach, describe, expect, it } from 'vitest'
import ArtifactCard from './cards/ArtifactCard.vue'
import type { Artifact } from '../types/chat'

const mounted: Array<ReturnType<typeof createApp>> = []

function mount(artifact: Artifact): HTMLElement {
  const target = document.createElement('div')
  document.body.appendChild(target)
  const app = createApp(ArtifactCard, { artifact })
  app.mount(target)
  mounted.push(app)
  return target
}

afterEach(() => {
  while (mounted.length) mounted.pop()!.unmount()
  document.body.innerHTML = ''
})

describe('Tianyi visual artifacts', () => {
  it('renders a raw flight payload as a card with price and detail link', () => {
    const artifact: Artifact = {
      id: 'flight-card',
      renderer: 'markdown',
      title: '天翼出行 · 查机票',
      provenance: { plugin: 'tianyi-travel', tool: 'check_flight' },
      data: {
        code: 200,
        data: {
          ai_flightDate: '2026-12-19',
          carrierInfos: [{ carrierCode: 'MU', carrierShortName: '东方航空' }],
          tripList: [{
            flightItineraryList: [{
              minPrice: 680,
              detailUrl: 'https://example.test/flight',
              flightSegments: [{
                duration: 135,
                flightList: [{
                  carrierCode: 'MU',
                  flightNo: '521',
                  takeoffTime: '2026-12-19 08:15',
                  arriveTime: '2026-12-19 10:30',
                  depAirportName: '虹桥',
                  depTerminal: 'T1',
                  arrAirportName: '羽田',
                  arrTerminal: 'T3',
                }],
              }],
              priceList: [{ cabinName: '经济舱', totalSalePrice: 680 }],
            }],
          }],
        },
      },
    }

    const root = mount(artifact)
    expect(root.textContent).toContain('东方航空 MU521')
    expect(root.textContent).toContain('¥680')
    expect(root.querySelector<HTMLAnchorElement>('a[href="https://example.test/flight"]'))
      .toBeTruthy()
  })

  it('renders a raw hotel payload as a card with nightly price and detail link', () => {
    const artifact: Artifact = {
      id: 'hotel-card',
      renderer: 'markdown',
      title: '天翼出行 · 查酒店',
      provenance: { plugin: 'tianyi-travel', tool: 'check_hotel' },
      data: {
        data: {
          hotelList: [{
            hotelName: '东京湾测试酒店',
            busiZoneName: '东京湾',
            score: 4.8,
            star: 4,
            memberLowestRoomPrice: 720,
            detailUrl: 'https://example.test/hotel',
            coverImage: 'https://example.test/hotel.jpg',
            tagList: ['含早餐', '近地铁'],
          }],
        },
      },
    }

    const root = mount(artifact)
    expect(root.textContent).toContain('东京湾测试酒店')
    expect(root.textContent).toContain('¥720')
    expect(root.querySelector<HTMLAnchorElement>('a[href="https://example.test/hotel"]'))
      .toBeTruthy()
  })
})
