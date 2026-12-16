import { describe, expect, it } from 'vitest'
import {
  beginUserTurn,
  hydrateConversation,
  reduceChatEvent,
  removeMemoryCard,
  stopChat,
} from './chat'
import { emptyChatState, type ChatState } from '../types/chat'

function apply(state: ChatState, event: string, data: unknown): ChatState {
  return reduceChatEvent(state, event, data)
}

describe('stream state reducer', () => {
  it('handles every server event and nests tool status, progress, and artifacts', () => {
    let state = beginUserTurn(emptyChatState(), '东京有什么航班', null)
    state = apply(state, 'session', { session_id: 'c1' })
    state = apply(state, 'intent', { switched: true, topic_title: '东京机票' })
    state = apply(state, 'tool_call', {
      call_id: 'parent', parent_call_id: null, tool: 'delegate', display_name: '安排查询',
    })
    state = apply(state, 'tool_call', {
      call_id: 'parent:child', parent_call_id: 'parent', tool: 'flight', display_name: '查询航班',
    })
    state = apply(state, 'progress', {
      call_id: 'parent',
      steps: [{ name: '读取日期', desc: '读取日期' }, { name: '查询航班', desc: '查询航班' }],
    })
    state = apply(state, 'tool_result', {
      call_id: 'parent:child', status: 'TIMEOUT', summary: '来源超时', duration_ms: 321,
    })
    state = apply(state, 'artifact', {
      id: 'a1', call_id: 'parent:child', renderer: 'flight-list', title: '演示航班',
      data: { flights: [] }, provenance: { plugin: 'demo', demo: true },
    })
    state = apply(state, 'text_delta', { agent: 'main', delta: '航班' })
    state = apply(state, 'text_delta', { agent: 'main', delta: '查询超时。' })
    state = apply(state, 'need_input', { question: '哪天出发？', options: ['周六'], field: 'date' })
    state = apply(state, 'confirm_required', {
      call_id: 'confirm-1', plugin: 'workspace', tool: 'save', args: { title: '东京四日' },
    })
    expect(state.feed.some((item) => item.kind === 'need_input')).toBe(false)
    state = apply(state, 'auth_required', { plugin: 'ctrip-wendao', display_name: '携程问道' })
    state = apply(state, 'done', { reason: 'deadline' })

    expect(state.sessionId).toBe('c1')
    expect(state.busy).toBe(false)
    expect(state.feed.some((item) => item.kind === 'intent' && item.text === '已切到：东京机票')).toBe(true)
    expect(state.feed.some((item) => item.kind === 'assistant' && item.text === '航班查询超时。')).toBe(true)
    const child = state.feed.find((item) => item.kind === 'tool' && item.step.callId === 'parent:child')
    expect(child?.kind).toBe('tool')
    if (child?.kind === 'tool') {
      expect(child.step.parentCallId).toBe('parent')
      expect(child.step.status).toBe('TIMEOUT')
      expect(child.step.durationMs).toBe(321)
      expect(child.step.artifact?.id).toBe('a1')
    }
    const parent = state.feed.find((item) => item.kind === 'tool' && item.step.callId === 'parent')
    expect(parent?.kind === 'tool' && parent.step.progress).toEqual(['读取日期', '查询航班'])
    expect(state.feed.some((item) => item.kind === 'confirm')).toBe(true)
    expect(state.feed.some((item) => item.kind === 'auth')).toBe(true)
    expect(state.feed.some((item) => item.kind === 'notice' && item.text.includes('时间上限'))).toBe(true)
  })

  it('makes error, stop, and max-step completion visible', () => {
    let state = beginUserTurn(emptyChatState(), 'hello', 'c1')
    state = apply(state, 'error', { code: 'session_store_unavailable', message: 'raw' })
    expect(state.busy).toBe(false)
    expect(state.error).toContain('稍后重试')
    state = beginUserTurn(state, 'again', 'c1')
    state = stopChat(state)
    expect(state.stopped).toBe(true)
    const stopped = state.feed[state.feed.length - 1]
    expect(stopped?.kind === 'notice' && stopped.text === '已停止').toBe(true)
    state = beginUserTurn(state, 'finally', 'c1')
    state = apply(state, 'done', { reason: 'max_steps' })
    expect(state.feed.some((item) => item.kind === 'notice' && item.text.includes('步骤上限'))).toBe(true)
    state = beginUserTurn(state, 'token budget', 'c1')
    state = apply(state, 'done', { reason: 'token_budget' })
    expect(state.feed.some((item) => item.kind === 'notice' && item.text.includes('token 上限'))).toBe(true)
  })

  it('maps quota errors to a calm notice and preserves the error code', () => {
    let state = beginUserTurn(emptyChatState(), '查航班', null)
    state = apply(state, 'tool_call', {
      call_id: 'q1', tool: 'ctrip_wendao__search_info', display_name: '携程问道',
    })
    state = apply(state, 'tool_result', {
      call_id: 'q1',
      status: 'ERROR',
      error_code: 'quota_exceeded',
      summary: '携程问道今日额度已用完，请明天再试',
    })
    const tool = state.feed.find((item) => item.kind === 'tool')
    expect(tool?.kind === 'tool' && tool.step.errorCode).toBe('quota_exceeded')
    expect(
      state.feed.some(
        (item) =>
          item.kind === 'notice' &&
          item.tone === 'neutral' &&
          item.text === '携程问道今日额度已用完，请明天再试。',
      ),
    ).toBe(true)
  })

  it('renders one undo card per applied memory id and removes only the undone one', () => {
    let state = beginUserTurn(emptyChatState(), '我不吃海鲜，这次不想太累', null)
    state = apply(state, 'memory_applied', [
      { id: 'm-1', category: 'diet', value: { restriction: '海鲜' }, text: '不吃海鲜' },
      { id: 'm-2', category: 'pace', value: { preference: '慢' }, text: '慢' },
      { id: 'm-3', category: 'home', value: { description: '上海' }, text: '上海' },
    ])
    const cards = state.feed.filter((item) => item.kind === 'undo')
    expect(cards).toHaveLength(3)
    expect(cards.map((item) => item.kind === 'undo' && item.text)).toEqual([
      '已记住：不吃海鲜',
      '已记住：慢',
      '已记住：上海',
    ])
    expect(
      cards.map((item) => item.kind === 'undo' && item.memoryId),
    ).toEqual(['m-1', 'm-2', 'm-3'])

    // Replaying the same event does not duplicate cards.
    state = apply(state, 'memory_applied', [
      { id: 'm-2', category: 'pace', value: { preference: '慢' }, text: '慢' },
    ])
    expect(state.feed.filter((item) => item.kind === 'undo')).toHaveLength(3)

    state = removeMemoryCard(state, 'm-2')
    const remaining = state.feed.filter((item) => item.kind === 'undo')
    expect(remaining).toHaveLength(2)
    expect(remaining.map((item) => item.kind === 'undo' && item.memoryId)).toEqual(['m-1', 'm-3'])
  })

  it('keeps text before and after a tool call in one assistant message', () => {
    let state = beginUserTurn(emptyChatState(), '查机票', null)
    state = apply(state, 'text_delta', { agent: 'main', delta: '我正在查询。' })
    state = apply(state, 'tool_call', {
      call_id: 'f1', tool: 'check_flight', display_name: '查机票',
    })
    state = apply(state, 'artifact', {
      id: 'a1', call_id: 'f1', renderer: 'markdown', title: '航班',
      data: {}, provenance: { plugin: 'tianyi-travel' },
    })
    state = apply(state, 'text_delta', { agent: 'main', delta: '已经找到结果。' })

    const assistants = state.feed.filter((item) => item.kind === 'assistant')
    expect(assistants).toHaveLength(1)
    expect(assistants[0]?.kind === 'assistant' && assistants[0].text).toBe(
      '我正在查询。已经找到结果。',
    )
  })

  it('renders an artifact id at most once even when a duplicate event arrives', () => {
    let state = beginUserTurn(emptyChatState(), '查航班', null)
    state = apply(state, 'tool_call', {
      call_id: 'f1', tool: 'flight', display_name: '查航班',
    })
    const artifact = {
      id: 'same-card', call_id: 'f1', renderer: 'flight-list', title: '航班',
      data: { flights: [] }, provenance: { plugin: 'demo' },
    }
    state = apply(state, 'artifact', artifact)
    state = apply(state, 'tool_call', {
      call_id: 'f2', tool: 'flight', display_name: '查航班',
    })
    state = apply(state, 'artifact', { ...artifact, call_id: 'f2' })
    const cards = state.feed.filter((item) =>
      item.kind === 'artifact' || (item.kind === 'tool' && item.step.artifact),
    )
    expect(cards).toHaveLength(1)
  })
})

describe('conversation hydration', () => {
  it('restores text, raw cards, intent, and pending prompts', () => {
    const state = hydrateConversation({
      id: 'c1',
      title: '东京',
      messages: [
        { id: 1, role: 'user', text: '换成东京', turn_index: 1, seq: 0,
          intent: { kind: 'switch', switched: true, topic_title: '东京' } },
        { id: 2, role: 'tool', text: '', summary: '找到 1 个地点', turn_index: 1, seq: 1,
          tool_steps: [{
            call_id: 'p:c', parent_call_id: 'p', tool: 'poi', display_name: '景点',
            status: 'OK', summary: '找到 1 个地点',
            artifact: {
              id: 'a1', renderer: 'poi-list', title: '东京寺庙',
              data: { pois: [{ name: '浅草寺', lat: 35.7, lng: 139.8 }] },
              provenance: { plugin: 'poi-search', demo: false },
            },
          }],
        },
        { id: 3, role: 'assistant', text: '浅草寺值得去。', turn_index: 1, seq: 2 },
      ],
      topics: [{ id: 't1', title: '东京', trip_id: null }],
      pending_need_input: { question: '哪天出发？', options: ['周六'], slot: 'date' },
    })
    expect(state.sessionId).toBe('c1')
    expect(state.feed.some((item) => item.kind === 'intent')).toBe(true)
    const tool = state.feed.find((item) => item.kind === 'tool' && item.step.artifact)
    expect(tool?.kind === 'tool' && tool.step.artifact?.data.pois).toHaveLength(1)
    expect(state.feed.some((item) => item.kind === 'need_input')).toBe(true)
  })

  it('merges multiple assistant rows from the same persisted turn', () => {
    const state = hydrateConversation({
      id: 'c1',
      title: '航班',
      messages: [
        { id: 1, role: 'user', text: '查机票', turn_index: 1, seq: 0 },
        { id: 2, role: 'assistant', text: '正在查询。', turn_index: 1, seq: 1 },
        { id: 3, role: 'tool', text: '', turn_index: 1, seq: 2, tool_steps: [] },
        { id: 4, role: 'assistant', text: '已经找到。', turn_index: 1, seq: 3 },
      ],
      topics: [],
    })
    const assistants = state.feed.filter((item) => item.kind === 'assistant')
    expect(assistants).toHaveLength(1)
    expect(assistants[0]?.kind === 'assistant' && assistants[0].text).toBe(
      '正在查询。\n\n已经找到。',
    )
  })

  it('deduplicates repeated tool-step artifact ids during hydration', () => {
    const artifact = {
      id: 'same-card', renderer: 'flight-list', title: '航班',
      data: { flights: [] }, provenance: { plugin: 'demo' },
    }
    const state = hydrateConversation({
      id: 'c1',
      title: '航班',
      messages: [
        { id: 1, role: 'user', text: '查航班', turn_index: 1, seq: 0 },
        { id: 2, role: 'tool', text: '', turn_index: 1, seq: 1, tool_steps: [
          { call_id: 'c1', tool: 'flight', status: 'OK', artifact },
        ] },
        { id: 3, role: 'tool', text: '', turn_index: 1, seq: 2, tool_steps: [
          { call_id: 'c2', tool: 'flight', status: 'OK', artifact },
        ] },
      ],
      topics: [],
    })
    const cards = state.feed.filter((item) =>
      item.kind === 'artifact' || (item.kind === 'tool' && item.step.artifact),
    )
    expect(cards).toHaveLength(1)
  })
})
