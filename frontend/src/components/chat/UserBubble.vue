<script setup lang="ts">
import { nextTick, ref } from 'vue'
import { Check, Copy, Pencil, RotateCcw, UserRound } from '@lucide/vue'
import { formatMessageTime } from '../../utils/time'

const props = defineProps<{
  text: string
  initial?: string
  createdAt?: string
  disabled?: boolean
}>()
const emit = defineEmits<{ retry: []; edit: [text: string] }>()
const copied = ref(false)
const editing = ref(false)
const editText = ref('')
const editInput = ref<HTMLTextAreaElement | null>(null)

async function copy() {
  try {
    await navigator.clipboard.writeText(props.text)
    copied.value = true
    window.setTimeout(() => (copied.value = false), 1400)
  } catch {
    copied.value = false
  }
}

function retry() {
  if (props.disabled) return
  emit('retry')
}

async function startEdit() {
  if (props.disabled) return
  editText.value = props.text
  editing.value = true
  await nextTick()
  const input = editInput.value
  if (input) {
    input.focus()
    input.setSelectionRange(input.value.length, input.value.length)
  }
}

function cancelEdit() {
  editing.value = false
  editText.value = ''
}

function submitEdit() {
  const value = editText.value.trim()
  if (!value || props.disabled) return
  if (value === props.text.trim()) {
    cancelEdit()
    return
  }
  editing.value = false
  editText.value = ''
  emit('edit', value)
}
</script>

<template>
  <article class="user-message">
    <div class="user-content" :class="{ editing }">
      <template v-if="editing">
        <div class="user-edit">
          <textarea
            ref="editInput"
            v-model="editText"
            class="user-edit-input"
            rows="3"
            aria-label="编辑消息"
            :disabled="disabled"
            @keydown.esc.stop.prevent="cancelEdit"
            @keydown.meta.enter.prevent="submitEdit"
            @keydown.ctrl.enter.prevent="submitEdit"
          />
          <div class="user-edit-actions">
            <button type="button" class="edit-cancel" :disabled="disabled" @click="cancelEdit">
              取消
            </button>
            <button
              type="button"
              class="edit-submit"
              :disabled="disabled || !editText.trim()"
              @click="submitEdit"
            >
              保存并发送
            </button>
          </div>
        </div>
      </template>
      <template v-else>
        <div class="user-bubble">{{ text }}</div>
        <div class="user-meta">
          <time v-if="createdAt">{{ formatMessageTime(createdAt) }}</time>
          <button type="button" :aria-label="copied ? '已复制' : '复制消息'" @click="copy">
            <Check v-if="copied" :size="12" />
            <Copy v-else :size="12" />
            <span>{{ copied ? '已复制' : '复制' }}</span>
          </button>
          <button
            type="button"
            class="meta-icon"
            title="将对话及产物回退到此消息前"
            aria-label="重试"
            :disabled="disabled"
            @click="retry"
          >
            <RotateCcw :size="12" />
          </button>
          <button
            type="button"
            class="meta-icon"
            title="编辑"
            aria-label="编辑"
            :disabled="disabled"
            @click="startEdit"
          >
            <Pencil :size="12" />
          </button>
        </div>
      </template>
    </div>
    <div class="user-avatar" aria-hidden="true">
      <span v-if="initial">{{ initial }}</span>
      <UserRound v-else :size="13" />
    </div>
  </article>
</template>

<style scoped>
.user-message { display: flex; align-items: flex-start; justify-content: flex-end; gap: 9px; margin: 0 0 28px; }
.user-content { display: flex; min-width: 0; max-width: min(72%, 620px); flex-direction: column; align-items: flex-end; }
.user-content.editing { width: min(72vw, 620px); max-width: min(78%, 620px); }
.user-bubble {
  max-width: 100%;
  padding: 8px 12px;
  border-radius: var(--app-radius-2xl);
  background: var(--app-bg-bubble);
  color: var(--app-text-primary);
  line-height: 1.6;
  overflow-wrap: anywhere;
  white-space: pre-wrap;
}
.user-avatar {
  display: grid;
  width: 24px;
  height: 24px;
  flex: none;
  place-items: center;
  border-radius: 50%;
  background: linear-gradient(135deg, #0ec8a9, #01c886);
  color: #fff;
  font-size: 10px;
  font-weight: 650;
}
.user-meta { display: flex; align-items: center; gap: 8px; min-height: 20px; margin-top: 3px; color: var(--app-text-tertiary); font-size: 9px; }
.user-meta button { display: inline-flex; align-items: center; justify-content: center; gap: 3px; padding: 2px 3px; background: transparent; color: var(--app-text-tertiary); font-size: 9px; }
.user-meta button:hover:not(:disabled) { color: var(--app-text-secondary); }
.user-meta button:disabled { cursor: not-allowed; opacity: 0.45; }
.user-meta .meta-icon { width: 20px; height: 20px; padding: 0; border-radius: 6px; }
.user-meta .meta-icon:hover:not(:disabled) { background: var(--app-bg-hover); }
.user-edit { width: 100%; padding: 8px; border: 1px solid var(--app-border-solid); border-radius: var(--app-radius-2xl); background: var(--app-bg-card); box-shadow: 0 6px 18px rgba(15, 23, 42, 0.08); box-sizing: border-box; }
.user-edit-input {
  display: block;
  width: 100%;
  min-height: 68px;
  padding: 4px 6px;
  border: 0;
  outline: 0;
  resize: vertical;
  background: transparent;
  color: var(--app-text-primary);
  font: inherit;
  line-height: 1.6;
  box-sizing: border-box;
}
.user-edit-actions { display: flex; justify-content: flex-end; gap: 6px; margin-top: 4px; }
.user-edit-actions button { min-height: 26px; padding: 0 10px; border-radius: var(--app-radius-lg); font-size: 11px; }
.user-edit-actions .edit-cancel { border: 1px solid var(--app-border-solid); background: transparent; color: var(--app-text-secondary); }
.user-edit-actions .edit-cancel:hover:not(:disabled) { background: var(--app-bg-hover); }
.user-edit-actions .edit-submit { border: 1px solid var(--app-brand-deep); background: var(--app-brand-deep); color: #fff; }
.user-edit-actions button:disabled { cursor: not-allowed; opacity: 0.5; }
@media (max-width: 520px) {
  .user-content { max-width: calc(88% - 33px); }
  .user-content.editing { width: min(82vw, 620px); max-width: calc(88% - 33px); }
}
</style>
