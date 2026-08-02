<template>
  <div class="plan-item" @click="handleClick">
    <el-tag :type="tagType" size="small" class="item-tag">
      {{ typeLabel }}
    </el-tag>
    <span class="item-time" v-if="item.time">{{ item.time }}</span>
    <span class="item-name">{{ item.name }}</span>
    <span class="item-cost" :class="{ free: item.cost === 0 }">
      {{ item.cost > 0 ? `¥${item.cost}` : '免费' }}
    </span>
    <el-popover placement="bottom" :width="300" trigger="click">
      <template #reference>
        <el-button link size="small" class="source-btn">来源</el-button>
      </template>
      <div class="source-content">{{ item.source }}</div>
    </el-popover>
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

const tagType = computed(() => {
  const map: Record<string, string> = { poi: '', transport: 'warning', meal: 'danger', stay: 'success' }
  return map[props.item.type] || ''
})

function handleClick() {
  if (props.item.lat && props.item.lng) {
    emit('click', props.item)
  }
}
</script>

<style scoped>
.plan-item {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 8px 0;
  border-bottom: 1px solid #f0f0f0;
  cursor: pointer;
  transition: background 0.2s;
}
.plan-item:hover {
  background: #f5f7fa;
}
.item-tag {
  flex-shrink: 0;
}
.item-time {
  color: #909399;
  font-size: 13px;
  flex-shrink: 0;
}
.item-name {
  flex: 1;
  font-size: 14px;
}
.item-cost {
  flex-shrink: 0;
  font-size: 13px;
  color: #e6a23c;
  font-weight: 500;
}
.item-cost.free {
  color: #67c23a;
}
.source-btn {
  flex-shrink: 0;
}
.source-content {
  font-size: 13px;
  line-height: 1.6;
  color: #606266;
}
</style>