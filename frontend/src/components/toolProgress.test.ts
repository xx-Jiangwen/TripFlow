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

function step(status: ToolStep['status'], errorCode: string | null = null): ToolStep {
  return {
    callId: 'planner',
    parentCallId: null,
    tool: 'delegate_trip_planner',
    displayName: '行程规划',
    argsPreview: '{}',
    status,
    errorCode,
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

  it('labels a NEED_INPUT delegate as waiting for information without changing denied semantics', () => {
    const waiting = mount(ToolNode, {
      step: step('DENIED', 'need_input'),
      childrenByParent: {},
      locked: {},
    })
    expect(waiting.textContent).toContain('待补充信息')
    expect(waiting.textContent).not.toContain('已拒绝')
    expect(waiting.querySelector('.tool-node')?.classList.contains('need-input')).toBe(true)
    expect(waiting.querySelector('.lucide-info')).toBeTruthy()

    const denied = mount(ToolNode, {
      step: step('DENIED'),
      childrenByParent: {},
      locked: {},
    })
    expect(denied.textContent).toContain('已拒绝')
    expect(denied.querySelector('.tool-node')?.classList.contains('need-input')).toBe(false)
  })

  it('describes artifact_get as reading an already shown card', async () => {
    const root = mount(ToolNode, {
      step: {
        ...step('OK'),
        callId: 'read-card',
        tool: 'artifact_get',
        displayName: '读取卡片',
        summary: '景点搜索：19 个地点',
      },
      childrenByParent: {},
      locked: {},
    })

    root.querySelector<HTMLButtonElement>('.tool-line')!.click()
    await Promise.resolve()
    expect(root.querySelector('.tool-detail')?.textContent)
      .toContain('读取卡片：景点搜索（19 个地点）')
    expect(root.textContent).not.toContain('artifact_get')
    expect(root.querySelector('.tool-node')).toBeTruthy()
  })
})
