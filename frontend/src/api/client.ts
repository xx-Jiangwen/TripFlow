export interface ApiErrorBody {
  code?: string
  message?: string
  details?: Record<string, unknown>
}

export class ApiError extends Error {
  status: number
  code: string
  details: Record<string, unknown>

  constructor(status: number, body: unknown = {}) {
    const parsed = (body || {}) as { error?: ApiErrorBody; detail?: unknown }
    const error = parsed.error
    super(error?.message || `请求失败（HTTP ${status}）`)
    this.name = 'ApiError'
    this.status = status
    this.code = error?.code || 'http_error'
    this.details = error?.details || {}
  }
}

function mergeHeaders(init: RequestInit): Headers {
  const headers = new Headers(init.headers)
  headers.set('X-Requested-With', 'XMLHttpRequest')
  return headers
}

export async function apiFetch(path: string, init: RequestInit = {}): Promise<Response> {
  const response = await fetch(path, {
    ...init,
    credentials: 'include',
    headers: mergeHeaders(init),
  })
  if (response.status === 401) {
    window.dispatchEvent(new CustomEvent('tripflow:unauthorized'))
  }
  return response
}

export async function apiRequest<T>(path: string, init: RequestInit = {}): Promise<T> {
  const response = await apiFetch(path, init)
  if (!response.ok) {
    const body = await response.json().catch(() => ({}))
    throw new ApiError(response.status, body)
  }
  if (response.status === 204) return undefined as T
  return response.json() as Promise<T>
}

export async function apiBlob(path: string, init: RequestInit = {}): Promise<Blob> {
  const response = await apiFetch(path, init)
  if (!response.ok) {
    const body = await response.json().catch(() => ({}))
    throw new ApiError(response.status, body)
  }
  return response.blob()
}

export async function apiDownload(
  path: string,
  fallbackName: string,
  init: RequestInit = {},
): Promise<{ blob: Blob; filename: string }> {
  const response = await apiFetch(path, init)
  if (!response.ok) {
    const body = await response.json().catch(() => ({}))
    throw new ApiError(response.status, body)
  }
  const disposition = response.headers.get('Content-Disposition') || ''
  const filename = /filename="?([^";]+)"?/i.exec(disposition)?.[1] || fallbackName
  return { blob: await response.blob(), filename }
}

export function jsonBody(value: unknown): RequestInit {
  return {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(value),
  }
}
