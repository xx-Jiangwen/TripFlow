import { describe, expect, it } from 'vitest'
import { parseQuestionOptions } from './questionOptions'

describe('parseQuestionOptions', () => {
  it('splits only at the first separator and keeps the original value', () => {
    expect(parseQuestionOptions([
      '经典景点｜故宫和长城；也可看展｜演出',
      '直接输入回答',
    ])).toEqual([
      {
        value: '经典景点｜故宫和长城；也可看展｜演出',
        label: '经典景点',
        description: '故宫和长城；也可看展｜演出',
      },
      {
        value: '直接输入回答',
        label: '直接输入回答',
      },
    ])
  })
})
