<script setup lang="ts">
import { computed } from 'vue'
import type { ChatItem } from '../../types/chat'
import { parseQuestionOptions } from '../../utils/questionOptions'
import DecisionCard from './DecisionCard.vue'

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
  <div class="question-dock">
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
    <p class="question-disclaimer">内容由 AI 生成，请核实重要信息</p>
  </div>
</template>

<style scoped>
.question-dock {
  --card-max-h: 60vh;
  position: relative;
  z-index: 5;
  display: flex;
  width: min(var(--app-content-max), calc(100% - 48px));
  min-height: 0;
  flex: none;
  flex-direction: column;
  margin: 0 auto;
  padding-bottom: 14px;
  overflow: visible;
}

@supports (height: 1cqh) {
  .question-dock {
    --card-max-h: 60cqh;
  }
}

.question-dock .docked-question-card {
  box-shadow: var(--app-shadow-md);
}

.question-disclaimer {
  height: 22px;
  flex: none;
  margin: 2px 0 0;
  color: var(--app-text-tertiary);
  font-size: 11px;
  line-height: 22px;
  text-align: center;
}

@media (max-width: 860px) {
  .question-dock {
    width: calc(100% - 32px);
    padding-bottom: max(14px, env(safe-area-inset-bottom));
  }
}

@media (max-width: 480px) {
  .question-dock {
    width: calc(100% - 20px);
  }
}
</style>
