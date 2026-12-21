<script setup lang="ts">
import { computed, nextTick, ref } from 'vue'
import { ArrowUp, ChevronDown, Plug, Square } from '@lucide/vue'
import type { QueuedMessage } from '../../stores/queue'
import type { ChatItem } from '../../types/chat'
import DecisionCard from '../chat/DecisionCard.vue'

interface PluginChoice {
  id: string
  name: string
  enabled: boolean
  connected?: boolean
  requires_auth?: boolean
}

type NeedInputQuestion = Extract<ChatItem, { kind: 'need_input' }>
interface DecisionOption {
  value: string
  label: string
  description?: string
}

const props = withDefaults(
  defineProps<{
    modelValue: string
    busy?: boolean
    plugins?: PluginChoice[]
    queued?: QueuedMessage[]
    placeholder?: string
    question?: NeedInputQuestion | null
  }>(),
  {
    busy: false,
    plugins: () => [],
    queued: () => [],
    placeholder: '想去哪里？告诉我日期、人数和偏好',
    question: null,
  },
)
const emit = defineEmits<{
  'update:modelValue': [value: string]
  send: [value: string]
  stop: []
  'queue-edit': [value: { id: string; text: string }]
  'queue-delete': [id: string]
  'queue-pause-insert': [item: QueuedMessage]
  'queue-send-now': [item: QueuedMessage]
  answer: [value: string]
  dismiss: []
}>()

const input = ref<HTMLTextAreaElement | null>(null)
const slashOpen = ref(false)
const editingId = ref<string | null>(null)
const editingText = ref('')
const enabledPlugins = computed(() => props.plugins.filter(
  (plugin) => plugin.enabled && (!plugin.requires_auth || plugin.connected),
))

const questionOptions = computed<DecisionOption[]>(() => (
  props.question?.options.map((option) => {
    const separator = option.indexOf('｜')
    if (separator < 0) return { value: option, label: option }
    return {
      value: option,
      label: option.slice(0, separator),
      description: option.slice(separator + 1),
    }
  }) || []
))

function resize() {
  const element = input.value
  if (!element) return
  element.style.height = 'auto'
  element.style.height = `${Math.min(element.scrollHeight, 252)}px`
}

function update(event: Event) {
  const value = (event.target as HTMLTextAreaElement).value
  emit('update:modelValue', value)
  slashOpen.value = value.endsWith('/')
  nextTick(resize)
}

function keydown(event: KeyboardEvent) {
  if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) {
    event.preventDefault()
    send()
  }
  if (event.key === 'Escape') slashOpen.value = false
}

function send() {
  const value = props.modelValue.trim()
  if (!value) return
  slashOpen.value = false
  emit('send', value)
}

function startEdit(item: QueuedMessage) {
  editingId.value = item.id
  editingText.value = item.text
}

function saveEdit() {
  if (!editingId.value || !editingText.value.trim()) return
  emit('queue-edit', { id: editingId.value, text: editingText.value })
  editingId.value = null
  editingText.value = ''
}

function cancelEdit() {
  editingId.value = null
  editingText.value = ''
}

function insertPlugin(name: string) {
  const next = props.modelValue.replace(/\/$/, `@${name} `)
  emit('update:modelValue', next)
  slashOpen.value = false
  nextTick(() => input.value?.focus())
}

function focus() {
  input.value?.focus()
}

defineExpose({ focus })
</script>

<template>
  <div class="composer-shell">
    <div class="composer" :class="{ 'has-question': question }">
      <div v-if="queued.length" class="queued-list">
        <p>已排队 · {{ queued.length }}</p>
        <div v-for="item in queued" :key="item.id" class="queued-item">
          <template v-if="editingId === item.id">
            <input
              v-model="editingText"
              aria-label="编辑排队消息"
              @keydown.enter.prevent="saveEdit"
              @keydown.esc="cancelEdit"
            />
            <button type="button" class="queued-action primary" @click="saveEdit">保存</button>
            <button type="button" class="queued-action" @click="cancelEdit">取消</button>
          </template>
          <template v-else>
            <span>{{ item.text }}</span>
            <button type="button" class="queued-action" @click="startEdit(item)">编辑</button>
            <button type="button" class="queued-action" @click="emit('queue-delete', item.id)">删除</button>
            <button
              type="button"
              class="queued-action"
              @click="emit('queue-pause-insert', item)"
            >
              暂停并插入
            </button>
            <button type="button" class="queued-action primary" @click="emit('queue-send-now', item)">立即发送</button>
          </template>
        </div>
      </div>
      <DecisionCard
        v-if="question"
        class="composer-question"
        :question="question.question"
        :options="questionOptions"
        :input-type="question.inputType"
        :min="question.min"
        :max="question.max"
        @answer="emit('answer', $event)"
        @dismiss="emit('dismiss')"
      />
      <div class="composer-box">
        <div class="input-wrap">
          <textarea
            ref="input"
            :value="modelValue"
            rows="1"
            :placeholder="placeholder"
            aria-label="给 TripFlow 发消息"
            @input="update"
            @keydown="keydown"
          />
        </div>
        <div v-if="slashOpen" class="slash-menu">
          <p>插入插件</p>
          <button v-for="plugin in enabledPlugins" :key="plugin.id" type="button" @click="insertPlugin(plugin.name)">
            <Plug :size="13" /> {{ plugin.name }}
          </button>
          <span v-if="!enabledPlugins.length">还没有启用的插件</span>
        </div>
        <div class="composer-toolbar">
          <div class="left-tools">
            <button type="button" class="tool-button" title="插入插件" @click="slashOpen = !slashOpen">
              <Plug :size="15" />
              <span>插件</span>
              <ChevronDown :size="12" />
            </button>
          </div>
          <div class="right-tools">
            <span class="hint">Enter 发送 · Shift+Enter 换行</span>
            <button
              v-if="!busy"
              type="button"
              class="send"
              :disabled="!modelValue.trim()"
              aria-label="发送"
              @click="send()"
            >
              <ArrowUp :size="17" />
            </button>
            <button
              v-else
              type="button"
              class="send stop"
              aria-label="停止生成"
              @click="emit('stop')"
            >
              <Square :size="12" fill="currentColor" />
            </button>
          </div>
        </div>
      </div>
    </div>
    <p class="disclaimer">内容由 AI 生成，请核实重要信息</p>
  </div>
</template>

<style scoped>
.composer-shell { flex: none; padding-bottom: 14px; }
.composer {
  width: min(var(--app-content-max), calc(100% - 48px));
  margin: 0 auto;
  padding: 2px;
  border-radius: var(--app-radius-4xl);
  background: var(--app-bg-input-slot);
  box-shadow: var(--app-shadow-float);
  container-type: inline-size;
}
.composer.has-question {
  padding: 0;
  background: transparent;
}
.composer.has-question > .composer-question {
  width: 100%;
  border-radius: 22px 22px 0 0;
  border-bottom-color: var(--app-border-subtle);
  background: var(--app-bg-content);
  box-shadow: none;
}
.composer.has-question > .composer-question + .composer-box {
  border-top: 0;
  border-radius: 0 0 22px 22px;
}
.queued-list {
  display: grid;
  gap: 4px;
  padding: 10px 14px 8px;
  border-bottom: 1px solid var(--app-border);
}
.queued-list > p { margin: 0 4px 2px; color: var(--app-text-tertiary); font-size: 10px; }
.queued-item {
  display: grid;
  grid-template-columns: minmax(0, 1fr) auto auto auto auto;
  align-items: center;
  gap: 7px;
  padding: 4px;
  color: var(--app-text-secondary);
  font-size: 11px;
}
.queued-item > span { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.queued-item input {
  min-width: 0;
  padding: 5px 7px;
  border: 1px solid var(--app-border);
  border-radius: var(--app-radius-md);
  outline: none;
  background: var(--app-bg-content);
  color: var(--app-text-primary);
  font: inherit;
}
.queued-action {
  padding: 4px 6px;
  border-radius: var(--app-radius-md);
  background: transparent;
  color: var(--app-text-tertiary);
  font-size: 10px;
  white-space: nowrap;
}
.queued-action:hover { background: var(--app-bg-hover); color: var(--app-text-primary); }
.queued-action.primary { color: var(--app-text-primary); font-weight: 500; }
.composer-box {
  position: relative;
  display: flex;
  min-height: 129px;
  flex-direction: column;
  padding: 20px 18px 12px;
  border: 1px solid var(--app-border);
  border-radius: 22px;
  background: var(--app-bg-content);
}
.input-wrap { flex: 1; }
textarea {
  width: 100%;
  height: 40px;
  max-height: 252px;
  padding: 0;
  resize: none;
  overflow-y: auto;
  border: 0;
  outline: 0;
  background: transparent;
  color: var(--app-text-primary);
  font: 14px/22px var(--app-font);
}
textarea:focus,
textarea:focus-visible {
  outline: 0;
  box-shadow: none;
}
textarea::placeholder { color: var(--app-text-tertiary); }
.composer-toolbar { display: flex; height: 32px; align-items: center; justify-content: space-between; gap: 8px; margin-top: 14px; }
.left-tools, .right-tools { display: flex; align-items: center; gap: 8px; }
.tool-button { display: inline-flex; height: 28px; align-items: center; gap: 5px; padding: 0 8px; border-radius: var(--app-radius-lg); background: transparent; color: var(--app-text-tertiary); font-size: 11px; }
.tool-button:hover { background: var(--app-bg-hover); color: var(--app-text-secondary); }
.hint { color: var(--app-text-tertiary); font-size: 10px; }
.send { display: grid; width: 30px; height: 30px; place-items: center; border-radius: 50%; background: var(--app-bg-strong); color: var(--app-text-inverse); transition: opacity var(--app-dur-fast) var(--app-ease), transform var(--app-dur-fast) var(--app-ease); }
.send:disabled { opacity: 0.32; }
.send:active:not(:disabled) { transform: scale(0.94); }
.send.stop { color: var(--app-bg-strong); background: var(--app-text-primary); }
.disclaimer { height: 22px; margin: 2px 0 0; color: var(--app-text-tertiary); font-size: 11px; line-height: 22px; text-align: center; }
.slash-menu { position: absolute; bottom: 55px; left: 10px; z-index: 20; display: grid; min-width: 220px; gap: 2px; padding: 7px; border: 1px solid var(--app-border); border-radius: var(--app-radius-xl); background: var(--app-bg-card); box-shadow: var(--app-shadow-md); }
.slash-menu p { margin: 3px 7px 5px; color: var(--app-text-tertiary); font-size: 10px; }
.slash-menu button { display: flex; align-items: center; gap: 7px; padding: 7px; border-radius: var(--app-radius-lg); background: transparent; text-align: left; font-size: 12px; }
.slash-menu button:hover { background: var(--app-bg-hover); }
.slash-menu span { padding: 8px; color: var(--app-text-tertiary); font-size: 11px; }
@container (max-width: 420px) {
  .hint { display: none; }
}
@media (max-width: 860px) {
  .composer { width: calc(100% - 32px); }
  .composer-box { min-height: 116px; }
  .hint { display: none; }
  .composer-shell { padding-bottom: max(14px, env(safe-area-inset-bottom)); }
}
@media (max-width: 480px) {
  .composer { width: calc(100% - 20px); }
  .composer-box { padding-inline: 14px; }
}
</style>
