<script setup lang="ts">
import { computed, reactive, ref, watch } from 'vue'
import {
  ArrowLeft,
  Check,
  CircleAlert,
  LoaderCircle,
  PlugZap,
  ShieldCheck,
  X,
} from '@lucide/vue'
import { apiFetch, apiRequest, ApiError } from '../../api/client'
import {
  buildCustomPluginPayload,
  credentialChanges,
  customPluginError,
  emptyCustomPlugin,
  responseToDraft,
  validateCustomPlugin,
  type CustomPluginDraft,
  type CustomPluginResponse,
} from '../../plugins/customPlugin'
import { parseExportedCustomPlugin, readZipTextFiles } from '../../plugins/zip'

interface ToolResult {
  name: string
  description?: string
  input_schema?: Record<string, unknown>
}

const props = defineProps<{
  open: boolean
  editingId?: string | null
  connected?: boolean
}>()
const emit = defineEmits<{ close: []; changed: [] }>()

const form = reactive<CustomPluginDraft>(emptyCustomPlugin())
const original = ref<CustomPluginDraft | null>(null)
const stage = ref<'form' | 'connect' | 'test'>('form')
const loading = ref(false), saving = ref(false), testing = ref(false)
const error = ref(''), tokenValue = ref(''), savedId = ref('')
const toolNames = ref<string[]>([])
const tools = ref<ToolResult[]>([])
const attempted = ref(false)
const interacted = reactive<Record<string, boolean>>({})
const credentialDeleteAcknowledged = ref(false)
const connectedNow = ref(false)

const editing = computed(() => Boolean(props.editingId))
const errors = computed(() => validateCustomPlugin(form, { editing: editing.value }))
const authChanged = computed(() => credentialChanges(original.value, form))
const credentialLoss = computed(() => editing.value && authChanged.value)
const canSave = computed(() =>
  !saving.value &&
  !Object.keys(errors.value).length &&
  (!credentialLoss.value || credentialDeleteAcknowledged.value),
)
const prefixMode = computed({
  get: () => form.tokenPrefix === '' ? 'none' : form.tokenPrefix === 'Bearer ' ? 'bearer' : 'custom',
  set: (value: string) => {
    if (value === 'none') form.tokenPrefix = ''
    if (value === 'bearer') form.tokenPrefix = 'Bearer '
  },
})

function visibleError(field: string): string {
  return attempted.value || interacted[field] ? errors.value[field] || '' : ''
}

function touch(field: string) {
  interacted[field] = true
}

function reset() {
  Object.assign(form, emptyCustomPlugin())
  original.value = null
  stage.value = 'form'
  loading.value = false
  saving.value = false
  testing.value = false
  error.value = ''
  tokenValue.value = ''
  savedId.value = ''
  toolNames.value = []
  tools.value = []
  attempted.value = false
  credentialDeleteAcknowledged.value = false
  connectedNow.value = false
  for (const key of Object.keys(interacted)) delete interacted[key]
}

async function loadExisting(id: string) {
  loading.value = true
  error.value = ''
  try {
    const response = await apiFetch(`/api/plugins/custom/${encodeURIComponent(id)}/export`)
    if (!response.ok) {
      const body = await response.json().catch(() => ({}))
      throw new ApiError(response.status, body)
    }
    const files = await readZipTextFiles(await response.blob().then((blob) => blob.arrayBuffer()))
    const draft = parseExportedCustomPlugin(files)
    original.value = { ...draft }
    Object.assign(form, draft)
    savedId.value = id
    connectedNow.value = Boolean(props.connected)
  } catch (exc) {
    error.value = customPluginError(exc)
  } finally {
    loading.value = false
  }
}

async function save() {
  attempted.value = true
  if (!canSave.value) return
  saving.value = true
  error.value = ''
  const authWillChange = authChanged.value
  try {
    const payload = buildCustomPluginPayload(form)
    const path = editing.value
      ? `/api/plugins/custom/${encodeURIComponent(props.editingId || '')}`
      : '/api/plugins/custom'
    const result = await apiRequest<CustomPluginResponse>(path, {
      method: editing.value ? 'PUT' : 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    })
    savedId.value = result.id
    const next = responseToDraft(result)
    original.value = { ...next }
    Object.assign(form, next)
    emit('changed')
    if (next.authMode === 'token' && (!editing.value || authWillChange || !connectedNow.value)) {
      stage.value = 'connect'
    } else {
      stage.value = 'test'
    }
  } catch (exc) {
    error.value = customPluginError(exc)
  } finally {
    saving.value = false
  }
}

async function connect() {
  if (!tokenValue.value.trim()) {
    error.value = '请输入访问令牌'
    return
  }
  saving.value = true
  error.value = ''
  try {
    await apiRequest(`/api/plugins/${encodeURIComponent(savedId.value)}/auth`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ [form.tokenField]: tokenValue.value }),
    })
    tokenValue.value = ''
    connectedNow.value = true
    stage.value = 'test'
    emit('changed')
  } catch (exc) {
    error.value = customPluginError(exc)
  } finally {
    saving.value = false
  }
}

async function testConnection() {
  testing.value = true
  error.value = ''
  toolNames.value = []
  try {
    const result = await apiRequest<{ tools: ToolResult[] }>(
      `/api/plugins/custom/${encodeURIComponent(savedId.value)}/test`,
      { method: 'POST' },
    )
    tools.value = result.tools
    toolNames.value = result.tools.map((tool) => tool.name)
    emit('changed')
  } catch (exc) {
    error.value = customPluginError(exc)
  } finally {
    testing.value = false
  }
}

function finish() {
  emit('changed')
  emit('close')
}

watch(
  () => [props.open, props.editingId],
  ([open, id]) => {
    if (!open) return
    reset()
    if (id) loadExisting(String(id))
  },
)
</script>

<template>
  <Teleport to="body">
    <Transition name="modal">
      <div v-if="open" class="plugin-modal-layer" @mousedown.self="emit('close')">
        <section class="plugin-modal" role="dialog" aria-modal="true" aria-labelledby="custom-plugin-title">
          <header>
            <div>
              <span class="eyebrow">REMOTE MCP · {{ editing ? 'EDIT' : 'CREATE' }}</span>
              <h2 id="custom-plugin-title">{{ editing ? '编辑插件' : '创建插件' }}</h2>
              <p>只连接远程 MCP，不运行用户本地代码。</p>
            </div>
            <button type="button" class="icon-button" aria-label="关闭插件表单" @click="emit('close')"><X :size="16" /></button>
          </header>

          <div class="steps" aria-label="创建步骤">
            <span :class="{ active: stage === 'form', done: stage !== 'form' }"><i>1</i>配置</span>
            <span :class="{ active: stage === 'connect', done: stage === 'test' }"><i>2</i>连接</span>
            <span :class="{ active: stage === 'test' }"><i>3</i>测试</span>
          </div>

          <div v-if="error" class="form-error" role="alert"><CircleAlert :size="14" />{{ error }}</div>
          <div v-if="loading" class="modal-loading"><LoaderCircle :size="16" class="spin" />正在读取插件配置…</div>

          <form v-else-if="stage === 'form'" class="plugin-form" @submit.prevent="save">
            <section class="safety-note">
              <ShieldCheck :size="15" />
              <p><strong>安全边界</strong>仅支持远程 MCP；插件返回的数据是不可信内容；偏好与记忆不会发送给插件。</p>
            </section>

            <div class="field-grid">
              <label>
                <span>插件名称 <em>*</em></span>
                <input
                  v-model="form.name"
                  :disabled="editing"
                  placeholder="my-travel-tool"
                  autocomplete="off"
                  @blur="touch('name')"
                />
                <small v-if="visibleError('name')" class="field-error">{{ visibleError('name') }}</small>
                <small v-else>小写字母、数字、点或短横线；创建后不可修改</small>
              </label>
              <label>
                <span>MCP URL <em>*</em></span>
                <input
                  v-model="form.mcpUrl"
                  type="url"
                  placeholder="https://example.com/mcp"
                  @blur="touch('mcpUrl')"
                />
                <small v-if="visibleError('mcpUrl')" class="field-error">{{ visibleError('mcpUrl') }}</small>
                <small v-else>生产环境使用 HTTPS，地址会进行 SSRF 校验</small>
              </label>
              <label>
                <span>中文展示名 <em>*</em></span>
                <input v-model="form.displayNameZh" placeholder="我的远程旅行工具" @blur="touch('displayNameZh')" />
                <small v-if="visibleError('displayNameZh')" class="field-error">{{ visibleError('displayNameZh') }}</small>
              </label>
              <label>
                <span>English name</span>
                <input v-model="form.displayNameEn" placeholder="My remote travel tool" />
              </label>
              <label class="wide">
                <span>中文简介 <em>*</em></span>
                <input v-model="form.descriptionZh" placeholder="说明这个插件提供什么能力" @blur="touch('descriptionZh')" />
                <small v-if="visibleError('descriptionZh')" class="field-error">{{ visibleError('descriptionZh') }}</small>
              </label>
              <label class="wide">
                <span>English description</span>
                <input v-model="form.descriptionEn" placeholder="Optional English description" />
              </label>
            </div>

            <fieldset>
              <legend>认证方式</legend>
              <div class="segmented">
                <button type="button" :class="{ selected: form.authMode === 'none' }" @click="form.authMode = 'none'">无需认证</button>
                <button type="button" :class="{ selected: form.authMode === 'token' }" @click="form.authMode = 'token'">请求头 Token</button>
              </div>
              <div v-if="form.authMode === 'token'" class="field-grid token-grid">
                <label>
                  <span>Token 字段名 <em>*</em></span>
                  <input v-model="form.tokenField" placeholder="API_KEY" @blur="touch('tokenField')" />
                  <small v-if="visibleError('tokenField')" class="field-error">{{ visibleError('tokenField') }}</small>
                </label>
                <label>
                  <span>请求头名称 <em>*</em></span>
                  <input v-model="form.tokenHeader" placeholder="Authorization" @blur="touch('tokenHeader')" />
                  <small v-if="visibleError('tokenHeader')" class="field-error">{{ visibleError('tokenHeader') }}</small>
                </label>
                <label>
                  <span>请求头前缀</span>
                  <select v-model="prefixMode">
                    <option value="none">不添加</option>
                    <option value="bearer">Bearer </option>
                    <option value="custom">自定义</option>
                  </select>
                  <small>后端不会自动添加前缀</small>
                </label>
                <label v-if="prefixMode === 'custom'">
                  <span>自定义前缀</span>
                  <input v-model="form.tokenPrefix" placeholder="Token " @blur="touch('tokenPrefix')" />
                  <small v-if="visibleError('tokenPrefix')" class="field-error">{{ visibleError('tokenPrefix') }}</small>
                </label>
              </div>
            </fieldset>

            <fieldset>
              <legend>技能说明</legend>
              <label>
                <span>何时使用 <em>*</em><b>{{ [...form.skillDescription].length }}/300</b></span>
                <textarea v-model="form.skillDescription" rows="2" placeholder="用户询问自定义地点、营业时间等场景时使用" @blur="touch('skillDescription')" />
                <small v-if="visibleError('skillDescription')" class="field-error">{{ visibleError('skillDescription') }}</small>
              </label>
              <label>
                <span>使用说明 <em>*</em><b>{{ [...form.skillInstructions].length }}/4000</b></span>
                <textarea v-model="form.skillInstructions" rows="5" placeholder="说明何时调用工具，以及如何处理授权、错误和外部内容" @blur="touch('skillInstructions')" />
                <small v-if="visibleError('skillInstructions')" class="field-error">{{ visibleError('skillInstructions') }}</small>
              </label>
            </fieldset>

            <div class="field-grid">
              <label>
                <span>挂载 Agent</span>
                <select v-model="form.mount">
                  <option value="main">main · 主对话与综合规划</option>
                  <option value="transport">transport · 航班、酒店与交通查询</option>
                  <option value="research">research · 景点与旅行资料检索</option>
                </select>
                <small>只在你选定的 Agent 中提供这些工具</small>
              </label>
              <label>
                <span>超时秒数</span>
                <input v-model.number="form.timeoutSeconds" type="number" min="1" max="120" step="1" @blur="touch('timeoutSeconds')" />
                <small v-if="visibleError('timeoutSeconds')" class="field-error">{{ visibleError('timeoutSeconds') }}</small>
                <small v-else>最大 120 秒</small>
              </label>
            </div>

            <div v-if="credentialLoss" class="credential-warning">
              <CircleAlert :size="14" />
              <div><strong>认证配置已改变</strong><p>保存后会删除已存储的凭据，需要重新输入 Token。</p></div>
              <label><input v-model="credentialDeleteAcknowledged" type="checkbox" />我已了解</label>
            </div>

            <footer>
              <button type="button" class="quiet-button" @click="emit('close')">取消</button>
              <button type="submit" class="primary-button" :disabled="!canSave">
                <LoaderCircle v-if="saving" :size="14" class="spin" />{{ saving ? '保存中…' : editing ? '保存修改' : '创建并继续' }}
              </button>
            </footer>
          </form>

          <section v-else-if="stage === 'connect'" class="stage-panel">
            <div class="stage-icon"><PlugZap :size="20" /></div>
            <h3>连接 {{ form.displayNameZh }}</h3>
            <p>Token 会加密保存，之后不会再显示。请求头为 <code>{{ form.tokenHeader }}</code>，前缀为 <code>{{ form.tokenPrefix || '无' }}</code>。</p>
            <form @submit.prevent="connect">
              <label>
                <span>{{ form.tokenField }}</span>
                <input v-model="tokenValue" type="password" autocomplete="new-password" placeholder="输入访问令牌" />
              </label>
              <div class="stage-actions">
                <button v-if="!editing" type="button" class="quiet-button" @click="stage = 'form'"><ArrowLeft :size="14" />返回配置</button>
                <button type="submit" class="primary-button" :disabled="saving || !tokenValue.trim()">
                  <LoaderCircle v-if="saving" :size="14" class="spin" />{{ saving ? '连接中…' : '保存并连接' }}
                </button>
              </div>
            </form>
          </section>

          <section v-else class="stage-panel">
            <div class="stage-icon" :class="{ success: toolNames.length }">
              <Check v-if="toolNames.length" :size="20" /><PlugZap v-else :size="20" />
            </div>
            <h3>{{ toolNames.length ? '连接正常' : '测试连接' }}</h3>
            <p>建立 MCP 会话并读取工具清单。测试成功后会保存工具契约。</p>
            <button v-if="!toolNames.length" type="button" class="primary-button" :disabled="testing" @click="testConnection">
              <LoaderCircle v-if="testing" :size="14" class="spin" />{{ testing ? '正在连接…' : '测试连接' }}
            </button>
            <div v-else class="tool-result">
              <span v-for="tool in tools" :key="tool.name">
                <strong>{{ tool.name }}</strong>
                <small>{{ tool.description || '远程 MCP 工具' }}</small>
              </span>
            </div>
            <div class="stage-actions">
              <button type="button" class="quiet-button" @click="emit('close')">稍后再测</button>
              <button type="button" class="primary-button" @click="finish">完成</button>
            </div>
          </section>
        </section>
      </div>
    </Transition>
  </Teleport>
</template>

<style scoped>
.plugin-modal-layer { position: fixed; z-index: 160; inset: 0; display: grid; place-items: center; padding: 24px; background: rgba(0, 0, 0, .38); backdrop-filter: blur(4px); }
.plugin-modal { display: flex; width: min(680px, calc(100vw - 32px)); max-height: min(820px, calc(100dvh - 32px)); flex-direction: column; overflow: hidden; border: 1px solid var(--app-border); border-radius: var(--app-radius-2xl); background: var(--app-bg-content); box-shadow: var(--app-shadow-lg); }
header { display: flex; align-items: flex-start; justify-content: space-between; gap: 16px; padding: 17px 18px 12px; border-bottom: 1px solid var(--app-border-subtle); }
.eyebrow { color: var(--app-brand-deep); font-size: 9px; font-weight: 600; letter-spacing: .13em; }
h2 { margin: 7px 0 3px; font-size: 18px; font-weight: 600; }
header p { margin: 0; color: var(--app-text-tertiary); font-size: 11px; }
.steps { display: flex; gap: 0; padding: 10px 18px; border-bottom: 1px solid var(--app-border-subtle); color: var(--app-text-tertiary); font-size: 10px; }
.steps span { display: flex; flex: 1; align-items: center; gap: 6px; }
.steps span:not(:last-child)::after { content: ""; height: 1px; flex: 1; margin: 0 10px; background: var(--app-border); }
.steps i { display: grid; width: 18px; height: 18px; place-items: center; border: 1px solid var(--app-border); border-radius: 50%; font-size: 9px; font-style: normal; }
.steps .active { color: var(--app-text-primary); }
.steps .active i, .steps .done i { border-color: var(--app-brand); background: var(--app-brand-soft); color: var(--app-brand-deep); }
.form-error { display: flex; align-items: flex-start; gap: 6px; margin: 10px 16px 0; padding: 8px 10px; border-radius: var(--app-radius-lg); background: color-mix(in srgb, var(--app-error) 8%, var(--app-bg-card)); color: var(--app-error); font-size: 11px; line-height: 1.5; }
.modal-loading { display: flex; min-height: 240px; align-items: center; justify-content: center; gap: 8px; color: var(--app-text-tertiary); font-size: 11px; }
.plugin-form, .stage-panel { min-height: 0; padding: 14px 18px 18px; overflow-y: auto; }
.safety-note { display: flex; align-items: flex-start; gap: 8px; margin-bottom: 14px; padding: 9px 10px; border-radius: var(--app-radius-lg); background: var(--app-bg-hover); color: var(--app-text-secondary); }
.safety-note svg { flex: none; color: var(--app-brand-deep); }
.safety-note p { margin: 0; font-size: 10.5px; line-height: 1.55; }
.safety-note strong { display: block; color: var(--app-text-primary); font-weight: 600; }
.field-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 11px 12px; }
.field-grid .wide { grid-column: 1 / -1; }
label { display: grid; gap: 4px; color: var(--app-text-secondary); font-size: 10.5px; }
label > span { display: flex; align-items: center; gap: 4px; font-weight: 500; }
label em { color: var(--app-error); font-style: normal; }
label b { margin-left: auto; color: var(--app-text-tertiary); font-size: 9px; font-weight: 400; }
input, select, textarea { width: 100%; border: 1px solid var(--app-border); border-radius: var(--app-radius-lg); background: var(--app-bg-content); color: var(--app-text-primary); outline: 0; font-size: 11.5px; }
input, select { height: 33px; padding: 0 9px; }
textarea { padding: 8px 9px; resize: vertical; line-height: 1.55; }
input:focus, select:focus, textarea:focus { border-color: var(--app-border-solid); box-shadow: var(--app-focus-ring); }
input:disabled { color: var(--app-text-tertiary); background: var(--app-bg-hover); }
label small { color: var(--app-text-tertiary); font-size: 9px; line-height: 1.4; }
label small.field-error { color: var(--app-error); }
fieldset { margin: 14px 0 0; padding: 12px; border: 1px solid var(--app-border-subtle); border-radius: var(--app-radius-xl); }
legend { padding: 0 5px; color: var(--app-text-primary); font-size: 11px; font-weight: 600; }
.segmented { display: inline-flex; gap: 2px; margin-bottom: 11px; padding: 2px; border-radius: var(--app-radius-lg); background: var(--app-bg-hover); }
.segmented button { height: 27px; padding: 0 10px; border-radius: var(--app-radius-md); background: transparent; color: var(--app-text-tertiary); font-size: 10px; }
.segmented button.selected { background: var(--app-bg-card); color: var(--app-text-primary); box-shadow: var(--app-shadow-sm); }
.token-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
fieldset > label + label { margin-top: 10px; }
.credential-warning { display: grid; grid-template-columns: auto 1fr auto; gap: 8px; margin-top: 14px; padding: 10px; border: 1px solid color-mix(in srgb, var(--app-warning) 32%, var(--app-border)); border-radius: var(--app-radius-lg); background: color-mix(in srgb, var(--app-warning) 7%, var(--app-bg-card)); color: var(--app-warning); }
.credential-warning strong { font-size: 10.5px; }
.credential-warning p { margin: 2px 0 0; color: var(--app-text-secondary); font-size: 10px; }
.credential-warning label { display: flex; flex-direction: row; align-items: center; gap: 5px; color: var(--app-text-secondary); }
.credential-warning input { width: 13px; height: 13px; }
footer, .stage-actions { display: flex; justify-content: flex-end; gap: 8px; margin-top: 16px; }
footer button, .stage-actions button { display: inline-flex; align-items: center; gap: 5px; }
.stage-panel { display: flex; min-height: 330px; flex-direction: column; align-items: center; padding-top: 42px; text-align: center; }
.stage-icon { display: grid; width: 42px; height: 42px; place-items: center; border-radius: 50%; background: var(--app-bg-hover); color: var(--app-text-secondary); }
.stage-icon.success { background: var(--app-brand-soft); color: var(--app-brand-deep); }
.stage-panel h3 { margin: 14px 0 5px; font-size: 15px; font-weight: 600; }
.stage-panel > p { max-width: 420px; margin: 0 0 18px; color: var(--app-text-tertiary); font-size: 11px; line-height: 1.65; }
.stage-panel form { width: min(360px, 100%); text-align: left; }
.stage-panel form label { margin-bottom: 12px; }
.stage-actions { width: min(420px, 100%); margin-top: auto; padding-top: 16px; }
.tool-result { display: grid; width: min(420px, 100%); gap: 5px; }
.tool-result span { display: flex; flex-direction: column; gap: 2px; padding: 8px 10px; border: 1px solid var(--app-border-subtle); border-radius: var(--app-radius-lg); text-align: left; }
.tool-result strong { font: 11px var(--app-font-mono); }
.tool-result small { color: var(--app-text-tertiary); font-size: 10px; }
.spin { animation: spin .9s linear infinite; }
code { font: 10px var(--app-font-mono); }
.modal-enter-active, .modal-leave-active { transition: opacity var(--app-dur-base) var(--app-ease); }
.modal-enter-active .plugin-modal, .modal-leave-active .plugin-modal { transition: transform var(--app-dur-base) var(--app-ease); }
.modal-enter-from, .modal-leave-to { opacity: 0; }
.modal-enter-from .plugin-modal, .modal-leave-to .plugin-modal { transform: translateY(6px) scale(.99); }
@keyframes spin { to { transform: rotate(360deg); } }
@media (max-width: 620px) {
  .plugin-modal-layer { align-items: end; padding: 0; }
  .plugin-modal { width: 100%; max-height: 94dvh; border-radius: var(--app-radius-2xl) var(--app-radius-2xl) 0 0; }
  .field-grid, .token-grid { grid-template-columns: 1fr; }
  .field-grid .wide { grid-column: auto; }
  .credential-warning { grid-template-columns: auto 1fr; }
  .credential-warning label { grid-column: 2; }
}
</style>
