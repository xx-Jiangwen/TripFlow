<template>
  <div class="app-container">
    <header class="app-header">
      <h1>🧳 TripFlow</h1>
      <span class="subtitle">说一句话，出行程单</span>
    </header>

    <div class="app-body">
      <aside class="left-panel">
        <InputPanel
          :loading="loading"
          :steps="steps"
          :activeStep="activeStep"
          :error="error"
          @submit="handleSubmit"
          @fill-example="handleSubmit"
        />
        <ExportButton :itinerary="itinerary" />
      </aside>

      <main class="right-panel">
        <ItineraryCard
          :itinerary="itinerary"
          @poi-click="handlePOIClick"
        />
      </main>
    </div>

    <footer class="app-footer">
      <ItineraryMap
        :items="allPOIItems"
        :activeItem="activePOI"
      />
    </footer>
  </div>
</template>

<script setup lang="ts">
import { ref, computed } from 'vue'
import axios from 'axios'
import type { Itinerary, PlanItem } from './types/itinerary'
import InputPanel from './components/InputPanel.vue'
import ItineraryCard from './components/ItineraryCard.vue'
import ItineraryMap from './components/ItineraryMap.vue'
import ExportButton from './components/ExportButton.vue'

const loading = ref(false)
const itinerary = ref<Itinerary | null>(null)
const activePOI = ref<PlanItem | null>(null)
const error = ref<string | null>(null)
const steps = ['解析意图', '搜索比价', '检索攻略', '生成行程']
const activeStep = ref(0)

const allPOIItems = computed(() => {
  return itinerary.value?.days.flatMap(d => d.items) ?? []
})

function simulateProgress() {
  activeStep.value = 0
  const timer = setInterval(() => {
    if (activeStep.value < 4) {
      activeStep.value++
    } else {
      clearInterval(timer)
    }
  }, 800)
  return timer
}

async function handleSubmit(query: string) {
  loading.value = true
  error.value = null
  itinerary.value = null
  activeStep.value = 0

  const progressTimer = simulateProgress()

  try {
    const response = await axios.post<Itinerary | { error: string; errors?: string[] }>(
      '/api/plan',
      { raw_query: query },
      { timeout: 180000 }
    )
    clearInterval(progressTimer)
    activeStep.value = 4

    if ('error' in response.data) {
      error.value = response.data.error
      if (response.data.errors) {
        error.value += '：' + response.data.errors.join('；')
      }
    } else {
      itinerary.value = response.data as Itinerary
    }
  } catch (e: any) {
    clearInterval(progressTimer)
    if (e.code === 'ECONNABORTED') {
      error.value = '请求超时，请重试'
    } else if (e.response) {
      error.value = `服务器错误 (${e.response.status})`
    } else {
      error.value = '无法连接服务器，请确认后端已启动'
    }
  } finally {
    loading.value = false
  }
}

function handlePOIClick(item: PlanItem) {
  activePOI.value = item
}
</script>

<style scoped>
.app-container {
  display: flex;
  flex-direction: column;
  height: 100vh;
}
.app-header {
  padding: 16px 24px;
  background: #fff;
  border-bottom: 1px solid #e4e7ed;
  display: flex;
  align-items: center;
  gap: 12px;
}
.app-header h1 {
  font-size: 20px;
  margin: 0;
}
.subtitle {
  color: #909399;
  font-size: 14px;
}
.app-body {
  display: flex;
  flex: 1;
  overflow: hidden;
}
.left-panel {
  width: 340px;
  background: #fff;
  border-right: 1px solid #e4e7ed;
  display: flex;
  flex-direction: column;
  overflow-y: auto;
}
.right-panel {
  flex: 1;
  overflow-y: auto;
  background: #fff;
}
.app-footer {
  border-top: 1px solid #e4e7ed;
  background: #fff;
}
</style>