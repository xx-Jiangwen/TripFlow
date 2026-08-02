<template>
  <div class="timeline-item" :class="[`type-${item.type}`]" @click="handleClick">
    <div class="timeline-icon">
      <span class="material-symbols-outlined fill">{{ iconName }}</span>
    </div>
    <div class="timeline-card glass-card">
      <div class="card-header">
        <h4 class="item-name">{{ item.name }}</h4>
        <span v-if="item.time" class="item-time">{{ item.time }}</span>
      </div>
      <p class="item-desc">{{ item.source }}</p>
      <div class="card-footer">
        <span class="cost-tag" :class="{ free: item.cost === 0 }">
          <span class="material-symbols-outlined" style="font-size: 14px;">payments</span>
          {{ item.cost > 0 ? `¥${item.cost}` : '免费' }}
        </span>
        <span class="source-tag">{{ typeLabel }}</span>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import type { PlanItem } from '../types/itinerary'

const props = defineProps<{ item: PlanItem }>()
const emit = defineEmits<{ click: [item: PlanItem] }>()

const typeLabel = computed(() => {
  const map: Record<string, string> = { poi: '景点', transport: '交通', meal: '美食', stay: '住宿' }
  return map[props.item.type] || props.item.type
})

const iconName = computed(() => {
  const map: Record<string, string> = { poi: 'storefront', transport: 'directions_bus', meal: 'ramen_dining', stay: 'hotel' }
  return map[props.item.type] || 'circle'
})

function handleClick() {
  if (props.item.lat && props.item.lng) {
    emit('click', props.item)
  }
}
</script>

<style scoped>
.timeline-item {
  display: flex;
  gap: 16px;
  position: relative;
  padding-bottom: 24px;
}

.timeline-item::before {
  content: '';
  position: absolute;
  left: 19px;
  top: 40px;
  bottom: 0;
  width: 2px;
  background: linear-gradient(to bottom, var(--outline-variant), transparent);
}

.timeline-item:last-child::before {
  display: none;
}

.timeline-icon {
  width: 40px;
  height: 40px;
  border-radius: var(--radius-full);
  background: var(--surface-bright);
  border: 1px solid var(--surface-container-lowest);
  box-shadow: var(--shadow-sm);
  display: flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
  z-index: 1;
  font-size: 20px;
}

.type-poi .timeline-icon { color: var(--secondary-container); }
.type-meal .timeline-icon { color: #d35400; }
.type-transport .timeline-icon { color: var(--primary-container); }
.type-stay .timeline-icon { color: var(--secondary); }

.timeline-card {
  flex: 1;
  padding: 14px 16px;
  border-radius: var(--radius-lg);
  box-shadow: var(--shadow-sm);
  transition: transform 0.2s, box-shadow 0.2s;
  cursor: pointer;
}

.timeline-card:hover {
  transform: translateY(-2px);
  box-shadow: var(--shadow-md);
}

.card-header {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  margin-bottom: 4px;
}

.item-name {
  font-family: var(--font-label);
  font-size: var(--text-label-md);
  font-weight: 600;
  color: var(--on-surface);
}

.item-time {
  font-size: var(--text-label-sm);
  font-weight: 600;
  color: var(--secondary);
  flex-shrink: 0;
  margin-left: 8px;
}

.item-desc {
  font-size: var(--text-label-sm);
  color: var(--on-surface-variant);
  margin-bottom: 8px;
  line-height: 1.4;
}

.card-footer {
  display: flex;
  align-items: center;
  gap: 8px;
}

.cost-tag {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 2px 8px;
  background: var(--surface-container-high);
  border-radius: var(--radius-full);
  font-size: var(--text-label-sm);
  color: var(--on-surface);
  font-weight: 500;
}

.cost-tag.free {
  color: #67c23a;
}

.source-tag {
  padding: 2px 8px;
  background: var(--primary-fixed);
  border-radius: var(--radius-full);
  font-size: var(--text-label-sm);
  color: var(--on-primary-fixed-variant);
  font-weight: 500;
}
</style>