<script setup lang="ts">
import { PanelRightClose } from '@lucide/vue'
import type { Artifact } from '../../types/chat'
import ArtifactCard from '../cards/ArtifactCard.vue'

defineProps<{ artifact: Artifact; lockedIndex?: number }>()
const emit = defineEmits<{
  close: []
  lock: [{ artifact_id: string; item_index: number }]
  map: [artifact: Artifact]
  refresh: [artifact: Artifact]
}>()
</script>

<template>
  <aside class="artifact-panel" aria-label="结果预览">
    <header>
      <div>
        <span>RESULT PREVIEW</span>
        <h2>{{ artifact.title }}</h2>
        <p>{{ artifact.provenance?.plugin || 'TripFlow' }} · {{ artifact.renderer }}</p>
      </div>
      <button type="button" class="icon-button" aria-label="关闭结果预览" @click="emit('close')">
        <PanelRightClose :size="16" />
      </button>
    </header>
    <div class="artifact-panel-body">
      <ArtifactCard
        class="panel-artifact"
        :artifact="artifact"
        :locked-index="lockedIndex"
        hide-header
        @lock="emit('lock', $event)"
        @map="emit('map', $event)"
        @refresh="emit('refresh', $event)"
      />
    </div>
  </aside>
</template>

<style scoped>
.artifact-panel {
  display: flex;
  width: clamp(300px, 34vw, var(--app-detail-w));
  flex: none;
  flex-direction: column;
  overflow: hidden;
  border-left: 1px solid var(--app-border-subtle);
  background: var(--app-bg-content);
}
header { display: flex; flex: none; align-items: flex-start; justify-content: space-between; gap: 12px; padding: 16px 14px 12px; border-bottom: 1px solid var(--app-border-subtle); }
header > div { min-width: 0; }
header span { color: var(--app-brand-deep); font-size: 9px; font-weight: 600; letter-spacing: .1em; }
h2 { margin: 4px 0; overflow: hidden; font-size: 14px; font-weight: 600; text-overflow: ellipsis; white-space: nowrap; }
header p { margin: 0; overflow: hidden; color: var(--app-text-tertiary); font-size: 10px; text-overflow: ellipsis; white-space: nowrap; }
.artifact-panel-body { min-height: 0; flex: 1; overflow-y: auto; padding: 14px; }
.panel-artifact { margin: 0; border: 0; background: transparent; }
.panel-artifact :deep(.artifact-content) { padding: 0; }
.panel-artifact :deep(.markdown-card) { padding: 0; font-size: 13.5px; line-height: 1.72; }
.panel-artifact :deep(.flight-row), .panel-artifact :deep(.hotel-row) { padding-block: 14px; }
@media (max-width: 860px) {
  .artifact-panel { position: fixed; z-index: 70; inset: 0; width: 100%; }
}
</style>
