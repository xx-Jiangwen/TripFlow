import { ApiError } from '../api/client'

export const PLUGIN_NAME_PATTERN = /^[a-z0-9](?:[a-z0-9.-]{0,62}[a-z0-9])?$/
const TOKEN_FIELD_PATTERN = /^[A-Za-z_][A-Za-z0-9_]*$/
const HEADER_PATTERN = /^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$/

export type MountTarget = 'main' | 'transport' | 'research'
export type AuthMode = 'none' | 'token'

export interface CustomPluginDraft {
  name: string
  displayNameZh: string
  displayNameEn: string
  descriptionZh: string
  descriptionEn: string
  mcpUrl: string
  authMode: AuthMode
  tokenField: string
  tokenHeader: string
  tokenPrefix: string
  skillDescription: string
  skillInstructions: string
  mount: MountTarget
  timeoutSeconds: number
}

export interface CustomPluginResponse {
  id: string
  name: string
  version: string
  display_name: { zh: string; en?: string }
  description: { zh: string; en?: string }
  mcp_url: string
  auth: {
    mode: AuthMode
    token_field?: string | null
    header?: string | null
    prefix?: string | null
  }
  skill: { description: string; instructions: string }
  mount: MountTarget
  timeout_s: number
  source: 'user'
}

export function emptyCustomPlugin(): CustomPluginDraft {
  return {
    name: '',
    displayNameZh: '',
    displayNameEn: '',
    descriptionZh: '',
    descriptionEn: '',
    mcpUrl: '',
    authMode: 'none',
    tokenField: 'API_KEY',
    tokenHeader: 'Authorization',
    tokenPrefix: '',
    skillDescription: '',
    skillInstructions: '',
    mount: 'main',
    timeoutSeconds: 30,
  }
}

function charCount(value: string): number {
  return Array.from(value).length
}

export function isAllowedMcpUrl(value: string): boolean {
  if (!value.trim() || /\s|#/.test(value)) return false
  try {
    const url = new URL(value)
    if (url.username || url.password) return false
    if (url.protocol === 'https:') return true
    if (url.protocol !== 'http:') return false
    return ['127.0.0.1', 'localhost', '::1', '[::1]'].includes(url.hostname)
  } catch {
    return false
  }
}

export function validateCustomPlugin(
  draft: CustomPluginDraft,
  options: { editing: boolean },
): Record<string, string> {
  const errors: Record<string, string> = {}
  if (!options.editing && !PLUGIN_NAME_PATTERN.test(draft.name)) {
    errors.name = '使用小写字母、数字、点或短横线，且以字母或数字开头和结尾'
  }
  if (!draft.displayNameZh.trim()) errors.displayNameZh = '请填写中文展示名'
  if (!draft.descriptionZh.trim()) errors.descriptionZh = '请填写中文简介'
  if (!isAllowedMcpUrl(draft.mcpUrl)) {
    errors.mcpUrl = '请使用 HTTPS；本机开发测试可使用 127.0.0.1 或 localhost 的 HTTP 地址'
  }
  if (draft.authMode === 'token') {
    if (!TOKEN_FIELD_PATTERN.test(draft.tokenField)) {
      errors.tokenField = '字段名需以字母或下划线开头，只能包含字母、数字和下划线'
    }
    if (!HEADER_PATTERN.test(draft.tokenHeader)) errors.tokenHeader = '请求头名称不合法'
    if (charCount(draft.tokenPrefix) > 100) errors.tokenPrefix = '前缀不能超过 100 个字符'
  }
  if (!draft.skillDescription.trim()) errors.skillDescription = '请说明何时使用该插件'
  if (charCount(draft.skillDescription) > 300) errors.skillDescription = '最多 300 个字符'
  if (!draft.skillInstructions.trim()) errors.skillInstructions = '请填写工具使用说明'
  if (charCount(draft.skillInstructions) > 4000) errors.skillInstructions = '最多 4000 个字符'
  if (!Number.isFinite(draft.timeoutSeconds) || draft.timeoutSeconds <= 0 || draft.timeoutSeconds > 120) {
    errors.timeoutSeconds = '超时需大于 0 且不超过 120 秒'
  }
  return errors
}

export function buildCustomPluginPayload(draft: CustomPluginDraft): Record<string, unknown> {
  return {
    name: draft.name.trim(),
    display_name: {
      zh: draft.displayNameZh.trim(),
      ...(draft.displayNameEn.trim() ? { en: draft.displayNameEn.trim() } : {}),
    },
    description: {
      zh: draft.descriptionZh.trim(),
      ...(draft.descriptionEn.trim() ? { en: draft.descriptionEn.trim() } : {}),
    },
    mcp_url: draft.mcpUrl.trim(),
    auth: draft.authMode === 'none'
      ? { mode: 'none' }
      : {
          mode: 'token',
          token_field: draft.tokenField.trim(),
          header: draft.tokenHeader.trim(),
          prefix: draft.tokenPrefix,
        },
    skill: {
      description: draft.skillDescription.trim(),
      instructions: draft.skillInstructions.trim(),
    },
    mount: draft.mount,
    timeout_s: draft.timeoutSeconds,
  }
}

export function authDescriptor(draft: Pick<CustomPluginDraft,
  'authMode' | 'tokenField' | 'tokenHeader' | 'tokenPrefix'>): [string, string, string, string] {
  return [draft.authMode, draft.tokenField, draft.tokenHeader, draft.tokenPrefix]
}

export function credentialChanges(
  before: CustomPluginDraft | null,
  after: CustomPluginDraft,
): boolean {
  if (!before) return false
  return authDescriptor(before).join('\u0000') !== authDescriptor(after).join('\u0000')
}

export function customPluginError(error: unknown): string {
  if (!(error instanceof ApiError)) {
    return error instanceof Error ? error.message : '操作失败，请稍后重试'
  }
  if (error.code === 'plugin_connection_failed') {
    if (/MCP 地址被拒绝|private|loopback|metadata|HTTPS|https/i.test(error.message)) {
      return `连接被安全策略拒绝：${error.message}`
    }
    if (error.message.startsWith('插件连接失败')) return error.message
    return `插件连接失败：${error.message}`
  }
  if (error.status === 409) return `操作冲突：${error.message}`
  if (error.status === 422) return `请检查表单：${error.message}`
  return error.message
}

export function responseToDraft(response: CustomPluginResponse): CustomPluginDraft {
  return {
    name: response.name,
    displayNameZh: response.display_name.zh,
    displayNameEn: response.display_name.en || '',
    descriptionZh: response.description.zh,
    descriptionEn: response.description.en || '',
    mcpUrl: response.mcp_url,
    authMode: response.auth.mode,
    tokenField: response.auth.token_field || 'API_KEY',
    tokenHeader: response.auth.header || 'Authorization',
    tokenPrefix: response.auth.prefix || '',
    skillDescription: response.skill.description,
    skillInstructions: response.skill.instructions,
    mount: response.mount,
    timeoutSeconds: response.timeout_s,
  }
}
