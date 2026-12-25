<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { PlugZap, RotateCcw } from '@lucide/vue'
import type { Artifact, ChatItem, ChatState } from '../../types/chat'
import { buildMessageDisplayItems } from '../../utils/messageDisplay'
import type { DecisionOption } from '../../utils/questionOptions'
import ArtifactCard from '../cards/ArtifactCard.vue'
import AssistantMessage from './AssistantMessage.vue'
import DecisionCard from './DecisionCard.vue'
import ToolSteps from './ToolSteps.vue'
import UserBubble from './UserBubble.vue'

type NeedInputQuestion = Extract<ChatItem, { kind: 'need_input' }>

const props = withDefaults(defineProps<{
  state: ChatState
  locked: Record<string, number>
  userEmail?: string
  question?: NeedInputQuestion | null
  actionsDisabled?: boolean
}>(), {
  userEmail: '',
  question: null,
  actionsDisabled: false,
})
const emit = defineEmits<{
  confirm: [approve: boolean]
  auth: [plugin: string]
  lock: [{ artifact_id: string; item_index: number }]
  party: [{ artifact_id: string; travelers: number; room_type: string }]
  'route-choice': [{ artifact_id: string; route_index: number; order: string[] }]
  'route-retry': [{ artifact_id: string }]
  save: [{ artifact_id: string }]
  'hotel-choice': [payload: {
    artifact_id: string
    selections: Array<{ stay_key: string; hotel_index: number }>
  }]
  'hotel-select-nights': [{
    artifact_id: string
    stay_key: string
    hotel_index: number
    nights: number
  }]
  'hotel-merge': [{ artifact_id: string; stay_key: string }]
  map: [artifact: Artifact]
  open: [artifact: Artifact]
  refresh: [artifact: Artifact]
  undo: [memoryId: string]
  retry: [payload: { text: string; turnIndex?: number }]
  edit: [payload: { text: string; turnIndex?: number }]
}>()
const scroller = ref<HTMLElement | null>(null)
let resizeObserver: ResizeObserver | null = null
let pinnedToBottom = true
const scrollKeys = new Set(['ArrowUp', 'ArrowDown', 'PageUp', 'PageDown', 'Home', 'End', ' ', 'Spacebar'])
const userInitial = computed(() => (props.userEmail?.trim()[0] || 'U').toUpperCase())
const displayItems = computed(() => buildMessageDisplayItems(props.state.feed))
const artifactActionsBusy = computed(() => (
  props.state.busy || props.state.feed.some((item) => item.kind === 'confirm')
))
const showThinkingBlock = computed(() => {
  if (!props.state.busy) return false
  const items = displayItems.value
  let lastUser = -1
  for (let index = items.length - 1; index >= 0; index -= 1) {
    const item = items[index]
    if (item.kind === 'item' && item.item.kind === 'user') {
      lastUser = index
      break
    }
  }
  if (lastUser < 0) return false
  return !items.slice(lastUser + 1).some((item) => item.kind === 'assistant')
})

watch(
  () => [props.state.feed.length, props.state.busy],
  async () => {
    await nextTick()
    if (scroller.value) {
      scroller.value.scrollTop = scroller.value.scrollHeight
    }
  },
)

watch(
  () => props.question?.id ?? null,
  async (questionId) => {
    if (!questionId) return
    await nextTick()
    if (!scroller.value) return
    pinnedToBottom = true
    scroller.value.scrollTop = scroller.value.scrollHeight
  },
)

function releaseScrollPin() {
  pinnedToBottom = false
}

function onScrollerKeydown(event: KeyboardEvent) {
  if (scrollKeys.has(event.key)) releaseScrollPin()
}

const confirmOptions: DecisionOption[] = [
  { value: 'deny', label: '取消' },
  { value: 'approve', label: '确认执行' },
]

function confirmDetail(item: Extract<ChatItem, { kind: 'confirm' }>): string {
  if (item.plugin === 'trip-workspace' && item.tool === 'save_itinerary') {
    const artifactId = typeof item.args.artifact_id === 'string'
      ? item.args.artifact_id
      : ''
    return [
      '保存行程到旅行工作区',
      '确认后才会写入“我的行程”，之后可在行程页继续编辑。',
      artifactId ? `行程卡片：${artifactId}` : '',
    ].filter(Boolean).join('\n')
  }
  const args = JSON.stringify(item.args, null, 2) || '{}'
  return `执行 ${item.plugin} · ${item.tool}\n${args}`
}

function confirmOptionsFor(item: Extract<ChatItem, { kind: 'confirm' }>): DecisionOption[] {
  if (item.plugin === 'trip-workspace' && item.tool === 'save_itinerary') {
    return [
      { value: 'deny', label: '取消' },
      { value: 'approve', label: '确认保存' },
    ]
  }
  return confirmOptions
}

onMounted(async () => {
  await nextTick()
  if (scroller.value) scroller.value.scrollTop = scroller.value.scrollHeight
  if ('ResizeObserver' in window) {
    resizeObserver = new ResizeObserver(() => {
      if (pinnedToBottom && scroller.value) {
        scroller.value.scrollTop = scroller.value.scrollHeight
      }
    })
    if (scroller.value) resizeObserver.observe(scroller.value)
    const inner = scroller.value?.firstElementChild
    if (inner instanceof HTMLElement) resizeObserver.observe(inner)
  }
})

onUnmounted(() => resizeObserver?.disconnect())
</script>

<template>
  <div class="messages-viewport">
    <div
      ref="scroller"
      class="messages"
      role="region"
      aria-label="对话内容"
      aria-live="polite"
      tabindex="0"
      @wheel.passive="releaseScrollPin"
      @touchstart.passive="releaseScrollPin"
      @touchmove.passive="releaseScrollPin"
      @keydown="onScrollerKeydown"
    >
      <div class="messages-inner">
        <template v-for="display in displayItems" :key="display.kind === 'assistant' ? display.id : display.item.id">
          <AssistantMessage
            v-if="display.kind === 'assistant'"
            :text="display.text"
            :created-at="display.createdAt"
            :retry-text="display.retryText"
            @retry="emit('retry', { text: $event, turnIndex: display.retryTurnIndex })"
          >
            <ToolSteps
              v-if="display.tools.length"
              :steps="display.tools"
              :locked="locked"
              :busy="artifactActionsBusy"
              @lock="emit('lock', $event)"
              @party="emit('party', $event)"
              @route-choice="emit('route-choice', $event)"
              @route-retry="emit('route-retry', $event)"
              @save="emit('save', $event)"
              @map="emit('map', $event)"
              @open="emit('open', $event)"
              @refresh="emit('refresh', $event)"
            />
          </AssistantMessage>
          <UserBubble
            v-else-if="display.item.kind === 'user'"
            :text="display.item.text"
            :initial="userInitial"
            :created-at="display.item.createdAt"
            :disabled="state.busy || actionsDisabled"
            @retry="emit('retry', { text: display.item.text, turnIndex: display.item.turnIndex })"
            @edit="emit('edit', { text: $event, turnIndex: display.item.turnIndex })"
          />
          <ArtifactCard
            v-else-if="display.item.kind === 'artifact' && display.item.artifact.renderer === 'itinerary'"
            :artifact="display.item.artifact"
            :locked-index="locked[display.item.artifact.id]"
            :busy="artifactActionsBusy"
            @lock="emit('lock', $event)"
            @party="emit('party', $event)"
            @route-choice="emit('route-choice', $event)"
            @route-retry="emit('route-retry', $event)"
            @save="emit('save', $event)"
            @hotel-choice="emit('hotel-choice', $event)"
            @hotel-select-nights="emit('hotel-select-nights', $event)"
            @hotel-merge="emit('hotel-merge', $event)"
            @map="emit('map', $event)"
            @open="emit('open', $event)"
            @refresh="emit('refresh', $event)"
          />
          <div v-else-if="display.item.kind === 'intent'" class="intent-line">{{ display.item.text }}</div>
          <div v-else-if="display.item.kind === 'notice'" class="notice-line" :class="display.item.tone">
            {{ display.item.text }}
          </div>
          <DecisionCard
            v-else-if="display.item.kind === 'confirm'"
            class="decision-card"
            :question="display.item.plugin === 'trip-workspace' && display.item.tool === 'save_itinerary'
              ? '确认保存行程'
              : '需要你确认'"
            :detail="confirmDetail(display.item)"
            :options="confirmOptionsFor(display.item)"
            :recommended-index="-1"
            :free-text="false"
            @answer="emit('confirm', $event === 'approve')"
            @dismiss="emit('confirm', false)"
          />
          <section v-else-if="display.item.kind === 'auth'" class="interaction-card auth-card">
            <header><PlugZap :size="15" /> 需要连接 {{ display.item.displayName }}</header>
            <p>连接后才能继续查询。授权信息会加密保存。</p>
            <button type="button" @click="emit('auth', display.item.plugin)">打开插件设置</button>
          </section>
          <section v-else-if="display.item.kind === 'undo'" class="undo-line">
            <RotateCcw :size="13" />
            <span>{{ display.item.text || '已记住这条偏好' }}</span>
            <button type="button" @click="emit('undo', display.item.memoryId)">撤销</button>
          </section>
        </template>
        <AssistantMessage v-if="showThinkingBlock" text="">
          <div class="thinking body-thinking" role="status" aria-label="正在思考">
            <span /><span /><span />
          </div>
        </AssistantMessage>
        <div v-else-if="state.busy" class="thinking"><span /><span /><span /></div>
      </div>
    </div>
  </div>
</template>

<style scoped>
.messages-viewport { position: relative; display: flex; width: 100%; height: 100%; min-height: 0; overflow: hidden; }
.messages { width: 100%; height: 100%; min-height: 0; flex: 1; overflow-y: scroll; padding: 34px 0 24px; overscroll-behavior: contain; outline: none; }
@supports not selector(::-webkit-scrollbar) {
  .messages { scrollbar-width: thin; scrollbar-color: var(--app-scrollbar-thumb) transparent; }
}
.messages::-webkit-scrollbar { width: 12px; }
.messages::-webkit-scrollbar-track { background: transparent; }
.messages::-webkit-scrollbar-thumb { border: 2px solid transparent; border-radius: 999px; background: var(--app-scrollbar-thumb); background-clip: content-box; }
.messages::-webkit-scrollbar-thumb:hover { background: var(--app-scrollbar-thumb-hover); background-clip: content-box; }
.messages:focus-visible { outline: 1px solid var(--app-border-solid); outline-offset: -4px; }
.messages-inner { width: min(var(--app-content-max), calc(100% - 48px)); margin: 0 auto; padding: 0 18px; }
.intent-line { margin: -14px 0 20px 34px; color: var(--app-text-tertiary); font-size: 11px; }
.intent-line::before { content: ""; display: inline-block; width: 18px; margin-right: 7px; border-top: 1px solid var(--app-border-solid); vertical-align: middle; }
.notice-line { margin: 0 0 18px 34px; color: var(--app-text-tertiary); font-size: 12px; }
.notice-line.error { color: var(--app-error); }
.notice-line.success { color: var(--app-brand-deep); }
.interaction-card { margin: 2px 0 20px 34px; padding: 12px; border: 1px solid var(--app-border); border-radius: var(--app-radius-xl); background: var(--app-bg-card); }
.interaction-card p { margin: 0; line-height: 1.6; }
.decision-card { margin: 2px 0 20px 34px; }
.auth-card > button { min-height: 30px; padding: 0 11px; border: 1px solid var(--app-border); border-radius: var(--app-radius-lg); background: var(--app-bg-card); font-size: 12px; }
.auth-card > button:hover { background: var(--app-bg-hover); }
.auth-card header { display: flex; align-items: center; gap: 6px; margin-bottom: 7px; font-weight: 600; }
.undo-line { display: flex; align-items: center; gap: 7px; margin: -8px 0 20px 34px; color: var(--app-text-tertiary); font-size: 11px; }
.undo-line button { padding: 2px 5px; background: transparent; color: var(--app-link); font-size: 11px; }
.thinking { display: flex; gap: 4px; margin-left: 34px; padding: 5px 0 12px; }
.thinking.body-thinking { margin-left: 0; padding: 0 0 2px; }
.thinking span { width: 5px; height: 5px; border-radius: 50%; background: var(--app-text-tertiary); animation: blink 1.1s infinite; }
.thinking span:nth-child(2) { animation-delay: 0.15s; }
.thinking span:nth-child(3) { animation-delay: 0.3s; }
@keyframes blink { 0%, 75%, 100% { opacity: 0.25; } 35% { opacity: 1; } }
@media (max-width: 860px) {
  .messages { padding: 26px 0 18px; }
  .messages-inner { width: calc(100% - 32px); padding: 0 8px; }
}
@media (max-width: 480px) {
  .messages-inner { width: calc(100% - 20px); padding: 0 2px; }
  .interaction-card, .decision-card, .notice-line, .intent-line { margin-left: 30px; }
}
</style>
