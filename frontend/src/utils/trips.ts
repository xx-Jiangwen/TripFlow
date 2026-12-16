export type TripOrigin = 'topic' | 'saved'
export type TripLifecycleState = 'planning' | 'ongoing' | 'ended'

export function lifecycleLabel(state?: TripLifecycleState | string | null): string {
  if (state === 'ongoing') return '进行中'
  if (state === 'ended') return '已结束'
  return '规划中'
}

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
