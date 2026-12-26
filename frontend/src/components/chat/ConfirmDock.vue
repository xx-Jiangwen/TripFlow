<script setup lang="ts">
import { computed } from 'vue'
import type { ChatItem } from '../../types/chat'
import type { DecisionOption } from '../../utils/questionOptions'
import DecisionCard from './DecisionCard.vue'
import DecisionDock from './DecisionDock.vue'

type ConfirmRequest = Extract<ChatItem, { kind: 'confirm' }>

const props = defineProps<{
  confirm: ConfirmRequest
}>()
const emit = defineEmits<{
  confirm: [approve: boolean]
}>()

const isSaveItinerary = computed(() => (
  props.confirm.plugin === 'trip-workspace' && props.confirm.tool === 'save_itinerary'
))
const title = computed(() => isSaveItinerary.value ? '确认保存行程' : '需要你确认')
const detail = computed(() => {
  if (isSaveItinerary.value) {
    return [
      '保存行程到旅行工作区',
      '确认后才会写入“我的行程”，之后可在行程页继续编辑。',
    ].join('\n')
  }
  const args = JSON.stringify(props.confirm.args, null, 2) || '{}'
  return `执行 ${props.confirm.plugin} · ${props.confirm.tool}\n${args}`
})
const options = computed<DecisionOption[]>(() => (
  isSaveItinerary.value
    ? [
        { value: 'deny', label: '取消' },
        { value: 'approve', label: '确认保存' },
      ]
    : [
        { value: 'deny', label: '取消' },
        { value: 'approve', label: '确认执行' },
      ]
))
</script>

<template>
  <DecisionDock class="confirm-dock">
    <DecisionCard
      :key="confirm.id"
      class="docked-confirm-card"
      :question="title"
      :detail="detail"
      :options="options"
      :recommended-index="-1"
      :free-text="false"
      skip-label="取消"
      @answer="emit('confirm', $event === 'approve')"
      @dismiss="emit('confirm', false)"
    />
  </DecisionDock>
</template>
