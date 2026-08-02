<template>
  <button
    class="export-btn"
    :disabled="!itinerary"
    @click="handleExport"
  >
    <span class="material-symbols-outlined" style="font-size: 18px;">download</span>
    导出 Markdown
  </button>
</template>

<script setup lang="ts">
import type { Itinerary } from '../types/itinerary'

const props = defineProps<{ itinerary: Itinerary | null }>()

function generateMarkdown(it: Itinerary): string {
  let md = `# ${it.title}\n\n`
  md += `**总花费预估：¥${it.total_cost_estimate}**\n\n`
  md += `---\n\n`

  for (const day of it.days) {
    md += `## 第${day.day_index}天：${day.theme}\n\n`
    md += `> 当日花费：¥${day.cost_estimate}\n\n`

    for (const item of day.items) {
      const time = item.time ? ` ${item.time}` : ''
      const cost = item.cost > 0 ? `¥${item.cost}` : '免费'
      const icon = { poi: '🏯', meal: '🍜', transport: '🚗', stay: '🏨' }[item.type] || '•'
      md += `- ${icon}${time} **${item.name}** (${cost})\n`
      md += `  - 来源：${item.source}\n`
    }
    md += '\n'
  }

  md += `---\n*由 TripFlow 自动生成*\n`
  return md
}

async function handleExport() {
  if (!props.itinerary) return
  const md = generateMarkdown(props.itinerary)

  try {
    await navigator.clipboard.writeText(md)
    alert('✅ 已复制到剪贴板')
  } catch {
    const blob = new Blob([md], { type: 'text/markdown' })
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = `${props.itinerary.title}.md`
    a.click()
    URL.revokeObjectURL(url)
  }
}
</script>

<style scoped>
.export-btn {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 8px 16px;
  font-size: var(--text-label-md);
  font-weight: 600;
  font-family: var(--font-label);
  color: var(--on-surface-variant);
  background: var(--surface-container-low);
  border: 1px solid var(--outline-variant);
  border-radius: var(--radius);
  cursor: pointer;
  transition: all 0.2s;
}
.export-btn:hover:not(:disabled) {
  background: var(--primary-container);
  color: var(--on-primary);
  border-color: var(--primary-container);
}
.export-btn:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}
</style>