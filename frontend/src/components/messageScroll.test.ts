// @vitest-environment happy-dom

import { createApp, defineComponent, h, nextTick, ref } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import MessageList from './chat/MessageList.vue'
import { emptyChatState, type ChatState } from '../types/chat'

const mounted: Array<ReturnType<typeof createApp>> = []
const originalByProperty: Record<string, PropertyDescriptor | undefined> = {}
let messagesScrollHeight = 600
let scrollTopValues = new WeakMap<HTMLElement, number>()
let observers: FakeResizeObserver[] = []

class FakeResizeObserver {
  targets: Element[] = []

  constructor(public callback: ResizeObserverCallback) {
    observers.push(this)
  }

  observe(target: Element) {
    this.targets.push(target)
  }

  unobserve() {}

  disconnect() {}
}

function mount(component: unknown, props: Record<string, unknown>) {
  const target = document.createElement('div')
  document.body.appendChild(target)
  const app = createApp(component as never, props)
  app.mount(target)
  mounted.push(app)
  return target
}

function unmountAll() {
  while (mounted.length) mounted.pop()!.unmount()
  document.body.innerHTML = ''
}

function longState(): ChatState {
  return {
    ...emptyChatState(),
    feed: [
      { id: 'u1', kind: 'user', text: '计划一次旅行' },
      { id: 'a1', kind: 'assistant', text: '很长的回答\n'.repeat(20) },
    ],
  }
}

function fireResize() {
  const observer = observers[observers.length - 1]
  observer.callback([], observer as unknown as ResizeObserver)
}

beforeEach(() => {
  messagesScrollHeight = 600
  scrollTopValues = new WeakMap()
  observers = []
  for (const property of ['scrollHeight', 'clientHeight', 'scrollTop']) {
    originalByProperty[property] = Object.getOwnPropertyDescriptor(HTMLElement.prototype, property)
  }
  originalByProperty.ResizeObserver = Object.getOwnPropertyDescriptor(window, 'ResizeObserver')
  Object.defineProperty(HTMLElement.prototype, 'scrollHeight', {
    configurable: true,
    get() {
      return this.classList?.contains('messages') ? messagesScrollHeight : 0
    },
  })
  Object.defineProperty(HTMLElement.prototype, 'clientHeight', {
    configurable: true,
    get() {
      return this.classList?.contains('messages') ? 300 : 0
    },
  })
  Object.defineProperty(HTMLElement.prototype, 'scrollTop', {
    configurable: true,
    get() {
      return scrollTopValues.get(this) ?? 0
    },
    set(value: number) {
      scrollTopValues.set(this, Number(value))
    },
  })
  Object.defineProperty(window, 'ResizeObserver', {
    configurable: true,
    writable: true,
    value: FakeResizeObserver,
  })
})

afterEach(() => {
  unmountAll()
  for (const property of ['scrollHeight', 'clientHeight', 'scrollTop']) {
    const original = originalByProperty[property]
    if (original) {
      Object.defineProperty(HTMLElement.prototype, property, original)
    } else {
      delete (HTMLElement.prototype as unknown as Record<string, unknown>)[property]
    }
  }
  if (originalByProperty.ResizeObserver) {
    Object.defineProperty(window, 'ResizeObserver', originalByProperty.ResizeObserver)
  } else {
    delete (window as unknown as Record<string, unknown>).ResizeObserver
  }
  vi.restoreAllMocks()
})

describe('conversation scroll pinning', () => {
  it('pins on mount and resize, then releases on wheel, touch, keyboard, or scroll rail', async () => {
    const triggers: Array<[string, (root: HTMLElement, scroller: HTMLElement) => void]> = [
      ['wheel', (_root, scroller) => {
        scroller.dispatchEvent(new WheelEvent('wheel', { bubbles: true }))
      }],
      ['touch', (_root, scroller) => {
        scroller.dispatchEvent(new Event('touchstart', { bubbles: true }))
      }],
      ['keyboard', (_root, scroller) => {
        scroller.dispatchEvent(new KeyboardEvent('keydown', { key: 'PageUp', bubbles: true }))
      }],
      ['scroll rail', (root, scroller) => {
        ;(scroller as HTMLElement & { scrollBy: () => void }).scrollBy = vi.fn()
        root.querySelector<HTMLButtonElement>('button[aria-label="向上滚动"]')!.click()
      }],
    ]

    for (const [_name, trigger] of triggers) {
      messagesScrollHeight = 600
      scrollTopValues = new WeakMap()
      observers = []
      const root = mount(MessageList, { state: longState(), locked: {} })
      await nextTick()
      await nextTick()
      const scroller = root.querySelector<HTMLElement>('.messages')!

      expect(scroller.scrollTop).toBe(600)
      messagesScrollHeight = 700
      fireResize()
      await nextTick()
      expect(scroller.scrollTop).toBe(700)

      trigger(root, scroller)
      messagesScrollHeight = 900
      fireResize()
      await nextTick()
      expect(scroller.scrollTop).toBe(700)

      unmountAll()
    }
  })

  it('still scrolls to the bottom when a new message arrives', async () => {
    const state = ref<ChatState>(longState())
    const wrapper = defineComponent({
      setup() {
        return () => h(MessageList, { state: state.value, locked: {} })
      },
    })
    const root = mount(wrapper, {})
    await nextTick()
    await nextTick()
    const scroller = root.querySelector<HTMLElement>('.messages')!

    scroller.dispatchEvent(new WheelEvent('wheel', { bubbles: true }))
    messagesScrollHeight = 900
    state.value = {
      ...state.value,
      feed: [
        ...state.value.feed,
        { id: 'n1', kind: 'notice', text: '新消息', tone: 'neutral' },
      ],
    }
    await nextTick()
    await nextTick()

    expect(scroller.scrollTop).toBe(900)
  })
})
