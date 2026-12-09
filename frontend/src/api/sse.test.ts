import { describe, expect, it } from 'vitest'
import { parseSSEData, SSEParser } from './sse'

describe('SSEParser', () => {
  it('handles event and data fields split across arbitrary chunks', () => {
    const parser = new SSEParser()
    const first = parser.push('event: text_del')
    const second = parser.push('ta\ndata: {"delta":"你')
    const third = parser.push('好"}\n\n')
    expect(first).toEqual([])
    expect(second).toEqual([])
    expect(third).toEqual([
      { event: 'text_delta', data: '{"delta":"你好"}' },
    ])
  })

  it('joins multi-line data with newlines', () => {
    const parser = new SSEParser()
    const messages = parser.push(': keepalive\nevent: error\ndata: first\ndata: second\r\n\r\n')
    expect(messages).toEqual([{ event: 'error', data: 'first\nsecond' }])
  })

  it('drops malformed JSON without poisoning the next frame', () => {
    const parser = new SSEParser()
    const messages = parser.push('event: bad\ndata: {oops}\n\nevent: done\ndata: {"reason":"completed"}\n\n')
    expect(parseSSEData(messages[0].data)).toBeNull()
    expect(parseSSEData(messages[1].data)).toEqual({ reason: 'completed' })
  })

  it('flushes a complete final frame without a trailing blank line', () => {
    const parser = new SSEParser()
    expect(parser.push('event: session\ndata: {"session_id":"s1"}')).toEqual([])
    expect(parser.finish()).toEqual([
      { event: 'session', data: '{"session_id":"s1"}' },
    ])
  })
})
