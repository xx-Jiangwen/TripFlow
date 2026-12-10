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
