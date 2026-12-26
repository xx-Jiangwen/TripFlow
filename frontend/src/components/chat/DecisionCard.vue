<script setup lang="ts">
import { computed, nextTick, ref } from 'vue'
import {
  Check,
  ChevronDown,
  ChevronUp,
  CornerDownLeft,
  MessageCircleQuestion,
  Pencil,
  X,
} from '@lucide/vue'
import type { DecisionOption } from '../../utils/questionOptions'
import DateRangeCalendar, { type DateRangeValue } from './DateRangeCalendar.vue'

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
  skipLabel?: string
  showSources?: boolean
}>(), {
  inputType: 'text',
  min: '',
  max: '',
  recommendedIndex: 0,
  freeText: true,
  placeholder: '',
  submitLabel: '提交',
  skipLabel: '跳过',
  showSources: false,
})

const emit = defineEmits<{
  answer: [value: string]
  dismiss: []
  'select-option': [index: number | null]
  'show-sources': []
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
const datePickerOpen = ref(false)
const calendarPopover = ref<HTMLElement | null>(null)
const collapsed = ref(false)

const ISO_DATE = /^\d{4}-\d{2}-\d{2}$/

const answerPlaceholder = computed(() => {
  if (props.placeholder) return props.placeholder
  if (props.inputType === 'date_range') {
    return '输入你的想法，例如：1月10日出发，1月15日返程'
  }
  if (props.inputType === 'date') return '输入你的想法，例如：1月10日'
  return '输入你的想法'
})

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
const canSubmit = computed(() => {
  if (submitted.value) return false
  if (props.freeText && answerText.value.trim().length > 0) return true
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
  answerText.value = ''
  selectedIndex.value = index
  emit('select-option', index)
}

function onAnswerInput(event: Event) {
  const value = (event.target as HTMLInputElement).value
  answerText.value = value
  if (value.trim().length > 0) {
    selectedIndex.value = null
    dateValue.value = ''
    rangeStart.value = ''
    rangeEnd.value = ''
    datePickerOpen.value = false
    emit('select-option', null)
  } else {
    selectedIndex.value = recommendedSelection()
    emit('select-option', selectedIndex.value)
  }
}

function updateCalendarValue(value: string | DateRangeValue) {
  answerText.value = ''
  if (typeof value === 'string') {
    if (props.inputType === 'date') dateValue.value = value
    return
  }
  if (props.inputType === 'date_range') {
    rangeStart.value = value.start
    rangeEnd.value = value.end
  }
}

async function toggleDatePicker() {
  const opening = !datePickerOpen.value
  datePickerOpen.value = opening
  if (!opening) return
  await nextTick()
  calendarPopover.value?.scrollIntoView?.({ block: 'nearest' })
}

function toggleCollapsed() {
  collapsed.value = !collapsed.value
  if (collapsed.value) datePickerOpen.value = false
}

function submit() {
  if (!canSubmit.value) return
  let value = ''
  const typed = answerText.value.trim()
  if (props.freeText && typed) {
    value = typed
  } else if (props.inputType === 'date') {
    value = dateValue.value
  } else if (props.inputType === 'date_range') {
    value = `${rangeStart.value} 至 ${rangeEnd.value}`
  } else {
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
        <MessageCircleQuestion
          class="decision-question-icon"
          :size="17"
          aria-hidden="true"
        />
        <span>{{ question }}</span>
      </div>
      <div class="decision-header-actions">
        <button
          v-if="showSources"
          type="button"
          class="decision-sources"
          aria-label="查看选项来源"
          title="查看选项来源"
          @click="emit('show-sources')"
        >
          查看选项来源
        </button>
        <button
          type="button"
          class="decision-collapse"
          :aria-label="collapsed ? '展开' : '收起'"
          :aria-expanded="!collapsed"
          :title="collapsed ? '展开' : '收起'"
          @click="toggleCollapsed"
        >
          <ChevronDown v-if="collapsed" :size="16" aria-hidden="true" />
          <ChevronUp v-else :size="16" aria-hidden="true" />
        </button>
        <button
          type="button"
          class="decision-close"
          aria-label="关闭"
          @click="emit('dismiss')"
        >
          <X :size="17" />
        </button>
      </div>
    </header>

    <form v-show="!collapsed" class="decision-body" @submit.prevent="submit">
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

      <div
        v-if="inputType === 'date' || inputType === 'date_range'"
        class="date-picker"
      >
        <button
          v-if="inputType === 'date'"
          type="button"
          class="date-trigger"
          aria-label="日期"
          aria-haspopup="dialog"
          :aria-expanded="datePickerOpen"
          @click="toggleDatePicker"
        >
          <span class="date-trigger-label">日期</span>
          <span :class="{ placeholder: !dateValue }">{{ dateValue || '添加日期' }}</span>
        </button>
        <div v-else class="date-fields">
          <button
            type="button"
            class="date-trigger"
            aria-label="出发日期"
            aria-haspopup="dialog"
            :aria-expanded="datePickerOpen"
            @click="toggleDatePicker"
          >
            <span class="date-trigger-label">出发</span>
            <span :class="{ placeholder: !rangeStart }">{{ rangeStart || '添加日期' }}</span>
          </button>
          <button
            type="button"
            class="date-trigger"
            aria-label="返程日期"
            aria-haspopup="dialog"
            :aria-expanded="datePickerOpen"
            :aria-invalid="rangeIsBackwards"
            @click="toggleDatePicker"
          >
            <span class="date-trigger-label">返程</span>
            <span :class="{ placeholder: !rangeEnd }">{{ rangeEnd || '添加日期' }}</span>
          </button>
        </div>
        <div v-if="datePickerOpen" ref="calendarPopover" class="calendar-popover">
          <DateRangeCalendar
            :mode="inputType === 'date' ? 'single' : 'range'"
            :model-value="inputType === 'date' ? dateValue : { start: rangeStart, end: rangeEnd }"
            :min="min"
            :max="max"
            @update:model-value="updateCalendarValue"
            @close="datePickerOpen = false"
          />
        </div>
      </div>
      <p
        v-if="!answerText.trim() && rangeIsBackwards"
        class="date-error"
        role="alert"
      >
        返程日期不能早于出发日期
      </p>

      <label v-if="freeText" class="answer-row">
        <Pencil class="decision-answer-icon" :size="15" aria-hidden="true" />
        <input
          :value="answerText"
          type="text"
          :placeholder="answerPlaceholder"
          :aria-label="answerPlaceholder"
          autocomplete="off"
          @input="onAnswerInput"
          @keydown="onKeydown"
        />
      </label>

      <footer class="decision-footer">
        <button
          type="button"
          class="decision-skip"
          @click="emit('dismiss')"
        >
          {{ skipLabel }}
        </button>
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
  display: flex;
  max-height: var(--card-max-h, none);
  flex-direction: column;
  overflow: visible;
  border: 1px solid var(--app-border);
  border-radius: var(--app-radius-2xl);
  background: var(--app-bg-card);
  color: var(--app-text-primary);
  box-shadow: var(--app-shadow-sm);
}

.decision-header {
  display: flex;
  flex: none;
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

.decision-question-icon {
  flex: none;
  margin-top: 2px;
  color: var(--app-text-secondary);
}

.decision-header-actions {
  display: inline-flex;
  flex: none;
  align-items: center;
  gap: 2px;
  margin: -2px -4px 0 0;
}

.decision-collapse,
.decision-close {
  display: grid;
  width: 26px;
  height: 26px;
  flex: none;
  place-items: center;
  border-radius: var(--app-radius-md);
  background: transparent;
  color: var(--app-text-tertiary);
}

.decision-sources {
  min-height: 26px;
  padding: 0 7px;
  border-radius: var(--app-radius-md);
  background: transparent;
  color: var(--app-brand-deep);
  font-size: 10px;
  font-weight: 600;
  white-space: nowrap;
}

.decision-sources:hover {
  background: var(--app-bg-hover);
}

.decision-collapse:hover,
.decision-close:hover {
  background: var(--app-bg-hover);
  color: var(--app-text-primary);
}

.decision-body {
  display: flex;
  min-height: 0;
  flex: 0 1 auto;
  flex-direction: column;
  padding: 16px;
}

.decision-detail {
  flex: none;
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
  min-height: 0;
  flex: 0 1 auto;
  gap: 8px;
  overflow-y: auto;
  overscroll-behavior: contain;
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
  display: -webkit-box;
  overflow: hidden;
  color: var(--app-text-secondary);
  font-size: 12px;
  line-height: 1.45;
  -webkit-box-orient: vertical;
  -webkit-line-clamp: 3;
}

.answer-row {
  display: flex;
  flex: none;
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

.answer-row input:focus,
.answer-row input:focus-visible {
  outline: 0;
  box-shadow: none;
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

.date-picker {
  position: relative;
  flex: none;
}

.date-trigger {
  display: grid;
  width: 100%;
  min-width: 0;
  min-height: 54px;
  align-content: center;
  gap: 3px;
  padding: 8px 12px;
  border: 1px solid var(--app-border-subtle);
  border-radius: var(--app-radius-xl);
  background: color-mix(in srgb, var(--app-bg-card) 98%, var(--app-text-primary));
  color: var(--app-text-primary);
  text-align: left;
}

.date-trigger:hover,
.date-trigger:focus-visible {
  border-color: var(--app-border-solid);
  background: var(--app-bg-selected);
}

.date-trigger[aria-invalid="true"] {
  border-color: var(--app-danger, #c0362c);
}

.date-trigger-label {
  color: var(--app-text-secondary);
  font-size: 10px;
  font-weight: 550;
}

.date-trigger .placeholder {
  color: var(--app-text-tertiary);
}

.calendar-popover {
  position: absolute;
  z-index: 40;
  bottom: calc(100% + 8px);
  left: 0;
  width: min(520px, 100%);
}

.date-error {
  flex: none;
  margin: 8px 0 0;
  color: var(--app-danger, #c0362c);
  font-size: 11px;
  line-height: 1.4;
}

.decision-footer {
  display: flex;
  flex: none;
  align-items: center;
  justify-content: flex-end;
  gap: 8px;
  padding-top: 12px;
}

.decision-skip {
  display: inline-flex;
  height: var(--app-control-h);
  align-items: center;
  justify-content: center;
  padding: 0 14px;
  border: 1px solid var(--app-border-solid);
  border-radius: var(--app-radius-pill);
  background: transparent;
  color: var(--app-text-secondary);
  font-size: 12px;
  font-weight: 600;
  line-height: 1;
}

.decision-skip:hover {
  background: var(--app-bg-hover);
  color: var(--app-text-primary);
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
