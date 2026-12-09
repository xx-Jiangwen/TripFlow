<script setup lang="ts">
defineProps<{ message: string; tone?: 'neutral' | 'error' }>()
</script>

<template>
  <Transition name="toast">
    <div v-if="message" class="toast" :class="tone || 'neutral'" role="status">{{ message }}</div>
  </Transition>
</template>

<style scoped>
.toast { position: fixed; z-index: 200; bottom: 28px; left: 50%; max-width: min(420px, calc(100vw - 32px)); padding: 8px 12px; transform: translateX(-50%); border: 1px solid var(--app-border); border-radius: var(--app-radius-xl); background: var(--app-bg-card); color: var(--app-text-secondary); box-shadow: var(--app-shadow-md); font-size: 11px; }
.toast.error { color: var(--app-error); }
.toast-enter-active, .toast-leave-active { transition: opacity var(--app-dur-fast) var(--app-ease), transform var(--app-dur-fast) var(--app-ease); }
.toast-enter-from, .toast-leave-to { opacity: 0; transform: translate(-50%, 5px); }
</style>
