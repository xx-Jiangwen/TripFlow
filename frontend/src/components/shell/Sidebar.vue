<script setup lang="ts">
import { computed, ref } from 'vue'
import {
  Heart,
  LogOut,
  Luggage,
  Moon,
  MoreHorizontal,
  PanelLeftClose,
  Plus,
  Pencil,
  Plug,
  Search,
  Share2,
  Sparkles,
  Sun,
  Trash2,
} from '@lucide/vue'
import type { ConversationSummary } from '../../types/chat'

const props = defineProps<{
  conversations: ConversationSummary[]
  currentId: string | null
  userEmail: string
  theme: 'light' | 'dark'
  loading?: boolean
  query: string
}>()
const emit = defineEmits<{
  newTask: []
  select: [id: string]
  search: [value: string]
  plugins: []
  trips: []
  preferences: []
  more: []
  theme: []
  logout: []
  share: []
  toggle: []
  rename: [id: string, title: string]
  delete: [id: string]
}>()

const menuId = ref<string | null>(null)
const userMenuOpen = ref(false)
const renamingId = ref<string | null>(null)
const renameValue = ref('')
const searchInput = ref<HTMLInputElement | null>(null)

function age(value: string): string {
  const delta = Math.max(0, Date.now() - new Date(value).getTime())
  const minutes = Math.floor(delta / 60_000)
  if (minutes < 1) return '刚刚'
  if (minutes < 60) return `${minutes}分钟前`
  const hours = Math.floor(minutes / 60)
  if (hours < 24) return `${hours}小时前`
  const days = Math.floor(hours / 24)
  if (days < 7) return days === 1 ? '昨天' : `${days}天前`
  const weeks = Math.floor(days / 7)
  if (weeks < 5) return `${weeks}周前`
  return new Intl.DateTimeFormat('zh-CN', { month: 'numeric', day: 'numeric' }).format(new Date(value))
}

function groupLabel(value: string): string {
  const date = new Date(value)
  const now = new Date()
  const start = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime()
  const time = date.getTime()
  if (time >= start) return '今天'
  if (time >= start - 86_400_000) return '昨天'
  return '更早'
}

const groups = computed(() => {
  const map = new Map<string, ConversationSummary[]>()
  for (const item of props.conversations) {
    const key = groupLabel(item.updated_at)
    map.set(key, [...(map.get(key) || []), item])
  }
  return ['今天', '昨天', '更早']
    .filter((key) => map.has(key))
    .map((key) => ({ key, items: map.get(key) || [] }))
})

function beginRename(item: ConversationSummary) {
  menuId.value = null
  renamingId.value = item.id
  renameValue.value = item.title
}

function commitRename() {
  const value = renameValue.value.trim()
  if (renamingId.value && value) emit('rename', renamingId.value, value)
  renamingId.value = null
}

function logout() {
  userMenuOpen.value = false
  emit('logout')
}

function focusSearch() {
  searchInput.value?.focus()
}
</script>

<template>
  <aside class="sidebar" aria-label="工作区导航">
    <div class="sidebar-inner">
      <div class="titlebar">
        <div class="traffic" aria-hidden="true"><span /><span /><span /></div>
        <div class="sidebar-actions" aria-label="快捷操作">
          <button type="button" title="新建任务" aria-label="新建任务" @click="emit('newTask')">
            <Plus :size="16" />
          </button>
          <button type="button" title="搜索对话" aria-label="搜索对话" @click="focusSearch">
            <Search :size="15" />
          </button>
          <button type="button" title="复制会话标题" aria-label="分享" @click="emit('share')">
            <Share2 :size="15" />
          </button>
          <button type="button" title="隐藏侧栏" aria-label="隐藏侧栏" @click="emit('toggle')">
            <PanelLeftClose :size="15" />
          </button>
        </div>
      </div>
      <div class="brand">
        <div class="brand-name"><span class="brand-mark"><Sparkles :size="13" /></span><span>TripFlow</span><small>V1</small></div>
        <button type="button" class="discover" @click="emit('plugins')">发现应用</button>
      </div>
      <nav class="nav">
        <button type="button" @click="emit('newTask')"><Plus :size="16" />新建任务</button>
        <button type="button" @click="emit('plugins')"><Plug :size="16" />插件</button>
        <button type="button" @click="emit('trips')"><Luggage :size="16" />我的行程</button>
        <button type="button" @click="emit('preferences')"><Heart :size="16" />我的偏好</button>
        <button type="button" @click="emit('more')"><MoreHorizontal :size="16" />更多</button>
      </nav>
      <div class="conversation-search">
        <Search :size="13" />
        <input
          ref="searchInput"
          :value="query"
          type="search"
          placeholder="搜索对话"
          aria-label="搜索对话"
          @input="emit('search', ($event.target as HTMLInputElement).value)"
        />
      </div>
      <div class="sidebar-scroll">
        <div v-if="loading" class="loading">正在加载对话…</div>
        <section v-for="group in groups" :key="group.key" class="conversation-group">
          <h2>{{ group.key }}</h2>
          <div
            v-for="item in group.items"
            :key="item.id"
            class="conversation-item"
            :class="{ active: currentId === item.id }"
          >
            <template v-if="renamingId === item.id">
              <input
                v-model="renameValue"
                class="rename-input"
                autofocus
                @keydown.enter.prevent="commitRename"
                @keydown.esc.prevent="renamingId = null"
                @blur="commitRename"
              />
            </template>
            <template v-else>
              <button type="button" class="conversation-main" @click="emit('select', item.id)">
                <span class="conversation-title">{{ item.title }}</span>
                <span class="conversation-time">{{ age(item.updated_at) }}</span>
                <i v-if="item.has_pending" class="pending-dot" title="等待你的回复" />
              </button>
              <button type="button" class="conversation-more" aria-label="对话菜单" @click.stop="menuId = menuId === item.id ? null : item.id">
                <MoreHorizontal :size="14" />
              </button>
              <div v-if="menuId === item.id" class="conversation-menu">
                <button type="button" @click="beginRename(item)"><Pencil :size="13" />重命名</button>
                <button type="button" class="danger" @click="menuId = null; emit('delete', item.id)"><Trash2 :size="13" />删除</button>
              </div>
            </template>
          </div>
        </section>
        <div v-if="!loading && !conversations.length" class="empty">
          {{ query ? '没有匹配的对话' : '还没有对话，从一个想法开始。' }}
        </div>
      </div>
      <div class="footer">
        <button type="button" class="user-button" @click="userMenuOpen = !userMenuOpen">
          <span class="avatar">{{ (userEmail[0] || 'T').toUpperCase() }}</span>
          <span class="user-copy"><strong>{{ userEmail.split('@')[0] || '旅行者' }}</strong><small>{{ userEmail }}</small></span>
          <MoreHorizontal :size="14" />
        </button>
        <div v-if="userMenuOpen" class="user-menu">
          <button type="button" @click="emit('theme'); userMenuOpen = false">
            <Moon v-if="theme === 'light'" :size="14" /><Sun v-else :size="14" />
            {{ theme === 'light' ? '深色主题' : '浅色主题' }}
          </button>
          <button type="button" @click="logout"><LogOut :size="14" />退出登录</button>
        </div>
      </div>
    </div>
  </aside>
</template>

<style scoped>
.sidebar { width: 100%; min-width: 0; height: 100%; overflow: hidden; border-right: 1px solid var(--app-border-subtle); background: var(--app-bg-sidebar); }
.sidebar-inner { display: flex; width: var(--app-sidebar-w); height: 100%; flex-direction: column; }
.titlebar { display: flex; height: var(--app-titlebar-h); flex: none; align-items: center; justify-content: space-between; padding: 0 12px 0 16px; }
.traffic { display: flex; gap: 8px; }
.traffic span { width: 12px; height: 12px; border-radius: 50%; }
.traffic span:nth-child(1) { background: #ff5f57; }
.traffic span:nth-child(2) { background: #febc2e; }
.traffic span:nth-child(3) { background: #28c840; }
.brand { display: flex; align-items: center; justify-content: space-between; gap: 8px; padding: 10px 16px 16px; }
.brand-name { display: flex; min-width: 0; align-items: center; gap: 6px; font-size: 14px; font-weight: 600; }
.brand-name small { color: var(--app-text-tertiary); font-size: 9px; font-weight: 500; }
.brand-mark { display: grid; width: 22px; height: 22px; place-items: center; border-radius: 7px; background: var(--app-bg-strong); color: var(--app-text-inverse); }
.discover { height: 24px; padding: 0 8px; border: 1px solid var(--app-border); border-radius: var(--app-radius-pill); background: var(--app-bg-card); color: var(--app-text-secondary); font-size: 10px; }
.discover:hover { background: var(--app-bg-hover); }
.sidebar-actions { display: flex; align-items: center; gap: 1px; }
.sidebar-actions button { display: grid; width: 25px; height: 25px; place-items: center; border-radius: var(--app-radius-md); background: transparent; color: var(--app-text-tertiary); }
.sidebar-actions button:hover { background: var(--app-bg-hover); color: var(--app-text-primary); }
.nav { display: grid; gap: 1px; padding: 0 10px; }
.nav button { display: flex; height: 34px; align-items: center; gap: 8px; padding: 0 10px; border-radius: var(--app-radius-lg); background: transparent; color: var(--app-text-secondary); font-size: 13px; text-align: left; }
.nav button:hover, .nav button:focus-visible { background: var(--app-bg-hover); color: var(--app-text-primary); }
.conversation-search { display: flex; height: 32px; flex: none; align-items: center; gap: 6px; margin: 10px 12px 4px; padding: 0 9px; border: 1px solid transparent; border-radius: var(--app-radius-lg); background: var(--app-bg-hover); color: var(--app-text-tertiary); }
.conversation-search:focus-within { border-color: var(--app-border-solid); }
.conversation-search input { min-width: 0; flex: 1; border: 0; outline: 0; background: transparent; color: var(--app-text-primary); font-size: 11px; }
.conversation-search input::placeholder { color: var(--app-text-tertiary); }
.sidebar-scroll { flex: 1; min-height: 0; overflow-y: auto; padding: 4px 10px 10px; }
.conversation-group { margin-top: 8px; }
.conversation-group h2 { margin: 0; padding: 6px 10px; color: var(--app-text-tertiary); font-size: 10px; font-weight: 500; letter-spacing: 0.08em; }
.conversation-item { position: relative; display: flex; height: 34px; align-items: center; border-radius: var(--app-radius-lg); }
.conversation-item:hover, .conversation-item.active { background: var(--app-bg-selected); }
.conversation-main { display: flex; min-width: 0; height: 100%; flex: 1; align-items: center; gap: 5px; padding: 0 7px 0 10px; background: transparent; text-align: left; }
.conversation-title { min-width: 0; flex: 1; overflow: hidden; color: var(--app-text-secondary); font-size: 12px; text-overflow: ellipsis; white-space: nowrap; }
.conversation-item.active .conversation-title { color: var(--app-text-primary); }
.conversation-time { flex: none; color: var(--app-text-tertiary); font-size: 9px; }
.pending-dot { width: 5px; height: 5px; flex: none; border-radius: 50%; background: var(--app-brand); }
.conversation-more { display: none; width: 24px; height: 24px; flex: none; place-items: center; margin-right: 3px; border-radius: var(--app-radius-md); background: transparent; color: var(--app-text-tertiary); }
.conversation-item:hover .conversation-more, .conversation-more:focus-visible { display: grid; }
.conversation-menu, .user-menu { position: absolute; right: 4px; top: 31px; z-index: 30; display: grid; min-width: 128px; gap: 2px; padding: 5px; border: 1px solid var(--app-border); border-radius: var(--app-radius-xl); background: var(--app-bg-card); box-shadow: var(--app-shadow-md); }
.conversation-menu button, .user-menu button { display: flex; height: 29px; align-items: center; gap: 7px; padding: 0 8px; border-radius: var(--app-radius-lg); background: transparent; color: var(--app-text-secondary); text-align: left; font-size: 11px; }
.conversation-menu button:hover, .user-menu button:hover { background: var(--app-bg-hover); }
.conversation-menu .danger { color: var(--app-error); }
.rename-input { width: calc(100% - 12px); height: 26px; margin: 0 6px; padding: 0 7px; border: 1px solid var(--app-border-solid); border-radius: var(--app-radius-md); background: var(--app-bg-content); font-size: 11px; }
.loading, .empty { padding: 20px 10px; color: var(--app-text-tertiary); font-size: 11px; text-align: center; }
.footer { position: relative; flex: 0 0 52px; padding: 7px 10px; border-top: 1px solid var(--app-border-subtle); }
.user-button { display: flex; width: 100%; height: 38px; align-items: center; gap: 8px; padding: 0 7px; border-radius: var(--app-radius-lg); background: transparent; text-align: left; }
.user-button:hover { background: var(--app-bg-hover); }
.avatar { display: grid; width: 26px; height: 26px; flex: none; place-items: center; border-radius: 50%; background: linear-gradient(135deg, #0ec8a9, #01c886); color: #fff; font-size: 10px; font-weight: 600; }
.user-copy { display: flex; min-width: 0; flex: 1; flex-direction: column; }
.user-copy strong { overflow: hidden; color: var(--app-text-secondary); font-size: 11px; font-weight: 500; text-overflow: ellipsis; white-space: nowrap; }
.user-copy small { overflow: hidden; color: var(--app-text-tertiary); font-size: 9px; text-overflow: ellipsis; white-space: nowrap; }
.user-menu { right: 10px; bottom: 50px; top: auto; }
</style>
