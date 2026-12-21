import { describe, expect, it } from 'vitest'
import { cardKindForRenderer } from './chat'

describe('artifact card dispatch', () => {
  it.each([
    ['markdown', 'markdown'],
    ['flight-list', 'flight'],
    ['hotel-list', 'hotel'],
    ['poi-list', 'poi'],
    ['itinerary', 'itinerary'],
    ['route-compare', 'route'],
    ['unknown-future-renderer', 'markdown'],
  ])('maps %s to %s', (renderer, expected) => {
    expect(cardKindForRenderer(renderer)).toBe(expected)
  })
})
