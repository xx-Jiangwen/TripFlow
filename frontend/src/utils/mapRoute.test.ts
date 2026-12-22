import { describe, expect, it } from 'vitest'
import type { Artifact, ChatItem } from '../types/chat'
import {
  arrowPoints,
  conversationHotels,
  dayStops,
  itinerarySegments,
  screenAngle,
  shortDate,
} from './mapRoute'

describe('dayStops', () => {
  it('keeps item order, numbers stops from one, and skips items without both coordinates', () => {
    const days = [{
      items: [
        { name: '宽窄巷子', lat: 30.67, lng: 104.05, type: '景点' },
        { title: '没有坐标的茶馆', notes: '稍后决定' },
        { title: '人民公园', lat: '30.66', lng: '104.06', notes: '喝盖碗茶' },
        { name: '边界缺失', lat: 30.5 },
      ],
    }]

    expect(dayStops(days, 0)).toEqual([
      { index: 1, name: '宽窄巷子', lat: 30.67, lng: 104.05, detail: '景点' },
      { index: 2, name: '人民公园', lat: 30.66, lng: 104.06, detail: '喝盖碗茶' },
    ])
  })

  it('returns no stops for an out-of-range day', () => {
    const days = [{ items: [{ name: '宽窄巷子', lat: 30.67, lng: 104.05 }] }]

    expect(dayStops(days, -1)).toEqual([])
    expect(dayStops(days, 1)).toEqual([])
    expect(dayStops([], 0)).toEqual([])
  })

  it('skips coordinates outside latitude and longitude bounds', () => {
    const days = [{
      items: [
        { name: '纬度越界', lat: 90.01, lng: 104.05 },
        { name: '经度越界', lat: 30.67, lng: 180.01 },
        { name: '负纬度越界', lat: -90.01, lng: 20 },
        { name: '负经度越界', lat: 20, lng: -180.01 },
        { name: '北纬边界', lat: 90, lng: 180 },
        { name: '南纬边界', lat: -90, lng: -180 },
      ],
    }]

    expect(dayStops(days, 0).map((stop) => stop.name)).toEqual(['北纬边界', '南纬边界'])
  })
})

describe('screenAngle', () => {
  it('uses clockwise angles that start at zero for straight up', () => {
    const origin = { x: 40, y: 40 }

    expect(screenAngle(origin, { x: 40, y: 0 })).toBe(0)
    expect(screenAngle(origin, { x: 80, y: 40 })).toBe(90)
    expect(screenAngle(origin, { x: 40, y: 80 })).toBe(180)
    expect(screenAngle(origin, { x: 0, y: 40 })).toBe(-90)
  })
})

describe('arrowPoints', () => {
  it('places one arrow at the midpoint of a short segment', () => {
    expect(arrowPoints({ x: 0, y: 0 }, { x: 60, y: 0 })).toEqual([
      { x: 30, y: 0, angle: 90 },
    ])
  })

  it('distributes arrows evenly along a long segment', () => {
    expect(arrowPoints({ x: 0, y: 0 }, { x: 600, y: 0 }, 120, 4)).toEqual([
      { x: 120, y: 0, angle: 90 },
      { x: 240, y: 0, angle: 90 },
      { x: 360, y: 0, angle: 90 },
      { x: 480, y: 0, angle: 90 },
    ])
  })

  it('never adds more than four arrows to one segment', () => {
    const arrows = arrowPoints({ x: 0, y: 0 }, { x: 1200, y: 0 })

    expect(arrows).toHaveLength(4)
    expect(arrows.map((arrow) => arrow.x)).toEqual([240, 480, 720, 960])
  })
})

describe('itinerarySegments', () => {
  it('groups consecutive days by city and keeps first/last dates', () => {
    const days = [
      { city: '广州', date: '2026-12-22' },
      { city: '广州', date: '2026-12-23' },
      { city: '广州', date: '2026-12-24' },
      { city: '上海', date: '2026-12-25' },
      { city: '上海', date: '2026-12-26' },
      { city: '北京', date: '2026-12-27' },
    ]

    expect(itinerarySegments(days)).toEqual([
      { city: '广州', startIndex: 0, endIndex: 2, days: 3, startDate: '2026-12-22', endDate: '2026-12-24' },
      { city: '上海', startIndex: 3, endIndex: 4, days: 2, startDate: '2026-12-25', endDate: '2026-12-26' },
      { city: '北京', startIndex: 5, endIndex: 5, days: 1, startDate: '2026-12-27', endDate: '2026-12-27' },
    ])
  })

  it('returns an empty list when no day has a city and breaks segments around city-less days', () => {
    expect(itinerarySegments(null)).toEqual([])
    expect(itinerarySegments(undefined)).toEqual([])
    expect(itinerarySegments([])).toEqual([])
    expect(itinerarySegments([{ date: '2026-12-22' }, { city: '  ', date: '2026-12-23' }])).toEqual([])
    expect(itinerarySegments([
      { city: '广州', date: '2026-12-22' },
      { date: '2026-12-23' },
      { city: '广州', date: '2026-12-24' },
    ])).toEqual([
      { city: '广州', startIndex: 0, endIndex: 0, days: 1, startDate: '2026-12-22', endDate: '2026-12-22' },
      { city: '广州', startIndex: 2, endIndex: 2, days: 1, startDate: '2026-12-24', endDate: '2026-12-24' },
    ])
  })

  it('splits a city again when the route returns to it and omits missing segment dates', () => {
    expect(itinerarySegments([
      { city: '广州' },
      { city: '广州', date: '2026-12-23' },
      { city: '上海', date: '2026-12-24' },
      { city: '广州' },
    ])).toEqual([
      { city: '广州', startIndex: 0, endIndex: 1, days: 2, startDate: undefined, endDate: '2026-12-23' },
      { city: '上海', startIndex: 2, endIndex: 2, days: 1, startDate: '2026-12-24', endDate: '2026-12-24' },
      { city: '广州', startIndex: 3, endIndex: 3, days: 1, startDate: undefined, endDate: undefined },
    ])
  })
})

describe('shortDate', () => {
  it('formats valid ISO dates as MM-DD', () => {
    expect(shortDate('2026-12-22')).toBe('12-22')
    expect(shortDate('2026-01-05')).toBe('01-05')
  })

  it('returns an empty string for malformed or invalid dates', () => {
    expect(shortDate('')).toBe('')
    expect(shortDate('2026/12/22')).toBe('')
    expect(shortDate('2026-12-22T09:00:00')).toBe('')
    expect(shortDate('2026-13-01')).toBe('')
    expect(shortDate('2026-02-30')).toBe('')
    expect(shortDate(undefined)).toBe('')
    expect(shortDate(20261222)).toBe('')
  })
})

describe('conversationHotels', () => {
  function artifact(
    id: string,
    renderer: string,
    data: Record<string, unknown>,
    plugin = 'demo',
  ): Artifact {
    return { id, renderer, title: id, data, provenance: { plugin } }
  }

  it('collects hotel-list and Tianyi results, ignores other cards, and keeps their appearance order', () => {
    const regular = artifact('regular', 'hotel-list', {
      hotels: [
        { name: '滨江酒店', area: '春熙路', link: 'https://example.test/regular' },
        { name: '滨江酒店', area: '春熙路', link: 'https://example.test/regular' },
        { name: '滨江酒店', area: '高新区', link: 'https://example.test/regular-2' },
      ],
    })
    const ignored = artifact('ignored', 'flight-list', {
      hotels: [{ name: '不应收集', link: 'https://example.test/ignored' }],
    })
    const tianyi = artifact('tianyi', 'markdown', {
      data: {
        hotelList: [
          {
            hotelName: '滨江酒店',
            detailUrl: 'https://example.test/regular',
            busiZoneName: '春熙路',
          },
          {
            hotelName: '天府酒店',
            detailUrl: 'https://example.test/tianyi',
            busiZoneName: '天府广场',
          },
        ],
      },
    }, 'tianyi-travel')
    const feed: ChatItem[] = [
      { id: 'one', kind: 'artifact', artifact: regular },
      { id: 'two', kind: 'artifact', artifact: ignored },
      {
        id: 'three',
        kind: 'tool',
        step: {
          callId: 'call-hotel',
          parentCallId: null,
          tool: 'check_hotel',
          displayName: '查酒店',
          argsPreview: '',
          status: 'OK',
          summary: '',
          progress: [],
          artifact: tianyi,
        },
      },
    ]

    expect(conversationHotels(feed).map((hotel) => [hotel.name, hotel.link])).toEqual([
      ['滨江酒店', 'https://example.test/regular'],
      ['滨江酒店', 'https://example.test/regular-2'],
      ['天府酒店', 'https://example.test/tianyi'],
    ])
  })
})
