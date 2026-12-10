import { describe, expect, it } from 'vitest'
import type { Artifact } from '../types/chat'
import { tianyiFlightRows, tianyiHotelRows } from './tianyiArtifact'

describe('Tianyi flight artifact adapter', () => {
  it('turns the nested provider payload into displayable flight rows', () => {
    const artifact: Artifact = {
      id: 'a1',
      renderer: 'markdown',
      title: '天翼出行 · 查机票',
      provenance: { plugin: 'tianyi-travel', tool: 'check_flight' },
      data: {
        code: 200,
        data: {
          ai_flightDate: '2026-12-11',
          carrierInfos: [{ carrierCode: 'HO', carrierShortName: '吉祥航空' }],
          tripList: [{
            flightItineraryList: [{
              minPrice: 520,
              flightSegments: [{
                duration: 130,
                flightList: [{
                  carrierCode: 'HO',
                  flightNo: '1854',
                  takeoffTime: '2026-12-11 06:55',
                  arriveTime: '2026-12-11 09:05:00',
                  depAirportName: '白云',
                  depTerminal: 'T3',
                  arrAirportName: '虹桥',
                  arrTerminal: 'T2',
                  detailUrl: 'https://example.com/flight',
                }],
              }],
              priceList: [{
                cabinName: '经济舱',
                totalSalePrice: 520,
              }],
            }],
          }],
        },
      },
    }

    expect(tianyiFlightRows(artifact)).toEqual([{
      airline: '吉祥航空 HO1854',
      depart: '06:55',
      arrive: '09:05',
      duration_min: 130,
      price_cny: 520,
      origin: '白云T3',
      dest: '虹桥T2',
      date: '2026-12-11',
      link: 'https://example.com/flight',
    }])
  })

  it('ignores artifacts from other plugins', () => {
    const artifact: Artifact = {
      id: 'a1',
      renderer: 'markdown',
      title: 'Other',
      provenance: { plugin: 'ctrip-wendao' },
      data: { data: { tripList: [] } },
    }
    expect(tianyiFlightRows(artifact)).toEqual([])
  })

  it('maps nested hotel results into the visual hotel card model', () => {
    const artifact: Artifact = {
      id: 'h1',
      renderer: 'markdown',
      title: '天翼出行 · 查酒店',
      provenance: { plugin: 'tianyi-travel', tool: 'check_hotel' },
      data: {
        data: {
          hotelList: [{
            hotelName: '测试酒店',
            busiZoneName: '虹桥枢纽',
            score: 4.8,
            star: 4,
            memberLowestRoomPrice: 520,
            coverImage: 'https://example.com/hotel.jpg',
            summary: '近会展中心',
            tagList: ['免费停车', '含早餐'],
          }],
        },
      },
    }

    expect(tianyiHotelRows(artifact)).toEqual([{
      name: '测试酒店',
      area: '虹桥枢纽',
      rating: 4.8,
      price_cny_per_night: 520,
      star: 4,
      link: undefined,
      image: 'https://example.com/hotel.jpg',
      summary: '近会展中心',
      tags: ['免费停车', '含早餐'],
    }])
  })
})
