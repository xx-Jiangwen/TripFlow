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
  star?: number
  image?: string
  summary?: string
  tags?: string[]
}

const props = withDefaults(defineProps<{
  hotels: Hotel[]
  lockedIndex?: number
  hideLock?: boolean
  lockLabel?: string
  lockedLabel?: string
}>(), {
  hideLock: false,
  lockLabel: '用这个',
  lockedLabel: '已锁定',
})
const emit = defineEmits<{ lock: [index: number] }>()
const expanded = ref(false)
const rows = computed(() => (expanded.value ? props.hotels : props.hotels.slice(0, 4)))
</script>

<template>
  <div>
    <article
      v-for="(hotel, index) in rows"
      :key="index"
      class="hotel-row"
      :class="{ selected: lockedIndex === index }"
    >
      <img
        v-if="safeHref(hotel.image)"
        :src="safeHref(hotel.image)!"
        :alt="hotel.name || '酒店图片'"
        class="thumb"
        loading="lazy"
        width="72"
        height="56"
      />
      <div class="hotel-copy">
        <strong>{{ hotel.name || '酒店' }}</strong>
        <p>
          <span v-if="hotel.star">{{ hotel.star }}星</span>
          <span v-if="hotel.rating != null">评分 {{ hotel.rating }}</span>
          <span v-if="hotel.area">{{ hotel.area }}</span>
        </p>
        <small v-if="hotel.summary">{{ hotel.summary }}</small>
        <div v-if="hotel.tags?.length" class="tags">
          <span v-for="tag in hotel.tags" :key="tag">{{ tag }}</span>
        </div>
      </div>
      <div class="side">
        <strong v-if="hotel.price_cny_per_night != null" class="price">¥{{ hotel.price_cny_per_night }}<small>/晚</small></strong>
        <div class="actions">
          <a v-if="safeHref(hotel.link)" :href="safeHref(hotel.link)!" target="_blank" rel="noopener noreferrer">查看 <ExternalLink :size="12" /></a>
          <span v-else class="no-link">暂无详情链接</span>
          <button
            v-if="!hideLock"
            type="button"
            :disabled="lockedIndex === index"
            @click="emit('lock', index)"
          >
            {{ lockedIndex === index ? lockedLabel : lockLabel }}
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
.hotel-row { display: flex; justify-content: space-between; gap: 11px; padding: 11px 0; border-top: 1px solid var(--app-border-subtle); }
.hotel-row:first-child { border-top: 0; }
.hotel-row strong { font-weight: 600; }
.hotel-copy { min-width: 0; flex: 1; }
.hotel-row p { display: flex; gap: 7px; margin: 4px 0 0; flex-wrap: wrap; color: var(--app-text-tertiary); font-size: 10.5px; }
.hotel-copy > small { display: block; margin-top: 4px; overflow: hidden; color: var(--app-text-tertiary); font-size: 10px; text-overflow: ellipsis; white-space: nowrap; }
.thumb { width: 72px; height: 56px; flex: none; border-radius: 10px; object-fit: cover; background: var(--app-bg-hover); }
.hotel-row.selected .hotel-copy strong { color: var(--app-brand-deep); }
.tags { display: flex; gap: 4px; margin-top: 5px; flex-wrap: wrap; }
.tags span { padding: 1px 5px; border-radius: var(--app-radius-pill); background: var(--app-bg-hover); color: var(--app-text-secondary); font-size: 9px; }
.side { display: flex; flex: none; flex-direction: column; align-items: flex-end; gap: 6px; }
.price { font-size: 16px; }
.price small { color: var(--app-text-tertiary); font-size: 10px; font-weight: 400; }
.actions { display: flex; align-items: center; gap: 8px; }
.actions a { display: inline-flex; align-items: center; gap: 3px; font-size: 11px; text-decoration: none; }
.actions .no-link { color: var(--app-text-tertiary); font-size: 9px; }
.actions button { padding: 4px 9px; border: 1px solid var(--app-border); border-radius: var(--app-radius-lg); background: var(--app-bg-card); font-size: 11px; }
.actions button:disabled { color: var(--app-brand-deep); border-color: var(--app-brand); }
.expand { margin-top: 4px; padding: 5px 0; background: transparent; color: var(--app-link); font-size: 12px; }
@media (max-width: 520px) {
  .thumb { width: 52px; height: 42px; }
  .tags span:nth-child(n+3) { display: none; }
}
</style>
