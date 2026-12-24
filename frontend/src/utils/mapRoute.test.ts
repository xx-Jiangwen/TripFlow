import { describe, expect, it } from 'vitest'
import type { Artifact, ChatItem } from '../types/chat'
import {
  arrowPoints,
  conversationFlights,
  conversationHotels,
  dayStops,
  groupFlightRows,
  groupHotelRows,
  itemTypeLabel,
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

  it('collects hotels from route-compare stays, falls back to the city area, and dedupes across routes', () => {
    const routeCard = artifact('route-card', 'route-compare', {
      routes: [
        {
          stays: [{
            city: '北京',
            checkin: '2026-12-23',
            checkout: '2026-12-26',
            status: 'ok',
            hotels: [
              {
                name: '北京酒店 1',
                area: '东城区',
                rating: 4.6,
                star: 4,
                price_cny_per_night: 420,
                url: 'https://example.test/hotel/1',
              },
              { name: '北京酒店 2', link: 'https://example.test/hotel/2' },
            ],
          }],
        },
        {
          stays: [{
            city: '北京',
            checkin: '2026-12-23',
            checkout: '2026-12-26',
            status: 'ok',
            hotels: [{
              name: '北京酒店 1',
              area: '东城区',
              rating: 4.6,
              star: 4,
              price_cny_per_night: 420,
              url: 'https://example.test/hotel/1',
            }],
          }],
        },
        {
          stays: [{
            city: '上海',
            checkin: '2026-12-26',
            checkout: '2026-12-28',
            status: 'pending',
            hotels: [],
          }],
        },
      ],
    })
    const feed: ChatItem[] = [
      { id: 'one', kind: 'artifact', artifact: routeCard },
    ]

    const rows = conversationHotels(feed)
    expect(rows).toHaveLength(2)
    expect(rows[0]).toEqual({
      name: '北京酒店 1',
      link: 'https://example.test/hotel/1',
      area: '东城区',
      city: '北京',
      checkin: '2026-12-23',
      checkout: '2026-12-26',
      stayKey: '北京|2026-12-23|2026-12-26',
      rating: 4.6,
      star: 4,
      price_cny_per_night: 420,
    })
    expect(rows[1]).toMatchObject({
      name: '北京酒店 2',
      link: 'https://example.test/hotel/2',
      area: '北京',
      city: '北京',
      checkin: '2026-12-23',
      checkout: '2026-12-26',
      stayKey: '北京|2026-12-23|2026-12-26',
    })
  })

  it('passes hotel images, summaries, and up to four tags from route stays', () => {
    const routeCard = artifact('route-card', 'route-compare', {
      routes: [{
        stays: [{
          city: '北京',
          checkin: '2026-12-23',
          checkout: '2026-12-26',
          hotels: [
            {
              name: '图片酒店',
              link: 'https://example.test/hotel-image',
              image: 'https://example.test/hotel.jpg',
              summary: '步行到地铁站',
              tags: ['含早餐', '近地铁', ' ', '可取消', '健身'],
            },
            {
              name: '备用字段酒店',
              link: 'https://example.test/hotel-fallback',
              coverImage: 'https://example.test/fallback.jpg',
              recReason: '近商圈',
            },
            {
              name: '纯文本酒店',
              link: 'https://example.test/hotel-text',
            },
          ],
        }],
      }],
    })

    const rows = conversationHotels([{ id: 'one', kind: 'artifact', artifact: routeCard }])

    expect(rows[0]).toMatchObject({
      name: '图片酒店',
      image: 'https://example.test/hotel.jpg',
      summary: '步行到地铁站',
      tags: ['含早餐', '近地铁', '可取消', '健身'],
    })
    expect(rows[1]).toMatchObject({
      name: '备用字段酒店',
      image: 'https://example.test/fallback.jpg',
      summary: '近商圈',
    })
    expect(rows[1].tags).toBeUndefined()
    expect(rows[2]).toMatchObject({ name: '纯文本酒店' })
    expect(rows[2].image).toBeUndefined()
    expect(rows[2].summary).toBeUndefined()
    expect(rows[2].tags).toBeUndefined()
  })

  it('keeps same-city segments with the same hotel separate and appends rows that miss route focus', () => {
    const routeCard = artifact('route-card', 'route-compare', {
      routes: [{
        order: ['广州', '北京'],
        stays: [{
          city: '广州',
          checkin: '2026-12-23',
          checkout: '2026-12-27',
          hotels: [],
        }],
      }],
    })
    const itinerary = artifact('draft', 'itinerary', {
      days: [
        { city: '广州', date: '2026-12-23' },
        { city: '北京', date: '2026-12-27' },
      ],
    })
    const hotelCard = artifact('hotels', 'hotel-list', {
      hotels: [
        {
          name: '珠江酒店',
          link: 'https://example.test/same',
          city: '广州',
          checkin: '2026-12-23',
          checkout: '2026-12-25',
          stayKey: '广州|2026-12-23|2026-12-25',
          anchor: '广州塔',
        },
        {
          name: '珠江酒店',
          link: 'https://example.test/same',
          city: '广州',
          checkin: '2026-12-25',
          checkout: '2026-12-27',
          stayKey: '广州|2026-12-25|2026-12-27',
          anchor: '越秀公园',
        },
        {
          name: '北京酒店',
          link: 'https://example.test/bj',
          city: '北京',
          checkin: '2026-12-27',
          checkout: '2026-12-29',
          stayKey: '北京|2026-12-27|2026-12-29',
          anchor: '故宫',
        },
      ],
    })
    const feed: ChatItem[] = [
      { id: 'route', kind: 'artifact', artifact: routeCard },
      { id: 'draft', kind: 'artifact', artifact: itinerary },
      { id: 'hotels', kind: 'artifact', artifact: hotelCard },
    ]

    const rows = conversationHotels(feed)
    expect(rows.map((hotel) => [
      hotel.name, hotel.city, hotel.checkin, hotel.checkout, hotel.anchor,
    ])).toEqual([
      ['珠江酒店', '广州', '2026-12-23', '2026-12-25', '广州塔'],
      ['珠江酒店', '广州', '2026-12-25', '2026-12-27', '越秀公园'],
      ['北京酒店', '北京', '2026-12-27', '2026-12-29', '故宫'],
    ])
    expect(groupHotelRows(rows).map((group) => [
      group.city, group.checkin, group.checkout, group.anchor, group.hotels.length,
    ])).toEqual([
      ['广州', '2026-12-23', '2026-12-25', '广州塔', 1],
      ['广州', '2026-12-25', '2026-12-27', '越秀公园', 1],
      ['北京', '2026-12-27', '2026-12-29', '故宫', 1],
    ])
  })
})

describe('itemTypeLabel', () => {
  it('maps itinerary item types to readable Chinese labels and hides unknown English values', () => {
    expect(itemTypeLabel('poi')).toBe('景点')
    expect(itemTypeLabel('transport')).toBe('交通')
    expect(itemTypeLabel('meal')).toBe('餐饮')
    expect(itemTypeLabel('stay')).toBe('住宿')
    expect(itemTypeLabel('景点')).toBe('景点')
    expect(itemTypeLabel('custom')).toBe('')
    expect(itemTypeLabel(undefined)).toBe('')
  })
})

describe('conversationFlightGroups', () => {
  function artifact(id: string, renderer: string, data: Record<string, unknown>): Artifact {
    return { id, renderer, title: id, data, provenance: { plugin: 'demo' } }
  }

  function leg(origin: string, dest: string, date: string, key: string, placeFrom: string, placeTo: string) {
    return {
      key,
      origin,
      dest,
      date,
      mode: 'flight',
      status: 'ok',
      price_cny: 700,
      carrier: '测试航空 CA100',
      dep_time: '08:00',
      arr_time: '10:30',
      dep_place: placeFrom,
      arr_place: placeTo,
      duration_min: 150,
      url: 'https://example.test/flight',
    }
  }

  it('keeps only the selected route legs and groups them by segment when an itinerary exists', () => {
    const routeCard = artifact('route-card', 'route-compare', {
      request: { origin: '成都', destinations: ['北京', '上海'], start_date: '2026-12-23', days_total: 5 },
      routes: [
        {
          index: 0,
          order: ['北京', '上海'],
          legs: [
            leg('成都', '北京', '2026-12-23', '成都-北京-2026-12-23', '双流T2', '首都T3'),
            leg('北京', '上海', '2026-12-27', '北京-上海-2026-12-27', '首都T2', '虹桥T2'),
          ],
          stays: [],
        },
        {
          index: 1,
          order: ['上海', '北京'],
          legs: [
            leg('成都', '上海', '2026-12-23', '成都-上海-2026-12-23', '双流T2', '虹桥T2'),
            leg('上海', '北京', '2026-12-27', '上海-北京-2026-12-27', '浦东T2', '首都T3'),
          ],
          stays: [],
        },
      ],
    })
    const itinerary = artifact('trip', 'itinerary', {
      days: [
        { city: '上海', date: '2026-12-23' },
        { city: '上海', date: '2026-12-24' },
        { city: '北京', date: '2026-12-27' },
      ],
    })
    const feed: ChatItem[] = [
      { id: 'one', kind: 'artifact', artifact: routeCard },
      { id: 'two', kind: 'artifact', artifact: itinerary },
    ]

    const rows = conversationFlights(feed)
    expect(rows.map((row) => [row.fromCity, row.toCity, row.date])).toEqual([
      ['成都', '上海', '2026-12-23'],
      ['上海', '北京', '2026-12-27'],
    ])
    expect(groupFlightRows(rows).map((group) => [group.label, group.date])).toEqual([
      ['成都 → 上海', '2026-12-23'],
      ['上海 → 北京', '2026-12-27'],
    ])
  })

  it('groups mixed flight rows by segment and date when no route is selected yet', () => {
    const rows = [
      { airline: 'A', origin: '天府T2', dest: '首都T3', date: '2026-12-23', fromCity: '成都', toCity: '北京' },
      { airline: 'B', origin: '天府T2', dest: '首都T3', date: '2026-12-23', fromCity: '成都', toCity: '北京' },
      { airline: 'C', origin: '虹桥T2', dest: '首都T3', date: '2026-12-27', fromCity: '上海', toCity: '北京' },
    ]
    const groups = groupFlightRows(rows)
    expect(groups.map((group) => [group.label, group.date, group.flights.length])).toEqual([
      ['成都 → 北京', '2026-12-23', 2],
      ['上海 → 北京', '2026-12-27', 1],
    ])
  })
})

describe('conversationHotelGroups', () => {
  function artifact(id: string, renderer: string, data: Record<string, unknown>): Artifact {
    return { id, renderer, title: id, data, provenance: { plugin: 'demo' } }
  }

  it('orders selected route stays, normalizes city names, and appends unmatched hotels by stay dates', () => {
    const routeCard = artifact('route-card', 'route-compare', {
      request: { origin: '成都', destinations: ['北京', '上海'], start_date: '2026-12-23', days_total: 5 },
      routes: [
        {
          index: 0,
          order: ['北京', '上海'],
          legs: [],
          stays: [{
            city: '北京',
            checkin: '2026-12-23',
            checkout: '2026-12-26',
            hotels: [{ name: '北京旧酒店', price_cny_per_night: 400, url: 'https://example.test/old' }],
          }],
        },
        {
          index: 1,
          order: ['上海', '北京'],
          legs: [],
          stays: [
            {
              city: '上海市',
              checkin: '2026-12-23',
              checkout: '2026-12-25',
              hotels: [
                { name: '上海酒店 1', price_cny_per_night: 300, url: 'https://example.test/sh1' },
                { name: '上海酒店 2', price_cny_per_night: 320, url: 'https://example.test/sh2' },
              ],
            },
            {
              city: '北京市',
              checkin: '2026-12-25',
              checkout: '2026-12-28',
              hotels: [{ name: '北京酒店 1', price_cny_per_night: 420, url: 'https://example.test/bj1' }],
            },
          ],
        },
      ],
    })
    const itinerary = artifact('trip', 'itinerary', {
      days: [
        { city: '上海', date: '2026-12-23' },
        { city: '北京', date: '2026-12-25' },
      ],
    })
    const feed: ChatItem[] = [
      { id: 'one', kind: 'artifact', artifact: routeCard },
      { id: 'two', kind: 'artifact', artifact: itinerary },
    ]

    const rows = conversationHotels(feed)
    expect(rows.map((hotel) => hotel.name)).toEqual([
      '上海酒店 1', '上海酒店 2', '北京酒店 1', '北京旧酒店',
    ])
    const groups = groupHotelRows(rows)
    expect(groups.map((group) => [group.city, group.checkin, group.checkout, group.hotels.length])).toEqual([
      ['上海', '2026-12-23', '2026-12-25', 2],
      ['北京', '2026-12-25', '2026-12-28', 1],
      ['北京', '2026-12-23', '2026-12-26', 1],
    ])
  })

  it('collects the post-itinerary hotel artifact and keeps the matched landmark anchor per group', () => {
    const hotelCard = artifact('hotels', 'hotel-list', {
      stays: [
        { city: '广州', anchor: '广州塔', anchor_matched: true },
        { city: '上海', anchor: '外滩', anchor_matched: false },
      ],
      hotels: [
        {
          name: '广州塔附近酒店',
          city: '广州',
          checkin: '2026-12-22',
          checkout: '2026-12-25',
          stayKey: '广州|2026-12-22|2026-12-25',
          anchor: '广州塔',
          link: 'https://example.test/gz',
          image: 'https://example.test/gz.jpg',
          summary: '步行到广州塔',
          tags: ['含早餐'],
          price_cny_per_night: 400,
        },
        {
          name: '上海城市酒店',
          city: '上海',
          checkin: '2026-12-25',
          checkout: '2026-12-27',
          stayKey: '上海|2026-12-25|2026-12-27',
          link: 'https://example.test/sh',
          price_cny_per_night: 300,
        },
      ],
    })
    const feed: ChatItem[] = [
      { id: 'one', kind: 'artifact', artifact: hotelCard },
    ]

    const rows = conversationHotels(feed)
    expect(rows.map((hotel) => [hotel.name, hotel.city, hotel.link])).toEqual([
      ['广州塔附近酒店', '广州', 'https://example.test/gz'],
      ['上海城市酒店', '上海', 'https://example.test/sh'],
    ])
    expect(rows[0]).toMatchObject({
      anchor: '广州塔',
      image: 'https://example.test/gz.jpg',
      summary: '步行到广州塔',
      tags: ['含早餐'],
      stayKey: '广州|2026-12-22|2026-12-25',
    })
    expect(rows[1].anchor).toBeUndefined()
    const groups = groupHotelRows(rows)
    expect(groups.map((group) => [group.city, group.anchor])).toEqual([
      ['广州', '广州塔'],
      ['上海', undefined],
    ])
  })
})

describe('conversationFlights', () => {
  function artifact(
    id: string,
    renderer: string,
    data: Record<string, unknown>,
    plugin = 'demo',
  ): Artifact {
    return { id, renderer, title: id, data, provenance: { plugin } }
  }

  it('collects flight-list, route-compare flights and train fallbacks, and Tianyi rows without duplicates', () => {
    const listed = artifact('flights', 'flight-list', {
      flights: [
        {
          airline: '中国国航 CA1234',
          depart: '08:00',
          arrive: '10:50',
          duration_min: 170,
          price_cny: 760,
          origin: '成都',
          dest: '北京',
          date: '2026-12-23',
          link: 'https://example.test/flight/1',
        },
        {
          airline: '中国国航 CA1234',
          depart: '08:00',
          arrive: '10:50',
          duration_min: 170,
          price_cny: 760,
          origin: '成都',
          dest: '北京',
          date: '2026-12-23',
          link: 'https://example.test/flight/1',
        },
      ],
    })
    const routeCard = artifact('route-card', 'route-compare', {
      routes: [
        {
          legs: [
            {
              origin: '成都',
              dest: '北京',
              date: '2026-12-23',
              mode: 'flight',
              status: 'ok',
              price_cny: 760,
              carrier: '中国国航 CA1234',
              dep_time: '08:00',
              arr_time: '10:50',
              dep_place: '双流T2',
              arr_place: '首都T3',
              duration_min: 170,
              url: 'https://example.test/flight/1',
            },
            {
              origin: '北京',
              dest: '上海',
              date: '2026-12-26',
              mode: 'train',
              status: 'ok',
              price_cny: 553,
              carrier: 'G123',
              dep_time: '09:00',
              arr_time: '11:20',
              dep_place: '北京南',
              arr_place: '上海虹桥',
              duration_min: 140,
              url: 'https://example.test/train/G123',
            },
            {
              origin: '上海',
              dest: '广州',
              date: '2026-12-28',
              mode: 'flight',
              status: 'pending',
              price_cny: null,
              carrier: '',
              dep_time: '',
              arr_time: '',
              dep_place: '',
              arr_place: '',
            },
            {
              origin: '广州',
              dest: '成都',
              date: '2026-12-30',
              mode: 'user',
              status: 'ok',
              price_cny: 800,
              carrier: '',
              dep_time: '',
              arr_time: '',
              dep_place: '',
              arr_place: '',
            },
          ],
        },
        {
          legs: [{
            origin: '成都',
            dest: '北京',
            date: '2026-12-23',
            mode: 'flight',
            status: 'ok',
            price_cny: 760,
            carrier: '中国国航 CA1234',
            dep_time: '08:00',
            arr_time: '10:50',
            dep_place: '双流T2',
            arr_place: '首都T3',
            duration_min: 170,
            url: 'https://example.test/flight/1',
          }],
        },
      ],
    })
    const tianyi = artifact('tianyi-flight', 'markdown', {
      data: {
        carrierInfos: [{ carrierCode: 'CA', carrierShortName: '中国国航' }],
        tripList: [{
          flightItineraryList: [{
            flightSegments: [{
              duration: 170,
              flightList: [{
                carrierCode: 'CA',
                flightNo: '1234',
                takeoffTime: '2026-12-23 08:00:00',
                arriveTime: '2026-12-23 10:50:00',
                depAirportName: '双流',
                depTerminal: 'T2',
                arrAirportName: '首都',
                arrTerminal: 'T3',
              }],
            }],
            priceList: [{ cabinName: '经济舱', totalSalePrice: 680 }],
            detailUrl: 'https://example.test/tianyi-flight',
          }],
        }],
      },
    }, 'tianyi-travel')
    const feed: ChatItem[] = [
      { id: 'one', kind: 'artifact', artifact: listed },
      { id: 'two', kind: 'artifact', artifact: routeCard },
      { id: 'three', kind: 'artifact', artifact: tianyi },
    ]

    const flights = conversationFlights(feed)
    expect(flights.map((flight) => [
      flight.airline, flight.date, flight.origin, flight.dest,
      flight.depart, flight.arrive, flight.price_cny, flight.link,
    ])).toEqual([
      [
        '中国国航 CA1234', '2026-12-23', '成都', '北京',
        '08:00', '10:50', 760, 'https://example.test/flight/1',
      ],
      [
        '中国国航 CA1234', '2026-12-23', '双流T2', '首都T3',
        '08:00', '10:50', 760, 'https://example.test/flight/1',
      ],
      [
        '火车 · G123', '2026-12-26', '北京南', '上海虹桥',
        '09:00', '11:20', 553, 'https://example.test/train/G123',
      ],
      [
        '中国国航 CA1234', '2026-12-23', '双流T2', '首都T3',
        '08:00', '10:50', 680, 'https://example.test/tianyi-flight',
      ],
    ])
    expect(flights.map((flight) => flight.duration_min)).toEqual([170, 170, 140, 170])
  })
})
