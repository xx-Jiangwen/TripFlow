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
})
