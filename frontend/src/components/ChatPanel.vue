<template>
  <div class="chat-panel glass-card">
    <!-- Header with actions -->
    <div class="chat-header">
      <div class="header-left">
        <h2 class="chat-title">TripFlow Chat</h2>
      </div>
      <div class="header-actions">
        <button class="header-btn" title="新建会话" @click="$emit('new-chat')">
          <span class="material-symbols-outlined" style="font-size: 18px;">add</span>
          <span class="header-btn-label">新建</span>
        </button>
        <button class="header-btn" title="清除当前会话" @click="$emit('clear')">
          <span class="material-symbols-outlined" style="font-size: 18px;">delete</span>
          <span class="header-btn-label">清除</span>
        </button>
      </div>
    </div>

    <!-- Messages -->
    <div class="chat-messages" ref="messagesRef">
      <!-- Chat Messages -->
      <div v-for="(msg, i) in messages" :key="i" :class="['msg-row', msg.role]">
        <div class="msg-bubble" :class="msg.role">
          <div class="msg-content">{{ msg.content }}</div>
          <!-- Collapsible agent steps under the last assistant message -->
          <div v-if="msg.role === 'assistant' && msg.agentSteps && i === lastAssistantIndex" class="agent-collapse">
            <button class="collapse-toggle" @click="toggleAgentDetail(i)">
              <span class="material-symbols-outlined" style="font-size: 14px;">
                {{ expandedAgentMsg === i ? 'expand_less' : 'expand_more' }}
              </span>
              <span class="collapse-label">执行详情</span>
              <span class="collapse-count">{{ doneCount(msg.agentSteps) }}/{{ msg.agentSteps.length }}</span>
            </button>
            <div v-if="expandedAgentMsg === i" class="collapse-body">
              <div v-for="(s, si) in msg.agentSteps" :key="si" class="agent-step-row">
                <div class="step-icon">
                  <div v-if="s.status === 'done'" class="step-done">
                    <span class="material-symbols-outlined" style="font-size: 12px; color: var(--secondary);">check</span>
                  </div>
                  <div v-else-if="s.status === 'active'" class="step-spinner"></div>
                  <div v-else class="step-pending"></div>
                </div>
                <div class="step-info">
                  <p class="step-name" :class="{ shimmer: s.status === 'active' }">{{ s.name }}</p>
                  <p class="step-desc">{{ s.status === 'done' ? s.doneDesc : s.desc }}</p>
                  <!-- 思考过程（仅 active 或 done 时显示） -->
                  <p v-if="s.thinking && (s.status === 'active' || s.status === 'done')" class="step-thinking">
                    {{ s.thinking }}
                  </p>
                </div>
              </div>
            </div>
          </div>
        </div>
      </div>

      <!-- Loading indicator with real-time agent progress -->
      <div v-if="loading" class="msg-row assistant">
        <div class="msg-bubble assistant">
          <div class="typing-dots">
            <span class="dot"></span>
            <span class="dot"></span>
            <span class="dot"></span>
          </div>
          <!-- Collapsible agent progress during loading -->
          <div class="agent-collapse">
            <button class="collapse-toggle" @click="expandedLoading = !expandedLoading">
              <span class="material-symbols-outlined" style="font-size: 14px;">
                {{ expandedLoading ? 'expand_less' : 'expand_more' }}
              </span>
              <span class="collapse-label">执行进度</span>
              <span class="collapse-count">
                <span class="material-symbols-outlined" style="font-size: 12px; vertical-align: middle;">hourglass_top</span>
              </span>
            </button>
            <div v-if="expandedLoading" class="collapse-body">
              <div v-for="(s, si) in displaySteps" :key="si" class="agent-step-row">
                <div class="step-icon">
                  <div v-if="s.status === 'done'" class="step-done">
                    <span class="material-symbols-outlined" style="font-size: 12px; color: var(--secondary);">check</span>
                  </div>
                  <div v-else-if="s.status === 'active'" class="step-spinner"></div>
                  <div v-else class="step-pending"></div>
                </div>
                <div class="step-info">
                  <p class="step-name" :class="{ shimmer: s.status === 'active' }">{{ s.name }}</p>
                  <p class="step-desc">{{ s.status === 'done' ? s.doneDesc : s.desc }}</p>
                  <!-- 实时思考过程 -->
                  <p v-if="s.thinking" class="step-thinking">{{ s.thinking }}</p>
                </div>
              </div>
            </div>
          </div>
        </div>
      </div>
    </div>

    <!-- Input -->
    <div class="chat-input-area">
      <div class="input-wrapper">
        <textarea
          v-model="inputText"
          class="chat-textarea"
          placeholder="您可以针对某天行程提出修改意见，或添加新需求..."
          rows="2"
          :disabled="loading"
          @keyup.enter.prevent="handleSend"
        ></textarea>
        <button class="send-btn" :disabled="!inputText.trim() || loading" @click="handleSend">
          <span class="material-symbols-outlined fill" style="font-size: 20px;">send</span>
        </button>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { ref, watch, nextTick, computed } from 'vue'
import type { ChatMessage, AgentStep } from '../types/chat'

const props = defineProps<{
  messages: ChatMessage[]
  loading: boolean
  steps: string[]
  activeStep: number
  agentProgress?: AgentStep[]
}>()

const emit = defineEmits<{
  send: [query: string]
  'new-chat': []
  clear: []
}>()

const inputText = ref('')
const messagesRef = ref<HTMLElement | null>(null)
const expandedAgentMsg = ref<number | null>(null)
const expandedLoading = ref(false)

// 使用实时进度数据（后端轮询），fallback 到本地模拟
const displaySteps = computed(() => {
  if (props.agentProgress && props.agentProgress.length > 0) {
    return props.agentProgress
  }
  // 降级：本地模拟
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
  return props.steps.map((_, i) => {
    if (i < props.activeStep) return { name: names[i], desc: descs[i], doneDesc: doneDescs[i], status: 'done' as const, thinking: '' }
    if (i === props.activeStep) return { name: names[i], desc: descs[i], doneDesc: doneDescs[i], status: 'active' as const, thinking: '' }
    return { name: names[i], desc: descs[i], doneDesc: doneDescs[i], status: 'pending' as const, thinking: '' }
  })
})

const lastAssistantIndex = computed(() => {
  const lastIdx = -1
  for (let i = props.messages.length - 1; i >= 0; i--) {
    if (props.messages[i].role === 'assistant') return i
  }
  return lastIdx
})

function doneCount(steps: AgentStep[]): number {
  return steps.filter(s => s.status === 'done').length
}

function toggleAgentDetail(index: number) {
  expandedAgentMsg.value = expandedAgentMsg.value === index ? null : index
}

function handleSend() {
  if (inputText.value.trim() && !props.loading) {
    emit('send', inputText.value.trim())
    inputText.value = ''
  }
}

watch(() => props.messages.length, async () => {
  await nextTick()
  if (messagesRef.value) {
    messagesRef.value.scrollTop = messagesRef.value.scrollHeight
  }
  if (!props.loading) {
    expandedAgentMsg.value = lastAssistantIndex.value
  }
})

// Auto-expand loading details when loading starts
watch(() => props.loading, (val) => {
  if (val) {
    expandedLoading.value = true
  } else {
    expandedLoading.value = false
  }
})
</script>

<style scoped>
.chat-panel {
  display: flex;
  flex-direction: column;
  height: 100%;
  border-radius: var(--radius-lg);
  overflow: hidden;
}

/* Header */
.chat-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 12px 16px;
  border-bottom: 1px solid var(--surface-variant);
  background: rgba(255, 255, 255, 0.5);
  backdrop-filter: blur(8px);
}
.header-left {
  display: flex;
  align-items: center;
  gap: 8px;
}
.chat-title {
  font-family: var(--font-label);
  font-size: var(--text-label-md);
  font-weight: 600;
  color: var(--on-surface);
}
.header-actions {
  display: flex;
  align-items: center;
  gap: 4px;
}
.header-btn {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 6px 10px;
  border-radius: var(--radius);
  color: var(--on-surface-variant);
  font-size: var(--text-label-sm);
  font-weight: 500;
  transition: background 0.2s, color 0.2s;
}
.header-btn:hover {
  background: var(--surface-container-high);
  color: var(--on-surface);
}
.header-btn-label {
  display: none;
}
@media (min-width: 768px) {
  .header-btn-label { display: inline; }
}

/* Messages */
.chat-messages {
  flex: 1;
  overflow-y: auto;
  padding: 16px 20px;
  display: flex;
  flex-direction: column;
  gap: 16px;
}

/* Chat Bubbles */
.msg-row {
  display: flex;
}
.msg-row.user {
  justify-content: flex-end;
}
.msg-row.assistant {
  justify-content: flex-start;
}
.msg-bubble {
  max-width: 85%;
  padding: 12px 16px;
  border-radius: var(--radius-lg);
  font-size: var(--text-body-md);
  line-height: 1.5;
  white-space: pre-wrap;
  box-shadow: var(--shadow-sm);
}
.msg-bubble.user {
  background: var(--primary-container);
  color: var(--on-primary);
  border-bottom-right-radius: var(--radius-sm);
}
.msg-bubble.assistant {
  background: var(--surface-container-low);
  color: var(--on-surface);
  border-bottom-left-radius: var(--radius-sm);
}

/* Typing */
.typing-dots {
  display: flex;
  gap: 4px;
  align-items: center;
  padding: 4px 0;
}
.dot {
  width: 8px;
  height: 8px;
  background: var(--outline);
  border-radius: var(--radius-full);
  animation: typing 1.4s infinite ease-in-out;
}
.dot:nth-child(2) { animation-delay: 0.2s; }
.dot:nth-child(3) { animation-delay: 0.4s; }
@keyframes typing {
  0%, 60%, 100% { opacity: 0.3; transform: scale(0.8); }
  30% { opacity: 1; transform: scale(1); }
}

/* Collapsible Agent Steps */
.agent-collapse {
  margin-top: 10px;
  border-top: 1px solid var(--surface-variant);
  padding-top: 8px;
}
.collapse-toggle {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  font-size: var(--text-label-sm);
  color: var(--on-surface-variant);
  padding: 2px 6px;
  border-radius: var(--radius-sm);
  cursor: pointer;
  transition: background 0.2s;
  background: none;
  border: none;
  font-family: inherit;
}
.collapse-toggle:hover {
  background: var(--surface-container-high);
}
.collapse-label {
  font-weight: 500;
}
.collapse-count {
  font-size: 11px;
  color: var(--outline);
  margin-left: 4px;
}
.collapse-body {
  margin-top: 8px;
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.agent-step-row {
  display: flex;
  align-items: flex-start;
  gap: 8px;
}
.step-icon {
  width: 20px;
  height: 20px;
  display: flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
  margin-top: 1px;
}
.step-done {
  width: 20px;
  height: 20px;
  border-radius: var(--radius-full);
  background: var(--secondary-fixed);
  display: flex;
  align-items: center;
  justify-content: center;
}
.step-spinner {
  width: 20px;
  height: 20px;
  border: 2px solid var(--secondary-container);
  border-top-color: transparent;
  border-radius: var(--radius-full);
  animation: spin 0.8s linear infinite;
}
.step-pending {
  width: 6px;
  height: 6px;
  border-radius: var(--radius-full);
  background: var(--outline-variant);
}
@keyframes spin {
  to { transform: rotate(360deg); }
}
.step-info {
  flex: 1;
}
.step-name {
  font-family: var(--font-label);
  font-size: 11px;
  font-weight: 600;
  color: var(--on-surface);
  line-height: 1.4;
}
.step-desc {
  font-size: 11px;
  color: var(--on-surface-variant);
  line-height: 1.4;
}
/* 思考过程文字 */
.step-thinking {
  font-size: 11px;
  color: var(--secondary);
  line-height: 1.4;
  margin-top: 2px;
  font-style: italic;
  white-space: normal;
  word-break: break-all;
}

/* Input */
.chat-input-area {
  padding: 12px 16px;
  border-top: 1px solid var(--surface-variant);
  background: rgba(255, 255, 255, 0.5);
  backdrop-filter: blur(8px);
}
.input-wrapper {
  display: flex;
  align-items: flex-end;
  gap: 8px;
  background: var(--surface-container-low);
  border: 1px solid var(--outline-variant);
  border-radius: var(--radius-lg);
  padding: 4px;
  transition: border-color 0.3s;
}
.input-wrapper:focus-within {
  border-color: var(--secondary-container);
  box-shadow: 0 0 0 2px rgba(0, 210, 253, 0.15);
}
.chat-textarea {
  flex: 1;
  background: transparent;
  border: none;
  padding: 8px 12px;
  font-size: var(--text-body-md);
  color: var(--on-surface);
  resize: none;
  line-height: 1.5;
}
.chat-textarea::placeholder {
  color: var(--outline);
}
.send-btn {
  width: 36px;
  height: 36px;
  display: flex;
  align-items: center;
  justify-content: center;
  background: var(--secondary);
  color: var(--on-secondary);
  border-radius: var(--radius);
  transition: background 0.2s;
  flex-shrink: 0;
}
.send-btn:hover:not(:disabled) {
  background: var(--secondary-container);
  color: var(--on-secondary-container);
}
.send-btn:disabled {
  opacity: 0.4;
  cursor: not-allowed;
}
</style>