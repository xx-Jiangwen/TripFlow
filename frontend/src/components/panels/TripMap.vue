<script setup lang="ts">
import { nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import type * as Leaflet from 'leaflet'
import { arrowPoints, type MapStop } from '../../utils/mapRoute'

const props = defineProps<{
  stops: MapStop[]
  selectedIndex: number | null
}>()
const emit = defineEmits<{ select: [index: number] }>()

const host = ref<HTMLElement | null>(null)
let map: Leaflet.Map | null = null
let routeLayer: Leaflet.LayerGroup | null = null
let arrowLayer: Leaflet.LayerGroup | null = null
let leaflet: typeof Leaflet | null = null
let resizeTimer: ReturnType<typeof setTimeout> | null = null
let resizeObserver: ResizeObserver | null = null
let disposed = false
const stopMarkers = new Map<number, Leaflet.Marker>()

function escapeHtml(value: string): string {
  return value.replace(/[&<>"']/g, (char) => ({
    '&': '&amp;',
    '<': '&lt;',
    '>': '&gt;',
    '"': '&quot;',
    "'": '&#39;',
  })[char] || char)
}

function popupHtml(stop: MapStop): string {
  return `<strong>${escapeHtml(stop.name)}</strong>${stop.detail ? `<br><small>${escapeHtml(stop.detail)}</small>` : ''}`
}

function stopIcon(L: typeof Leaflet, stop: MapStop): Leaflet.DivIcon {
  const selected = stop.index === props.selectedIndex ? ' selected' : ''
  return L.divIcon({
    className: 'trip-stop-icon',
    html: `<span class="trip-stop-number${selected}">${stop.index}</span>`,
    iconSize: [28, 28],
    iconAnchor: [14, 14],
    popupAnchor: [0, -15],
  })
}

function arrowIcon(L: typeof Leaflet, angle: number): Leaflet.DivIcon {
  return L.divIcon({
    className: 'trip-route-arrow',
    html: `<span style="transform: rotate(${angle.toFixed(2)}deg)"><svg width="17" height="17" viewBox="0 0 20 20" aria-hidden="true"><path d="M10 1.8 18 12h-6v6H8v-6H2Z" fill="#2563eb" stroke="#fff" stroke-width="1.6" stroke-linejoin="round"/></svg></span>`,
    iconSize: [17, 17],
    iconAnchor: [8.5, 8.5],
  })
}

function ensureMap(L: typeof Leaflet): Leaflet.Map | null {
  if (map) return map
  if (!host.value) return null
  map = L.map(host.value, { zoomControl: true, attributionControl: true }).setView([35.5, 104], 4)
  L.tileLayer('https://tile.openstreetmap.de/{z}/{x}/{y}.png', {
    attribution: '© OpenStreetMap contributors',
    maxZoom: 19,
  }).addTo(map)
  map.zoomControl.setPosition('bottomright')
  routeLayer = L.layerGroup().addTo(map)
  arrowLayer = L.layerGroup().addTo(map)
  map.on('zoomend', drawArrows)
  return map
}

function focusSelected(index: number | null) {
  for (const [markerIndex, marker] of stopMarkers) {
    marker.getElement()
      ?.querySelector('.trip-stop-number')
      ?.classList.toggle('selected', markerIndex === index)
  }
  if (index === null || !map) {
    map?.closePopup()
    return
  }
  const marker = stopMarkers.get(index)
  if (!marker) return
  map.panTo(marker.getLatLng(), { animate: false })
  marker.openPopup()
}

function drawArrows() {
  if (disposed || !map || !arrowLayer || !routeLayer || !leaflet) return
  arrowLayer.clearLayers()
  if (props.stops.length < 2) return

  const L = leaflet
  for (let index = 0; index < props.stops.length - 1; index += 1) {
    const from = props.stops[index]
    const to = props.stops[index + 1]
    const a = map.latLngToLayerPoint(L.latLng(from.lat, from.lng))
    const b = map.latLngToLayerPoint(L.latLng(to.lat, to.lng))
    for (const point of arrowPoints(a, b)) {
      const position = map.layerPointToLatLng(L.point(point.x, point.y))
      L.marker(position, {
        icon: arrowIcon(L, point.angle),
        interactive: false,
        keyboard: false,
        zIndexOffset: 300,
      }).addTo(arrowLayer)
    }
  }
}

function scheduleSizeRefresh() {
  if (resizeTimer) clearTimeout(resizeTimer)
  resizeTimer = setTimeout(() => {
    if (!map || disposed) return
    map.invalidateSize()
    drawArrows()
  }, 80)
}

async function draw() {
  if (!host.value || disposed) return
  const L = await import('leaflet')
  if (!host.value || disposed) return
  leaflet = L
  const activeMap = ensureMap(L)
  if (!activeMap || !routeLayer || !arrowLayer) return

  routeLayer.clearLayers()
  arrowLayer.clearLayers()
  stopMarkers.clear()
  if (!props.stops.length) {
    activeMap.closePopup()
    return
  }

  const positions = props.stops.map((stop) => [stop.lat, stop.lng] as [number, number])
  if (positions.length > 1) {
    L.polyline(positions, {
      color: '#2563eb',
      weight: 4,
      lineCap: 'round',
      lineJoin: 'round',
    }).addTo(routeLayer)
  }

  for (const stop of props.stops) {
    const marker = L.marker([stop.lat, stop.lng], {
      icon: stopIcon(L, stop),
      zIndexOffset: 500,
    })
      .bindPopup(popupHtml(stop), { autoPan: false })
      .on('click', () => emit('select', stop.index))
      .addTo(routeLayer)
    stopMarkers.set(stop.index, marker)
  }

  if (positions.length === 1) {
    activeMap.setView(positions[0], 14)
  } else {
    activeMap.fitBounds(positions, {
      paddingTopLeft: [36, 72],
      paddingBottomRight: [36, 80],
      maxZoom: 15,
    })
  }
  activeMap.invalidateSize()
  drawArrows()
  focusSelected(props.selectedIndex)
  scheduleSizeRefresh()
}

watch(
  () => props.stops,
  async () => {
    await nextTick()
    await draw()
  },
  { deep: true },
)

watch(
  () => props.selectedIndex,
  (index) => focusSelected(index),
)

onMounted(async () => {
  await import('leaflet/dist/leaflet.css')
  await nextTick()
  await draw()
  if (
    !disposed
    && host.value
    && typeof ResizeObserver !== 'undefined'
  ) {
    resizeObserver = new ResizeObserver(() => scheduleSizeRefresh())
    resizeObserver.observe(host.value)
  }
})

onBeforeUnmount(() => {
  disposed = true
  resizeObserver?.disconnect()
  resizeObserver = null
  if (resizeTimer) clearTimeout(resizeTimer)
  stopMarkers.clear()
  map?.remove()
  map = null
  routeLayer = null
  arrowLayer = null
  leaflet = null
})
</script>

<template>
  <div class="trip-map">
    <div ref="host" class="trip-map-host" aria-label="行程路线地图" />
    <div v-if="!stops.length" class="trip-map-empty">这一天没有带坐标的地点。</div>
    <nav v-if="stops.length" class="stop-strip" aria-label="路线站点">
      <button
        v-for="stop in stops"
        :key="stop.index"
        type="button"
        class="stop-chip"
        :class="{ selected: selectedIndex === stop.index }"
        :aria-pressed="selectedIndex === stop.index"
        @click="emit('select', stop.index)"
      >
        <span>{{ stop.index }}</span>{{ stop.name }}
      </button>
    </nav>
  </div>
</template>

<style scoped>
.trip-map { position: relative; min-height: 280px; flex: 1; overflow: hidden; background: var(--app-bg-page); }
.trip-map-host { position: absolute; inset: 0; }
.trip-map-host :deep(.leaflet-container) { height: 100%; font-family: var(--app-font); }
.trip-map-host :deep(.leaflet-tile) { filter: saturate(.62) contrast(.95); }
.trip-map-host :deep(.leaflet-control-attribution) { font-size: 8px; }
.trip-map-host :deep(.leaflet-bottom) { bottom: 58px; }
.trip-map-empty { position: absolute; z-index: 500; inset: 0; display: grid; place-items: center; padding: 24px; background: color-mix(in srgb, var(--app-bg-page) 82%, transparent); color: var(--app-text-tertiary); font-size: 12px; text-align: center; pointer-events: none; }
.trip-map :deep(.trip-stop-icon) { border: 0; background: transparent; }
.trip-map :deep(.trip-stop-number) { display: grid; width: 28px; height: 28px; place-items: center; border: 2px solid #fff; border-radius: 50%; background: #2563eb; color: #fff; box-shadow: 0 2px 7px rgba(20, 44, 88, .35); font: 700 12px/1 var(--app-font); transition: transform .15s ease, box-shadow .15s ease; }
.trip-map :deep(.trip-stop-number.selected) { box-shadow: 0 0 0 4px rgba(37, 99, 235, .22), 0 3px 9px rgba(20, 44, 88, .4); transform: scale(1.12); }
.trip-map :deep(.trip-route-arrow) { border: 0; background: transparent; }
.trip-map :deep(.trip-route-arrow) { display: grid; place-items: center; filter: drop-shadow(0 1px 1px rgba(255, 255, 255, .65)); }
.trip-map :deep(.trip-route-arrow > span) { display: grid; place-items: center; }
.stop-strip { position: absolute; z-index: 550; right: 10px; bottom: 10px; left: 10px; display: flex; gap: 6px; padding: 5px; overflow-x: auto; border: 1px solid color-mix(in srgb, var(--app-border) 80%, transparent); border-radius: 14px; background: color-mix(in srgb, var(--app-bg-card) 94%, transparent); box-shadow: var(--app-shadow-md); scrollbar-width: none; }
.stop-strip::-webkit-scrollbar { display: none; }
.stop-chip { display: inline-flex; flex: none; align-items: center; gap: 6px; max-width: 180px; padding: 5px 9px 5px 6px; border-radius: 10px; background: transparent; color: var(--app-text-secondary); font-size: 11px; white-space: nowrap; }
.stop-chip:hover { background: var(--app-bg-hover); color: var(--app-text-primary); }
.stop-chip.selected { background: var(--app-bg-strong); color: var(--app-text-inverse); }
.stop-chip > span { display: grid; width: 19px; height: 19px; flex: none; place-items: center; border-radius: 50%; background: var(--app-info); color: #fff; font-size: 10px; font-weight: 700; }
@media (max-width: 860px) {
  .trip-map { min-height: 0; }
}
</style>
