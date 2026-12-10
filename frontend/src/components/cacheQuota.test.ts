// @vitest-environment happy-dom

import { createApp } from 'vue'
import { afterEach, describe, expect, it, vi } from 'vitest'
import ArtifactCard from './cards/ArtifactCard.vue'
import ToolNode from './chat/ToolNode.vue'
import ArtifactPanel from './panels/ArtifactPanel.vue'
import type { Artifact, ToolStep } from '../types/chat'

const mounted: Array<ReturnType<typeof createApp>> = []

function mount(component: unknown, props: Record<string, unknown>) {
  const target = document.createElement('div')
  document.body.appendChild(target)
  const app = createApp(component as never, props)
  app.mount(target)
  mounted.push(app)
  return target
}

afterEach(() => {
  while (mounted.length) mounted.pop()!.unmount()
  document.body.innerHTML = ''
})

describe('cache and quota UI', () => {
  it('shows cached age and emits refresh from the artifact card', async () => {
    const onRefresh = vi.fn()
    const artifact: Artifact = {
      id: 'a-cache',
      renderer: 'markdown',
      title: '携程问道',
      data: { markdown: '¥1200 https://m.ctrip.com/x' },
      provenance: {
        plugin: 'ctrip-wendao',
        cached: true,
        fetched_at: new Date(Date.now() - 7 * 60_000).toISOString(),
        cached_at: new Date().toISOString(),
      },
    }
    const root = mount(ArtifactCard, { artifact, onRefresh })
    expect(root.textContent).toContain('缓存 · 7 分钟前')
    const refresh = [...root.querySelectorAll('button')]
      .find((button) => button.textContent?.includes('重新查询'))
    expect(refresh).toBeTruthy()
    refresh!.click()
    await Promise.resolve()
    expect(onRefresh).toHaveBeenCalledOnce()
  })

  it('renders quota as a calm tool notice', () => {
    const step: ToolStep = {
      callId: 'q1',
      parentCallId: null,
      tool: 'ctrip_wendao__search_info',
      displayName: '携程问道',
      argsPreview: '{"query":"上海去东京"}',
      status: 'ERROR',
      errorCode: 'quota_exceeded',
      summary: '携程问道今日额度已用完，请明天再试',
      progress: [],
    }
    const root = mount(ToolNode, {
      step,
      childrenByParent: {},
      locked: {},
    })
    expect(root.querySelector('.tool-node')?.classList.contains('quota')).toBe(true)
    expect(root.textContent).toContain('额度用完')
  })

  it('renders markdown artifacts in the right result panel', () => {
    const artifact: Artifact = {
      id: 'a-markdown',
      renderer: 'markdown',
      title: '插件技术文档',
      data: { markdown: '# 文档标题\n\n右侧预览内容' },
      provenance: { plugin: 'tianyi-travel', tool: 'check_flight' },
    }
    const root = mount(ArtifactPanel, { artifact })
    expect(root.querySelector('h2')?.textContent).toBe('插件技术文档')
    expect(root.querySelector('.artifact-panel-body')?.textContent).toContain('右侧预览内容')
  })
})
