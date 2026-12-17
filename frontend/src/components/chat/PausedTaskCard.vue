<script setup lang="ts">
import { nextTick, ref, watch } from 'vue'
import type { PausedTask } from '../../types/chat'

const props = withDefaults(
  defineProps<{
    task: PausedTask
    busy?: boolean
  }>(),
  { busy: false },
)

const emit = defineEmits<{
  resume: []
  resumeNote: [note: string]
  discard: []
}>()

const showNote = ref(false)
const note = ref('')
const noteInput = ref<HTMLInputElement | null>(null)
const confirmingDiscard = ref(false)

watch(
  () => props.task.task_id,
  () => {
    showNote.value = false
    note.value = ''
    confirmingDiscard.value = false
  },
)

watch(
  () => props.busy,
  (busy) => {
    if (busy) confirmingDiscard.value = false
  },
)

function continueTask() {
  if (props.busy) return
  emit('resume')
}

async function openNote() {
  if (props.busy) return
  showNote.value = true
  await nextTick()
  noteInput.value?.focus()
}

function sendNote() {
  const value = note.value.trim()
  if (props.busy || !value) return
  emit('resumeNote', value)
  showNote.value = false
  note.value = ''
}

function discardTask() {
  if (props.busy) return
  if (!confirmingDiscard.value) {
    confirmingDiscard.value = true
    return
  }
  confirmingDiscard.value = false
  emit('discard')
}
</script>

<template>
  <section class="paused-card" aria-label="已暂停的任务">
    <div class="paused-card-row">
      <p class="paused-card-title">已暂停：{{ task.origin_text }}</p>
      <div class="paused-card-actions">
        <button
          type="button"
          class="paused-card-button primary"
          :disabled="busy"
          @click="continueTask"
        >
          继续
        </button>
        <button
          type="button"
          class="paused-card-button"
          :disabled="busy"
          @click="openNote"
        >
          其他
        </button>
        <button
          type="button"
          class="paused-card-button discard"
          :class="{ confirm: confirmingDiscard }"
          :disabled="busy"
          @click="discardTask"
        >
          {{ confirmingDiscard ? '确认放弃' : '放弃' }}
        </button>
      </div>
    </div>
    <div v-if="showNote" class="paused-card-note">
      <input
        ref="noteInput"
        v-model="note"
        type="text"
        :disabled="busy"
        placeholder="补充一句再继续，例如：天气不好，改成室内"
        aria-label="继续任务的补充说明"
        @keydown.enter.prevent="sendNote"
      />
      <button
        type="button"
        class="paused-card-button primary"
        :disabled="busy || !note.trim()"
        @click="sendNote"
      >
        发送
      </button>
    </div>
  </section>
</template>

<style scoped>
.paused-card {
  width: min(var(--app-content-max), calc(100% - 48px));
  margin: 0 auto 8px;
  padding: 12px 14px;
  border: 1px solid var(--app-border);
  border-radius: var(--app-radius-xl);
  background: var(--app-bg-card);
  box-shadow: var(--app-shadow-md);
}
.paused-card-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}
.paused-card-title {
  min-width: 0;
  margin: 0;
  overflow: hidden;
  color: var(--app-text-primary);
  font-size: 12px;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.paused-card-actions,
.paused-card-note {
  display: flex;
  align-items: center;
  gap: 6px;
}
.paused-card-note {
  margin-top: 10px;
}
.paused-card-note input {
  min-width: 0;
  flex: 1;
  padding: 7px 9px;
  border: 1px solid var(--app-border);
  border-radius: var(--app-radius-md);
  outline: none;
  background: var(--app-bg-content);
  color: var(--app-text-primary);
  font: inherit;
  font-size: 12px;
}
.paused-card-note input:focus {
  border-color: var(--app-border-strong, var(--app-border));
}
.paused-card-button {
  padding: 5px 9px;
  border-radius: var(--app-radius-md);
  background: transparent;
  color: var(--app-text-secondary);
  font-size: 11px;
  white-space: nowrap;
}
.paused-card-button:hover:not(:disabled) {
  background: var(--app-bg-hover);
  color: var(--app-text-primary);
}
.paused-card-button.primary {
  color: var(--app-text-primary);
  font-weight: 500;
}
.paused-card-button.discard { color: var(--app-text-tertiary); }
.paused-card-button.discard.confirm { color: var(--app-error); }
.paused-card-button:disabled {
  cursor: not-allowed;
  opacity: 0.42;
}
@media (max-width: 860px) {
  .paused-card { width: calc(100% - 32px); }
}
@media (max-width: 480px) {
  .paused-card { width: calc(100% - 20px); }
  .paused-card-row { align-items: flex-start; flex-direction: column; }
}
</style>
