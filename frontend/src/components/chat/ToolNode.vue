<script setup lang="ts">
import { computed, ref } from 'vue'
import { ChevronRight, CircleAlert, CircleCheck, Clock3, Info, LoaderCircle, ShieldAlert } from '@lucide/vue'
import type { Artifact, ToolStep } from '../../types/chat'

const props = defineProps<{
  step: ToolStep
  childrenByParent: Record<string, ToolStep[]>
  locked: Record<string, number>
}>()
const emit = defineEmits<{
  lock: [{ artifact_id: string; item_index: number }]
  party: [{ artifact_id: string; travelers: number; room_type: string }]
  'route-choice': [{ artifact_id: string; route_index: number; order: string[] }]
  map: [artifact: Artifact]
  open: [artifact: Artifact]
  refresh: [artifact: Artifact]
}>()
const expanded = ref(false)
const children = computed(() => props.childrenByParent[props.step.callId] || [])
const quota = computed(() => props.step.errorCode === 'quota_exceeded')
const needInput = computed(() => (
  props.step.status === 'DENIED' && props.step.errorCode === 'need_input'
))
const statusLabel: Record<string, string> = {
  RUNNING: '进行中',
  OK: '完成',
  EMPTY: '无结果',
  ERROR: '失败',
  TIMEOUT: '超时',
  SKIPPED: '已跳过',
  NEEDS_AUTH: '需授权',
  DENIED: '已拒绝',
}

const summaryText = computed(() => {
  if (props.step.tool !== 'artifact_get' || props.step.status !== 'OK') {
    return props.step.summary
  }
  const summary = props.step.summary.trim()
  if (!summary) return '读取已展示的卡片'
  const [title, detail] = summary.split('：', 2)
  return detail ? `读取卡片：${title}（${detail}）` : `读取卡片：${summary}`
})
</script>

<template>
  <div class="tool-node" :class="[`status-${step.status.toLowerCase()}`, { quota, 'need-input': needInput }]">
    <button
      type="button"
      class="tool-line"
      :aria-expanded="expanded"
      :disabled="!step.argsPreview && !step.summary && !children.length"
      @click="expanded = !expanded"
    >
      <ChevronRight v-if="step.argsPreview || step.summary || children.length" :size="13" class="chevron" :class="{ open: expanded }" />
      <span v-else class="chevron-spacer" />
      <LoaderCircle v-if="step.status === 'RUNNING'" :size="14" class="spin" />
      <CircleCheck v-else-if="step.status === 'OK'" :size="14" />
      <Clock3 v-else-if="step.status === 'TIMEOUT' || step.status === 'EMPTY' || step.status === 'SKIPPED'" :size="14" />
      <Clock3 v-else-if="quota" :size="14" />
      <Info v-else-if="needInput" :size="14" />
      <ShieldAlert v-else-if="step.status === 'NEEDS_AUTH' || step.status === 'DENIED'" :size="14" />
      <CircleAlert v-else :size="14" />
      <span class="tool-name">{{ step.displayName }}</span>
      <span class="tool-status">{{ quota ? '额度用完' : needInput ? '待补充信息' : statusLabel[step.status] || step.status }}</span>
      <span v-if="step.durationMs != null" class="duration">{{ step.durationMs }} ms</span>
    </button>
    <div v-if="expanded" class="tool-detail">
      <code v-if="step.argsPreview">{{ step.argsPreview }}</code>
      <p v-if="summaryText">{{ summaryText }}</p>
    </div>
    <div v-if="children.length" class="child-tools">
      <ToolNode
        v-for="child in children"
        :key="child.callId"
        :step="child"
        :children-by-parent="childrenByParent"
        :locked="locked"
        @lock="emit('lock', $event)"
        @party="emit('party', $event)"
        @route-choice="emit('route-choice', $event)"
        @map="emit('map', $event)"
        @open="emit('open', $event)"
        @refresh="emit('refresh', $event)"
      />
    </div>
  </div>
</template>

<style scoped>
.tool-node { margin: 3px 0; }
.tool-line { display: flex; width: 100%; min-height: 28px; align-items: center; gap: 6px; padding: 3px 0; background: transparent; color: var(--app-text-tertiary); text-align: left; }
.tool-line:hover { color: var(--app-text-secondary); }
.chevron { transition: transform var(--app-dur-fast) var(--app-ease); }
.chevron.open { transform: rotate(90deg); }
.chevron-spacer { width: 13px; }
.tool-name { min-width: 0; flex: 1; overflow: hidden; font-size: 12px; text-overflow: ellipsis; white-space: nowrap; }
.tool-status { font-size: 10px; }
.duration { font: 10px var(--app-font-mono); }
.status-ok .tool-line > svg { color: var(--app-success); }
.status-timeout .tool-line > svg, .status-error .tool-line > svg { color: var(--app-error); }
.status-empty .tool-line > svg, .status-skipped .tool-line > svg { color: var(--app-warning); }
.status-needs_auth .tool-line > svg, .status-denied .tool-line > svg { color: var(--app-warning); }
.status-denied.need-input .tool-line > svg { color: var(--app-info); }
.status-denied.need-input .tool-status { color: var(--app-info); }
.quota .tool-line { color: var(--app-text-secondary); }
.quota .tool-line > svg { color: var(--app-warning); }
.quota .tool-detail p { color: var(--app-text-secondary); }
.spin { animation: spin 0.9s linear infinite; }
.tool-detail { margin: 3px 0 7px 25px; color: var(--app-text-tertiary); font-size: 11px; }
.tool-detail code { display: block; max-height: 100px; padding: 7px 8px; overflow: auto; border-radius: var(--app-radius-lg); background: var(--app-bg-hover); font: 11px/1.5 var(--app-font-mono); white-space: pre-wrap; overflow-wrap: anywhere; }
.tool-detail p { margin: 5px 0 0; line-height: 1.55; }
.child-tools { margin-left: 20px; padding-left: 10px; border-left: 1px solid var(--app-border-subtle); }
@keyframes spin { to { transform: rotate(360deg); } }
</style>
