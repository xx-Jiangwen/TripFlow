import { describe, expect, it, vi } from 'vitest'
import {
  appendNotice,
  beginUserTurn,
  clearPausedTask,
  reduceChatEvent,
} from './chat'
import {
  ChatRunRegistry,
  discardPausedTask,
  pauseAndInsertQueued,
  resultForDoneReason,
  resumeRequest,
  shouldPauseQueue,
  syncChatBusy,
  type RunEntry,
  type RunResult,
} from './chatRuns'
import { addToQueue, putFirst, removeFromQueue } from './queue'
import { emptyChatState, type ChatState } from '../types/chat'

describe('concurrent chat runs', () => {
  it('keeps the running stream alive and busy across pause and insert', async () => {
    let state: ChatState = emptyChatState()
    const runs = new ChatRunRegistry((busy) => {
      state = syncChatBusy(state, busy)
    })
    let running: RunEntry | null = null
    let finishRunning: (result: RunResult) => void = () => {}
    const runningResult = new Promise<RunResult>((resolve) => {
      finishRunning = resolve
    })
    const runningPromise = runs.run('turn', async (entry) => {
      running = entry
      return runningResult
    })
    state = beginUserTurn(state, '长任务', 'c1')

    let inserted: RunEntry | null = null
    let finishInserted: (result: RunResult) => void = () => {}
    const insertedResult = new Promise<RunResult>((resolve) => {
      finishInserted = resolve
    })
    let queue = addToQueue([], '插一句', 'queued-1')
    const item = queue[0]!

    const pausedInsert = pauseAndInsertQueued(item, {
      remove: (queued) => {
        queue = removeFromQueue(queue, queued.id)
      },
      restore: (queued) => {
        queue = putFirst(queue, queued)
      },
      start: async () => {
        return runs.run('pause-insert', async (entry) => {
          inserted = entry
          return insertedResult
        })
      },
      onAlreadySuspended: () => {},
    })
    await Promise.resolve()

    expect(queue).toEqual([])
    expect(running).not.toBeNull()
    expect(running!.controller.signal.aborted).toBe(false)
    expect(inserted).not.toBeNull()
    expect(runs.busy).toBe(true)

    state = syncChatBusy(
      reduceChatEvent(state, 'done', { reason: 'paused' }),
      runs.busy,
    )
    expect(state.feed.some((part) => part.kind === 'notice' && part.text === '已暂停')).toBe(true)
    expect(state.busy).toBe(true)

    finishRunning('done')
    expect(await runningPromise).toBe('done')
    expect(state.busy).toBe(true)

    const task = {
      task_id: 'task-1',
      origin_text: '长任务',
      version: 1,
      status: 'SUSPENDED' as const,
      resume_count: 0,
      max_resume_count: 3,
    }
    state = syncChatBusy(
      reduceChatEvent(state, 'done', { reason: 'completed', paused_task: task }),
      runs.busy,
    )
    expect(state.pausedTask).toEqual(task)
    expect(state.busy).toBe(true)

    finishInserted('done')
    expect(await pausedInsert).toBe('done')
    expect(state.busy).toBe(false)
  })

  it('puts the item back at the front on task_already_suspended without aborting the old stream', async () => {
    let queue = addToQueue(addToQueue([], '第一条', 'one'), '第二条', 'two')
    const item = queue[1]!
    const runs = new ChatRunRegistry()
    const running = runs.open('turn')
    let notice = ''

    const result = await pauseAndInsertQueued(item, {
      remove: (queued) => {
        queue = removeFromQueue(queue, queued.id)
      },
      restore: (queued) => {
        queue = putFirst(queue, queued)
      },
      start: async () => {
        const inserted = runs.open('pause-insert')
        runs.close(inserted)
        return 'task_already_suspended'
      },
      onAlreadySuspended: () => {
        notice = '已有一个暂停中的任务，请先在卡片上继续或放弃它'
      },
    })

    expect(result).toBe('task_already_suspended')
    expect(queue.map((queued) => queued.id)).toEqual(['two', 'one'])
    expect(notice).toBe('已有一个暂停中的任务，请先在卡片上继续或放弃它')
    expect(running.controller.signal.aborted).toBe(false)
    expect(runs.busy).toBe(true)
    runs.close(running)
  })

  it('aborts only the newest stream for stop or interrupt', () => {
    const runs = new ChatRunRegistry()
    const old = runs.open('turn')
    const inserted = runs.open('pause-insert')

    expect(runs.abortNewest('stop')).toBe(inserted)
    expect(old.controller.signal.aborted).toBe(false)
    expect(inserted.controller.signal.aborted).toBe(true)

    runs.abortAll('dispose')
    expect(old.controller.signal.aborted).toBe(true)
  })

  it('does not pause the queue when the old stream ends paused', () => {
    const result = resultForDoneReason('paused')
    expect(result).toBe('done')
    expect(shouldPauseQueue(result)).toBe(false)
    expect(shouldPauseQueue(resultForDoneReason('interrupted'))).toBe(true)
  })
})

describe('resume requests', () => {
  const task = {
    task_id: 'task-7',
    origin_text: '成都三天',
    version: 4,
    status: 'SUSPENDED' as const,
    resume_count: 1,
    max_resume_count: 3,
  }

  it('continues without a message and uses the server row as the local bubble', () => {
    const request = resumeRequest(task)
    expect(request.action).toEqual({
      resume: { task_id: 'task-7', version: 4 },
    })
    expect('message' in request.action).toBe(false)
    expect(request.localUser).toBe('继续已暂停的任务：成都三天')
  })

  it('sends the trimmed note as the resume message and user bubble', () => {
    const request = resumeRequest(task, '  天气不好，改成室内  ')
    expect(request.action).toEqual({
      message: '天气不好，改成室内',
      resume: { task_id: 'task-7', version: 4 },
    })
    expect(request.localUser).toBe('天气不好，改成室内')
  })
})

describe('discard requests', () => {
  const task = {
    task_id: 'task-7',
    origin_text: '成都三天',
    version: 4,
    status: 'SUSPENDED' as const,
    resume_count: 1,
    max_resume_count: 3,
  }

  it('sends only task_id, version and discard, then clears the card and notices success', async () => {
    let state: ChatState = { ...emptyChatState(), pausedTask: task }
    const request = vi.fn().mockResolvedValue({ ...task, status: 'CANCELED' })
    const outcome = await discardPausedTask({
      sessionId: 'c1',
      task,
      request,
      onSuccess: () => {
        state = appendNotice(clearPausedTask(state), '已放弃暂停的任务')
      },
      onConflict: vi.fn(),
      onTurnInProgress: vi.fn(),
      onError: vi.fn(),
    })

    expect(outcome).toBe('discarded')
    expect(request).toHaveBeenCalledOnce()
    const [path, init] = request.mock.calls[0] as [string, RequestInit]
    expect(path).toBe('/api/agent/chat')
    expect(init.method).toBe('POST')
    expect(JSON.parse(String(init.body))).toEqual({
      session_id: 'c1',
      resume: { task_id: 'task-7', version: 4, discard: true },
    })
    expect(state.pausedTask).toBeNull()
    expect(state.feed[state.feed.length - 1]).toMatchObject({
      kind: 'notice', text: '已放弃暂停的任务',
    })
  })
})
