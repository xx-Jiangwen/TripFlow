<template>
  <div class="map-container">
    <div class="map-header">
      <span class="material-symbols-outlined" style="font-size: 18px; color: var(--secondary);">map</span>
      <span class="map-label">地图</span>
    </div>
    <div class="map-wrapper" ref="mapContainer">
      <l-map
        ref="leafletMap"
        :zoom="zoom"
        :center="center"
        :options="{ attributionControl: false }"
        @ready="onMapReady"
      >
        <l-tile-layer
          url="https://server.arcgisonline.com/ArcGIS/rest/services/World_Street_Map/MapServer/tile/{z}/{y}/{x}"
        />
        <l-marker
          v-for="(item, i) in markers"
          :key="i"
          :lat-lng="[item.lat!, item.lng!]"
          :icon="getIcon(item)"
        >
          <l-popup>
            <div class="popup-content">
              <strong>{{ item.name }}</strong><br />
              {{ item.cost > 0 ? `¥${item.cost}` : '免费' }}<br />
              <small>来源: {{ item.source }}</small>
            </div>
          </l-popup>
        </l-marker>
      </l-map>
    </div>
  </div>
</template>

<script setup lang="ts">
import { ref, computed, watch } from 'vue'
import { LMap, LTileLayer, LMarker, LPopup } from '@vue-leaflet/vue-leaflet'
import L from 'leaflet'
import type { PlanItem } from '../types/itinerary'

const props = defineProps<{
  items: PlanItem[]
  activeItem: PlanItem | null
}>()

const zoom = ref(11)
const center = ref<[number, number]>([35.6762, 139.6503])
const leafletMap = ref<any>(null)

const defaultIcon = L.icon({
  iconUrl: 'https://unpkg.com/leaflet@1.9.4/dist/images/marker-icon.png',
  iconRetinaUrl: 'https://unpkg.com/leaflet@1.9.4/dist/images/marker-icon-2x.png',
  shadowUrl: 'https://unpkg.com/leaflet@1.9.4/dist/images/marker-shadow.png',
  iconSize: [25, 41],
  iconAnchor: [12, 41],
  popupAnchor: [1, -34],
})

const activeIcon = L.icon({
  iconUrl: 'https://unpkg.com/leaflet@1.9.4/dist/images/marker-icon.png',
  iconRetinaUrl: 'https://unpkg.com/leaflet@1.9.4/dist/images/marker-icon-2x.png',
  shadowUrl: 'https://unpkg.com/leaflet@1.9.4/dist/images/marker-shadow.png',
  iconSize: [30, 49],
  iconAnchor: [15, 49],
  popupAnchor: [1, -41],
  className: 'active-marker',
})

const markers = computed(() => props.items.filter(i => i.lat && i.lng))

function getIcon(item: PlanItem): L.Icon {
  return props.activeItem?.name === item.name ? activeIcon : defaultIcon
}

function onMapReady() {
  if (markers.value.length > 0) {
    const first = markers.value[0]
    center.value = [first.lat!, first.lng!]
  }
}

watch(() => props.activeItem, (item) => {
  if (item?.lat && item?.lng && leafletMap.value?.leafletObject) {
    const map = leafletMap.value.leafletObject
    map.flyTo([item.lat, item.lng], 14, { duration: 1 })
  }
})
</script>

<style scoped>
.map-container {
  border-top: 1px solid var(--outline-variant);
  padding: 12px 16px;
}
.map-header {
  display: flex;
  align-items: center;
  gap: 6px;
  margin-bottom: 8px;
}
.map-label {
  font-family: var(--font-label);
  font-size: var(--text-label-sm);
  font-weight: 600;
  color: var(--on-surface-variant);
}
.map-wrapper {
  height: 200px;
  border-radius: var(--radius);
  overflow: hidden;
  border: 1px solid var(--outline-variant);
}
.popup-content {
  font-size: 13px;
  line-height: 1.6;
}
</style>

<style>
.active-marker {
  filter: hue-rotate(0deg) saturate(2);
}
</style>