<script setup lang="ts">
import { computed, ref } from 'vue'
import { ExternalLink } from '@lucide/vue'
import { safeHref } from '../../utils/links'

interface Hotel {
  name?: string
  area?: string
  rating?: number
  price_cny_per_night?: number
  link?: string
}

const props = defineProps<{ hotels: Hotel[]; lockedIndex?: number }>()
const emit = defineEmits<{ lock: [index: number] }>()
const expanded = ref(false)
const rows = computed(() => (expanded.value ? props.hotels : props.hotels.slice(0, 4)))
</script>

<template>
  <div>
    <article v-for="(hotel, index) in rows" :key="index" class="hotel-row">
      <div>
        <strong>{{ hotel.name || '酒店' }}</strong>
        <p><span v-if="hotel.area">{{ hotel.area }}</span><span v-if="hotel.rating != null">★ {{ hotel.rating }}</span></p>
      </div>
      <div class="side">
        <strong v-if="hotel.price_cny_per_night != null" class="price">¥{{ hotel.price_cny_per_night }}<small>/晚</small></strong>
        <div class="actions">
          <a v-if="safeHref(hotel.link)" :href="safeHref(hotel.link)!" target="_blank" rel="noopener noreferrer">查看 <ExternalLink :size="12" /></a>
          <button type="button" :disabled="lockedIndex === index" @click="emit('lock', index)">
            {{ lockedIndex === index ? '已锁定' : '用这个' }}
          </button>
        </div>
      </div>
    </article>
    <button v-if="hotels.length > 4" type="button" class="expand" @click="expanded = !expanded">
      {{ expanded ? '收起' : `展开全部 ${hotels.length} 家` }}
    </button>
  </div>
</template>

<style scoped>
.hotel-row { display: flex; justify-content: space-between; gap: 16px; padding: 11px 0; border-top: 1px solid var(--app-border-subtle); }
.hotel-row:first-child { border-top: 0; }
.hotel-row strong { font-weight: 600; }
.hotel-row p { display: flex; gap: 8px; margin: 5px 0 0; color: var(--app-text-tertiary); font-size: 11px; }
.side { display: flex; flex: none; flex-direction: column; align-items: flex-end; gap: 6px; }
.price { font-size: 16px; }
.price small { color: var(--app-text-tertiary); font-size: 10px; font-weight: 400; }
.actions { display: flex; align-items: center; gap: 8px; }
.actions a { display: inline-flex; align-items: center; gap: 3px; font-size: 11px; text-decoration: none; }
.actions button { padding: 4px 9px; border: 1px solid var(--app-border); border-radius: var(--app-radius-lg); background: var(--app-bg-card); font-size: 11px; }
.actions button:disabled { color: var(--app-brand-deep); border-color: var(--app-brand); }
.expand { margin-top: 4px; padding: 5px 0; background: transparent; color: var(--app-link); font-size: 12px; }
</style>
