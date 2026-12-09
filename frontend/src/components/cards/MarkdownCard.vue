<script setup lang="ts">
import { computed } from 'vue'
import { renderMarkdown } from '../../utils/markdown'

const props = defineProps<{ markdown: string }>()
const html = computed(() => renderMarkdown(props.markdown || ''))
</script>

<template>
  <div class="markdown-card" v-html="html" />
</template>

<style scoped>
.markdown-card {
  font-size: 13px;
  line-height: 1.65;
  overflow-wrap: anywhere;
}

.markdown-card :deep(p) {
  margin: 0 0 0.65em;
}

.markdown-card :deep(p:last-child) {
  margin-bottom: 0;
}

.markdown-card :deep(h1),
.markdown-card :deep(h2),
.markdown-card :deep(h3),
.markdown-card :deep(h4) {
  margin: 1em 0 0.45em;
  font-size: 14px;
  font-weight: 600;
}

.markdown-card :deep(ul),
.markdown-card :deep(ol) {
  margin: 0.35em 0 0.75em;
  padding-left: 1.5em;
}

.markdown-card :deep(code) {
  padding: 1px 4px;
  border-radius: 4px;
  background: var(--app-bg-hover);
  font: 12px var(--app-font-mono);
}

.markdown-card :deep(pre) {
  padding: 10px;
  overflow: auto;
  border: 1px solid var(--app-border-subtle);
  border-radius: var(--app-radius-lg);
  background: var(--app-bg-card);
}

.markdown-card :deep(a) {
  color: var(--app-link);
  text-underline-offset: 2px;
}
</style>
