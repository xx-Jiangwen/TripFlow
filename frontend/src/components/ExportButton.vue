<template>
  <el-button
    :disabled="!itinerary"
    @click="handleExport"
    class="export-btn"
  >
    💾 导出 Markdown
  </el-button>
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
    ElMessage.success('已复制到剪贴板')
  } catch {
    // Fallback: download as file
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

<script lang="ts">
import { ElMessage } from 'element-plus'
</script>

<style scoped>
.export-btn {
  width: 100%;
  margin-top: 12px;
}
</style>