export interface SSEMessage {
  event: string
  data: string
}

/**
 * Incremental SSE parser. It deliberately separates framing from JSON
 * parsing: malformed JSON is dropped by the caller without poisoning the
 * following valid frame.
 */
export class SSEParser {
  private buffer = ''
  private eventName = ''
  private dataLines: string[] = []

  push(chunk: string): SSEMessage[] {
    this.buffer += chunk
    const messages: SSEMessage[] = []
    let newline = this.buffer.indexOf('\n')
    while (newline !== -1) {
      let line = this.buffer.slice(0, newline)
      this.buffer = this.buffer.slice(newline + 1)
      if (line.endsWith('\r')) line = line.slice(0, -1)
      this.consumeLine(line, messages)
      newline = this.buffer.indexOf('\n')
    }
    return messages
  }

  finish(): SSEMessage[] {
    const messages: SSEMessage[] = []
    if (this.buffer) {
      const line = this.buffer.endsWith('\r') ? this.buffer.slice(0, -1) : this.buffer
      this.buffer = ''
      this.consumeLine(line, messages)
    }
    this.dispatch(messages)
    return messages
  }

  reset(): void {
    this.buffer = ''
    this.eventName = ''
    this.dataLines = []
  }

  private consumeLine(line: string, messages: SSEMessage[]) {
    if (!line) {
      this.dispatch(messages)
      return
    }
    if (line.startsWith(':')) return
    const colon = line.indexOf(':')
    const field = colon === -1 ? line : line.slice(0, colon)
    let value = colon === -1 ? '' : line.slice(colon + 1)
    if (value.startsWith(' ')) value = value.slice(1)
    if (field === 'event') this.eventName = value
    else if (field === 'data') this.dataLines.push(value)
  }

  private dispatch(messages: SSEMessage[]) {
    if (!this.dataLines.length) {
      this.eventName = ''
      return
    }
    messages.push({
      event: this.eventName || 'message',
      data: this.dataLines.join('\n'),
    })
    this.eventName = ''
    this.dataLines = []
  }
}

export function parseSSEData(data: string): unknown | null {
  try {
    return JSON.parse(data)
  } catch {
    return null
  }
}

export async function readSSE(
  body: ReadableStream<Uint8Array>,
  onMessage: (message: SSEMessage) => void,
): Promise<void> {
  const reader = body.getReader()
  const decoder = new TextDecoder()
  const parser = new SSEParser()
  while (true) {
    const { done, value } = await reader.read()
    if (done) break
    for (const message of parser.push(decoder.decode(value, { stream: true }))) onMessage(message)
  }
  for (const message of parser.push(decoder.decode())) onMessage(message)
  for (const message of parser.finish()) onMessage(message)
}
