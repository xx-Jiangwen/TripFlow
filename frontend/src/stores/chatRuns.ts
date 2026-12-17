import { ApiError } from '../api/client'
import type { ChatState, PausedTask } from '../types/chat'
import type { QueuedMessage } from './queue'

export type RunResult =
  | 'done'
  | 'error'
  | 'stopped'
  | 'interrupted'
  | 'conflict'
  | 'task_already_suspended'
  | 'task_conflict'
  | 'turn_in_progress'

export type RunKind = 'turn' | 'resume' | 'pause-insert'
export type AbortReason = 'stop' | 'interrupt' | 'dispose'

export interface RunEntry {
  id: number
  kind: RunKind
  controller: AbortController
  abortReason: AbortReason | null
  promise: Promise<RunResult> | null
}

export class ChatRunRegistry {
  private entries: RunEntry[] = []
  private nextId = 1

  constructor(private readonly onBusyChange: (busy: boolean) => void = () => {}) {}

  get busy(): boolean {
    return this.entries.length > 0
  }

  get newest(): RunEntry | null {
    return this.entries[this.entries.length - 1] || null
  }

  open(kind: RunKind, controller = new AbortController()): RunEntry {
    const entry: RunEntry = {
      id: this.nextId,
      kind,
      controller,
      abortReason: null,
      promise: null,
    }
    this.nextId += 1
    this.entries.push(entry)
    this.onBusyChange(true)
    return entry
  }

  attach(entry: RunEntry, promise: Promise<RunResult>): void {
    entry.promise = promise
  }

  run(
    kind: RunKind,
    task: (entry: RunEntry) => Promise<RunResult>,
  ): Promise<RunResult> {
    const entry = this.open(kind)
    let promise: Promise<RunResult>
    try {
      promise = task(entry).finally(() => this.close(entry))
    } catch (exc) {
      this.close(entry)
      return Promise.reject(exc)
    }
    this.attach(entry, promise)
    return promise
  }

  close(entry: RunEntry): void {
    const index = this.entries.indexOf(entry)
    if (index < 0) return
    this.entries.splice(index, 1)
    this.onBusyChange(this.busy)
  }

  abort(entry: RunEntry, reason: AbortReason): boolean {
    if (!this.entries.includes(entry)) return false
    entry.abortReason = reason
    if (!entry.controller.signal.aborted) entry.controller.abort()
    return true
  }

  abortNewest(reason: AbortReason): RunEntry | null {
    const entry = this.newest
    if (entry) this.abort(entry, reason)
    return entry
  }

  abortAll(reason: AbortReason): void {
    for (const entry of [...this.entries]) this.abort(entry, reason)
  }
}

export function syncChatBusy(state: ChatState, busy: boolean): ChatState {
  return state.busy === busy ? state : { ...state, busy }
}

export function resultForDoneReason(reason: string): RunResult {
  if (reason === 'stopped') return 'stopped'
  if (reason === 'interrupted') return 'interrupted'
  return 'done'
}

export function shouldPauseQueue(result: RunResult): boolean {
  return result === 'error' || result === 'stopped' || result === 'interrupted'
}

export interface PauseInsertHooks {
  remove(item: QueuedMessage): void
  restore(item: QueuedMessage): void
  start(item: QueuedMessage): Promise<RunResult>
  onAlreadySuspended(): void
}

export async function pauseAndInsertQueued(
  item: QueuedMessage,
  hooks: PauseInsertHooks,
): Promise<RunResult> {
  hooks.remove(item)
  const result = await hooks.start(item)
  if (result === 'task_already_suspended') {
    hooks.restore(item)
    hooks.onAlreadySuspended()
  } else if (result === 'turn_in_progress') {
    hooks.restore(item)
  }
  return result
}

export function resumeRequest(
  task: PausedTask,
  note?: string,
): { action: Record<string, unknown>; localUser: string } {
  const value = (note || '').trim()
  if (value) {
    return {
      action: {
        message: value,
        resume: { task_id: task.task_id, version: task.version },
      },
      localUser: value,
    }
  }
  return {
    action: {
      resume: { task_id: task.task_id, version: task.version },
    },
    localUser: `继续已暂停的任务：${task.origin_text}`,
  }
}

export interface DiscardPausedTaskOptions {
  sessionId: string
  task: PausedTask
  request: (path: string, init: RequestInit) => Promise<unknown>
  onSuccess: () => void | Promise<void>
  onConflict: (current: unknown) => void | Promise<void>
  onTurnInProgress: () => void
  onError: (error: unknown) => void
}

export async function discardPausedTask(
  options: DiscardPausedTaskOptions,
): Promise<'discarded' | 'task_conflict' | 'turn_in_progress' | 'error'> {
  const body = {
    session_id: options.sessionId,
    resume: {
      task_id: options.task.task_id,
      version: options.task.version,
      discard: true,
    },
  }
  try {
    await options.request('/api/agent/chat', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    })
    await options.onSuccess()
    return 'discarded'
  } catch (error) {
    if (error instanceof ApiError) {
      if (error.code === 'task_conflict') {
        await options.onConflict(error.details.task)
        return 'task_conflict'
      }
      if (error.code === 'turn_in_progress') {
        options.onTurnInProgress()
        return 'turn_in_progress'
      }
    }
    options.onError(error)
    return 'error'
  }
}
