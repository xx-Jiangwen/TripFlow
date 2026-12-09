<script setup lang="ts">
import { ref } from 'vue'
import { Compass, Sparkles } from '@lucide/vue'
import { ApiError, apiRequest } from '../../api/client'

const emit = defineEmits<{ authenticated: [user: { user_id: string; email: string }] }>()
const mode = ref<'login' | 'register'>('login')
const email = ref(''), password = ref(''), error = ref(''), loading = ref(false)

async function submit() {
  error.value = ''
  if (password.value.length < 8) {
    error.value = '密码至少需要 8 位'
    return
  }
  loading.value = true
  try {
    const user = await apiRequest<{ user_id: string; email: string }>(`/api/auth/${mode.value}`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ email: email.value.trim(), password: password.value }),
    })
    password.value = ''
    emit('authenticated', user)
  } catch (exc) {
    error.value =
      exc instanceof ApiError
        ? exc.message
        : exc instanceof Error
          ? exc.message
          : '登录失败，请稍后重试'
  } finally {
    loading.value = false
  }
}
</script>

<template>
  <main class="auth-screen">
    <section class="auth-card">
      <div class="auth-brand"><span><Sparkles :size="15" /></span><strong>TripFlow</strong></div>
      <div class="auth-copy">
        <span>TRAVEL WORKBENCH</span>
        <h1>{{ mode === 'login' ? '继续你的旅程' : '创建旅行工作区' }}</h1>
        <p>把查航班、找地点和安排行程放在同一段对话里。</p>
      </div>
      <form @submit.prevent="submit">
        <label>
          <span>邮箱</span>
          <input v-model="email" type="email" autocomplete="email" placeholder="name@example.com" required />
        </label>
        <label>
          <span>密码</span>
          <input
            v-model="password"
            type="password"
            :autocomplete="mode === 'register' ? 'new-password' : 'current-password'"
            placeholder="至少 8 位"
            minlength="8"
            required
          />
        </label>
        <p v-if="error" class="auth-error" role="alert">{{ error }}</p>
        <button type="submit" class="auth-submit" :disabled="loading">
          {{ loading ? '请稍候…' : mode === 'login' ? '登录' : '创建账号' }}
        </button>
      </form>
      <button type="button" class="auth-switch" @click="mode = mode === 'login' ? 'register' : 'login'; error = ''">
        {{ mode === 'login' ? '还没有账号？创建一个' : '已有账号？返回登录' }}
      </button>
      <div class="auth-note"><Compass :size="13" /> 登录后未发送的草稿会在本次页面中保留</div>
    </section>
  </main>
</template>

<style scoped>
.auth-screen { display: grid; width: 100%; height: 100%; place-items: center; padding: 24px; background: var(--app-bg-page); }
.auth-card { width: min(100%, 390px); padding: 30px; border: 1px solid var(--app-border); border-radius: var(--app-radius-2xl); background: var(--app-bg-content); box-shadow: var(--app-shadow-float); }
.auth-brand { display: flex; align-items: center; gap: 8px; margin-bottom: 30px; }
.auth-brand span { display: grid; width: 28px; height: 28px; place-items: center; border-radius: var(--app-radius-lg); background: var(--app-bg-strong); color: var(--app-text-inverse); }
.auth-brand strong { font-size: 14px; }
.auth-copy > span { color: var(--app-brand-deep); font-size: 9px; font-weight: 600; letter-spacing: .14em; }
.auth-copy h1 { margin: 8px 0 6px; font-size: 23px; font-weight: 500; }
.auth-copy p { margin: 0 0 24px; color: var(--app-text-tertiary); font-size: 12px; line-height: 1.7; }
form { display: grid; gap: 12px; }
label { display: grid; gap: 5px; color: var(--app-text-secondary); font-size: 11px; font-weight: 500; }
input { height: 38px; padding: 0 11px; border: 1px solid var(--app-border); border-radius: var(--app-radius-lg); background: var(--app-bg-content); outline: none; font-size: 13px; }
input:focus { border-color: var(--app-border-solid); box-shadow: var(--app-focus-ring); }
.auth-submit { height: 38px; margin-top: 4px; border-radius: var(--app-radius-lg); background: var(--app-bg-strong); color: var(--app-text-inverse); font-size: 13px; font-weight: 500; }
.auth-submit:disabled { opacity: .6; }
.auth-error { margin: 0; color: var(--app-error); font-size: 11px; }
.auth-switch { margin: 14px auto 0; padding: 5px; background: transparent; color: var(--app-link); font-size: 11px; }
.auth-note { display: flex; align-items: center; justify-content: center; gap: 5px; margin-top: 18px; color: var(--app-text-tertiary); font-size: 9px; }
</style>
