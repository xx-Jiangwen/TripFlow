<template>
  <div :class="['app-container', { started }]">
    <!-- 首页 -->
    <div v-if="!started" class="landing-wrapper">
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
      <!-- 左侧面板：对话 -->
      <section class="left-panel">
        <ChatPanel
          :messages="messages"
          :loading="loading"
          :steps="steps"
          :activeStep="activeStep"
          :agentProgress="agentProgress"
          @send="handleSend"
          @new-chat="handleNewChat"
          @clear="handleClearSession"
        />
      </section>

      <!-- 右侧面板：行程 + 地图 -->
      <section class="right-panel">
        <div class="itinerary-section">
          <ItineraryCard :itinerary="itinerary" @poi-click="handlePOIClick" />
        </div>
        <div class="map-section" v-if="itinerary && allPOIItems.length > 0">
          <ItineraryMap :items="allPOIItems" :activeItem="activePOI" />
        </div>
      </section>
    </template>
  </div>
</template>

<script setup lang="ts">
import { ref, computed, onUnmounted } from 'vue'
import axios from 'axios'
import type { Itinerary, PlanItem } from './types/itinerary'
import type { ChatMessage, AgentStep } from './types/chat'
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
const agentProgress = ref<AgentStep[]>([])
let progressPollTimer: ReturnType<typeof setInterval> | null = null

const allPOIItems = computed(() => {
  return itinerary.value?.days.flatMap(d => d.items) ?? []
})

function buildAgentSteps(): AgentStep[] {
  const names = ['Intent Analyst', 'Search Agent', 'Knowledge Agent', 'Planner Agent']
  const descs = [
    'Parsing your travel intent...',
    'Scanning flights and hotels...',
    'Retrieving travel guides...',
    'Synthesizing daily itinerary...',
  ]
  const doneDescs = [
    'Parsed: destination, budget, interests.',
    'Flights, hotels & attractions found.',
    'Top-rated spots and tips retrieved.',
    'Itinerary ready!',
  ]
  return names.map((name, i) => ({
    name,
    desc: descs[i],
    doneDesc: doneDescs[i],
    status: i < activeStep.value ? 'done' : i === activeStep.value ? 'active' : 'pending',
  }))
}

function generateRequestId(): string {
  return `req_${Math.random().toString(36).substring(2, 10)}`
}

function startProgressPolling(requestId: string) {
  stopProgressPolling()
  // 初始化为 pending 状态
  agentProgress.value = buildAgentSteps()
  progressPollTimer = setInterval(async () => {
    try {
      const resp = await axios.get(`/api/progress/${requestId}`)
      const steps = resp.data?.steps
      if (steps && steps.length > 0) {
        agentProgress.value = steps
      }
    } catch {
      // 轮询失败静默处理
    }
  }, 500)
}

function stopProgressPolling() {
  if (progressPollTimer) {
    clearInterval(progressPollTimer)
    progressPollTimer = null
  }
}

onUnmounted(() => {
  stopProgressPolling()
})

async function handleSubmit(query: string) {
  started.value = true
  await handleSend(query)
}

async function handleSend(query: string) {
  // 立即回显用户消息
  messages.value.push({ role: 'user', content: query })
  loading.value = true
  error.value = null
  activeStep.value = 0

  const requestId = generateRequestId()
  startProgressPolling(requestId)

  // 准备一个待填充的 assistant 消息（用于流式积累）
  const aiMsg: ChatMessage = { role: 'assistant', content: '' }
  messages.value.push(aiMsg)

  const setAiContent = (text: string) => {
    aiMsg.content = text
    // 让前端实时滚动
  }

  try {
    // SSE 流式请求
    const resp = await fetch('/api/chat/stream', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        query,
        session_id: sessionId.value,
        request_id: requestId,
      }),
    })
    if (!resp.ok || !resp.body) throw new Error('SSE 连接失败')
    sessionId.value = sessionId.value // 若首次，由后端生成；这里用解析到的 session_id？后端没给。忽略，后续消息不带也行

    const reader = resp.body.getReader()
    const decoder = new TextDecoder('utf-8')
    let buf = ''
    let fullText = ''

    while (true) {
      const { done, value } = await reader.read()
      if (done) break
      buf += decoder.decode(value, { stream: true })
      // 按空行切分 SSE 事件
      const events = buf.split('\n\n')
      buf = events.pop() ?? ''
      for (const ev of events) {
        const lines = ev.split('\n')
        let eventName = 'message'
        let dataStr = ''
        for (const line of lines) {
          if (line.startsWith('event:')) eventName = line.slice(6).trim()
          else if (line.startsWith('data:')) dataStr += line.slice(5).trim()
        }
        if (!dataStr) continue
        let data: any
        try { data = JSON.parse(dataStr) } catch { continue }

        if (eventName === 'chunk') {
          fullText += data.delta ?? ''
          setAiContent(fullText)
        } else if (eventName === 'done') {
          if (data.session_id) sessionId.value = data.session_id
          if (data.type === 'chitchat' || data.reply) {
            setAiContent(data.reply ?? fullText)
          }
          if (data.type === 'complete' && data.itinerary) {
            itinerary.value = data.itinerary as Itinerary
            setAiContent(data.reply ?? fullText)
          }
          if (data.type === 'incomplete') {
            setAiContent(data.reply ?? fullText)
          }
        }
      }
    }

    activeStep.value = 4
  } catch (e: any) {
    const errMsg = e.message === 'SSE 连接失败' ? '服务器错误'
      : /Failed to fetch/.test(e.message) ? '无法连接服务器，请确认后端已启动'
      : '请求出错，请重试'
    aiMsg.content = aiMsg.content || errMsg
    error.value = errMsg
  } finally {
    loading.value = false
    stopProgressPolling()
    if (aiMsg.content) {
      // 把最终 agentSteps 附到这个消息上
      aiMsg.agentSteps = (agentProgress.value.length > 0 ? agentProgress.value : buildAgentSteps())
        .map(s => ({ ...s, status: 'done' as const }))
    } else {
      aiMsg.agentSteps = buildAgentSteps().map(s => ({ ...s, status: 'done' as const }))
    }
  }
}

function handleNewChat() {
  started.value = false
  loading.value = false
  sessionId.value = null
  messages.value = []
  itinerary.value = null
  activePOI.value = null
  error.value = null
  activeStep.value = 0
  agentProgress.value = []
  stopProgressPolling()
}

function handleClearSession() {
  sessionId.value = null
  messages.value = []
  itinerary.value = null
  activePOI.value = null
  error.value = null
  activeStep.value = 0
  agentProgress.value = []
  stopProgressPolling()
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
  background: var(--background);
}

.app-container.started {
  flex-direction: row;
  overflow: hidden;
}

/* 首页 */
.landing-wrapper {
  flex: 1;
  overflow-y: auto;
}

/* 对话中 */
.left-panel {
  width: 33.333%;
  min-width: 320px;
  max-width: 420px;
  padding: 12px;
  background: var(--surface);
  border-right: 1px solid var(--outline-variant);
  display: flex;
  flex-direction: column;
}

.right-panel {
  flex: 1;
  display: flex;
  flex-direction: column;
  padding: 12px 12px 12px 0;
  overflow: hidden;
}

.itinerary-section {
  flex: 1;
  overflow: hidden;
  display: flex;
  flex-direction: column;
}

.map-section {
  flex-shrink: 0;
  margin-top: 8px;
  background: var(--surface-container-lowest);
  border-radius: var(--radius-lg);
  border: 1px solid var(--outline-variant);
}
</style>