<template>
  <div class="itinerary-card glass-card">
    <div v-if="!itinerary" class="empty-state">
      <span class="material-symbols-outlined" style="font-size: 48px; color: var(--outline-variant);">map</span>
      <p>输入旅行需求，生成专属行程</p>
    </div>

    <template v-else>
      <!-- Hero Header -->
      <div class="itinerary-hero">
        <div class="hero-image">
          <div class="hero-gradient"></div>
          <div class="hero-tags">
            <span class="hero-tag days-tag">
              <span class="material-symbols-outlined" style="font-size: 14px;">calendar_today</span>
              {{ itinerary.days.length }} 天
            </span>
            <span class="hero-tag budget-tag">
              <span class="material-symbols-outlined" style="font-size: 14px;">account_balance_wallet</span>
              ¥{{ itinerary.total_cost_estimate.toFixed(0) }} 预估
            </span>
          </div>
          <h1 class="hero-title">{{ itinerary.title }}</h1>
        </div>
      </div>

      <!-- Content Body -->
      <div class="itinerary-body">
        <!-- Timeline Nav -->
        <div class="timeline-nav">
          <div class="timeline-line"></div>
          <div class="timeline-line-active" :style="{ top: `${activeDayIndex * 48 + 12}px`, height: '40px' }"></div>
          <button
            v-for="day in itinerary.days"
            :key="day.day_index"
            :class="['day-btn', { active: day.day_index === activeDayIndex }]"
            @click="selectDay(day.day_index)"
          >
            Day {{ day.day_index }}
          </button>
          <span class="timeline-more material-symbols-outlined">more_vert</span>
        </div>

        <!-- Day Content -->
        <div class="day-content">
          <div class="day-header">
            <div>
              <h3 class="day-theme">{{ currentDay.theme }}</h3>
              <p class="day-date">当日花费：¥{{ currentDay.cost_estimate.toFixed(0) }}</p>
            </div>
            <span class="day-badge">第 {{ currentDay.day_index }} 天</span>
          </div>

          <!-- Timeline Items -->
          <div class="timeline-items">
            <PlanItemRow
              v-for="(item, i) in currentDay.items"
              :key="i"
              :item="item"
              @click="handlePOIClick"
            />
          </div>
        </div>
      </div>

      <!-- Cost Summary -->
      <div class="cost-summary">
        <div class="cost-items">
          <div class="cost-item" v-for="c in costBreakdown" :key="c.label">
            <span class="cost-label">{{ c.label }}</span>
            <span class="cost-value">¥{{ c.value }}</span>
          </div>
        </div>
        <div class="cost-total">
          <span class="total-label">总计预估</span>
          <span class="total-value">¥{{ itinerary.total_cost_estimate.toFixed(0) }}</span>
        </div>
      </div>
    </template>
  </div>
</template>

<script setup lang="ts">
import { ref, computed } from 'vue'
import type { Itinerary, PlanItem, DayPlan } from '../types/itinerary'
import PlanItemRow from './PlanItemRow.vue'

const props = defineProps<{ itinerary: Itinerary | null }>()
const emit = defineEmits<{ 'poi-click': [item: PlanItem] }>()

const activeDayIndex = ref(1)

const currentDay = computed<DayPlan>(() => {
  return props.itinerary?.days.find(d => d.day_index === activeDayIndex.value)
    || props.itinerary?.days[0]
    || { day_index: 0, theme: '', cost_estimate: 0, items: [], date: null }
})

const costBreakdown = computed(() => {
  if (!props.itinerary) return []
  const flights = props.itinerary.days.flatMap(d => d.items.filter(i => i.type === 'transport'))
  const hotels = props.itinerary.days.flatMap(d => d.items.filter(i => i.type === 'stay'))
  const meals = props.itinerary.days.flatMap(d => d.items.filter(i => i.type === 'meal'))
  const pois = props.itinerary.days.flatMap(d => d.items.filter(i => i.type === 'poi'))

  return [
    { label: '交通', value: flights.reduce((s, i) => s + i.cost, 0).toFixed(0) },
    { label: '住宿', value: hotels.reduce((s, i) => s + i.cost, 0).toFixed(0) },
    { label: '美食', value: meals.reduce((s, i) => s + i.cost, 0).toFixed(0) },
    { label: '景点', value: pois.reduce((s, i) => s + i.cost, 0).toFixed(0) },
  ]
})

function selectDay(index: number) {
  activeDayIndex.value = index
}

function handlePOIClick(item: PlanItem) {
  emit('poi-click', item)
}
</script>

<style scoped>
.itinerary-card {
  height: 100%;
  display: flex;
  flex-direction: column;
  border-radius: var(--radius-lg);
  overflow: hidden;
}

/* Empty State */
.empty-state {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 16px;
  height: 100%;
  color: var(--outline);
  font-size: var(--text-body-md);
}

/* Hero */
.itinerary-hero {
  flex-shrink: 0;
  height: 180px;
  position: relative;
  overflow: hidden;
}
.hero-image {
  position: absolute;
  inset: 0;
  background: linear-gradient(135deg, var(--primary-container), var(--tertiary-container));
  background-image: url('data:image/svg+xml,<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 800 400"><rect fill="%230a2540" width="800" height="400"/><circle fill="%2300d2fd" opacity="0.1" cx="200" cy="150" r="120"/><circle fill="%23d2e4ff" opacity="0.08" cx="600" cy="250" r="100"/><circle fill="%2300677e" opacity="0.15" cx="400" cy="50" r="80"/></svg>');
  background-size: cover;
  background-position: center;
}
.hero-gradient {
  position: absolute;
  inset: 0;
  background: linear-gradient(to top, var(--primary-container) 0%, rgba(10, 37, 64, 0.4) 100%);
}
.hero-tags {
  position: absolute;
  bottom: 48px;
  left: 24px;
  display: flex;
  gap: 8px;
  z-index: 2;
}
.hero-tag {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 4px 10px;
  background: rgba(0, 210, 253, 0.2);
  backdrop-filter: blur(4px);
  border: 1px solid rgba(0, 210, 253, 0.3);
  color: white;
  font-size: var(--text-label-sm);
  font-weight: 500;
  border-radius: var(--radius-full);
}
.budget-tag {
  background: rgba(255, 255, 255, 0.2);
  border-color: rgba(255, 255, 255, 0.3);
}
.hero-title {
  position: absolute;
  bottom: 12px;
  left: 24px;
  right: 24px;
  font-family: var(--font-headline);
  font-size: var(--text-headline-md);
  font-weight: 600;
  color: white;
  z-index: 2;
  text-shadow: 0 2px 8px rgba(0, 0, 0, 0.3);
}

/* Body */
.itinerary-body {
  flex: 1;
  display: flex;
  overflow: hidden;
}

/* Timeline Nav */
.timeline-nav {
  width: 80px;
  flex-shrink: 0;
  border-right: 1px solid var(--outline-variant);
  padding: 16px 0;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 4px;
  position: relative;
  background: var(--surface-container-lowest);
}
.timeline-line {
  position: absolute;
  left: 50%;
  top: 12px;
  bottom: 12px;
  transform: translateX(-50%);
  width: 2px;
  background: var(--outline-variant);
  opacity: 0.3;
  border-radius: var(--radius-full);
}
.timeline-line-active {
  position: absolute;
  left: 50%;
  transform: translateX(-50%);
  width: 2px;
  background: var(--secondary);
  border-radius: var(--radius-full);
  box-shadow: 0 0 8px rgba(0, 103, 126, 0.6);
  transition: top 0.3s;
}
.day-btn {
  width: 100%;
  padding: 8px 12px;
  text-align: left;
  font-family: var(--font-label);
  font-size: var(--text-label-sm);
  font-weight: 500;
  color: var(--on-surface-variant);
  border-radius: 0 var(--radius-sm) var(--radius-sm) 0;
  border-left: 2px solid transparent;
  transition: all 0.2s;
  position: relative;
  z-index: 2;
}
.day-btn:hover {
  color: var(--on-surface);
  background: var(--surface-variant);
}
.day-btn.active {
  color: var(--secondary);
  background: var(--secondary-fixed);
  border-left-color: var(--secondary);
  font-weight: 600;
}
.timeline-more {
  margin-top: 4px;
  color: var(--outline-variant);
  font-size: 20px;
}

/* Day Content */
.day-content {
  flex: 1;
  padding: 20px 24px;
  overflow-y: auto;
  background: var(--surface-container-lowest);
}
.day-header {
  display: flex;
  justify-content: space-between;
  align-items: flex-end;
  padding-bottom: 16px;
  border-bottom: 1px solid var(--outline-variant);
  margin-bottom: 24px;
}
.day-theme {
  font-family: var(--font-headline);
  font-size: var(--text-headline-md);
  font-weight: 600;
  color: var(--on-surface);
}
.day-date {
  font-size: var(--text-label-sm);
  color: var(--on-surface-variant);
  margin-top: 4px;
}
.day-badge {
  padding: 4px 12px;
  background: var(--surface-container-high);
  border-radius: var(--radius-full);
  font-size: var(--text-label-sm);
  font-weight: 500;
  color: var(--on-surface-variant);
  flex-shrink: 0;
}
.timeline-items {
  display: flex;
  flex-direction: column;
}

/* Cost Summary */
.cost-summary {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 14px 24px;
  background: var(--surface-container-low);
  border-top: 1px solid var(--surface-variant);
  flex-shrink: 0;
}
.cost-items {
  display: flex;
  gap: 20px;
}
.cost-item {
  display: flex;
  flex-direction: column;
}
.cost-label {
  font-size: var(--text-label-sm);
  color: var(--on-surface-variant);
  text-transform: uppercase;
  letter-spacing: 0.05em;
}
.cost-value {
  font-family: var(--font-label);
  font-size: var(--text-label-md);
  font-weight: 600;
  color: var(--on-surface);
}
.cost-total {
  display: flex;
  flex-direction: column;
  align-items: flex-end;
  padding-left: 16px;
  border-left: 1px solid var(--outline-variant);
}
.total-label {
  font-size: var(--text-label-sm);
  color: var(--on-surface-variant);
  text-transform: uppercase;
  letter-spacing: 0.05em;
}
.total-value {
  font-family: var(--font-headline);
  font-size: var(--text-headline-md);
  font-weight: 600;
  color: var(--secondary);
}
</style>