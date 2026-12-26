<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { ApiError, apiFetch, apiRequest } from './api/client'
import { parseSSEData, readSSE } from './api/sse'
import ConfirmDock from './components/chat/ConfirmDock.vue'
import MessageList from './components/chat/MessageList.vue'
import PausedTaskCard from './components/chat/PausedTaskCard.vue'
import PartyConfirmModal from './components/chat/PartyConfirmModal.vue'
import QuestionDock from './components/chat/QuestionDock.vue'
import ArtifactPanel from './components/panels/ArtifactPanel.vue'
import MapPanel from './components/panels/MapPanel.vue'
import OptionSourcePanel from './components/panels/OptionSourcePanel.vue'
import PluginPanel from './components/panels/PluginPanel.vue'
import PreferencesPanel from './components/panels/PreferencesPanel.vue'
import TripDetailPanel from './components/panels/TripDetailPanel.vue'
import TripsPanel from './components/panels/TripsPanel.vue'
import AuthScreen from './components/shell/AuthScreen.vue'
import Composer from './components/shell/Composer.vue'
import HomeView from './components/shell/HomeView.vue'
import PopMenu from './components/shell/PopMenu.vue'
import Sidebar from './components/shell/Sidebar.vue'
import Toast from './components/shell/Toast.vue'
import TopBar from './components/shell/TopBar.vue'
import {
  appendNotice,
  beginUserTurn,
  clearPendingConfirm,
  clearPausedTask,
  hydrateConversation,
  parsePausedTask,
  reduceChatEvent,
  removeMemoryCard,
  stopChat,
} from './stores/chat'
import {
  ChatRunRegistry,
  discardPausedTask,
  pauseAndInsertQueued,
  resumeRequest,
  resultForDoneReason,
  shouldPauseQueue,
  syncChatBusy,
  type RunEntry,
  type RunKind,
  type RunResult,
} from './stores/chatRuns'
import {
  addToQueue,
  conflictRetryDelay,
  editQueueItem,
  putFirst,
  removeFromQueue,
  takeFirst,
  type QueuedMessage,
} from './stores/queue'
import {
  emptyChatState,
  type Artifact,
  type ChatItem,
  type ConversationDetail,
  type ConversationSummary,
  type RouteSelection,
} from './types/chat'
import { artifactMapPoints } from './utils/map'
import { conversationFlights, conversationHotels } from './utils/mapRoute'
import { buildNeedInputAnswer } from './utils/needInputAnswer'
import { deriveRouteSelection } from './utils/routeSelection'

type View = 'home' | 'conversation' | 'preferences' | 'trips'
type DetailTab = 'itinerary' | 'map' | 'flights' | 'hotels'
interface User { user_id: string; email: string }
interface PluginChoice {
  id: string
  name: string
  enabled: boolean
  connected: boolean
  requires_auth: boolean
  source: 'builtin' | 'user'
}
interface StreamOptions {
  localUser?: string
  lock?: { artifact_id: string; item_index: number }
  kind?: RunKind
  onRequestSettled?: () => void
}

const initialTheme = (): 'light' | 'dark' => {
  try {
    const saved = localStorage.getItem('tripflow.theme')
    if (saved === 'light' || saved === 'dark') return saved
  } catch {
    // Storage may be disabled; following the system remains the safe default.
  }
  return window.matchMedia?.('(prefers-color-scheme: dark)').matches ? 'dark' : 'light'
}

const theme = ref<'light' | 'dark'>(initialTheme())
document.documentElement.dataset.theme = theme.value
watch(theme, (value) => {
  document.documentElement.dataset.theme = value
  try {
    localStorage.setItem('tripflow.theme', value)
  } catch {
    // Theme still applies for this page even when persistence is unavailable.
  }
})

const authReady = ref(false), authenticated = ref(false), user = ref<User | null>(null)
const view = ref<View>('home')
const currentId = ref<string | null>(null)
const conversationTitle = ref('新建任务')
const conversationLoading = ref(false)
const rollingBack = ref(false)
const conversations = ref<ConversationSummary[]>([])
const conversationsLoading = ref(false)
const searchQuery = ref('')
const draft = ref('')
const queuedMessages = ref<QueuedMessage[]>([])
const chatState = ref(emptyChatState())
const discarding = ref(false)
const runs = new ChatRunRegistry((busy) => {
  chatState.value = syncChatBusy(chatState.value, busy)
})
const locked = ref<Record<string, number>>({})
const plugins = ref<PluginChoice[]>([])
const pluginOpen = ref(false), pluginFocus = ref<string | null>(null)
const moreOpen = ref(false)
const initialSidebarCollapsed = (): boolean => {
  try {
    const saved = localStorage.getItem('tripflow.sidebar-collapsed')
    if (saved === '1') return true
    if (saved === '0') return false
  } catch {
    // Fall through to the viewport default.
  }
  return window.innerWidth <= 860
}
const sidebarCollapsed = ref(initialSidebarCollapsed())
const detailArtifact = ref<Artifact | null>(null)
const routePending = ref<RouteSelection | null>(null)
const detailExpanded = ref(false)
const mapArtifact = ref<Artifact | null>(null)
const detailTab = ref<DetailTab>('itinerary')
const detailPanelKey = ref(0)
const toast = ref('')
const toastTone = ref<'neutral' | 'error'>('neutral')
let interruptRestart = false
let queuePaused = false
let drainingQueue = false
let searchTimer: ReturnType<typeof setTimeout> | null = null
let toastTimer: ReturnType<typeof setTimeout> | null = null

watch(sidebarCollapsed, (value) => {
  try {
    localStorage.setItem('tripflow.sidebar-collapsed', value ? '1' : '0')
  } catch {
    // The current session still keeps the chosen state.
  }
})

watch(
  [detailArtifact, mapArtifact],
  ([artifact, map]) => {
    if (!artifact || map) detailExpanded.value = false
  },
  { immediate: true },
)

const title = computed(() => {
  if (view.value === 'preferences') return '我的偏好'
  if (view.value === 'trips') return '我的行程'
  if (view.value === 'home') return '新建任务'
  return conversationTitle.value
})
const mapPoints = computed(() => (mapArtifact.value ? artifactMapPoints(mapArtifact.value) : []))
const mapTitle = computed(() => mapArtifact.value?.title || '地图')
const tripHotels = computed(() => conversationHotels(chatState.value.feed))
const tripFlights = computed(() => conversationFlights(chatState.value.feed))
const pendingQuestion = computed(() => (
  [...chatState.value.feed].reverse().find(
    (item): item is Extract<ChatItem, { kind: 'need_input' }> => item.kind === 'need_input',
  ) || null
))
const partyQuestion = computed(() => {
  const question = pendingQuestion.value
  if (!question) return null
  return question.inputType === 'party' || question.field === 'route_party'
    ? question
    : null
})
const optionSourceQuestion = computed(() => {
  const question = pendingQuestion.value
  if (!question || question.inputType === 'party') return null
  return question.optionSources?.length ? question : null
})
const hiddenOptionSourceQuestionId = ref<string | null>(null)
const optionSourceVisible = computed(() => (
  Boolean(optionSourceQuestion.value)
  && hiddenOptionSourceQuestionId.value !== optionSourceQuestion.value?.id
))
const sourceOptionIndex = ref<number | null>(0)
const pendingConfirm = computed(() => (
  [...chatState.value.feed].reverse().find(
    (item): item is Extract<ChatItem, { kind: 'confirm' }> => item.kind === 'confirm',
  ) || null
))
const pendingConfirmPresent = computed(() => Boolean(pendingConfirm.value))
const artifactActionsBusy = computed(() => (
  chatState.value.busy || pendingConfirmPresent.value
))
const savePendingArtifactId = ref<string | null>(null)

watch(
  () => optionSourceQuestion.value?.id ?? null,
  () => {
    sourceOptionIndex.value = 0
    hiddenOptionSourceQuestionId.value = null
    if (optionSourceQuestion.value) detailExpanded.value = false
  },
)

function hideOptionSources() {
  const questionId = optionSourceQuestion.value?.id
  if (!questionId) return
  hiddenOptionSourceQuestionId.value = questionId
  detailExpanded.value = false
}

function showOptionSources() {
  if (!optionSourceQuestion.value) return
  hiddenOptionSourceQuestionId.value = null
  detailExpanded.value = false
}

function latestArtifact(state = chatState.value): Artifact | null {
  let hotelFallback: Artifact | null = null
  for (let index = state.feed.length - 1; index >= 0; index -= 1) {
    const item = state.feed[index]
    const artifact = item.kind === 'artifact'
      ? item.artifact
      : item.kind === 'tool' ? item.step.artifact : null
    if (!artifact) continue
    if (
      artifact.renderer === 'hotel-list'
      && artifact.provenance?.stage !== 'hotel_options'
    ) {
      hotelFallback ??= artifact
      continue
    }
    return artifact
  }
  return hotelFallback
}
const previewArtifact = computed(() => latestArtifact(chatState.value))
const detailRouteSelection = computed<RouteSelection | null>(() => {
  const artifact = detailArtifact.value
  if (!artifact || artifact.renderer !== 'route-compare') return null
  if (routePending.value?.artifact_id === artifact.id) return routePending.value
  return deriveRouteSelection(chatState.value.feed, artifact)
})

function reopenPreview() {
  const artifact = latestArtifact(chatState.value)
  detailArtifact.value = artifact
  if (artifact?.renderer === 'itinerary') detailTab.value = 'itinerary'
}

function closeDetailPanel() {
  detailExpanded.value = false
  detailArtifact.value = null
}

function showToast(message: string, tone: 'neutral' | 'error' = 'neutral') {
  toast.value = message
  toastTone.value = tone
  if (toastTimer) clearTimeout(toastTimer)
  toastTimer = setTimeout(() => (toast.value = ''), 2400)
}

async function loadAuth() {
  try {
    user.value = await apiRequest<User>('/api/auth/me')
    authenticated.value = true
    await Promise.all([loadConversations(), loadPlugins()])
  } catch {
    authenticated.value = false
  } finally {
    authReady.value = true
  }
}

async function loadConversations() {
  if (!authenticated.value) return
  conversationsLoading.value = true
  try {
    const query = searchQuery.value.trim()
    const data = await apiRequest<{ conversations: ConversationSummary[] }>(
      `/api/agent/conversations${query ? `?q=${encodeURIComponent(query)}` : ''}`,
    )
    conversations.value = data.conversations
  } catch (exc) {
    if (!(exc instanceof ApiError && exc.status === 401)) {
      showToast(exc instanceof Error ? exc.message : '对话列表加载失败', 'error')
    }
  } finally {
    conversationsLoading.value = false
  }
}

async function loadPlugins() {
  try {
    const data = await apiRequest<{ plugins: PluginChoice[] }>('/api/plugins')
    plugins.value = data.plugins
  } catch {
    plugins.value = []
  }
}

function handleAuthenticated(value: User) {
  user.value = value
  authenticated.value = true
  searchQuery.value = ''
  view.value = 'home'
  currentId.value = null
  conversationTitle.value = '新建任务'
  chatState.value = emptyChatState()
  queuedMessages.value = []
  queuePaused = false
  detailArtifact.value = null
  Promise.all([loadConversations(), loadPlugins()])
}

function handleUnauthorized() {
  runs.abortAll('dispose')
  authenticated.value = false
  user.value = null
  pluginOpen.value = false
  detailArtifact.value = null
  mapArtifact.value = null
}

async function logout() {
  runs.abortAll('dispose')
  try {
    await apiRequest('/api/auth/logout', { method: 'POST' })
  } catch {
    // Session may already be expired; the local screen still returns to login.
  }
  authenticated.value = false
  user.value = null
  draft.value = draft.value
  currentId.value = null
  chatState.value = emptyChatState()
  queuedMessages.value = []
  queuePaused = false
  detailArtifact.value = null
}

function newTask() {
  runs.abortAll('dispose')
  view.value = 'home'
  currentId.value = null
  conversationTitle.value = '新建任务'
  chatState.value = emptyChatState()
  queuedMessages.value = []
  queuePaused = false
  interruptRestart = false
  locked.value = {}
  detailArtifact.value = null
  mapArtifact.value = null
}

async function openConversation(id: string) {
  runs.abortAll('dispose')
  queuedMessages.value = []
  queuePaused = false
  interruptRestart = false
  conversationLoading.value = true
  view.value = 'conversation'
  currentId.value = id
  detailArtifact.value = null
  mapArtifact.value = null
  try {
    const detail = await apiRequest<ConversationDetail>(`/api/agent/conversations/${encodeURIComponent(id)}`)
    conversationTitle.value = detail.topics?.[0]?.title || detail.title || '对话'
    chatState.value = hydrateConversation(detail)
    locked.value = Object.fromEntries(
      (detail.locks || []).map((lock) => [lock.artifact_id, lock.item_index]),
    )
    detailArtifact.value = latestArtifact(chatState.value)
    detailTab.value = 'itinerary'
    draft.value = ''
  } catch (exc) {
    if (exc instanceof ApiError && exc.status === 404) {
      newTask()
      showToast('这个对话已不存在', 'error')
    } else {
      showToast(exc instanceof Error ? exc.message : '对话读取失败', 'error')
    }
  } finally {
    conversationLoading.value = false
  }
}

function search(value: string) {
  searchQuery.value = value
  if (searchTimer) clearTimeout(searchTimer)
  searchTimer = setTimeout(loadConversations, 240)
}

async function renameConversation(id: string, value: string) {
  try {
    const result = await apiRequest<{ id: string; title: string }>(`/api/agent/conversations/${encodeURIComponent(id)}`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ title: value }),
    })
    conversations.value = conversations.value.map((conversation) =>
      conversation.id === id ? { ...conversation, title: result.title } : conversation,
    )
    if (currentId.value === id) conversationTitle.value = result.title
  } catch (exc) {
    showToast(exc instanceof Error ? exc.message : '重命名失败', 'error')
  }
}

async function deleteConversation(id: string) {
  if (!window.confirm('删除这个对话？对话消息和结果卡片会一并删除。')) return
  try {
    await apiRequest(`/api/agent/conversations/${encodeURIComponent(id)}`, { method: 'DELETE' })
    conversations.value = conversations.value.filter((conversation) => conversation.id !== id)
    if (currentId.value === id) newTask()
    showToast('对话已删除')
  } catch (exc) {
    showToast(exc instanceof Error ? exc.message : '删除失败', 'error')
  }
}

function selectView(next: View) {
  runs.abortAll('dispose')
  view.value = next
  mapArtifact.value = null
  detailArtifact.value = null
  pluginOpen.value = false
  moreOpen.value = false
}

function openPlugins(plugin?: string) {
  pluginFocus.value = plugin || null
  pluginOpen.value = true
  detailArtifact.value = null
  mapArtifact.value = null
}

function setChatState(next: ReturnType<typeof emptyChatState>) {
  chatState.value = syncChatBusy(next, runs.busy)
}

function pushChatNotice(message: string, tone: 'neutral' | 'error' | 'success' = 'neutral') {
  setChatState(appendNotice(chatState.value, message, tone))
}

async function refreshPausedTask(
  sessionId = currentId.value || chatState.value.sessionId,
): Promise<void> {
  if (!sessionId || !authenticated.value) return
  try {
    const detail = await apiRequest<ConversationDetail>(
      `/api/agent/conversations/${encodeURIComponent(sessionId)}`,
    )
    const activeSession = currentId.value || chatState.value.sessionId
    if (activeSession !== sessionId) return
    setChatState({
      ...chatState.value,
      pausedTask: parsePausedTask(detail.paused_task),
    })
  } catch {
    // A failed reconciliation must not replace the last known task card.
  }
}

async function reconcileTaskConflict(
  rawTask: unknown,
  sessionId = currentId.value || chatState.value.sessionId,
): Promise<void> {
  const current = parsePausedTask(rawTask)
  setChatState({
    ...chatState.value,
    pausedTask: current?.status === 'SUSPENDED' ? current : null,
  })
  pushChatNotice('任务状态已变化')
  await refreshPausedTask(sessionId)
}

async function runStream(
  action: Record<string, unknown>,
  options: StreamOptions,
  entry: RunEntry,
): Promise<RunResult> {
  const resumeRun = entry.kind === 'resume'
  let optimisticUserId: string | null = null
  if (!('confirm' in action)) {
    setChatState(clearPendingConfirm(chatState.value))
  }
  if (options.localUser) {
    setChatState(beginUserTurn(
      chatState.value,
      options.localUser,
      currentId.value || chatState.value.sessionId,
    ))
    const added = chatState.value.feed[chatState.value.feed.length - 1]
    if (added?.kind === 'user') optimisticUserId = added.id
  }
  const removeOptimisticUser = () => {
    if (!optimisticUserId) return
    setChatState({
      ...chatState.value,
      feed: chatState.value.feed.filter((item) => item.id !== optimisticUserId),
    })
    optimisticUserId = null
  }
  const sessionId = currentId.value || chatState.value.sessionId
  const reconcilePausedTask = () => refreshPausedTask(
    currentId.value || chatState.value.sessionId || sessionId,
  )
  let completed = false
  let requestSettled = false
  const settleRequest = () => {
    if (requestSettled) return
    requestSettled = true
    options.onRequestSettled?.()
  }
  try {
    const body: Record<string, unknown> = { ...action }
    if (sessionId) body.session_id = sessionId
    else if (action.lock) throw new Error('还没有可操作的对话')
    const response = await apiFetch('/api/agent/chat', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
      signal: entry.controller.signal,
    })
    if (!response.ok) {
      settleRequest()
      const payload = await response.json().catch(() => ({}))
      const error = new ApiError(response.status, payload)
      if (error.code === 'task_already_suspended') {
        removeOptimisticUser()
        const current = parsePausedTask(error.details.task)
        if (current?.status === 'SUSPENDED') {
          setChatState({ ...chatState.value, pausedTask: current })
        }
        await reconcilePausedTask()
        return 'task_already_suspended'
      }
      if (error.code === 'task_conflict') {
        removeOptimisticUser()
        await reconcileTaskConflict(error.details.task, sessionId)
        return 'task_conflict'
      }
      if (error.code === 'turn_in_progress') {
        removeOptimisticUser()
        if (entry.kind === 'resume' || entry.kind === 'pause-insert') {
          pushChatNotice('该对话已有一轮正在执行')
          return 'turn_in_progress'
        }
        return 'conflict'
      }
      setChatState(reduceChatEvent(chatState.value, 'error', {
        code: error.code,
        message: error.message,
      }, { resume: resumeRun }))
      await reconcilePausedTask()
      return 'error'
    }
    if (!response.body) throw new Error('服务没有返回对话内容')
    let doneReason = ''
    let streamError = false
    await readSSE(response.body, (message) => {
      if (entry.abortReason === 'dispose') return
      const data = parseSSEData(message.data)
      if (data !== null) {
        if (message.event === 'done') doneReason = String((data as Record<string, unknown>).reason || 'completed')
        if (message.event === 'error') streamError = true
        if (message.event === 'artifact') {
          const artifact = data as unknown as Artifact
          const alreadyInFeed = chatState.value.feed.some((item) => (
            (item.kind === 'artifact' && item.artifact.id === artifact.id)
            || (item.kind === 'tool' && item.step.artifact?.id === artifact.id)
          ))
          if (alreadyInFeed) {
            if (detailArtifact.value?.id === artifact.id) {
              detailArtifact.value = artifact
            }
          } else {
            const hotelOptions = artifact.renderer === 'hotel-list'
              && artifact.provenance?.stage === 'hotel_options'
            if (hotelOptions) {
              detailArtifact.value = artifact
              detailExpanded.value = false
            } else if (!(artifact.renderer === 'hotel-list' && detailArtifact.value?.renderer === 'itinerary')) {
              detailArtifact.value = artifact
              if (artifact.renderer === 'itinerary') detailTab.value = 'itinerary'
            }
          }
        }
        setChatState(reduceChatEvent(chatState.value, message.event, data, { resume: resumeRun }))
      }
    })
    settleRequest()
    completed = true
    if (options.lock) locked.value = { ...locked.value, [options.lock.artifact_id]: options.lock.item_index }
    if (streamError) {
      await reconcilePausedTask()
      return 'error'
    }
    if (!doneReason) {
      await reconcilePausedTask()
      return 'error'
    }
    const result = resultForDoneReason(doneReason)
    if (result === 'stopped' || result === 'interrupted') {
      await reconcilePausedTask()
    }
    return result
  } catch (exc) {
    settleRequest()
    if (exc instanceof DOMException && exc.name === 'AbortError') {
      if (entry.abortReason === 'dispose') return 'stopped'
      if (entry.abortReason === 'interrupt') {
        setChatState(reduceChatEvent(chatState.value, 'interrupted', {}, { resume: resumeRun }))
        await reconcilePausedTask()
        return 'interrupted'
      }
      setChatState(stopChat(chatState.value, { resume: resumeRun }))
      await reconcilePausedTask()
      return 'stopped'
    } else {
      const message = exc instanceof Error ? exc.message : '请求失败'
      setChatState(reduceChatEvent(chatState.value, 'error', {
        code: message.includes('session_store_unavailable') ? 'session_store_unavailable' : 'request_error',
        message,
      }, { resume: resumeRun }))
      await reconcilePausedTask()
    }
    return 'error'
  } finally {
    settleRequest()
    if (entry.abortReason !== 'dispose') {
      if (chatState.value.sessionId) {
        currentId.value = chatState.value.sessionId
        if (conversationTitle.value === '新建任务') {
          const first = chatState.value.feed.find((item) => item.kind === 'user')
          conversationTitle.value = first?.kind === 'user' ? first.text.slice(0, 60) : '对话'
        }
      }
      if (completed) {
        await refreshSidebarAndRemembered()
      }
    }
  }
}

function executeTurn(
  action: Record<string, unknown>,
  options: StreamOptions = {},
): Promise<RunResult> {
  const kind: RunKind = options.kind || (
    action.resume ? 'resume' : action.pause ? 'pause-insert' : 'turn'
  )
  return runs.run(kind, (entry) => runStream(action, options, entry))
}

async function drainQueue() {
  if (drainingQueue || queuePaused || chatState.value.busy || !queuedMessages.value.length) return
  drainingQueue = true
  try {
    while (!queuePaused && !chatState.value.busy) {
      const taken = takeFirst(queuedMessages.value)
      if (!taken.item) break
      queuedMessages.value = taken.queue
      const result = await executeTurn(
        { message: taken.item.text },
        { localUser: taken.item.text },
      )
      if (result === 'done') continue
      if (result === 'conflict' && taken.item.attempts < 3) {
        const delay = conflictRetryDelay(taken.item.attempts)
        queuedMessages.value = putFirst(
          queuedMessages.value,
          { ...taken.item, attempts: taken.item.attempts + 1 },
        )
        await new Promise((resolve) => setTimeout(resolve, delay))
        continue
      }
      queuePaused = true
      break
    }
  } finally {
    drainingQueue = false
  }
}

async function settleRun(result: RunResult) {
  if (result === 'interrupted' && interruptRestart) return
  if (result === 'done') await drainQueue()
  else if (shouldPauseQueue(result)) {
    queuePaused = true
  }
}

async function dispatchUserMessage(value: string) {
  if (!value) return
  if (chatState.value.busy) {
    queuedMessages.value = addToQueue(queuedMessages.value, value)
    return
  }
  queuePaused = false
  if (view.value !== 'conversation') view.value = 'conversation'
  await settleRun(await executeTurn({ message: value }, { localUser: value }))
}

async function sendMessage(text: string) {
  const value = text.trim()
  if (!value) return
  draft.value = ''
  await dispatchUserMessage(value)
}

async function resendAfterRollback(payload: { text: string; turnIndex?: number }) {
  const value = payload.text.trim()
  if (!value || rollingBack.value || chatState.value.busy) return
  const sessionId = currentId.value || chatState.value.sessionId
  if (!sessionId || payload.turnIndex == null) {
    await dispatchUserMessage(value)
    return
  }
  rollingBack.value = true
  let rolledBack = false
  try {
    const detail = await apiRequest<ConversationDetail>(
      `/api/agent/conversations/${encodeURIComponent(sessionId)}/rollback`,
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ turn_index: payload.turnIndex }),
      },
    )
    const activeSession = currentId.value || chatState.value.sessionId
    if (activeSession !== sessionId) return
    currentId.value = detail.id || sessionId
    conversationTitle.value = detail.topics?.[0]?.title || detail.title || conversationTitle.value
    chatState.value = hydrateConversation(detail)
    locked.value = Object.fromEntries(
      (detail.locks || []).map((lock) => [lock.artifact_id, lock.item_index]),
    )
    detailArtifact.value = latestArtifact(chatState.value)
    mapArtifact.value = null
      queuedMessages.value = []
    queuePaused = false
    rolledBack = true
  } catch (exc) {
    showToast(exc instanceof Error ? exc.message : '回退对话失败', 'error')
    return
  } finally {
    rollingBack.value = false
  }
  if (rolledBack) await dispatchUserMessage(value)
}

async function retryMessageTurn(payload: { text: string; turnIndex?: number }) {
  await resendAfterRollback(payload)
}

async function editMessageTurn(payload: { text: string; turnIndex?: number }) {
  await resendAfterRollback(payload)
}

async function answerNeedInput(value: string) {
  const text = value.trim()
  if (!text) return
  const answerTo = pendingQuestion.value?.field
  chatState.value = {
    ...chatState.value,
    feed: chatState.value.feed.filter((item) => item.kind !== 'need_input'),
  }
  await settleRun(await executeTurn(
    buildNeedInputAnswer(text, answerTo),
    { localUser: text },
  ))
}

async function dismissNeedInput() {
  chatState.value = {
    ...chatState.value,
    feed: chatState.value.feed.filter((item) => item.kind !== 'need_input'),
  }
  const conversationId = currentId.value || chatState.value.sessionId
  if (!conversationId) return
  try {
    await apiRequest(
      `/api/agent/conversations/${encodeURIComponent(conversationId)}/pending-need-input`,
      { method: 'DELETE' },
    )
  } catch {
    // Dismissal is best-effort; the local card remains cleared for this view.
  }
}

async function answerConfirm(approve: boolean) {
  const pending = [...chatState.value.feed].reverse().find((item) => item.kind === 'confirm')
  if (!pending || pending.kind !== 'confirm') return
  chatState.value = {
    ...chatState.value,
    feed: chatState.value.feed.filter((item) => item.kind !== 'confirm'),
  }
  await settleRun(await executeTurn(
    { confirm: { call_id: pending.callId, approve } },
    { localUser: approve ? '确认执行' : '取消执行' },
  ))
}

async function lockArtifact(value: { artifact_id: string; item_index: number }) {
  if (!currentId.value || chatState.value.busy) return
  await settleRun(await executeTurn({ lock: value }, { lock: value }))
}

async function saveItinerary(value: { artifact_id: string }) {
  const sessionId = currentId.value || chatState.value.sessionId
  const artifactId = value?.artifact_id
  if (
    !sessionId
    || !artifactId
    || artifactActionsBusy.value
    || savePendingArtifactId.value
  ) return
  savePendingArtifactId.value = artifactId
  try {
    await settleRun(await executeTurn(
      { save_itinerary: { artifact_id: artifactId } },
      { localUser: '保存到我的行程' },
    ))
  } finally {
    if (savePendingArtifactId.value === artifactId) {
      savePendingArtifactId.value = null
    }
  }
}

async function editRouteParty(value: {
  artifact_id: string
  travelers: number
  room_type: string
}) {
  const sessionId = currentId.value || chatState.value.sessionId
  if (!sessionId || chatState.value.busy) return
  const rooms = Math.ceil(value.travelers / 2)
  const localUser = `改为 ${value.travelers} 人 · ${rooms} 间${value.room_type}`
  await settleRun(await executeTurn(
    {
      party: {
        artifact_id: value.artifact_id,
        travelers: value.travelers,
        room_type: value.room_type,
      },
    },
    { localUser },
  ))
}

async function chooseRoute(value: {
  artifact_id: string
  route_index: number
  order: string[]
}) {
  const sessionId = currentId.value || chatState.value.sessionId
  if (!sessionId || chatState.value.busy || routePending.value) return
  const order = Array.isArray(value.order) ? value.order.filter(Boolean) : []
  const localUser = `选择方案：${order.join('→')}，生成景点分配`
  const pending: RouteSelection = {
    artifact_id: value.artifact_id,
    route_index: value.route_index,
    order: [...order],
    pending: true,
  }
  const clearPending = () => {
    const current = routePending.value
    if (
      current?.artifact_id === pending.artifact_id
      && current.route_index === pending.route_index
      && current.pending
    ) {
      routePending.value = null
    }
  }
  routePending.value = pending
  try {
    await settleRun(await executeTurn(
      {
        route_choice: {
          artifact_id: value.artifact_id,
          route_index: value.route_index,
        },
      },
      {
        localUser,
        onRequestSettled: clearPending,
      },
    ))
  } finally {
    clearPending()
  }
}

async function confirmAttraction(artifactId: string) {
  const sessionId = currentId.value || chatState.value.sessionId
  if (!sessionId || chatState.value.busy) return
  const localUser = '确认景点分配，推荐酒店'
  await settleRun(await executeTurn(
    { attraction_confirm: { artifact_id: artifactId } },
    { localUser },
  ))
}

async function retryRoute(value: string | { artifact_id: string }) {
  const artifactId = typeof value === 'string' ? value : value?.artifact_id
  const sessionId = currentId.value || chatState.value.sessionId
  if (!sessionId || !artifactId || chatState.value.busy) return
  const localUser = '重试缺失航段'
  await settleRun(await executeTurn(
    { route_retry: { artifact_id: artifactId } },
    { localUser },
  ))
}

async function chooseHotels(value: {
  artifact_id: string
  selections: Array<{ stay_key: string; hotel_index: number }>
}) {
  const sessionId = currentId.value || chatState.value.sessionId
  if (!sessionId || chatState.value.busy) return
  const localUser = '已选定酒店，生成最终行程'
  await settleRun(await executeTurn(
    {
      hotel_choice: {
        artifact_id: value.artifact_id,
        selections: value.selections,
      },
    },
    { localUser },
  ))
}

async function selectHotelNights(value: {
  artifact_id: string
  stay_key: string
  hotel_index: number
  nights: number
  start_night: number
}) {
  const sessionId = currentId.value || chatState.value.sessionId
  if (!sessionId || chatState.value.busy) return
  const localUser = `选择酒店并住 ${value.nights} 晚`
  await settleRun(await executeTurn(
    {
      hotel_select_nights: {
        artifact_id: value.artifact_id,
        stay_key: value.stay_key,
        hotel_index: value.hotel_index,
        start_night: value.start_night,
        nights: value.nights,
      },
    },
    { localUser },
  ))
}

async function mergeHotelStay(value: {
  artifact_id: string
  stay_key: string
}) {
  const sessionId = currentId.value || chatState.value.sessionId
  if (!sessionId || chatState.value.busy) return
  const localUser = '合并住宿段并更新酒店推荐'
  await settleRun(await executeTurn(
    {
      hotel_merge: {
        artifact_id: value.artifact_id,
        stay_key: value.stay_key,
      },
    },
    { localUser },
  ))
}

async function refreshArtifact(_artifact: Artifact) {
  if (chatState.value.busy) return
  const previous = [...chatState.value.feed]
    .reverse()
    .find((item) => item.kind === 'user')
  if (!previous || previous.kind !== 'user') return
  await settleRun(await executeTurn(
    { message: previous.text, refresh: true },
    { localUser: previous.text },
  ))
}

function openArtifact(artifact: Artifact) {
  if (optionSourceQuestion.value) {
    hiddenOptionSourceQuestionId.value = optionSourceQuestion.value.id
  }
  detailArtifact.value = artifact
  mapArtifact.value = null
  detailTab.value = 'itinerary'
  detailPanelKey.value += 1
  detailExpanded.value = true
}

function openArtifactMap(artifact: Artifact) {
  if (artifact.renderer === 'itinerary') {
    detailArtifact.value = artifact
    mapArtifact.value = null
    detailTab.value = 'map'
    detailPanelKey.value += 1
    return
  }
  mapArtifact.value = artifact
}

async function stopGenerating() {
  if (!runs.busy) return
  queuePaused = true
  const target = runs.newest
  const sessionId = currentId.value || chatState.value.sessionId
  try {
    if (sessionId) {
      await apiRequest('/api/agent/chat/cancel', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ session_id: sessionId }),
      })
    }
  } catch {
    // The abort still releases the local stream if the cancel call races a done.
  } finally {
    if (target) runs.abort(target, 'stop')
  }
  if (target?.promise) await target.promise
}

async function sendQueuedNow(item: QueuedMessage) {
  queuedMessages.value = removeFromQueue(queuedMessages.value, item.id)
  queuePaused = false
  interruptRestart = true
  const target = runs.abortNewest('interrupt')
  if (target?.promise) await target.promise
  if (view.value !== 'conversation') view.value = 'conversation'
  const result = await executeTurn(
    { message: item.text, interrupt: true },
    { localUser: item.text },
  )
  interruptRestart = false
  await settleRun(result)
}

async function pauseAndInsert(item: QueuedMessage) {
  queuePaused = false
  const result = await pauseAndInsertQueued(item, {
    remove: (queued) => {
      queuedMessages.value = removeFromQueue(queuedMessages.value, queued.id)
    },
    restore: (queued) => {
      queuedMessages.value = putFirst(queuedMessages.value, queued)
    },
    start: (queued) => executeTurn(
      { message: queued.text, pause: true },
      { localUser: queued.text, kind: 'pause-insert' },
    ),
    onAlreadySuspended: () => {
      pushChatNotice('已有一个暂停中的任务，请先在卡片上继续或放弃它')
    },
  })
  if (result === 'task_already_suspended' || result === 'turn_in_progress') return
  await settleRun(result)
}

async function resumePausedTask(note?: string) {
  const task = chatState.value.pausedTask
  if (!task || chatState.value.busy) return
  queuePaused = false
  if (view.value !== 'conversation') view.value = 'conversation'
  const request = resumeRequest(task, note)
  await settleRun(await executeTurn(request.action, {
    localUser: request.localUser,
    kind: 'resume',
  }))
}

async function giveUpPausedTask() {
  const task = chatState.value.pausedTask
  const sessionId = currentId.value || chatState.value.sessionId
  if (!task || !sessionId || chatState.value.busy || discarding.value) return
  discarding.value = true
  try {
    await discardPausedTask({
      sessionId,
      task,
      request: (path, init) => apiRequest(path, init),
      onSuccess: () => {
        setChatState(appendNotice(
          clearPausedTask(chatState.value),
          '已放弃暂停的任务',
        ))
      },
      onConflict: async (current) => {
        await reconcileTaskConflict(current, sessionId)
      },
      onTurnInProgress: () => {
        pushChatNotice('该对话已有一轮正在执行')
      },
      onError: (error) => {
        pushChatNotice(
          error instanceof Error ? error.message : '放弃暂停任务失败',
          'error',
        )
      },
    })
  } finally {
    discarding.value = false
  }
}

function editQueuedMessage(value: { id: string; text: string }) {
  queuedMessages.value = editQueueItem(queuedMessages.value, value.id, value.text)
}

function removeQueuedMessage(id: string) {
  queuedMessages.value = removeFromQueue(queuedMessages.value, id)
}

async function refreshSidebarAndRemembered() {
  await loadConversations()
  if (currentId.value) {
    const current = conversations.value.find((conversation) => conversation.id === currentId.value)
    if (current) conversationTitle.value = current.title
  }
}

async function undoMemory(memoryId: string) {
  try {
    await apiRequest(`/api/memory/${encodeURIComponent(memoryId)}`, { method: 'DELETE' })
    chatState.value = removeMemoryCard(chatState.value, memoryId)
    chatState.value = {
      ...chatState.value,
      feed: [
        ...chatState.value.feed,
        { id: `undo-done-${Date.now()}`, kind: 'notice', text: '已撤销这条偏好。', tone: 'success' },
      ],
    }
  } catch (exc) {
    showToast(exc instanceof Error ? exc.message : '撤销失败', 'error')
  }
}

function toggleTheme() {
  theme.value = theme.value === 'light' ? 'dark' : 'light'
}

async function searchFromChrome() {
  sidebarCollapsed.value = false
  await nextTick()
  document.querySelector<HTMLInputElement>('.conversation-search input')?.focus()
}

async function share() {
  try {
    await navigator.clipboard.writeText(conversationTitle.value)
    showToast('会话标题已复制')
  } catch {
    showToast('无法访问剪贴板', 'error')
  }
}

onMounted(() => {
  window.addEventListener('tripflow:unauthorized', handleUnauthorized)
  loadAuth()
})
onUnmounted(() => {
  window.removeEventListener('tripflow:unauthorized', handleUnauthorized)
  runs.abortAll('dispose')
  if (searchTimer) clearTimeout(searchTimer)
  if (toastTimer) clearTimeout(toastTimer)
})
</script>

<template>
  <div v-if="!authReady" class="boot-screen">
    <span class="boot-mark">T</span>
    <p>正在打开 TripFlow…</p>
  </div>
  <AuthScreen v-else-if="!authenticated" @authenticated="handleAuthenticated" />
  <div v-else class="app" :class="{ 'sidebar-collapsed': sidebarCollapsed }">
    <Sidebar
      :conversations="conversations"
      :current-id="currentId"
      :user-email="user?.email || ''"
      :theme="theme"
      :loading="conversationsLoading"
      :query="searchQuery"
      @new-task="newTask"
      @select="openConversation"
      @search="search"
      @plugins="openPlugins()"
      @trips="selectView('trips')"
      @preferences="selectView('preferences')"
      @more="moreOpen = !moreOpen"
      @theme="toggleTheme"
      @logout="logout"
      @share="share"
      @toggle="sidebarCollapsed = !sidebarCollapsed"
      @rename="renameConversation"
      @delete="deleteConversation"
    />

    <main class="main">
      <TopBar
        :title="title"
        :sidebar-collapsed="sidebarCollapsed"
        :map-open="Boolean(mapArtifact)"
        :preview-available="view === 'conversation' && !conversationLoading && !detailArtifact && !mapArtifact && Boolean(previewArtifact)"
        @new-task="newTask"
        @search="searchFromChrome"
        @share="share"
        @toggle-sidebar="sidebarCollapsed = !sidebarCollapsed"
        @toggle-map="mapArtifact = null"
        @open-preview="reopenPreview"
      />

      <div class="workspace">
        <div v-if="view === 'home'" v-show="!detailExpanded" class="main-content">
          <HomeView @prompt="sendMessage" />
          <Composer
            v-model="draft"
            :busy="chatState.busy"
            :plugins="plugins"
            :queued="queuedMessages"
            @send="sendMessage"
            @stop="stopGenerating"
            @queue-edit="editQueuedMessage"
            @queue-delete="removeQueuedMessage"
            @queue-pause-insert="pauseAndInsert"
            @queue-send-now="sendQueuedNow"
          />
        </div>
        <div
          v-else-if="view === 'conversation'"
          v-show="!detailExpanded"
          class="main-content conversation-view"
        >
          <div v-if="conversationLoading" class="conversation-loading">
            <span class="typing-dot" /><span class="typing-dot" /><span class="typing-dot" />
            <p>正在恢复对话…</p>
          </div>
          <MessageList
            v-else
            :state="chatState"
            :locked="locked"
            :user-email="user?.email || ''"
            :question="pendingQuestion"
            :actions-disabled="rollingBack"
            @auth="openPlugins"
            @lock="lockArtifact"
            @party="editRouteParty"
            @route-choice="chooseRoute"
            @route-retry="retryRoute"
            @save="saveItinerary"
            @hotel-choice="chooseHotels"
            @hotel-select-nights="selectHotelNights"
            @hotel-merge="mergeHotelStay"
            @map="openArtifactMap"
            @open="openArtifact"
            @refresh="refreshArtifact"
            @undo="undoMemory"
            @retry="retryMessageTurn"
            @edit="editMessageTurn"
          />
          <PausedTaskCard
            v-if="!conversationLoading && chatState.pausedTask"
            :task="chatState.pausedTask"
            :busy="chatState.busy || discarding"
            @resume="resumePausedTask()"
            @resume-note="resumePausedTask($event)"
            @discard="giveUpPausedTask"
          />
          <QuestionDock
            v-if="pendingQuestion && !partyQuestion"
            :key="pendingQuestion.id"
            :question="pendingQuestion"
            :show-sources="Boolean(optionSourceQuestion)"
            @answer="answerNeedInput"
            @dismiss="dismissNeedInput"
            @select-option="sourceOptionIndex = $event"
            @show-sources="showOptionSources"
          />
          <ConfirmDock
            v-if="pendingConfirm && !pendingQuestion"
            :key="pendingConfirm.id"
            :confirm="pendingConfirm"
            @confirm="answerConfirm"
          />
          <PartyConfirmModal
            v-if="partyQuestion"
            :key="partyQuestion.id"
            :question="partyQuestion"
            :busy="chatState.busy"
            @answer="answerNeedInput"
            @dismiss="dismissNeedInput"
          />
          <div
            v-if="chatState.errorCode === 'trip_workspace_disabled'"
            class="save-action-error"
            role="alert"
          >
            <span>{{ chatState.error || '旅行工作区已关闭，请到插件中开启后再保存' }}</span>
            <button type="button" @click="openPlugins('trip-workspace')">去开启旅行工作区</button>
          </div>
          <Composer
            v-show="!pendingQuestion && !pendingConfirmPresent"
            v-model="draft"
            :busy="chatState.busy"
            :plugins="plugins"
            :queued="queuedMessages"
            @send="sendMessage"
            @stop="stopGenerating"
            @queue-edit="editQueuedMessage"
            @queue-delete="removeQueuedMessage"
            @queue-pause-insert="pauseAndInsert"
            @queue-send-now="sendQueuedNow"
          />
        </div>
        <div v-else-if="view === 'preferences'" class="page-shell"><PreferencesPanel /></div>
        <div v-else class="page-shell"><TripsPanel /></div>
        <OptionSourcePanel
          v-if="optionSourceQuestion && optionSourceVisible && !mapArtifact"
          :key="optionSourceQuestion.id"
          :question="optionSourceQuestion"
          :selected-index="sourceOptionIndex"
          :expanded="detailExpanded"
          @toggle-expand="detailExpanded = !detailExpanded"
          @close="hideOptionSources"
        />
        <TripDetailPanel
          v-else-if="detailArtifact && !mapArtifact && detailArtifact.renderer === 'itinerary'"
          :key="detailPanelKey"
          :artifact="detailArtifact"
          :hotels="tripHotels"
          :flights="tripFlights"
          :initial-tab="detailTab"
          :expanded="detailExpanded"
          :busy="artifactActionsBusy || Boolean(savePendingArtifactId)"
          @toggle-expand="detailExpanded = !detailExpanded"
          @close="closeDetailPanel"
          @confirm-attraction="confirmAttraction"
          @route-retry="retryRoute"
          @save="saveItinerary({ artifact_id: $event })"
          @notify="showToast"
        />
        <ArtifactPanel
          v-else-if="detailArtifact && !mapArtifact"
          :artifact="detailArtifact"
          :locked-index="locked[detailArtifact.id]"
          :route-selection="detailRouteSelection"
          :busy="artifactActionsBusy || Boolean(savePendingArtifactId)"
          :expanded="detailExpanded"
          @toggle-expand="detailExpanded = !detailExpanded"
          @close="closeDetailPanel"
          @lock="lockArtifact"
          @party="editRouteParty"
          @route-choice="chooseRoute"
          @route-retry="retryRoute"
          @save="saveItinerary"
          @hotel-choice="chooseHotels"
          @hotel-select-nights="selectHotelNights"
          @hotel-merge="mergeHotelStay"
          @map="openArtifactMap"
          @refresh="refreshArtifact"
        />
        <MapPanel
          v-if="mapArtifact"
          :points="mapPoints"
          :title="mapTitle"
          @close="mapArtifact = null"
        />
      </div>
    </main>

    <PluginPanel
      :open="pluginOpen"
      :focus-plugin="pluginFocus"
      @close="pluginOpen = false"
      @changed="loadPlugins"
    />
    <PopMenu
      :open="moreOpen"
      :theme="theme"
      @theme="toggleTheme"
      @logout="logout"
      @close="moreOpen = false"
    />
    <Toast :message="toast" :tone="toastTone" />
  </div>
</template>

<style scoped>
.app {
  display: grid;
  width: 100%;
  height: 100dvh;
  grid-template-columns: var(--app-sidebar-w) minmax(0, 1fr);
  overflow: hidden;
  background: var(--app-bg-content);
  transition: grid-template-columns var(--app-dur-base) var(--app-ease-emphasized);
}
.app.sidebar-collapsed { grid-template-columns: 0 minmax(0, 1fr); }
.app.sidebar-collapsed :deep(.sidebar) { border-right-color: transparent; }
.main { display: flex; min-width: 0; height: 100%; min-height: 0; flex-direction: column; overflow: hidden; background: var(--app-bg-content); }
.workspace { display: flex; width: 100%; height: 0; min-width: 0; min-height: 0; flex: 1 1 0; overflow: hidden; }
.main-content { display: flex; width: 100%; height: 100%; min-width: 0; min-height: 0; flex: 1; flex-direction: column; overflow: hidden; }
.main-content.conversation-view { position: relative; display: grid; height: 100%; grid-template-rows: minmax(0, 1fr) auto auto; container-type: size; }
.page-shell { min-width: 0; min-height: 0; flex: 1; }
.boot-screen { display: grid; height: 100%; place-items: center; align-content: center; gap: 12px; background: var(--app-bg-page); color: var(--app-text-tertiary); font-size: 11px; }
.boot-mark { display: grid; width: 42px; height: 42px; place-items: center; border-radius: 13px; background: var(--app-bg-strong); color: var(--app-text-inverse); font-size: 18px; font-weight: 600; }
.conversation-loading { display: flex; flex: 1; align-items: center; justify-content: center; gap: 4px; color: var(--app-text-tertiary); font-size: 11px; }
.conversation-loading p { margin-left: 6px; }
.typing-dot { width: 5px; height: 5px; border-radius: 50%; background: var(--app-text-tertiary); animation: bounce 1s infinite; }
.typing-dot:nth-child(2) { animation-delay: .14s; }
.typing-dot:nth-child(3) { animation-delay: .28s; }
.save-action-error {
  display: flex;
  width: min(var(--app-content-max), calc(100% - 48px));
  flex: none;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  margin: 0 auto 8px;
  padding: 9px 10px;
  border: 1px solid color-mix(in srgb, var(--app-error) 35%, var(--app-border));
  border-radius: var(--app-radius-lg);
  background: color-mix(in srgb, var(--app-error) 7%, var(--app-bg-card));
  color: var(--app-error);
  font-size: 11px;
}
.save-action-error button {
  min-height: 30px;
  flex: none;
  padding: 0 10px;
  border: 1px solid var(--app-brand);
  border-radius: var(--app-radius-lg);
  background: var(--app-brand);
  color: var(--app-text-inverse);
  font-size: 11px;
  font-weight: 600;
}
@keyframes bounce { 50% { opacity: .3; transform: translateY(-2px); } }
@media (max-width: 860px) {
  .app { --app-sidebar-w: 236px; }
}
</style>
