// @vitest-environment happy-dom

import { createApp, nextTick } from 'vue'
import { afterEach, describe, expect, it, vi } from 'vitest'
import type { Artifact } from '../types/chat'
import ArtifactPanel from './panels/ArtifactPanel.vue'

const mounted: Array<ReturnType<typeof createApp>> = []

function preview(): Artifact {
  return {
    id: 'preview-1',
    renderer: 'markdown',
    title: '路线结果预览',
    data: { markdown: '## 预览内容\n\n这里是结果。' },
    provenance: { plugin: 'demo' },
  }
}

function mount(
  props: Record<string, unknown> = {},
  listeners: Record<string, (...args: never[]) => unknown> = {},
) {
  const target = document.createElement('div')
  document.body.appendChild(target)
  const app = createApp(ArtifactPanel as never, {
    artifact: preview(),
    ...props,
    ...listeners,
  })
  app.mount(target)
  mounted.push(app)
  return target
}

function buttonByText(root: ParentNode, text: string): HTMLButtonElement {
  const button = Array.from(root.querySelectorAll<HTMLButtonElement>('button'))
    .find((item) => item.textContent?.trim() === text)
  if (!button) throw new Error(`找不到按钮：${text}`)
  return button
}

afterEach(() => {
  while (mounted.length) mounted.pop()!.unmount()
  document.body.innerHTML = ''
  vi.restoreAllMocks()
})

describe('ArtifactPanel', () => {
  it('toggles between expand and show-conversation controls', async () => {
    const onToggleExpand = vi.fn()
    const root = mount({}, { onToggleExpand })
    const panel = root.querySelector('.artifact-panel')!
    const collapsed = buttonByText(root, '展开')

    expect(panel.classList.contains('expanded')).toBe(false)
    expect(collapsed.getAttribute('aria-label')).toBe('展开结果预览')
    expect(collapsed.getAttribute('aria-expanded')).toBe('false')
    expect(collapsed.getAttribute('title')).toBe('展开')

    collapsed.click()
    await nextTick()
    expect(onToggleExpand).toHaveBeenCalledOnce()

    const expandedRoot = mount({ expanded: true })
    const expanded = buttonByText(expandedRoot, '显示对话')
    expect(expandedRoot.querySelector('.artifact-panel')?.classList.contains('expanded')).toBe(true)
    expect(expanded.getAttribute('aria-label')).toBe('显示对话')
    expect(expanded.getAttribute('aria-expanded')).toBe('true')
    expect(expanded.getAttribute('title')).toBe('显示对话')
  })

  it('forwards party and route-choice events with the panel artifact id', async () => {
    const onParty = vi.fn()
    const onRouteChoice = vi.fn()
    const artifact: Artifact = {
      id: 'preview-route',
      renderer: 'route-compare',
      title: '路线参考价',
      data: {
        request: {
          origin: '成都',
          destinations: ['北京', '上海'],
          days_total: 5,
          start_date: '2026-12-23',
          end_date: '2026-12-27',
          travelers: 1,
          rooms: 1,
          room_type: '大床房',
        },
        routes: [{
          index: 0,
          rank: 1,
          complete: true,
          order: ['北京', '上海'],
          flight_cny: 800,
          hotel_cny: 400,
          total_cny: 1200,
          partial_cny: 1200,
          legs: [],
          stays: [],
          missing: [],
        }],
      },
      provenance: { plugin: 'route_planner' },
    }
    const root = mount({ artifact }, { onParty, onRouteChoice })

    root.querySelector<HTMLButtonElement>('.party-edit')!.click()
    await nextTick()
    root.querySelector<HTMLButtonElement>('button[aria-label="增加人数"]')!.click()
    await nextTick()
    const twin = Array.from(root.querySelectorAll<HTMLButtonElement>('.room-type'))
      .find((button) => button.textContent?.trim() === '双床房')!
    twin.click()
    await nextTick()
    root.querySelector<HTMLButtonElement>('.party-apply')!.click()
    await nextTick()
    expect(onParty).toHaveBeenCalledWith({
      artifact_id: 'preview-route',
      travelers: 2,
      room_type: '双床房',
    })

    root.querySelector<HTMLButtonElement>('.choose-route')!.click()
    await nextTick()
    expect(onRouteChoice).toHaveBeenCalledWith({
      artifact_id: 'preview-route',
      route_index: 0,
      order: ['北京', '上海'],
    })
  })
})
