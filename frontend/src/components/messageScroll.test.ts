// @vitest-environment happy-dom

import { createApp, defineComponent, h, nextTick, ref } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import MessageList from './chat/MessageList.vue'
import messageListSource from './chat/MessageList.vue?raw'
import { emptyChatState, type ChatItem, type ChatState } from '../types/chat'

const mounted: Array<ReturnType<typeof createApp>> = []
const originalByProperty: Record<string, PropertyDescriptor | undefined> = {}
let messagesScrollHeight = 600
let messagesClientHeight = 300
let scrollTopValues = new WeakMap<HTMLElement, number>()
let observers: FakeResizeObserver[] = []
type NeedInput = Extract<ChatItem, { kind: 'need_input' }>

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

function needInput(): NeedInput {
  return {
    id: 'question-1',
    kind: 'need_input',
    question: '这次更想怎么玩？',
    options: [
      '经典景点｜第一次去，标志性景点都想看',
      '轻松慢游｜少走一些路',
    ],
    field: 'route_preferences',
    inputType: 'text',
  }
}

function fireResize() {
  const observer = observers[observers.length - 1]
  observer.callback([], observer as unknown as ResizeObserver)
}

beforeEach(() => {
  messagesScrollHeight = 600
  messagesClientHeight = 300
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
      return this.classList?.contains('messages') ? messagesClientHeight : 0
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
  it('pins on mount and resize, then releases on wheel, touch, or keyboard', async () => {
    const triggers: Array<[string, (scroller: HTMLElement) => void]> = [
      ['wheel', (scroller) => {
        scroller.dispatchEvent(new WheelEvent('wheel', { bubbles: true }))
      }],
      ['touch', (scroller) => {
        scroller.dispatchEvent(new Event('touchmove', { bubbles: true }))
      }],
      ['keyboard', (scroller) => {
        scroller.dispatchEvent(new KeyboardEvent('keydown', { key: 'PageUp', bubbles: true }))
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

      trigger(scroller)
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

  it('uses the native scrollbar without rendering a custom rail', async () => {
    const root = mount(MessageList, { state: longState(), locked: {} })
    await nextTick()

    expect(root.querySelector('.messages')).toBeTruthy()
    expect(root.querySelector('.scroll-rail')).toBeNull()
    expect(root.querySelector('button[aria-label="向上滚动"]')).toBeNull()
    expect(root.querySelector('button[aria-label="向下滚动"]')).toBeNull()
  })

  it('keeps Firefox scrollbar properties out of the base rule used by Chromium and Safari', () => {
    const baseRule = messageListSource.match(/\.messages\s*\{([^}]*)\}/)?.[1] || ''
    const firefoxOnly = messageListSource.match(
      /@supports not selector\(::-webkit-scrollbar\)\s*\{\s*\.messages\s*\{([^}]*)\}\s*\}/,
    )?.[1] || ''
    const webkitRules = Array.from(
      messageListSource.matchAll(/\.messages::-webkit-scrollbar[^{]*\{([^}]*)\}/g),
      (match) => match[1],
    ).join('\n')

    expect(baseRule).not.toContain('scrollbar-width')
    expect(baseRule).not.toContain('scrollbar-color')
    expect(firefoxOnly).toContain('scrollbar-width: thin')
    expect(firefoxOnly).toContain('scrollbar-color: var(--app-scrollbar-thumb) transparent')
    expect(webkitRules).toContain('width: 12px')
    expect(webkitRules).toContain('border: 2px solid transparent')
    expect(webkitRules).toContain('background: var(--app-scrollbar-thumb)')
    expect(webkitRules).toContain('background: var(--app-scrollbar-thumb-hover)')
    expect(webkitRules).toContain('background-clip: content-box')
    for (const styles of [baseRule, firefoxOnly, webkitRules]) {
      expect(styles).not.toContain('--app-info')
      expect(styles).not.toContain('color-mix')
    }
  })

  it('sets and refreshes the card height limit from the visible message area', async () => {
    const root = mount(MessageList, { state: longState(), locked: {} })
    await nextTick()
    await nextTick()
    const scroller = root.querySelector<HTMLElement>('.messages')!

    expect(scroller.style.getPropertyValue('--card-max-h')).toBe('calc(300px - 58px)')

    messagesClientHeight = 420
    fireResize()
    await nextTick()

    expect(scroller.style.getPropertyValue('--card-max-h')).toBe('calc(420px - 58px)')
  })

  it('renders the question inside the scrolled message content and forwards its actions', async () => {
    const onAnswer = vi.fn()
    const onDismiss = vi.fn()
    const root = mount(MessageList, {
      state: longState(),
      locked: {},
      question: needInput(),
      onAnswer,
      onDismiss,
    })
    await nextTick()
    const inner = root.querySelector('.messages-inner')!
    const card = inner.querySelector('.composer-question')

    expect(card).toBeTruthy()
    expect(card?.parentElement).toBe(inner)
    expect(inner.lastElementChild).toBe(card)

    root.querySelectorAll<HTMLButtonElement>('[role="radio"]')[1].click()
    await nextTick()
    root.querySelector<HTMLButtonElement>('.decision-submit')!.click()
    await nextTick()
    expect(onAnswer).toHaveBeenCalledWith('轻松慢游｜少走一些路')

    root.querySelector<HTMLButtonElement>('button[aria-label="关闭"]')!.click()
    await nextTick()
    expect(onDismiss).toHaveBeenCalledOnce()
  })

  it('scrolls to the bottom when a question first appears', async () => {
    messagesScrollHeight = 300
    const prompt = ref<NeedInput | null>(null)
    const state = longState()
    const wrapper = defineComponent({
      setup() {
        return () => h(MessageList, {
          state,
          locked: {},
          question: prompt.value,
        })
      },
    })
    const root = mount(wrapper, {})
    await nextTick()
    await nextTick()
    const scroller = root.querySelector<HTMLElement>('.messages')!
    expect(root.querySelector('.composer-question')).toBeNull()

    scroller.scrollTop = 0
    messagesScrollHeight = 900
    prompt.value = needInput()
    await nextTick()
    await nextTick()
    await nextTick()

    expect(root.querySelector('.composer-question')).toBeTruthy()
    expect(scroller.scrollTop).toBe(900)
  })
})
