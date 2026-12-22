// @vitest-environment happy-dom

import { createApp, nextTick } from 'vue'
import { afterEach, describe, expect, it, vi } from 'vitest'
import TopBar from './shell/TopBar.vue'

const mounted: Array<ReturnType<typeof createApp>> = []

function mount(props: Record<string, unknown>) {
  const target = document.createElement('div')
  document.body.appendChild(target)
  const app = createApp(TopBar as never, props)
  app.mount(target)
  mounted.push(app)
  return target
}

afterEach(() => {
  while (mounted.length) mounted.pop()!.unmount()
  document.body.innerHTML = ''
  vi.restoreAllMocks()
})

describe('TopBar preview action', () => {
  it('renders after the title and emits openPreview when a preview is available', async () => {
    const onOpenPreview = vi.fn()
    const root = mount({
      title: '路线讨论',
      previewAvailable: true,
      onOpenPreview,
    })
    const title = root.querySelector('h1')!
    const button = root.querySelector<HTMLButtonElement>(
      'button[aria-label="打开结果预览"]',
    )!

    expect(title.nextElementSibling).toBe(button)
    expect(button.title).toBe('打开结果预览')
    button.click()
    await nextTick()
    expect(onOpenPreview).toHaveBeenCalledOnce()
  })

  it('does not render the preview action when unavailable', () => {
    const root = mount({ title: '新建任务' })

    expect(root.querySelector('button[aria-label="打开结果预览"]')).toBeNull()
  })
})
