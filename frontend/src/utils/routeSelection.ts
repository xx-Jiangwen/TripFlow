import type { Artifact, ChatItem, RouteSelection } from '../types/chat'

function object(value: unknown): Record<string, unknown> {
  return value && typeof value === 'object' && !Array.isArray(value)
    ? value as Record<string, unknown>
    : {}
}

function records(value: unknown): Record<string, unknown>[] {
  return Array.isArray(value)
    ? value.filter((item): item is Record<string, unknown> => (
        Boolean(item) && typeof item === 'object' && !Array.isArray(item)
      ))
    : []
}

function artifactFromItem(item: ChatItem): Artifact | null {
  if (item.kind === 'artifact') return item.artifact
  if (item.kind === 'tool') return item.step.artifact || null
  return null
}

function uniqueArtifacts(feed: ChatItem[]): Artifact[] {
  const byId = new Map<string, Artifact>()
  for (const item of feed) {
    const artifact = artifactFromItem(item)
    if (artifact?.id) byId.set(artifact.id, artifact)
  }
  return [...byId.values()]
}

function routeOrder(routeArtifact: Artifact, routeIndex: number): string[] {
  const route = records(object(routeArtifact.data).routes)[routeIndex]
  if (!route || !Array.isArray(route.order)) return []
  return route.order
    .map((city) => typeof city === 'string' ? city.trim() : '')
    .filter(Boolean)
}

/**
 * Recover a route's committed selection from persisted derived artifacts.
 *
 * The attraction draft is authoritative; hotel and final artifacts are
 * followed through their itinerary_artifact_id link when they do not carry a
 * route_index themselves. Pending request state is deliberately not persisted.
 */
export function deriveRouteSelection(
  feed: ChatItem[],
  routeArtifact: Artifact | null | undefined,
): RouteSelection | null {
  if (!routeArtifact || routeArtifact.renderer !== 'route-compare') return null
  const artifacts = uniqueArtifacts(feed)
  const byId = new Map(artifacts.map((artifact) => [artifact.id, artifact]))
  const routeId = routeArtifact.id

  const selectionFor = (candidate: Artifact, depth = 0): number | null => {
    if (depth > 3 || candidate.id === routeId) return null
    const provenance = object(candidate.provenance)
    const linkedRoute = provenance.route_artifact_id
    if (typeof linkedRoute === 'string' && linkedRoute && linkedRoute !== routeId) {
      return null
    }
    const routeIndex = provenance.route_index
    if (
      (linkedRoute === routeId || depth > 0)
      && typeof routeIndex === 'number'
      && Number.isInteger(routeIndex)
      && routeIndex >= 0
    ) {
      return routeIndex
    }
    for (const key of ['itinerary_artifact_id', 'hotel_artifact_id'] as const) {
      const linkedId = provenance[key]
      if (typeof linkedId !== 'string' || !linkedId) continue
      const linked = byId.get(linkedId)
      if (!linked) continue
      const resolved = selectionFor(linked, depth + 1)
      if (resolved !== null) return resolved
    }
    return null
  }

  for (const artifact of artifacts) {
    if (artifact.id === routeId) continue
    const routeIndex = selectionFor(artifact)
    if (routeIndex === null) continue
    return {
      artifact_id: routeId,
      route_index: routeIndex,
      order: routeOrder(routeArtifact, routeIndex),
      pending: false,
    }
  }
  return null
}
