// @vitest-environment happy-dom

import { createApp } from 'vue'
import { afterEach, describe, expect, it } from 'vitest'
import QuestionDock from './chat/QuestionDock.vue'
import type { ChatItem } from '../types/chat'
import decisionDockSource from './chat/DecisionDock.vue?raw'

type NeedInput = Extract<ChatItem, { kind: 'need_input' }>
const mounted: Array<ReturnType<typeof createApp>> = []

function question(): NeedInput {
  return {
    id: 'dock-question',
    kind: 'need_input',
    question: '这次更想怎么玩？',
    options: ['经典景点｜第一次去，标志性景点都想看'],
    field: 'route_preferences',
    inputType: 'text',
  }
}

function mount() {
  const target = document.createElement('div')
  document.body.appendChild(target)
  const app = createApp(QuestionDock as never, { question: question() })
  app.mount(target)
  mounted.push(app)
  return target
}

afterEach(() => {
  while (mounted.length) mounted.pop()!.unmount()
  document.body.innerHTML = ''
})

describe('QuestionDock', () => {
  it('renders the decision card and the persistent AI disclaimer', () => {
    const root = mount()

    expect(root.querySelector('.decision-dock.question-dock > .docked-question-card')).toBeTruthy()
    expect(root.querySelector('.decision-submit')).toBeTruthy()
    expect(root.querySelector('.decision-disclaimer')?.textContent).toBe(
      '内容由 AI 生成，请核实重要信息',
    )
    expect(decisionDockSource).toContain('--card-max-h: 60cqh')
    expect(decisionDockSource).toContain(
      'width: min(var(--app-content-max), calc(100% - 48px))',
    )
  })
})
