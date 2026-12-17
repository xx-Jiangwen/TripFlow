import { describe, expect, it } from 'vitest'
import {
  addToQueue,
  conflictRetryDelay,
  editQueueItem,
  putFirst,
  removeFromQueue,
  takeFirst,
} from './queue'

describe('message queue', () => {
  it('adds, edits, removes, and takes the first pending message immutably', () => {
    const empty = addToQueue([], '  改成 5 个人  ', 'one')
    expect(empty).toEqual([{ id: 'one', text: '改成 5 个人', attempts: 0 }])
    const edited = editQueueItem(empty, 'one', '改成 6 个人')
    expect(empty[0].text).toBe('改成 5 个人')
    expect(edited[0].text).toBe('改成 6 个人')

    const second = addToQueue(edited, '查看酒店', 'two')
    const taken = takeFirst(second)
    expect(taken.item?.id).toBe('one')
    expect(taken.queue.map((item) => item.id)).toEqual(['two'])
    expect(removeFromQueue(second, 'two').map((item) => item.id)).toEqual(['one'])
  })

  it('puts a conflicted item back at the front without duplicating it', () => {
    const queue = addToQueue(addToQueue([], 'first', 'one'), 'second', 'two')
    const retry = { ...queue[1], attempts: 1 }
    expect(putFirst(queue, retry).map((item) => [item.id, item.attempts])).toEqual([
      ['two', 1],
      ['one', 0],
    ])
  })

  it('backs off conflicted sends instead of retrying in lockstep', () => {
    expect([0, 1, 2].map(conflictRetryDelay)).toEqual([100, 200, 400])
  })
})
