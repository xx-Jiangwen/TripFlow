<script setup lang="ts">
import { computed } from 'vue'
import {
  ExternalLink,
  MessageSquare,
  PanelRightClose,
  PanelRightOpen,
} from '@lucide/vue'
import type { ChatItem } from '../../types/chat'
import { safeHref } from '../../utils/links'
import { parseQuestionOptions } from '../../utils/questionOptions'

type NeedInputQuestion = Extract<ChatItem, { kind: 'need_input' }>

const props = withDefaults(defineProps<{
  question: NeedInputQuestion
  selectedIndex?: number | null
  expanded?: boolean
}>(), {
  selectedIndex: 0,
  expanded: false,
})
const emit = defineEmits<{
  'toggle-expand': []
  close: []
}>()

const parsedOptions = computed(() => parseQuestionOptions(props.question.options || []))
const activeIndex = computed(() => {
  const index = props.selectedIndex
  return index !== null && index >= 0 && index < parsedOptions.value.length
    ? index
    : null
})
const activeOption = computed(() => (
  activeIndex.value === null ? null : parsedOptions.value[activeIndex.value]
))
const groups = computed(() => {
  if (activeIndex.value === null) return []
  return props.question.optionSources?.[activeIndex.value] || []
})
const optionPosition = computed(() => (
  activeIndex.value === null ? 0 : activeIndex.value + 1
))
</script>

<template>
  <aside class="option-source-panel" :class="{ expanded }" aria-label="选项依据来源">
    <header>
      <div class="header-copy">
        <span>OPTION SOURCES</span>
        <h2>{{ question.question }}</h2>
        <p>来自已采集的攻略笔记</p>
      </div>
      <div class="panel-actions">
        <button
          type="button"
          class="panel-expand"
          :aria-label="expanded ? '收起选项来源' : '展开选项来源'"
          :aria-expanded="expanded"
          :title="expanded ? '收起' : '展开'"
          @click="emit('toggle-expand')"
        >
          <MessageSquare v-if="expanded" :size="15" aria-hidden="true" />
          <PanelRightOpen v-else :size="15" aria-hidden="true" />
          <span>{{ expanded ? '收起' : '展开' }}</span>
        </button>
        <button
          type="button"
          class="panel-close"
          aria-label="关闭选项来源"
          title="关闭"
          @click="emit('close')"
        >
          <PanelRightClose :size="16" aria-hidden="true" />
        </button>
      </div>
    </header>
    <div class="source-panel-body">
      <section v-if="!activeOption" class="source-empty">
        选择一个选项后，这里会展示该选项依据的攻略来源。
      </section>
      <template v-else>
        <section class="selected-option">
          <span class="selected-option-label">当前选项 {{ optionPosition }} / {{ parsedOptions.length }}</span>
          <strong>{{ activeOption.label }}</strong>
          <p v-if="activeOption.description">{{ activeOption.description }}</p>
        </section>

        <section v-if="groups.length" class="source-groups" aria-label="攻略依据列表">
          <article
            v-for="(group, groupIndex) in groups"
            :key="`${group.city}-${groupIndex}`"
            class="source-group"
          >
            <header class="source-group-header">
              <div>
                <strong>{{ group.city || '城市未注明' }}</strong>
                <span v-if="group.snapshotDate">采集于 {{ group.snapshotDate }}</span>
              </div>
              <p v-if="group.reason" class="source-reason">{{ group.reason }}</p>
            </header>
            <ul class="source-notes">
              <li v-for="(note, noteIndex) in group.notes" :key="`${note.title}-${noteIndex}`">
                <a
                  v-if="safeHref(note.url)"
                  :href="safeHref(note.url)!"
                  target="_blank"
                  rel="noopener noreferrer"
                >
                  <span>{{ note.title || '未命名攻略' }}</span>
                  <ExternalLink :size="11" />
                </a>
                <strong v-else>{{ note.title || '未命名攻略' }}</strong>
                <small>
                  {{ note.author || '作者未注明' }}<template v-if="note.likes !== null"> · {{ note.likes }} 赞</template>
                </small>
                <p v-if="note.excerpt">{{ note.excerpt }}</p>
              </li>
            </ul>
          </article>
        </section>
        <section v-else class="source-empty">
          该选项没有引用具体攻略依据。
        </section>
      </template>
    </div>
  </aside>
</template>

<style scoped>
.option-source-panel {
  display: flex;
  width: clamp(300px, 34vw, var(--app-detail-w));
  flex: none;
  flex-direction: column;
  overflow: hidden;
  border-left: 1px solid var(--app-border-subtle);
  background: var(--app-bg-content);
}
.option-source-panel.expanded { width: auto; max-width: none; flex: 1 1 0; }
header {
  display: flex;
  flex: none;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  padding: 16px 14px 12px;
  border-bottom: 1px solid var(--app-border-subtle);
}
.header-copy { min-width: 0; }
.panel-actions { display: inline-flex; flex: none; align-items: center; gap: 4px; }
.panel-expand { display: inline-flex; min-height: 30px; align-items: center; gap: 5px; padding: 0 8px; border-radius: 9px; background: transparent; color: var(--app-text-secondary); font-size: 11px; font-weight: 550; white-space: nowrap; }
.panel-expand:hover { background: var(--app-bg-hover); color: var(--app-text-primary); }
.panel-close { display: grid; width: 30px; height: 30px; flex: none; place-items: center; border-radius: 9px; background: transparent; color: var(--app-text-tertiary); }
.panel-close:hover { background: var(--app-bg-hover); color: var(--app-text-primary); }
.header-copy > span { color: var(--app-brand-deep); font-size: 9px; font-weight: 600; letter-spacing: .1em; }
h2 { margin: 4px 0; font-size: 14px; font-weight: 600; line-height: 1.45; }
header p { margin: 0; color: var(--app-text-tertiary); font-size: 10px; }
.source-panel-body {
  display: grid;
  min-height: 0;
  flex: 1;
  align-content: start;
  gap: 12px;
  overflow-y: auto;
  padding: 14px;
}
.selected-option {
  display: grid;
  gap: 5px;
  padding: 11px 12px;
  border: 1px solid color-mix(in srgb, var(--app-brand) 26%, var(--app-border));
  border-radius: var(--app-radius-xl);
  background: linear-gradient(135deg, color-mix(in srgb, var(--app-brand-soft) 72%, var(--app-bg-card)), var(--app-bg-card));
}
.selected-option-label { color: var(--app-brand-deep); font-size: 9.5px; font-weight: 650; }
.selected-option strong { font-size: 13px; line-height: 1.45; }
.selected-option p { margin: 0; color: var(--app-text-secondary); font-size: 11.5px; line-height: 1.6; }
.source-groups { display: grid; gap: 10px; }
.source-group {
  padding: 11px 12px;
  border: 1px solid var(--app-border-subtle);
  border-radius: var(--app-radius-xl);
  background: var(--app-bg-card);
}
.source-group-header { display: grid; gap: 4px; }
.source-group-header > div { display: flex; align-items: baseline; justify-content: space-between; gap: 8px; }
.source-group-header strong { font-size: 12px; }
.source-group-header span { color: var(--app-text-tertiary); font-size: 9.5px; }
.source-reason { margin: 0; color: var(--app-text-secondary); font-size: 11px; line-height: 1.55; }
.source-notes { display: grid; gap: 8px; margin: 9px 0 0; padding: 0; list-style: none; }
.source-notes li { display: grid; gap: 2px; padding-top: 8px; border-top: 1px solid var(--app-border-subtle); }
.source-notes a, .source-notes strong {
  display: inline-flex;
  align-items: flex-start;
  gap: 3px;
  color: var(--app-text-primary);
  font-size: 11.5px;
  font-weight: 600;
  line-height: 1.45;
  overflow-wrap: anywhere;
}
.source-notes a { color: var(--app-link); text-decoration: none; }
.source-notes a:hover { text-decoration: underline; }
.source-notes a svg { flex: none; margin-top: 2px; }
.source-notes small { color: var(--app-text-tertiary); font-size: 9.5px; }
.source-notes p { margin: 3px 0 0; color: var(--app-text-tertiary); font-size: 10.5px; line-height: 1.5; }
.source-empty {
  padding: 14px;
  border: 1px dashed var(--app-border);
  border-radius: var(--app-radius-xl);
  color: var(--app-text-tertiary);
  font-size: 11.5px;
  line-height: 1.6;
}
@media (max-width: 860px) {
  .option-source-panel { position: fixed; z-index: 70; inset: 0; width: 100%; }
  .panel-expand { display: none; }
}
</style>
