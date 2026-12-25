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
  busy?: boolean
}>(), {
  splitAllowed: true,
  busy: false,
})
const emit = defineEmits<{ cancel: []; confirm: [nights: number] }>()

const dialog = ref<HTMLElement | null>(null)
const select = ref<HTMLSelectElement | null>(null)
const nights = ref(Math.max(1, props.totalNights))
const minimum = computed(() => (props.splitAllowed ? 1 : props.totalNights))
const choices = computed(() => {
  const out: number[] = []
  for (let value = minimum.value; value <= props.totalNights; value += 1) {
    out.push(value)
  }
  return out
})
const splitting = computed(() => nights.value < props.totalNights)
const splitDate = computed(() => {
  if (!splitting.value || !/^\d{4}-\d{2}-\d{2}$/.test(props.checkin)) return ''
  const start = new Date(`${props.checkin}T00:00:00Z`)
  if (!Number.isFinite(start.getTime())) return ''
  start.setUTCDate(start.getUTCDate() + nights.value)
  return start.toISOString().slice(0, 10)
})
const remainingNights = computed(() => props.totalNights - nights.value)

function cancel() {
  if (!props.busy) emit('cancel')
}

function confirm() {
  if (props.busy || nights.value < minimum.value || nights.value > props.totalNights) return
  emit('confirm', nights.value)
}

function onKeydown(event: KeyboardEvent) {
  if (event.key === 'Escape') {
    event.preventDefault()
    cancel()
  }
}

onMounted(async () => {
  document.addEventListener('keydown', onKeydown)
  await nextTick()
  select.value?.focus()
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
            <span>选择入住晚数</span>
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

        <label class="hotel-nights-field" for="hotel-nights-select">
          <span>住几晚</span>
          <select
            id="hotel-nights-select"
            ref="select"
            v-model.number="nights"
            :disabled="busy || choices.length === 1"
          >
            <option v-for="value in choices" :key="value" :value="value">
              住 {{ value }} 晚{{ value === totalNights ? '（住满本段）' : '' }}
            </option>
          </select>
        </label>

        <p v-if="!splitAllowed" class="hotel-nights-limit" role="note">
          该城市已达 4 段住宿上限，本次只能住满 {{ totalNights }} 晚。
        </p>
        <p v-else-if="totalNights > 1" class="hotel-nights-hint">
          选择少于 {{ totalNights }} 晚时，剩余晚数会继续推荐其他酒店。
        </p>

        <div v-if="splitting" class="hotel-nights-preview" aria-label="拆分预览">
          <div>
            <span>前 {{ nights }} 晚</span>
            <strong>{{ checkin }} → {{ splitDate }}</strong>
            <small>保留 {{ hotelName }}，并显示为已选择</small>
          </div>
          <div>
            <span>剩余 {{ remainingNights }} 晚</span>
            <strong>{{ splitDate }} → {{ checkout }}</strong>
            <small>重新推荐剩余晚数的酒店</small>
          </div>
        </div>
        <p v-else class="hotel-nights-full">将住满 {{ totalNights }} 晚，仅选择这家酒店，不会拆分住宿。</p>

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
            :disabled="busy"
            @click="confirm"
          >{{ busy ? '正在更新…' : splitting ? '确认并查询剩余晚数' : '确认选择' }}</button>
        </footer>
      </section>
    </div>
  </Teleport>
</template>

<style scoped>
.hotel-nights-backdrop { position: fixed; z-index: 120; inset: 0; display: grid; place-items: center; padding: 20px; background: rgba(20, 24, 35, .42); }
.hotel-nights-modal { width: min(480px, 100%); max-height: min(680px, calc(100vh - 40px)); overflow-y: auto; padding: 18px; border: 1px solid var(--app-border); border-radius: var(--app-radius-xl); background: var(--app-bg-card); box-shadow: var(--app-shadow-md); }
.hotel-nights-modal header { display: flex; align-items: flex-start; justify-content: space-between; gap: 14px; }
.hotel-nights-modal header span { color: var(--app-brand-deep); font-size: 10px; font-weight: 650; letter-spacing: .08em; }
.hotel-nights-modal h3 { margin: 4px 0 0; font-size: 17px; }
.hotel-nights-close { display: grid; width: 30px; height: 30px; flex: none; place-items: center; border-radius: 9px; background: var(--app-bg-hover); color: var(--app-text-secondary); }
.hotel-nights-summary { margin: 10px 0 14px; color: var(--app-text-secondary); font-size: 12px; line-height: 1.55; }
.hotel-nights-field { display: grid; gap: 6px; color: var(--app-text-secondary); font-size: 11px; font-weight: 600; }
.hotel-nights-field select { min-height: 38px; padding: 0 10px; border: 1px solid var(--app-border); border-radius: var(--app-radius-lg); background: var(--app-bg-content); color: var(--app-text-primary); font: inherit; font-size: 12px; }
.hotel-nights-limit, .hotel-nights-hint, .hotel-nights-full { margin: 9px 0 0; color: var(--app-text-tertiary); font-size: 11px; line-height: 1.55; }
.hotel-nights-limit { color: var(--app-warning); }
.hotel-nights-preview { display: grid; gap: 8px; margin-top: 13px; }
.hotel-nights-preview > div { display: grid; gap: 3px; padding: 10px; border: 1px solid var(--app-border-subtle); border-radius: var(--app-radius-lg); background: var(--app-bg-content); }
.hotel-nights-preview span { color: var(--app-brand-deep); font-size: 10px; font-weight: 650; }
.hotel-nights-preview strong { font-size: 12px; font-variant-numeric: tabular-nums; }
.hotel-nights-preview small { color: var(--app-text-tertiary); font-size: 10px; }
.hotel-nights-modal footer { display: flex; justify-content: flex-end; gap: 8px; margin-top: 16px; }
.hotel-nights-modal footer button { min-height: 34px; padding: 0 13px; border-radius: var(--app-radius-lg); font-size: 12px; font-weight: 600; }
.hotel-nights-cancel { border: 1px solid var(--app-border); background: var(--app-bg-card); color: var(--app-text-secondary); }
.hotel-nights-confirm { border: 1px solid var(--app-brand); background: var(--app-brand); color: var(--app-text-inverse); }
.hotel-nights-modal button:disabled { opacity: .55; cursor: not-allowed; }
</style>
