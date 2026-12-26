import {
  emptyChatState,
  normalizeToolStatus,
  type Artifact,
  type ChatItem,
  type ChatState,
  type ConversationDetail,
  type NeedInputType,
  type OptionSourceGroup,
  type OptionSourceNote,
  type PausedTask,
  type ToolStep,
} from '../types/chat'

let sequence = 0
function itemId(prefix: string): string {
  sequence += 1
  return `${prefix}-${Date.now()}-${sequence}`
}

export function parseOptionSources(value: unknown): OptionSourceGroup[][] | undefined {
  if (!Array.isArray(value)) return undefined
  const options = value.map((rawOption) => {
    if (!Array.isArray(rawOption)) return []
    const groups: OptionSourceGroup[] = []
    for (const rawGroup of rawOption) {
      if (!rawGroup || typeof rawGroup !== 'object' || Array.isArray(rawGroup)) continue
      const group = rawGroup as Record<string, unknown>
      const notes: OptionSourceNote[] = []
      if (Array.isArray(group.notes)) {
        for (const rawNote of group.notes) {
          if (!rawNote || typeof rawNote !== 'object' || Array.isArray(rawNote)) continue
          const note = rawNote as Record<string, unknown>
          const title = typeof note.title === 'string' ? note.title.trim() : ''
          const author = typeof note.author === 'string' ? note.author.trim() : ''
          const url = typeof note.url === 'string' ? note.url.trim() : ''
          const excerpt = typeof note.excerpt === 'string' ? note.excerpt.trim() : ''
          const likes = typeof note.likes === 'number' && Number.isFinite(note.likes)
            ? note.likes
            : null
          if (!title && !author && !url && !excerpt) continue
          notes.push({ title, author, url, likes, excerpt })
        }
      }
      if (!notes.length) continue
      groups.push({
        city: typeof group.city === 'string' ? group.city.trim() : '',
        reason: typeof group.reason === 'string' ? group.reason.trim() : '',
        snapshotDate: typeof group.snapshot_date === 'string' ? group.snapshot_date.trim() : '',
        notes,
      })
    }
    return groups
  })
  return options.some((groups) => groups.length) ? options : undefined
}

function object(value: unknown): Record<string, unknown> {
  return value && typeof value === 'object' && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : {}
}

function needInputType(value: unknown): NeedInputType {
  return value === 'date' || value === 'date_range' || value === 'party'
    ? value
    : 'text'
}

function partyFields(data: Record<string, unknown>) {
  const travelers = typeof data.travelers === 'number' && Number.isFinite(data.travelers)
    ? Math.min(9, Math.max(1, Math.round(data.travelers)))
    : undefined
  const rawRoomType = typeof data.room_type === 'string' ? data.room_type.trim() : ''
  const roomType = rawRoomType ? rawRoomType.slice(0, 20) : undefined
  const maxTravelers = typeof data.max_travelers === 'number'
    && Number.isFinite(data.max_travelers)
    ? Math.min(9, Math.max(1, Math.round(data.max_travelers)))
    : undefined
  return { travelers, roomType, maxTravelers }
}

export function parsePausedTask(value: unknown): PausedTask | null {
  const data = object(value)
  const taskId = String(data.task_id || '')
  if (!taskId) return null
  return {
    task_id: taskId,
    origin_text: String(data.origin_text || ''),
    version: Number(data.version || 0),
    status: String(data.status || 'SUSPENDED') as PausedTask['status'],
    resume_count: Number(data.resume_count || 0),
    max_resume_count: Number(data.max_resume_count || 0),
  }
}

export function clearPausedTask(state: ChatState): ChatState {
  return state.pausedTask === null ? state : { ...state, pausedTask: null }
}

export function clearPendingConfirm(state: ChatState): ChatState {
  if (!state.feed.some((item) => item.kind === 'confirm')) return state
  return {
    ...state,
    feed: state.feed.filter((item) => item.kind !== 'confirm'),
  }
}

function lastUserIndex(feed: ChatItem[]): number {
  for (let index = feed.length - 1; index >= 0; index -= 1) {
    if (feed[index].kind === 'user') return index
  }
  return -1
}

function skipRunningToolsAfterLastUser(feed: ChatItem[]): ChatItem[] {
  const boundary = lastUserIndex(feed)
  return feed.map((item, index) =>
    item.kind === 'tool' && index > boundary && item.step.status === 'RUNNING'
      ? { ...item, step: { ...item.step, status: 'SKIPPED' } }
      : item,
  )
}

function replacePending(feed: ChatItem[], kinds: ChatItem['kind'][]): ChatItem[] {
  return feed.filter((item) => !kinds.includes(item.kind))
}

function dedupeArtifactCards(feed: ChatItem[]): ChatItem[] {
  const rendered = new Set<string>()
  const out: ChatItem[] = []
  for (const item of feed) {
    if (item.kind === 'artifact') {
      const id = item.artifact.id
      if (id && rendered.has(id)) continue
      if (id) rendered.add(id)
      out.push(item)
      continue
    }
    if (item.kind === 'tool' && item.step.artifact?.id) {
      const id = item.step.artifact.id
      if (rendered.has(id)) {
        const { artifact: _duplicate, ...step } = item.step
        out.push({ ...item, step })
      } else {
        rendered.add(id)
        out.push(item)
      }
      continue
    }
    out.push(item)
  }
  return out
}

export function beginUserTurn(state: ChatState, text: string, sessionId: string | null): ChatState {
  const createdAt = new Date().toISOString()
  const cleared = clearPendingConfirm(state)
  return {
    ...cleared,
    sessionId,
    busy: true,
    stopped: false,
    error: null,
    errorCode: null,
    feed: [
      ...cleared.feed,
      { id: itemId('user'), kind: 'user', text, createdAt },
    ],
  }
}

export function appendNotice(
  state: ChatState,
  text: string,
  tone: 'neutral' | 'error' | 'success' = 'neutral',
): ChatState {
  return {
    ...state,
    feed: [...state.feed, { id: itemId('notice'), kind: 'notice', text, tone }],
  }
}

export function reduceChatEvent(
  state: ChatState,
  event: string,
  payload: unknown,
  options: { resume?: boolean } = {},
): ChatState {
  const data = object(payload)
  let next: ChatState = { ...state }
  const append = (item: ChatItem) => {
    next = { ...next, feed: [...next.feed, item] }
  }
  switch (event) {
    case 'session': {
      next.sessionId = String(data.session_id || state.sessionId || '') || null
      const turnIndex = typeof data.turn_index === 'number' && Number.isFinite(data.turn_index)
        ? data.turn_index
        : undefined
      if (turnIndex !== undefined) {
        const feed = [...state.feed]
        for (let index = feed.length - 1; index >= 0; index -= 1) {
          const item = feed[index]
          if (item.kind === 'user') {
            feed[index] = { ...item, turnIndex }
            next = { ...next, feed }
            break
          }
        }
      }
      break
    }
    case 'intent':
      if (data.switched) {
        const title = String(data.topic_title || data.topic_id || '新话题')
        append({ id: itemId('intent'), kind: 'intent', text: `已切到：${title}` })
      }
      break
    case 'text_delta': {
      const delta = String(data.delta || '')
      if (!delta) break
      const feed = [...state.feed]
      let assistantIndex = -1
      for (let index = feed.length - 1; index >= 0; index -= 1) {
        if (feed[index].kind === 'user') break
        if (feed[index].kind === 'assistant') {
          assistantIndex = index
          break
        }
      }
      if (assistantIndex >= 0) {
        const assistant = feed[assistantIndex]
        if (assistant.kind === 'assistant') {
          feed[assistantIndex] = {
            ...assistant,
            text: assistant.text + delta,
            agent: String(data.agent || assistant.agent || 'main'),
          }
        }
      } else {
        feed.push({
          id: itemId('assistant'),
          kind: 'assistant',
          text: delta,
          agent: String(data.agent || 'main'),
          createdAt: new Date().toISOString(),
        })
      }
      next = { ...next, feed }
      break
    }
    case 'tool_call':
      append({
        id: itemId('tool'),
        kind: 'tool',
        step: {
          callId: String(data.call_id || itemId('call')),
          parentCallId: data.parent_call_id ? String(data.parent_call_id) : null,
          tool: String(data.tool || ''),
          displayName: String(data.display_name || data.tool || '工具'),
          argsPreview: String(data.args_preview || ''),
          status: 'RUNNING',
          summary: '',
          errorCode: null,
          progress: [],
        },
      })
      break
    case 'tool_result':
      next = {
        ...next,
        feed: state.feed.map((item) =>
          item.kind === 'tool' && item.step.callId === String(data.call_id)
            ? {
                ...item,
                step: {
                  ...item.step,
                  status: normalizeToolStatus(data.status),
                  summary: String(data.summary || ''),
                  durationMs:
                    typeof data.duration_ms === 'number' ? data.duration_ms : item.step.durationMs,
                  errorCode: data.error_code ? String(data.error_code) : item.step.errorCode,
                },
              }
            : item,
        ),
      }
      if (
        data.error_code === 'quota_exceeded' &&
        !next.feed.some(
          (item) =>
            item.kind === 'notice' &&
            item.text === '携程问道今日额度已用完，请明天再试。',
        )
      ) {
        next = {
          ...next,
          feed: [
            ...next.feed,
            {
              id: itemId('quota-notice'),
              kind: 'notice',
              text: '携程问道今日额度已用完，请明天再试。',
              tone: 'neutral',
            },
          ],
        }
      }
      break
    case 'progress': {
      const callId = String(data.call_id || '')
      const progress = Array.isArray(data.steps)
        ? data.steps.map((step) =>
            step && typeof step === 'object'
              ? String(
                  (step as Record<string, unknown>).desc ||
                  (step as Record<string, unknown>).name ||
                  '',
                )
              : String(step),
          ).filter(Boolean)
        : []
      next = {
        ...next,
        feed: state.feed.map((item) =>
          item.kind === 'tool' && item.step.callId === callId
            ? { ...item, step: { ...item.step, progress } }
            : item,
        ),
      }
      break
    }
    case 'artifact': {
      const artifact = data as unknown as Artifact
      const callId = String(data.call_id || '')
      const existingCardIndex = state.feed.findIndex((item) =>
        item.kind === 'artifact' && item.artifact.id === artifact.id,
      )
      if (existingCardIndex >= 0) {
        const feed = [...state.feed]
        const current = feed[existingCardIndex]
        if (current.kind === 'artifact') {
          feed[existingCardIndex] = { ...current, artifact }
          next = { ...next, feed: dedupeArtifactCards(feed) }
          break
        }
      }
      const existingStepIndex = state.feed.findIndex((item) =>
        item.kind === 'tool' && item.step.artifact?.id === artifact.id,
      )
      if (existingStepIndex >= 0) {
        const feed = [...state.feed]
        const current = feed[existingStepIndex]
        if (current.kind === 'tool') {
          feed[existingStepIndex] = {
            ...current,
            step: { ...current.step, artifact },
          }
          next = { ...next, feed: dedupeArtifactCards(feed) }
          break
        }
      }
      const existingIndex = state.feed.findIndex(
        (item) => item.kind === 'tool' && item.step.callId === callId,
      )
      if (existingIndex >= 0) {
        const feed = [...state.feed]
        const item = feed[existingIndex]
        if (item.kind === 'tool') {
          feed[existingIndex] = { ...item, step: { ...item.step, artifact } }
          next = { ...next, feed }
          break
        }
      }
      append({ id: itemId('artifact'), kind: 'artifact', artifact })
      next = { ...next, feed: dedupeArtifactCards(next.feed) }
      break
    }
    case 'need_input': {
      const optionSources = parseOptionSources(data.option_sources)
      next = {
        ...next,
        feed: [
          ...replacePending(state.feed, ['need_input', 'confirm']),
          {
            id: itemId('need-input'),
            kind: 'need_input',
            question: String(data.question || '请补充信息'),
            options: Array.isArray(data.options) ? data.options.map(String) : [],
            field: data.field ? String(data.field) : undefined,
            inputType: needInputType(data.input_type),
            min: typeof data.min === 'string' ? data.min : undefined,
            max: typeof data.max === 'string' ? data.max : undefined,
            ...partyFields(data),
            ...(optionSources ? { optionSources } : {}),
          },
        ],
      }
      break
    }
    case 'memory_applied': {
      const entries = Array.isArray(payload) ? payload : []
      const feed = [...state.feed]
      for (const entry of entries) {
        if (!entry || typeof entry !== 'object') continue
        const memoryId = String((entry as Record<string, unknown>).id || '')
        if (!memoryId) continue
        if (feed.some((item) => item.kind === 'undo' && item.memoryId === memoryId)) continue
        const rawText = (entry as Record<string, unknown>).text
        const text = typeof rawText === 'string' && rawText.trim()
          ? `已记住：${rawText.trim()}`
          : '已记住这条偏好'
        feed.push({
          id: itemId('undo'),
          kind: 'undo',
          memoryId,
          text,
        })
      }
      next = { ...next, feed }
      break
    }
    case 'confirm_required':
      next = {
        ...next,
        feed: [
          ...replacePending(state.feed, ['confirm', 'need_input']),
          {
            id: itemId('confirm'),
            kind: 'confirm',
            plugin: String(data.plugin || ''),
            tool: String(data.tool || ''),
            args: object(data.args),
            callId: String(data.call_id || ''),
          },
        ],
      }
      break
    case 'auth_required':
      append({
        id: itemId('auth'),
        kind: 'auth',
        plugin: String(data.plugin || ''),
        displayName: String(data.display_name || data.plugin || '插件'),
      })
      break
    case 'done': {
      const reason = String(data.reason || 'completed')
      let feed = state.feed
      if (reason === 'paused') {
        const boundary = lastUserIndex(feed)
        const toolBoundary = boundary >= 0 ? boundary : feed.length
        feed = feed.map((item, index) =>
          item.kind === 'tool' && index < toolBoundary && item.step.status === 'RUNNING'
            ? { ...item, step: { ...item.step, status: 'SKIPPED' } }
            : item,
        )
        const notice: ChatItem = {
          id: itemId('notice'),
          kind: 'notice',
          text: '已暂停',
          tone: 'neutral',
        }
        feed = boundary >= 0
          ? [...feed.slice(0, boundary), notice, ...feed.slice(boundary)]
          : [...feed, notice]
      } else if (
        reason === 'max_steps'
        || reason === 'deadline'
        || reason === 'interrupted'
        || reason === 'stopped'
      ) {
        if (reason === 'stopped' || reason === 'interrupted') {
          feed = skipRunningToolsAfterLastUser(feed)
        }
        feed = [
          ...feed,
          {
            id: itemId('notice'),
            kind: 'notice',
            text:
              reason === 'max_steps'
                ? '本轮已达到步骤上限，结果可能不完整。'
                : reason === 'deadline'
                  ? '本轮处理超过时间上限，已停止，结果可能不完整。'
                  : reason === 'interrupted'
                    ? '已按新需求重开'
                    : '已停止',
            tone: 'neutral',
          },
        ]
      }
      const pausedTask = options.resume
        ? null
        : 'paused_task' in data
          ? parsePausedTask(data.paused_task)
          : state.pausedTask
      next = { ...next, busy: false, feed, pausedTask }
      break
    }
    case 'interrupted':
      next = {
        ...state,
        busy: false,
        pausedTask: options.resume ? null : state.pausedTask,
        feed: [...skipRunningToolsAfterLastUser(state.feed), {
          id: itemId('interrupted'),
          kind: 'notice',
          text: '已按新需求重开',
          tone: 'neutral',
        }],
      }
      break
    case 'error': {
      const code = String(data.code || '')
      const message =
        code === 'session_store_unavailable'
          ? '会话存储暂时不可用，请稍后重试。'
          : String(data.message || '本轮对话失败')
      next = {
        ...next,
        busy: false,
        error: message,
        errorCode: code || null,
        pausedTask: options.resume ? null : next.pausedTask,
        feed: [...state.feed, { id: itemId('error'), kind: 'notice', text: message, tone: 'error' }],
      }
      break
    }
    default:
      break
  }
  return next
}

export function stopChat(
  state: ChatState,
  options: { resume?: boolean } = {},
): ChatState {
  const feed = skipRunningToolsAfterLastUser(state.feed)
  let hasStopped = false
  for (let index = state.feed.length - 1; index >= 0; index -= 1) {
    const item = state.feed[index]
    if (item.kind === 'user') break
    if (item.kind === 'notice' && item.text === '已停止') {
      hasStopped = true
      break
    }
  }
  return {
    ...state,
    busy: false,
    stopped: true,
    pausedTask: options.resume ? null : state.pausedTask,
    feed: hasStopped
      ? feed
      : [...feed, { id: itemId('stopped'), kind: 'notice', text: '已停止', tone: 'neutral' }],
  }
}

export function removeMemoryCard(state: ChatState, memoryId: string): ChatState {
  return {
    ...state,
    feed: state.feed.filter(
      (item) => !(item.kind === 'undo' && item.memoryId === memoryId),
    ),
  }
}

export function hydrateConversation(detail: ConversationDetail): ChatState {
  const feed: ChatItem[] = []
  const stepIndexes = new Map<string, number>()
  const assistantIndexes = new Map<string, number>()
  for (const message of detail.messages) {
    if (message.role === 'user') {
      feed.push({
        id: itemId('user'),
        kind: 'user',
        text: message.text,
        intent: message.intent || null,
        createdAt: message.created_at || undefined,
        turnIndex: message.turn_index,
      })
      if (message.intent?.switched && message.intent.topic_title) {
        feed.push({
          id: itemId('intent'),
          kind: 'intent',
          text: `已切到：${String(message.intent.topic_title)}`,
        })
      }
    } else if (message.role === 'assistant' && message.text.trim()) {
      const turnKey = message.turn_index != null
        ? `turn-${message.turn_index}`
        : `message-${message.id}`
      const existing = assistantIndexes.get(turnKey)
      if (existing !== undefined && feed[existing].kind === 'assistant') {
        const current = feed[existing]
        if (current.kind === 'assistant') {
          feed[existing] = {
            ...current,
            text: `${current.text}\n\n${message.text}`,
          }
        }
      } else {
        assistantIndexes.set(turnKey, feed.length)
        feed.push({
          id: itemId('assistant'),
          kind: 'assistant',
          text: message.text,
          createdAt: message.created_at || undefined,
        })
      }
    }
    for (const raw of message.tool_steps || []) {
      const step: ToolStep = {
        callId: raw.call_id,
        parentCallId: raw.parent_call_id || null,
        tool: raw.tool,
        displayName: raw.display_name || raw.tool || '工具',
        argsPreview: raw.args_preview || '',
        status: normalizeToolStatus(raw.status),
        summary: raw.summary || '',
        durationMs: typeof raw.duration_ms === 'number' ? raw.duration_ms : undefined,
        errorCode: raw.error_code || null,
        progress: [],
        artifact: raw.artifact || undefined,
      }
      const existing = stepIndexes.get(step.callId)
      if (existing !== undefined) {
        const current = feed[existing]
        if (current.kind === 'tool') {
          feed[existing] = { id: current.id, kind: 'tool', step: { ...current.step, ...step } }
        }
      } else {
        stepIndexes.set(step.callId, feed.length)
        feed.push({ id: itemId('tool'), kind: 'tool', step })
      }
      if (
        raw.error_code === 'quota_exceeded' &&
        !feed.some(
          (item) =>
            item.kind === 'notice' &&
            item.text === '携程问道今日额度已用完，请明天再试。',
        )
      ) {
        feed.push({
          id: itemId('quota-notice'),
          kind: 'notice',
          text: '携程问道今日额度已用完，请明天再试。',
          tone: 'neutral',
        })
      }
    }
  }
  if (detail.pending_need_input) {
    const pendingRaw = detail.pending_need_input as Record<string, unknown>
    const optionSources = parseOptionSources(pendingRaw.option_sources)
    feed.push({
      id: itemId('need-input'),
      kind: 'need_input',
      question: detail.pending_need_input.question || '请补充信息',
      options: detail.pending_need_input.options || [],
      field: detail.pending_need_input.slot,
      inputType: needInputType(detail.pending_need_input.input_type),
      min: detail.pending_need_input.min,
      max: detail.pending_need_input.max,
      ...partyFields(pendingRaw),
      ...(optionSources ? { optionSources } : {}),
    })
  }
  if (detail.pending_confirm) {
    feed.push({
      id: itemId('confirm'),
      kind: 'confirm',
      plugin: detail.pending_confirm.plugin,
      tool: detail.pending_confirm.tool,
      args: detail.pending_confirm.args || {},
      callId: detail.pending_confirm.call_id,
    })
  }
  return {
    ...emptyChatState(),
    sessionId: detail.id,
    feed: dedupeArtifactCards(feed),
    pausedTask: parsePausedTask(detail.paused_task),
  }
}
