<script setup lang="ts">
import { Landmark, Plane, Sparkles } from '@lucide/vue'

defineEmits<{ prompt: [value: string] }>()
const prompts = [
  { text: '下周六上海去东京，查机票并排 4 天行程', icon: Plane },
  { text: '东京有哪些值得去的寺庙', icon: Landmark },
  { text: '帮我看看成都到北京的航班', icon: Sparkles },
]
</script>

<template>
  <section class="home">
    <div class="home-copy">
      <span class="eyebrow">TRIPFLOW · TRAVEL WORKBENCH</span>
      <h2>今天帮你做些什么？</h2>
      <p>从一个目的地开始。我可以查交通、找景点，并把选择留在这次对话里。</p>
    </div>
    <div class="prompts">
      <button v-for="prompt in prompts" :key="prompt.text" type="button" @click="$emit('prompt', prompt.text)">
        <component :is="prompt.icon" :size="15" />
        <span>{{ prompt.text }}</span>
      </button>
    </div>
  </section>
</template>

<style scoped>
.home { display: grid; flex: 1; min-height: 0; place-content: center; padding: 32px 24px 10px; }
.home-copy { width: min(680px, calc(100vw - 340px)); margin: 0 auto; text-align: center; }
.eyebrow { color: var(--app-brand-deep); font-size: 9px; font-weight: 600; letter-spacing: 0.15em; }
h2 { margin: 12px 0 8px; font-size: 26px; font-weight: 500; letter-spacing: -0.03em; }
p { margin: 0; color: var(--app-text-tertiary); font-size: 13px; line-height: 1.7; }
.prompts { display: flex; max-width: 900px; justify-content: center; gap: 8px; margin: 28px auto 0; flex-wrap: wrap; }
.prompts button { display: inline-flex; height: 32px; align-items: center; gap: 7px; padding: 0 12px; border: 0.5px solid var(--app-border-solid); border-radius: var(--app-radius-pill); background: var(--app-bg-sidebar); color: var(--app-text-secondary); font-size: 12px; transition: background var(--app-dur-fast) var(--app-ease), border-color var(--app-dur-fast) var(--app-ease); }
.prompts button:hover { border-color: var(--app-border); background: var(--app-bg-hover); color: var(--app-text-primary); }
@media (max-width: 860px) {
  .home-copy { width: min(680px, calc(100vw - 32px)); }
  h2 { font-size: 23px; }
}
@media (max-width: 520px) {
  .home { padding-inline: 14px; }
  .prompts { display: grid; }
  .prompts button { width: 100%; justify-content: flex-start; }
}
</style>
