<script setup lang="ts">
import { computed } from 'vue'
import { ExternalLink, RefreshCw } from '@lucide/vue'
import type { Artifact } from '../../types/chat'
import { cardKindForRenderer } from '../../types/chat'
import FlightListCard from './FlightListCard.vue'
import HotelListCard from './HotelListCard.vue'
import ItineraryCard from './ItineraryCard.vue'
import MarkdownCard from './MarkdownCard.vue'
import PoiListCard from './PoiListCard.vue'

const props = defineProps<{ artifact: Artifact; lockedIndex?: number }>()
const emit = defineEmits<{
  lock: [{ artifact_id: string; item_index: number }]
  map: [artifact: Artifact]
  refresh: [artifact: Artifact]
}>()

const kind = computed(() => cardKindForRenderer(props.artifact.renderer))
const source = computed(() => {
  const names: Record<string, string> = {
    'flight-hotel-mock': '演示机酒',
    'poi-search': '景点搜索',
    'ctrip-wendao': '携程问道',
    'trip-workspace': '旅行工作区',
  }
  const plugin = props.artifact.provenance?.plugin || 'TripFlow'
  return names[plugin] || plugin
})
const demo = computed(() => Boolean(props.artifact.provenance?.demo))
const cached = computed(() => Boolean(props.artifact.provenance?.cached))
const cacheAge = computed(() => {
  const fetched = props.artifact.provenance?.fetched_at
  if (!fetched) return 0
  const time = Date.parse(fetched)
  return Number.isFinite(time) ? Math.max(0, Math.floor((Date.now() - time) / 60000)) : 0
})
</script>

<template>
  <section class="artifact-card" :class="{ demo }">
    <div v-if="demo" class="demo-banner" role="note">演示数据 · 非真实报价，不可作为预订依据</div>
    <header>
      <div class="title-wrap">
        <h3>{{ artifact.title }}</h3>
        <a v-if="artifact.provenance?.source_url" :href="artifact.provenance.source_url" target="_blank" rel="noopener noreferrer">
          来源 <ExternalLink :size="11" />
        </a>
      </div>
      <div class="badges">
        <button
          v-if="cached"
          type="button"
          class="badge cached"
          title="重新查询"
          @click="emit('refresh', artifact)"
        >
          <RefreshCw :size="10" />
          缓存 · {{ cacheAge }} 分钟前
          <span>重新查询</span>
        </button>
        <span v-if="artifact.provenance?.fallback" class="badge warning">降级数据</span>
        <span class="badge">{{ source }}</span>
      </div>
    </header>
    <MarkdownCard v-if="kind === 'markdown'" :markdown="String(artifact.data?.markdown || '')" />
    <FlightListCard
      v-else-if="kind === 'flight'"
      :flights="Array.isArray(artifact.data?.flights) ? artifact.data.flights : []"
      :locked-index="lockedIndex"
      @lock="(item_index) => emit('lock', { artifact_id: artifact.id, item_index })"
    />
    <HotelListCard
      v-else-if="kind === 'hotel'"
      :hotels="Array.isArray(artifact.data?.hotels) ? artifact.data.hotels : []"
      :locked-index="lockedIndex"
      @lock="(item_index) => emit('lock', { artifact_id: artifact.id, item_index })"
    />
    <PoiListCard
      v-else-if="kind === 'poi'"
      :pois="Array.isArray(artifact.data?.pois) ? artifact.data.pois : []"
      @map="emit('map', artifact)"
    />
    <ItineraryCard
      v-else
      :data="artifact.data || {}"
      @map="emit('map', artifact)"
    />
  </section>
</template>

<style scoped>
.artifact-card { margin-top: 9px; overflow: hidden; border: 1px solid var(--app-border); border-radius: var(--app-radius-xl); background: var(--app-bg-card); }
.artifact-card.demo { border-color: color-mix(in srgb, var(--app-demo) 45%, var(--app-border)); }
.demo-banner { padding: 6px 12px; background: var(--app-demo-soft); color: var(--app-demo); font-size: 11px; font-weight: 600; }
header { display: flex; align-items: flex-start; justify-content: space-between; gap: 12px; padding: 11px 12px 7px; }
.title-wrap { min-width: 0; }
h3 { margin: 0; overflow: hidden; font-size: 13px; font-weight: 600; text-overflow: ellipsis; white-space: nowrap; }
.title-wrap a { display: inline-flex; align-items: center; gap: 3px; margin-top: 3px; font-size: 10px; text-decoration: none; }
.badges { display: flex; flex: none; gap: 4px; }
.badge { padding: 2px 7px; border-radius: var(--app-radius-pill); background: var(--app-bg-hover); color: var(--app-text-secondary); font-size: 10px; }
.badge.warning { background: var(--app-demo-soft); color: var(--app-demo); }
.badge.cached { display: inline-flex; align-items: center; gap: 3px; border: 0; background: var(--app-bg-hover); color: var(--app-text-secondary); }
.badge.cached span { color: var(--app-link); font-weight: 600; }
.artifact-card :deep(.markdown-card) { padding: 0 12px 12px; }
</style>
