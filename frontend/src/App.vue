<script setup lang="ts">
import { computed, defineAsyncComponent, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { api, ApiError, setCsrf } from './api'
import { unionSelection } from './types'
import { displayRoleName } from './roles'
import type { BatchDetail, CardContext, DeliveryStatusFilter, Directory, HistoryItem, Person, Preset, Preview, User } from './types'
import PersonMultiSelect from './components/PersonMultiSelect.vue'
import CardPreview from './components/CardPreview.vue'
import EmployeeAvatar from './components/EmployeeAvatar.vue'
import PermissionsPanel from './components/PermissionsPanel.vue'
import SendingHistory from './components/SendingHistory.vue'
import ScoreLedger from './components/ScoreLedger.vue'
import BatchResultDialog from './components/BatchResultDialog.vue'
import RecipientLists from './components/RecipientLists.vue'
import RecipientRangeEditor from './components/RecipientRangeEditor.vue'
import RecipientPresetSelect from './components/RecipientPresetSelect.vue'
import AccessDenied from './components/AccessDenied.vue'
import OperationManual from './components/OperationManual.vue'

const TableSyncPanel = defineAsyncComponent(() => import('./components/TableSyncPanel.vue'))
const props = defineProps<{ initialUser: User }>()
const emit = defineEmits<{ ready: []; sessionEnd: [error?: unknown] }>()
const logoUrl = '/logo.svg?v=badge'
const user = ref<User | null>(null)
const ready = ref(false)
const page = ref<'console' | 'lists' | 'history' | 'ledger' | 'admin' | 'table-sync' | 'guide' | 'no-access'>('console')
const directory = ref<Directory>({ people: [], departments: [], last_sync_at: null, last_sync_error: null, sync_requested: false })
const totals = ref<Record<string, number>>({})
const month = ref('')
const targets = ref<string[]>([])
const recipients = ref(unionSelection())
const operation = ref<'plus' | 'minus'>('plus')
const points = ref(5)
const reason = ref('')
function stepPoints(step: number) {
  const current = Number.isInteger(points.value) ? points.value : 0
  points.value = Math.min(2_000_000_000, Math.max(1, current + step))
}
const overrides = ref<Record<string, string>>({})
const editingTotal = ref(false)
const preview = ref<Preview | null>(null)
const previewLoading = ref(false)
const previewError = ref('')
const previewPersonId = ref('')
const confirmation = ref(false)
const idempotency = ref('')
const busy = ref(false)
const loadingPage = ref(false)
const error = ref('')
const notice = ref('')
const presets = ref<Preset[]>([])
const presetId = ref('')
const rangeDialog = ref(false)
const rangeDraft = ref(unionSelection())
const rangeReady = ref(false)
const rangeClose = ref<HTMLButtonElement | null>(null)
const recipientsResolving = ref(false)
const resolvedRecipients = ref<Person[]>([])
const recipientWarnings = ref<string[]>([])
const hasRecipientSelection = computed(() => !!presetId.value || !!recipients.value.department_ids?.length ||
  recipients.value.levels.some(ids => ids.length > 0) || recipients.value.person_ids.length > 0 || recipients.value.extra_ids.length > 0)
const recipientEditLabel = computed(() => presetId.value ? '调整名单' : hasRecipientSelection.value ? '编辑名单' : '临时选人')
const history = ref<HistoryItem[]>([])
const historyTotal = ref(0)
const historyPage = ref(1)
const loadingHistory = ref(false)
const detail = ref<BatchDetail | null>(null)
type Balances = { month: string; totals: Record<string, number>; versions?: Record<string, number> }
const recallConfirmation = ref<{ batchId: string; count: number; names: string } | null>(null)
const clock = ref(Date.now())
const confirmSend = ref<HTMLButtonElement | null>(null)
const recallSend = ref<HTMLButtonElement | null>(null)
const detailPanel = ref<InstanceType<typeof BatchResultDialog> | null>(null)
let timer: ReturnType<typeof setInterval> | undefined
let resolveTimer: ReturnType<typeof setTimeout> | undefined
let resolveSequence = 0
let detailSequence = 0
let detailRequest: AbortController | undefined
let historySequence = 0
let pageRequest: AbortController | undefined
let previewTimer: ReturnType<typeof setTimeout> | undefined
let previewRequest: AbortController | undefined
let cancellationBalanceVersion = 0
let refreshedCancellationBalanceVersion = 0

function cancelPreview() {
  clearTimeout(previewTimer)
  previewTimer = undefined
  const request = previewRequest
  previewRequest = undefined
  previewLoading.value = false
  request?.abort()
}
function invalidatePreview() {
  cancelPreview()
  preview.value = null; confirmation.value = false; idempotency.value = ''; previewError.value = ''
}

function cancelPageLoad() {
  pageRequest?.abort()
  pageRequest = undefined
  loadingPage.value = false
  ++historySequence
  loadingHistory.value = false
}

const authorized = computed(() => user.value?.status === 'active' && user.value.can_access_system)
const can = (permission: string) => !!user.value?.permissions.includes(permission as User['permissions'][number])
function defaultPage(): typeof page.value {
  if (!authorized.value) return 'no-access'
  if (can('adjustments.write')) return 'console'
  if (can('history.read')) return 'history'
  if (can('ledgers.read')) return 'ledger'
  return user.value?.can_manage ? 'admin' : 'no-access'
}
function allowedPage(value: typeof page.value) {
  return authorized.value && (value === 'lists' || value === 'guide' || (value === 'admin' || value === 'table-sync') && user.value?.can_manage ||
    value === 'console' && can('adjustments.write') || value === 'history' && can('history.read') || value === 'ledger' && can('ledgers.read'))
}
async function refreshIdentity(signal?: AbortSignal) {
  const current = await api<User>('/auth/me', 'GET', undefined, signal)
  if (!signal?.aborted && user.value) applyIdentity(current)
}
function applyIdentity(current: User) {
  const previous = user.value
  user.value = current; setCsrf(current.csrf_token)
  if (previous && JSON.stringify([previous.role, previous.permissions, previous.history_scope, previous.ledger_scope, previous.ledger_department_ids, previous.status, previous.can_access_system]) !== JSON.stringify([current.role, current.permissions, current.history_scope, current.ledger_scope, current.ledger_department_ids, current.status, current.can_access_system])) {
    invalidatePreview(); recallConfirmation.value = null
    history.value = []; historyTotal.value = 0; historyPage.value = 1; ++historySequence; loadingHistory.value = false; closeDetail(); totals.value = {}
  }
  if (!authorized.value) {
    clearTimeout(resolveTimer); ++resolveSequence; invalidatePreview()
    rangeDialog.value = false; rangeReady.value = false; preview.value = null; confirmation.value = false; recallConfirmation.value = null; closeDetail()
    targets.value = []; overrides.value = {}; reason.value = ''; presetId.value = ''; presets.value = []
    directory.value = { people: [], departments: [], last_sync_at: null, last_sync_error: null, sync_requested: false }
    recipients.value = unionSelection(); resolvedRecipients.value = []; recipientWarnings.value = []; recipientsResolving.value = false
    totals.value = {}; month.value = ''; history.value = []; historyTotal.value = 0; ++historySequence
  }
  if (!allowedPage(page.value)) page.value = defaultPage()
}
let permissionRefresh: Promise<void> | undefined
function leaveWorkspace(error?: unknown) {
  if (!user.value) return
  invalidatePreview(); user.value = null; setCsrf(''); closeDetail()
  emit('sessionEnd', error)
}
function permissionsDenied() {
  if (!permissionRefresh) permissionRefresh = refreshIdentity().catch(leaveWorkspace).finally(() => { permissionRefresh = undefined })
  return permissionRefresh
}
async function permissionsChanged() { await switchPage(page.value) }
const delta = computed(() => operation.value === 'plus' ? points.value : -points.value)
const targetIds = computed(() => [...new Set(targets.value)])
const selectedPeople = computed(() => directory.value.people.filter(p => targetIds.value.includes(p.id)))
const targetWarnings = computed(() => targetIds.value.flatMap(id => {
  const person = directory.value.people.find(p => p.id === id)
  return person?.status === 'active' ? [] : [`${person?.name ?? '已选人员'}当前不可用，请移除后重新选择。`]
}))
const validPreview = computed(() => !previewLoading.value && preview.value && new Date(preview.value.expires_at).getTime() > clock.value)
const activeRow = computed(() => preview.value?.rows.find(row => row.person.id === draftPerson.value?.id) ?? preview.value?.rows[0])
const draftPerson = computed(() => selectedPeople.value.find(person => person.id === previewPersonId.value) ?? selectedPeople.value[0])
const totalErrors = computed(() => Object.fromEntries(selectedPeople.value.flatMap(person => {
  const value = overrides.value[person.id]
  if (value === undefined) return []
  const total = Number(value)
  return !value.trim() || !Number.isInteger(total) || Math.abs(total) > 2_000_000_000
    ? [[person.id, `请为${person.name}填写有效的整数总分。`]] : []
})))
const totalWarnings = computed<string[]>(() => Object.values(totalErrors.value))
const draftContext = computed<CardContext | null>(() => {
  const person = draftPerson.value
  if (!person) return null
  return { person_name: person.name, person_open_id: person.open_id, delta: delta.value,
    department: [...new Set(person.paths.map(path => path.names.join(' / ')).filter(Boolean))].sort().join('；') || '直属企业',
    total: overrides.value[person.id] !== undefined && !totalErrors.value[person.id]
      ? Number(overrides.value[person.id]) : (totals.value[person.id] ?? 60) + delta.value,
    reason: reason.value || '待填写', operator_name: user.value?.name ?? '', month: month.value,
    time: '', operation: operation.value === 'plus' ? '加分' : '扣分' }
})
const cardContext = computed(() => activeRow.value?.context ?? draftContext.value)
const cardPerson = computed(() => activeRow.value?.person ?? draftPerson.value)
const previewRecipients = computed(() => preview.value?.recipients ?? resolvedRecipients.value)
const previewMessageCount = computed(() => preview.value?.message_count ?? selectedPeople.value.length * resolvedRecipients.value.length)
watch(targetIds, ids => {
  for (const id of Object.keys(overrides.value)) if (!ids.includes(id)) delete overrides.value[id]
})
watch(selectedPeople, people => {
  if (!people.some(person => person.id === previewPersonId.value)) previewPersonId.value = people[0]?.id ?? ''
})
const timeLabel = (value: string | null) => value ? new Date(value).toLocaleString('zh-CN', { timeZone: 'Asia/Shanghai', hour12: false }) : '尚未同步'

async function action(fn: () => Promise<void>) {
  if (busy.value) return
  cancelPreview()
  cancelPageLoad()
  busy.value = true; error.value = ''; notice.value = ''
  try { await fn() } catch (e) { error.value = e instanceof Error ? e.message : '操作失败' } finally { busy.value = false }
}
function onKeydown(event: KeyboardEvent) {
  if (event.key !== 'Escape' || busy.value) return
  if (rangeDialog.value) rangeDialog.value = false
  else if (recallConfirmation.value) recallConfirmation.value = null
  else if (detail.value) closeDetail()
  else if (confirmation.value) confirmation.value = false
}
let modalOpener: HTMLElement | null = null
function captureOpener() { const active = document.activeElement; if (active instanceof HTMLElement) modalOpener = active }
function restoreOpener() { if (modalOpener?.isConnected) modalOpener.focus() }
watch(confirmation, async (value) => {
  if (value) { captureOpener(); await nextTick(); confirmSend.value?.focus() }
  else restoreOpener()
})
let recallOpener: HTMLElement | null = null
watch(recallConfirmation, async (value) => {
  if (value) { const active = document.activeElement; recallOpener = active instanceof HTMLElement ? active : null; await nextTick(); recallSend.value?.focus() }
  else { await nextTick(); if (recallOpener?.isConnected) recallOpener.focus({ preventScroll: true }) }
})
watch([() => !!detail.value, busy], async ([open, working], [wasOpen]) => {
  if (open && !wasOpen) captureOpener()
  await nextTick()
  if (open && !working && (!wasOpen || document.activeElement === document.body)) detailPanel.value?.focusClose()
  else if (!open && wasOpen) restoreOpener()
})
watch(rangeDialog, async (value) => {
  if (value) { captureOpener(); await nextTick(); rangeClose.value?.focus() }
  else { await nextTick(); restoreOpener() }
})
async function refresh(signal?: AbortSignal) {
  if (!authorized.value) return
  const cancellationVersion = cancellationBalanceVersion
  const [data, balances, configs] = await Promise.all([api<Directory>('/directory', 'GET', undefined, signal), can('adjustments.write') ? api<Balances>('/balances', 'GET', undefined, signal) : Promise.resolve(null), api<Preset[]>('/presets', 'GET', undefined, signal)])
  if (signal?.aborted || !authorized.value) return
  directory.value = data
  if (balances) { applyBalances(balances); refreshedCancellationBalanceVersion = cancellationVersion }
  presets.value = configs
  if (presetId.value) {
    if (!configs.some(p => p.id === presetId.value)) { presetId.value = ''; notice.value = '原发送名单已删除，请重新选择。' }
    loadPreset()
  }
}
function applyBalances(balances: Balances) {
  const interrupted = !!previewRequest
  if (interrupted) invalidatePreview()
  if (preview.value && (preview.value.month !== balances.month || preview.value.rows.some(row =>
    balances.versions ? row.balance_version !== (balances.versions[row.person.id] ?? 0)
      : row.before_total !== (balances.totals[row.person.id] ?? 60)))) {
    invalidatePreview()
    notice.value = '积分已变化，请更新预览后再发送。'
  }
  totals.value = balances.totals; month.value = balances.month
  if (interrupted) schedulePreview()
}
let cancellationBalanceRefresh: Promise<void> | undefined
function refreshCancellationBalances(changed = false) {
  if (changed) ++cancellationBalanceVersion
  if (!can('adjustments.write') || cancellationBalanceVersion === refreshedCancellationBalanceVersion) return Promise.resolve()
  if (!cancellationBalanceRefresh) {
    const employeeId = user.value?.id
    const cancellationVersion = cancellationBalanceVersion
    cancellationBalanceRefresh = api<Balances>('/balances').then(balances => {
      if (user.value?.id === employeeId && can('adjustments.write')) {
        applyBalances(balances)
        refreshedCancellationBalanceVersion = cancellationVersion
      }
    }).finally(() => { cancellationBalanceRefresh = undefined })
  }
  return cancellationBalanceRefresh
}
async function initialize(initialUser?: User) {
  try {
    if (initialUser) applyIdentity(initialUser)
    else await refreshIdentity()
    if (authorized.value) {
      if (page.value === 'history') await loadHistory()
      else await refresh()
    }
  } catch (e) {
    if (e instanceof ApiError && e.status === 401) {
      leaveWorkspace(e)
      return
    }
    error.value = e instanceof Error ? e.message : '加载失败'
  }
  if (!ready.value && user.value) {
    ready.value = true
    emit('ready')
  }
}
onMounted(() => {
  window.addEventListener('keydown', onKeydown)
  window.addEventListener('permissions-denied', permissionsDenied)
  void initialize(props.initialUser)
  timer = setInterval(() => {
    clock.value = Date.now()
    if (!document.hidden && !busy.value && !recallConfirmation.value) {
      if (cancellationBalanceVersion !== refreshedCancellationBalanceVersion) void refreshCancellationBalances().catch(() => {})
      if (detail.value && (detail.value.statuses.pending || detail.value.statuses.sending || detail.value.recall_statuses?.pending || detail.value.recall_statuses?.recalling)) void loadDetail(detail.value.id, detail.value.page, true).catch(() => {})
      if (page.value === 'history' && !loadingPage.value && !loadingHistory.value && history.value.some(item => item.recall_statuses?.pending || item.recall_statuses?.recalling)) void loadHistory().catch(() => {})
    }
  }, 3000)
})
const submitHint = computed(() => {
  if (busy.value) return '正在处理…'
  if (loadingPage.value) return '正在加载…'
  if (!selectedPeople.value.length) return '请先选择记分对象'
  if (targetWarnings.value.length) return '请移除不可用的加减分对象'
  if (totalWarnings.value.length) return '请检查手动总分'
  if (!reason.value.trim()) return '请填写原因'
  if (recipientWarnings.value.length) return '通知范围存在冲突,请先处理'
  if (recipientsResolving.value) return '正在解析通知范围…'
  if (!resolvedRecipients.value.length) return '请选择通知范围'
  return ''
})
const noticeBar = ref<HTMLElement | null>(null)
const noticePaused = ref(false)
let noticeTimer: ReturnType<typeof setTimeout> | undefined
watch(notice, async (value) => {
  clearTimeout(noticeTimer)
  if (!value) return
  await nextTick()
  noticeBar.value?.scrollIntoView({ behavior: 'smooth', block: 'nearest' })
  if (!noticePaused.value) noticeTimer = setTimeout(() => { notice.value = '' }, 5000)
})
function pauseNotice() { noticePaused.value = true; clearTimeout(noticeTimer) }
function resumeNotice() { noticePaused.value = false; if (notice.value) noticeTimer = setTimeout(() => { notice.value = '' }, 5000) }
onUnmounted(() => { cancelPreview(); cancelPageLoad(); closeDetail(); window.removeEventListener('keydown', onKeydown); window.removeEventListener('permissions-denied', permissionsDenied); clearInterval(timer); clearTimeout(resolveTimer); clearTimeout(noticeTimer) })
const previewReady = computed(() => authorized.value && page.value === 'console' && can('adjustments.write') && !busy.value && !loadingPage.value && !editingTotal.value && !recipientsResolving.value && !rangeDialog.value && !detail.value && !confirmation.value && !recallConfirmation.value && selectedPeople.value.length > 0 && !targetWarnings.value.length && !totalWarnings.value.length && reason.value.trim().length > 0 && resolvedRecipients.value.length > 0 && !recipientWarnings.value.length)
function schedulePreview() {
  clearTimeout(previewTimer)
  if (previewReady.value && !preview.value && !previewLoading.value && !previewError.value) {
    previewTimer = setTimeout(() => { previewTimer = undefined; void makePreview() }, 600)
  }
}
watch([targets, targetWarnings, recipients, operation, points, reason, overrides, resolvedRecipients, recipientWarnings, recipientsResolving], () => {
  invalidatePreview()
  schedulePreview()
}, { deep: true })
watch(previewReady, value => {
  if (value) schedulePreview()
  else cancelPreview()
})
watch([recipients, directory], () => {
  clearTimeout(resolveTimer); const sequence = ++resolveSequence
  if (!authorized.value) { recipientsResolving.value = false; return }
  recipientsResolving.value = true
  resolveTimer = setTimeout(async () => {
    if (!authorized.value) return
    try { const result = await api<{ people: Person[]; warnings: string[] }>('/ranges/resolve', 'POST', recipients.value); if (sequence === resolveSequence) { resolvedRecipients.value = result.people; recipientWarnings.value = result.warnings } }
    catch (e) { if (sequence === resolveSequence) { resolvedRecipients.value = []; recipientWarnings.value = [e instanceof Error ? e.message : '范围解析失败'] } }
    finally { if (sequence === resolveSequence) recipientsResolving.value = false }
  }, 150)
}, { deep: true })

function updateTotal(value: string) {
  if (cardPerson.value && !busy.value && !loadingPage.value) overrides.value[cardPerson.value.id] = value
}
function resetTotal() {
  if (cardPerson.value && !busy.value && !loadingPage.value) delete overrides.value[cardPerson.value.id]
}
async function makePreview() {
  if (!previewReady.value || previewLoading.value) return
  invalidatePreview()
  if (!Number.isInteger(points.value) || points.value <= 0) { previewError.value = '请输入正整数分值'; return }
  const request = new AbortController()
  previewRequest = request; previewLoading.value = true
  try {
    const values: Record<string, number> = {}
    targetIds.value.forEach(id => { if (overrides.value[id] !== undefined) values[id] = Number(overrides.value[id]) })
    const result = await api<Preview>('/adjustments/preview', 'POST', { person_ids: targetIds.value, operation: operation.value, points: points.value, reason: reason.value, overrides: values, recipients: recipients.value }, request.signal)
    if (request.signal.aborted || previewRequest !== request || !previewReady.value) return
    preview.value = result
    idempotency.value = crypto.randomUUID()
  } catch (e) {
    if (!request.signal.aborted && previewRequest === request) previewError.value = e instanceof ApiError && e.status === 408 ? '预览生成超时，请重试。' : e instanceof Error ? e.message : '预览生成失败，请重试。'
  } finally {
    if (previewRequest === request) { previewRequest = undefined; previewLoading.value = false }
  }
}
async function commit() {
  if (busy.value || loadingPage.value || !authorized.value || !can('adjustments.write') || !confirmation.value || !preview.value || !validPreview.value || !idempotency.value || new Date(preview.value.expires_at).getTime() <= Date.now()) return
  const body = { preview_token: preview.value.preview_token, idempotency_key: idempotency.value }
  await action(async () => {
    const result = await api<{ id: string }>('/adjustments', 'POST', body)
    confirmation.value = false; preview.value = null; targets.value = []; overrides.value = {}; reason.value = ''
    if (can('history.read')) await loadDetail(result.id); await refresh(); notice.value = '积分已记账，通知正在发送。'
  })
}
function loadPreset() {
  const preset = presets.value.find(p => p.id === presetId.value)
  recipients.value = preset ? JSON.parse(JSON.stringify(preset.selection)) : unionSelection()
}
function savedPreset(saved: Preset) {
  presets.value = [saved, ...presets.value.filter(p => p.id !== saved.id)]
  if (presetId.value === saved.id) loadPreset()
}
function deletedPreset(id: string) {
  presets.value = presets.value.filter(p => p.id !== id)
  if (presetId.value === id) { presetId.value = ''; loadPreset() }
}
function editRange() {
  rangeDraft.value = JSON.parse(JSON.stringify(recipients.value)); rangeReady.value = false; rangeDialog.value = true
}
function applyRange() {
  if (!rangeReady.value || busy.value) return
  presetId.value = ''; recipients.value = JSON.parse(JSON.stringify(rangeDraft.value)); rangeDialog.value = false
}
function clearRecipientRange() { presetId.value = ''; recipients.value = unionSelection() }
type HistoryPage = { items: HistoryItem[]; total: number; page: number }
function fetchHistory(selectedPage: number, signal?: AbortSignal) {
  // The active list request clears protected rows before refreshing permissions itself.
  return api<HistoryPage>('/adjustments?page=' + selectedPage, 'GET', undefined, signal, { notifyOnForbidden: false })
}
async function loadHistory(selectedPage = historyPage.value, signal?: AbortSignal, verifyIdentity = false): Promise<void> {
  const sequence = ++historySequence
  loadingHistory.value = true
  try {
    const [result, identity] = await Promise.all([fetchHistory(selectedPage, signal),
      verifyIdentity ? api<User>('/auth/me', 'GET', undefined, signal) : null])
    if (signal?.aborted || sequence !== historySequence) return
    if (identity) {
      applyIdentity(identity)
      if (!allowedPage('history')) return
      // A result started under the previous grant must never be shown under a new grant.
      if (sequence !== historySequence) return await loadHistory(1, signal)
    }
    const lastPage = Math.max(1, Math.ceil(result.total / 20))
    if (selectedPage > lastPage) {
      history.value = []; historyTotal.value = result.total
      if (result.total) return await loadHistory(lastPage, signal)
    }
    const cancelled = result.items.some(item => history.value.some(previous => previous.id === item.id && previous.cancelled_scores !== item.cancelled_scores))
    history.value = result.items; historyTotal.value = result.total; historyPage.value = Math.min(result.page, lastPage)
    if (cancelled) await refreshCancellationBalances(true)
  } catch (e) {
    if (signal?.aborted || sequence !== historySequence) return
    if (e instanceof ApiError && e.status === 401) leaveWorkspace(e)
    else if (e instanceof ApiError && e.status === 403) {
      history.value = []; historyTotal.value = 0; historyPage.value = 1
      recallConfirmation.value = null; closeDetail()
      await permissionsDenied()
    } else throw e
  } finally { if (sequence === historySequence) loadingHistory.value = false }
}
async function loadDetail(id: string, selectedPage = 1, polling = false, deliveryStatus: DeliveryStatusFilter = detail.value?.id === id ? detail.value.delivery_status : 'all') {
  if (polling && detailRequest) return
  detailRequest?.abort()
  const request = new AbortController()
  detailRequest = request
  const sequence = ++detailSequence
  try {
    const result = await api<BatchDetail>(`/adjustments/${id}?page=${selectedPage}&delivery_status=${deliveryStatus}`, 'GET', undefined, request.signal)
    if (request.signal.aborted || sequence !== detailSequence || polling && detail.value?.id !== id) return
    const cancelled = detail.value?.id === id && detail.value.cancelled_scores !== result.cancelled_scores
    detail.value = result
    if (cancelled) await refreshCancellationBalances(true)
  } catch (e) {
    if (!request.signal.aborted) {
      if (e instanceof ApiError && e.status === 401) leaveWorkspace(e)
      else throw e
    }
  } finally { if (detailRequest === request) detailRequest = undefined }
}
function closeDetail() { ++detailSequence; detailRequest?.abort(); detailRequest = undefined; detail.value = null }
async function switchPage(value: typeof page.value, selectedPage = historyPage.value) {
  if (busy.value) return
  cancelPageLoad()
  cancelPreview()
  error.value = ''; notice.value = ''
  const request = new AbortController()
  pageRequest = request; loadingPage.value = true
  try {
    if (value === 'history' && allowedPage('history')) {
      const entering = page.value !== 'history'
      if (entering) {
        history.value = []; historyTotal.value = 0
        page.value = 'history'
      }
      await loadHistory(selectedPage, request.signal, entering)
      if (!request.signal.aborted && page.value === 'console') await refresh(request.signal)
      return
    }
    await refreshIdentity(request.signal)
    if (request.signal.aborted) return
    page.value = allowedPage(value) ? value : defaultPage()
    if (page.value === 'history') await loadHistory(1, request.signal)
    else if (page.value !== 'ledger' && page.value !== 'guide' && page.value !== 'table-sync') await refresh(request.signal)
  } catch (e) {
    if (!request.signal.aborted) { error.value = e instanceof Error ? e.message : '加载失败'; request.abort() }
  } finally {
    if (pageRequest === request) { pageRequest = undefined; loadingPage.value = false }
  }
}

async function logout() { await action(async () => { await api('/auth/logout', 'POST'); leaveWorkspace() }) }
async function retry(id: string) { await action(async () => { await api(`/deliveries/${id}/retry`, 'POST'); await loadDetail(detail.value!.id, detail.value!.page); if (page.value === 'history') await loadHistory() }) }
function askBatchRecall(item: HistoryItem | BatchDetail) {
  const names = 'names' in item ? item.names : item.snapshot.rows.map(row => row.person.name)
  recallConfirmation.value = { batchId: item.id, count: item.recall_available, names: names.join('、') }
}
async function confirmRecall() {
  const request = recallConfirmation.value
  if (!request) return
  await action(async () => {
    const result = await api<{ accepted: number }>(`/adjustments/${request.batchId}/recall`, 'POST')
    recallConfirmation.value = null
    if (detail.value?.id === request.batchId) await loadDetail(request.batchId, detail.value.page)
    if (page.value === 'history') await loadHistory()
    notice.value = result.accepted ? `已申请撤回 ${result.accepted} 条卡片。` : '撤回任务已提交或完成。'
  })
}
</script>

<template>
  <div v-if="ready && user" class="page" :class="{ 'access-denied-layout': !authorized, 'permissions-layout': authorized && page === 'admin', 'history-layout': authorized && (page === 'history' || page === 'ledger'), 'manual-layout': authorized && page === 'guide' }" :inert="rangeDialog || !!detail || confirmation || !!recallConfirmation">
    <header class="topbar">
      <a class="brand" href="/"><img class="brand-logo" :src="logoUrl" alt="" width="30" height="30"><span>ORVIBO_员工积分系统</span></a>
      <div v-if="user" class="topbar-right">
        <span v-if="authorized" class="workspace-month" aria-label="当前记分月份">{{ month }}</span>
        <div class="account-panel" aria-label="当前账号">
          <div class="account-identity">
            <EmployeeAvatar :src="user.avatar_url" :name="user.name" size="small" />
            <div class="account-details"><strong class="account-name" :title="user.name">{{ user.name }}</strong><span class="account-role">{{ displayRoleName(user.role, user.role_name) }}</span></div>
          </div>
          <div class="account-actions"><button type="button" class="logout-button" :disabled="busy" aria-label="退出登录" title="退出登录" @click="logout"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" aria-hidden="true"><path d="M9 5H5v14h4M14 8l4 4-4 4M9 12h10" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" /></svg><span>退出</span></button></div>
        </div>
      </div>
    </header>
    <div v-if="error" class="feedback error" role="alert">{{ error }}<button type="button" aria-label="关闭提示" @click="error = ''">×</button></div>
    <div v-if="notice" ref="noticeBar" class="feedback success" role="status" @mouseenter="pauseNotice" @mouseleave="resumeNotice">{{ notice }}<button type="button" aria-label="关闭提示" @click="notice = ''">×</button></div>
    <div v-if="user?.demo_mode" class="demo-banner">本地演示 · 使用虚拟人员，通知仅模拟发送</div>
    <AccessDenied v-if="!authorized" :checking="busy" @check="action(initialize)" />
    <template v-else>
      <div class="workspace">
      <nav class="navigation" aria-label="功能导航">
        <button v-if="can('adjustments.write')" type="button" :class="{ active: page === 'console' }" :aria-current="page === 'console' ? 'page' : undefined" :disabled="busy" @click="switchPage('console')"><svg viewBox="0 0 24 24" fill="none" aria-hidden="true"><path d="M4 4h6v6H4zM14 4h6v6h-6zM4 14h6v6H4zM14 14h6v6h-6z" /></svg><span>操作台</span></button>
        <button type="button" :class="{ active: page === 'lists' }" :aria-current="page === 'lists' ? 'page' : undefined" :disabled="busy" @click="switchPage('lists')"><svg viewBox="0 0 24 24" fill="none" aria-hidden="true"><path d="M14 5h6M14 9h6M14 13h6M14 17h6M4 19v-2a4 4 0 0 1 8 0v2" /><circle cx="8" cy="8" r="3" /></svg><span>发送名单</span></button>
        <button v-if="can('history.read')" type="button" :class="{ active: page === 'history' }" :aria-current="page === 'history' ? 'page' : undefined" :disabled="busy" @click="switchPage('history')"><svg viewBox="0 0 24 24" fill="none" aria-hidden="true"><path d="M5 4h11l3 3v13H5zM9 10h6M9 14h6M9 17h4" /></svg><span>发送记录</span></button>
        <button v-if="can('ledgers.read')" type="button" :class="{ active: page === 'ledger' }" :aria-current="page === 'ledger' ? 'page' : undefined" :disabled="busy" @click="switchPage('ledger')"><svg viewBox="0 0 24 24" fill="none" aria-hidden="true"><path d="M5 3h14v18H5zM9 7h6M9 12h6M9 17h6M12 9v6" /></svg><span>积分明细</span></button>
        <button v-if="user.can_manage" type="button" :class="{ active: page === 'admin' }" :aria-current="page === 'admin' ? 'page' : undefined" :disabled="busy" @click="switchPage('admin')"><svg viewBox="0 0 24 24" fill="none" aria-hidden="true"><path d="m12 3 8 3v6c0 4-4 7-8 9-4-2-8-5-8-9V6zM9 12l2 2 4-4" /></svg><span>权限管理</span></button>
        <button v-if="user.can_manage" type="button" :class="{ active: page === 'table-sync' }" :aria-current="page === 'table-sync' ? 'page' : undefined" :disabled="busy" @click="switchPage('table-sync')"><svg viewBox="0 0 24 24" fill="none" aria-hidden="true"><path d="M4 4h13v5M20 20H7v-5M14 6l3 3 3-3M10 18l-3-3-3 3M4 11v5M20 13V8" /></svg><span>名单同步</span></button>
        <button type="button" :class="{ active: page === 'guide' }" :aria-current="page === 'guide' ? 'page' : undefined" :disabled="busy" @click="switchPage('guide')"><svg viewBox="0 0 24 24" fill="none" aria-hidden="true"><path d="M12 5C9 3 6 3 3 4v15c3-1 6-1 9 1 3-2 6-2 9-1V4c-3-1-6-1-9 1Zm0 0v15M6 8h3M6 12h3M15 8h3M15 12h3" /></svg><span>操作手册</span></button>
      </nav>
      <div class="workspace-content">
      <p v-if="loadingPage" class="page-loading" role="status">正在加载…</p>
      <main v-if="page === 'console' && can('adjustments.write')" class="layout">
        <section class="panel" aria-label="积分操作">
          <form class="op-form" @submit.prevent="makePreview"><fieldset class="op-form-body" :disabled="busy || loadingPage">
            <div class="form-section">
              <PersonMultiSelect v-model="targets" :people="directory.people" />
              <p v-for="warning in targetWarnings" :key="warning" class="error-text">{{ warning }}</p>
              <div><div class="field-label">操作类型</div><div class="f-seg"><button type="button" class="opt plus" :class="{ active: operation === 'plus' }" @click="operation = 'plus'">＋ 加分</button><button type="button" class="opt minus" :class="{ active: operation === 'minus' }" @click="operation = 'minus'">－ 扣分</button></div></div>
              <div class="points-control" role="group" aria-label="调整分值">
                <button class="points-jump decrease" type="button" aria-label="分值减少 5" :disabled="points <= 1" @click="stepPoints(-5)">−5</button>
                <div class="points-field">
                  <input id="points" v-model.number="points" aria-label="加减分值" type="number" min="1" max="2000000000" step="1">
                  <div class="points-arrows">
                    <button type="button" aria-label="分值增加 1" :disabled="points >= 2000000000" @click="stepPoints(1)"><svg width="12" height="12" viewBox="0 0 16 16" fill="none" aria-hidden="true"><path d="m4 10 4-4 4 4" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round" /></svg></button>
                    <button type="button" aria-label="分值减少 1" :disabled="points <= 1" @click="stepPoints(-1)"><svg width="12" height="12" viewBox="0 0 16 16" fill="none" aria-hidden="true"><path d="m4 6 4 4 4-4" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round" /></svg></button>
                  </div>
                </div>
                <button class="points-jump increase" type="button" aria-label="分值增加 5" :disabled="points >= 2000000000" @click="stepPoints(5)">+5</button>
              </div>
              <div><label class="field-label" for="reason">原因 <small>必填</small></label><textarea id="reason" v-model="reason" maxlength="2000" rows="3" placeholder="填写原因"></textarea></div>
            </div>
            <div class="form-section recipient-section">
              <div class="recipient-heading"><label class="field-label" for="recipient-preset">发送名单</label><button type="button" class="text-link" @click="switchPage('lists')">维护名单</button></div>
              <div class="recipient-controls">
                <RecipientPresetSelect id="recipient-preset" v-model="presetId" :presets="presets" :directory="directory" :placeholder="!presetId && hasRecipientSelection ? '临时名单' : '选择已有名单'" :disabled="busy || loadingPage" @change="loadPreset" />
                <button type="button" class="recipient-edit" aria-haspopup="dialog" @click="editRange"><svg viewBox="0 0 24 24" fill="none" aria-hidden="true"><circle cx="9" cy="7" r="3" /><path d="M3 20v-2a6 6 0 0 1 12 0v2M19 7v6M16 10h6" /></svg><span>{{ recipientEditLabel }}</span></button>
              </div>
              <div v-if="recipientsResolving" class="recipient-loading" role="status"><span class="recipient-spinner" aria-hidden="true"></span>正在匹配通知名单…</div>
              <div v-else-if="hasRecipientSelection || recipientWarnings.length" class="recipient-status">
                <details v-if="resolvedRecipients.length" class="recipient-fold">
                  <summary aria-label="查看通知名单"><span class="recipient-avatars" aria-hidden="true"><EmployeeAvatar v-for="person in resolvedRecipients.slice(0, 3)" :key="person.id" :src="person.avatar_url" :name="person.name" size="tiny" /></span><span class="recipient-count"><b>{{ resolvedRecipients.length }}</b> 位通知对象</span><svg class="recipient-chevron" viewBox="0 0 20 20" fill="none" aria-hidden="true"><path d="m7 4 6 6-6 6" /></svg></summary>
                  <div class="chips recipient-chips"><span v-for="person in resolvedRecipients" :key="person.id" class="chip"><EmployeeAvatar :src="person.avatar_url" :name="person.name" size="tiny" />{{ person.name }}</span></div>
                </details>
                <span v-else class="recipient-empty">暂无可通知人员</span>
                <button type="button" class="recipient-clear" aria-label="清空通知名单" @click="clearRecipientRange">清空</button>
              </div>
              <p v-else class="recipient-empty">尚未选择通知对象</p>
              <p v-for="warning in recipientWarnings" :key="warning" class="error-text">{{ warning }}</p>
            </div>
            <div class="send-summary"><b>{{ selectedPeople.length }}</b> 位记分对象 · <b>{{ resolvedRecipients.length }}</b> 位通知对象 · <b>{{ selectedPeople.length * resolvedRecipients.length }}</b> 条卡片</div>
            <button class="primary-button form-submit preview-update" type="submit" :aria-busy="previewLoading" :disabled="!previewReady || previewLoading">更新预览</button>
            <p v-if="submitHint" class="hint submit-hint" aria-live="polite">{{ submitHint }}</p>
          </fieldset></form>
        </section>
        <aside class="panel preview-panel"><div class="panel-head"><h2 class="panel-title">卡片预览</h2></div>
          <div class="preview-status"><p v-if="previewError" class="error-text" role="alert">{{ previewError }}</p><p v-else class="hint" role="status">{{ previewLoading ? '正在更新预览…' : preview ? validPreview ? '预览已更新' : '预览已过期，请更新预览。' : submitHint || '等待更新预览' }}</p></div>
          <select v-if="selectedPeople.length > 1" v-model="previewPersonId" aria-label="切换卡片预览人员"><option v-for="person in selectedPeople" :key="person.id" :value="person.id">{{ person.name }}</option></select>
          <CardPreview v-if="cardContext && cardPerson" :context="cardContext" :variables="activeRow?.card.data.template_variable" :avatar-url="cardPerson.avatar_url" editable-total :total-input="overrides[cardPerson.id]" :total-disabled="busy || loadingPage" :total-invalid="!!totalErrors[cardPerson.id]" @update-total="updateTotal" @reset-total="resetTotal" @editing-total="editingTotal = $event" /><div v-else class="empty-preview"><img class="empty-preview-logo" :src="logoUrl" alt="" width="36" height="36"><p>请选择记分对象</p></div>
          <div v-if="cardContext" class="total-guidance"><p><b>自动计算：</b>本月上一笔总分 + 本次加减分；本月首次记分从 60 分开始。</p><p><b>手动覆盖：</b>直接修改卡片里的“当前总分”，作为本次最终结果和后续记分起点，不再额外加减。点击“恢复自动”取消覆盖。</p></div>
          <p v-for="warning in totalWarnings" :key="warning" class="error-text" role="alert">{{ warning }}</p>
          <template v-if="cardContext"><div class="preview-details"><p><b>{{ previewRecipients.length }}</b> 位通知对象 · <b>{{ previewMessageCount }}</b> 条卡片</p><details><summary>通知名单</summary><div class="chips"><span v-for="person in previewRecipients" :key="person.id" class="chip"><EmployeeAvatar :src="person.avatar_url" :name="person.name" size="tiny" />{{ person.name }}</span></div></details><small>{{ preview ? `有效至 ${timeLabel(preview.expires_at)}` : '等待生成最新预览' }}</small></div><button type="button" class="primary-button preview-send" :disabled="busy || loadingPage || !validPreview" @click="confirmation = true">核对并发送</button></template>
        </aside>
        <div class="mobile-actions">
          <button class="preview-update" type="button" :aria-busy="previewLoading" :disabled="!previewReady || previewLoading" @click="makePreview">更新预览</button>
          <button class="primary-button" type="button" :disabled="busy || loadingPage || !validPreview" @click="confirmation = true">核对并发送</button>
        </div>
      </main>
      <RecipientLists v-else-if="page === 'lists'" :presets="presets" :directory="directory" :user="user" :loading="loadingPage" @working="busy = $event" @saved="savedPreset" @deleted="deletedPreset" />
      <SendingHistory v-else-if="page === 'history'" :items="history" :total="historyTotal" :page="historyPage" :loading="loadingHistory" :busy="busy" @refresh="switchPage('history')" @change-page="switchPage('history', $event)" @detail="action(() => loadDetail($event))" @failed="action(() => loadDetail($event, 1, false, 'failed'))" @recall="askBatchRecall" />
      <ScoreLedger v-else-if="page === 'ledger' && can('ledgers.read')" :key="`${user.role}:${user.ledger_scope}:${user.ledger_department_ids.join(',')}:${user.permissions.join(',')}`" :current-month="month" :can-export="can('ledgers.export')" />
      <PermissionsPanel v-else-if="page === 'admin' && user.can_manage" :directory="directory" :user="user" :busy="busy || loadingPage" @synced="switchPage('admin')" @changed="permissionsChanged" />
      <TableSyncPanel v-else-if="page === 'table-sync' && user.can_manage" />
      <OperationManual v-else-if="page === 'guide'" />
      </div>
      </div>
    </template>
  </div>
  <Transition name="modal">
  <div v-if="confirmation && preview" class="modal-backdrop" @click.self="!busy && (confirmation = false)"><section class="panel modal" role="dialog" aria-modal="true" aria-labelledby="confirm-title"><h2 id="confirm-title" class="panel-title">确认发送</h2><p>{{ preview.rows.length }} 人 · 每人{{ preview.delta > 0 ? '加' : '扣' }} {{ Math.abs(preview.delta) }} 分</p><p class="reason-box">{{ preview.reason }}</p><div v-for="row in preview.rows" :key="row.person.id" class="confirm-total"><EmployeeAvatar :src="row.person.avatar_url" :name="row.person.name" size="small" /><span>{{ row.person.name }}</span><b>{{ row.before_total }} → {{ row.final_total }} 分</b><small v-if="row.override_total !== null">手动覆盖</small></div><p>{{ preview.recipients.length }} 位通知对象 · {{ preview.message_count }} 条卡片</p><p class="hint">确认后记分生效，失败通知可重试。</p><div class="modal-actions"><button type="button" :disabled="busy" @click="confirmation = false">返回</button><button ref="confirmSend" type="button" class="primary-button" :class="{ busy }" :disabled="busy || loadingPage || !validPreview" @click="commit">{{ busy ? '正在提交…' : '确认发送' }}</button></div></section></div></Transition>
  <Transition name="modal">
  <BatchResultDialog v-if="detail" ref="detailPanel" :detail="detail" :busy="busy" :error="error" :clock="clock" :confirming-recall="!!recallConfirmation" @close="closeDetail" @refresh="action(() => loadDetail(detail!.id, detail!.page))" @recall="askBatchRecall" @retry="retry" @change-page="action(() => loadDetail(detail!.id, $event))" @change-status="action(() => loadDetail(detail!.id, 1, false, $event))" />
</Transition>
  <Transition name="modal">
  <div v-if="recallConfirmation" class="modal-backdrop recall-confirmation" @click.self="!busy && (recallConfirmation = null)">
    <section class="panel modal" role="dialog" aria-modal="true" aria-labelledby="recall-title">
      <h2 id="recall-title" class="panel-title">确认整批撤回</h2>
      <p class="reason-box">{{ recallConfirmation.names }}</p>
      <p>本次申请撤回 <b>{{ recallConfirmation.count }}</b> 条卡片</p>
      <p class="hint">处理本次操作中 24 小时内可撤回的卡片，自动跳过已撤回的通知。每位记分对象的全部通知撤回成功后，该记分作废。</p>
      <p v-if="error" class="error-text">{{ error }}</p>
      <div class="modal-actions"><button type="button" :disabled="busy" @click="recallConfirmation = null">取消</button><button ref="recallSend" type="button" class="primary-button" :class="{ busy }" :disabled="busy" @click="confirmRecall">{{ busy ? '正在提交…' : '确认整批撤回' }}</button></div>
    </section>
  </div>
</Transition>
  <Transition name="modal">
    <div v-if="rangeDialog" class="modal-backdrop" @click.self="!busy && (rangeDialog = false)">
      <section class="panel modal range-modal" role="dialog" aria-modal="true" aria-labelledby="range-dialog-title">
        <div class="panel-head flex-head"><h2 id="range-dialog-title" class="panel-title">{{ hasRecipientSelection ? '调整通知名单' : '选择通知对象' }}</h2><button ref="rangeClose" type="button" :disabled="busy" @click="rangeDialog = false">取消</button></div>
        <RecipientRangeEditor v-model="rangeDraft" :people="directory.people" :departments="directory.departments" @ready="rangeReady = $event" />
        <div class="modal-actions"><button type="button" class="primary-button" :disabled="busy || !rangeReady" @click="applyRange">使用此名单</button></div>
      </section>
    </div>
  </Transition>
</template>
