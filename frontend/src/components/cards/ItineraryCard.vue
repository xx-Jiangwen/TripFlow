<script setup lang="ts">
import { computed, ref } from 'vue'
import { MapPin, RefreshCw, Save } from '@lucide/vue'

interface ItineraryItem {
  name?: string
  title?: string
  type?: string
  time?: string
  duration_min?: number
  notes?: string
  description?: string
}

interface ItineraryDay {
  city?: string
  date?: string
  theme?: string
  items?: ItineraryItem[]
}

const props = withDefaults(defineProps<{
  data: { title?: string; status?: string; days?: ItineraryDay[] }
  retryAvailable?: boolean
  busy?: boolean
  saveAvailable?: boolean
}>(), {
  saveAvailable: true,
})
const emit = defineEmits<{ save: []; map: []; 'retry-route': [] }>()
const expanded = ref(false)
const days = computed(() => props.data.days || [])
const cityCount = computed(() => {
  const cities = new Set<string>()
  for (const day of days.value) {
    const city = typeof day.city === 'string' ? day.city.trim() : ''
    if (city) cities.add(city)
  }
  return cities.size
})
const visibleDays = computed(() => (expanded.value ? days.value : days.value.slice(0, 3)))
const hasCoords = computed(() =>
  days.value.some((day) =>
    (day.items || []).some((item: ItineraryItem & { lat?: number; lng?: number }) =>
      Number.isFinite(Number(item.lat)) && Number.isFinite(Number(item.lng)),
    ),
  ),
)
</script>

<template>
  <div class="itinerary">
    <div class="summary">
      <span>{{ days.length }} 天{{ cityCount >= 2 ? ` · ${cityCount} 城` : '' }}</span>
      <span v-if="data.status">{{ data.status }}</span>
      <button
        v-if="saveAvailable"
        type="button"
        class="save-itinerary"
        :disabled="busy"
        @click="emit('save')"
      ><Save :size="13" /> 保存到我的行程</button>
      <button v-if="hasCoords" type="button" :disabled="busy" @click="emit('map')"><MapPin :size="14" /> 在地图中查看</button>
      <button v-if="retryAvailable" type="button" class="retry-route" @click="emit('retry-route')">
        <RefreshCw :size="13" /> 重试缺失航段
      </button>
    </div>
    <section v-for="(day, dayIndex) in visibleDays" :key="dayIndex" class="day">
      <header>
        <strong>第 {{ dayIndex + 1 }} 天</strong>
        <span v-if="day.city" class="day-city">{{ day.city }}</span>
        <span>{{ day.date || '' }}</span>
        <small>{{ day.theme || '' }}</small>
      </header>
      <ol v-if="day.items?.length">
        <li v-for="(item, itemIndex) in day.items" :key="itemIndex">
          <span class="time">{{ item.time || '—' }}</span>
          <div>
            <b>{{ item.name || item.title || '行程项目' }}</b>
            <small>{{ [item.type, item.duration_min ? `${item.duration_min} 分钟` : '', item.notes].filter(Boolean).join(' · ') }}</small>
            <p v-if="item.description" class="item-desc">{{ item.description }}</p>
          </div>
        </li>
      </ol>
      <p v-else class="no-items">这一天还没有具体安排。</p>
    </section>
    <button v-if="days.length > 3" type="button" class="expand" @click="expanded = !expanded">
      {{ expanded ? '收起' : `展开全部 ${days.length} 天` }}
    </button>
  </div>
</template>

<style scoped>
.summary { display: flex; align-items: center; gap: 8px; margin-bottom: 8px; color: var(--app-text-tertiary); font-size: 11px; }
.summary span { padding: 2px 7px; border-radius: var(--app-radius-pill); background: var(--app-bg-hover); }
.summary button { display: inline-flex; align-items: center; gap: 4px; margin-left: auto; padding: 4px 7px; border-radius: var(--app-radius-lg); background: var(--app-bg-hover); color: var(--app-text-secondary); font-size: 11px; }
.summary .save-itinerary { border: 1px solid color-mix(in srgb, var(--app-brand) 32%, var(--app-border)); background: var(--app-brand-soft); color: var(--app-brand-deep); font-weight: 650; }
.summary button:disabled { opacity: .55; cursor: not-allowed; }
.day { padding: 9px 0; border-top: 1px solid var(--app-border-subtle); }
.day:first-of-type { border-top: 0; }
.day header { display: flex; align-items: baseline; gap: 8px; margin-bottom: 6px; }
.day header strong { font-size: 12px; font-weight: 600; }
.day header span, .day header small { color: var(--app-text-tertiary); font-size: 11px; }
.day header .day-city { color: var(--app-info); font-weight: 600; }
.day header small { margin-left: auto; }
ol { margin: 0; padding: 0; list-style: none; }
li { display: flex; gap: 10px; padding: 5px 0 5px 8px; border-left: 1px solid var(--app-border); }
.time { width: 38px; flex: none; color: var(--app-text-tertiary); font: 11px/1.5 var(--app-font-mono); }
li div { display: flex; flex-direction: column; }
li b { font-size: 12px; font-weight: 500; }
li small { color: var(--app-text-tertiary); font-size: 10.5px; }
.item-desc { margin: 2px 0 0; color: var(--app-text-secondary); font-size: 11px; line-height: 1.5; }
.no-items { margin: 0; color: var(--app-text-tertiary); font-size: 11px; }
.expand { width: 100%; padding: 7px 0; background: transparent; color: var(--app-link); font-size: 12px; }
</style>
