<script setup lang="ts">
import { Sparkles } from '@lucide/vue'
import MarkdownCard from '../cards/MarkdownCard.vue'

defineProps<{ text: string }>()
</script>

<template>
  <article class="assistant-message">
    <div class="assistant-avatar" aria-hidden="true"><Sparkles :size="13" /></div>
    <div class="assistant-body">
      <header><strong>TripFlow</strong><span>旅行助手</span></header>
      <MarkdownCard :markdown="text" />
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
</style>
