export type TripOrigin = 'topic' | 'saved'

export interface TripListItem {
  trip_id: string
  title: string
  origin: TripOrigin
  updated_at?: string
}

export function groupTrips<T extends TripListItem>(
  trips: T[],
  savedOnly = false,
): { saved: T[]; drafts: T[] } {
  return {
    saved: trips.filter((trip) => trip.origin === 'saved'),
    drafts: savedOnly ? [] : trips.filter((trip) => trip.origin === 'topic'),
  }
}
