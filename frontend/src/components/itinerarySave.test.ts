// @vitest-environment happy-dom

import { createApp, h, nextTick } from 'vue'
import { afterEach, describe, expect, it, vi } from 'vitest'
import ArtifactCard from './cards/ArtifactCard.vue'
import ItineraryCard from './cards/ItineraryCard.vue'
import ItinerarySummaryBar from './chat/ItinerarySummaryBar.vue'
import type { Artifact } from '../types/chat'

const mounted: Array<ReturnType<typeof createApp>> = []

function itineraryArtifact(): Artifact {
  return {
    id: 'itinerary-1',
    renderer: 'itinerary',
    title: '成都三日',
    provenance: { plugin: 'trip_planner' },
    data: {
      title: '成都三日',
      days: [{
        city: '成都',
        date: '2026-12-25',
        theme: '市区',
        items: [{ name: '宽窄巷子', type: 'poi', time: '09:00' }],
      }],
    },
  }
}

function mount(component: unknown, props: Record<string, unknown>) {
  const target = document.createElement('div')
  document.body.appendChild(target)
  const app = createApp({ render: () => h(component as never, props) })
  app.mount(target)
  mounted.push(app)
  return target
}

afterEach(() => {
  while (mounted.length) mounted.pop()!.unmount()
  document.body.innerHTML = ''
})

describe('itinerary save button', () => {
  it('renders a compact chat summary with open and save actions, without the full card', async () => {
    const onOpen = vi.fn()
    const onSave = vi.fn()
    const artifact = itineraryArtifact()
    const root = mount(ItinerarySummaryBar, {
      artifact,
      onOpen,
      onSave,
    })
    expect(root.querySelector('.artifact-card')).toBeNull()
    expect(root.querySelector('.itinerary-summary-bar')?.textContent)
      .toContain('成都三日 · 1 天')
    root.querySelector<HTMLButtonElement>('.itinerary-summary-open')!.click()
    root.querySelector<HTMLButtonElement>('.itinerary-summary-save')!.click()
    await nextTick()
    expect(onOpen).toHaveBeenCalledWith(artifact)
    expect(onSave).toHaveBeenCalledWith({ artifact_id: 'itinerary-1' })
  })

  it('hides save on attraction drafts and disables it while busy', () => {
    const draft = itineraryArtifact()
    draft.provenance = { plugin: 'trip_planner', stage: 'attraction' }
    const draftRoot = mount(ItinerarySummaryBar, { artifact: draft })
    expect(draftRoot.querySelector('.itinerary-summary-open')).toBeTruthy()
    expect(draftRoot.querySelector('.itinerary-summary-save')).toBeNull()

    const busyRoot = mount(ItinerarySummaryBar, {
      artifact: itineraryArtifact(),
      busy: true,
    })
    expect(busyRoot.querySelector<HTMLButtonElement>('.itinerary-summary-save')?.disabled)
      .toBe(true)
  })

  it('is shown by ItineraryCard and emits save', async () => {
    const onSave = vi.fn()
    const root = mount(ItineraryCard, {
      data: itineraryArtifact().data,
      onSave,
    })
    const button = root.querySelector<HTMLButtonElement>('.save-itinerary')!
    expect(button.type).toBe('button')
    expect(button.textContent).toContain('保存到我的行程')
    button.click()
    await nextTick()
    expect(onSave).toHaveBeenCalledOnce()
  })

  it('forwards the artifact id from ArtifactCard and disables while busy', async () => {
    const onSave = vi.fn()
    const root = mount(ArtifactCard, {
      artifact: itineraryArtifact(),
      onSave,
    })
    root.querySelector<HTMLButtonElement>('.save-itinerary')!.click()
    expect(onSave).toHaveBeenCalledWith({ artifact_id: 'itinerary-1' })

    const busyRoot = mount(ArtifactCard, {
      artifact: itineraryArtifact(),
      busy: true,
      onSave,
    })
    expect(busyRoot.querySelector<HTMLButtonElement>('.save-itinerary')!.disabled).toBe(true)
  })

  it('does not show the itinerary save action for another renderer', () => {
    const artifact: Artifact = {
      id: 'flight-1',
      renderer: 'flight-list',
      title: '航班',
      provenance: { plugin: 'demo' },
      data: { flights: [{ airline: '测试航空', price_cny: 500 }] },
    }
    const root = mount(ArtifactCard, { artifact })
    expect(root.querySelector('.save-itinerary')).toBeNull()
  })

  it('hides save for an attraction draft in both card layers', () => {
    const draft = itineraryArtifact()
    draft.provenance = {
      plugin: 'trip_planner',
      tool: 'attraction_plan',
      stage: 'attraction',
    }
    const itineraryRoot = mount(ItineraryCard, {
      data: draft.data,
      saveAvailable: false,
    })
    expect(itineraryRoot.querySelector('.save-itinerary')).toBeNull()

    const artifactRoot = mount(ArtifactCard, { artifact: draft })
    expect(artifactRoot.querySelector('.save-itinerary')).toBeNull()

    const finalRoot = mount(ArtifactCard, {
      artifact: {
        ...draft,
        provenance: { ...draft.provenance, tool: 'final_itinerary', stage: 'final' },
      },
    })
    expect(finalRoot.querySelector('.save-itinerary')).toBeTruthy()
  })
})
