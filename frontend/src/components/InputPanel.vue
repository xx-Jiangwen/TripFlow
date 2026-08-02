<template>
  <div :class="['input-panel', mode]">
    <template v-if="mode === 'landing'">
      <div class="landing-content">
        <h1 class="logo">🧳 TripFlow</h1>
        <p class="subtitle">说一句话，出行程单</p>
        <el-input
          v-model="inputText"
          type="textarea"
          :rows="3"
          placeholder="输入你的旅行需求，比如：东京玩3天预算5000喜欢美食"
          :disabled="loading"
          class="landing-input"
        />
        <div class="examples">
          <el-button
            v-for="ex in examples"
            :key="ex"
            size="small"
            @click="fillExample(ex)"
            :disabled="loading"
          >
            {{ ex }}
          </el-button>
        </div>
        <el-button
          type="primary"
          :loading="loading"
          :disabled="!inputText.trim()"
          @click="handleSubmit"
          class="submit-btn"
          size="large"
        >
          {{ loading ? '生成中...' : '生成行程' }}
        </el-button>
      </div>
    </template>

    <div v-if="loading || error" class="progress-section">
      <el-steps :active="activeStep" finish-status="success" align-center>
        <el-step
          v-for="(step, i) in steps"
          :key="i"
          :title="step"
          :status="stepStatus(i)"
        />
      </el-steps>
      <p v-if="error" class="error-text">{{ error }}</p>
    </div>
  </div>
</template>

<script setup lang="ts">
import { ref } from 'vue'

const props = defineProps<{
  mode: 'landing' | 'chat'
  loading: boolean
  steps: string[]
  activeStep: number
  error: string | null
}>()

const emit = defineEmits<{
  submit: [query: string]
  'fill-example': [query: string]
}>()

const inputText = ref('')
const examples = ['东京玩3天预算5000', '大阪4天美食购物游', '京都2天文化之旅']

function fillExample(ex: string) {
  inputText.value = ex
  emit('fill-example', ex)
}

function handleSubmit() {
  if (inputText.value.trim()) {
    emit('submit', inputText.value.trim())
  }
}

function stepStatus(index: number): '' | 'wait' | 'process' | 'finish' | 'error' | 'success' {
  if (props.error && index === props.activeStep - 1) return 'error'
  if (index < props.activeStep) return 'finish'
  if (index === props.activeStep) return 'process'
  return 'wait'
}
</script>

<style scoped>
.input-panel {
  padding: 20px;
}
.input-panel.landing {
  padding: 0;
}
.landing-content {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 16px;
  padding: 60px 40px;
}
.logo {
  font-size: 48px;
  margin: 0;
}
.subtitle {
  font-size: 18px;
  color: #606266;
  margin: 0;
}
.landing-input {
  max-width: 600px;
  width: 100%;
}
.examples {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  justify-content: center;
}
.submit-btn {
  width: 200px;
}
.progress-section {
  margin-top: 16px;
}
.error-text {
  color: #f56c6c;
  margin-top: 8px;
  font-size: 14px;
}
</style>