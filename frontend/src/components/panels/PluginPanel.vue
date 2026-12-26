<script setup lang="ts">
import { computed, reactive, ref, watch } from 'vue'
import {
  ChevronDown,
  CircleAlert,
  Download,
  Pencil,
  Plug,
  Plus,
  RefreshCw,
  ShieldCheck,
  Trash2,
  X,
} from '@lucide/vue'
import { apiDownload, apiRequest } from '../../api/client'
import CustomPluginEditor from '../plugins/CustomPluginEditor.vue'
import { customPluginError } from '../../plugins/customPlugin'

interface TokenField {
  key: string
  label: string
  type: 'text' | 'password'
  required?: boolean
  placeholder?: string
  description?: string
}

interface Plugin {
  id: string
  name: string
  description: string
  source: 'builtin' | 'user'
  builtin: boolean
  enabled: boolean
  required?: boolean
  installed: boolean
  connected: boolean
  requires_auth: boolean
  token_schema: Record<string, TokenField> | null
  tools: Array<{ name: string; description: string }>
  load_error?: string | null
}

const props = defineProps<{ open: boolean; focusPlugin?: string | null }>()
const emit = defineEmits<{ close: []; changed: [] }>()
const loading = ref(false), error = ref(''), plugins = ref<Plugin[]>([])
const expandedId = ref<string | null>(null), busyId = ref<string | null>(null)
const credentials = reactive<Record<string, Record<string, string>>>({})
const testResult = reactive<Record<string, string>>({})
const editorOpen = ref(false), editingId = ref<string | null>(null)
const deleteConfirmId = ref<string | null>(null)
const tab = ref<'market' | 'mine'>('market')

const builtinPlugins = computed(() => plugins.value.filter((plugin) => plugin.source === 'builtin'))
const minePlugins = computed(() => plugins.value.filter(
  (plugin) => plugin.source === 'user' || plugin.installed,
))
const visiblePlugins = computed(() => tab.value === 'market' ? builtinPlugins.value : minePlugins.value)

function isDemo(plugin: Plugin): boolean {
  return plugin.id === 'flight-hotel-mock'
}

async function load() {
  loading.value = true
  error.value = ''
  try {
    const data = await apiRequest<{ plugins: Plugin[] }>('/api/plugins')
    plugins.value = data.plugins
    if (props.focusPlugin) {
      expandedId.value = props.focusPlugin
      const focused = plugins.value.find((plugin) => plugin.id === props.focusPlugin)
      tab.value = focused && (
        focused.source === 'user' || focused.installed
      ) ? 'mine' : 'market'
    }
  } catch (exc) {
    error.value = customPluginError(exc)
  } finally {
    loading.value = false
  }
}

async function toggleEnabled(plugin: Plugin) {
  busyId.value = plugin.id
  try {
    const result = await apiRequest<{ enabled: boolean }>(`/api/plugins/${encodeURIComponent(plugin.id)}/enabled`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ enabled: !plugin.enabled }),
    })
    plugin.enabled = result.enabled
    emit('changed')
  } catch (exc) {
    error.value = customPluginError(exc)
  } finally {
    busyId.value = null
  }
}

async function installPlugin(plugin: Plugin) {
  busyId.value = plugin.id
  error.value = ''
  try {
    const result = await apiRequest<{ enabled: boolean }>(`/api/plugins/${encodeURIComponent(plugin.id)}/enabled`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ enabled: true }),
    })
    plugin.enabled = result.enabled
    plugin.installed = true
    emit('changed')
  } catch (exc) {
    error.value = customPluginError(exc)
  } finally {
    busyId.value = null
  }
}

function fields(plugin: Plugin): TokenField[] {
  return Object.values(plugin.token_schema || {})
}

function candidateCredentials(plugin: Plugin): Record<string, string> {
  const values = credentials[plugin.id] || {}
  const candidate: Record<string, string> = {}
  for (const field of fields(plugin)) {
    const value = values[field.key]
    if (typeof value === 'string' && value.trim()) candidate[field.key] = value
  }
  return candidate
}

function credentialChanged(plugin: Plugin) {
  testResult[plugin.id] = ''
}

async function requestTest(plugin: Plugin) {
  const candidate = candidateCredentials(plugin)
  const hasCandidate = Object.keys(candidate).length > 0
  const path = plugin.source === 'user'
    ? `/api/plugins/custom/${encodeURIComponent(plugin.id)}/test`
    : `/api/plugins/${encodeURIComponent(plugin.id)}/test`
  const init: RequestInit = { method: 'POST' }
  if (hasCandidate) {
    init.headers = { 'Content-Type': 'application/json' }
    init.body = JSON.stringify({ credentials: candidate })
  }
  const result = await apiRequest<{ tools: Array<{ name: string }> }>(path, init)
  return {
    hasCandidate,
    tools: result.tools.map((tool) => tool.name).join('、') || '无可用工具',
  }
}

function connectionMessage(
  plugin: Plugin,
  tested: { hasCandidate: boolean; tools: string },
  saved = false,
): string {
  const source = tested.hasCandidate
    ? (saved ? '（使用新凭据）' : '（使用本次输入，尚未保存）')
    : (plugin.requires_auth ? '（使用已保存凭据）' : '')
  return `连接正常${source} · ${tested.tools}`
}

async function connect(plugin: Plugin) {
  busyId.value = plugin.id
  error.value = ''
  testResult[plugin.id] = ''
  try {
    const values = candidateCredentials(plugin)
    if (!Object.keys(values).length && plugin.connected) {
      testResult[plugin.id] = '请先填写要更新的授权字段'
      return
    }
    const tested = await requestTest(plugin)
    await apiRequest(`/api/plugins/${encodeURIComponent(plugin.id)}/auth`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(values),
    })
    plugin.connected = true
    plugin.installed = true
    credentials[plugin.id] = {}
    testResult[plugin.id] = connectionMessage(plugin, tested, true)
    emit('changed')
  } catch (exc) {
    testResult[plugin.id] = customPluginError(exc)
  } finally {
    busyId.value = null
  }
}

async function disconnect(plugin: Plugin) {
  busyId.value = plugin.id
  try {
    await apiRequest(`/api/plugins/${encodeURIComponent(plugin.id)}/auth`, { method: 'DELETE' })
    plugin.connected = false
    testResult[plugin.id] = ''
    await refreshInstallState()
    emit('changed')
  } catch (exc) {
    error.value = customPluginError(exc)
  } finally {
    busyId.value = null
  }
}

async function refreshInstallState() {
  const data = await apiRequest<{ plugins: Plugin[] }>('/api/plugins').catch(() => null)
  if (!data) return
  for (const fresh of data.plugins) {
    const current = plugins.value.find((plugin) => plugin.id === fresh.id)
    if (current) current.installed = fresh.installed
  }
}

async function test(plugin: Plugin) {
  busyId.value = plugin.id
  testResult[plugin.id] = ''
  try {
    const tested = await requestTest(plugin)
    testResult[plugin.id] = connectionMessage(plugin, tested)
  } catch (exc) {
    testResult[plugin.id] = customPluginError(exc)
  } finally {
    busyId.value = null
  }
}

function openCreate() {
  editingId.value = null
  editorOpen.value = true
}

function openEdit(plugin: Plugin) {
  editingId.value = plugin.id
  editorOpen.value = true
}

async function exportPlugin(plugin: Plugin) {
  busyId.value = plugin.id
  error.value = ''
  try {
    const { blob, filename } = await apiDownload(
      `/api/plugins/custom/${encodeURIComponent(plugin.id)}/export`,
      `${plugin.id}.zip`,
    )
    const url = URL.createObjectURL(blob)
    const link = document.createElement('a')
    link.href = url
    link.download = filename
    link.click()
    URL.revokeObjectURL(url)
  } catch (exc) {
    error.value = customPluginError(exc)
  } finally {
    busyId.value = null
  }
}

async function deletePlugin(plugin: Plugin) {
  busyId.value = plugin.id
  error.value = ''
  try {
    await apiRequest(`/api/plugins/custom/${encodeURIComponent(plugin.id)}`, { method: 'DELETE' })
    deleteConfirmId.value = null
    await load()
  } catch (exc) {
    error.value = customPluginError(exc)
  } finally {
    busyId.value = null
  }
}

async function editorChanged() {
  await load()
  emit('changed')
}

watch(
  () => [props.open, props.focusPlugin],
  ([open, focus]) => {
    if (open) {
      expandedId.value = focus ? String(focus) : expandedId.value
      if (focus) {
        const focused = plugins.value.find((plugin) => plugin.id === focus)
        tab.value = focused?.source === 'user' || focused?.installed ? 'mine' : 'market'
      }
      load()
    }
  },
  { immediate: true },
)
</script>

<template>
  <Transition name="panel">
    <aside v-if="open" class="plugin-panel" aria-label="插件">
      <header>
        <div>
          <span class="eyebrow"><Plug :size="13" /> EXTENSIONS</span>
          <h2>插件</h2>
          <p>从公共市场连接能力，在“我的”中管理启用状态。</p>
        </div>
        <button type="button" class="icon-button" aria-label="关闭插件面板" @click="emit('close')"><X :size="16" /></button>
      </header>

      <div v-if="error" class="panel-error"><CircleAlert :size="14" />{{ error }}</div>
      <div v-if="loading" class="panel-loading"><RefreshCw :size="15" class="spin" />正在读取插件…</div>

      <div class="plugin-tabs" role="tablist" aria-label="插件分类">
        <button
          type="button"
          role="tab"
          :aria-selected="tab === 'market'"
          :class="{ active: tab === 'market' }"
          @click="tab = 'market'"
        >
          公共市场
        </button>
        <button
          type="button"
          role="tab"
          :aria-selected="tab === 'mine'"
          :class="{ active: tab === 'mine' }"
          @click="tab = 'mine'"
        >
          我的
        </button>
      </div>

      <div class="plugin-list">
        <div v-if="!loading && !visiblePlugins.length" class="plugin-empty">
          <Plug :size="18" />
          <p>{{ tab === 'market' ? '公共市场暂时没有可用插件。' : '还没有安装或自建的插件。' }}</p>
          <button v-if="tab === 'market'" type="button" @click="tab = 'mine'">去“我的”创建插件</button>
        </div>
        <article v-for="plugin in visiblePlugins" :key="plugin.id" class="plugin-card">
          <div class="plugin-summary">
            <div class="plugin-icon"><Plug :size="16" /></div>
            <div class="plugin-copy">
              <div class="plugin-title">
                <strong>{{ plugin.name }}</strong>
                <span class="badge" :class="{ demo: isDemo(plugin) }">{{ isDemo(plugin) ? '演示' : '真实' }}</span>
                <span class="badge">{{ plugin.builtin ? '内置' : '自建' }}</span>
              </div>
              <p>{{ plugin.description || '没有描述' }}</p>
              <small :class="{ connected: plugin.connected }">{{ plugin.connected ? '已连接' : plugin.requires_auth ? '未连接' : '本地可用' }}</small>
            </div>
            <button
              v-if="tab === 'market' && !plugin.installed"
              type="button"
              class="install-button"
              :disabled="busyId === plugin.id"
              @click="installPlugin(plugin)"
            >
              安装
            </button>
            <span v-else-if="tab === 'market'" class="installed-label">已安装</span>
            <span v-else-if="plugin.required" class="required-label">必需 · 已启用</span>
            <label v-else class="switch" :title="plugin.enabled ? '停用插件' : '启用插件'">
              <input type="checkbox" :checked="plugin.enabled" :disabled="busyId === plugin.id" @change="toggleEnabled(plugin)" />
              <span />
            </label>
            <button type="button" class="expand-button" :aria-expanded="expandedId === plugin.id" @click="expandedId = expandedId === plugin.id ? null : plugin.id">
              <ChevronDown :size="15" :class="{ open: expandedId === plugin.id }" />
            </button>
          </div>
          <div v-if="expandedId === plugin.id" class="plugin-detail">
            <p v-if="plugin.load_error" class="panel-error">{{ plugin.load_error }}</p>
            <form v-if="plugin.requires_auth" @submit.prevent="connect(plugin)">
              <h3>连接凭证</h3>
              <label v-for="field in fields(plugin)" :key="field.key">
                <span>{{ field.label || field.key }}<em v-if="field.required">*</em></span>
                <input
                  v-model="(credentials[plugin.id] ||= {})[field.key]"
                  @input="credentialChanged(plugin)"
                  :type="field.type === 'password' ? 'password' : 'text'"
                  :placeholder="field.placeholder || field.description || ''"
                  autocomplete="off"
                />
                <small v-if="field.description">{{ field.description }}</small>
              </label>
              <div class="form-actions">
                <button type="submit" class="primary-button" :disabled="busyId === plugin.id">
                  {{ plugin.connected ? '更新连接' : '连接' }}
                </button>
                <button v-if="plugin.connected" type="button" class="quiet-button" :disabled="busyId === plugin.id" @click="disconnect(plugin)">断开</button>
              </div>
            </form>
            <div class="plugin-health">
              <button type="button" class="secondary-button" :disabled="busyId === plugin.id" @click="test(plugin)">测试连接</button>
              <span v-if="testResult[plugin.id]"><ShieldCheck :size="13" />{{ testResult[plugin.id] }}</span>
            </div>
            <div v-if="plugin.tools.length" class="tool-names">
              <span v-for="tool in plugin.tools" :key="tool.name">{{ tool.name }}</span>
            </div>
            <div v-if="plugin.source === 'user'" class="custom-actions">
              <button type="button" :disabled="busyId === plugin.id" @click="openEdit(plugin)"><Pencil :size="13" />编辑</button>
              <button type="button" :disabled="busyId === plugin.id" @click="test(plugin)"><Plug :size="13" />测试连接</button>
              <button type="button" :disabled="busyId === plugin.id" @click="exportPlugin(plugin)"><Download :size="13" />导出</button>
              <button type="button" class="danger" :disabled="busyId === plugin.id" @click="deleteConfirmId = plugin.id"><Trash2 :size="13" />删除</button>
            </div>
            <div v-if="deleteConfirmId === plugin.id" class="delete-confirm">
              <p>删除插件包、凭据和启用状态？此操作无法撤销。</p>
              <div>
                <button type="button" class="quiet-button" @click="deleteConfirmId = null">取消</button>
                <button type="button" class="danger-button" :disabled="busyId === plugin.id" @click="deletePlugin(plugin)">确认删除</button>
              </div>
            </div>
          </div>
        </article>
      </div>

      <button v-if="tab === 'mine'" type="button" class="create-plugin" @click="openCreate">
        <Plus :size="15" />
        <span><strong>创建插件</strong><small>连接你自己的远程 MCP 服务</small></span>
      </button>
      <CustomPluginEditor
        :open="editorOpen"
        :editing-id="editingId"
        :connected="plugins.find((plugin) => plugin.id === editingId)?.connected"
        @close="editorOpen = false"
        @changed="editorChanged"
      />
    </aside>
  </Transition>
</template>

<style scoped>
.plugin-panel { position: fixed; z-index: 80; top: 52px; bottom: 20px; left: 278px; display: flex; width: min(430px, calc(100vw - 300px)); flex-direction: column; overflow: hidden; border: 1px solid var(--app-border); border-radius: var(--app-radius-2xl); background: var(--app-bg-content); box-shadow: var(--app-shadow-lg); }
header { display: flex; align-items: flex-start; justify-content: space-between; gap: 16px; padding: 18px 18px 12px; border-bottom: 1px solid var(--app-border-subtle); }
.eyebrow { display: flex; align-items: center; gap: 5px; color: var(--app-brand-deep); font-size: 9px; font-weight: 600; letter-spacing: .12em; }
h2 { margin: 8px 0 4px; font-size: 18px; font-weight: 600; }
header p { margin: 0; color: var(--app-text-tertiary); font-size: 11px; }
.panel-error { display: flex; align-items: flex-start; gap: 6px; margin: 10px 14px 0; padding: 8px 10px; border-radius: var(--app-radius-lg); background: color-mix(in srgb, var(--app-error) 8%, var(--app-bg-card)); color: var(--app-error); font-size: 11px; }
.panel-loading { display: flex; align-items: center; gap: 7px; padding: 24px; color: var(--app-text-tertiary); font-size: 11px; }
.plugin-tabs { display: grid; grid-template-columns: 1fr 1fr; gap: 3px; margin: 10px 14px 2px; padding: 3px; border-radius: var(--app-radius-lg); background: var(--app-bg-hover); }
.plugin-tabs button { height: 29px; border-radius: var(--app-radius-md); background: transparent; color: var(--app-text-tertiary); font-size: 11px; }
.plugin-tabs button.active { background: var(--app-bg-card); color: var(--app-text-primary); box-shadow: var(--app-shadow-sm); }
.spin { animation: spin .9s linear infinite; }
.plugin-list { flex: 1; min-height: 0; overflow-y: auto; padding: 8px 10px 12px; }
.plugin-empty { display: grid; place-items: center; gap: 7px; min-height: 180px; padding: 24px; color: var(--app-text-tertiary); text-align: center; }
.plugin-empty p { margin: 0; font-size: 11px; }
.plugin-empty button { padding: 5px 8px; background: transparent; color: var(--app-link); font-size: 10px; }
.plugin-card { margin: 4px 0; border-radius: var(--app-radius-xl); transition: background var(--app-dur-fast) var(--app-ease); }
.plugin-card:hover { background: var(--app-bg-hover); }
.plugin-summary { display: flex; align-items: center; gap: 10px; padding: 10px 8px; }
.plugin-icon { display: grid; width: 30px; height: 30px; flex: none; place-items: center; border-radius: var(--app-radius-lg); background: var(--app-bg-selected); color: var(--app-text-secondary); }
.plugin-copy { min-width: 0; flex: 1; }
.plugin-title { display: flex; align-items: center; gap: 5px; flex-wrap: wrap; }
.plugin-title strong { font-size: 12px; font-weight: 600; }
.badge { padding: 1px 6px; border-radius: var(--app-radius-pill); background: var(--app-bg-card); color: var(--app-text-tertiary); font-size: 9px; }
.badge.demo { background: var(--app-demo-soft); color: var(--app-demo); }
.plugin-copy p { margin: 4px 0 3px; overflow: hidden; color: var(--app-text-secondary); font-size: 10.5px; text-overflow: ellipsis; white-space: nowrap; }
.plugin-copy small { color: var(--app-text-tertiary); font-size: 9px; }
.plugin-copy small.connected { color: var(--app-brand-deep); }
.switch { position: relative; width: 28px; height: 16px; flex: none; }
.switch input { position: absolute; opacity: 0; }
.switch span { position: absolute; inset: 0; border-radius: var(--app-radius-pill); background: var(--app-border-solid); transition: background var(--app-dur-fast) var(--app-ease); }
.switch span::after { content: ""; position: absolute; top: 2px; left: 2px; width: 12px; height: 12px; border-radius: 50%; background: #fff; box-shadow: 0 1px 2px rgba(0,0,0,.2); transition: transform var(--app-dur-fast) var(--app-ease); }
.switch input:checked + span { background: var(--app-brand); }
.switch input:checked + span::after { transform: translateX(12px); }
.install-button { min-height: 26px; flex: none; padding: 0 9px; border: 1px solid var(--app-brand); border-radius: var(--app-radius-lg); background: var(--app-brand-soft); color: var(--app-brand-deep); font-size: 10px; }
.install-button:hover:not(:disabled) { background: var(--app-brand); color: #fff; }
.install-button:disabled { opacity: .45; }
.installed-label { flex: none; color: var(--app-text-tertiary); font-size: 10px; white-space: nowrap; }
.required-label { flex: none; padding: 2px 7px; border-radius: var(--app-radius-pill); background: var(--app-brand-soft); color: var(--app-brand-deep); font-size: 9.5px; font-weight: 600; white-space: nowrap; }
.expand-button { display: grid; width: 24px; height: 24px; flex: none; place-items: center; border-radius: var(--app-radius-md); background: transparent; color: var(--app-text-tertiary); }
.expand-button:hover { background: var(--app-bg-selected); }
.expand-button svg { transition: transform var(--app-dur-fast) var(--app-ease); }
.expand-button svg.open { transform: rotate(180deg); }
.plugin-detail { padding: 2px 12px 14px 48px; }
.plugin-detail h3 { margin: 5px 0 8px; font-size: 11px; font-weight: 600; }
.plugin-detail form { display: grid; gap: 9px; }
.plugin-detail label { display: grid; gap: 4px; color: var(--app-text-secondary); font-size: 10px; }
.plugin-detail label em { margin-left: 2px; color: var(--app-error); font-style: normal; }
.plugin-detail input { height: 31px; padding: 0 9px; border: 1px solid var(--app-border); border-radius: var(--app-radius-lg); background: var(--app-bg-card); outline: none; font-size: 11px; }
.plugin-detail label small { color: var(--app-text-tertiary); line-height: 1.4; }
.form-actions, .plugin-health { display: flex; align-items: center; gap: 7px; margin-top: 9px; flex-wrap: wrap; }
.plugin-health span { display: inline-flex; align-items: center; gap: 4px; color: var(--app-brand-deep); font-size: 10px; }
.tool-names { display: flex; gap: 4px; margin-top: 10px; flex-wrap: wrap; }
.tool-names span { padding: 2px 6px; border: 1px solid var(--app-border-subtle); border-radius: var(--app-radius-md); color: var(--app-text-tertiary); font: 9px var(--app-font-mono); }
.custom-actions { display: flex; gap: 4px; margin-top: 11px; padding-top: 9px; border-top: 1px solid var(--app-border-subtle); flex-wrap: wrap; }
.custom-actions button { display: inline-flex; height: 28px; align-items: center; gap: 4px; padding: 0 8px; border-radius: var(--app-radius-lg); background: transparent; color: var(--app-text-secondary); font-size: 10px; }
.custom-actions button:hover { background: var(--app-bg-selected); color: var(--app-text-primary); }
.custom-actions .danger, .danger-button { color: var(--app-error); }
.delete-confirm { display: flex; align-items: center; justify-content: space-between; gap: 10px; margin-top: 8px; padding: 9px; border-radius: var(--app-radius-lg); background: color-mix(in srgb, var(--app-error) 7%, var(--app-bg-card)); }
.delete-confirm p { margin: 0; color: var(--app-text-secondary); font-size: 10px; line-height: 1.45; }
.delete-confirm > div { display: flex; flex: none; gap: 4px; }
.delete-confirm button { min-height: 27px; padding-inline: 8px; font-size: 10px; }
.danger-button { border: 1px solid color-mix(in srgb, var(--app-error) 40%, var(--app-border)); border-radius: var(--app-radius-lg); background: transparent; }
.create-plugin { display: flex; flex: none; align-items: center; gap: 9px; margin: 10px 14px 14px; padding: 10px; border: 1px dashed var(--app-border-solid); border-radius: var(--app-radius-xl); background: transparent; color: var(--app-text-tertiary); text-align: left; }
.create-plugin:hover { background: var(--app-bg-hover); color: var(--app-text-secondary); }
.create-plugin span { display: flex; flex-direction: column; }
.create-plugin strong { color: var(--app-text-secondary); font-size: 11px; font-weight: 500; }
.create-plugin small { font-size: 9px; }
.panel-enter-active, .panel-leave-active { transition: opacity var(--app-dur-base) var(--app-ease), transform var(--app-dur-base) var(--app-ease); }
.panel-enter-from, .panel-leave-to { opacity: 0; transform: translateX(-8px); }
@keyframes spin { to { transform: rotate(360deg); } }
@media (max-width: 860px) {
  .plugin-panel { inset: 8px; width: auto; max-width: none; border-radius: var(--app-radius-2xl); }
}
</style>
