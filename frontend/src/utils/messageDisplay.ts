import type { ChatItem, ToolStep } from '../types/chat'

export type StandaloneChatItem = Exclude<ChatItem, { kind: 'assistant' | 'tool' }>

export interface AssistantDisplayBlock {
  kind: 'assistant'
  id: string
  text: string
  tools: ToolStep[]
  createdAt?: string
  retryText?: string
  retryTurnIndex?: number
}

export type MessageDisplayItem =
  | AssistantDisplayBlock
  | { kind: 'item'; item: StandaloneChatItem }

/**
 * Group each contiguous assistant/tool segment into one assistant block.
 * Tools are rendered before the answer text, and standalone feed items keep
 * their original positions.
 */
export function buildMessageDisplayItems(feed: ChatItem[]): MessageDisplayItem[] {
  const out: MessageDisplayItem[] = []
  let latestUser = ''
  let latestUserTurnIndex: number | undefined
  let index = 0

  while (index < feed.length) {
    const item = feed[index]
    if (item.kind === 'user') {
      latestUser = item.text
      latestUserTurnIndex = item.turnIndex
      out.push({ kind: 'item', item })
      index += 1
      continue
    }
    if (item.kind === 'assistant' || item.kind === 'tool') {
      const id = `assistant-${item.id}`
      const texts: string[] = []
      const tools: ToolStep[] = []
      let createdAt: string | undefined
      while (index < feed.length) {
        const current = feed[index]
        if (current.kind === 'assistant') {
          if (current.text.trim()) texts.push(current.text)
          createdAt ||= current.createdAt
        } else if (current.kind === 'tool') {
          tools.push(current.step)
        } else {
          break
        }
        index += 1
      }
      const text = texts.join('\n\n')
      out.push({
        kind: 'assistant',
        id,
        text,
        tools,
        createdAt,
        retryText: text && latestUser ? latestUser : undefined,
        retryTurnIndex: text && latestUser ? latestUserTurnIndex : undefined,
      })
      continue
    }
    out.push({ kind: 'item', item })
    index += 1
  }

  return out
}
