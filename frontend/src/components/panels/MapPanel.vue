<script setup lang="ts">
import { nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { MapPin, PanelRightClose } from '@lucide/vue'
import type * as Leaflet from 'leaflet'
import type { MapPoint } from '../../utils/map'

const props = defineProps<{ points: MapPoint[]; title: string }>()
const emit = defineEmits<{ close: [] }>()
const host = ref<HTMLElement | null>(null)
let map: Leaflet.Map | null = null
let layer: Leaflet.LayerGroup | null = null

async function draw() {
  if (!host.value) return
  const L = await import('leaflet')
  if (!map) {
    map = L.map(host.value, { zoomControl: true, attributionControl: true }).setView([35.5, 104], 4)
    L.tileLayer('https://tile.openstreetmap.de/{z}/{x}/{y}.png', {
      attribution: '© OpenStreetMap contributors',
      maxZoom: 19,
    }).addTo(map)
    map.zoomControl.setPosition('bottomright')
  }
  if (layer) layer.remove()
  layer = L.layerGroup().addTo(map)
  for (const point of props.points) {
    L.circleMarker([point.lat, point.lng], {
      radius: 8,
      color: '#ffffff',
      weight: 2,
      fillColor: '#00a884',
      fillOpacity: 1,
    })
      .bindTooltip(point.name, { direction: 'top', offset: [0, -8] })
      .bindPopup(`<strong>${escape(point.name)}</strong>${point.detail ? `<br><small>${escape(point.detail)}</small>` : ''}`)
      .addTo(layer)
  }
  if (props.points.length === 1) {
    map.setView([props.points[0].lat, props.points[0].lng], 14)
  } else if (props.points.length > 1) {
    map.fitBounds(props.points.map((point) => [point.lat, point.lng] as [number, number]), {
      padding: [44, 44],
      maxZoom: 15,
    })
  }
  setTimeout(() => map?.invalidateSize(), 80)
}

function escape(value: string): string {
  return value.replace(/[&<>"']/g, (char) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[char] || char)
}

onMounted(async () => {
  await import('leaflet/dist/leaflet.css')
  await nextTick()
  await draw()
})
watch(() => props.points, draw, { deep: true })
onBeforeUnmount(() => {
  map?.remove()
  map = null
})
</script>

<template>
  <aside class="map-panel" aria-label="地图详情">
    <header>
      <div><span>地图</span><h2>{{ title }}</h2><p><MapPin :size="12" />{{ points.length }} 个带坐标的地点</p></div>
      <button type="button" class="panel-close" aria-label="关闭地图" title="关闭" @click="emit('close')"><PanelRightClose :size="16" aria-hidden="true" /></button>
    </header>
    <div ref="host" class="map-host" />
    <div class="map-legend">
      <span v-for="point in points.slice(0, 12)" :key="`${point.name}-${point.lat}`">{{ point.name }}</span>
    </div>
  </aside>
</template>

<style scoped>
.map-panel { display: flex; width: var(--app-detail-w); flex: none; flex-direction: column; overflow: hidden; border-left: 1px solid var(--app-border-subtle); background: var(--app-bg-content); }
header { display: flex; align-items: flex-start; justify-content: space-between; gap: 8px; padding: 16px 14px 12px; border-bottom: 1px solid var(--app-border-subtle); }
header span { color: var(--app-brand-deep); font-size: 9px; font-weight: 600; letter-spacing: .1em; }
h2 { margin: 4px 0; overflow: hidden; font-size: 13px; font-weight: 600; text-overflow: ellipsis; white-space: nowrap; }
header p { display: flex; align-items: center; gap: 4px; margin: 0; color: var(--app-text-tertiary); font-size: 10px; }
.panel-close { display: grid; width: 30px; height: 30px; flex: none; place-items: center; border-radius: 9px; background: transparent; color: var(--app-text-tertiary); }
.panel-close:hover { background: var(--app-bg-hover); color: var(--app-text-primary); }
.map-host { min-height: 280px; flex: 1; background: var(--app-bg-page); }
.map-host :deep(.leaflet-container) { height: 100%; font-family: var(--app-font); }
.map-host :deep(.leaflet-tile) { filter: saturate(.62) contrast(.95); }
.map-host :deep(.leaflet-control-attribution) { font-size: 8px; }
.map-legend { display: flex; max-height: 92px; gap: 4px; padding: 9px; overflow-y: auto; flex-wrap: wrap; }
.map-legend span { padding: 2px 6px; border-radius: var(--app-radius-md); background: var(--app-bg-hover); color: var(--app-text-secondary); font-size: 9px; }
@media (max-width: 860px) {
  .map-panel { position: fixed; z-index: 70; inset: 0; width: 100%; }
}
</style>
