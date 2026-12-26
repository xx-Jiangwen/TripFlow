// @vitest-environment happy-dom

import { createApp } from 'vue'
import { afterEach, describe, expect, it, vi } from 'vitest'
import PluginPanel from './panels/PluginPanel.vue'

const mounted: Array<ReturnType<typeof createApp>> = []

function mount(component: unknown, props: Record<string, unknown>) {
  const target = document.createElement('div')
  document.body.appendChild(target)
  const app = createApp(component as never, props)
  app.mount(target)
  mounted.push(app)
  return target
}

async function flush() {
  for (let index = 0; index < 6; index += 1) await Promise.resolve()
  await new Promise((resolve) => setTimeout(resolve, 0))
  for (let index = 0; index < 4; index += 1) await Promise.resolve()
}

function response(body: unknown, status = 200): Promise<Response> {
  return Promise.resolve({
    ok: status >= 200 && status < 300,
    status,
    json: async () => body,
  } as Response)
}

function plugin(
  id: string,
  name: string,
  source: 'builtin' | 'user',
  installed: boolean,
  enabled: boolean,
  overrides: Record<string, unknown> = {},
) {
  return {
    id,
    name,
    description: `${name} 描述`,
    source,
    builtin: source === 'builtin',
    enabled,
    installed,
    connected: true,
    requires_auth: false,
    token_schema: null,
    tools: [{ name: `${id}__tool`, description: '工具' }],
    ...overrides,
  }
}

function card(root: HTMLElement, name: string): HTMLElement | undefined {
  return Array.from(root.querySelectorAll<HTMLElement>('.plugin-card'))
    .find((element) => element.querySelector('strong')?.textContent === name)
}

function button(root: HTMLElement, label: string): HTMLButtonElement | undefined {
  return Array.from(root.querySelectorAll<HTMLButtonElement>('button'))
    .find((element) => element.textContent?.trim() === label)
}

afterEach(() => {
  while (mounted.length) mounted.pop()!.unmount()
  document.body.innerHTML = ''
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

describe('plugin market tabs', () => {
  it('shows the core travel workspace as required without offering a disable switch', async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL, _init?: RequestInit) => {
      if (String(input) === '/api/plugins') {
        return response({
          plugins: [plugin(
            'trip-workspace',
            '旅行工作区',
            'builtin',
            true,
            false,
            { required: true },
          )],
        })
      }
      throw new Error(`unexpected request ${String(input)}`)
    })
    vi.stubGlobal('fetch', fetchMock)

    const root = mount(PluginPanel, { open: true, focusPlugin: null })
    await flush()
    button(root, '我的')!.click()
    await flush()

    const workspace = card(root, '旅行工作区')!
    expect(workspace.textContent).toContain('必需 · 已启用')
    expect(workspace.querySelector('.switch')).toBeNull()
    expect(workspace.querySelector('input[type="checkbox"]')).toBeNull()
    expect(fetchMock.mock.calls.some(([, init]) => init?.method === 'PUT')).toBe(false)
  })

  it('shows all builtins in market, installs explicitly, and filters 我的 by installed state', async () => {
    const plugins = [
      plugin('tianyi-travel', '天翼出行', 'builtin', false, true),
      plugin('ctrip-wendao', '携程问道', 'builtin', true, false),
      plugin('my-remote', '我的远程', 'user', true, true),
    ]
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      if (url === '/api/plugins' && (!init?.method || init.method === 'GET')) {
        return response({ plugins: plugins.map((item) => ({ ...item })) })
      }
      if (url === '/api/plugins/tianyi-travel/enabled' && init?.method === 'PUT') {
        const body = JSON.parse(String(init.body))
        const item = plugins.find((entry) => entry.id === 'tianyi-travel')!
        item.enabled = Boolean(body.enabled)
        item.installed = true
        return response({ enabled: item.enabled })
      }
      if (url === '/api/plugins/ctrip-wendao/enabled' && init?.method === 'PUT') {
        const body = JSON.parse(String(init.body))
        const item = plugins.find((entry) => entry.id === 'ctrip-wendao')!
        item.enabled = Boolean(body.enabled)
        return response({ enabled: item.enabled })
      }
      if (url === '/api/plugins/my-remote/enabled' && init?.method === 'PUT') {
        const body = JSON.parse(String(init.body))
        const item = plugins.find((entry) => entry.id === 'my-remote')!
        item.enabled = Boolean(body.enabled)
        return response({ enabled: item.enabled })
      }
      throw new Error(`unexpected request ${init?.method || 'GET'} ${url}`)
    })
    vi.stubGlobal('fetch', fetchMock)

    const root = mount(PluginPanel, { open: true, focusPlugin: null })
    await flush()

    expect(card(root, '天翼出行')).toBeTruthy()
    expect(card(root, '携程问道')).toBeTruthy()
    expect(card(root, '我的远程')).toBeUndefined()
    expect(button(card(root, '天翼出行')!, '安装')).toBeTruthy()
    expect(card(root, '携程问道')?.textContent).toContain('已安装')

    button(card(root, '天翼出行')!, '安装')!.click()
    await flush()
    const installCall = fetchMock.mock.calls.find(([url]) => String(url) === '/api/plugins/tianyi-travel/enabled')
    expect(installCall?.[1]?.method).toBe('PUT')
    expect(JSON.parse(String(installCall?.[1]?.body))).toEqual({ enabled: true })
    expect(card(root, '天翼出行')?.textContent).toContain('已安装')

    button(root, '我的')!.click()
    await flush()
    expect(card(root, '天翼出行')).toBeTruthy()
    expect(card(root, '携程问道')).toBeTruthy()
    expect(card(root, '我的远程')).toBeTruthy()
    expect(card(root, '天翼出行')?.querySelector('.switch')).toBeTruthy()

    const ctripSwitch = card(root, '携程问道')!.querySelector<HTMLInputElement>('input[type="checkbox"]')!
    ctripSwitch.checked = true
    ctripSwitch.dispatchEvent(new Event('change'))
    await flush()
    const toggleCall = fetchMock.mock.calls.find(([url]) => String(url) === '/api/plugins/ctrip-wendao/enabled')
    expect(toggleCall?.[1]?.method).toBe('PUT')
    expect(JSON.parse(String(toggleCall?.[1]?.body))).toEqual({ enabled: true })

    button(root, '公共市场')!.click()
    await flush()
    expect(card(root, '天翼出行')).toBeTruthy()
    expect(card(root, '携程问道')).toBeTruthy()
    expect(card(root, '我的远程')).toBeUndefined()
  })

  it('sends non-empty candidate credentials when testing and clears the result on input', async () => {
    const calls: Array<{ url: string; init?: RequestInit }> = []
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      calls.push({ url, init })
      if (url === '/api/plugins') {
        return response({ plugins: [plugin(
          'tianyi-travel', '天翼出行', 'builtin', true, true,
          {
            connected: true,
            requires_auth: true,
            token_schema: {
              API_KEY: { key: 'API_KEY', label: 'API Key', type: 'password', required: true },
            },
          },
        )] })
      }
      if (url === '/api/plugins/tianyi-travel/test') {
        return response({ error: {
          code: 'plugin_connection_failed',
          message: '插件连接失败：API Key 无效或未授权',
        } }, 502)
      }
      throw new Error(`unexpected request ${init?.method || 'GET'} ${url}`)
    })
    vi.stubGlobal('fetch', fetchMock)

    const root = mount(PluginPanel, { open: true, focusPlugin: 'tianyi-travel' })
    await flush()
    const input = root.querySelector<HTMLInputElement>('.plugin-detail input')!
    input.value = '123'
    input.dispatchEvent(new Event('input'))
    button(root, '测试连接')!.click()
    await flush()

    const tests = calls.filter((call) => call.url === '/api/plugins/tianyi-travel/test')
    expect(tests).toHaveLength(1)
    expect(tests[0].init?.method).toBe('POST')
    expect(JSON.parse(String(tests[0].init?.body))).toEqual({ credentials: { API_KEY: '123' } })
    expect(calls.some((call) => call.url.endsWith('/auth'))).toBe(false)
    expect(root.querySelector('.plugin-health')?.textContent).toContain(
      '插件连接失败：API Key 无效或未授权',
    )

    input.value = '456'
    input.dispatchEvent(new Event('input'))
    await flush()
    expect(root.querySelector('.plugin-health')?.textContent).not.toContain('插件连接失败')
  })

  it('does not save or disconnect when updating credentials fails', async () => {
    const calls: Array<{ url: string; init?: RequestInit }> = []
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      calls.push({ url, init })
      if (url === '/api/plugins') {
        return response({ plugins: [plugin(
          'tianyi-travel', '天翼出行', 'builtin', true, true,
          {
            connected: true,
            requires_auth: true,
            token_schema: {
              API_KEY: { key: 'API_KEY', label: 'API Key', type: 'password', required: true },
            },
          },
        )] })
      }
      if (url === '/api/plugins/tianyi-travel/test') {
        return response({ error: {
          code: 'plugin_connection_failed',
          message: '插件连接失败：API Key 无效或未授权',
        } }, 502)
      }
      throw new Error(`unexpected request ${init?.method || 'GET'} ${url}`)
    })
    vi.stubGlobal('fetch', fetchMock)

    const root = mount(PluginPanel, { open: true, focusPlugin: 'tianyi-travel' })
    await flush()
    const input = root.querySelector<HTMLInputElement>('.plugin-detail input')!
    input.value = '123'
    input.dispatchEvent(new Event('input'))
    button(root, '更新连接')!.click()
    await flush()

    expect(calls.some((call) => call.url === '/api/plugins/tianyi-travel/auth')).toBe(false)
    expect(card(root, '天翼出行')?.textContent).toContain('已连接')
    expect(card(root, '天翼出行')?.textContent).not.toContain('未连接')
    expect(root.querySelector('.plugin-health')?.textContent).toContain(
      '插件连接失败：API Key 无效或未授权',
    )
  })

  it('tests first, then saves successful credentials and clears the old result on input', async () => {
    const events: string[] = []
    const testBodies: unknown[] = []
    const authBodies: unknown[] = []
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      if (url === '/api/plugins') {
        return response({ plugins: [plugin(
          'tianyi-travel', '天翼出行', 'builtin', true, true,
          {
            connected: true,
            requires_auth: true,
            token_schema: {
              API_KEY: { key: 'API_KEY', label: 'API Key', type: 'password', required: true },
            },
          },
        )] })
      }
      if (url === '/api/plugins/tianyi-travel/test') {
        events.push('test')
        testBodies.push(init?.body ? JSON.parse(String(init.body)) : null)
        return response({ id: 'tianyi-travel', ok: true, tools: [{ name: 'check_hotel' }] })
      }
      if (url === '/api/plugins/tianyi-travel/auth' && init?.method === 'PUT') {
        events.push('save')
        authBodies.push(JSON.parse(String(init.body)))
        return response({ id: 'tianyi-travel', connected: true })
      }
      throw new Error(`unexpected request ${init?.method || 'GET'} ${url}`)
    })
    vi.stubGlobal('fetch', fetchMock)

    const root = mount(PluginPanel, { open: true, focusPlugin: 'tianyi-travel' })
    await flush()
    button(root, '测试连接')!.click()
    await flush()
    expect(testBodies).toEqual([null])
    expect(root.querySelector('.plugin-health')?.textContent).toContain(
      '连接正常（使用已保存凭据） · check_hotel',
    )

    const input = root.querySelector<HTMLInputElement>('.plugin-detail input')!
    input.value = 'new-valid-key'
    input.dispatchEvent(new Event('input'))
    await flush()
    expect(root.querySelector('.plugin-health')?.textContent).not.toContain('连接正常')

    button(root, '更新连接')!.click()
    await flush()
    expect(events).toEqual(['test', 'test', 'save'])
    expect(testBodies[1]).toEqual({ credentials: { API_KEY: 'new-valid-key' } })
    expect(authBodies).toEqual([{ API_KEY: 'new-valid-key' }])
    expect(root.querySelector('.plugin-health')?.textContent).toContain(
      '连接正常（使用新凭据） · check_hotel',
    )
    expect(input.value).toBe('')

    const requestCount = fetchMock.mock.calls.length
    button(root, '更新连接')!.click()
    await flush()
    expect(fetchMock.mock.calls).toHaveLength(requestCount)
    expect(root.querySelector('.plugin-health')?.textContent).toContain('请先填写要更新的授权字段')
    expect(card(root, '天翼出行')?.textContent).toContain('已连接')
  })
})
