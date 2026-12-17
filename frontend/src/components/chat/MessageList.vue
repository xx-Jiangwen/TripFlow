<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { ChevronDown, ChevronUp, PlugZap, RotateCcw } from '@lucide/vue'
import type { Artifact, ChatItem, ChatState } from '../../types/chat'
import { buildMessageDisplayItems } from '../../utils/messageDisplay'
import ArtifactCard from '../cards/ArtifactCard.vue'
import AssistantMessage from './AssistantMessage.vue'
import ToolSteps from './ToolSteps.vue'
import UserBubble from './UserBubble.vue'

const props = defineProps<{
  state: ChatState
  locked: Record<string, number>
  userEmail?: string
}>()
const emit = defineEmits<{
  needInput: [value: string]
  confirm: [approve: boolean]
  auth: [plugin: string]
  lock: [{ artifact_id: string; item_index: number }]
  map: [artifact: Artifact]
  open: [artifact: Artifact]
  refresh: [artifact: Artifact]
  undo: [memoryId: string]
  retry: [text: string]
}>()
const scroller = ref<HTMLElement | null>(null)
const scrollTrack = ref<HTMLElement | null>(null)
const overflowing = ref(false)
const thumbHeight = ref(48)
const thumbOffset = ref(0)
const draggingThumb = ref(false)
let dragStartY = 0
let dragStartScroll = 0
let resizeObserver: ResizeObserver | null = null
let pinnedToBottom = true
const scrollKeys = new Set(['ArrowUp', 'ArrowDown', 'PageUp', 'PageDown', 'Home', 'End', ' ', 'Spacebar'])
const userInitial = computed(() => (props.userEmail?.trim()[0] || 'U').toUpperCase())
const displayItems = computed(() => buildMessageDisplayItems(props.state.feed))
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
      updateScrollMetrics()
    }
  },
)

watch(
  () => props.state.feed.map((item) => (
    item.kind === 'assistant' ? item.text.length : item.kind === 'tool' ? item.step.status : 0
  )).join(':'),
  async () => {
    await nextTick()
    updateScrollMetrics()
  },
)

function trackHeight(): number {
  return scrollTrack.value?.clientHeight || 0
}

function updateScrollMetrics() {
  const element = scroller.value
  if (!element) return
  const maxScroll = Math.max(0, element.scrollHeight - element.clientHeight)
  overflowing.value = maxScroll > 1
  if (!overflowing.value) {
    thumbHeight.value = Math.max(36, trackHeight())
    thumbOffset.value = 0
    return
  }
  const available = Math.max(1, trackHeight())
  const proportional = available * (element.clientHeight / element.scrollHeight)
  thumbHeight.value = Math.min(available, Math.max(36, proportional))
  const travel = Math.max(0, available - thumbHeight.value)
  thumbOffset.value = travel * (element.scrollTop / maxScroll)
}

function releaseScrollPin() {
  pinnedToBottom = false
}

function onScrollerKeydown(event: KeyboardEvent) {
  if (scrollKeys.has(event.key)) releaseScrollPin()
}

function scrollByPage(direction: -1 | 1) {
  const element = scroller.value
  if (!element) return
  releaseScrollPin()
  element.scrollBy({ top: direction * Math.max(120, element.clientHeight * 0.8), behavior: 'smooth' })
}

function beginThumbDrag(event: PointerEvent) {
  if (!scroller.value) return
  releaseScrollPin()
  draggingThumb.value = true
  dragStartY = event.clientY
  dragStartScroll = scroller.value.scrollTop
  ;(event.currentTarget as HTMLElement).setPointerCapture(event.pointerId)
  event.preventDefault()
}

function dragThumb(event: PointerEvent) {
  const element = scroller.value
  if (!draggingThumb.value || !element) return
  releaseScrollPin()
  const travel = Math.max(1, trackHeight() - thumbHeight.value)
  const maxScroll = Math.max(0, element.scrollHeight - element.clientHeight)
  element.scrollTop = dragStartScroll + ((event.clientY - dragStartY) / travel) * maxScroll
}

function endThumbDrag(event: PointerEvent) {
  if (!draggingThumb.value) return
  draggingThumb.value = false
  const target = event.currentTarget as HTMLElement
  if (target.hasPointerCapture(event.pointerId)) target.releasePointerCapture(event.pointerId)
}

function showExpiry(item: ChatItem): boolean {
  if (item.kind !== 'need_input') return false
  return !item.options.length
}

function fieldLabel(field?: string): string {
  const labels: Record<string, string> = {
    start_date: '日期',
    date: '日期',
    origin: '出发地',
    dest: '目的地',
    destination: '目的地',
    city: '城市',
    members: '人数',
    people: '人数',
    days: '天数',
  }
  return (field && labels[field]) || field || '补充信息'
}

onMounted(async () => {
  await nextTick()
  if (scroller.value) scroller.value.scrollTop = scroller.value.scrollHeight
  updateScrollMetrics()
  if ('ResizeObserver' in window) {
    resizeObserver = new ResizeObserver(() => {
      if (pinnedToBottom && scroller.value) {
        scroller.value.scrollTop = scroller.value.scrollHeight
      }
      updateScrollMetrics()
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
      @scroll="updateScrollMetrics"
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
            @retry="emit('retry', $event)"
          >
            <ToolSteps
              v-if="display.tools.length"
              :steps="display.tools"
              :locked="locked"
              @lock="emit('lock', $event)"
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
          />
          <div v-else-if="display.item.kind === 'intent'" class="intent-line">{{ display.item.text }}</div>
          <ArtifactCard
            v-else-if="display.item.kind === 'artifact'"
            class="standalone-card"
            :artifact="display.item.artifact"
            :locked-index="locked[display.item.artifact.id]"
            @lock="emit('lock', $event)"
            @map="emit('map', $event)"
            @open="emit('open', $event)"
            @refresh="emit('refresh', $event)"
          />
          <div v-else-if="display.item.kind === 'notice'" class="notice-line" :class="display.item.tone">
            {{ display.item.text }}
          </div>
          <section v-else-if="display.item.kind === 'need_input'" class="interaction-card">
            <p>{{ display.item.question }}</p>
            <div v-if="display.item.options.length" class="option-row">
              <button v-for="option in display.item.options" :key="option" type="button" @click="emit('needInput', option)">
                {{ option }}
              </button>
            </div>
            <form v-if="showExpiry(display.item)" class="free-answer" @submit.prevent>
              <input
                :placeholder="`请输入${fieldLabel(display.item.field)}…`"
                @keydown.enter.prevent="emit('needInput', ($event.target as HTMLInputElement).value)"
              />
              <button type="button" @click="emit('needInput', (($event.currentTarget as HTMLElement).closest('form')?.querySelector('input')?.value) || '')">发送</button>
            </form>
          </section>
          <section v-else-if="display.item.kind === 'confirm'" class="interaction-card confirm-card">
            <header>需要你确认</header>
            <p>执行 {{ display.item.plugin }} · {{ display.item.tool }}</p>
            <pre>{{ JSON.stringify(display.item.args, null, 2) }}</pre>
            <div class="option-row">
              <button type="button" class="deny" @click="emit('confirm', false)">取消</button>
              <button type="button" class="approve" @click="emit('confirm', true)">确认</button>
            </div>
          </section>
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
          <div class="thinking"><span /><span /><span /></div>
        </AssistantMessage>
        <div v-else-if="state.busy" class="thinking"><span /><span /><span /></div>
      </div>
    </div>
    <div class="scroll-rail" aria-label="对话滚动控制">
      <button type="button" aria-label="向上滚动" title="向上滚动" :disabled="!overflowing" @click="scrollByPage(-1)">
        <ChevronUp :size="13" />
      </button>
      <div
        ref="scrollTrack"
        class="scroll-track"
        @pointermove="dragThumb"
        @pointerup="endThumbDrag"
        @pointercancel="endThumbDrag"
      >
        <button
          v-if="overflowing"
          type="button"
          class="scroll-thumb"
          :class="{ dragging: draggingThumb }"
          :style="{ height: `${thumbHeight}px`, transform: `translateY(${thumbOffset}px)` }"
          aria-label="拖动以滚动对话"
          @pointerdown="beginThumbDrag"
        />
      </div>
      <button type="button" aria-label="向下滚动" title="向下滚动" :disabled="!overflowing" @click="scrollByPage(1)">
        <ChevronDown :size="13" />
      </button>
    </div>
  </div>
</template>

<style scoped>
.messages-viewport { position: relative; display: flex; width: 100%; height: 100%; min-height: 0; overflow: hidden; }
.messages { width: 100%; height: 100%; min-height: 0; flex: 1; overflow-y: scroll; padding: 34px 0 24px; overscroll-behavior: contain; outline: none; scrollbar-width: none; }
.messages::-webkit-scrollbar { width: 0; height: 0; }
.messages:focus-visible { outline: 1px solid var(--app-border-solid); outline-offset: -4px; }
.messages-inner { width: min(var(--app-content-max), calc(100% - 48px)); margin: 0 auto; padding: 0 18px; }
.scroll-rail { position: absolute; top: 18px; right: 7px; bottom: 18px; display: flex; width: 18px; flex-direction: column; align-items: center; gap: 3px; padding: 2px 0; border: 1px solid var(--app-border-subtle); border-radius: var(--app-radius-pill); background: color-mix(in srgb, var(--app-bg-content) 88%, transparent); opacity: 0.72; transition: opacity var(--app-dur-fast) var(--app-ease), background var(--app-dur-fast) var(--app-ease); }
.scroll-rail:hover, .scroll-rail:focus-within { background: var(--app-bg-content); opacity: 1; }
.scroll-rail > button { display: grid; width: 16px; height: 16px; flex: none; place-items: center; padding: 0; border-radius: 50%; background: transparent; color: var(--app-text-tertiary); }
.scroll-rail > button:hover { background: var(--app-bg-hover); color: var(--app-text-primary); }
.scroll-rail > button:disabled { cursor: default; opacity: 0.28; }
.scroll-rail > button:disabled:hover { background: transparent; color: var(--app-text-tertiary); }
.scroll-track { position: relative; width: 100%; min-height: 24px; flex: 1; }
.scroll-thumb { position: absolute; top: 0; left: 5px; width: 6px; min-height: 36px; padding: 0; border-radius: var(--app-radius-pill); background: var(--app-text-tertiary); opacity: 0.55; touch-action: none; cursor: grab; }
.scroll-thumb:hover, .scroll-thumb.dragging { opacity: 0.9; }
.scroll-thumb.dragging { cursor: grabbing; }
.intent-line { margin: -14px 0 20px 34px; color: var(--app-text-tertiary); font-size: 11px; }
.intent-line::before { content: ""; display: inline-block; width: 18px; margin-right: 7px; border-top: 1px solid var(--app-border-solid); vertical-align: middle; }
.standalone-card { margin: 0 0 16px 34px; }
.notice-line { margin: 0 0 18px 34px; color: var(--app-text-tertiary); font-size: 12px; }
.notice-line.error { color: var(--app-error); }
.notice-line.success { color: var(--app-brand-deep); }
.interaction-card { margin: 2px 0 20px 34px; padding: 12px; border: 1px solid var(--app-border); border-radius: var(--app-radius-xl); background: var(--app-bg-card); }
.interaction-card p { margin: 0; line-height: 1.6; }
.option-row { display: flex; gap: 8px; margin-top: 10px; flex-wrap: wrap; }
.option-row button, .auth-card > button, .free-answer button { min-height: 30px; padding: 0 11px; border: 1px solid var(--app-border); border-radius: var(--app-radius-lg); background: var(--app-bg-card); font-size: 12px; }
.option-row button:hover, .auth-card > button:hover { background: var(--app-bg-hover); }
.option-row .approve { border-color: var(--app-brand); background: var(--app-brand); color: #fff; }
.option-row .approve:hover { background: var(--app-brand-hover); }
.confirm-card header, .auth-card header { display: flex; align-items: center; gap: 6px; margin-bottom: 7px; font-weight: 600; }
.confirm-card pre { max-height: 140px; margin: 9px 0 0; padding: 8px; overflow: auto; border-radius: var(--app-radius-lg); background: var(--app-bg-hover); font: 11px/1.5 var(--app-font-mono); white-space: pre-wrap; }
.free-answer { display: flex; gap: 8px; margin-top: 10px; }
.free-answer input { min-width: 0; flex: 1; height: 32px; padding: 0 9px; border: 1px solid var(--app-border); border-radius: var(--app-radius-lg); background: var(--app-bg-content); outline: none; font-size: 12px; }
.undo-line { display: flex; align-items: center; gap: 7px; margin: -8px 0 20px 34px; color: var(--app-text-tertiary); font-size: 11px; }
.undo-line button { padding: 2px 5px; background: transparent; color: var(--app-link); font-size: 11px; }
.thinking { display: flex; gap: 4px; margin-left: 34px; padding: 5px 0 12px; }
.thinking span { width: 5px; height: 5px; border-radius: 50%; background: var(--app-text-tertiary); animation: blink 1.1s infinite; }
.thinking span:nth-child(2) { animation-delay: 0.15s; }
.thinking span:nth-child(3) { animation-delay: 0.3s; }
@keyframes blink { 0%, 75%, 100% { opacity: 0.25; } 35% { opacity: 1; } }
@media (max-width: 860px) {
  .messages { padding: 26px 0 18px; }
  .messages-inner { width: calc(100% - 32px); padding: 0 8px; }
  .scroll-rail { right: 3px; }
}
@media (max-width: 480px) {
  .messages-inner { width: calc(100% - 20px); padding: 0 2px; }
  .interaction-card, .notice-line, .intent-line { margin-left: 30px; }
}
</style>
