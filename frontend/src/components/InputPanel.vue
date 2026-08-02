<template>
  <div :class="['input-panel', mode]">
    <!-- ====== 首页模式 ====== -->
    <template v-if="mode === 'landing'">
      <div class="landing-page-scroll">
        <!-- 导航栏 -->
        <header class="top-nav">
          <div class="nav-inner">
            <div class="nav-brand">
              <span class="material-symbols-outlined" style="font-size: 24px; color: var(--primary-container);">travel_explore</span>
              <h2 class="brand-text">AI Travel Agent</h2>
            </div>
            <div class="nav-links">
              <a href="#home" class="nav-link active">首页</a>
              <a href="#features" class="nav-link">功能流程</a>
              <a href="#preview" class="nav-link">行程预览</a>
              <a href="#advantages" class="nav-link">核心优势</a>
            </div>
            <button class="nav-cta" @click="scrollToInput">立即体验</button>
          </div>
        </header>

        <!-- Hero 区 -->
        <section class="hero-section" id="home">
          <div class="bg-shape shape-1"></div>
          <div class="bg-shape shape-2"></div>
          <div class="hero-content">
            <h1 class="hero-title">说一句话，出行程单</h1>
            <p class="hero-subtitle">
              让一组会协作的 AI Agent，为您搞定搜索、比价、攻略与排期。告别繁琐攻略，即刻出发。
            </p>

            <!-- 输入框 -->
            <div class="search-box" :class="{ 'has-focus': inputFocused }">
              <div class="search-glow"></div>
              <div class="search-inner">
                <div class="search-icon">
                  <span class="material-symbols-outlined" style="font-size: 28px; animation: pulse 2s infinite;">robot_2</span>
                </div>
                <input
                  v-model="inputText"
                  class="search-input"
                  placeholder="例如：东京玩一周，预算 5000，喜欢美食和二次元..."
                  @focus="inputFocused = true"
                  @blur="inputFocused = false"
                  @keyup.enter="handleSubmit"
                  :disabled="loading"
                />
                <button class="search-btn ai-pulse" @click="handleSubmit" :disabled="loading">
                  <span class="btn-text">生成行程</span>
                  <span class="material-symbols-outlined" style="font-size: 20px;">auto_awesome</span>
                </button>
              </div>
            </div>

            <!-- 热搜 -->
            <div class="hot-searches">
              <span class="hot-label">热搜：</span>
              <button class="hot-item" @click="fillExample('京都赏樱五日游')">京都赏樱五日游</button>
              <button class="hot-item" @click="fillExample('云南大理自驾')">云南大理自驾</button>
              <button class="hot-item" @click="fillExample('东京玩3天预算5000')">东京玩3天预算5000</button>
            </div>
          </div>
        </section>

        <!-- 四步流程展示 -->
        <section class="features-section" id="features">
          <div class="section-header">
            <h2 class="section-title">多智能体协作流程</h2>
            <p class="section-desc">您的私人 AI 旅行专家团队如何工作：分工明确，高效协同，为您打造完美旅程。</p>
          </div>
          <div class="features-grid">
            <div class="feature-card" v-for="(f, i) in features" :key="i">
              <div class="feature-icon" :style="{ background: f.bg }">
                <span class="material-symbols-outlined" :style="{ color: f.color }">{{ f.icon }}</span>
              </div>
              <h3 class="feature-title">{{ f.title }}</h3>
              <p class="feature-desc">{{ f.desc }}</p>
            </div>
          </div>
        </section>

        <!-- 四卖点展示 -->
        <section class="benefits-section" id="advantages">
          <div class="benefits-grid">
            <div class="benefit-item" v-for="(b, i) in benefits" :key="i">
              <span class="material-symbols-outlined benefit-icon" style="font-size: 32px; color: var(--secondary);">{{ b.icon }}</span>
              <h4 class="benefit-title">{{ b.title }}</h4>
              <p class="benefit-desc">{{ b.desc }}</p>
            </div>
          </div>
        </section>

        <!-- CTA 区域 -->
        <section class="cta-section">
          <div class="cta-bg"></div>
          <h2 class="cta-title">准备好开启完美假期了吗？</h2>
          <p class="cta-desc">只需一句话，即刻获取为您量身定制的专属行程安排。</p>
          <button class="cta-btn" @click="scrollToInput">
            开始您的智能旅程
            <span class="material-symbols-outlined" style="font-size: 20px; margin-left: 8px;">arrow_forward</span>
          </button>
        </section>
      </div>

      <!-- 进度模式（首页加载时显示） -->
      <div v-if="loading || error" class="progress-overlay">
        <div class="progress-panel glass-card">
          <div class="progress-header">
            <span class="material-symbols-outlined" style="color: var(--secondary-container);">hub</span>
            <span class="progress-title">Multi-Agent 协作状态</span>
          </div>
          <div class="agent-status-list">
            <div v-for="(s, i) in agentSteps" :key="i" class="agent-row">
              <div class="agent-indicator">
                <div v-if="s.status === 'done'" class="indicator-done">
                  <span class="material-symbols-outlined" style="font-size: 14px; color: var(--secondary);">check</span>
                </div>
                <div v-else-if="s.status === 'active'" class="indicator-active spinner"></div>
                <div v-else class="indicator-pending"></div>
              </div>
              <div class="agent-info">
                <p class="agent-name" :class="{ shimmer: s.status === 'active' }">{{ s.name }}</p>
                <p class="agent-desc">{{ s.desc }}</p>
              </div>
            </div>
          </div>
          <p v-if="error" class="progress-error">{{ error }}</p>
        </div>
      </div>
    </template>
  </div>
</template>

<script setup lang="ts">
import { ref, computed } from 'vue'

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
const inputFocused = ref(false)

const features = [
  { icon: 'psychology', title: '1. 意图解析', desc: '精准理解您的自然语言需求，提取关键旅行偏好与约束条件。', bg: 'var(--primary-fixed)', color: 'var(--primary-container)' },
  { icon: 'travel_explore', title: '2. 机酒景点搜索', desc: '全网多渠道比价，搜罗最合适的航班、酒店与热门景点信息。', bg: 'var(--secondary-fixed)', color: 'var(--on-secondary-container)' },
  { icon: 'menu_book', title: '3. 攻略知识检索', desc: '深入本地知识库，为您挖掘小众玩法、避坑指南与地道美食。', bg: 'var(--tertiary-fixed)', color: 'var(--on-tertiary-fixed)' },
  { icon: 'edit_calendar', title: '4. 智能行程编排', desc: '综合考虑时间、交通距离与疲劳度，自动生成最优合理日程。', bg: 'var(--primary-fixed-dim)', color: 'var(--primary-container)' },
]

const benefits = [
  { icon: 'timer', title: '省时间', desc: '秒级出方案，告别通宵查攻略' },
  { icon: 'account_tree', title: '全整合', desc: '机酒景行吃，一站式无缝衔接' },
  { icon: 'account_balance_wallet', title: '可控预算', desc: '实时比价，严格遵守您的预算线' },
  { icon: 'fact_check', title: '方案可解释', desc: '每项推荐均有理有据，透明安心' },
]

const agentSteps = computed(() => {
  const names = ['Intent Analyst', 'Search Agent', 'Knowledge Agent', 'Planner Agent']
  const descs = [
    'Parsing your travel intent...',
    'Scanning flights, hotels & attractions...',
    'Retrieving travel guides & tips...',
    'Synthesizing daily itinerary...',
  ]
  const doneDescs = [
    'Intent parsed successfully.',
    'Search results ready.',
    'Knowledge retrieved.',
    'Itinerary generated!',
  ]
  return props.steps.map((_, i) => {
    if (i < props.activeStep) return { name: names[i], desc: doneDescs[i], status: 'done' }
    if (i === props.activeStep) return { name: names[i], desc: descs[i], status: 'active' }
    return { name: names[i], desc: '', status: 'pending' }
  })
})

function fillExample(ex: string) {
  inputText.value = ex
  emit('fill-example', ex)
}

function handleSubmit() {
  if (inputText.value.trim() && !props.loading) {
    emit('submit', inputText.value.trim())
  }
}

function scrollToInput() {
  document.getElementById('home')?.scrollIntoView({ behavior: 'smooth' })
}
</script>

<style scoped>
/* ====== 导航栏 ====== */
.top-nav {
  position: sticky;
  top: 16px;
  z-index: 50;
  padding: 0 var(--space-margin-mobile);
}
@media (min-width: 768px) {
  .top-nav { padding: 0 var(--space-margin-desktop); }
}
.nav-inner {
  max-width: var(--container-max);
  margin: 0 auto;
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 12px 24px;
  background: rgba(255, 255, 255, 0.8);
  backdrop-filter: blur(12px);
  border: 1px solid var(--outline-variant);
  border-radius: var(--radius-2xl);
}
.nav-brand {
  display: flex;
  align-items: center;
  gap: 8px;
}
.brand-text {
  font-family: var(--font-headline);
  font-size: 18px;
  font-weight: 700;
  color: var(--on-surface);
}
.nav-links {
  display: none;
  align-items: center;
  gap: 24px;
}
@media (min-width: 768px) {
  .nav-links { display: flex; }
}
.nav-link {
  font-size: var(--text-label-md);
  font-weight: 500;
  color: var(--on-surface-variant);
  transition: color 0.2s;
}
.nav-link:hover, .nav-link.active {
  color: var(--primary);
}
.nav-cta {
  display: none;
  padding: 10px 24px;
  background: var(--primary-container);
  color: var(--on-primary);
  font-size: var(--text-label-md);
  font-weight: 700;
  border-radius: var(--radius-full);
  transition: background 0.2s;
}
@media (min-width: 768px) {
  .nav-cta { display: inline-flex; }
}
.nav-cta:hover {
  background: var(--primary);
}

/* ====== Hero 区 ====== */
.hero-section {
  position: relative;
  min-height: 716px;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  padding: 80px var(--space-margin-mobile) 60px;
  overflow: hidden;
}
.bg-shape {
  position: absolute;
  border-radius: 50%;
  filter: blur(80px);
  opacity: 0.5;
  z-index: 0;
  animation: float 10s infinite ease-in-out alternate;
}
.shape-1 {
  width: 384px;
  height: 384px;
  top: 0;
  left: -10%;
  background: var(--primary-fixed-dim);
  mix-blend-mode: multiply;
}
.shape-2 {
  width: 320px;
  height: 320px;
  bottom: 0;
  right: 5%;
  background: var(--secondary-fixed-dim);
  mix-blend-mode: multiply;
  animation-delay: 2s;
}
.hero-content {
  position: relative;
  z-index: 10;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 16px;
  max-width: 800px;
  width: 100%;
  text-align: center;
}
.hero-title {
  font-family: var(--font-display);
  font-size: var(--text-headline-lg-mobile);
  font-weight: 900;
  color: var(--on-surface);
  line-height: 1.1;
  letter-spacing: -0.033em;
}
@media (min-width: 768px) {
  .hero-title {
    font-size: var(--text-display-lg);
  }
}
.hero-subtitle {
  font-size: var(--text-body-lg);
  color: var(--on-surface-variant);
  max-width: 600px;
  line-height: 1.5;
}

/* 搜索框 */
.search-box {
  width: 100%;
  margin-top: 24px;
  position: relative;
}
.search-glow {
  position: absolute;
  inset: -4px;
  background: linear-gradient(to right, var(--primary-fixed), var(--secondary-fixed));
  border-radius: var(--radius-2xl);
  opacity: 0.25;
  transition: opacity 0.6s;
}
.search-box.has-focus .search-glow {
  opacity: 0.5;
}
.search-inner {
  position: relative;
  display: flex;
  align-items: center;
  height: 64px;
  background: var(--surface-container-lowest);
  border-radius: var(--radius-2xl);
  box-shadow: var(--shadow-sm);
  border: 1px solid var(--outline-variant);
  padding: 8px;
  overflow: hidden;
}
@media (min-width: 768px) {
  .search-inner { height: 80px; }
}
.search-icon {
  flex: none;
  padding: 0 16px;
  color: var(--primary-container);
}
.search-input {
  flex: 1;
  height: 100%;
  background: transparent;
  border: none;
  font-size: var(--text-body-md);
  color: var(--on-surface);
  padding: 0 4px;
}
@media (min-width: 768px) {
  .search-input { font-size: 18px; }
}
.search-input::placeholder {
  color: var(--on-surface-variant);
  opacity: 0.5;
}
.search-btn {
  flex: none;
  height: 100%;
  padding: 0 24px;
  background: var(--primary-container);
  color: var(--on-primary);
  border-radius: var(--radius-xl);
  font-weight: 700;
  font-size: var(--text-body-md);
  display: flex;
  align-items: center;
  gap: 8px;
  transition: background 0.2s;
  white-space: nowrap;
}
@media (min-width: 768px) {
  .search-btn { padding: 0 32px; }
}
.search-btn:hover {
  background: var(--primary);
}
.search-btn:disabled {
  opacity: 0.6;
  cursor: not-allowed;
}
.btn-text {
  display: none;
}
@media (min-width: 768px) {
  .btn-text { display: inline; }
}

/* 热搜 */
.hot-searches {
  display: flex;
  gap: 12px;
  margin-top: 16px;
  font-size: var(--text-label-sm);
  color: var(--on-surface-variant);
  flex-wrap: wrap;
  justify-content: center;
}
.hot-label {
  font-weight: 500;
}
.hot-item {
  text-decoration: underline;
  text-decoration-color: var(--outline-variant);
  text-underline-offset: 4px;
  transition: color 0.2s;
  font-size: inherit;
  color: inherit;
}
.hot-item:hover {
  color: var(--primary);
}

/* ====== 四步流程 ====== */
.features-section {
  padding: var(--space-stack-lg) var(--space-margin-mobile);
  max-width: var(--container-max);
  margin: 0 auto;
  width: 100%;
}
@media (min-width: 768px) {
  .features-section { padding: var(--space-stack-lg) var(--space-margin-desktop); }
}
.section-header {
  text-align: center;
  margin-bottom: var(--space-stack-md);
}
.section-title {
  font-family: var(--font-headline);
  font-size: var(--text-headline-md);
  font-weight: 700;
  color: var(--on-surface);
}
@media (min-width: 768px) {
  .section-title { font-size: var(--text-headline-lg); }
}
.section-desc {
  font-size: var(--text-body-md);
  color: var(--on-surface-variant);
  max-width: 720px;
  margin: 8px auto 0;
}
.features-grid {
  display: grid;
  grid-template-columns: 1fr;
  gap: 24px;
  position: relative;
}
@media (min-width: 768px) {
  .features-grid { grid-template-columns: repeat(2, 1fr); }
}
@media (min-width: 1024px) {
  .features-grid { grid-template-columns: repeat(4, 1fr); }
}
.feature-card {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 16px;
  padding: 24px;
  background: var(--surface-container-lowest);
  border-radius: var(--radius-2xl);
  box-shadow: var(--shadow-sm);
  border: 1px solid var(--surface-container-highest);
  transition: transform 0.3s;
}
.feature-card:hover {
  transform: translateY(-4px);
}
.feature-icon {
  width: 56px;
  height: 56px;
  border-radius: var(--radius-full);
  display: flex;
  align-items: center;
  justify-content: center;
  font-size: 28px;
}
.feature-title {
  font-family: var(--font-headline);
  font-size: 18px;
  font-weight: 700;
  color: var(--on-surface);
  text-align: center;
}
.feature-desc {
  font-size: var(--text-label-sm);
  color: var(--on-surface-variant);
  text-align: center;
  line-height: 1.5;
}

/* ====== 卖点区 ====== */
.benefits-section {
  padding: var(--space-stack-lg) var(--space-margin-mobile);
  max-width: var(--container-max);
  margin: 0 auto;
  width: 100%;
}
@media (min-width: 768px) {
  .benefits-section { padding: var(--space-stack-lg) var(--space-margin-desktop); }
}
.benefits-grid {
  display: grid;
  grid-template-columns: repeat(2, 1fr);
  gap: 32px;
  padding: 32px 24px;
  background: var(--surface-container-low);
  border-radius: var(--radius-2xl);
}
@media (min-width: 768px) {
  .benefits-grid { grid-template-columns: repeat(4, 1fr); }
}
.benefit-item {
  display: flex;
  flex-direction: column;
  align-items: center;
  text-align: center;
  gap: 12px;
}
.benefit-title {
  font-weight: 700;
  font-size: var(--text-body-md);
  color: var(--on-surface);
}
.benefit-desc {
  font-size: var(--text-label-sm);
  color: var(--on-surface-variant);
}

/* ====== CTA ====== */
.cta-section {
  position: relative;
  margin: var(--space-stack-lg) var(--space-margin-mobile);
  padding: 40px 24px;
  text-align: center;
  background: var(--primary-container);
  color: var(--on-primary);
  border-radius: var(--radius-2xl);
  overflow: hidden;
  max-width: var(--container-max);
  margin-left: auto;
  margin-right: auto;
}
@media (min-width: 768px) {
  .cta-section { padding: 64px 40px; }
}
.cta-bg {
  position: absolute;
  inset: 0;
  opacity: 0.1;
  background: radial-gradient(circle at center, white, transparent);
}
.cta-title {
  font-family: var(--font-headline);
  font-size: var(--text-headline-md);
  font-weight: 700;
  margin-bottom: 12px;
  position: relative;
  z-index: 10;
}
@media (min-width: 768px) {
  .cta-title { font-size: var(--text-display-lg); }
}
.cta-desc {
  color: var(--primary-fixed);
  margin-bottom: 24px;
  max-width: 500px;
  margin-left: auto;
  margin-right: auto;
  position: relative;
  z-index: 10;
}
.cta-btn {
  display: inline-flex;
  align-items: center;
  padding: 16px 32px;
  background: var(--on-primary);
  color: var(--primary-container);
  font-size: 18px;
  font-weight: 700;
  border-radius: var(--radius-full);
  box-shadow: var(--shadow-lg);
  transition: background 0.2s;
  position: relative;
  z-index: 10;
}
.cta-btn:hover {
  background: var(--primary-fixed);
}

/* ====== 进度覆盖层 ====== */
.progress-overlay {
  position: fixed;
  inset: 0;
  background: rgba(0, 0, 0, 0.3);
  backdrop-filter: blur(4px);
  display: flex;
  align-items: center;
  justify-content: center;
  z-index: 100;
}
.progress-panel {
  padding: 24px 32px;
  border-radius: var(--radius-2xl);
  max-width: 420px;
  width: 90%;
  box-shadow: var(--shadow-glow);
}
.progress-header {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 20px;
}
.progress-title {
  font-family: var(--font-label);
  font-size: var(--text-label-md);
  font-weight: 600;
  color: var(--on-surface);
}
.agent-status-list {
  display: flex;
  flex-direction: column;
  gap: 16px;
}
.agent-row {
  display: flex;
  align-items: flex-start;
  gap: 12px;
}
.agent-indicator {
  width: 24px;
  height: 24px;
  display: flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
  margin-top: 2px;
}
.indicator-done {
  width: 24px;
  height: 24px;
  border-radius: var(--radius-full);
  background: var(--secondary-fixed);
  display: flex;
  align-items: center;
  justify-content: center;
}
.indicator-active {
  width: 24px;
  height: 24px;
  border: 2px solid var(--secondary-container);
  border-top-color: transparent;
  border-radius: var(--radius-full);
}
.indicator-pending {
  width: 8px;
  height: 8px;
  border-radius: var(--radius-full);
  background: var(--outline-variant);
}
.spinner {
  animation: spin 0.8s linear infinite;
}
@keyframes spin {
  to { transform: rotate(360deg); }
}
.agent-info {
  flex: 1;
}
.agent-name {
  font-family: var(--font-label);
  font-size: var(--text-label-sm);
  font-weight: 600;
  color: var(--on-surface);
}
.agent-desc {
  font-size: var(--text-label-sm);
  color: var(--on-surface-variant);
}
.progress-error {
  margin-top: 16px;
  color: var(--error);
  font-size: var(--text-label-sm);
  text-align: center;
}
</style>