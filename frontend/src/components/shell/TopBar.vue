<script setup lang="ts">
import {
  Menu,
  PanelRightClose,
  PanelRightOpen,
  Plus,
  Search,
  Share2,
} from '@lucide/vue'

withDefaults(defineProps<{
  title: string
  sidebarCollapsed?: boolean
  mapOpen?: boolean
  previewAvailable?: boolean
}>(), {
  previewAvailable: false,
})
const emit = defineEmits<{
  newTask: []
  search: []
  share: []
  toggleSidebar: []
  toggleMap: []
  openPreview: []
}>()
</script>

<template>
  <header class="topbar">
    <div v-if="sidebarCollapsed" class="compact-actions" aria-label="侧栏快捷操作">
      <button type="button" class="icon-button" title="新建任务" aria-label="新建任务" @click="emit('newTask')">
        <Plus :size="16" />
      </button>
      <button type="button" class="icon-button" title="搜索对话" aria-label="搜索对话" @click="emit('search')">
        <Search :size="15" />
      </button>
      <button type="button" class="icon-button" title="复制会话标题" aria-label="分享" @click="emit('share')">
        <Share2 :size="15" />
      </button>
      <button type="button" class="icon-button" title="显示侧栏" aria-label="显示侧栏" @click="emit('toggleSidebar')">
        <Menu :size="16" />
      </button>
    </div>
    <h1>{{ title }}</h1>
    <button
      v-if="previewAvailable"
      type="button"
      class="icon-button"
      title="打开结果预览"
      aria-label="打开结果预览"
      @click="emit('openPreview')"
    >
      <PanelRightOpen :size="16" />
    </button>
    <button v-if="mapOpen" type="button" class="icon-button map-toggle" title="关闭地图" aria-label="关闭地图" @click="emit('toggleMap')">
      <PanelRightClose :size="16" />
    </button>
  </header>
</template>

<style scoped>
.topbar { display: flex; height: var(--app-titlebar-h); flex: none; align-items: center; gap: 10px; padding: 0 20px 0 24px; background: var(--app-bg-content); }
.compact-actions { display: flex; flex: none; align-items: center; gap: 1px; }
.compact-actions .icon-button { width: 27px; height: 27px; }
h1 { min-width: 0; flex: 1; margin: 0; overflow: hidden; font-size: 14px; font-weight: 600; text-overflow: ellipsis; white-space: nowrap; }
@media (max-width: 860px) {
  .topbar { gap: 7px; padding: 0 12px; }
  .map-toggle { display: none; }
}
</style>
