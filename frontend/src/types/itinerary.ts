export interface PlanItem {
  type: 'poi' | 'transport' | 'meal' | 'stay'
  name: string
  time: string | null
  duration_min: number | null
  cost: number
  lat: number | null
  lng: number | null
  source: string
}

export interface DayPlan {
  day_index: number
  theme: string
  date: string | null
  cost_estimate: number
  items: PlanItem[]
}

export interface Itinerary {
  title: string
  total_cost_estimate: number
  days: DayPlan[]
  status: 'ok' | 'partial' | 'error'
}