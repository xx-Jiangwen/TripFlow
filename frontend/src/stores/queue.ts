export interface QueuedMessage {
  id: string
  text: string
  attempts: number
}

let sequence = 0

export function queuedMessageId(): string {
  sequence += 1
  return `queued-${Date.now()}-${sequence}`
}

export function addToQueue(
  queue: QueuedMessage[],
  text: string,
  id = queuedMessageId(),
): QueuedMessage[] {
  const value = text.trim()
  if (!value) return queue
  return [...queue, { id, text: value, attempts: 0 }]
}

export function editQueueItem(
  queue: QueuedMessage[],
  id: string,
  text: string,
): QueuedMessage[] {
  const value = text.trim()
  if (!value) return removeFromQueue(queue, id)
  return queue.map((item) => (item.id === id ? { ...item, text: value } : item))
}

export function removeFromQueue(queue: QueuedMessage[], id: string): QueuedMessage[] {
  return queue.filter((item) => item.id !== id)
}

export function takeFirst(
  queue: QueuedMessage[],
): { item: QueuedMessage | null; queue: QueuedMessage[] } {
  if (!queue.length) return { item: null, queue }
  return { item: queue[0], queue: queue.slice(1) }
}

export function putFirst(queue: QueuedMessage[], item: QueuedMessage): QueuedMessage[] {
  return [item, ...queue.filter((queued) => queued.id !== item.id)]
}

export function conflictRetryDelay(attempts: number): number {
  return Math.min(2_000, 100 * 2 ** Math.max(0, attempts))
}
