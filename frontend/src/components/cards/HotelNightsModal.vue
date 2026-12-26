<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref } from 'vue'
import { X } from '@lucide/vue'

const props = withDefaults(defineProps<{
  hotelName: string
  city: string
  checkin: string
  checkout: string
  totalNights: number
  splitAllowed?: boolean
  maxExtraSegments?: number
  busy?: boolean
}>(), {
  splitAllowed: true,
  maxExtraSegments: 2,
  busy: false,
})
const emit = defineEmits<{
  cancel: []
  confirm: [selection: { start_night: number; nights: number }]
}>()

const dialog = ref<HTMLElement | null>(null)
const checkinInput = ref<HTMLInputElement | null>(null)
const selectedCheckin = ref(props.checkin)
const selectedCheckout = ref(props.checkout)

function isoDate(value: string): Date | null {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(value)
  if (!match) return null
  const date = new Date(Date.UTC(Number(match[1]), Number(match[2]) - 1, Number(match[3])))
  return Number.isNaN(date.getTime()) || date.toISOString().slice(0, 10) !== value
    ? null
    : date
}

function dayDistance(start: string, end: string): number | null {
  const first = isoDate(start)
  const last = isoDate(end)
  if (!first || !last) return null
  return Math.round((last.getTime() - first.getTime()) / 86_400_000)
}

const originalStart = computed(() => isoDate(props.checkin))
const originalEnd = computed(() => isoDate(props.checkout))
const startOffset = computed(() => dayDistance(props.checkin, selectedCheckin.value))
const endOffset = computed(() => dayDistance(props.checkin, selectedCheckout.value))
const nights = computed(() => dayDistance(selectedCheckin.value, selectedCheckout.value))
const startNight = computed(() => startOffset.value ?? 0)
const beforeNights = computed(() => Math.max(0, startOffset.value ?? 0))
const afterNights = computed(() => Math.max(
  0,
  props.totalNights - (endOffset.value ?? props.totalNights),
))
const extraSegments = computed(() => (
  Number(beforeNights.value > 0) + Number(afterNights.value > 0)
))
const splitting = computed(() => extraSegments.value > 0)
const capacity = computed(() => (
  props.splitAllowed ? Math.max(0, props.maxExtraSegments) : 0
))
const validationMessage = computed(() => {
  if (!originalStart.value || !originalEnd.value || props.totalNights < 1) {
    return '原住宿日期不完整，暂时无法选择入住时间段。'
  }
  if (
    !isoDate(selectedCheckin.value)
    || !isoDate(selectedCheckout.value)
    || startOffset.value === null
    || endOffset.value === null
  ) {
    return '请选择有效的入住和退房日期。'
  }
  if (startOffset.value < 0 || endOffset.value > props.totalNights) {
    return `日期必须在 ${props.checkin} 至 ${props.checkout} 的原住宿范围内。`
  }
  if (!nights.value || nights.value < 1) {
    return '退房日期必须晚于入住日期，且至少住 1 晚。'
  }
  if (extraSegments.value > capacity.value) {
    return '所选时间段拆分后的住宿段会超过每个城市 4 段的上限，请调整日期范围。'
  }
  return ''
})
const valid = computed(() => !validationMessage.value)
const disabled = computed(() => props.busy || !props.splitAllowed)

function cancel() {
  if (!props.busy) emit('cancel')
}

function confirm() {
  if (props.busy || !valid.value || !nights.value) return
  emit('confirm', { start_night: startNight.value, nights: nights.value })
}

function onKeydown(event: KeyboardEvent) {
  if (event.key !== 'Escape') return
  event.preventDefault()
  cancel()
}

onMounted(async () => {
  document.addEventListener('keydown', onKeydown)
  await nextTick()
  checkinInput.value?.focus()
})

onUnmounted(() => {
  document.removeEventListener('keydown', onKeydown)
})
</script>

<template>
  <Teleport to="body">
    <div class="hotel-nights-backdrop" @click.self="cancel">
      <section
        ref="dialog"
        class="hotel-nights-modal"
        role="dialog"
        aria-modal="true"
        aria-labelledby="hotel-nights-title"
        aria-describedby="hotel-nights-summary"
      >
        <header>
          <div>
            <span>选择入住时间段</span>
            <h3 id="hotel-nights-title">{{ hotelName }}</h3>
          </div>
          <button
            type="button"
            class="hotel-nights-close"
            aria-label="关闭"
            :disabled="busy"
            @click="cancel"
          ><X :size="17" /></button>
        </header>

        <p id="hotel-nights-summary" class="hotel-nights-summary">
          {{ city }} · {{ checkin }} 入住 · {{ checkout }} 退房 · 共 {{ totalNights }} 晚
        </p>

        <div class="hotel-nights-dates">
          <label class="hotel-nights-field" for="hotel-nights-checkin">
            <span>入住日期</span>
            <input
              id="hotel-nights-checkin"
              ref="checkinInput"
              v-model="selectedCheckin"
              type="date"
              :min="checkin"
              :max="checkout"
              :disabled="disabled"
            />
          </label>
          <label class="hotel-nights-field" for="hotel-nights-checkout">
            <span>退房日期</span>
            <input
              id="hotel-nights-checkout"
              v-model="selectedCheckout"
              type="date"
              :min="checkin"
              :max="checkout"
              :disabled="disabled"
            />
          </label>
        </div>

        <p v-if="!splitAllowed" class="hotel-nights-limit" role="note">
          该城市已达 4 段住宿上限，本次只能住满 {{ totalNights }} 晚。
        </p>
        <p v-else-if="totalNights > 1" class="hotel-nights-hint">
          默认保留整段住宿，也可以只选择前段、后段或中间连续几天入住。
        </p>
        <p v-if="validationMessage" class="hotel-nights-error" role="alert">
          {{ validationMessage }}
        </p>

        <div v-if="valid && splitting" class="hotel-nights-preview" aria-label="拆分预览">
          <div v-if="beforeNights" class="preview-side">
            <span>需重新推荐前段 · {{ beforeNights }} 晚</span>
            <strong>{{ checkin }} → {{ selectedCheckin }}</strong>
            <small>这一段会重新查询其他酒店</small>
          </div>
          <div class="preview-selected">
            <span>所选时间段 · 共 {{ nights }} 晚</span>
            <strong>{{ selectedCheckin }} → {{ selectedCheckout }}</strong>
            <small>保留 {{ hotelName }}，并标记为您选择的酒店</small>
          </div>
          <div v-if="afterNights" class="preview-side">
            <span>需重新推荐后段 · {{ afterNights }} 晚</span>
            <strong>{{ selectedCheckout }} → {{ checkout }}</strong>
            <small>这一段会重新查询其他酒店</small>
          </div>
        </div>
        <p v-else-if="valid" class="hotel-nights-full">
          将入住 {{ totalNights }} 晚（{{ checkin }} → {{ checkout }}），选择该酒店并保留整段住宿。
        </p>

        <footer>
          <button
            type="button"
            class="hotel-nights-cancel"
            :disabled="busy"
            @click="cancel"
          >取消</button>
          <button
            type="button"
            class="hotel-nights-confirm"
            :disabled="busy || !valid"
            @click="confirm"
          >{{ busy ? '正在更新…' : splitting ? '确认并更新剩余住宿' : '确认选择' }}</button>
        </footer>
      </section>
    </div>
  </Teleport>
</template>

<style scoped>
.hotel-nights-backdrop { position: fixed; z-index: 120; inset: 0; display: grid; place-items: center; padding: 20px; background: rgba(20, 24, 35, .42); }
.hotel-nights-modal { width: min(500px, 100%); max-height: min(720px, calc(100vh - 40px)); overflow-y: auto; padding: 18px; border: 1px solid var(--app-border); border-radius: var(--app-radius-xl); background: var(--app-bg-card); box-shadow: var(--app-shadow-md); }
.hotel-nights-modal header { display: flex; align-items: flex-start; justify-content: space-between; gap: 14px; }
.hotel-nights-modal header span { color: var(--app-brand-deep); font-size: 10px; font-weight: 650; letter-spacing: .08em; }
.hotel-nights-modal h3 { margin: 4px 0 0; font-size: 17px; }
.hotel-nights-close { display: grid; width: 30px; height: 30px; flex: none; place-items: center; border-radius: 9px; background: var(--app-bg-hover); color: var(--app-text-secondary); }
.hotel-nights-summary { margin: 10px 0 14px; color: var(--app-text-secondary); font-size: 12px; line-height: 1.55; }
.hotel-nights-dates { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; }
.hotel-nights-field { display: grid; gap: 6px; color: var(--app-text-secondary); font-size: 11px; font-weight: 600; }
.hotel-nights-field input { min-width: 0; min-height: 38px; padding: 0 9px; border: 1px solid var(--app-border); border-radius: var(--app-radius-lg); background: var(--app-bg-content); color: var(--app-text-primary); font: inherit; font-size: 12px; font-variant-numeric: tabular-nums; }
.hotel-nights-limit, .hotel-nights-hint, .hotel-nights-full, .hotel-nights-error { margin: 9px 0 0; color: var(--app-text-tertiary); font-size: 11px; line-height: 1.55; }
.hotel-nights-limit, .hotel-nights-error { color: var(--app-error); }
.hotel-nights-preview { display: grid; gap: 8px; margin-top: 13px; }
.hotel-nights-preview > div { display: grid; gap: 3px; padding: 10px; border: 1px solid var(--app-border-subtle); border-radius: var(--app-radius-lg); background: var(--app-bg-content); }
.hotel-nights-preview .preview-selected { border-color: color-mix(in srgb, var(--app-brand) 38%, var(--app-border)); background: var(--app-brand-soft); }
.hotel-nights-preview span { color: var(--app-brand-deep); font-size: 10px; font-weight: 650; }
.hotel-nights-preview strong { font-size: 12px; font-variant-numeric: tabular-nums; }
.hotel-nights-preview small { color: var(--app-text-tertiary); font-size: 10px; }
.hotel-nights-modal footer { display: flex; justify-content: flex-end; gap: 8px; margin-top: 16px; }
.hotel-nights-modal footer button { min-height: 34px; padding: 0 13px; border-radius: var(--app-radius-lg); font-size: 12px; font-weight: 600; }
.hotel-nights-cancel { border: 1px solid var(--app-border); background: var(--app-bg-card); color: var(--app-text-secondary); }
.hotel-nights-confirm { border: 1px solid var(--app-brand); background: var(--app-brand); color: var(--app-text-inverse); }
.hotel-nights-modal button:disabled, .hotel-nights-field input:disabled { opacity: .55; cursor: not-allowed; }
@media (max-width: 480px) {
  .hotel-nights-dates { grid-template-columns: 1fr; }
}
</style>
