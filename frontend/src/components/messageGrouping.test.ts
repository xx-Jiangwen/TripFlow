// @vitest-environment happy-dom

import { createApp, defineComponent, h, nextTick, ref } from 'vue'
import { afterEach, describe, expect, it, vi } from 'vitest'
import MessageList from './chat/MessageList.vue'
import ToolSteps from './chat/ToolSteps.vue'
import { emptyChatState, type ChatItem, type ChatState, type ToolStep } from '../types/chat'
import { buildMessageDisplayItems } from '../utils/messageDisplay'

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

function toolStep(
  callId: string,
  status: ToolStep['status'] = 'OK',
  durationMs?: number,
): ToolStep {
  return {
    callId,
    parentCallId: null,
    tool: `tool__${callId}`,
    displayName: `工具 ${callId}`,
    argsPreview: '{}',
    status,
    summary: '',
    durationMs,
    progress: [],
  }
}

describe('assistant tool grouping', () => {
  it('groups one answer and its tools into one assistant block and keeps notices separate', () => {
    const feed: ChatItem[] = [
      { id: 'u1', kind: 'user', text: '查航班', turnIndex: 4 },
      { id: 'a1', kind: 'assistant', text: '最终答案' },
      { id: 't1', kind: 'tool', step: toolStep('flight', 'OK', 12400) },
      { id: 'n1', kind: 'notice', text: '已停止', tone: 'neutral' },
      { id: 't2', kind: 'tool', step: toolStep('late', 'RUNNING') },
    ]

    const display = buildMessageDisplayItems(feed)

    expect(display.map((item) => item.kind)).toEqual([
      'item',
      'assistant',
      'item',
      'assistant',
    ])
    const first = display[1]
    expect(first.kind).toBe('assistant')
    if (first.kind === 'assistant') {
      expect(first.text).toBe('最终答案')
      expect(first.tools.map((step) => step.callId)).toEqual(['flight'])
      expect(first.retryText).toBe('查航班')
      expect(first.retryTurnIndex).toBe(4)
    }
    const trailing = display[3]
    expect(trailing.kind).toBe('assistant')
    if (trailing.kind === 'assistant') {
      expect(trailing.text).toBe('')
      expect(trailing.tools.map((step) => step.callId)).toEqual(['late'])
    }
  })

  it('renders tools inside the assistant block above the answer with a collapsible summary', async () => {
    const state: ChatState = {
      ...emptyChatState(),
      feed: [
        { id: 'u1', kind: 'user', text: '查航班' },
        { id: 'a1', kind: 'assistant', text: '共两条航班' },
        { id: 't1', kind: 'tool', step: toolStep('flight-1', 'OK', 6500) },
        { id: 't2', kind: 'tool', step: toolStep('flight-2', 'OK', 5900) },
      ],
    }
    const root = mount(MessageList, {
      state,
      locked: {},
      onLock: vi.fn(),
      onMap: vi.fn(),
      onOpen: vi.fn(),
      onRefresh: vi.fn(),
    })

    expect(root.querySelectorAll('.assistant-message')).toHaveLength(1)
    const body = root.querySelector('.assistant-body')!
    const orderedClasses = Array.from(body.children).map((element) => element.className)
    expect(orderedClasses[1]).toContain('tool-steps')
    expect(orderedClasses[2]).toContain('markdown-card')
    expect(body.textContent).toContain('共两条航班')
    expect(root.querySelector('.tool-steps-toggle')?.textContent)
      .toContain('已调用 2 个工具 · 12.4 秒')
    expect(root.querySelector('.tool-steps-toggle')?.getAttribute('aria-expanded'))
      .toBe('false')

    ;(root.querySelector('.tool-steps-toggle') as HTMLButtonElement).click()
    await nextTick()
    expect(root.querySelector('.tool-steps-toggle')?.getAttribute('aria-expanded'))
      .toBe('true')
    expect(root.querySelectorAll('.tool-node')).toHaveLength(2)
  })

  it('renders a tool-only trailing segment under the assistant avatar without answer text', () => {
    const root = mount(MessageList, {
      state: {
        ...emptyChatState(),
        busy: true,
        feed: [
          { id: 'u1', kind: 'user', text: '查酒店' },
          { id: 't1', kind: 'tool', step: toolStep('hotel', 'RUNNING') },
        ],
      },
      locked: {},
    })

    expect(root.querySelectorAll('.assistant-message')).toHaveLength(1)
    expect(root.querySelector('.assistant-message .tool-steps')).toBeTruthy()
    expect(root.querySelector('.assistant-message .markdown-card')).toBeNull()
    expect(root.querySelector('.tool-steps-toggle')?.getAttribute('aria-expanded'))
      .toBe('true')
  })

  it('expands while any step runs, collapses when none runs, and can be toggled', async () => {
    const steps = ref<ToolStep[]>([toolStep('slow', 'RUNNING')])
    const wrapper = defineComponent({
      setup() {
        return () => h(ToolSteps, { steps: steps.value, locked: {} })
      },
    })
    const root = mount(wrapper, {})
    const toggle = () => root.querySelector('.tool-steps-toggle') as HTMLButtonElement

    expect(toggle().getAttribute('aria-expanded')).toBe('true')
    steps.value = [toolStep('slow', 'OK', 12400)]
    await nextTick()
    expect(toggle().getAttribute('aria-expanded')).toBe('false')
    expect(toggle().textContent).toContain('已调用 1 个工具 · 12.4 秒')

    toggle().click()
    await nextTick()
    expect(toggle().getAttribute('aria-expanded')).toBe('true')
  })

  it('uses milliseconds when the summed root duration is under one second', () => {
    const root = mount(ToolSteps, {
      steps: [
        toolStep('one', 'OK', 16),
        toolStep('two', 'OK', 16),
        toolStep('three', 'OK', 16),
      ],
      locked: {},
    })

    expect(root.querySelector('.tool-steps-toggle')?.textContent)
      .toContain('已调用 3 个工具 · 48 毫秒')
  })

  it('keeps only the compact itinerary summary beside an inline tool result', async () => {
    const onOpen = vi.fn()
    const onSave = vi.fn()
    const artifact = {
      id: 'step-itinerary',
      renderer: 'itinerary',
      title: '成都三日行程',
      provenance: { plugin: 'trip_planner', stage: 'final' },
      data: { days: [{ items: [] }, { items: [] }, { items: [] }] },
    }
    const root = mount(ToolSteps, {
      steps: [{ ...toolStep('plan', 'OK', 20), artifact }],
      locked: {},
      onOpen,
      onSave,
    })
    expect(root.querySelector('.artifact-card')).toBeNull()
    expect(root.querySelector('.tool-steps-toggle')?.textContent)
      .toContain('已调用 1 个工具 · 20 毫秒')
    expect(root.querySelector('.itinerary-summary-bar')?.textContent)
      .toContain('成都三日行程')
    root.querySelector<HTMLButtonElement>('.itinerary-summary-open')!.click()
    root.querySelector<HTMLButtonElement>('.itinerary-summary-save')!.click()
    await nextTick()
    expect(onOpen).toHaveBeenCalledWith(artifact)
    expect(onSave).toHaveBeenCalledWith({ artifact_id: 'step-itinerary' })
  })

  it('renders a standalone itinerary artifact as a summary instead of a full card', () => {
    const root = mount(MessageList, {
      state: {
        ...emptyChatState(),
        feed: [{
          id: 'artifact-summary',
          kind: 'artifact',
          artifact: {
            id: 'itinerary-summary',
            renderer: 'itinerary',
            title: '广州两日行程',
            provenance: { plugin: 'trip_planner', stage: 'attraction' },
            data: { days: [{ items: [] }, { items: [] }] },
          },
        }],
      },
      locked: {},
    })
    expect(root.querySelector('.artifact-card')).toBeNull()
    expect(root.querySelector('.itinerary-summary-bar')?.textContent)
      .toContain('广州两日行程')
    expect(root.querySelector('.itinerary-summary-open')).toBeTruthy()
    expect(root.querySelector('.itinerary-summary-save')).toBeNull()
  })

  it('shows an empty assistant block with thinking dots while waiting for the first event', () => {
    const root = mount(MessageList, {
      state: {
        ...emptyChatState(),
        busy: true,
        feed: [{ id: 'u1', kind: 'user', text: '帮我看看航班' }],
      },
      locked: {},
    })

    expect(root.querySelectorAll('.assistant-message')).toHaveLength(1)
    expect(root.querySelector('.assistant-message .thinking')).toBeTruthy()
    expect(root.querySelector('.assistant-message header .thinking')).toBeNull()
    const body = root.querySelector('.assistant-body')!
    const ordered = Array.from(body.children)
    expect(ordered[0].tagName).toBe('HEADER')
    expect(ordered[1].className).toContain('thinking')
    expect(ordered[1].className).toContain('body-thinking')
    expect(root.querySelector('.assistant-message .markdown-card')).toBeNull()
    expect(root.querySelector('.messages-inner > .thinking')).toBeNull()
  })

  it('keeps the assistant block while an intent line follows the user message', () => {
    const root = mount(MessageList, {
      state: {
        ...emptyChatState(),
        busy: true,
        feed: [
          { id: 'u1', kind: 'user', text: '帮我看看航班' },
          { id: 'i1', kind: 'intent', text: '已切到：北京旅行' },
        ],
      },
      locked: {},
    })

    expect(root.querySelectorAll('.assistant-message')).toHaveLength(1)
    expect(root.querySelector('.assistant-message .thinking')).toBeTruthy()
    expect(root.querySelector('.messages-inner > .thinking')).toBeNull()
  })
})
