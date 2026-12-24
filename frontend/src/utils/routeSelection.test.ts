import { describe, expect, it } from 'vitest'
import type { Artifact, ChatItem } from '../types/chat'
import { deriveRouteSelection } from './routeSelection'

function routeArtifact(): Artifact {
  return {
    id: 'route-1',
    renderer: 'route-compare',
    title: '路线',
    provenance: {},
    data: {
      routes: [
        { order: ['北京', '上海'] },
        { order: ['上海', '北京'] },
      ],
    },
  }
}

function artifactItem(artifact: Artifact): ChatItem {
  return { id: artifact.id, kind: 'artifact', artifact }
}

describe('deriveRouteSelection', () => {
  it('recovers the selected route from an attraction draft', () => {
    const route = routeArtifact()
    const draft: Artifact = {
      id: 'draft-1',
      renderer: 'itinerary',
      title: '景点分配',
      data: {},
      provenance: {
        stage: 'attraction',
        route_artifact_id: 'route-1',
        route_index: 1,
      },
    }

    expect(deriveRouteSelection([artifactItem(route), artifactItem(draft)], route)).toEqual({
      artifact_id: 'route-1',
      route_index: 1,
      order: ['上海', '北京'],
      pending: false,
    })
  })

  it('follows a hotel or final artifact to its itinerary draft', () => {
    const route = routeArtifact()
    const draft: Artifact = {
      id: 'draft-1',
      renderer: 'itinerary',
      title: '景点分配',
      data: {},
      provenance: { route_artifact_id: 'route-1', route_index: 0 },
    }
    const hotel: Artifact = {
      id: 'hotel-1',
      renderer: 'hotel-list',
      title: '酒店',
      data: {},
      provenance: {
        stage: 'hotel_options',
        itinerary_artifact_id: 'draft-1',
      },
    }
    const final: Artifact = {
      id: 'final-1',
      renderer: 'itinerary',
      title: '最终版',
      data: {},
      provenance: {
        stage: 'final',
        hotel_artifact_id: 'hotel-1',
        itinerary_artifact_id: 'draft-1',
      },
    }

    expect(deriveRouteSelection(
      [artifactItem(route), artifactItem(draft), artifactItem(hotel), artifactItem(final)],
      route,
    )?.route_index).toBe(0)
  })

  it('ignores an unrelated artifact and a link to another route', () => {
    const route = routeArtifact()
    const unrelated: Artifact = {
      id: 'draft-1',
      renderer: 'itinerary',
      title: '其他路线',
      data: {},
      provenance: { route_artifact_id: 'route-other', route_index: 0 },
    }

    expect(deriveRouteSelection([artifactItem(route), artifactItem(unrelated)], route)).toBeNull()
  })
})
