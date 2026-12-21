<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import {
  Check,
  CircleQuestionMark,
  CornerDownLeft,
  MessageSquare,
  X,
} from '@lucide/vue'

export interface DecisionOption {
  value: string
  label: string
  description?: string
}

const props = withDefaults(defineProps<{
  question: string
  options: DecisionOption[]
  inputType?: 'text' | 'date' | 'date_range'
  min?: string
  max?: string
  recommendedIndex?: number
  freeText?: boolean
  placeholder?: string
  detail?: string
  submitLabel?: string
}>(), {
  inputType: 'text',
  min: '',
  max: '',
  recommendedIndex: 0,
  freeText: true,
  placeholder: '输入你的回答',
  submitLabel: '提交',
})

const emit = defineEmits<{
  answer: [value: string]
  dismiss: []
}>()

function recommendedSelection(): number | null {
  return props.recommendedIndex >= 0 && props.recommendedIndex < props.options.length
    ? props.recommendedIndex
    : null
}

const answerText = ref('')
const selectedIndex = ref<number | null>(recommendedSelection())
const submitted = ref(false)
const dateValue = ref('')
const rangeStart = ref('')
const rangeEnd = ref('')

watch(answerText, (value) => {
  selectedIndex.value = value.length ? null : recommendedSelection()
})

const ISO_DATE = /^\d{4}-\d{2}-\d{2}$/

function isAllowedDate(value: string): boolean {
  if (!ISO_DATE.test(value)) return false
  if (props.min && value < props.min) return false
  if (props.max && value > props.max) return false
  return true
}

const rangeStartAllowed = computed(() => isAllowedDate(rangeStart.value))
const rangeEndAllowed = computed(() => isAllowedDate(rangeEnd.value))
const rangeIsBackwards = computed(() => (
  rangeStartAllowed.value
  && rangeEndAllowed.value
  && rangeEnd.value < rangeStart.value
))
const returnMin = computed(() => (
  rangeStart.value && (!props.min || rangeStart.value > props.min)
    ? rangeStart.value
    : props.min || undefined
))

const canSubmit = computed(() => {
  if (submitted.value) return false
  if (props.inputType === 'date') return isAllowedDate(dateValue.value)
  if (props.inputType === 'date_range') {
    return rangeStartAllowed.value && rangeEndAllowed.value && !rangeIsBackwards.value
  }
  return answerText.value.trim().length > 0
    || (
      selectedIndex.value !== null
      && props.options[selectedIndex.value] !== undefined
    )
})

function choose(index: number) {
  selectedIndex.value = index
}

function submit() {
  if (!canSubmit.value) return
  let value = ''
  if (props.inputType === 'date') {
    value = dateValue.value
  } else if (props.inputType === 'date_range') {
    value = `${rangeStart.value} 至 ${rangeEnd.value}`
  } else {
    const typed = answerText.value.trim()
    const chosen = selectedIndex.value === null
      ? ''
      : props.options[selectedIndex.value]?.value || ''
    value = typed || chosen
  }
  if (!value) return
  submitted.value = true
  emit('answer', value)
}

function onKeydown(event: KeyboardEvent) {
  if (event.isComposing) return
  if (event.key === 'Enter') {
    event.preventDefault()
    submit()
  }
}
</script>

<template>
  <section class="decision-card">
    <header class="decision-header">
      <div class="decision-question">
        <CircleQuestionMark :size="16" aria-hidden="true" />
        <span>{{ question }}</span>
      </div>
      <button
        type="button"
        class="decision-close"
        aria-label="关闭"
        @click="emit('dismiss')"
      >
        <X :size="17" />
      </button>
    </header>

    <form class="decision-body" @submit.prevent="submit">
      <pre v-if="detail" class="decision-detail">{{ detail }}</pre>

      <div
        v-if="inputType === 'text' && options.length"
        class="decision-options"
        role="radiogroup"
        :aria-label="question"
      >
        <button
          v-for="(option, index) in options"
          :key="`${index}:${option.value}`"
          type="button"
          class="decision-option"
          :class="{ selected: selectedIndex === index }"
          role="radio"
          :aria-checked="selectedIndex === index"
          @click="choose(index)"
        >
          <span class="option-badge" aria-hidden="true">
            <Check v-if="selectedIndex === index" :size="13" :stroke-width="2.5" />
            <template v-else>{{ index + 1 }}</template>
          </span>
          <span class="option-copy">
            <span class="option-title">
              <strong>{{ option.label }}</strong>
              <span v-if="index === recommendedIndex" class="recommended">推荐</span>
            </span>
            <span v-if="option.description" class="option-description">
              {{ option.description }}
            </span>
          </span>
        </button>
      </div>

      <label v-if="inputType === 'text' && freeText" class="answer-row">
        <MessageSquare :size="16" aria-hidden="true" />
        <input
          v-model="answerText"
          type="text"
          :placeholder="placeholder"
          :aria-label="placeholder"
          autocomplete="off"
          @keydown="onKeydown"
        />
      </label>

      <label v-else-if="inputType === 'date'" class="date-field">
        <span>日期</span>
        <input
          v-model="dateValue"
          type="date"
          aria-label="日期"
          :min="min || undefined"
          :max="max || undefined"
        />
      </label>

      <div v-else-if="inputType === 'date_range'" class="date-fields">
        <label class="date-field">
          <span>出发</span>
          <input
            v-model="rangeStart"
            type="date"
            aria-label="出发日期"
            :min="min || undefined"
            :max="max || undefined"
          />
        </label>
        <label class="date-field">
          <span>返程</span>
          <input
            v-model="rangeEnd"
            type="date"
            aria-label="返程日期"
            :min="returnMin"
            :max="max || undefined"
            :aria-invalid="rangeIsBackwards"
          />
        </label>
      </div>
      <p v-if="rangeIsBackwards" class="date-error" role="alert">
        返程日期不能早于出发日期
      </p>

      <footer class="decision-footer">
        <button
          type="submit"
          class="decision-submit"
          :disabled="!canSubmit"
          :aria-label="submitLabel"
        >
          <span>{{ submitLabel }}</span>
          <CornerDownLeft :size="14" aria-hidden="true" />
        </button>
      </footer>
    </form>
  </section>
</template>

<style scoped>
.decision-card {
  overflow: hidden;
  border: 1px solid var(--app-border);
  border-radius: var(--app-radius-2xl);
  background: var(--app-bg-card);
  color: var(--app-text-primary);
  box-shadow: var(--app-shadow-sm);
}

.decision-header {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  padding: 15px 16px 12px 18px;
  border-bottom: 1px solid var(--app-border-subtle);
}

.decision-question {
  display: flex;
  min-width: 0;
  align-items: flex-start;
  gap: 8px;
  font-size: 14px;
  font-weight: 600;
  line-height: 1.5;
}

.decision-question svg {
  flex: none;
  margin-top: 2px;
  color: var(--app-text-secondary);
}

.decision-close {
  display: grid;
  width: 26px;
  height: 26px;
  flex: none;
  place-items: center;
  margin: -2px -4px 0 0;
  border-radius: var(--app-radius-md);
  background: transparent;
  color: var(--app-text-tertiary);
}

.decision-close:hover {
  background: var(--app-bg-hover);
  color: var(--app-text-primary);
}

.decision-body {
  padding: 16px;
}

.decision-detail {
  max-height: 150px;
  margin: 0 0 12px;
  padding: 9px 11px;
  overflow: auto;
  border: 1px solid var(--app-border-subtle);
  border-radius: var(--app-radius-lg);
  background: var(--app-bg-hover);
  color: var(--app-text-secondary);
  font: 11px/1.55 var(--app-font-mono);
  white-space: pre-wrap;
}

.decision-options {
  display: grid;
  gap: 8px;
}

.decision-option {
  display: flex;
  width: 100%;
  min-height: 52px;
  align-items: flex-start;
  gap: 12px;
  padding: 11px 13px;
  border: 1px solid var(--app-border-subtle);
  border-radius: var(--app-radius-xl);
  background: color-mix(in srgb, var(--app-bg-card) 98%, var(--app-text-primary));
  color: var(--app-text-primary);
  text-align: left;
  transition:
    border-color var(--app-dur-fast) var(--app-ease),
    background var(--app-dur-fast) var(--app-ease);
}

.decision-option:hover {
  border-color: var(--app-border-solid);
  background: var(--app-bg-selected);
}

.decision-option.selected {
  border-color: var(--app-border-solid);
  background: var(--app-bg-selected);
  box-shadow: 0 0 0 1px var(--app-border-solid);
}

.option-badge {
  display: grid;
  width: 22px;
  height: 22px;
  flex: none;
  place-items: center;
  border: 1px solid var(--app-border-solid);
  border-radius: var(--app-radius-md);
  background: var(--app-bg-card);
  color: var(--app-text-tertiary);
  font-size: 11px;
  font-weight: 600;
  line-height: 1;
}

.decision-option.selected .option-badge {
  border-color: var(--app-bg-strong);
  background: var(--app-bg-strong);
  color: var(--app-text-inverse);
}

.option-copy {
  display: flex;
  min-width: 0;
  flex: 1;
  flex-direction: column;
  gap: 3px;
}

.option-title {
  display: flex;
  min-width: 0;
  align-items: center;
  gap: 8px;
  line-height: 1.4;
}

.option-title strong {
  overflow: hidden;
  font-size: 14px;
  font-weight: 600;
  text-overflow: ellipsis;
}

.recommended {
  flex: none;
  padding: 1px 6px;
  border-radius: var(--app-radius-pill);
  background: var(--app-brand);
  color: var(--app-text-inverse);
  font-size: 10px;
  font-weight: 600;
  line-height: 1.55;
}

.option-description {
  color: var(--app-text-secondary);
  font-size: 12px;
  line-height: 1.45;
}

.answer-row {
  display: flex;
  height: 44px;
  align-items: center;
  gap: 10px;
  margin-top: 10px;
  padding: 0 13px;
  border: 1px solid var(--app-border-subtle);
  border-radius: var(--app-radius-xl);
  background: color-mix(in srgb, var(--app-bg-card) 98%, var(--app-text-primary));
  color: var(--app-text-tertiary);
  transition:
    border-color var(--app-dur-fast) var(--app-ease),
    background var(--app-dur-fast) var(--app-ease);
}

.answer-row:focus-within {
  border-color: var(--app-border-solid);
  background: var(--app-bg-selected);
  color: var(--app-text-secondary);
}

.answer-row input {
  width: 100%;
  min-width: 0;
  height: 100%;
  padding: 0;
  border: 0;
  outline: none;
  background: transparent;
  color: var(--app-text-primary);
  font-size: 13px;
}

.answer-row input::placeholder {
  color: var(--app-text-tertiary);
  opacity: 1;
}

.date-fields {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px;
}

.date-field {
  display: grid;
  min-width: 0;
  gap: 6px;
  color: var(--app-text-secondary);
  font-size: 11px;
}

.date-field input {
  width: 100%;
  min-width: 0;
  height: 42px;
  padding: 0 11px;
  border: 1px solid var(--app-border-subtle);
  border-radius: var(--app-radius-xl);
  outline: none;
  background: color-mix(in srgb, var(--app-bg-card) 98%, var(--app-text-primary));
  color: var(--app-text-primary);
  font: 13px var(--app-font);
}

.date-field input:focus {
  border-color: var(--app-border-solid);
  background: var(--app-bg-selected);
}

.date-field input[aria-invalid="true"] {
  border-color: var(--app-danger, #c0362c);
}

.date-error {
  margin: 8px 0 0;
  color: var(--app-danger, #c0362c);
  font-size: 11px;
  line-height: 1.4;
}

.decision-footer {
  display: flex;
  justify-content: flex-end;
  padding-top: 12px;
}

.decision-submit {
  display: inline-flex;
  height: var(--app-control-h);
  align-items: center;
  justify-content: center;
  gap: 7px;
  padding: 0 14px;
  border-radius: var(--app-radius-pill);
  background: var(--app-bg-strong);
  color: var(--app-text-inverse);
  font-size: 12px;
  font-weight: 600;
  line-height: 1;
  transition:
    opacity var(--app-dur-fast) var(--app-ease),
    transform var(--app-dur-fast) var(--app-ease);
}

.decision-submit:not(:disabled):active {
  transform: translateY(1px);
}

.decision-submit:disabled {
  opacity: 0.42;
}

@media (max-width: 480px) {
  .decision-header {
    padding: 13px 13px 11px 14px;
  }

  .decision-body {
    padding: 12px;
  }

  .date-fields {
    grid-template-columns: minmax(0, 1fr);
  }
}
</style>
