<template>
  <div class="chat-panel glass-card">
    <!-- Header -->
    <div class="chat-header">
      <h2 class="chat-title">Planning Session</h2>
      <span class="material-symbols-outlined fill" style="color: var(--secondary);">auto_awesome</span>
    </div>

    <!-- Messages -->
    <div class="chat-messages" ref="messagesRef">
      <!-- Agent Status Panel -->
      <div v-if="messages.length > 0" class="agent-status-panel glass-card">
        <div class="status-header">
          <span class="material-symbols-outlined fill" style="color: var(--secondary-container); font-size: 20px;">hub</span>
          <span class="status-title">Multi-Agent Collaborative Status</span>
        </div>
        <div class="status-list">
          <div v-for="(s, i) in agentSteps" :key="i" class="status-row">
            <div class="status-icon">
              <div v-if="s.status === 'done'" class="icon-done">
                <span class="material-symbols-outlined" style="font-size: 14px; color: var(--secondary);">check</span>
              </div>
              <div v-else-if="s.status === 'active'" class="icon-spinner"></div>
              <div v-else class="icon-pending"></div>
            </div>
            <div class="status-info">
              <p class="status-name" :class="{ shimmer: s.status === 'active' }">{{ s.name }}</p>
              <p class="status-desc">{{ s.desc }}</p>
            </div>
          </div>
        </div>
      </div>

      <!-- Chat Messages -->
      <div v-for="(msg, i) in messages" :key="i" :class="['msg-row', msg.role]">
        <div class="msg-bubble" :class="msg.role">
          <div class="msg-content">{{ msg.content }}</div>
        </div>
      </div>

      <!-- Typing indicator -->
      <div v-if="loading" class="msg-row assistant">
        <div class="msg-bubble assistant typing-bubble">
          <div class="typing-dots">
            <span class="dot"></span>
            <span class="dot"></span>
            <span class="dot"></span>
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
import type { ChatMessage } from '../types/chat'

const props = defineProps<{
  messages: ChatMessage[]
  loading: boolean
  steps: string[]
  activeStep: number
}>()

const emit = defineEmits<{ send: [query: string] }>()

const inputText = ref('')
const messagesRef = ref<HTMLElement | null>(null)

const agentSteps = computed(() => {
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
    if (i < props.activeStep) return { name: names[i], desc: doneDescs[i], status: 'done' }
    if (i === props.activeStep) return { name: names[i], desc: descs[i], status: 'active' }
    return { name: names[i], desc: '', status: 'pending' }
  })
})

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
  padding: 16px 20px;
  border-bottom: 1px solid var(--surface-variant);
  background: rgba(255, 255, 255, 0.5);
  backdrop-filter: blur(8px);
}
.chat-title {
  font-family: var(--font-label);
  font-size: var(--text-label-md);
  font-weight: 600;
  color: var(--on-surface);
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

/* Agent Status */
.agent-status-panel {
  padding: 14px 16px;
  border-radius: var(--radius-lg);
  box-shadow: var(--shadow-sm);
}
.status-header {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 12px;
}
.status-title {
  font-family: var(--font-label);
  font-size: var(--text-label-md);
  font-weight: 600;
  color: var(--on-surface);
}
.status-list {
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.status-row {
  display: flex;
  align-items: flex-start;
  gap: 12px;
}
.status-icon {
  width: 24px;
  height: 24px;
  display: flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
  margin-top: 2px;
}
.icon-done {
  width: 24px;
  height: 24px;
  border-radius: var(--radius-full);
  background: var(--secondary-fixed);
  display: flex;
  align-items: center;
  justify-content: center;
}
.icon-spinner {
  width: 24px;
  height: 24px;
  border: 2px solid var(--secondary-container);
  border-top-color: transparent;
  border-radius: var(--radius-full);
  animation: spin 0.8s linear infinite;
}
.icon-pending {
  width: 8px;
  height: 8px;
  border-radius: var(--radius-full);
  background: var(--outline-variant);
}
@keyframes spin {
  to { transform: rotate(360deg); }
}
.status-info {
  flex: 1;
}
.status-name {
  font-family: var(--font-label);
  font-size: var(--text-label-sm);
  font-weight: 600;
  color: var(--on-surface);
}
.status-desc {
  font-size: var(--text-label-sm);
  color: var(--on-surface-variant);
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
.typing-bubble {
  background: var(--surface-container-low) !important;
  padding: 16px 20px !important;
}
.typing-dots {
  display: flex;
  gap: 4px;
  align-items: center;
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