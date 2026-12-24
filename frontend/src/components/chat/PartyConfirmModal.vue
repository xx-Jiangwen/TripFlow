<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { ChevronDown } from '@lucide/vue'

interface PartyQuestion {
  id: string
  question: string
  travelers?: number
  roomType?: string
  maxTravelers?: number
}

const props = withDefaults(defineProps<{
  question: PartyQuestion
  busy?: boolean
}>(), {
  busy: false,
})

const emit = defineEmits<{
  answer: [value: string]
  dismiss: []
}>()

const roomTypeOptions = ['大床房', '双床房', '家庭房', '三人间', '套房']
const travelers = ref(1)
const roomType = ref('大床房')
const roomTypeOpen = ref(false)
const roomTypeInput = ref<HTMLInputElement | null>(null)
const confirmButton = ref<HTMLButtonElement | null>(null)

const maxTravelers = computed(() => {
  const value = Math.round(Number(props.question.maxTravelers ?? 9))
  return Number.isFinite(value) ? Math.min(9, Math.max(1, value)) : 9
})
const rooms = computed(() => Math.ceil(travelers.value / 2))
const resolvedRoomType = computed(() => roomType.value.trim().slice(0, 20))
const summary = computed(() =>
  `同行 ${travelers.value} 人 · ${rooms.value} 间${resolvedRoomType.value}`,
)
const feedback = computed(() => {
  const text = (props.question.question || '').trim()
  return text && text !== '确认同行人数和房型' ? text : ''
})

function clampTravelers(value: unknown): number {
  const number = Math.round(Number(value ?? 1))
  return Number.isFinite(number)
    ? Math.min(maxTravelers.value, Math.max(1, number))
    : 1
}

function reset() {
  travelers.value = clampTravelers(props.question.travelers)
  roomType.value = (props.question.roomType || '').trim().slice(0, 20) || '大床房'
  roomTypeOpen.value = false
}

function openRoomTypes() {
  if (!props.busy) roomTypeOpen.value = true
}

function closeRoomTypes() {
  roomTypeOpen.value = false
}

function toggleRoomTypes() {
  if (props.busy) return
  roomTypeOpen.value = !roomTypeOpen.value
  if (roomTypeOpen.value) roomTypeInput.value?.focus()
}

function chooseRoomType(type: string) {
  roomType.value = type
  roomTypeOpen.value = false
}

function stepTravelers(delta: number) {
  travelers.value = Math.min(
    maxTravelers.value,
    Math.max(1, travelers.value + delta),
  )
}

function confirm() {
  if (props.busy || !resolvedRoomType.value) return
  emit('answer', summary.value)
}

function dismiss() {
  if (props.busy) return
  emit('dismiss')
}

function onKeydown(event: KeyboardEvent) {
  if (event.key === 'Escape') {
    event.preventDefault()
    if (roomTypeOpen.value) {
      roomTypeOpen.value = false
      return
    }
    dismiss()
  }
}

watch(() => props.question.id, () => {
  reset()
  nextTick(() => confirmButton.value?.focus())
})

onMounted(() => {
  reset()
  window.addEventListener('keydown', onKeydown)
  nextTick(() => confirmButton.value?.focus())
})

onUnmounted(() => {
  window.removeEventListener('keydown', onKeydown)
})
</script>

<template>
  <Teleport to="body">
    <div
      class="party-modal-backdrop"
      role="presentation"
      @click.self="dismiss"
    >
      <section
        class="party-modal"
        role="dialog"
        aria-modal="true"
        aria-labelledby="party-modal-title"
      >
        <header class="party-modal-header">
          <span class="party-eyebrow">酒店环节确认</span>
          <h2 id="party-modal-title">同行人数和房型</h2>
          <p v-if="feedback" class="party-feedback" role="alert">{{ feedback }}</p>
        </header>

        <div class="party-modal-body">
          <div class="party-field">
            <div class="party-field-head">
              <span class="party-label">同行人数</span>
              <span class="party-value" aria-live="polite">{{ travelers }} 人</span>
            </div>
            <div class="party-stepper" role="group" aria-label="同行人数">
              <button
                type="button"
                class="stepper-button"
                aria-label="减少人数"
                :disabled="travelers <= 1 || busy"
                @click="stepTravelers(-1)"
              >−</button>
              <div class="party-dots" aria-hidden="true">
                <span
                  v-for="index in maxTravelers"
                  :key="index"
                  class="party-dot"
                  :class="{ active: index <= travelers }"
                />
              </div>
              <button
                type="button"
                class="stepper-button"
                aria-label="增加人数"
                :disabled="travelers >= maxTravelers || busy"
                @click="stepTravelers(1)"
              >+</button>
            </div>
          </div>

          <div class="party-field">
            <label class="party-label" for="party-room-type">房型</label>
            <div class="room-type-combobox">
              <div class="room-type-input-wrap">
                <input
                  id="party-room-type"
                  ref="roomTypeInput"
                  v-model="roomType"
                  class="room-type-input"
                  type="text"
                  role="combobox"
                  aria-label="房型"
                  aria-autocomplete="list"
                  :aria-expanded="roomTypeOpen"
                  aria-controls="party-room-type-options"
                  placeholder="选择或直接输入房型"
                  maxlength="20"
                  autocomplete="off"
                  :disabled="busy"
                  @focus="openRoomTypes"
                  @click="openRoomTypes"
                  @input="openRoomTypes"
                  @blur="closeRoomTypes"
                  @keydown.esc.stop="closeRoomTypes"
                />
                <button
                  type="button"
                  class="room-type-toggle"
                  aria-label="展开房型选项"
                  :aria-expanded="roomTypeOpen"
                  :disabled="busy"
                  @mousedown.prevent
                  @click="toggleRoomTypes"
                >
                  <ChevronDown :size="15" aria-hidden="true" />
                </button>
              </div>
              <ul
                v-if="roomTypeOpen"
                id="party-room-type-options"
                class="room-type-options"
                role="listbox"
                aria-label="常见房型"
              >
                <li v-for="type in roomTypeOptions" :key="type">
                  <button
                    type="button"
                    class="room-type-option"
                    :class="{ selected: resolvedRoomType === type }"
                    role="option"
                    :aria-selected="resolvedRoomType === type"
                    @mousedown.prevent
                    @click="chooseRoomType(type)"
                  >{{ type }}</button>
                </li>
              </ul>
            </div>
          </div>

          <p class="party-hint">
            可从下拉选择常见房型，也可以直接输入自定义房型；房型仅用于记录和后续行程，当前酒店参考价不区分房型；每 2 人按 1 间计算。
          </p>
          <p class="party-summary">{{ summary }}</p>
        </div>

        <footer class="party-modal-actions">
          <button
            type="button"
            class="party-cancel"
            :disabled="busy"
            @click="dismiss"
          >取消</button>
          <button
            ref="confirmButton"
            type="button"
            class="party-confirm"
            :disabled="busy || !resolvedRoomType"
            @click="confirm"
          >确认并继续查询酒店</button>
        </footer>
      </section>
    </div>
  </Teleport>
</template>

<style scoped>
.party-modal-backdrop {
  position: fixed;
  z-index: 120;
  inset: 0;
  display: grid;
  place-items: center;
  padding: 24px;
  background: color-mix(in srgb, var(--app-text-primary) 28%, transparent);
  backdrop-filter: blur(2px);
}
.party-modal {
  width: min(420px, 100%);
  max-height: calc(100vh - 48px);
  overflow-y: auto;
  padding: 20px;
  border: 1px solid var(--app-border);
  border-radius: var(--app-radius-xl);
  background: var(--app-bg-card);
  box-shadow: var(--app-shadow-md, 0 20px 50px rgb(0 0 0 / 18%));
  color: var(--app-text-primary);
}
.party-modal-header { display: grid; gap: 4px; }
.party-eyebrow { color: var(--app-brand-deep); font-size: 11px; font-weight: 700; letter-spacing: .08em; }
.party-modal-header h2 { margin: 0; font-size: 19px; font-weight: 650; }
.party-feedback {
  margin: 6px 0 0;
  padding: 7px 9px;
  border-radius: var(--app-radius-lg);
  background: color-mix(in srgb, var(--app-warning) 12%, var(--app-bg-card));
  color: var(--app-text-secondary);
  font-size: 12px;
  line-height: 1.5;
}
.party-modal-body { display: grid; gap: 14px; margin-top: 16px; }
.party-field { display: grid; gap: 7px; }
.party-field-head { display: flex; align-items: baseline; justify-content: space-between; gap: 10px; }
.party-label { color: var(--app-text-secondary); font-size: 12px; font-weight: 600; }
.party-value { font-size: 13px; font-weight: 650; font-variant-numeric: tabular-nums; }
.party-stepper { display: flex; align-items: center; gap: 10px; }
.stepper-button {
  display: grid;
  width: 34px;
  height: 34px;
  flex: none;
  place-items: center;
  border: 1px solid var(--app-border);
  border-radius: 10px;
  background: var(--app-bg-card);
  color: var(--app-text-primary);
  font-size: 18px;
  line-height: 1;
}
.stepper-button:disabled { opacity: .4; cursor: not-allowed; }
.party-dots { display: flex; flex: 1; gap: 5px; justify-content: center; }
.party-dot { width: 100%; max-width: 24px; height: 6px; border-radius: 999px; background: var(--app-bg-hover); }
.party-dot.active { background: var(--app-brand); }
.room-type-combobox { position: relative; }
.room-type-input-wrap {
  display: flex;
  align-items: center;
  gap: 4px;
  padding-right: 4px;
  border: 1px solid var(--app-border);
  border-radius: var(--app-radius-lg);
  background: var(--app-bg-card);
}
.room-type-input-wrap:focus-within { border-color: var(--app-brand); }
.room-type-input {
  width: 100%;
  min-width: 0;
  min-height: 36px;
  flex: 1;
  padding: 6px 10px;
  border: 0;
  background: transparent;
  color: var(--app-text-primary);
  font-size: 13px;
  outline: none;
}
.room-type-input::placeholder { color: var(--app-text-tertiary); }
.room-type-input:disabled { opacity: .55; cursor: not-allowed; }
.room-type-toggle {
  display: grid;
  width: 30px;
  height: 30px;
  flex: none;
  place-items: center;
  border: 0;
  border-radius: 8px;
  background: transparent;
  color: var(--app-text-secondary);
  cursor: pointer;
}
.room-type-toggle:hover { background: var(--app-bg-hover); }
.room-type-toggle:disabled { opacity: .55; cursor: not-allowed; }
.room-type-options {
  position: absolute;
  z-index: 2;
  top: calc(100% + 4px);
  right: 0;
  left: 0;
  display: grid;
  max-height: 200px;
  margin: 0;
  padding: 4px;
  overflow-y: auto;
  border: 1px solid var(--app-border);
  border-radius: var(--app-radius-lg);
  background: var(--app-bg-card);
  box-shadow: var(--app-shadow-md, 0 10px 30px rgb(0 0 0 / 14%));
  list-style: none;
}
.room-type-option {
  width: 100%;
  padding: 7px 9px;
  border: 0;
  border-radius: 8px;
  background: transparent;
  color: var(--app-text-primary);
  font-size: 13px;
  text-align: left;
  cursor: pointer;
}
.room-type-option:hover, .room-type-option.selected {
  background: var(--app-brand-soft);
  color: var(--app-brand-deep);
}
.room-type-option.selected { font-weight: 650; }
.party-hint { margin: 0; color: var(--app-text-tertiary); font-size: 11px; line-height: 1.55; }
.party-summary {
  margin: 0;
  padding: 8px 10px;
  border-radius: var(--app-radius-lg);
  background: var(--app-bg-hover);
  color: var(--app-text-secondary);
  font-size: 12px;
  font-weight: 600;
}
.party-modal-actions { display: flex; justify-content: flex-end; gap: 8px; margin-top: 18px; }
.party-cancel, .party-confirm {
  min-height: 36px;
  padding: 0 14px;
  border-radius: var(--app-radius-pill);
  font-size: 13px;
  font-weight: 600;
}
.party-cancel { border: 1px solid var(--app-border); background: var(--app-bg-card); color: var(--app-text-secondary); }
.party-confirm { border: 0; background: var(--app-brand); color: var(--app-text-inverse); }
.party-cancel:disabled, .party-confirm:disabled { opacity: .5; cursor: not-allowed; }
@media (max-width: 520px) {
  .party-modal-backdrop { padding: 14px; }
  .party-modal { padding: 16px; }
}
</style>
