import { useCallback, useEffect, useRef, useState } from 'react'
import { listen } from '@tauri-apps/api/event'
import {
  Activity,
  Bell,
  Bot,
  Brain,
  CheckCircle2,
  History,
  KeyRound,
  Menu,
  MessageSquare,
  Monitor,
  Plus,
  Settings as SettingsIcon,
  ShieldCheck,
  Sparkles,
  Trash2,
  Wifi,
  WifiOff,
  Wrench,
  X,
} from 'lucide-react'
import { ApiError, api, getApiToken, prepareApi, webSocketUrl } from './api'
import { pollAgentRunUntilTerminal, terminalAgentRun } from './agentRunPolling'
import CoreOrb from './components/CoreOrb'
import DueReminderTray from './components/DueReminderTray'
import { isNativeShell, nativeInvoke } from './native'
import { acceptReminderRevision, claimReminderPresentation, clearReminderPresentations, isRecurringReminder, reminderPresentationKey, upsertReminder, withoutReminder } from './reminderUtils'
import type { ReminderRevision } from './reminderUtils'
import ChatPage from './pages/ChatPage'
import DesktopPage from './pages/DesktopPage'
import EvolutionPage from './pages/EvolutionPage'
import HudPage from './pages/HudPage'
import MemoryPage from './pages/MemoryPage'
import ProvidersPage from './pages/ProvidersPage'
import RunsPage from './pages/RunsPage'
import SettingsPage from './pages/SettingsPage'
import type {
  ActivityEvent,
  AgentPlan,
  AgentRunStatus,
  ConnectionState,
  CoreState,
  Message,
  Page,
  Provider,
  Reminder,
  ReminderRecurrenceInput,
  Session,
  Settings,
  Stats,
  WSEvent,
} from './types'

const emptySettings: Settings = {
  active_provider: 'demo', assistant_name: 'Ultron', user_name: 'User',
  persona: 'Calm, precise, quietly ambitious.', timezone: 'America/Chicago',
  auto_memory: false, memory_curation: false, memory_retrieval: true, self_evolution: true,
  proactive_suggestions: false, voice_replies: false, provider_failover: false,
  tool_approval_mode: 'automatic', tool_approval_required: [],
  voice_push_to_talk: false, voice_input_language: 'en-US', voice_reply_voice: '',
  voice_reply_rate: 1, voice_reply_pitch: 1,
  session_retention_days: 0, memory_retention_days: 0,
}

const emptyStats: Stats = {
  memory: { memories: 0, suppressions: 0, connections: 0, latest: null, trusted: 0, pending: 0, quarantined: 0, unknown: 0, recall_policy: 'trusted_only' },
  proposals: { pending: 0, active: 0, rejected: 0, archived: 0 },
  capabilities: 0, sessions: 0, runs: {}, active_provider: 'demo',
}

const navigation: Array<{ id: Page; label: string; icon: typeof MessageSquare; hint: string }> = [
  { id: 'chat', label: 'Command', icon: MessageSquare, hint: 'Agent channel' },
  { id: 'runs', label: 'Run history', icon: History, hint: 'Local journals' },
  { id: 'desktop', label: 'Desktop', icon: Monitor, hint: 'Native modules' },
  { id: 'memory', label: 'Memory', icon: Brain, hint: 'Cerebro graph' },
  { id: 'evolution', label: 'Evolution', icon: Sparkles, hint: 'Review gate' },
  { id: 'providers', label: 'Providers', icon: KeyRound, hint: 'BYOK vault' },
]

const pageTitles: Record<Page, { eyebrow: string; title: string }> = {
  chat: { eyebrow: 'AGENT RUNTIME', title: 'Command center' },
  runs: { eyebrow: 'DURABLE LOCAL HISTORY', title: 'Run inspector' },
  desktop: { eyebrow: 'NATIVE MODULES', title: 'Windows desktop' },
  memory: { eyebrow: 'LOCAL KNOWLEDGE', title: 'Cerebro memory' },
  evolution: { eyebrow: 'SUPERVISED LEARNING', title: 'Evolution gate' },
  providers: { eyebrow: 'BRING YOUR OWN KEY', title: 'Provider vault' },
  settings: { eyebrow: 'PERSONAL SYSTEM', title: 'Settings' },
}

function BrandMark() {
  return <svg viewBox="0 0 40 40" aria-hidden="true"><circle cx="20" cy="20" r="15" fill="none" stroke="currentColor" strokeWidth="1.5" strokeDasharray="3 3" /><circle cx="20" cy="20" r="9" fill="none" stroke="currentColor" strokeWidth="1.5" /><circle cx="20" cy="20" r="3.5" fill="currentColor" /><path d="M20 1v7M20 32v7M1 20h7M32 20h7" stroke="currentColor" strokeWidth="1.5" /></svg>
}

function CoreRail({ state, running, connection, provider, stats, activities, onNavigate }: {
  state: CoreState
  running: boolean
  connection: ConnectionState
  provider?: Provider
  stats: Stats
  activities: ActivityEvent[]
  onNavigate: (page: Page) => void
}) {
  const stateLabel = { idle: 'Core idle', thinking: 'Reasoning', awaiting_approval: 'Approval required', acting: 'Executing', responding: 'Responding' }[state]
  return (
    <aside className="core-rail">
      <div className="core-rail__header"><span className="eyebrow">LIVE CORE</span><span className={`connection-label connection-label--${connection}`}>{connection === 'online' ? <Wifi size={12} /> : <WifiOff size={12} />}{connection}</span></div>
      <CoreOrb state={state} energy={running ? 0.92 : 0.28} />
      <div className="core-state"><span className={`status-dot status-dot--${state === 'acting' || state === 'awaiting_approval' ? 'warning' : state === 'responding' ? 'cyan' : 'ok'}`} /><div><strong>{stateLabel}</strong><span>{running ? 'Live agent run in progress' : 'Ready for your directive'}</span></div></div>
      <button className="core-provider" onClick={() => onNavigate('providers')}><span>ACTIVE INTELLIGENCE</span><strong>{provider?.demo ? 'Local demo runtime' : provider?.name || 'No provider'}</strong><small>{provider?.model || 'Deterministic · no network'}</small></button>
      <div className="core-vitals"><div><strong>{stats.memory.memories}</strong><span>Memories</span></div><div><strong>{stats.capabilities}</strong><span>Tools</span></div><div><strong>{stats.proposals.pending}</strong><span>Review</span></div></div>
      <div className="activity-heading"><span className="eyebrow">ACTIVITY STREAM</span><Activity size={13} /></div>
      <div className="activity-list">
        {activities.length === 0 ? <div className="activity-empty"><span className="activity-empty__line" /><p>No runtime events yet.<br />Tool work will appear here.</p></div> : activities.slice(0, 7).map((event) => {
          const Icon = event.type.includes('memory') ? Brain : event.type.includes('proposal') ? Sparkles : event.type.includes('reminder') ? Bell : event.type.includes('tool') ? Wrench : CheckCircle2
          return <div className="activity-item" key={event.id}><div className="activity-item__icon"><Icon size={12} /></div><div><strong>{event.title}</strong><span>{event.detail || event.type.replaceAll('_', ' ')}</span><time>{new Date(event.created_at).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' })}</time></div></div>
        })}
      </div>
      <button className="core-safety" onClick={() => onNavigate('evolution')}><ShieldCheck size={17} /><div><strong>Supervised evolution</strong><span>{stats.proposals.pending ? `${stats.proposals.pending} proposal${stats.proposals.pending === 1 ? '' : 's'} awaiting you` : 'Approval gate is on'}</span></div><span>↗</span></button>
      <div className="core-rail__footer"><span>ULTRON ONE · 0.1.0</span><span>LOCAL FIRST</span></div>
    </aside>
  )
}

export default function App() {
  const hudMode = new URLSearchParams(window.location.search).get('mode') === 'hud' || window.location.pathname.endsWith('/hud.html')
  const [page, setPage] = useState<Page>('chat')
  const [sessions, setSessions] = useState<Session[]>([])
  const [activeSessionId, setActiveSessionId] = useState(() => localStorage.getItem('ultron-one-session') || '')
  const [messages, setMessages] = useState<Message[]>([])
  const [providers, setProviders] = useState<Provider[]>([])
  const [settings, setSettings] = useState<Settings>(emptySettings)
  const [stats, setStats] = useState<Stats>(emptyStats)
  const [activities, setActivities] = useState<ActivityEvent[]>([])
  const [connection, setConnection] = useState<ConnectionState>('connecting')
  const [coreState, setCoreState] = useState<CoreState>('idle')
  const [running, setRunning] = useState(false)
  const [activeRun, setActiveRun] = useState<string | null>(null)
  const [pendingPlan, setPendingPlan] = useState<AgentPlan | null>(null)
  const [planBusy, setPlanBusy] = useState(false)
  const [streaming, setStreaming] = useState<{ content: string; runId: string } | null>(null)
  const [dataVersion, setDataVersion] = useState(0)
  const [dueReminders, setDueReminders] = useState<Reminder[]>([])
  const [dismissedDueReminders, setDismissedDueReminders] = useState<Set<string>>(new Set())
  const [reminderBusyId, setReminderBusyId] = useState('')
  const [prefill, setPrefill] = useState('')
  const [mobileNav, setMobileNav] = useState(false)
  const [loading, setLoading] = useState(true)
  const [fatalError, setFatalError] = useState('')
  const [toast, setToast] = useState<{ id: number; message: string; kind: 'success' | 'error' } | null>(null)
  const wsRef = useRef<WebSocket | null>(null)
  const presentedRemindersRef = useRef<Set<string>>(new Set())
  const presentedReminderRevisionsRef = useRef<Map<string, number>>(new Map())
  const reminderRevisionsRef = useRef<Map<string, ReminderRevision>>(new Map())
  const dueRefreshSequenceRef = useRef(0)
  const activeSessionRef = useRef(activeSessionId)
  const activeRunRef = useRef<string | null>(activeRun)
  const pollingRunsRef = useRef<Set<string>>(new Set())
  const handlerRef = useRef<(event: WSEvent) => void>(() => undefined)
  activeSessionRef.current = activeSessionId
  activeRunRef.current = activeRun

  const notify = useCallback((message: string, kind: 'success' | 'error' = 'success') => {
    setToast({ id: Date.now(), message, kind })
  }, [])

  useEffect(() => {
    if (!toast) return
    const timeout = window.setTimeout(() => setToast(null), 5000)
    return () => window.clearTimeout(timeout)
  }, [toast])

  useEffect(() => {
    if (activeSessionId) localStorage.setItem('ultron-one-session', activeSessionId)
    else localStorage.removeItem('ultron-one-session')
  }, [activeSessionId])

  const refreshSessions = useCallback(async () => {
    try {
      let items = (await api.sessions()).sessions
      if (items.length === 0) items = [(await api.createSession()).session]
      setSessions(items)
      setActiveSessionId((current) => items.some((item) => item.id === current) ? current : items[0].id)
      return items
    } catch (error) {
      notify(error instanceof Error ? error.message : 'Could not load conversations.', 'error')
      return []
    }
  }, [notify])

  const refreshProviders = useCallback(async () => {
    try {
      const result = await api.providers()
      setProviders(result.providers)
    } catch (error) {
      notify(error instanceof Error ? error.message : 'Could not load providers.', 'error')
    }
  }, [notify])

  const refreshSettings = useCallback(async () => {
    try {
      setSettings((await api.settings()).settings)
    } catch (error) {
      notify(error instanceof Error ? error.message : 'Could not load settings.', 'error')
    }
  }, [notify])

  const refreshStats = useCallback(async () => {
    try {
      setStats(await api.stats())
    } catch {
      // Stats are non-critical; the next event or navigation retries.
    }
  }, [])

  const refreshEvents = useCallback(async () => {
    try {
      setActivities((await api.events()).events)
    } catch {
      // The live socket remains the primary activity source.
    }
  }, [])

  const refreshDueReminders = useCallback(async () => {
    const sequence = ++dueRefreshSequenceRef.current
    try {
      const result = await api.dueReminders()
      if (sequence !== dueRefreshSequenceRef.current) return
      const nextRevisions = new Map(reminderRevisionsRef.current)
      const accepted: Reminder[] = []
      const deferred = new Set<string>()
      for (const reminder of result.reminders) {
        if (acceptReminderRevision(nextRevisions, reminder)) accepted.push(reminder)
        else if (nextRevisions.get(reminder.id)?.status === 'due') deferred.add(reminder.id)
      }
      reminderRevisionsRef.current = nextRevisions
      setDueReminders((current) => {
        const currentById = new Map(current.map((reminder) => [reminder.id, reminder]))
        const next = accepted.map((reminder) => {
          const existing = currentById.get(reminder.id)
          return existing ? upsertReminder([existing], reminder)[0] : reminder
        })
        for (const id of deferred) {
          const existing = currentById.get(id)
          if (existing && !next.some((reminder) => reminder.id === id)) next.push(existing)
        }
        return next
      })
    } catch {
      // The socket retry and the next explicit refresh remain available.
    }
  }, [])

  const onDataChange = useCallback(() => {
    setDataVersion((version) => version + 1)
    void refreshStats()
  }, [refreshStats])

  const onImported = useCallback(async () => {
    // Imported/cleared data is a new authoritative snapshot, not an older socket revision.
    reminderRevisionsRef.current.clear()
    presentedRemindersRef.current.clear()
    presentedReminderRevisionsRef.current.clear()
    setDismissedDueReminders(new Set())
    await Promise.all([refreshSessions(), refreshProviders(), refreshSettings(), refreshStats(), refreshEvents(), refreshDueReminders()])
    onDataChange()
  }, [refreshSessions, refreshProviders, refreshSettings, refreshStats, refreshEvents, refreshDueReminders, onDataChange])

  useEffect(() => {
    let mounted = true
    const initialize = async () => {
      setLoading(true)
      setFatalError('')
      try {
        await prepareApi()
        await Promise.all([refreshSessions(), refreshProviders(), refreshSettings(), refreshStats(), refreshEvents(), refreshDueReminders()])
      } catch (error) {
        if (mounted) setFatalError(error instanceof Error ? error.message : 'The local runtime could not be started.')
      } finally {
        if (mounted) setLoading(false)
      }
    }
    void initialize()
    return () => { mounted = false }
  }, [refreshSessions, refreshProviders, refreshSettings, refreshStats, refreshEvents, refreshDueReminders])

  const applyAgentRunStatus = useCallback((status: AgentRunStatus) => {
    if (status.run.session_id !== activeSessionRef.current) return
    const runId = status.run.id
    if (activeRunRef.current && activeRunRef.current !== runId) return
    activeRunRef.current = runId
    setActiveRun(runId)
    if (status.plan?.status === 'pending') {
      setPendingPlan(status.plan)
      setRunning(true)
      setCoreState('awaiting_approval')
      return
    }
    setPendingPlan((current) => current?.run_id === runId ? null : current)
    if (terminalAgentRun(status.run.status)) {
      if (activeRunRef.current === runId) activeRunRef.current = null
      setActiveRun((current) => current === runId ? null : current)
      setRunning(false)
      setCoreState('idle')
      setStreaming(null)
    } else if (status.active) {
      setRunning(true)
      setCoreState((current) => current === 'awaiting_approval' ? 'thinking' : current)
    } else {
      setRunning(false)
    }
  }, [])

  const pollAgentRun = useCallback(async (runId: string, sessionId: string) => {
    if (pollingRunsRef.current.has(runId)) return
    pollingRunsRef.current.add(runId)
    try {
      await pollAgentRunUntilTerminal({
        isCurrent: () => activeSessionRef.current === sessionId && activeRunRef.current === runId,
        fetchStatus: () => api.agentRun(runId),
        onStatus: applyAgentRunStatus,
        onRetry: (_error, attempt) => {
          if (attempt === 1) notify('Runtime status was interrupted; retrying automatically.', 'error')
        },
      })
    } finally {
      pollingRunsRef.current.delete(runId)
    }
  }, [applyAgentRunStatus, notify])

  const loadMessages = useCallback(async (sessionId: string) => {
    try {
      const [result, planResult] = await Promise.all([api.messages(sessionId), api.agentPlans(sessionId)])
      if (activeSessionRef.current !== sessionId) return
      setMessages(result.messages)
      const pending = planResult.plans.find((item) => item.status === 'pending')
      if (pending && !activeRunRef.current) {
        activeRunRef.current = pending.run_id
        setActiveRun(pending.run_id)
        void pollAgentRun(pending.run_id, sessionId).catch(() => undefined)
      }
    } catch (error) {
      notify(error instanceof Error ? error.message : 'Could not load messages.', 'error')
    }
  }, [notify, pollAgentRun])

  useEffect(() => {
    activeRunRef.current = null
    setActiveRun(null)
    setPendingPlan(null)
    setPlanBusy(false)
    setRunning(false)
    setCoreState('idle')
    setMessages([])
    setStreaming(null)
    if (activeSessionId) void loadMessages(activeSessionId)
  }, [activeSessionId, loadMessages])

  const reminderAction = useCallback(async (
    id: string,
    action: 'acknowledge' | 'snooze5' | 'snooze15' | 'cancel' | 'edit',
    title?: string,
    dueAt?: string,
    recurrence?: ReminderRecurrenceInput,
  ) => {
    setReminderBusyId(id)
    try {
      let reminder: Reminder
      if (action === 'acknowledge') reminder = (await api.acknowledgeReminder(id)).reminder
      else if (action === 'cancel') {
        const result = await api.cancelReminder(id)
        const currentRevision = reminderRevisionsRef.current.get(id)
        const cancelled: ReminderRevision = {
          ...(result.reminder || { id, due_at: currentRevision?.due_at || '' }),
          id,
          status: 'cancelled',
          revision: result.reminder?.revision ?? currentRevision?.revision,
        }
        const responseVersioned = typeof result.reminder?.revision === 'number'
        // A successful HTTP delete is confirmation even when an older server
        // omits the row. Record that terminal fact directly, but never fabricate
        // a newer revision for an unversioned response. The local fallback may
        // carry the current number for ordering without making the response v7.
        const accepted = responseVersioned
          ? acceptReminderRevision(reminderRevisionsRef.current, cancelled)
          : true
        if (accepted) {
          if (!responseVersioned) reminderRevisionsRef.current.set(id, cancelled)
          setDueReminders((current) => withoutReminder(current, id))
          setDismissedDueReminders((current) => new Set([...current].filter((key) => !key.startsWith(`${id}:`))))
          clearReminderPresentations(presentedRemindersRef.current, id, presentedReminderRevisionsRef.current)
        }
        void refreshDueReminders()
        notify('Reminder cancelled.')
        onDataChange()
        return true
      } else if (action === 'edit') {
        if (title === undefined || dueAt === undefined) throw new Error('Reminder title and due time are required.')
        reminder = (await api.editReminder(id, title, dueAt, recurrence)).reminder
      } else reminder = (await api.snoozeReminder(id, action === 'snooze5' ? 5 : 15)).reminder
      if (acceptReminderRevision(reminderRevisionsRef.current, reminder)) {
        setDueReminders((current) => withoutReminder(current, id))
        setDismissedDueReminders((current) => new Set([...current].filter((key) => !key.startsWith(`${id}:`))))
        clearReminderPresentations(presentedRemindersRef.current, id, presentedReminderRevisionsRef.current)
      }
      void refreshDueReminders()
      const recurred = action === 'acknowledge' && isRecurringReminder(reminder) && reminder.status === 'scheduled'
      notify(recurred
        ? `Acknowledged. Next occurrence: ${new Date(reminder.due_at).toLocaleString()}.`
        : action === 'acknowledge' ? 'Reminder marked delivered.' : action === 'edit' ? 'Reminder updated.' : 'Reminder snoozed.')
      onDataChange()
      return true
    } catch (error) {
      notify(error instanceof Error ? error.message : 'Could not update reminder.', 'error')
      await refreshDueReminders()
      return false
    } finally {
      setReminderBusyId('')
    }
  }, [notify, onDataChange, refreshDueReminders])

  const handleEvent = useCallback((event: WSEvent) => {
    const belongsToActive = !event.session_id || event.session_id === activeSessionRef.current
    switch (event.type) {
      case 'connected':
        setConnection('online')
        void refreshProviders()
        void refreshStats()
        void refreshDueReminders()
        if (activeSessionRef.current) void loadMessages(activeSessionRef.current)
        if (activeRunRef.current && activeSessionRef.current) void pollAgentRun(activeRunRef.current, activeSessionRef.current).catch(() => undefined)
        else setRunning(false)
        break
      case 'run_accepted':
        if (belongsToActive) {
          activeRunRef.current = event.run_id
          setActiveRun(event.run_id)
          setPendingPlan(null)
          setRunning(true)
          setCoreState('thinking')
        }
        break
      case 'run_started':
        if (!belongsToActive) break
        setRunning(true)
        activeRunRef.current = event.run_id
        setActiveRun(event.run_id)
        if (event.user_message) {
          setMessages((current) => {
            const filtered = current.filter((message) => !message.id.startsWith('temp-'))
            return [...filtered, event.user_message]
          })
        }
        break
      case 'state':
        if (belongsToActive) setCoreState(event.state || 'idle')
        break
      case 'plan_pending':
        if (belongsToActive && event.plan) {
          activeRunRef.current = event.run_id
          setActiveRun(event.run_id)
          setPendingPlan(event.plan)
          setRunning(true)
          setCoreState('awaiting_approval')
        }
        break
      case 'plan_reviewed':
        if (belongsToActive) {
          setPendingPlan((current) => current?.id === event.plan?.id ? null : current)
          if (event.plan?.status === 'approved') setCoreState('thinking')
        }
        break
      case 'plan_resumed':
        if (belongsToActive) {
          setPendingPlan((current) => current?.id === event.plan?.id ? null : current)
          setCoreState('acting')
        }
        break
      case 'message_delta':
        if (belongsToActive) { setStreaming({ content: event.content || '', runId: event.run_id }); setCoreState('responding') }
        break
      case 'message_completed':
        if (!belongsToActive || !event.message) break
        setMessages((current) => current.some((message) => message.id === event.message.id) ? current : [...current, event.message])
        setStreaming(null)
        break
      case 'tool_started':
        if (belongsToActive) setCoreState('acting')
        break
      case 'activity':
        if (event.event) {
          setActivities((current) => [event.event, ...current.filter((item) => item.id !== event.event.id)].slice(0, 80))
          window.setTimeout(() => void refreshStats(), 120)
        }
        break
      case 'proposal_created':
        onDataChange()
        if (event.run_id) notify(`Proposal drafted: ${event.proposal?.name}. Review required.`)
        break
      case 'proposal_reviewed':
      case 'memory_created':
      case 'memory_deleted':
      case 'memory_reviewed':
      case 'memory_feedback':
      case 'memory_changed':
      case 'memory_suppressions_changed':
      case 'memory_curation_changed':
        onDataChange()
        if (event.type === 'memory_created' && event.run_id) {
          notify(event.memory?.recallable === false ? 'Memory saved for review; it is not available for model recall yet.' : 'Memory saved locally.')
        }
        if (event.type === 'memory_curation_changed' && event.proposals?.length) {
          notify(`${event.proposals.length} local memory suggestion${event.proposals.length === 1 ? '' : 's'} created. Nothing was applied automatically.`)
        }
        break
      case 'memory_curation_error':
        notify(event.message || 'Local memory organization failed.', 'error')
        break
      case 'knowledge_changed':
      case 'knowledge_reviewed':
      case 'desktop_changed':
        onDataChange()
        break
      case 'reminders_changed': {
        const changed = event.reminder as Reminder | undefined
        const changedId = changed?.id || event.reminder_id
        if (changed?.id) {
          if (!acceptReminderRevision(reminderRevisionsRef.current, changed)) break
        } else if (changedId) {
          const currentRevision = reminderRevisionsRef.current.get(changedId)
          if (!currentRevision || currentRevision.revision !== undefined) {
            // An ID-only legacy cancellation has no revision to order against
            // a schema-v7 row. Never invent one: reconcile the authoritative
            // HTTP outbox and leave the monotonic high-water mark untouched.
            void refreshDueReminders()
            onDataChange()
            break
          }
          // In a wholly legacy context, retain the old due-time fallback. The
          // cancellation remains unversioned rather than becoming a fake v7
          // revision that could suppress a later legitimate occurrence.
          if (!acceptReminderRevision(reminderRevisionsRef.current, {
            id: changedId,
            due_at: currentRevision.due_at,
            status: 'cancelled',
          })) {
            void refreshDueReminders()
            onDataChange()
            break
          }
        }
        if (changed?.status === 'due') {
          // A due-state update is not an acknowledgment or a new presentation.
          // Preserve local dismissal and retry deduplication for this revision.
          setDueReminders((current) => upsertReminder(current, changed))
        } else if (changedId) {
          clearReminderPresentations(presentedRemindersRef.current, changedId, presentedReminderRevisionsRef.current)
          setDismissedDueReminders((current) => new Set([...current].filter((key) => !key.startsWith(`${changedId}:`))))
          setDueReminders((current) => withoutReminder(current, changedId))
        }
        void refreshDueReminders()
        onDataChange()
        break
      }
      case 'reminder_due': {
        const reminder = event.reminder as Reminder | undefined
        if (!reminder?.id || reminder.status !== 'due') break
        if (!acceptReminderRevision(reminderRevisionsRef.current, reminder)) break
        setDueReminders((current) => upsertReminder(current, reminder))
        if (claimReminderPresentation(presentedRemindersRef.current, reminder, presentedReminderRevisionsRef.current)) {
          notify(`${reminder.kind === 'timer' ? 'Timer' : 'Reminder'}: ${reminder.title}`)
          // OS/browser notification APIs are best-effort presentation hints,
          // not acknowledgment. Only the explicit tray action marks delivered.
          if (!hudMode && 'Notification' in window && Notification.permission === 'granted') {
            try { new Notification('ULTRON ONE', { body: reminder.title }) } catch { /* Tray remains available. */ }
          }
          if (!hudMode && isNativeShell()) void nativeInvoke('native_notify', { title: 'ULTRON ONE', body: reminder.title }).catch(() => undefined)
          onDataChange()
          void refreshDueReminders()
        }
        break
      }
      case 'run_completed':
      case 'run_cancelled':
        if (belongsToActive && (!activeRunRef.current || activeRunRef.current === event.run_id)) {
          activeRunRef.current = null
          setRunning(false)
          setActiveRun(null)
          setPendingPlan(null)
          setCoreState('idle')
          setStreaming(null)
          void refreshSessions()
          void refreshStats()
        }
        break
      case 'run_error':
        if (belongsToActive && (!activeRunRef.current || activeRunRef.current === event.run_id)) {
          activeRunRef.current = null
          setRunning(false)
          setActiveRun(null)
          setPendingPlan(null)
          setCoreState('idle')
          setStreaming(null)
          notify(event.error || 'Agent run failed.', 'error')
        }
        break
      case 'session_updated':
        void refreshSessions()
        break
      case 'providers_changed':
        void refreshProviders()
        break
      case 'mcp_changed':
        void refreshSettings()
        onDataChange()
        break
      case 'settings_changed':
        if (event.settings) setSettings(event.settings)
        break
      case 'data_cleared':
      case 'data_imported':
      case 'data_retention':
        void onImported()
        break
      case 'error':
        notify(event.error || 'Runtime error.', 'error')
        if (event.session_id && event.session_id === activeSessionRef.current) {
          // A conflict never replaces the original run. Reconcile away any
          // optimistic temporary message and recover its exact pending plan.
          void loadMessages(event.session_id)
        }
        break
      default:
        break
    }
  }, [hudMode, notify, refreshProviders, refreshSettings, refreshSessions, refreshStats, refreshDueReminders, loadMessages, pollAgentRun, onDataChange, onImported])
  handlerRef.current = handleEvent

  useEffect(() => {
    let disposed = false
    let reconnectTimer: number | undefined
    const connect = async () => {
      if (disposed) return
      setConnection('connecting')
      try {
        await prepareApi()
      } catch {
        if (!disposed) {
          setConnection('offline')
          reconnectTimer = window.setTimeout(() => void connect(), 2500)
        }
        return
      }
      if (disposed) return
      const socket = new WebSocket(webSocketUrl())
      wsRef.current = socket
      socket.onopen = () => {
        const token = getApiToken()
        if (token) socket.send(JSON.stringify({ type: 'auth', token }))
      }
      socket.onmessage = (message) => {
        try { handlerRef.current(JSON.parse(message.data)) } catch { /* Ignore malformed socket events. */ }
      }
      socket.onerror = () => setConnection('offline')
      socket.onclose = () => {
        if (disposed) return
        setConnection('offline')
        wsRef.current = null
        reconnectTimer = window.setTimeout(() => void connect(), 2500)
      }
    }
    void connect()
    return () => {
      disposed = true
      if (reconnectTimer) window.clearTimeout(reconnectTimer)
      wsRef.current?.close()
      wsRef.current = null
    }
  }, [])

  const sendMessage = useCallback(async (content: string) => {
    const sessionId = activeSessionRef.current
    if (!sessionId) { notify('Create or select a conversation first.', 'error'); return }
    if (activeRunRef.current) {
      notify('This conversation already has an active run. Wait for it to finish or cancel it first.', 'error')
      return
    }
    const temporary: Message = {
      id: `temp-${Date.now()}`, session_id: sessionId, role: 'user', content,
      metadata: { pending: true }, created_at: new Date().toISOString(),
    }
    activeRunRef.current = null
    setActiveRun(null)
    setPendingPlan(null)
    setMessages((current) => [...current, temporary])
    setRunning(true)
    setCoreState('thinking')
    setStreaming(null)
    const socket = wsRef.current
    if (socket?.readyState === WebSocket.OPEN) {
      socket.send(JSON.stringify({ type: 'message', session_id: sessionId, content, provider_id: settings.active_provider }))
      return
    }
    let runId = ''
    try {
      const accepted = await api.chat(sessionId, content, settings.active_provider, false)
      runId = String(accepted.run_id || '')
      if (!runId) throw new Error('The runtime did not return a run ID.')
      activeRunRef.current = runId
      setActiveRun(runId)
      await pollAgentRun(runId, sessionId)
      await loadMessages(sessionId)
    } catch (error) {
      notify(error instanceof Error ? error.message : 'Message failed.', 'error')
      const conflict = error instanceof ApiError && error.status === 409
      if (!conflict && (!runId || activeRunRef.current === runId)) {
        activeRunRef.current = null
        setActiveRun(null)
        setPendingPlan(null)
        setRunning(false)
        setCoreState('idle')
      }
      // If the run is still waiting, this recovery read can restore its plan.
      await loadMessages(sessionId)
    } finally {
      setMessages((current) => current.filter((message) => message.id !== temporary.id))
    }
  }, [settings.active_provider, notify, loadMessages, pollAgentRun])

  const reviewPlan = useCallback(async (plan: AgentPlan, approve: boolean) => {
    setPlanBusy(true)
    try {
      await api.reviewAgentPlan(plan.id, plan.digest, approve)
      setPendingPlan((current) => current?.id === plan.id ? null : current)
      if (approve) setCoreState('thinking')
      notify(approve ? 'Exact plan approved. Tool success will be reported separately.' : 'Plan rejected. The run is stopping; earlier approved actions are not undone.')
    } catch (error) {
      notify(error instanceof Error ? error.message : 'Could not review the tool plan.', 'error')
    } finally {
      setPlanBusy(false)
    }
  }, [notify])

  const cancelRun = useCallback(() => {
    const runId = activeRunRef.current
    if (!runId) {
      notify('No cancellable live run is connected.', 'error')
      return
    }
    if (wsRef.current?.readyState === WebSocket.OPEN) {
      wsRef.current.send(JSON.stringify({ type: 'cancel', run_id: runId }))
      return
    }
    void api.cancelAgentRun(runId).then((result) => {
      if (!result.cancelled) notify('The run had already finished or could not be cancelled.', 'error')
    }).catch((error) => notify(error instanceof Error ? error.message : 'Could not cancel the run.', 'error'))
  }, [notify])

  const newSession = useCallback(async () => {
    try {
      const result = await api.createSession()
      setActiveSessionId(result.session.id)
      setMessages([])
      setPage('chat')
      setMobileNav(false)
      await refreshSessions()
    } catch (error) {
      notify(error instanceof Error ? error.message : 'Could not create conversation.', 'error')
    }
  }, [notify, refreshSessions])

  const deleteSession = useCallback(async (id: string) => {
    if (!window.confirm('Delete this conversation and its message history?')) return
    try {
      await api.deleteSession(id)
      if (activeSessionRef.current === id) setActiveSessionId('')
      await refreshSessions()
      notify('Conversation deleted.')
    } catch (error) {
      notify(error instanceof Error ? error.message : 'Could not delete conversation.', 'error')
    }
  }, [notify, refreshSessions])

  const saveSettings = useCallback(async (values: Partial<Settings>) => {
    const result = await api.updateSettings(values)
    setSettings(result.settings)
    await refreshProviders()
  }, [refreshProviders])

  const toggleVoice = useCallback(() => {
    void saveSettings({ voice_replies: !settings.voice_replies }).catch((error) => notify(error.message, 'error'))
  }, [saveSettings, settings.voice_replies, notify])

  const prefillChat = useCallback((text: string) => {
    setPrefill(text)
    setPage('chat')
  }, [])
  const consumePrefill = useCallback(() => setPrefill(''), [])

  const openMain = useCallback(() => {
    void nativeInvoke('show_main').catch((error) => notify(error.message, 'error'))
  }, [notify])
  const closeHud = useCallback(() => {
    void nativeInvoke('toggle_hud').catch((error) => notify(error.message, 'error'))
  }, [notify])

  useEffect(() => {
    if (!isNativeShell()) return
    const subscriptions = [
      listen('ultron://new-chat', () => void newSession()),
      listen('ultron://emergency-stop', () => cancelRun()),
      listen<string>('ultron://native-error', (event) => notify(event.payload, 'error')),
    ]
    return () => { subscriptions.forEach((promise) => void promise.then((unlisten) => unlisten())) }
  }, [newSession, cancelRun, notify])

  const activeSession = sessions.find((session) => session.id === activeSessionId)
  const activeProvider = providers.find((provider) => provider.id === settings.active_provider) || providers[0]
  const navigate = useCallback((next: Page) => { setPage(next); setMobileNav(false) }, [])
  const visibleDueReminders = dueReminders.filter((reminder) => !dismissedDueReminders.has(reminderPresentationKey(reminder)))
  const dismissDueReminder = useCallback((id: string) => {
    const reminder = dueReminders.find((item) => item.id === id)
    if (reminder) setDismissedDueReminders((current) => new Set([...current, reminderPresentationKey(reminder)]))
  }, [dueReminders])

  if (loading) {
    return <div className="boot-screen"><div className="boot-screen__brand"><BrandMark /><span>ULTRON <b>ONE</b></span></div><CoreOrb state="thinking" energy={0.65} compact /><div className="eyebrow">INITIALIZING LOCAL RUNTIME</div><p>Bringing memory, tools, and provider vault online…</p></div>
  }

  if (fatalError) {
    return <div className="boot-screen"><div className="boot-screen__brand"><BrandMark /><span>ULTRON <b>ONE</b></span></div><WifiOff size={30} color="var(--red)" /><div className="eyebrow">LOCAL RUNTIME UNAVAILABLE</div><h1>The core could not start.</h1><p style={{ maxWidth: 720, whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{fatalError}</p><button className="primary-button" onClick={() => window.location.reload()}>Retry runtime</button><small className="muted-copy">No provider key or conversation data was sent to a remote service during startup.</small></div>
  }

  if (hudMode) {
    return <><HudPage coreState={coreState} connection={connection} running={running} messages={messages} provider={activeProvider} settings={settings} dueReminderCount={visibleDueReminders.length} onSend={sendMessage} onCancel={cancelRun} onToggleVoice={toggleVoice} onOpenMain={openMain} onClose={closeHud} />{toast && <div className={`toast toast--${toast.kind}`}>{toast.message}</div>}</>
  }

  return (
    <div className="app-shell">
      {mobileNav && <button className="sidebar-scrim" onClick={() => setMobileNav(false)} aria-label="Close navigation" />}
      <aside className={`sidebar ${mobileNav ? 'sidebar--open' : ''}`}>
        <div className="sidebar__brand"><div className="brand-mark"><BrandMark /></div><div><strong>ULTRON <b>ONE</b></strong><span>PERSONAL AGENT OS</span></div><button className="icon-button sidebar__close" onClick={() => setMobileNav(false)}><X size={17} /></button></div>
        <button className="new-chat-button" onClick={() => void newSession()}><Plus size={16} /><span>New directive</span><kbd>⌘ K</kbd></button>
        <nav className="sidebar__nav">{navigation.map(({ id, label, icon: Icon, hint }) => <button key={id} className={page === id ? 'is-active' : ''} onClick={() => navigate(id)}><Icon size={17} /><div><strong>{label}</strong><span>{hint}</span></div>{id === 'evolution' && stats.proposals.pending > 0 && <span className="nav-badge">{stats.proposals.pending}</span>}</button>)}</nav>
        <div className="sidebar__sessions"><div className="sidebar__section-label"><span>RECENT DIRECTIVES</span><span>{sessions.length}</span></div><div className="session-list">{sessions.slice(0, 10).map((session) => <div key={session.id} className={`session-item ${session.id === activeSessionId ? 'is-active' : ''}`}><button onClick={() => { setActiveSessionId(session.id); navigate('chat') }}><MessageSquare size={13} /><span>{session.title}</span></button><button className="session-item__delete" onClick={() => void deleteSession(session.id)} aria-label={`Delete ${session.title}`}><Trash2 size={12} /></button></div>)}</div></div>
        <div className="sidebar__bottom"><button className={page === 'settings' ? 'is-active' : ''} onClick={() => navigate('settings')}><SettingsIcon size={17} /><div><strong>Settings</strong><span>Identity & boundaries</span></div></button><div className="sidebar__user"><div className="sidebar__user-avatar">{settings.user_name.slice(0, 1).toUpperCase() || 'U'}</div><div><strong>{settings.user_name}</strong><span>Local owner</span></div><span className="status-dot status-dot--ok" /></div></div>
      </aside>

      <div className="app-main">
        <header className="topbar"><div className="topbar__left"><button className="icon-button topbar__menu" onClick={() => setMobileNav(true)}><Menu size={19} /></button><div><span>{pageTitles[page].eyebrow}</span><strong>{pageTitles[page].title}</strong></div></div><div className="topbar__right"><span className={`topbar__connection topbar__connection--${connection}`}>{connection === 'online' ? <Wifi size={13} /> : <WifiOff size={13} />}{connection === 'online' ? 'RUNTIME LINKED' : 'RECONNECTING'}</span><button className="topbar__provider" onClick={() => navigate('providers')}><span className={`status-dot status-dot--${activeProvider?.demo ? 'warning' : 'ok'}`} /><span>{activeProvider?.demo ? 'DEMO RUNTIME' : activeProvider?.name || 'NO PROVIDER'}</span><KeyRound size={13} /></button><div className="topbar__owner">{settings.user_name.slice(0, 1).toUpperCase()}</div></div></header>

        <div className={`content-shell ${page === 'chat' ? 'content-shell--chat' : ''}`}>
          <main className={`main-panel ${page === 'chat' ? 'main-panel--chat' : ''}`}>
            {page === 'chat' && <ChatPage session={activeSession} messages={messages} running={running} streaming={streaming} coreState={coreState} connection={connection} provider={activeProvider} settings={settings} plan={pendingPlan} planBusy={planBusy} onReviewPlan={reviewPlan} prefill={prefill} onPrefillConsumed={consumePrefill} onSend={sendMessage} onCancel={cancelRun} onToggleVoice={toggleVoice} onNavigateToProviders={() => navigate('providers')} />}
            {page === 'runs' && <RunsPage dataVersion={dataVersion} activeRun={activeRun} notify={notify} />}
            {page === 'desktop' && <DesktopPage dataVersion={dataVersion} onDataChange={onDataChange} notify={notify} />}
            {page === 'memory' && <MemoryPage dataVersion={dataVersion} onDataChange={onDataChange} notify={notify} />}
            {page === 'evolution' && <EvolutionPage dataVersion={dataVersion} onDataChange={onDataChange} notify={notify} onPrefillChat={prefillChat} />}
            {page === 'providers' && <ProvidersPage providers={providers} activeId={settings.active_provider} onChanged={async () => { await Promise.all([refreshProviders(), refreshSettings()]) }} notify={notify} />}
            {page === 'settings' && <SettingsPage settings={settings} dataVersion={dataVersion} onSave={saveSettings} onImported={onImported} notify={notify} />}
          </main>
          {page === 'chat' && <CoreRail state={coreState} running={running} connection={connection} provider={activeProvider} stats={stats} activities={activities} onNavigate={navigate} />}
        </div>
      </div>
      <DueReminderTray reminders={visibleDueReminders} busyId={reminderBusyId} onAcknowledge={(id) => reminderAction(id, 'acknowledge')} onSnooze={(id, minutes) => reminderAction(id, minutes === 5 ? 'snooze5' : 'snooze15')} onEdit={(id, title, dueAt, recurrence) => reminderAction(id, 'edit', title, dueAt, recurrence)} onCancel={(id) => reminderAction(id, 'cancel')} onOpenDesktop={() => navigate('desktop')} onDismiss={dismissDueReminder} />
      {toast && <div key={toast.id} className={`toast toast--${toast.kind} toast-enter`} role="status">{toast.kind === 'error' ? <WifiOff size={16} /> : <CheckCircle2 size={16} />}<span>{toast.message}</span><button onClick={() => setToast(null)}><X size={14} /></button></div>}
    </div>
  )
}
