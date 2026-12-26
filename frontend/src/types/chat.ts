export type ToolStatus =
  | 'RUNNING'
  | 'OK'
  | 'EMPTY'
  | 'ERROR'
  | 'TIMEOUT'
  | 'SKIPPED'
  | 'NEEDS_AUTH'
  | 'DENIED'

export interface Provenance {
  plugin?: string
  tool?: string
  demo?: boolean
  fallback?: boolean
  source_url?: string
  dataClass?: string
  cached?: boolean
  cached_at?: string
  fetched_at?: string
  stage?: string
  itinerary_artifact_id?: string
  hotel_artifact_id?: string
  route_artifact_id?: string
  route_index?: number
  stays?: unknown
  anchors?: Record<string, string>
}

export interface Artifact {
  id: string
  renderer: string
  title: string
  data: Record<string, unknown>
  provenance: Provenance
  call_id?: string
  turn_index?: number
}

export interface RouteSelection {
  artifact_id: string
  route_index: number
  order: string[]
  pending?: boolean
}

export interface OptionSourceNote {
  title: string
  author: string
  url: string
  likes: number | null
  excerpt: string
}

export interface OptionSourceGroup {
  city: string
  reason: string
  snapshotDate: string
  notes: OptionSourceNote[]
}

export interface PausedTask {
  task_id: string
  origin_text: string
  version: number
  status: 'SUSPENDED' | 'RESUMING' | 'COMPLETED' | 'FAILED' | 'CANCELED'
  resume_count: number
  max_resume_count: number
}

export interface ToolStep {
  callId: string
  parentCallId: string | null
  tool: string
  displayName: string
  argsPreview: string
  status: ToolStatus
  summary: string
  durationMs?: number
  errorCode?: string | null
  progress: string[]
  artifact?: Artifact
}

export interface IntentTrace {
  kind?: string
  topic_id?: string
  topic_title?: string
  switched?: boolean
  rewritten?: string
  [key: string]: unknown
}

export type NeedInputType = 'text' | 'date' | 'date_range' | 'party'

export type ChatItem =
  | { id: string; kind: 'user'; text: string; intent?: IntentTrace | null; createdAt?: string; turnIndex?: number }
  | { id: string; kind: 'assistant'; text: string; agent?: string; createdAt?: string }
  | { id: string; kind: 'intent'; text: string }
  | { id: string; kind: 'tool'; step: ToolStep }
  | { id: string; kind: 'artifact'; artifact: Artifact }
  | { id: string; kind: 'notice'; text: string; tone: 'neutral' | 'error' | 'success' }
  | {
      id: string
      kind: 'need_input'
      question: string
      options: string[]
      field?: string
      inputType: NeedInputType
      min?: string
      max?: string
      travelers?: number
      roomType?: string
      maxTravelers?: number
      optionSources?: OptionSourceGroup[][]
    }
  | {
      id: string
      kind: 'confirm'
      plugin: string
      tool: string
      args: Record<string, unknown>
      callId: string
    }
  | { id: string; kind: 'auth'; plugin: string; displayName: string }
  | { id: string; kind: 'undo'; memoryId: string; text?: string }

export interface ChatState {
  sessionId: string | null
  busy: boolean
  stopped: boolean
  feed: ChatItem[]
  error: string | null
  errorCode: string | null
  pausedTask: PausedTask | null
}

export interface ConversationSummary {
  id: string
  title: string
  updated_at: string
  topic_count: number
  has_pending: boolean
}

export interface ConversationTopic {
  id: string
  title: string
  trip_id: string | null
  status?: string
}

export interface ConversationDetail {
  id: string
  title: string
  created_at?: string
  updated_at?: string
  messages: Array<{
    id: string | number
    role: string
    text: string
    summary?: string | null
    tool_steps?: Array<{
      call_id: string
      parent_call_id?: string | null
      tool: string
      display_name?: string
      args_preview?: string
      status: string
      summary?: string
      duration_ms?: number | null
      error_code?: string | null
      artifact?: Artifact | null
    }>
    intent?: IntentTrace | null
    turn_index?: number
    seq?: number
    created_at?: string | null
  }>
  topics: ConversationTopic[]
  pending_need_input?: {
    question?: string
    options?: string[]
    slot?: string
    input_type?: string
    min?: string
    max?: string
    travelers?: number
    room_type?: string
    max_travelers?: number
    option_sources?: unknown
  } | null
  pending_confirm?: {
    plugin: string
    tool: string
    args?: Record<string, unknown>
    call_id: string
  } | null
  locks?: Array<{
    artifact_id: string
    item_index: number
  }>
  paused_task?: PausedTask | null
}

export function emptyChatState(): ChatState {
  return {
    sessionId: null,
    busy: false,
    stopped: false,
    feed: [],
    error: null,
    errorCode: null,
    pausedTask: null,
  }
}

export function normalizeToolStatus(raw: unknown): ToolStatus {
  const value = String(raw || 'ERROR').toUpperCase()
  return (
    ['RUNNING', 'OK', 'EMPTY', 'ERROR', 'TIMEOUT', 'SKIPPED', 'NEEDS_AUTH', 'DENIED'].includes(value)
      ? value
      : 'ERROR'
  ) as ToolStatus
}

export function cardKindForRenderer(renderer: string): 'markdown' | 'flight' | 'hotel' | 'poi' | 'itinerary' | 'route' {
  if (renderer === 'flight-list') return 'flight'
  if (renderer === 'hotel-list') return 'hotel'
  if (renderer === 'poi-list') return 'poi'
  if (renderer === 'itinerary') return 'itinerary'
  if (renderer === 'route-compare') return 'route'
  return 'markdown'
}
