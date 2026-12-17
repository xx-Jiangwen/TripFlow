import { describe, expect, it } from 'vitest'
import type { Artifact } from '../types/chat'
import {
  tianyiFlightRows,
  tianyiHotelRows,
  tianyiWeather,
  weatherTextZh,
  windDirectionZh,
} from './tianyiArtifact'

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

describe('Tianyi weather artifact adapter', () => {
  it('maps the wttr payload into current and forecast weather', () => {
    const artifact: Artifact = {
      id: 'w1',
      renderer: 'markdown',
      title: '天翼出行 · 查天气',
      provenance: { plugin: 'tianyi-travel', tool: 'check_weather' },
      data: {
        ai_date: '2026-12-18',
        ai_city: '北京',
        ai_source: 'wttr.in',
        status: 0,
        result: {
          location: { name: '北京' },
          now: {
            temp: -2,
            feels_like: -7,
            rh: 40,
            vis: '10',
            wind_dir: 'NW',
            wind_class: '19km/h',
            text: 'Partly Cloudy ',
          },
          forecasts: [{
            date: '2026-12-17',
            text: 'Sunny',
            humidity: '43',
            low_temp: -8,
            high_temp: 1,
            wind_class: '13km/h',
          }],
        },
      },
    }

    expect(tianyiWeather(artifact)).toEqual({
      city: '北京',
      date: '2026-12-18',
      source: 'wttr.in',
      now: {
        temp: -2,
        feelsLike: -7,
        humidity: 40,
        visibility: '10',
        windDir: 'NW',
        windClass: '19km/h',
        text: 'Partly Cloudy',
      },
      forecasts: [{
        date: '2026-12-17',
        text: 'Sunny',
        low: -8,
        high: 1,
        humidity: 43,
        windClass: '13km/h',
      }],
    })
  })

  it('returns null for wrong tools or payloads without weather sections', () => {
    const base: Artifact = {
      id: 'w1',
      renderer: 'markdown',
      title: '天气',
      provenance: { plugin: 'tianyi-travel', tool: 'check_weather' },
      data: { result: {} },
    }
    expect(tianyiWeather(base)).toBeNull()
    expect(tianyiWeather({
      ...base,
      provenance: { plugin: 'tianyi-travel', tool: 'check_flight' },
      data: { result: { now: { temp: 1 } } },
    })).toBeNull()
  })

  it('tolerates missing weather fields and translates known text', () => {
    const artifact: Artifact = {
      id: 'w2',
      renderer: 'markdown',
      title: '天气',
      provenance: { plugin: 'tianyi-travel', tool: 'check_weather' },
      data: { result: { forecasts: [{ date: '2026-12-18' }] } },
    }

    expect(tianyiWeather(artifact)).toEqual({
      city: '',
      date: '',
      source: '',
      now: {
        temp: undefined,
        feelsLike: undefined,
        humidity: undefined,
        visibility: '',
        windDir: '',
        windClass: '',
        text: '',
      },
      forecasts: [{
        date: '2026-12-18',
        text: '',
        low: undefined,
        high: undefined,
        humidity: undefined,
        windClass: '',
      }],
    })
    expect(weatherTextZh('Patchy rain nearby')).toBe('附近有零星小雨')
    expect(weatherTextZh('Dust storm')).toBe('沙尘暴')
    expect(weatherTextZh('Alien drizzle')).toBe('Alien drizzle')
    expect(windDirectionZh('NE')).toBe('东北风')
    expect(windDirectionZh('NNW')).toBe('西北偏北风')
    expect(windDirectionZh('SSW')).toBe('西南偏南风')
  })

  it('keeps only the first three forecast days', () => {
    const artifact: Artifact = {
      id: 'w3',
      renderer: 'markdown',
      title: '天气',
      provenance: { plugin: 'tianyi-travel', tool: 'check_weather' },
      data: {
        result: {
          forecasts: [
            { date: '2026-12-17', text: 'Sunny' },
            { date: '2026-12-18', text: 'Cloudy' },
            { date: '2026-12-19', text: 'Light rain' },
            { date: '2026-12-20', text: 'Fog' },
          ],
        },
      },
    }
    expect(tianyiWeather(artifact)?.forecasts.map((day) => day.date))
      .toEqual(['2026-12-17', '2026-12-18', '2026-12-19'])
  })
})
