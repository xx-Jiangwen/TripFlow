// @vitest-environment happy-dom

import { createApp, defineComponent, h, nextTick, ref } from 'vue'
import { afterEach, describe, expect, it, vi } from 'vitest'
import PausedTaskCard from './chat/PausedTaskCard.vue'
import Composer from './shell/Composer.vue'
import type { PausedTask } from '../types/chat'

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
  vi.restoreAllMocks()
})

describe('pause and resume UI', () => {
  it('renders the paused task and sends continue or an optional note', async () => {
    const onResume = vi.fn()
    const onResumeNote = vi.fn()
    const task: PausedTask = {
      task_id: 'task-1',
      origin_text: '成都三天',
      version: 2,
      status: 'SUSPENDED',
      resume_count: 0,
      max_resume_count: 3,
    }
    const busy = ref(false)
    const Host = defineComponent({
      setup() {
        return () => h(PausedTaskCard, {
          task,
          busy: busy.value,
          onResume,
          onResumeNote,
        })
      },
    })
    const root = mount(Host, {})
    expect(root.textContent).toContain('已暂停：成都三天')
    const button = (text: string) => [...root.querySelectorAll('button')]
      .find((entry) => entry.textContent?.trim() === text)!

    button('继续').click()
    await nextTick()
    expect(onResume).toHaveBeenCalledOnce()

    button('其他').click()
    await nextTick()
    const input = root.querySelector('input')!
    expect(input.placeholder).toBe('补充一句再继续，例如：天气不好，改成室内')
    input.value = '天气不好，改成室内'
    input.dispatchEvent(new Event('input', { bubbles: true }))
    await nextTick()

    busy.value = true
    await nextTick()
    expect(button('继续').disabled).toBe(true)
    expect(button('其他').disabled).toBe(true)
    expect(button('发送').disabled).toBe(true)
    expect(input.disabled).toBe(true)
    button('发送').click()
    expect(onResumeNote).not.toHaveBeenCalled()

    busy.value = false
    await nextTick()
    button('发送').click()
    await nextTick()
    expect(onResumeNote).toHaveBeenCalledWith('天气不好，改成室内')
  })

  it('offers pause and insert beside send now for queued items', () => {
    const onQueuePauseInsert = vi.fn()
    const item = { id: 'queued-1', text: '插一句', attempts: 0 }
    const root = mount(Composer, {
      modelValue: '',
      queued: [item],
      onQueuePauseInsert,
    })
    const action = [...root.querySelectorAll('button')]
      .find((button) => button.textContent?.includes('暂停并插入'))!
    action.click()
    expect(onQueuePauseInsert).toHaveBeenCalledWith(item)
  })

  it('requires a second click to discard and never discards while busy', async () => {
    const onDiscard = vi.fn()
    const task: PausedTask = {
      task_id: 'task-2',
      origin_text: '杭州两天',
      version: 3,
      status: 'SUSPENDED',
      resume_count: 0,
      max_resume_count: 3,
    }
    const busy = ref(true)
    const Host = defineComponent({
      setup() {
        return () => h(PausedTaskCard, {
          task,
          busy: busy.value,
          onDiscard,
        })
      },
    })
    const root = mount(Host, {})
    const button = (text: string) => [...root.querySelectorAll('button')]
      .find((entry) => entry.textContent?.trim() === text)

    expect(button('放弃')?.disabled).toBe(true)
    button('放弃')?.click()
    await nextTick()
    expect(onDiscard).not.toHaveBeenCalled()

    busy.value = false
    await nextTick()
    button('放弃')?.click()
    await nextTick()
    expect(button('确认放弃')).toBeTruthy()
    expect(onDiscard).not.toHaveBeenCalled()

    busy.value = true
    await nextTick()
    button('放弃')?.click()
    expect(onDiscard).not.toHaveBeenCalled()

    busy.value = false
    await nextTick()
    button('放弃')?.click()
    await nextTick()
    button('确认放弃')?.click()
    await nextTick()
    expect(onDiscard).toHaveBeenCalledOnce()
  })
})
