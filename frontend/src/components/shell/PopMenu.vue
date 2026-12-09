<script setup lang="ts">
import { LogOut, Moon, Sun } from '@lucide/vue'

defineProps<{ open: boolean; theme: 'light' | 'dark' }>()
const emit = defineEmits<{ close: []; theme: []; logout: [] }>()
</script>

<template>
  <Transition name="pop">
    <div v-if="open" class="pop-menu-layer" @click.self="emit('close')">
      <div class="pop-menu" role="menu">
        <button type="button" role="menuitem" @click="emit('theme'); emit('close')">
          <Moon v-if="theme === 'light'" :size="14" /><Sun v-else :size="14" />
          {{ theme === 'light' ? '切换到深色' : '切换到浅色' }}
        </button>
        <button type="button" role="menuitem" @click="emit('logout'); emit('close')">
          <LogOut :size="14" />退出登录
        </button>
      </div>
    </div>
  </Transition>
</template>

<style scoped>
.pop-menu-layer { position: fixed; z-index: 90; inset: 0; }
.pop-menu { position: absolute; top: 196px; left: 270px; display: grid; min-width: 150px; gap: 2px; padding: 5px; border: 1px solid var(--app-border); border-radius: var(--app-radius-xl); background: var(--app-bg-card); box-shadow: var(--app-shadow-md); }
.pop-menu button { display: flex; height: 30px; align-items: center; gap: 7px; padding: 0 8px; border-radius: var(--app-radius-lg); background: transparent; color: var(--app-text-secondary); font-size: 11px; text-align: left; }
.pop-menu button:hover { background: var(--app-bg-hover); color: var(--app-text-primary); }
.pop-enter-active, .pop-leave-active { transition: opacity var(--app-dur-fast) var(--app-ease); }
.pop-enter-from, .pop-leave-to { opacity: 0; }
@media (max-width: 860px) {
  .pop-menu { left: 16px; top: 190px; }
}
</style>
