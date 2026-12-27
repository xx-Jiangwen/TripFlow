export interface ArchivedMemoryLike {
  status: string
  updated_at?: string | null
  evidence?: Record<string, unknown> | null
}

const REASON_LABELS: Record<string, string> = {
  trip_deleted: '行程已删除',
  user_marked: '手动结束行程',
  end_date_passed: '行程结束日期已过',
  start_date_passed: '出发日期窗口已过',
  inactive: '长期未更新',
  proposal_expired: '待确认已过期',
  expired: '已过期',
}

const CATEGORY_LABELS: Record<string, string> = {
  diet: '饮食',
  mobility: '行动能力',
  home: '常住地',
  pace: '节奏',
  interest: '兴趣',
  note: '备注',
}

export function categoryLabel(category: string): string {
  return CATEGORY_LABELS[category] || '其他偏好'
}

export interface PreferenceLike {
  category: string
  value: unknown
  status?: string
}

const NOISE = /(?:start_date|end_date|room_type|count|rooms?|travelers?|people|budget|trip_id)\s*[:=]|同行(?:人数|\s*\d+\s*人|者|伙伴|成员)|(?:房型|房间数|房间类型|大床房|双床房|标间|套房)|(?:出发|返程|入住|退房|结束|开始)(?:日期|时间)|(?:预算|总价|人均)\s*(?:[:=：]|[¥￥]?\s*\d)|\d{4}\s*[-/.年]\s*\d{1,2}|\d{1,2}\s*月\s*\d{1,2}\s*日|^(?:一个人|独自一人)$/i

function compactText(value: unknown): string | null {
  if (typeof value !== 'string') return null
  const text = value.trim()
  if (!text || text.length > 500 || NOISE.test(text)) return null
  return text
}

function exactObject(
  value: unknown,
  required: string[],
  optional: string[] = [],
): Record<string, unknown> | null {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return null
  const row = value as Record<string, unknown>
  const keys = Object.keys(row)
  if (keys.some((key) => !required.includes(key) && !optional.includes(key))) return null
  if (required.some((key) => !(key in row))) return null
  return row
}

/** Canonical human display. Unknown objects and trip parameters are hidden. */
export function preferenceText(category: string, value: unknown): string | null {
  if (category === 'diet') {
    const restricted = exactObject(value, ['restriction'])
    if (restricted) {
      const food = compactText(restricted.restriction)
      return food ? `不吃${food}` : null
    }
    const religious = exactObject(value, ['religious', 'restriction'])
    if (religious) {
      const label = compactText(religious.religious)
      return religious.restriction === '宗教饮食' && label && ['清真', '素食', '纯素', '宗教饮食'].includes(label)
        ? `不吃${label}`
        : null
    }
    const accepted = exactObject(value, ['accepts'])
    if (accepted) {
      const food = compactText(accepted.accepts)
      return food ? `吃${food}` : null
    }
    return null
  }
  if (category === 'mobility') {
    const row = exactObject(value, ['limitation'])
    const limitation = row && compactText(row.limitation)
    return limitation && ['轮椅', '提重物', '爬楼梯', '站太久', '走远', '走太久', '行动不便', '腿脚不好'].includes(limitation)
      ? `行动限制：${limitation}`
      : null
  }
  if (category === 'pace') {
    const row = exactObject(value, ['preference'])
    const pace = row && compactText(row.preference)
    return pace && ['慢', '适中', '快'].includes(pace) ? `${pace}节奏` : null
  }
  if (category === 'interest') {
    if (Array.isArray(value)) {
      const topics = value.map(compactText)
      if (!topics.length || topics.length > 10 || topics.some((topic) => topic === null) || new Set(topics).size !== topics.length) {
        return null
      }
      return `喜欢 ${topics.join('、')}`
    }
    const row = exactObject(value, ['description'], ['polarity'])
    const topic = row && compactText(row.description)
    if (!topic) return null
    const polarity = row.polarity
    if (polarity !== undefined && polarity !== 'positive' && polarity !== 'negative') return null
    return `${polarity === 'negative' ? '不喜欢' : '喜欢'} ${topic}`
  }
  if (category === 'home') {
    const row = exactObject(value, ['description'])
    return (row && compactText(row.description)) || null
  }
  if (category === 'note') {
    const row = exactObject(value, ['text'])
    return (row && compactText(row.text)) || null
  }
  return null
}

export function isLongTermPreference(item: PreferenceLike): boolean {
  return preferenceText(item.category, item.value) !== null
}

export function activePreferences<T extends PreferenceLike & { status: string }>(items: T[]): T[] {
  return items.filter((item) => item.status === 'active' && isLongTermPreference(item))
}

export function proposedPreferences<T extends PreferenceLike & { status: string }>(items: T[]): T[] {
  return items.filter((item) => item.status === 'proposed' && isLongTermPreference(item))
}

export const PREFERENCE_CATEGORY_ORDER = ['diet', 'mobility', 'pace', 'interest', 'home', 'note']

export function groupActivePreferences<T extends PreferenceLike & { status: string }>(items: T[]) {
  const active = activePreferences(items)
  return PREFERENCE_CATEGORY_ORDER.map((category) => ({
    category,
    rows: active.filter((item) => item.category === category),
  })).filter((group) => group.rows.length > 0)
}

export function archiveReason(item: ArchivedMemoryLike): string {
  const evidence = item.evidence || {}
  const forgotten = evidence.forgotten
  if (forgotten && typeof forgotten === 'object') {
    const reason = String((forgotten as Record<string, unknown>).reason || '')
    if (reason) return REASON_LABELS[reason] || reason
  }
  if (typeof evidence.merged_into === 'string' && evidence.merged_into) {
    return '已合并到另一条记忆'
  }
  return '手动归档'
}

export function archiveTime(item: ArchivedMemoryLike): string {
  const evidence = item.evidence || {}
  const forgotten = evidence.forgotten
  if (forgotten && typeof forgotten === 'object') {
    const at = (forgotten as Record<string, unknown>).at
    if (typeof at === 'string' && at) return at
  }
  return item.updated_at || ''
}

export function archivedItems<T extends ArchivedMemoryLike>(items: T[]): T[] {
  return items.filter((item) => item.status === 'archived')
}
