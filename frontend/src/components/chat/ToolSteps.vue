<script setup lang="ts">
import { computed } from 'vue'
import type { Artifact, ToolStep } from '../../types/chat'
import ToolNode from './ToolNode.vue'

const props = defineProps<{ steps: ToolStep[]; locked: Record<string, number> }>()
const emit = defineEmits<{
  lock: [{ artifact_id: string; item_index: number }]
  map: [artifact: Artifact]
  open: [artifact: Artifact]
  refresh: [artifact: Artifact]
}>()
const childrenByParent = computed(() => {
  const out: Record<string, ToolStep[]> = {}
  for (const step of props.steps) {
    if (!step.parentCallId) continue
    ;(out[step.parentCallId] ||= []).push(step)
  }
  return out
})
const roots = computed(() => {
  const ids = new Set(props.steps.map((step) => step.callId))
  return props.steps.filter((step) => !step.parentCallId || !ids.has(step.parentCallId))
})
</script>

<template>
  <div class="tool-steps">
    <ToolNode
      v-for="step in roots"
      :key="step.callId"
      :step="step"
      :children-by-parent="childrenByParent"
      :locked="locked"
      @lock="emit('lock', $event)"
      @map="emit('map', $event)"
      @open="emit('open', $event)"
      @refresh="emit('refresh', $event)"
    />
  </div>
</template>

<style scoped>
.tool-steps { margin: -2px 0 11px 34px; }
</style>
