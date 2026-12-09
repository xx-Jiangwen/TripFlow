<script setup lang="ts">
import { Menu, PanelLeftClose, PanelRightClose, Search, Share2 } from '@lucide/vue'

defineProps<{
  title: string
  sidebarCollapsed?: boolean
  mapOpen?: boolean
}>()
const emit = defineEmits<{
  menu: []
  search: []
  share: []
  toggleSidebar: []
  toggleMap: []
}>()
</script>

<template>
  <header class="topbar">
    <button type="button" class="icon-button mobile-menu" aria-label="打开导航" @click="emit('menu')">
      <Menu :size="17" />
    </button>
    <h1>{{ title }}</h1>
    <div class="actions">
      <button type="button" class="icon-button" title="搜索对话" aria-label="搜索对话" @click="emit('search')">
        <Search :size="16" />
      </button>
      <button type="button" class="icon-button" title="复制会话标题" aria-label="分享" @click="emit('share')">
        <Share2 :size="15" />
      </button>
      <button v-if="mapOpen" type="button" class="icon-button map-toggle" title="关闭地图" aria-label="关闭地图" @click="emit('toggleMap')">
        <PanelRightClose :size="16" />
      </button>
      <button type="button" class="icon-button" title="切换侧栏" aria-label="切换侧栏" @click="emit('toggleSidebar')">
        <PanelLeftClose v-if="!sidebarCollapsed" :size="16" />
        <Menu v-else :size="16" />
      </button>
    </div>
  </header>
</template>

<style scoped>
.topbar { display: flex; height: var(--app-titlebar-h); flex: none; align-items: center; gap: 8px; padding: 0 20px 0 24px; background: var(--app-bg-content); }
h1 { min-width: 0; flex: 1; margin: 0; overflow: hidden; font-size: 14px; font-weight: 600; text-overflow: ellipsis; white-space: nowrap; }
.actions { display: flex; align-items: center; gap: 1px; }
.mobile-menu { display: none; }
@media (max-width: 860px) {
  .topbar { padding: 0 12px; }
  .mobile-menu { display: grid; }
  .map-toggle { display: none; }
}
</style>
