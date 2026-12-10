<script setup lang="ts">
import { ref } from 'vue'
import { Check, Copy, UserRound } from '@lucide/vue'
import { formatMessageTime } from '../../utils/time'

const props = defineProps<{ text: string; initial?: string; createdAt?: string }>()
const copied = ref(false)

async function copy() {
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
  <article class="user-message">
    <div class="user-content">
      <div class="user-bubble">{{ text }}</div>
      <div class="user-meta">
        <time v-if="createdAt">{{ formatMessageTime(createdAt) }}</time>
        <button type="button" :aria-label="copied ? '已复制' : '复制消息'" @click="copy">
          <Check v-if="copied" :size="12" />
          <Copy v-else :size="12" />
          <span>{{ copied ? '已复制' : '复制' }}</span>
        </button>
      </div>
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
.user-meta button { display: inline-flex; align-items: center; gap: 3px; padding: 2px 3px; background: transparent; color: var(--app-text-tertiary); font-size: 9px; }
.user-meta button:hover { color: var(--app-text-secondary); }
@media (max-width: 520px) {
  .user-content { max-width: calc(88% - 33px); }
}
</style>
