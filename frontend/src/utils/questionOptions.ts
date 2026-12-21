export interface DecisionOption {
  value: string
  label: string
  description?: string
}

export function parseQuestionOptions(options: readonly string[]): DecisionOption[] {
  return options.map((option) => {
    const separator = option.indexOf('｜')
    if (separator < 0) return { value: option, label: option }
    return {
      value: option,
      label: option.slice(0, separator),
      description: option.slice(separator + 1),
    }
  })
}
