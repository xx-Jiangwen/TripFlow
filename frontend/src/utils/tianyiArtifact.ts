import type { Artifact } from '../types/chat'

export interface TianyiFlightRow {
  airline: string
  depart: string
  arrive: string
  duration_min?: number
  price_cny?: number
  origin: string
  dest: string
  date: string
  link?: string
}

export interface TianyiHotelRow {
  name: string
  area: string
  rating?: number
  price_cny_per_night?: number
  star?: number
  link?: string
  image?: string
  summary?: string
  tags: string[]
}

export interface TianyiWeatherNow {
  temp?: number
  feelsLike?: number
  humidity?: number
  visibility?: string
  windDir?: string
  windClass?: string
  text?: string
}

export interface TianyiWeatherForecast {
  date?: string
  text?: string
  low?: number
  high?: number
  humidity?: number
  windClass?: string
}

export interface TianyiWeather {
  city: string
  date: string
  source: string
  now: TianyiWeatherNow
  forecasts: TianyiWeatherForecast[]
}

const WEATHER_TEXT_ZH: Record<string, string> = {
  sunny: '晴',
  clear: '晴朗',
  'partly cloudy': '局部多云',
  cloudy: '多云',
  overcast: '阴',
  'smoky haze': '烟霾',
  haze: '霾',
  smoke: '烟雾',
  'dust storm': '沙尘暴',
  sandstorm: '沙尘暴',
  mist: '薄雾',
  fog: '雾',
  'freezing fog': '冻雾',
  'patchy rain possible': '可能有零星小雨',
  'patchy rain nearby': '附近有零星小雨',
  'patchy sleet possible': '可能有零星雨夹雪',
  'patchy snow possible': '可能有零星小雪',
  'patchy freezing drizzle possible': '可能有零星冻毛毛雨',
  'thundery outbreaks possible': '可能有雷阵雨',
  'patchy light drizzle': '零星毛毛雨',
  'light drizzle': '毛毛雨',
  'freezing drizzle': '冻毛毛雨',
  'heavy freezing drizzle': '强冻毛毛雨',
  'patchy light rain': '零星小雨',
  'light rain': '小雨',
  'moderate rain at times': '间歇性中雨',
  'moderate rain': '中雨',
  'heavy rain at times': '间歇性大雨',
  'heavy rain': '大雨',
  'light freezing rain': '小冻雨',
  'moderate or heavy freezing rain': '中到大冻雨',
  'light sleet': '小雨夹雪',
  'moderate or heavy sleet': '中到大雨夹雪',
  'patchy light snow': '零星小雪',
  'light snow': '小雪',
  'patchy moderate snow': '零星中雪',
  'moderate snow': '中雪',
  'patchy heavy snow': '零星大雪',
  'heavy snow': '大雪',
  'patchy snow nearby': '附近有零星小雪',
  'blowing snow': '吹雪',
  blizzard: '暴风雪',
  'ice pellets': '冰粒',
  'light rain shower': '小阵雨',
  'moderate or heavy rain shower': '中到大阵雨',
  'torrential rain shower': '暴雨',
  'light sleet showers': '小阵雨夹雪',
  'moderate or heavy sleet showers': '中到大阵雨夹雪',
  'light snow showers': '小阵雪',
  'moderate or heavy snow showers': '中到大阵雪',
  'light showers of ice pellets': '小冰粒阵雨',
  'moderate or heavy showers of ice pellets': '中到大冰粒阵雨',
  'patchy light rain with thunder': '局部雷阵雨',
  'moderate or heavy rain with thunder': '中到大雷阵雨',
  'patchy light snow with thunder': '局部雷阵雪',
  'moderate or heavy snow with thunder': '中到大雷阵雪',
  thunderstorm: '雷暴',
}

const WIND_DIRECTION_ZH: Record<string, string> = {
  n: '北风',
  nne: '东北偏北风',
  ne: '东北风',
  ene: '东北偏东风',
  e: '东风',
  ese: '东南偏东风',
  se: '东南风',
  sse: '东南偏南风',
  s: '南风',
  ssw: '西南偏南风',
  sw: '西南风',
  wsw: '西南偏西风',
  w: '西风',
  wnw: '西北偏西风',
  nw: '西北风',
  nnw: '西北偏北风',
}

export function weatherTextZh(value?: string): string {
  const text = (value || '').trim()
  if (!text) return ''
  return WEATHER_TEXT_ZH[text.toLowerCase()] || text
}

export function windDirectionZh(value?: string): string {
  const text = (value || '').trim()
  if (!text) return ''
  return WIND_DIRECTION_ZH[text.toLowerCase()] || text
}

function object(value: unknown): Record<string, unknown> {
  return value && typeof value === 'object' && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : {}
}

function array(value: unknown): unknown[] {
  return Array.isArray(value) ? value : []
}

function string(value: unknown): string {
  return typeof value === 'string' ? value : ''
}

function number(value: unknown): number | undefined {
  const parsed = Number(value)
  return Number.isFinite(parsed) ? parsed : undefined
}

function finiteNumber(value: unknown): number | undefined {
  if (value == null || value === '') return undefined
  const parsed = Number(value)
  return Number.isFinite(parsed) ? parsed : undefined
}

function clock(value: unknown): string {
  const match = string(value).match(/(?:T|\s)(\d{2}:\d{2})/)
  return match?.[1] || ''
}

function date(value: unknown): string {
  return string(value).slice(0, 10)
}

function safeLink(value: unknown): string | undefined {
  const href = string(value)
  return /^https?:\/\//i.test(href) ? href : undefined
}

export function tianyiFlightRows(artifact: Artifact): TianyiFlightRow[] {
  if (artifact.provenance?.plugin !== 'tianyi-travel') return []
  const payload = object(object(artifact.data).data)
  const tripList = array(payload.tripList)
  const carriers = new Map<string, string>()
  for (const raw of array(payload.carrierInfos)) {
    const carrier = object(raw)
    const code = string(carrier.carrierCode)
    const name = string(carrier.carrierShortName) || string(carrier.carrierFullName)
    if (code && name) carriers.set(code, name)
  }

  const rows: TianyiFlightRow[] = []
  for (const rawTrip of tripList) {
    for (const rawItinerary of array(object(rawTrip).flightItineraryList)) {
      const itinerary = object(rawItinerary)
      const segments = array(itinerary.flightSegments).map(object)
      const firstSegment = segments[0] || {}
      const lastSegment = segments[segments.length - 1] || firstSegment
      const firstLegs = array(firstSegment.flightList).map(object)
      const lastLegs = array(lastSegment.flightList).map(object)
      const firstFlight = firstLegs[0] || {}
      const lastFlight = lastLegs[lastLegs.length - 1] || firstFlight
      if (!Object.keys(firstFlight).length) continue

      const carrierCode = string(firstFlight.carrierCode)
      const flightNo = `${carrierCode}${string(firstFlight.flightNo)}`
      const carrierName = carriers.get(carrierCode) || carrierCode
      const duration = segments.reduce(
        (total, segment) => total + (number(segment.duration) || 0),
        0,
      ) || number(firstSegment.duration)
      const prices = array(itinerary.priceList).map(object)
      const economy = prices.find((price) => string(price.cabinName).includes('经济'))
      const salePrice = number(economy?.totalSalePrice) ?? number(economy?.totalTicketPrice)
      const link = safeLink(itinerary.detailUrl)
        || safeLink(firstSegment.detailUrl)
        || safeLink(firstFlight.detailUrl)

      rows.push({
        airline: [carrierName, flightNo].filter(Boolean).join(' '),
        depart: clock(firstFlight.takeoffTime),
        arrive: clock(lastFlight.arriveTime),
        duration_min: duration,
        price_cny: salePrice ?? number(itinerary.minPrice),
        origin: `${string(firstFlight.depAirportName)}${string(firstFlight.depTerminal)}`,
        dest: `${string(lastFlight.arrAirportName)}${string(lastFlight.arrTerminal)}`,
        date: date(firstFlight.takeoffTime) || string(payload.ai_flightDate),
        link,
      })
    }
  }
  return rows
}

export function tianyiHotelRows(artifact: Artifact): TianyiHotelRow[] {
  if (artifact.provenance?.plugin !== 'tianyi-travel') return []
  const payload = object(object(artifact.data).data)
  return array(payload.hotelList).flatMap((raw) => {
    const hotel = object(raw)
    const name = string(hotel.hotelName) || string(hotel.shortHotelName)
    if (!name) return []
    const pictures = array(hotel.pictureUrls)
    const image = safeLink(hotel.coverImage) || safeLink(pictures[0])
    const tags = array(hotel.tagList).map(string).filter(Boolean).slice(0, 4)
    return [{
      name,
      area: string(hotel.busiZoneName) || string(hotel.zoneName) || string(hotel.address),
      rating: number(hotel.score),
      price_cny_per_night:
        number(hotel.memberLowestRoomPrice)
        ?? number(hotel.lowestRoomPrice)
        ?? number(hotel.originPrice),
      star: number(hotel.star),
      link: safeLink(hotel.detailUrl),
      image,
      summary: string(hotel.summary) || string(hotel.recReason),
      tags,
    }]
  })
}

export function tianyiWeather(artifact: Artifact): TianyiWeather | null {
  if (
    artifact.provenance?.plugin !== 'tianyi-travel'
    || artifact.provenance?.tool !== 'check_weather'
  ) return null
  const root = object(artifact.data)
  const result = object(root.result)
  const now = object(result.now)
  const forecasts = array(result.forecasts).map(object)
  if (!Object.keys(now).length && !forecasts.length) return null
  const location = object(result.location)
  return {
    city: string(root.ai_city) || string(location.name),
    date: string(root.ai_date),
    source: string(root.ai_source),
    now: {
      temp: finiteNumber(now.temp),
      feelsLike: finiteNumber(now.feels_like),
      humidity: finiteNumber(now.rh),
      visibility: string(now.vis),
      windDir: string(now.wind_dir),
      windClass: string(now.wind_class),
      text: string(now.text).trim(),
    },
    forecasts: forecasts.slice(0, 3).map((forecast) => ({
      date: string(forecast.date),
      text: string(forecast.text).trim(),
      low: finiteNumber(forecast.low_temp),
      high: finiteNumber(forecast.high_temp),
      humidity: finiteNumber(forecast.humidity),
      windClass: string(forecast.wind_class),
    })),
  }
}
