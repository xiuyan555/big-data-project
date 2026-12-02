<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref } from 'vue'
import { request, sessionToken } from './api'
import CompetitionCard from './components/CompetitionCard.vue'
import CompetitionTimeline from './components/CompetitionTimeline.vue'
import { matchesDeadline, type DeadlineFilter } from './deadlines'
import CalendarView from './views/CalendarView.vue'
import ProfileView from './views/ProfileView.vue'
import type { CalendarKind } from './calendar'
import type { Competition, DeadlineChange, DeadlineFields, Notification, Profile, Recommendation, Source, Subscription, User } from './types'

const defaultLeadHours = 24
const maximumLeadHours = 720
const view = ref('calendar')
const user = ref<User | null>(null)
const competitions = ref<Competition[]>([])
const calendarCompetitions = ref<Competition[]>([])
const subscriptions = ref<Subscription[]>([])
const notifications = ref<Notification[]>([])
const recommendations = ref<Recommendation[]>([])
const profile = ref<Profile | null>(null)
const sources = ref<Source[]>([])
const status = ref<Record<string, string | number>>({})
const demoMode = ref(false)
const loading = ref(true)
const busy = ref(false)
const error = ref('')
const toast = ref('')
const query = ref('')
const category = ref('全部')
const deadlineFilter = ref<DeadlineFilter>('all')
const now = ref(Date.now())
const selected = ref<Competition | null>(null)
const selectedNode = ref<number | 'schedule' | null>()
const reminderMilestone = ref<number | null>(null)
const leadHours = ref<number | ''>(defaultLeadHours)
const leadInput = ref<HTMLInputElement | null>(null)
const subscriptionMessage = ref('')
const subscriptionError = ref('')
const scheduleError = ref('')
const loginOpen = ref(false)
const loginName = ref('')
const loginPassword = ref('')
let toastTimer: ReturnType<typeof setTimeout> | undefined
let deadlineTimer: ReturnType<typeof setInterval> | undefined

const navItems = computed(() => [
  { key: 'calendar', icon: '▦', title: '竞赛日历' },
  { key: 'discover', icon: '◈', title: '赛事广场' },
  { key: 'recommend', icon: '✦', title: '为你推荐' },
  { key: 'saved', icon: '▧', title: '我的订阅' },
  { key: 'notifications', icon: '◷', title: '通知中心' },
  { key: 'profile', icon: '◉', title: '我的画像' },
  ...(user.value?.role === 'admin' ? [{ key: 'admin', icon: '▤', title: '来源与运行' }] : []),
])
const categories = computed(() => ['全部', ...new Set(competitions.value.map(item => item.category))])
const visible = computed(() => {
  const term = query.value.trim().toLowerCase()
  return competitions.value.filter(item =>
    (category.value === '全部' || item.category === category.value)
    && [item.title, item.summary, item.organizer, ...item.tags].some(value => value.toLowerCase().includes(term))
    && matchesDeadline(item, deadlineFilter.value, now.value),
  )
})
const hasFilters = computed(() => Boolean(query.value.trim()) || category.value !== '全部' || deadlineFilter.value !== 'all')
const unread = computed(() => notifications.value.filter(item => !item.read).length)
const pageTitle = computed(() => navItems.value.find(item => item.key === view.value)?.title ?? '竞赛日历')
const isSubscribed = (id: number) => subscriptions.value.some(item => item.competition.id === id)
const selectedSubscription = computed(() => subscriptions.value.find(item => item.competition.id === selected.value?.id))
const selectedRecommendation = computed(() => recommendations.value.find(item => item.competition.id === selected.value?.id))
const schoolDeadlines = computed(() => (selected.value?.calendar_entries ?? []).filter(entry => entry.kind === 'school_selection'))
const selectedDeadline = computed(() => schoolDeadlines.value.find(entry => entry.id === reminderMilestone.value) ?? selected.value)
const canSubscribe = computed(() => selected.value?.status === 'open' && !!selectedDeadline.value && !deadlinePassed(selectedDeadline.value))
const canEditSchedule = computed(() => demoMode.value && user.value?.role === 'admin' && !!selected.value?.is_demo)
const beijingDate = new Intl.DateTimeFormat('sv-SE', { timeZone: 'Asia/Shanghai', dateStyle: 'short' })

function deadlinePassed(entry: DeadlineFields) {
  if (entry.deadline_precision === 'datetime' && entry.deadline_at) return Date.parse(entry.deadline_at) <= now.value
  if (entry.deadline_precision === 'date' && entry.deadline_date) return entry.deadline_date < beijingDate.format(now.value)
  return false
}

function reminderTarget(item: Subscription) {
  return item.competition.calendar_entries?.find(entry => entry.id === item.milestone_id) ?? item.competition
}

function resetFilters() {
  query.value = ''
  category.value = '全部'
  deadlineFilter.value = 'all'
}
function openDetails(item: Competition, milestoneId?: number | null, kind?: CalendarKind) {
  const saved = subscriptions.value.find(subscription => subscription.competition.id === item.id)
  selected.value = item
  selectedNode.value = kind === 'competition_schedule' && milestoneId === null ? 'schedule' : milestoneId
  const requestedMilestone = item.calendar_entries?.find(entry => entry.id === milestoneId)
  reminderMilestone.value = (milestoneId === null && kind !== 'competition_schedule') || requestedMilestone?.kind === 'school_selection'
    ? milestoneId ?? null : saved?.milestone_id ?? null
  leadHours.value = saved?.lead_hours ?? defaultLeadHours
  subscriptionMessage.value = ''
  subscriptionError.value = ''
  scheduleError.value = ''
}
function closeDetails() {
  if (!busy.value) selected.value = null
}
function openSubscription(item: Competition, milestoneId?: number | null) {
  if (busy.value) return
  openDetails(item, milestoneId)
  if (!user.value) loginOpen.value = true
  else void nextTick(() => leadInput.value?.focus())
}
function showToast(message: string) {
  clearTimeout(toastTimer)
  toast.value = message
  toastTimer = setTimeout(() => { toast.value = '' }, 4500)
}
async function perform(action: () => Promise<void>) {
  if (busy.value) return
  busy.value = true
  error.value = ''
  try { await action() } catch (problem) { error.value = problem instanceof Error ? problem.message : '操作失败，请稍后重试' }
  finally { busy.value = false }
}
async function refreshPrivate() {
  if (!user.value) return
  const [p, subs, notes, recs] = await Promise.all([
    request<Profile>('/me/profile'), request<Subscription[]>('/me/subscriptions'),
    request<Notification[]>('/me/notifications'), request<{ items: Recommendation[] }>('/me/recommendations'),
  ])
  profile.value = p; subscriptions.value = subs; notifications.value = notes; recommendations.value = recs.items
  if (user.value.role === 'admin') {
    ;[sources.value, status.value] = await Promise.all([request<Source[]>('/admin/sources'), request<Record<string, string | number>>('/admin/status')])
  }
}
async function refreshPublic() {
  const [active, calendar] = await Promise.all([
    request<Competition[]>('/competitions'),
    request<Competition[]>('/competitions?include_expired=true'),
  ])
  competitions.value = active
  calendarCompetitions.value = calendar
}
async function signIn(username: string, password: string) {
  const result = await request<{ access_token: string; user: User }>('/auth/login', { method: 'POST', body: JSON.stringify({ username, password }) })
  sessionToken.set(result.access_token); user.value = result.user
  if (view.value === 'admin' && user.value.role !== 'admin') view.value = 'discover'
  await refreshPrivate()
  loginOpen.value = false
  if (selected.value) void nextTick(() => leadInput.value?.focus())
  loginPassword.value = ''
  showToast(`已进入${user.value.role === 'admin' ? '管理员' : '学生'}账号`)
}
function demoLogin(role: 'student' | 'admin') {
  perform(() => signIn(role, role === 'student' ? 'CampusComp-demo-2026!' : 'CampusComp-admin-2026!'))
}
async function logout() {
  await perform(async () => {
    try { await request('/auth/logout', { method: 'POST' }) }
    finally {
      sessionToken.clear(); user.value = null; profile.value = null; subscriptions.value = []
      notifications.value = []; recommendations.value = []; sources.value = []; status.value = {}
      if (view.value === 'admin') view.value = 'calendar'
    }
  })
}
function subscribe(item: Competition) {
  if (!user.value || busy.value || !canSubscribe.value) return
  const hours = leadHours.value
  if (typeof hours !== 'number' || !Number.isInteger(hours) || hours < 1 || hours > maximumLeadHours) {
    subscriptionError.value = `请输入 1 至 ${maximumLeadHours} 之间的整数。`
    return
  }
  subscriptionError.value = ''
  perform(async () => {
    let result: { id: number; reminder_scheduled: boolean; milestone_id: number | null }
    try {
      result = await request('/me/subscriptions', {
        method: 'POST', body: JSON.stringify({ competition_id: item.id, lead_hours: hours, milestone_id: reminderMilestone.value }),
      })
    } catch (problem) {
      subscriptionError.value = problem instanceof Error ? problem.message : '订阅提交失败，请稍后重试。'
      return
    }
    subscriptions.value = [
      ...subscriptions.value.filter(subscription => subscription.id !== result.id),
      { id: result.id, lead_hours: hours, competition: item, milestone_id: result.milestone_id },
    ]
    subscriptionMessage.value = result.reminder_scheduled
      ? `订阅已保存。已安排截止前 ${hours} 小时的站内提醒。`
      : '订阅已保存。暂无可安排的未来精确提醒。'
    showToast(subscriptionMessage.value)
    try {
      await refreshPrivate()
    } catch {
      error.value = '订阅已保存，暂时无法刷新最新个人信息。'
    }
  })
}
function unsubscribe(id: number) {
  perform(async () => { await request(`/me/subscriptions/${id}`, { method: 'DELETE' }); await refreshPrivate(); showToast('已取消订阅和未发送的提醒') })
}
function saveProfile(value: Omit<Profile, 'version'>) {
  perform(async () => { await request('/me/profile', { method: 'PUT', body: JSON.stringify(value) }); await refreshPrivate(); view.value = 'recommend'; showToast('画像已保存，推荐已更新') })
}
function readNote(id: number) {
  perform(async () => { await request(`/me/notifications/${id}/read`, { method: 'POST' }); await refreshPrivate() })
}
function adminAction(path: string) {
  perform(async () => { const result = await request<Record<string, unknown>>(`/admin/${path}`, { method: 'POST' }); await refreshPublic(); await refreshPrivate(); showToast(`处理完成：${JSON.stringify(result)}`) })
}
function publishSchedule(milestoneId: number | null, change: DeadlineChange) {
  if (!selected.value || !canEditSchedule.value) return
  const suffix = milestoneId === null ? 'deadline' : `calendar-entries/${milestoneId}`
  const url = `/admin/competitions/${selected.value.id}/${suffix}`
  scheduleError.value = ''
  perform(async () => {
    try {
      selected.value = await request<Competition>(url, { method: 'PATCH', body: JSON.stringify(change) })
    } catch (problem) {
      scheduleError.value = problem instanceof Error ? problem.message : '调整失败，请稍后重试。'
      return
    }
    await Promise.all([refreshPublic(), refreshPrivate()])
    showToast('改期已发布。订阅提醒已按最新时间核对。')
  })
}

function refreshCalendar() {
  perform(async () => { await Promise.all([refreshPublic(), refreshPrivate()]) })
}
onMounted(async () => {
  deadlineTimer = setInterval(() => { now.value = Date.now() }, 60_000)
  try {
    const health = await request<{ demo_mode: boolean }>('/health')
    demoMode.value = health.demo_mode
    await refreshPublic()
    if (sessionToken.get()) {
      try { user.value = await request<User>('/me'); await refreshPrivate() }
      catch { sessionToken.clear(); user.value = null; error.value = '登录已失效，请重新登录' }
    }
  } catch (problem) { error.value = `未能连接服务。请先启动后端。${problem instanceof Error ? problem.message : ''}` }
  finally { loading.value = false }
})
onUnmounted(() => {
  clearInterval(deadlineTimer)
  clearTimeout(toastTimer)
})
</script>

<template>
  <div class="app-layout">
    <aside class="sidebar">
      <a class="brand" href="#" @click.prevent="view = 'calendar'"><img src="/favicon.svg" alt="" /><div><strong>赛知<span> AI</span></strong><small>CAMPUSCOMP</small></div></a>
      <div class="workspace-label">你的校园竞赛助手</div>
      <nav aria-label="主导航"><button v-for="item in navItems" :key="item.key" :class="['nav-item', { active: view === item.key }]" @click="view = item.key"><span class="nav-icon">{{ item.icon }}</span>{{ item.title }}<b v-if="item.key === 'notifications' && unread">{{ unread }}</b></button></nav>
      <div class="sidebar-note"><span class="tiny-star">✦</span><strong>机会，与你有关。</strong><p>从了解一场比赛，<br />到认真迈出下一步。</p><button @click="view = 'profile'">完善我的画像 <span>↗</span></button></div>
      <div class="sidebar-bottom"><span class="status-dot"></span> 本地基础框架 <span>v0.1</span></div>
    </aside>

    <main class="main-area">
      <header class="topbar"><div class="breadcrumb">工作台 <span>/</span> <strong>{{ pageTitle }}</strong></div><div class="account-actions"><template v-if="user"><span class="avatar">{{ user.role === 'admin' ? '管' : '学' }}</span><span>{{ user.username }}</span><button class="text-button" :disabled="busy" @click="logout">退出</button></template><template v-else><span class="guest-hint">先浏览，再找到适合你的方向</span><button class="button button-outline" @click="loginOpen = true">登录</button></template></div></header>
      <div class="page-content">
        <div v-if="demoMode" class="demo-banner"><span>演示模式</span> 全部赛事为合成数据，用于团队开发与验收，不提供真实报名。<div class="demo-links"><button :disabled="busy" @click="demoLogin('student')">学生体验</button><button :disabled="busy" @click="demoLogin('admin')">管理员体验</button></div></div>
        <div v-if="error" class="error-banner" role="alert">{{ error }}<button aria-label="关闭错误提示" @click="error = ''">×</button></div>
        <div v-if="loading" class="empty-panel">正在准备赛事信息…</div>

        <CalendarView
          v-else-if="view === 'calendar'"
          :competitions="calendarCompetitions"
          :subscriptions="subscriptions"
          :recommendations="recommendations"
          :signed-in="!!user"
          :loading="busy"
          @detail="openDetails"
          @subscribe="openSubscription"
          @login="loginOpen = true"
          @refresh="refreshCalendar"
        />

        <template v-else-if="view === 'discover'">
          <section class="hero"><div class="hero-copy"><span class="eyebrow">MAKE YOUR NEXT MOVE</span><h1>下一场比赛，<br />找到与你有关的机会。</h1><p>看清报名要求，了解匹配理由，<br class="mobile-only" />让重要的截止时间有迹可循。</p><button class="button button-primary" @click="view = user ? 'recommend' : 'profile'">探索我的推荐 <span>↗</span></button></div><div class="hero-art" aria-hidden="true"><div class="orbit orbit-one"></div><div class="orbit orbit-two"></div><div class="art-spark">✦</div><div class="art-card art-card-one"><span>YOUR NEXT</span><strong>possibility.</strong><i>↗</i></div><div class="art-card art-card-two"><span>⌁</span> 为兴趣找到方向</div><div class="art-dot"></div></div></section>
          <section class="stats-row" aria-label="概览"><div><span>可浏览赛事</span><strong>{{ competitions.length }}<small>场</small></strong><p>已发布的演示赛事</p></div><div><span>我的订阅</span><strong>{{ subscriptions.length }}<small>场</small></strong><p>主动关注，不错过更新</p></div><div><span>未读通知</span><strong>{{ unread }}<small>条</small></strong><p>站内记录，可追踪处理</p></div><div class="stats-tip"><span class="tip-icon">⌁</span><p>先看条件，再看热度。<br /><strong>适合你，才值得投入。</strong></p></div></section>
          <div class="section-heading"><div><span class="eyebrow">EXPLORE COMPETITIONS</span><h2>值得了解的赛事</h2></div><label class="search-box"><span>⌕</span><input v-model="query" aria-label="搜索赛事" placeholder="搜索赛事、方向或关键词" /><kbd>⌕</kbd></label></div>
          <div class="filter-row">
            <button v-for="item in categories" :key="item" :class="{ selected: category === item }" :aria-pressed="category === item" @click="category = item">{{ item }}</button>
            <span>{{ visible.length }} 场赛事</span>
          </div>
          <div class="deadline-tools">
            <label class="deadline-filter">
              <span>报名截止</span>
              <select v-model="deadlineFilter">
                <option value="all">全部时间</option>
                <option :value="7">7 天内截止</option>
                <option :value="30">30 天内截止</option>
                <option value="unconfirmed">截止时刻待确认</option>
              </select>
            </label>
            <button v-if="hasFilters" class="text-button" type="button" @click="resetFilters">清除筛选</button>
          </div>
          <div v-if="visible.length" class="card-grid">
            <CompetitionCard v-for="item in visible" :key="item.id" :competition="item" :subscribed="isSubscribed(item.id)" @detail="openDetails" @subscribe="openSubscription" />
          </div>
          <div v-else class="empty-panel">{{ competitions.length ? '没有符合当前筛选的赛事。' : '暂无可浏览赛事。' }}</div>
        </template>

        <template v-else-if="!user && view !== 'admin'"><section class="empty-panel auth-empty"><span>✦</span><h2>从一份简单画像开始</h2><p>登录后保存技能与兴趣，查看推荐、订阅和站内通知。</p><button v-if="demoMode" class="button button-primary" :disabled="busy" @click="demoLogin('student')">使用学生演示账号</button><button v-else class="button button-primary" @click="loginOpen = true">登录账号</button></section></template>

        <template v-else-if="view === 'recommend'"><div class="section-heading"><div><span class="eyebrow">CURATED FOR YOU</span><h1>为你推荐</h1><p>当前使用可解释规则排序。AI接口预留，尚未调用外部模型。</p></div><button class="button button-outline" @click="view = 'profile'">调整画像 ↗</button></div><div class="info-banner">匹配分用于排序参考；资格信息缺失会单独提示，不代表官方审核通过。</div><div class="card-grid"><div v-for="item in recommendations" :key="item.competition.id" class="recommendation-wrap"><CompetitionCard :competition="item.competition" :score="item.score" :reason="item.reasons.map(reason => reason.text).join('；')" :subscribed="isSubscribed(item.competition.id)" @detail="openDetails" @subscribe="openSubscription" /><div class="recommendation-notes"><strong>{{ item.qualification }}</strong><span>{{ item.warnings[0] }}</span></div></div></div><div v-if="!recommendations.length" class="empty-panel">暂无推荐。请检查画像，或等待新的已核验赛事。</div></template>

        <template v-else-if="view === 'saved'">
          <div class="section-heading"><div><span class="eyebrow">YOUR WATCHLIST</span><h1>我的订阅</h1><p>精确截止时间可生成提前提醒；日期不明确时保留订阅，等待更新。</p></div></div>
          <div v-if="!subscriptions.length" class="empty-panel">还没有订阅赛事。去赛事广场关注一个方向吧。</div>
          <div class="subscription-list">
            <article v-for="item in subscriptions" :key="item.id" class="panel subscription-row">
              <div>
                <span class="eyebrow">{{ item.competition.category }}</span>
                <h3><button class="title-button" @click="openDetails(item.competition)">{{ item.competition.title }}</button></h3>
                <p>{{ item.milestone_id ? '校内选拔' : '主办方报名' }} · 已保存提前量 {{ item.lead_hours }} 小时<span v-if="reminderTarget(item).deadline_precision !== 'datetime'"> · 暂无精确提醒</span></p>
              </div>
              <button class="button button-outline" :disabled="busy" @click="unsubscribe(item.id)">取消订阅</button>
            </article>
          </div>
        </template>

        <template v-else-if="view === 'notifications'"><div class="section-heading"><div><span class="eyebrow">STAY IN THE LOOP</span><h1>通知中心</h1><p>这里的“已记录”表示站内消息已保存，不表示邮件已送达。</p></div><button class="button button-outline" :disabled="busy" @click="perform(refreshPrivate)">刷新</button></div><div v-if="!notifications.length" class="empty-panel">暂无通知。订阅确认和后续提醒会保存在这里。</div><article v-for="item in notifications" :key="item.id" :class="['panel', 'notification-row', { unread: !item.read }]"><div class="notification-symbol">{{ item.kind === 'change' ? '↻' : '◷' }}</div><div><h3>{{ item.title }} <span>{{ item.read ? '已读' : '未读' }}</span></h3><p>{{ item.body }}</p><small>站内已记录 · {{ new Date(item.created_at).toLocaleString('zh-CN', { timeZone: 'Asia/Shanghai' }) }}</small></div><button v-if="!item.read" class="text-button" :disabled="busy" @click="readNote(item.id)">标为已读</button></article></template>

        <ProfileView v-else-if="view === 'profile' && profile" :key="`${user?.id}-${profile.version}`" :profile="profile" :saving="busy" @save="saveProfile" />

        <template v-else-if="view === 'admin' && user?.role === 'admin'"><div class="section-heading"><div><span class="eyebrow">SOURCE & OPERATIONS</span><h1>来源与运行</h1><p>真实网络采集默认关闭；合成数据仅从本地文件导入。</p></div></div><div class="admin-actions"><button class="button button-primary" :disabled="busy" @click="adminAction('import-fixtures')">重新导入演示通知</button><button class="button button-outline" :disabled="busy" @click="adminAction('run-cycle')">处理到期提醒</button><button v-if="demoMode" class="button button-outline" :disabled="busy" @click="adminAction('demo-trigger')">提前处理一条演示提醒</button></div><div class="panel source-panel" v-for="source in sources" :key="source.id"><span class="source-state">{{ source.network_enabled ? '网络已启用' : '网络采集关闭' }}</span><h3>{{ source.name }}</h3><p>{{ source.base_url }}</p><small>策略：{{ source.policy_status }} · 调度间隔：{{ source.interval_seconds }}秒</small></div><div class="panel system-status"><h3>运行状态</h3><dl><template v-for="(value, key) in status" :key="key"><dt>{{ key }}</dt><dd>{{ value }}</dd></template></dl></div><div class="info-banner">演示流程：学生账号订阅 → 管理员提前处理一条演示提醒 → 切回学生账号查看通知。</div></template>

        <footer class="page-footer"><span>赛知 CampusComp AI</span><span>来源可追溯 · 推荐有依据 · 提醒有记录</span></footer>
      </div>
    </main>

    <div v-if="selected && !loginOpen" class="modal-backdrop" @click.self="closeDetails" @keydown.esc="closeDetails">
      <section class="modal detail-modal" role="dialog" aria-modal="true" aria-labelledby="detail-title" tabindex="-1">
        <button class="modal-close" aria-label="关闭赛事详情" :disabled="busy" @click="closeDetails">×</button>
        <span class="eyebrow">{{ selected.category }} · {{ selected.is_demo ? '合成演示' : '已核验赛事' }}</span>
        <h2 id="detail-title">{{ selected.title }}</h2>
        <p>{{ selected.summary }}</p>
        <dl class="detail-facts">
          <dt>主办方</dt><dd>{{ selected.organizer }}</dd>
          <dt>培养层次</dt><dd>{{ selected.allowed_levels.join('、') || '待确认' }}</dd>
          <dt>专业限制</dt><dd>{{ selected.allowed_majors.join('、') || '未列出限制，请核对原文' }}</dd>
          <template v-if="selected.allowed_school"><dt>适用学校</dt><dd>{{ selected.allowed_school }}</dd></template>
          <dt>公告版本</dt><dd>第 {{ selected.version }} 版</dd>
        </dl>
        <div v-if="selectedRecommendation" class="info-banner detail-recommendation">
          <strong>{{ selectedRecommendation.qualification }}</strong>
          <p v-if="selectedRecommendation.reasons.length">推荐理由：{{ selectedRecommendation.reasons[0]?.text }}</p>
          <p v-if="selectedRecommendation.warnings.length">{{ selectedRecommendation.warnings[0] }}</p>
        </div>
        <CompetitionTimeline
          :competition="selected"
          :selected-key="selectedNode"
          :can-edit="canEditSchedule"
          :busy="busy"
          :error="scheduleError"
          @publish="publishSchedule"
        />
        <h3>来源证据</h3>
        <template v-for="(evidence, key) in selected.evidence" :key="key">
          <div v-if="key !== 'deadline'" class="evidence-block"><blockquote>{{ evidence.quote }}</blockquote></div>
        </template>
        <p class="source-url">{{ selected.is_demo ? '演示占位地址（非报名入口）' : '来源地址' }}<br /><code v-if="selected.is_demo">{{ selected.source_url }}</code><a v-else :href="selected.source_url" target="_blank" rel="noopener noreferrer">查看原始通知 ↗</a></p>
        <p v-if="selectedSubscription" class="subscription-feedback" role="status">{{ subscriptionMessage || `已订阅。已保存提前量 ${selectedSubscription.lead_hours} 小时。` }}</p>
        <form v-if="user && selected.status === 'open' && (canSubscribe || schoolDeadlines.length)" class="subscription-form" @submit.prevent="subscribe(selected)">
          <label v-if="schoolDeadlines.length">
            <span>提醒事项</span>
            <select v-model="reminderMilestone" :disabled="busy" @change="subscriptionError = ''">
              <option :value="null" :disabled="deadlinePassed(selected)">主办方报名截止</option>
              <option v-for="entry in schoolDeadlines" :key="entry.id" :value="entry.id" :disabled="deadlinePassed(entry)">{{ entry.label }} · {{ entry.scope }}</option>
            </select>
          </label>
          <label>
            <span>提醒提前量（小时）</span>
            <input ref="leadInput" v-model="leadHours" type="number" inputmode="numeric" min="1" :max="maximumLeadHours" step="1" required :disabled="busy" aria-describedby="lead-hours-help" />
          </label>
          <button type="submit" class="button button-primary" :disabled="busy || !canSubscribe">{{ busy ? '正在保存…' : selectedSubscription ? '保存提醒设置' : '订阅此赛事提醒' }}</button>
          <small id="lead-hours-help">可填写 1 至 {{ maximumLeadHours }} 小时的整数。截止时刻不明确或提醒时刻已过时，仅保存订阅。</small>
          <small v-if="!canSubscribe">所选事项已截止，请选择另一个可订阅的截止事项。</small>
          <p v-if="subscriptionError" class="login-error" role="alert">{{ subscriptionError }}</p>
        </form>
        <button v-else-if="!user && canSubscribe" class="button button-primary" @click="loginOpen = true">登录后订阅</button>
      </section>
    </div>

    <div v-if="loginOpen" class="modal-backdrop" @click.self="loginOpen = false"><section class="modal login-modal" role="dialog" aria-modal="true" aria-labelledby="login-title"><button class="modal-close" aria-label="关闭登录" @click="loginOpen = false">×</button><span class="eyebrow">WELCOME TO CAMPUSCOMP</span><h2 id="login-title">登录赛知</h2><form class="login-form" @submit.prevent="perform(() => signIn(loginName, loginPassword))"><label>用户名<input v-model="loginName" autocomplete="username" required /></label><label>密码<input v-model="loginPassword" type="password" autocomplete="current-password" required /></label><button class="button button-primary" :disabled="busy">{{ busy ? '登录中…' : '登录' }}</button></form><p v-if="demoMode" class="login-demo-hint">先体验：<button class="text-button" :disabled="busy" @click="demoLogin('student')">学生演示账号 ↗</button></p><p v-if="error" class="login-error" role="alert">{{ error }}</p></section></div>
    <div v-if="toast" class="toast" role="status">✓ {{ toast }}</div>
  </div>
</template>
