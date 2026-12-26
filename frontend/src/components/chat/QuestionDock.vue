<script setup lang="ts">
import { computed } from 'vue'
import type { ChatItem } from '../../types/chat'
import { parseQuestionOptions } from '../../utils/questionOptions'
import DecisionCard from './DecisionCard.vue'
import DecisionDock from './DecisionDock.vue'

type NeedInputQuestion = Extract<ChatItem, { kind: 'need_input' }>

const props = defineProps<{
  question: NeedInputQuestion
  showSources?: boolean
}>()
const emit = defineEmits<{
  answer: [value: string]
  dismiss: []
  'select-option': [index: number | null]
  'show-sources': []
}>()

const options = computed(() => parseQuestionOptions(props.question.options || []))
const decisionInputType = computed(() =>
  props.question.inputType === 'party' ? 'text' : props.question.inputType,
)
</script>

<template>
  <DecisionDock class="question-dock">
    <DecisionCard
      :key="question.id"
      class="docked-question-card"
      :question="question.question"
      :options="options"
      :input-type="decisionInputType"
      :min="question.min"
      :max="question.max"
      :show-sources="Boolean(showSources)"
      @answer="emit('answer', $event)"
      @dismiss="emit('dismiss')"
      @select-option="emit('select-option', $event)"
      @show-sources="emit('show-sources')"
    />
  </DecisionDock>
</template>
