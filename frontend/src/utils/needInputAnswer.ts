export function buildNeedInputAnswer(
  value: string,
  answerTo?: string | null,
): Record<string, unknown> {
  return answerTo
    ? { message: value, answer_to: answerTo }
    : { message: value }
}
