<template>
  <div :class="['app-container', { started }]">
    <!-- 首页 -->
    <div v-if="!started" class="landing-page">
      <InputPanel
        mode="landing"
        :loading="loading"
        :steps="steps"
        :activeStep="activeStep"
        :error="error"
        @submit="handleSubmit"
        @fill-example="handleSubmit"
      />
    </div>

    <!-- 对话中 -->
    <template v-else>
      <div class="left-panel">
        <div class="itinerary-section">
          <ItineraryCard :itinerary="itinerary" @poi-click="handlePOIClick" />
        </div>
        <div class="map-section">
          <ItineraryMap :items="allPOIItems" :activeItem="activePOI" />
        </div>
      </div>
      <div class="right-panel">
        <ChatPanel :messages="messages" :loading="loading" @send="handleSend" />
      </div>
    </template>
  </div>
</template>

<script setup lang="ts">
import { ref, computed } from 'vue'
import axios from 'axios'
import type { Itinerary, PlanItem } from './types/itinerary'
import type { ChatMessage } from './types/chat'
import InputPanel from './components/InputPanel.vue'
import ItineraryCard from './components/ItineraryCard.vue'
import ItineraryMap from './components/ItineraryMap.vue'
import ChatPanel from './components/ChatPanel.vue'

const started = ref(false)
const loading = ref(false)
const sessionId = ref<string | null>(null)
const messages = ref<ChatMessage[]>([])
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
  started.value = true
  await handleSend(query)
}

async function handleSend(query: string) {
  loading.value = true
  error.value = null
  const progressTimer = simulateProgress()

  try {
    const response = await axios.post('/api/chat', {
      query,
      session_id: sessionId.value,
    }, { timeout: 180000 })

    sessionId.value = response.data.session_id
    messages.value = response.data.history
    itinerary.value = response.data.itinerary
    clearInterval(progressTimer)
    activeStep.value = 4
  } catch (e: any) {
    clearInterval(progressTimer)
    const errMsg = e.code === 'ECONNABORTED' ? '请求超时，请重试'
      : e.response ? `服务器错误 (${e.response.status})`
      : '无法连接服务器，请确认后端已启动'
    messages.value.push({ role: 'assistant', content: errMsg })
    error.value = errMsg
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
  height: 100vh;
  display: flex;
  flex-direction: column;
}
.app-container.started {
  flex-direction: row;
}
.landing-page {
  display: flex;
  align-items: center;
  justify-content: center;
  height: 100vh;
  background: linear-gradient(135deg, #667eea 0%, #764ba2 100%);
}
.left-panel {
  width: 55%;
  display: flex;
  flex-direction: column;
  background: #f5f7fa;
}
.itinerary-section {
  flex: 1;
  overflow-y: auto;
  background: #fff;
  margin: 8px;
  border-radius: 8px;
}
.map-section {
  height: 300px;
  margin: 0 8px 8px 8px;
  border-radius: 8px;
  overflow: hidden;
}
.right-panel {
  width: 45%;
  border-left: 1px solid #e4e7ed;
}
</style>