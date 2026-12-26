<script setup lang="ts">
import {
  MessageSquare,
  PanelRightClose,
  PanelRightOpen,
} from '@lucide/vue'
import type { Artifact, RouteSelection } from '../../types/chat'
import ArtifactCard from '../cards/ArtifactCard.vue'

withDefaults(defineProps<{
  artifact: Artifact
  lockedIndex?: number
  expanded?: boolean
  routeSelection?: RouteSelection | null
  busy?: boolean
}>(), {
  expanded: false,
  routeSelection: null,
  busy: false,
})
const emit = defineEmits<{
  close: []
  'toggle-expand': []
  lock: [{ artifact_id: string; item_index: number }]
  party: [{ artifact_id: string; travelers: number; room_type: string }]
  'route-choice': [{ artifact_id: string; route_index: number; order: string[] }]
  'route-retry': [{ artifact_id: string }]
  save: [{ artifact_id: string }]
  'hotel-choice': [payload: {
    artifact_id: string
    selections: Array<{ stay_key: string; hotel_index: number }>
  }]
  'hotel-select-nights': [{
    artifact_id: string
    stay_key: string
    hotel_index: number
    nights: number
    start_night: number
  }]
  'hotel-merge': [{ artifact_id: string; stay_key: string }]
  map: [artifact: Artifact]
  refresh: [artifact: Artifact]
}>()
</script>

<template>
  <aside class="artifact-panel" :class="{ expanded }" aria-label="结果预览">
    <header>
      <div class="header-copy">
        <span>RESULT PREVIEW</span>
        <h2>{{ artifact.title }}</h2>
        <p>{{ artifact.provenance?.plugin || 'TripFlow' }} · {{ artifact.renderer }}</p>
      </div>
      <div class="panel-actions">
        <button
          type="button"
          class="panel-expand"
          :aria-label="expanded ? '收起结果预览' : '展开结果预览'"
          :aria-expanded="expanded"
          :title="expanded ? '收起' : '展开'"
          @click="emit('toggle-expand')"
        >
          <MessageSquare v-if="expanded" :size="15" aria-hidden="true" />
          <PanelRightOpen v-else :size="15" aria-hidden="true" />
          <span>{{ expanded ? '收起' : '展开' }}</span>
        </button>
        <button type="button" class="panel-close" aria-label="关闭结果预览" title="关闭" @click="emit('close')">
          <PanelRightClose :size="16" aria-hidden="true" />
        </button>
      </div>
    </header>
    <div class="artifact-panel-body">
      <ArtifactCard
        class="panel-artifact"
        :artifact="artifact"
        :locked-index="lockedIndex"
        :route-selection="routeSelection"
        :busy="busy"
        hide-header
        @lock="emit('lock', $event)"
        @party="emit('party', $event)"
        @route-choice="emit('route-choice', $event)"
        @route-retry="emit('route-retry', $event)"
        @save="emit('save', $event)"
        @hotel-choice="emit('hotel-choice', $event)"
        @hotel-select-nights="emit('hotel-select-nights', $event)"
        @hotel-merge="emit('hotel-merge', $event)"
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
.artifact-panel.expanded { width: auto; max-width: none; flex: 1 1 0; }
header { display: flex; flex: none; align-items: flex-start; justify-content: space-between; gap: 12px; padding: 16px 14px 12px; border-bottom: 1px solid var(--app-border-subtle); }
.header-copy { min-width: 0; }
.panel-actions { display: inline-flex; flex: none; align-items: center; gap: 4px; }
.panel-expand { display: inline-flex; min-height: 30px; align-items: center; gap: 5px; padding: 0 8px; border-radius: 9px; background: transparent; color: var(--app-text-secondary); font-size: 11px; font-weight: 550; white-space: nowrap; }
.panel-expand:hover { background: var(--app-bg-hover); color: var(--app-text-primary); }
.panel-close { display: grid; width: 30px; height: 30px; flex: none; place-items: center; border-radius: 9px; background: transparent; color: var(--app-text-tertiary); }
.panel-close:hover { background: var(--app-bg-hover); color: var(--app-text-primary); }
.header-copy > span { color: var(--app-brand-deep); font-size: 9px; font-weight: 600; letter-spacing: .1em; }
h2 { margin: 4px 0; overflow: hidden; font-size: 14px; font-weight: 600; text-overflow: ellipsis; white-space: nowrap; }
header p { margin: 0; overflow: hidden; color: var(--app-text-tertiary); font-size: 10px; text-overflow: ellipsis; white-space: nowrap; }
.artifact-panel-body { min-height: 0; flex: 1; overflow-y: auto; padding: 14px; }
.panel-artifact { margin: 0; border: 0; background: transparent; }
.panel-artifact :deep(.artifact-content) { padding: 0; }
.panel-artifact :deep(.markdown-card) { padding: 0; font-size: 13.5px; line-height: 1.72; }
.panel-artifact :deep(.flight-row), .panel-artifact :deep(.hotel-row) { padding-block: 14px; }
@media (max-width: 860px) {
  .artifact-panel { position: fixed; z-index: 70; inset: 0; width: 100%; }
  .panel-expand { display: none; }
}
</style>
