<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import {
  beijingDateKey, calendarItems, calendarKinds, dateHeading,
  isCalendarItemPast, itemTimeLabel, monthDays, shiftDate, shiftMonth,
  type CalendarItem, type CalendarKind,
} from '../calendar'
import type { Competition, Recommendation, Subscription } from '../types'
import './calendar.css'

const props = defineProps<{
  competitions: Competition[]
  subscriptions: Subscription[]
  recommendations: Recommendation[]
  signedIn: boolean
  loading?: boolean
}>()
const emit = defineEmits<{
  detail: [competition: Competition, milestoneId: number | null, kind: CalendarKind]
  subscribe: [competition: Competition, milestoneId: number | null]
  login: []
  refresh: []
}>()

const now = ref(Date.now())
const today = computed(() => beijingDateKey(now.value))
const month = ref(today.value.slice(0, 7))
const selectedDate = ref(today.value)
const category = ref('')
const kind = ref<CalendarKind | ''>('')
const onlyMine = ref(false)
const grid = ref<HTMLDivElement | null>(null)
const weekdays = ['一', '二', '三', '四', '五', '六', '日']
const arrowDays: Record<string, number> = { ArrowLeft: -1, ArrowRight: 1, ArrowUp: -7, ArrowDown: 7 }
let clock: ReturnType<typeof setInterval> | undefined

const monthTitle = computed(() => `${month.value.slice(0, 4)} 年 ${Number(month.value.slice(5))} 月`)
const categories = computed(() => [...new Set(props.competitions.map(competition => competition.category))])
const subscriptionsById = computed(() => new Map(props.subscriptions.map(subscription =>
  [subscription.competition.id, subscription],
)))
const recommendationsById = computed(() => new Map(props.recommendations.map(recommendation =>
  [recommendation.competition.id, recommendation],
)))
const items = computed(() => props.competitions.flatMap(calendarItems).filter(item =>
  (!category.value || item.competition.category === category.value)
  && (!kind.value || item.kind === kind.value)
  && (!props.signedIn || !onlyMine.value || subscriptionsById.value.has(item.competition.id)),
))
const dates = computed(() => {
  const index = new Map<string, CalendarItem[]>()
  for (const item of items.value) {
    if (!item.dateKey) continue
    const day = index.get(item.dateKey) ?? []
    day.push(item)
    index.set(item.dateKey, day)
  }
  for (const day of index.values()) {
    day.sort((a, b) => (a.exactAt ?? Infinity) - (b.exactAt ?? Infinity)
      || a.competition.title.localeCompare(b.competition.title, 'zh-CN'))
  }
  return index
})
const monthDates = computed(() => [...dates.value.keys()].filter(date => date.startsWith(month.value)).sort())
const mobileDates = computed(() => [...new Set([selectedDate.value, ...monthDates.value])].sort())
const unknown = computed(() => items.value.filter(item => !item.dateKey))
const weekCells = computed(() => monthDays(month.value).map(cell => ({
  ...cell,
  count: dates.value.get(cell.key)?.length ?? 0,
  kinds: [...new Set((dates.value.get(cell.key) ?? []).map(item => item.kind))],
})))
const alternateDate = computed(() => monthDates.value.find(date => date > selectedDate.value)
  ?? monthDates.value.find(date => date < selectedDate.value))
const agenda = computed(() => [
  { id: 'calendar-date-heading', title: dateHeading(selectedDate.value), items: dates.value.get(selectedDate.value) ?? [] },
  ...(unknown.value.length ? [{ id: 'calendar-unknown-heading', title: '时间未公布', items: unknown.value }] : []),
].map(group => ({
  ...group,
  items: group.items.map(item => {
    const recommendation = recommendationsById.value.get(item.competition.id)
    const currentRecommendation = recommendation?.competition_version === item.competition.version ? recommendation : null
    return {
      ...item,
      recommendation: currentRecommendation,
      reason: currentRecommendation?.reasons[0]?.text,
      past: isCalendarItemPast(item, now.value),
      subscribed: isSubscribed(item),
      hasOtherSubscription: props.signedIn && subscriptionsById.value.has(item.competition.id),
      announcement: item.competition.is_demo ? null : announcementUrl(item.sourceUrl),
    }
  }),
})))

function isSubscribed(item: CalendarItem): boolean {
  const subscription = subscriptionsById.value.get(item.competition.id)
  return Boolean(props.signedIn && subscription && item.kind !== 'competition_schedule'
    && (subscription.milestone_id ?? null) === item.milestoneId)
}

function announcementUrl(value: string): string | null {
  try {
    const url = new URL(value)
    return url.protocol === 'https:' && !url.username && !url.password ? url.href : null
  } catch {
    return null
  }
}

function selectDate(date: string) {
  month.value = date.slice(0, 7)
  selectedDate.value = date
}

function changeMonth(delta: number) {
  const target = shiftMonth(month.value, delta)
  month.value = target
  selectedDate.value = target === today.value.slice(0, 7) ? today.value : monthDates.value[0] ?? `${target}-01`
}

function moveGridFocus(event: KeyboardEvent) {
  const step = arrowDays[event.key]
  if (!step) return
  event.preventDefault()
  const date = shiftDate(selectedDate.value, step)
  selectDate(date)
  void nextTick(() => grid.value?.querySelector<HTMLElement>(`[data-date="${date}"]`)?.focus())
}

function toggleMine() {
  if (!props.signedIn) emit('login')
  else onlyMine.value = !onlyMine.value
}

watch(() => props.signedIn, signedIn => { if (!signedIn) onlyMine.value = false })
onMounted(() => {
  if (!dates.value.has(today.value)) selectedDate.value = monthDates.value.find(date => date > today.value) ?? today.value
  clock = setInterval(() => { now.value = Date.now() }, 60_000)
})
onUnmounted(() => clearInterval(clock))
</script>

<template>
  <section class="calendar-view" aria-labelledby="calendar-title" :aria-busy="loading || undefined">
    <header class="calendar-header">
      <div>
        <h1 id="calendar-title">竞赛日历</h1>
        <p>查看报名、选拔和比赛日程，时间按北京时间展示。</p>
      </div>
      <div class="calendar-header-actions">
        <button class="calendar-today" type="button" :disabled="loading" @click="emit('refresh')">{{ loading ? '正在刷新…' : '刷新日历' }}</button>
        <button class="calendar-today" type="button" @click="selectDate(today)">回到今天</button>
      </div>
    </header>

    <div class="calendar-controls" role="group" aria-label="筛选赛历">
      <label>
        <span>赛事分类</span>
        <select v-model="category">
          <option value="">全部分类</option>
          <option v-for="option in categories" :key="option" :value="option">{{ option }}</option>
        </select>
      </label>
      <label>
        <span>事项类型</span>
        <select v-model="kind">
          <option value="">全部事项</option>
          <option v-for="(label, key) in calendarKinds" :key="key" :value="key">{{ label }}</option>
        </select>
      </label>
      <button class="calendar-mine" type="button" :aria-pressed="onlyMine" @click="toggleMine">
        <span aria-hidden="true"></span>只看我订阅的
      </button>
    </div>

    <div class="calendar-layout">
      <section class="calendar-month" aria-labelledby="calendar-month-heading">
        <div class="calendar-month-nav">
          <button class="calendar-arrow" type="button" aria-label="上个月" @click="changeMonth(-1)">‹</button>
          <h2 id="calendar-month-heading">{{ monthTitle }}</h2>
          <button class="calendar-arrow" type="button" aria-label="下个月" @click="changeMonth(1)">›</button>
        </div>

        <div ref="grid" class="calendar-grid" role="group" :aria-label="`${monthTitle}赛历日期`" @keydown="moveGridFocus">
          <span v-for="day in weekdays" :key="day" class="calendar-weekday" aria-hidden="true">{{ day }}</span>
          <button
            v-for="cell in weekCells" :key="cell.key" type="button" class="calendar-day"
            :class="{ 'is-outside': !cell.inMonth, 'is-past': cell.key < today }"
            :data-date="cell.key" :tabindex="cell.key === selectedDate ? 0 : -1"
            :aria-current="cell.key === today ? 'date' : undefined" :aria-pressed="cell.key === selectedDate"
            :aria-label="`${dateHeading(cell.key)}，${cell.count} 项事项`" @click="selectDate(cell.key)"
          >
            <span class="calendar-day-number">{{ cell.number }}</span>
            <span v-if="cell.count > 1" class="calendar-day-count" aria-hidden="true">{{ cell.count }}</span>
            <span class="calendar-day-marks" aria-hidden="true">
              <span v-for="mark in cell.kinds" :key="mark" class="calendar-dot" :data-kind="mark"></span>
            </span>
          </button>
        </div>

        <div class="calendar-legend" aria-label="事项颜色">
          <span v-for="(label, key) in calendarKinds" :key="key"><i class="calendar-dot" :data-kind="key"></i>{{ label }}</span>
        </div>

        <div class="calendar-mobile-dates" role="group" aria-label="本月有事项的日期">
          <button v-for="date in mobileDates" :key="date" type="button" :aria-pressed="date === selectedDate" :aria-label="`${dateHeading(date)}，${dates.get(date)?.length ?? 0} 项事项`" @click="selectDate(date)">
            <span>{{ Number(date.slice(5, 7)) }} 月</span>
            <strong>{{ Number(date.slice(8)) }}</strong>
            <small v-if="dates.has(date)">{{ dates.get(date)?.length }} 项</small>
          </button>
        </div>
      </section>

      <aside class="calendar-agenda" aria-label="赛历议程">
        <section v-for="group in agenda" :key="group.id" class="calendar-agenda-group" :aria-labelledby="group.id">
          <header class="calendar-agenda-head">
            <div>
              <h2 :id="group.id">{{ group.title }}</h2>
              <p v-if="group.id === 'calendar-unknown-heading'">公告尚未给出日期，事项暂不显示在月历中。</p>
            </div>
            <div v-if="group.id === 'calendar-date-heading'" class="calendar-day-nav">
              <button class="calendar-arrow" type="button" aria-label="前一天" @click="selectDate(shiftDate(selectedDate, -1))">‹</button>
              <button class="calendar-arrow" type="button" aria-label="后一天" @click="selectDate(shiftDate(selectedDate, 1))">›</button>
            </div>
          </header>
          <p v-if="loading && !group.items.length" class="calendar-empty" role="status">正在加载赛事…</p>
          <div v-else-if="!group.items.length" class="calendar-empty">
            <p>当天没有符合筛选条件的事项。</p>
            <button v-if="alternateDate" type="button" class="text-button" @click="selectDate(alternateDate)">查看 {{ dateHeading(alternateDate) }} 的事项</button>
          </div>
          <ul v-else class="calendar-events">
            <li v-for="item in group.items" :key="item.key" class="calendar-event" :data-kind="item.kind">
              <div class="calendar-event-meta">
                <span class="calendar-event-kind">{{ item.label }}</span>
                <span v-if="item.previous" class="calendar-event-change">已改期</span>
                <span v-if="item.past" class="calendar-event-past">{{ item.kind === 'competition_schedule' ? '日期已过' : '已截止' }}</span>
                <strong class="calendar-event-time">{{ itemTimeLabel(item) }}</strong>
              </div>
              <h3>
                <button type="button" class="title-button" @click="emit('detail', item.competition, item.milestoneId, item.kind)">{{ item.competition.title }}</button>
              </h3>
              <p class="calendar-event-scope">{{ item.scope }}</p>
              <p v-if="item.previous" class="calendar-event-previous">原时间 {{ itemTimeLabel(item.previous, true) }}</p>
              <p v-if="item.recommendation" class="calendar-event-reason">
                <strong>{{ item.recommendation.qualification }}</strong><span v-if="item.reason">{{ item.reason }}</span>
              </p>
              <p v-else-if="item.competition.allowed_levels.length" class="calendar-event-reason">
                培养层次 {{ item.competition.allowed_levels.join('、') }}
              </p>
              <details v-if="item.evidence?.quote" class="calendar-event-evidence">
                <summary>原文依据</summary>
                <p>{{ item.evidence.quote }}</p>
              </details>
              <div class="calendar-event-footer">
                <span class="calendar-event-source">
                  <span v-if="item.competition.is_demo">合成演示</span>
                  <a v-else-if="item.announcement" :href="item.announcement" target="_blank" rel="noopener noreferrer">查看原公告 ↗</a>
                  <span v-else>公告链接待核对</span>
                  <span v-if="item.competition.organizer && !item.competition.is_demo">{{ item.competition.organizer }}</span>
                </span>
                <span v-if="item.subscribed" class="calendar-saved">已订阅</span>
                <button v-else-if="item.kind !== 'competition_schedule' && !item.past && item.competition.status === 'open'" class="calendar-subscribe" type="button" @click="emit('subscribe', item.competition, item.milestoneId)">
                  {{ item.hasOtherSubscription ? '切换提醒' : '设置提醒' }}
                </button>
              </div>
            </li>
          </ul>
        </section>
      </aside>
    </div>
  </section>
</template>
