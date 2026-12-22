// @vitest-environment happy-dom

import { createApp } from 'vue'
import { afterEach, describe, expect, it } from 'vitest'
import ToolNode from './chat/ToolNode.vue'
import type { ToolStep } from '../types/chat'

const mounted: Array<ReturnType<typeof createApp>> = []

function mount(component: unknown, props: Record<string, unknown>) {
  const target = document.createElement('div')
  document.body.appendChild(target)
  const app = createApp(component as never, props)
  app.mount(target)
  mounted.push(app)
  return target
}

function step(status: ToolStep['status']): ToolStep {
  return {
    callId: 'planner',
    parentCallId: null,
    tool: 'delegate_trip_planner',
    displayName: '行程规划',
    argsPreview: '{}',
    status,
    summary: '已生成行程',
    progress: ['Synthesizing daily itinerary...'],
  }
}

afterEach(() => {
  while (mounted.length) mounted.pop()!.unmount()
  document.body.innerHTML = ''
})

describe('tool node without progress bar', () => {
  it('hides progress after the step has finished', () => {
    const root = mount(ToolNode, {
      step: step('OK'),
      childrenByParent: {},
      locked: {},
    })

    expect(root.querySelector('.progress-line')).toBeNull()
    expect(root.querySelector('.progress-fill')).toBeNull()
    expect(root.textContent).not.toContain('Synthesizing daily itinerary')
  })

  it('does not render a progress bar while the step is running', () => {
    const root = mount(ToolNode, {
      step: step('RUNNING'),
      childrenByParent: {},
      locked: {},
    })

    expect(root.querySelector('.progress-line')).toBeNull()
    expect(root.querySelector('.progress-fill')).toBeNull()
    expect(root.textContent).not.toContain('Synthesizing daily itinerary')
    expect(root.textContent).toContain('行程规划')
  })
})
