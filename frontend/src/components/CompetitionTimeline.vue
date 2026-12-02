<script setup lang="ts">
import { computed, reactive, ref, watch } from 'vue'
import type { Competition, DeadlineChange, DeadlineFields, SourceEvidence } from '../types'

interface TimelineItem extends DeadlineFields {
  key: string
  id: number | null
  label: string
  kind: 'organizer_registration' | 'school_selection' | 'competition_schedule'
  scope: string
  source_url: string
  evidence: SourceEvidence | undefined
  previous?: DeadlineFields
  editable: boolean
}

const props = defineProps<{
  competition: Competition
  selectedKey?: number | 'schedule' | null
  canEdit: boolean
  busy: boolean
  error: string
}>()
const emit = defineEmits<{ publish: [id: number | null, change: DeadlineChange] }>()
const editing = ref<TimelineItem | null>(null)
const draft = reactive({ precision: 'unknown', at: '', date: '', reason: '' })
const dateTime = new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'Asia/Shanghai', dateStyle: 'medium', timeStyle: 'short',
})
const inputTime = new Intl.DateTimeFormat('sv-SE', {
  timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit',
  hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
})

const timeline = computed<TimelineItem[]>(() => {
  const event = props.competition
  const main: TimelineItem = {
    key: 'organizer', id: null, kind: 'organizer_registration', label: '主办方报名截止', scope: '以主办方公告为准',
    deadline_precision: event.deadline_precision, deadline_at: event.deadline_at,
    deadline_date: event.deadline_date, source_url: event.source_url,
    evidence: event.evidence.deadline, previous: event.evidence.deadline?.previous, editable: true,
  }
  const entries = event.calendar_entries ?? []
  const secondary: TimelineItem[] = entries.map(entry => ({
    ...entry, key: String(entry.id), editable: true,
    previous: entry.previous_deadline_precision ? {
      deadline_precision: entry.previous_deadline_precision,
      deadline_at: entry.previous_deadline_at,
      deadline_date: entry.previous_deadline_date,
    } : undefined,
  }))
  if (event.event_date && !entries.some(entry => entry.kind === 'competition_schedule')) {
    secondary.push({
      ...main, key: 'schedule', kind: 'competition_schedule', label: '比赛日', scope: '赛事日程',
      deadline_precision: 'date', deadline_at: null, deadline_date: event.event_date,
      evidence: event.evidence.event_date, previous: undefined, editable: false,
    })
  }
  return [
    ...secondary.filter(entry => entry.kind === 'school_selection'),
    main,
    ...secondary.filter(entry => entry.kind === 'competition_schedule'),
  ]
})

function formatDeadline(value: DeadlineFields) {
  if (value.deadline_precision === 'datetime' && value.deadline_at) return dateTime.format(new Date(value.deadline_at))
  if (value.deadline_precision === 'date' && value.deadline_date) return value.deadline_date + '（仅日期）'
  return '时间待公布'
}

function edit(item: TimelineItem) {
  editing.value = item
  draft.precision = item.deadline_precision
  draft.at = item.deadline_at ? inputTime.format(new Date(item.deadline_at)).replace(' ', 'T') : ''
  draft.date = item.deadline_date ?? ''
  draft.reason = ''
}

function publish() {
  if (!editing.value || draft.reason.trim().length < 5) return
  emit('publish', editing.value.id, {
    precision: draft.precision,
    deadline_at: draft.precision === 'datetime' ? draft.at + ':00+08:00' : null,
    deadline_date: draft.precision === 'date' ? draft.date : null,
    reason: draft.reason.trim(),
  })
}

watch(() => props.competition.version, () => { editing.value = null })
</script>

<template>
  <section class="event-timeline" aria-labelledby="event-timeline-title">
    <div class="timeline-title">
      <h3 id="event-timeline-title">赛事时间线</h3>
      <span>北京时间</span>
    </div>
    <ol>
      <li v-for="item in timeline" :key="item.key" :class="{ highlighted: selectedKey === (item.key === 'schedule' ? 'schedule' : item.id) }">
        <div class="node-heading"><strong>{{ item.label }}</strong><span>{{ item.scope }}</span></div>
        <p class="node-date">{{ formatDeadline(item) }}</p>
        <p v-if="item.previous" class="node-change">调整前 {{ formatDeadline(item.previous) }}</p>
        <blockquote v-if="item.evidence?.quote">{{ item.evidence.quote }}</blockquote>
        <div class="node-actions">
          <span v-if="competition.is_demo">合成公告依据</span>
          <a v-else :href="item.source_url" target="_blank" rel="noopener noreferrer">查看节点原文 ↗</a>
          <button v-if="canEdit && item.editable" type="button" class="text-button" :disabled="busy" @click="edit(item)">演示调整{{ item.label }}</button>
        </div>
      </li>
    </ol>
    <form v-if="editing" class="node-editor" @submit.prevent="publish">
      <h4>调整{{ editing.label }}</h4>
      <label>时间精度<select v-model="draft.precision" :disabled="busy"><option value="datetime">精确时刻</option><option value="date">仅日期</option><option value="unknown">时间待公布</option></select></label>
      <label v-if="draft.precision === 'datetime'">新时间（北京时间）<input v-model="draft.at" type="datetime-local" required :disabled="busy" /></label>
      <label v-else-if="draft.precision === 'date'">新日期<input v-model="draft.date" type="date" required :disabled="busy" /></label>
      <label>调整依据<textarea v-model="draft.reason" minlength="5" maxlength="500" rows="2" required placeholder="说明哪份模拟公告调整了时间" :disabled="busy"></textarea></label>
      <p v-if="error" class="login-error" role="alert">{{ error }}</p>
      <div class="node-editor-actions">
        <button class="button button-outline" type="button" :disabled="busy" @click="editing = null">取消</button>
        <button class="button button-primary" type="submit" :disabled="busy || draft.reason.trim().length < 5">{{ busy ? '正在更新…' : '发布演示改期' }}</button>
      </div>
    </form>
  </section>
</template>

<style scoped>
.event-timeline { margin: 20px 0; }
.timeline-title, .node-heading, .node-actions { display: flex; flex-wrap: wrap; align-items: baseline; gap: 8px 12px; }
.timeline-title { justify-content: space-between; }
.timeline-title > span, .node-heading span, .node-actions { font-size: 12px; color: #5f7367; }
.event-timeline ol { list-style: none; display: grid; gap: 8px; padding: 0; margin: 10px 0 0; }
.event-timeline li { border: 1px solid #e4eae2; border-left: 3px solid #a6b8a3; padding: 11px 13px; border-radius: 9px; background: #fafbf8; min-width: 0; }
.event-timeline li.highlighted { background: #eef6ee; border-left-color: #287b55; }
.node-date { color: #2e5141; font-weight: 650; font-variant-numeric: tabular-nums; }
.node-change { font-size: 12px; color: #775629; }
.event-timeline blockquote { margin: 5px 0 8px; color: #59685e; font-size: 12px; line-height: 1.6; }
.node-actions { justify-content: space-between; }
.node-editor { display: grid; gap: 10px; background: #f3f7ef; padding: 14px; border-radius: 9px; margin-top: 10px; }
.node-editor h4 { margin: 0; }
.node-editor label { display: grid; gap: 5px; font-size: 12px; font-weight: 600; min-width: 0; }
.node-editor :is(input, select, textarea) { min-width: 0; background: white; border: 1px solid #d4e0d4; color: var(--ink); padding: 8px; border-radius: 6px; font: inherit; }
.node-editor-actions { display: flex; justify-content: flex-end; flex-wrap: wrap; gap: 6px; }
</style>
