<script setup lang="ts">
import { computed, ref } from 'vue'
import { MapPin } from '@lucide/vue'

interface Poi {
  name?: string
  category?: string
  rating?: number
  address?: string
  lat?: number
  lng?: number
}

const props = defineProps<{ pois: Poi[] }>()
const emit = defineEmits<{ map: [] }>()
const expanded = ref(false)
const rows = computed(() => (expanded.value ? props.pois : props.pois.slice(0, 5)))
const hasCoords = computed(() => props.pois.some((poi) => Number.isFinite(Number(poi.lat)) && Number.isFinite(Number(poi.lng))))
</script>

<template>
  <div class="poi-list">
    <button v-if="hasCoords" type="button" class="map-action" @click="emit('map')">
      <MapPin :size="14" /> 在地图中查看
    </button>
    <ol>
      <li v-for="(poi, index) in rows" :key="index">
        <span class="index">{{ index + 1 }}</span>
        <div><strong>{{ poi.name || '地点' }}</strong><small>{{ [poi.category, poi.address].filter(Boolean).join(' · ') }}</small></div>
        <span v-if="poi.rating != null" class="rating">★ {{ poi.rating }}</span>
      </li>
    </ol>
    <button v-if="pois.length > 5" type="button" class="expand" @click="expanded = !expanded">
      {{ expanded ? '收起' : `展开全部 ${pois.length} 个地点` }}
    </button>
  </div>
</template>

<style scoped>
.map-action { display: inline-flex; align-items: center; gap: 5px; margin-bottom: 7px; padding: 5px 8px; border-radius: var(--app-radius-lg); background: var(--app-bg-hover); color: var(--app-text-secondary); font-size: 11px; }
.map-action:hover { color: var(--app-text-primary); }
ol { margin: 0; padding: 0; list-style: none; }
li { display: flex; align-items: center; gap: 9px; padding: 9px 0; border-top: 1px solid var(--app-border-subtle); }
li:first-child { border-top: 0; }
.index { display: grid; width: 20px; height: 20px; flex: none; place-items: center; border-radius: 50%; background: var(--app-brand-soft); color: var(--app-brand-deep); font-size: 10px; font-weight: 600; }
li div { display: flex; min-width: 0; flex: 1; flex-direction: column; gap: 2px; }
strong { overflow: hidden; font-size: 13px; font-weight: 500; text-overflow: ellipsis; white-space: nowrap; }
small, .rating { color: var(--app-text-tertiary); font-size: 11px; }
.expand { padding: 5px 0; background: transparent; color: var(--app-link); font-size: 12px; }
</style>
