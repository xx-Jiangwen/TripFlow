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
  companion: '同行',
  pace: '节奏',
  interest: '兴趣',
}

export function categoryLabel(category: string): string {
  return CATEGORY_LABELS[category] || category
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
