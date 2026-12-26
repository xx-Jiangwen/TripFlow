<script setup lang="ts">
import { computed } from 'vue'
import { PanelRightOpen, Save } from '@lucide/vue'
import type { Artifact } from '../../types/chat'

const props = withDefaults(defineProps<{
  artifact: Artifact
  busy?: boolean
}>(), {
  busy: false,
})
const emit = defineEmits<{
  open: [artifact: Artifact]
  save: [{ artifact_id: string }]
}>()

const dayCount = computed(() => {
  const days = props.artifact.data?.days
  return Array.isArray(days) ? days.length : 0
})
const canSave = computed(() => (
  props.artifact.renderer === 'itinerary'
  && props.artifact.provenance?.stage !== 'attraction'
))
</script>

<template>
  <section class="itinerary-summary-bar" aria-label="行程摘要">
    <div class="itinerary-summary-copy">
      <strong>{{ artifact.title || '行程' }}</strong>
      <span v-if="dayCount"> · {{ dayCount }} 天</span>
    </div>
    <div class="itinerary-summary-actions">
      <button
        type="button"
        class="itinerary-summary-open"
        :aria-label="`打开行程：${artifact.title || '行程'}`"
        @click="emit('open', artifact)"
      >
        <PanelRightOpen :size="14" aria-hidden="true" />
        打开行程
      </button>
      <button
        v-if="canSave"
        type="button"
        class="itinerary-summary-save"
        :disabled="busy"
        @click="emit('save', { artifact_id: artifact.id })"
      >
        <Save :size="14" aria-hidden="true" />
        保存到我的行程
      </button>
    </div>
  </section>
</template>

<style scoped>
.itinerary-summary-bar {
  display: flex;
  min-width: 0;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  margin: 6px 0 8px;
  padding: 9px 10px;
  border: 1px solid var(--app-border-subtle);
  border-radius: var(--app-radius-xl);
  background: var(--app-bg-card);
}
.itinerary-summary-copy {
  min-width: 0;
  overflow: hidden;
  color: var(--app-text-primary);
  font-size: 12px;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.itinerary-summary-copy strong { font-weight: 650; }
.itinerary-summary-copy span { color: var(--app-text-tertiary); }
.itinerary-summary-actions { display: inline-flex; flex: none; gap: 5px; }
.itinerary-summary-actions button {
  display: inline-flex;
  min-height: 30px;
  align-items: center;
  gap: 4px;
  padding: 0 9px;
  border-radius: var(--app-radius-lg);
  font-size: 11px;
  font-weight: 600;
  white-space: nowrap;
}
.itinerary-summary-open { background: var(--app-bg-hover); color: var(--app-text-secondary); }
.itinerary-summary-save { background: var(--app-brand-soft); color: var(--app-brand-deep); }
.itinerary-summary-actions button:disabled { opacity: .5; cursor: not-allowed; }
@media (max-width: 480px) {
  .itinerary-summary-bar { align-items: stretch; flex-direction: column; }
  .itinerary-summary-actions { display: grid; grid-template-columns: 1fr 1fr; }
  .itinerary-summary-actions button { justify-content: center; }
}
</style>
