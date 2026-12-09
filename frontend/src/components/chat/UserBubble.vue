<script setup lang="ts">
defineProps<{ text: string }>()
</script>

<template>
  <article class="user-message">
    <div class="user-bubble">{{ text }}</div>
  </article>
</template>

<style scoped>
.user-message { display: flex; justify-content: flex-end; margin: 0 0 28px; }
.user-bubble {
  max-width: min(72%, 620px);
  padding: 8px 12px;
  border-radius: var(--app-radius-2xl);
  background: var(--app-bg-bubble);
  color: var(--app-text-primary);
  line-height: 1.6;
  overflow-wrap: anywhere;
  white-space: pre-wrap;
}
@media (max-width: 520px) {
  .user-bubble { max-width: 88%; }
}
</style>
