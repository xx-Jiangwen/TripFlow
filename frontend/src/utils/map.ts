import type { Artifact } from '../types/chat'

export interface MapPoint {
  name: string
  lat: number
  lng: number
  detail?: string
}

function point(row: Record<string, unknown>, fallback = ''): MapPoint | null {
  const lat = Number(row.lat)
  const lng = Number(row.lng)
  if (!Number.isFinite(lat) || !Number.isFinite(lng) || Math.abs(lat) > 90 || Math.abs(lng) > 180) {
    return null
  }
  return {
    name: String(row.name || row.title || fallback),
    lat,
    lng,
    detail: row.category || row.area || row.place_name || row.address
      ? String(row.category || row.area || row.place_name || row.address)
      : undefined,
  }
}

export function artifactMapPoints(artifact: Artifact): MapPoint[] {
  const data = artifact.data || {}
  const direct = data.pois || data.hotels || data.places
  if (Array.isArray(direct)) {
    return direct
      .filter((row): row is Record<string, unknown> => Boolean(row && typeof row === 'object'))
      .map((row) => point(row))
      .filter((row): row is MapPoint => row !== null)
  }
  const days = Array.isArray(data.days) ? data.days : []
  return days.flatMap((day, dayIndex) => {
    if (!day || typeof day !== 'object') return []
    const items = Array.isArray((day as Record<string, unknown>).items)
      ? ((day as Record<string, unknown>).items as unknown[])
      : []
    return items
      .filter((row): row is Record<string, unknown> => Boolean(row && typeof row === 'object'))
      .map((row) => point(row, `第 ${dayIndex + 1} 天`))
      .filter((row): row is MapPoint => row !== null)
  })
}
