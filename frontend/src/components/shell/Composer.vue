<script setup lang="ts">
import { computed, nextTick, ref } from 'vue'
import { ArrowUp, ChevronDown, Plug, Square } from '@lucide/vue'

interface PluginChoice {
  id: string
  name: string
  enabled: boolean
  connected?: boolean
  requires_auth?: boolean
}

const props = withDefaults(
  defineProps<{
    modelValue: string
    busy?: boolean
    plugins?: PluginChoice[]
    placeholder?: string
    compact?: boolean
  }>(),
  {
    busy: false,
    plugins: () => [],
    placeholder: '想去哪里？告诉我日期、人数和偏好',
    compact: false,
  },
)
const emit = defineEmits<{
  'update:modelValue': [value: string]
  send: [value: string]
  stop: []
}>()

const input = ref<HTMLTextAreaElement | null>(null)
const slashOpen = ref(false)
const enabledPlugins = computed(() => props.plugins.filter(
  (plugin) => plugin.enabled && (!plugin.requires_auth || plugin.connected),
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
  if (!value || props.busy) return
  slashOpen.value = false
  emit('send', value)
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
  <div class="composer-shell" :class="{ compact }">
    <div class="composer">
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
              type="button"
              class="send"
              :class="{ stop: busy }"
              :disabled="!busy && !modelValue.trim()"
              :aria-label="busy ? '停止生成' : '发送'"
              @click="busy ? emit('stop') : send()"
            >
              <Square v-if="busy" :size="12" fill="currentColor" />
              <ArrowUp v-else :size="17" />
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
}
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
.composer-shell.compact .composer { width: min(var(--app-content-max), calc(100% - 32px)); }
.composer-shell.compact .composer-box { min-height: 92px; padding-top: 14px; }
.composer-shell.compact .hint { display: none; }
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
