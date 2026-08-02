<template>
  <div class="itinerary-card">
    <div v-if="!itinerary" class="empty-state">
      <p>输入旅行需求，生成专属行程</p>
    </div>
    <template v-else>
      <div class="itinerary-header">
        <h3>{{ itinerary.title }}</h3>
        <el-tag :type="statusType" size="small">
          {{ statusText }}
        </el-tag>
      </div>
      <div class="total-cost">
        总花费预估：<span class="cost-value">¥{{ itinerary.total_cost_estimate }}</span>
      </div>
      <el-collapse v-model="activeDays" class="day-list">
        <el-collapse-item
          v-for="day in itinerary.days"
          :key="day.day_index"
          :name="day.day_index"
        >
          <template #title>
            <span class="day-title">
              第{{ day.day_index }}天 · {{ day.theme }}
              <span class="day-cost">(¥{{ day.cost_estimate }})</span>
            </span>
          </template>
          <PlanItemRow
            v-for="(item, i) in day.items"
            :key="i"
            :item="item"
            @click="handlePOIClick"
          />
        </el-collapse-item>
      </el-collapse>
    </template>
  </div>
</template>

<script setup lang="ts">
import { ref, computed } from 'vue'
import type { Itinerary, PlanItem } from '../types/itinerary'
import PlanItemRow from './PlanItemRow.vue'

const props = defineProps<{ itinerary: Itinerary | null }>()
const emit = defineEmits<{ 'poi-click': [item: PlanItem] }>()

const activeDays = ref<number[]>([])

const statusType = computed(() => {
  const map: Record<string, string> = { ok: 'success', partial: 'warning', error: 'danger' }
  return map[props.itinerary?.status || ''] || 'info'
})

const statusText = computed(() => {
  const map: Record<string, string> = { ok: '已完成', partial: '部分结果', error: '生成失败' }
  return map[props.itinerary?.status || ''] || ''
})

function handlePOIClick(item: PlanItem) {
  emit('poi-click', item)
}
</script>

<style scoped>
.itinerary-card {
  padding: 20px;
}
.empty-state {
  display: flex;
  align-items: center;
  justify-content: center;
  height: 300px;
  color: #909399;
  font-size: 16px;
}
.itinerary-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 8px;
}
.itinerary-header h3 {
  font-size: 18px;
  margin: 0;
}
.total-cost {
  margin-bottom: 16px;
  font-size: 14px;
  color: #606266;
}
.cost-value {
  color: #e6a23c;
  font-weight: bold;
  font-size: 16px;
}
.day-title {
  font-size: 14px;
}
.day-cost {
  color: #909399;
  font-size: 13px;
  margin-left: 8px;
}
.day-list {
  background: transparent;
}
</style>