<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { ChevronDown } from '@lucide/vue'
import type { Artifact, ToolStep } from '../../types/chat'
import ArtifactCard from '../cards/ArtifactCard.vue'
import ToolNode from './ToolNode.vue'

const props = withDefaults(defineProps<{
  steps: ToolStep[]
  locked: Record<string, number>
  busy?: boolean
}>(), {
  busy: false,
})
const emit = defineEmits<{
  lock: [{ artifact_id: string; item_index: number }]
  party: [{ artifact_id: string; travelers: number; room_type: string }]
  'route-choice': [{ artifact_id: string; route_index: number; order: string[] }]
  'route-retry': [{ artifact_id: string }]
  save: [{ artifact_id: string }]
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
const hasRunning = computed(() => props.steps.some((step) => step.status === 'RUNNING'))
const inlineArtifacts = computed(() => {
  const seen = new Set<string>()
  return props.steps.flatMap((step) => {
    const artifact = step.artifact
    if (!artifact || artifact.renderer !== 'itinerary' || seen.has(artifact.id)) return []
    seen.add(artifact.id)
    return [artifact]
  })
})
const expanded = ref(false)
watch(hasRunning, (running) => {
  expanded.value = running
}, { immediate: true })

const summary = computed(() => {
  const totalMs = (roots.value.length ? roots.value : props.steps)
    .reduce((total, step) => total + (step.durationMs || 0), 0)
  const base = `已调用 ${props.steps.length} 个工具`
  if (totalMs <= 0) return base
  if (totalMs < 1000) return `${base} · ${Math.round(totalMs)} 毫秒`
  return `${base} · ${(totalMs / 1000).toFixed(1)} 秒`
})
</script>

<template>
  <div class="tool-steps">
    <button
      type="button"
      class="tool-steps-toggle"
      :aria-expanded="expanded"
      @click="expanded = !expanded"
    >
      <ChevronDown :size="13" :class="{ open: expanded }" />
      <span>{{ summary }}</span>
    </button>
    <ArtifactCard
      v-for="artifact in inlineArtifacts"
      :key="artifact.id"
      class="inline-artifact"
      :artifact="artifact"
      :locked-index="locked[artifact.id]"
      :busy="busy"
      @lock="emit('lock', $event)"
      @party="emit('party', $event)"
      @route-choice="emit('route-choice', $event)"
      @route-retry="emit('route-retry', $event)"
      @save="emit('save', $event)"
      @map="emit('map', $event)"
      @open="emit('open', $event)"
      @refresh="emit('refresh', $event)"
    />
    <div v-show="expanded" class="tool-steps-body">
      <ToolNode
        v-for="step in roots"
        :key="step.callId"
        :step="step"
        :children-by-parent="childrenByParent"
        :locked="locked"
        @lock="emit('lock', $event)"
        @party="emit('party', $event)"
        @route-choice="emit('route-choice', $event)"
        @map="emit('map', $event)"
        @open="emit('open', $event)"
        @refresh="emit('refresh', $event)"
      />
    </div>
  </div>
</template>

<style scoped>
.tool-steps { margin: 0 0 8px; }
.tool-steps-toggle {
  display: inline-flex;
  min-height: 28px;
  align-items: center;
  gap: 6px;
  padding: 3px 0;
  background: transparent;
  color: var(--app-text-tertiary);
  font-size: 11px;
  text-align: left;
}
.tool-steps-toggle:hover { color: var(--app-text-secondary); }
.tool-steps-toggle svg { transition: transform var(--app-dur-fast) var(--app-ease); }
.tool-steps-toggle svg.open { transform: rotate(180deg); }
.tool-steps-body { margin-top: 2px; }
.inline-artifact { margin: 4px 0 8px 19px; }
</style>
