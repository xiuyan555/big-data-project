import type { Competition } from './types'

export const calendarKinds = {
  organizer: '主办方报名截止',
  school_selection: '校内选拔截止',
  competition_schedule: '比赛日程',
} as const

export type CalendarKind = keyof typeof calendarKinds
type Evidence = { quote: string; origin: string }

interface CalendarTime {
  dateKey: string | null
  exactAt: number | null
}

export interface CalendarItem extends CalendarTime {
  key: string
  competition: Competition
  milestoneId: number | null
  kind: CalendarKind
  label: string
  scope: string
  sourceUrl: string
  evidence: Evidence | null
  previous: CalendarTime | null
}

const shanghaiDate = new Intl.DateTimeFormat('sv-SE', {
  timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit',
})
const shanghaiTime = new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'Asia/Shanghai', hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
})
const shortDate = new Intl.DateTimeFormat('zh-CN', { timeZone: 'UTC', month: 'long', day: 'numeric' })
const dayHeading = new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'UTC', month: 'long', day: 'numeric', weekday: 'long',
})
const dayLength = 24 * 60 * 60 * 1000

export function beijingDateKey(now: number): string {
  return shanghaiDate.format(now)
}

function atUtcMidnight(dateKey: string): Date {
  return new Date(`${dateKey}T00:00:00Z`)
}

export function dateHeading(dateKey: string): string {
  return dayHeading.format(atUtcMidnight(dateKey))
}

export function shiftDate(dateKey: string, days: number): string {
  return new Date(atUtcMidnight(dateKey).getTime() + days * dayLength).toISOString().slice(0, 10)
}

export function shiftMonth(month: string, delta: number): string {
  const first = atUtcMidnight(`${month}-01`)
  first.setUTCMonth(first.getUTCMonth() + delta)
  return first.toISOString().slice(0, 7)
}

export function monthDays(month: string) {
  const firstKey = `${month}-01`
  const first = atUtcMidnight(firstKey)
  const mondayOffset = (first.getUTCDay() + 6) % 7
  const lastDay = atUtcMidnight(shiftDate(`${shiftMonth(month, 1)}-01`, -1)).getUTCDate()
  const length = Math.ceil((mondayOffset + lastDay) / 7) * 7
  return Array.from({ length }, (_, index) => {
    const key = shiftDate(firstKey, index - mondayOffset)
    return { key, number: Number(key.slice(8)), inMonth: key.startsWith(month) }
  })
}

function readCalendarTime(precision: string | null, instant: string | null, date: string | null): CalendarTime {
  if (precision === 'datetime' && instant && /(?:Z|[+-]\d{2}:\d{2})$/i.test(instant)) {
    const exactAt = Date.parse(instant)
    if (Number.isFinite(exactAt)) return { dateKey: beijingDateKey(exactAt), exactAt }
  }
  if (precision === 'date' && date && /^\d{4}-\d{2}-\d{2}$/.test(date)) {
    const parsed = atUtcMidnight(date)
    if (Number.isFinite(parsed.getTime()) && parsed.toISOString().slice(0, 10) === date) {
      return { dateKey: date, exactAt: null }
    }
  }
  return { dateKey: null, exactAt: null }
}

export function itemTimeLabel(time: CalendarTime, showDate = false): string {
  if (!time.dateKey) return '时间未公布'
  const date = shortDate.format(atUtcMidnight(time.dateKey))
  if (time.exactAt === null) return showDate ? `${date}（仅日期）` : '仅公布日期'
  const clock = shanghaiTime.format(time.exactAt)
  return showDate ? `${date} ${clock}` : clock
}

export function isCalendarItemPast(item: CalendarItem, now: number): boolean {
  if (item.exactAt !== null) return item.exactAt <= now
  return item.dateKey !== null && item.dateKey < beijingDateKey(now)
}

export function eventKey(competitionId: number, milestoneId: number | null): string {
  return `${competitionId}:${milestoneId ?? 'organizer'}`
}

export function calendarItems(competition: Competition): CalendarItem[] {
  const organizerEvidence = competition.evidence.deadline
  const previousOrganizerTime = organizerEvidence?.previous
  const organizer: CalendarItem = {
    key: eventKey(competition.id, null), competition, milestoneId: null,
    kind: 'organizer', label: calendarKinds.organizer,
    scope: competition.allowed_school || '适用范围见报名条件', sourceUrl: competition.source_url,
    evidence: organizerEvidence ?? null,
    previous: previousOrganizerTime
      ? readCalendarTime(previousOrganizerTime.deadline_precision, previousOrganizerTime.deadline_at, previousOrganizerTime.deadline_date)
      : null,
    ...readCalendarTime(competition.deadline_precision, competition.deadline_at, competition.deadline_date),
  }
  const entries: CalendarItem[] = (competition.calendar_entries ?? []).map(entry => ({
    key: eventKey(competition.id, entry.id), competition, milestoneId: entry.id,
    kind: entry.kind, label: entry.label || calendarKinds[entry.kind],
    scope: entry.scope || '适用范围待核对', sourceUrl: entry.source_url,
    evidence: entry.evidence,
    previous: entry.previous_deadline_precision
      ? readCalendarTime(entry.previous_deadline_precision, entry.previous_deadline_at, entry.previous_deadline_date)
      : null,
    ...readCalendarTime(entry.deadline_precision, entry.deadline_at, entry.deadline_date),
  }))
  if (competition.event_date && !entries.some(entry => entry.kind === 'competition_schedule')) {
    entries.push({
      key: `${competition.id}:legacy-schedule`, competition, milestoneId: null,
      kind: 'competition_schedule', label: calendarKinds.competition_schedule,
      scope: '比赛日期', sourceUrl: competition.source_url,
      evidence: competition.evidence.event_date ?? null, previous: null,
      ...readCalendarTime('date', null, competition.event_date),
    })
  }
  return [organizer, ...entries]
}
