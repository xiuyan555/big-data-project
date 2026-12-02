import type { Competition } from './types'

export type DeadlineFilter = 'all' | 7 | 30 | 'unconfirmed'

const dayInMilliseconds = 24 * 60 * 60 * 1000
const beijingDate = new Intl.DateTimeFormat('sv-SE', {
  timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit',
})

export function exactDeadline(item: Competition): number | null {
  if (item.deadline_precision !== 'datetime' || !item.deadline_at) return null
  const timestamp = Date.parse(item.deadline_at)
  return Number.isFinite(timestamp) ? timestamp : null
}

export function matchesDeadline(item: Competition, filter: DeadlineFilter, now: number): boolean {
  if (filter === 'all') return true
  if (item.status !== 'open') return false

  const timestamp = exactDeadline(item)
  const date = item.deadline_precision === 'date' ? item.deadline_date : null
  if (date && date < beijingDate.format(now)) return false
  if (filter === 'unconfirmed') return timestamp === null

  const end = now + filter * dayInMilliseconds
  if (date) return date <= beijingDate.format(end)
  return timestamp !== null && timestamp > now && timestamp <= end
}
