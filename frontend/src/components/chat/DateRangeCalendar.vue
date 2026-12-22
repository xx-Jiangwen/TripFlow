<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { ChevronLeft, ChevronRight } from '@lucide/vue'

export interface DateRangeValue {
  start: string
  end: string
}

interface CalendarCell {
  iso: string
  day: number
  inMonth: boolean
  disabled: boolean
  today: boolean
}

const props = withDefaults(defineProps<{
  mode: 'single' | 'range'
  modelValue?: string | DateRangeValue
  min?: string
  max?: string
}>(), {
  modelValue: '',
  min: '',
  max: '',
})

const emit = defineEmits<{
  'update:modelValue': [value: string | DateRangeValue]
  close: []
}>()

const ISO_DATE = /^\d{4}-\d{2}-\d{2}$/
const WEEKDAYS = ['日', '一', '二', '三', '四', '五', '六']
const COMPACT_WIDTH_PX = 480
const root = ref<HTMLElement | null>(null)
const compact = ref(false)
const selectionStart = ref('')
const selectionEnd = ref('')
const viewMonth = ref('')
let resizeObserver: ResizeObserver | null = null

function isIso(value: unknown): value is string {
  return typeof value === 'string' && ISO_DATE.test(value)
}

function localToday(): string {
  const now = new Date()
  const month = String(now.getMonth() + 1).padStart(2, '0')
  const day = String(now.getDate()).padStart(2, '0')
  return `${now.getFullYear()}-${month}-${day}`
}

function monthKey(iso: string): string {
  return iso.slice(0, 7)
}

function shiftMonth(key: string, delta: number): string {
  const [year, month] = key.split('-').map(Number)
  const shifted = new Date(Date.UTC(year, month - 1 + delta, 1))
  return `${shifted.getUTCFullYear()}-${String(shifted.getUTCMonth() + 1).padStart(2, '0')}`
}

function monthLabel(key: string): string {
  const [year, month] = key.split('-').map(Number)
  return `${year}年${month}月`
}

function clampToBounds(iso: string): string {
  if (props.min && iso < props.min) return props.min
  if (props.max && iso > props.max) return props.max
  return iso
}

function syncSelection() {
  if (props.mode === 'range') {
    const value = props.modelValue
    selectionStart.value = typeof value === 'object' && value
      ? isIso(value.start) ? value.start : ''
      : ''
    selectionEnd.value = typeof value === 'object' && value
      ? isIso(value.end) ? value.end : ''
      : ''
  } else {
    selectionStart.value = isIso(props.modelValue) ? props.modelValue : ''
    selectionEnd.value = ''
  }
}

function initialViewMonth(): string {
  const selected = selectionStart.value || selectionEnd.value
  return monthKey(clampToBounds(isIso(selected) ? selected : localToday()))
}

syncSelection()
viewMonth.value = initialViewMonth()

watch(
  () => props.modelValue,
  () => syncSelection(),
  { deep: true },
)

const today = localToday()
const months = computed(() => (
  compact.value
    ? [viewMonth.value]
    : [viewMonth.value, shiftMonth(viewMonth.value, 1)]
))

function isDisabled(iso: string): boolean {
  return Boolean((props.min && iso < props.min) || (props.max && iso > props.max))
}

function cellsFor(key: string): CalendarCell[] {
  const [year, month] = key.split('-').map(Number)
  const first = new Date(Date.UTC(year, month - 1, 1))
  const gridStart = new Date(first)
  gridStart.setUTCDate(1 - first.getUTCDay())
  return Array.from({ length: 42 }, (_, index) => {
    const current = new Date(gridStart)
    current.setUTCDate(gridStart.getUTCDate() + index)
    const iso = [
      current.getUTCFullYear(),
      String(current.getUTCMonth() + 1).padStart(2, '0'),
      String(current.getUTCDate()).padStart(2, '0'),
    ].join('-')
    return {
      iso,
      day: current.getUTCDate(),
      inMonth: current.getUTCFullYear() === year && current.getUTCMonth() === month - 1,
      disabled: isDisabled(iso),
      today: iso === today,
    }
  })
}

function isSelected(iso: string): boolean {
  return props.mode === 'single'
    ? selectionStart.value === iso
    : selectionStart.value === iso || selectionEnd.value === iso
}

function isInRange(iso: string): boolean {
  return props.mode === 'range'
    && Boolean(selectionStart.value && selectionEnd.value)
    && selectionStart.value <= iso
    && iso <= selectionEnd.value
}

function choose(iso: string) {
  if (isDisabled(iso)) return
  if (props.mode === 'single') {
    selectionStart.value = iso
    selectionEnd.value = ''
    emit('update:modelValue', iso)
    return
  }
  if (!selectionStart.value || (selectionStart.value && selectionEnd.value)) {
    selectionStart.value = iso
    selectionEnd.value = ''
  } else if (iso < selectionStart.value) {
    selectionStart.value = iso
    selectionEnd.value = ''
  } else {
    selectionEnd.value = iso
  }
  emit('update:modelValue', {
    start: selectionStart.value,
    end: selectionEnd.value,
  })
}

function clear() {
  selectionStart.value = ''
  selectionEnd.value = ''
  emit('update:modelValue', props.mode === 'single' ? '' : { start: '', end: '' })
  emit('close')
}

function measure() {
  const width = root.value?.clientWidth || 0
  if (width > 0) compact.value = width < COMPACT_WIDTH_PX
}

function onKeydown(event: KeyboardEvent) {
  if (event.key === 'Escape') {
    event.preventDefault()
    emit('close')
  }
}

onMounted(() => {
  window.addEventListener('keydown', onKeydown)
  nextTick(measure)
  if (typeof ResizeObserver !== 'undefined' && root.value) {
    resizeObserver = new ResizeObserver(measure)
    resizeObserver.observe(root.value)
  }
})

onBeforeUnmount(() => {
  window.removeEventListener('keydown', onKeydown)
  resizeObserver?.disconnect()
})
</script>

<template>
  <div
    ref="root"
    class="date-range-calendar"
    :class="{ compact }"
    role="dialog"
    aria-label="选择日期"
  >
    <header class="calendar-nav">
      <button
        type="button"
        class="month-arrow"
        aria-label="上一月"
        @click="viewMonth = shiftMonth(viewMonth, -1)"
      >
        <ChevronLeft :size="16" aria-hidden="true" />
      </button>
      <div class="month-headings" :class="{ compact }">
        <span v-for="month in months" :key="month">{{ monthLabel(month) }}</span>
      </div>
      <button
        type="button"
        class="month-arrow"
        aria-label="下一月"
        @click="viewMonth = shiftMonth(viewMonth, 1)"
      >
        <ChevronRight :size="16" aria-hidden="true" />
      </button>
    </header>

    <div class="calendar-months" :class="{ compact }">
      <section v-for="month in months" :key="month" class="calendar-month">
        <div class="calendar-weekdays" aria-hidden="true">
          <span v-for="weekday in WEEKDAYS" :key="weekday">{{ weekday }}</span>
        </div>
        <div class="calendar-days">
          <template
            v-for="cell in cellsFor(month)"
            :key="cell.iso"
          >
            <span
              v-if="!compact && !cell.inMonth"
              class="calendar-day placeholder"
              aria-hidden="true"
            />
            <button
              v-else
              type="button"
              class="calendar-day"
              :class="{
                outside: !cell.inMonth,
                today: cell.today,
                selected: isSelected(cell.iso),
                'range-start': mode === 'range' && selectionStart === cell.iso,
                'range-end': mode === 'range' && selectionEnd === cell.iso,
                'in-range': isInRange(cell.iso),
              }"
              :data-date="cell.iso"
              :aria-label="cell.iso"
              :aria-pressed="isSelected(cell.iso)"
              :disabled="cell.disabled"
              @click="choose(cell.iso)"
            >
              {{ cell.day }}
            </button>
          </template>
        </div>
      </section>
    </div>

    <footer class="calendar-footer">
      <button type="button" class="calendar-clear" @click="clear">清除</button>
      <button type="button" class="calendar-done" @click="emit('close')">完成</button>
    </footer>
  </div>
</template>

<style scoped>
.date-range-calendar {
  width: min(520px, 100%);
  padding: 12px 14px 10px;
  border: 1px solid var(--app-border);
  border-radius: 16px;
  background: var(--app-bg-card);
  color: var(--app-text-primary);
  box-shadow: var(--app-shadow-lg);
}

.calendar-nav {
  display: grid;
  grid-template-columns: 30px minmax(0, 1fr) 30px;
  align-items: center;
  gap: 8px;
  margin-bottom: 8px;
}

.month-arrow {
  display: grid;
  width: 30px;
  height: 30px;
  place-items: center;
  border-radius: 9px;
  background: transparent;
  color: var(--app-text-secondary);
}

.month-arrow:hover {
  background: var(--app-bg-hover);
  color: var(--app-text-primary);
}

.month-headings {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 20px;
  text-align: center;
}

.month-headings.compact {
  grid-template-columns: minmax(0, 1fr);
}

.month-headings span {
  font-size: 13px;
  font-weight: 650;
}

.calendar-months {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 20px;
}

.calendar-months.compact {
  grid-template-columns: minmax(0, 1fr);
}

.calendar-weekdays,
.calendar-days {
  display: grid;
  grid-template-columns: repeat(7, minmax(0, 1fr));
}

.calendar-weekdays {
  margin-bottom: 4px;
  color: var(--app-text-tertiary);
  font-size: 10px;
  text-align: center;
}

.calendar-day {
  position: relative;
  display: grid;
  width: 30px;
  height: 30px;
  place-self: center;
  place-items: center;
  border-radius: 9px;
  background: transparent;
  color: var(--app-text-primary);
  font-size: 11px;
  font-variant-numeric: tabular-nums;
}

.calendar-day:hover:not(:disabled):not(.selected) {
  background: var(--app-bg-hover);
}

.calendar-day.outside {
  color: var(--app-text-tertiary);
}

.calendar-day.placeholder {
  pointer-events: none;
}

.calendar-day.today:not(.selected) {
  background: color-mix(in srgb, var(--app-text-primary) 7%, var(--app-bg-card));
}

.calendar-day.in-range:not(.selected) {
  border-radius: 0;
  background: color-mix(in srgb, var(--app-bg-strong) 10%, var(--app-bg-card));
}

.calendar-day.selected {
  background: var(--app-bg-strong);
  color: var(--app-text-inverse);
  font-weight: 650;
}

.calendar-day:disabled {
  background: transparent;
  color: color-mix(in srgb, var(--app-text-tertiary) 42%, transparent);
  cursor: not-allowed;
}

.calendar-footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin-top: 10px;
  padding-top: 10px;
  border-top: 1px solid var(--app-border-subtle);
}

.calendar-clear {
  padding: 6px 8px;
  border-radius: 9px;
  background: transparent;
  color: var(--app-text-secondary);
  font-size: 12px;
}

.calendar-clear:hover {
  background: var(--app-bg-hover);
  color: var(--app-text-primary);
}

.calendar-done {
  min-width: 60px;
  height: 32px;
  padding: 0 16px;
  border-radius: 999px;
  background: var(--app-bg-strong);
  color: var(--app-text-inverse);
  font-size: 12px;
  font-weight: 600;
}

@media (max-width: 560px) {
  .calendar-months {
    grid-template-columns: minmax(0, 1fr);
  }

  .month-headings {
    grid-template-columns: minmax(0, 1fr);
  }

  .calendar-month:nth-child(2),
  .month-headings span:nth-child(2) {
    display: none;
  }
}
</style>
