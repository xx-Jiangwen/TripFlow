import { describe, expect, it } from 'vitest'
import { buildNeedInputAnswer } from './needInputAnswer'

describe('buildNeedInputAnswer', () => {
  it('targets the pending field so route date answers can be retried', () => {
    expect(buildNeedInputAnswer('没认出这个日期', 'route_date_range')).toEqual({
      message: '没认出这个日期',
      answer_to: 'route_date_range',
    })
  })

  it('omits answer_to for questions without a target field', () => {
    expect(buildNeedInputAnswer('继续')).toEqual({ message: '继续' })
  })
})
