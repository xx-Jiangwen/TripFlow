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

  it('stores the server turn index on the optimistic user message', () => {
    let state = beginUserTurn(emptyChatState(), '第一问', null)
    state = apply(state, 'session', { session_id: 'c1', turn_index: 3 })
    const user = state.feed.find((item) => item.kind === 'user')
    expect(user?.kind === 'user' && user.turnIndex).toBe(3)
    state = beginUserTurn(state, '第二问', 'c1')
    state = apply(state, 'session', { session_id: 'c1', turn_index: 4 })
    const users = state.feed.filter((item) => item.kind === 'user')
    expect(users.map((item) => (item.kind === 'user' ? item.turnIndex : null))).toEqual([3, 4])
  })

  it('drops a stale confirm card as soon as a non-confirm user turn begins', () => {
    let state = beginUserTurn(emptyChatState(), '先保存', 'c1')
    state = apply(state, 'confirm_required', {
      call_id: 'confirm-old',
      plugin: 'trip-workspace',
      tool: 'save_itinerary',
      args: { artifact_id: 'itinerary-1' },
    })
    state = apply(state, 'done', { reason: 'confirm' })
    expect(state.feed.some((item) => item.kind === 'confirm')).toBe(true)

    state = beginUserTurn(state, '先查另一个方案', 'c1')

    expect(state.feed.some((item) => item.kind === 'confirm')).toBe(false)
    expect(state.feed[state.feed.length - 1]).toMatchObject({
      kind: 'user',
      text: '先查另一个方案',
    })
    expect(state.busy).toBe(true)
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
  })

  it('labels an interruption as a restart under the new request', () => {
    let state = beginUserTurn(emptyChatState(), '先看成都', 'c1')
    state = apply(state, 'done', { reason: 'interrupted' })
    expect(state.busy).toBe(false)
    expect(state.feed.some(
      (item) => item.kind === 'notice' && item.text === '已按新需求重开',
    )).toBe(true)
    expect(state.feed.some(
      (item) => item.kind === 'notice' && item.text === '已停止',
    )).toBe(false)
  })

  it('labels a paused turn without calling it stopped or restarted', () => {
    let state = beginUserTurn(emptyChatState(), '先看成都', 'c1')
    state = apply(state, 'done', { reason: 'paused' })

    expect(state.feed.some(
      (item) => item.kind === 'notice' && item.text === '已暂停',
    )).toBe(true)
    expect(state.feed.some(
      (item) => item.kind === 'notice' && item.text === '已停止',
    )).toBe(false)
    expect(state.feed.some(
      (item) => item.kind === 'notice' && item.text === '已按新需求重开',
    )).toBe(false)
  })

  it('places the paused notice before the inserted bubble and skips only earlier running tools', () => {
    let state = beginUserTurn(emptyChatState(), '原任务', 'c1')
    state = apply(state, 'tool_call', {
      call_id: 'old-open', tool: 'slow', display_name: '慢工具',
    })
    state = apply(state, 'tool_call', {
      call_id: 'old-done', tool: 'done', display_name: '已完成工具',
    })
    state = apply(state, 'tool_result', {
      call_id: 'old-done', status: 'OK', summary: '完成',
    })
    state = beginUserTurn(state, '插入的问题', 'c1')
    state = apply(state, 'tool_call', {
      call_id: 'new-open', tool: 'new', display_name: '新工具',
    })
    state = apply(state, 'done', { reason: 'paused' })

    const insertedIndex = state.feed.findIndex(
      (item) => item.kind === 'user' && item.text === '插入的问题',
    )
    const noticeIndex = state.feed.findIndex(
      (item) => item.kind === 'notice' && item.text === '已暂停',
    )
    expect(noticeIndex).toBe(insertedIndex - 1)
    const status = (callId: string) => {
      const item = state.feed.find(
        (entry) => entry.kind === 'tool' && entry.step.callId === callId,
      )
      return item?.kind === 'tool' ? item.step.status : null
    }
    expect(status('old-open')).toBe('SKIPPED')
    expect(status('old-done')).toBe('OK')
    expect(status('new-open')).toBe('RUNNING')
  })

  it('appends the paused notice and skips running tools when there is no user item', () => {
    let state = emptyChatState()
    state = apply(state, 'tool_call', {
      call_id: 'open', tool: 'slow', display_name: '慢工具',
    })
    state = apply(state, 'done', { reason: 'paused' })
    expect(state.feed[state.feed.length - 1]).toMatchObject({
      kind: 'notice', text: '已暂停',
    })
    expect(state.feed[0]).toMatchObject({
      kind: 'tool', step: { status: 'SKIPPED' },
    })
  })

  it('skips only the ended turn tools for stopped, interrupted and stopChat', () => {
    const setup = () => {
      let state = beginUserTurn(emptyChatState(), '第一轮', 'c1')
      state = apply(state, 'tool_call', {
        call_id: 'older-open', tool: 'older', display_name: '旧工具',
      })
      state = beginUserTurn(state, '第二轮', 'c1')
      state = apply(state, 'tool_call', {
        call_id: 'current-open', tool: 'current', display_name: '当前工具',
      })
      return state
    }
    const status = (state: ChatState, callId: string) => {
      const item = state.feed.find(
        (entry) => entry.kind === 'tool' && entry.step.callId === callId,
      )
      return item?.kind === 'tool' ? item.step.status : null
    }

    let stopped = apply(setup(), 'done', { reason: 'stopped' })
    expect(status(stopped, 'older-open')).toBe('RUNNING')
    expect(status(stopped, 'current-open')).toBe('SKIPPED')
    expect(stopped.feed[stopped.feed.length - 1]).toMatchObject({
      kind: 'notice', text: '已停止',
    })

    let interrupted = apply(setup(), 'done', { reason: 'interrupted' })
    expect(status(interrupted, 'older-open')).toBe('RUNNING')
    expect(status(interrupted, 'current-open')).toBe('SKIPPED')
    expect(interrupted.feed[interrupted.feed.length - 1]).toMatchObject({
      kind: 'notice', text: '已按新需求重开',
    })

    let clientStopped = stopChat(setup())
    expect(status(clientStopped, 'older-open')).toBe('RUNNING')
    expect(status(clientStopped, 'current-open')).toBe('SKIPPED')
    expect(clientStopped.feed[clientStopped.feed.length - 1]).toMatchObject({
      kind: 'notice', text: '已停止',
    })

    const clientInterrupted = reduceChatEvent(setup(), 'interrupted', {})
    expect(status(clientInterrupted, 'older-open')).toBe('RUNNING')
    expect(status(clientInterrupted, 'current-open')).toBe('SKIPPED')
    expect(clientInterrupted.feed[clientInterrupted.feed.length - 1]).toMatchObject({
      kind: 'notice', text: '已按新需求重开',
    })
  })

  it('sets pausedTask from paused_task and clears it only when a resume ends', () => {
    const task = {
      task_id: 'task-1',
      origin_text: '成都三天',
      version: 3,
      status: 'SUSPENDED' as const,
      resume_count: 1,
      max_resume_count: 3,
    }
    let state = beginUserTurn(emptyChatState(), '插一句', 'c1')
    state = apply(state, 'done', { reason: 'completed', paused_task: task })
    expect(state.pausedTask).toEqual(task)

    state = beginUserTurn(state, '普通追问', 'c1')
    state = apply(state, 'done', { reason: 'completed' })
    expect(state.pausedTask).toEqual(task)

    state = beginUserTurn(state, '继续已暂停的任务：成都三天', 'c1')
    state = reduceChatEvent(state, 'done', { reason: 'completed' }, { resume: true })
    expect(state.pausedTask).toBeNull()

    state = { ...state, pausedTask: task }
    state = beginUserTurn(state, '继续后停止', 'c1')
    state = reduceChatEvent(state, 'done', { reason: 'stopped' }, { resume: true })
    expect(state.pausedTask).toBeNull()

    state = { ...state, pausedTask: task }
    state = reduceChatEvent(state, 'done', { reason: 'deadline' }, { resume: true })
    expect(state.pausedTask).toBeNull()

    state = { ...state, pausedTask: task }
    state = reduceChatEvent(state, 'error', { message: 'failed' }, { resume: true })
    expect(state.pausedTask).toBeNull()

    state = { ...state, pausedTask: task }
    state = stopChat(state, { resume: true })
    expect(state.pausedTask).toBeNull()
  })

  it('shows one stopped notice for each stopped turn', () => {
    let state = beginUserTurn(emptyChatState(), '第一次', 'c1')
    state = stopChat(state)
    expect(state.feed[state.feed.length - 1]).toMatchObject({
      kind: 'notice', text: '已停止',
    })

    state = beginUserTurn(state, '第二次', 'c1')
    state = stopChat(state)
    expect(state.feed[state.feed.length - 1]).toMatchObject({
      kind: 'notice', text: '已停止',
    })

    state = beginUserTurn(state, '第三次', 'c1')
    state = apply(state, 'done', { reason: 'stopped' })
    const noticesAfterDone = state.feed.filter(
      (item) => item.kind === 'notice' && item.text === '已停止',
    ).length
    state = stopChat(state)
    expect(
      state.feed.filter((item) => item.kind === 'notice' && item.text === '已停止'),
    ).toHaveLength(noticesAfterDone)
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

  it('replaces an artifact in place when an update arrives with the same id', () => {
    let state = beginUserTurn(emptyChatState(), '路线', 'c1')
    state = apply(state, 'tool_call', {
      call_id: 'r1', tool: 'compare_routes', display_name: '路线比较',
    })
    state = apply(state, 'artifact', {
      id: 'card-route', call_id: 'r1', renderer: 'route-compare', title: '路线参考价',
      data: { request: { travelers: 1, rooms: 1, room_type: '大床房' }, routes: [] },
      provenance: { plugin: 'route_planner' },
    })
    const feedLength = state.feed.length
    state = apply(state, 'artifact', {
      id: 'card-route', renderer: 'route-compare', title: '路线参考价',
      data: { request: { travelers: 2, rooms: 1, room_type: '双床房' }, routes: [{ total_cny: 750 }] },
      provenance: { plugin: 'route_planner' },
    })

    expect(state.feed).toHaveLength(feedLength)
    const cards = state.feed.filter((item) =>
      item.kind === 'artifact' || (item.kind === 'tool' && item.step.artifact),
    )
    expect(cards).toHaveLength(1)
    const tool = state.feed.find((item) => item.kind === 'tool' && item.step.callId === 'r1')
    expect(tool?.kind === 'tool' && tool.step.artifact?.data.request)
      .toEqual({ travelers: 2, rooms: 1, room_type: '双床房' })

    let standalone = apply(emptyChatState(), 'artifact', {
      id: 'standalone-card', renderer: 'route-compare', title: '路线参考价',
      data: { request: { travelers: 1 } }, provenance: { plugin: 'route_planner' },
    })
    standalone = apply(standalone, 'artifact', {
      id: 'standalone-card', renderer: 'route-compare', title: '路线参考价',
      data: { request: { travelers: 4 } }, provenance: { plugin: 'route_planner' },
    })
    expect(standalone.feed).toHaveLength(1)
    const card = standalone.feed[0]
    expect(card?.kind === 'artifact' && card.artifact.data.request)
      .toEqual({ travelers: 4 })
  })
})

describe('conversation hydration', () => {
  it('restores a suspended task from conversation detail', () => {
    const pausedTask = {
      task_id: 'task-9',
      origin_text: '杭州行程',
      version: 2,
      status: 'SUSPENDED' as const,
      resume_count: 0,
      max_resume_count: 3,
    }
    const state = hydrateConversation({
      id: 'c1',
      title: '杭州',
      messages: [],
      topics: [],
      paused_task: pausedTask,
    })
    expect(state.pausedTask).toEqual(pausedTask)
  })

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
    const user = state.feed.find((item) => item.kind === 'user')
    expect(user?.kind === 'user' && user.turnIndex).toBe(1)
    expect(state.feed.some((item) => item.kind === 'intent')).toBe(true)
    const tool = state.feed.find((item) => item.kind === 'tool' && item.step.artifact)
    expect(tool?.kind === 'tool' && tool.step.artifact?.data.pois).toHaveLength(1)
    expect(state.feed.some((item) => item.kind === 'need_input')).toBe(true)
  })

  it('restores typed pending questions with their date bounds and defaults legacy questions to text', () => {
    const restored = hydrateConversation({
      id: 'c-date',
      title: '日期',
      messages: [],
      topics: [],
      pending_need_input: {
        question: '哪天出发、哪天返程？',
        options: [],
        slot: 'route_date_range',
        input_type: 'date_range',
        min: '2026-12-21',
        max: '2027-12-21',
      },
    })
    expect(restored.feed.find((item) => item.kind === 'need_input')).toMatchObject({
      inputType: 'date_range',
      min: '2026-12-21',
      max: '2027-12-21',
    })

    const legacy = hydrateConversation({
      id: 'c-legacy',
      title: '旧问题',
      messages: [],
      topics: [],
      pending_need_input: {
        question: '想怎么玩？',
        options: ['经典景点'],
        slot: 'route_preferences',
      },
    })
    expect(legacy.feed.find((item) => item.kind === 'need_input')).toMatchObject({
      inputType: 'text',
    })

    const streamed = reduceChatEvent(emptyChatState(), 'need_input', {
      question: '哪天出发？',
      options: [],
      field: 'route_start_date',
      input_type: 'date',
      min: '2026-12-21',
      max: '2027-12-21',
    })
    expect(streamed.feed[0]).toMatchObject({
      kind: 'need_input',
      inputType: 'date',
      min: '2026-12-21',
      max: '2027-12-21',
    })

    const party = hydrateConversation({
      id: 'c-party',
      title: '人数房型',
      messages: [],
      topics: [],
      pending_need_input: {
        question: '确认同行人数和房型',
        options: [],
        slot: 'route_party',
        input_type: 'party',
        travelers: 2,
        room_type: '双床房',
        max_travelers: 9,
      },
    })
    expect(party.feed.find((item) => item.kind === 'need_input')).toMatchObject({
      inputType: 'party',
      field: 'route_party',
      travelers: 2,
      roomType: '双床房',
      maxTravelers: 9,
    })

    const streamedParty = reduceChatEvent(emptyChatState(), 'need_input', {
      question: '确认同行人数和房型',
      options: [],
      field: 'route_party',
      input_type: 'party',
      travelers: 3,
      room_type: '大床房',
      max_travelers: 9,
    })
    expect(streamedParty.feed[0]).toMatchObject({
      kind: 'need_input',
      inputType: 'party',
      field: 'route_party',
      travelers: 3,
      roomType: '大床房',
      maxTravelers: 9,
    })

    const sourced = reduceChatEvent(emptyChatState(), 'need_input', {
      question: '每个城市各玩几天？',
      options: ['北京 5 天 · 上海 1 天 · 广州 3 天｜依据'],
      field: 'route_days_per_city',
      input_type: 'text',
      option_sources: [[{
        city: '北京',
        reason: '慢逛五天',
        snapshot_date: '2026-12-01',
        notes: [{
          title: '北京笔记',
          author: '作者甲',
          url: 'https://example.test/bj',
          likes: 12,
          excerpt: '摘要',
        }],
      }]],
    })
    expect(sourced.feed[0]).toMatchObject({
      kind: 'need_input',
      optionSources: [[{
        city: '北京',
        reason: '慢逛五天',
        snapshotDate: '2026-12-01',
        notes: [{
          title: '北京笔记',
          author: '作者甲',
          url: 'https://example.test/bj',
          likes: 12,
          excerpt: '摘要',
        }],
      }]],
    })

    const customParty = reduceChatEvent(emptyChatState(), 'need_input', {
      question: '确认同行人数和房型',
      options: [],
      field: 'route_party',
      input_type: 'party',
      travelers: 2,
      room_type: '亲子房',
      max_travelers: 9,
    })
    expect(customParty.feed[0]).toMatchObject({
      kind: 'need_input',
      inputType: 'party',
      field: 'route_party',
      travelers: 2,
      roomType: '亲子房',
      maxTravelers: 9,
    })

    const hydratedSourced = hydrateConversation({
      id: 'c-sources',
      title: '天数依据',
      messages: [],
      topics: [],
      pending_need_input: {
        question: '每个城市各玩几天？',
        options: ['北京 5 天 · 上海 1 天 · 广州 3 天｜依据'],
        slot: 'route_days_per_city',
        input_type: 'text',
        option_sources: [[{
          city: '北京',
          reason: '慢逛五天',
          snapshot_date: '2026-12-01',
          notes: [{ title: '北京笔记', author: '作者甲', url: '', likes: 3, excerpt: '' }],
        }]],
      },
    })
    expect(hydratedSourced.feed.find((item) => item.kind === 'need_input')).toMatchObject({
      kind: 'need_input',
      optionSources: [[{
        city: '北京',
        reason: '慢逛五天',
        snapshotDate: '2026-12-01',
        notes: [{ title: '北京笔记', author: '作者甲', url: '', likes: 3, excerpt: '' }],
      }]],
    })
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
