<script setup lang="ts">
import { computed, ref } from 'vue'
import { ExternalLink } from '@lucide/vue'
import { safeHref } from '../../utils/links'

interface Flight {
  airline?: string
  depart?: string
  arrive?: string
  duration_min?: number
  price_cny?: number
  origin?: string
  dest?: string
  date?: string
  link?: string
}

const props = withDefaults(defineProps<{ flights: Flight[]; lockedIndex?: number; hideLock?: boolean }>(), {
  hideLock: false,
})
const emit = defineEmits<{ lock: [index: number] }>()
const expanded = ref(false)
const rows = computed(() => (expanded.value ? props.flights : props.flights.slice(0, 4)))

function duration(minutes?: number): string {
  if (!minutes) return ''
  return `${Math.floor(minutes / 60)}小时${minutes % 60 ? `${minutes % 60}分` : ''}`
}
</script>

<template>
  <div class="flight-list">
    <article v-for="(flight, index) in rows" :key="index" class="flight-row">
      <div class="flight-main">
        <div class="line-one">
          <strong>{{ flight.airline || '航班' }}</strong>
          <span v-if="flight.date" class="date">{{ flight.date }}</span>
        </div>
        <div class="route">
          <span>{{ flight.depart || '--:--' }}</span>
          <i />
          <span>{{ flight.arrive || '--:--' }}</span>
          <small v-if="flight.duration_min">{{ duration(flight.duration_min) }}</small>
        </div>
        <small v-if="flight.origin || flight.dest">{{ flight.origin }}{{ flight.dest ? ` → ${flight.dest}` : '' }}</small>
      </div>
      <div class="flight-side">
        <strong v-if="flight.price_cny != null" class="price">¥{{ flight.price_cny }}</strong>
        <div class="actions">
          <a v-if="safeHref(flight.link)" :href="safeHref(flight.link)!" target="_blank" rel="noopener noreferrer">
            查看来源 <ExternalLink :size="12" />
          </a>
          <span v-else class="no-link">暂无详情链接</span>
          <button
            v-if="!hideLock"
            type="button"
            class="use-button"
            :class="{ locked: lockedIndex === index }"
            :disabled="lockedIndex === index"
            @click="emit('lock', index)"
          >
            {{ lockedIndex === index ? '已锁定' : '用这个' }}
          </button>
        </div>
      </div>
    </article>
    <button v-if="flights.length > 4" type="button" class="expand" @click="expanded = !expanded">
      {{ expanded ? '收起' : `展开全部 ${flights.length} 个航班` }}
    </button>
  </div>
</template>

<style scoped>
.flight-row {
  display: flex;
  justify-content: space-between;
  gap: 16px;
  padding: 12px 0;
  border-top: 1px solid var(--app-border-subtle);
}
.flight-row:first-child { border-top: 0; }
.flight-main { min-width: 0; }
.line-one, .route, .actions { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.line-one strong { font-size: 13px; font-weight: 600; }
.date, .flight-main small { color: var(--app-text-tertiary); font-size: 11px; }
.route { margin-top: 6px; font: 600 14px/1 var(--app-font-mono); font-variant-numeric: tabular-nums; }
.route i { width: 36px; border-top: 1px solid var(--app-border-solid); }
.route small { color: var(--app-text-tertiary); font: 11px var(--app-font); }
.flight-side { display: flex; min-width: 118px; flex-direction: column; align-items: flex-end; gap: 7px; }
.price { font-size: 17px; font-weight: 600; }
.actions a { display: inline-flex; align-items: center; gap: 3px; font-size: 11px; text-decoration: none; }
.actions .no-link { color: var(--app-text-tertiary); font-size: 10px; }
.use-button {
  min-height: 28px;
  padding: 0 10px;
  border: 1px solid var(--app-border);
  border-radius: var(--app-radius-lg);
  background: var(--app-bg-card);
  font-size: 12px;
}
.use-button:hover { background: var(--app-bg-hover); }
.use-button.locked { color: var(--app-brand-deep); border-color: var(--app-brand); }
.expand { margin-top: 6px; padding: 6px 0; background: transparent; color: var(--app-link); font-size: 12px; }
@media (max-width: 520px) {
  .flight-row { align-items: flex-start; }
  .flight-side { min-width: 90px; }
}
</style>
