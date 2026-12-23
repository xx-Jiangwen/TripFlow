<script setup lang="ts">
import { ref } from 'vue'
import { Check, Copy, RotateCcw, Sparkles } from '@lucide/vue'
import MarkdownCard from '../cards/MarkdownCard.vue'
import { formatMessageTime } from '../../utils/time'

const props = defineProps<{ text: string; createdAt?: string; retryText?: string }>()
const emit = defineEmits<{ retry: [text: string] }>()
const copied = ref(false)

async function copy() {
  if (!props.text) return
  try {
    await navigator.clipboard.writeText(props.text)
    copied.value = true
    window.setTimeout(() => (copied.value = false), 1400)
  } catch {
    copied.value = false
  }
}
</script>

<template>
  <article class="assistant-message">
    <div class="assistant-avatar" aria-hidden="true"><Sparkles :size="13" /></div>
    <div class="assistant-body">
      <header>
        <strong>TripFlow</strong><span>旅行助手</span>
        <slot name="header-extra" />
      </header>
      <slot />
      <MarkdownCard v-if="text" :markdown="text" />
      <div v-if="text || createdAt" class="assistant-meta">
        <time v-if="createdAt">{{ formatMessageTime(createdAt) }}</time>
        <button v-if="text" type="button" :aria-label="copied ? '已复制' : '复制回答'" @click="copy">
          <Check v-if="copied" :size="12" />
          <Copy v-else :size="12" />
          <span>{{ copied ? '已复制' : '复制' }}</span>
        </button>
        <button
          v-if="text && retryText"
          type="button"
          aria-label="重新生成回答"
          @click="emit('retry', retryText)"
        >
          <RotateCcw :size="12" />
          <span>重试</span>
        </button>
      </div>
    </div>
  </article>
</template>

<style scoped>
.assistant-message { display: flex; align-items: flex-start; gap: 10px; margin: 0 0 12px; }
.assistant-avatar {
  display: grid;
  width: 24px;
  height: 24px;
  flex: none;
  place-items: center;
  border-radius: 50%;
  background: #232536;
  color: #fff;
}
.assistant-body { min-width: 0; flex: 1; padding-top: 1px; }
.assistant-body header { display: flex; align-items: baseline; gap: 7px; margin-bottom: 7px; }
.assistant-body header strong { font-size: 13px; font-weight: 600; }
.assistant-body header span { color: var(--app-text-tertiary); font-size: 11px; }
.assistant-meta { display: flex; align-items: center; gap: 8px; min-height: 22px; margin-top: 4px; color: var(--app-text-tertiary); font-size: 9px; }
.assistant-meta button { display: inline-flex; align-items: center; gap: 3px; padding: 2px 3px; background: transparent; color: var(--app-text-tertiary); font-size: 9px; }
.assistant-meta button:hover { color: var(--app-text-secondary); }
</style>
