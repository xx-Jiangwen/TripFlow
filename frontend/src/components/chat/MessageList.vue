<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import { PlugZap, RotateCcw } from '@lucide/vue'
import type { Artifact, ChatItem, ChatState, ToolStep } from '../../types/chat'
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
const userInitial = computed(() => (props.userEmail?.trim()[0] || 'U').toUpperCase())
const retryTextByAssistant = computed(() => {
  const out = new Map<string, string>()
  let latestUser = ''
  for (const item of props.state.feed) {
    if (item.kind === 'user') latestUser = item.text
    else if (item.kind === 'assistant' && latestUser) out.set(item.id, latestUser)
  }
  return out
})

type DisplayItem =
  | { kind: 'item'; item: Exclude<ChatItem, { kind: 'tool' }> }
  | { kind: 'tools'; items: ToolStep[]; key: string }

const displayItems = computed<DisplayItem[]>(() => {
  const out: DisplayItem[] = []
  let tools: ToolStep[] = []
  const flush = () => {
    if (tools.length) out.push({ kind: 'tools', items: tools, key: `tools-${tools[0].callId}` })
    tools = []
  }
  for (const item of props.state.feed) {
    if (item.kind === 'tool') {
      tools.push(item.step)
    } else {
      flush()
      out.push({ kind: 'item', item })
    }
  }
  flush()
  return out
})

watch(
  () => [props.state.feed.length, props.state.busy],
  async () => {
    await nextTick()
    if (scroller.value) scroller.value.scrollTop = scroller.value.scrollHeight
  },
)

function showExpiry(item: ChatItem): boolean {
  if (item.kind !== 'need_input') return false
  return !item.options.length
}
</script>

<template>
  <div ref="scroller" class="messages" aria-live="polite">
    <div class="messages-inner">
      <template v-for="display in displayItems" :key="display.kind === 'tools' ? display.key : display.item.id">
        <ToolSteps
          v-if="display.kind === 'tools'"
          :steps="display.items"
          :locked="locked"
          @lock="emit('lock', $event)"
          @map="emit('map', $event)"
          @open="emit('open', $event)"
          @refresh="emit('refresh', $event)"
        />
        <UserBubble
          v-else-if="display.item.kind === 'user'"
          :text="display.item.text"
          :initial="userInitial"
          :created-at="display.item.createdAt"
        />
        <AssistantMessage
          v-else-if="display.item.kind === 'assistant'"
          :text="display.item.text"
          :created-at="display.item.createdAt"
          :retry-text="retryTextByAssistant.get(display.item.id)"
          @retry="emit('retry', $event)"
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
              :placeholder="`请输入${display.item.field || '补充信息'}…`"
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
      <div v-if="state.busy" class="thinking"><span /><span /><span /></div>
    </div>
  </div>
</template>

<style scoped>
.messages { flex: 1; min-height: 0; overflow-y: auto; padding: 34px 0 24px; }
.messages-inner { width: min(var(--app-content-max), calc(100% - 48px)); margin: 0 auto; padding: 0 18px; }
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
  .messages { padding-top: 26px; }
  .messages-inner { width: calc(100% - 32px); padding: 0 8px; }
}
@media (max-width: 480px) {
  .messages-inner { width: calc(100% - 20px); padding: 0 2px; }
  .interaction-card, .notice-line, .intent-line { margin-left: 30px; }
}
</style>
